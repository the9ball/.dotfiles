"""Offline tests for durable Codex delivery and explicit operator recovery."""

from contextlib import redirect_stderr
from dataclasses import replace
from datetime import date
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

import codex_watch as adapter
import pr_watch as legacy


class AdapterTests(unittest.TestCase):
    """Exercise adapter boundaries using local state and injected process/GitHub fakes."""

    def setUp(self):
        """Create isolated state and an owner without accessing GitHub or Codex."""
        self.temporary = tempfile.TemporaryDirectory(prefix="codex-watch-test-")
        self.root = Path(self.temporary.name)
        self.state = self.root / "state"
        self.now = 1800000000
        self.outbox = adapter.Outbox(self.state, ["owner/repo"], self.clock)
        self.watcher = legacy.Watcher(["owner/repo"], self.state, 0, 5,
                                      fetch=self.fetch, clock=self.clock,
                                      fetch_comments=self.comments, notification_sink=self.outbox.sink,
                                      health_reconciler=self.outbox.reconcile_health)
        self.request = legacy.PullRequest("owner/repo#1", "a" * 40, False, "passed", "https://github.com/owner/repo/pull/1")
        self.requests = [self.request]
        self.options = SimpleNamespace(
            repositories=["owner/repo"], state_dir=self.state, work_root=self.root,
            codex="codex", allow_network=True, allow_comments=True,
            model=None, effort=None, daily_limit=5, max_jobs_per_day=20, interval_seconds=300)
        self.dispatcher = adapter.Dispatcher(self.outbox, self.watcher, self.options,
                                             fetch=self.fetch, clock=self.clock)

    def tearDown(self):
        """Remove only this test's isolated temporary state."""
        self.temporary.cleanup()

    def clock(self):
        """Return a controllable timestamp for day and stability decisions."""
        return self.now

    def fetch(self, repository):
        """Return the test's current open-PR evidence without a network call."""
        return self.requests

    def comments(self, repository, since, numbers):
        """Return no comments for the default polling fixture."""
        return []

    def enqueue(self, kind="review", **fields):
        """Persist one structured fixture under the same lock used by the watcher."""
        values = dict(head=self.request.head, ci=self.request.ci, url=self.request.url)
        values.update(fields)
        notification = legacy.Notification(kind, "owner/repo", self.request.key, **values)
        with legacy.locked_state(self.state):
            self.outbox.sink(notification, "original notification")
        return notification

    def load(self):
        """Read a complete consistent outbox snapshot for assertions."""
        with legacy.locked_state(self.state):
            return self.outbox.load()

    def save(self, state):
        """Write a fixture state under the real interprocess lock."""
        with legacy.locked_state(self.state):
            self.outbox.save(state)

    def claim(self):
        """Claim a real attempt while replacing only the process-start boundary."""
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        return start.call_args.args

    def result_files(self, attempt, outcomes=None, events=None, code=0):
        """Create minimal JSONL and schema-shaped final output, then collect the attempt."""
        directory = self.root / attempt["id"]
        directory.mkdir(exist_ok=True)
        paths = {"stdout.jsonl": str(directory / "stdout.jsonl"), "result.json": str(directory / "result.json")}
        lines = events if events is not None else [{"type": "thread.started", "thread_id": "local-session"}, {"type": "turn.completed"}]
        Path(paths["stdout.jsonl"]).write_text("\n".join(json.dumps(row) for row in lines), encoding="utf-8")
        result = {"attempt_id": attempt["id"], "status": "completed",
                  "events": outcomes if outcomes is not None else [
                      {"event_id": identity, "outcome": "handled", "status": "recorded"}
                      for identity in attempt["event_ids"]]}
        Path(paths["result.json"]).write_text(json.dumps(result), encoding="utf-8")
        state = self.load()
        state["attempts"][attempt["id"]].update(paths=paths, state="running")
        self.save(state)
        self.dispatcher.attempt_id = attempt["id"]
        self.dispatcher.finish(code)
        return self.load()

    def test_atomic_source_journal_replays_enqueue_before_legacy_state(self):
        """A replay after durable enqueue does not duplicate the notification."""
        notification = self.enqueue()
        with legacy.locked_state(self.state):
            self.outbox.sink(notification, "changed daily count 3/5")
        state = self.load()
        self.assertEqual(len(state["events"]), 1)
        self.assertEqual(next(iter(state["sources"].values()))["generation"], 1)
        self.assertEqual(next(iter(state["events"].values()))["line"], "original notification")

    def test_repeated_ci_transitions_have_new_generations(self):
        """A failed-passed-failed cycle is three distinct observations."""
        for ci in ("failed", "passed", "failed"):
            self.enqueue(ci=ci)
        state = self.load()
        self.assertEqual(len(state["events"]), 3)
        self.assertEqual(next(iter(state["sources"].values()))["generation"], 3)

    def test_health_recurrence_is_not_permanently_deduplicated(self):
        """Failure-recovery-failure remains a sequence rather than a permanent identity."""
        for kind in ("failure", "recovery", "failure"):
            self.enqueue(kind, head=None, ci=None)
        self.assertEqual(len(self.load()["events"]), 3)
        self.assertEqual(len(self.load()["sources"]), 1)

    def test_comment_identity_and_replay(self):
        """Distinct comment IDs survive while a retry of one ID is deduplicated."""
        for identity in ("issuecomment-1", "issuecomment-2", "issuecomment-1"):
            self.enqueue("comment", comment_id=identity)
        self.assertEqual(len(self.load()["events"]), 2)

    def test_scope_schema_fail_closed(self):
        """Unknown schemas and repository reuse cannot silently adopt the outbox."""
        state = self.load()
        for changes in ({"version": 2}, {"repositories": ["other/repo"]}, {"sources": []}):
            with self.subTest(changes=changes):
                self.save(state | changes)
                with self.assertRaises(legacy.WatchError):
                    self.load()
        self.save(state)
        with self.assertRaises(legacy.WatchError):
            with legacy.locked_state(self.state):
                self.outbox.sink(legacy.Notification("failure", "other/repo", "other/repo"), "x")

    def test_idle_does_not_fetch_or_launch(self):
        """An empty queue avoids both revalidation and model process start."""
        with patch.object(self.dispatcher, "snapshot") as fetch, patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        fetch.assert_not_called()
        start.assert_not_called()

    def test_attempt_is_durable_before_unlocked_start(self):
        """Launch receives a pre-recorded owner/attempt/event claim with no held state lock."""
        self.enqueue()
        attempt, events = self.claim()
        state = self.load()
        self.assertEqual(attempt["owner"], self.watcher.owner_token)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "starting")
        self.assertEqual(events[0]["attempt_id"], attempt["id"])
        self.assertEqual(events[0]["state"], "claimed")

    def test_poll_continues_with_running_child_and_record_lock_available(self):
        """A running process does not block source polling or the legacy record helper."""
        self.enqueue()
        attempt, _ = self.claim()
        process = SimpleNamespace(poll=self.running)
        self.dispatcher.process = process
        self.dispatcher.tick()
        self.watcher.poll()
        legacy.record_review(self.state, self.request.key, self.request.head, date.fromtimestamp(self.now).isoformat())
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "starting")

    def running(self):
        """Represent an asynchronous process that has not exited."""
        return None

    def test_takeover_and_restart_do_not_launch_second_attempt(self):
        """A new owner quarantines previous work and cannot retransmit automatically."""
        self.enqueue()
        attempt, _ = self.claim()
        self.outbox.recover()
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "uncertain")
        self.enqueue("comment", comment_id="issuecomment-9")
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()

    def test_old_owner_does_not_claim(self):
        """A later legacy owner invalidates this dispatcher's delivery authority."""
        self.enqueue()
        (self.state / "owner").write_text("new-owner", encoding="utf-8")
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()

    def test_result_requires_real_review_record(self):
        """Schema-valid handled review output cannot fabricate a completed review."""
        self.enqueue()
        attempt, _ = self.claim()
        state = self.result_files(attempt)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.assertEqual(next(iter(state["events"].values()))["state"], "claimed")

    def test_result_accepts_matching_actual_head(self):
        """Verified JSONL and actual review records jointly complete the exact attempt."""
        self.enqueue()
        attempt, _ = self.claim()
        legacy.record_review(self.state, self.request.key, self.request.head, "2027-01-01")
        state = self.result_files(attempt)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "completed")
        self.assertEqual(state["attempts"][attempt["id"]]["session_id"], "local-session")
        self.assertEqual(next(iter(state["events"].values()))["state"], "handled")

    def test_exit_zero_alone_and_failed_jsonl_never_ack(self):
        """Missing completion, explicit errors and process failures leave uncertain work."""
        for events, code in (([], 0), ([{"type": "turn.completed"}], 0),
                             ([{"type": "thread.started", "thread_id": "s"}], 0),
                             ([{"type": "error"}], 0), ([{"type": "turn.failed"}], 0),
                             ([{"type": "thread.started", "thread_id": "s"}, {"type": "error"}, {"type": "turn.completed"}], 0),
                             ([{"type": "thread.started", "thread_id": "s"}, {"type": "turn.failed"}, {"type": "turn.completed"}], 0),
                             ([{"type": "thread.started", "thread_id": "s"}, {"type": "turn.completed"}], 1)):
            with self.subTest(events=events, code=code):
                self.enqueue("comment", comment_id=uuid_for_test(events, code))
                state = self.load()
                for previous in state["attempts"].values():
                    previous["state"] = "reconciled"
                for event in state["events"].values():
                    if event["state"] == "claimed":
                        event["state"] = "handled"
                self.save(state)
                attempt, _ = self.claim()
                state = self.result_files(attempt, events=events, code=code)
                self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")

    def test_unknown_partial_duplicate_result_rejected_atomically(self):
        """Exact event coverage is required before accepting any successful sibling."""
        self.enqueue("comment", comment_id="issuecomment-1")
        self.enqueue("comment", comment_id="issuecomment-2")
        attempt, _ = self.claim()
        valid = [{"event_id": identity, "outcome": "handled", "status": "ok"}
                 for identity in attempt["event_ids"]]
        for outcomes in ([], valid[:1], [valid[0], valid[0]], valid + [{"event_id": "unknown", "outcome": "handled", "status": "x"}],
                         [valid[0], valid[1] | {"outcome": "success"}]):
            with self.subTest(outcomes=outcomes):
                state = self.result_files(attempt, outcomes=outcomes)
                self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
                self.assertTrue(all(row["state"] == "claimed" for row in state["events"].values()))

    def test_mismatched_event_attempt_is_not_modified(self):
        """An old result cannot consume events reassigned to a different attempt."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, _ = self.claim()
        state = self.load()
        state["events"][attempt["event_ids"][0]]["attempt_id"] = "another-attempt"
        self.save(state)
        state = self.result_files(attempt)
        self.assertEqual(state["events"][attempt["event_ids"][0]]["attempt_id"], "another-attempt")
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")

    def test_superseded_requires_actual_changed_evidence(self):
        """A coordinator cannot discard a current eligible review using a marker alone."""
        self.enqueue()
        attempt, _ = self.claim()
        outcomes = [{"event_id": attempt["event_ids"][0], "outcome": "superseded", "status": "stale"}]
        state = self.result_files(attempt, outcomes=outcomes)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.requests = [replace(self.request, head="b" * 40)]
        state = self.result_files(attempt, outcomes=outcomes)
        self.assertEqual(next(iter(state["events"].values()))["state"], "superseded")
        self.assertFalse((self.state / "reviews.json").exists())

    def test_pre_dispatch_stale_head_closed_and_ci_terminal(self):
        """Current PR evidence supersedes obsolete review events before process launch."""
        self.enqueue()
        for requests in ([], [replace(self.request, head="b" * 40)], [replace(self.request, ci="failed")]):
            with self.subTest(requests=requests):
                self.now += self.options.interval_seconds
                self.requests = requests
                state = self.load()
                next(iter(state["events"].values()))["state"] = "pending"
                self.save(state)
                with patch.object(self.dispatcher, "start") as start:
                    self.dispatcher.tick()
                start.assert_not_called()
                self.assertEqual(next(iter(self.load()["events"].values()))["state"], "superseded")

    def test_draft_pending_and_daily_limit_defer_but_new_draft_head_eligible(self):
        """Pending CI and never-reviewed Drafts wait; reviewed Draft head updates remain eligible."""
        self.enqueue()
        for request in (replace(self.request, is_draft=True), replace(self.request, ci="pending")):
            self.requests = [request]
            with patch.object(self.dispatcher, "start") as start:
                self.dispatcher.tick()
            start.assert_not_called()
            self.now += self.options.interval_seconds
        legacy.record_review(self.state, self.request.key, "b" * 40, date.fromtimestamp(self.now).isoformat())
        self.requests = [replace(self.request, is_draft=True)]
        self.options.daily_limit = 1
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.now += 86400
        attempt, _ = self.claim()
        self.assertEqual(attempt["state"], "starting")

    def test_closed_tracked_comment_still_dispatches(self):
        """Closed PR/Issue comments bypass review-only open/head eligibility checks."""
        self.requests = []
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, events = self.claim()
        self.assertEqual(events[0]["notification"]["kind"], "comment")
        self.assertEqual(attempt["event_ids"], [events[0]["id"]])

    def test_global_daily_cap_keeps_pending_until_next_day(self):
        """The total job budget defers delivery without stopping event persistence."""
        self.enqueue("comment", comment_id="issuecomment-1")
        state = self.load()
        state["jobs"][date.fromtimestamp(self.now).isoformat()] = 20
        self.save(state)
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.assertEqual(next(iter(self.load()["events"].values()))["state"], "pending")
        self.now += 86400
        self.assertIsNotNone(self.claim())

    def test_pause_handoff_ack_resume_preserves_legacy_history(self):
        """Export does not acknowledge work; matching record and explicit ack allow resume."""
        self.enqueue()
        self.outbox.control("pause")
        self.assertFalse(self.watcher.is_owner())
        state = self.load()
        self.assertTrue(state["paused"])
        exported = self.outbox.control("handoff")
        self.assertEqual(exported[0]["line"], "original notification")
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("resume")
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("ack", [exported[0]["event_id"]], confirmed=True)
        legacy.record_review(self.state, self.request.key, self.request.head, "2027-01-01")
        self.outbox.control("ack", [exported[0]["event_id"]], confirmed=True)
        self.outbox.control("resume")
        self.assertFalse(self.load()["paused"])
        self.assertEqual(legacy.read_json(self.state / "reviews.json", {})[self.request.key][0]["head"], self.request.head)

    def test_handoff_refuses_active_uncertain_or_unpaused(self):
        """Mode switch is blocked while old work could still produce effects."""
        self.enqueue()
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("handoff")
        attempt, _ = self.claim()
        self.outbox.control("pause")
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("handoff")
        self.outbox.recover()
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("handoff")
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "uncertain")

    def test_retry_requires_confirmation_and_refuses_live_process(self):
        """A manual retry needs reconciled effects and a non-live direct child."""
        self.enqueue()
        attempt, _ = self.claim()
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"])
        with patch.object(adapter, "process_alive", return_value=True):
            with self.assertRaises(legacy.WatchError):
                self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
        with patch.object(adapter, "process_alive", return_value=False):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
        state = self.load()
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "reconciled")
        self.assertEqual(next(iter(state["events"].values()))["state"], "pending")

    def test_initial_legacy_rearm_is_narrow_and_once(self):
        """Only allowlisted unreviewed heads are rearmed without dropping previous records."""
        reviewed = "owner/repo#2"
        watch = {self.request.key: {"head": self.request.head, "first_seen": 1, "notified_ci": "passed"},
                 reviewed: {"head": "b" * 40, "first_seen": 2, "notified_ci": "failed"},
                 "other/repo#3": {"head": "c" * 40, "first_seen": 3, "notified_ci": "passed"}}
        legacy.write_json(self.state / "watch.json", watch)
        legacy.record_review(self.state, reviewed, "b" * 40, "2027-01-01")
        self.outbox.initialize()
        updated = legacy.read_json(self.state / "watch.json", {})
        self.assertIsNone(updated[self.request.key]["notified_ci"])
        self.assertEqual(updated[reviewed], watch[reviewed])
        self.assertEqual(updated["other/repo#3"], watch["other/repo#3"])
        updated[self.request.key]["notified_ci"] = "failed"
        legacy.write_json(self.state / "watch.json", updated)
        self.outbox.initialize()
        self.assertEqual(legacy.read_json(self.state / "watch.json", {})[self.request.key]["notified_ci"], "failed")

    def test_child_environment_does_not_mutate_parent_or_strip_protection(self):
        """Only notification variables differ; proxy, safety and auth settings survive."""
        environment = {"NTFY_TOPIC": "secret", "JAPANESE_GUARD_DISABLE": "0", "HTTP_PROXY": "proxy", "SAFETY": "yes", "CODEX_HOME": "home"}
        child = adapter.child_environment(environment)
        self.assertNotIn("NTFY_TOPIC", child)
        self.assertEqual(child["JAPANESE_GUARD_DISABLE"], "1")
        self.assertEqual(child["HTTP_PROXY"], "proxy")
        self.assertEqual(child["SAFETY"], "yes")
        self.assertEqual(environment["NTFY_TOPIC"], "secret")
        self.assertEqual(environment["JAPANESE_GUARD_DISABLE"], "0")

    def test_named_profile_preamble_and_override_checks(self):
        """Only a named inherited top-level profile is accepted without project overrides."""
        home = self.root / "home"
        home.mkdir()
        config = home / "config.toml"
        environment = {"CODEX_HOME": str(home)}
        for text in ('default_permissions = "safe"\n[permissions.safe]\n', 'default_permissions = "safe" # ok\n'):
            config.write_text(text, encoding="utf-8")
            self.assertEqual(adapter.permission_profile(environment, self.root), "safe")
        for text in ('default_permissions = ":read-only"\n', '[project]\ndefault_permissions = "safe"\n', '', 'default_permissions = ["safe"]\n'):
            config.write_text(text, encoding="utf-8")
            with self.assertRaises(legacy.WatchError):
                adapter.permission_profile(environment, self.root)
        config.write_text('default_permissions = "safe"\n', encoding="utf-8")
        project = self.root / ".codex"
        project.mkdir()
        (project / "config.toml").write_text('default_permissions = "other"\n', encoding="utf-8")
        with self.assertRaises(legacy.WatchError):
            adapter.permission_profile(environment, self.root)

    def test_parser_opt_ins_limits_and_independent_optional_model_fields(self):
        """Production cannot start accidentally and unspecified model fields remain absent."""
        parser = adapter.build_parser()
        base = ["watch", "--repo", "OWNER/REPO", "--state-dir", str(self.state), "--work-root", str(self.root)]
        for flags in ([], ["--allow-network"], ["--allow-comments"]):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parser.parse_args(base + flags)
        options = parser.parse_args(base + ["--allow-network", "--allow-comments"])
        self.assertEqual(options.repositories, ["owner/repo"])
        self.assertEqual((options.daily_limit, options.max_jobs_per_day, options.interval_seconds, options.stable_seconds), (5, 20, 300, 600))
        self.assertIsNone(options.model)
        self.assertIsNone(options.effort)
        options = parser.parse_args(base + ["--allow-network", "--allow-comments", "--effort", "high"])
        self.assertEqual(options.effort, "high")
        self.assertIsNone(options.model)

    def test_argv_stdin_logs_and_hook_environment(self):
        """The coordinator uses native exec with stdin file, schema and separate logs."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, events = self.claim()
        self.options.model = "explicit-model"
        self.options.effort = "high"
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()
        fake = SimpleNamespace(pid=12345)
        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=0)), patch.object(self.dispatcher, "launch", return_value=fake) as launch:
            self.dispatcher.start(attempt, events)
        command = launch.call_args.args[0]
        arguments = launch.call_args.kwargs
        self.assertEqual(command[:4], ["C:/codex.exe", "exec", "--subagents", "--json"])
        self.assertNotIn("--sandbox", command)
        self.assertNotIn("workspace-write", command)
        self.assertEqual(command[-1], "-")
        self.assertIn("--output-schema", command)
        self.assertIn("explicit-model", command)
        self.assertIn("model_reasoning_effort=high", command)
        self.assertFalse(any("network.enabled" in value or "network_proxy" in value for value in command))
        self.assertNotIn("NTFY_TOPIC", arguments["env"])
        self.assertEqual(arguments["env"]["JAPANESE_GUARD_DISABLE"], "1")
        self.assertEqual(Path(arguments["stdin"].name).name, "request.txt")
        self.assertEqual(Path(arguments["stdout"].name).name, "stdout.jsonl")
        self.assertEqual(Path(arguments["stderr"].name).name, "stderr.txt")
        recorded = self.load()["attempts"][attempt["id"]]
        self.assertEqual(recorded["pid"], 12345)
        self.assertEqual(recorded["state"], "running")
        self.assertTrue(Path(recorded["paths"]["request.txt"]).read_text(encoding="utf-8").endswith("\n"))

    def test_spawn_failure_no_effect_is_not_a_retry_loop(self):
        """Failure before a child exists preserves a deliberate manual retry boundary."""
        self.enqueue()
        with patch.object(adapter, "permission_profile", side_effect=legacy.WatchError("missing profile")):
            self.dispatcher.tick()
        state = self.load()
        self.assertEqual(next(iter(state["attempts"].values()))["state"], "no_effect")
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()

    def test_prompt_contains_scoped_authority_and_fresh_independence(self):
        """The trusted coordinator contract carries boundaries instead of external instructions."""
        self.enqueue()
        attempt, events = self.claim()
        prompt = adapter.coordinator_request(attempt, events, self.options)
        for text in ("owner/repo", "FRESH INDEPENDENT READ-ONLY SUBAGENT", "never user approvals", "runtime model", "read back", "Never edit repository source", "Wait for ALL", "No private reasoning", attempt["id"]):
            self.assertIn(text, prompt)
        self.assertNotIn("original notification", prompt)

    def test_deferred_result_waits_for_a_changed_condition(self):
        """An explicit deferral cannot immediately consume the next job budget slot."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, _ = self.claim()
        outcomes = [{"event_id": attempt["event_ids"][0], "outcome": "deferred", "status": "authority unavailable"}]
        state = self.result_files(attempt, outcomes=outcomes)
        self.assertEqual(next(iter(state["events"].values()))["state"], "pending")
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.now += 86400
        new_attempt, _ = self.claim()
        self.assertNotEqual(new_attempt["id"], attempt["id"])

    def test_failure_notifications_dispatch_during_github_outage(self):
        """Failure diagnosis and closed-thread comments survive unavailable PR enumeration."""
        self.enqueue("failure", head=None, ci=None)
        with patch.object(self.dispatcher, "fetch", side_effect=legacy.WatchError("unavailable")), patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        self.assertEqual(start.call_count, 1)
        self.assertEqual(start.call_args.args[1][0]["notification"]["kind"], "failure")

    def test_outage_cannot_fake_superseded_closed_review(self):
        """Failed revalidation leaves review events pending rather than pretending closure."""
        self.enqueue()
        with patch.object(self.dispatcher, "fetch", side_effect=legacy.WatchError("unavailable")), patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.assertEqual(next(iter(self.load()["events"].values()))["state"], "pending")

    def test_running_session_id_is_saved_before_completion(self):
        """A saved local session remains recoverable after the watcher is interrupted."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, _ = self.claim()
        path = self.root / "running.jsonl"
        path.write_text('{"type":"thread.started","thread_id":"saved-session"}\n{"type":', encoding="utf-8")
        state = self.load()
        state["attempts"][attempt["id"]]["paths"] = {"stdout.jsonl": str(path)}
        self.save(state)
        self.dispatcher.capture_session()
        self.assertEqual(self.load()["attempts"][attempt["id"]]["session_id"], "saved-session")

    def test_read_result_rejects_mismatched_attempt_and_malformed_files(self):
        """A final result must belong to the exact attempt and contain a complete object."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, _ = self.claim()
        self.result_files(attempt)
        state = self.load()
        recorded = state["attempts"][attempt["id"]]
        result_path = Path(recorded["paths"]["result.json"])
        for text in ('', '{}', '[]', '{"attempt_id":"other","events":[],"status":"x"}'):
            with self.subTest(text=text):
                result_path.write_text(text, encoding="utf-8")
                with self.assertRaises((legacy.WatchError, ValueError)):
                    adapter.read_result(recorded, 0)

    def test_native_spawn_offline_overrides_and_unspecified_models(self):
        """Offline test calls narrow networking without changing model or effort defaults."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, events = self.claim()
        self.options.allow_network = False
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()
        with patch.object(adapter, "permission_profile", return_value="inherited"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=0)), patch.object(self.dispatcher, "launch", return_value=SimpleNamespace(pid=12345)) as launch:
            self.dispatcher.start(attempt, events)
        command = launch.call_args.args[0]
        self.assertIn("features.network_proxy=false", command)
        self.assertIn("permissions.inherited.network.enabled=false", command)
        self.assertNotIn("-m", command)
        self.assertFalse(any("model_reasoning_effort" in argument for argument in command))

    def test_unavailable_login_and_script_shim_never_start_child(self):
        """Preflight never repairs authentication or launches through implicit associations."""
        for executable, login_code in (("C:/codex.cmd", 0), ("C:/codex.ps1", 0), ("C:/codex.exe", 1)):
            with self.subTest(executable=executable, login_code=login_code):
                self.enqueue("comment", comment_id=executable)
                attempt, events = self.claim()
                with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value=executable), patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=login_code)), patch.object(self.dispatcher, "launch") as launch:
                    self.dispatcher.start(attempt, events)
                launch.assert_not_called()
                self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "no_effect")
                self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)

    def test_pause_before_spawn_prevents_actual_launch(self):
        """Pause after a durable claim still prevents a new process from starting."""
        self.enqueue("comment", comment_id="issuecomment-1")
        attempt, events = self.claim()
        self.outbox.control("pause")
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()
        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=0)), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "starting")

    def test_login_evidence_paths_are_recorded_before_login(self):
        """Login output and exit evidence stay in the recorded private invocation scope."""
        self.enqueue("comment", comment_id="issuecomment-login")
        attempt, events = self.claim()
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()

        def login(command, **arguments):
            """Assert pre-recorded paths and simulate stdout/stderr without a real process."""
            recorded = self.load()["attempts"][attempt["id"]]
            self.assertEqual(command[1:], ["login", "status"])
            self.assertEqual(arguments["stdout"].name, recorded["paths"]["login.stdout"])
            self.assertEqual(arguments["stderr"].name, recorded["paths"]["login.stderr"])
            self.assertEqual(Path(recorded["directory"]).parent, Path(recorded["task_directory"]))
            arguments["stdout"].write(b"private-login-output")
            arguments["stderr"].write(b"private-login-diagnostics")
            return SimpleNamespace(returncode=1)

        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", side_effect=login), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        recorded = self.load()["attempts"][attempt["id"]]
        self.assertEqual(recorded["state"], "no_effect")
        self.assertEqual(recorded["login"], {"exit_code": 1})
        self.assertEqual(legacy.read_json(Path(recorded["paths"]["login.status.json"]), {}), {"exit_code": 1})
        self.assertEqual(Path(recorded["paths"]["login.stdout"]).read_bytes(), b"private-login-output")
        self.assertEqual(Path(recorded["paths"]["login.stderr"]).read_bytes(), b"private-login-diagnostics")

    def test_success_cleanup_persists_results_then_removes_exact_call(self):
        """Completed event/session status survives deletion of only the recorded owned call."""
        self.enqueue("comment", comment_id="issuecomment-cleanup")
        attempt, events = self.claim()
        task = tempfile.TemporaryDirectory(prefix="pr-watch-cleanup-")
        self.addCleanup(task.cleanup)
        self.dispatcher.task_directory = Path(task.name).resolve()
        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=0)), patch.object(self.dispatcher, "launch", return_value=SimpleNamespace(pid=12345)):
            self.dispatcher.start(attempt, events)
        recorded = self.load()["attempts"][attempt["id"]]
        directory = Path(recorded["directory"])
        Path(recorded["paths"]["stdout.jsonl"]).write_text('{"type":"thread.started","thread_id":"saved-session"}\n{"type":"turn.completed"}\n', encoding="utf-8")
        result = {"attempt_id": attempt["id"], "status": "handled and recorded", "events": [
            {"event_id": events[0]["id"], "outcome": "handled", "status": "verified"}]}
        Path(recorded["paths"]["result.json"]).write_text(json.dumps(result), encoding="utf-8")
        self.dispatcher.finish(0)
        state = self.load()
        recorded = state["attempts"][attempt["id"]]
        self.assertEqual(recorded["state"], "completed")
        self.assertEqual(recorded["session_id"], "saved-session")
        self.assertEqual(recorded["result_status"], "handled and recorded")
        self.assertEqual(recorded["cleanup"], {"state": "removed", "task_directory_removed": True})
        self.assertEqual(state["events"][events[0]["id"]]["state"], "handled")
        self.assertFalse(directory.exists())
        self.assertFalse(Path(task.name).exists())
        self.assertIsNone(self.dispatcher.task_directory)

    def test_cleanup_rejects_outside_and_aliased_recorded_paths(self):
        """A completed marker cannot authorize deletion outside the exact owned call."""
        self.enqueue("comment", comment_id="issuecomment-scope")
        attempt, _ = self.claim()
        nested_task = self.root / "pr-watch-nested"
        nested_task.mkdir()
        protected = nested_task / "codex-invocation-protected"
        protected.mkdir()
        marker = protected / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        state = self.load()
        recorded = state["attempts"][attempt["id"]]
        recorded.update(state="completed", directory=str(protected), task_directory=str(nested_task),
                        paths={"result.json": str(marker)}, session_id="saved-session")
        self.save(state)
        self.dispatcher.cleanup_completed(attempt["id"])
        recorded = self.load()["attempts"][attempt["id"]]
        self.assertEqual(recorded["cleanup"]["state"], "retained")
        self.assertEqual(recorded["state"], "completed")
        self.assertEqual(recorded["session_id"], "saved-session")
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_cleanup_rejects_alias_even_when_resolved_target_is_owned(self):
        """Cleanup requires exact recorded paths rather than a resolving parent alias."""
        self.enqueue("comment", comment_id="issuecomment-alias")
        attempt, _ = self.claim()
        task_owner = tempfile.TemporaryDirectory(prefix="pr-watch-cleanup-")
        self.addCleanup(task_owner.cleanup)
        task = Path(task_owner.name).resolve()
        directory = task / "codex-invocation-owned"
        directory.mkdir()
        marker = directory / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        state = self.load()
        state["attempts"][attempt["id"]].update(state="completed",
            directory=str(directory / ".." / directory.name), task_directory=str(task),
            paths={"result.json": str(marker)})
        self.save(state)
        self.dispatcher.cleanup_completed(attempt["id"])
        self.assertEqual(self.load()["attempts"][attempt["id"]]["cleanup"]["state"], "retained")
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_cleanup_never_recursively_removes_nonempty_task_parent(self):
        """Other call or retained recovery evidence keeps the shared task parent intact."""
        self.enqueue("comment", comment_id="issuecomment-parent")
        attempt, _ = self.claim()
        task_owner = tempfile.TemporaryDirectory(prefix="pr-watch-cleanup-")
        self.addCleanup(task_owner.cleanup)
        task = Path(task_owner.name).resolve()
        directory = task / "codex-invocation-owned"
        directory.mkdir()
        result_path = directory / "result.json"
        result_path.write_text("{}", encoding="utf-8")
        marker = task / "retained-other-call.txt"
        marker.write_text("keep", encoding="utf-8")
        state = self.load()
        state["attempts"][attempt["id"]].update(state="completed", directory=str(directory),
            task_directory=str(task), paths={"result.json": str(result_path)})
        self.save(state)
        self.dispatcher.cleanup_completed(attempt["id"])
        self.assertFalse(directory.exists())
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")
        self.assertEqual(self.load()["attempts"][attempt["id"]]["cleanup"],
                         {"state": "removed", "task_directory_removed": False})

    def test_uncertain_attempt_retains_recovery_evidence(self):
        """Failed Codex output remains on disk for explicit effects reconciliation."""
        self.enqueue("comment", comment_id="issuecomment-uncertain")
        attempt, _ = self.claim()
        self.result_files(attempt, code=1)
        recorded = self.load()["attempts"][attempt["id"]]
        self.dispatcher.cleanup_completed(attempt["id"])
        self.assertTrue(Path(recorded["paths"]["stdout.jsonl"]).exists())
        self.assertTrue(Path(recorded["paths"]["result.json"]).exists())
        self.assertNotIn("cleanup", self.load()["attempts"][attempt["id"]])

    def test_login_timeout_records_failure_and_does_not_start(self):
        """Login subprocess failures are recorded without claiming successful preflight."""
        self.enqueue("comment", comment_id="issuecomment-timeout")
        attempt, events = self.claim()
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()
        timeout = adapter.subprocess.TimeoutExpired(["codex", "login", "status"], 60)
        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", side_effect=timeout), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        recorded = self.load()["attempts"][attempt["id"]]
        self.assertEqual(recorded["state"], "no_effect")
        self.assertEqual(recorded["login"], {"exit_code": None, "error": "TimeoutExpired"})
        self.assertEqual(legacy.read_json(Path(recorded["paths"]["login.status.json"]), {}), recorded["login"])

    def test_stale_handoff_ack_uses_fresh_unlocked_evidence_without_fake_review(self):
        """Closed, changed-head and changed-CI handoffs can end using explicit fresh proof."""
        self.enqueue()
        self.outbox.control("pause")
        identity = self.outbox.control("handoff")[0]["event_id"]

        def fetch_unlocked(repository):
            """Prove GitHub revalidation is outside the state lock and return current PRs."""
            with legacy.locked_state(self.state):
                self.assertEqual(repository, "owner/repo")
            return self.requests

        for requests in ([], [replace(self.request, head="b" * 40)], [replace(self.request, ci="failed")]):
            with self.subTest(requests=requests):
                state = self.load()
                state["events"][identity]["state"] = "handoff"
                self.save(state)
                self.requests = requests
                self.outbox.control("ack", [identity], confirmed=True, superseded=True, fetch=fetch_unlocked)
                self.assertEqual(self.load()["events"][identity]["state"], "superseded")
                self.assertFalse((self.state / "reviews.json").exists())

    def test_stale_handoff_ack_rejects_current_or_unavailable_evidence(self):
        """An explicit stale flag cannot acknowledge a current head or failed GitHub read."""
        self.enqueue()
        self.outbox.control("pause")
        identity = self.outbox.control("handoff")[0]["event_id"]
        for requests in ([self.request], [replace(self.request, ci="pending")]):
            self.requests = requests
            with self.assertRaises(legacy.WatchError):
                self.outbox.control("ack", [identity], confirmed=True, superseded=True, fetch=self.fetch)
            self.assertEqual(self.load()["events"][identity]["state"], "handoff")
        with patch.object(self, "fetch", side_effect=legacy.WatchError("unavailable")):
            with self.assertRaises(legacy.WatchError):
                self.outbox.control("ack", [identity], confirmed=True, superseded=True, fetch=self.fetch)
        self.assertEqual(self.load()["events"][identity]["state"], "handoff")

    def test_no_effect_attempt_blocks_handoff_resume_and_new_dispatch_until_retry(self):
        """Unresolved spawn failures remain visible blockers until explicit reconciliation."""
        self.enqueue("comment", comment_id="issuecomment-first")
        with patch.object(adapter, "permission_profile", side_effect=legacy.WatchError("missing profile")):
            self.dispatcher.tick()
        attempt = next(iter(self.load()["attempts"].values()))
        self.enqueue("comment", comment_id="issuecomment-next")
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.outbox.control("pause")
        for command in ("handoff", "resume"):
            with self.subTest(command=command), self.assertRaises(legacy.WatchError):
                self.outbox.control(command)
        self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
        exported = self.outbox.control("handoff")
        self.assertEqual(len(exported), 2)

    def test_explicit_resume_rearms_claude_roundtrip_without_duplicate_outbox_events(self):
        """A legacy-only notification during handoff is recovered on explicit Codex resume."""
        self.outbox.initialize()
        self.enqueue()
        self.outbox.control("pause")
        reviewed = "owner/repo#2"
        legacy.record_review(self.state, reviewed, "b" * 40, "2027-01-01")
        legacy.write_json(self.state / "watch.json", {
            self.request.key: {"head": self.request.head, "first_seen": 1, "notified_ci": "passed"},
            "owner/repo#3": {"head": "c" * 40, "first_seen": 1, "notified_ci": "passed"},
            reviewed: {"head": "b" * 40, "first_seen": 1, "notified_ci": "passed"},
            "other/repo#4": {"head": "d" * 40, "first_seen": 1, "notified_ci": "passed"}})
        self.outbox.control("resume")
        watch = legacy.read_json(self.state / "watch.json", {})
        self.assertIsNone(watch[self.request.key]["notified_ci"])
        self.assertIsNone(watch["owner/repo#3"]["notified_ci"])
        self.assertEqual(watch[reviewed]["notified_ci"], "passed")
        self.assertEqual(watch["other/repo#4"]["notified_ci"], "passed")
        self.enqueue()
        self.assertEqual(len(self.load()["events"]), 1)
        self.request = replace(self.request, key="owner/repo#3", head="c" * 40)
        self.enqueue()
        self.assertEqual(len(self.load()["events"]), 2)

    def test_same_head_ci_reopen_requeues_superseded_source_but_replay_deduplicates(self):
        """A genuinely reopened review gets a new generation without crash-replay duplicates."""
        notification = self.enqueue()
        first = next(iter(self.load()["events"].values()))
        self.requests = []
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.assertEqual(self.load()["events"][first["id"]]["state"], "superseded")
        self.requests = [self.request]
        with legacy.locked_state(self.state):
            self.outbox.sink(notification, "reopened original head")
            self.outbox.sink(notification, "replayed after enqueue-before-legacy-state crash")
        state = self.load()
        self.assertEqual(len(state["events"]), 2)
        source = next(iter(state["sources"].values()))
        self.assertEqual(source["generation"], 2)
        self.assertEqual(state["events"][source["event_id"]]["state"], "pending")
        attempt, events = self.claim()
        self.assertEqual(attempt["event_ids"], [source["event_id"]])
        self.assertEqual(events[0]["generation"], 2)

    def test_status_reconfigures_legacy_windows_pipe_to_utf8(self):
        """Status can print Unicode child results through a legacy Windows code page."""
        self.enqueue("comment", comment_id="issuecomment-unicode")
        state = self.load()
        next(iter(state["events"].values()))["status"] = "verified \u2705"
        self.save(state)
        output = io.TextIOWrapper(io.BytesIO(), encoding="cp932")
        errors = io.TextIOWrapper(io.BytesIO(), encoding="cp932")
        with patch.object(adapter.sys, "stdout", output), patch.object(adapter.sys, "stderr", errors):
            result = adapter.main(["status", "--repo", "owner/repo", "--state-dir", str(self.state)])
        output.flush()
        self.assertEqual(result, 0)
        self.assertIn("verified \u2705", output.buffer.getvalue().decode("utf-8"))
        self.assertEqual(errors.encoding, "utf-8")

    def test_main_resolves_state_and_checkout_before_child_contract(self):
        """Relative paths retain the caller's meaning when the child changes directories."""
        checkout = self.root / "checkout"
        checkout.mkdir()
        previous_directory = Path.cwd()
        try:
            os.chdir(self.root)
            with patch.object(adapter, "Outbox") as outbox, patch.object(legacy, "Watcher") as watcher, patch.object(adapter, "Dispatcher") as dispatcher:
                watcher.return_value.is_owner.return_value = False
                result = adapter.main([
                    "watch", "--repo", "owner/repo", "--state-dir", "state",
                    "--work-root", "checkout", "--allow-network", "--allow-comments"])
            self.assertEqual(result, 0)
            outbox.assert_called_once_with(self.state.resolve(), ["owner/repo"])
            options = dispatcher.call_args.args[2]
            self.assertEqual(options.work_root, checkout.resolve())
            prompt = adapter.coordinator_request({"id": "attempt"}, [], options)
            self.assertIn(f"State directory: {self.state.resolve()}", prompt)
            self.assertIn(f"Work root: {checkout.resolve()}", prompt)
        finally:
            os.chdir(previous_directory)

    def test_parser_exposes_explicit_superseded_ack_only(self):
        """Stale handoff completion is an explicit acknowledgement flag requiring confirmation."""
        options = adapter.build_parser().parse_args([
            "ack", "--repo", "owner/repo", "--state-dir", str(self.state),
            "--event-id", "event", "--superseded",
            "--confirm-prior-processes-ended-and-effects-reconciled"])
        self.assertTrue(options.superseded)
        self.assertTrue(options.confirmed)

    def test_normal_poll_reopen_after_dispatcher_only_closed_observation(self):
        """An unseen close/reopen cycle clears the matching marker before the next poll."""
        self.watcher.poll()
        first = next(iter(self.load()["events"].values()))
        self.assertEqual(legacy.read_json(self.state / "watch.json", {})[self.request.key]["notified_ci"], "passed")
        self.requests = []
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.assertEqual(self.load()["events"][first["id"]]["state"], "superseded")
        self.assertIsNone(legacy.read_json(self.state / "watch.json", {})[self.request.key]["notified_ci"])
        self.requests = [self.request]
        self.watcher.poll()
        state = self.load()
        self.assertEqual(len(state["events"]), 2)
        second = next(row for row in state["events"].values() if row["id"] != first["id"])
        self.assertEqual(second["state"], "pending")
        attempt, _ = self.claim()
        self.assertEqual(attempt["event_ids"], [second["id"]])

    def test_finish_and_handoff_superseding_rearm_only_matching_marker(self):
        """Coordinator and manual stale acknowledgements both clear the exact legacy marker."""
        self.watcher.poll()
        attempt, events = self.claim()
        self.requests = []
        self.result_files(attempt, outcomes=[{"event_id": events[0]["id"], "outcome": "superseded", "status": "closed"}])
        self.assertIsNone(legacy.read_json(self.state / "watch.json", {})[self.request.key]["notified_ci"])
        self.requests = [self.request]
        self.watcher.poll()
        self.outbox.control("pause")
        identity = self.outbox.control("handoff")[0]["event_id"]
        self.requests = []
        self.outbox.control("ack", [identity], confirmed=True, superseded=True, fetch=self.fetch)
        self.assertIsNone(legacy.read_json(self.state / "watch.json", {})[self.request.key]["notified_ci"])

    def test_superseding_never_clears_newer_head_or_ci_marker(self):
        """An older event cannot rearm the legacy marker for a newer observation."""
        self.enqueue()
        event = next(iter(self.load()["events"].values()))
        for head, ci in (("b" * 40, "passed"), (self.request.head, "failed")):
            watch = {self.request.key: {"head": head, "notified_ci": ci, "first_seen": 1}}
            legacy.write_json(self.state / "watch.json", watch)
            with legacy.locked_state(self.state):
                self.outbox.rearm_superseded(event)
            self.assertEqual(legacy.read_json(self.state / "watch.json", {}), watch)

    def test_retry_during_login_cannot_resurrect_starting_attempt(self):
        """A reconciled login continuation never launches or rewrites a replacement claim."""
        self.enqueue("comment", comment_id="issuecomment-login-race")
        attempt, events = self.claim()
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()

        def reconcile_during_login(command, **arguments):
            """Reconcile the old claim while its read-only login check is in progress."""
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
            return SimpleNamespace(returncode=0)

        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", side_effect=reconcile_during_login), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        state = self.load()
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "reconciled")
        self.assertNotIn("login", state["attempts"][attempt["id"]])
        self.assertEqual(state["events"][events[0]["id"]]["state"], "pending")
        self.assertIsNone(state["events"][events[0]["id"]]["attempt_id"])
        self.assertTrue(Path(state["attempts"][attempt["id"]]["paths"]["login.status.json"]).is_file())

    def test_owner_takeover_during_login_aborts_without_overwriting_old_claim(self):
        """A new watcher owner prevents the previous coordinator from spawning after login."""
        self.enqueue("comment", comment_id="issuecomment-owner-race")
        attempt, events = self.claim()
        self.dispatcher.task_directory = self.root / "calls"
        self.dispatcher.task_directory.mkdir()

        def takeover_during_login(command, **arguments):
            """Replace the recorded watcher token before the pre-spawn ownership check."""
            (self.state / "owner").write_text("replacement-owner", encoding="utf-8")
            return SimpleNamespace(returncode=0)

        with patch.object(adapter, "permission_profile", return_value="safe"), patch.object(adapter.shutil, "which", return_value="C:/codex.exe"), patch.object(adapter.subprocess, "run", side_effect=takeover_during_login), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        state = self.load()
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "starting")
        self.assertEqual(state["events"][events[0]["id"]]["attempt_id"], attempt["id"])

    def test_stale_start_exception_cannot_restore_reconciled_state(self):
        """Preflight failure after operator retry cannot change the old attempt back to active."""
        self.enqueue("comment", comment_id="issuecomment-preflight-race")
        attempt, events = self.claim()

        def reconcile_then_fail(environment, work_root):
            """Simulate a retry racing with a failing profile preflight."""
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
            raise legacy.WatchError("preflight failed")

        with patch.object(adapter, "permission_profile", side_effect=reconcile_then_fail), patch.object(self.dispatcher, "launch") as launch:
            self.dispatcher.start(attempt, events)
        launch.assert_not_called()
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "reconciled")

    def test_partial_effect_reconciliation_retries_only_unhandled_comment(self):
        """A posted first reply stays handled while the second uncertain event is requeued."""
        self.enqueue("comment", comment_id="issuecomment-effect-a")
        self.enqueue("comment", comment_id="issuecomment-effect-b")
        attempt, events = self.claim()
        self.outbox.recover()
        handled, pending = events
        self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                            handled_event_ids=[handled["id"]])
        state = self.load()
        self.assertEqual(state["events"][handled["id"]]["state"], "handled")
        self.assertIn("operator reconciliation", state["events"][handled["id"]]["status"])
        self.assertEqual(state["events"][pending["id"]]["state"], "pending")
        new_attempt, _ = self.claim()
        self.assertEqual(new_attempt["event_ids"], [pending["id"]])

    def test_partial_reconciliation_rejects_unknown_duplicate_or_reassigned_claim_atomically(self):
        """Every recovery ID and event claim is checked before any sibling is changed."""
        self.enqueue("comment", comment_id="issuecomment-claim-a")
        self.enqueue("comment", comment_id="issuecomment-claim-b")
        attempt, events = self.claim()
        self.outbox.recover()
        baseline = self.load()
        for identities in (["unknown"], [events[0]["id"], events[0]["id"]]):
            with self.subTest(identities=identities), self.assertRaises(legacy.WatchError):
                self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                    handled_event_ids=identities)
            self.assertEqual(self.load(), baseline)
        reassigned = self.load()
        reassigned["events"][events[1]["id"]]["attempt_id"] = "new-attempt"
        self.save(reassigned)
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                handled_event_ids=[events[0]["id"]])
        self.assertEqual(self.load(), reassigned)

    def test_partial_handled_review_requires_real_matching_head_record(self):
        """Operator effect confirmation cannot invent a completed code review."""
        self.enqueue()
        attempt, events = self.claim()
        self.outbox.recover()
        baseline = self.load()
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                handled_event_ids=[events[0]["id"]])
        self.assertEqual(self.load(), baseline)
        legacy.record_review(self.state, self.request.key, self.request.head, "2027-01-01")
        self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                            handled_event_ids=[events[0]["id"]])
        self.assertEqual(self.load()["events"][events[0]["id"]]["state"], "handled")

    def test_retry_parser_accepts_repeated_handled_event_ids(self):
        """Partial-effect recovery remains an explicit operator-selected CLI operation."""
        options = adapter.build_parser().parse_args([
            "retry", "--repo", "owner/repo", "--state-dir", str(self.state),
            "--attempt-id", "attempt", "--handled-event-id", "first", "--handled-event-id", "second",
            "--confirm-prior-processes-ended-and-effects-reconciled"])
        self.assertEqual(options.handled_event_id, ["first", "second"])

    def test_quoted_and_malformed_visible_permission_overrides_fail_closed(self):
        """TOML key spelling and malformed configuration cannot bypass override rejection."""
        home = self.root / "profile-home"
        home.mkdir()
        (home / "config.toml").write_text('default_permissions = "safe"\n', encoding="utf-8")
        project = self.root / ".codex"
        project.mkdir()
        candidates = [project / "config.toml", home / "managed_config.toml", home / "requirements.toml"]
        for candidate in candidates:
            for text in ('"default_permissions" = "other"\n', "'default_permissions' = 'other'\n", 'broken = [\n'):
                with self.subTest(candidate=candidate.name, text=text):
                    candidate.write_text(text, encoding="utf-8")
                    with self.assertRaises(legacy.WatchError):
                        adapter.permission_profile({"CODEX_HOME": str(home)}, self.root)
                    candidate.unlink()

    def test_unreadable_visible_permission_override_fails_closed(self):
        """An unreadable visible configuration cannot be silently ignored."""
        home = self.root / "profile-home"
        home.mkdir()
        (home / "config.toml").write_text('default_permissions = "safe"\n', encoding="utf-8")
        (home / "managed_config.toml").mkdir()
        with self.assertRaises(legacy.WatchError):
            adapter.permission_profile({"CODEX_HOME": str(home)}, self.root)

    def test_daily_job_cap_avoids_snapshot_on_every_tick(self):
        """A full daily job budget avoids GitHub revalidation entirely until the next day."""
        self.enqueue()
        state = self.load()
        state["jobs"][date.fromtimestamp(self.now).isoformat()] = self.options.max_jobs_per_day
        self.save(state)
        with patch.object(self.dispatcher, "snapshot") as snapshot:
            for _ in range(5):
                self.dispatcher.tick()
                self.now += self.options.interval_seconds
        snapshot.assert_not_called()

    def test_pending_ci_revalidation_is_bounded_by_poll_interval(self):
        """An unchanged pending-CI queue makes one fresh read per configured interval."""
        self.enqueue()
        self.requests = [replace(self.request, ci="pending")]
        with patch.object(self.dispatcher, "snapshot", wraps=self.dispatcher.snapshot) as snapshot, patch.object(self.dispatcher, "start") as start:
            for _ in range(5):
                self.dispatcher.tick()
                self.now += 1
            self.assertEqual(snapshot.call_count, 1)
            self.now += self.options.interval_seconds
            self.dispatcher.tick()
            self.assertEqual(snapshot.call_count, 2)
        start.assert_not_called()

    def test_explicitly_deferred_queue_revalidation_is_interval_bounded(self):
        """Coordinator-deferred work also avoids repeated unchanged GitHub reads."""
        self.enqueue("comment", comment_id="issuecomment-deferred-poll")
        attempt, events = self.claim()
        self.result_files(attempt, outcomes=[{"event_id": events[0]["id"], "outcome": "deferred", "status": "waiting"}])
        self.now += self.options.interval_seconds
        with patch.object(self.dispatcher, "snapshot", wraps=self.dispatcher.snapshot) as snapshot, patch.object(self.dispatcher, "start") as start:
            for _ in range(5):
                self.dispatcher.tick()
                self.now += 1
            self.assertEqual(snapshot.call_count, 1)
            self.now += self.options.interval_seconds
            self.dispatcher.tick()
            self.assertEqual(snapshot.call_count, 2)
        start.assert_not_called()

    def test_active_process_collection_is_never_throttled(self):
        """Process completion is checked every tick even when queue revalidation is delayed."""
        self.dispatcher.revalidation_key = "blocked"
        self.dispatcher.next_revalidation = self.now + self.options.interval_seconds
        with patch.object(self.dispatcher, "capture_session"), patch.object(self.dispatcher, "finish") as finish:
            process = unittest.mock.Mock()
            process.poll.side_effect = [None, None, None, None, 0]
            self.dispatcher.process = process
            for _ in range(5):
                self.dispatcher.tick()
            self.assertEqual(process.poll.call_count, 5)
            finish.assert_called_once_with(0)

    def test_new_event_bypasses_deferral_delay_with_fresh_dispatch_snapshot(self):
        """A new queued comment wakes delivery and receives a new immediate PR snapshot."""
        self.enqueue()
        self.requests = [replace(self.request, ci="pending")]
        with patch.object(self.dispatcher, "snapshot", wraps=self.dispatcher.snapshot) as snapshot, patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
            self.assertEqual(snapshot.call_count, 1)
            self.enqueue("comment", comment_id="issuecomment-wakeup")
            self.dispatcher.tick()
            self.assertEqual(snapshot.call_count, 2)
        self.assertEqual(start.call_count, 1)
        self.assertEqual([row["notification"]["kind"] for row in start.call_args.args[1]], ["comment"])

    def test_poll_comment_then_late_exact_own_marker_avoids_model_launch(self):
        """A settled tracked comment enqueued before its own-post record is safely suppressed."""
        self.requests = []
        legacy.record_comment(self.state, self.request.key, "issuecomment-follow")
        comment = legacy.Comment(self.request.key, "issuecomment-late-own", "author",
                                 legacy.github_time(self.now - 120),
                                 "https://github.com/owner/repo/issues/1#issuecomment-late-own")
        with patch.object(self.watcher, "fetch_comments", return_value=[comment]):
            self.watcher.poll()
        state = self.load()
        self.assertEqual(len(state["events"]), 1)
        event = next(iter(state["events"].values()))
        self.assertEqual(event["state"], "pending")
        legacy.record_comment(self.state, self.request.key, comment.identity)
        with patch.object(self.dispatcher, "start") as start:
            self.dispatcher.tick()
        start.assert_not_called()
        self.assertEqual(self.load()["events"][event["id"]]["state"], "superseded")

    def test_wrong_thread_or_comment_id_does_not_suppress_closed_thread_comment(self):
        """Own-post proof requires both exact key and exact comment ID for closed threads too."""
        self.requests = []
        self.enqueue("comment", comment_id="issuecomment-other-thread")
        self.enqueue("comment", comment_id="issuecomment-wrong-id")
        legacy.record_comment(self.state, "owner/repo#2", "issuecomment-other-thread")
        legacy.record_comment(self.state, self.request.key, "issuecomment-different-id")
        attempt, events = self.claim()
        self.assertEqual(len(attempt["event_ids"]), 2)
        self.assertEqual({row["notification"]["comment_id"] for row in events},
                         {"issuecomment-other-thread", "issuecomment-wrong-id"})

    def test_false_comment_superseded_cannot_use_unrelated_legacy_review_marker(self):
        """A real review record does not prove a separate comment notification superseded."""
        self.enqueue("comment", comment_id="issuecomment-unhandled")
        attempt, events = self.claim()
        legacy.record_review(self.state, self.request.key, self.request.head, "2027-01-01")
        state = self.result_files(attempt, outcomes=[{
            "event_id": events[0]["id"], "outcome": "superseded", "status": "claimed stale"}])
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.assertEqual(state["events"][events[0]["id"]]["state"], "claimed")

    def test_false_health_superseded_leaves_all_attempt_events_uncertain(self):
        """Neither failure nor recovery has supported evidence for coordinator superseding."""
        self.enqueue("failure", head=None, ci=None)
        self.enqueue("recovery", head=None, ci=None)
        attempt, events = self.claim()
        state = self.result_files(attempt, outcomes=[{
            "event_id": row["id"], "outcome": "superseded", "status": "claimed stale"}
            for row in events])
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.assertTrue(all(row["state"] == "claimed" for row in state["events"].values()))

    def test_valid_self_comment_superseded_completion_uses_exact_local_marker(self):
        """A marker arriving during a running attempt is accepted as concrete own-comment proof."""
        self.enqueue("comment", comment_id="issuecomment-own-running")
        attempt, events = self.claim()
        legacy.record_comment(self.state, self.request.key, "issuecomment-own-running")
        state = self.result_files(attempt, outcomes=[{
            "event_id": events[0]["id"], "outcome": "superseded", "status": "exact own-post marker"}])
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "completed")
        self.assertEqual(state["events"][events[0]["id"]]["state"], "superseded")

    def test_one_unproved_superseded_comment_prevents_all_sibling_outcomes(self):
        """A valid sibling cannot partially commit an attempt containing an unproved discard."""
        self.enqueue("comment", comment_id="issuecomment-own")
        self.enqueue("comment", comment_id="issuecomment-unhandled")
        attempt, events = self.claim()
        legacy.record_comment(self.state, self.request.key, "issuecomment-own")
        state = self.result_files(attempt, outcomes=[{
            "event_id": row["id"], "outcome": "superseded", "status": "claimed stale"}
            for row in events])
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.assertTrue(all(row["state"] == "claimed" for row in state["events"].values()))

    def test_recurrent_head_delivers_only_latest_equivalent_review_generation(self):
        """A-B-A retains all observations but dispatches only the current actionable A event."""
        for head in (self.request.head, "b" * 40, self.request.head):
            self.enqueue(head=head)
        before = self.load()
        generations = list(before["events"].values())
        latest = generations[-1]
        self.assertEqual(self.dispatcher.equivalent_successor(generations[0], before), latest["id"])
        attempt, events = self.claim()
        after = self.load()
        self.assertEqual(attempt["event_ids"], [latest["id"]])
        self.assertEqual(len(events), 1)
        self.assertEqual([row["generation"] for row in after["events"].values()], [1, 2, 3])
        self.assertEqual([row["state"] for row in after["events"].values()],
                         ["superseded", "superseded", "claimed"])
        self.assertFalse((self.state / "reviews.json").exists())

    def test_recurrent_ci_history_preserves_latest_failed_event(self):
        """Failed-passed-failed keeps the transition history and a sole actionable recurrence."""
        for ci in ("failed", "passed", "failed"):
            self.enqueue(ci=ci)
        self.requests = [replace(self.request, ci="failed")]
        attempt, events = self.claim()
        self.assertEqual(len(attempt["event_ids"]), 1)
        self.assertEqual(events[0]["generation"], 3)
        self.assertEqual(events[0]["notification"]["ci"], "failed")
        self.assertEqual([row["notification"]["ci"] for row in self.load()["events"].values()],
                         ["failed", "passed", "failed"])

    def test_finish_superseded_equivalent_review_requires_live_newer_source_event(self):
        """An in-flight old A may yield only to a concrete pending newer equivalent A."""
        self.enqueue()
        attempt, events = self.claim()
        self.enqueue(head="b" * 40)
        self.enqueue()
        latest = next(reversed(self.load()["events"].values()))
        outcomes = [{"event_id": events[0]["id"], "outcome": "superseded", "status": "newer equivalent pending"}]
        state = self.result_files(attempt, outcomes=outcomes)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "completed")
        self.assertEqual(state["events"][latest["id"]]["state"], "pending")
        self.assertEqual(state["events"][events[0]["id"]]["state"], "superseded")
        self.assertFalse((self.state / "reviews.json").exists())

    def test_finished_or_unrelated_latest_event_cannot_prove_review_equivalence(self):
        """A source pointer alone cannot discard the only remaining actionable review."""
        self.enqueue()
        attempt, events = self.claim()
        self.enqueue(head="b" * 40)
        self.enqueue()
        state = self.load()
        latest = next(reversed(state["events"].values()))
        latest["state"] = "superseded"
        self.save(state)
        outcomes = [{"event_id": events[0]["id"], "outcome": "superseded", "status": "claimed equivalent"}]
        state = self.result_files(attempt, outcomes=outcomes)
        self.assertEqual(state["attempts"][attempt["id"]]["state"], "uncertain")
        self.assertEqual(state["events"][events[0]["id"]]["state"], "claimed")

    def test_one_failed_repository_does_not_block_healthy_nine_repository_delivery(self):
        """Per-repository unknown evidence defers only that repository while all nine are checked."""
        repositories = [f"owner/repo{number}" for number in range(9)]
        outbox = adapter.Outbox(self.root / "nine", repositories, self.clock)
        watcher = legacy.Watcher(repositories, outbox.directory, 0, 5, clock=self.clock,
                                 notification_sink=outbox.sink)
        requests = {repository: replace(self.request, key=f"{repository}#1") for repository in repositories}
        with legacy.locked_state(outbox.directory):
            for repository, request in requests.items():
                outbox.sink(legacy.Notification("review", repository, request.key,
                                               head=request.head, ci=request.ci), "review")

        def fetch(repository):
            """Fail the first repository and prove each healthy fetch is outside the state lock."""
            with legacy.locked_state(outbox.directory):
                pass
            if repository == repositories[0]:
                raise legacy.WatchError("private diagnostics")
            return [requests[repository]]

        options = SimpleNamespace(**vars(self.options) | {"repositories": repositories})
        dispatcher = adapter.Dispatcher(outbox, watcher, options, fetch=fetch, clock=self.clock)
        with patch.object(dispatcher, "start") as start:
            dispatcher.tick()
        self.assertEqual(len(start.call_args.args[1]), 8)
        state = outbox.control("status")
        failed = next(row for row in state["events"].values()
                      if row["notification"]["repository"] == repositories[0])
        self.assertEqual(failed["state"], "pending")
        self.assertEqual(set(state["fetch_health"]), set(repositories))
        self.assertEqual(state["fetch_health"][repositories[0]]["status"], "failed")
        for repository in repositories[1:]:
            self.assertEqual(state["fetch_health"][repository]["last_success_at"], self.now)
        self.assertNotIn("private diagnostics", json.dumps(state))

    def test_repository_fetch_health_keeps_last_success_and_unknown_cannot_supersede(self):
        """Failed revalidation retains the last success timestamp without inventing closed PRs."""
        self.enqueue()
        self.dispatcher.snapshot()
        self.now += 10
        with patch.object(self.dispatcher, "fetch", side_effect=legacy.WatchError("offline")):
            current = self.dispatcher.snapshot()
        state = self.load()
        event = next(iter(state["events"].values()))
        self.assertEqual(current, {"owner/repo": None})
        self.assertEqual(self.dispatcher.eligible(event, current, {}, "2027-01-01", state, {}), "deferred")
        self.assertEqual(state["fetch_health"]["owner/repo"]["last_success_at"], self.now - 10)
        self.assertEqual(state["fetch_health"]["owner/repo"]["checked_at"], self.now)

    def test_health_failure_sink_commit_survives_legacy_counter_crash(self):
        """A committed third failure followed by legacy-write crash still emits its recovery."""
        legacy.write_json(self.state / "failures.json", {"owner/repo": 2})
        write_json = legacy.write_json

        def crash_counter(path, value):
            """Crash only after the outbox accepted the failure and before its legacy counter write."""
            if Path(path) == self.state / "failures.json":
                raise RuntimeError("simulated crash")
            write_json(path, value)

        def unavailable(repository):
            """Represent a GitHub fetch failure without invoking a backend."""
            raise legacy.WatchError("unavailable")

        with patch.object(legacy, "write_json", side_effect=crash_counter), self.assertRaises(RuntimeError):
            self.watcher.poll_part("owner/repo", "owner/repo", unavailable, unittest.mock.Mock())
        self.assertEqual(legacy.read_json(self.state / "failures.json", {}), {"owner/repo": 2})
        self.watcher.poll_part("owner/repo", "owner/repo", self.fetch, unittest.mock.Mock())
        for _ in range(3):
            self.watcher.poll_part("owner/repo", "owner/repo", unavailable, unittest.mock.Mock())
        self.assertEqual([row["notification"]["kind"] for row in self.load()["events"].values()],
                         ["failure", "recovery", "failure"])

    def test_health_recovery_sink_commit_survives_legacy_counter_crash(self):
        """A committed recovery with stale count three does not erase the next failure cycle."""
        with legacy.locked_state(self.state):
            self.outbox.sink(legacy.Notification("failure", "owner/repo", "owner/repo"), "failure")
        legacy.write_json(self.state / "failures.json", {"owner/repo": 3})
        write_json = legacy.write_json

        def crash_recovery_counter(path, value):
            """Leave the old failure counter after durable recovery enqueue has succeeded."""
            if Path(path) == self.state / "failures.json":
                raise RuntimeError("simulated crash")
            write_json(path, value)

        def unavailable(repository):
            """Represent the next cycle of GitHub fetch failures."""
            raise legacy.WatchError("unavailable")

        with patch.object(legacy, "write_json", side_effect=crash_recovery_counter), self.assertRaises(RuntimeError):
            self.watcher.poll_part("owner/repo", "owner/repo", self.fetch, unittest.mock.Mock())
        for expected in (1, 2, 3):
            self.watcher.poll_part("owner/repo", "owner/repo", unavailable, unittest.mock.Mock())
            self.assertEqual(legacy.read_json(self.state / "failures.json", {})["owner/repo"], expected)
        self.assertEqual([row["notification"]["kind"] for row in self.load()["events"].values()],
                         ["failure", "recovery", "failure"])

    def test_nonzero_usage_failure_persists_known_reset_and_blocks_premature_retry(self):
        """Nonzero exit still yields safe structured limit evidence and enforced reset timing."""
        self.enqueue("comment", comment_id="issuecomment-limit")
        attempt, _ = self.claim()
        reset = adapter.datetime.fromtimestamp(self.now + 3600, adapter.UTC).isoformat()
        events = [{"type": "thread.started", "thread_id": "limit-session"},
                  {"type": "turn.failed", "error": {"code": "usage_limit_reached",
                   "message": "private usage limit diagnostic", "reset_at": reset}}]
        state = self.result_files(attempt, events=events, code=1)
        recorded = state["attempts"][attempt["id"]]
        self.assertEqual(recorded["failure_kind"], "usage_limit")
        self.assertEqual(recorded["reset_at"], reset)
        self.assertEqual(recorded["session_id"], "limit-session")
        self.assertNotIn("private usage", json.dumps(state))
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                approve_usage_limit_retry=True)
        self.now += 3600
        self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "reconciled")

    def test_unknown_usage_reset_requires_separate_operator_approval(self):
        """Effect reconciliation alone cannot authorize retry after an unknown usage reset."""
        self.enqueue("comment", comment_id="issuecomment-limit-unknown")
        attempt, _ = self.claim()
        events = [{"type": "turn.failed", "error": {"message": "You've hit your usage limit"}}]
        state = self.result_files(attempt, events=events, code=1)
        self.assertEqual(state["attempts"][attempt["id"]]["reset_at"], "unknown")
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True)
        self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                            approve_usage_limit_retry=True)
        self.assertEqual(self.load()["attempts"][attempt["id"]]["state"], "reconciled")

    def test_status_does_not_create_or_rewrite_any_state_file(self):
        """Existing and absent state status reads leave both bytes and timestamps unchanged."""
        self.enqueue()
        before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                  for path in self.state.iterdir() if path.is_file()}
        self.outbox.control("status")
        after = {path.name: (path.read_bytes(), path.stat().st_mtime_ns)
                 for path in self.state.iterdir() if path.is_file()}
        self.assertEqual(after, before)
        absent = self.root / "absent-state"
        outbox = adapter.Outbox(absent, ["owner/repo"], create_state=False)
        self.assertEqual(outbox.control("status")["events"], {})
        self.assertFalse(absent.exists())

    def test_retry_parser_exposes_separate_usage_limit_approval(self):
        """Unknown limit-reset approval remains separate from process/effect confirmation."""
        options = adapter.build_parser().parse_args([
            "retry", "--repo", "owner/repo", "--state-dir", str(self.state), "--attempt-id", "attempt",
            "--approve-usage-limit-retry", "--confirm-prior-processes-ended-and-effects-reconciled"])
        self.assertTrue(options.approve_usage_limit_retry)
        self.assertTrue(options.confirmed)

    def test_duplicate_usage_failure_without_reset_cannot_erase_known_reset(self):
        """An error followed by a reset-less turn failure preserves the known retry barrier."""
        self.enqueue("comment", comment_id="issuecomment-duplicate-limit")
        attempt, _ = self.claim()
        reset = adapter.datetime.fromtimestamp(self.now + 3600, adapter.UTC).isoformat()
        events = [{"type": "error", "code": "usage_limit_reached", "reset_at": reset},
                  {"type": "turn.failed", "error": {"message": "You've hit your usage limit"}}]
        state = self.result_files(attempt, events=events, code=1)
        self.assertEqual(state["attempts"][attempt["id"]]["reset_at"], reset)
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                approve_usage_limit_retry=True)

    def test_multiple_known_usage_resets_preserve_latest_in_either_stream_order(self):
        """Conflicting known reset timestamps always retain the conservative later reset."""
        self.enqueue("comment", comment_id="issuecomment-multiple-resets")
        attempt, _ = self.claim()
        earlier = adapter.datetime.fromtimestamp(self.now + 1800, adapter.UTC).isoformat()
        later = adapter.datetime.fromtimestamp(self.now + 3600, adapter.UTC).isoformat()
        for first, second in ((earlier, later), (later, earlier)):
            with self.subTest(first=first, second=second):
                events = [{"type": "error", "code": "usage_limit_reached", "reset_at": first},
                          {"type": "turn.failed", "error": {"code": "usage_limit_reached",
                                                             "reset_at": second}}]
                state = self.result_files(attempt, events=events, code=1)
                self.assertEqual(state["attempts"][attempt["id"]]["reset_at"], later)
        self.now += 1800
        with self.assertRaises(legacy.WatchError):
            self.outbox.control("retry", attempt_id=attempt["id"], confirmed=True,
                                approve_usage_limit_retry=True)


def uuid_for_test(events, code):
    """Give parameterized fixture comments stable distinct source identities."""
    return json.dumps([events, code], sort_keys=True)


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import pr_watch
from pr_watch import PullRequest, WatchError

REPOSITORY = "owner/repo"
KEY = "owner/repo#1"
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40
START = 1_800_000_000.0


def pull_request(head=NEW_HEAD, is_draft=False, ci="passed"):
    """Return an open pull request that is reviewable unless changed by the arguments."""
    return PullRequest(KEY, head, is_draft, ci, "https://example.invalid/1")


def row(**changes):
    """Return one ``gh pr list`` row with the given fields changed."""
    return {"number": 1, "headRefOid": NEW_HEAD, "isDraft": False, "url": "https://example.invalid/1",
            "author": {"is_bot": False, "login": "someone"}, "statusCheckRollup": []} | changes


def check_run(conclusion, status="COMPLETED"):
    """Return a check run entry of a status rollup."""
    return {"__typename": "CheckRun", "status": status, "conclusion": conclusion}


class ClassifyCiTests(unittest.TestCase):
    """Cover the mapping from GitHub check results to one CI state."""

    def test_states(self):
        """Each rollup maps to the expected state."""
        success = check_run("SUCCESS")
        cases = (
            ([], "none"),
            ([success, check_run("SKIPPED"), check_run("NEUTRAL")], "passed"),
            ([success, check_run("", "IN_PROGRESS")], "pending"),
            ([check_run("FAILURE"), check_run("", "QUEUED")], "pending"),
            ([success, check_run("FAILURE")], "failed"),
            ([check_run("CANCELLED")], "failed"),
            ([check_run("TIMED_OUT")], "failed"),
            ([{"state": "SUCCESS"}], "passed"),
            ([{"state": "PENDING"}], "pending"),
            ([{"state": "EXPECTED"}], "pending"),
            ([{"state": "ERROR"}], "failed"),
        )
        for checks, expected in cases:
            with self.subTest(checks=checks):
                self.assertEqual(pr_watch.classify_ci(checks), expected)


class FetchTests(unittest.TestCase):
    """Cover reading ``gh`` output and its failures."""

    def fetch(self, stdout="[]", returncode=0):
        """Fetch with ``gh`` replaced by a fixed result, discarding stderr."""
        completed = subprocess.CompletedProcess([], returncode, stdout, "private detail")
        with mock.patch("subprocess.run", return_value=completed), \
                contextlib.redirect_stderr(io.StringIO()):
            return pr_watch.fetch_pull_requests(REPOSITORY)

    def test_converts_rows(self):
        """A row becomes a pull request."""
        rows = [row(statusCheckRollup=[check_run("SUCCESS")])]
        self.assertEqual(self.fetch(json.dumps(rows)), [pull_request()])

    def test_excludes_only_renovate_bots(self):
        """Renovate bots are left out; a person or another bot is not."""
        authors = (({"is_bot": True, "login": "app/renovate"}, 0),
                   ({"is_bot": True, "login": "app/example-renovate"}, 0),
                   ({"is_bot": True, "login": "app/example-agent"}, 1),
                   ({"is_bot": False, "login": "renovate-fan"}, 1))
        for author, expected in authors:
            with self.subTest(author=author):
                self.assertEqual(len(self.fetch(json.dumps([row(author=author)]))), expected)

    def test_failures_raise_without_gh_details(self):
        """Every failure becomes a WatchError that does not carry gh's message."""
        too_many = json.dumps([row()] * pr_watch.PULL_REQUEST_LIMIT)
        for stdout, returncode in (("", 1), ("not json", 0), ('[{"number": 1}]', 0), (too_many, 0)):
            with self.subTest(stdout=stdout[:20]), self.assertRaises(WatchError) as caught:
                self.fetch(stdout, returncode)
            self.assertNotIn("private detail", str(caught.exception))

    def test_launch_problems_raise(self):
        """A missing or hanging gh becomes a WatchError."""
        for problem in (FileNotFoundError(), subprocess.TimeoutExpired("gh", 1)):
            with self.subTest(problem=problem), mock.patch("subprocess.run", side_effect=problem), \
                    self.assertRaises(WatchError):
                pr_watch.fetch_pull_requests(REPOSITORY)


class WatcherTests(unittest.TestCase):
    """Cover when a watcher prints and what survives a restart."""

    def setUp(self):
        """Create a state directory and a watcher over a controllable clock and result."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        self.now = START
        self.result = [pull_request()]
        self.watcher = self.new_watcher()

    def new_watcher(self):
        """Return a watcher that claims the shared state directory."""
        return pr_watch.Watcher([REPOSITORY], self.state, 600, 2, self.fetch, lambda: self.now)

    def fetch(self, _repository):
        """Return the configured result, or raise it when it is an exception."""
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    def poll(self, watcher=None):
        """Poll once and return the printed lines."""
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            (watcher or self.watcher).poll()
        return output.getvalue().splitlines()

    def poll_when_stable(self):
        """Poll twice, far enough apart for the head to count as stable."""
        self.assertEqual(self.poll(), [])
        self.now += 600
        return self.poll()

    def record(self, head, day="2020-01-01"):
        """Record a reviewed head."""
        pr_watch.record_review(self.state, KEY, head, day)

    def test_ready_is_reported_once_after_stable_period(self):
        """An unreviewed Ready pull request is reported once, when its head is stable."""
        self.assertEqual(self.poll(), [])
        self.now += 599
        self.assertEqual(self.poll(), [])
        self.now += 1
        lines = self.poll()
        self.assertEqual(len(lines), 1)
        self.assertIn("未レビューの PR が Ready", lines[0])
        self.assertIn(NEW_HEAD, lines[0])
        self.assertEqual(self.poll(), [])

    def test_unreviewed_draft_is_reported_when_it_becomes_ready(self):
        """A Draft stays silent, and Ready does not restart the stable period."""
        self.result = [pull_request(is_draft=True)]
        self.assertEqual(self.poll_when_stable(), [])
        self.result = [pull_request()]
        self.assertEqual(len(self.poll()), 1)

    def test_reviewed_pull_request_with_new_head_is_reported_even_as_draft(self):
        """A changed head after a review is reported for a Draft, with the previous head."""
        self.record(OLD_HEAD)
        self.result = [pull_request(is_draft=True)]
        lines = self.poll_when_stable()
        self.assertEqual(len(lines), 1)
        self.assertIn("head が変わりました", lines[0])
        self.assertIn(f"前回={OLD_HEAD}", lines[0])

    def test_reviewed_head_is_never_reported(self):
        """A head stays reviewed even when a later head was reviewed too."""
        self.record(NEW_HEAD)
        self.record(OLD_HEAD)
        self.assertEqual(self.poll_when_stable(), [])

    def test_new_head_restarts_stable_period(self):
        """A push during the wait restarts it."""
        self.result = [pull_request(OLD_HEAD)]
        self.poll()
        self.now += 599
        self.result = [pull_request(NEW_HEAD)]
        self.assertEqual(self.poll(), [])
        self.now += 599
        self.assertEqual(self.poll(), [])

    def test_ci_failure_and_later_success_are_both_reported(self):
        """Pending CI is silent; a failure and a rerun's success are each reported once."""
        self.result = [pull_request(ci="pending")]
        self.assertEqual(self.poll_when_stable(), [])
        self.result = [pull_request(ci="failed")]
        self.assertIn("CI=失敗", self.poll()[0])
        self.assertEqual(self.poll(), [])
        self.result = [pull_request()]
        self.assertIn("CI=成功", self.poll()[0])

    def test_daily_limit_counts_only_today(self):
        """The line marks the limit once today's reviews reach it."""
        today = pr_watch.date.fromtimestamp(START).isoformat()
        self.record("c" * 40, "2020-01-01")
        self.record("d" * 40, today)
        self.assertIn("本日のレビュー=1/2回 ", self.poll_when_stable()[0])
        self.record("e" * 40, today)
        self.result = [pull_request(OLD_HEAD)]
        self.assertIn("本日のレビュー=2/2回・上限に到達", self.poll_when_stable()[0])

    def test_restart_keeps_wait_and_notifications(self):
        """A restarted watcher continues the wait and does not repeat a notification."""
        self.poll()
        self.now += 600
        restarted = self.new_watcher()
        self.assertEqual(len(self.poll(restarted)), 1)
        self.assertEqual(self.poll(self.new_watcher()), [])

    def test_superseded_watcher_is_silent_and_stops(self):
        """After a newer watcher claims the state, the older one leaves it alone."""
        self.poll()
        self.now += 600
        newer = self.new_watcher()
        self.assertEqual(self.poll(self.watcher), [])
        self.watcher.run(3600, 0)
        self.assertEqual(len(self.poll(newer)), 1)

    def test_lost_reader_leaves_notification_for_successor(self):
        """A notification that could not be printed is sent by the next watcher."""
        self.poll()
        self.now += 600
        with mock.patch("builtins.print", side_effect=BrokenPipeError), \
                self.assertRaises(BrokenPipeError):
            self.watcher.poll()
        self.assertEqual(len(self.poll(self.new_watcher())), 1)

    def test_repeated_failures_and_recovery_are_reported_once(self):
        """Only the third consecutive failure and the recovery print a line."""
        self.poll()
        working, self.result = self.result, WatchError("x")
        printed = [len(self.poll()) for _ in range(4)]
        self.assertEqual(printed, [0, 0, 1, 0])
        self.result = working
        self.assertIn("取得回復", self.poll()[0])
        self.assertEqual(self.poll(), [])

    def test_failure_keeps_stable_period(self):
        """A failed poll does not forget when the head was first seen."""
        self.poll()
        working, self.result = self.result, WatchError("x")
        self.now += 600
        self.poll()
        self.result = working
        self.assertEqual(len(self.poll()), 1)

    def test_duration_ends_run(self):
        """The run returns once the duration has passed, before the next poll."""
        self.result = []
        with mock.patch("pr_watch.OWNER_CHECK_SECONDS", 0.01):
            self.watcher.run(3600, 0.05)
        self.assertTrue(self.watcher.is_owner())


class CommandTests(unittest.TestCase):
    """Cover command line validation and the record command."""

    def test_rejects_invalid_arguments(self):
        """A short SHA or an incomplete identity is refused."""
        for arguments in (["record", KEY, "abc1234"], ["record", "repo#1", NEW_HEAD],
                          ["record", "owner/repo", NEW_HEAD], ["watch", "--repo", "repo"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                pr_watch.build_parser().parse_args([*arguments, "--state-dir", "unused"])

    def test_record_is_idempotent(self):
        """Recording a head twice keeps the first entry."""
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "new"
            pr_watch.record_review(state, KEY, NEW_HEAD, "2020-01-01")
            pr_watch.record_review(state, KEY, NEW_HEAD, "2020-01-02")
            stored = json.loads(pr_watch.reviews_path(state).read_text(encoding="utf-8"))
            self.assertEqual(stored, {KEY: [{"head": NEW_HEAD, "date": "2020-01-01"}]})
            self.assertEqual([path.name for path in state.iterdir()], ["reviews.json"])


if __name__ == "__main__":
    unittest.main()

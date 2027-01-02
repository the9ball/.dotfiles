import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import pr_watch
from pr_watch import Comment, PullRequest, WatchError

REPOSITORY = "owner/repo"
KEY = "owner/repo#1"
OLD_HEAD = "a" * 40
NEW_HEAD = "b" * 40
START = 1_800_000_000.0


def pull_request(head=NEW_HEAD, is_draft=False, ci="passed"):
    """Return an open pull request that is reviewable unless changed by the arguments."""
    return PullRequest(KEY, head, is_draft, ci, "https://example.invalid/1")


def comment(number=1, created=START, key=KEY, author="someone"):
    """Return a comment posted at the given time, whose identity follows its number."""
    identity = f"issuecomment-{number}"
    return Comment(key, identity, author, pr_watch.github_time(created),
                   f"https://example.invalid/{identity}")


def row(**changes):
    """Return one ``gh pr list`` row with the given fields changed."""
    return {"number": 1, "headRefOid": NEW_HEAD, "isDraft": False, "url": "https://example.invalid/1",
            "author": {"is_bot": False, "login": "someone"}, "statusCheckRollup": []} | changes


def check_run(conclusion, status="COMPLETED", name=None, started="2020-01-01T00:00:00Z"):
    """Return a check run entry of a status rollup, named after its result by default."""
    return {"__typename": "CheckRun", "workflowName": "CI", "name": name or conclusion or status,
            "status": status, "conclusion": conclusion, "startedAt": started}


def commit_status(state):
    """Return a commit status entry of a status rollup."""
    return {"__typename": "StatusContext", "context": "external", "state": state,
            "startedAt": "2020-01-01T00:00:00Z"}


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
            ([commit_status("SUCCESS")], "passed"),
            ([commit_status("PENDING")], "pending"),
            ([commit_status("EXPECTED")], "pending"),
            ([commit_status("ERROR")], "failed"),
        )
        for checks, expected in cases:
            with self.subTest(checks=checks):
                self.assertEqual(pr_watch.classify_ci(checks), expected)

    def test_possibly_truncated_checks_are_unknown(self):
        """A full page of completed checks is not judged, as later ones may be missing."""
        checks = [check_run("SUCCESS", name=str(number)) for number in range(pr_watch.CHECK_LIMIT)]
        self.assertEqual(pr_watch.classify_ci(checks[1:]), "passed")
        self.assertEqual(pr_watch.classify_ci(checks), "unknown")
        self.assertEqual(pr_watch.classify_ci([*checks[1:], check_run("", "QUEUED")]), "pending")

    def test_only_latest_run_of_a_check_counts(self):
        """An earlier run's result is ignored in either order, but a queued rerun is pending."""
        old, new = "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z"
        for earlier, later, expected in (("FAILURE", "SUCCESS", "passed"),
                                         ("SUCCESS", "FAILURE", "failed")):
            checks = [check_run(earlier, name="test", started=old),
                      check_run(later, name="test", started=new)]
            for ordered in (checks, checks[::-1]):
                with self.subTest(ordered=ordered):
                    self.assertEqual(pr_watch.classify_ci(ordered), expected)
        queued = check_run("", "QUEUED", name="test", started="0001-01-01T00:00:00Z")
        self.assertEqual(pr_watch.classify_ci([check_run("FAILURE", name="test"), queued]), "pending")
        other = check_run("FAILURE", name="test", started=old) | {"workflowName": "Other"}
        self.assertEqual(pr_watch.classify_ci([other, check_run("SUCCESS", name="test", started=new)]),
                         "failed")


class FetchTests(unittest.TestCase):
    """Cover reading ``gh`` output and its failures."""

    def fetch(self, stdout="[]", returncode=0):
        """Fetch with ``gh`` replaced by a fixed result, discarding stderr."""
        completed = subprocess.CompletedProcess([], returncode, stdout, "private detail")
        with mock.patch("pr_watch.run_command", return_value=completed), \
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
        for stdout, returncode in (("[]", 1), ("not json", 0), ('[{"number": 1}]', 0), (too_many, 0)):
            with self.subTest(stdout=stdout[:20]), self.assertRaises(WatchError) as caught:
                self.fetch(stdout, returncode)
            self.assertNotIn("private detail", str(caught.exception))

    def test_launch_problems_raise(self):
        """A missing or hanging gh becomes a WatchError."""
        for problem in (FileNotFoundError(), subprocess.TimeoutExpired("gh", 1)):
            with self.subTest(problem=problem), mock.patch("subprocess.Popen", side_effect=problem), \
                    self.assertRaises(WatchError):
                pr_watch.fetch_pull_requests(REPOSITORY)

    def fetch_comments(self, pages, numbers=()):
        """Fetch comments with ``gh`` returning one page list per request, and note the requests."""
        completed = [subprocess.CompletedProcess([], 0, json.dumps(page), "") for page in pages]
        self.requests = []
        with mock.patch("pr_watch.run_command", side_effect=completed) as run:
            comments = pr_watch.fetch_comments(REPOSITORY, "2020-01-01T00:00:00Z", list(numbers))
        self.requests = [call.args[0] for call in run.call_args_list]
        return comments

    def test_converts_every_kind_of_comment(self):
        """Issue comments, inline comments, and reviews with a text are read from all pages."""
        def comment_row(fragment, time_field="created_at", number=1, kind="pull"):
            """Return one API row whose repository name has another case."""
            return {"html_url": f"https://github.com/Owner/Repo/{kind}/{number}#{fragment}",
                    "user": {"login": "someone[bot]"}, "body": "text", time_field: "2020-01-02T00:00:00Z"}

        review = comment_row("pullrequestreview-4", "submitted_at") | {"id": 4, "state": "COMMENTED"}
        comments = self.fetch_comments([
            [[comment_row("issuecomment-1")], [comment_row("issuecomment-2", number=7, kind="issues")]],
            [[comment_row("discussion_r3") | {"user": None}]],
            [[review, review | {"id": 5, "body": ""}]]], ["1"])
        self.assertEqual([(entry.key, entry.identity, entry.author) for entry in comments],
                         [(KEY, "issuecomment-1", "someone[bot]"),
                          ("owner/repo#7", "issuecomment-2", "someone[bot]"),
                          (KEY, "discussion_r3", "ghost"),
                          (KEY, "pullrequestreview-4", "someone[bot]")])
        self.assertEqual({entry.created for entry in comments}, {"2020-01-02T00:00:00Z"})
        self.assertEqual([next(part for part in request if part.startswith("repos/"))
                          for request in self.requests],
                         ["repos/owner/repo/issues/comments", "repos/owner/repo/pulls/comments",
                          "repos/owner/repo/pulls/1/reviews"])
        for request in self.requests:
            self.assertLessEqual({"--paginate", "--slurp"}, set(request))
            self.assertEqual(request[request.index("--method") + 1], "GET")
        self.assertEqual(["since=2020-01-01T00:00:00Z" in request for request in self.requests],
                         [True, True, False])

    def test_inline_comment_takes_the_time_its_review_was_submitted(self):
        """A comment drafted long before is new when its review is submitted, also on other threads."""
        def inline(number, review):
            """Return an inline comment drafted on the first day, in the given review."""
            return {"html_url": f"https://github.com/owner/repo/pull/{number}#discussion_r{review}",
                    "user": {"login": "someone"}, "body": "text", "pull_request_review_id": review,
                    "created_at": "2020-01-01T00:00:00Z"}

        def review(number, identity, **changes):
            """Return a review without a text, submitted on the second day."""
            return {"html_url": f"https://github.com/owner/repo/pull/{number}#pullrequestreview-{identity}",
                    "user": {"login": "someone"}, "body": "", "id": identity, "state": "COMMENTED",
                    "submitted_at": "2020-01-02T00:00:00Z"} | changes

        comments = self.fetch_comments([
            [[]], [[inline(1, 3), inline(2, 4), inline(2, 9)]], [[review(1, 3)]], [[review(2, 4)]]], ["1"])
        self.assertEqual([(entry.identity, entry.created) for entry in comments],
                         [("discussion_r3", "2020-01-02T00:00:00Z"),
                          ("discussion_r4", "2020-01-02T00:00:00Z"),
                          ("discussion_r9", "2020-01-01T00:00:00Z")])
        self.assertEqual(len(self.requests), 4)

        pending = review(1, 5, state="PENDING", body="draft")
        del pending["submitted_at"]
        comments = self.fetch_comments([[[]], [[]], [[pending, review(1, 6, body="text")]]], ["1"])
        self.assertEqual([entry.identity for entry in comments], ["pullrequestreview-6"])

    def test_unexpected_comment_output_raises(self):
        """A row without the expected fields becomes a WatchError."""
        for pages in ([[{"html_url": "https://github.com/owner/repo/pull/1"}]], [["text"]], [1]):
            with self.subTest(pages=pages), self.assertRaises(WatchError):
                self.fetch_comments([pages, []])

    def test_timeout_kills_descendants_that_hold_the_pipes(self):
        """A timeout does not wait for a grandchild that inherited the output pipes."""
        sleeper = "import time; time.sleep(40)"
        launcher = f"import subprocess, sys; subprocess.run([sys.executable, '-c', '{sleeper}'])"
        started = time.monotonic()
        # The longer limit makes a surviving grandchild show up in the elapsed time.
        with mock.patch("pr_watch.KILL_TIMEOUT_SECONDS", 60), \
                self.assertRaises(subprocess.TimeoutExpired):
            pr_watch.run_command([sys.executable, "-c", launcher], 2)
        self.assertLess(time.monotonic() - started, 20)


class WatcherTests(unittest.TestCase):
    """Cover when a watcher prints and what survives a restart."""

    def setUp(self):
        """Create a state directory and a watcher over a controllable clock and result."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        self.now = START
        self.result = [pull_request()]
        self.comments = []
        self.comment_requests = []
        self.watcher = self.new_watcher()

    def new_watcher(self):
        """Return a watcher that claims the shared state directory."""
        return pr_watch.Watcher([REPOSITORY], self.state, 600, 2, self.fetch, lambda: self.now,
                                self.fetch_comments)

    def fetch_comments(self, _repository, since, review_numbers):
        """Note the request and return the configured comments, or raise the exception."""
        self.comment_requests.append((since, review_numbers))
        if isinstance(self.comments, Exception):
            raise self.comments
        return self.comments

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
        self.assertEqual(self.poll(), [])
        self.result = [pull_request(ci="failed")]
        self.assertIn("CI=失敗", self.poll()[0])
        self.result = [pull_request()]
        self.assertIn("CI=成功", self.poll()[0])

    def test_unknown_ci_is_reported(self):
        """A pull request whose CI cannot be judged is reported as such, not skipped."""
        self.result = [pull_request(ci="unknown")]
        self.assertIn("CI=不明", self.poll_when_stable()[0])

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

    def test_claim_waits_for_running_watcher(self):
        """A new watcher cannot claim the state while the current one is updating it."""
        with mock.patch("pr_watch.LOCK_TIMEOUT_SECONDS", 0), \
                pr_watch.locked_state(self.state), self.assertRaises(WatchError):
            self.new_watcher()
        self.assertTrue(self.watcher.is_owner())

    def test_poll_updates_state_only_under_lock(self):
        """Notifications and state changes need the lock."""
        self.poll()
        self.now += 600
        with mock.patch("pr_watch.LOCK_TIMEOUT_SECONDS", 0), \
                pr_watch.locked_state(self.state), self.assertRaises(WatchError):
            self.watcher.poll()
        self.assertEqual(len(self.poll()), 1)

    def test_superseded_watcher_stops_after_failed_fetch(self):
        """A watcher superseded during a failing fetch does not go on to other repositories."""
        fetched = []

        def fail(repository):
            """Note the repository, let a newer watcher claim the state, and fail."""
            fetched.append(repository)
            self.new_watcher()
            raise WatchError("x")

        pr_watch.Watcher(["owner/a", "owner/b"], self.state, 600, 2, fail).poll()
        self.assertEqual(fetched, ["owner/a"])

    def test_repositories_keep_separate_state(self):
        """Polling one repository keeps the wait and notifications of the others."""
        other = PullRequest("owner/other#1", NEW_HEAD, False, "passed", "https://example.invalid/2")
        results = {REPOSITORY: [pull_request()], "owner/other": [other]}
        watcher = pr_watch.Watcher(list(results), self.state, 600, 2, results.get, lambda: self.now,
                                   self.fetch_comments)
        self.assertEqual(self.poll(watcher), [])
        self.now += 600
        self.assertEqual(len(self.poll(watcher)), 2)
        self.assertEqual(self.poll(watcher), [])

    def test_closed_pull_request_is_forgotten(self):
        """A pull request that is no longer open leaves the watch state."""
        self.poll()
        self.result = []
        self.poll()
        self.assertEqual(pr_watch.read_json(self.watcher.watch_path, {}), {})

    def test_lost_reader_leaves_notification_for_successor(self):
        """A notification that could not be printed is sent by the next watcher."""
        self.poll()
        self.now += 600
        with mock.patch("builtins.print", side_effect=BrokenPipeError), \
                self.assertRaises(BrokenPipeError):
            self.watcher.poll()
        self.assertEqual(len(self.poll(self.new_watcher())), 1)

    def test_lost_reader_does_not_repeat_printed_notifications(self):
        """Only the line that could not be printed is sent again."""
        later = PullRequest("owner/repo#2", NEW_HEAD, False, "passed", "https://example.invalid/2")
        self.result = [pull_request(), later]
        self.poll()
        self.now += 600
        with mock.patch("builtins.print", side_effect=[None, BrokenPipeError]), \
                self.assertRaises(BrokenPipeError):
            self.watcher.poll()
        lines = self.poll(self.new_watcher())
        self.assertEqual(len(lines), 1)
        self.assertIn(later.key, lines[0])

    def test_repeated_failures_and_recovery_are_reported_once(self):
        """Only the third consecutive failure and the recovery print a line."""
        self.poll()
        working, self.result = self.result, WatchError("x")
        printed = [len(self.poll()) for _ in range(4)]
        self.assertEqual(printed, [0, 0, 1, 0])
        self.result = working
        self.assertIn("取得回復", self.poll()[0])
        self.assertEqual(self.poll(), [])

    def test_lost_reader_leaves_failure_report_for_successor(self):
        """An outage or a recovery that could not be printed is sent by the next watcher."""
        working, self.result = self.result, WatchError("x")
        self.poll()
        self.poll()
        for text in ("取得エラー", "取得回復"):
            with self.subTest(text=text):
                with mock.patch("builtins.print", side_effect=BrokenPipeError), \
                        self.assertRaises(BrokenPipeError):
                    self.new_watcher().poll()
                self.assertIn(text, self.poll(self.new_watcher())[0])
            self.result = working

    def test_failure_keeps_stable_period(self):
        """A failed poll does not forget when the head was first seen."""
        self.poll()
        working, self.result = self.result, WatchError("x")
        self.now += 600
        self.poll()
        self.result = working
        self.assertEqual(len(self.poll()), 1)

    def test_new_comment_on_reviewed_pull_request_is_reported_once(self):
        """A comment is reported with its author and URL when settled, even after a restart."""
        self.record(NEW_HEAD)
        self.comments = [comment(author="other[bot]")]
        self.now += 59
        self.assertEqual(self.poll(), [])
        self.now += 1
        lines = self.poll()
        self.assertEqual(len(lines), 1)
        for part in (KEY, "other[bot]", "https://example.invalid/issuecomment-1"):
            self.assertIn(part, lines[0])
        self.assertEqual(self.poll(), [])
        self.assertEqual(self.poll(self.new_watcher()), [])

    def test_comments_on_other_threads_are_ignored(self):
        """Only threads that were reviewed or commented on are followed, including issues."""
        self.result = []
        self.comments = [comment(1), comment(2, key="owner/repo#7"), comment(3, key="owner/repo#8")]
        pr_watch.record_comment(self.state, "owner/repo#7", "issuecomment-9")
        self.now += 60
        lines = self.poll()
        self.assertEqual(len(lines), 1)
        self.assertIn("owner/repo#7", lines[0])

    def test_own_comments_are_ignored(self):
        """A recorded comment is not reported, though others use the same account."""
        self.record(NEW_HEAD)
        pr_watch.record_comment(self.state, KEY, "issuecomment-1")
        self.comments = [comment(1), comment(2)]
        self.now += 60
        lines = self.poll()
        self.assertEqual(len(lines), 1)
        self.assertIn("issuecomment-2", lines[0])

    def test_comment_on_thread_with_waiting_question_says_so(self):
        """The number of waiting questions is added only on their own thread, until closed."""
        other_key = "owner/repo#7"
        for identity in ("issuecomment-8", "issuecomment-9"):
            pr_watch.record_comment(self.state, KEY, identity, is_question=True)
        pr_watch.record_comment(self.state, other_key, "issuecomment-7")
        self.comments = [comment(1), comment(2, key=other_key), comment(8)]
        self.now += 60
        lines = self.poll()
        self.assertEqual(len(lines), 2)
        self.assertIn("回答待ちの質問=2件", next(line for line in lines if KEY in line))
        self.assertNotIn("回答待ち", next(line for line in lines if other_key in line))
        for identity in ("issuecomment-8", "issuecomment-9"):
            pr_watch.close_question(self.state, KEY, identity)
        self.comments = [comment(3)]
        lines = self.poll()
        self.assertEqual(len(lines), 1)
        self.assertNotIn("回答待ち", lines[0])

    def test_comments_are_reported_in_order_of_time(self):
        """The oldest comment comes first, whatever order GitHub returns."""
        self.record(NEW_HEAD)
        self.comments = [comment(1, START + 5), comment(2)]
        self.now += 65
        self.assertEqual([line.rpartition("-")[2] for line in self.poll()], ["2", "1"])

    def test_old_comment_is_not_reported_when_edited(self):
        """A comment from before the watch, returned because of an edit, stays silent."""
        self.record(NEW_HEAD)
        self.comments = [comment(1, START - 601), comment(2, START - 600)]
        self.assertEqual([line.rpartition("-")[2] for line in self.poll()], ["2"])

    def test_reported_comment_is_not_repeated_when_edited_later(self):
        """A reported comment stays silent after it leaves the overlap between two polls."""
        self.record(NEW_HEAD)
        self.comments = [comment()]
        self.now += 60
        self.assertEqual(len(self.poll()), 1)
        for _ in range(3):
            self.now += 600
            self.assertEqual(self.poll(), [])
        self.assertEqual(pr_watch.read_json(self.watcher.comments_path, {})[REPOSITORY]["notified"], {})

    def test_comments_posted_while_no_watcher_ran_are_reported(self):
        """A restarted watcher asks from the last reading, not from its own start."""
        self.record(NEW_HEAD)
        self.poll()
        self.comments = [comment(1, START + 1000)]
        self.now += 100_000
        self.assertEqual(len(self.poll(self.new_watcher())), 1)
        self.assertEqual(self.comment_requests[-1][0], pr_watch.github_time(START - 600))

    def test_reviews_are_read_only_for_open_followed_pull_requests(self):
        """Submitted reviews are requested by number for followed pull requests that are open."""
        other = PullRequest("owner/repo#2", NEW_HEAD, False, "passed", "https://example.invalid/2")
        self.result = [pull_request(), other]
        self.record(NEW_HEAD)
        pr_watch.record_review(self.state, "owner/repo#3", NEW_HEAD, "2020-01-01")
        self.poll()
        self.assertEqual(self.comment_requests[-1][1], ["1"])

    def test_reviews_of_other_repositories_are_not_requested(self):
        """A followed pull request is requested only from its own repository."""
        other = PullRequest("owner/other#2", NEW_HEAD, False, "passed", "https://example.invalid/2")
        results = {REPOSITORY: [pull_request()], "owner/other": [other]}
        self.record(NEW_HEAD)
        pr_watch.record_review(self.state, other.key, NEW_HEAD, "2020-01-01")
        self.poll(pr_watch.Watcher(list(results), self.state, 600, 2, results.get,
                                   lambda: self.now, self.fetch_comments))
        self.assertEqual([numbers for _, numbers in self.comment_requests], [["1"], ["2"]])

    def test_next_reading_starts_before_the_previous_one_and_never_earlier(self):
        """The start follows the time before a slow reading, and ignores a clock set back."""
        def slow(*arguments):
            """Take longer than the overlap to return no comments."""
            self.now += 5000
            return self.fetch_comments(*arguments)

        self.watcher.fetch_comments = slow
        self.now += 1000
        self.poll()
        self.now -= 50_000
        self.poll()
        self.poll()
        self.assertEqual([since for since, _ in self.comment_requests],
                         [pr_watch.github_time(START + seconds) for seconds in (-600, 400, 400)])

    def test_comment_failures_do_not_stop_reviews_or_lose_comments(self):
        """Reviews are still reported, and comments posted meanwhile are read afterwards."""
        self.comments = WatchError("x")
        self.poll()
        self.now += 600
        self.assertIn("要レビュー", self.poll()[0])
        self.assertIn("取得エラー: owner/repo（コメント）", self.poll()[0])
        self.record(NEW_HEAD)
        self.comments = [comment()]
        lines = self.poll()
        self.assertEqual(len(lines), 2)
        self.assertIn("取得回復: owner/repo（コメント）", lines[0])
        self.assertIn("issuecomment-1", lines[1])

    def test_lost_reader_leaves_comment_for_successor(self):
        """Only the comment that could not be printed is sent again."""
        self.record(NEW_HEAD)
        self.comments = [comment(1), comment(2, START + 1)]
        self.now += 61
        with mock.patch("builtins.print", side_effect=[None, BrokenPipeError]), \
                self.assertRaises(BrokenPipeError):
            self.watcher.poll()
        self.assertEqual([line.rpartition("-")[2] for line in self.poll(self.new_watcher())], ["2"])

    def test_watcher_superseded_while_reading_comments_is_silent(self):
        """A watcher replaced during the reading leaves the comments to the newer one."""
        self.record(NEW_HEAD)
        self.now += 60

        def replaced(*_arguments):
            """Let a newer watcher claim the state before the comments arrive."""
            self.new_watcher()
            return [comment()]

        self.watcher.fetch_comments = replaced
        self.assertEqual(self.poll(), [])
        self.comments = [comment()]
        self.assertEqual(len(self.poll(self.new_watcher())), 1)

    def test_failures_in_a_row_are_counted_across_restarts(self):
        """Restarting neither repeats the report of an outage nor loses its recovery."""
        pull_requests, self.result = self.result, WatchError("x")
        lines = [self.poll(self.new_watcher()) for _ in range(5)]
        self.assertEqual([len(line) for line in lines], [0, 0, 1, 0, 0])
        self.assertIn("取得エラー", lines[2][0])
        self.result = pull_requests
        recovered = self.poll(self.new_watcher())
        self.assertEqual(len(recovered), 1)
        self.assertIn("取得回復", recovered[0])
        self.assertEqual(self.poll(self.new_watcher()), [])

    def test_comments_during_failures_before_first_reading_survive_restart(self):
        """A restart during an outage does not move the start of the first reading."""
        self.record(NEW_HEAD)
        pending, self.comments = [comment(created=self.now + 5)], WatchError("x")
        for _ in range(3):
            self.poll()
            self.now += 300
        restarted = self.new_watcher()
        self.comments = pending
        lines = self.poll(restarted)
        self.assertEqual(len(lines), 2)
        self.assertIn("取得回復", lines[0])
        self.assertIn("新しいコメント", lines[1])

    def run_polls(self, watcher, exit_on_notification):
        """Run the watcher, ten minutes passing between polls, and return its output lines."""
        polls = []
        poll_once = watcher.poll

        def poll():
            """Poll, let time pass, and hand over to a newer watcher after the fourth."""
            poll_once()
            polls.append(self.now)
            self.now += 600
            if len(polls) == 4:
                self.new_watcher()

        elapsed = [0.0]

        def sleep(seconds):
            """Advance the simulated clock instead of waiting."""
            elapsed[0] += seconds

        output = io.StringIO()
        with mock.patch.object(watcher, "poll", poll), contextlib.redirect_stdout(output), \
                mock.patch("pr_watch.time.monotonic", lambda: elapsed[0]), \
                mock.patch("pr_watch.time.sleep", sleep):
            watcher.run(1, 0, exit_on_notification)
        return len(polls), output.getvalue().splitlines()

    def test_exit_on_notification_ends_run_after_the_whole_poll(self):
        """The run goes on while silent and ends once every repository was read."""
        def new_watcher():
            """Return a watcher of two repositories with one ready pull request each."""
            return pr_watch.Watcher(
                ["owner/a", "owner/b"], self.state, 600, 2,
                lambda repository: [pr_watch.PullRequest(
                    **vars(pull_request()) | {"key": f"{repository}#1"})],
                lambda: self.now, self.fetch_comments)

        polls, lines = self.run_polls(new_watcher(), True)
        self.assertEqual((polls, len(lines)), (2, 2))
        self.assertEqual(self.run_polls(new_watcher(), True), (4, []))

    def test_run_continues_after_notification_by_default(self):
        """Without the option, a notification does not end the run."""
        polls, lines = self.run_polls(self.watcher, False)
        self.assertEqual((polls, len(lines)), (4, 1))

    def test_every_kind_of_notification_ends_run(self):
        """Comments, outages, and recoveries end the run as well."""
        pull_requests, self.result = self.result, WatchError("x")
        polls, lines = self.run_polls(self.new_watcher(), True)
        self.assertEqual((polls, len(lines)), (3, 1))
        self.result = []
        polls, lines = self.run_polls(self.new_watcher(), True)
        self.assertEqual((polls, len(lines)), (1, 1))
        self.record(NEW_HEAD)
        self.comments = [comment(created=self.now - 120)]
        polls, lines = self.run_polls(self.new_watcher(), True)
        self.assertEqual((polls, len(lines)), (1, 1))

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
                          ["record", "owner/repo", NEW_HEAD], ["watch", "--repo", "repo"],
                          ["record-comment", "https://github.com/owner/repo/pull/1"],
                          ["record-comment", "https://github.com/owner/repo/pull/1#issuecomment-2x"],
                          ["watch", "--repo", REPOSITORY, "--interval-seconds", "0"],
                          ["watch", "--repo", REPOSITORY, "--stable-seconds", "nan"],
                          ["watch", "--repo", REPOSITORY, "--duration-seconds", "-1"],
                          ["watch", "--repo", REPOSITORY, "--daily-limit", "0"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                pr_watch.build_parser().parse_args([*arguments, "--state-dir", "unused"])

    def test_watch_passes_exit_option(self):
        """The watch command ends on a notification only when asked to."""
        for options, expected in (([], False), (["--exit-on-notification"], True)):
            with self.subTest(options=options), mock.patch("pr_watch.Watcher") as watcher, \
                    mock.patch.object(sys, "stdout"), mock.patch.object(sys, "stderr"):
                pr_watch.main(["watch", "--repo", REPOSITORY, "--state-dir", "unused", *options])
                watcher.return_value.run.assert_called_once_with(300, 0, expected)

    def run_script(self, *arguments):
        """Run the script in a process whose default output encoding is not UTF-8."""
        return subprocess.run([sys.executable, pr_watch.__file__, *arguments], capture_output=True,
                              env=os.environ | {"PYTHONIOENCODING": "cp932", "PYTHONUTF8": "0"},
                              timeout=60, check=False)

    def test_help_is_utf8(self):
        """The help is UTF-8 even where pipes default to another encoding."""
        self.assertIn("監視", self.run_script("--help").stdout.decode("utf-8"))

    def test_unexpected_error_is_reported_on_stdout(self):
        """A crash prints a line for the agent and exits with an error."""
        with tempfile.TemporaryDirectory() as temporary:
            pr_watch.reviews_path(Path(temporary)).write_text("{", encoding="utf-8")
            completed = self.run_script("record", KEY, NEW_HEAD, "--state-dir", temporary)
        self.assertEqual(completed.returncode, 1)
        self.assertIn("異常終了: JSONDecodeError", completed.stdout.decode("utf-8"))

    def test_repository_case_is_ignored(self):
        """Differently cased names refer to the same pull request."""
        self.assertEqual(pr_watch.pull_request_argument("Owner/Repo#1"), KEY)
        self.assertEqual(pr_watch.repository_argument("Owner/Repo"), REPOSITORY)

    def test_record_is_idempotent(self):
        """Recording a head twice keeps the first entry."""
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "new"
            pr_watch.record_review(state, KEY, NEW_HEAD, "2020-01-01")
            pr_watch.record_review(state, KEY, NEW_HEAD, "2020-01-02")
            stored = json.loads(pr_watch.reviews_path(state).read_text(encoding="utf-8"))
            self.assertEqual(stored, {KEY: [{"head": NEW_HEAD, "date": "2020-01-01"}]})
            self.assertEqual({path.name for path in state.iterdir()}, {"lock", "reviews.json"})

    def test_record_comment_takes_the_url(self):
        """The URL of any kind of comment is recorded once under its thread."""
        with tempfile.TemporaryDirectory() as temporary:
            for path in ("pull/1#issuecomment-2", "pull/1#discussion_r3", "issues/1#issuecomment-2"):
                completed = self.run_script("record-comment", f"https://github.com/Owner/Repo/{path}",
                                            "--state-dir", temporary)
                self.assertEqual(completed.returncode, 0)
            self.assertEqual(pr_watch.read_json(pr_watch.posted_path(Path(temporary)), {}),
                             {KEY: ["issuecomment-2", "discussion_r3"]})

    def test_question_waits_until_closed(self):
        """A question is the agent's own comment too, and can be closed only while it waits."""
        url = "https://github.com/Owner/Repo/pull/1#issuecomment-"
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)

            def run(command, number, *options):
                """Run a command on one comment and return its exit code."""
                return self.run_script(command, f"{url}{number}", *options,
                                       "--state-dir", temporary).returncode

            def waiting():
                """Return the questions that wait for an answer."""
                return pr_watch.read_json(pr_watch.questions_path(state), {})

            self.assertEqual(run("record-comment", 1), 0)
            self.assertEqual(waiting(), {})
            # A comment recorded without the option can still become a question.
            for number in (1, 2, 2):
                self.assertEqual(run("record-comment", number, "--question"), 0)
            self.assertEqual(waiting(), {KEY: ["issuecomment-1", "issuecomment-2"]})
            self.assertEqual(run("close-question", 1), 0)
            self.assertEqual(waiting(), {KEY: ["issuecomment-2"]})
            self.assertEqual(run("close-question", 1), 1)
            self.assertEqual(run("close-question", 2), 0)
            self.assertEqual(waiting(), {})
            self.assertEqual(pr_watch.read_json(pr_watch.posted_path(state), {}),
                             {KEY: ["issuecomment-1", "issuecomment-2"]})

    def test_comment_records_change_only_under_lock(self):
        """Recording a comment and closing a question need the lock, or updates could be lost."""
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            pr_watch.record_comment(state, KEY, "issuecomment-1", is_question=True)
            with mock.patch("pr_watch.LOCK_TIMEOUT_SECONDS", 0), pr_watch.locked_state(state):
                with self.assertRaises(WatchError):
                    pr_watch.record_comment(state, KEY, "issuecomment-2", is_question=True)
                with self.assertRaises(WatchError):
                    pr_watch.close_question(state, KEY, "issuecomment-1")
            for path in (pr_watch.posted_path(state), pr_watch.questions_path(state)):
                self.assertEqual(pr_watch.read_json(path, {}), {KEY: ["issuecomment-1"]})

    def test_status_lists_waiting_questions_of_the_repositories(self):
        """Questions are listed even on closed threads and when GitHub cannot be read."""
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary)
            pr_watch.record_comment(state, "owner/repo#7", "issuecomment-1", is_question=True)
            pr_watch.record_comment(state, "owner/other#8", "issuecomment-2", is_question=True)
            output = io.StringIO()
            with mock.patch("pr_watch.fetch_pull_requests", side_effect=pr_watch.WatchError("x")), \
                    contextlib.redirect_stdout(output), self.assertRaises(pr_watch.WatchError):
                pr_watch.print_status([REPOSITORY], state)
        self.assertEqual(output.getvalue().splitlines(), [
            "回答待ちの質問: owner/repo#7 https://github.com/owner/repo/issues/7#issuecomment-1"])

    def test_concurrent_records_are_all_kept(self):
        """Separate processes that record at the same moment lose nothing."""
        script = ("import sys, time; from pathlib import Path; import pr_watch; "
                  "time.sleep(max(0, float(sys.argv[2]) - time.time())); "
                  "[pr_watch.record_review(Path(sys.argv[1]), f'owner/repo#{sys.argv[3]}{n}', "
                  "'a' * 40, '2020-01-01') for n in range(10)]")
        with tempfile.TemporaryDirectory() as temporary:
            start = str(time.time() + 1)
            processes = [subprocess.Popen([sys.executable, "-c", script, temporary, start, str(number)],
                                          cwd=Path(pr_watch.__file__).parent)
                         for number in range(1, 5)]
            self.assertEqual([process.wait(timeout=60) for process in processes], [0] * 4)
            self.assertEqual(len(pr_watch.read_json(pr_watch.reviews_path(Path(temporary)), {})), 40)


class NotificationSinkTests(unittest.TestCase):
    """Keep durable notification handoff separate from legacy stdout delivery."""

    def setUp(self):
        """Create isolated records and controlled GitHub observations."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.state = Path(temporary.name) / "state"
        self.rows = [pull_request()]
        self.comment_rows = []
        self.fetch_error = None
        self.received = []

    def fetch(self, _repository):
        """Return the current PR fixture or its simulated transport error."""
        if self.fetch_error is not None:
            raise self.fetch_error
        return self.rows

    def capture(self, event, message):
        """Accept a structured event for assertions without acquiring another lock."""
        self.received.append((event, message))

    def watcher(self, sink):
        """Claim a watcher whose observations are immediately stable."""
        return pr_watch.Watcher(
            [REPOSITORY], self.state, 0, 5, self.fetch, lambda: START,
            lambda repository, since, numbers: self.comment_rows,
            notification_sink=sink)

    def test_sink_runs_before_detected_state_is_committed(self):
        """A durable sink accepts the review before the legacy notification advances."""
        before = []

        def persist(event, message):
            """Record the accepted event and inspect the uncommitted observation."""
            before.append(pr_watch.read_json(self.state / "watch.json", {}))
            self.capture(event, message)

        watcher = self.watcher(persist)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            watcher.poll()
        self.assertEqual(before, [{}])
        self.assertEqual(output.getvalue(), "")
        event, message = self.received[0]
        self.assertEqual((event.kind, event.repository, event.key),
                         ("review", REPOSITORY, KEY))
        self.assertEqual((event.head, event.ci), (NEW_HEAD, "passed"))
        self.assertIn("要レビュー:", message)
        self.assertEqual(pr_watch.read_json(watcher.watch_path, {})[KEY]["notified_ci"],
                         "passed")

    def test_failed_sink_leaves_review_retryable(self):
        """A failed durable write must not consume the pending review observation."""
        def reject(event, message):
            """Represent an outbox write that did not complete."""
            raise WatchError("controlled sink failure")

        watcher = self.watcher(reject)
        with self.assertRaises(WatchError):
            watcher.poll()
        self.assertEqual(pr_watch.read_json(watcher.watch_path, {}), {})
        self.watcher(self.capture).poll()
        self.assertEqual(len(self.received), 1)

    def test_sink_keeps_comments_on_closed_followed_threads(self):
        """An absent open PR does not suppress its tracked comment notification."""
        self.rows = []
        self.comment_rows = [comment(created=START - 120)]
        pr_watch.record_review(self.state, KEY, OLD_HEAD, "2020-01-01")
        self.watcher(self.capture).poll()
        event, message = self.received[0]
        self.assertEqual((event.kind, event.key, event.comment_id),
                         ("comment", KEY, "issuecomment-1"))
        self.assertEqual(event.created, pr_watch.github_time(START - 120))
        self.assertEqual(event.url, self.comment_rows[0].url)
        self.assertIn("新しいコメント:", message)

    def test_sink_keeps_failure_and_recovery_events(self):
        """The optional transport receives the same health transitions as stdout."""
        watcher = self.watcher(self.capture)
        self.fetch_error = WatchError("controlled fetch failure")
        for _ in range(pr_watch.FAILURES_BEFORE_REPORT):
            watcher.poll()
        self.fetch_error = None
        self.rows = []
        watcher.poll()
        self.assertEqual([event.kind for event, _ in self.received],
                         ["failure", "recovery"])
        self.assertTrue(all(event.repository == REPOSITORY for event, _ in self.received))

    def test_sink_rejects_an_event_without_metadata(self):
        """Missing metadata fails closed rather than disappearing into an outbox."""
        watcher = self.watcher(self.capture)
        with self.assertRaises(WatchError):
            watcher.notify("message")
        self.assertFalse(watcher.notified)
        self.assertEqual(self.received, [])

    def test_health_reconciler_repairs_counter_before_recovery(self):
        """The optional locked reconciler can restore a durably accepted failure boundary."""
        watcher = self.watcher(self.capture)
        self.rows = []
        pr_watch.write_json(watcher.failures_path, {REPOSITORY: 2})

        def restore_failure(repository, label, failures):
            """Restore only this source's committed third failure with the caller's lock held."""
            self.assertEqual(repository, REPOSITORY)
            if label == REPOSITORY:
                failures[label] = max(failures.get(label, 0), pr_watch.FAILURES_BEFORE_REPORT)

        watcher.health_reconciler = restore_failure
        watcher.poll()
        self.assertEqual([event.kind for event, _ in self.received], ["recovery"])
        self.assertEqual(pr_watch.read_json(watcher.failures_path, {}), {})

    def test_default_health_processing_does_not_use_reconciliation(self):
        """Without the optional callback the original below-threshold success stays silent."""
        watcher = self.watcher(self.capture)
        self.rows = []
        pr_watch.write_json(watcher.failures_path, {REPOSITORY: 2})
        self.assertIsNone(watcher.health_reconciler)
        watcher.poll()
        self.assertEqual(self.received, [])
        self.assertEqual(pr_watch.read_json(watcher.failures_path, {}), {})

    def test_stdout_mode_still_accepts_an_original_notification_line(self):
        """Legacy callers need no structured event or durable-delivery configuration."""
        watcher = self.watcher(None)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            watcher.notify("message")
        self.assertEqual(output.getvalue(), "message\n")


if __name__ == "__main__":
    unittest.main()

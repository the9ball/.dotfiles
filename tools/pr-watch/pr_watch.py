"""Watch GitHub for pull requests that need a review and comments that follow one.

Each standard output line of the ``watch`` command is meant to become one
notification for the agent that runs it, so nothing is printed while there is
nothing to act on. With ``--exit-on-notification`` the exit itself is the signal,
for hosts that wake the agent when a background process ends. GitHub is only read,
through the ``gh`` CLI.
"""

import argparse
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, date, datetime
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid

if os.name == "nt":
    import msvcrt
else:
    import fcntl

PULL_REQUEST_FIELDS = "number,isDraft,headRefOid,author,url,statusCheckRollup"
PULL_REQUEST_LIMIT = 200
# "gh pr list" reads only the first 100 checks of a pull request, without saying so.
CHECK_LIMIT = 100
GH_TIMEOUT_SECONDS = 60
KILL_TIMEOUT_SECONDS = 10
FAILURES_BEFORE_REPORT = 3
OWNER_CHECK_SECONDS = 5
LOCK_TIMEOUT_SECONDS = 30
LOCK_RETRY_SECONDS = 0.05
# Read again on the next poll, since a comment can become readable after its timestamp
# and the clocks of this machine and GitHub differ.
COMMENT_OVERLAP_SECONDS = 600
# Leaves the agent time to record a comment that it has just posted itself.
COMMENT_SETTLE_SECONDS = 60
COMMENT_URL_PATTERN = re.compile(
    r"https://github\.com/([A-Za-z0-9_-]+/[A-Za-z0-9._-]+)/(?:pull|issues)/([1-9][0-9]*)"
    r"#(issuecomment-[0-9]+|discussion_r[0-9]+|pullrequestreview-[0-9]+)")
PASSING_RESULTS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
PENDING_CONTEXT_STATES = {"PENDING", "EXPECTED"}
CI_LABELS = {"passed": "成功", "failed": "失敗", "none": "なし", "pending": "実行中",
             "unknown": "不明（チェックが多く、一部を取得できません）"}


class WatchError(Exception):
    """GitHub or the state could not be read, with a message safe to print."""


@dataclass(frozen=True)
class PullRequest:
    """The parts of an open pull request that decide whether to review it."""

    key: str
    head: str
    is_draft: bool
    ci: str
    url: str


@dataclass(frozen=True)
class Comment:
    """A comment, inline comment, or submitted review on a pull request or an issue."""

    key: str
    identity: str
    author: str
    created: str
    url: str


@dataclass(frozen=True)
class Notification:
    """Describe a detected event without copying untrusted titles or comment bodies."""

    kind: str
    repository: str
    key: str
    head: str | None = None
    ci: str | None = None
    comment_id: str | None = None
    url: str | None = None
    created: str | None = None


def classify_ci(checks: list[dict]) -> str:
    """Return ``none``, ``pending``, ``unknown``, ``failed``, or ``passed`` for a rollup."""
    if not checks:
        return "none"
    latest = {}
    for check in checks:
        # Commit statuses have "state"; check runs have "status" and "conclusion".
        if "state" in check:
            identity = (None, check["context"])
            result = None if check["state"] in PENDING_CONTEXT_STATES else check["state"]
        else:
            identity = (check["workflowName"], check["name"])
            result = check["conclusion"] if check["status"] == "COMPLETED" else None
        # A check that has not started has no usable start time, so any pending check
        # is decided here and only completed ones are compared by their start.
        if result is None:
            return "pending"
        # A new run on the same head leaves the results of the earlier run in the rollup.
        if identity not in latest or check["startedAt"] >= latest[identity][0]:
            latest[identity] = (check["startedAt"], result)
    # The checks left out may be pending or failed, or be newer runs of these.
    if len(checks) >= CHECK_LIMIT:
        return "unknown"
    results = {result for _, result in latest.values()}
    return "passed" if results <= PASSING_RESULTS else "failed"


def is_renovate(author: dict) -> bool:
    """Return whether the pull request author is a Renovate bot, shared or self-hosted."""
    return bool(author.get("is_bot")) and "renovate" in author.get("login", "").lower()


def parse_pull_requests(repository: str, rows: list[dict]) -> list[PullRequest]:
    """Convert ``gh pr list`` rows to pull requests, leaving out Renovate's."""
    return [
        PullRequest(
            key=f"{repository}#{row['number']}",
            head=row["headRefOid"],
            is_draft=row["isDraft"],
            ci=classify_ci(row["statusCheckRollup"] or []),
            url=row["url"],
        )
        for row in rows
        if not is_renovate(row["author"] or {})
    ]


def kill_process_tree(process: subprocess.Popen) -> None:
    """Kill a process and its descendants, which may outlive it and hold its pipes."""
    if os.name == "nt":
        # taskkill finds descendants through their parent, so it has to run first.
        with suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)],
                           capture_output=True, timeout=KILL_TIMEOUT_SECONDS, check=False)
        process.kill()
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)


def run_command(command: list[str], timeout_seconds: float) -> subprocess.CompletedProcess:
    """Run a command and return its text output, killing its whole tree on timeout.

    ``subprocess.run`` kills only the direct child and then waits for the pipes
    without a limit on Windows. ``gh`` may be a proxy, such as aqua's, whose real
    process would keep them open.
    """
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               encoding="utf-8", errors="replace",
                               start_new_session=os.name != "nt")
    try:
        stdout, stderr = process.communicate(timeout=timeout_seconds)
    except BaseException:
        kill_process_tree(process)
        with suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=KILL_TIMEOUT_SECONDS)
        raise
    return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


def run_gh(arguments: list[str]) -> list:
    """Return the JSON array printed by ``gh``, raising WatchError when it cannot be read."""
    try:
        completed = run_command(["gh", *arguments], GH_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise WatchError(f"gh が {GH_TIMEOUT_SECONDS} 秒以内に終わりませんでした") from error
    except OSError as error:
        raise WatchError(f"gh を起動できませんでした（{type(error).__name__}）") from error
    if completed.returncode != 0:
        # gh's own message may hold account or host details, so it goes to stderr only.
        print(completed.stderr, file=sys.stderr, flush=True)
        raise WatchError(f"gh が終了コード {completed.returncode} で失敗しました")
    try:
        return json.loads(completed.stdout)
    except ValueError as error:
        raise unreadable_output(error) from error


def unreadable_output(error: Exception) -> WatchError:
    """Return the error for ``gh`` output that does not have the expected form."""
    return WatchError(f"gh の出力を解釈できませんでした（{type(error).__name__}）")


def fetch_pull_requests(repository: str) -> list[PullRequest]:
    """Read the open pull requests of a repository, raising WatchError on any failure."""
    rows = run_gh(["pr", "list", "--repo", repository, "--state", "open",
                   "--limit", str(PULL_REQUEST_LIMIT), "--json", PULL_REQUEST_FIELDS])
    try:
        if len(rows) >= PULL_REQUEST_LIMIT:
            raise WatchError(f"open な PR が {PULL_REQUEST_LIMIT} 件以上あり、一部を取得できません")
        return parse_pull_requests(repository, rows)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise unreadable_output(error) from error


def parse_comment_url(url: str) -> tuple[str, str]:
    """Return the ``owner/name#number`` and the identity in a comment's URL, or raise ValueError."""
    match = COMMENT_URL_PATTERN.fullmatch(url)
    if match is None:
        raise ValueError("not a GitHub comment URL")
    repository, number, identity = match.groups()
    return f"{repository.lower()}#{number}", identity


def fetch_comments(repository: str, since: str, review_numbers: list[str]) -> list[Comment]:
    """Read the comments of a repository updated since a time, raising WatchError on any failure.

    GitHub lists submitted reviews only per pull request and without a time
    filter, so they are read in full for the given pull request numbers and
    for the pull requests of the inline comments.
    """
    def read(path: str, *filters: str) -> list:
        """Return the rows of all pages; ``gh`` would send a POST without the method."""
        pages = run_gh(["api", "--method", "GET", "--paginate", "--slurp",
                        f"repos/{repository}/{path}", "-f", "per_page=100", *filters])
        return [row for page in pages for row in page]

    try:
        issue_rows = read("issues/comments", "-f", f"since={since}")
        inline_rows = read("pulls/comments", "-f", f"since={since}")
        inline_numbers = [parse_comment_url(row["html_url"])[0].partition("#")[2]
                          for row in inline_rows]
        # The account's own reviews include those that it has not submitted yet.
        reviews = [row for number in dict.fromkeys([*review_numbers, *inline_numbers])
                   for row in read(f"pulls/{number}/reviews") if row["state"] != "PENDING"]
        submitted = {row["id"]: row["submitted_at"] for row in reviews}
        comments = []
        for row in [*issue_rows, *inline_rows, *reviews]:
            # An inline comment also creates a review, which has no text of its own.
            if not row["body"]:
                continue
            key, identity = parse_comment_url(row["html_url"])
            # An inline comment keeps the time of its draft, which may be long before
            # others could read it.
            created = (row.get("submitted_at") or submitted.get(row.get("pull_request_review_id"))
                       or row["created_at"])
            comments.append(Comment(key, identity, (row["user"] or {}).get("login", "ghost"),
                                    created, row["html_url"]))
        return comments
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise unreadable_output(error) from error


def github_time(timestamp: float) -> str:
    """Return a time in GitHub's format, in which text order is time order."""
    return datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path: Path, default: dict) -> dict:
    """Return the JSON object in a file, or the default when the file does not exist."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path: Path, value: dict) -> None:
    """Replace a JSON file atomically so that a concurrent reader never sees part of it."""
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
        os.replace(temporary_name, path)
    except BaseException:
        os.unlink(temporary_name)
        raise


@contextmanager
def locked_state(state_directory: Path) -> Iterator[None]:
    """Hold the state directory's lock so that no other process changes it meanwhile.

    The operating system releases the lock when a process ends, so a crash
    leaves nothing to clean up. The lock is not reentrant.
    """
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    with open(state_directory / "lock", "a+b") as stream:
        while True:
            try:
                if os.name == "nt":
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if time.monotonic() >= deadline:
                    raise WatchError(f"状態のロックを {LOCK_TIMEOUT_SECONDS} 秒以内に"
                                     "取得できませんでした") from error
                time.sleep(LOCK_RETRY_SECONDS)
        try:
            yield
        finally:
            if os.name == "nt":
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def reviews_path(state_directory: Path) -> Path:
    """Return the review record, which only the ``record`` command writes."""
    return state_directory / "reviews.json"


def record_review(state_directory: Path, key: str, head: str, reviewed_on: str) -> None:
    """Add a reviewed head to the record; recording the same head again changes nothing."""
    state_directory.mkdir(parents=True, exist_ok=True)
    with locked_state(state_directory):
        reviews = read_json(reviews_path(state_directory), {})
        entries = reviews.setdefault(key, [])
        if all(entry["head"] != head for entry in entries):
            entries.append({"head": head, "date": reviewed_on})
            write_json(reviews_path(state_directory), reviews)


def posted_path(state_directory: Path) -> Path:
    """Return the record of the agent's own comments, written only by ``record-comment``."""
    return state_directory / "posted.json"


def questions_path(state_directory: Path) -> Path:
    """Return the record of the agent's own questions that still wait for an answer."""
    return state_directory / "questions.json"


def add_identity(path: Path, key: str, identity: str) -> None:
    """Add a comment to a record of comments by thread, unless it is there already."""
    record = read_json(path, {})
    identities = record.setdefault(key, [])
    if identity not in identities:
        identities.append(identity)
        write_json(path, record)


def record_comment(state_directory: Path, key: str, identity: str,
                   is_question: bool = False) -> None:
    """Record one of the agent's own comments, and that it waits for an answer if it asks."""
    state_directory.mkdir(parents=True, exist_ok=True)
    with locked_state(state_directory):
        add_identity(posted_path(state_directory), key, identity)
        if is_question:
            add_identity(questions_path(state_directory), key, identity)


def close_question(state_directory: Path, key: str, identity: str) -> None:
    """Stop waiting for an answer, or raise WatchError when the question is not waiting."""
    state_directory.mkdir(parents=True, exist_ok=True)
    with locked_state(state_directory):
        questions = read_json(questions_path(state_directory), {})
        if identity not in questions.get(key, []):
            raise WatchError("回答待ちの質問として記録されていません。")
        questions[key].remove(identity)
        if not questions[key]:
            del questions[key]
        write_json(questions_path(state_directory), questions)


def review_reason(pull_request: PullRequest, entries: list[dict]) -> str | None:
    """Return why the current head needs a review, or None when it does not."""
    if any(entry["head"] == pull_request.head for entry in entries):
        return None
    if entries:
        return "レビュー済みの PR の head が変わりました"
    return None if pull_request.is_draft else "未レビューの PR が Ready です"


class Watcher:
    """Poll repositories and print one line per reviewable pull request or new comment.

    The heads seen, the notifications sent, and the failures in a row are kept in
    the state directory, so a restarted watcher neither repeats a notification nor
    restarts the wait for a stable head, and reports the comments posted while none
    ran.
    """

    def __init__(self, repositories: list[str], state_directory: Path, stable_seconds: float,
                 daily_limit: int,
                 fetch: Callable[[str], list[PullRequest]] = fetch_pull_requests,
                 clock: Callable[[], float] = time.time,
                 fetch_comments: Callable[[str, str, list[str]], list[Comment]] = fetch_comments,
                 *, notification_sink: Callable[[Notification, str], None] | None = None,
                 health_reconciler: Callable[[str, str, dict], None] | None = None,
                 ) -> None:
        """Claim the state directory and optionally persist notifications through a sink.

        The sink runs with the state lock held and must not acquire that lock again.
        It must return only after accepting the event durably.
        The optional health reconciler also runs under that lock and may repair the
        supplied failure counters before each next failure or recovery transition.
        """
        self.repositories = repositories
        self.state_directory = state_directory
        self.stable_seconds = stable_seconds
        self.daily_limit = daily_limit
        self.fetch = fetch
        self.clock = clock
        self.fetch_comments = fetch_comments
        self.notification_sink = notification_sink
        self.health_reconciler = health_reconciler
        self.first_since = github_time(clock() - COMMENT_OVERLAP_SECONDS)
        self.notified = False
        state_directory.mkdir(parents=True, exist_ok=True)
        self.watch_path = state_directory / "watch.json"
        self.comments_path = state_directory / "comments.json"
        self.failures_path = state_directory / "failures.json"
        self.owner_path = state_directory / "owner"
        self.owner_token = uuid.uuid4().hex
        with locked_state(state_directory):
            self.owner_path.write_text(self.owner_token, encoding="utf-8")

    def is_owner(self) -> bool:
        """Return whether no later watcher has claimed the state directory."""
        try:
            return self.owner_path.read_text(encoding="utf-8") == self.owner_token
        except FileNotFoundError:
            return False

    def notify(self, line: str, notification: Notification | None = None) -> None:
        """Accept an event through the optional sink or the unchanged stdout transport."""
        if self.notification_sink is None:
            print(line, flush=True)
        else:
            if notification is None:
                raise WatchError("永続通知に構造化データがありません")
            self.notification_sink(notification, line)
        self.notified = True

    def poll(self) -> None:
        """Check every repository once, printing notifications and failure changes."""
        for repository in self.repositories:
            # Separate, so that failing to read comments does not hold back reviews.
            if not (self.poll_part(repository, repository, self.fetch, self.process)
                    and self.poll_part(repository, f"{repository}（コメント）",
                                       self.read_comments, self.process_comments)):
                return

    def poll_part[Result](self, repository: str, label: str, fetch: Callable[[str], Result],
                          process: Callable[[str, Result], None]) -> bool:
        """Fetch and process one kind of data; return False once another watcher took over."""
        try:
            result = fetch(repository)
        except WatchError as error:
            with locked_state(self.state_directory):
                if not self.is_owner():
                    return False
                failures = self.read_failures(repository, label)
                failures[label] = failures.get(label, 0) + 1
                if failures[label] == FAILURES_BEFORE_REPORT:
                    self.notify(f"取得エラー: {label} の取得が {FAILURES_BEFORE_REPORT} 回続けて"
                                f"失敗しました。回復したら知らせます。{error}",
                                Notification("failure", repository, label))
                write_json(self.failures_path, failures)
            return True
        # The lock keeps a new watcher from claiming the state between the
        # ownership check and the last write, which would repeat notifications.
        with locked_state(self.state_directory):
            if not self.is_owner():
                return False
            failures = self.read_failures(repository, label)
            if label in failures:
                if failures.pop(label) >= FAILURES_BEFORE_REPORT:
                    self.notify(f"取得回復: {label} を再び取得できました。",
                                Notification("recovery", repository, label))
                write_json(self.failures_path, failures)
            process(repository, result)
        return True

    def read_failures(self, repository: str, label: str) -> dict:
        """Reconcile optional durable health evidence before a transition, with the lock held."""
        failures = read_json(self.failures_path, {})
        if self.health_reconciler is not None:
            previous = failures.copy()
            self.health_reconciler(repository, label, failures)
            if failures != previous:
                write_json(self.failures_path, failures)
        return failures

    def process(self, repository: str, pull_requests: list[PullRequest]) -> None:
        """Update one repository's state and print its notifications, with the lock held."""
        now = self.clock()
        reviews = read_json(reviews_path(self.state_directory), {})
        state = read_json(self.watch_path, {})
        # Rebuilding this repository's entries drops the pull requests no longer open.
        updated = {key: entry for key, entry in state.items()
                   if not key.startswith(f"{repository}#")}
        for pull_request in pull_requests:
            entry = state.get(pull_request.key)
            if entry is None or entry["head"] != pull_request.head:
                entry = {"head": pull_request.head, "first_seen": now, "notified_ci": None}
            updated[pull_request.key] = entry
            entries = reviews.get(pull_request.key, [])
            reason = review_reason(pull_request, entries)
            if (reason is None or pull_request.ci == "pending"
                    or now - entry["first_seen"] < self.stable_seconds
                    or pull_request.ci == entry["notified_ci"]):
                continue
            self.notify(self.format_notification(pull_request, reason, entries),
                        Notification("review", repository, pull_request.key,
                                     head=pull_request.head, ci=pull_request.ci,
                                     url=pull_request.url))
            # A failed stdout write or durable sink leaves this observation retryable.
            # Save each accepted event so a later failure does not repeat this one.
            entry["notified_ci"] = pull_request.ci
            write_json(self.watch_path, state | updated)
        write_json(self.watch_path, updated)

    def read_comments(self, repository: str) -> tuple[float, list[Comment]]:
        """Return when reading began and the comments since the last successful reading."""
        with locked_state(self.state_directory):
            state = read_json(self.comments_path, {})
            open_keys = read_json(self.watch_path, {})
            followed = self.followed_keys()
            if repository not in state:
                # Saved before the first reading, so that a watcher restarted while
                # reading fails still reports the comments posted since this one started.
                state[repository] = {"since": self.first_since, "notified": {}}
                write_json(self.comments_path, state)
        since = state[repository]["since"]
        numbers = [key.partition("#")[2] for key in open_keys
                   if key.startswith(f"{repository}#") and key in followed]
        started = self.clock()
        return started, self.fetch_comments(repository, since, numbers)

    def followed_keys(self) -> set[str]:
        """Return the pull requests and issues that the agent reviewed or commented on."""
        return {*read_json(reviews_path(self.state_directory), {}),
                *read_json(posted_path(self.state_directory), {})}

    def process_comments(self, repository: str, result: tuple[float, list[Comment]]) -> None:
        """Print the new comments by others on followed threads, with the lock held."""
        started, comments = result
        posted = read_json(posted_path(self.state_directory), {})
        questions = read_json(questions_path(self.state_directory), {})
        followed = self.followed_keys()
        state = read_json(self.comments_path, {})
        entry = state[repository]
        settled = github_time(self.clock() - COMMENT_SETTLE_SECONDS)
        for comment in sorted(comments, key=lambda comment: comment.created):
            # The time filter of GitHub also returns older comments that were edited.
            if (comment.key not in followed or comment.identity in posted.get(comment.key, [])
                    or comment.identity in entry["notified"]
                    or not entry["since"] <= comment.created <= settled):
                continue
            waiting = len(questions.get(comment.key, []))
            note = f" 回答待ちの質問={waiting}件" if waiting else ""
            self.notify(f"新しいコメント: {comment.key} 投稿者={comment.author}{note} {comment.url}",
                        Notification("comment", repository, comment.key,
                                     comment_id=comment.identity, url=comment.url,
                                     created=comment.created))
            # Save each accepted event for the same reason as in process.
            entry["notified"][comment.identity] = comment.created
            write_json(self.comments_path, state)
        # Never moved back, or comments no longer remembered would be reported again.
        entry["since"] = max(entry["since"], github_time(started - COMMENT_OVERLAP_SECONDS))
        entry["notified"] = {identity: created for identity, created in entry["notified"].items()
                             if created >= entry["since"]}
        write_json(self.comments_path, state)

    def format_notification(self, pull_request: PullRequest, reason: str,
                            entries: list[dict]) -> str:
        """Return the notification line, without the title because others write it."""
        today = date.fromtimestamp(self.clock()).isoformat()
        count = sum(entry["date"] == today for entry in entries)
        limit = "・上限に到達、要確認" if count >= self.daily_limit else ""
        previous = f" 前回={entries[-1]['head']}" if entries else ""
        draft = "Draft" if pull_request.is_draft else "Ready"
        return (f"要レビュー: {pull_request.key} {reason}。{draft} CI={CI_LABELS[pull_request.ci]} "
                f"head={pull_request.head}{previous} 本日のレビュー={count}/{self.daily_limit}回{limit} "
                f"{pull_request.url}")

    def run(self, interval_seconds: float, duration_seconds: float,
            exit_on_notification: bool = False) -> None:
        """Poll until another watcher takes over or the duration (0 for none) has passed.

        With exit_on_notification, also stop after the first poll that printed one.
        """
        deadline = time.monotonic() + duration_seconds if duration_seconds else float("inf")
        while True:
            self.poll()
            if exit_on_notification and self.notified:
                return
            next_poll = time.monotonic() + interval_seconds
            while time.monotonic() < next_poll:
                if not self.is_owner() or time.monotonic() >= deadline:
                    return
                time.sleep(min(OWNER_CHECK_SECONDS, interval_seconds))


def print_status(repositories: list[str], state_directory: Path) -> None:
    """Print the watched pull requests and waiting questions without recording anything."""
    state_directory.mkdir(parents=True, exist_ok=True)
    # On Windows, reading the file while it is being replaced fails on either side.
    with locked_state(state_directory):
        reviews = read_json(reviews_path(state_directory), {})
        questions = read_json(questions_path(state_directory), {})
    # Printed first, so that a failure to reach GitHub does not hide them.
    for key, identities in questions.items():
        repository, _, number = key.partition("#")
        if repository in repositories:
            for identity in identities:
                # GitHub redirects this address when the number belongs to a pull request.
                print(f"回答待ちの質問: {key} https://github.com/{repository}/issues/{number}#{identity}")
    for repository in repositories:
        pull_requests = fetch_pull_requests(repository)
        if not pull_requests:
            print(f"{repository}: 対象の PR なし")
        for pull_request in pull_requests:
            reason = review_reason(pull_request, reviews.get(pull_request.key, []))
            draft = "Draft" if pull_request.is_draft else "Ready"
            print(f"{pull_request.key} {draft} CI={CI_LABELS[pull_request.ci]} "
                  f"head={pull_request.head} {reason or 'レビュー対象外'}")


def repository_argument(value: str) -> str:
    """Validate an ``owner/name`` argument and lowercase it, as GitHub ignores case."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+", value):
        raise argparse.ArgumentTypeError("owner/name の形で指定してください")
    return value.lower()


def pull_request_argument(value: str) -> str:
    """Validate an ``owner/name#number`` pull request argument."""
    repository, separator, number = value.partition("#")
    if not separator or not re.fullmatch(r"[1-9][0-9]*", number):
        raise argparse.ArgumentTypeError("owner/name#番号 の形で指定してください")
    return f"{repository_argument(repository)}#{number}"


def comment_argument(value: str) -> tuple[str, str]:
    """Validate a comment URL and return the thread and the comment's identity."""
    try:
        return parse_comment_url(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "コメントの URL（https://github.com/…#issuecomment-… など）を指定してください") from error


def head_argument(value: str) -> str:
    """Validate a full commit SHA, since a short one would never match a head."""
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise argparse.ArgumentTypeError("40 桁の SHA を指定してください")
    return value


def date_argument(value: str) -> str:
    """Validate an ISO date."""
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as error:
        raise argparse.ArgumentTypeError("YYYY-MM-DD の形で指定してください") from error


def seconds_argument(value: str) -> float:
    """Validate a finite number of seconds that is zero or more."""
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("0 以上の秒数を指定してください")
    return seconds


def interval_argument(value: str) -> float:
    """Validate the polling interval, which must leave time between two polls."""
    seconds = seconds_argument(value)
    if seconds < 1:
        raise argparse.ArgumentTypeError("1 以上の秒数を指定してください")
    return seconds


def limit_argument(value: str) -> int:
    """Validate a count that is one or more."""
    limit = int(value)
    if limit < 1:
        raise argparse.ArgumentTypeError("1 以上の回数を指定してください")
    return limit


def build_parser() -> argparse.ArgumentParser:
    """Return the command line parser."""
    parser = argparse.ArgumentParser(description="レビューが必要な PR と、レビュー後のコメントを知らせる")
    commands = parser.add_subparsers(dest="command", required=True)
    watch = commands.add_parser("watch", help="監視を続け、レビューが必要な PR と新しいコメントを 1 行ずつ出力する")
    status = commands.add_parser("status", help="現在の状態を 1 回だけ出力する")
    for command in (watch, status):
        command.add_argument("--repo", action="append", required=True, type=repository_argument,
                             dest="repositories", metavar="OWNER/NAME", help="対象（複数指定可）")
    watch.add_argument("--interval-seconds", type=interval_argument, default=300, help="取得の間隔")
    watch.add_argument("--stable-seconds", type=seconds_argument, default=600,
                       help="同じ head をこの秒数以上観測してから通知する")
    watch.add_argument("--duration-seconds", type=seconds_argument, default=0,
                       help="この秒数を過ぎたら、その回の全リポジトリの取得を終えてから終了する（0 は無期限）")
    watch.add_argument("--exit-on-notification", action="store_true",
                       help="通知を出力したら、その回の全リポジトリの取得を終えてから終了する")
    watch.add_argument("--daily-limit", type=limit_argument, default=5,
                       help="同じ PR の 1 日のレビュー回数の上限")
    record = commands.add_parser("record", help="レビュー済みの head を記録する")
    record.add_argument("pull_request", type=pull_request_argument, metavar="OWNER/NAME#NUMBER")
    record.add_argument("head", type=head_argument, metavar="HEAD_SHA")
    record.add_argument("--date", type=date_argument, default=date.today().isoformat(),
                        help="レビューした日（既定は今日）")
    posted = commands.add_parser("record-comment", help="自分が投稿したコメントを記録する")
    posted.add_argument("--question", action="store_true",
                        help="判断を求める質問として、回答待ちにする")
    closed = commands.add_parser("close-question", help="質問を回答待ちから外す")
    for command in (posted, closed):
        command.add_argument("comment", type=comment_argument, metavar="COMMENT_URL")
    for command in (watch, status, record, posted, closed):
        command.add_argument("--state-dir", type=Path, required=True, help="状態を保存するディレクトリ")
    return parser


def main(arguments: list[str] | None = None) -> int:
    """Run the selected command and return its exit code."""
    # Windows pipes default to a legacy code page that cannot carry every message.
    # Set before parsing, because the parser prints the help and its errors.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    options = build_parser().parse_args(arguments)
    try:
        if options.command == "record":
            record_review(options.state_dir, options.pull_request, options.head, options.date)
        elif options.command == "record-comment":
            record_comment(options.state_dir, *options.comment, options.question)
        elif options.command == "close-question":
            close_question(options.state_dir, *options.comment)
        elif options.command == "status":
            print_status(options.repositories, options.state_dir)
        else:
            Watcher(options.repositories, options.state_dir, options.stable_seconds,
                    options.daily_limit).run(options.interval_seconds, options.duration_seconds,
                                             options.exit_on_notification)
    except WatchError as error:
        print(f"エラー: {error}", flush=True)
        return 1
    except Exception as error:
        # Reported on stdout as well, because only stdout reaches the agent.
        print(f"異常終了: {type(error).__name__}。詳細は標準エラー出力にあります。", flush=True)
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())

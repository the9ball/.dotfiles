import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import review_workspace
from pr_watch import WatchError

KEY = "owner/repo#12"


def git(directory, *arguments):
    """Run git in a directory with a fixed identity and return its output."""
    identity = ["-c", "user.name=test", "-c", "user.email=test@example.invalid",
                "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", "-C", str(directory), *identity, *arguments],
                          check=True, capture_output=True, text=True).stdout.strip()


class WorkspaceTests(unittest.TestCase):
    """Create and remove workspaces from a local repository that stands in for GitHub."""

    @classmethod
    def setUpClass(cls):
        """Prepare a repository whose base branch has moved on since the pull request."""
        holder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(holder.cleanup)
        cls.root = Path(holder.name).resolve()
        cls.remote = cls.root / "remote"
        cls.remote.mkdir()
        # A hook that runs the tests may point Git at the repository being committed.
        environment = {name: value for name, value in os.environ.items()
                       if not name.startswith("GIT_")}
        cls.enterClassContext(mock.patch.dict(os.environ, environment, clear=True))
        git(cls.remote, "init", "--quiet", "--initial-branch=main")
        cls.merge_base = cls.commit("base")
        git(cls.remote, "switch", "--quiet", "-c", "work")
        cls.head = cls.commit("change")
        git(cls.remote, "update-ref", "refs/pull/12/head", cls.head)
        git(cls.remote, "switch", "--quiet", "main")
        git(cls.remote, "branch", "--quiet", "-D", "work")
        cls.base_head = cls.commit("later")

    @classmethod
    def commit(cls, name):
        """Commit one new file and return the commit."""
        (cls.remote / name).write_text(name, encoding="utf-8")
        git(cls.remote, "add", name)
        git(cls.remote, "commit", "--quiet", "-m", name)
        return git(cls.remote, "rev-parse", "HEAD")

    def setUp(self):
        """Give each test an empty directory that stands in for the system's temporary one."""
        self.temporary = Path(tempfile.mkdtemp(dir=self.root))
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(self.temporary)))

    def create(self, head=None):
        """Create a workspace for the pull request, optionally claiming another head."""
        target = {"pull_request": KEY, "head": head or self.head, "base_ref": "main",
                  "url": str(self.remote)}
        with mock.patch.object(review_workspace, "fetch_target", return_value=target):
            return review_workspace.create_workspace(KEY)

    def test_create(self):
        """Both clones are at the head, and the record has the commits and the paths."""
        record = self.create()
        workspace = Path(record["workspace"])
        self.assertEqual(workspace.parent, self.temporary)
        self.assertEqual((record["head"], record["base_head"], record["merge_base"]),
                         (self.head, self.base_head, self.merge_base))
        for reviewer in ("agent", "codex"):
            self.assertEqual(Path(record[reviewer]).parent, workspace)
            self.assertEqual(git(record[reviewer], "rev-parse", "HEAD"), self.head)
            self.assertEqual(git(record[reviewer], "branch", "--show-current"), "")
        self.assertEqual(list(Path(record["codex_call"]).iterdir()), [])

    def test_clones_are_independent(self):
        """A change by one reviewer does not reach the other clone."""
        record = self.create()
        Path(record["agent"], "change").write_text("mutated", encoding="utf-8")
        git(record["agent"], "commit", "--quiet", "-am", "mutation")
        self.assertEqual(git(record["codex"], "status", "--porcelain"), "")
        self.assertEqual(git(record["codex"], "rev-parse", "HEAD"), self.head)

    def test_moved_head_leaves_nothing(self):
        """A head that differs from the fetched one is refused without leftovers."""
        with self.assertRaisesRegex(WatchError, "head が変わりました"):
            self.create(head=self.merge_base)
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_different_bases_leave_nothing(self):
        """Clones that saw different bases are refused without leftovers."""
        with (mock.patch.object(review_workspace, "clone_head", side_effect=[("a", "b"), ("c", "b")]),
              self.assertRaisesRegex(WatchError, "ベースが変わりました")):
            self.create()
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_interruption_leaves_nothing(self):
        """An interrupted git is stopped before the unfinished workspace is removed."""
        real_run_git = review_workspace.run_git

        def interrupt_second_clone(arguments):
            """Interrupt the second clone and run every other command."""
            if arguments[0] == "clone" and arguments[-1].endswith("codex"):
                raise KeyboardInterrupt
            return real_run_git(arguments)

        with (mock.patch.object(review_workspace, "run_git", side_effect=interrupt_second_clone),
              self.assertRaises(KeyboardInterrupt)):
            self.create()
        self.assertEqual(list(self.temporary.iterdir()), [])

    def test_clones_run_in_the_calling_thread(self):
        """Git runs where an interruption reaches it, not in another thread."""
        threads = []

        def note_thread(target, destination):
            """Record the thread that clones."""
            threads.append(threading.current_thread())
            return "a", "b"

        with mock.patch.object(review_workspace, "clone_head", side_effect=note_thread):
            self.create()
        self.assertEqual(threads, [threading.current_thread()] * 2)

    def test_remove(self):
        """Only the given workspace is removed, including Git's read-only files."""
        kept, removed = self.create(), self.create()
        review_workspace.remove_workspace(Path(removed["workspace"]))
        self.assertEqual(list(self.temporary.iterdir()), [Path(kept["workspace"])])

    def test_interrupted_removal_can_be_repeated(self):
        """The record outlives a failed removal, so the same command works again."""
        workspace = Path(self.create()["workspace"])
        with (mock.patch.object(review_workspace, "remove_tree", side_effect=PermissionError),
              self.assertRaises(PermissionError)):
            review_workspace.remove_workspace(workspace)
        review_workspace.remove_workspace(workspace)
        self.assertFalse(workspace.exists())

    def test_removal_can_be_repeated_after_the_last_step(self):
        """The record comes back when only the empty directory could not be removed."""
        workspace = Path(self.create()["workspace"])
        with (mock.patch.object(Path, "rmdir", side_effect=PermissionError),
              self.assertRaises(PermissionError)):
            review_workspace.remove_workspace(workspace)
        self.assertEqual([entry.name for entry in workspace.iterdir()],
                         [review_workspace.RECORD_NAME])
        review_workspace.remove_workspace(workspace)
        self.assertFalse(workspace.exists())

    def test_remove_refuses_a_replaced_directory(self):
        """A copied record does not make another directory at the same path removable."""
        workspace = Path(self.create()["workspace"])
        moved = workspace.rename(self.temporary / "moved")
        workspace.mkdir()
        shutil.copy(moved / review_workspace.RECORD_NAME, workspace)
        with self.assertRaises(WatchError):
            review_workspace.remove_workspace(workspace)
        self.assertTrue((workspace / review_workspace.RECORD_NAME).is_file())

    def test_remove_refuses_unreadable_records(self):
        """A record that is not the expected JSON object is an error, not a crash."""
        workspace = Path(self.create()["workspace"])
        for text in ("", "{", "[]", "null", "{}"):
            (workspace / review_workspace.RECORD_NAME).write_text(text, encoding="utf-8")
            with self.subTest(text=text), self.assertRaises(WatchError):
                review_workspace.remove_workspace(workspace)
        self.assertTrue((workspace / "agent").is_dir())

    def test_remove_refuses_other_directories(self):
        """Directories that this script did not create are kept."""
        workspace = Path(self.create()["workspace"])
        record = (workspace / review_workspace.RECORD_NAME).read_text(encoding="utf-8")
        unrecorded = self.temporary / "pr-review-unrecorded"
        copied = self.temporary / "pr-review-copied"
        renamed = self.temporary / "other"
        nested = workspace / "pr-review-nested"
        for directory in (unrecorded, copied, renamed, nested):
            directory.mkdir()
        (copied / review_workspace.RECORD_NAME).write_text(record, encoding="utf-8")
        for directory in (renamed, nested):
            (directory / review_workspace.RECORD_NAME).write_text(
                json.dumps({"workspace": directory.as_posix(),
                            "workspace_identity": review_workspace.directory_identity(directory)}),
                encoding="utf-8")
        indirect = workspace / ".." / workspace.name
        for path in (unrecorded, copied, renamed, nested, indirect, Path(workspace.name),
                     self.temporary, self.temporary / "pr-review-missing"):
            with self.subTest(path=path.name), self.assertRaises(WatchError):
                review_workspace.remove_workspace(path)
        for directory in (unrecorded, copied, renamed, nested, workspace / "agent"):
            self.assertTrue(directory.is_dir())


class RunGitTests(unittest.TestCase):
    """Cover how failures of git are reported."""

    def test_failure(self):
        """A nonzero exit code is an error, and git's message goes to stderr only."""
        failed = subprocess.CompletedProcess([], 128, "", "secret-path")
        with (mock.patch.object(review_workspace, "run_command", return_value=failed),
              contextlib.redirect_stderr(io.StringIO()) as errors,
              self.assertRaisesRegex(WatchError, "終了コード 128") as raised):
            review_workspace.run_git(["status"])
        self.assertIn("secret-path", errors.getvalue())
        self.assertNotIn("secret-path", str(raised.exception))

    def test_not_finished(self):
        """A timeout and a missing git are errors with a safe message."""
        for error in (subprocess.TimeoutExpired("git", 1), FileNotFoundError("git")):
            with (self.subTest(error=error),
                  mock.patch.object(review_workspace, "run_command", side_effect=error),
                  self.assertRaises(WatchError)):
                review_workspace.run_git(["status"])


class FetchTargetTests(unittest.TestCase):
    """Cover reading the pull request from GitHub."""

    RESPONSE = {"state": "open", "head": {"sha": "a" * 40}, "base": {"ref": "main"}}

    def fetch(self, response):
        """Return the target read from the given API response."""
        with mock.patch.object(review_workspace, "run_gh", return_value=response) as run_gh:
            target = review_workspace.fetch_target(KEY)
        run_gh.assert_called_once_with(["api", "repos/owner/repo/pulls/12"])
        return target

    def test_open(self):
        """An open pull request gives its head, base branch, and clone URL."""
        self.assertEqual(self.fetch(self.RESPONSE),
                         {"pull_request": KEY, "head": "a" * 40, "base_ref": "main",
                          "url": "https://github.com/owner/repo"})

    def test_refused(self):
        """Closed pull requests and unexpected responses are errors."""
        for response in (self.RESPONSE | {"state": "closed"}, {"state": "open"}, []):
            with self.subTest(response=response), self.assertRaises(WatchError):
                self.fetch(response)


class MainTests(unittest.TestCase):
    """Cover the command line."""

    def run_main(self, *arguments):
        """Return the exit code, standard output, and standard error of a command."""
        output, errors = (io.TextIOWrapper(io.BytesIO()) for _ in range(2))
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = review_workspace.main(list(arguments))
        texts = []
        for stream in (output, errors):
            stream.flush()
            texts.append(stream.buffer.getvalue().decode("utf-8"))
        return code, *texts

    def test_create_prints_json(self):
        """Standard output is only the record."""
        with mock.patch.object(review_workspace, "create_workspace", return_value={"head": "a"}):
            code, output, errors = self.run_main("create", KEY)
        self.assertEqual((code, json.loads(output), errors), (0, {"head": "a"}, ""))

    def test_errors(self):
        """Failures give exit code 1 and keep the path out of the message."""
        for error in (WatchError("理由"), PermissionError(13, "理由", "secret-path")):
            with (self.subTest(error=error),
                  mock.patch.object(review_workspace, "remove_workspace", side_effect=error)):
                code, output, errors = self.run_main("remove", "x")
                self.assertEqual((code, output), (1, ""))
                self.assertIn("理由", errors)
                self.assertNotIn("secret-path", errors)


if __name__ == "__main__":
    unittest.main()

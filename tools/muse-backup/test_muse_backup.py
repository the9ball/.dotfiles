"""Tests for the Muse home backup and restore tools.

Every test builds a dummy home tree inside a temporary directory; no real
user data is read or embedded.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import muse_backup
import muse_restore
from backup_common import (
    MANIFEST_FILE_NAME,
    compute_bytes_sha256_hexdigest,
    is_allowed_archive_path,
    is_canonical_relative_path,
    is_hard_excluded,
)


def write_dummy_file(root_directory, relative_path, file_content):
    """Write a dummy file under a root directory, creating parents.

    Args:
        root_directory: Directory the relative path is based on.
        relative_path: POSIX-style relative path of the file.
        file_content: Text content to write.

    Returns:
        The absolute path of the written file.
    """
    absolute_file_path = os.path.join(root_directory, relative_path)
    os.makedirs(os.path.dirname(absolute_file_path), exist_ok=True)
    with open(absolute_file_path, "w", encoding="utf-8") as dummy_file:
        dummy_file.write(file_content)
    return absolute_file_path


def build_dummy_home_tree(root_directory):
    """Build a dummy home tree mixing in-scope and excluded files.

    Args:
        root_directory: Directory to populate as a fake home directory.
    """
    write_dummy_file(root_directory, "MEMORY.md", "memory\n")
    write_dummy_file(root_directory, "AGENTS.md", "agents\n")
    write_dummy_file(root_directory, "memory/2026-01-01.md", "daily\n")
    write_dummy_file(root_directory, "memory/people/INDEX.md", "index\n")
    write_dummy_file(
        root_directory, "workspace/custom-skills/example/SKILL.md", "skill\n"
    )
    write_dummy_file(
        root_directory,
        "workspace/custom-connectors/custom.example/connector.yaml",
        "name: example\n",
    )
    write_dummy_file(
        root_directory,
        "workspace/custom-connectors/custom.example/CONNECTOR.md",
        "connector\n",
    )
    write_dummy_file(
        root_directory,
        "workspace/custom-connectors/custom.example/bin/helper.py",
        "print('helper')\n",
    )
    write_dummy_file(root_directory, "workspace/goals/example/GOAL.md", "goal\n")
    write_dummy_file(root_directory, "workspace/cron.d/daily/example.md", "cron\n")
    # Files that must never be collected: credentials and runtime state.
    write_dummy_file(
        root_directory, "workspace/custom-connectors/custom.example/.env", "x=1\n"
    )
    write_dummy_file(
        root_directory,
        "workspace/custom-connectors/custom.example/args/context.json",
        "{}\n",
    )
    write_dummy_file(
        root_directory, "workspace/custom-connectors/custom.example/.write-lock", ""
    )
    write_dummy_file(root_directory, "memory/api-token.txt", "dummy\n")
    write_dummy_file(root_directory, "workspace/goals/example/private.pem", "dummy\n")
    write_dummy_file(root_directory, "workspace/goals/example/notes.md", "out of scope\n")


def build_custom_archive(archive_file_path, member_contents, manifest_entries):
    """Write an archive with exactly the given members and manifest entries.

    Args:
        archive_file_path: Path of the zip file to write.
        member_contents: Mapping of member names to text content.
        manifest_entries: Manifest entry dictionaries to embed.
    """
    manifest_document = {"format": 1, "files": manifest_entries}
    with zipfile.ZipFile(archive_file_path, "w") as custom_archive:
        for member_name, member_content in member_contents.items():
            custom_archive.writestr(member_name, member_content)
        custom_archive.writestr(MANIFEST_FILE_NAME, json.dumps(manifest_document))


def run_backup_capturing_output(argument_list):
    """Run the backup tool's main function with its output captured.

    Args:
        argument_list: Argument list excluding the program name.

    Returns:
        A tuple of the exit code, the captured standard output text, and
        the captured standard error text.
    """
    captured_standard_output = io.StringIO()
    captured_standard_error = io.StringIO()
    with contextlib.ExitStack() as exit_stack:
        exit_stack.enter_context(
            contextlib.redirect_stdout(captured_standard_output)
        )
        exit_stack.enter_context(contextlib.redirect_stderr(captured_standard_error))
        exit_code = muse_backup.main(argument_list)
    return (
        exit_code,
        captured_standard_output.getvalue(),
        captured_standard_error.getvalue(),
    )


def run_restore_capturing_output(argument_list):
    """Run the restore tool's main function with its output captured.

    Args:
        argument_list: Argument list excluding the program name.

    Returns:
        A tuple of the exit code, the captured standard output text, and
        the captured standard error text.
    """
    captured_standard_output = io.StringIO()
    captured_standard_error = io.StringIO()
    with contextlib.ExitStack() as exit_stack:
        exit_stack.enter_context(
            contextlib.redirect_stdout(captured_standard_output)
        )
        exit_stack.enter_context(contextlib.redirect_stderr(captured_standard_error))
        exit_code = muse_restore.main(argument_list)
    return (
        exit_code,
        captured_standard_output.getvalue(),
        captured_standard_error.getvalue(),
    )


class HardExclusion(unittest.TestCase):
    """The hard-exclusion list catches credential and state file names."""

    def test_excluded_names_are_caught(self):
        """Names carrying secrets, tokens, keys, or state are excluded."""
        excluded_paths = [
            ".env",
            "memory/.env.local",
            "workspace/custom-connectors/custom.x/api_token.txt",
            "workspace/custom-connectors/custom.x/client_secret.json",
            "certificates/server.pem",
            "ssh/id_rsa",
            "workspace/custom-connectors/custom.x/args/context.json",
            "workspace/custom-connectors/custom.x/.write-lock",
            "state.json",
            "memory/__pycache__/cached.pyc",
            "workspace/custom-connectors/custom.x/api_key.json",
            "workspace/custom-connectors/custom.x/apikey.txt",
            "workspace/custom-connectors/custom.x/api-key.txt",
            "workspace/custom-connectors/custom.x/auth.json",
            "workspace/custom-connectors/custom.x/auth.toml",
            "workspace/custom-connectors/custom.x/oauth.json",
            "workspace/custom-connectors/custom.x/.netrc",
            "workspace/custom-connectors/custom.x/.npmrc",
            "workspace/custom-connectors/custom.x/private_key.json",
            "workspace/custom-connectors/custom.x/key.json",
            "workspace/custom-connectors/custom.x/jwt.txt",
            "workspace/custom-connectors/custom.x/access_key.csv",
            "certificates/server.crt",
            "certificates/server.cer",
            "workspace/custom-connectors/custom.x/service_account.json",
            "workspace/custom-connectors/custom.x/service-account.json",
            "workspace/custom-connectors/custom.x/service-account-key.json",
            "workspace/custom-connectors/custom.x/serviceaccount.json",
            "workspace/custom-connectors/custom.x/my-serviceaccount-key.json",
            "workspace/custom-connectors/custom.x/gserviceaccount.json",
            "workspace/custom-connectors/custom.x/firebase-adminsdk-abc123.json",
            "workspace/custom-connectors/custom.x/.envrc",
        ]
        for excluded_path in excluded_paths:
            self.assertTrue(is_hard_excluded(excluded_path), excluded_path)

    def test_ordinary_record_names_are_not_excluded(self):
        """Ordinary record file names pass the hard-exclusion check."""
        allowed_paths = [
            "MEMORY.md",
            "memory/2026-01-01.md",
            "workspace/custom-connectors/custom.x/connector.yaml",
            "workspace/custom-connectors/custom.x/bin/helper.py",
            "workspace/goals/example/GOAL.md",
            # The exclusion list deliberately avoids bare ``key``/``auth``
            # substrings, so ordinary records like these stay collectable.
            "memory/keyboard-shortcuts.md",
            "memory/author-notes.md",
            # A backup copy of an ordinary record is not a credential
            # copy, so the backup-suffix rule leaves it collectable.
            "memory/notes.md.bak",
        ]
        for allowed_path in allowed_paths:
            self.assertFalse(is_hard_excluded(allowed_path), allowed_path)

    def test_auth_store_forms_and_backup_copies_are_caught(self):
        """Known auth-store shapes and credential backup copies are excluded."""
        excluded_paths = [
            "workspace/custom-connectors/custom.x/auth.json.bak",
            "workspace/custom-connectors/custom.x/auth.db",
            "workspace/custom-connectors/custom.x/auth/refresh.json",
            "workspace/custom-connectors/custom.x/api_token.txt.bak",
            "workspace/custom-connectors/custom.x/client_secret.json.old",
            # The exact credential-store name is judged after case
            # normalization and backup-suffix stripping, like the
            # patterns, and the SQLite sidecars of an auth database hold
            # the same rows as the database itself.
            "workspace/custom-connectors/custom.x/AUTH/refresh.json",
            "workspace/custom-connectors/custom.x/auth.bak/refresh.json",
            "workspace/custom-connectors/custom.x/auth.db-wal",
            "workspace/custom-connectors/custom.x/auth.db-shm",
            "workspace/custom-connectors/custom.x/auth.db-journal",
        ]
        for excluded_path in excluded_paths:
            self.assertTrue(is_hard_excluded(excluded_path), excluded_path)

    def test_sqlite_sidecars_are_excluded_for_every_auth_database_name(self):
        """Every SQLite sidecar of every auth database name is excluded."""
        auth_database_names = ("auth.db", "auth.sqlite", "auth.sqlite3")
        sqlite_sidecar_suffixes = ("-wal", "-shm", "-journal")
        for auth_database_name in auth_database_names:
            database_path = "workspace/custom-connectors/custom.x/" + auth_database_name
            self.assertTrue(is_hard_excluded(database_path), database_path)
            for sqlite_sidecar_suffix in sqlite_sidecar_suffixes:
                sidecar_path = database_path + sqlite_sidecar_suffix
                self.assertTrue(is_hard_excluded(sidecar_path), sidecar_path)


class CanonicalRelativePath(unittest.TestCase):
    """Only canonical relative paths pass the shared path validation."""

    def test_non_canonical_paths_are_rejected(self):
        """Traversal, absolute, backslash, and drive paths are rejected."""
        rejected_paths = [
            "",
            "memory/../outside.txt",
            "/absolute/path.txt",
            "memory\\evil.md",
            "C:/windows/path.txt",
            "memory//double-slash.md",
            "memory/./dot-component.md",
            "manifest.json",
        ]
        for rejected_path in rejected_paths:
            self.assertFalse(is_canonical_relative_path(rejected_path), rejected_path)

    def test_canonical_paths_are_accepted(self):
        """Ordinary in-scope relative paths are accepted."""
        accepted_paths = [
            "MEMORY.md",
            "memory/2026-01-01.md",
            "workspace/goals/example/GOAL.md",
            "workspace/custom-connectors/custom.x/manifest.json",
        ]
        for accepted_path in accepted_paths:
            self.assertTrue(is_canonical_relative_path(accepted_path), accepted_path)


class AllowedArchivePath(unittest.TestCase):
    """The restore scope accepts only the documented backup targets."""

    def test_out_of_scope_paths_are_rejected(self):
        """Paths outside the backup scope are rejected."""
        self.assertFalse(is_allowed_archive_path("workspace/goals/example/notes.md"))
        self.assertFalse(is_allowed_archive_path("workspace/other/file.txt"))
        self.assertFalse(is_allowed_archive_path("Downloads/file.txt"))

    def test_goal_files_are_accepted(self):
        """A GOAL.md directly under a goal directory is in scope."""
        self.assertTrue(is_allowed_archive_path("workspace/goals/example/GOAL.md"))


class BackupAndRestore(unittest.TestCase):
    """End-to-end behavior of collection, archiving, and restoration."""

    def setUp(self):
        """Create a temporary dummy home tree for each test."""
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.source_root_directory = os.path.join(self.temporary_directory.name, "home")
        os.makedirs(self.source_root_directory)
        build_dummy_home_tree(self.source_root_directory)

    def test_collection_includes_scope_and_excludes_secrets(self):
        """Collection keeps in-scope files and drops every secret file."""
        collected_paths, skipped_count = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        self.assertIn("MEMORY.md", collected_paths)
        self.assertIn("workspace/goals/example/GOAL.md", collected_paths)
        self.assertIn(
            "workspace/custom-connectors/custom.example/bin/helper.py", collected_paths
        )
        self.assertIn("workspace/cron.d/daily/example.md", collected_paths)
        for collected_path in collected_paths:
            self.assertFalse(is_hard_excluded(collected_path), collected_path)
        self.assertNotIn("workspace/goals/example/notes.md", collected_paths)
        self.assertGreaterEqual(skipped_count, 4)

    def test_symlinked_files_are_not_collected(self):
        """A symbolic link inside the scope is skipped, never followed."""
        link_target_path = write_dummy_file(
            self.temporary_directory.name, "outside.txt", "outside\n"
        )
        os.symlink(
            link_target_path,
            os.path.join(self.source_root_directory, "memory", "linked.md"),
        )
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        self.assertNotIn("memory/linked.md", collected_paths)

    def test_symlinked_goal_directory_is_not_collected(self):
        """A goal directory that is a symbolic link is never followed."""
        outside_goal_directory = os.path.join(
            self.temporary_directory.name, "outside-goal"
        )
        write_dummy_file(outside_goal_directory, "GOAL.md", "outside goal\n")
        os.symlink(
            outside_goal_directory,
            os.path.join(
                self.source_root_directory, "workspace", "goals", "linked-goal"
            ),
        )
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        self.assertNotIn("workspace/goals/linked-goal/GOAL.md", collected_paths)

    def test_symlinked_extra_source_directory_is_not_collected(self):
        """An extra source whose root is a symbolic link is never followed."""
        outside_tree_directory = os.path.join(
            self.temporary_directory.name, "outside-tree"
        )
        write_dummy_file(outside_tree_directory, "note.md", "outside note\n")
        os.symlink(
            outside_tree_directory,
            os.path.join(self.source_root_directory, "memory", "linked-tree"),
        )
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, ["memory/linked-tree"]
        )
        self.assertNotIn("memory/linked-tree/note.md", collected_paths)

    def test_archive_manifest_and_restore_round_trip(self):
        """A backup restored into an empty directory matches the manifest."""
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        manifest_entries = muse_backup.build_manifest_entries(
            self.source_root_directory, collected_paths
        )
        output_directory = os.path.join(self.temporary_directory.name, "output")
        archive_file_path = muse_backup.write_backup_archive(
            self.source_root_directory,
            collected_paths,
            manifest_entries,
            output_directory,
        )
        self.assertTrue(os.path.isfile(archive_file_path + ".sha256"))
        self.assertTrue(os.path.isfile(archive_file_path + ".manifest.json"))
        with zipfile.ZipFile(archive_file_path) as backup_archive:
            archived_names = backup_archive.namelist()
        self.assertIn(MANIFEST_FILE_NAME, archived_names)
        for archived_name in archived_names:
            self.assertFalse(is_hard_excluded(archived_name), archived_name)
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        exit_code = muse_restore.main(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 0)
        for manifest_entry in manifest_entries:
            restored_path = os.path.join(
                destination_root_directory, manifest_entry["path"]
            )
            self.assertTrue(os.path.isfile(restored_path), manifest_entry["path"])

    def test_restore_evacuation_preserves_overwritten_files(self):
        """Overwritten files are evacuated before the restore writes."""
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        manifest_entries = muse_backup.build_manifest_entries(
            self.source_root_directory, collected_paths
        )
        archive_file_path = muse_backup.write_backup_archive(
            self.source_root_directory,
            collected_paths,
            manifest_entries,
            os.path.join(self.temporary_directory.name, "output"),
        )
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        write_dummy_file(destination_root_directory, "MEMORY.md", "current version\n")
        exit_code = muse_restore.main(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 0)
        evacuation_root = os.path.join(
            destination_root_directory, muse_restore.EVACUATION_DIRECTORY_NAME
        )
        evacuated_memory_path = None
        for directory_path, _, file_names in os.walk(evacuation_root):
            if "MEMORY.md" in file_names:
                evacuated_memory_path = os.path.join(directory_path, "MEMORY.md")
        self.assertIsNotNone(evacuated_memory_path)
        with open(evacuated_memory_path, encoding="utf-8") as evacuated_file:
            self.assertEqual(evacuated_file.read(), "current version\n")

    def test_restore_rejects_archive_with_dangerous_member(self):
        """An archive holding a traversal path is rejected as a whole."""
        malicious_archive_path = os.path.join(
            self.temporary_directory.name, "malicious.zip"
        )
        manifest_document = {
            "format": 1,
            "files": [{"path": "../escape.txt", "sha256": "0" * 64, "size": 4}],
        }
        with zipfile.ZipFile(malicious_archive_path, "w") as malicious_archive:
            malicious_archive.writestr("../escape.txt", "evil")
            malicious_archive.writestr(
                MANIFEST_FILE_NAME, json.dumps(manifest_document)
            )
        exit_code = muse_restore.main(
            [
                "--archive",
                malicious_archive_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertFalse(
            os.path.exists(os.path.join(self.temporary_directory.name, "escape.txt"))
        )

    def test_restore_rejects_archive_with_hard_excluded_member(self):
        """An archive holding a secret-named member is rejected as a whole."""
        secret_archive_path = os.path.join(self.temporary_directory.name, "secret.zip")
        manifest_document = {
            "format": 1,
            "files": [
                {"path": "memory/api_token.txt", "sha256": "0" * 64, "size": 4}
            ],
        }
        with zipfile.ZipFile(secret_archive_path, "w") as secret_archive:
            secret_archive.writestr("memory/api_token.txt", "evil")
            secret_archive.writestr(MANIFEST_FILE_NAME, json.dumps(manifest_document))
        exit_code = muse_restore.main(
            [
                "--archive",
                secret_archive_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)

    def build_round_trip_archive(self):
        """Build a backup archive of the dummy home tree.

        Returns:
            The path of the written archive.
        """
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        manifest_entries = muse_backup.build_manifest_entries(
            self.source_root_directory, collected_paths
        )
        return muse_backup.write_backup_archive(
            self.source_root_directory,
            collected_paths,
            manifest_entries,
            os.path.join(self.temporary_directory.name, "output"),
        )

    def test_symlinked_workspace_directory_is_not_collected(self):
        """A workspace directory that is a symbolic link is never followed."""
        linked_home_directory = os.path.join(
            self.temporary_directory.name, "linked-home"
        )
        os.makedirs(linked_home_directory)
        write_dummy_file(linked_home_directory, "MEMORY.md", "memory\n")
        outside_workspace_directory = os.path.join(
            self.temporary_directory.name, "outside-workspace"
        )
        write_dummy_file(
            outside_workspace_directory,
            "custom-skills/example/SKILL.md",
            "outside skill\n",
        )
        write_dummy_file(
            outside_workspace_directory, "goals/example/GOAL.md", "outside goal\n"
        )
        os.symlink(
            outside_workspace_directory,
            os.path.join(linked_home_directory, "workspace"),
        )
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            linked_home_directory, []
        )
        self.assertIn("MEMORY.md", collected_paths)
        self.assertNotIn(
            "workspace/custom-skills/example/SKILL.md", collected_paths
        )
        self.assertNotIn("workspace/goals/example/GOAL.md", collected_paths)

    def test_symlinked_goals_directory_is_not_collected(self):
        """A goals directory that is a symbolic link is never followed."""
        linked_home_directory = os.path.join(
            self.temporary_directory.name, "goals-linked-home"
        )
        os.makedirs(os.path.join(linked_home_directory, "workspace"))
        write_dummy_file(linked_home_directory, "MEMORY.md", "memory\n")
        outside_goals_directory = os.path.join(
            self.temporary_directory.name, "outside-goals"
        )
        write_dummy_file(
            outside_goals_directory, "example/GOAL.md", "outside goal\n"
        )
        os.symlink(
            outside_goals_directory,
            os.path.join(linked_home_directory, "workspace", "goals"),
        )
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            linked_home_directory, []
        )
        self.assertIn("MEMORY.md", collected_paths)
        self.assertNotIn("workspace/goals/example/GOAL.md", collected_paths)

    def test_restore_rejects_evacuation_root_symbolic_link(self):
        """A linked evacuation directory rejects the restore before writing."""
        archive_file_path = self.build_round_trip_archive()
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        write_dummy_file(destination_root_directory, "MEMORY.md", "current version\n")
        outside_directory = os.path.join(
            self.temporary_directory.name, "outside-evacuation"
        )
        os.makedirs(outside_directory)
        os.symlink(
            outside_directory,
            os.path.join(
                destination_root_directory, muse_restore.EVACUATION_DIRECTORY_NAME
            ),
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(os.listdir(outside_directory), [])
        with open(
            os.path.join(destination_root_directory, "MEMORY.md"),
            encoding="utf-8",
        ) as destination_file:
            self.assertEqual(destination_file.read(), "current version\n")

    def test_restore_rejects_destination_file_symbolic_link(self):
        """A destination file that is a symbolic link rejects the restore."""
        archive_file_path = self.build_round_trip_archive()
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        os.makedirs(destination_root_directory)
        outside_file_path = write_dummy_file(
            self.temporary_directory.name, "outside.txt", "outside original\n"
        )
        destination_link_path = os.path.join(destination_root_directory, "MEMORY.md")
        os.symlink(outside_file_path, destination_link_path)
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertTrue(os.path.islink(destination_link_path))
        with open(outside_file_path, encoding="utf-8") as outside_file:
            self.assertEqual(outside_file.read(), "outside original\n")

    def test_restore_rejects_destination_parent_symbolic_link(self):
        """A linked directory on a destination path rejects the restore."""
        archive_file_path = self.build_round_trip_archive()
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        os.makedirs(destination_root_directory)
        outside_directory = os.path.join(self.temporary_directory.name, "outside-dir")
        os.makedirs(outside_directory)
        os.symlink(
            outside_directory, os.path.join(destination_root_directory, "memory")
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertEqual(os.listdir(outside_directory), [])

    def test_restore_rejects_absolute_path_member(self):
        """An archive holding an absolute-path member is rejected."""
        archive_file_path = os.path.join(self.temporary_directory.name, "abs.zip")
        build_custom_archive(
            archive_file_path,
            {"/tmp/escape.txt": "evil"},
            [{"path": "/tmp/escape.txt", "sha256": "0" * 64, "size": 4}],
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)

    def test_restore_rejects_out_of_scope_member(self):
        """An archive holding an out-of-scope member is rejected."""
        archive_file_path = os.path.join(
            self.temporary_directory.name, "out-of-scope.zip"
        )
        build_custom_archive(
            archive_file_path,
            {"Downloads/file.txt": "evil"},
            [{"path": "Downloads/file.txt", "sha256": "0" * 64, "size": 4}],
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)

    def test_restore_rejects_member_missing_from_manifest(self):
        """A member the manifest does not list rejects the whole archive."""
        archive_file_path = os.path.join(
            self.temporary_directory.name, "unlisted.zip"
        )
        memory_content = "memory\n"
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": memory_content, "memory/extra.md": "extra\n"},
            [
                {
                    "path": "MEMORY.md",
                    "sha256": muse_backup.compute_sha256_hexdigest(
                        os.path.join(self.source_root_directory, "MEMORY.md")
                    ),
                    "size": len(memory_content),
                }
            ],
        )
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertFalse(os.path.exists(destination_root_directory))

    def test_restore_rejects_manifest_entry_missing_from_archive(self):
        """A manifest entry with no archive member rejects the archive."""
        archive_file_path = os.path.join(self.temporary_directory.name, "missing.zip")
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": "memory\n"},
            [
                {"path": "MEMORY.md", "sha256": "0" * 64, "size": 7},
                {"path": "memory/missing.md", "sha256": "0" * 64, "size": 4},
            ],
        )
        exit_code, _, captured_standard_error = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertIn("memory/missing.md", captured_standard_error)

    def test_extra_source_parent_reference_is_not_collected(self):
        """An extra source escaping through ``..`` is never collected."""
        write_dummy_file(self.source_root_directory, "outside.txt", "outside\n")
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, ["memory/../outside.txt"]
        )
        self.assertNotIn("memory/../outside.txt", collected_paths)
        self.assertNotIn("outside.txt", collected_paths)

    def test_extra_source_warning_withholds_excluded_name(self):
        """A missing excluded extra source is not named in the warning."""
        exit_code, _, captured_standard_error = run_backup_capturing_output(
            [
                "--source-root",
                self.source_root_directory,
                "--extra-source",
                "memory/secret_missing.txt",
            ]
        )
        self.assertEqual(exit_code, 0)
        self.assertNotIn("secret_missing", captured_standard_error)

    def test_parent_symlink_swap_before_hashing_aborts(self):
        """A parent directory swapped for a link aborts manifest building."""
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        self.assertIn("memory/people/INDEX.md", collected_paths)
        outside_directory = os.path.join(self.temporary_directory.name, "outside")
        write_dummy_file(outside_directory, "INDEX.md", "outside index\n")
        people_directory = os.path.join(self.source_root_directory, "memory", "people")
        os.rename(people_directory, people_directory + "-real")
        os.symlink(outside_directory, people_directory)
        with self.assertRaises(RuntimeError):
            muse_backup.build_manifest_entries(
                self.source_root_directory, ["memory/people/INDEX.md"]
            )

    def test_parent_symlink_swap_before_writing_aborts(self):
        """A parent directory swapped for a link aborts archive writing."""
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        manifest_entries = muse_backup.build_manifest_entries(
            self.source_root_directory, collected_paths
        )
        outside_directory = os.path.join(self.temporary_directory.name, "outside")
        write_dummy_file(outside_directory, "INDEX.md", "outside index\n")
        people_directory = os.path.join(self.source_root_directory, "memory", "people")
        os.rename(people_directory, people_directory + "-real")
        os.symlink(outside_directory, people_directory)
        with self.assertRaises(RuntimeError):
            muse_backup.write_backup_archive(
                self.source_root_directory,
                collected_paths,
                manifest_entries,
                os.path.join(self.temporary_directory.name, "output"),
            )

    def test_archive_write_detects_source_change_after_hashing(self):
        """A source file changed after hashing fails the backup run."""
        collected_paths, _ = muse_backup.collect_candidate_relative_paths(
            self.source_root_directory, []
        )
        manifest_entries = muse_backup.build_manifest_entries(
            self.source_root_directory, collected_paths
        )
        write_dummy_file(
            self.source_root_directory, "memory/2026-01-01.md", "changed content\n"
        )
        output_directory = os.path.join(self.temporary_directory.name, "output")
        with self.assertRaises(RuntimeError):
            muse_backup.write_backup_archive(
                self.source_root_directory,
                collected_paths,
                manifest_entries,
                output_directory,
            )
        self.assertEqual(os.listdir(output_directory), [])

    def test_restore_rejects_manifest_listing_reserved_member(self):
        """A manifest listing manifest.json as a file rejects the archive."""
        archive_file_path = os.path.join(self.temporary_directory.name, "reserved.zip")
        memory_content = "memory\n"
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": memory_content},
            [
                {
                    "path": "MEMORY.md",
                    "sha256": compute_bytes_sha256_hexdigest(
                        memory_content.encode()
                    ),
                    "size": len(memory_content),
                },
                {"path": "manifest.json", "sha256": "0" * 64, "size": 1},
            ],
        )
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertFalse(
            os.path.exists(os.path.join(destination_root_directory, "manifest.json"))
        )

    def test_restore_rejects_backslash_member(self):
        """An archive member using backslash separators is rejected."""
        archive_file_path = os.path.join(self.temporary_directory.name, "backslash.zip")
        member_content = "evil"
        build_custom_archive(
            archive_file_path,
            {"memory\\evil.md": member_content},
            [
                {
                    "path": "memory\\evil.md",
                    "sha256": compute_bytes_sha256_hexdigest(
                        member_content.encode()
                    ),
                    "size": len(member_content),
                }
            ],
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)

    def test_restore_rejects_wrong_hash_without_overwriting(self):
        """A wrong manifest hash fails dry-run and never overwrites files."""
        archive_file_path = os.path.join(self.temporary_directory.name, "badhash.zip")
        replacement_content = "replacement\n"
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": replacement_content},
            [
                {
                    "path": "MEMORY.md",
                    "sha256": "0" * 64,
                    "size": len(replacement_content),
                }
            ],
        )
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        write_dummy_file(destination_root_directory, "MEMORY.md", "current\n")
        dry_run_exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
            ]
        )
        self.assertEqual(dry_run_exit_code, 1)
        execute_exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(execute_exit_code, 1)
        with open(
            os.path.join(destination_root_directory, "MEMORY.md"),
            encoding="utf-8",
        ) as destination_file:
            self.assertEqual(destination_file.read(), "current\n")

    def test_restore_rejects_corrupted_member_data(self):
        """Member bytes damaged after archiving fail the restore dry-run."""
        archive_file_path = os.path.join(self.temporary_directory.name, "corrupt.zip")
        member_content = "restored content that will be damaged\n"
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": member_content},
            [
                {
                    "path": "MEMORY.md",
                    "sha256": compute_bytes_sha256_hexdigest(
                        member_content.encode()
                    ),
                    "size": len(member_content),
                }
            ],
        )
        with open(archive_file_path, "rb") as archive_file:
            archive_bytes = bytearray(archive_file.read())
        content_offset = archive_bytes.find(b"restored content")
        self.assertGreater(content_offset, 0)
        archive_bytes[content_offset] = ord("X")
        with open(archive_file_path, "wb") as archive_file:
            archive_file.write(archive_bytes)
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
            ]
        )
        self.assertEqual(exit_code, 1)

    def test_restore_rejects_hardlinked_destination(self):
        """A destination file with another hard link is never overwritten."""
        archive_file_path = self.build_round_trip_archive()
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        os.makedirs(destination_root_directory)
        shared_file_path = write_dummy_file(
            self.temporary_directory.name, "shared.txt", "shared original\n"
        )
        os.link(
            shared_file_path, os.path.join(destination_root_directory, "MEMORY.md")
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        with open(shared_file_path, encoding="utf-8") as shared_file:
            self.assertEqual(shared_file.read(), "shared original\n")

    def test_restore_rejects_conflicting_manifest_paths(self):
        """Manifest paths where one prefixes another reject the archive."""
        archive_file_path = os.path.join(self.temporary_directory.name, "conflict.zip")
        file_content = "file\n"
        note_content = "note\n"
        build_custom_archive(
            archive_file_path,
            {"memory": file_content, "memory/note.md": note_content},
            [
                {
                    "path": "memory",
                    "sha256": compute_bytes_sha256_hexdigest(file_content.encode()),
                    "size": len(file_content),
                },
                {
                    "path": "memory/note.md",
                    "sha256": compute_bytes_sha256_hexdigest(note_content.encode()),
                    "size": len(note_content),
                },
            ],
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)

    def test_restore_rejects_destination_parent_that_is_a_file(self):
        """An existing regular file blocking a destination directory fails."""
        archive_file_path = self.build_round_trip_archive()
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        write_dummy_file(destination_root_directory, "memory", "blocking file\n")
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        with open(
            os.path.join(destination_root_directory, "memory"), encoding="utf-8"
        ) as blocking_file:
            self.assertEqual(blocking_file.read(), "blocking file\n")

    def test_restore_rejects_conflicting_paths_separated_in_sorted_order(self):
        """A prefix conflict is caught even when another name sorts between."""
        archive_file_path = os.path.join(
            self.temporary_directory.name, "conflict-separated.zip"
        )
        member_contents = {
            "memory/a": "file\n",
            "memory/a-": "separator\n",
            "memory/a/b": "note\n",
        }
        build_custom_archive(
            archive_file_path,
            member_contents,
            [
                {
                    "path": member_path,
                    "sha256": compute_bytes_sha256_hexdigest(
                        member_content.encode()
                    ),
                    "size": len(member_content),
                }
                for member_path, member_content in member_contents.items()
            ],
        )
        destination_root_directory = os.path.join(
            self.temporary_directory.name, "restored"
        )
        exit_code, _, _ = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                destination_root_directory,
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertFalse(os.path.exists(destination_root_directory))

    def test_restore_withholds_hard_excluded_manifest_path_in_errors(self):
        """A missing hard-excluded manifest entry is never named in errors."""
        archive_file_path = os.path.join(
            self.temporary_directory.name, "withheld.zip"
        )
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": "memory\n"},
            [
                {"path": "MEMORY.md", "sha256": "0" * 64, "size": 7},
                {
                    "path": "memory/api_token.txt",
                    "sha256": "0" * 64,
                    "size": 4,
                },
            ],
        )
        exit_code, _, captured_standard_error = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertNotIn("api_token", captured_standard_error)

    def test_restore_withholds_unlisted_hard_excluded_member_in_errors(self):
        """An unlisted hard-excluded member is never named in errors."""
        archive_file_path = os.path.join(
            self.temporary_directory.name, "withheld-member.zip"
        )
        memory_content = "memory\n"
        build_custom_archive(
            archive_file_path,
            {"MEMORY.md": memory_content, "memory/api_token.txt": "evil"},
            [
                {
                    "path": "MEMORY.md",
                    "sha256": compute_bytes_sha256_hexdigest(
                        memory_content.encode()
                    ),
                    "size": len(memory_content),
                }
            ],
        )
        exit_code, _, captured_standard_error = run_restore_capturing_output(
            [
                "--archive",
                archive_file_path,
                "--destination-root",
                os.path.join(self.temporary_directory.name, "restored"),
                "--execute",
            ]
        )
        self.assertEqual(exit_code, 1)
        self.assertNotIn("api_token", captured_standard_error)


if __name__ == "__main__":
    unittest.main()

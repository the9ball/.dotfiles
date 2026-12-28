"""Restore a Muse home backup archive created by ``muse_backup.py``.

The restore is dry-run by default: it validates the archive and lists
what would be written. With ``--execute`` it writes the files under the
destination root, first evacuating any existing file it would overwrite
into ``.muse-backup-evacuated/<timestamp>/`` under the destination root,
and finally verifies every restored file against the manifest.

Validation is fail-closed for the whole archive: an absolute path, a
path containing ``..``, a hard-excluded path, a path outside the backup
scope, or a member missing from the manifest rejects the entire archive
before anything is written. A symbolic link anywhere along a
destination path likewise rejects the restore, so restored content can
never be written through a link to somewhere outside the destination.
The same link check covers the evacuation paths, so an overwritten
file's preserved copy cannot be written outside the destination either.
"""

import argparse
import json
import os
import shutil
import sys
import zipfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backup_common import (  # noqa: E402
    MANIFEST_FILE_NAME,
    compute_sha256_hexdigest,
    is_allowed_archive_path,
    is_hard_excluded,
)

EVACUATION_DIRECTORY_NAME = ".muse-backup-evacuated"


def validate_archive_member_paths(member_names, manifest_entries):
    """Validate archive member paths against every restore safety rule.

    Args:
        member_names: Names of all members stored in the archive.
        manifest_entries: Manifest entries parsed from the archive.

    Returns:
        A list of human-readable problems; empty when the archive is safe
        to restore. Problem texts never echo hard-excluded paths.
    """
    validation_problems = []
    manifest_paths = [manifest_entry["path"] for manifest_entry in manifest_entries]
    if len(manifest_paths) != len(set(manifest_paths)):
        validation_problems.append("manifest contains duplicate paths")
    manifest_path_set = set(manifest_paths)
    for member_name in member_names:
        if member_name == MANIFEST_FILE_NAME:
            continue
        if member_name.startswith("/") or member_name.startswith("\\"):
            validation_problems.append("archive contains an absolute path")
            continue
        if ".." in member_name.split("/"):
            validation_problems.append("archive contains a parent-directory reference")
            continue
        if is_hard_excluded(member_name):
            validation_problems.append(
                "archive contains a hard-excluded path (path withheld)"
            )
            continue
        if not is_allowed_archive_path(member_name):
            validation_problems.append(
                "archive contains an out-of-scope path: " + member_name
            )
            continue
        if member_name not in manifest_path_set:
            validation_problems.append(
                "archive member is missing from the manifest: " + member_name
            )
    for manifest_path in manifest_path_set:
        if manifest_path not in member_names:
            if is_hard_excluded(manifest_path):
                # Same withholding as the member-side branch above: a
                # hard-excluded path must not reach a log through the
                # manifest side either.
                validation_problems.append(
                    "manifest entry is missing from the archive (path withheld)"
                )
            else:
                validation_problems.append(
                    "manifest entry is missing from the archive: " + manifest_path
                )
    return validation_problems


def load_manifest_entries(backup_archive):
    """Load and parse the manifest stored inside an open backup archive.

    Args:
        backup_archive: An open ``zipfile.ZipFile`` for reading.

    Returns:
        The list of manifest entry dictionaries.

    Raises:
        ValueError: When the manifest is absent or malformed.
    """
    if MANIFEST_FILE_NAME not in backup_archive.namelist():
        raise ValueError("archive does not contain " + MANIFEST_FILE_NAME)
    manifest_document = json.loads(
        backup_archive.read(MANIFEST_FILE_NAME).decode("utf-8")
    )
    manifest_entries = manifest_document.get("files")
    if not isinstance(manifest_entries, list):
        raise ValueError("manifest has no file list")
    for manifest_entry in manifest_entries:
        if not isinstance(manifest_entry, dict) or not all(
            manifest_entry.get(field_name) for field_name in ("path", "sha256")
        ):
            raise ValueError("manifest contains a malformed entry")
    return manifest_entries


def verify_archive_hash_sidecar(archive_file_path):
    """Verify the archive against its ``.sha256`` sidecar file when present.

    Args:
        archive_file_path: Path of the backup archive.

    Returns:
        True when the sidecar is absent or matches, False on a mismatch.
    """
    sidecar_file_path = archive_file_path + ".sha256"
    if not os.path.isfile(sidecar_file_path):
        return True
    with open(sidecar_file_path, encoding="utf-8") as sidecar_file:
        expected_hexdigest = sidecar_file.read().split()[0].strip().lower()
    return compute_sha256_hexdigest(archive_file_path) == expected_hexdigest


def find_destination_symbolic_link_problems(
    destination_root_directory, manifest_entries
):
    """Find symbolic links among the destination paths a restore would write.

    Every component from the destination root itself down to each target
    file's parent directory, plus the target file itself, is checked:
    writing through any of those links would place restored content
    outside the destination root, and evacuating a linked file would copy
    the link target instead of preserving the file being replaced.

    Args:
        destination_root_directory: Directory the restore writes under.
        manifest_entries: Manifest entries whose paths would be written.

    Returns:
        A list of human-readable problems; empty when no component of
        any destination path is a symbolic link.
    """
    symbolic_link_problems = []
    if os.path.islink(destination_root_directory):
        symbolic_link_problems.append(
            "destination root is a symbolic link; refusing to restore"
        )
        return symbolic_link_problems
    reported_relative_paths = set()
    for manifest_entry in manifest_entries:
        relative_path = manifest_entry["path"]
        if relative_path in reported_relative_paths:
            continue
        candidate_path = destination_root_directory
        # Walk the components cumulatively so a linked intermediate
        # directory is reported for the file whose write would use it.
        for path_component in relative_path.split("/"):
            candidate_path = os.path.join(candidate_path, path_component)
            if os.path.islink(candidate_path):
                symbolic_link_problems.append(
                    "destination path contains a symbolic link: " + relative_path
                )
                reported_relative_paths.add(relative_path)
                break
    return symbolic_link_problems


def find_evacuation_symbolic_link_problems(
    destination_root_directory, relative_paths, timestamp_text
):
    """Find symbolic links among the evacuation paths a restore would write.

    The evacuation directory lives under the destination root, outside
    the manifest paths the destination check covers, so it needs the
    same cumulative component check: a linked evacuation directory, a
    linked component under it, or a pre-placed link at an evacuated
    file's own path would make ``shutil.copy2`` write the preserved copy
    outside the destination root or overwrite the link target.

    Args:
        destination_root_directory: Directory the restore writes under.
        relative_paths: Manifest paths whose existing destination files
            would be evacuated before being overwritten.
        timestamp_text: Timestamp naming this restore's evacuation
            subdirectory.

    Returns:
        A list of human-readable problems; empty when no component of
        any evacuation path is a symbolic link.
    """
    symbolic_link_problems = []
    for relative_path in relative_paths:
        candidate_path = destination_root_directory
        # Walk the components cumulatively, from the evacuation root
        # down to the evacuated file itself.
        evacuation_components = [EVACUATION_DIRECTORY_NAME, timestamp_text]
        evacuation_components += relative_path.split("/")
        for path_component in evacuation_components:
            candidate_path = os.path.join(candidate_path, path_component)
            if os.path.islink(candidate_path):
                symbolic_link_problems.append(
                    "evacuation path contains a symbolic link: " + relative_path
                )
                break
    return symbolic_link_problems


def restore_archive(archive_file_path, destination_root_directory):
    """Restore every manifest file from an archive under a destination root.

    Args:
        archive_file_path: Path of the backup archive.
        destination_root_directory: Directory the stored relative paths
            are written under.

    Returns:
        A tuple of the number of restored files, the evacuation directory
        used (or None when nothing was overwritten), and a list of
        manifest verification problems found after writing.

    Raises:
        RuntimeError: When any component of a destination path or an
            evacuation path is a symbolic link, so nothing is written
            through the link.
    """
    timestamp_text = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    evacuation_directory = None
    restored_file_count = 0
    with zipfile.ZipFile(archive_file_path) as backup_archive:
        manifest_entries = load_manifest_entries(backup_archive)
        symbolic_link_problems = find_destination_symbolic_link_problems(
            destination_root_directory, manifest_entries
        )
        if symbolic_link_problems:
            raise RuntimeError("; ".join(symbolic_link_problems))
        # Evacuation paths are checked before anything is written, with
        # the same fail-closed rule as the destination paths themselves.
        evacuation_relative_paths = [
            manifest_entry["path"]
            for manifest_entry in manifest_entries
            if os.path.isfile(
                os.path.join(destination_root_directory, manifest_entry["path"])
            )
        ]
        evacuation_link_problems = find_evacuation_symbolic_link_problems(
            destination_root_directory, evacuation_relative_paths, timestamp_text
        )
        if evacuation_link_problems:
            raise RuntimeError("; ".join(evacuation_link_problems))
        for manifest_entry in manifest_entries:
            relative_path = manifest_entry["path"]
            destination_file_path = os.path.join(
                destination_root_directory, relative_path
            )
            if os.path.isfile(destination_file_path):
                if evacuation_directory is None:
                    evacuation_directory = os.path.join(
                        destination_root_directory,
                        EVACUATION_DIRECTORY_NAME,
                        timestamp_text,
                    )
                evacuated_file_path = os.path.join(
                    evacuation_directory, relative_path
                )
                os.makedirs(os.path.dirname(evacuated_file_path), exist_ok=True)
                shutil.copy2(destination_file_path, evacuated_file_path)
            os.makedirs(os.path.dirname(destination_file_path), exist_ok=True)
            with open(destination_file_path, "wb") as destination_file:
                destination_file.write(backup_archive.read(relative_path))
            restored_file_count += 1
    verification_problems = []
    for manifest_entry in manifest_entries:
        restored_file_path = os.path.join(
            destination_root_directory, manifest_entry["path"]
        )
        # The chunked file hasher keeps memory use flat on large files,
        # and the size check catches a truncated write even before the
        # digests are compared.
        expected_size = manifest_entry.get("size")
        if expected_size is not None and os.path.getsize(
            restored_file_path
        ) != expected_size:
            verification_problems.append(
                "size mismatch after restore: " + manifest_entry["path"]
            )
            continue
        actual_hexdigest = compute_sha256_hexdigest(restored_file_path)
        if actual_hexdigest != manifest_entry["sha256"]:
            verification_problems.append(
                "hash mismatch after restore: " + manifest_entry["path"]
            )
    return restored_file_count, evacuation_directory, verification_problems


def parse_command_line_arguments(argument_list):
    """Parse command-line arguments for the restore tool.

    Args:
        argument_list: Argument list excluding the program name.

    Returns:
        The parsed argument namespace.
    """
    argument_parser = argparse.ArgumentParser(
        description="Restore a Muse home backup (dry-run by default)."
    )
    argument_parser.add_argument("--archive", required=True, help="backup zip to restore")
    argument_parser.add_argument(
        "--destination-root",
        default=os.path.expanduser("~"),
        help="directory treated as the home directory (default: ~)",
    )
    argument_parser.add_argument(
        "--execute",
        action="store_true",
        help="actually write files; without this flag only a dry-run is shown",
    )
    return argument_parser.parse_args(argument_list)


def main(argument_list=None):
    """Run the restore tool.

    Args:
        argument_list: Optional argument list excluding the program name.

    Returns:
        Process exit code: 0 on success, 1 on any validation or
        verification failure.
    """
    parsed_arguments = parse_command_line_arguments(
        sys.argv[1:] if argument_list is None else argument_list
    )
    archive_file_path = os.path.abspath(parsed_arguments.archive)
    if not verify_archive_hash_sidecar(archive_file_path):
        print("error: archive hash does not match its .sha256 sidecar", file=sys.stderr)
        return 1
    try:
        with zipfile.ZipFile(archive_file_path) as backup_archive:
            manifest_entries = load_manifest_entries(backup_archive)
            member_names = [
                member_name
                for member_name in backup_archive.namelist()
                if not member_name.endswith("/")
            ]
    except (ValueError, zipfile.BadZipFile) as archive_error:
        print("error: " + str(archive_error), file=sys.stderr)
        return 1
    validation_problems = validate_archive_member_paths(member_names, manifest_entries)
    if validation_problems:
        for validation_problem in validation_problems:
            print("error: " + validation_problem, file=sys.stderr)
        return 1
    print("files to restore: " + str(len(manifest_entries)))
    for manifest_entry in manifest_entries:
        print("  " + manifest_entry["path"])
    if not parsed_arguments.execute:
        print("dry-run: no files were written. Re-run with --execute to restore.")
        return 0
    destination_root_directory = os.path.abspath(parsed_arguments.destination_root)
    try:
        restored_file_count, evacuation_directory, verification_problems = (
            restore_archive(archive_file_path, destination_root_directory)
        )
    except RuntimeError as runtime_error:
        print("error: " + str(runtime_error), file=sys.stderr)
        return 1
    print("restored files: " + str(restored_file_count))
    if evacuation_directory is not None:
        print("overwritten files evacuated to: " + evacuation_directory)
    if verification_problems:
        for verification_problem in verification_problems:
            print("error: " + verification_problem, file=sys.stderr)
        return 1
    print("manifest verification: all files match")
    return 0


if __name__ == "__main__":
    sys.exit(main())

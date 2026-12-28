"""Restore a Muse home backup archive created by ``muse_backup.py``.

The restore is dry-run by default: it validates the archive and lists
what would be written. With ``--execute`` it writes the files under the
destination root, first evacuating any existing file it would overwrite
into ``.muse-backup-evacuated/<timestamp>/`` under the destination root,
and finally verifies every restored file against the manifest.

Validation is fail-closed for the whole archive: a non-canonical path
(an absolute path, a ``..`` or ``.`` component, a backslash, a drive
prefix), a hard-excluded path, a path outside the backup scope, the
reserved manifest member listed as a regular file, or a member missing
from the manifest rejects the entire archive before anything is
written. Every member's size and SHA-256 are also verified against the
manifest before anything is written, in dry-run and execute mode
alike, so a damaged archive cannot overwrite current files and only
then turn out to be broken. A symbolic link anywhere along a
destination path likewise rejects the restore, so restored content can
never be written through a link to somewhere outside the destination.
The same link check covers the evacuation paths, so an overwritten
file's preserved copy cannot be written outside the destination either.
Existing destination files that are not ordinary single-link files are
rejected, and each file is replaced through a verified temporary file
in the same directory, so a restore never modifies an existing inode
in place or leaves a truncated file behind. The restored file receives
the basic permission bits stored in its archive entry (special bits
such as setuid are never restored), so an executable record stays
executable instead of silently coming back unreadable for its owner.
The evacuation directory for one restore is created exclusively: when
the same second's directory already exists, the restore aborts instead
of overwriting the copies an earlier restore preserved there.
"""

import argparse
import json
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backup_common import (  # noqa: E402
    MANIFEST_FILE_NAME,
    compute_sha256_hexdigest,
    compute_stream_sha256_hexdigest_and_size,
    find_canonical_relative_path_problems,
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
    member_name_set = set(member_names)
    if len(member_names) != len(member_name_set):
        validation_problems.append("archive contains duplicate members")

    def append_path_problems(path_to_check, subject_description):
        """Append the safety problems of one member or manifest path.

        The canonical-form problems are reported without the path
        itself, and hard-excluded paths are never echoed, so a rejected
        path cannot reach a log through an error message.
        """
        canonical_problems = find_canonical_relative_path_problems(path_to_check)
        for canonical_problem in canonical_problems:
            validation_problems.append(
                subject_description + " is not a canonical relative path: "
                + canonical_problem
            )
        if canonical_problems:
            return
        if is_hard_excluded(path_to_check):
            validation_problems.append(
                subject_description + " is a hard-excluded path (path withheld)"
            )
            return
        if not is_allowed_archive_path(path_to_check):
            validation_problems.append(
                subject_description + " is outside the backup scope: "
                + path_to_check
            )

    for member_name in member_names:
        if member_name == MANIFEST_FILE_NAME:
            continue
        append_path_problems(member_name, "archive member")
        if member_name not in manifest_path_set:
            if is_hard_excluded(member_name):
                # Same withholding as the path-problem branch above: a
                # hard-excluded path must not reach a log through a
                # follow-on error either.
                validation_problems.append(
                    "archive member is missing from the manifest "
                    "(path withheld)"
                )
            else:
                validation_problems.append(
                    "archive member is missing from the manifest: " + member_name
                )
    for manifest_path in manifest_path_set:
        # Manifest paths are validated on their own, not only through
        # the member side: an entry naming the reserved manifest member
        # or a non-canonical path must be rejected even though the
        # member-side loop skips the control member itself.
        append_path_problems(manifest_path, "manifest entry")
        if manifest_path not in member_name_set:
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
    # A stored file and a stored directory cannot share one name space:
    # when one manifest path is a prefix of another, the shorter one
    # would have to be both a file and a directory at restore time.
    # Every component-wise ancestor is looked up in the path set, because
    # comparing only neighbours in sorted order misses a conflict when an
    # unrelated name sorts between the two conflicting paths.
    has_conflicting_paths = False
    for manifest_path in manifest_path_set:
        path_components = manifest_path.split("/")
        for ancestor_component_count in range(1, len(path_components)):
            ancestor_path = "/".join(path_components[:ancestor_component_count])
            if ancestor_path in manifest_path_set:
                has_conflicting_paths = True
                break
        if has_conflicting_paths:
            break
    if has_conflicting_paths:
        validation_problems.append(
            "manifest contains conflicting paths: one path is a prefix "
            "of another"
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
        sha256_hexdigest = manifest_entry["sha256"]
        if (
            not isinstance(manifest_entry["path"], str)
            or not isinstance(sha256_hexdigest, str)
            or len(sha256_hexdigest) != 64
            or any(
                hexdigit_character not in "0123456789abcdefABCDEF"
                for hexdigit_character in sha256_hexdigest
            )
        ):
            raise ValueError("manifest contains a malformed entry")
        manifest_entry_size = manifest_entry.get("size")
        if manifest_entry_size is not None and (
            not isinstance(manifest_entry_size, int)
            or isinstance(manifest_entry_size, bool)
            or manifest_entry_size < 0
        ):
            raise ValueError("manifest contains a malformed entry")
    return manifest_entries


def verify_archive_member_contents(backup_archive, manifest_entries):
    """Verify every member's stored bytes against the manifest.

    This runs before anything is written, in dry-run and execute mode
    alike: a wrong size, a wrong digest, or an unreadable member (for
    example a damaged archive failing its CRC check) rejects the whole
    archive while the destination is still untouched.

    Args:
        backup_archive: An open ``zipfile.ZipFile`` for reading.
        manifest_entries: Manifest entries parsed from the archive.

    Returns:
        A list of human-readable problems; empty when every member's
        size and SHA-256 digest match its manifest entry.
    """
    content_problems = []
    for manifest_entry in manifest_entries:
        relative_path = manifest_entry["path"]
        try:
            with backup_archive.open(relative_path) as member_stream:
                (
                    actual_hexdigest,
                    actual_size,
                ) = compute_stream_sha256_hexdigest_and_size(member_stream)
        except (zipfile.BadZipFile, RuntimeError, OSError):
            content_problems.append(
                "archive member cannot be read intact: " + relative_path
            )
            continue
        expected_size = manifest_entry.get("size")
        if expected_size is not None and actual_size != expected_size:
            content_problems.append(
                "archive member size does not match the manifest: "
                + relative_path
            )
            continue
        if actual_hexdigest != manifest_entry["sha256"].lower():
            content_problems.append(
                "archive member hash does not match the manifest: "
                + relative_path
            )
    return content_problems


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


def find_destination_path_problems(destination_root_directory, manifest_entries):
    """Find unusable destination paths before a restore writes anything.

    A destination that already holds something the restore cannot safely
    replace — a directory, a non-regular file, or a regular file with
    additional hard links, whose in-place rewrite would also change the
    other linked file — rejects the restore. The same applies when an
    existing parent component of a destination path is not a directory,
    because the file could not be placed under it at all.

    Args:
        destination_root_directory: Directory the restore writes under.
        manifest_entries: Manifest entries whose paths would be written.

    Returns:
        A list of human-readable problems; empty when every destination
        path is absent or holds an ordinary single-link regular file.
    """
    destination_path_problems = []
    for manifest_entry in manifest_entries:
        relative_path = manifest_entry["path"]
        destination_file_path = os.path.join(
            destination_root_directory, relative_path
        )
        parent_path = destination_root_directory
        parent_conflict_found = False
        # Each existing parent component must be a directory; a regular
        # file in the middle of the path makes the destination unusable
        # no matter what the final component holds.
        for path_component in relative_path.split("/")[:-1]:
            parent_path = os.path.join(parent_path, path_component)
            if os.path.lexists(parent_path) and not os.path.isdir(parent_path):
                destination_path_problems.append(
                    "destination parent is not a directory: " + relative_path
                )
                parent_conflict_found = True
                break
        if parent_conflict_found:
            continue
        if not os.path.lexists(destination_file_path):
            continue
        destination_file_stat = os.lstat(destination_file_path)
        if not stat.S_ISREG(destination_file_stat.st_mode):
            destination_path_problems.append(
                "destination is not a regular file: " + relative_path
            )
        elif destination_file_stat.st_nlink > 1:
            destination_path_problems.append(
                "destination file has additional hard links: " + relative_path
            )
    return destination_path_problems


def find_restored_file_mode(backup_archive, relative_path, destination_file_path):
    """Decide the permission bits a restored file should receive.

    The archive entry stores the Unix mode of the file as it was backed
    up. Only the basic permission bits are taken from it: setuid,
    setgid, and sticky bits are dropped, so a crafted archive cannot
    plant a privileged file. When the stored value carries no
    permission bits at all (an archive written without Unix
    attributes), an existing destination file keeps its current bits,
    and a new file falls back to the conventional 0644.

    Args:
        backup_archive: An open ``zipfile.ZipFile`` for reading.
        relative_path: Archive member name being restored.
        destination_file_path: Final path the member is written to.

    Returns:
        The permission bits to apply, between 0 and 0o777.
    """
    stored_mode = backup_archive.getinfo(relative_path).external_attr >> 16
    stored_permission_bits = stat.S_IMODE(stored_mode) & 0o777
    if stored_permission_bits:
        return stored_permission_bits
    if os.path.lexists(destination_file_path):
        existing_permission_bits = (
            stat.S_IMODE(os.lstat(destination_file_path).st_mode) & 0o777
        )
        if existing_permission_bits:
            return existing_permission_bits
    return 0o644


def write_restored_file(
    backup_archive, relative_path, destination_file_path, manifest_entry
):
    """Write one archived file onto its destination path via a temp file.

    The member is streamed into a temporary file in the destination's
    own directory, verified there against the manifest, given the
    permission bits stored in the archive entry, and only then moved
    over the destination with ``os.replace``. Until the replace, the
    existing destination file is untouched, so a read failure or a
    content mismatch can never truncate or corrupt the current file,
    and the replace itself never modifies an existing inode in place.

    Args:
        backup_archive: An open ``zipfile.ZipFile`` for reading.
        relative_path: Archive member name to write.
        destination_file_path: Final path the member is written to.
        manifest_entry: Manifest entry the written bytes must match.

    Raises:
        RuntimeError: When the member cannot be read intact or the
            temporary file does not match the manifest entry.
    """
    destination_directory = os.path.dirname(destination_file_path)
    os.makedirs(destination_directory, exist_ok=True)
    temporary_file_descriptor, temporary_file_path = tempfile.mkstemp(
        dir=destination_directory, prefix=".muse-restore-", suffix=".tmp"
    )
    try:
        with os.fdopen(temporary_file_descriptor, "wb") as temporary_file:
            with backup_archive.open(relative_path) as member_stream:
                shutil.copyfileobj(member_stream, temporary_file)
        temporary_hexdigest = compute_sha256_hexdigest(temporary_file_path)
        expected_size = manifest_entry.get("size")
        if (
            expected_size is not None
            and os.path.getsize(temporary_file_path) != expected_size
        ) or temporary_hexdigest != manifest_entry["sha256"].lower():
            raise RuntimeError(
                "restored content does not match the manifest: " + relative_path
            )
        # The temporary file starts out owner-only (mkstemp), so the
        # archived permission bits are applied explicitly; without this
        # step every restored file would come back as mode 0600 and an
        # executable record would stop running after a restore.
        os.chmod(
            temporary_file_path,
            find_restored_file_mode(
                backup_archive, relative_path, destination_file_path
            ),
        )
        os.replace(temporary_file_path, destination_file_path)
    except BaseException:
        # The temporary file is this run's own creation at an exact
        # recorded path; removing it on failure leaves no partial file
        # behind at the destination.
        if os.path.exists(temporary_file_path):
            os.unlink(temporary_file_path)
        raise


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
        RuntimeError: When any member path is unsafe (non-canonical,
            hard-excluded, outside the backup scope, or missing from
            the manifest), when any component of a destination path or
            an evacuation path is a symbolic link, when a member's
            stored bytes do not match the manifest, or when a
            destination path is unusable, so nothing is written at all.
    """
    timestamp_text = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    evacuation_directory = None
    restored_file_count = 0
    with zipfile.ZipFile(archive_file_path) as backup_archive:
        manifest_entries = load_manifest_entries(backup_archive)
        member_names = [
            member_name
            for member_name in backup_archive.namelist()
            if not member_name.endswith("/")
        ]
        # The member paths are validated here, on the archive this
        # function opened, not only in main: main validates the archive
        # it opened for the listing, but this function reopens the
        # file, so an archive replaced after that validation (or a
        # direct caller bypassing main) would otherwise restore
        # unvalidated paths.
        path_validation_problems = validate_archive_member_paths(
            member_names, manifest_entries
        )
        if path_validation_problems:
            raise RuntimeError("; ".join(path_validation_problems))
        # Every member is verified against the manifest before anything
        # is written, so a damaged archive fails here instead of after
        # some files have already been replaced.
        content_problems = verify_archive_member_contents(
            backup_archive, manifest_entries
        )
        if content_problems:
            raise RuntimeError("; ".join(content_problems))
        symbolic_link_problems = find_destination_symbolic_link_problems(
            destination_root_directory, manifest_entries
        )
        if symbolic_link_problems:
            raise RuntimeError("; ".join(symbolic_link_problems))
        destination_path_problems = find_destination_path_problems(
            destination_root_directory, manifest_entries
        )
        if destination_path_problems:
            raise RuntimeError("; ".join(destination_path_problems))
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
        if evacuation_relative_paths:
            evacuation_directory = os.path.join(
                destination_root_directory,
                EVACUATION_DIRECTORY_NAME,
                timestamp_text,
            )
            try:
                # The evacuation directory is created without exist_ok
                # on purpose: if this timestamp's directory already
                # exists, an earlier restore in the same second already
                # preserved originals there, and writing into it would
                # overwrite those preserved copies.
                os.makedirs(evacuation_directory)
            except FileExistsError:
                raise RuntimeError(
                    "evacuation directory already exists for this "
                    "timestamp; aborting"
                ) from None
        for manifest_entry in manifest_entries:
            relative_path = manifest_entry["path"]
            destination_file_path = os.path.join(
                destination_root_directory, relative_path
            )
            if os.path.isfile(destination_file_path):
                evacuated_file_path = os.path.join(
                    evacuation_directory, relative_path
                )
                os.makedirs(os.path.dirname(evacuated_file_path), exist_ok=True)
                shutil.copy2(destination_file_path, evacuated_file_path)
            try:
                write_restored_file(
                    backup_archive,
                    relative_path,
                    destination_file_path,
                    manifest_entry,
                )
            except (zipfile.BadZipFile, OSError) as write_error:
                raise RuntimeError(
                    "failed to write restored file: " + relative_path
                ) from write_error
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
        if actual_hexdigest != manifest_entry["sha256"].lower():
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
            validation_problems = validate_archive_member_paths(
                member_names, manifest_entries
            )
            if not validation_problems:
                # Content verification belongs to validation, not to
                # the write phase: a damaged archive must fail here,
                # in dry-run mode too, before any file is replaced.
                validation_problems = verify_archive_member_contents(
                    backup_archive, manifest_entries
                )
    except (ValueError, zipfile.BadZipFile, RuntimeError, OSError) as archive_error:
        print("error: " + str(archive_error), file=sys.stderr)
        return 1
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
    except (RuntimeError, ValueError, zipfile.BadZipFile, OSError) as restore_error:
        print("error: " + str(restore_error), file=sys.stderr)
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

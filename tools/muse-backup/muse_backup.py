"""Create a local disaster-recovery backup of Muse home records.

The backup is dry-run by default: it only lists what would be collected.
With ``--execute`` it writes a zip archive, a SHA-256 manifest stored both
inside the archive and next to it, and a sidecar file holding the hash of
the archive itself. Nothing is sent anywhere; all output stays local.

Hard-excluded files (credentials, secrets, runtime state) are dropped at
collection time and again immediately before writing to the archive, and
their paths are never printed or recorded in the manifest.
"""

import argparse
import json
import os
import sys
import zipfile
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backup_common import (  # noqa: E402
    INCLUDED_TREE_PREFIXES,
    MANIFEST_FILE_NAME,
    STANDING_FILE_NAMES,
    compute_sha256_hexdigest,
    compute_stream_sha256_hexdigest_and_size,
    is_allowed_archive_path,
    is_canonical_relative_path,
    is_hard_excluded,
)


def has_symbolic_link_component(source_root_directory, relative_path):
    """Return whether any component of a relative path is a symbolic link.

    Every component from the source root down to the final file or
    directory is checked cumulatively, mirroring the restore tool's
    destination check: a link in an intermediate component (for example
    ``workspace`` itself, or ``workspace/goals``) would otherwise let
    collection reach files outside the source root even when the final
    component is an ordinary file.

    Args:
        source_root_directory: Directory treated as the home directory.
        relative_path: POSIX-style path relative to the source root.

    Returns:
        True when at least one component of the path is a symbolic link.
    """
    candidate_path = source_root_directory
    for path_component in relative_path.split("/"):
        candidate_path = os.path.join(candidate_path, path_component)
        if os.path.islink(candidate_path):
            return True
    return False


def collect_candidate_relative_paths(source_root_directory, extra_source_paths):
    """Collect the in-scope relative paths under a source root directory.

    Args:
        source_root_directory: Directory treated as the home directory.
        extra_source_paths: Additional file or directory paths, relative
            to the source root, to include when they are in scope.

    Returns:
        A tuple of the sorted list of collectable relative paths and the
        number of files skipped as hard-excluded, out-of-scope, or
        symbolic links. Skipped paths themselves are never returned.
    """
    collected_relative_paths = set()
    skipped_file_count = 0

    def consider_file(absolute_file_path, relative_path):
        """Record one candidate file, counting it as skipped when excluded."""
        nonlocal skipped_file_count
        if not is_canonical_relative_path(relative_path):
            skipped_file_count += 1
            return
        if has_symbolic_link_component(source_root_directory, relative_path):
            skipped_file_count += 1
            return
        if is_hard_excluded(relative_path) or not is_allowed_archive_path(relative_path):
            skipped_file_count += 1
            return
        collected_relative_paths.add(relative_path)

    def walk_tree(relative_tree_prefix):
        """Walk one included tree, pruning excluded directories in place."""
        nonlocal skipped_file_count
        if not is_canonical_relative_path(relative_tree_prefix):
            skipped_file_count += 1
            return
        absolute_tree_root = os.path.join(source_root_directory, relative_tree_prefix)
        if not os.path.isdir(absolute_tree_root):
            return
        if has_symbolic_link_component(source_root_directory, relative_tree_prefix):
            # os.walk follows a symbolic link given as its root, unlike
            # links found during the walk, and a link in any component
            # above the root would place the whole tree outside the
            # source root, so the root's full component chain is checked
            # before walking instead of enumerating outside files only to
            # reject each one in consider_file.
            skipped_file_count += 1
            return
        for directory_path, directory_names, file_names in os.walk(absolute_tree_root):
            # Pruning excluded or linked directories here keeps os.walk
            # from descending into caches, VCS internals, or link targets.
            kept_directory_names = []
            for directory_name in directory_names:
                absolute_directory_path = os.path.join(directory_path, directory_name)
                relative_directory_path = os.path.relpath(
                    absolute_directory_path, source_root_directory
                ).replace(os.sep, "/")
                if os.path.islink(absolute_directory_path) or is_hard_excluded(
                    relative_directory_path + "/placeholder"
                ):
                    skipped_file_count += 1
                else:
                    kept_directory_names.append(directory_name)
            directory_names[:] = kept_directory_names
            for file_name in file_names:
                absolute_file_path = os.path.join(directory_path, file_name)
                relative_path = os.path.relpath(
                    absolute_file_path, source_root_directory
                ).replace(os.sep, "/")
                consider_file(absolute_file_path, relative_path)

    for standing_file_name in STANDING_FILE_NAMES:
        absolute_standing_file_path = os.path.join(
            source_root_directory, standing_file_name
        )
        if os.path.isfile(absolute_standing_file_path):
            consider_file(absolute_standing_file_path, standing_file_name)

    for tree_prefix in INCLUDED_TREE_PREFIXES:
        walk_tree(tree_prefix)

    goals_directory = os.path.join(source_root_directory, "workspace", "goals")
    if os.path.isdir(goals_directory) and has_symbolic_link_component(
        source_root_directory, "workspace/goals"
    ):
        # Listing a linked goals directory would enumerate the link
        # target, so the whole goals section is skipped up front; the
        # per-goal check below covers a linked individual goal directory.
        skipped_file_count += 1
    elif os.path.isdir(goals_directory):
        for goal_directory_name in sorted(os.listdir(goals_directory)):
            goal_directory_relative_path = "workspace/goals/" + goal_directory_name
            if has_symbolic_link_component(
                source_root_directory, goal_directory_relative_path
            ):
                # A linked goal directory points outside the home tree;
                # its GOAL.md belongs to the link target, not to a goal.
                skipped_file_count += 1
                continue
            goal_file_relative_path = goal_directory_relative_path + "/GOAL.md"
            absolute_goal_file_path = os.path.join(
                goals_directory, goal_directory_name, "GOAL.md"
            )
            if os.path.isfile(absolute_goal_file_path):
                consider_file(absolute_goal_file_path, goal_file_relative_path)

    for extra_source_path in extra_source_paths:
        normalized_extra_path = extra_source_path.replace(os.sep, "/")
        if not is_canonical_relative_path(normalized_extra_path) or is_hard_excluded(
            normalized_extra_path
        ):
            # A non-canonical or hard-excluded extra source is skipped
            # silently: echoing its name could put an excluded path in a
            # log, which the exclusion rule forbids.
            skipped_file_count += 1
            continue
        absolute_extra_path = os.path.join(source_root_directory, normalized_extra_path)
        if os.path.isfile(absolute_extra_path):
            consider_file(absolute_extra_path, normalized_extra_path)
        elif os.path.isdir(absolute_extra_path):
            walk_tree(normalized_extra_path)
        else:
            print(
                "warning: extra source not found, skipped: " + normalized_extra_path,
                file=sys.stderr,
            )

    return sorted(collected_relative_paths), skipped_file_count


def build_manifest_entries(source_root_directory, collected_relative_paths):
    """Build manifest entries with SHA-256 digests for collected files.

    Args:
        source_root_directory: Directory treated as the home directory.
        collected_relative_paths: Relative paths selected for backup.

    Returns:
        A list of dictionaries with ``path``, ``sha256``, and ``size``.

    Raises:
        RuntimeError: When a collected path has gained a symbolic-link
            component since collection, so hashing it would read a file
            outside the source root.
    """
    manifest_entries = []
    for relative_path in collected_relative_paths:
        absolute_file_path = os.path.join(source_root_directory, relative_path)
        if has_symbolic_link_component(source_root_directory, relative_path):
            raise RuntimeError(
                "collected path gained a symbolic link before hashing; aborting"
            )
        manifest_entries.append(
            {
                "path": relative_path,
                "sha256": compute_sha256_hexdigest(absolute_file_path),
                "size": os.path.getsize(absolute_file_path),
            }
        )
    return manifest_entries


def verify_written_archive_contents(archive_file_path, manifest_entries):
    """Verify a written archive's members against the manifest entries.

    Hashing and archiving read each source file at different moments, so
    an ordinary update in between would otherwise leave a successfully
    reported archive whose stored bytes do not match its manifest. The
    stored bytes themselves are hashed here, and any mismatch fails the
    run and removes the inconsistent archive.

    Args:
        archive_file_path: Path of the archive that was just written.
        manifest_entries: Manifest entries the archive claims to hold.

    Raises:
        RuntimeError: When a member is missing, unexpected, or differs
            from its manifest entry in size or SHA-256 digest.
    """
    manifest_entries_by_path = {
        manifest_entry["path"]: manifest_entry for manifest_entry in manifest_entries
    }
    try:
        with zipfile.ZipFile(archive_file_path) as written_archive:
            stored_member_names = [
                member_name
                for member_name in written_archive.namelist()
                if not member_name.endswith("/")
            ]
            expected_member_names = set(manifest_entries_by_path) | {
                MANIFEST_FILE_NAME
            }
            if set(stored_member_names) != expected_member_names:
                raise RuntimeError(
                    "written archive members do not match the manifest; aborting"
                )
            for relative_path, manifest_entry in manifest_entries_by_path.items():
                with written_archive.open(relative_path) as member_stream:
                    (
                        actual_hexdigest,
                        actual_size,
                    ) = compute_stream_sha256_hexdigest_and_size(member_stream)
                if (
                    actual_hexdigest != manifest_entry["sha256"]
                    or actual_size != manifest_entry["size"]
                ):
                    raise RuntimeError(
                        "written archive content does not match the manifest; "
                        "aborting"
                    )
    except RuntimeError:
        os.unlink(archive_file_path)
        raise


def write_backup_archive(
    source_root_directory, collected_relative_paths, manifest_entries, output_directory
):
    """Write the zip archive, the external manifest, and the archive hash.

    Args:
        source_root_directory: Directory treated as the home directory.
        collected_relative_paths: Relative paths selected for backup.
        manifest_entries: Manifest entries produced for those paths.
        output_directory: Directory that receives the output files.

    Returns:
        The path of the written zip archive.

    Raises:
        RuntimeError: When a collected file turns out to be hard-excluded
            or a symbolic link at write time, or when the written
            archive's contents do not match the manifest, so the run
            fails closed instead of reporting a success that does not
            hold together.
    """
    timestamp_text = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive_file_name = "muse-backup-" + timestamp_text + ".zip"
    archive_file_path = os.path.join(output_directory, archive_file_name)
    manifest_document = {
        "format": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "files": manifest_entries,
    }
    manifest_json_text = json.dumps(manifest_document, indent=2, ensure_ascii=False)
    os.makedirs(output_directory, exist_ok=True)
    with zipfile.ZipFile(archive_file_path, "w", zipfile.ZIP_DEFLATED) as backup_archive:
        for relative_path in collected_relative_paths:
            # Second application of the safety checks, immediately before
            # writing, guards against the collection rules and the write
            # rules ever drifting apart, and against a collected file
            # having been replaced by a symbolic link since collection
            # (zipfile would otherwise follow the link and archive the
            # target's content).
            absolute_collected_file_path = os.path.join(
                source_root_directory, relative_path
            )
            if (
                has_symbolic_link_component(source_root_directory, relative_path)
                or is_hard_excluded(relative_path)
                or not is_allowed_archive_path(relative_path)
            ):
                raise RuntimeError(
                    "collected path failed the write-time safety check; aborting"
                )
            backup_archive.write(absolute_collected_file_path, relative_path)
        backup_archive.writestr(MANIFEST_FILE_NAME, manifest_json_text)
    verify_written_archive_contents(archive_file_path, manifest_entries)
    external_manifest_path = archive_file_path + ".manifest.json"
    with open(external_manifest_path, "w", encoding="utf-8") as external_manifest_file:
        external_manifest_file.write(manifest_json_text + "\n")
    archive_sha256_hexdigest = compute_sha256_hexdigest(archive_file_path)
    with open(archive_file_path + ".sha256", "w", encoding="utf-8") as hash_file:
        hash_file.write(archive_sha256_hexdigest + "  " + archive_file_name + "\n")
    return archive_file_path


def parse_command_line_arguments(argument_list):
    """Parse command-line arguments for the backup tool.

    Args:
        argument_list: Argument list excluding the program name.

    Returns:
        The parsed argument namespace.
    """
    argument_parser = argparse.ArgumentParser(
        description="Back up Muse home records locally (dry-run by default)."
    )
    argument_parser.add_argument(
        "--source-root",
        default=os.path.expanduser("~"),
        help="directory treated as the home directory (default: ~)",
    )
    argument_parser.add_argument(
        "--output-directory",
        default=os.path.join(os.path.expanduser("~"), "muse-backups"),
        help="where --execute writes the archive (default: ~/muse-backups)",
    )
    argument_parser.add_argument(
        "--extra-source",
        action="append",
        default=[],
        help="extra in-scope file or directory, relative to the source root; repeatable",
    )
    argument_parser.add_argument(
        "--execute",
        action="store_true",
        help="actually write the archive; without this flag only a dry-run is shown",
    )
    return argument_parser.parse_args(argument_list)


def main(argument_list=None):
    """Run the backup tool.

    Args:
        argument_list: Optional argument list excluding the program name.

    Returns:
        Process exit code: 0 on success, 1 on a safety-check failure.
    """
    parsed_arguments = parse_command_line_arguments(
        sys.argv[1:] if argument_list is None else argument_list
    )
    source_root_directory = os.path.abspath(parsed_arguments.source_root)
    collected_relative_paths, skipped_file_count = collect_candidate_relative_paths(
        source_root_directory, parsed_arguments.extra_source
    )
    print("collected files: " + str(len(collected_relative_paths)))
    print("skipped files (excluded, out of scope, or links): " + str(skipped_file_count))
    for relative_path in collected_relative_paths:
        print("  " + relative_path)
    if not parsed_arguments.execute:
        print("dry-run: no files were written. Re-run with --execute to write the backup.")
        return 0
    try:
        manifest_entries = build_manifest_entries(
            source_root_directory, collected_relative_paths
        )
        archive_file_path = write_backup_archive(
            source_root_directory,
            collected_relative_paths,
            manifest_entries,
            os.path.abspath(parsed_arguments.output_directory),
        )
    except RuntimeError as runtime_error:
        print("error: " + str(runtime_error), file=sys.stderr)
        return 1
    print("archive written: " + archive_file_path)
    print("manifest written: " + archive_file_path + ".manifest.json")
    print("archive hash written: " + archive_file_path + ".sha256")
    return 0


if __name__ == "__main__":
    sys.exit(main())

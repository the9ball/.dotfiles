"""Shared path-safety rules for the Muse home backup and restore tools.

Both tools import this module so the hard-exclusion list and the set of
restorable paths can never drift apart between backup and restore.
Excluded paths are never written to a manifest, a log, or standard output;
callers may only report how many files were excluded.
"""

import fnmatch
import hashlib
import re

# File-name patterns that mark credentials, secrets, or mutable runtime
# state. Matching is case-insensitive and applies to every path component,
# so a secret cannot slip in through a parent directory name either.
#
# The credential patterns deliberately name compound forms such as
# ``*api_key*`` and exact configuration names such as ``auth.json``
# instead of widening to ``*key*`` or ``*auth*``: the wider forms would
# also exclude ordinary records whose names merely contain those letters,
# such as keyboard notes or author notes. The compound and exact forms
# cover the conventional credential file names (API keys, OAuth client
# files, private keys, certificates, service-account keys, and
# tool-specific auth stores) without that collateral exclusion.
HARD_EXCLUSION_PATTERNS = (
    ".env",
    ".env.*",
    ".env-*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p8",
    "*.ppk",
    "*.jks",
    "*.kdbx",
    "*.p12",
    "*.pfx",
    "*.keystore",
    "*.crt",
    "*.cer",
    "*secret*",
    "*token*",
    "*credential*",
    "*password*",
    "*passwd*",
    "*cookie*",
    "*session*",
    "*state*",
    "*api_key*",
    "*apikey*",
    "*api-key*",
    "*access_key*",
    "*access-key*",
    "*private_key*",
    "*private-key*",
    "*oauth*",
    "*jwt*",
    "*service_account*",
    "*service-account*",
    "*serviceaccount*",
    "*adminsdk*",
    "key.json",
    "auth.json",
    "auth.toml",
    "auth.yaml",
    "auth.yml",
    # The sidecar files of every credential database name above are
    # named explicitly as well, because a SQLite write-ahead log or
    # journal can hold the same credential rows as the database itself.
    # The three suffixes apply uniformly to all three database names.
    "auth.db",
    "auth.db-wal",
    "auth.db-shm",
    "auth.db-journal",
    "auth.sqlite",
    "auth.sqlite-wal",
    "auth.sqlite-shm",
    "auth.sqlite-journal",
    "auth.sqlite3",
    "auth.sqlite3-wal",
    "auth.sqlite3-shm",
    "auth.sqlite3-journal",
    ".netrc",
    ".npmrc",
    ".envrc",
    ".pgpass",
    "*.lock",
    ".write-lock",
    "context.json",
    "id_rsa*",
    "id_ed25519*",
    "id_dsa*",
    "id_ecdsa*",
    "*.pyc",
    "*.pyo",
)

# Directory names that are never descended into: version-control internals,
# interpreter caches, and dependency trees hold no hand-kept records.
EXCLUDED_DIRECTORY_NAMES = frozenset({".git", "__pycache__", "node_modules", ".venv"})

# A directory component with exactly this name is a credential store
# (tools keep refresh tokens and client secrets under an ``auth``
# directory), so the name is excluded on its own. This is an exact-name
# match, not a substring match: ordinary names such as ``author`` are
# unaffected.
EXCLUDED_EXACT_COMPONENT_NAMES = frozenset({"auth", ".auth"})

# Backup-copy suffixes editors and tools append to a file's name. A copy
# of an excluded file keeps the excluded content, so exclusion is also
# judged after stripping these suffixes; a copy of an ordinary record
# (for example ``notes.md.bak``) stays collectable because its base name
# matches nothing.
BACKUP_COPY_SUFFIXES = (".bak", ".old", ".orig", ".save", "~")

# A trailing copy marker carrying a number or a date instead of (or on
# top of) a plain backup-copy suffix, such as ``.bak1``, ``.1``, or
# ``.20261228``: editors and file managers number or date their copies,
# and a numbered copy of a credential file is still a credential file.
NUMBERED_COPY_SUFFIX_PATTERN = re.compile(r"\.(?:bak|old|orig|save)?[0-9]+$")

# Top-level files in the home directory that count as standing records.
STANDING_FILE_NAMES = (
    "MEMORY.md",
    "AGENTS.md",
    "SOUL.md",
    "IDENTITY.md",
    "USER.md",
    "TOOLS.md",
    "HEARTBEAT.md",
)

# Directory trees, relative to the home directory, collected in full
# (subject to the hard-exclusion list). ``workspace/cron.d`` holds the
# exported cron definitions in file form; when it is absent the backup
# simply contains no cron records.
INCLUDED_TREE_PREFIXES = (
    "memory",
    "workspace/custom-skills",
    "workspace/custom-connectors",
    "workspace/cron.d",
)

MANIFEST_FILE_NAME = "manifest.json"

# A Windows drive prefix such as ``C:`` at the start of a path.
WINDOWS_DRIVE_PREFIX_PATTERN = re.compile(r"^[A-Za-z]:")


def find_canonical_relative_path_problems(relative_path):
    """Return the ways a relative path fails canonical relative form.

    Both tools apply this check before any file access, so a path that
    one platform would interpret differently (a backslash separator or a
    drive prefix under Windows) or that escapes its root through ``..``
    components can never reach the filesystem or an archive member.

    Args:
        relative_path: POSIX-style path relative to a backup root.

    Returns:
        A list of human-readable problems; empty when the path is a
        canonical relative path. The reserved control member name
        (``manifest.json`` at the root) is also rejected, because that
        name belongs to the archive's own manifest and must never be
        treated as a stored record file.
    """
    path_problems = []
    if not relative_path:
        path_problems.append("path is empty")
        return path_problems
    if relative_path == MANIFEST_FILE_NAME:
        path_problems.append("path names the reserved manifest member")
    if "\\" in relative_path:
        path_problems.append("path contains a backslash")
    if relative_path.startswith("/"):
        path_problems.append("path is absolute")
    if WINDOWS_DRIVE_PREFIX_PATTERN.match(relative_path):
        path_problems.append("path starts with a drive prefix")
    for path_component in relative_path.split("/"):
        if path_component == "":
            path_problems.append("path contains an empty component")
            break
        if path_component == ".":
            path_problems.append("path contains a dot component")
            break
        if path_component == "..":
            path_problems.append("path contains a parent-directory component")
            break
    return path_problems


def is_canonical_relative_path(relative_path):
    """Return whether a relative path is in canonical relative form.

    Args:
        relative_path: POSIX-style path relative to a backup root.

    Returns:
        True when the path passes every canonical-form check.
    """
    return not find_canonical_relative_path_problems(relative_path)


def strip_one_copy_suffix(component_name):
    """Return a component name with one trailing copy suffix removed.

    Args:
        component_name: A single file or directory name (no separators),
            already lowercased.

    Returns:
        The name without one plain backup-copy suffix (``.bak`` and
        friends) or one numbered or dated copy suffix (``.bak1``,
        ``.1``, ``.20261228``); the name itself when it carries no copy
        suffix, or when stripping would leave an empty name.
    """
    for backup_copy_suffix in BACKUP_COPY_SUFFIXES:
        if component_name.endswith(backup_copy_suffix) and len(
            component_name
        ) > len(backup_copy_suffix):
            return component_name[: -len(backup_copy_suffix)]
    numbered_copy_suffix_match = NUMBERED_COPY_SUFFIX_PATTERN.search(component_name)
    if numbered_copy_suffix_match and numbered_copy_suffix_match.start() > 0:
        return component_name[: numbered_copy_suffix_match.start()]
    return component_name


def component_matches_hard_exclusion(component_name):
    """Return whether one path component matches the hard-exclusion rules.

    Args:
        component_name: A single file or directory name (no separators).

    Returns:
        True when the component is an excluded directory name, an exact
        credential-store name, or matches a hard-exclusion pattern,
        including after repeatedly stripping copy suffixes.
    """
    lowered_component = component_name.lower()
    # Judge the base name as well, stripping copy suffixes repeatedly:
    # copies stack (``auth.json.bak.old``) and are numbered or dated
    # (``auth.json.bak1``, ``auth.json.20261228``), and every one of
    # those forms keeps the excluded content. A copy of an ordinary
    # record stays collectable because none of its stripped forms
    # matches anything either.
    candidate_names = []
    current_candidate_name = lowered_component
    while current_candidate_name and current_candidate_name not in candidate_names:
        candidate_names.append(current_candidate_name)
        stripped_candidate_name = strip_one_copy_suffix(current_candidate_name)
        if stripped_candidate_name == current_candidate_name:
            break
        current_candidate_name = stripped_candidate_name
    for candidate_name in candidate_names:
        # The exact-name checks run on the same normalized candidates as
        # the pattern checks: a credential-store directory stays excluded
        # under a different case (``AUTH``) or as a backup copy
        # (``auth.bak``), not only under its exact spelling.
        if candidate_name in EXCLUDED_DIRECTORY_NAMES:
            return True
        if candidate_name in EXCLUDED_EXACT_COMPONENT_NAMES:
            return True
        for exclusion_pattern in HARD_EXCLUSION_PATTERNS:
            if fnmatch.fnmatchcase(candidate_name, exclusion_pattern):
                return True
    return False


def is_hard_excluded(relative_path):
    """Return whether any component of a relative path is hard-excluded.

    Components are split on backslashes as well as slashes: an archive
    member name is untrusted text, and a name written with backslash
    separators (``custom-connectors\\auth.json``) names the same
    credential file as its slash form, so it must be judged excluded —
    and therefore withheld from error messages — either way. On the
    backup side this cannot remove a collectable file, because a path
    containing a backslash already fails canonical validation before
    exclusion is consulted for collection.

    Args:
        relative_path: POSIX-style path relative to the backup root.

    Returns:
        True when the file name or any parent directory name matches the
        hard-exclusion patterns or the excluded-directory list.
    """
    for component in re.split(r"[/\\]", relative_path):
        if component_matches_hard_exclusion(component):
            return True
    return False


def is_allowed_archive_path(relative_path):
    """Return whether an archive member path belongs to the backup scope.

    Args:
        relative_path: POSIX-style path stored inside the backup archive.

    Returns:
        True only for the standing files, the included trees, and
        ``workspace/goals/<goal>/GOAL.md`` files. Everything else is
        outside the scope the restore tool is willing to write.
    """
    if relative_path in STANDING_FILE_NAMES:
        return True
    for tree_prefix in INCLUDED_TREE_PREFIXES:
        if relative_path == tree_prefix or relative_path.startswith(tree_prefix + "/"):
            return True
    path_components = relative_path.split("/")
    if (
        len(path_components) == 4
        and path_components[0] == "workspace"
        and path_components[1] == "goals"
        and path_components[3] == "GOAL.md"
    ):
        return True
    return False


def compute_sha256_hexdigest(file_path):
    """Return the SHA-256 hex digest of a file, read in fixed-size chunks.

    Args:
        file_path: Path of the file to hash.

    Returns:
        The lowercase hex digest string.
    """
    sha256_hasher = hashlib.sha256()
    with open(file_path, "rb") as file_to_hash:
        # Chunked reading keeps memory use flat for large record files.
        for data_chunk in iter(lambda: file_to_hash.read(1024 * 1024), b""):
            sha256_hasher.update(data_chunk)
    return sha256_hasher.hexdigest()


def compute_stream_sha256_hexdigest_and_size(data_stream):
    """Return the SHA-256 hex digest and byte size of a readable stream.

    Args:
        data_stream: A binary readable object, such as an open archive
            member, consumed from its current position to its end.

    Returns:
        A tuple of the lowercase hex digest string and the number of
        bytes read.
    """
    sha256_hasher = hashlib.sha256()
    total_size = 0
    # Chunked reading keeps memory use flat for large members, matching
    # the file hasher above.
    for data_chunk in iter(lambda: data_stream.read(1024 * 1024), b""):
        sha256_hasher.update(data_chunk)
        total_size += len(data_chunk)
    return sha256_hasher.hexdigest(), total_size


def compute_bytes_sha256_hexdigest(data_bytes):
    """Return the SHA-256 hex digest of an in-memory byte string.

    Args:
        data_bytes: The bytes to hash.

    Returns:
        The lowercase hex digest string.
    """
    return hashlib.sha256(data_bytes).hexdigest()

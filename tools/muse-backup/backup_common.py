"""Shared path-safety rules for the Muse home backup and restore tools.

Both tools import this module so the hard-exclusion list and the set of
restorable paths can never drift apart between backup and restore.
Excluded paths are never written to a manifest, a log, or standard output;
callers may only report how many files were excluded.
"""

import fnmatch
import hashlib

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
    "*.pem",
    "*.key",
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
    ".netrc",
    ".npmrc",
    ".envrc",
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
# simply contains no cron records, and an exported file can be added with
# the backup tool's ``--extra-source`` option instead.
INCLUDED_TREE_PREFIXES = (
    "memory",
    "workspace/custom-skills",
    "workspace/custom-connectors",
    "workspace/cron.d",
)

MANIFEST_FILE_NAME = "manifest.json"


def is_hard_excluded(relative_path):
    """Return whether any component of a relative path is hard-excluded.

    Args:
        relative_path: POSIX-style path relative to the backup root.

    Returns:
        True when the file name or any parent directory name matches the
        hard-exclusion patterns or the excluded-directory list.
    """
    path_components = relative_path.split("/")
    for component in path_components[:-1]:
        if component in EXCLUDED_DIRECTORY_NAMES:
            return True
    for component in path_components:
        lowered_component = component.lower()
        for exclusion_pattern in HARD_EXCLUSION_PATTERNS:
            if fnmatch.fnmatchcase(lowered_component, exclusion_pattern):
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


def compute_bytes_sha256_hexdigest(data_bytes):
    """Return the SHA-256 hex digest of an in-memory byte string.

    Args:
        data_bytes: The bytes to hash.

    Returns:
        The lowercase hex digest string.
    """
    return hashlib.sha256(data_bytes).hexdigest()

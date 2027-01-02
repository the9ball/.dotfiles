#!/usr/bin/env python3
"""Deterministic gates for Claude implementation delegation.

The Claude job only edits a checkout with read-only repository permissions.
This script, copied from master outside the workspace before Claude starts,
validates the owner packet and performs every write in separate jobs:
branch push, Draft PR creation/update, CI dispatch, and Ready transition.
Prompt text is never treated as the security boundary.

Packet identity: ``delegation_id`` is the lifecycle task ID and stays
stable across implement, fix-review, and ready requests for one PR.
``request_id`` is unique to each owner comment/request and must differ
from ``delegation_id``; retries use a fresh request_id. Recovery after
artifact expiry uses the existing branch/PR body, real diff, and CI
state when postflight has already pushed the expected commit.
``mode: redispatch-ci`` is the explicit redispatch-only recovery
packet for a stale CI context (e.g. master moved): head and PR-body
metadata must already match, the edit job is skipped via the resume
state, and postflight only refreshes the body and redispatches CI
for the unchanged exact head. API-call
count, duration, interventions, and token savings are not claimed from
this design: they must be measured in real runs before simplifying any
gate revalidation.

Pre-push review boundary: there is no Draft-first exception. An
implement/fix-review run only stages the validated package: postflight
applies the patch on the disposable runner, computes the patch SHA-256
and tree, and posts a STAGED comment naming them. Nothing is pushed.
The orchestrator downloads the staged artifact, has an independent
reviewer (never the Anthropic implementer family) review the full
patch, and posts a pre-push-review evidence comment bound to the patch
SHA-256 and tree. A separate ``mode: publish`` packet, carrying the
source run ID, that evidence, and a bound owner/orchestrator
attestation, is what authorizes postflight to recreate the commit,
re-verify patch/tree/evidence, run the full gitleaks scan, and only
then push and create/update the Draft PR. The staged run's
deterministic scan is not review evidence and never substitutes for
exact-head review, CI, the Ready gate, or the user's final gate. The
packet's task_spec and acceptance fields must be self-contained:
issue/PR text is untrusted context, not the work specification.

Secret-scan boundary: the package/staging scans match high-confidence
patterns (plus the workflow token). Generic passwords and unknown
token formats can pass them, so the edit job additionally runs the
full gitleaks scan (pinned release, checksum-verified) over the
whole package directory before the artifact is uploaded: the
repository is public, so a secret that reached the artifact could
not be recalled by stopping publish later. Publish again runs the
full scan over the exact commit range before any push, and
dispatched CI repeats the full scan after the push. A gitleaks
download or checksum failure is a HOLD, never a silent skip.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import fnmatch
import io
import json
import os
import re
import subprocess
import sys
import unicodedata
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

MARKER = "@claude implement"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$")
BRANCH_RE = re.compile(r"^claude/issue-([0-9]+)-[a-z0-9][a-z0-9-]{0,80}$")
FORBIDDEN_PATHS = (
    ".github/workflows/",
    # Other .github control surfaces: CODEOWNERS steers review
    # routing, composite/local actions under .github/actions/ are
    # executed by workflows, and dependabot.yml steers dependency
    # automation. None is a delegation-editable implementation path.
    ".github/CODEOWNERS",
    ".github/actions/",
    ".github/dependabot.yml",
    ".git/",
    ".trusted-master/",
    "scripts/claude-delegation.py",
    "scripts/test-claude-delegation.py",
    "AGENTS.local.md",
    # Agent configuration the pinned Claude Code Action restores
    # from the base branch before the edit job runs (restore-config):
    # if a delegation patch could change them, packaging would pick
    # up the Action's base-branch restoration as a spurious revert
    # (or the reverse). They are forbidden outright, and the package
    # step additionally restores them to the checkout state before
    # staging, so a restoration can never enter the patch.
    "AGENTS.md",
    "CLAUDE.md",
    ".claude/",
    ".claude/settings.json",
    ".mcp.json",
    # CI execution infrastructure: a delegation patch must not weaken
    # the checks that validate it. Changes here go through the normal
    # (non-delegation) route with its own review. This covers every
    # repo file CI/prek executes from the PR merge tree: the winget
    # pin check, instruction checks, gitleaks range, Docker router
    # build and regression tests, prek hook entries (including the
    # gmail-filters/token-meter/pr-watch unittest discovery), and aqua
    # tool/policy definitions. Entries containing "*" are globs
    # (fnmatch, so "*" also crosses "/" and covers nested test
    # modules). Product modules imported by those tests stay
    # editable; the test/check entry points do not. Tool config
    # files are forbidden at any depth where the tool searches
    # upward or per-directory (.gitleaks.toml/.gitleaksignore can
    # allowlist secrets, .shellcheckrc can disable checks,
    # Directory.Build.props/targets/rsp, Directory.Packages.props,
    # Directory.Solution.props/targets, .editorconfig/.globalconfig
    # (analyzer severity), .config/dotnet-tools.json, and
    # nuget.config/global.json steer the dotnet build,
    # .gitattributes can install filters,
    # and prek.toml takes precedence over .pre-commit-config.yaml,
    # so adding one would replace the hook set CI runs). A pin
    # test extracts executed paths from ci.yaml,
    # .pre-commit-config.yaml, and check-instructions.sh and fails
    # if any is not forbidden, so adding a CI/prek entry point
    # requires updating this list.
    ".pre-commit-config.yaml",
    "prek.toml",
    "*/prek.toml",
    ".gitleaks.toml",
    "*/.gitleaks.toml",
    ".gitleaksignore",
    "*/.gitleaksignore",
    ".shellcheckrc",
    "*/.shellcheckrc",
    ".github/actionlint.yaml",
    ".github/actionlint.yml",
    "Directory.Build.props",
    "*/Directory.Build.props",
    "Directory.Build.targets",
    "*/Directory.Build.targets",
    "Directory.Build.rsp",
    "*/Directory.Build.rsp",
    "Directory.Packages.props",
    "*/Directory.Packages.props",
    "Directory.Solution.props",
    "*/Directory.Solution.props",
    "Directory.Solution.targets",
    "*/Directory.Solution.targets",
    ".editorconfig",
    "*/.editorconfig",
    ".globalconfig",
    "*/.globalconfig",
    ".config/dotnet-tools.json",
    "*/.config/dotnet-tools.json",
    "global.json",
    "*/global.json",
    "nuget.config",
    "*/nuget.config",
    ".gitattributes",
    "*/.gitattributes",
    "Dockerfile.ci",
    "Dockerfile.ci.dockerignore",
    "aqua.yaml",
    "aqua-registry.yaml",
    "aqua-policy.yaml",
    "chezmoi/.aqua-policy.sha256",
    "chezmoi/.chezmoiscripts/run_before_00-aqua-policy.ps1.tmpl",
    "chezmoi/.chezmoiscripts/run_before_00-aqua-policy.sh.tmpl",
    "winget.json",
    "scripts/check-ci.ps1",
    "scripts/check-files.sh",
    "scripts/check-instructions.sh",
    "scripts/instruction-test-results.py",
    "scripts/test-instruction-test-results.py",
    "scripts/ci-gitleaks-range.sh",
    "scripts/test-ci-gitleaks-range.sh",
    "scripts/winget-versions.sh",
    "scripts/test-winget-versions.sh",
    "docker-ssh/scripts/Build-DockerRouter.ps1",
    "link-targets/agents/tools/validate-instructions.py",
    "link-targets/agents/tools/test-instructions.py",
    "tests/DockerRouter/",
    "tests/aqua-path.sh",
    "tests/aqua-policy.py",
    "tests/chezmoi-templates.py",
    "tests/docker-ssh-runtime.ps1",
    "tests/docker-ssh-bootstrap-diagnostics.ps1",
    "tests/windows-psmux-startup-guards.ps1",
    "tests/dotfiles-sync-winget-operation.ps1",
    "tests/winget-upgrade.ps1",
    # prek unittest discovery runs these from the merge tree; the
    # shadow names would be imported instead of the stdlib/startup
    # modules because discovery runs with the tool directory as cwd.
    # The same applies to every directory CI/prek puts on sys.path
    # (script directory or cwd): scripts, tests, and
    # link-targets/agents/tools. is_forbidden_path additionally
    # rejects every stdlib/startup module name in those directories
    # (too many to enumerate here), and validate_changed_paths
    # rejects any new top-level module/package there.
    "tools/gmail-filters/test_*.py",
    "tools/gmail-filters/*/test_*.py",
    "tools/gmail-filters/unittest.py",
    "tools/gmail-filters/sitecustomize.py",
    "tools/gmail-filters/usercustomize.py",
    "tools/token-meter/test_*.py",
    "tools/token-meter/*/test_*.py",
    "tools/token-meter/unittest.py",
    "tools/token-meter/sitecustomize.py",
    "tools/token-meter/usercustomize.py",
    "tools/pr-watch/test_*.py",
    "tools/pr-watch/*/test_*.py",
    "tools/pr-watch/unittest.py",
    "tools/pr-watch/sitecustomize.py",
    "tools/pr-watch/usercustomize.py",
    "tools/github-dashboard/test_*.py",
    "tools/github-dashboard/*/test_*.py",
    "tools/github-dashboard/unittest.py",
    "tools/github-dashboard/sitecustomize.py",
    "tools/github-dashboard/usercustomize.py",
    "tools/muse-backup/test_*.py",
    "tools/muse-backup/*/test_*.py",
    "tools/muse-backup/unittest.py",
    "tools/muse-backup/sitecustomize.py",
    "tools/muse-backup/usercustomize.py",
    "scripts/unittest.py",
    "scripts/sitecustomize.py",
    "scripts/usercustomize.py",
    "tests/unittest.py",
    "tests/sitecustomize.py",
    "tests/usercustomize.py",
    "link-targets/agents/tools/unittest.py",
    "link-targets/agents/tools/sitecustomize.py",
    "link-targets/agents/tools/usercustomize.py",
)
# Directories CI/prek puts on sys.path, as script directory
# (python3 -B <dir>/entry.py) or cwd (unittest discovery). A
# top-level module/package added there can shadow the stdlib or
# startup modules those entry points import, so stdlib/startup
# names are always forbidden there and any other new top-level
# module/package HOLDs (validate_changed_paths, judged against
# the base tree). Existing product modules stay editable.
PYTHON_SHADOW_DIRS = (
    "tools/gmail-filters",
    "tools/token-meter",
    "tools/pr-watch",
    "tools/github-dashboard",
    "tools/muse-backup",
    "scripts",
    "tests",
    "link-targets/agents/tools",
)
STDLIB_MODULE_NAMES = frozenset(
    getattr(sys, "stdlib_module_names", ())
    | set(sys.builtin_module_names)
    | {"sitecustomize", "usercustomize", "__main__", "test"}
)
# Fallback when a caller cannot supply the base tree: only these
# existing product modules are known-editable top-level modules,
# and only these existing entries are known top-level packages/
# directories in shadow dirs. Authoritative call sites pass the
# real base tree, so modules added later via the normal route
# become editable without updating this list.
KNOWN_EDITABLE_TOP_LEVEL_MODULES = frozenset({
    "tools/gmail-filters/add_label_fields.py",
    "tools/gmail-filters/api_model.py",
    "tools/gmail-filters/filters_xml.py",
    "tools/gmail-filters/gmail_api.py",
    "tools/gmail-filters/gmail_filters.py",
    "tools/gmail-filters/planner.py",
    "tools/gmail-filters/safe_io.py",
    "tools/gmail-filters/selfcheck.py",
    "tools/gmail-filters/sync_engine.py",
    "tools/gmail-filters/sync_filters.py",
    "tools/gmail-filters/vault.py",
    "tools/token-meter/token_meter.py",
    "tools/pr-watch/pr_watch.py",
    "tools/github-dashboard/sync_dashboard.py",
    "tools/muse-backup/backup_common.py",
    "tools/muse-backup/muse_backup.py",
    "tools/muse-backup/muse_restore.py",
})
KNOWN_SHADOW_DIR_ENTRIES = {
    "tools/gmail-filters": frozenset(),
    "tools/token-meter": frozenset({"docs"}),
    "tools/pr-watch": frozenset(),
    "tools/github-dashboard": frozenset(),
    "tools/muse-backup": frozenset(),
    "scripts": frozenset({"windows-psmux-daily"}),
    "tests": frozenset({"dockerrouter", "fixtures"}),
    "link-targets/agents/tools": frozenset(),
}
# Control characters (including newline/CR and Unicode line
# separators) in a path could inject extra lines into the generated
# PR body (e.g. a forged Closes line) or logs. Such paths are
# rejected outright; the PR body additionally JSON-encodes paths.
CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
REPORT_FILE = ".claude-delegation-report.md"
# Paths the pinned Claude Code Action restores from the base branch
# before the edit job runs. The package step resets them to the
# checkout state so the Action's restoration can never be staged as
# a delegation change (they are also in FORBIDDEN_PATHS, so any
# residual difference still HOLDs at validation).
RESTORE_CONFIG_PATHS = ("AGENTS.md", "CLAUDE.md", ".claude", ".mcp.json")
MODEL_FAMILIES = {
    "claude": "anthropic", "claude-code": "anthropic",
    "dot": "openai", "codex": "openai", "chatgpt": "openai",
    "gemini": "google", "muse": "meta",
}
EVIDENCE_START = "<!-- review-evidence:v1 -->"
EVIDENCE_END = "<!-- /review-evidence -->"
REQUIRED_FIELDS = {
    "delegation_id",
    "request_id",
    "mode",
    "repo",
    "target_type",
    "target_number",
    "base_branch",
    "base_sha",
    "branch",
    "allowed_paths",
    "closes_issue",
    "closes_issue_number",
    "report_to",
    "task_spec",
    "acceptance",
    "commit_message",
    "pr_title",
    "expires_at",
    "authorization_reference",
}
OPTIONAL_FIELDS = {
    "expected_head", "review_evidence", "review_attestation",
    "source_run_id", "pre_push_review_evidence",
    "pre_push_review_attestation",
}
EVIDENCE_FIELDS = {
    "reviewer-model", "reviewer-family", "review-head", "review-verdict",
    "review-request-id", "review-pr", "blockers", "workflow-run-id",
    "workflow-job", "source-comment-id",
    "stage1-result", "stage1-reason", "stage2-result", "stage2-reason",
    "mutation-result", "mutation-reason",
}
VERIFICATION_FIELDS = (
    "stage1-result", "stage1-reason", "stage2-result", "stage2-reason",
    "mutation-result", "mutation-reason",
)
DELEGATION_AUTHOR_NAME = "claude-delegation[bot]"
DELEGATION_AUTHOR_EMAIL = "claude-delegation[bot]@users.noreply.github.com"
# Quota guards: a delegation is one scoped issue change, not a bulk
# import. Oversized packages HOLD before artifact upload/push; split
# the work or get a user decision instead of raising these silently.
MAX_PATCH_BYTES = 1_000_000
MAX_CHANGED_PATHS = 100
# Package member caps, checked from the zip directory before extract:
# report fields are sanitized to at most 8000 chars, paths.json holds
# at most MAX_CHANGED_PATHS entries, and the manifest holds 3 hashes.
# A present package over any cap is corruption/tampering (plain
# GateError), never a resumable absence.
MAX_REPORT_BYTES = 16_384
MAX_PATHS_BYTES = 65_536
MAX_MANIFEST_BYTES = 4_096
# Dispatched-CI history scan bound: newest-first pages only until the
# latest completed run for this PR/head (see dispatched_ci_runs).
MAX_DISPATCHED_CI_PAGES = 5


class GateError(RuntimeError):
    pass


class PackageUnavailableError(GateError):
    """Package artifact does not exist or has expired.

    This is the only package failure that may resume from an already
    pushed delegation commit. A present package that fails digest,
    manifest, report, or secret validation is a plain GateError and
    must HOLD even when a resume head exists.
    """


def fail(message: str) -> None:
    raise GateError(message)


def parse_packet(body: str) -> dict[str, str]:
    lines = body.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or lines[0] != MARKER:
        fail("first line must be exactly '@claude implement'")
    packet: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip() or line.strip() in {"```", "```yaml", "```text"}:
            continue
        match = re.match(r"^([a-z][a-z0-9_]*):\s*(.+?)\s*$", line)
        if not match:
            fail(f"invalid packet line: {line!r}")
        key, value = match.groups()
        if key in packet:
            fail(f"duplicate packet field: {key}")
        packet[key] = value
    missing = REQUIRED_FIELDS - packet.keys()
    if missing:
        fail(f"missing packet fields: {', '.join(sorted(missing))}")
    unknown = packet.keys() - REQUIRED_FIELDS - OPTIONAL_FIELDS
    if unknown:
        fail(f"unknown packet fields: {', '.join(sorted(unknown))}")
    if not ID_RE.fullmatch(packet["delegation_id"]):
        fail("invalid delegation_id")
    if not ID_RE.fullmatch(packet["request_id"]):
        fail("invalid request_id")
    if packet["request_id"] == packet["delegation_id"]:
        fail("request_id must differ from lifecycle delegation_id")
    if packet["mode"] not in {"implement", "fix-review", "ready", "redispatch-ci", "publish"}:
        fail("mode must be implement, fix-review, ready, redispatch-ci, or publish")
    if packet["base_branch"] != "master":
        fail("base_branch must be master")
    if not SHA_RE.fullmatch(packet["base_sha"]):
        fail("base_sha must be a full lowercase SHA")
    if packet["closes_issue"] not in {"true", "false"}:
        fail("closes_issue must be true or false")
    closes_number = packet["closes_issue_number"]
    if closes_number != "none" and (not closes_number.isdigit() or int(closes_number) <= 0):
        fail("closes_issue_number must be none or a positive integer")
    if (packet["closes_issue"] == "true") != (closes_number != "none"):
        fail("closes_issue and closes_issue_number disagree")
    if not ID_RE.fullmatch(packet["authorization_reference"]):
        fail("authorization_reference must be an identifier")
    try:
        expires = datetime.fromisoformat(packet["expires_at"].replace("Z", "+00:00"))
    except ValueError:
        fail("expires_at must be an ISO 8601 timestamp")
    if expires.tzinfo is None:
        fail("expires_at must include a timezone")
    now = datetime.now(timezone.utc)
    if expires <= now or expires > now + timedelta(days=7):
        fail("packet is expired or expires more than 7 days ahead")
    if packet["target_type"] not in {"issue", "pull_request"}:
        fail("target_type must be issue or pull_request")
    if not packet["target_number"].isdigit() or int(packet["target_number"]) <= 0:
        fail("target_number must be a positive integer")
    if packet["report_to"] != f"{packet['target_type']}:{packet['target_number']}":
        fail("report_to must match the target")
    branch_match = BRANCH_RE.fullmatch(packet["branch"])
    if not branch_match:
        fail("branch must match claude/issue-N-<slug>")
    if packet["mode"] == "implement" or (
        packet["mode"] == "publish" and packet["target_type"] == "issue"
    ):
        if packet["target_type"] != "issue":
            fail("implement mode requires an issue target")
        if branch_match.group(1) != packet["target_number"]:
            fail("implement branch issue number must match the target")
        if packet.get("expected_head", "none") != "none":
            fail("implement and issue-target publish modes require expected_head none")
        if closes_number != "none" and closes_number != packet["target_number"]:
            fail("implement closes_issue_number must match the target issue")
    else:
        if packet["target_type"] != "pull_request":
            fail("fix-review, ready, redispatch-ci, and publish modes require a pull_request target")
        if not SHA_RE.fullmatch(packet.get("expected_head", "")):
            fail("fix-review, ready, redispatch-ci, and publish modes require expected_head")
    publish_fields = {
        "source_run_id", "pre_push_review_evidence",
        "pre_push_review_attestation",
    }
    if packet["mode"] == "publish":
        if not packet.get("source_run_id", "").isdigit():
            fail("publish mode requires a numeric source_run_id")
        if not packet.get("pre_push_review_evidence"):
            fail("publish mode requires pre_push_review_evidence")
        # Same attribution-declaration boundary as the Ready gate:
        # not mechanical proof of reviewer identity, bound per
        # comment, family, patch hash, tree, and request ID in
        # parse_pre_push_review_evidence.
        attestation = packet.get("pre_push_review_attestation", "")
        if not attestation.startswith(
            "owner-or-orchestrator-attribution-declaration:not-mechanical-proof;"
        ):
            fail("publish mode requires bound owner pre_push_review_attestation")
    elif packet.keys() & publish_fields:
        fail("publish-only fields are not accepted in other modes")
    # The generated commit message is owner text that lands on the
    # branch: any GitHub closing reference in it must be the one the
    # packet explicitly authorizes (and must name this repository).
    message_numbers, message_foreign = closing_references(
        packet["commit_message"], packet["repo"])
    authorized = set() if closes_number == "none" else {closes_number}
    if message_foreign or not message_numbers <= authorized:
        fail("commit_message contains an unauthorized issue-closing reference")
    if packet["mode"] == "ready":
        if not packet.get("review_evidence"):
            fail("ready mode requires review_evidence")
        # This is an owner/orchestrator attribution declaration, not
        # mechanical proof of reviewer identity. It is bound per comment,
        # family, exact head, and review request in parse_review_evidence.
        attestation = packet.get("review_attestation", "")
        if not attestation.startswith(
            "owner-or-orchestrator-attribution-declaration:not-mechanical-proof;"
        ):
            fail("ready mode requires bound owner review_attestation")
    if len(packet["task_spec"]) < 20 or len(packet["acceptance"]) < 20:
        fail("task_spec and acceptance must be self-contained packet fields")
    if re.search(r"(?i)\b(see|refer to)\s+(the\s+)?(issue|pr|above)\b|上記|別途参照", packet["task_spec"] + " " + packet["acceptance"]):
        fail("task_spec and acceptance must not delegate the specification elsewhere")
    allowed_paths(packet)
    return packet


def _normalized_component(component: str) -> str:
    """Windows-comparison form of one path component.

    Win32 strips trailing dots/spaces and treats names
    case-insensitively; an NTFS alternate-data-stream suffix
    (``name:stream``) still names ``name``. Comparing in this
    form stops ``.PRE-COMMIT-CONFIG.YAML.`` or
    ``scripts/check-files.sh `` from slipping past the forbidden
    list on a Windows checkout.
    """
    component = unicodedata.normalize("NFC", component)
    component = component.split(":", 1)[0]
    return component.rstrip(" .").casefold()


def _normalized_path(path: str) -> str:
    """Normalized comparison form; keeps a trailing slash marker."""
    trailing_slash = path.replace("\\", "/").endswith("/")
    parts = [
        _normalized_component(part)
        for part in path.replace("\\", "/").split("/")
        if part not in ("", ".")
    ]
    normalized = "/".join(parts)
    if trailing_slash and normalized:
        normalized += "/"
    return normalized


def _module_stem(filename: str) -> str | None:
    """Importable top-level module name for a file, or None."""
    normalized = _normalized_component(filename)
    for suffix in (".py", ".pyi", ".pyc", ".so", ".pyd"):
        if normalized.endswith(suffix):
            stem = normalized[: -len(suffix)].split(".", 1)[0]
            return stem if stem.isidentifier() else None
    return None


def _shadow_module_name(normalized_path: str) -> str | None:
    """Stdlib/startup name shadowed by a path, if any.

    Covers direct modules (``<dir>/json.py``) and packages or
    namespace packages (``<dir>/json/__init__.py``,
    ``<dir>/json/data.txt``) in every sys.path directory.
    """
    parts = normalized_path.rstrip("/").split("/")
    for shadow_dir in PYTHON_SHADOW_DIRS:
        dir_parts = shadow_dir.split("/")
        if parts[: len(dir_parts)] != dir_parts or len(parts) <= len(dir_parts):
            continue
        rest = parts[len(dir_parts):]
        if len(rest) == 1:
            name = _module_stem(rest[0])
        else:
            name = rest[0] if rest[0].isidentifier() else None
        if name in STDLIB_MODULE_NAMES:
            return name
    return None


_NORMALIZED_FORBIDDEN_PATHS = tuple(
    _normalized_path(forbidden) for forbidden in FORBIDDEN_PATHS
)


def is_forbidden_path(path: str) -> bool:
    """Forbidden check in Windows-normalized form.

    Exact/prefix entries, plus fnmatch globs for test_*.py and
    any-depth tool-config entries. Case, trailing dots/spaces,
    backslashes, and ADS suffixes cannot bypass it, and a
    stdlib/startup shadow module in a sys.path directory is
    forbidden even though it is not enumerated in FORBIDDEN_PATHS.
    """
    normalized = _normalized_path(path)
    if _shadow_module_name(normalized):
        return True
    for forbidden in _NORMALIZED_FORBIDDEN_PATHS:
        if "*" in forbidden:
            if fnmatch.fnmatchcase(normalized, forbidden):
                return True
        elif normalized == forbidden or normalized.startswith(forbidden):
            return True
    return False


# Windows reserved device names, with or without an extension.
_WINDOWS_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{digit}" for digit in "123456789¹²³"}
    | {f"lpt{digit}" for digit in "123456789¹²³"}
)


def _windows_noncanonical(path: str) -> bool:
    """Paths a Windows checkout would rewrite, reject, or collide.

    Changed/allowed paths must already be in canonical form:
    no backslashes, empty or ``.`` components, trailing dots or
    spaces, ADS colons, or reserved device names. Normalizing
    instead of rejecting would let two distinct git paths name
    one Windows file.
    """
    if "\\" in path:
        return True
    for component in path.rstrip("/").split("/"):
        if component in ("", ".", ".."):
            return True
        if component != component.rstrip(" ."):
            return True
        if ":" in component:
            return True
        stem = unicodedata.normalize("NFC", component).split(".", 1)[0]
        if stem.casefold() in _WINDOWS_RESERVED_NAMES:
            return True
    return False


def allowed_paths(packet: dict[str, str]) -> list[str]:
    paths = [item.strip() for item in packet["allowed_paths"].split(",") if item.strip()]
    if not paths:
        fail("allowed_paths must not be empty")
    for path in paths:
        pure = PurePosixPath(path)
        if CONTROL_CHAR_RE.search(path):
            fail(f"allowed path contains control characters: {json.dumps(path)}")
        if pure.is_absolute() or ".." in pure.parts or path.startswith("./"):
            fail(f"unsafe allowed path: {json.dumps(path)}")
        if _windows_noncanonical(path):
            fail(f"allowed path is not Windows-canonical: {json.dumps(path)}")
        if is_forbidden_path(path):
            fail(f"forbidden allowed path: {json.dumps(path)}")
    return paths


def path_allowed(path: str, patterns: list[str]) -> bool:
    if is_forbidden_path(path):
        return False
    for pattern in patterns:
        if pattern.endswith("/") and path.startswith(pattern):
            return True
        if fnmatch.fnmatchcase(path, pattern):
            return True
    return False


class GhApi:
    def __init__(self, repo: str):
        self.repo = repo

    def get(self, endpoint: str):
        result = subprocess.run(
            ["gh", "api", endpoint], check=False, capture_output=True, text=True
        )
        if result.returncode != 0:
            fail(f"GitHub API GET failed for {endpoint}: {result.stderr.strip()}")
        return json.loads(result.stdout)

    def request(self, method: str, endpoint: str, payload: dict):
        result = subprocess.run(
            ["gh", "api", "--method", method, endpoint, "--input", "-"],
            input=json.dumps(payload),
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            fail(f"GitHub API {method} failed for {endpoint}: {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else {}

    def optional_ref(self, branch: str):
        result = subprocess.run(
            ["gh", "api", f"repos/{self.repo}/git/ref/heads/{branch}"],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            if "404" in result.stderr or "Not Found" in result.stderr:
                return None
            fail(f"could not read branch {branch}: {result.stderr.strip()}")
        return json.loads(result.stdout)

    def get_list(self, endpoint: str, key: str | None = None):
        """Fetch every page; never silently truncate gate evidence."""
        items = []
        page = 1
        while True:
            separator = "&" if "?" in endpoint else "?"
            payload = self.get(f"{endpoint}{separator}per_page=100&page={page}")
            batch = payload.get(key, []) if key else payload
            if not isinstance(batch, list):
                fail(f"GitHub API list response is malformed for {endpoint}")
            items.extend(batch)
            total = payload.get("total_count") if isinstance(payload, dict) else None
            if len(batch) < 100 or (total is not None and len(items) >= total):
                return items
            page += 1
            if page > 100:
                fail(f"GitHub API list is too large for {endpoint}")


def prs_for_branch(api: GhApi, branch: str, state: str = "open"):
    owner = api.repo.split("/")[0]
    return api.get_list(
        f"repos/{api.repo}/pulls?state={state}&head={owner}:{branch}")


def pr_for_branch(api: GhApi, branch: str):
    prs = prs_for_branch(api, branch, "open")
    return prs[0] if prs else None


def reject_closed_pr_for_branch(api: GhApi, branch: str) -> None:
    """A closed delegation PR must never be resurrected by resume.

    Resume/create paths look up open PRs only, so without this check
    a closed PR plus a surviving resume commit would silently create
    a fresh PR for work the owner already closed.
    """
    closed = [pr for pr in prs_for_branch(api, branch, "all")
              if pr.get("state") != "open"]
    if closed:
        fail("a closed pull request already exists for the delegation "
             "branch; do not resurrect it, retire the branch or get a "
             "user decision")


# Every keyword form GitHub turns into an automatic issue close on
# merge: close/closes/closed, fix/fixes/fixed, resolve/resolves/
# resolved, with an optional colon and an optional owner/repo
# qualifier (e.g. "Fixes: the9ball/.dotfiles#123"). Anything narrower
# lets an unapproved reference slip into a PR body or a generated
# commit message and close an issue at merge time. Three further
# forms are detected as well. A keyword followed by a full issue
# URL ("Fixes https://github.com/o/r/issues/123") and a keyword
# wrapped in markdown emphasis ("**Fixes** #123") are counted
# fail-closed: whether or not GitHub would act on those spellings,
# an owner packet or PR body containing them is expressing a close
# intent this gate has not authorized, so they are counted (or
# flagged foreign) exactly like the # form instead of passing
# silently. A keyword plus the GH-N shorthand ("Closes GH-12") is
# counted because GitHub does act on it: spring-projects/spring-boot
# commit f92bec5, whose message is only "Closes gh-53280", closed
# issue #53280, and the integrated review that flagged this gap
# verified the same pattern in six Spring Boot / Spring Framework
# cases. An earlier gate response claimed GH-N is not closing
# syntax; that claim was wrong and is retracted. GH-N is GitHub's
# same-repository shorthand, so it never sets the foreign flag.
CLOSING_REF_RE = re.compile(
    r"(?i)[*_]{0,2}(?<![A-Za-z0-9])(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)"
    r"[*_]{0,2}\s*:?\s+(?:([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+))?#([0-9]+)"
)
CLOSING_URL_RE = re.compile(
    r"(?i)[*_]{0,2}(?<![A-Za-z0-9])(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)"
    r"[*_]{0,2}\s*:?\s+https?://github\.com/"
    r"([A-Za-z0-9][A-Za-z0-9_.-]*)/([A-Za-z0-9_.-]+)/issues/([0-9]+)"
)
CLOSING_GH_RE = re.compile(
    r"(?i)[*_]{0,2}(?<![A-Za-z0-9])(?:close|closes|closed|fix|fixes|fixed|resolve|resolves|resolved)"
    r"[*_]{0,2}\s*:?\s+GH-([0-9]+)"
)


def closing_references(text: str, repo: str | None = None):
    """Issue numbers a text would close in ``repo``, plus a foreign flag.

    Unqualified references count for ``repo``; a reference qualified
    with a different owner/repo sets the foreign flag instead. The
    GH-N shorthand is unqualified by definition (same repository),
    so it only ever adds to the number set.
    """
    numbers: set[str] = set()
    foreign = False
    for pattern in (CLOSING_REF_RE, CLOSING_URL_RE):
        for match in pattern.finditer(text or ""):
            if match.group(1):
                qualified = f"{match.group(1)}/{match.group(2)}"
                if repo is not None and qualified.lower() != repo.lower():
                    foreign = True
                    continue
            numbers.add(match.group(3))
    for match in CLOSING_GH_RE.finditer(text or ""):
        numbers.add(match.group(1))
    return numbers, foreign


def closes_numbers(body: str, repo: str | None = None) -> set[str]:
    numbers, _foreign = closing_references(body, repo)
    return numbers


def validate_existing_pr(packet, api, pr, head_sha, require_draft=True,
                         metadata_head_shas=None):
    if pr.get("state") != "open":
        fail("existing pull request is not open")
    if require_draft and not pr.get("draft"):
        fail("existing pull request must still be Draft")
    if pr["base"]["ref"] != "master" or pr["base"]["repo"]["full_name"] != api.repo:
        fail("existing pull request base is not this repository's master")
    if pr["head"]["ref"] != packet["branch"] or pr["head"]["repo"]["full_name"] != api.repo:
        fail("existing pull request head does not match the packet")
    if pr["head"]["sha"] != head_sha:
        fail("existing pull request head SHA does not match")
    if pr.get("title") != packet["pr_title"]:
        fail("existing pull request title does not match the packet")
    expected_closes = (
        set() if packet["closes_issue_number"] == "none"
        else {packet["closes_issue_number"]}
    )
    body_numbers, body_foreign = closing_references(
        pr.get("body") or "", api.repo)
    if body_foreign:
        fail("existing pull request body closes an issue in another repository")
    if body_numbers != expected_closes:
        fail("existing pull request Closes target does not match the packet")
    metadata_heads = metadata_head_shas or {head_sha}
    if not any(metadata_matches(pr.get("body") or "", packet, item)
               for item in metadata_heads):
        fail("existing pull request delegation metadata does not match")
    body = pr.get("body") or ""
    hash_match = re.search(r"(?m)^report-sha256: ([0-9a-f]{64})$", body)
    if hash_match:
        report = report_from_pr_body(body)
        if hashlib.sha256(report.encode()).hexdigest() != hash_match.group(1):
            fail("existing pull request report hash does not match")


def validate_single_writer_issue(packet, api):
    issue_number = BRANCH_RE.fullmatch(packet["branch"]).group(1)
    prefix = f"claude/issue-{issue_number}-"
    refs = api.get_list(
        f"repos/{api.repo}/git/matching-refs/heads/{prefix}"
    )
    other_refs = [
        item.get("ref", "").removeprefix("refs/heads/")
        for item in refs
        if item.get("ref", "").removeprefix("refs/heads/") != packet["branch"]
    ]
    if other_refs:
        fail(f"another delegation branch exists for issue {issue_number}: {other_refs[0]}")
    open_prs = api.get_list(f"repos/{api.repo}/pulls?state=open")
    for pr in open_prs:
        head = pr.get("head", {})
        if (head.get("repo", {}).get("full_name") == api.repo
                and head.get("ref", "").startswith(prefix)
                and head.get("ref") != packet["branch"]):
            fail(f"another delegation PR exists for issue {issue_number}: #{pr.get('number')}")


def actual_diff_paths(packet, api, base_sha, head_sha):
    """Validate the real resumed diff, not only its commit metadata."""
    compare = api.get(f"repos/{api.repo}/compare/{base_sha}...{head_sha}")
    if compare.get("status") != "ahead" or compare.get("total_commits") != 1:
        fail("resumed head is not exactly one commit ahead of its base")
    if compare.get("merge_base_commit", {}).get("sha") != base_sha:
        fail("resumed head merge base does not match")
    files = compare.get("files")
    if not isinstance(files, list) or not files or len(files) >= 300:
        fail("resumed diff file list is unavailable or truncated")
    paths = []
    for item in files:
        paths.append(item["filename"])
        if item.get("previous_filename"):
            paths.append(item["previous_filename"])
        if item.get("status") in {"renamed", "copied"} and not item.get("previous_filename"):
            fail("resumed renamed file is missing previous_filename")
    # Judge new-module and Windows-collision checks against the
    # real base tree, not only the diff path list.
    base_entries = tree_entries(api, base_sha)
    head_entries = tree_entries(api, head_sha)
    validate_changed_paths(
        paths, packet,
        existing_paths=[item.get("path") for item in base_entries
                        if item.get("type") != "tree"],
    )
    for entries in (base_entries, head_entries):
        modes = {item.get("path"): item.get("mode") for item in entries}
        if any(modes.get(path) in {"120000", "160000"} for path in paths):
            fail("symlink and gitlink changes are not allowed in delegation")
    return paths


def commit_info(api: GhApi, sha: str):
    return api.get(f"repos/{api.repo}/commits/{sha}")


def tree_entries(api, sha: str):
    """Recursive tree entries for a commit, cached per immutable SHA.

    Ready revalidation runs several times in one process; the
    base tree cannot change under its SHA, so caching it does
    not weaken the gate.
    """
    cache = getattr(api, "_tree_entries_cache", None)
    if cache is None:
        cache = {}
        try:
            api._tree_entries_cache = cache
        except AttributeError:
            pass
    if sha not in cache:
        commit = commit_info(api, sha)
        tree_sha = commit.get("commit", {}).get("tree", {}).get("sha", sha)
        tree = api.get(f"repos/{api.repo}/git/trees/{tree_sha}?recursive=1")
        if tree.get("truncated"):
            fail("repository tree is truncated")
        cache[sha] = tree.get("tree", [])
    return cache[sha]


def tree_paths(api, sha: str) -> list[str]:
    return [item.get("path") for item in tree_entries(api, sha)
            if item.get("type") != "tree"]


def metadata_matches(body: str, packet: dict[str, str], head_sha: str) -> bool:
    # Only the generated HTML-comment block counts: marker strings in
    # prose, quoted text, or a report field elsewhere in the body must
    # not satisfy the metadata check.
    text = body or ""
    start = text.find("<!-- claude-delegation")
    if start < 0:
        return False
    end = text.find("-->", start)
    if end < 0:
        return False
    block = text[start:end]
    return all(marker in block for marker in (
        f"delegation-id: {packet['delegation_id']}",
        f"branch: {packet['branch']}",
        f"head: {head_sha}",
        f"closes-issue: {packet['closes_issue_number']}",
        f"title: {packet['pr_title']}",
    ))


def resume_head(packet, api, branch_sha, parent_sha):
    commit = commit_info(api, branch_sha)
    parents = [item["sha"] for item in commit.get("parents", [])]
    detail = commit.get("commit", {})
    message = detail.get("message", "").splitlines()[0]
    # Same identity filter as the Ready commit-range check: author
    # and committer name and email must all be the delegation bot.
    # These strings are forgeable, so this is a consistency filter,
    # not proof of origin; the binding to postflight is the exact
    # head SHA, which validate_existing_pr cross-checks against the
    # PR-body metadata postflight generated for its pushed commit.
    identities_ok = all(
        detail.get(role, {}).get("name") == DELEGATION_AUTHOR_NAME
        and detail.get(role, {}).get("email") == DELEGATION_AUTHOR_EMAIL
        for role in ("author", "committer")
    )
    if parents == [parent_sha] and message == packet["commit_message"] and identities_ok:
        return branch_sha
    return None


def resume_tree_sha(api, head_sha):
    commit = commit_info(api, head_sha)
    tree = commit.get("commit", {}).get("tree", {}).get("sha", "")
    if not SHA_RE.fullmatch(tree):
        fail("resumed head tree SHA is unavailable")
    return tree


def pr_changed_paths(packet, api, pr_number):
    """Cumulative PR paths (rename/copy source and destination).

    The MAX_CHANGED_PATHS cap applies to this cumulative list at
    redispatch-ci and Ready time, not only to each package: fix
    cycles cannot grow a delegation past the cap one package at a
    time. Cumulative patch bytes across fix cycles are not capped
    (only each package is, at MAX_PATCH_BYTES): the PR files API
    does not reliably expose full patch text, so byte growth is
    bounded by the per-package cap, the cumulative path cap, and
    the orchestrator splitting work that outgrows reviewable size.
    Measure cumulative size in real runs before adding a byte cap.
    New-module and Windows-collision checks also run on this
    cumulative list against the packet base tree, so a module
    added in an earlier fix cycle still HOLDs at Ready time.
    """
    files = api.get_list(f"repos/{api.repo}/pulls/{pr_number}/files")
    paths = []
    for item in files:
        paths.append(item["filename"])
        if item.get("previous_filename"):
            paths.append(item["previous_filename"])
        if item.get("status") in {"renamed", "copied"} and not item.get("previous_filename"):
            fail("renamed file is missing previous_filename")
    validate_changed_paths(
        paths, packet, existing_paths=tree_paths(api, packet["base_sha"]))
    return paths


def validate_remote(packet: dict[str, str], api: GhApi, trigger_number: int, trigger_is_pr: bool):
    if packet["repo"] != api.repo:
        fail("packet repo does not match this repository")
    if int(packet["target_number"]) != trigger_number:
        fail("packet target does not match the triggering comment")
    if (packet["target_type"] == "pull_request") != trigger_is_pr:
        fail("packet target type does not match the triggering comment")

    master = api.get(f"repos/{api.repo}/git/ref/heads/master")
    master_sha = master["object"]["sha"]
    compare = api.get(f"repos/{api.repo}/compare/{packet['base_sha']}...{master_sha}")
    if compare.get("status") not in {"ahead", "identical"}:
        fail("base_sha is not an ancestor of current master")

    validate_single_writer_issue(packet, api)
    branch_ref = api.optional_ref(packet["branch"])
    if packet["mode"] == "publish" and packet["target_type"] == "issue":
        # Publish recreates the staged commit and pushes it for the
        # first time: the branch must not exist yet. An existing
        # branch head was already pushed (by an earlier publish) and
        # is handled by fix-review/resume, never by re-publishing.
        issue = api.get(f"repos/{api.repo}/issues/{trigger_number}")
        if issue.get("state") != "open" or "pull_request" in issue:
            fail("target issue is not an open issue")
        reject_closed_pr_for_branch(api, packet["branch"])
        if branch_ref is not None:
            fail("delegation branch already exists; publish does not re-push it")
        if master_sha != packet["base_sha"]:
            fail("publish base_sha must equal current master")
        return {"checkout_sha": packet["base_sha"], "master_sha": master_sha}
    if packet["mode"] == "implement":
        # Closed target issue or closed delegation PR: never resume
        # or recreate work the owner already closed.
        issue = api.get(f"repos/{api.repo}/issues/{trigger_number}")
        if issue.get("state") != "open" or "pull_request" in issue:
            fail("target issue is not an open issue")
        reject_closed_pr_for_branch(api, packet["branch"])
        if branch_ref is not None:
            branch_sha = branch_ref["object"]["sha"]
            existing_pr = pr_for_branch(api, packet["branch"])
            if existing_pr:
                validate_existing_pr(packet, api, existing_pr, branch_sha)
                if not resume_head(packet, api, branch_sha, packet["base_sha"]):
                    fail("existing delegation PR head is not the expected resume commit")
                resume_paths = actual_diff_paths(packet, api, packet["base_sha"], branch_sha)
                return {"checkout_sha": packet["base_sha"], "master_sha": master_sha,
                        "resume_head": branch_sha, "resume_paths": resume_paths,
                        "resume_tree_sha": resume_tree_sha(api, branch_sha),
                        "pull_request": existing_pr}
            if resume_head(packet, api, branch_sha, packet["base_sha"]):
                resume_paths = actual_diff_paths(packet, api, packet["base_sha"], branch_sha)
                return {"checkout_sha": packet["base_sha"], "master_sha": master_sha,
                        "resume_head": branch_sha, "resume_paths": resume_paths,
                        "resume_tree_sha": resume_tree_sha(api, branch_sha)}
            fail("delegation branch already exists; single-writer check failed")
        if master_sha != packet["base_sha"]:
            fail("implement base_sha must equal current master")
        return {"checkout_sha": packet["base_sha"], "master_sha": master_sha}

    pr = api.get(f"repos/{api.repo}/pulls/{trigger_number}")
    if pr.get("state") != "open":
        fail("target pull request is not open")
    if pr["base"]["ref"] != "master" or pr["base"]["repo"]["full_name"] != api.repo:
        fail("target pull request base is not this repository's master")
    if pr["head"]["ref"] != packet["branch"] or pr["head"]["repo"]["full_name"] != api.repo:
        fail("target pull request head branch does not match the packet")
    if branch_ref is None or branch_ref["object"]["sha"] != pr["head"]["sha"]:
        fail("remote branch head does not match pull request head")
    if pr["head"]["sha"] != packet["expected_head"]:
        # Idempotent fix-review resume: a previous postflight may already
        # have pushed exactly one delegation commit on expected_head.
        if packet["mode"] == "fix-review" and resume_head(
            packet, api, pr["head"]["sha"], packet["expected_head"]
        ):
            # Recovery boundary: the previous postflight may have pushed
            # this commit and then failed before updating the PR body.
            # The old body therefore still names expected_head. Accept
            # only that exact old metadata here; postflight rewrites the
            # body to the resumed head before CI dispatch/Ready.
            validate_existing_pr(
                packet, api, pr, pr["head"]["sha"],
                metadata_head_shas={pr["head"]["sha"], packet["expected_head"]},
            )
            resume_paths = actual_diff_paths(
                packet, api, packet["expected_head"], pr["head"]["sha"]
            )
            return {"checkout_sha": packet["expected_head"], "master_sha": master_sha,
                    "pull_request": pr, "resume_head": pr["head"]["sha"],
                    "resume_paths": resume_paths,
                    "resume_tree_sha": resume_tree_sha(api, pr["head"]["sha"])}
        fail("target pull request head does not match expected_head")
    validate_existing_pr(
        packet, api, pr, packet["expected_head"],
        require_draft=packet["mode"] in {"fix-review", "redispatch-ci", "publish"},
    )
    if packet["mode"] == "redispatch-ci":
        # Redispatch-only recovery (e.g. master moved and the old CI
        # context went stale): head and PR-body metadata already
        # match, so this is a resume state, not an edit request.
        # Preflight outputs resume=true, the edit job is skipped, and
        # postflight only refreshes the body and redispatches CI for
        # the unchanged exact head. A plain fix-review packet with a
        # matching head deliberately does NOT take this path: it is
        # an edit request and must produce a new commit.
        validate_delegation_commit_range(
            packet, api, master_sha, packet["expected_head"])
        return {
            "checkout_sha": packet["expected_head"],
            "master_sha": master_sha,
            "pull_request": pr,
            "resume_head": packet["expected_head"],
            "resume_paths": pr_changed_paths(packet, api, trigger_number),
            "resume_tree_sha": resume_tree_sha(api, packet["expected_head"]),
        }
    return {
        "checkout_sha": packet["expected_head"],
        "master_sha": master_sha,
        "pull_request": pr,
    }


def packet_from_env() -> tuple[dict[str, str], int, bool]:
    body = os.environ.get("COMMENT_BODY", "")
    trigger_number = int(os.environ.get("TRIGGER_NUMBER", "0"))
    trigger_is_pr = os.environ.get("TRIGGER_IS_PR") == "true"
    return parse_packet(body), trigger_number, trigger_is_pr


def write_outputs(values: dict[str, str]) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={value}\n")
    print(json.dumps(values, ensure_ascii=False, sort_keys=True))


def redact(text: str) -> str:
    token = os.environ.get("GH_TOKEN", "")
    if token:
        text = text.replace(token, "<redacted>")
        encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        text = text.replace(encoded, "<redacted>")
    return text


def run(command: list[str], cwd: Path | None = None, input_text: str | None = None,
        env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        command, cwd=cwd, input=input_text, check=False, capture_output=True,
        text=True, env=env,
    )
    if result.returncode != 0:
        fail(redact(f"command failed ({' '.join(command)}): {result.stderr.strip()}"))
    return result.stdout


def parse_name_status(output: str) -> list[str]:
    fields = [field for field in output.split("\0") if field]
    paths: list[str] = []
    index = 0
    while index < len(fields):
        status = fields[index]; index += 1
        count = 2 if status[:1] in {"R", "C"} else 1
        if index + count > len(fields):
            fail("malformed git name-status output")
        # Both rename/copy source and destination must be allowed.
        paths.extend(fields[index:index + count]); index += count
    return paths


def git_existing_paths(workspace: Path) -> list[str]:
    """Tracked paths at the checkout HEAD (the packet base/head)."""
    output = run(
        ["git", "ls-tree", "-r", "--name-only", "-z", "HEAD"],
        cwd=workspace,
    )
    return [path for path in output.split("\0") if path]


def changed_paths(workspace: Path) -> list[str]:
    output = run(
        ["git", "diff", "--cached", "--name-status", "-z", "--find-renames"],
        cwd=workspace,
    )
    paths = parse_name_status(output)
    numstat = run(
        ["git", "diff", "--cached", "--numstat", "-z", "--find-renames"],
        cwd=workspace,
    )
    if any(entry.startswith("-\t-\t") for entry in numstat.split("\0")):
        fail("binary changes are not allowed in delegation")
    raw = run(["git", "diff", "--cached", "--raw", "-z", "--find-renames"], cwd=workspace)
    for entry in raw.split("\0"):
        if entry.startswith(":"):
            modes = entry[1:].split()
            if any(mode in {"120000", "160000"} for mode in modes[:2]):
                fail("symlink and gitlink changes are not allowed in delegation")
    return paths


def validate_patch_size(patch: str) -> None:
    if len(patch.encode("utf-8", "replace")) > MAX_PATCH_BYTES:
        fail(f"delegation patch exceeds {MAX_PATCH_BYTES} bytes")


def _reject_normalized_collisions(paths, existing_paths) -> None:
    """Reject paths that collide under Windows normalization.

    Two distinct git paths that differ only in case, trailing
    dots/spaces, or Unicode form name one Windows file, as do a
    file and a directory whose names differ only that way. The
    same check runs against the base tree when the caller
    supplies it, so adding ``Docs/new.md`` beside ``docs/`` or
    case-only-renaming an existing file HOLDs instead of
    producing a checkout that rewrites or overwrites files.
    """
    seen_full: dict[str, str] = {}
    seen_prefix: dict[str, str] = {}
    for path in paths:
        normalized = _normalized_path(path)
        if seen_full.get(normalized, path) != path:
            fail(f"changed paths collide under Windows normalization: "
                 f"{json.dumps([seen_full[normalized], path])}")
        if seen_prefix.get(normalized, path) != path:
            fail(f"changed path collides with a changed directory under "
                 f"Windows normalization: {json.dumps(path)}")
        seen_full[normalized] = path
        parts = path.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            normalized_prefix = _normalized_path(prefix)
            if seen_full.get(normalized_prefix, prefix) != prefix:
                fail(f"changed directory collides with a changed path under "
                     f"Windows normalization: {json.dumps(prefix)}")
            seen_prefix.setdefault(normalized_prefix, prefix)
    if existing_paths is None:
        return
    existing_full = {_normalized_path(item): item for item in existing_paths}
    existing_prefix: dict[str, str] = {}
    for item in existing_paths:
        parts = item.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            existing_prefix.setdefault(_normalized_path(prefix), prefix)
    for path in paths:
        normalized = _normalized_path(path)
        for table in (existing_full, existing_prefix):
            if table.get(normalized, path) != path:
                fail(f"changed path collides with an existing path under "
                     f"Windows normalization: {json.dumps(path)}")
        parts = path.split("/")
        for index in range(1, len(parts)):
            prefix = "/".join(parts[:index])
            normalized_prefix = _normalized_path(prefix)
            for table in (existing_full, existing_prefix):
                if table.get(normalized_prefix, prefix) != prefix:
                    fail(f"changed directory collides with an existing path "
                         f"under Windows normalization: {json.dumps(prefix)}")


def _reject_new_top_level_modules(paths, existing_paths) -> None:
    """HOLD on new top-level modules/packages in sys.path dirs.

    Judged against the base tree when supplied: modifying an
    existing product module stays allowed, adding a new module
    or package (stdlib-named or not) does not, because it can
    shadow imports of the entry points CI/prek executes there.
    Without a base tree only the known product modules and
    known existing subdirectories are recognized (fail-closed).
    """
    if existing_paths is None:
        existing_modules = {
            _normalized_path(item) for item in KNOWN_EDITABLE_TOP_LEVEL_MODULES
        }
        existing_entries = {
            shadow_dir: set(entries)
            for shadow_dir, entries in KNOWN_SHADOW_DIR_ENTRIES.items()
        }
    else:
        existing_modules = {_normalized_path(item) for item in existing_paths}
        existing_entries = {shadow_dir: set() for shadow_dir in PYTHON_SHADOW_DIRS}
        for item in existing_paths:
            normalized = _normalized_path(item)
            parts = normalized.split("/")
            for shadow_dir in PYTHON_SHADOW_DIRS:
                dir_parts = shadow_dir.split("/")
                if parts[: len(dir_parts)] == dir_parts and len(parts) > len(dir_parts) + 1:
                    existing_entries[shadow_dir].add(parts[len(dir_parts)])
    for path in paths:
        normalized = _normalized_path(path)
        parts = normalized.split("/")
        for shadow_dir in PYTHON_SHADOW_DIRS:
            dir_parts = shadow_dir.split("/")
            if parts[: len(dir_parts)] != dir_parts or len(parts) <= len(dir_parts):
                continue
            rest = parts[len(dir_parts):]
            if len(rest) == 1:
                if _module_stem(rest[0]) is None:
                    continue
                if normalized not in existing_modules:
                    fail(f"new top-level module in a Python execution "
                         f"directory is not allowed in delegation: "
                         f"{json.dumps(path)}")
            elif _module_stem(rest[-1]) is not None:
                if rest[0] not in existing_entries[shadow_dir]:
                    fail(f"new top-level package in a Python execution "
                         f"directory is not allowed in delegation: "
                         f"{json.dumps(path)}")


def validate_changed_paths(paths: list[str], packet: dict[str, str],
                           existing_paths=None) -> None:
    if not paths:
        fail("no changes were produced")
    if len(paths) > MAX_CHANGED_PATHS:
        fail(f"delegation changes exceed {MAX_CHANGED_PATHS} paths")
    # Reject before any path is interpolated into a PR body, comment,
    # or error message: a newline in a filename must never become a
    # forged Closes/metadata line. Errors JSON-encode the path so
    # the control character itself is never echoed raw.
    for path in paths:
        if not isinstance(path, str) or CONTROL_CHAR_RE.search(path):
            fail(f"changed path contains control characters: {json.dumps(path)}")
        if _windows_noncanonical(path):
            fail(f"changed path is not Windows-canonical: {json.dumps(path)}")
    _reject_normalized_collisions(paths, existing_paths)
    _reject_new_top_level_modules(paths, existing_paths)
    patterns = allowed_paths(packet)
    rejected = [path for path in paths if not path_allowed(path, patterns)]
    if rejected:
        fail(f"changes outside allowed_paths: {json.dumps(rejected)}")


def command_preflight(_args) -> None:
    packet, trigger_number, trigger_is_pr = packet_from_env()
    api = GhApi(os.environ["GITHUB_REPOSITORY"])
    state = validate_remote(packet, api, trigger_number, trigger_is_pr)
    trusted_sha = os.environ.get("TRUSTED_SHA", "")
    if not SHA_RE.fullmatch(trusted_sha):
        fail("trusted script checkout SHA was not pinned by preflight")
    write_outputs(
        {
            "mode": packet["mode"],
            # Resume means postflight already pushed the expected
            # commit: the workflow skips the Claude edit job entirely
            # and postflight resumes from branch/PR body/real diff/CI
            # state (artifact-less unless this run already has one).
            "resume": "true" if state.get("resume_head") else "false",
            "branch": packet["branch"],
            "checkout_sha": state["checkout_sha"],
            "delegation_id": packet["delegation_id"],
            "request_id": packet["request_id"],
            "issue_number": BRANCH_RE.fullmatch(packet["branch"]).group(1),
            "trusted_sha": trusted_sha,
            "trusted_script_sha256": hashlib.sha256(
                Path(__file__).read_bytes()
            ).hexdigest(),
        }
    )


def command_wrapper(args) -> None:
    # The only Bash command Claude may run. It exposes read-only git views;
    # it never executes repository code and accepts no paths or options.
    if args.wrapper_command == "status":
        print(run(["git", "status", "--short"], cwd=Path.cwd()), end="")
    elif args.wrapper_command == "diff-stat":
        print(run(["git", "diff", "--stat"], cwd=Path.cwd()), end="")
    elif args.wrapper_command == "diff":
        print(run(["git", "diff", "--", "."], cwd=Path.cwd()), end="")
    else:
        fail("unknown wrapper command")


def sanitize_report(report: str, packet: dict[str, str]) -> str:
    if len(report) > 8000:
        fail("delegation report is too large")
    # Every closing form counts here, not only the # form: the URL
    # and GH-N forms are closing references too (see the comment
    # above CLOSING_REF_RE), so the report is checked through the
    # same closing_references() the packet and Ready gates use.
    report_numbers, report_foreign = closing_references(
        report, packet["repo"])
    if report_numbers or report_foreign:
        fail("delegation report contains an issue-closing reference")
    forbidden = re.compile(
        r"(?i)@claude|@\w|<!--|-->|"
        r"review-evidence|ready\s+gate|delegation-id:|head:\s*[0-9a-f]{40}"
    )
    if forbidden.search(report):
        fail("delegation report contains forbidden PR-body injection markers")
    lines = [line.rstrip() for line in report.replace("\r\n", "\n").split("\n")]
    fields = {}
    for line in lines:
        match = re.match(r"^(summary|tests|unverified|review-state):\s*(.+)$", line)
        if match:
            if match.group(1) in fields:
                fail("duplicate delegation report field")
            fields[match.group(1)] = match.group(2).strip()
    if set(fields) != {"summary", "tests", "unverified", "review-state"}:
        fail("report requires summary/tests/unverified/review-state fields")
    if any(len(value) > 1000 for value in fields.values()):
        fail("delegation report field is too large")
    return "\n".join(f"{key}: {fields[key]}" for key in
                     ("summary", "tests", "unverified", "review-state"))


SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("anthropic-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai-key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}\b")),
    ("google-api-key", re.compile(r"\bAIza[A-Za-z0-9_-]{30,}\b")),
    ("bearer-token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{24,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
)


def secret_scan(labelled_texts) -> None:
    """Deterministic high-confidence secret scan; never echo a match.

    High-confidence patterns only: generic passwords and unknown token
    formats are not detected here. This narrow scan never stands
    alone: the full pinned gitleaks scan runs over the package before
    upload and over the publish range before any push, and dispatched
    CI repeats it (see module docstring secret-scan boundary).
    """
    token = os.environ.get("GH_TOKEN", "")
    for label, text in labelled_texts:
        if token and token in text:
            fail(f"secret scan failed for {label}: workflow-token")
        for name, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                fail(f"secret scan failed for {label}: {name}")


def generated_pr_body(packet, head_sha, paths, report, issue_number=None,
                      tree_sha=""):
    # Claude text is confined to sanitized one-line fields. Structure,
    # markers, and any Closes line are generated only from the packet.
    body = (
        "Claude implementation delegation (Draft; Ready is not merge approval).\n\n"
        f"delegation-id: {packet['delegation_id']}\n"
        f"request-id: {packet['request_id']}\n"
        f"head: {head_sha}\n"
        # JSON-encoded on one line: even a path that somehow carried
        # a newline/control character cannot break out into a forged
        # Closes or metadata line. validate_changed_paths rejects
        # such paths earlier; this is defense in depth.
        f"changed-paths: {json.dumps(paths, ensure_ascii=True)}\n"
        f"{report}\n\n"
        "<!-- claude-delegation\n"
        f"delegation-id: {packet['delegation_id']}\n"
        f"request-id: {packet['request_id']}\n"
        f"branch: {packet['branch']}\n"
        f"head: {head_sha}\n"
        f"closes-issue: {packet['closes_issue_number']}\n"
        f"title: {packet['pr_title']}\n"
        f"report-sha256: {hashlib.sha256(report.encode()).hexdigest()}\n"
        f"tree: {tree_sha}\n"
        "-->\n"
    )
    closes = packet["closes_issue_number"]
    if closes != "none":
        if issue_number is not None and str(issue_number) != closes:
            fail("generated PR Closes target does not match the packet")
        body += f"\nCloses #{closes}\n"
    # Verify the assembled body as a whole, not only its parts: the
    # changed-paths JSON embeds path names verbatim, so a path like
    # "docs/notes Fixes #999 extra.md" would otherwise smuggle an
    # unauthorized closing reference into the published body even
    # though the report and the packet were each clean. The only
    # closing reference the body may contain is the packet's own.
    body_numbers, body_foreign = closing_references(body, packet["repo"])
    authorized = set() if closes == "none" else {closes}
    if body_foreign or body_numbers != authorized:
        fail("generated PR body contains an unauthorized issue-closing "
             "reference")
    return body


def report_from_pr_body(body: str | None) -> str:
    """Recover sanitized report fields after package artifact expiry."""
    fields = {}
    for line in (body or "").splitlines():
        match = re.match(r"^(summary|tests|unverified|review-state):\s*(.+)$", line)
        if match and match.group(1) not in fields:
            fields[match.group(1)] = match.group(2).strip()
    if set(fields) == {"summary", "tests", "unverified", "review-state"}:
        return "\n".join(
            f"{key}: {fields[key]}"
            for key in ("summary", "tests", "unverified", "review-state")
        )
    return (
        "summary: resumed existing delegation commit after artifact expiry\n"
        "tests: dispatched CI for the exact PR/head\n"
        "unverified: original Claude report artifact expired\n"
        "review-state: draft"
    )


def restore_agent_config(workspace: Path) -> None:
    """Reset Action-restored config paths to the checkout state.

    The pinned Claude Code Action restores AGENTS.md, CLAUDE.md,
    .claude/, and .mcp.json from the base branch before Claude runs.
    On a fix-review checkout (HEAD is the PR head, not the base)
    that restoration differs from HEAD, and a bare `git add -A`
    would stage the reversion as if Claude had edited those files.
    Reset each path to HEAD (or remove it when HEAD does not have
    it) before anything is staged. Untracked residue the Action
    creates under these paths (e.g. .claude/settings.local.json) is
    removed as well: `git checkout` does not touch untracked files,
    and leaving them would let `git add -A` stage them as if Claude
    had authored them, or HOLD the package on paths nobody edited.
    These paths are forbidden for delegation edits, so nothing under
    them is ever a legitimate part of the patch.
    """
    import shutil
    for rel in RESTORE_CONFIG_PATHS:
        probe = subprocess.run(
            ["git", "ls-tree", "--name-only", "HEAD", "--", rel],
            cwd=workspace, check=False, capture_output=True, text=True,
        )
        target = workspace / rel
        if probe.returncode == 0 and probe.stdout.strip():
            run(["git", "checkout", "HEAD", "--", rel], cwd=workspace)
        elif target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
        run(["git", "clean", "-fdx", "--", rel], cwd=workspace)


def command_package(args) -> None:
    packet, _trigger_number, _trigger_is_pr = packet_from_env()
    workspace = Path(args.workspace).resolve()
    output_dir = Path(args.output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    report_path = workspace / REPORT_FILE
    if not report_path.is_file():
        fail(f"Claude must write {REPORT_FILE}")
    report = sanitize_report(report_path.read_text(encoding="utf-8"), packet)
    report_path.unlink()
    restore_agent_config(workspace)
    run(["git", "add", "-A", "--", "."], cwd=workspace)
    paths = changed_paths(workspace)
    validate_changed_paths(
        paths, packet, existing_paths=git_existing_paths(workspace))
    patch = run(["git", "diff", "--cached", "--binary"], cwd=workspace)
    validate_patch_size(patch)
    if "GIT binary patch" in patch or "Binary files " in patch:
        fail("binary changes are not allowed in delegation")
    files = {
        "changes.patch": patch,
        "report.md": report + "\n",
        "paths.json": json.dumps(paths),
    }
    # Scan before anything is written to the artifact directory: the
    # package must never become a secret-bearing upload.
    secret_scan((
        ("patch", files["changes.patch"]),
        ("report", files["report.md"]),
        ("paths", files["paths.json"]),
    ))
    manifest = {}
    for name, content in files.items():
        (output_dir / name).write_text(content, encoding="utf-8")
        manifest[name] = hashlib.sha256(content.encode()).hexdigest()
    (output_dir / "manifest.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    print(json.dumps({"paths": paths}, ensure_ascii=False))

def download_package(api: GhApi, run_id: str, artifact_name: str, output_dir: Path) -> None:
    # The run ID alone does not prove provenance: confirm the run is
    # actually a claude.yml delegation run (issue_comment trigger)
    # before trusting any artifact attached to it. Artifact names are
    # unique per run but chosen by whoever started that run.
    source_run = api.get(f"repos/{api.repo}/actions/runs/{run_id}")
    if (source_run.get("path") != ".github/workflows/claude.yml"
            or source_run.get("event") != "issue_comment"):
        fail("delegation package source run is not a claude.yml delegation run")
    artifacts = api.get_list(
        f"repos/{api.repo}/actions/runs/{run_id}/artifacts", key="artifacts"
    )
    matches = [item for item in artifacts if item["name"] == artifact_name]
    if not matches:
        raise PackageUnavailableError(
            "delegation package artifact does not exist (expired or never uploaded)")
    if len(matches) != 1:
        fail("expected exactly one delegation package artifact")
    artifact = matches[0]
    if str(artifact.get("workflow_run", {}).get("id")) != str(run_id):
        fail("delegation package artifact does not belong to this run")
    if artifact.get("expired"):
        raise PackageUnavailableError("delegation package artifact has expired")
    result = subprocess.run(
        ["gh", "api", f"repos/{api.repo}/actions/artifacts/{artifact['id']}/zip"],
        check=False, capture_output=True,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", "replace") if result.stderr else ""
        # Expiry between listing and download surfaces as HTTP 410.
        # Any other download failure (auth, network, server) is a HOLD,
        # not a resumable absence.
        if "410" in stderr or "expired" in stderr.lower():
            raise PackageUnavailableError(
                "delegation package artifact has expired")
        fail("could not download delegation package artifact")
    digest = artifact.get("digest") or ""
    if digest.startswith("sha256:") and hashlib.sha256(result.stdout).hexdigest() != digest[7:]:
        fail("delegation package artifact digest mismatch")
    output_dir.mkdir(parents=True, exist_ok=True)
    expected = {"changes.patch", "report.md", "paths.json", "manifest.json"}
    try:
        with zipfile.ZipFile(io.BytesIO(result.stdout)) as archive:
            names = archive.namelist()
            if set(names) != expected or len(names) != len(expected):
                fail("unexpected files in delegation package artifact")
            # Size caps from the zip directory, before any extract:
            # a zip bomb member must HOLD without being written out.
            for name, cap in (
                ("changes.patch", MAX_PATCH_BYTES),
                ("report.md", MAX_REPORT_BYTES),
                ("paths.json", MAX_PATHS_BYTES),
                ("manifest.json", MAX_MANIFEST_BYTES),
            ):
                if archive.getinfo(name).file_size > cap:
                    fail(f"delegation package {name} exceeds {cap} bytes")
            archive.extractall(output_dir)
        manifest = json.loads((output_dir / "manifest.json").read_text(encoding="utf-8"))
    except GateError:
        raise
    except (zipfile.BadZipFile, ValueError, OSError, KeyError):
        # A present but unreadable package is tampering/corruption,
        # never a resumable absence.
        fail("delegation package artifact is unreadable")
    if set(manifest) != expected - {"manifest.json"}:
        fail("delegation package manifest is incomplete")
    for name, expected_hash in manifest.items():
        actual = hashlib.sha256((output_dir / name).read_bytes()).hexdigest()
        if actual != expected_hash:
            fail(f"delegation package file was altered: {name}")


def post_comment(api: GhApi, number: int, body: str) -> None:
    api.request("POST", f"repos/{api.repo}/issues/{number}/comments", {"body": body})


# Login of the workflow's GITHUB_TOKEN, which posts every gate comment.
AUTOMATION_COMMENT_LOGIN = "github-actions[bot]"


def has_automation_comment(comments, marker: str, head_sha: str) -> bool:
    """Return whether the gate already posted the record ``marker`` for ``head_sha``.

    Gate comments are written with the workflow's GITHUB_TOKEN, so they
    are authored by ``AUTOMATION_COMMENT_LOGIN`` (type Bot), their first
    line is exactly their marker, and they carry the head on its own
    metadata line, ``- head:`` followed by the backquoted SHA. A comment counts as an existing record only
    when all three hold, so a comment by anyone else that quotes the
    marker and head does not suppress the notification. The
    review/question jobs post Claude's replies with the same token, which
    is why the marker must be the whole first line and the head must sit
    on that metadata line rather than merely appear in the text.

    Args:
        comments: Issue or PR comment objects as returned by the REST API.
        marker: The exact first line of the gate record to look for.
        head_sha: The full head SHA the record must name.

    Returns:
        True when a matching workflow-authored record exists.
    """
    head_line = f"- head: `{head_sha}`"
    for comment in comments:
        user = comment.get("user") or {}
        if (user.get("login") != AUTOMATION_COMMENT_LOGIN
                or user.get("type") != "Bot"):
            continue
        lines = (comment.get("body") or "").splitlines()
        if lines and lines[0] == marker and head_line in lines[1:]:
            return True
    return False


def ci_run_title(pr_number, head_sha):
    return f"CI dispatch PR #{pr_number} head {head_sha}"


def post_postflight_done(api, packet, trigger_number, pr_number, pr_url,
                         head_sha, ci_state, report):
    """PR comment is canonical; the Issue is notified for issue targets.

    The notification goes to the target Issue for implement mode
    and for an issue-target publish (the publish is what actually
    creates the PR, so without it the DONE the runbook tells the
    orchestrator to wait for would never arrive on the Issue).
    """
    marker = (
        f"Claude delegation `{packet['delegation_id']}` "
        f"request `{packet['request_id']}` postflight: DONE"
    )
    body = (
        f"{marker}\n\n- PR: {pr_url}\n"
        f"- branch: `{packet['branch']}`\n- head: `{head_sha}`\n"
        f"- CI: {ci_state} `ci.yaml` dispatched from master for the exact PR/head above\n\n{report}"
    )
    comments = api.get_list(f"repos/{api.repo}/issues/{pr_number}/comments")
    if not has_automation_comment(comments, marker, head_sha):
        post_comment(api, pr_number, body)
    if (packet["mode"] == "implement"
            or (packet["mode"] == "publish"
                and packet["target_type"] == "issue")) \
            and trigger_number != pr_number:
        issue_comments = api.get_list(
            f"repos/{api.repo}/issues/{trigger_number}/comments")
        if not has_automation_comment(issue_comments, marker, head_sha):
            post_comment(api, trigger_number,
                f"{marker}\n\n- PR: {pr_url}\n- head: `{head_sha}`\n"
                "- Canonical DONE record: the PR comment with this marker/head.\n"
                f"- CI: {ci_state} `ci.yaml` dispatched from master for the exact PR/head above")


def dispatched_ci_runs(api, pr_number, head_sha, current_base):
    """Latest master-dispatched CI runs for this PR/head, newest first.

    ci.yaml is dispatched from master, so the workflow run and its
    check-runs are attached to the master SHA (current_base), never to
    the PR head. Looking up check-runs by PR head therefore cannot find
    dispatched CI. The run-name binds a run to one PR/head; several
    PRs dispatched against the same master SHA are told apart by that
    title and, below, by the run ID that owns the ci-required job.

    History is scanned newest-first page by page and stops at the
    first (latest) completed run matching this PR/head/master: older
    runs cannot change the verdict, and any newer in-progress run has
    already been collected. Fetching the whole dispatch history on
    every gate pass would grow without bound and eventually fail.
    If no completed matching run appears within
    MAX_DISPATCHED_CI_PAGES pages, only the in-progress matches seen
    so far are returned: Ready then HOLDs (no proven success) and
    postflight redispatches, putting a fresh run at the head of the
    history instead of paging deeper.
    """
    if not current_base:
        return []
    title = ci_run_title(pr_number, head_sha)
    candidates = []
    for page in range(1, MAX_DISPATCHED_CI_PAGES + 1):
        payload = api.get(
            f"repos/{api.repo}/actions/workflows/ci.yaml/runs"
            f"?event=workflow_dispatch&branch=master&per_page=100&page={page}"
        )
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            fail("GitHub API workflow runs response is malformed")
        for item in runs:
            if not (
                item.get("display_title") == title
                and item.get("head_branch") == "master"
                and item.get("head_sha") == current_base
                and item.get("path") == ".github/workflows/ci.yaml"
                and item.get("event") == "workflow_dispatch"
                and item.get("actor", {}).get("login")
                    in {"github-actions[bot]", "the9ball"}
            ):
                continue
            candidates.append(item)
            if item.get("status") == "completed":
                return candidates
        if len(runs) < 100:
            break
    return candidates

def ci_context_matches(api, run, pr_number, head_sha, current_base):
    """Check this run's ci-required job and its ci-context annotation.

    The job is fetched through the run ID, so a ci-required check from
    another PR's dispatch against the same master SHA cannot satisfy
    this PR. The job/check-run head_sha is the master SHA the workflow
    was dispatched from, not the PR head.

    The annotation binds base (the master ref at dispatch time), the
    exact PR head, the PR number, and the merge tree the dispatched
    CI constructed locally from exactly those two commits. The gate
    cannot recompute a merge tree through the API, and it does not
    need to: the tree is a deterministic function of the bound base
    and head, produced by trusted master-side CI code that re-derived
    both from the API at run time. Binding base/head/PR plus a
    well-formed tree is the proof; the tree value itself is recorded
    so the final gate can compare it with the tree GitHub actually
    merges.
    """
    if not current_base or not run.get("id"):
        return False
    jobs = api.get_list(
        f"repos/{api.repo}/actions/runs/{run['id']}/jobs", key="jobs")
    required = [
        item for item in jobs
        if item.get("name") == "ci-required"
        and item.get("head_sha") == current_base
        and item.get("status") == "completed"
        and item.get("conclusion") == "success"
    ]
    if len(required) != 1:
        return False
    job = required[0]
    # The job object names its check-run; fall back to the job ID,
    # which is the check-run ID for Actions jobs.
    check_run_id = job.get("id")
    url_match = re.search(r"/check-runs/([0-9]+)$", job.get("check_run_url") or "")
    if url_match:
        check_run_id = int(url_match.group(1))
    if not check_run_id:
        return False
    annotations = api.get_list(
        f"repos/{api.repo}/check-runs/{check_run_id}/annotations")
    for annotation in annotations:
        if annotation.get("title") != "ci-context":
            continue
        fields = dict(
            item.split("=", 1)
            for item in (annotation.get("message") or "").split()
            if "=" in item
        )
        if (set(fields) == {"base_sha", "head_sha", "merge_tree_sha", "pr_number"}
                and fields["base_sha"] == current_base
                and fields["head_sha"] == head_sha
                and fields["pr_number"] == str(pr_number)
                and SHA_RE.fullmatch(fields["merge_tree_sha"])):
            return True
    return False


def head_ci_succeeded(api, pr_number, head_sha, head_ref):
    """True only if the newest bound pull_request CI run proved the head.

    Only a normal pull_request-event run of ci.yaml attaches its
    ci-required check to the head SHA, which is what the repository
    ruleset requires. This is one of the two CI proofs the Ready
    gate requires; the master-bound dispatched proof is the other,
    and neither substitutes for the other. The fetched runs are
    sorted by created_at descending here instead of trusting the
    API's default order; the verdict comes from the newest run
    bound to this PR (pull_requests), this branch, and the exact
    head.
    A newer completed failure overrides an older success, and a
    newer not-yet-completed run blocks: while the latest bound run
    is still queued or in progress, the head has no settled CI
    verdict, so an older success is not accepted as the current
    proof even though it remains in the Actions history as a
    record. (dispatched_ci_succeeded deliberately differs: its
    in-progress run revalidates the identical master merge result,
    while a head run's revalidation is exactly what this proof is
    waiting on.) The deciding run must be completed with success,
    and its ci-required job must have succeeded on the head SHA.
    Runs GitHub created for a GITHUB_TOKEN-created PR sit awaiting
    approval until an owner approves them; until one completes
    successfully this returns False.
    """
    runs = api.get_list(
        f"repos/{api.repo}/actions/workflows/ci.yaml/runs"
        f"?event=pull_request&head_sha={head_sha}",
        key="workflow_runs")
    # Newest first by creation time, explicitly: the API's default
    # order is an assumption the verdict must not silently rest on.
    # The sort is stable, so runs without a created_at keep their
    # API order relative to each other.
    runs = sorted(
        runs, key=lambda run: run.get("created_at") or "", reverse=True)
    for run in runs:
        if run.get("head_sha") != head_sha:
            continue
        if run.get("head_branch") != head_ref:
            continue
        if not any(item.get("number") == pr_number
                   for item in run.get("pull_requests", [])):
            continue
        if run.get("status") != "completed":
            return False
        if run.get("conclusion") != "success":
            return False
        jobs = api.get_list(
            f"repos/{api.repo}/actions/runs/{run['id']}/jobs", key="jobs")
        required = [
            item for item in jobs
            if item.get("name") == "ci-required"
            and item.get("head_sha") == head_sha
            and item.get("status") == "completed"
            and item.get("conclusion") == "success"
        ]
        return len(required) == 1
    return False


def dispatched_ci_succeeded(api, pr_number, head_sha, current_base, runs=None):
    """True only if the latest completed dispatch for this context passed.

    An older success does not override a newer completed failure for
    the same PR/head/master context. A newer still-in-progress run
    for the same context does not block: it revalidates the identical
    PR/head/master merge result the completed success already proved,
    so Ready may proceed on the completed run. If that in-progress
    run later fails, the final gate must treat the Ready PR as not
    CI-proven and recheck before merge.
    """
    if runs is None:
        runs = dispatched_ci_runs(api, pr_number, head_sha, current_base)
    for run in runs:
        if run.get("status") != "completed":
            continue
        if run.get("conclusion") != "success":
            return False
        return ci_context_matches(
            api, run, pr_number, head_sha, current_base)
    return False


def ensure_ci_dispatch(api, packet, pr_number, head_sha, current_base=""):
    # Dispatch the workflow definition from master, never from the PR
    # branch: a branch-side ci.yaml must not define its own validation.
    # The run-name binds the run to this PR/head because dispatch inputs
    # are not exposed on the run object.
    runs = dispatched_ci_runs(api, pr_number, head_sha, current_base)
    if any(item.get("status") in {"queued", "in_progress", "waiting",
                                   "requested", "pending"}
           for item in runs):
        return "already dispatched"
    if dispatched_ci_succeeded(
            api, pr_number, head_sha, current_base, runs):
        return "already dispatched"
    # A successful run against an older master merge result does not
    # satisfy the current PR context. Dispatch again for the same head;
    # ci.yaml derives the current base from the master ref and
    # constructs the merge result locally at run time.
    dispatch = subprocess.run(
        ["gh", "workflow", "run", "ci.yaml", "--ref", "master",
         "-f", f"pr_number={pr_number}", "-f", f"expected_head={head_sha}"],
        check=False, capture_output=True, text=True,
    )
    if dispatch.returncode != 0:
        fail(redact(f"CI dispatch failed: {dispatch.stderr.strip()}"))
    return "dispatched"

def push_head(workspace, api, packet, expected_remote):
    # Credential travels in an environment config header, never in the
    # remote URL or command arguments. Lease pins the expected remote head
    # (empty means the branch must still not exist).
    token = os.environ["GH_TOKEN"]
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = dict(os.environ)
    env.update({
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {encoded}",
    })
    lease = f"--force-with-lease=refs/heads/{packet['branch']}:{expected_remote or ''}"
    run(["git", "push", lease, f"https://github.com/{api.repo}.git",
         f"HEAD:refs/heads/{packet['branch']}"], cwd=workspace, env=env)


def command_postflight(args) -> None:
    packet, trigger_number, trigger_is_pr = packet_from_env()
    if packet["mode"] == "ready":
        fail("postflight does not handle ready mode")
    if packet["mode"] == "publish":
        command_publish(args, packet, trigger_number, trigger_is_pr)
        return
    api = GhApi(os.environ["GITHUB_REPOSITORY"])
    state = validate_remote(packet, api, trigger_number, trigger_is_pr)
    workspace = Path(args.workspace).resolve()
    package_dir = Path(args.package_dir).resolve()
    report = None
    packaged_paths = None
    patch_text = ""
    package_available = False
    try:
        download_package(api, os.environ["GITHUB_RUN_ID"], args.artifact_name, package_dir)
        package_available = True
    except PackageUnavailableError:
        if not state.get("resume_head"):
            raise
        # Only a nonexistent/expired artifact may resume: it must not
        # strand an already pushed delegation commit. Resume from PR
        # body + real diff + CI state below; no patch is applied in
        # this path. The report hash in the body, when present, was
        # checked in validate_remote. A present package that fails
        # digest/manifest/report/secret validation raises plain
        # GateError and HOLDs below, resume head or not.
        pr = state.get("pull_request")
        report = report_from_pr_body(pr.get("body") if pr else None)
        packaged_paths = state.get("resume_paths", [])
    if package_available:
        # Outside the resume catch on purpose: report injection,
        # malformed paths, or unreadable patch in a present package
        # must HOLD even when an already-pushed resume head exists.
        try:
            report = sanitize_report(
                (package_dir / "report.md").read_text(encoding="utf-8"), packet)
            packaged_paths = json.loads(
                (package_dir / "paths.json").read_text(encoding="utf-8"))
            patch_text = (package_dir / "changes.patch").read_text(
                encoding="utf-8", errors="replace")
        except GateError:
            raise
        except (OSError, ValueError):
            fail("delegation package contents are unreadable")

    if package_available:
        validate_patch_size(patch_text)
        if "GIT binary patch" in patch_text or "Binary files " in patch_text:
            fail("binary changes are not allowed in delegation")
        secret_scan((
            ("patch", patch_text), ("report", report),
            ("paths", json.dumps(packaged_paths)),
        ))
    issue_number = trigger_number if packet["mode"] == "implement" else None
    if state.get("resume_head"):
        head_sha = state["resume_head"]
        paths = packaged_paths
        validate_changed_paths(paths, packet)
        if sorted(paths) != sorted(state.get("resume_paths", [])):
            fail("packaged path list does not match the resumed head diff")
        tree_sha = state.get("resume_tree_sha", "")
        if package_available:
            # Recompute the tree from the packaged patch on the exact
            # checkout and compare it with the already-pushed commit.
            run(["git", "apply", "--binary", "--index",
                 str(package_dir / "changes.patch")], cwd=workspace)
            applied_paths = changed_paths(workspace)
            if sorted(applied_paths) != sorted(paths):
                fail("packaged patch paths do not match the resumed head diff")
            applied_tree = run(["git", "write-tree"], cwd=workspace).strip()
            if applied_tree != tree_sha:
                fail("packaged patch tree does not match the resumed head tree")
        pr = state.get("pull_request")
        pr_body = generated_pr_body(packet, head_sha, paths, report, issue_number, tree_sha)
        # Already-pushed resume cannot un-push, but never propagate a
        # secret into the PR body/comment or dispatch CI past this gate.
        secret_scan((("patch", patch_text), ("report", report), ("pr-body", pr_body)))
    else:
        run(["git", "apply", "--binary", "--index", str(package_dir / "changes.patch")], cwd=workspace)
        paths = changed_paths(workspace)
        validate_changed_paths(
            paths, packet, existing_paths=git_existing_paths(workspace))
        if packaged_paths != paths:
            fail("packaged path list does not match the applied patch")
        tree_sha = run(["git", "write-tree"], cwd=workspace).strip()
        run(["git", "config", "user.name", DELEGATION_AUTHOR_NAME], cwd=workspace)
        run(["git", "config", "user.email", DELEGATION_AUTHOR_EMAIL], cwd=workspace)
        run(["git", "commit", "-m", packet["commit_message"]], cwd=workspace)
        head_sha = run(["git", "rev-parse", "HEAD"], cwd=workspace).strip()
        pr_body = generated_pr_body(packet, head_sha, paths, report, issue_number, tree_sha)
        # Deterministic scan of everything that could be published.
        # Failure is HOLD; the local commit stays on the disposable
        # runner either way, because this run never pushes.
        secret_scan((("patch", patch_text), ("report", report), ("pr-body", pr_body)))
        validate_remote(packet, api, trigger_number, trigger_is_pr)
        # Staged, not pushed: there is no pre-push exception. The
        # orchestrator downloads this run's package artifact, has the
        # full patch independently reviewed, posts pre-push-review
        # evidence bound to the patch hash and tree below, and issues
        # a mode: publish packet. Only publish recreates this commit,
        # re-verifies the evidence, runs the full gitleaks scan, and
        # pushes. The staged local head SHA is informational only:
        # publish recomputes its own commit, so evidence binds the
        # patch and tree, never this SHA.
        patch_sha256 = hashlib.sha256(patch_text.encode()).hexdigest()
        post_comment(api, trigger_number, (
            f"Claude delegation `{packet['delegation_id']}` "
            f"request `{packet['request_id']}`: STAGED (not pushed)\n\n"
            f"- patch-sha256: {patch_sha256}\n"
            f"- tree: {tree_sha}\n"
            f"- source-run-id: {os.environ.get('GITHUB_RUN_ID', '')}\n"
            f"- changed-paths: {json.dumps(paths, ensure_ascii=True)}\n"
            "- Next: independent pre-push review of the full patch from "
            "the staged artifact, a pre-push-review evidence comment "
            "bound to patch-sha256 and tree, then a mode: publish "
            "packet with source_run_id set to this run. Nothing has "
            "been pushed and no PR has been created or updated."
        ))
        write_outputs({
            "staged": "true", "patch_sha256": patch_sha256,
            "tree_sha": tree_sha,
        })
        return

    finish_postflight(
        api, packet, trigger_number, head_sha, pr_body, report,
        issue_number, pr)


PRE_PUSH_EVIDENCE_START = "<!-- pre-push-review:v1 -->"
PRE_PUSH_EVIDENCE_END = "<!-- /pre-push-review -->"
PRE_PUSH_EVIDENCE_FIELDS = {
    "reviewer-model", "reviewer-family", "review-verdict",
    "review-request-id", "review-patch-sha256", "review-tree",
    "blockers",
}
# Pinned to the gitleaks version aqua.yaml installs for CI
# (gitleaks/gitleaks@v8.30.1); the tarball checksum is the upstream
# release checksum for linux_x64. Bump both together.
GITLEAKS_VERSION = "8.30.1"
GITLEAKS_LINUX_X64_SHA256 = (
    "551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"
)
# Gate-written gitleaks config for the pre-publication scans. It
# only extends the built-in default rules, so a .gitleaks.toml
# planted in (or discovered from) the scanned tree is never picked
# up. Three further layers keep scanned content from opting itself
# out of the scan that gates its own publication (all verified
# against the pinned gitleaks 8.30.1 binary): inline
# gitleaks:allow markers are ignored via --ignore-gitleaks-allow;
# the .gitleaksignore loaded from the process working directory is
# neutralized by pointing --gitleaks-ignore-path at a gate-owned
# empty directory; and a .gitleaksignore at the scan target's own
# root — which gitleaks loads regardless of the ignore path — is
# rejected (package scan) or held aside for the duration of the
# scan (publish range scan). A plain --gitleaks-ignore-path alone
# does NOT stop the target-root load; that is why the target-root
# handling exists.
TRUSTED_GITLEAKS_CONFIG = (
    'title = "claude-delegation trusted gitleaks config"\n'
    "\n"
    "[extend]\n"
    "useDefault = true\n"
)


def parse_pre_push_block(body: str) -> dict[str, str]:
    if body.count(PRE_PUSH_EVIDENCE_START) != 1 or body.count(PRE_PUSH_EVIDENCE_END) != 1:
        fail("pre-push review evidence requires exactly one evidence block")
    block = body.split(PRE_PUSH_EVIDENCE_START, 1)[1].split(PRE_PUSH_EVIDENCE_END, 1)[0]
    if re.search(r"(?im)^>.*(reviewer-model|review-verdict|review-patch-sha256):", body):
        fail("quoted pre-push review evidence markers are not accepted")
    if re.search(r"(?im)^\s*(?:review-)?verdict:\s*HOLD\b", body):
        fail("pre-push review verdict is HOLD")
    fields = {}
    for line in block.strip().splitlines():
        match = re.match(r"^([a-z][a-z0-9-]*):\s*(\S+)\s*$", line.strip())
        if not match:
            fail("malformed pre-push review evidence block")
        if match.group(1) in fields:
            fail("duplicate pre-push review evidence field")
        fields[match.group(1)] = match.group(2)
    unknown = fields.keys() - PRE_PUSH_EVIDENCE_FIELDS
    if unknown:
        fail(f"unknown pre-push review evidence fields: {', '.join(sorted(unknown))}")
    if fields.get("blockers") != "none":
        fail("pre-push review evidence requires blockers: none")
    return fields


def parse_pre_push_attestation(packet):
    prefix = "owner-or-orchestrator-attribution-declaration:not-mechanical-proof;"
    raw = packet.get("pre_push_review_attestation", "")
    if not raw.startswith(prefix):
        fail("pre-push review attestation declaration is missing")
    bound = {}
    for entry in raw[len(prefix):].split(";"):
        match = re.fullmatch(
            r"comment:([0-9]+):([a-z]+):([0-9a-f]{64}):([0-9a-f]{40}):"
            r"([A-Za-z0-9][A-Za-z0-9._-]{2,127})",
            entry.strip(),
        )
        if not match or match.group(1) in bound:
            fail("pre-push review attestation entry is malformed or duplicated")
        bound[match.group(1)] = match.groups()[1:]
    return bound


def parse_pre_push_review_evidence(packet, api, trigger_number,
                                   patch_sha256, tree_sha):
    """Verify the staged patch's independent pre-push review.

    The implementer is Claude/Anthropic, so an Anthropic-family
    review never counts. Attribution uses the same boundary as the
    Ready gate: an owner/orchestrator declaration bound to comment,
    family, patch hash, tree, and request ID, not mechanical proof.
    """
    entries = [item.strip() for item in
               packet["pre_push_review_evidence"].split(",") if item.strip()]
    if not entries or len(set(entries)) != len(entries):
        fail("publish requires at least one distinct pre-push review evidence comment")
    attestation = parse_pre_push_attestation(packet)
    entry_ids = []
    for entry in entries:
        match = re.fullmatch(r"comment:([0-9]+)", entry)
        if not match:
            fail("pre_push_review_evidence entries must be comment:<id>")
        entry_ids.append(match.group(1))
    if set(entry_ids) != set(attestation):
        fail("pre-push review attestation does not bind exactly the evidence comments")
    families = set()
    for comment_id in entry_ids:
        comment = api.get(f"repos/{api.repo}/issues/comments/{comment_id}")
        if comment.get("user", {}).get("login") != "the9ball":
            fail("pre-push review evidence must be an owner comment")
        if not comment.get("issue_url", "").endswith(f"/issues/{trigger_number}"):
            fail("pre-push review evidence comment does not belong to the target")
        if comment.get("created_at") != comment.get("updated_at"):
            fail("edited pre-push review evidence comments are not accepted")
        fields = parse_pre_push_block(comment.get("body", ""))
        model = fields.get("reviewer-model", "").lower()
        family = MODEL_FAMILIES.get(model)
        if family is None or fields.get("reviewer-family") != family:
            fail("pre-push reviewer model/family is not in the normalized allowlist")
        if family == "anthropic":
            fail("Anthropic review does not count for the implementer's own patch")
        if fields.get("review-verdict") != "approval-equivalent":
            fail("pre-push review evidence is not approval-equivalent")
        if fields.get("review-patch-sha256") != patch_sha256:
            fail("pre-push review evidence does not name the staged patch hash")
        if fields.get("review-tree") != tree_sha:
            fail("pre-push review evidence does not name the staged tree")
        request_id = fields.get("review-request-id", "")
        if not ID_RE.fullmatch(request_id):
            fail("pre-push review evidence requires review-request-id")
        if attestation[comment_id] != (family, patch_sha256, tree_sha, request_id):
            fail("pre-push review attestation does not match comment/family/patch/tree/request")
        families.add(family)
    return families


def _pinned_gitleaks_binary(tmp: str) -> Path:
    """Download the pinned gitleaks release into ``tmp`` and verify it.

    The binary is the pinned upstream release, checksum-verified
    before execution. Any download, checksum, platform, or archive
    failure is a HOLD: no scan ever falls back to the narrow
    deterministic scan alone.
    """
    if sys.platform != "linux" or os.uname().machine not in {"x86_64", "amd64"}:
        fail("full gitleaks scan requires a linux x86_64 runner")
    import tarfile
    import urllib.request
    asset = f"gitleaks_{GITLEAKS_VERSION}_linux_x64.tar.gz"
    url = (f"https://github.com/gitleaks/gitleaks/releases/download/"
           f"v{GITLEAKS_VERSION}/{asset}")
    tarball = Path(tmp) / asset
    try:
        with urllib.request.urlopen(url, timeout=120) as response:
            tarball.write_bytes(response.read())
    except Exception:
        fail("gitleaks download failed")
    if hashlib.sha256(tarball.read_bytes()).hexdigest() != GITLEAKS_LINUX_X64_SHA256:
        fail("gitleaks checksum mismatch")
    try:
        with tarfile.open(tarball, "r:gz") as archive:
            member = archive.getmember("gitleaks")
            extracted = archive.extractfile(member)
            if extracted is None:
                fail("gitleaks binary missing from release tarball")
            binary = Path(tmp) / "gitleaks"
            binary.write_bytes(extracted.read())
    except GateError:
        raise
    except Exception:
        fail("gitleaks release tarball is unreadable")
    binary.chmod(0o755)
    return binary


def _trusted_gitleaks_flags(tmp: str) -> list[str]:
    """Write the gate-owned gitleaks config into ``tmp``; return scan flags.

    Both pre-publication scans pass these flags so the config in
    force is the gate's own (default rules only), inline
    ``gitleaks:allow`` markers in the scanned content are ignored,
    and the ``.gitleaksignore`` gitleaks would otherwise load from
    the process working directory is replaced by a gate-owned empty
    directory. (A ``.gitleaksignore`` at the scan target's own root
    is loaded regardless of this flag; the two scan functions below
    handle that case separately.)
    """
    config = Path(tmp) / "trusted-gitleaks.toml"
    config.write_text(TRUSTED_GITLEAKS_CONFIG, encoding="utf-8")
    ignore_dir = Path(tmp) / "gitleaks-ignore"
    ignore_dir.mkdir(exist_ok=True)
    return ["--config", str(config), "--ignore-gitleaks-allow",
            "--gitleaks-ignore-path", str(ignore_dir)]


def run_full_gitleaks(workspace: Path, range_base: str) -> None:
    """Full gitleaks scan of the exact range, before any push."""
    import shutil
    import tempfile
    with tempfile.TemporaryDirectory(prefix="claude-delegation-gitleaks-") as tmp:
        binary = _pinned_gitleaks_binary(tmp)
        flags = _trusted_gitleaks_flags(tmp)
        # gitleaks reads .gitleaksignore from the scanned
        # repository's worktree root regardless of
        # --gitleaks-ignore-path (verified on the pinned binary,
        # including when the file is committed in the range). The
        # publish workspace is a disposable checkout, so hold the
        # file aside for the scan and restore it afterwards; the
        # scan verdict must not depend on it either way.
        ignore_file = workspace / ".gitleaksignore"
        held_aside = None
        if ignore_file.is_symlink() or ignore_file.exists():
            held_aside = Path(tmp) / "held-gitleaksignore"
            shutil.move(str(ignore_file), str(held_aside))
        try:
            result = subprocess.run(
                [str(binary), "git", "--redact", *flags,
                 f"--log-opts=--diff-merges=first-parent {range_base}..HEAD"],
                cwd=workspace, check=False, capture_output=True, text=True,
            )
        finally:
            if held_aside is not None:
                shutil.move(str(held_aside), str(ignore_file))
        if result.returncode != 0:
            fail("pre-push full gitleaks scan failed for the publish range")


def run_package_gitleaks(package_dir: Path) -> None:
    """Full gitleaks scan of the package directory, before upload.

    The artifact is downloadable from a public repository, so the
    narrow deterministic scan at package time is not enough: token
    formats it does not know (e.g. GitLab or SendGrid tokens, which
    the pinned gitleaks does catch) must stop the package here,
    before anything is uploaded. The publish range scan cannot cover
    this: it scans commits, and report.md never becomes part of one.
    """
    import tempfile
    # Resolve before scanning: the scan below runs with the gate
    # temp dir as its working directory, and with the trusted
    # config in force gitleaks exits 0 ("no leaks found") for a
    # target path that does not resolve — a relative package path
    # would silently scan nothing (verified on the pinned binary).
    package_dir = package_dir.resolve()
    if not package_dir.is_dir():
        fail("delegation package directory does not exist")
    # gitleaks loads a .gitleaksignore at the scanned directory's
    # root regardless of --gitleaks-ignore-path (verified on the
    # pinned binary). The gate only ever writes the package files
    # themselves, so one appearing here means the directory is not
    # a gate-assembled package; fail closed instead of scanning
    # under its suppressions.
    if (package_dir / ".gitleaksignore").is_symlink() \
            or (package_dir / ".gitleaksignore").exists():
        fail("delegation package contains a .gitleaksignore")
    with tempfile.TemporaryDirectory(prefix="claude-delegation-gitleaks-") as tmp:
        binary = _pinned_gitleaks_binary(tmp)
        result = subprocess.run(
            [str(binary), "dir", "--redact", *_trusted_gitleaks_flags(tmp),
             str(package_dir)],
            cwd=tmp, check=False, capture_output=True, text=True,
        )
        if result.returncode != 0:
            fail("full gitleaks scan failed for the delegation package")


def command_scan_package(args) -> None:
    package_dir = Path(args.package_dir).resolve()
    if not package_dir.is_dir():
        fail("delegation package directory does not exist")
    run_package_gitleaks(package_dir)
    print(json.dumps({"scanned": str(package_dir)}))


def command_publish(args, packet, trigger_number, trigger_is_pr) -> None:
    """Recreate a staged commit and push it, gated on pre-push review.

    The package comes from the staged run named by source_run_id,
    never from this run. Patch hash and tree are recomputed from the
    downloaded package and must match the reviewed evidence exactly;
    the full gitleaks scan runs on the recreated range before push.
    """
    api = GhApi(os.environ["GITHUB_REPOSITORY"])
    state = validate_remote(packet, api, trigger_number, trigger_is_pr)
    workspace = Path(args.workspace).resolve()
    package_dir = Path(args.package_dir).resolve()
    source_run_id = packet["source_run_id"]
    download_package(
        api, source_run_id, f"claude-delegation-{source_run_id}", package_dir)
    try:
        report = sanitize_report(
            (package_dir / "report.md").read_text(encoding="utf-8"), packet)
        packaged_paths = json.loads(
            (package_dir / "paths.json").read_text(encoding="utf-8"))
        patch_text = (package_dir / "changes.patch").read_text(
            encoding="utf-8", errors="replace")
    except GateError:
        raise
    except (OSError, ValueError):
        fail("delegation package contents are unreadable")
    validate_patch_size(patch_text)
    if "GIT binary patch" in patch_text or "Binary files " in patch_text:
        fail("binary changes are not allowed in delegation")
    secret_scan((
        ("patch", patch_text), ("report", report),
        ("paths", json.dumps(packaged_paths)),
    ))
    run(["git", "apply", "--binary", "--index",
         str(package_dir / "changes.patch")], cwd=workspace)
    paths = changed_paths(workspace)
    validate_changed_paths(
        paths, packet, existing_paths=git_existing_paths(workspace))
    if packaged_paths != paths:
        fail("packaged path list does not match the applied patch")
    tree_sha = run(["git", "write-tree"], cwd=workspace).strip()
    run(["git", "config", "user.name", DELEGATION_AUTHOR_NAME], cwd=workspace)
    run(["git", "config", "user.email", DELEGATION_AUTHOR_EMAIL], cwd=workspace)
    run(["git", "commit", "-m", packet["commit_message"]], cwd=workspace)
    head_sha = run(["git", "rev-parse", "HEAD"], cwd=workspace).strip()
    issue_number = trigger_number if packet["target_type"] == "issue" else None
    pr_body = generated_pr_body(packet, head_sha, paths, report, issue_number, tree_sha)
    secret_scan((("patch", patch_text), ("report", report), ("pr-body", pr_body)))
    patch_sha256 = hashlib.sha256(patch_text.encode()).hexdigest()
    parse_pre_push_review_evidence(
        packet, api, trigger_number, patch_sha256, tree_sha)
    range_base = (packet["base_sha"] if packet["target_type"] == "issue"
                  else packet["expected_head"])
    run_full_gitleaks(workspace, range_base)
    validate_remote(packet, api, trigger_number, trigger_is_pr)
    expected_remote = None if packet["target_type"] == "issue" else packet["expected_head"]
    push_head(workspace, api, packet, expected_remote)
    pr = state.get("pull_request")
    finish_postflight(
        api, packet, trigger_number, head_sha, pr_body, report,
        issue_number, pr)


def finish_postflight(api, packet, trigger_number, head_sha, pr_body,
                      report, issue_number, pr) -> None:
    if issue_number is not None:
        if pr is None:
            pr = pr_for_branch(api, packet["branch"])
        if pr is None:
            # Race guard: a PR closed after validate_remote must not
            # be resurrected as a fresh PR here.
            reject_closed_pr_for_branch(api, packet["branch"])
            pr = api.request("POST", f"repos/{api.repo}/pulls", {
                "title": packet["pr_title"], "head": packet["branch"],
                "base": "master", "body": pr_body, "draft": True,
            })
        else:
            # Resume after PR creation: refresh body/report/tree metadata
            # to the resumed head instead of leaving stale fields.
            validate_existing_pr(
                packet, api, pr, head_sha,
                metadata_head_shas={head_sha},
            )
            pr = api.request("PATCH", f"repos/{api.repo}/pulls/{pr['number']}",
                             {"body": pr_body})
            if not pr.get("draft") or pr["head"]["sha"] != head_sha:
                fail("updated pull request is not the expected Draft head")
    else:
        pr = api.request("PATCH", f"repos/{api.repo}/pulls/{trigger_number}",
                         {"body": pr_body})
        if pr["head"]["sha"] != head_sha:
            fail("updated pull request head does not match")
        if not pr.get("draft"):
            # A Ready transition raced this fix. The new head is not
            # reviewed, so return to Draft before HOLD.
            set_ready(api, trigger_number, False)
            fail("updated pull request was Ready on an unreviewed head; returned to Draft")

    pr_number = pr["number"]
    fresh_pr = api.get(f"repos/{api.repo}/pulls/{pr_number}")
    # Reconfirm after create/update: an external push or Ready flip
    # racing postflight must not let DONE/CI dispatch proceed on a
    # stale or unreviewed head. Ready gate would catch it later, but
    # postflight must not report DONE for a head it did not produce.
    if fresh_pr.get("state") != "open" or not fresh_pr.get("draft"):
        fail("pull request is not an open Draft after postflight update")
    if fresh_pr.get("head", {}).get("sha") != head_sha:
        fail("pull request head changed during postflight")
    if fresh_pr.get("head", {}).get("ref") != packet["branch"]:
        fail("pull request head branch changed during postflight")
    # Bind the dispatch context to the current master ref, not the
    # PR object's base.sha, which can lag the ref after master moves.
    current_master = api.get(f"repos/{api.repo}/git/ref/heads/master")
    ci_state = ensure_ci_dispatch(
        api, packet, pr_number, head_sha,
        current_master.get("object", {}).get("sha", ""),
    )
    post_postflight_done(
        api, packet, trigger_number, pr_number, fresh_pr["html_url"],
        head_sha, ci_state, report)
    write_outputs({"pr_number": str(pr_number), "head_sha": head_sha})


def parse_evidence_block(body: str) -> dict[str, str]:
    if body.count(EVIDENCE_START) != 1 or body.count(EVIDENCE_END) != 1:
        fail("review evidence requires exactly one evidence block")
    block = body.split(EVIDENCE_START, 1)[1].split(EVIDENCE_END, 1)[0]
    if re.search(r"(?im)^>.*(reviewer-model|review-verdict|review-head):", body):
        fail("quoted review evidence markers are not accepted")
    # HOLD is a blocker only in a verdict/blockers field. Ordinary prose
    # such as "the previous HOLD is resolved" must not reject evidence.
    if re.search(r"(?im)^\s*(?:review-)?verdict:\s*HOLD\b", body):
        fail("review verdict is HOLD")
    blocker = re.search(r"(?im)^\s*(?:unresolved-)?blockers:\s*(\S.*)$", body)
    if blocker and blocker.group(1).strip().lower() not in {
        "none", "empty", "なし", "no blockers", "no unresolved blockers"
    }:
        fail("review evidence lists unresolved blockers")
    fields = {}
    for line in block.strip().splitlines():
        match = re.match(r"^([a-z][a-z0-9-]*):\s*(\S+)\s*$", line.strip())
        if not match:
            fail("malformed review evidence block")
        if match.group(1) in fields:
            fail("duplicate review evidence field")
        fields[match.group(1)] = match.group(2)
    unknown = fields.keys() - EVIDENCE_FIELDS
    if unknown:
        fail(f"unknown review evidence fields: {', '.join(sorted(unknown))}")
    # The runbook form requires an explicit in-block declaration;
    # prose outside the block (or its absence) is not evidence.
    if fields.get("blockers") != "none":
        fail("review evidence requires blockers: none")
    return fields


def verification_digest(fields):
    canonical = "|".join(f"{key}={fields.get(key, '')}" for key in VERIFICATION_FIELDS)
    return hashlib.sha256(canonical.encode()).hexdigest()


def validate_verification_fields(fields):
    for stage in ("stage1", "stage2", "mutation"):
        result = fields.get(f"{stage}-result", "")
        reason = fields.get(f"{stage}-reason", "")
        if result == "pass":
            if reason != "none":
                fail(f"{stage} pass evidence requires {stage}-reason: none")
        elif result == "not-applicable":
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,80}", reason) or reason == "none":
                fail(f"{stage} not-applicable evidence requires a reason token")
        else:
            fail(f"review evidence requires {stage}-result pass or not-applicable")


def parse_attestation(packet):
    prefix = "owner-or-orchestrator-attribution-declaration:not-mechanical-proof;"
    raw = packet.get("review_attestation", "")
    if not raw.startswith(prefix):
        fail("review attestation declaration is missing")
    bound = {}
    for entry in raw[len(prefix):].split(";"):
        match = re.fullmatch(
            r"comment:([0-9]+):([a-z]+):([0-9a-f]{40}):"
            r"([A-Za-z0-9][A-Za-z0-9._-]{2,127}):([0-9a-f]{64})",
            entry.strip(),
        )
        if not match or match.group(1) in bound:
            fail("review attestation entry is malformed or duplicated")
        bound[match.group(1)] = match.groups()[1:]
    return bound


def parse_review_evidence(packet, api, pr_number, head_sha):
    """Verify consistency; do not overclaim attribution.

    The implementer is Claude/Anthropic, so Anthropic-family review is
    never counted for a Claude delegation PR, even from the read-only
    review job. Ready requires a Meta-family seat plus at least one
    other distinct non-Anthropic family; Gemini/Google alone never
    fills the required Meta seat. External reviewers have no mechanically verifiable
    identity here: the packet attestation is an owner or orchestrator
    attribution declaration bound to comment, family, exact head, and
    request ID, not mechanical proof.
    """
    entries = [item.strip() for item in packet["review_evidence"].split(",") if item.strip()]
    if len(entries) < 2 or len(set(entries)) != len(entries):
        fail("ready gate requires at least two distinct review evidence comments")
    attestation = parse_attestation(packet)
    entry_ids = []
    for entry in entries:
        match = re.fullmatch(r"comment:([0-9]+)", entry)
        if not match:
            fail("review_evidence entries must be comment:<id>")
        entry_ids.append(match.group(1))
    if set(entry_ids) != set(attestation):
        fail("review attestation does not bind exactly the evidence comments")
    families = set()
    for comment_id in entry_ids:
        comment = api.get(f"repos/{api.repo}/issues/comments/{comment_id}")
        author = comment.get("user", {}).get("login")
        if author != "the9ball":
            fail("review evidence must be an owner comment")
        if not comment.get("issue_url", "").endswith(f"/issues/{pr_number}"):
            fail("review evidence comment does not belong to the target PR")
        # Edit detection boundary: timestamps are second-resolution,
        # so an edit within the creation second is not detected here.
        # The attestation still binds family, exact head, request ID,
        # and the verification digest, and the fields below are
        # revalidated; unbound prose is not evidence. This is not
        # complete tamper-proofing of the comment body.
        if comment.get("created_at") != comment.get("updated_at"):
            fail("edited review evidence comments are not accepted")
        body = comment.get("body", "")
        fields = parse_evidence_block(body)
        model = fields.get("reviewer-model", "").lower()
        family = MODEL_FAMILIES.get(model)
        if family is None or fields.get("reviewer-family") != family:
            fail("reviewer model/family is not in the normalized allowlist")
        if family == "anthropic":
            fail("Anthropic review does not count for a Claude delegation PR")
        if fields.get("review-head") != head_sha:
            fail("review evidence does not name the exact head")
        if fields.get("review-pr") != str(pr_number):
            fail("review evidence does not name the target PR")
        if fields.get("review-verdict") != "approval-equivalent":
            fail("review evidence is not approval-equivalent")
        request_id = fields.get("review-request-id", "")
        if not ID_RE.fullmatch(request_id):
            fail("review evidence requires review-request-id")
        validate_verification_fields(fields)
        if attestation[comment_id] != (
            family, head_sha, request_id, verification_digest(fields)
        ):
            fail("review attestation does not match comment/family/head/request/verification")
        if any(key in fields for key in (
            "workflow-run-id", "workflow-job", "source-comment-id"
        )):
            fail("external review evidence must not claim a workflow source")
        families.add(family)
    if "meta" not in families or len(families - {"meta"}) < 1:
        fail("review evidence requires Meta plus another distinct non-Anthropic model family")
    return families

def validate_delegation_commit_range(packet, api, master_sha, head_sha):
    """Every commit in packet-base..head must be a delegation commit.

    The range is anchored at the packet base_sha, not at current
    master, so master advancing after the branch was created does
    not invalidate it. Merging master into the delegation branch
    would add a merge commit and non-delegation commits and is
    rejected by the parent-chain/identity checks below; recovery
    from a moved master is redispatch-ci (a fresh merge result
    against current master), never a merge into the branch.

    The author/committer identity check is a consistency filter, not
    proof of origin: those strings are forgeable by anyone. Origin
    binding comes from postflight's lease push and the exact head
    recorded in the PR-body metadata and review evidence.
    """
    compare = api.get(f"repos/{api.repo}/compare/{master_sha}...{head_sha}")
    if compare.get("merge_base_commit", {}).get("sha") != packet["base_sha"]:
        fail("PR merge base does not match the packet base_sha")
    ranged = api.get(
        f"repos/{api.repo}/compare/{packet['base_sha']}...{head_sha}")
    commits = ranged.get("commits")
    total = ranged.get("total_commits")
    if (ranged.get("status") != "ahead" or not isinstance(total, int)
            or total < 1 or not isinstance(commits, list)
            or len(commits) != total or total > 250):
        fail("delegation commit range is unavailable or truncated")
    expected_parent = packet["base_sha"]
    for commit in commits:
        parents = [item.get("sha") for item in commit.get("parents", [])]
        if parents != [expected_parent]:
            fail("delegation commit range has a merge or broken parent chain")
        detail = commit.get("commit", {})
        for role in ("author", "committer"):
            identity = detail.get(role, {})
            if (identity.get("name") != DELEGATION_AUTHOR_NAME
                    or identity.get("email") != DELEGATION_AUTHOR_EMAIL):
                fail(f"external {role} commit in delegation range")
        expected_parent = commit.get("sha")
    if expected_parent != head_sha:
        fail("delegation commit range does not end at the exact head")


def validate_ready(packet, api, trigger_number, trigger_is_pr):
    state = validate_remote(packet, api, trigger_number, trigger_is_pr)
    pr = state["pull_request"]
    head_sha = packet["expected_head"]
    master_sha = state["master_sha"]
    # Do not compare pr.base.sha with current master: the PR object's
    # base SHA can lag the master ref, and requiring equality made a
    # moved master unrecoverable (merging master into the branch —
    # the old advice — breaks the delegation commit range). Instead
    # master_sha always comes from the master ref (validate_remote),
    # and the merge result against it is verified below through the
    # dispatched-CI proof, whose merge is constructed locally from
    # [current master, exact head] at run time.
    if pr.get("mergeable") is not True:
        fail("pull request is not mergeable")
    # mergeable_state discrimination, measured on PR #497: a Draft PR
    # whose normal CI run had already succeeded still reported
    # "blocked", because "blocked" only aggregates branch-protection
    # requirements (required head checks, required reviews) that this
    # gate verifies itself through other evidence: both CI proofs,
    # review evidence, and changed paths are all rechecked
    # below. "behind" likewise only states the branch position; the
    # merge result against current master is verified directly, and
    # redispatch-ci refreshes it without touching the branch.
    # Treating "blocked"/"behind"/"draft" as HOLD would make Ready
    # fail on signals the gate cannot act on. The states that name a
    # concrete defect in the PR itself (dirty, unknown) stay HOLD.
    # The final gate must still recheck mergeability before merging:
    # Ready here does not prove GitHub will accept a merge.
    if pr.get("mergeable_state") in {"dirty", "unknown"}:
        fail(f"pull request mergeable_state is {pr.get('mergeable_state')}")
    # GitHub's own merge commit (merge_commit_sha) is deliberately not
    # consulted: GitHub does not recompute refs/pull/<N>/merge when
    # master moves, so its parents can stay pinned to an old master
    # indefinitely, which made Ready (and redispatch recovery, which
    # relied on the same hosted commit in CI) unrecoverable after any
    # master movement. The merge result is instead proven by the
    # dispatched CI below, which constructs the merge of the current
    # master ref and the exact head locally at run time.
    body = pr.get("body") or ""
    if not metadata_matches(body, packet, head_sha):
        fail("PR body delegation metadata does not match packet/head")
    for marker in ("tests:", "unverified:", "review-state:"):
        if marker not in body:
            fail(f"PR body is missing ready marker {marker}")
    pr_changed_paths(packet, api, trigger_number)
    validate_delegation_commit_range(packet, api, master_sha, head_sha)
    parse_review_evidence(packet, api, trigger_number, head_sha)

    # Both CI proofs are required; each covers what the other cannot.
    #
    # (a) Head-attached pull_request CI: the repository ruleset
    # requires ci-required success on the PR head, and only a normal
    # pull_request run attaches its checks to the head. Dispatched CI
    # alone can therefore never satisfy the ruleset, so it cannot be
    # the sole proof. Per GitHub's documentation, a PR created by a
    # workflow using GITHUB_TOKEN does not start its pull_request
    # runs automatically: the run is created awaiting approval, and
    # an owner must approve it (a counted intervention, like a manual
    # dispatch). Once approved and successful, head_ci_succeeded
    # binds the run to this PR, branch, and exact head and requires
    # its ci-required job to have succeeded on the head SHA.
    #
    # (b) Master-dispatched CI: proof (a) says nothing about which
    # master the head was validated against, so on its own it would
    # let a success earned against an old master carry Ready after
    # master moved. The dispatched run's ci-required job (fetched by
    # run ID) and ci-context annotation bind the master ref at
    # dispatch time, the exact head, the PR, and the merge tree the
    # run constructed locally from exactly those two commits. A
    # success against an older master, or another PR's dispatch on
    # the same master SHA, cannot satisfy this. When master has moved
    # since the last dispatch, reissue a redispatch-ci packet (mode:
    # redispatch-ci, same expected_head, fresh request_id): it
    # redispatches from the current master without editing, and the
    # branch is never merged with master.
    if not head_ci_succeeded(api, trigger_number, head_sha, packet["branch"]):
        fail("no head-attached CI proof for the exact head: approve "
             "the pull_request CI run GitHub created for this "
             "GITHUB_TOKEN-created PR (owner approval is required "
             "before it starts) and let its ci-required job succeed "
             "on the head, then rerun ready")
    if not dispatched_ci_succeeded(
            api, trigger_number, head_sha, master_sha):
        fail("no dispatched CI proof bound to the current master "
             "merge result: reissue a redispatch-ci packet (mode: "
             "redispatch-ci, same expected_head, fresh request_id) "
             "to redispatch CI from current master without editing, "
             "then rerun ready — do not merge master into the "
             "delegation branch")
    return pr


def set_ready(api, pr_number, ready: bool):
    command = ["gh", "pr", "ready", str(pr_number), "--repo", api.repo]
    if not ready:
        command.append("--undo")
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        fail(redact(f"Ready transition failed: {result.stderr.strip()}"))


def command_ready_gate(_args) -> None:
    """Run the ready packet: validate the PR, mark it Ready, and record DONE.

    Reads the packet from the triggering comment, checks the exact head,
    CI proofs, changed paths, PR body and review evidence, marks a Draft
    PR ready, and re-validates it. When validation fails for a PR that was
    Ready when the gate started, or the check after the transition fails,
    it tries to return the PR to Draft and, if that fails, tries to post a
    WARNING comment. Posts the ready-gate DONE comment on the PR unless
    the gate already recorded one for the same expected head.

    Raises:
        GateError: When any validation fails or the PR state races.
    """
    packet, trigger_number, trigger_is_pr = packet_from_env()
    if packet["mode"] != "ready":
        fail("ready gate requires ready mode")
    api = GhApi(os.environ["GITHUB_REPOSITORY"])
    # Revalidating an already-Ready PR must not leave it Ready when the
    # gate now fails: return it to Draft before reporting HOLD.
    current_pr = api.get(f"repos/{api.repo}/pulls/{trigger_number}")
    was_ready = not current_pr.get("draft")
    try:
        pr = validate_ready(packet, api, trigger_number, trigger_is_pr)
    except GateError as error:
        if was_ready:
            try:
                set_ready(api, trigger_number, False)
            except GateError as undo_error:
                warning = (
                    f"Claude delegation `{packet['delegation_id']}` "
                    f"request `{packet['request_id']}` ready gate: WARNING\n\n"
                    f"- Ready revalidation failed: {error}\n"
                    f"- Returning to Draft also failed: {undo_error}\n"
                    "- Treat this PR as not Ready-reviewed and return it to Draft."
                )
                try:
                    post_comment(api, trigger_number, warning)
                except GateError:
                    pass
                fail(f"Ready revalidation failed and Draft restore failed: {error}")
            fail(f"Ready revalidation failed; returned to Draft: {error}")
        raise
    already_ready = not pr.get("draft")
    if not already_ready:
        # Revalidate immediately before transition. GitHub has no atomic
        # compare-and-ready operation, so a branch update can still race
        # this check; the post-transition check below converts back to
        # Draft on mismatch. Residual risk: a brief Ready state on a
        # different head is possible and must be treated as not reviewed.
        validate_ready(packet, api, trigger_number, trigger_is_pr)
        set_ready(api, trigger_number, True)
    # Full post-transition revalidation: master, CI, evidence, paths,
    # and body may have changed during the transition.
    # The final gate must recheck Ready state/head before merge.
    try:
        pr = validate_ready(packet, api, trigger_number, trigger_is_pr)
        branch_ref = api.optional_ref(packet["branch"])
        if (pr.get("draft") or pr["head"]["sha"] != packet["expected_head"]
                or branch_ref is None
                or branch_ref["object"]["sha"] != packet["expected_head"]):
            fail("Ready transition raced a head update")
    except GateError as error:
        try:
            set_ready(api, trigger_number, False)
        except GateError as undo_error:
            warning = (
                f"Claude delegation `{packet['delegation_id']}` "
                f"request `{packet['request_id']}` ready gate: WARNING\n\n"
                f"- Post-transition validation failed: {error}\n"
                f"- Returning to Draft also failed: {undo_error}\n"
                "- Treat this PR as not Ready-reviewed. Return it to Draft, "
                "fix the cause, and rerun a fresh ready packet; the final "
                "gate must recheck state/head before any merge."
            )
            try:
                post_comment(api, trigger_number, warning)
            except GateError:
                pass
            fail(f"post-transition validation failed and Draft restore failed: {error}")
        fail(f"post-transition validation failed; returned to Draft: {error}")
    marker = (
        f"Claude delegation `{packet['delegation_id']}` "
        f"request `{packet['request_id']}` ready gate: DONE"
    )
    comments = api.get_list(f"repos/{api.repo}/issues/{trigger_number}/comments")
    if not has_automation_comment(comments, marker, packet["expected_head"]):
        post_comment(api, trigger_number,
            f"{marker}\n\n- head: `{packet['expected_head']}`\n"
            "- Verified exact head, both CI proofs (head-attached ci-required "
            "success and the dispatched run bound to the current master "
            "merge tree), changed paths including rename sources, PR body, "
            "and review evidence consistency.\n"
            "- Attribution boundary: Anthropic review was not counted; "
            "Meta plus another non-Anthropic family were required, and "
            "external reviewer families count only under the bound "
            "owner/orchestrator attribution declaration, which is not "
            "mechanical proof.\n"
            "- Ready is not merge approval; the final gate remains with the user "
            "and must recheck Ready state and exact head before merge.")
    write_outputs({"pr_number": str(trigger_number), "head_sha": packet["expected_head"]})


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("preflight")
    wrapper = subparsers.add_parser("wrapper")
    wrapper.add_argument("wrapper_command", choices=["status", "diff-stat", "diff"])
    package = subparsers.add_parser("package")
    package.add_argument("--workspace", required=True)
    package.add_argument("--output-dir", required=True)
    scan_package = subparsers.add_parser("scan-package")
    scan_package.add_argument("--package-dir", required=True)
    postflight = subparsers.add_parser("postflight")
    postflight.add_argument("--workspace", required=True)
    postflight.add_argument("--package-dir", required=True)
    postflight.add_argument("--artifact-name", required=True)
    subparsers.add_parser("ready-gate")
    args = parser.parse_args()
    try:
        {
            "preflight": command_preflight,
            "wrapper": command_wrapper,
            "package": command_package,
            "scan-package": command_scan_package,
            "postflight": command_postflight,
            "ready-gate": command_ready_gate,
        }[args.command](args)
    except GateError as error:
        print(f"HOLD: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

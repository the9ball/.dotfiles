#!/usr/bin/env python3
"""GitHub Issue/PR dashboard sync.

Reads open issues/PRs of the target repositories through a GitHub
API helper (read-only commands only), joins a watch ledger (chat
assignment) and a delegation ledger (task_id / implementer), derives
card states, and atomically rewrites a snapshot JSON that a display
board renders. Card grouping (task_id / Closes / Refs) is resolved
inside each repository; a cross-repository "#n" reference never
pulls another repository's Issue into a card. No automatic retries.
If any repository fails to fetch (or a list comes back truncated),
the whole run fails and the previous snapshot is left intact rather
than writing a partial one.

Configuration is external: this repository ships only the generic
script. Runtime data (the snapshot itself, the ledgers, chat titles)
and machine-specific paths stay outside the repository and are
passed in through arguments or environment variables:

  --gh-api PATH        GitHub API helper script (env GH_DASHBOARD_GH_API)
  --watch-json PATH    watch ledger JSON (env GH_DASHBOARD_WATCH_JSON)
  --ledger-md PATH     delegation ledger Markdown (env GH_DASHBOARD_LEDGER_MD)
  --ledger-repo REPO   repository that unqualified delegation
                       ledger entries belong to
                       (env GH_DASHBOARD_LEDGER_REPO; required).
                       Ledger entries are keyed by (repo, number):
                       an entry may qualify its Issue/PR with an
                       "owner/repo" prefix to target another
                       repository, and unqualified entries belong
                       to this repository. A same-numbered Issue/PR
                       of a different repository never receives an
                       entry that was not written for it.
  --required-checks S  required CI check names per repository
                       (env GH_DASHBOARD_REQUIRED_CHECKS), in the
                       form "owner/repo=name1,name2;owner2/repo2=...".
                       For a listed repository, CI is undecidable
                       (None) unless every named check is present
                       among the head's check-runs.
  --titles-json PATH   chat_id -> chat title JSON
                       (env GH_DASHBOARD_TITLES_JSON;
                        default: chat_titles.json next to the snapshot)
  --snapshot PATH      snapshot JSON to write (env GH_DASHBOARD_SNAPSHOT;
                        default: ./snapshot.json)
  --repos a/b,c/d      target repositories (env GH_DASHBOARD_REPOS;
                        required). No repository name is baked in
                        as a default: the targets are runtime
                        configuration, like the paths above.

The API helper must accept the read-only commands `pr-list`,
`issue-list` and `checks` and answer with a JSON object whose
"status" is 200. The watch ledger is a JSON object with a "watches"
list of {"repo", "number", "chat_id", ...} entries. The delegation
ledger is Markdown in the format parse_ledger understands.

Ready-check parsing rule (measured 2026-12-26 on PR #492/#493/#497/#501/
#502/#504; section-based since 2026-12-27 for PR #520, whose body keeps
several review rounds for different heads side by side):
- Only the "current block" is read: the body up to the first line
  starting with "# HISTORICAL" (older bodies keep superseded records).
- Evaluation is per section: the current block is split at ATX
  heading lines, and the latest evidence-bearing section that
  targets the current head is evaluated. Evidence is a
  satisfaction statement, a seat verdict, a HOLD, or a
  recorded non-result status (a 保留-class or sent-back
  status on a ready check line or a target-head line, a
  negated or planned 成立). A section that targets the head
  but holds no evidence — one that only points back at the
  record ("ready check は上記", e.g. a trailing 状態
  section), or a bookkeeping section that merely mentions
  the head (検証 / 変更履歴) — never displaces the record
  section: the vetoes only ever see the selected section, so
  a state change recorded with no judgement vocabulary
  cannot be honoured either way, and the observed
  no-evidence sections are bookkeeping, not state changes.
  Only when no section carries evidence is the latest
  head-targeting section read, as before. Markdown
  decoration is stripped before sections are selected, so a
  decorated verdict ("**HOLD**") is seen for what it is at
  selection time too, not only after. A section targets a head when the
  SHA (a shortened prefix is enough) appears on the section's
  heading line or on a line that names it as a head ("対象 head:
  ...", "head `...`", "(head `...`)", "Head: ..."). A token made
  only of digits is never a SHA: comment numbers and run IDs in
  review records must not make a line look like another head's
  record. A token whose immediate preceding context names it as
  a tree object ("ツリー" / "tree", e.g. "競合解消ツリー
  `eeeeeee`") is a tree SHA, not a head SHA, and never binds or
  scopes a section either: the tree is the object the current
  head itself points at (PR #528). CLEARs and HOLDs recorded in sections for older heads
  belong to superseded review rounds and are ignored. When no
  section targets the current head, the check is undecidable and
  fails closed to review_wait.
- Inside the target section, only evidence that belongs to the
  current head counts. Scoping works on two levels: a record
  block headed by a line citing a different head SHA takes its
  indented child lines with it (per-head sub-bullets inside one
  ready check section), and inside a line, sentence fragments
  citing a different head SHA are dropped while the rest of the
  line stays (a line can record the current head's verdicts and
  quote an older head in a later sentence). One exception:
  on a line that itself claims a resolution, a fragment
  carrying a HOLD verdict is not dropped — the withdrawn
  exemption paired exactly those two signals, so a HOLD
  next to a resolution claim reaches the verdict check
  and vetoes, fail-closed. A SHA counts as
  another head's only when the fragment itself binds it to a
  head (the word "head" before it); a SHA cited in another role
  — a base object attached to a verdict ("HOLD（base
  `c310024a`）") — does not scope the fragment away.
- The check is satisfied when the scoped section records all of:
  "CLEAR" verdicts from at least two distinct review seats (the
  seats are the two required lineages, Claude and Dot; auxiliary
  reviews that the operation does not count as seats, such as a
  Gemini sub-review, never count; two CLEARs attributed to the
  same seat count once; Codex and Dot are one seat, being the
  same model lineage; a "両席" line counts as two unless the
  text between the phrase and the verdict limits it to one
  side — a tail naming only one seat counts as that seat, and
  a tail carrying a Latin token other than a seat keyword or
  the neutral word "head" (an auxiliary reviewer's name, say)
  is ambiguous and never counts as both; a seat named only
  inside a parenthesised segment that carries a pending
  marker (待ち/予定/見込み/保留/未) has not reported and is
  not attributed the verdict; a pending parenthetical parked
  inside a both-seats tail ("両席とも（Dot の結果待ち）:
  CLEAR") makes the claim ambiguous and counts as neither
  seat), no "未成立" / "不成立" /
  "成立していない", no negated CLEAR, and no unresolved HOLD
  verdict. A verdict may also be recorded as
  "approval-equivalent" / "承認相当" (PR #497's Muse seat);
  it counts as that seat's verdict under the same guards. A
  satisfaction mention that is itself negated or
  planned ("成立していない", "成立 予定", "成立予定") anywhere
  in the section vetoes satisfaction on every path, including
  the complete-record path below (a mention its own fragment
  attributes to a superseded head is history, as with HOLDs),
  and so does a ready check line that records a non-result
  status ("Ready check: 保留" / 未確認 / 未実施 / 未完了 /
  未達), or a target-head line that carries a sent-back
  status ("対象 head: ...（再レビュー待ち）"). (Scenario labels such
  as "〜時HOLD" / "懸念HOLD" in tabletop descriptions are not
  verdicts and do not veto. A HOLD verdict is never exempted
  by wording inside the section — neither an attribution to
  a superseded head nor a recorded resolution: every such
  exemption also matched text whose HOLD was current and
  unresolved, so HOLD mentions veto in principle, and the
  only exclusion of another head's records is the section
  selection and scoping above.)
  The record of satisfaction is either an explicit statement
  ("Ready check: 成立", "Ready判定: PASS", "Ready check
  satisfied", "Ready check: PASS", or a prose "ready check ...
  成立" sentence) or the complete record itself: both seats'
  CLEARs plus a CI-success statement for the current head in
  the same section (the CI verdict itself still comes from the
  API, never from this text).
- Planned or pending wording is not a result, with or without a
  space before it: a satisfied statement followed by 予定/見込み
  does not count, a "CLEAR" followed by 待ち/予定/見込み/予
  (a の may sit between the word and the marker: "CLEAR の予定")
  does not count as a seat, and a HOLD verdict counts whatever
  follows it ("HOLD、修正待ち", "HOLD: 修正待ち", "HOLD を維持",
  a quoted 「HOLD」 and a HOLD in a table cell all veto); only
  the character before it decides whether it is a verdict at
  all, so compound scenario labels ending in HOLD stay excluded.
  Verdicts listed back to back on one line ("Muse: CLEAR、
  Dot: CLEAR") are attributed per segment, each to the seat
  named just before it. Markdown decoration does not hide a verdict:
  emphasis asterisks ("**HOLD**", "*HOLD*"), backquotes
  ("`HOLD`") and underscore emphasis ("_HOLD_") are normalised
  away before sections are selected and judged (underscores
  inside an identifier are not emphasis and stay).
- CI is never read from the body. It comes from the API helper's
  read-only `checks` command (check-runs of the current head SHA).
  CI success requires required check names configured for the
  repository (--required-checks): a head whose check-runs do not
  include all of them is CI unknown, and a repository with no
  configured names is always CI unknown, because an unrelated
  successful run cannot be told apart from the repository's own
  jobs. A truncated check-runs answer (fewer runs than the
  reported total) is CI unknown as well. When CI is certifiable,
  success additionally requires every run to be completed with
  conclusion "success", except that a non-required run may end
  "skipped" or "neutral" (a permanently skipped auxiliary job
  must not block every PR); a required check that is skipped
  or neutral is not a success and leaves CI incomplete. CI
  unknown fails closed to review_wait.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone

JST = timezone(timedelta(hours=9))
RANK = {"not_started": 0, "in_progress": 1, "review_wait": 2, "ready_gate": 3}
STALE_DAYS = {"review_wait": 14, "ready_gate": 14,
              "not_started": 30, "in_progress": 30}

# Runtime configuration, filled in by configure() from arguments /
# environment. Nothing machine-specific is baked in as a default.
GH_API = None
WATCH_JSON = None
LEDGER_MD = None
LEDGER_REPO = None
REQUIRED_CHECKS = {}
TITLES_JSON = None
SNAPSHOT = None
REPOS = []


def _norm_repo(repo):
    """Canonical key form of a repository name.

    Repository names are case-insensitive on GitHub, so every
    (repo, number) key — ledger entries, watch entries, required
    check configuration — is compared in lower case. This is
    only the key layer: the name stored on a card for display
    keeps the spelling it was configured with.
    """
    return repo.lower() if repo else repo


def _norm_repo_keyed(mapping):
    """Copy a (repo, number) -> value mapping with normalised keys."""
    if not mapping:
        return {}
    return {(_norm_repo(repo), num): value
            for (repo, num), value in mapping.items()}


def configure(argv=None):
    p = argparse.ArgumentParser(
        description="Build the Issue/PR dashboard snapshot.")
    p.add_argument("--gh-api", default=os.environ.get("GH_DASHBOARD_GH_API"),
                   help="GitHub API helper script (required)")
    p.add_argument("--watch-json",
                   default=os.environ.get("GH_DASHBOARD_WATCH_JSON"),
                   help="watch ledger JSON (required)")
    p.add_argument("--ledger-md",
                   default=os.environ.get("GH_DASHBOARD_LEDGER_MD"),
                   help="delegation ledger Markdown (required)")
    p.add_argument("--titles-json",
                   default=os.environ.get("GH_DASHBOARD_TITLES_JSON"),
                   help="chat titles JSON (default: chat_titles.json "
                        "next to the snapshot)")
    p.add_argument("--snapshot",
                   default=os.environ.get("GH_DASHBOARD_SNAPSHOT",
                                          "snapshot.json"),
                   help="snapshot JSON to write (default: ./snapshot.json)")
    p.add_argument("--repos", default=os.environ.get("GH_DASHBOARD_REPOS"),
                   help="comma-separated target repositories (required)")
    p.add_argument("--ledger-repo",
                   default=os.environ.get("GH_DASHBOARD_LEDGER_REPO"),
                   help="repository that unqualified delegation "
                        "ledger entries belong to (required)")
    p.add_argument("--required-checks",
                   default=os.environ.get("GH_DASHBOARD_REQUIRED_CHECKS"),
                   help="required CI checks per repository, as "
                        "\"owner/repo=name1,name2;owner2/repo2=name3\"")
    a = p.parse_args(argv)
    # The target repositories and the ledger's repository are
    # runtime configuration too: no repository name is baked in
    # as a default (see tools/README.md), so both are required.
    parsed_repos = [r.strip() for r in a.repos.split(",") if r.strip()] \
        if a.repos else []
    missing = [name for name, value in
               (("--gh-api", a.gh_api), ("--watch-json", a.watch_json),
                ("--ledger-md", a.ledger_md),
                ("--ledger-repo", a.ledger_repo)) if not value]
    if not parsed_repos:
        missing.append("--repos")
    if missing:
        raise RuntimeError("missing required configuration: "
                           + ", ".join(missing))
    global GH_API, WATCH_JSON, LEDGER_MD, LEDGER_REPO, REQUIRED_CHECKS
    global TITLES_JSON, SNAPSHOT, REPOS
    GH_API = a.gh_api
    WATCH_JSON = a.watch_json
    LEDGER_MD = a.ledger_md
    LEDGER_REPO = _norm_repo(a.ledger_repo)
    SNAPSHOT = a.snapshot
    TITLES_JSON = a.titles_json or os.path.join(
        os.path.dirname(os.path.abspath(a.snapshot)), "chat_titles.json")
    REPOS = parsed_repos
    REQUIRED_CHECKS = {}
    for entry in (a.required_checks or "").split(";"):
        repo, sep, names = entry.partition("=")
        if sep and repo.strip():
            REQUIRED_CHECKS[_norm_repo(repo.strip())] = {
                n.strip() for n in names.split(",") if n.strip()}


def gh(*args):
    if not GH_API:
        raise RuntimeError("gh_api helper is not configured "
                           "(--gh-api / GH_DASHBOARD_GH_API)")
    r = subprocess.run([sys.executable, GH_API, *args],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"gh_api {' '.join(args)} failed: {r.stderr.strip()}")
    out = json.loads(r.stdout)
    if out.get("status") != 200:
        raise RuntimeError(f"gh_api {' '.join(args)} status={out.get('status')} "
                           f"{out.get('message')}")
    return out


def parse_ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def agent_of(text):
    if not text:
        return None, None
    if "Muse" in text:
        return "muse", "Muse"
    if "Dot" in text:
        return "dot", "Dot"
    if "Claude" in text:
        return "claude", "Claude"
    if "ユーザー" in text or "the9ball" in text:
        return "user", "ユーザー"
    return None, None


# Ledger entries are keyed by (repo, number): the same Issue/PR
# number exists in every repository, so a bare number would leak
# one repository's assignment onto another's card. A reference may
# carry an "owner/repo" qualifier — in a table row
# ("owner/repo#12"), in front of "Issue #n" ("owner/repo Issue
# #42"), or directly before the number ("owner/repo#42").
# Unqualified references belong to default_repo (the --ledger-repo
# configuration); no repository name is baked in here. A
# qualifier must not start right after a word character, ".",
# "/" or "-" so that a path or URL fragment in section prose
# (for example "https://example.com/a/b#12") is not read as a
# qualified reference, not even by starting the match one
# character into the owner name; a ":" is allowed before a
# qualifier so a reference written right after an item label
# ("対象:owner/repo Issue #42") is still recognized. The
# undecorated forms must not start right after a backtick
# either: when a decorated form is rejected at its boundary
# (for example "path/to/`Example/Other#43`", where the
# opening backtick follows a "/"), the undecorated form
# must not re-match the same qualifier from inside the
# backticks. A qualifier is exactly one "/" between
# word/dot/hyphen segments; a token that carries URL
# punctuation (a "?", "#" or ":" together with a "/") or
# extra slashes is not a qualifier at all. A
# qualifier may also be wrapped in backticks as Markdown
# decoration ("`owner/repo` Issue #42", "`owner/repo#42`");
# the decorated forms are matched explicitly, because the
# closing backtick would otherwise break both the qualifier
# match and the path-tail guard below and let the reference
# fall back to default_repo. The number must not run into
# an ASCII word character, so "owner/repo#42x" is not a
# reference to #42. A qualifier and the "Issue #n" it
# qualifies must sit on the same line: the separator is
# horizontal whitespace only, never a newline. A bare
# "Issue #n" whose line prefix ends with a path-like token
# (LEDGER_PATH_TAIL_RE, a trailing slash and a closing
# backtick included, so "https://host/a/b/", "a/b/c/" and
# "`https://host/a/b/`" count too) is not read as an
# unqualified reference either: the qualifier it belonged
# to could not be recognized, so the reference is dropped
# instead of being assigned to default_repo (fail-closed).
# The same holds when the trailing token is a URL carrying
# a query or fragment (LEDGER_URL_TAIL_RE), whose "?" or
# "#" characters fall outside the path pattern's alphabet:
# "https://github.com/Example/Other?tab=readme-ov-file"
# and "https://github.com/Example/Other#readme", plain or
# backticked, leave the reference unassigned too.
# The same holds for a bare reference at the head of a
# line whose previous line ends with a path-like token:
# qualifier recognition does not cross lines, so such a
# reference is just as ambiguous and is dropped too. Keys
# are stored normalised to lower case (_norm_repo): a
# qualifier written in a different case than the target
# repository ("Example/Other Issue #43") still lands on
# that repository's card.
LEDGER_ISSUE_RE = re.compile(
    r"(?<![\w./-])`(?P<dq1>[\w.-]+/[\w.-]+)`[ \t]+"
    r"Issue[ \t]+#(?P<dn1>\d+)(?![0-9A-Za-z_])"
    r"|(?:(?<![\w./`-])(?P<q1>[\w.-]+/[\w.-]+)[ \t]+)?"
    r"Issue[ \t]+#(?P<n1>\d+)(?![0-9A-Za-z_])"
    r"|(?<![\w./-])`(?P<dq2>[\w.-]+/[\w.-]+)#(?P<dn2>\d+)"
    r"(?![0-9A-Za-z_])`"
    r"|(?<![\w./-])`(?P<dq3>[\w.-]+/[\w.-]+)`#(?P<dn3>\d+)"
    r"(?![0-9A-Za-z_])"
    r"|(?<![\w./`-])(?P<q2>[\w.-]+/[\w.-]+)#(?P<n2>\d+)"
    r"(?![0-9A-Za-z_])")
LEDGER_PATH_TAIL_RE = re.compile(r"[\w.-]+(?:/[\w.-]*)+`?\s*$")
# A token that carries URL punctuation — a "?", "#" or ":"
# together with a "/" — is a URL or path fragment, never a
# qualifier: a qualifier is exactly one "/" between
# word/dot/hyphen segments. This catches tails the path
# pattern above cannot see because "?", "=" or "#" fall
# outside its alphabet, such as
# "https://github.com/Example/Other?tab=readme-ov-file" and
# "https://github.com/Example/Other#readme".
LEDGER_URL_TAIL_RE = re.compile(r"\S*/\S*[?#:]\S*$")


def _unrecognized_tail(text):
    """True when text ends with a path-like or URL-like token.

    One trailing backtick is decoration and is stripped
    before the URL check, so a backticked URL counts the
    same as the plain form.
    """
    if LEDGER_PATH_TAIL_RE.search(text):
        return True
    token = text.rstrip()
    if token.endswith("`"):
        token = token[:-1]
    return LEDGER_URL_TAIL_RE.search(token) is not None


def parse_ledger(text, default_repo=None):
    """Return (by_pr, by_issue): (repo, number) -> {task_id, ...}."""
    by_pr, by_issue = {}, {}
    for m in re.finditer(
            r"^\|\s*(?:([\w.-]+/[\w.-]+)\s*)?#(\d+)\s*\|"
            r"\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|",
            text, re.M):
        repo = _norm_repo(m.group(1) or default_repo)
        num = int(m.group(2))
        task = m.group(3).strip()
        if task.startswith(("（", "(")):
            task = None
        code, label = agent_of(m.group(4))
        by_pr[(repo, num)] = {"task_id": task, "implementer": code,
                              "impl_label": label}
    # Sections: "## <task_id or title>" with 対象/担当 bullets.
    for m in re.finditer(r"^## (.+)$", text, re.M):
        heading = m.group(1).strip()
        start = m.end()
        nxt = text.find("\n## ", start)
        section = text[start:nxt if nxt >= 0 else len(text)]
        task = heading if re.fullmatch(r"[A-Z][A-Z0-9]+-[A-Z0-9-]+", heading) else None
        impl_m = re.search(r"^-\s*担当:\s*(.+)$", section, re.M)
        code, label = agent_of(impl_m.group(1)) if impl_m else (None, None)
        for im in LEDGER_ISSUE_RE.finditer(section):
            repo = _norm_repo(im.group("dq1") or im.group("q1")
                              or im.group("dq2") or im.group("dq3")
                              or im.group("q2") or default_repo)
            num = int(im.group("dn1") or im.group("n1")
                      or im.group("dn2") or im.group("dn3")
                      or im.group("n2"))
            if not (im.group("dq1") or im.group("q1")
                    or im.group("dq2") or im.group("dq3")
                    or im.group("q2")):
                # Bare "Issue #n": drop it when the text right
                # before it on the same line ends with a
                # path-like token, because then the reference
                # belonged to a qualifier that could not be
                # recognized (see LEDGER_ISSUE_RE above). A
                # bare reference at the head of a line is
                # dropped the same way when the previous line
                # ends with a path-like token, because
                # qualifier recognition does not cross lines.
                line_start = section.rfind("\n", 0, im.start()) + 1
                prefix = section[line_start:im.start()]
                if _unrecognized_tail(prefix):
                    continue
                if prefix.strip() in ("", "-") and line_start > 0:
                    prev_start = section.rfind(
                        "\n", 0, line_start - 1) + 1
                    if _unrecognized_tail(
                            section[prev_start:line_start - 1]):
                        continue
            by_issue.setdefault((repo, num), {
                "task_id": task, "implementer": code, "impl_label": label})
    return by_pr, by_issue


BODY_TASK_RE = re.compile(
    r"^\s*-?\s*task_id\s*[:：]\s*`?([A-Za-z][A-Za-z0-9-]*)`?",
    re.M)
BODY_IMPL_RE = re.compile(
    r"^\s*-?\s*(?:実装担当|Implementation)\s*[:：]\s*(.+)$", re.M)


def parse_body_assignment(body):
    """task_id / implementer declared in a PR body itself.

    Issue #503 names the delegation ledger and the PR body as the
    two sources for assignment. The ledger is authoritative and
    always wins; this reads only the explicit declaration lines
    ("task_id: ..." and "実装担当: ..." / "Implementation: ...")
    as a fallback for PRs the ledger does not cover, so an
    unrecorded PR with a declared task still joins its task card
    instead of showing as unassigned.
    """
    cur = current_block(body or "")
    task = None
    m = BODY_TASK_RE.search(cur)
    if m:
        task = m.group(1)
    code, label = None, None
    mi = BODY_IMPL_RE.search(cur)
    if mi:
        code, label = agent_of(mi.group(1))
    return {"task_id": task, "implementer": code, "impl_label": label}


# The optional "owner/repo" prefix is captured so that a reference to
# another repository's Issue ("Closes other/repo#12") is not mistaken
# for a reference inside this repository; extract_refs drops those.
CLOSES_RE = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b\s*:?\s*"
    r"(?:([\w.-]+/[\w.-]+))?#(\d+)", re.I)
# Refs count only when written explicitly as "Refs #n" (or "Ref: #n").
# A bare "#n" mention in prose is not a relation: PR #502's body, for
# example, mentions #498/#499 while discussing other work, and treating
# those as Refs stole Issue #499 from PR #504's "Closes #499".
REFS_RE = re.compile(
    r"\brefs?\b\s*:?\s*(?:([\w.-]+/[\w.-]+))?#(\d+)", re.I)


ISSUE_URL_RE = re.compile(
    r"https://github\.com/([\w.-]+/[\w.-]+)/(?:issues|pull)/(\d+)")
GH_REF_RE = re.compile(r"\bGH-(\d+)\b")


def extract_refs(regex, body, repo):
    """Issue numbers referenced in body that belong to repo itself.

    GitHub also closes an Issue for the URL form ("Closes
    https://github.com/owner/repo/issues/12") and the "GH-12"
    shorthand, so both are normalised to the "owner/repo#12" /
    "#12" forms before matching; the cross-repository filter then
    applies to the URL form exactly as to the prefix form.
    """
    body = ISSUE_URL_RE.sub(
        lambda m: f"{m.group(1)}#{m.group(2)}", body or "")
    body = GH_REF_RE.sub(r"#\1", body)
    out = set()
    for prefix, num in regex.findall(body):
        if prefix and prefix.lower() != repo.lower():
            continue
        out.add(int(num))
    return out


def current_block(body):
    idx = body.find("\n# HISTORICAL")
    if body.startswith("# HISTORICAL"):
        return ""
    return body[:idx] if idx >= 0 else body


def split_sections(cur):
    """Split the current block into sections at ATX heading lines.

    Each returned text includes its own heading line; text before
    the first heading is the first (preamble) section. Review rounds
    are recorded as successive sections, so the state for one head
    must be read from its own section only.
    """
    sections, lines = [], []
    for line in cur.split("\n"):
        if lines and re.match(r"#{1,6}\s", line):
            sections.append("\n".join(lines))
            lines = [line]
        else:
            lines.append(line)
    if lines:
        sections.append("\n".join(lines))
    return sections


CI_FAIL_CONCLUSIONS = {"failure", "timed_out", "cancelled",
                       "action_required", "startup_failure"}
_checks_cache = {}


def _run_ok(run, required):
    """Whether one check-run is compatible with CI success.

    A completed "success" always is. A non-required run may also
    end "skipped" or "neutral" (an auxiliary job that is always
    skipped must not block every PR), but a required check that
    is skipped or neutral has not passed: it stays incomplete.
    """
    if run.get("status") != "completed":
        return False
    if run.get("conclusion") == "success":
        return True
    return run.get("conclusion") in ("skipped", "neutral") \
        and run.get("name") not in required


def ci_status(repo, head_sha):
    """CI for a head SHA from check-runs (never from body text).

    Returns "成功" only when the repository has required check
    names configured (--required-checks), every required name has
    reported, and every check run is compatible with success
    (see _run_ok); "失敗" on a failure-class conclusion; "未完了"
    when runs exist but are not all completed/successful; None
    when CI cannot be certified (no required checks configured
    for the repository, a required check has not reported, the
    check-runs answer was truncated, or there are no check-runs
    at all). Without configured names there is no way to tell a
    repository's own jobs from an unrelated successful run, so an
    unconfigured repository is unknown, never "成功".
    """
    key = (_norm_repo(repo), head_sha)
    if key in _checks_cache:
        return _checks_cache[key]
    resp = gh("checks", repo, head_sha)
    runs = resp["check_runs"]
    required = REQUIRED_CHECKS.get(_norm_repo(repo)) or set()
    total = resp.get("total_count")
    if resp.get("truncated") or (total is not None
                                  and total != len(runs)):
        # A truncated answer may hide a failing required job; the
        # list commands fail the whole run in that case, and CI
        # must not certify success from a partial list either.
        result = None
    elif not required:
        result = None
    elif not required.issubset(
            {r.get("name") for r in runs}):
        # A required job has not reported for this head: whatever
        # else succeeded cannot stand in for it, so CI is unknown.
        result = None
    elif not runs:
        result = None
    elif all(_run_ok(r, required) for r in runs):
        result = "成功"
    elif any(r.get("conclusion") in CI_FAIL_CONCLUSIONS for r in runs):
        result = "失敗"
    else:
        result = "未完了"
    _checks_cache[key] = result
    return result


# A HOLD verdict as recorded for a review seat ("Muse HOLD P2x4",
# "HOLD（...）", "結果はHOLDでした", "HOLD、修正待ち"). What
# follows the word does not matter: a whitelist of continuations
# silently missed real verdicts ("HOLD: 修正待ち", "HOLD を維持",
# "HOLD 継続", a quoted 「HOLD」, a HOLD in a table cell), so any
# standalone HOLD token counts (an ASCII letter right after it
# would make it a different word, "HOLDING", and is excluded).
# Scenario labels in tabletop descriptions ("変更時HOLD", "懸念
# HOLD", "不成立時HOLD") are compound nouns ending in HOLD, not
# verdicts, and must not veto: the character before HOLD is a
# kanji there, never one of the separators below, and PR #502's
# region only mentions HOLD in that descriptive form.
# The negated tail of a verdict, shared by the CLEAR, 成立,
# 解消 and CI guards. It is composed, not enumerated: every
# verb stem takes the same suffix (_NEG_SUFFIX) — a direct
# negation ending (_NEG_END), the progressive (て + optional
# い + ending, so the い-dropped "てない" is covered too) and
# the ては insertion form, all built from the same endings —
# and the past stems and the adverb slot are likewise shared,
# so a form cannot be missing from one stem while present in
# another. An optional particle (は/とは/と/では/じゃ/で) and
# an optional adverb (まだ/到底/…) may sit between the verdict
# word and the tail. Out of scope: periphrastic paraphrases
# built on a dictionary form ("CLEARし得ることはない",
# "言い切ることができない") and negations of an inserted
# arbitrary verb ("CLEARとは断言できない").
_NEG_END = r"(?:ない|なかった|ありません|ません(?:でした)?|ず|ぬ)"
_NEG_SUFFIX = (r"(?:" + _NEG_END +
               r"|て\s*(?:い)?" + _NEG_END +
               r"|て\s*は\s*(?:い)?" + _NEG_END +
               r"|そう(?:にも|も|に|では|じゃ|でも|には)"
               r"(?:ない|なかった|ありません(?:でした)?"
               r"|ません(?:でした)?|ございません|ず|ぬ"
               r"|なら(?:ない|なかった|ず|ぬ)"
               r"|なり(?:ません(?:でした)?))"
               + r")")
_NEG_ADV = (r"(?:まだ\s*|到底\s*|とても\s*|未だに?\s*"
            r"|いまだに?\s*|決して\s*|全く\s*|全然\s*)?")
_STEM_ALT = (r"し|でき|言え|言い切れ|言い得|され|され得"
             r"|なされ|なされ得|し\s*得")
_NEG_STEMS = r"(?:" + _STEM_ALT + r")"
_NEG_PAST = (r"(?:(?:" + _STEM_ALT + r")た"
             r"|である|であった|だった)")
_NEG_SAY = r"(?:言え|言い切れ|言い得)"
NEG_TAIL = (
    r"\s*(?:は|とは|と|では|じゃ|で)?\s*(?:までは\s*)?" +
    _NEG_ADV +
    r"(?:" + _NEG_STEMS + _NEG_SUFFIX +
    r"|な(?:い|かった)"
    r"|ありません"
    r"|せず"
    r"|言い(?:難(?:い|かった)|がた(?:い|かった))"
    r"|し\s*難(?:い|かった)"
    r"|(?:に\s*)?(?:は\s*)?" + _NEG_ADV +
    r"至(?:っ(?:て\s*(?:い)?" + _NEG_END +
    r"|て\s*は\s*(?:い)?" + _NEG_END + r")|[りれら]" +
    _NEG_SUFFIX + r")"
    r"|(?:に\s*)?(?:は\s*)?" + _NEG_ADV +
    r"至る\s*こと\s*(?:が|は)?\s*" + _NEG_ADV +
    r"でき" + _NEG_SUFFIX +
    r"|" + _NEG_PAST + r"\s*(?:とは|と)\s*" + _NEG_ADV +
    _NEG_SAY + _NEG_SUFFIX +
    r"|に\s*(?:は\s*)?至った\s*(?:とは|と)\s*" + _NEG_ADV +
    _NEG_SAY + _NEG_SUFFIX +
    r")")
HOLD_VERDICT_RE = re.compile(
    r"(?:^|[\s:：・、。(（「『はが])HOLD(?![A-Za-z])", re.M)
# Wording that attributes a mention to a superseded round.
# It still scopes satisfaction mentions (has_blocked_
# satisfaction) and CI statements, but it never exempts
# a HOLD verdict: every attribution word — 前回 / 初回 /
# 前 head / Ready 後 — also occurs in text whose HOLD is
# current and unresolved ("前回と同様 HOLD、修正待ち"; a
# post-Ready review runs on the same head too). See
# has_unresolved_hold: no verdict-level exemption remains.
OLD_HEAD_MARKERS = ("初版", "初回", "旧 head", "旧head", "前 head", "前head",
                    "前回", "以前の", "従来の", "earlier head",
                    "previous head", "old head", "superseded")
# Completed-form resolution markers only: each pattern refuses
# the negated, pending and in-progress forms of the same word
# (未解消 / 未だ解消 / 解消はしていない / 解消していません /
# 解消しなかった / 解消できていない / 解消する予定 / 修正して
# いない / 修正しなかった / 修正しかけ / 修正済みじゃありません).
# These patterns no longer exempt anything: they only mark a
# line as claiming a resolution somewhere, and on such a line
# scope_section_to_head does not drop a fragment carrying a
# HOLD verdict (see there). A false positive — a resolution
# that in fact belongs to a different item on the line —
# only keeps the HOLD in scope, fail-closed; a false
# negative leaves the pre-existing scoping untouched.
HOLD_RESOLUTION_RES = [
    re.compile(r"(?<!未)(?<!未だ)(?<!未だに)(?<!不)解消"
               r"(?!" + NEG_TAIL + r")"
               r"(?!\s*する\s*(?:[予見]|つもり))"
               r"(?!\s*を目指[すしそせ])(?!\s*[予見])"),
    re.compile(r"修正し(?!\s*て\s*(?:い)?ない)(?!なかった)"
               r"(?!かけ)(?!ない)"),
    re.compile(r"修正済み(?!\s*(?:では|じゃ|で)\s*"
               r"(?:ない|ありません|なかった))"),
    re.compile(r"対応済み(?!\s*(?:では|じゃ|で)\s*"
               r"(?:ない|ありません|なかった))"),
]
def has_unresolved_hold(region, head_sha=None):
    """Whether the region records a HOLD that is not history.

    Fail-closed: every HOLD verdict in the region vetoes,
    with no verdict-level exemption. The superseded-round
    exemptions tried across the P3-3 rounds — attribution
    words, ordering after a complete record, a successor-
    head introduction, a fix statement naming the HOLD, and
    finally a binding to another head's SHA together with
    a completed-form resolution marker on the same line —
    each also occurred in text whose HOLD was current and
    unresolved; three review rounds in a row found a new
    bypassing shape, and the last one (Muse review of
    2f268e6, P2-1) showed the SHA binding and the resolution
    marker need not refer to the HOLD itself (a current
    head's HOLD next to another item's resolution, and a
    HOLD recorded as 修正待ち whose line resolves a
    different item). The exemption was therefore withdrawn
    entirely. Records of another head are removed earlier,
    by section selection and scope_section_to_head; that
    scoping is the only exclusion, and on a line claiming
    a resolution it does not drop a fragment carrying a
    HOLD verdict either (see scope_section_to_head). The
    HOLD token inside a fix statement ("…はこの HOLD への
    修正です") counts too: it was skipped while the section
    recorded a complete record, but the statement shares a
    sentence with the very verdict it names as often as it
    stands alone ("現行 head のレビュー: HOLD（未解消）、
    今回の新 head はこの HOLD への修正を予定しています"),
    and the skip discarded the real verdict together with
    the statement's object (local combined review of
    bdf4669, P2-2). head_sha is kept for call-site
    compatibility and no longer consulted.
    """
    for line in region.split("\n"):
        for frag in _fragments(line):
            if HOLD_VERDICT_RE.search(frag):
                return True
    return False


# A satisfied statement must be a result, not a plan or a
# negation: 成立/PASS followed by 予定/見込み ("成立予定", with or
# without a space) does not count, and neither does a negated
# 成立 ("不成立", "成立していない", "成立はしていない",
# "成立していません").
SATISFIED_RES = [
    re.compile(r"Ready check[:：]?\s*成立(?!\s*[予見])"
               r"(?!" + NEG_TAIL + r")"),
    re.compile(r"Ready判定[:：]?\s*PASS(?!\s*[予見])"),
    re.compile(r"[Rr]eady check satisfied"),
    re.compile(r"[Rr]eady check[:：]?\s*PASS(?!\s*[予見])"),
    # Prose form: "ready check: 両席が現行 head で CLEAR し、CI も
    # success のため成立" (statement and 成立 in one sentence).
    # The negation guard targets the NEG_TAIL forms only; the
    # past tense "成立した" is a genuine satisfaction.
    re.compile(r"[Rr]eady check[^\n]{0,80}(?<![未不])成立"
               r"(?!\s*[予見])(?!" + NEG_TAIL + r")"),
]
# The SATISFIED_RES guards above judge each candidate statement
# on its own, but the complete-record path (both seats' CLEARs
# plus a CI-success statement) has no statement to guard: a
# section that elsewhere records the satisfaction itself as
# negated or merely planned ("Ready check: 成立していない",
# "成立 予定", "成立予定") must not be read as satisfied through
# that back door. Any 成立 mention in the section that is
# negated (未/不 prefix, or a NEG_TAIL tail) or planned
# (予定/見込み tail, with or without a space) therefore vetoes
# satisfaction on every path. As with has_unresolved_hold, a
# mention its own fragment attributes to a superseded head
# (OLD_HEAD_MARKERS before it) is history and does not veto.
SATISFIED_PLANNED_RE = re.compile(r"\s*(?:する\s*)?(?:予定|見込み)")
SATISFIED_NEGATED_RE = re.compile(NEG_TAIL)


READY_CHECK_LINE_RE = re.compile(r"ready check", re.I)
NON_AFFIRMATIVE_MARKERS = ("保留", "未確認", "未実施", "未完了",
                           "未達")


def has_non_affirmative_ready_line(region):
    """Whether a ready check line records a non-result status.

    "Ready check: 保留" (or 未確認 / 未実施 / 未完了 / 未達)
    states the check has not been satisfied, whatever else
    the section records. When the ready check line itself is
    not an affirmative satisfaction, a CI-success statement
    must not satisfy the check through the complete-record
    path either. 未達 joined the list with the local combined
    review of bdf4669 (P3-2): a later section recording
    "Ready check: 未達" was skipped as evidence-free and the
    earlier satisfaction stood.
    """
    for line in region.split("\n"):
        if READY_CHECK_LINE_RE.search(line) and \
                any(k in line for k in NON_AFFIRMATIVE_MARKERS):
            return True
    return False


def has_blocked_satisfaction(region):
    """Whether the region records satisfaction as negated/planned.

    Every negated or planned 成立 mention in the region
    vetoes, whatever subject the sentence gives it. An
    earlier form excused a mention whose は-marked subject
    named none of the check's own subjects (PR #531's
    mutation note, "Stage 2 が想定する境界確認は文章変更では
    成立しない"), but the subject test could not tell the
    check's own negations from another subject's: "Ready
    判定は成立していない" (with a space), "現時点では成立
    していない", "このチェックは成立していない" and "両席の
    レビューは成立していない" were all excused as another
    subject's, and a section whose only satisfaction line
    was the first of those read as satisfied (local combined
    review of bdf4669, P2-1; all four were review_wait at
    f8ed97e). The exception is removed: #531's note now
    vetoes too, which changes nothing for that PR — it is
    review_wait either way, on its HOLD mention — and the
    reviewers confirmed no verdict changes across the 24
    recent PR bodies. The only mentions still excused are
    ones the fragment itself attributes to a superseded
    round (OLD_HEAD_MARKERS before the mention).
    """
    for line in region.split("\n"):
        for frag in _fragments(line):
            for m in re.finditer("成立", frag):
                before, after = frag[:m.start()], frag[m.end():]
                if any(marker in before
                       for marker in OLD_HEAD_MARKERS):
                    continue
                if m.start() > 0 and frag[m.start() - 1] in "未不":
                    return True
                if SATISFIED_PLANNED_RE.match(after):
                    return True
                if SATISFIED_NEGATED_RE.match(after):
                    return True
    return False


# Non-result statuses a ready check can be sent back to after a
# satisfaction was recorded (再レビュー待ち / レビュー待ち /
# やり直し / 取り消し / pending / NG). A ready check line
# recording one vetoes satisfaction in parse_ready just like
# the 保留-class markers above: the line states the check's
# current result, whatever else the section records. A
# target-head line carrying one states the same result for
# the head it binds (see has_non_result_status). They
# also count as evidence for section selection (see
# _section_has_evidence): a section that records one is a
# state record, not a mere cross-reference, however many
# pointers it also contains.
NON_RESULT_STATUS_MARKERS = ("再レビュー待ち", "レビュー待ち",
                             "やり直し", "取り消し")
NON_RESULT_PENDING_RE = re.compile(r"(?<![A-Za-z])pending"
                                   r"(?![A-Za-z])", re.I)
NON_RESULT_NG_RE = re.compile(r"(?<![A-Za-z])NG(?![A-Za-z])")


def has_non_result_status(text):
    """Whether the text records a non-result ready check status.

    Three shapes count: a ready check line carrying one of
    the NON_RESULT_STATUS_MARKERS (or the Latin "pending" /
    "NG"), a target-head line carrying one ("対象 head:
    `...`（再レビュー待ち）" — the line states the bound
    head's current state in the same breath as binding it,
    so the status is that head's record, not a passing
    mention), and a sentence that applies 取り消し to a
    recorded 成立 ("前節の成立を取り消します"), which cancels
    the satisfaction without ever naming a ready check line.
    The target-head shape joined with the local combined
    review of bdf4669 (P3-2): such a section was skipped as
    evidence-free and the earlier satisfaction stood.
    """
    for line in text.split("\n"):
        if (READY_CHECK_LINE_RE.search(line)
                or TARGET_HEAD_RE.search(line)) and (
                any(k in line for k in NON_RESULT_STATUS_MARKERS)
                or NON_RESULT_PENDING_RE.search(line)
                or NON_RESULT_NG_RE.search(line)):
            return True
        if "成立" in line and "取り消し" in line:
            return True
    return False
# A CI-success statement inside the ready check section. The CI
# verdict itself never comes from body text; this only recognises
# the complete-record form of a ready check (head + both seats +
# CI recorded together) as a satisfaction record.
CI_STATEMENT_RE = re.compile(r"CI[^\n]{0,200}?(success|成功)", re.I)
# Text between "CI" and the success word that disconnects the
# two (a clause boundary, or CI's own non-success status), so an
# unrelated "success" later in the line cannot stand in for a CI
# record.
CI_GAP_BLOCKERS = ("。", ";", "；", "未完了", "失敗", "結果待ち",
                   "未確認", "未実施", "だが", "別件")
# The token's own tail is judged with the shared NEG_TAIL
# paradigm rather than a second hand-kept list, so the CI path
# cannot drift behind the verdict paths.
CI_AFTER_NEG_RE = re.compile(NEG_TAIL)
CI_BEFORE_BLOCKERS = OLD_HEAD_MARKERS + ("未確認", "未実施", "未完了")


def has_ci_statement(region):
    """Whether the region records CI success for the current head.

    Planned ("success 予定", "success の予定"), negated
    ("成功しなかった", "success ではありません",
    "成功していません") and superseded-round ("前回は success")
    mentions are not records of the current head's CI, just as
    with the verdicts.
    """
    for line in region.split("\n"):
        for m in CI_STATEMENT_RE.finditer(line):
            seg = line[m.start():m.end()]
            # A superseded-round attribution just before the CI
            # mention ("前回は CI success") belongs to that round
            # too, not only one inside the CI..success span.
            head_before = line[max(0, m.start() - 12):m.start()]
            if any(marker in seg for marker in OLD_HEAD_MARKERS) \
                    or any(marker in head_before
                           for marker in CI_BEFORE_BLOCKERS):
                continue
            token = m.group(1)
            gap = seg[2:len(seg) - len(token)]
            if any(blocker in gap for blocker in CI_GAP_BLOCKERS):
                continue
            after = line[m.end():].lstrip()
            if CI_AFTER_NEG_RE.match(after):
                continue
            if "予定" in after[:10] or "見込み" in after[:10]:
                continue
            return True
    return False
# A seat result counts only as a verdict: "CLEAR待ち" (waiting for
# a review) and "CLEAR 予定" / "CLEAR の予定" (planned, space and
# の included) mention CLEAR without being one, so a plain
# substring count overcounts seats.
CLEAR_VERDICT_RE = re.compile(
    r"CLEAR(?!\s*(?:の|する)?\s*[待ち予見込])(?!" + NEG_TAIL + r")")
# The same positive verdict in the operation's other wording:
# "approval-equivalent" / "承認相当" (PR #497 records its Muse
# seat that way, with "P1・P2なし"). It counts as that seat's
# verdict under the same planned / negated guards as CLEAR.
APPROVAL_EQUIV_RE = re.compile(
    r"(?:approval[\s\-]?equivalent|承認相当)"
    r"(?!\s*(?:の|する)?\s*[待ち予見込])(?!" + NEG_TAIL + r")",
    re.I)


def _verdict_matches(line):
    """All positive seat verdicts on a line, in order."""
    ms = list(CLEAR_VERDICT_RE.finditer(line)) \
        + list(APPROVAL_EQUIV_RE.finditer(line))
    return sorted(ms, key=lambda m: m.start())
# A negated CLEAR ("CLEARではない", "not CLEAR", "CLEARなし",
# "CLEARとは言えない", "CLEARしていない", "CLEARはしていない",
# "CLEARしていません") is a statement that the seat has not
# cleared; it vetoes like a HOLD.
CLEAR_NEGATION_RE = re.compile(
    r"CLEAR\s*(?:では|じゃ|で)?\s*(?:ない|ありません)"
    + r"|CLEAR\s*(?:とは|と)?\s*(?:言えない|いえない)"
    + r"|CLEAR\s*なし|CLEAR" + NEG_TAIL
    + r"|(?<![A-Za-z])not\s+CLEAR", re.I)
TARGET_HEAD_RE = re.compile(r"対象[^\n]{0,12}head|head\s*[:：]", re.I)
SHA_TOKEN_RE = re.compile(r"(?<![0-9a-f])([0-9a-f]{7,40})(?![0-9a-f])")
HEAD_WORD_RE = re.compile(r"head", re.I)


def sha_tokens(text):
    """SHA-looking tokens in text.

    A token made only of digits is not a SHA: review records cite
    comment numbers and Actions run IDs (e.g. "コメント
    8120921778"), and treating those as head SHAs would discard
    the very lines that carry the current head's verdicts — or
    hide a HOLD line the same way. A real (possibly shortened)
    head SHA contains at least one a-f letter in practice.

    A token whose immediate preceding context (the last dozen or
    so characters) names it as a tree object ("ツリー" / "tree",
    e.g. "競合解消ツリー `eeeeeee`" or "(tree `eeeeeee`...)") is a
    tree SHA, not a head SHA: the tree of the current head is the
    same object the head points at, so mistaking it for a
    different head would discard the very verdict lines that
    cite it (PR #528). The head token next to it ("head:
    `ddddddd`（tree `eeeeeee`...)") has no such context and
    still binds as before.
    """
    out = []
    for m in SHA_TOKEN_RE.finditer(text):
        tok = m.group(1)
        if not any(c in "abcdef" for c in tok):
            continue
        before = text[max(0, m.start() - 16):m.start()].lower()
        if "ツリー" in before or "tree" in before:
            continue
        out.append(tok)
    return out

# Seat attribution for CLEAR verdicts: the seat is named by the
# label before the verdict on the same line. The seats are the
# two required review lineages only: Claude and Dot. Any other
# label — an unknown reviewer, or an auxiliary review that the
# operation explicitly does not count as a seat (e.g. a Gemini
# sub-review) — is not a seat at all (fail-closed). Codex and
# Dot are the same model lineage, so they map to one seat and
# can never satisfy the two-seat rule together. Labels
# mentioning Claude (including the compound product name, which
# contains "Claude") are one seat.
SEAT_KEYWORDS = (("dot", "dot"), ("codex", "dot"), ("Muse", "claude"),
                 ("claude", "claude"))
# A line counts as both seats only when it states that both
# seats are done ("両席とも", "両席:" as the line's label, ...).
# Single-seat or partial phrasings ("第2席", "2席目", "両席のうち
# 1席のみ") must not match. When text follows the both-seats
# phrase before the CLEAR, the verdict covers the seats the
# intervening text names ("両席とも Muse のみ CLEAR" is one
# seat, "両席とも Muse・Dot CLEAR" names both). When it names
# no seat, it still counts as both unless it carries a limiting
# marker ("両席とも一方 CLEAR" names none and counts none):
# the standard prose record "両席が現行 head で CLEAR し" has
# only "現行 head で" between the phrase and the verdict.
LIMITING_MARKERS = ("一方", "片席", "片方", "一部", "のみ", "未了",
                    "1席", "一席")
BOTH_SEATS_RE = re.compile(
    r"(?:両席|両者)\s*(?:とも|が|は|:|：)|(?:両席|両者)\s*$"
    r"|2\s*席\s*とも")
BOTH_TAIL_CLEAN_RE = re.compile(
    r"[\s:：、。，．・\-—―/／()（）「」]*")
# ASCII seat keywords match on word boundaries only, so a label
# that merely contains a keyword inside a longer word
# ("endothelial", "Dotfiles") does not become that seat.
SEAT_RES = tuple(
    (re.compile(r"(?<![a-z])" + re.escape(kw.lower()) + r"(?![a-z])"), name)
    for kw, name in SEAT_KEYWORDS)


def _fragments(line):
    """Sentence fragments of one line (split after 。 and ". ")."""
    parts = []
    for piece in re.split(r"(?<=。)", line):
        parts.extend(re.split(r"(?<=\.)\s+", piece))
    return [p for p in parts if p.strip()]


def _foreign_head_tokens(frag, head_sha):
    """SHA tokens in frag that mark it as another head's record.

    Only a SHA the fragment itself binds to a head counts: one
    preceded inside the fragment by the word "head" ("対象 head:
    ...", "head `...`"), the same binding section_binds_head
    recognises. A SHA cited in another role — a base object
    attached to a verdict ("HOLD（base `c310024a`）") — does not
    make the fragment another head's record, so the verdict on
    the line is not scoped away.
    """
    out = []
    for tok in sha_tokens(frag):
        if head_sha.startswith(tok):
            continue
        if HEAD_WORD_RE.search(frag[:frag.find(tok)]):
            out.append(tok)
    return out


def scope_section_to_head(text, head_sha):
    """Drop the parts of a section that belong to a different head.

    A section bound to the current head can still quote records of
    superseded rounds. Two levels of scoping apply:

    - Blocks: a line whose every fragment cites a foreign head
      SHA heads a record block for that head; the line and its
      indented child lines (sub-bullets, continuations) are
      dropped. Ready check sections that keep one sub-bullet
      group per head rely on this.
    - Fragments: inside a surviving line, sentence fragments
      citing a foreign head SHA are dropped and the rest of the
      line stays, because a line can record the current head's
      verdicts and quote an older head in a later sentence
      ("... CLEAR on this head. Post-Ready reviews on the
      earlier head `abc...` were also CLEAR"). One exception:
      on a line that itself claims a resolution (a
      completed-form resolution marker anywhere on the line,
      HOLD_RESOLUTION_RES), a fragment carrying a HOLD
      verdict is not dropped. The withdrawn verdict-level
      exemption paired exactly those two signals — a foreign
      binding plus a line-level resolution — and the review
      shapes that defeated it (a current head's HOLD next to
      another item's resolution; a HOLD recorded as 修正待ち
      whose line resolves a different item) must reach
      has_unresolved_hold and veto, fail-closed. A plain
      historical recount with no resolution claim on the
      line (PR #512's per-round lines) is scoped away as
      before.

    Heading lines are kept: they bind the section and carry no
    verdicts.
    """
    kept = []
    foreign_indent = None
    for line in text.split("\n"):
        if not line.strip():
            kept.append(line)
            continue
        indent = len(line) - len(line.lstrip())
        if foreign_indent is not None and indent > foreign_indent:
            continue
        foreign_indent = None
        if line.lstrip().startswith("#"):
            kept.append(line)
            continue
        raw_frags = _fragments(line)
        foreign = [bool(_foreign_head_tokens(f, head_sha))
                   for f in raw_frags]
        line_resolved = any(r.search(line)
                            for r in HOLD_RESOLUTION_RES)
        frags = [f for f, fo in zip(raw_frags, foreign)
                 if not fo
                 or (line_resolved and HOLD_VERDICT_RE.search(f))]
        if frags:
            kept.extend(frags)
        elif raw_frags:
            # Nothing of this line belongs to the current head:
            # it heads a foreign record block, so its indented
            # children are that head's evidence too.
            foreign_indent = indent
    return "\n".join(kept)


LABEL_SEP_RE = re.compile(r"[:：]")
# Parenthesised segments that carry a pending marker (待ち/
# 予定/見込み/保留/未) describe a seat that has NOT reported
# yet, so a seat named only inside such a segment must not be
# attributed the verdict outside it: "Muse (Dot は待ち):
# CLEAR" is Muse's CLEAR alone, not Dot's. Segments without a
# pending marker (a comment-number note, say) stay in place.
PENDING_PAREN_RE = re.compile(r"[（(][^（）()]*[）)]")
PENDING_PAREN_MARKERS = ("待ち", "予定", "見込み", "保留", "未")
# Latin tokens allowed in a both-seats tail besides the seat
# keywords themselves: only the neutral word "head" ("両席が
# 現行 head で CLEAR"). Any other Latin token (an auxiliary
# reviewer's name, say "Gemini") makes the tail ambiguous: the
# both-seats shortcut must not fire, and only the seats the
# tail explicitly names count.
BOTH_TAIL_LATIN_OK = {"dot", "codex", "claude", "Muse", "head"}


def _strip_pending_parens(text):
    def repl(m):
        seg = m.group(0)
        return "" if any(k in seg for k in PENDING_PAREN_MARKERS) \
            else seg
    return PENDING_PAREN_RE.sub(repl, text)


def clear_seats(region):
    """Distinct review seats with a CLEAR verdict in the region."""
    seats = set()
    for line in region.split("\n"):
        prev_end = 0
        for m in _verdict_matches(line):
            seg = line[prev_end:m.start()]
            prev_end = m.end()
            prefix = _strip_pending_parens(line[:m.start()])
            both = BOTH_SEATS_RE.search(prefix)
            if both:
                # A pending parenthetical inside the both-seats
                # tail ("両席とも（Dot の結果待ち）: CLEAR") says
                # a seat has not reported. Stripping it would
                # leave a clean-looking tail and count both
                # seats, so the stripped form must not decide
                # here: the claim is ambiguous and counts as
                # neither seat.
                raw_both = BOTH_SEATS_RE.search(line[:m.start()])
                raw_tail = line[:m.start()][raw_both.end():] \
                    if raw_both else ""
                if any(any(k in p for k in PENDING_PAREN_MARKERS)
                       for p in PENDING_PAREN_RE.findall(raw_tail)):
                    continue
                tail = prefix[both.end():]
                if BOTH_TAIL_CLEAN_RE.fullmatch(tail):
                    seats.update(("both:1", "both:2"))
                else:
                    low_tail = tail.lower()
                    named = {name for rx, name in SEAT_RES
                             if rx.search(low_tail)}
                    ambiguous = any(
                        tok not in BOTH_TAIL_LATIN_OK
                        for tok in re.findall(r"[a-z]+", low_tail))
                    if named:
                        seats.update(named)
                    elif not ambiguous and not any(
                            marker in tail
                            for marker in LIMITING_MARKERS):
                        seats.update(("both:1", "both:2"))
                continue
            # The verdict is attributed to the seat named in its
            # own segment — the text since the previous verdict
            # on the same line — so a line that lists verdicts
            # back to back ("Muse: CLEAR、Dot: CLEAR") credits
            # each seat with its own verdict instead of crediting
            # the first seat twice. A label that lists several
            # reviewers before the verdict ("Muse・Dot:
            # CLEAR") speaks for every seat it names; the label
            # is the part of the segment before its first colon.
            # With no seat in the label, fall back to the first
            # seat named anywhere in the segment ("Reviews:
            # Muse ... CLEAR and Dot ... CLEAR").
            seg = _strip_pending_parens(seg)
            label = LABEL_SEP_RE.split(seg, maxsplit=1)[0].lower()
            named = {name for rx, name in SEAT_RES
                     if rx.search(label)}
            if named:
                seats.update(named)
                continue
            low = seg.lower()
            seat = next((name for rx, name in SEAT_RES
                         if rx.search(low)), None)
            if seat:
                seats.add(seat)
    return seats


def section_binds_head(text, head_sha):
    """True when the section targets head_sha.

    Binding mentions are the section's heading line and lines
    that name the SHA as a head: an explicit target-head line
    ("対象 head: ...") or any line where the word "head" precedes
    the SHA ("head `...`", "(head `...`)", "Head: ...", "現行
    head で ..." with the SHA on the same line). A bare SHA
    mention elsewhere in the section (a quoted previous head, a
    diff hash) does not bind.
    """
    for line in text.split("\n"):
        toks = [tok for tok in sha_tokens(line)
                if head_sha.startswith(tok)]
        if not toks:
            continue
        if line.lstrip().startswith("#") \
                or TARGET_HEAD_RE.search(line):
            return True
        for tok in toks:
            if HEAD_WORD_RE.search(line[:line.find(tok)]):
                return True
    return False


def strip_decoration(text):
    """Remove Markdown decoration that can hide a verdict word.

    Emphasis asterisks ("**HOLD**", "*HOLD*") and backquotes
    ("`HOLD`") are stripped, and underscore emphasis around a
    verdict word ("_HOLD_") is unwrapped. Underscores inside an
    identifier (snake_case) are not emphasis and are left alone:
    an underscore that touches a word character on its outer
    side never starts or ends an emphasis span here.
    """
    text = text.replace("**", "").replace("*", "") \
        .replace("`", "")
    text = re.sub(r"(?<![\w])_+(HOLD|CLEAR)_+(?![\w])",
                  r"\1", text)
    text = re.sub(r"(?<![\w])_+(HOLD|CLEAR)(?![\w])",
                  r"\1", text)
    text = re.sub(r"(?<![\w])(HOLD|CLEAR)_+(?![\w])",
                  r"\1", text)
    return text


def _section_has_evidence(text):
    """Whether a section records ready check evidence.

    A satisfaction statement, a seat verdict (CLEAR or its
    approval-equivalent wording), an unresolved HOLD, or a
    ready check line / satisfaction recorded as a non-result
    (a 保留-class status, a sent-back status such as
    再レビュー待ち / 取り消し / pending / NG — on a ready
    check line or a target-head line — or a negated or
    planned 成立) all count as evidence.
    """
    return any(r.search(text) for r in SATISFIED_RES) \
        or "CLEAR" in text \
        or APPROVAL_EQUIV_RE.search(text) \
        or has_unresolved_hold(text) \
        or has_non_affirmative_ready_line(text) \
        or has_non_result_status(text) \
        or has_blocked_satisfaction(text)


# Phrases that point back at a record written elsewhere
# ("ready check は上記", "上記を参照"). A section whose only
# relation to the check is such a pointer holds no record of
# its own.
REFERENCE_MARKERS = ("上記", "参照", "前述", "前節")


def _is_reference_only(text):
    """Whether a section only points back at the record.

    Such a section (e.g. a trailing 状態 section recording
    "ready check は上記", PR #497's shape) binds the head but
    holds no evidence; it must not displace the section that
    records the verdicts. A section that carries evidence is
    never reference-only, however many pointers it also has.
    """
    return any(m in text for m in REFERENCE_MARKERS) \
        and not _section_has_evidence(text)


def parse_ready(body, head_sha, ci):
    """Return (state, detail) for a non-draft PR.

    Only the latest evidence-bearing section targeting the
    current head is evaluated. A cross-reference-only section
    never displaces the record it points at, and neither does
    a section that binds the head but records no verdict at
    all (a 検証 / 変更履歴 section that merely mentions the
    head): displacement is reserved for sections carrying
    evidence, because the vetoes below only ever see the
    selected section, so a state change recorded with no
    judgement vocabulary cannot be honoured either way — and
    the observed no-evidence sections are bookkeeping, not
    state changes. When no section carries evidence, the
    latest head-binding section is used as before.
    Records for older heads are ignored. Markdown
    decoration is stripped before sections are selected, so a
    decorated verdict ("**HOLD**") counts at selection time
    too, not only after. ci is the
    check-runs verdict from ci_status(); ready_gate also requires
    ci == "成功" (fail-closed on unknown/failed/pending CI).
    """
    cur = strip_decoration(current_block(body or ""))
    target = None
    plain = None
    fallback = None
    for text in split_sections(cur):
        if not section_binds_head(text, head_sha):
            continue
        if _is_reference_only(text):
            fallback = text
        elif _section_has_evidence(text):
            target = text
        else:
            plain = text
    if target is None:
        target = plain
    if target is None:
        target = fallback
    if target is None:
        return "review_wait", \
            "判定不能: 現行headを対象とするready checkセクションなし"
    target = scope_section_to_head(target, head_sha)
    if "未成立" in target or "不成立" in target:
        return "review_wait", "レビュー待ち: ready check未成立"
    if has_unresolved_hold(target, head_sha):
        return "review_wait", "レビュー待ち: ready check未成立（未解消のHOLD表記あり）"
    if CLEAR_NEGATION_RE.search(target):
        return "review_wait", "レビュー待ち: ready check未成立（CLEAR否定表記あり）"
    if has_blocked_satisfaction(target):
        return "review_wait", "レビュー待ち: ready check未成立（成立の否定・保留表記あり）"
    if has_non_affirmative_ready_line(target):
        return "review_wait", "レビュー待ち: ready check未成立（保留・未確認等の表記あり）"
    if has_non_result_status(target):
        return "review_wait", "レビュー待ち: ready check未成立（再レビュー待ち等の差し戻し表記あり）"
    seats = clear_seats(target)
    if len(seats) < 2:
        return "review_wait", "レビュー待ち: ready check未成立（CLEAR席不足）"
    # Satisfaction is recorded either by an explicit statement or
    # by the complete record itself (both seats' CLEARs plus a
    # CI-success statement for this head in the same section).
    if not any(r.search(target) for r in SATISFIED_RES) \
            and not has_ci_statement(target):
        return "review_wait", "レビュー待ち: ready check未成立"
    if ci is None:
        return "review_wait", "判定不能: CI不明（現行headのcheck-runsなし）"
    if ci == "失敗":
        return "review_wait", "レビュー待ち: CI失敗"
    if ci != "成功":
        return "review_wait", "レビュー待ち: CI未完了"
    return "ready_gate", f"Ready check成立（head {head_sha[:7]}、CI成功）"


def repo_cards(repo, watch, by_pr, by_issue, titles, now):
    """Build all cards for one repository.

    watch is keyed by (repo, number). Any fetch failure or truncated
    list raises, so the caller aborts the whole run instead of
    writing a partial snapshot.
    """
    # Key matching is case-insensitive (_norm_repo); the repo
    # name on the cards keeps the spelling passed in here.
    watch = _norm_repo_keyed(watch)
    by_pr = _norm_repo_keyed(by_pr)
    by_issue = _norm_repo_keyed(by_issue)
    repo_key = _norm_repo(repo)
    pr_out = gh("pr-list", repo, "--state", "open")
    issue_out = gh("issue-list", repo, "--state", "open")
    if pr_out.get("truncated") or issue_out.get("truncated"):
        # A capped list would silently drop cards; fail and keep the
        # previous snapshot instead of writing a partial one.
        raise RuntimeError(f"{repo}: list results truncated at paging "
                           "cap; refusing to rewrite snapshot")
    prs = pr_out.get("pulls")
    issues = issue_out.get("issues")
    if not isinstance(prs, list) or not isinstance(issues, list) \
            or not all(isinstance(x, dict) for x in prs + issues):
        # A malformed answer (e.g. an empty object where a list
        # belongs) must not read as "zero open items" and rewrite
        # the snapshot empty; fail like a truncated list instead.
        raise RuntimeError(f"{repo}: malformed list response; "
                           "refusing to rewrite snapshot")

    issue_by_num = {i["number"]: i for i in issues}
    cards = []
    drafts = []

    # Resolve Issue<->PR relations globally (within this repository)
    # before building cards.
    # 1) Closes first, across all PRs, before any Refs: a "Closes #n"
    #    must never be stolen by another PR's earlier mention.
    # 2) When several PRs close the same Issue, the owner is chosen by
    #    (open PR first, then lowest PR number) so the choice is
    #    deterministic. (The sync lists open PRs only, so in practice
    #    the lowest number wins; the open-first key keeps the rule
    #    correct if closed PRs are ever listed.)
    # 3) Refs (explicit "Refs #n" only) attach afterwards, to the
    #    lowest-numbered referencing PR, and never override a Closes.
    # 4) Issues attached nowhere become standalone cards below.
    # 5) Ownership above stays exclusive, but Refs display is shared:
    #    every other PR that explicitly Refs the same open Issue also
    #    shows it as a display-only "refs" item (appended after the
    #    card's fields are decided, so it never affects the column,
    #    last_updated_at, stale or waiting of the sharing card).
    pr_by_num = {p["number"]: p for p in prs}
    closes_owner = {}
    for pr in sorted(prs, key=lambda p: p["number"]):
        for n in extract_refs(CLOSES_RE, pr.get("body"), repo):
            if n in issue_by_num:
                cur = closes_owner.get(n)
                if cur is None or (pr_by_num[cur]["state"] != "open"
                                   and pr["state"] == "open"):
                    closes_owner[n] = pr["number"]
    refs_owner = {}
    for pr in sorted(prs, key=lambda p: p["number"]):
        for n in extract_refs(REFS_RE, pr.get("body"), repo):
            if n in issue_by_num and n not in closes_owner \
                    and n != pr["number"] and n not in refs_owner:
                refs_owner[n] = pr["number"]
    attached = set(closes_owner) | set(refs_owner)
    # Shared Refs display: for each open Issue, the PRs other than
    # the primary holder (Closes owner, else Refs owner) that still
    # explicitly Refs it. Those PRs' cards get the Issue appended as
    # a display-only "refs" item (see the PR loop below).
    shared_refs = {}
    for pr in sorted(prs, key=lambda p: p["number"]):
        for n in extract_refs(REFS_RE, pr.get("body"), repo):
            if n not in issue_by_num or n == pr["number"]:
                continue
            holder = closes_owner.get(n) or refs_owner.get(n)
            if holder != pr["number"]:
                shared_refs.setdefault(pr["number"], []).append(n)

    def finish_card(card, items, rep_col):
        # Column, last_updated_at and stale all follow the same
        # representative: the least progressed item (ties go to the
        # oldest updated_at, so the card never looks fresher than its
        # stalest part).
        rep = min(items, key=lambda it: (it["_rank"],
                                         parse_ts(it["updated_at"])))
        card["column"] = rep_col
        card["last_updated_at"] = rep["updated_at"]
        age_seconds = (now - parse_ts(rep["updated_at"])).total_seconds()
        card["stale"] = age_seconds > STALE_DAYS[rep_col] * 86400
        # Management threads: the first watched item (in item order)
        # is primary; any other distinct chat is named in the note.
        seen, primary, others = set(), None, []
        for it in items:
            w = watch.get((repo_key, it["number"]))
            if w and w["chat_id"] not in seen:
                seen.add(w["chat_id"])
                if primary is None:
                    primary = w
                else:
                    others.append(w)
        if primary:
            card["chat_id"] = primary["chat_id"]
            card["chat_title"] = titles.get(primary["chat_id"])
            notes = []
            if primary.get("note"):
                notes.append(primary["note"])
            for w in others:
                name = titles.get(w["chat_id"]) or w["chat_id"]
                notes.append(f"他管理スレッド: {name}")
            if notes:
                card["note"] = " / ".join(notes)
        cards.append(card)

    # PR-anchored cards. Attached issues come from the global
    # Closes/Refs resolution above, not from this PR's body alone.
    for pr in sorted(prs, key=lambda p: p["number"]):
        body = pr.get("body") or ""
        closes = sorted(n for n, owner in closes_owner.items()
                        if owner == pr["number"])
        refs = sorted(n for n, owner in refs_owner.items()
                      if owner == pr["number"])
        ci = ci_status(repo, pr["head_sha"])
        if pr["draft"]:
            col, detail = "in_progress", None
            state_label = "Draft"
        else:
            col, detail = parse_ready(body, pr["head_sha"], ci)
            state_label = "Ready" if col == "ready_gate" else "レビュー待ち"
        items = [{"kind": "pr", "number": pr["number"], "title": pr["title"],
                  "url": pr["url"], "state_label": state_label, "link": None,
                  "ci": ci, "updated_at": pr["updated_at"],
                  "_rank": RANK[col]}]
        title = pr["title"]
        for n in closes + refs:
            iss = issue_by_num[n]
            items.append({"kind": "issue", "number": n,
                          "title": iss["title"], "url": iss["url"],
                          "state_label": "open",
                          "link": "closes" if n in closes else "refs",
                          "ci": None, "updated_at": iss["updated_at"],
                          "_rank": RANK[col]})
            if n in closes and title == pr["title"]:
                title = iss["title"]
        # Assignment sources in priority order: the ledger's PR
        # entry, the ledger's entry for an attached Issue, then
        # the PR body's own declaration lines (fallback only —
        # the ledger is authoritative and wins per field).
        pr_led = by_pr.get((repo_key, pr["number"])) or {}
        issue_led = {}
        task_id = pr_led.get("task_id")
        if not task_id:
            for it in items:
                key = (repo_key, it["number"])
                if it["kind"] == "issue" and key in by_issue \
                        and by_issue[key].get("task_id"):
                    task_id = by_issue[key]["task_id"]
                    issue_led = by_issue[key]
                    break
        body_led = parse_body_assignment(body)
        if not task_id:
            task_id = body_led.get("task_id")
        led = {}
        for src in (body_led, issue_led, pr_led):
            for k in ("task_id", "implementer", "impl_label"):
                if src.get(k):
                    led[k] = src[k]
        led["task_id"] = task_id
        card = {"repo": repo, "task_id": task_id, "title": title,
                "items": items, "chat_id": None, "chat_title": None,
                "note": None, "ready_detail": detail}
        if col == "ready_gate":
            card["waiting_on"], card["waiting_label"] = \
                "user", "最終ゲート（ユーザー判断）"
        elif col == "review_wait":
            # Only trust explicit "<name> レビュー待ち" phrasing in the
            # body; anything weaker stays unknown.
            m = re.search(r"(Dot|Claude|Muse)[^\n]{0,16}レビュー待ち",
                          current_block(body))
            if m:
                code, label = agent_of(m.group(1))
                card["waiting_on"] = code or "unknown"
                card["waiting_label"] = f"レビュー待ち: {label}"
            else:
                card["waiting_on"] = "unknown"
                card["waiting_label"] = "レビュー待ち（担当不明）"
        else:  # in_progress (Draft)
            code = led.get("implementer")
            label = led.get("impl_label")
            if code:
                card["waiting_on"] = code
                card["waiting_label"] = f"実装中: {label}"
            else:
                card["waiting_on"] = "unknown"
                card["waiting_label"] = "実装中（担当不明）"
        drafts.append({"card": card, "items": items, "col": col,
                       "shared": sorted(shared_refs.get(pr["number"], []))})

    # Issue-anchored cards for the rest.
    for iss in sorted(issues, key=lambda i: i["number"]):
        if iss["number"] in attached:
            continue
        led = by_issue.get((repo_key, iss["number"])) or {}
        col = "in_progress" if led.get("task_id") else "not_started"
        items = [{"kind": "issue", "number": iss["number"],
                  "title": iss["title"], "url": iss["url"],
                  "state_label": "open", "link": None, "ci": None,
                  "updated_at": iss["updated_at"], "_rank": RANK[col]}]
        card = {"repo": repo, "task_id": led.get("task_id"),
                "title": iss["title"], "items": items, "chat_id": None,
                "chat_title": None, "note": None, "ready_detail": None}
        if led.get("implementer"):
            card["waiting_on"] = led["implementer"]
            card["waiting_label"] = f"担当: {led.get('impl_label')}"
        else:
            card["waiting_on"] = "unknown"
            card["waiting_label"] = "未着手" if col == "not_started" else "担当不明"
        drafts.append({"card": card, "items": items, "col": col,
                       "shared": []})

    # The board's unit is the task: drafts that share a task_id are
    # merged into one card. Items are combined (deduplicated), and
    # the title, waiting and ready_detail follow the least
    # progressed draft, whose column the merged card takes, so one
    # task never shows as two cards at different stages (nor counts
    # twice in the summary).
    finals, by_task = [], {}
    for d in drafts:
        task_id = d["card"]["task_id"]
        if not task_id:
            finals.append(d)
            continue
        base = by_task.get(task_id)
        if base is None:
            by_task[task_id] = d
            finals.append(d)
            continue
        have = {(i["kind"], i["number"]) for i in base["items"]}
        for it in d["items"]:
            if (it["kind"], it["number"]) not in have:
                base["items"].append(it)
                have.add((it["kind"], it["number"]))
        base["shared"] = sorted(set(base["shared"]) | set(d["shared"]))
        if RANK[d["col"]] < RANK[base["col"]]:
            base["col"] = d["col"]
            base["card"]["title"] = d["card"]["title"]
            base["card"]["waiting_on"] = d["card"]["waiting_on"]
            base["card"]["waiting_label"] = d["card"]["waiting_label"]
            base["card"]["ready_detail"] = d["card"]["ready_detail"]
    for d in finals:
        card, items, col = d["card"], d["items"], d["col"]
        finish_card(card, items, col)
        # Shared Refs chips (display only). Appended after
        # finish_card so they cannot affect the representative item:
        # column, last_updated_at, stale, waiting and the management
        # chat are all decided by the primary items alone.
        primary = {i["number"] for i in items if i["kind"] == "issue"}
        for n in d["shared"]:
            if n in primary:
                continue
            iss = issue_by_num[n]
            items.append({"kind": "issue", "number": n,
                          "title": iss["title"], "url": iss["url"],
                          "state_label": "open", "link": "refs",
                          "ci": None, "updated_at": iss["updated_at"],
                          "_rank": RANK[col], "_shared": True})

    for card in cards:
        # Primary items keep their usual order (PR first, then by
        # number); shared Refs chips stay at the end of the list.
        card["items"].sort(key=lambda it: (it.get("_shared", False),
                                           it["kind"] != "pr",
                                           it["number"]))
        for it in card["items"]:
            it.pop("updated_at", None)
            it.pop("_rank", None)
            it.pop("_shared", None)
    return cards


def main():
    configure()
    now = datetime.now(JST)
    watch = {}
    with open(WATCH_JSON, encoding="utf-8") as f:
        for w in json.load(f)["watches"]:
            watch[(_norm_repo(w["repo"]), w["number"])] = w
    with open(LEDGER_MD, encoding="utf-8") as f:
        by_pr, by_issue = parse_ledger(f.read(), LEDGER_REPO)
    titles = {}
    if os.path.exists(TITLES_JSON):
        with open(TITLES_JSON, encoding="utf-8") as f:
            titles = json.load(f)

    # Fetch and build per repository. Any failure raises before the
    # snapshot is touched, so a partial multi-repo snapshot is never
    # written. The delegation ledger maps are keyed by (repo,
    # number), so they are safe to apply to every repository: an
    # entry only ever lands on the repository it was written for.
    cards = []
    for repo in REPOS:
        cards.extend(repo_cards(repo, watch, by_pr, by_issue,
                                titles, now))

    by_repo = {}
    for repo in REPOS:
        by_repo[repo] = sum(1 for c in cards if c["repo"] == repo)
    snapshot = {
        "generated_at": now.isoformat(timespec="seconds"),
        "repo": ", ".join(REPOS),
        "cards": cards,
        "summary": {
            "total": len(cards),
            "user_waiting": sum(1 for c in cards if c["waiting_on"] == "user"),
            "stale": sum(1 for c in cards if c["stale"]),
            "by_repo": by_repo,
        },
    }
    if os.path.exists(SNAPSHOT):
        with open(SNAPSHOT, encoding="utf-8") as f:
            old = json.load(f)
        old_cmp = {k: v for k, v in old.items() if k != "generated_at"}
        new_cmp = {k: v for k, v in snapshot.items() if k != "generated_at"}
        if old_cmp == new_cmp:
            print("no change; snapshot left as-is")
            return
    out_dir = os.path.dirname(os.path.abspath(SNAPSHOT))
    fd, tmp = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=1)
    os.replace(tmp, SNAPSHOT)
    print(f"snapshot written: {snapshot['summary']}")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - report and keep old snapshot
        print(f"sync failed: {e}", file=sys.stderr)
        sys.exit(1)

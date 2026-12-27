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
  --ledger-repo REPO   repository the delegation ledger covers
                       (env GH_DASHBOARD_LEDGER_REPO;
                        default: the9ball/.dotfiles). Ledger entries
                       are keyed by bare number, so they are applied
                       to this repository only; other repositories
                       never receive ledger task_id / implementer
                       assignments for same-numbered issues/PRs.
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
                        default: DEFAULT_REPOS below)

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
  heading lines, and only the latest section that targets the
  current head is evaluated. A section targets a head when the SHA
  (a shortened prefix is enough) appears on the section's heading
  line or on an explicit target-head line ("対象 head: ...").
  CLEARs and HOLDs recorded in sections for older heads belong to
  superseded review rounds and are ignored. When no section
  targets the current head, the check is undecidable and fails
  closed to review_wait.
- Inside the target section, only lines that belong to the
  current head are evidence: a line citing a different head SHA
  (quoted records of a superseded round) is dropped, except the
  heading and target-head lines that bind the section.
  Satisfaction requires all of: a satisfied statement ("Ready
  check: 成立", "Ready判定: PASS", "Ready check satisfied",
  "Ready check: PASS", or a prose "ready check ... 成立"
  sentence), "CLEAR" verdicts from at least two distinct review
  seats (the seats are the two required lineages, Claude and
  Dot; auxiliary reviews that the operation does not count as
  seats, such as a Gemini sub-review, never count; two CLEARs
  attributed to the same seat count once; Codex and Dot are one
  seat, being the same model lineage; a "両席" line counts as
  two), no "未成立", no negated CLEAR, and
  no unresolved HOLD verdict. (Scenario labels such as "〜時HOLD"
  / "懸念HOLD" in tabletop descriptions are not verdicts and do
  not veto.)
- Planned or pending wording is not a result: a satisfied
  statement followed by 予定/見込み does not count, a "CLEAR"
  followed by 待ち/予定/見込み/予 does not count as a seat, and a
  HOLD verdict is recognised with a 、/。/待ち continuation as
  well ("HOLD、修正待ち" vetoes).
- CI is never read from the body. It comes from the API helper's
  read-only `checks` command (check-runs of the current head SHA).
  CI success requires required check names configured for the
  repository (--required-checks): a head whose check-runs do not
  include all of them is CI unknown, and a repository with no
  configured names is always CI unknown, because an unrelated
  successful run cannot be told apart from the repository's own
  jobs. When CI is certifiable, success additionally requires
  every run completed with conclusion "success". CI unknown fails
  closed to review_wait.
"""
import argparse, json, os, re, subprocess, sys, tempfile
from datetime import datetime, timedelta, timezone

DEFAULT_REPOS = [
    "the9ball/.dotfiles",
    "the9ball/investment-profit-space",
    "the9ball/DesktopCommanderContainer",
    "the9ball/github-poster-mcp",
]
JST = timezone(timedelta(hours=9))
RANK = {"not_started": 0, "in_progress": 1, "review_wait": 2, "ready_gate": 3}
STALE_DAYS = {"review_wait": 14, "ready_gate": 14,
              "not_started": 30, "in_progress": 30}

# Runtime configuration, filled in by configure() from arguments /
# environment. Nothing machine-specific is baked in as a default.
GH_API = None
WATCH_JSON = None
LEDGER_MD = None
LEDGER_REPO = "the9ball/.dotfiles"
REQUIRED_CHECKS = {}
TITLES_JSON = None
SNAPSHOT = None
REPOS = list(DEFAULT_REPOS)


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
                   help="comma-separated target repositories")
    p.add_argument("--ledger-repo",
                   default=os.environ.get("GH_DASHBOARD_LEDGER_REPO",
                                          "the9ball/.dotfiles"),
                   help="repository the delegation ledger covers; its "
                        "entries are applied to this repository only")
    p.add_argument("--required-checks",
                   default=os.environ.get("GH_DASHBOARD_REQUIRED_CHECKS"),
                   help="required CI checks per repository, as "
                        "\"owner/repo=name1,name2;owner2/repo2=name3\"")
    a = p.parse_args(argv)
    missing = [name for name, value in
               (("--gh-api", a.gh_api), ("--watch-json", a.watch_json),
                ("--ledger-md", a.ledger_md)) if not value]
    if missing:
        raise RuntimeError("missing required configuration: "
                           + ", ".join(missing))
    global GH_API, WATCH_JSON, LEDGER_MD, LEDGER_REPO, REQUIRED_CHECKS
    global TITLES_JSON, SNAPSHOT, REPOS
    GH_API = a.gh_api
    WATCH_JSON = a.watch_json
    LEDGER_MD = a.ledger_md
    LEDGER_REPO = a.ledger_repo
    SNAPSHOT = a.snapshot
    TITLES_JSON = a.titles_json or os.path.join(
        os.path.dirname(os.path.abspath(a.snapshot)), "chat_titles.json")
    # A value with no valid repository name (e.g. "," or " ") falls
    # back to the defaults instead of targeting nothing: an empty
    # target set would rewrite the snapshot with zero cards.
    parsed = [r.strip() for r in a.repos.split(",") if r.strip()] \
        if a.repos else []
    REPOS = parsed or list(DEFAULT_REPOS)
    REQUIRED_CHECKS = {}
    for entry in (a.required_checks or "").split(";"):
        repo, sep, names = entry.partition("=")
        if sep and repo.strip():
            REQUIRED_CHECKS[repo.strip()] = {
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


def parse_ledger(text):
    """Return (by_pr, by_issue): number -> {task_id, implementer, impl_label}."""
    by_pr, by_issue = {}, {}
    for m in re.finditer(
            r"^\|\s*#(\d+)\s*\|\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|",
            text, re.M):
        num = int(m.group(1))
        task = m.group(2).strip()
        if task.startswith(("（", "(")):
            task = None
        code, label = agent_of(m.group(3))
        by_pr[num] = {"task_id": task, "implementer": code, "impl_label": label}
    # Sections: "## <task_id or title>" with 対象/担当 bullets.
    for m in re.finditer(r"^## (.+)$", text, re.M):
        heading = m.group(1).strip()
        start = m.end()
        nxt = text.find("\n## ", start)
        section = text[start:nxt if nxt >= 0 else len(text)]
        task = heading if re.fullmatch(r"[A-Z][A-Z0-9]+-[A-Z0-9-]+", heading) else None
        impl_m = re.search(r"^-\s*担当:\s*(.+)$", section, re.M)
        code, label = agent_of(impl_m.group(1)) if impl_m else (None, None)
        for im in re.finditer(r"Issue #(\d+)", section):
            by_issue.setdefault(int(im.group(1)), {
                "task_id": task, "implementer": code, "impl_label": label})
    return by_pr, by_issue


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


def extract_refs(regex, body, repo):
    """Issue numbers referenced in body that belong to repo itself."""
    out = set()
    for prefix, num in regex.findall(body or ""):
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


def ci_status(repo, head_sha):
    """CI for a head SHA from check-runs (never from body text).

    Returns "成功" only when the repository has required check
    names configured (--required-checks), every required name has
    reported, and every check run is completed with conclusion
    "success"; "失敗" on a failure-class conclusion; "未完了" when
    runs exist but are not all completed/successful; None when CI
    cannot be certified (no required checks configured for the
    repository, a required check has not reported, or there are no
    check-runs at all). Without configured names there is no way to
    tell a repository's own jobs from an unrelated successful run,
    so an unconfigured repository is unknown, never "成功".
    """
    key = (repo, head_sha)
    if key in _checks_cache:
        return _checks_cache[key]
    runs = gh("checks", repo, head_sha)["check_runs"]
    required = REQUIRED_CHECKS.get(repo) or set()
    if not required:
        result = None
    elif not required.issubset(
            {r.get("name") for r in runs}):
        # A required job has not reported for this head: whatever
        # else succeeded cannot stand in for it, so CI is unknown.
        result = None
    elif not runs:
        result = None
    elif all(r.get("status") == "completed"
             and r.get("conclusion") == "success" for r in runs):
        result = "成功"
    elif any(r.get("conclusion") in CI_FAIL_CONCLUSIONS for r in runs):
        result = "失敗"
    else:
        result = "未完了"
    _checks_cache[key] = result
    return result


# A HOLD verdict as recorded for a review seat ("Muse HOLD P2x4",
# "HOLD（...）", "結果はHOLDでした", "HOLD、修正待ち"). Scenario
# labels in tabletop descriptions ("変更時HOLD", "懸念HOLD",
# "不成立時HOLD") are compound nouns ending in HOLD, not verdicts,
# and must not veto: PR #502's region only mentions HOLD in that
# descriptive form.
HOLD_VERDICT_RE = re.compile(
    r"(?:^|[\s:：・、。(（はが])HOLD\s*"
    r"(?:[（(]|P\d|×|でした|です|相当|のみ|、|。|待ち|—|-|$)", re.M)


def has_unresolved_hold(region):
    return bool(HOLD_VERDICT_RE.search(region))


# A satisfied statement must be a result, not a plan: 成立/PASS
# immediately followed by 予定/見込み ("成立予定") does not count.
SATISFIED_RES = [
    re.compile(r"Ready check[:：]?\s*成立(?![予見])"),
    re.compile(r"Ready判定[:：]?\s*PASS(?![予見])"),
    re.compile(r"[Rr]eady check satisfied"),
    re.compile(r"[Rr]eady check[:：]?\s*PASS(?![予見])"),
    # Prose form: "ready check: 両席が現行 head で CLEAR し、CI も
    # success のため成立" (statement and 成立 in one sentence).
    re.compile(r"[Rr]eady check[^\n]{0,80}(?<!未)成立(?![予見])"),
]
# A seat result counts only as a verdict: "CLEAR待ち" (waiting for
# a review) and "CLEAR予定" (planned) mention CLEAR without being
# one, so a plain substring count overcounts seats.
CLEAR_VERDICT_RE = re.compile(r"CLEAR(?![待ち予見込])")
# A negated CLEAR ("CLEARではない", "not CLEAR", "CLEARなし",
# "CLEARとは言えない") is a statement that the seat has not
# cleared; it vetoes like a HOLD.
CLEAR_NEGATION_RE = re.compile(
    r"CLEAR\s*(?:では|じゃ|で)?\s*(?:ない|ありません)"
    r"|CLEAR\s*(?:とは|と)?\s*(?:言えない|いえない)"
    r"|CLEAR\s*なし|(?<![A-Za-z])not\s+CLEAR", re.I)
TARGET_HEAD_RE = re.compile(r"対象[^\n]{0,12}head|head\s*[:：]", re.I)
SHA_TOKEN_RE = re.compile(r"(?<![0-9a-f])([0-9a-f]{7,40})(?![0-9a-f])")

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
# phrase before the CLEAR, the phrase counts as both seats only
# if that text is pure punctuation; otherwise the verdict
# covers just the seats the intervening text names ("両席とも
# Muse のみ CLEAR" is one seat, "両席とも Muse・Dot CLEAR"
# names both, "両席とも一方 CLEAR" names none).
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


def scope_section_to_head(text, head_sha):
    """Drop lines that cite a different head SHA.

    A section bound to the current head can still quote records of
    a superseded round (e.g. "前 head `abc...` では両席 CLEAR").
    Such lines are not evidence for the current head. Heading lines
    and target-head lines are kept: they bind the section and carry
    no verdicts.
    """
    kept = []
    for line in text.split("\n"):
        foreign = [tok for tok in SHA_TOKEN_RE.findall(line)
                   if not head_sha.startswith(tok)]
        if not foreign:
            kept.append(line)
            continue
        if line.lstrip().startswith("#"):
            kept.append(line)
            continue
        # A target-head declaration line carries no verdicts; a
        # verdict line that cites a foreign head is that head's
        # evidence, not this one's.
        if TARGET_HEAD_RE.search(line) and "CLEAR" not in line \
                and not has_unresolved_hold(line) \
                and not any(r.search(line) for r in SATISFIED_RES):
            kept.append(line)
    return "\n".join(kept)


def clear_seats(region):
    """Distinct review seats with a CLEAR verdict in the region."""
    seats = set()
    for line in region.split("\n"):
        for m in CLEAR_VERDICT_RE.finditer(line):
            prefix = line[:m.start()]
            both = BOTH_SEATS_RE.search(prefix)
            if both:
                tail = prefix[both.end():]
                if BOTH_TAIL_CLEAN_RE.fullmatch(tail):
                    seats.update(("both:1", "both:2"))
                else:
                    low_tail = tail.lower()
                    seats.update(
                        name for rx, name in SEAT_RES
                        if rx.search(low_tail))
                continue
            low = prefix.lower()
            seat = next((name for rx, name in SEAT_RES
                         if rx.search(low)), None)
            if seat:
                seats.add(seat)
    return seats


def section_binds_head(text, head_sha):
    """True when the section targets head_sha.

    Binding mentions are only the section's heading line and
    explicit target-head lines. SHA mentions elsewhere in the
    section (previous heads, diff hashes) do not bind.
    """
    for line in text.split("\n"):
        if line.lstrip().startswith("#") or TARGET_HEAD_RE.search(line):
            if any(head_sha.startswith(tok)
                   for tok in SHA_TOKEN_RE.findall(line)):
                return True
    return False


def parse_ready(body, head_sha, ci):
    """Return (state, detail) for a non-draft PR.

    Only the latest section targeting the current head is
    evaluated; records for older heads are ignored. ci is the
    check-runs verdict from ci_status(); ready_gate also requires
    ci == "成功" (fail-closed on unknown/failed/pending CI).
    """
    cur = current_block(body or "")
    target = None
    for text in split_sections(cur):
        if not section_binds_head(text, head_sha):
            continue
        if "ready check" in text.lower() \
                or any(r.search(text) for r in SATISFIED_RES) \
                or "CLEAR" in text or has_unresolved_hold(text):
            target = text
    if target is None:
        return "review_wait", \
            "判定不能: 現行headを対象とするready checkセクションなし"
    target = scope_section_to_head(target, head_sha)
    if "未成立" in target:
        return "review_wait", "レビュー待ち: ready check未成立"
    if has_unresolved_hold(target):
        return "review_wait", "レビュー待ち: ready check未成立（未解消のHOLD表記あり）"
    if CLEAR_NEGATION_RE.search(target):
        return "review_wait", "レビュー待ち: ready check未成立（CLEAR否定表記あり）"
    if not any(r.search(target) for r in SATISFIED_RES):
        return "review_wait", "レビュー待ち: ready check未成立"
    if len(clear_seats(target)) < 2:
        return "review_wait", "レビュー待ち: ready check未成立（CLEAR席不足）"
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
    pr_out = gh("pr-list", repo, "--state", "open")
    issue_out = gh("issue-list", repo, "--state", "open")
    if pr_out.get("truncated") or issue_out.get("truncated"):
        # A capped list would silently drop cards; fail and keep the
        # previous snapshot instead of writing a partial one.
        raise RuntimeError(f"{repo}: list results truncated at paging "
                           "cap; refusing to rewrite snapshot")
    prs = pr_out["pulls"]
    issues = issue_out["issues"]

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
            w = watch.get((repo, it["number"]))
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
        led = by_pr.get(pr["number"]) or {}
        task_id = led.get("task_id")
        if not task_id:
            for it in items:
                if it["kind"] == "issue" and it["number"] in by_issue \
                        and by_issue[it["number"]].get("task_id"):
                    task_id = by_issue[it["number"]]["task_id"]
                    led = by_issue[it["number"]]
                    break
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
        led = by_issue.get(iss["number"]) or {}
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
            watch[(w["repo"], w["number"])] = w
    with open(LEDGER_MD, encoding="utf-8") as f:
        by_pr, by_issue = parse_ledger(f.read())
    titles = {}
    if os.path.exists(TITLES_JSON):
        with open(TITLES_JSON, encoding="utf-8") as f:
            titles = json.load(f)

    # Fetch and build per repository. Any failure raises before the
    # snapshot is touched, so a partial multi-repo snapshot is never
    # written. The delegation ledger is applied to its own repository
    # only: its keys are bare numbers, so applying it elsewhere would
    # misassign task_id and implementer to same-numbered issues/PRs
    # of other repositories.
    cards = []
    for repo in REPOS:
        if repo == LEDGER_REPO:
            cards.extend(repo_cards(repo, watch, by_pr, by_issue,
                                    titles, now))
        else:
            cards.extend(repo_cards(repo, watch, {}, {}, titles, now))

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

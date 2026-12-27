"""Unit tests for sync_dashboard.py with dummy data only.

The GitHub API helper is replaced by an in-memory stub, so the
tests never touch the network, real ledgers or a real snapshot.
Run from this directory:

    python3 -m unittest discover -s . -p "test_*.py"
"""
import io, json, os, sys, tempfile, unittest
from contextlib import redirect_stdout
from datetime import datetime

import sync_dashboard as sd

REPO = "example/widgets"
HEAD_A = "aaaaaaa1111111" + "0" * 26
HEAD_B = "bbbbbbb2222222" + "0" * 26
HEAD_C = "ccccccc3333333" + "0" * 26


def body_a(head=HEAD_A):
    return ("## レビュー記録\n"
            f"- 対象 head: `{head}`\n"
            "- Muse 独立レビュー: CLEAR（必須指摘なし）\n"
            "- Dot 独立レビュー: CLEAR\n"
            "- ready check: 成立\n")


class ParseReadyTest(unittest.TestCase):
    def test_satisfied_single_section(self):
        state, _ = sd.parse_ready(body_a(), HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_old_head_hold_does_not_veto(self):
        # Several review rounds side by side (the PR #520 shape):
        # the HOLD belongs to the older head's section only.
        body = ("## レビュー記録（初回）\n"
                f"- 対象 head: `{HEAD_B}`\n"
                f"- Dot 独立詳細レビュー: HOLD（P2 × 1、対象 head {HEAD_B}）\n"
                "## レビュー記録（再レビュー）\n"
                + body_a(HEAD_C))
        state, detail = sd.parse_ready(body, HEAD_C, "成功")
        self.assertEqual(state, "ready_gate")
        self.assertIn("成立", detail)

    def test_current_head_hold_vetoes(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Claude Code レビュー: CLEAR\n"
                "- Dot 独立レビュー: HOLD でした\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_not_satisfied_vetoes(self):
        body = body_a().replace("ready check: 成立", "ready check: 未成立")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_no_section_binds_current_head(self):
        state, detail = sd.parse_ready(body_a(HEAD_B), HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        self.assertIn("判定不能", detail)

    def test_historical_block_is_ignored(self):
        state, _ = sd.parse_ready("# HISTORICAL\n" + body_a(), HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_scenario_hold_label_is_not_a_verdict(self):
        body = body_a() + "- 机上確認: 変更時HOLD になる条件を洗い出した\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_single_clear_is_not_enough(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_ci_gates_ready(self):
        for ci in (None, "失敗", "未完了"):
            state, _ = sd.parse_ready(body_a(), HEAD_A, ci)
            self.assertEqual(state, "review_wait", f"ci={ci}")

    def test_clear_waiting_is_not_a_seat(self):
        # "CLEAR待ち" mentions CLEAR without being a seat result;
        # counting raw substrings would invent the second seat.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: 2席目のCLEAR待ち\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_hold_with_comma_continuation_vetoes(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Claude レビュー: CLEAR\n"
                "- Dot 独立レビュー: HOLD、修正待ち\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_planned_results_do_not_count(self):
        # 成立予定 / CLEAR予定 are plans, not results.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR予定\n"
                "- Dot 独立レビュー: CLEAR予定\n"
                "- ready check: 成立予定\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_same_seat_clear_twice_is_not_two_seats(self):
        # Two CLEAR verdicts attributed to the same seat (Muse and
        # Claude are one seat) must not satisfy the two-seat rule.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Claude レビュー: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_negated_clear_vetoes(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEARではない\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_old_head_clear_lines_do_not_count(self):
        # The section targets the current head, but both CLEAR
        # verdicts are quoted records for an older head.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                f"- Muse 独立レビュー: CLEAR（対象 head {HEAD_B}）\n"
                f"- Dot 独立レビュー: CLEAR（対象 head {HEAD_B}）\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_current_head_clear_lines_count(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                f"- Muse 独立レビュー: CLEAR（対象 head {HEAD_A}）\n"
                f"- Dot 独立レビュー: CLEAR（対象 head {HEAD_A}）\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_both_seats_line_counts_as_two(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 両席: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_unrecognised_labels_are_not_seats(self):
        # CLEAR lines whose labels name no known reviewer must not
        # invent seats, however their wording differs.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 1回目: CLEAR\n"
                "- 2回目: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_codex_and_dot_are_one_seat(self):
        # Same model lineage: Codex + Dot is one seat, not two.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Codex レビュー: CLEAR\n"
                "- Dot レビュー: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_auxiliary_review_is_not_a_seat(self):
        # A Gemini sub-review is explicitly not a seat in this
        # operation; pairing it with either required seat must
        # not satisfy the two-seat rule.
        for other in ("Muse 独立レビュー", "Dot 独立レビュー"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    f"- {other}: CLEAR\n"
                    "- Gemini サブレビュー: CLEAR\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", other)

    def test_clear_toha_ienai_vetoes(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEARとは言えない\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_second_seat_label_alone_is_not_both_seats(self):
        # "第2席" / "2席目" name one seat; a single such CLEAR line
        # must not count as both seats.
        for label in ("第2席", "2席目"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    f"- {label}: CLEAR\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", label)

    def test_partial_both_seats_phrase_is_not_both(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 両席のうち Muse 1席のみ: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_both_seats_tomo_counts_as_two(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 両席とも: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_qualified_both_seats_phrase_is_not_both(self):
        # A both-seats phrase qualified before the verdict (one
        # seat named, "のみ", unfinished) clears that one seat
        # only, never both.
        for line in ("- 両席とも Muse のみ CLEAR",
                     "- 両席: Muse のみ CLEAR",
                     "- 両席とも未了だが Muse: CLEAR"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_both_seats_tail_must_be_clean_or_name_both(self):
        # Any non-punctuation text between the both-seats phrase
        # and the CLEAR takes the phrase out of the both-seats
        # shortcut; the verdict then covers only the seats the
        # intervening text names (none, one, or both).
        for line in ("- 両席とも一方 CLEAR",
                     "- 両席とも片席 CLEAR",
                     "- 両席とも一部 CLEAR"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 両席とも Muse・Dot CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_keyword_substring_labels_are_not_seats(self):
        # A label that merely contains a keyword inside a longer
        # word ("endothelial", "Dotfiles") is not that reviewer.
        for label in ("endothelial check", "Dotfiles作業の確認"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"- {label}: CLEAR\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", label)


class CiStatusTest(unittest.TestCase):
    def setUp(self):
        sd._checks_cache.clear()
        self.runs = []
        self.orig_gh = sd.gh
        sd.gh = lambda *a: {"status": 200, "check_runs": self.runs}
        self.saved_required = sd.REQUIRED_CHECKS
        sd.REQUIRED_CHECKS = {REPO: {"ci-required"}}

    def tearDown(self):
        sd.gh = self.orig_gh
        sd.REQUIRED_CHECKS = self.saved_required
        sd._checks_cache.clear()

    def mk_run(self, name, status="completed", conclusion="success"):
        return {"name": name, "status": status,
                "conclusion": conclusion}

    def test_all_success(self):
        self.runs = [self.mk_run("ci-required"), self.mk_run("extra"),
                     self.mk_run("extra-2")]
        self.assertEqual(sd.ci_status(REPO, HEAD_A), "成功")

    def test_no_runs_is_unknown(self):
        self.runs = []
        self.assertIsNone(sd.ci_status(REPO, HEAD_A))

    def test_failure_conclusion(self):
        self.runs = [self.mk_run("ci-required"),
                     self.mk_run("extra", conclusion="failure")]
        self.assertEqual(sd.ci_status(REPO, HEAD_A), "失敗")

    def test_pending_is_incomplete(self):
        self.runs = [self.mk_run("ci-required", status="in_progress",
                              conclusion=None)]
        self.assertEqual(sd.ci_status(REPO, HEAD_A), "未完了")

    def test_unconfigured_repo_is_unknown(self):
        # With no required checks configured for the repository,
        # even an all-success run list cannot certify CI: an
        # unrelated successful run is indistinguishable from the
        # repository's own jobs.
        sd.REQUIRED_CHECKS = {}
        self.runs = [self.mk_run("unrelated")]
        self.assertIsNone(sd.ci_status(REPO, HEAD_A))
        sd._checks_cache.clear()
        self.runs = [self.mk_run("ci-required"), self.mk_run("extra")]
        self.assertIsNone(sd.ci_status(REPO, HEAD_A))

    def test_required_checks_missing_is_unknown(self):
        saved = sd.REQUIRED_CHECKS
        sd.REQUIRED_CHECKS = {REPO: {"ci-required", "syntax-and-secrets"}}
        try:
            # One unrelated success must not stand in for the
            # required jobs that have not reported.
            self.runs = [{"name": "unrelated", "status": "completed",
                          "conclusion": "success"}]
            self.assertIsNone(sd.ci_status(REPO, HEAD_A))
            sd._checks_cache.clear()
            self.runs = [{"name": n, "status": "completed",
                          "conclusion": "success"}
                         for n in ("ci-required", "syntax-and-secrets",
                                   "extra")]
            self.assertEqual(sd.ci_status(REPO, HEAD_A), "成功")
        finally:
            sd.REQUIRED_CHECKS = saved


class ExtractRefsTest(unittest.TestCase):
    def test_closes_same_repo(self):
        self.assertEqual(
            sd.extract_refs(sd.CLOSES_RE, "Closes #12", REPO), {12})

    def test_closes_other_repo_dropped(self):
        self.assertEqual(
            sd.extract_refs(sd.CLOSES_RE, "Closes other/repo#12", REPO),
            set())
        self.assertEqual(
            sd.extract_refs(sd.CLOSES_RE, "Closes example/widgets#12", REPO),
            {12})

    def test_closes_keyword_variants(self):
        self.assertEqual(
            sd.extract_refs(sd.CLOSES_RE, "Fixed: #3 and resolved #4", REPO),
            {3, 4})

    def test_refs_require_explicit_keyword(self):
        self.assertEqual(sd.extract_refs(sd.REFS_RE, "Refs #5", REPO), {5})
        self.assertEqual(sd.extract_refs(sd.REFS_RE, "Ref: #6", REPO), {6})
        self.assertEqual(
            sd.extract_refs(sd.REFS_RE, "discussed in #7", REPO), set())

    def test_refs_other_repo_dropped(self):
        self.assertEqual(
            sd.extract_refs(sd.REFS_RE, "Refs other/repo#8", REPO), set())


class ParseLedgerTest(unittest.TestCase):
    def test_table_row(self):
        by_pr, _ = sd.parse_ledger(
            "| #42 | TASK-EXAMPLE-1 | Dot | ユーザー | 進行中 |\n")
        self.assertEqual(by_pr[42]["task_id"], "TASK-EXAMPLE-1")
        self.assertEqual(by_pr[42]["implementer"], "dot")

    def test_section(self):
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-2\n- 担当: Claude\n- 対象: Issue #77 と Issue #78\n")
        self.assertEqual(by_issue[77]["task_id"], "TASK-EXAMPLE-2")
        self.assertEqual(by_issue[78]["implementer"], "claude")


def make_pr(number, body="", draft=False, head=HEAD_A, updated="2026-01-01T00:00:00Z"):
    return {"number": number, "title": f"PR {number}",
            "url": f"https://github.com/{REPO}/pull/{number}",
            "body": body, "draft": draft, "head_sha": head,
            "updated_at": updated, "state": "open"}


def make_issue(number, updated="2026-01-01T00:00:00Z"):
    return {"number": number, "title": f"Issue {number}",
            "url": f"https://github.com/{REPO}/issues/{number}",
            "updated_at": updated}


class RepoCardsTest(unittest.TestCase):
    def setUp(self):
        sd._checks_cache.clear()
        self.prs = []
        self.issues = []
        self.truncated = False
        self.orig_gh = sd.gh

        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": self.prs,
                        "truncated": self.truncated}
            if args[0] == "issue-list":
                return {"status": 200, "issues": self.issues,
                        "truncated": self.truncated}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"name": "ci-required", "status": "completed",
                     "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        self.saved_required = sd.REQUIRED_CHECKS
        sd.REQUIRED_CHECKS = {REPO: {"ci-required"}}
        self.now = datetime(2026, 1, 2, tzinfo=sd.JST)

    def tearDown(self):
        sd.gh = self.orig_gh
        sd.REQUIRED_CHECKS = self.saved_required
        sd._checks_cache.clear()

    def build(self):
        return sd.repo_cards(REPO, {}, {}, {}, {}, self.now)

    def card_of_pr(self, cards, number):
        for c in cards:
            if any(i["kind"] == "pr" and i["number"] == number
                   for i in c["items"]):
                return c
        return None

    def test_closes_and_shared_refs(self):
        self.issues = [make_issue(1), make_issue(2), make_issue(3)]
        self.prs = [
            make_pr(10, body="Closes #1\n" + body_a()),
            make_pr(11, body="Refs #1\nRefs #2"),
            make_pr(12, body="Refs #2"),
        ]
        cards = self.build()
        # 3 PR cards + 1 standalone issue card (#3).
        self.assertEqual(len(cards), 4)

        c10 = self.card_of_pr(cards, 10)
        links = {i["number"]: i["link"] for i in c10["items"]
                 if i["kind"] == "issue"}
        self.assertEqual(links, {1: "closes"})
        self.assertEqual(c10["column"], "ready_gate")
        self.assertEqual(c10["waiting_on"], "user")

        # #1 is primarily on PR #10 (Closes) and shared onto PR #11;
        # #2 is primarily on PR #11 (lowest Refs) and shared onto #12.
        c11 = self.card_of_pr(cards, 11)
        links11 = {i["number"]: i["link"] for i in c11["items"]
                   if i["kind"] == "issue"}
        self.assertEqual(links11, {1: "refs", 2: "refs"})
        c12 = self.card_of_pr(cards, 12)
        links12 = {i["number"]: i["link"] for i in c12["items"]
                   if i["kind"] == "issue"}
        self.assertEqual(links12, {2: "refs"})

        standalone = [c for c in cards
                      if any(i["kind"] == "issue" and i["number"] == 3
                             for i in c["items"])
                      and not any(i["kind"] == "pr" for i in c["items"])]
        self.assertEqual(len(standalone), 1)
        self.assertEqual(standalone[0]["column"], "not_started")
        self.assertIsNone(standalone[0]["task_id"])

    def test_shared_chip_does_not_change_card_fields(self):
        # The shared Issue is much fresher than the PR; the card's
        # last_updated_at must still follow the PR alone.
        self.issues = [make_issue(1, updated="2026-01-01T23:00:00Z")]
        self.prs = [
            make_pr(10, body="Closes #1"),
            make_pr(11, body="Refs #1", updated="2026-01-01T01:00:00Z"),
        ]
        cards = self.build()
        c11 = self.card_of_pr(cards, 11)
        self.assertEqual(c11["last_updated_at"], "2026-01-01T01:00:00Z")

    def test_draft_pr_is_in_progress(self):
        self.prs = [make_pr(20, draft=True)]
        cards = self.build()
        self.assertEqual(cards[0]["column"], "in_progress")
        self.assertEqual(cards[0]["items"][0]["state_label"], "Draft")

    def test_truncated_list_fails_closed(self):
        self.truncated = True
        with self.assertRaises(RuntimeError):
            self.build()


class ConfigureTest(unittest.TestCase):
    REQUIRED = ["--gh-api", "dummy", "--watch-json", "dummy",
                "--ledger-md", "dummy"]

    def setUp(self):
        self.saved = (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
                      sd.TITLES_JSON, sd.SNAPSHOT, list(sd.REPOS))

    def tearDown(self):
        (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
         sd.TITLES_JSON, sd.SNAPSHOT, repos) = self.saved
        sd.REPOS = repos

    def test_repos_list_parsed(self):
        sd.configure(self.REQUIRED + ["--repos", "a/b, c/d"])
        self.assertEqual(sd.REPOS, ["a/b", "c/d"])

    def test_repos_without_valid_name_falls_back(self):
        # "," or " " must not empty the target set: an empty set
        # would rewrite the snapshot with zero cards (fail-open).
        for value in (",", " ", ", ,"):
            sd.configure(self.REQUIRED + ["--repos", value])
            self.assertEqual(sd.REPOS, sd.DEFAULT_REPOS, f"value={value!r}")

    def test_missing_required_config_fails(self):
        with self.assertRaises(RuntimeError):
            sd.configure(["--gh-api", "dummy"])


class MainTest(unittest.TestCase):
    def setUp(self):
        sd._checks_cache.clear()
        self.orig_gh = sd.gh
        self.saved = (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
                      sd.TITLES_JSON, sd.SNAPSHOT, list(sd.REPOS))
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.watch = os.path.join(base, "watch.json")
        self.ledger = os.path.join(base, "ledger.md")
        self.snapshot = os.path.join(base, "snapshot.json")
        with open(self.watch, "w", encoding="utf-8") as f:
            json.dump({"watches": []}, f)
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("")
        issue = make_issue(1)

        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": [], "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": [issue],
                        "truncated": False}
            raise AssertionError(args)
        sd.gh = stub
        # main() runs configure() itself, which reads sys.argv.
        self.orig_argv = sys.argv
        sys.argv = ["sync_dashboard.py", "--gh-api", "dummy",
                    "--watch-json", self.watch,
                    "--ledger-md", self.ledger,
                    "--snapshot", self.snapshot, "--repos", REPO]

    def tearDown(self):
        sd.gh = self.orig_gh
        sys.argv = self.orig_argv
        (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
         sd.TITLES_JSON, sd.SNAPSHOT, repos) = self.saved
        sd.REPOS = repos
        sd._checks_cache.clear()
        self.tmp.cleanup()

    def test_write_then_no_change_is_idempotent(self):
        with redirect_stdout(io.StringIO()) as out:
            sd.main()
        self.assertIn("snapshot written", out.getvalue())
        with open(self.snapshot, encoding="utf-8") as f:
            first = f.read()
        data = json.loads(first)
        self.assertEqual(data["summary"]["total"], 1)
        self.assertEqual(data["cards"][0]["column"], "not_started")
        with redirect_stdout(io.StringIO()) as out:
            sd.main()
        self.assertIn("no change", out.getvalue())
        with open(self.snapshot, encoding="utf-8") as f:
            self.assertEqual(f.read(), first)


class StaleBoundaryTest(unittest.TestCase):
    def setUp(self):
        sd._checks_cache.clear()
        self.orig_gh = sd.gh
        self.prs = []
        self.issues = []

        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": self.prs,
                        "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": self.issues,
                        "truncated": False}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"status": "completed", "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        # 2026-01-02 00:00 JST == 2026-01-01T15:00:00Z.
        self.now = datetime(2026, 1, 2, tzinfo=sd.JST)

    def tearDown(self):
        sd.gh = self.orig_gh
        sd._checks_cache.clear()

    def test_not_started_threshold_is_30_days(self):
        # not_started goes stale only past 30 days without updates.
        self.issues = [make_issue(1, updated="2025-12-03T00:00:00Z")]
        cards = sd.repo_cards(REPO, {}, {}, {}, {}, self.now)
        self.assertFalse(cards[0]["stale"])
        self.issues = [make_issue(1, updated="2025-12-02T00:00:00Z")]
        cards = sd.repo_cards(REPO, {}, {}, {}, {}, self.now)
        self.assertTrue(cards[0]["stale"])

    def test_review_wait_threshold_is_14_days(self):
        # A non-draft PR without a ready-check section is
        # review_wait, which goes stale past 14 days.
        self.prs = [make_pr(20, body="",
                            updated="2025-12-19T00:00:00Z")]
        cards = sd.repo_cards(REPO, {}, {}, {}, {}, self.now)
        self.assertEqual(cards[0]["column"], "review_wait")
        self.assertFalse(cards[0]["stale"])
        self.prs = [make_pr(20, body="",
                            updated="2025-12-18T00:00:00Z")]
        cards = sd.repo_cards(REPO, {}, {}, {}, {}, self.now)
        self.assertTrue(cards[0]["stale"])


class TaskMergeTest(unittest.TestCase):
    def setUp(self):
        sd._checks_cache.clear()
        self.orig_gh = sd.gh

        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": self.prs,
                        "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": self.issues,
                        "truncated": False}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"status": "completed", "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        self.now = datetime(2026, 1, 2, tzinfo=sd.JST)
        self.prs = []
        self.issues = []

    def tearDown(self):
        sd.gh = self.orig_gh
        sd._checks_cache.clear()

    def test_same_task_prs_merge_to_least_progressed(self):
        led = {"task_id": "TASK-EXAMPLE-1", "implementer": "dot",
               "impl_label": "Dot"}
        self.prs = [make_pr(10, draft=True),
                    make_pr(11, body=body_a())]
        cards = sd.repo_cards(REPO, {}, {10: led, 11: led}, {}, {},
                              self.now)
        self.assertEqual(len(cards), 1)
        card = cards[0]
        self.assertEqual(card["task_id"], "TASK-EXAMPLE-1")
        # The Draft (least progressed) decides the column.
        self.assertEqual(card["column"], "in_progress")
        self.assertEqual(
            {i["number"] for i in card["items"] if i["kind"] == "pr"},
            {10, 11})

    def test_pr_and_standalone_issue_with_same_task_merge(self):
        led = {"task_id": "TASK-EXAMPLE-2", "implementer": "claude",
               "impl_label": "Claude"}
        self.issues = [make_issue(3)]
        self.prs = [make_pr(10, draft=True)]
        cards = sd.repo_cards(REPO, {}, {10: led}, {3: led}, {},
                              self.now)
        self.assertEqual(len(cards), 1)
        self.assertEqual(
            {(i["kind"], i["number"]) for i in cards[0]["items"]},
            {("pr", 10), ("issue", 3)})

    def test_different_tasks_stay_separate(self):
        self.prs = [make_pr(10, draft=True), make_pr(11, draft=True)]
        cards = sd.repo_cards(
            REPO, {},
            {10: {"task_id": "TASK-A", "implementer": None,
                  "impl_label": None},
             11: {"task_id": "TASK-B", "implementer": None,
                  "impl_label": None}},
            {}, {}, self.now)
        self.assertEqual(len(cards), 2)


class LedgerScopeTest(unittest.TestCase):
    """The delegation ledger applies to its own repository only."""

    def setUp(self):
        sd._checks_cache.clear()
        self.orig_gh = sd.gh
        self.saved = (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
                      sd.TITLES_JSON, sd.SNAPSHOT, list(sd.REPOS),
                      sd.LEDGER_REPO, dict(sd.REQUIRED_CHECKS))
        self.tmp = tempfile.TemporaryDirectory()
        base = self.tmp.name
        self.watch = os.path.join(base, "watch.json")
        self.ledger = os.path.join(base, "ledger.md")
        self.snapshot = os.path.join(base, "snapshot.json")
        with open(self.watch, "w", encoding="utf-8") as f:
            json.dump({"watches": []}, f)
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("| #1 | TASK-EXAMPLE-9 | Dot | ユーザー | 進行中 |\n")

        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": [make_pr(1, draft=True)],
                        "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": [], "truncated": False}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"status": "completed", "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        self.orig_argv = sys.argv
        sys.argv = ["sync_dashboard.py", "--gh-api", "dummy",
                    "--watch-json", self.watch,
                    "--ledger-md", self.ledger,
                    "--snapshot", self.snapshot,
                    "--repos", "example/widgets,example/other",
                    "--ledger-repo", "example/widgets"]

    def tearDown(self):
        sd.gh = self.orig_gh
        sys.argv = self.orig_argv
        (sd.GH_API, sd.WATCH_JSON, sd.LEDGER_MD,
         sd.TITLES_JSON, sd.SNAPSHOT, repos,
         sd.LEDGER_REPO, sd.REQUIRED_CHECKS) = self.saved
        sd.REPOS = repos
        sd._checks_cache.clear()
        self.tmp.cleanup()

    def test_same_number_in_other_repo_gets_no_assignment(self):
        with redirect_stdout(io.StringIO()):
            sd.main()
        with open(self.snapshot, encoding="utf-8") as f:
            data = json.load(f)
        by_repo = {c["repo"]: c for c in data["cards"]}
        self.assertEqual(by_repo["example/widgets"]["task_id"],
                         "TASK-EXAMPLE-9")
        # PR #1 also exists in example/other, but the ledger row is
        # for example/widgets: no task/implementer may leak across.
        self.assertIsNone(by_repo["example/other"]["task_id"])
        self.assertEqual(by_repo["example/other"]["waiting_on"],
                         "unknown")


if __name__ == "__main__":
    unittest.main()

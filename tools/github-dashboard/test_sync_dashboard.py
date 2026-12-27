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

    def test_comment_number_does_not_hide_hold(self):
        # A comment number is all digits; treating it as a head
        # SHA would discard the HOLD line as "another head's
        # record" and let the PR through (local review P2-1).
        body = body_a() + "- 再レビュー（コメント 8120921778）: HOLD\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_comment_numbers_on_clear_lines_count(self):
        # The same digits rule in the other direction: CLEAR
        # lines that cite their review comment must still count.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー（コメント 8120113710）: CLEAR\n"
                "- Dot 独立レビュー（コメント 8120133812）: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_decorated_hold_vetoes(self):
        body = body_a() + "- 再レビュー: **HOLD**\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_negated_satisfaction_vetoes(self):
        for stmt in ("Ready check: 不成立", "Ready check: 成立していない"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)

    def test_spaced_planned_forms_do_not_count(self):
        # A space before the pending marker ("CLEAR 待ち",
        # "成立 予定") must not turn a plan into a result.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR 待ち\n"
                "- ready check: 成立 予定\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- ready check: 成立 予定\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_both_seats_prose_record_counts(self):
        # The standard prose record names no seat labels; the
        # both-seats phrase with only "現行 head で" before the
        # verdict still counts as both seats.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- ready check: 両席が現行 head で CLEAR し、"
                "CI も success のため成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_two_seats_in_one_label_count(self):
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse・Dot: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_complete_record_needs_no_satisfied_statement(self):
        # The record form used by several real PRs: head + both
        # seats CLEAR + a CI-success statement, with no explicit
        # 成立 sentence.
        body = ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 現行 head で全3ジョブ success\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")
        # Without the CI statement the record is incomplete.
        body = body.replace("- CI: 現行 head で全3ジョブ success\n", "")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_resolved_old_head_hold_does_not_veto(self):
        # An auxiliary review's HOLD on the first head, recorded
        # in the current section together with its resolution,
        # is history (the PR #527 form).
        body = body_a() + (
            "- Gemini サブレビュー: 初版 head で HOLD（P2: 例）"
            "→ 修正し、現行 head で CLEAR\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")
        # A bare historical mention with no recorded resolution
        # still vetoes (fail-closed).
        body = body_a() + "- 前回は HOLD でした\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_per_head_subblocks_are_scoped(self):
        # One ready check section keeping a sub-bullet group per
        # head (the PR #522 form): the old head's HOLD and CLEAR
        # children must not leak into the current head's verdict.
        body = ("## ready check\n"
                f"- 現行 head: `{HEAD_A}`\n"
                f"- 初回 head `{HEAD_B}` のレビュー結果:\n"
                "  - Muse 独立レビュー: CLEAR\n"
                "  - Dot 独立レビュー: HOLD（P2 × 4、コメント 8120664759）"
                "→ 2コミット目で対応\n"
                "- 現行 head のレビュー結果:\n"
                "  - Muse 独立レビュー: CLEAR\n"
                "  - Dot 独立レビュー: CLEAR\n"
                "- CI: 全3ジョブ success（現行 head）\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_sentence_fragments_are_scoped(self):
        # One line records the current head's verdicts and quotes
        # an earlier head's CLEAR in a later sentence (the PR
        # #525 form); the quoted sentence is not current evidence
        # but must not discard the line either.
        body = ("## Ready check\n"
                f"- Head: `{HEAD_A}`\n"
                "- Reviews: Muse independent detailed review CLEAR "
                "and Dot independent detailed review CLEAR on this "
                f"head. Post-Ready local reviews on the earlier "
                f"head `{HEAD_B}` were also CLEAR with no mandatory "
                "findings.\n"
                "- CI: all 3 required jobs successful on this head.\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_head_word_line_binds_section(self):
        # "(head `...`)" inside the record line itself binds the
        # section (the github-poster-mcp #16 form).
        body = ("## レビュー記録\n"
                f"- 再レビュー (head `{HEAD_A}`): Muse CLEAR、"
                "Dot CLEAR\n"
                "- ready check が成立したため Ready 化した。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_clear_shiteinai_is_not_a_seat(self):
        # "CLEARしていない" (with or without a space, with or
        # without a leading まだ) states the seat has NOT cleared.
        for line in ("- Dot 独立レビュー: CLEARしていない",
                     "- Dot 独立レビュー: CLEAR していない",
                     "- Dot 独立レビュー: まだ CLEAR していない"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_pending_resolution_does_not_exempt_hold(self):
        # An old-head marker in front does not exempt a HOLD
        # whose only "resolution" is 修正待ち (still pending).
        body = body_a() + "- 前回と同様 Dot 独立レビュー: HOLD、修正待ち\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_spaced_negated_satisfaction_vetoes(self):
        body = body_a().replace("ready check: 成立",
                                "ready check: 成立 していない")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_ci_statement_must_be_a_current_record(self):
        # The complete-record form must not be satisfied by a
        # planned, negated or superseded-round CI mention.
        for ci_line in ("- CI: 全3ジョブ success 予定",
                        "- CI: 全3ジョブ成功しなかった",
                        "- CI: 前回は全3ジョブ success でした"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_hold_resolution_marker_variants_still_veto(self):
        # The resolution markers must not fire inside negated,
        # pending or in-progress forms of the same words, and a
        # bare current-head mention is not a resolution.
        for line in ("- 前回 Dot 独立レビュー: HOLD、未解消のまま",
                     "- 前回 Dot 独立レビュー: HOLD（未解消）",
                     "- 前回 Dot 独立レビュー: HOLD、解消していない",
                     "- 前回 Dot 独立レビュー: HOLD、解消予定",
                     "- 前回 Dot 独立レビュー: HOLD、修正していない",
                     "- 前回 Dot 独立レビュー: HOLD、修正しなかった",
                     "- 前回 Dot 独立レビュー: HOLD、現行 head でも"
                     "同じ指摘が残っている",
                     "- 旧 head の Dot 独立レビュー: HOLD、新 head "
                     "でも再発"):
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_clear_negation_particle_and_polite_variants(self):
        for verdict in ("CLEARはしていない", "CLEAR はしていない",
                        "CLEARとはしていない", "CLEARしていません",
                        "CLEARしていなかった"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"- Dot 独立レビュー: {verdict}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", verdict)

    def test_satisfied_polite_negation_variants(self):
        for stmt in ("Ready check: 成立していません",
                     "Ready check: 成立はしていない"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- ready check は成立していません\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_ci_statement_variant_guards(self):
        for ci_line in ("- CI: 全3ジョブ success しなかった",
                        "- CI: 全3ジョブ success ではありません",
                        "- CI: 全3ジョブ success の予定",
                        "- CI: 全3ジョブ success する予定",
                        "- CI: 全3ジョブ成功していません",
                        "- CI 未完了だが別件の作業は success"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_hold_resolution_negation_paradigm_still_vetoes(self):
        # The resolution word 解消 must not fire inside any
        # negated form of itself, and 済み must refuse じゃ.
        for line in ("- 前回 Dot 独立レビュー: HOLD、解消はしていない",
                     "- 前回 Dot 独立レビュー: HOLD、解消とはしていない",
                     "- 前回 Dot 独立レビュー: HOLD、解消していません",
                     "- 前回 Dot 独立レビュー: HOLD、解消しなかった",
                     "- 前回 Dot 独立レビュー: HOLD、解消できていない",
                     "- 前回 Dot 独立レビュー: HOLD、解消できなかった",
                     "- 前回 Dot 独立レビュー: HOLD、解消する予定",
                     "- 前回 Dot 独立レビュー: HOLD、未だ解消",
                     "- 前回 Dot 独立レビュー: HOLD、修正済みじゃ"
                     "ありません"):
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_clear_negation_paradigm_variants(self):
        for verdict in ("CLEARはしなかった", "CLEARしなかった",
                        "CLEARはしませんでした", "CLEARはなかった",
                        "CLEARはありません", "CLEARはしない",
                        "CLEARせず", "CLEARじゃなかった",
                        "CLEARではなかった", "CLEARとは言えません"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"- Dot 独立レビュー: {verdict}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", verdict)

    def test_satisfied_plain_negation_variants(self):
        for stmt in ("Ready check: 成立しなかった",
                     "Ready check: 成立はしなかった",
                     "Ready check: 成立しませんでした",
                     "Ready check: 成立ではありません"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)

    def test_ci_statement_third_round_variants(self):
        for ci_line in ("- CI: 全3ジョブ success はしなかった",
                        "- CI: 全3ジョブ success しませんでした",
                        "- CI: 全3ジョブ成功はしなかった",
                        "- CI: 全3ジョブ成功しませんでした",
                        "- 前回は CI success、今回は未確認",
                        "- CI の確認は明日、別件の作業は success"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_negation_paradigm_fourth_round_variants(self):
        # 言え past tense, the bare で particle, passive /
        # attainment constructions and remaining plan forms.
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消でない",
            "- 前回 Dot 独立レビュー: HOLD、解消でありません",
            "- 前回 Dot 独立レビュー: HOLD、未だに解消",
            "- 前回 Dot 独立レビュー: HOLD、解消するつもり",
            "- 前回 Dot 独立レビュー: HOLD、解消を目指す",
            "- 前回 Dot 独立レビュー: HOLD、修正済みでありません",
            "- 前回 Dot 独立レビュー: HOLD、対応済みでありません",
            "- 前回 Dot 独立レビュー: HOLD、解消されていない",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言えなかった",
            "- Dot 独立レビュー: CLEARは言えなかった",
            "- Dot 独立レビュー: CLEARとまでは言えない",
            "- Dot 独立レビュー: CLEARされなかった",
            "- Dot 独立レビュー: CLEARはされていない",
            "- Dot 独立レビュー: CLEARはなされていない",
            "- Dot 独立レビュー: CLEARには至っていない",
            "- Dot 独立レビュー: CLEARし得ない",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for stmt in ("Ready check: 成立とは言えなかった",
                     "Ready check: 成立でない",
                     "Ready check: 成立でありません",
                     "Ready check: 成立されていない"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)
        for ci_line in ("- CI: 全3ジョブ成功しません",
                        "- CI: 全3ジョブ success しません",
                        "- CI: 全3ジョブ成功じゃなかった",
                        "- CI: 全3ジョブ成功できなかった",
                        "- CI: 全3ジョブ成功はできなかった",
                        "- CI: 全3ジョブ成功でありません",
                        "- CI: 全3ジョブ成功でなかった",
                        "- 今回は未確認、CI: 全3ジョブ success"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_positive_controls_survive_paradigm_widening(self):
        # Affirmative forms that share prefixes with the new
        # negation branches must keep counting.
        for line in ("- 前回 Dot 独立レビュー: HOLD、解消した",
                     "- 前回 Dot 独立レビュー: HOLD、解消できている",
                     "- 前回 Dot 独立レビュー: HOLD、修正済みで対応した"):
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEARした\n"
                "- Dot 独立レビュー: CLEARであり、問題なし\n"
                "- ready check: 成立した\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_negation_paradigm_fifth_round_variants(self):
        # ず forms, polite / past completions of the passive,
        # potential and attainment branches, adverb insertion,
        # ては insertion, and the remaining constructions.
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言えず",
            "- Dot 独立レビュー: CLEARと言えず",
            "- Dot 独立レビュー: CLEARできず",
            "- Dot 独立レビュー: CLEARされず",
            "- Dot 独立レビュー: CLEARはなされず",
            "- Dot 独立レビュー: CLEARし得ず",
            "- Dot 独立レビュー: CLEARには至らず",
            "- Dot 独立レビュー: CLEARされません",
            "- Dot 独立レビュー: CLEARされませんでした",
            "- Dot 独立レビュー: CLEARなされませんでした",
            "- Dot 独立レビュー: CLEARなされていなかった",
            "- Dot 独立レビュー: CLEARし得なかった",
            "- Dot 独立レビュー: CLEARには至れなかった",
            "- Dot 独立レビュー: CLEARには至りません",
            "- Dot 独立レビュー: CLEARには至りませんでした",
            "- Dot 独立レビュー: CLEARとはまだ言えない",
            "- Dot 独立レビュー: CLEARとは到底言えない",
            "- Dot 独立レビュー: CLEARとまではまだ言えない",
            "- Dot 独立レビュー: CLEARできてはいない",
            "- Dot 独立レビュー: CLEARできてはいなかった",
            "- Dot 独立レビュー: CLEARとは言い難い",
            "- Dot 独立レビュー: CLEARとは言い切れない",
            "- Dot 独立レビュー: CLEARしたとは言えない",
            "- Dot 独立レビュー: CLEARであるとは言えない",
            "- Dot 独立レビュー: CLEARには至ることができなかった",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消できず",
            "- 前回 Dot 独立レビュー: HOLD、解消を目指している",
            "- 前回 Dot 独立レビュー: HOLD、解消を目指します",
            "- 前回 Dot 独立レビュー: HOLD、解消を目指した",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for ci_line in ("- CI: 全3ジョブ成功できず",
                        "- CI: 全3ジョブ成功とは言えず",
                        "- CI: 全3ジョブ成功には至らず",
                        "- CI: 全3ジョブ成功し得なかった",
                        "- CI: 全3ジョブ成功には至れなかった"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_positive_controls_fifth_round(self):
        for line in ("- Dot 独立レビュー: CLEARされた",
                     "- Dot 独立レビュー: CLEARに至った",
                     "- Dot 独立レビュー: CLEARし得た",
                     "- Dot 独立レビュー: CLEARできている",
                     "- Dot 独立レビュー: CLEARである"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)
        body = body_a() + "- 前回 Dot 独立レビュー: HOLD、解消された\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_negation_paradigm_sixth_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARできません",
            "- Dot 独立レビュー: CLEARできませんでした",
            "- Dot 独立レビュー: CLEARできてはいません",
            "- Dot 独立レビュー: CLEARできてはいませんでした",
            "- Dot 独立レビュー: CLEARとは言い切れず",
            "- Dot 独立レビュー: CLEARとは言い難かった",
            "- Dot 独立レビュー: CLEARには至っていません",
            "- Dot 独立レビュー: CLEARには至っていなかった",
            "- Dot 独立レビュー: CLEARに至れず",
            "- Dot 独立レビュー: CLEARには至ることができません",
            "- Dot 独立レビュー: CLEARには至ることができず",
            "- Dot 独立レビュー: CLEARされてはいない",
            "- Dot 独立レビュー: CLEARなされてはいない",
            "- Dot 独立レビュー: CLEARには至ってはいない",
            "- Dot 独立レビュー: CLEARとはとても言えない",
            "- Dot 独立レビュー: CLEARとは未だ言えない",
            "- Dot 独立レビュー: CLEARできたとは言えない",
            "- Dot 独立レビュー: CLEARに至ったとは言えない",
            "- Dot 独立レビュー: CLEARされたとは言えない",
            "- Dot 独立レビュー: CLEARとは言いがたい",
            "- Dot 独立レビュー: CLEARし難い",
            "- Dot 独立レビュー: CLEARとは言えぬ",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消できません",
            "- 前回 Dot 独立レビュー: HOLD、解消できませんでした",
            "- 前回 Dot 独立レビュー: HOLD、解消には至っていません",
            "- 前回 Dot 独立レビュー: HOLD、解消に至れず",
            "- 前回 Dot 独立レビュー: HOLD、解消を目指そう",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for ci_line in ("- CI: 全3ジョブ成功できませんでした",
                        "- CI: 全3ジョブ成功には至っていません"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_positive_controls_sixth_round(self):
        for line in ("- Dot 独立レビュー: CLEARと言える",
                     "- Dot 独立レビュー: CLEARと言い切れる",
                     "- Dot 独立レビュー: CLEARし得る",
                     "- Dot 独立レビュー: CLEARに至っている",
                     "- Dot 独立レビュー: CLEARなされた",
                     "- Dot 独立レビュー: CLEAR至りました"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

    def test_negation_paradigm_seventh_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言い切れていない",
            "- Dot 独立レビュー: CLEARとは言い切れていません",
            "- Dot 独立レビュー: CLEARとは言い切れていなかった",
            "- Dot 独立レビュー: CLEARとは言い切れてはいない",
            "- Dot 独立レビュー: CLEARとは言えていない",
            "- Dot 独立レビュー: CLEARとはまだ言えていません",
            "- Dot 独立レビュー: CLEARとは言えてはいない",
            "- Dot 独立レビュー: CLEARし得ていない",
            "- Dot 独立レビュー: CLEARし得ていません",
            "- Dot 独立レビュー: CLEARし得てはいない",
            "- Dot 独立レビュー: CLEARしてはいない",
            "- Dot 独立レビュー: CLEARしてはいません",
            "- Dot 独立レビュー: CLEARしてはなかった",
            "- Dot 独立レビュー: CLEARには至ることができてはいない",
            "- Dot 独立レビュー: CLEARに至れていない",
            "- Dot 独立レビュー: CLEARには至れていません",
            "- Dot 独立レビュー: CLEARしたとは言い切れない",
            "- Dot 独立レビュー: CLEARであるとは言い切れない",
            "- Dot 独立レビュー: CLEARに至ったとは言い切れない",
            "- Dot 独立レビュー: CLEARされたとは言い切れず",
            "- Dot 独立レビュー: CLEARし得たとは言えない",
            "- Dot 独立レビュー: CLEARされ得ない",
            "- Dot 独立レビュー: CLEARされ得なかった",
            "- Dot 独立レビュー: CLEARなされ得ない",
            "- Dot 独立レビュー: CLEARとは言い得ない",
            "- Dot 独立レビュー: CLEARとは言い得なかった",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消とは言い切れていない",
            "- 前回 Dot 独立レビュー: HOLD、解消してはいない",
            "- 前回 Dot 独立レビュー: HOLD、解消し得ていない",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for ci_line in ("- CI: 全3ジョブ成功とは言い切れていない",
                        "- CI: 全3ジョブ成功してはいない",
                        "- CI: 全3ジョブ成功し得ていない"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)

    def test_positive_controls_seventh_round(self):
        for line in ("- Dot 独立レビュー: CLEARと言い切れている",
                     "- Dot 独立レビュー: CLEARし得ている",
                     "- Dot 独立レビュー: CLEARされている",
                     "- Dot 独立レビュー: CLEARなされている",
                     "- Dot 独立レビュー: CLEARに至れている",
                     "- Dot 独立レビュー: CLEARしている"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

    def test_negation_paradigm_eighth_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARされ得たとは言えない",
            "- Dot 独立レビュー: CLEARされ得たとは言い切れない",
            "- Dot 独立レビュー: CLEARされ得たとは言い切れていない",
            "- Dot 独立レビュー: CLEARなされ得たとは言えない",
            "- Dot 独立レビュー: CLEARとは言い切れてない",
            "- Dot 独立レビュー: CLEARされてない",
            "- Dot 独立レビュー: CLEARなされてない",
            "- Dot 独立レビュー: CLEARできてない",
            "- Dot 独立レビュー: CLEARし得てない",
            "- Dot 独立レビュー: CLEARされ得てない",
            "- Dot 独立レビュー: CLEARに至ってない",
            "- Dot 独立レビュー: CLEARに至れてない",
            "- Dot 独立レビュー: CLEARとは言えてない",
            "- Dot 独立レビュー: CLEARとはまだできていない",
            "- Dot 独立レビュー: CLEARとはまだされていない",
            "- Dot 独立レビュー: CLEARとはまだし得ない",
            "- Dot 独立レビュー: CLEARとは言い切れそうにない",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消され得たとは言えない",
            "- 前回 Dot 独立レビュー: HOLD、解消できてない",
            "- 前回 Dot 独立レビュー: HOLD、解消されてない",
            "- 前回 Dot 独立レビュー: HOLD、解消に至ってない",
            "- 前回 Dot 独立レビュー: HOLD、解消まだできていない",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for ci_line in ("- CI: 全3ジョブ成功され得たとは言えない",
                        "- CI: 全3ジョブ成功できてない",
                        "- CI: 全3ジョブ成功に至ってない"):
            body = ("## Ready check\n"
                    f"- head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"{ci_line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", ci_line)
        for stmt in ("Ready check: 成立できてない",
                     "Ready check: 成立とは言い切れてない"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)

    def test_positive_controls_eighth_round(self):
        for line in ("- Dot 独立レビュー: CLEARされ得たとは言える",
                     "- Dot 独立レビュー: CLEARしたとは言い切れる",
                     "- Dot 独立レビュー: CLEARとはまだ言い切れる",
                     "- Dot 独立レビュー: CLEARに至っており、問題なし",
                     "- Dot 独立レビュー: CLEARできており、問題なし"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

    def test_negation_paradigm_ninth_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは未だに言えない",
            "- Dot 独立レビュー: CLEARしたとはいまだに言い切れない",
            "- Dot 独立レビュー: CLEARにまだ至っていない",
            "- Dot 独立レビュー: CLEARに到底至っていない",
            "- Dot 独立レビュー: CLEARに未だ至っていない",
            "- Dot 独立レビュー: CLEARまだ至っていない",
            "- Dot 独立レビュー: CLEARであったとは言えない",
            "- Dot 独立レビュー: CLEARだったとはまだ言えない",
            "- Dot 独立レビュー: CLEARとは言えそうもない",
            "- Dot 独立レビュー: CLEARとは言い切れそうもない",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消とは未だにされていない",
            "- 前回 Dot 独立レビュー: HOLD、解消にまだ至っていない",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        body = body_a().replace(
            "ready check: 成立", "ready check: 成立とは未だにできていない")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        body = ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全3ジョブ成功したとは未だに言えない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_positive_controls_ninth_round(self):
        for line in ("- Dot 独立レビュー: CLEARとは未だに言い切れる",
                     "- Dot 独立レビュー: CLEARに至っており、問題なし"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

    def test_negation_paradigm_tenth_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言えそうにもない",
            "- Dot 独立レビュー: CLEARとは言い切れそうにもない",
            "- Dot 独立レビュー: CLEARとは言えそうもありません",
            "- Dot 独立レビュー: CLEARとは言えそうもありませんでした",
            "- Dot 独立レビュー: CLEARとは言えそうにもありません",
            "- Dot 独立レビュー: CLEARとは言えそうにもなかった",
            "- Dot 独立レビュー: CLEARされそうにもない",
            "- Dot 独立レビュー: CLEARできそうにもない",
            "- Dot 独立レビュー: CLEARに至ることはできない",
            "- Dot 独立レビュー: CLEARに至ることはまだできない",
            "- Dot 独立レビュー: CLEARに至ることがまだできない",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        body = body_a() + "- 前回 Dot 独立レビュー: HOLD、解消しそうにもない\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        for stmt in ("Ready check: 成立しそうにもない",
                     "Ready check: 成立しそうもありません"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)
        body = ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全3ジョブ成功しそうにもない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_positive_controls_tenth_round(self):
        for line in ("- Dot 独立レビュー: CLEARに至ることができた",
                     "- Dot 独立レビュー: CLEARに至ることができました",
                     "- Dot 独立レビュー: CLEARしそうである"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

    def test_negation_paradigm_eleventh_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言えそうではない",
            "- Dot 独立レビュー: CLEARとは言えそうではありません",
            "- Dot 独立レビュー: CLEARとは言えそうじゃありません",
            "- Dot 独立レビュー: CLEARとは言えそうじゃない",
            "- Dot 独立レビュー: CLEARとは言えそうではなかった",
            "- Dot 独立レビュー: CLEARとは言えそうではありませんでした",
            "- Dot 独立レビュー: CLEARしそうではない",
            "- Dot 独立レビュー: CLEARできそうではない",
            "- Dot 独立レビュー: CLEARされそうではない",
            "- Dot 独立レビュー: CLEARとは言えそうもございません",
            "- Dot 独立レビュー: CLEARとは言えそうにもならない",
            "- Dot 独立レビュー: CLEARに至ることは決してできない",
            "- Dot 独立レビュー: CLEARに至ることは全くできない",
            "- Dot 独立レビュー: CLEARに至ることが全然できない",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        body = body_a() + "- 前回 Dot 独立レビュー: HOLD、解消しそうではない\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        for stmt in ("Ready check: 成立しそうではない",
                     "Ready check: 成立しそうではありません"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)
        body = ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全3ジョブ成功しそうではない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_negation_paradigm_twelfth_round_variants(self):
        verdict_lines = (
            "- Dot 独立レビュー: CLEARとは言えそうでもない",
            "- Dot 独立レビュー: CLEARとは言えそうでもありません",
            "- Dot 独立レビュー: CLEARしそうでもない",
            "- Dot 独立レビュー: CLEARできそうでもない",
            "- Dot 独立レビュー: CLEARとは言えそうにはない",
            "- Dot 独立レビュー: CLEARとは言えそうにはならない",
            "- Dot 独立レビュー: CLEARとは言えそうにもなりません",
            "- Dot 独立レビュー: CLEARとは言えそうにもなりませんでした",
            "- Dot 独立レビュー: CLEARとは言えそうにもならず",
            "- Dot 独立レビュー: CLEARとは言えそうにもならぬ",
        )
        for line in verdict_lines:
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        hold_lines = (
            "- 前回 Dot 独立レビュー: HOLD、解消しそうでもない",
            "- 前回 Dot 独立レビュー: HOLD、解消しそうにはない",
            "- 前回 Dot 独立レビュー: HOLD、解消しそうにもなりません",
        )
        for line in hold_lines:
            body = body_a() + line + "\n"
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
        for stmt in ("Ready check: 成立しそうでもない",
                     "Ready check: 成立しそうにはない",
                     "Ready check: 成立しそうにもなりません"):
            body = body_a().replace("ready check: 成立", stmt)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", stmt)
        body = ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全3ジョブ成功しそうでもない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_positive_controls_twelfth_round(self):
        for line in ("- Dot 独立レビュー: CLEARしそうでもある",
                     "- Dot 独立レビュー: CLEARとは言えそうになりました",
                     "- Dot 独立レビュー: CLEARしそうです"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    f"{line}\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", line)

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
        self.total = None
        self.truncated = False
        self.orig_gh = sd.gh
        sd.gh = lambda *a: {"status": 200, "check_runs": self.runs,
                            "total_count": self.total,
                            "truncated": self.truncated}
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

    def test_truncated_checks_are_unknown(self):
        # A partial check-runs answer may hide a failing required
        # job; it must not certify success (same stance as the
        # truncated list commands).
        self.runs = [self.mk_run("ci-required")]
        self.total = 5
        self.assertIsNone(sd.ci_status(REPO, HEAD_A))
        sd._checks_cache.clear()
        self.total = None
        self.truncated = True
        self.assertIsNone(sd.ci_status(REPO, HEAD_A))

    def test_non_required_skipped_or_neutral_is_ok(self):
        # A permanently skipped auxiliary job must not block CI
        # success for every PR.
        for conclusion in ("skipped", "neutral"):
            sd._checks_cache.clear()
            self.runs = [self.mk_run("ci-required"),
                         self.mk_run("aqua-cache-seed",
                                     conclusion=conclusion)]
            self.assertEqual(sd.ci_status(REPO, HEAD_A), "成功",
                             conclusion)

    def test_required_skipped_is_incomplete(self):
        self.runs = [self.mk_run("ci-required", conclusion="skipped")]
        self.assertEqual(sd.ci_status(REPO, HEAD_A), "未完了")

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

    def test_closes_url_form(self):
        # GitHub closes the Issue for the full URL form too.
        self.assertEqual(
            sd.extract_refs(
                sd.CLOSES_RE,
                "Closes https://github.com/example/widgets/issues/12",
                REPO),
            {12})
        self.assertEqual(
            sd.extract_refs(
                sd.CLOSES_RE,
                "Closes https://github.com/other/repo/issues/12",
                REPO),
            set())

    def test_closes_gh_form(self):
        self.assertEqual(
            sd.extract_refs(sd.CLOSES_RE, "Closes GH-13", REPO), {13})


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

    def test_malformed_list_fails_closed(self):
        # An empty object where the pulls list belongs must not
        # read as "zero open PRs" and empty the snapshot.
        self.prs = {}
        with self.assertRaises(RuntimeError):
            self.build()

    def test_body_task_id_is_a_fallback(self):
        # No ledger entry: the PR body's own declaration lines
        # still assign the task and the implementer.
        self.prs = [make_pr(30, draft=True, body=(
            "- task_id: `TASK-BODY-1`\n- 実装担当: Dot\n"))]
        cards = self.build()
        self.assertEqual(cards[0]["task_id"], "TASK-BODY-1")
        self.assertEqual(cards[0]["waiting_on"], "dot")

    def test_ledger_wins_over_body(self):
        led = {"task_id": "TASK-LEDGER-1", "implementer": "claude",
               "impl_label": "Claude"}
        self.prs = [make_pr(31, draft=True, body=(
            "- task_id: `TASK-BODY-9`\n- 実装担当: Dot\n"))]
        cards = sd.repo_cards(REPO, {}, {31: led}, {}, {}, self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-LEDGER-1")
        self.assertEqual(cards[0]["waiting_on"], "claude")


class ConfigureTest(unittest.TestCase):
    REQUIRED = ["--gh-api", "dummy", "--watch-json", "dummy",
                "--ledger-md", "dummy",
                "--ledger-repo", "example/widgets"]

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

    def test_repos_without_valid_name_fails(self):
        # No repository name is baked in as a default, so a value
        # with no valid name (",", " ") is a configuration error,
        # not a silent fallback to somebody's repositories.
        for value in (",", " ", ", ,"):
            with self.assertRaises(RuntimeError, msg=f"value={value!r}"):
                sd.configure(self.REQUIRED + ["--repos", value])

    def test_missing_repos_fails(self):
        with self.assertRaises(RuntimeError):
            sd.configure(self.REQUIRED)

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
                    "--snapshot", self.snapshot, "--repos", REPO,
                    "--ledger-repo", REPO]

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

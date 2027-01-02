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

# A synthetic body preserving the structure of PR #528's real
# body (the case that motivated keeping a full-body fixture):
# the Muse CLEAR line cites the conflict-resolution tree
# SHA, the record is completed by the complete-record path
# (no explicit satisfaction line), and the 経緯 paragraph
# recounts superseded rounds by their short heads. All names,
# numbers and SHAs are dummy values.
HEAD_TREE_SHA = "ddddddd4444444" + "0" * 26
TREE_TREE_SHA = "eeeeeee5555555" + "0" * 26
BASE_TREE_SHA = "fffffff6666666" + "0" * 26
BODY_TREE_SHA = f"""## 概要

Closes #9999

サンプルドキュメントに新節「サンプルの読み方」を追加します。

- task_id: `EXAMPLE-9999-00000000`
- 実装担当: Muse
- 依頼元: ユーザー（Issue #9999）
- レビュー担当: Muse 独立レビュー（Advisor 最終評価席）＋ Dot 独立レビュー（独立詳細レビュー席）。Gemini サブレビューは必須席に数えません。

## 変更内容

- 長くなることが見込まれるサンプル実行では、結果をそのまま全行読まず、一旦ファイルへ保存してから、必要な部分だけを読む。
- 失敗したときは、まずエラー行とその前後、末尾のサマリから当たりを付け、必要になった範囲だけを追加で読む。
- 短い出力で完結するサンプルは対象としない。この読み方のために過剰な手順を増やさない。

置き場所はサンプルドキュメントとしました。一般原則であり、対象範囲と例外の定義を揃えています。

pin テスト: 参照している固定文言はないため、テストの追加・更新はしていません。

## 検証

- push 前チェック: 成功（exit 0）。GitHub Actions の全ジョブは CI で確認します。
- 文書全体を通読し、変更箇所とほかの箇所の矛盾、用語の不統一、文のつながりの崩れがないことを確認済みです。

## Ready check

- head: `{HEAD_TREE_SHA}`（tree `{TREE_TREE_SHA}`、base / merge-base: master `{BASE_TREE_SHA}`、実比較は1ファイル +4行のみ）
- CI: 全3ジョブ成功（ci-required / docker-router-regression / syntax-and-secrets、いずれも上記 head、run 00000000000）
- Muse 独立レビュー: CLEAR（競合解消ツリー `eeeeeee` を対象に全文確認。上記 head のツリーと同一。両節の全文残存、本 PR の節の内容不変、master 側変更の取りこぼしなし、文書全体の整合を確認。指摘なし）
- Dot 独立レビュー: CLEAR（競合解消後の再レビュー、PR コメント 0000000000、上記 head。P1/P2 なし、必須修正なし。2親マージ・merge-base・両節の完全一致・CI 全3ジョブ成功を確認済み）
- Gemini サブレビュー: 初回 head で CLEAR。以後の差分はレビュアー提示文の追加と競合解消のみのため省略（必須席ではありません）
- 経緯: 初回 Ready（head `111aaaa`）後に統合レビュー CLEAR（任意指摘2件、修正推奨）が届いたため、Draft に戻して修正し、通常の再レビュー（Draft 化・全文レビュー・現行 CI）で揃え直した。限定再レビュー経路は使っていない。第2ラウンドは、同統合レビューの再レビュー（head `222bbbb` 対象、CLEAR・必須なし）で新規の任意指摘が出たため、再度 Draft に戻して修正文を追加し、同じ通常ループで揃え直した。第3ラウンドは、同統合レビューの再レビュー（head `333cccc` 対象、CLEAR・指摘なし）で別の PR のマージによる master との競合が判明したため、Draft に戻し、両節を残して競合を解消し、master を第2親とするマージコミットで新 head とし、同じ通常ループで揃え直した。

上記が同一 head で揃ったため Ready 化します。マージは最終ゲートとしてユーザーの判断に残します。
"""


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

    def test_resolved_old_head_hold_still_vetoes(self):
        # An auxiliary review's HOLD on the first head, recorded
        # in the current section together with its resolution,
        # used to be history (the PR #527 form: 初版 attribution
        # plus "現行 head で CLEAR" in the same sentence). The
        # Dot reviews of 610b9c1 and a85c9ae rejected every
        # exemption short of an explicit binding to another
        # head's SHA (see test_head_bound_resolved_hold), so
        # this form now vetoes, fail-closed — including for
        # PR #527 itself, whose mention carries no SHA.
        body = body_a() + (
            "- Gemini サブレビュー: 初版 head で HOLD（P2: 例）"
            "→ 修正し、現行 head で CLEAR\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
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
        # negation branches must keep counting. (The HOLD
        # forms that used to sit here as positive controls —
        # a head-bound HOLD with a completed-form resolution —
        # veto now that the exemption is withdrawn; see
        # test_resolution_for_another_item_does_not_exempt_
        # hold.)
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
        # A head-bound HOLD with a completed-form resolution
        # （解消された） was the matching positive control for
        # the superseded-round exemption; with the exemption
        # withdrawn it vetoes, fail-closed.
        body = body_a() + ("- Dot 独立レビュー: head `bbbbbbb` で "
                           "HOLD、解消された\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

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

    # PR #522 re-review HOLD (P2 x2) regression tests.

    def _complete_record_body(self, extra=""):
        return ("## Ready check\n"
                f"- head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 現行 head で全3ジョブ success\n"
                + extra)

    def test_negated_satisfaction_blocks_complete_record(self):
        # P2-1a: an explicit "成立していない" must veto even
        # though the complete record (both seats + CI statement)
        # is present; the guards on the statement paths alone
        # left this back door open.
        body = self._complete_record_body(
            "- Ready check: 成立していない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_planned_satisfaction_space_blocks_complete_record(self):
        # P2-1b: "成立 予定" (with a space) is a plan, not a
        # result, on the complete-record path too.
        body = self._complete_record_body(
            "- Ready check: 成立 予定\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_planned_satisfaction_nospace_blocks_complete_record(self):
        # P2-1c: "成立予定" (no space) likewise.
        body = self._complete_record_body(
            "- Ready check: 成立予定\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_underscore_emphasis_hold_vetoes(self):
        # P2-1d: "_HOLD_" is a HOLD verdict in underscore
        # emphasis; decoration must not hide it.
        body = body_a() + "- 再レビュー: _HOLD_\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_backquote_hold_vetoes(self):
        # P2-1e: "`HOLD`" is a HOLD verdict in a code span.
        body = body_a() + "- 再レビュー: `HOLD`\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_both_seats_gemini_is_not_both_seats(self):
        # P2-2a: "両席とも Gemini CLEAR" names an auxiliary
        # reviewer between the both-seats phrase and the
        # verdict; the tail is ambiguous and counts as no seat.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- 両席とも Gemini CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_pending_parenthetical_seat_is_not_counted(self):
        # P2-2b: "Muse (Dot は待ち): CLEAR" is Muse's CLEAR
        # alone; Dot is named only inside a pending
        # parenthetical and has not reported.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse (Dot は待ち): CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_tree_sha_body_is_ready_gate(self):
        # P2-2c, with the synthetic BODY_TREE_SHA fixture
        # (PR #528's shape, dummy data): its Muse CLEAR line
        # cites the conflict-resolution tree SHA, which is the
        # current head's own tree, not another head; the seat
        # must not be discarded as a foreign head's record.
        state, detail = sd.parse_ready(BODY_TREE_SHA,
                                       HEAD_TREE_SHA, "成功")
        self.assertEqual(state, "ready_gate")
        self.assertIn("成立", detail)

    def test_both_seats_pending_paren_is_not_both_seats(self):
        # Dot re-review of e39cd95: "両席とも（Dot の結果待ち）:
        # CLEAR" parks the pending seat inside a parenthetical
        # in the both-seats tail. Stripping the parenthetical
        # leaves a clean tail, but the claim is ambiguous and
        # must not count as both seats.
        for seats in ("- 両席とも（Dot の結果待ち）: CLEAR\n",
                      "- 両席とも (Dot は待ち): CLEAR\n"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    + seats +
                    "- Ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", seats)

    def test_non_affirmative_ready_line_blocks_complete_record(self):
        # Local review of cafa1a7: a ready check line recording
        # a non-result status (保留 / 未確認 / 未実施) is not an
        # affirmative satisfaction, so the complete-record path
        # (both seats + a CI-success statement) must not fire.
        for word in ("保留", "未確認", "未実施"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    f"- Ready check: {word}\n"
                    "- CI: success\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", word)

    def test_non_result_status_in_record_section_vetoes(self):
        # Local combined review of f8ed97e (P3-1): a non-result
        # status on a ready check line inside the record
        # section itself （再レビュー待ち / レビュー待ち /
        # やり直し / 取り消し / pending / NG) states the
        # check's current result; the section's own complete
        # record (both seats' CLEARs, a CI-success statement
        # and an earlier 成立 line) must not override it. The
        # vocabulary was already shared with section
        # selection; the final judgement now applies it too.
        for word in ("再レビュー待ち", "レビュー待ち", "やり直し",
                     "取り消し", "pending", "NG"):
            body = ("## レビュー記録\n"
                    f"- 対象 head: `{HEAD_A}`\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    "- CI: 全ジョブ success\n"
                    "- ready check: 成立\n"
                    f"- Ready check: {word}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", word)

    def test_satisfaction_negation_vetoes_whatever_the_subject(self):
        # Local combined review of bdf4669 (P2-1): the
        # other-subject exception for satisfaction negations
        # is removed. It was introduced for PR #531's second
        # cause — a note inside the record section negating a
        # different subject's establishment (the mutation
        # Stage 2 boundary confirmation "は文章変更では成立
        # しない") — but the subject test also excused the
        # check's own negations whenever the subject was not
        # spelled exactly as the exception expected: "Ready
        # 判定は成立していない" (with a space), "現時点では
        # 成立していない", "このチェックは成立していない"
        # and "両席のレビューは成立していない" all read as
        # satisfied at bdf4669, though they were review_wait
        # at f8ed97e. Every negated satisfaction mention now
        # vetoes, whatever subject the sentence gives it.
        for line in ("- Ready 判定は成立していない\n",
                     "- 現時点では成立していない\n",
                     "- このチェックは成立していない\n",
                     "- 両席のレビューは成立していない\n",
                     "- ready check は成立していない\n",
                     "- Ready判定は成立していない\n",
                     "- Dot は CLEAR したが成立していない\n",
                     "- 成立していない\n"):
            state, _ = sd.parse_ready(body_a() + line, HEAD_A,
                                      "成功")
            self.assertEqual(state, "review_wait", line)
        # The reviewers' sharpest form: "Ready 判定は成立
        # していない" in place of the satisfaction line, in a
        # section whose record is otherwise complete (both
        # seats' CLEARs plus a CI-success statement). There
        # is no satisfaction record left, yet the complete
        # record must not satisfy the check either.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR（必須指摘なし）\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全ジョブ success\n"
                "- Ready 判定は成立していない\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # #531's other-subject note vetoes now as well. That
        # changes nothing for #531 itself — it is review_wait
        # either way, on its HOLD mention — and the reviewers
        # confirmed no verdict changes across the 24 recent
        # PR bodies when both exceptions are removed.
        body = body_a() + (
            "- 理由: 実行コードの変更がなく（mutation 判定 "
            "NO_TARGET）、Stage 2 が想定する実行による境界確認は"
            "文章変更では成立しないこと。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_hold_continuation_variants_veto(self):
        # Local review of cafa1a7: a HOLD verdict counts
        # whatever follows it — a colon continuation, を維持 /
        # 継続, corner brackets, or a table cell — not only the
        # continuations an earlier whitelist enumerated.
        for line in ("- Dot 独立レビュー: HOLD: 修正待ち\n",
                     "- Dot 独立レビュー: HOLD を維持\n",
                     "- Dot 独立レビュー: HOLD 継続\n",
                     "- Dot 独立レビュー: 「HOLD」\n",
                     "| Dot 独立レビュー | HOLD |\n"):
            body = body_a() + line
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_hold_with_base_sha_still_vetoes(self):
        # Local review of cafa1a7: a SHA cited as a base object
        # ("HOLD（base `c310024a`）") is not bound to a head, so
        # the line is not another head's record and the HOLD on
        # it must not be scoped away.
        body = body_a() + f"- Dot 独立レビュー: HOLD（base `{HEAD_B[:7]}`）\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_planned_clear_with_no_particle_is_not_a_seat(self):
        # Local review of cafa1a7: "CLEAR の予定" mentions
        # CLEAR as a plan (の between the word and 予定); it is
        # not the seat's verdict.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR の予定\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_two_seats_back_to_back_on_one_line_count(self):
        # Local review of cafa1a7: "Muse: CLEAR、Dot: CLEAR"
        # records one verdict per seat on a single line; the
        # second verdict belongs to the seat named just before
        # it, not to the first seat again.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse: CLEAR、Dot: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_trailing_status_section_does_not_displace_record(self):
        # Local review of cafa1a7 (PR #497's shape): a trailing
        # 状態 section that binds the head and only points back
        # at the record ("ready check は上記") holds no evidence
        # and must not displace the ready check section.
        body = body_a() + ("\n## 状態\n\n"
                           f"Ready化しました（ready check は上記）。"
                           f"head `{HEAD_A}`。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_later_non_result_status_section_displaces_record(self):
        # Dot re-review of aa27e80 and the local combined
        # review (same point): a later section that binds the
        # current head and explicitly records a non-result
        # status ("Ready check: 保留" and its 未確認 / 未実施 /
        # 未完了 / 未成立 forms) is evidence, not a mere
        # cross-reference. It must displace the earlier
        # satisfaction section; otherwise the negation vetoes
        # never see it and the PR stays ready_gate.
        for word in ("保留", "未確認", "未実施", "未完了", "未成立"):
            body = body_a() + ("\n## 状態\n"
                               f"- 対象 head: `{HEAD_A}`\n"
                               f"- Ready check: {word}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", word)

    def test_later_decorated_hold_section_displaces_record(self):
        # Local combined review of 41c7af5 (P2-1): a later
        # section whose only verdict is a decorated HOLD
        # ("**HOLD**", "`HOLD`", "_HOLD_") was judged with the
        # decoration still on during section selection, so it
        # looked like a cross-reference and the earlier
        # satisfaction section stayed in force. Decoration is
        # stripped before sections are selected, and only a
        # cross-reference-only section is deferred, so the
        # decorated HOLD section is the latest state.
        for deco in ("**HOLD**", "`HOLD`", "_HOLD_", "*HOLD*"):
            body = body_a() + ("\n## ready check（更新）\n"
                               f"- 対象 head: `{HEAD_A}`\n"
                               f"- Dot 独立レビュー: {deco}"
                               "（P2 × 1）\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", deco)

    def test_later_rereview_status_section_displaces_record(self):
        # Local combined review of 41c7af5 (P3-1): a later
        # section recording that the check went back to a
        # non-result state ("Ready check: 再レビュー待ち" and
        # its レビュー待ち / やり直し / 取り消し / pending / NG
        # forms) holds no satisfaction evidence, but it is not
        # a cross-reference either, so it is the latest state
        # and the earlier satisfaction record no longer stands.
        for word in ("再レビュー待ち", "レビュー待ち", "やり直し",
                     "取り消し", "pending", "NG"):
            body = body_a() + ("\n## 状態\n"
                               f"- 対象 head: `{HEAD_A}`\n"
                               f"- Ready check: {word}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", word)

    def test_reference_marker_with_non_result_status_is_evidence(self):
        # Muse re-review of ba85917 (P2-1 residual): the
        # sent-back statuses above were missing from the
        # evidence vocabulary, so a later section combining a
        # cross-reference marker with one of them was misread
        # as reference-only and the earlier satisfaction
        # section stayed in force. The last case is Dot's P3
        # form (a reference word inside the ready check line
        # itself), which the same sharing covers.
        for line in ("前節参照。Ready check: 取り消し",
                     "上記のレビュー差し戻し。Ready check: pending",
                     "詳細は前節参照。Ready check: NG",
                     "前述のとおり差し戻し。Ready check: やり直し",
                     "前節の成立を取り消します",
                     "Ready check: 再レビュー待ち（上記修正反映後）"):
            body = body_a() + ("\n## 状態\n"
                               f"- 対象 head: `{HEAD_A}`\n"
                               f"- {line}\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)

    def test_non_result_status_for_other_head_does_not_displace(self):
        # The same non-result section aimed at a different
        # head is not the current head's record at all: the
        # satisfaction section for the current head stands.
        body = body_a() + ("\n## 状態\n"
                           f"- 対象 head: `{HEAD_B}`\n"
                           "- Ready check: 保留\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")

    def test_trailing_bookkeeping_section_does_not_displace(self):
        # Local combined review of f8ed97e (P3-2): a later
        # section that binds the head but records no verdict
        # at all (a 検証 / 変更履歴 section that merely
        # mentions the head, e.g. "head `...` で単体テスト
        # 成功") is bookkeeping, not a state change; it must
        # not displace the record section. Displacement is
        # reserved for evidence-bearing sections, and the
        # cross-reference fallback is unchanged.
        for section in ("## 検証\n\n- head `{h}` で単体テスト成功\n",
                        "## 変更履歴\n\n- head `{h}` に修正を反映\n"):
            body = body_a() + "\n" + section.format(h=HEAD_A)
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "ready_gate", section)

    def test_later_section_non_result_status_displaces(self):
        # Local combined review of bdf4669 (P3-2): two later
        # section shapes that record the current head's state
        # as a non-result were skipped as evidence-free, so
        # the earlier satisfaction stood (both were
        # review_wait at f8ed97e). "Ready check: 未達" is a
        # non-affirmative ready check line, and a target-head
        # line carrying a sent-back status states the bound
        # head's state in the same breath as binding it.
        # Neither contradicts the bookkeeping rule above:
        # both carry judgement vocabulary.
        for section in ("## 状態\n\n"
                        f"- 対象 head: `{HEAD_A}`\n"
                        "- Ready check: 未達\n",
                        "## 状態\n\n"
                        f"- 対象 head: `{HEAD_A}`"
                        "（再レビュー待ち）\n"):
            body = body_a() + "\n" + section
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", section)

    def test_successor_introduction_does_not_exempt_hold(self):
        # PR #22 / #27 shape (local review of f8ed97e, P3-3):
        # one section recounts an earlier round's HOLD and
        # then introduces the current head as the successor
        # （修正 head) whose complete record follows. This
        # exempted the HOLD at 610b9c1; the Dot reviews of
        # 610b9c1 and a85c9ae rejected successor introductions
        # as proof of supersession along with every other
        # signal short of a SHA binding, so the HOLD vetoes
        # now, fail-closed (the mentions in #22 / #27 carry
        # no SHA binding either).
        body = ("## レビュー記録\n"
                "- ローカル側レビュー: HOLD (必須 1 件)。\n"
                "Draft に戻して対応しました。\n"
                f"- 修正 head `{HEAD_A}`: 指摘に対応しました。\n"
                "- Muse 独立再レビュー: CLEAR（指摘なし）\n"
                "- Dot 独立再レビュー: CLEAR（指摘なし）\n"
                "- CI: 全ジョブ success\n"
                f"- 現行 head `{HEAD_A}` に対する ready check が"
                "成立しました。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # Control: the same HOLD recorded after the complete
        # record is the current state and still vetoes.
        body = body_a() + "- ローカル側レビュー: HOLD（必須 1 件）\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_current_hold_before_complete_record_still_vetoes(self):
        # Dot review of 610b9c1 (P2-1): a current, unresolved
        # HOLD does not become history merely because the
        # same section goes on to list a complete record.
        # Ordering alone proves no supersession: without an
        # old-round attribution on the HOLD's own line, a
        # successor-head introduction, or a fix statement
        # naming it, the HOLD is the section's current state.
        body = ("## レビュー記録（ready check）\n"
                f"- 現行 head: `{HEAD_A}`\n"
                "- ローカル側レビュー: HOLD（必須1件、修正待ち）\n"
                "- Muse 独立レビュー: CLEAR\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- CI: 全ジョブ success\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # A fix statement for a different HOLD does not exempt
        # an unrelated HOLD recorded before it either: the
        # statement names the nearest preceding verdict, not
        # any earlier one.
        body = ("## ready check\n"
                f"現行 head `{HEAD_A}` に対するレビュー結果:\n"
                "- ローカル側レビュー: HOLD（必須 1 件、対応未定）\n"
                "- Muse 独立レビュー: HOLD（P2-1）。"
                "今回の新 head はこの HOLD への修正です。\n"
                "- Muse 独立再レビュー: CLEAR（必須指摘なし）\n"
                "- Dot 独立レビュー: CLEAR（必須 0 件）\n"
                "- CI: 現行 head で全チェック success\n"
                "ready check 成立: 両席 CLEAR が揃い、CI も "
                "success のため。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # Attribution wording on the HOLD's own line does
        # not exempt it either (Dot review of a85c9ae: a
        # post-Ready review runs on the same head too, and
        # "前回と同様 HOLD、修正待ち" is a current HOLD by
        # the record's own wording). Without a binding to
        # another head's SHA, every one of these is the
        # section's current state.
        for hold_line in (
                "- Ready 後のローカル側レビュー: "
                "HOLD（必須1件、修正待ち）",
                "- 前回と同様 HOLD、修正待ち",
                "- 前 head へのローカル側レビュー: "
                "HOLD（必須1件）。全件対応済みです。"):
            body = ("## レビュー記録（ready check）\n"
                    f"- 現行 head: `{HEAD_A}`\n"
                    f"{hold_line}\n"
                    "- Muse 独立レビュー: CLEAR\n"
                    "- Dot 独立レビュー: CLEAR\n"
                    "- CI: 全ジョブ success\n"
                    "- ready check: 成立\n")
            state, _ = sd.parse_ready(body, HEAD_A, "成功")
            self.assertEqual(state, "review_wait", hold_line)

    def test_head_bound_resolved_hold_still_vetoes(self):
        # The last superseded-round exemption (P3-3(a)): a
        # HOLD bound to a different head's SHA whose own line
        # records a completed-form resolution was history at
        # 2f268e6. The Muse review of that head (P2-1)
        # showed the binding and the resolution need not
        # refer to the HOLD itself, and three rounds of
        # tightening the exemption each produced a new
        # bypassing shape, so it was withdrawn entirely: the
        # mention vetoes at both levels now, fail-closed.
        # Records of another head are excluded by section
        # selection and block scoping (see
        # test_per_head_subblocks_are_scoped), never by a
        # verdict-level exemption; and because this line
        # itself claims the resolution, fragment scoping
        # does not drop the HOLD fragment either.
        body = body_a() + (
            "- Dot 独立レビュー: head `bbbbbbb` に対して "
            "HOLD（P2×1）。その指摘は現行 head で修正済みです。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        record = ("- Muse 独立レビュー: CLEAR\n"
                  "- Dot 独立レビュー: CLEAR\n"
                  "- CI: 全ジョブ success\n"
                  "- ready check: 成立\n")
        bound = ("- Dot 独立レビュー: head `bbbbbbb` に対して "
                 "HOLD（P2×1）。その指摘は修正済みです。\n")
        self.assertTrue(
            sd.has_unresolved_hold(bound + record, HEAD_A))
        # Bound but recorded as unresolved: vetoes.
        bound_open = ("- Dot 独立レビュー: head `bbbbbbb` に"
                      "対して HOLD（P2×1、未解消）。\n")
        self.assertTrue(
            sd.has_unresolved_hold(bound_open + record, HEAD_A))
        # Resolved but not bound to another head: vetoes.
        unbound = ("- Dot 独立レビュー: HOLD（P2×1）。"
                   "その指摘は修正済みです。\n")
        self.assertTrue(
            sd.has_unresolved_hold(unbound + record, HEAD_A))

    def test_resolution_for_another_item_does_not_exempt_hold(self):
        # Muse review of 2f268e6, P2-1: the withdrawn
        # exemption's evidence — a foreign head SHA and a
        # completed-form resolution marker on the same line —
        # need not refer to the HOLD itself. Both shapes were
        # reproduced as ready_gate at 2f268e6; both veto now,
        # at the parse_ready level and in has_unresolved_hold
        # directly.
        record = ("- Muse 独立レビュー: CLEAR\n"
                  "- Dot 独立レビュー: CLEAR\n"
                  "- CI: 全ジョブ success\n"
                  "- ready check: 成立\n")
        forms = (
            # A HOLD stated for the current head, with an
            # old head's unrelated resolution recorded in
            # the same fragment.
            "- 現行 head のレビュー: HOLD、旧 head "
            "`bbbbbbb` の指摘は修正済みです。\n",
            # The HOLD itself recorded as unresolved
            # （修正待ち）; the line's resolution marker
            # resolves a different item.
            "- Dot: head `bbbbbbb` に対して HOLD（修正待ち）。"
            "別の件は修正済みです。\n",
            "- Dot（head `bbbbbbb`）: HOLD（修正待ち）、"
            "Muse 側の指摘は修正済みです。\n",
            # Completed-form resolution words in their
            # affirmative forms （解消した / 解消できている /
            # 修正済みで対応した） exempted a head-bound
            # HOLD while the exemption stood; they veto now.
            "- Dot 独立レビュー: head `bbbbbbb` で "
            "HOLD、解消した\n",
            "- Dot 独立レビュー: head `bbbbbbb` で "
            "HOLD、解消できている\n",
            "- Dot 独立レビュー: head `bbbbbbb` で "
            "HOLD、修正済みで対応した\n",
        )
        for line in forms:
            state, _ = sd.parse_ready(body_a() + line,
                                      HEAD_A, "成功")
            self.assertEqual(state, "review_wait", line)
            self.assertTrue(
                sd.has_unresolved_hold(line + record, HEAD_A),
                line)

    def test_hold_named_by_fix_statement_still_vetoes(self):
        # PR #29's shape (P3-3): the section records the
        # current head's complete record first, then recounts
        # the previous round, naming its HOLD and stating
        # that the new head is the fix for it ("今回の新 head
        # はこの HOLD への修正です"). This exempted the named
        # HOLD at 610b9c1 / a85c9ae; the Dot reviews rejected
        # fix statements as supersession proof too, so the
        # named verdict vetoes now, fail-closed.
        body = ("## ready check\n"
                f"現行 head `{HEAD_A}` に対するレビュー結果:\n"
                "- Muse 独立再レビュー: CLEAR（必須指摘なし）\n"
                "- Dot 独立再レビュー: CLEAR（必須 0 件）\n"
                "- CI: 現行 head で全チェック success\n"
                "ready check 成立: 現行 head に対する両席の"
                "再レビュー CLEAR が揃い、CI も success のため、"
                "Ready 化します。\n"
                "- Muse 独立レビュー: CLEAR（指摘なし）\n"
                "- Dot 独立レビュー: CLEAR（P1/P2 なし）\n"
                "- ローカル側レビュー: HOLD（必須 1 件）。\n"
                "今回の新 head はこの HOLD への修正です。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # The HOLD token that is only a fix statement's
        # object — with no verdict recorded anywhere — also
        # vetoes now. It was skipped while the section
        # recorded a complete record, until the local
        # combined review of bdf4669 (P2-2, next test) showed
        # the skip discarding a real verdict in the same
        # sentence; no verdict-level exemption remains.
        body = ("## ready check\n"
                f"現行 head `{HEAD_A}` に対するレビュー結果:\n"
                "- Muse 独立再レビュー: CLEAR（必須指摘なし）\n"
                "- Dot 独立再レビュー: CLEAR（必須 0 件）\n"
                "- CI: 現行 head で全チェック success\n"
                "ready check 成立: 現行 head に対する両席の"
                "再レビュー CLEAR が揃い、CI も success のため、"
                "Ready 化します。\n"
                "今回の新 head はこの HOLD への修正です。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_hold_sharing_a_sentence_with_fix_statement_vetoes(self):
        # Local combined review of bdf4669 (P2-2): the
        # verdict and the fix statement in one sentence —
        # the current head's review is HOLD （未解消） and the
        # same sentence announces the new head as its fix.
        # The fix-statement skip matched the statement's span
        # and discarded every HOLD inside it, this real one
        # included; it read ready_gate at bdf4669 and was
        # review_wait at f8ed97e.
        line = ("- 現行 head のレビュー: HOLD（未解消）、"
                "今回の新 head はこの HOLD への修正を"
                "予定しています。\n")
        record = ("- Muse 独立レビュー: CLEAR\n"
                  "- Dot 独立レビュー: CLEAR\n"
                  "- CI: 全ジョブ success\n"
                  "- ready check: 成立\n")
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                + record + line)
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        self.assertTrue(sd.has_unresolved_hold(line + record,
                                               HEAD_A))

    def test_first_round_hold_with_resolution_still_vetoes(self):
        # PR #531's shape (P3-3): a HOLD from the first round
        # （初回） recorded together with its resolution
        # （解消） in the same fragment. This was history at
        # 610b9c1 (attribution plus resolution in one
        # fragment); the Dot reviews of 610b9c1 and a85c9ae
        # rejected attribution wording as supersession proof,
        # so without a SHA binding the mention vetoes now,
        # fail-closed — for PR #531 itself as well.
        body = body_a() + ("- 初回は計画本文が読めず条件付き "
                           "HOLD、追加確認で解消。\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")
        # The attribution alone, with no recorded resolution
        # and no later complete record, still vetoes.
        body = body_a() + "- 初回は HOLD でした\n"
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "review_wait")

    def test_approval_equivalent_counts_as_seat_verdict(self):
        # PR #497 records its Muse seat as
        # "approval-equivalent" rather than CLEAR; that is the
        # seat's positive verdict in the operation's other
        # wording and counts under the same guards.
        body = ("## レビュー記録\n"
                f"- 対象 head: `{HEAD_A}`\n"
                "- Muse 独立レビュー: approval-equivalent"
                "（P1・P2なし）\n"
                "- Dot 独立レビュー: CLEAR\n"
                "- ready check: 成立\n")
        state, _ = sd.parse_ready(body, HEAD_A, "成功")
        self.assertEqual(state, "ready_gate")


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
            "| #42 | TASK-EXAMPLE-1 | Dot | ユーザー | 進行中 |\n", REPO)
        self.assertEqual(by_pr[(REPO, 42)]["task_id"], "TASK-EXAMPLE-1")
        self.assertEqual(by_pr[(REPO, 42)]["implementer"], "dot")

    def test_table_row_repo_qualified(self):
        by_pr, _ = sd.parse_ledger(
            "| #42 | TASK-EXAMPLE-1 | Dot | ユーザー | 進行中 |\n"
            "| example/other#42 | TASK-EXAMPLE-3 | Claude | ユーザー | 進行中 |\n",
            REPO)
        self.assertEqual(by_pr[(REPO, 42)]["task_id"], "TASK-EXAMPLE-1")
        self.assertEqual(
            by_pr[("example/other", 42)]["task_id"], "TASK-EXAMPLE-3")
        self.assertEqual(
            by_pr[("example/other", 42)]["implementer"], "claude")

    def test_section(self):
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-2\n- 担当: Claude\n- 対象: Issue #77 と Issue #78\n",
            REPO)
        self.assertEqual(by_issue[(REPO, 77)]["task_id"], "TASK-EXAMPLE-2")
        self.assertEqual(by_issue[(REPO, 78)]["implementer"], "claude")

    def test_section_repo_qualified(self):
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-4\n- 担当: Dot\n"
            "- 対象: example/other Issue #43 と Issue #44、"
            "example/other#45\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["task_id"], "TASK-EXAMPLE-4")
        self.assertEqual(by_issue[(REPO, 44)]["task_id"], "TASK-EXAMPLE-4")
        self.assertEqual(
            by_issue[("example/other", 45)]["implementer"], "dot")
        self.assertNotIn((REPO, 43), by_issue)
        self.assertNotIn(("example/other", 44), by_issue)

    def test_same_number_different_repos_stay_separate(self):
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-5\n- 担当: Dot\n"
            "- 対象: example/other Issue #43\n"
            "## TASK-EXAMPLE-6\n- 担当: Claude\n"
            "- 対象: Issue #43\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["implementer"], "dot")
        self.assertEqual(by_issue[(REPO, 43)]["implementer"], "claude")

    def test_table_row_repo_qualified_with_space(self):
        by_pr, _ = sd.parse_ledger(
            "| example/other #42 | TASK-EXAMPLE-7 | Dot | "
            "ユーザー | 進行中 |\n",
            REPO)
        self.assertEqual(
            by_pr[("example/other", 42)]["task_id"], "TASK-EXAMPLE-7")
        self.assertEqual(
            by_pr[("example/other", 42)]["implementer"], "dot")

    def test_section_path_tail_is_not_a_qualifier(self):
        # "a/b/c Issue #42" on a prose line: prose lines are
        # never scanned, so no entry is created at all.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-12\n- 担当: Dot\n"
            "- 参考: a/b/c Issue #42\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_url_fragment_is_not_a_reference(self):
        # Path and URL fragments on prose lines are not Issue
        # references; prose is never scanned.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-8\n- 担当: Dot\n"
            "- 参考: https://example.com/a/b#12 と a/b/c#42、"
            "https://example.com/owner/repo#12\n"
            "- 参考: https://example.com/a/b Issue #43\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_glued_label_qualifier_is_recognized(self):
        # A qualifier written right after an item label (no
        # space after the label colon) is a legitimate qualified
        # reference, in both the "Issue" form and the "#" form.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-13\n- 担当: Dot\n"
            "- 対象:example/other Issue #43\n"
            "- 対象:example/other#44\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["task_id"],
            "TASK-EXAMPLE-13")
        self.assertEqual(
            by_issue[("example/other", 44)]["task_id"],
            "TASK-EXAMPLE-13")

    def test_section_number_must_not_run_into_word(self):
        # "owner/repo#43oops" and "owner/repo Issue #44oops"
        # are not references to #43, even on a target line.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-14\n- 担当: Dot\n"
            "- 対象: example/other#43oops と "
            "example/other Issue #44oops\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_table_row_qualifier_case_insensitive(self):
        # A qualifier written in a different case than the
        # target repository still keys to that repository.
        by_pr, _ = sd.parse_ledger(
            "| Example/Other#42 | TASK-EXAMPLE-16 | Dot | "
            "ユーザー | 進行中 |\n"
            "| EXAMPLE/OTHER #43 | TASK-EXAMPLE-17 | Claude | "
            "ユーザー | 進行中 |\n",
            REPO)
        self.assertEqual(
            by_pr[("example/other", 42)]["task_id"], "TASK-EXAMPLE-16")
        self.assertEqual(
            by_pr[("example/other", 43)]["task_id"], "TASK-EXAMPLE-17")

    def test_section_qualifier_case_insensitive(self):
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-18\n- 担当: Dot\n"
            "- 対象: Example/Other Issue #43 と EXAMPLE/OTHER#44\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["task_id"],
            "TASK-EXAMPLE-18")
        self.assertEqual(
            by_issue[("example/other", 44)]["task_id"],
            "TASK-EXAMPLE-18")
        self.assertNotIn((REPO, 43), by_issue)

    def test_default_repo_case_is_normalised(self):
        # The --ledger-repo value itself may carry the formal
        # capitalisation; unqualified entries must still key
        # to the same normalised form the cards look up.
        by_pr, by_issue = sd.parse_ledger(
            "| #42 | TASK-EXAMPLE-19 | Dot | ユーザー | 進行中 |\n"
            "## TASK-EXAMPLE-20\n- 担当: Claude\n"
            "- 対象: Issue #43\n",
            "Example/Widgets")
        self.assertEqual(by_pr[(REPO, 42)]["task_id"],
                         "TASK-EXAMPLE-19")
        self.assertEqual(by_issue[(REPO, 43)]["task_id"],
                         "TASK-EXAMPLE-20")

    def test_section_trailing_slash_path_is_not_assigned(self):
        # A bare reference right after a path that ends with a
        # slash ("https://host/a/b/", "a/b/c/") belongs to a
        # qualifier that could not be recognized; it is dropped
        # (fail-closed) instead of falling back to the default
        # repository, also on a target line.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-21\n- 担当: Dot\n"
            "- 対象: https://host/a/b/ Issue #43\n"
            "- 対象: a/b/c/ Issue #44\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_backticked_qualifier_is_recognized(self):
        # A qualifier wrapped in backticks as Markdown
        # decoration ("`owner/repo` Issue #n", "`owner/repo#n`")
        # is an explicit qualified reference, not a bare one:
        # the closing backtick must not push it onto the
        # default repository.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-22\n- 担当: Dot\n"
            "- 対象: `Example/Other` Issue #43 と "
            "`example/other#44`、`example/other`#45\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["task_id"],
            "TASK-EXAMPLE-22")
        self.assertEqual(
            by_issue[("example/other", 44)]["task_id"],
            "TASK-EXAMPLE-22")
        self.assertEqual(
            by_issue[("example/other", 45)]["task_id"],
            "TASK-EXAMPLE-22")
        self.assertNotIn((REPO, 43), by_issue)
        self.assertEqual(len(by_issue), 3)

    def test_section_backticked_url_prefix_is_dropped(self):
        # A bare reference in front of which a backticked URL
        # or path stands belongs to a qualifier that could
        # not be recognized; it is dropped (fail-closed)
        # instead of falling back to the default repository,
        # exactly like the undecorated form, also on a target
        # line.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-23\n- 担当: Dot\n"
            "- 対象: `https://host/a/b/` Issue #43\n"
            "- 対象: `https://host/a/b` Issue #44\n"
            "- 対象: `a/b/c` Issue #45\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_backticked_trailing_slash_path(self):
        # The closing-backtick form and the plain form of a
        # trailing-slash path prefix behave the same: both
        # bare references are dropped, also on target lines.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-24\n- 担当: Dot\n"
            "- 対象: https://host/a/b/ Issue #43\n"
            "- 対象: `https://host/a/b/` Issue #44\n"
            "- 対象: a/b/c/ Issue #45\n"
            "- 対象: `a/b/c/` Issue #46\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_url_query_fragment_prefix_is_dropped(self):
        # A bare reference in front of which a URL carrying a
        # query or a fragment stands belongs to a qualifier
        # that could not be recognized. The "?" and "#"
        # characters fall outside the path-tail alphabet, so
        # the URL-tail check drops these (fail-closed) instead
        # of letting them fall back to the default repository,
        # in the plain and the backticked form alike, also on
        # target lines.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-28\n- 担当: Dot\n"
            "- 対象: https://github.com/Example/Other"
            "?tab=readme-ov-file Issue #43\n"
            "- 対象: `https://github.com/Example/Other"
            "?tab=readme-ov-file` Issue #44\n"
            "- 対象: https://github.com/Example/Other#readme "
            "Issue #45\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_backticked_qualifier_after_path_not_rematched(self):
        # A decorated form on a prose line is never read in
        # the first place, so nothing about it can be
        # re-matched from inside the backticks either. The
        # standalone decorated form on a target line keeps
        # working.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-29\n- 担当: Dot\n"
            "- 参考: path/to/`Example/Other#43`\n"
            "- 対象: `example/other#44`\n",
            REPO)
        self.assertNotIn(("example/other", 43), by_issue)
        self.assertNotIn((REPO, 43), by_issue)
        self.assertEqual(
            by_issue[("example/other", 44)]["task_id"],
            "TASK-EXAMPLE-29")
        self.assertEqual(len(by_issue), 1)

    def test_section_reference_off_target_line_is_not_scanned(self):
        # A reference that spilled onto the line after a
        # target line is prose, not a declaration: only the
        # target lines themselves are read, so a bare
        # reference at the head of the next line creates no
        # entry, whatever the previous line ends with.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-25\n- 担当: Dot\n"
            "- 対象: https://host/a/b/\n"
            "Issue #43\n"
            "- 対象: example/other\n"
            "Issue #44\n"
            "- 対象: `https://host/a/b/`\n"
            "Issue #45\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_bare_issue_without_prefix_uses_default(self):
        # A bare reference with nothing in front of it on a
        # target line belongs to the default repository.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-26\n- 担当: Claude\n"
            "- 対象: Issue #43\n"
            "- 対象: Issue #44\n",
            REPO)
        self.assertEqual(by_issue[(REPO, 43)]["task_id"],
                         "TASK-EXAMPLE-26")
        self.assertEqual(by_issue[(REPO, 44)]["task_id"],
                         "TASK-EXAMPLE-26")
        self.assertEqual(len(by_issue), 2)

    def test_section_prose_mentions_are_never_scanned(self):
        # Every decorated or URL-shaped mention that used to
        # be mis-assigned out of section prose — Markdown
        # links, autolinks, query-string values, backticked
        # qualifiers, plain qualified and bare mentions on
        # non-target lines — creates no entry at all, because
        # prose lines are never read. Only the target line at
        # the end declares a relationship.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-30\n- 担当: Dot\n"
            "- 参考: <https://github.com/Example/Other> "
            "Issue #43\n"
            "- 参考: [other](https://github.com/Example/Other) "
            "Issue #44\n"
            "- 参考: https://github.com/Example/Other"
            "?repo=Example/Other#45\n"
            "- 参考: https://github.com/Example/Other"
            "?repo=Example/Other Issue #46\n"
            "- 参考: https://github.com/Example/Other"
            "?tab=readme-ov-file Issue #47\n"
            "- 参考: https://github.com/Example/Other#readme "
            "Issue #48\n"
            "- 参考: `Example/Other` Issue #49 と "
            "example/other#50、Issue #51\n"
            "- 状態: example/other Issue #52 の対応中。"
            "詳細は Issue #53 を参照\n"
            "Issue #54\n"
            "- 対象: Issue #55\n",
            REPO)
        self.assertEqual(by_issue, {
            (REPO, 55): {"task_id": "TASK-EXAMPLE-30",
                         "implementer": "dot",
                         "impl_label": "Dot"}})

    def test_section_multiple_target_lines(self):
        # Every target line in a section counts (the real
        # ledger lists one Issue per target line when a task
        # owns several).
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-31\n"
            "- 対象: Issue #43\n"
            "- 対象: example/other Issue #44\n"
            "- 担当: Claude\n",
            REPO)
        self.assertEqual(by_issue[(REPO, 43)]["task_id"],
                         "TASK-EXAMPLE-31")
        self.assertEqual(
            by_issue[("example/other", 44)]["implementer"],
            "claude")
        self.assertEqual(len(by_issue), 2)

    def test_section_target_label_must_be_exact(self):
        # A label that merely starts with the same characters
        # ("対象外", out of scope) is not a target line, and
        # its references are prose.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-32\n- 担当: Dot\n"
            "- 対象外: Issue #43\n"
            "- 対象範囲: example/other Issue #44\n"
            "- 対象: Issue #45\n",
            REPO)
        self.assertEqual(by_issue, {
            (REPO, 45): {"task_id": "TASK-EXAMPLE-32",
                         "implementer": "dot",
                         "impl_label": "Dot"}})

    def test_section_target_line_fullwidth_colon(self):
        # The target label also accepts a full-width colon.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-33\n- 担当: Dot\n"
            "- 対象： Issue #43\n",
            REPO)
        self.assertEqual(by_issue[(REPO, 43)]["task_id"],
                         "TASK-EXAMPLE-33")

    def test_section_without_target_line_has_no_entries(self):
        # A section whose target line names no Issue (here a
        # file path) and whose prose mentions Issues declares
        # nothing: the prose mentions are not targets.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-34\n"
            "- 対象: example/widgets `.github/workflows/x.yml`\n"
            "- 担当: Muse\n"
            "- 状態: Issue #43 の対応と Issue #44 の確認が済んだ\n",
            REPO)
        self.assertEqual(by_issue, {})

    def test_section_mixed_decorated_references(self):
        # Decorated qualified, bare and unrecognizable
        # references mixed in one section are told apart:
        # each lands where it belongs, and the unrecognizable
        # ones produce no entry at all.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-27\n- 担当: Claude\n"
            "- 対象: `example/other` Issue #43 と Issue #44、"
            "example/other#45\n"
            "- 参考: `https://host/a/b/` Issue #46\n"
            "- 参考: https://host/a/b/\n"
            "Issue #47\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["implementer"],
            "claude")
        self.assertEqual(by_issue[(REPO, 44)]["implementer"],
                         "claude")
        self.assertEqual(
            by_issue[("example/other", 45)]["implementer"],
            "claude")
        for num in (46, 47):
            self.assertNotIn((REPO, num), by_issue)
            self.assertNotIn(("example/other", num), by_issue)
        self.assertEqual(len(by_issue), 3)

    def test_section_mixed_references(self):
        # Qualified, bare and unrecognizable references mixed
        # in one section: only the first two produce entries.
        _, by_issue = sd.parse_ledger(
            "## TASK-EXAMPLE-15\n- 担当: Claude\n"
            "- 対象: example/other Issue #43 と Issue #44\n"
            "- 参考: https://example.com/a/b Issue #45\n",
            REPO)
        self.assertEqual(
            by_issue[("example/other", 43)]["implementer"],
            "claude")
        self.assertEqual(by_issue[(REPO, 44)]["implementer"],
                         "claude")
        self.assertNotIn(("example/other", 45), by_issue)
        self.assertNotIn((REPO, 45), by_issue)
        self.assertEqual(len(by_issue), 2)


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
        cards = sd.repo_cards(REPO, {}, {(REPO, 31): led}, {}, {},
                              self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-LEDGER-1")
        self.assertEqual(cards[0]["waiting_on"], "claude")

    def test_ledger_entry_for_other_repo_does_not_leak(self):
        # A ledger entry keyed to another repository must not
        # assign this repository's same-numbered Issue; the entry
        # for this repository does.
        led = {"task_id": "TASK-OTHER-1", "implementer": "dot",
               "impl_label": "Dot"}
        self.issues = [make_issue(43)]
        cards = sd.repo_cards(REPO, {}, {},
                              {("example/other", 43): led}, {},
                              self.now)
        self.assertIsNone(cards[0]["task_id"])
        self.assertEqual(cards[0]["waiting_on"], "unknown")
        cards = sd.repo_cards(REPO, {}, {}, {(REPO, 43): led}, {},
                              self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-OTHER-1")
        self.assertEqual(cards[0]["waiting_on"], "dot")


    def test_ledger_key_case_mismatch_still_assigns(self):
        # Ledger maps keyed in a different case than the target
        # repository (and vice versa) must still join, while the
        # card keeps the repository spelling it was built for.
        led = {"task_id": "TASK-CASE-1", "implementer": "dot",
               "impl_label": "Dot"}
        self.issues = [make_issue(43)]
        cards = sd.repo_cards(REPO, {}, {},
                              {("EXAMPLE/WIDGETS", 43): led}, {},
                              self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-CASE-1")
        self.assertEqual(cards[0]["repo"], REPO)
        # Target side carrying the formal capitalisation.
        cards = sd.repo_cards("Example/Widgets", {}, {},
                              {(REPO, 43): led}, {}, self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-CASE-1")
        self.assertEqual(cards[0]["repo"], "Example/Widgets")
        # Same for a PR-table entry.
        self.prs = [make_pr(31, draft=True)]
        cards = sd.repo_cards(REPO, {},
                              {("Example/Widgets", 31): led}, {}, {},
                              self.now)
        self.assertEqual(cards[0]["task_id"], "TASK-CASE-1")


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
        cards = sd.repo_cards(REPO, {},
                              {(REPO, 10): led, (REPO, 11): led}, {}, {},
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
        cards = sd.repo_cards(REPO, {}, {(REPO, 10): led},
                              {(REPO, 3): led}, {}, self.now)
        self.assertEqual(len(cards), 1)
        self.assertEqual(
            {(i["kind"], i["number"]) for i in cards[0]["items"]},
            {("pr", 10), ("issue", 3)})

    def test_different_tasks_stay_separate(self):
        self.prs = [make_pr(10, draft=True), make_pr(11, draft=True)]
        cards = sd.repo_cards(
            REPO, {},
            {(REPO, 10): {"task_id": "TASK-A", "implementer": None,
                          "impl_label": None},
             (REPO, 11): {"task_id": "TASK-B", "implementer": None,
                          "impl_label": None}},
            {}, {}, self.now)
        self.assertEqual(len(cards), 2)


class LedgerScopeTest(unittest.TestCase):
    """Ledger entries land only on the repository they name.

    Unqualified entries belong to --ledger-repo; an entry qualified
    with another repository's name applies to that repository, and
    never leaks onto a same-numbered Issue/PR elsewhere.
    """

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

    def test_qualified_row_applies_to_its_own_repo(self):
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("| example/other#1 | TASK-EXAMPLE-10 | Claude | "
                    "ユーザー | 進行中 |\n")
        with redirect_stdout(io.StringIO()):
            sd.main()
        with open(self.snapshot, encoding="utf-8") as f:
            data = json.load(f)
        by_repo = {c["repo"]: c for c in data["cards"]}
        self.assertEqual(by_repo["example/other"]["task_id"],
                         "TASK-EXAMPLE-10")
        self.assertEqual(by_repo["example/other"]["waiting_on"],
                         "claude")
        self.assertIsNone(by_repo["example/widgets"]["task_id"])

    def test_case_mismatched_qualifier_applies_to_its_own_repo(self):
        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": [], "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": [make_issue(1)],
                        "truncated": False}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"status": "completed", "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("## TASK-EXAMPLE-22\n- 担当: Claude\n"
                    "- 対象: Example/Other Issue #1\n")
        with redirect_stdout(io.StringIO()):
            sd.main()
        with open(self.snapshot, encoding="utf-8") as f:
            data = json.load(f)
        by_repo = {c["repo"]: c for c in data["cards"]}
        self.assertEqual(by_repo["example/other"]["task_id"],
                         "TASK-EXAMPLE-22")
        self.assertIsNone(by_repo["example/widgets"]["task_id"])

    def test_main_with_capitalised_target_and_ledger_repo(self):
        # --repos and --ledger-repo carrying the formal
        # capitalisation: the unqualified entry still joins,
        # and the card keeps the configured spelling.
        sys.argv = ["sync_dashboard.py", "--gh-api", "dummy",
                    "--watch-json", self.watch,
                    "--ledger-md", self.ledger,
                    "--snapshot", self.snapshot,
                    "--repos", "Example/Widgets",
                    "--ledger-repo", "EXAMPLE/WIDGETS"]
        with redirect_stdout(io.StringIO()):
            sd.main()
        with open(self.snapshot, encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data["cards"]), 1)
        card = data["cards"][0]
        self.assertEqual(card["repo"], "Example/Widgets")
        self.assertEqual(card["task_id"], "TASK-EXAMPLE-9")

    def test_qualified_section_applies_to_its_own_repo(self):
        def stub(*args):
            if args[0] == "pr-list":
                return {"status": 200, "pulls": [], "truncated": False}
            if args[0] == "issue-list":
                return {"status": 200, "issues": [make_issue(1)],
                        "truncated": False}
            if args[0] == "checks":
                return {"status": 200, "check_runs": [
                    {"status": "completed", "conclusion": "success"}]}
            raise AssertionError(args)
        sd.gh = stub
        with open(self.ledger, "w", encoding="utf-8") as f:
            f.write("## TASK-EXAMPLE-11\n- 担当: Claude\n"
                    "- 対象: example/other Issue #1\n")
        with redirect_stdout(io.StringIO()):
            sd.main()
        with open(self.snapshot, encoding="utf-8") as f:
            data = json.load(f)
        by_repo = {c["repo"]: c for c in data["cards"]}
        self.assertEqual(by_repo["example/other"]["task_id"],
                         "TASK-EXAMPLE-11")
        self.assertEqual(by_repo["example/other"]["waiting_on"],
                         "claude")
        self.assertIsNone(by_repo["example/widgets"]["task_id"])
        self.assertEqual(by_repo["example/widgets"]["waiting_on"],
                         "unknown")


if __name__ == "__main__":
    unittest.main()

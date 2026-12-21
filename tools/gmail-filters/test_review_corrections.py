"""Publication, exclusion-collision, report and resumption regressions."""

from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
import io
from pathlib import Path
import unittest
from unittest.mock import patch

import gmail_filters
import planner
import selfcheck
import vault
from filters_xml import render_import
from test_planner import entry
from test_regressions import outcome
from test_vault import item


class ReviewCorrections(unittest.TestCase):
    """Cover accepted L review findings using synthetic data only."""

    def run_update(self, collected, renderer=None):
        """Invoke the command with captured diagnostics and publication mocked at its boundary."""
        with patch.object(gmail_filters, "require_supported_platform"), patch.object(
                gmail_filters, "load_filters", return_value=[]), patch.object(
                gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                gmail_filters, "read_vault", return_value=(collected, 0)), patch.object(
                gmail_filters, "publish_outputs") as publish, patch.object(
                gmail_filters, "render_import", side_effect=renderer or render_import), \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as error:
            code = gmail_filters.main(["update", "--domain", "example.com", "--filters", "input",
                                       "--report", "report", "--output-xml", "output"])
        return code, output.getvalue(), error.getvalue(), publish

    def test_xml_forbidden_values_are_item_errors(self):
        """Reject forbidden XML scalars in labels and conditions without failing the whole command."""
        for character in ("\ufffe", "\uffff", "\ud800", "\udfff"):
            for value in ("Sample" + character, "Sample | One" + character):
                for address in ("a@example.com", ""):
                    with self.subTest(character=repr(character), value=repr(value), address=address):
                        result = self.run_update({address: [("Service", value)]})
                        self.assertEqual(result[0], 1)
                        self.assertIn("INVALID_VALUE=1", result[1])
                        self.assertEqual(result[2], "")
                        self.assertEqual(len(result[3].call_args.args[0]), 1)

    def test_exact_xml_round_trip_and_render_failure(self):
        """Refuse malformed bytes, valid but wrong bytes, and renderer exceptions before publication."""
        def rendering_failure(filters):
            """Simulate a renderer failure carrying confidential-looking details."""
            raise UnicodeError("SECRET_SENTINEL")

        for renderer in (lambda filters: b"<broken", lambda filters: render_import([]),
                         rendering_failure):
            result = self.run_update({"a@example.com": [("Service", "Sample")]}, renderer)
            self.assertEqual(result[:3], (2, "", "SELF_CHECK_FAILED\n"))
            result[3].assert_not_called()
        result = self.run_update({"a@example.com": [("Service", "Sample")]})
        self.assertEqual(result[0], 0)
        self.assertEqual(len(result[3].call_args.args[0]), 2)

    def test_collisions_leave_target_unchanged(self):
        """Refuse self/cross-address exclusions per target and keep other labels independent."""
        for before in ([], [entry(label="L", subject="Original")]):
            for collected in ({"new@example.com": [("Service", "L | -from:new@example.com"),
                                                      ("Other", "Other")]},
                              {"new@example.com": [("Service", "L | -from:b@example.com")],
                               "b@example.com": [("Other", "L"), ("Other", "Other")]}):
                result = outcome(planner.plan, before, collected, "example.com")
                self.assertEqual(result[0], "OK")
                after, decisions = result[1]
                self.assertEqual(after[:len(before)], before)
                self.assertFalse(any(row["properties"].get("label") == "L" for row in after[len(before):]))
                self.assertTrue(any(row[2] == "NEW_LABEL" and row[1] == "Other" for row in decisions))
                self.assertTrue(all(row[2] == "UNSUPPORTED_FILTER" for row in decisions if row[1] == "L"))
                self.assertEqual((after, decisions), planner.plan(before,
                    dict(reversed(list(collected.items()))), "example.com"))
                result = self.run_update(collected)
                self.assertEqual(result[0], 1)
                self.assertIn("UNSUPPORTED_FILTER", result[1])

    def test_report_inherited_actions_section(self):
        """Show destructive and forwarding actions only under the changed filter section."""
        before = [entry(label="Sample", subject="Original", shouldTrash="true", shouldArchive="true",
                        forwardTo="sink@example.invalid")]
        collected = {"a@example.com": [("Service", "Sample")]}
        after, decisions = planner.plan(before, collected, "example.com")
        report = gmail_filters.render_report(before, after, decisions, collected, "UPDATE_READY",
                                              Counter(ADDED=1), 0).decode()
        section = report.split("変更したフィルタ\n", 1)[1].split("【新しいラベル", 1)[0]
        line = next(line for line in section.splitlines() if line.startswith("継承する動作: "))
        self.assertIn('"shouldTrash": "true"', line)
        self.assertIn('"shouldArchive": "true"', line)
        self.assertIn('"forwardTo": "sink@example.invalid"', line)
        self.assertNotIn('"label"', line)

    def test_readme_sync_at_resumption(self):
        """Keep synchronization and failure-stop instructions on every resumption route."""
        text = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        self.assertIn('bw sync &&\npython3 "$scripts/add_label_fields.py"', text)
        self.assertIn('bw sync &&\nbw list items |', text)
        self.assertIn("毎回の preview と `--apply` の直前に必須", text)
        self.assertIn("同期が失敗したら再開せず止めます", text)
        for code in ("CONFIRMED", "BW_FAILED_数値", "INTERRUPTED / INTERNAL_ERROR / VERIFY_FAILED"):
            row = next(line for line in text.splitlines() if line.startswith("| " + code + " |"))
            self.assertIn("bw sync", row)
            self.assertIn("停止", row)


    def test_dropped_collision_keeps_existing_recipient_done(self):
        """Keep a truthful DONE and explain the rejected addition when its exclusion collides."""
        before = [entry(label="L", to="b@example.com")]
        collected = {"b@example.com": [("Existing service", "L")],
                     "n@example.com": [("New service", "L | -from:b@example.com")]}
        result = outcome(planner.plan, before, collected, "example.com")
        self.assertEqual(result[0], "OK")
        after, decisions = result[1]
        self.assertEqual(after, before)
        by_address = {row[0]: row for row in decisions}
        self.assertEqual(by_address["b@example.com"][2], "DONE")
        self.assertEqual(by_address["n@example.com"][2], "UNSUPPORTED_FILTER")
        self.assertIn("否定", by_address["n@example.com"][3])
        self.assertIn("衝突", by_address["n@example.com"][3])
        self.assertEqual((after, decisions), planner.plan(before,
            dict(reversed(list(collected.items()))), "example.com"))
        report = gmail_filters.render_report(before, after, decisions, collected, "NO_CHANGE",
                                              Counter(DONE=1, UNSUPPORTED_FILTER=1), 0).decode()
        section = report.split("反映しなかった指定\n", 1)[1].split("未設定・参照のみ", 1)[0]
        row = next(line for line in section.splitlines() if '"address": "n@example.com"' in line)
        self.assertIn('"code": "UNSUPPORTED_FILTER"', row)
        self.assertIn("条件内の否定が対象の宛先と衝突しています", row)

    def test_runtime_renderer_failure_is_self_check_failure(self):
        """Contain non-ValueError renderer failures without publishing either output."""
        def rendering_failure(filters):
            """Raise a RuntimeError containing details that must stay out of diagnostics."""
            raise RuntimeError("SECRET_SENTINEL")

        result = self.run_update({"a@example.com": [("Service", "Sample")]}, rendering_failure)
        self.assertEqual(result[:3], (2, "", "SELF_CHECK_FAILED\n"))
        result[3].assert_not_called()


    def test_preexisting_collisions_do_not_block_new_recipient(self):
        """Keep old contradictory conditions intact and reject only newly created collisions."""
        cases = [(entry(label="L", hasTheWord="to:me@example.com -from:me@example.com"),
                  "((to:me@example.com -from:me@example.com)) OR to:(new@example.com)"),
                 (entry(label="L", to="me@example.com", hasTheWord="-from:me@example.com"),
                  "(to:(me@example.com) (-from:me@example.com)) OR to:(new@example.com)")]
        for original, expected in cases:
            with self.subTest(original=original):
                before = [original]
                collected = {"new@example.com": [("Service", "L")]}
                result = outcome(planner.plan, before, collected, "example.com")
                self.assertEqual(result[0], "OK")
                after, decisions = result[1]
                self.assertEqual(decisions[0][2], "ADDED")
                self.assertEqual(after[0]["id"], original["id"])
                self.assertEqual(after[0]["properties"], {"label": "L", "hasTheWord": expected})
                self.assertEqual(outcome(selfcheck.check_plan, before, after, decisions,
                                        collected, "example.com"), ("OK", None))
                additions = [
                    {"new@example.com": [("Service", "L | -from:new@example.com")]},
                    {"new@example.com": [("Service", "L | -from:b@example.com")],
                     "b@example.com": [("Other service", "L")]}]
                for colliding in additions:
                    rejected, rejected_decisions = planner.plan(before, colliding, "example.com")
                    self.assertEqual(rejected, before)
                    self.assertTrue(all(row[2] == "UNSUPPORTED_FILTER" for row in rejected_decisions))
                    self.assertEqual((rejected, rejected_decisions), planner.plan(before,
                        dict(reversed(list(colliding.items()))), "example.com"))

    def test_no_address_validates_values_before_joining(self):
        """Validate each addressless item's original values, not its report display text."""
        for values, status in ((("A" * 150, "B" * 150), "NO_ADDRESS"),
                               (("Sample", "(invalid"), "INVALID_VALUE"),
                               (("(First", "Second)"), "INVALID_VALUE")):
            with self.subTest(values=values):
                candidate = item(username="outside@example.invalid")
                candidate["fields"] = [{"name": "gmail-label", "type": 0, "value": value}
                                       for value in values]
                collected, _ = vault.read_vault([candidate], "example.com")
                result = outcome(planner.plan, [], collected, "example.com")
                self.assertEqual(result[0], "OK")
                after, decisions = result[1]
                self.assertEqual(after, [])
                self.assertEqual(len(decisions), 1)
                self.assertEqual(decisions[0][2], status)
                if status == "NO_ADDRESS":
                    self.assertEqual(decisions[0][3], ("Sample service", " / ".join(values)))
                else:
                    self.assertEqual(decisions[0][3], ("Sample service", values))

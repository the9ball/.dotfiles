"""Publication, exclusion-collision, report and resumption regressions."""

from collections import Counter
import ast
from contextlib import redirect_stdout, redirect_stderr
import io
import re
from pathlib import Path
import unittest
from unittest.mock import patch

import gmail_filters
import planner
import selfcheck
import vault
from test_planner import entry
from test_regressions import outcome
from test_vault import item


class ReviewCorrections(unittest.TestCase):
    """Cover accepted L review findings using synthetic data only."""

    def test_readme_api_code_coverage(self):
        """Require a dedicated API table row for each source-derived diagnostic or status."""
        root = Path(__file__).parent
        modules = ('sync_engine', 'sync_filters', 'gmail_api', 'api_model',
                   'safe_io', 'vault', 'planner', 'selfcheck', 'gmail_filters',
                   'sync_settings', 'bitwarden')
        non_codes = {'DELETE', 'GET', 'POST', 'CATEGORY_', 'IMPORTANT', 'INBOX',
                     'SPAM', 'STARRED', 'TRASH', 'UNREAD', 'AND', 'OR',
                     'O_BINARY', 'O_CLOEXEC', 'O_NONBLOCK'}
        codes = set()
        for module in modules:
            tree = ast.parse((root / (module + '.py')).read_text(encoding='utf-8'))
            # XML file reading is not called by the API CLI; its stream reader is included.
            if module == 'safe_io':
                tree.body = [node for node in tree.body if not (
                    isinstance(node, ast.FunctionDef) and node.name == 'read_bounded')]
            found = {node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and re.fullmatch(r'[A-Z][A-Z_]+', node.value)} - non_codes
            # Each module defines codes, so an empty result means that the extraction is broken.
            self.assertTrue(found, module)
            codes |= found
        # Known codes guard against an extraction that finds only some of them.
        for code in ('APPLIED', 'RECOVERED', 'MISMATCH', 'CLIENT_NOT_FOUND', 'AUTHORIZATION_FAILED',
                     'UNSAFE_TOKEN_CACHE', 'NO_ADDRESS', 'INVALID_VALUE', 'SELF_CHECK_FAILED', 'INTERNAL_ERROR'):
            self.assertIn(code, codes)
        table = (root / 'README.md').read_text(encoding='utf-8').split(
            '## API-tool code reference', 1)[1].split('\n## ', 1)[0]
        documented = set(re.findall(r'^\| `([A-Z_]+)` \|', table, re.MULTILINE))
        self.assertFalse(codes - documented, sorted(codes - documented))

    def test_readme_sync_at_resumption(self):
        """Keep shared input rules, synchronization and journal recovery in documented usage."""
        text = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        self.assertIn('## gmail-label の書き方', text)
        self.assertEqual(text.count('[gmail-label format](#gmail-label-の書き方)'), 2)
        section = text.split('## Bitwarden label-field maintenance (`add_label_fields.py`)', 1)[1]
        self.assertIn('bw sync &&\npython3 "$SCRIPT_PATH/add_label_fields.py"', section)
        self.assertIn('--apply --limit 1 --journal pending-item.txt', section)
        self.assertIn('--journal pending-item.txt --confirm-item', section)
        self.assertIn("毎回の preview と `--apply` の直前に必須", section)
        self.assertIn("同期が失敗したら再開せず止めます", section)
        self.assertIn("journal がなければ、未確認の書き込みはありません", section)
        self.assertIn("journal がある場合だけ", section)
        for code in ("CONFIRMED", "BW_FAILED_数値", "INTERRUPTED / INTERNAL_ERROR / VERIFY_FAILED"):
            row = next(line for line in section.splitlines() if line.startswith("| " + code + " |"))
            self.assertIn("bw sync", row)
            self.assertIn("停止", row)
        for code in ("UNSAFE_ITEM", "UNVERIFIED_ITEM"):
            row = next(line for line in section.splitlines() if line.startswith("| " + code + " |"))
            self.assertIn("アプリ", row)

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

    def test_xml_forbidden_values_are_item_errors(self):
        """Reject forbidden scalars per item without producing filter entries."""
        for character in ("\ufffe", "\uffff", "\ud800", "\udfff"):
            for value in ("Sample" + character, "Sample | One" + character):
                for address in ("a@example.com", ""):
                    after, decisions = planner.plan([], {address: [("Service", value)]}, "example.com")
                    self.assertEqual(after, [])
                    self.assertEqual([row[2] for row in decisions], ["INVALID_VALUE"])

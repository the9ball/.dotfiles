"""Behavior regressions for Coordinator's undetected defect list; no defect injection."""

from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
import io
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gmail_filters as command
import planner
import vault
from filters_xml import render_import
from safe_io import InputError
from test_planner import entry, run_plan, ADDRESS
from test_vault import item


def outcome(function, *arguments):
    """Capture an unexpected exception as assertion-comparable evidence."""
    try:
        return "OK", function(*arguments)
    except BaseException as error:
        return "ERROR", type(error).__name__


class RegressionTests(unittest.TestCase):
    """Cover XML order, vault projection, query grammar and planning behavior."""

    def test_xml_order_and_vault(self):
        """Preserve property order and validate domains, nameless fields and case normalization."""
        xml = render_import([entry(to=ADDRESS, label="Sample")]).decode()
        self.assertLess(xml.index('name="to"'), xml.index('name="label"'))
        candidate = item() | {"fields": [{"type": 0, "name": None, "value": "B@EXAMPLE.COM"}]}
        result = outcome(vault.read_vault, [candidate, item() | {"organizationId": "org"}],
                         "example.com")
        self.assertEqual(result[0], "OK")
        self.assertEqual(result[1][1], 1)
        self.assertEqual(set(result[1][0]), {ADDRESS, "b@example.com"})
        domain = ".".join(["a" * 63] * 4)
        with self.assertRaises(InputError):
            vault.normalize_domain(domain)

    def test_query_rejections_and_tokens(self):
        """Reject control characters, unfinished groups and nonmatching recipient tokens."""
        for query in ("to:(a@example.com OR)", "to:()", "to:{a@example.com AND}",
                      "subject:One\nTwo"):
            with self.subTest(query=query), self.assertRaises(InputError):
                planner.recipient_tokens(query)
        for properties, address, expected in (({"to": "A@EXAMPLE.COM"}, ADDRESS, True),
                ({"hasTheWord": f"to:{ADDRESS} -to:{ADDRESS}"}, ADDRESS, False)):
            self.assertEqual(planner.registered(properties, address), expected)
        self.assertFalse(planner.mentions_address("prefix" + ADDRESS, ADDRESS))

    def test_invalid_specifications(self):
        """Report invalid labels and conditions instead of silently dropping them."""
        for value in ("L" * 226, "Sample |   ", "Sample | (One", "(Sample", 'Sample | "One'):
            with self.subTest(value=value):
                result = outcome(run_plan, [], value)
                self.assertEqual(result[0], "OK")
                self.assertEqual([row[2] for row in result[1][1]], ["INVALID_VALUE"])
        for properties in ({"label": "Sample"}, {"subject": "(One"}):
            with self.assertRaises(InputError):
                planner.rewrite(properties, ["to:(b@example.com)"])

    def test_exact_flattening(self):
        """Wrap AND tails in every OR piece; keep nested and quoted canonical additions flat."""
        bad = ["(to:(a@example.com) (One)) (Two (Three))",
               "(to:(a@example.com) (One)) -(from:(x))",
               "(One) OR (to:(a@example.com) (One)) (Two (Three))",
               "(One) OR subject:Two"]
        for query in bad:
            actual = planner.rewrite({"hasTheWord": query}, ["to:(b@example.com)"])
            self.assertEqual(actual["hasTheWord"], f"(({query})) OR to:(b@example.com)")
        for condition in ('One (Two {Three})', 'subject:"(quoted)"', 'One OR Two'):
            query = planner.clause(ADDRESS, condition)
            actual = planner.rewrite({"hasTheWord": query}, ["to:(b@example.com)"])
            self.assertEqual(actual["hasTheWord"], query + " OR to:(b@example.com)")
        query = "(One OR Two)"
        result = planner.rewrite({"hasTheWord": query}, ["to:(b@example.com)"])
        self.assertEqual(result["hasTheWord"], query + " OR to:(b@example.com)")
        result = planner.rewrite({"subject": "Old", "hasTheWord": "(One)"}, ["to:(b@example.com)"])
        self.assertEqual(result["hasTheWord"], "(subject:(Old) ((One))) OR to:(b@example.com)")

    def test_decisions_and_stability(self):
        """Check exact label case, action-only references, denials, ambiguity and determinism."""
        cases = [([entry(label="Sample", to=ADDRESS),
                   entry(label="Sample", hasTheWord=f"-to:{ADDRESS}")], ["Sample"], "UNSUPPORTED_FILTER"),
                 ([entry(label=ADDRESS)], [""], "UNSET"),
                 ([entry(label="sample", to="b@example.com")], ["Sample"], "NEW_LABEL"),
                 ([entry(label="Sample", hasTheWord=f"-to:{ADDRESS}")], ["Sample"], "UNSUPPORTED_FILTER"),
                 ([entry(label="Sample", to="b@example.com")] * 2, ["Sample"], "AMBIGUOUS_LABEL"),
                 ([entry(label="Sample", doesNotHaveTheWord="One")], ["Sample"], "UNSUPPORTED_FILTER")]
        for filters, values, expected in cases:
            result = outcome(run_plan, filters, *values)
            self.assertEqual(result[0], "OK")
            self.assertEqual(result[1][1][0][2], expected)
        done = run_plan([entry(label="Sample", to=ADDRESS)], "Sample | One")[1][0]
        self.assertEqual(done[3], "条件は照合していない")
        collected = {"z@example.com": [("Service", "Alpha")],
                     "a@example.com": [("Service", "Zulu")]}
        forward = planner.plan([], collected, "example.com")
        self.assertEqual(forward, planner.plan([], dict(reversed(list(collected.items()))), "example.com"))
        self.assertEqual([row["properties"]["label"] for row in forward[0]], ["Alpha", "Zulu"])

    def test_report_sections(self):
        """Assert each report row occurs in its own section and footers retain counts."""
        before = [entry(label="Sample", to="old@example.com")]
        after = [entry(label="Sample", hasTheWord="longest-condition")]
        rows = [(ADDRESS, "Sample", "ADDED", ""), ("plain@example.com", "Sample", "DONE", ""),
                ("checked@example.com", "Sample", "DONE", "条件は照合していない"),
                ("ref@example.com", "", "REFERENCED", "")]
        collected = {address: [("Service " + address, "Sample")] for address, _, _, _ in rows}
        text = command.render_report(before, after, rows, collected, "UPDATE_READY",
                                     Counter(EXCLUDED=3), 0).decode()
        changed = text.split("変更したフィルタ\n", 1)[1].split("【新しいラベル", 1)[0]
        self.assertIn('"address": "a@example.com"', changed)
        self.assertIn('Service a@example.com', changed)
        review = text.split("未設定・参照のみ：確認してください\n", 1)[1].split("登録済み：", 1)[0]
        self.assertIn('"code": "REFERENCED"', review)
        done = text.split("登録済み：条件は照合していない\n", 1)[1].split("最長の条件:", 1)[0]
        self.assertIn('checked@example.com', done)
        self.assertNotIn('plain@example.com', done)
        self.assertEqual(text.splitlines()[-2:], ["最長の条件: 17 文字", "対象外 EXCLUDED: 3 件"])

    def test_command_failures_are_results(self):
        """Assert attention codes, privacy containment and parser errors without uncaught exceptions."""
        arguments = SimpleNamespace(domain="example.com", filters="in", report="report", output_xml="out")
        for value, filters in (("-", []), ("Sample", [entry(label="Sample", doesNotHaveTheWord="X")]),
                              ("(Sample", []), ("Sample", [entry(label="Sample", to="x@example.com")] * 2)):
            values = [("Service", value), ("Service", "Other")] if value == "-" else [("Service", value)]
            with patch.object(command, "load_filters", return_value=filters), patch.object(command,
                    "read_stream_bounded", return_value=b"[]"), patch.object(command,
                    "read_vault", return_value=({ADDRESS: values}, 0)), patch.object(command,
                    "publish_outputs"), redirect_stdout(io.StringIO()):
                self.assertEqual(command.update(arguments), 1)
        for arguments in (["verify", "--expected", "in"], ["update", "--secret", "PRIVATE"]):
            with patch.object(command, "require_supported_platform"), redirect_stderr(io.StringIO()) as error:
                self.assertEqual(outcome(command.main, arguments), ("OK", 2))
            self.assertEqual(error.getvalue(), "INVALID_ARGUMENTS\n")
        with patch.object(command, "require_supported_platform", side_effect=RuntimeError("PRIVATE")), \
                redirect_stderr(io.StringIO()) as error:
            self.assertEqual(outcome(command.main, []), ("OK", 2))
        self.assertEqual(error.getvalue(), "INTERNAL_ERROR\n")

    def test_unconditional_new_label_stays_flat(self):
        """Keep three successive unconditional recipients in one flat OR sequence."""
        filters = []
        addresses = ["a@example.com", "b@example.com", "c@example.com"]
        for index, address in enumerate(addresses):
            result = outcome(planner.plan, filters, {address: [("Service", "Sample")]}, "example.com")
            self.assertEqual(result[0], "OK")
            filters, decisions = result[1]
            self.assertEqual(decisions[0][2], "NEW_LABEL" if index == 0 else "ADDED")
            self.assertEqual(filters[0]["properties"]["hasTheWord"],
                             " OR ".join(f"to:({recipient})" for recipient in addresses[:index + 1]))

    def test_quoted_unbalanced_bracket_stays_flat(self):
        """Ignore an unmatched opening bracket inside quotes during repeated additions."""
        filters = []
        addresses = ["a@example.com", "b@example.com", "c@example.com"]
        for index, address in enumerate(addresses):
            result = outcome(planner.plan, filters,
                             {address: [("Service", 'Sample | subject:"(open"')]}, "example.com")
            self.assertEqual(result[0], "OK")
            filters = result[1][0]
            self.assertEqual(filters[0]["properties"]["hasTheWord"], " OR ".join(
                f'(to:({recipient}) (subject:"(open"))' for recipient in addresses[:index + 1]))

    def test_specification_outer_whitespace(self):
        """Normalize outer padding while rejecting padding inside the label-condition separator."""
        cases = [("  Sample  ", "NEW_LABEL", "Sample", f"to:({ADDRESS})"),
                 ("  Sample | One", "NEW_LABEL", "Sample", f"(to:({ADDRESS}) (One))"),
                 (" \t  ", "UNSET", None, None), (" - ", "EXCLUDED", None, None),
                 ("Sample  | One", "INVALID_VALUE", None, None)]
        for value, status, label, query in cases:
            with self.subTest(value=value):
                result = outcome(run_plan, [], value)
                self.assertEqual(result[0], "OK")
                filters, decisions = result[1]
                self.assertEqual(decisions[0][2], status)
                if label is not None:
                    self.assertEqual(filters[0]["properties"], {"label": label, "hasTheWord": query})
                else:
                    self.assertEqual(filters, [])

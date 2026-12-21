"""Regression tests for final review corrections and independent publication checks."""

from contextlib import redirect_stderr
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

import add_label_fields
import gmail_filters
import planner
import selfcheck
import vault
from safe_io import InputError
from test_planner import entry
from test_regressions import outcome
from test_vault import item

ADDRESS = "a@example.com"


class FinalCorrections(unittest.TestCase):
    """Verify recipient safety, item-level validity and publication refusal."""

    def test_hyphen_leading_address(self):
        """Reject leading minus without extracting its tail in usernames or Text values."""
        for prefix in ("", " ", ",", "通知用"):
            for in_field in (False, True):
                candidate = item("Sample", "")
                if in_field:
                    candidate["fields"].append({"name": "Mail", "type": 0,
                                                "value": prefix + "-foo@example.com"})
                else:
                    candidate["login"]["username"] = prefix + "-foo@example.com"
                self.assertEqual(vault.addresses(candidate, "example.com"), set())
                collected, _ = vault.read_vault([candidate], "example.com")
                self.assertEqual(planner.plan([], collected, "example.com")[1][0][2], "NO_ADDRESS")

    def test_denial_in_every_context(self):
        """Treat every negative address occurrence as exclusion, including doesNotHaveTheWord."""
        for properties in ({"doesNotHaveTheWord": "to:" + ADDRESS},
                           {"hasTheWord": "-" + ADDRESS},
                           {"hasTheWord": "-deliveredto:" + ADDRESS},
                           {"hasTheWord": "-{a@example.com to:b@example.com}"}):
            denied = entry(label="Sample", to=ADDRESS, **properties)
            self.assertFalse(planner.registered(denied["properties"], ADDRESS))
            self.assertEqual(planner.plan([denied], {ADDRESS: [("Service", "Sample")]},
                                          "example.com")[1][0][2], "UNSUPPORTED_FILTER")
            self.assertEqual(planner.plan([denied], {ADDRESS: [("Service", "")]},
                                          "example.com")[1][0][2], "REFERENCED")
            candidate = item() | {"fields": []}
            self.assertTrue(add_label_fields.is_target(candidate, [denied], "example.com"))
            self.assertFalse(add_label_fields.is_target(candidate,
                             [denied, entry(to=ADDRESS)], "example.com"))

    def test_item_validation_is_independent(self):
        """Keep equal-name items distinct and reject an invalid item as a whole."""
        invalid = item("Sample")
        invalid["fields"].append({"name": "gmail-label", "type": 0, "value": "(invalid"})
        valid = item("Other")
        forward, _ = vault.read_vault([invalid, valid], "example.com")
        reverse, _ = vault.read_vault([valid, invalid], "example.com")
        planned = planner.plan([], forward, "example.com")
        self.assertEqual(planned, planner.plan([], reverse, "example.com"))
        self.assertEqual([row[2] for row in planned[1]], ["INVALID_VALUE", "NEW_LABEL"])
        self.assertEqual(planned[0][0]["properties"]["label"], "Other")
        only_invalid, _ = vault.read_vault([invalid], "example.com")
        self.assertEqual([row[2] for row in planner.plan([], only_invalid, "example.com")[1]],
                         ["INVALID_VALUE"])
        text = gmail_filters.render_report([], planned[0], planned[1], forward,
                      "UPDATE_READY", gmail_filters.Counter(INVALID_VALUE=1, NEW_LABEL=1), 0).decode()
        line = next(line for line in text.splitlines() if '"code": "INVALID_VALUE"' in line)
        self.assertIn('"items": ["Sample service"]', line)
        self.assertNotIn('Other', line)

    def test_blank_conditions_and_positive_separators(self):
        """Refuse empty old values and register complete recipients across Gmail delimiters."""
        for value in ("", "   "):
            result = planner.plan([entry(label="Sample", **{"from": value})],
                                  {ADDRESS: [("Service", "Sample")]}, "example.com")
            self.assertEqual(result[1][0][2], "UNSUPPORTED_FILTER")
        for value in ("a@example.com, b@example.com", "a@example.com; b@example.com",
                      "a@example.com|b@example.com", "<a@example.com>", "Name <a@example.com>"):
            filters = [entry(label="Sample", to=value, subject="Ticket")]
            output, decisions = planner.plan(filters, {ADDRESS: [("Service", "Sample")]}, "example.com")
            self.assertEqual(decisions[0][2], "DONE")
            self.assertEqual(output, filters)
        self.assertFalse(planner.registered({"to": "prefixa@example.com"}, ADDRESS))


class SelfCheckTests(unittest.TestCase):
    """Deliberately corrupt plans to check each independent publication invariant."""

    def setUp(self):
        """Build a valid plan with a changed and an unchanged filter."""
        self.before = [entry(label="Sample", subject="Original", shouldArchive="true"),
                       {"id": "unchanged", "properties": {"label": "Untouched", "to": "old@example.com"}}]
        self.collected = {ADDRESS: [("Service", "Sample | subject:Ticket -from:x@example.com")]}
        self.after, self.decisions = planner.plan(self.before, self.collected, "example.com")

    def assert_refused(self, after, decisions=None):
        """Require the fixed failure code instead of an uncaught validation exception."""
        with self.assertRaises(InputError) as raised:
            selfcheck.check_plan(self.before, after, decisions or self.decisions,
                                 self.collected, "example.com")
        self.assertEqual(str(raised.exception), "SELF_CHECK_FAILED")

    def test_valid_and_invariants_a_b_c(self):
        """Accept a negative sender condition and refuse untouched changes, action loss and clause damage."""
        self.assertEqual(outcome(selfcheck.check_plan, self.before, self.after, self.decisions,
                                self.collected, "example.com"), ("OK", None))
        changed = deepcopy(self.after)
        changed[1]["properties"]["to"] = "different@example.com"
        self.assert_refused(changed)
        for replacement in ({"label": "Sample", "hasTheWord": self.after[0]["properties"]["hasTheWord"]},
                            self.after[0]["properties"] | {"hasTheWord": "to:(a@example.com)"},
                            self.after[0]["properties"] | {"hasTheWord": "to:(wrong@example.com)"},
                            self.after[0]["properties"] | {"hasTheWord": "to:(a@example.com) -a@example.com"}):
            changed = deepcopy(self.after)
            changed[0]["properties"] = replacement
            self.assert_refused(changed)
        self.assert_refused(list(reversed(self.after)))

    def test_new_filters_and_idempotence_d_e(self):
        """Reject additional actions on new filters and any repeat plan that adds more."""
        collected = {ADDRESS: [("Service", "New")]}
        after, decisions = planner.plan([], collected, "example.com")
        corrupted = deepcopy(after)
        corrupted[0]["properties"]["shouldArchive"] = "true"
        with self.assertRaises(InputError):
            selfcheck.check_plan([], corrupted, decisions, collected, "example.com")
        with patch.object(selfcheck, "plan", return_value=(self.after + after, [])):
            self.assert_refused(self.after)

    def test_failure_publishes_nothing(self):
        """Report exit 2 and a fixed code before report or XML publication."""
        corrupted = deepcopy(self.after)
        corrupted[1]["id"] = "changed"
        with patch.object(gmail_filters, "require_supported_platform"), patch.object(
                gmail_filters, "load_filters", return_value=self.before), patch.object(
                gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                gmail_filters, "read_vault", return_value=(self.collected, 0)), patch.object(
                gmail_filters, "plan", return_value=(corrupted, self.decisions)), patch.object(
                gmail_filters, "publish_outputs") as publish, redirect_stderr(io.StringIO()) as error:
            self.assertEqual(gmail_filters.main(["update", "--domain", "example.com", "--filters", "in",
                                                "--report", "report", "--output-xml", "out"]), 2)
        publish.assert_not_called()
        self.assertEqual(error.getvalue(), "SELF_CHECK_FAILED\n")

class IsolatedSelfCheckTests(unittest.TestCase):
    """Exercise checks with plans whose remaining invariants would otherwise pass."""

    def assert_check_refuses(self, before, after, decisions, collected):
        """Assert the fixed refusal code even if internal validation raises unexpectedly."""
        with self.assertRaises(InputError) as raised:
            selfcheck.check_plan(before, after, decisions, collected, "example.com")
        self.assertEqual(str(raised.exception), "SELF_CHECK_FAILED")

    def test_nonflat_old_condition_cannot_be_prefix(self):
        """Reject lost grouping while all recipients, actions, IDs and repeat planning still agree."""
        address = "new@example.com"
        for query in ("subject:x from:b@example.org", "x AND to:(b@example.org)",
                      "-from:x@example.org"):
            with self.subTest(query=query):
                before = [entry(label="Sample", hasTheWord=query)]
                collected = {address: [("Service", "Sample")]}
                valid, decisions = planner.plan(before, collected, "example.com")
                self.assertEqual(outcome(selfcheck.check_plan, before, valid, decisions,
                                        collected, "example.com"), ("OK", None))
                corrupted = deepcopy(valid)
                corrupted[0]["properties"]["hasTheWord"] = query + " OR to:(new@example.com)"
                self.assert_check_refuses(before, corrupted, decisions, collected)

    def test_existing_id_is_preserved(self):
        """Refuse only an ID change on an otherwise valid changed filter."""
        before = [entry(label="Sample", subject="Original")]
        collected = {ADDRESS: [("Service", "Sample")]}
        after, decisions = planner.plan(before, collected, "example.com")
        after[0]["id"] = "different-id"
        self.assert_check_refuses(before, after, decisions, collected)

    def test_target_must_be_unique(self):
        """Refuse a forged ADDED decision whose recipient is in two independently changed targets."""
        second_address = "b@example.com"
        before = [entry(label="Sample", subject="One"),
                  {"id": "second", "properties": {"label": "Sample", "to": ADDRESS, "subject": "Two"}}]
        after = deepcopy(before)
        after[0]["properties"] = planner.rewrite(before[0]["properties"], [f"to:({ADDRESS})"])
        after[1]["properties"] = planner.rewrite(before[1]["properties"], [f"to:({second_address})"])
        decisions = [(address, "Sample", "ADDED", "") for address in (ADDRESS, second_address)]
        collected = {address: [("Service", "Sample")] for address in (ADDRESS, second_address)}
        self.assert_check_refuses(before, after, decisions, collected)

    def test_new_id_must_be_absent(self):
        """Refuse only a new filter's unexpected ID."""
        collected = {ADDRESS: [("Service", "Sample")]}
        after, decisions = planner.plan([], collected, "example.com")
        after[0]["id"] = "unexpected-new-id"
        self.assert_check_refuses([], after, decisions, collected)

    def test_new_query_must_match_expected_clauses(self):
        """Refuse extra positive or negative terms even though the intended recipient is registered."""
        collected = {ADDRESS: [("Service", "Sample")]}
        after, decisions = planner.plan([], collected, "example.com")
        for suffix in (" OR subject:Other", " OR to:(extra@example.com)", " -from:extra@example.com"):
            with self.subTest(suffix=suffix):
                corrupted = deepcopy(after)
                corrupted[0]["properties"]["hasTheWord"] += suffix
                self.assertTrue(planner.registered(corrupted[0]["properties"], ADDRESS))
                self.assert_check_refuses([], corrupted, decisions, collected)

    def test_short_output_and_missing_specification_still_refused(self):
        """Keep fixed-code refusal after removing redundant length and empty-clause guards."""
        before = [entry(label="Sample", subject="Original"), entry(label="Untouched", subject="Other")]
        collected = {ADDRESS: [("Service", "Sample")]}
        after, decisions = planner.plan(before, collected, "example.com")
        self.assert_check_refuses(before, after[:1], decisions, collected)
        self.assert_check_refuses(before, after, decisions, {ADDRESS: [("Service", "Different")]})

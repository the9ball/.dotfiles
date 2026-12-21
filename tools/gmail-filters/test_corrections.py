"""Synthetic regressions for recipient exclusions and CLI-specific item shapes."""

from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

import add_label_fields as addition
import gmail_filters
import planner
import vault
from test_add_label_fields import FakeBw
from test_regressions import outcome
from test_planner import entry, run_plan
from test_vault import item


class CorrectionTests(unittest.TestCase):
    """Verify the independently reviewed safety corrections without real services."""

    def test_negated_recipient_forms(self):
        """Refuse all additions that would override a recipient exclusion."""
        address = "new@example.com"
        for query in ("invoice -to:(x@example.com|new@example.com)",
                      "invoice -to:new@example.com|x", "invoice -to:(<new@example.com>)",
                      "invoice -to:(new@example.com, x@example.com)",
                      "invoice -to:('new@example.com')",
                      "invoice -to:(x@example.com/new@example.com)",
                      "invoice -to:(=new@example.com)"):
            result = planner.plan([entry(label="Sample", hasTheWord=query)],
                                  {address: [("Service", "Sample")]}, "example.com")
            self.assertEqual(result[1][0][2], "UNSUPPORTED_FILTER")
            self.assertFalse(planner.registered({"hasTheWord": query}, address))

    def test_missing_specification_parts(self):
        """Reject exclusion-as-label and missing label or condition components."""
        for value in ("- | subject:x", " | subject:x", "| One", "Sample |", "Sample | "):
            self.assertEqual(run_plan([], value)[1][0][2], "INVALID_VALUE")

    def test_address_boundaries(self):
        """Never extract the tail of an unsupported local part while accepting surrounding prose."""
        for value in ("o'new@example.com", "a%b@example.com", "a@example.com_x", "a@example.com@b"):
            self.assertEqual(vault.addresses(item(username=value), "example.com"), set())
        for value in ('<a@example.com>', '"a@example.com"', '[a@example.com]',
                      '(a@example.com)', '日本語a@example.com', 'mailto:a@example.com'):
            self.assertEqual(vault.addresses(item(username=value), "example.com"), {"a@example.com"})

    def test_same_name_no_address_reports(self):
        """Keep each missing-address item's specification on its own report row."""
        collected, _ = vault.read_vault([item("First", "x@example.invalid"),
                                          item("Second", "y@example.invalid")], "example.com")
        after, decisions = planner.plan([], collected, "example.com")
        text = gmail_filters.render_report([], after, decisions, collected, "NO_CHANGE",
                                           Counter(NO_ADDRESS=2), 0).decode()
        section = text.split("反映しなかった指定\n", 1)[1].split("未設定・参照のみ", 1)[0]
        rows = [line for line in section.splitlines() if '"code": "NO_ADDRESS"' in line]
        self.assertEqual(len(rows), 2)
        self.assertIn('"specifications": ["First"]', rows[0])
        self.assertNotIn('Second', rows[0])
        self.assertIn('"specifications": ["Second"]', rows[1])
        self.assertNotIn('First', rows[1])

    def test_unsafe_hidden_fields(self):
        """Skip unsafe items before any journal or edit and preserve limit for safe items."""
        hidden = [{"name": "Secret", "type": 1, "value": value} for value in ("One", "Two")]
        unsafe = item() | {"fields": hidden}
        fake = FakeBw()
        fake.item = unsafe
        with patch.object(addition.subprocess, "run", side_effect=fake.run), patch.object(
                addition, "publish_outputs") as publish, patch.object(addition, "remove_journal"):
            self.assertEqual(outcome(addition.apply_one, "item-1", [], "example.com", "journal"),
                             ("OK", "UNSAFE_ITEM"))
            publish.assert_not_called()
            self.assertEqual(fake.edits, 0)
        for fields in (hidden[:1], [hidden[0], hidden[0]],
                       [hidden[0], hidden[1] | {"value": ""}],
                       [hidden[0], hidden[1] | {"name": ""}]):
            self.assertFalse(addition.unsafe_item(item() | {"fields": fields}))
        safe = item() | {"id": "safe-item", "fields": []}
        for apply in (False, True):
            arguments = ["--domain", "example.com", "--filters", "input"]
            if apply:
                arguments += ["--apply", "--limit", "1", "--journal", "journal"]
            with patch.object(addition, "require_supported_platform"), patch.object(
                    addition, "journal_identifier", return_value=None), patch.object(
                    addition, "load_filters", return_value=[]), patch.object(
                    addition, "bw", return_value=[unsafe, safe]), patch.object(
                    addition, "apply_one", return_value=True) as write, redirect_stdout(
                    io.StringIO()) as output, redirect_stderr(io.StringIO()) as error:
                self.assertEqual(addition.main(arguments), 1)
            self.assertIn("unsafe=1", output.getvalue())
            self.assertEqual(error.getvalue(), "UNSAFE_ITEM item-1\n")
            if apply:
                write.assert_called_once_with("safe-item", [], "example.com", "journal")
            else:
                write.assert_not_called()

    def test_cli_comparison_exceptions_are_narrow(self):
        """Allow empty history normalization and attachment URLs, keeping other data strict."""
        for history in (None, [], "ABSENT"):
            for actual_history in (None, [], "ABSENT"):
                before = item() | {"fields": [], "attachments": [{"id": "attachment", "url": "old"}]}
                if history != "ABSENT":
                    before["passwordHistory"] = history
                actual = deepcopy(before)
                actual.pop("passwordHistory", None)
                if actual_history != "ABSENT":
                    actual["passwordHistory"] = actual_history
                actual["attachments"][0]["url"] = "new"
                actual["fields"] = [{"name": "gmail-label", "type": 0, "value": ""}]
                with patch.object(addition, "bw", side_effect=[before, {}, actual]), patch.object(
                        addition, "publish_outputs"), patch.object(addition, "remove_journal"):
                    self.assertEqual(outcome(addition.apply_one, "item-1", [], "example.com", "journal"),
                                     ("OK", True))
        for changed in ({"passwordHistory": [{"password": "Synthetic"}]},
                        {"attachments": [{"id": "different", "url": "new"}]},
                        {"attachments": [{"id": "attachment", "url": "new", "fileName": "Changed"}]}):
            before = item() | {"fields": [], "attachments": [{"id": "attachment", "url": "old"}]}
            actual = before | changed | {"fields": [{"name": "gmail-label", "type": 0, "value": ""}]}
            with patch.object(addition, "bw", side_effect=[before, {}, actual]), patch.object(
                    addition, "publish_outputs"), patch.object(addition, "remove_journal"):
                with self.assertRaises(addition.InputError) as raised:
                    addition.apply_one("item-1", [], "example.com", "journal")
                self.assertEqual(str(raised.exception), "VERIFY_FAILED")


    def test_fake_cli_normalizes_metadata(self):
        """Accept the CLI's empty-history and attachment URL changes through the in-memory fake."""
        fake = FakeBw("normalized_metadata")
        fake.item["passwordHistory"] = []
        fake.item["attachments"] = [{"id": "attachment", "url": "old", "size": 1}]
        with patch.object(addition.subprocess, "run", side_effect=fake.run), patch.object(
                addition, "publish_outputs"), patch.object(addition, "remove_journal"):
            self.assertEqual(outcome(addition.apply_one, "item-1", [], "example.com", "journal"),
                             ("OK", True))

    def test_first_hidden_value_controls_safety(self):
        """Compare later nonempty Hidden values with the first value, preserving empty first values."""
        for values, expected in ((("", "x"), True), ((None, "x"), True),
                                 (("x", ""), False), (("x", None), False),
                                 (("", "", "x"), True), (("x", "x"), False)):
            fields = [{"name": "Secret", "type": 1, "value": value} for value in values]
            self.assertEqual(addition.unsafe_item(item() | {"fields": fields}), expected)
        for field_type, name in ((0, "Text"), (1, ""), (1, None)):
            fields = [{"name": name, "type": field_type, "value": value} for value in ("One", "Two")]
            self.assertFalse(addition.unsafe_item(item() | {"fields": fields}))

    def test_rechecked_unsafe_and_skipped_limits(self):
        """Count a newly unsafe item separately and let only ordinary skips consume the limit."""
        import base64
        import json
        for transition in ("unsafe", "skipped"):
            first = item() | {"fields": []}
            second = item() | {"id": "item-2", "fields": []}
            stored, edits = {"item-1": deepcopy(first), "item-2": deepcopy(second)}, []

            def service(arguments, content=None):
                """Emulate an item changing after list while retaining writes in memory."""
                if arguments[0] == "list":
                    return [deepcopy(first), deepcopy(second)]
                identifier = arguments[2]
                if arguments[0] == "edit":
                    edits.append(identifier)
                    stored[identifier] = json.loads(base64.b64decode(content))
                    return {}
                if identifier == "item-1":
                    if transition == "unsafe":
                        stored[identifier]["fields"] = [
                            {"name": "Secret", "type": 1, "value": value} for value in (None, "x")]
                    else:
                        stored[identifier]["organizationId"] = "organization"
                return deepcopy(stored[identifier])

            with patch.object(addition, "require_supported_platform"), patch.object(
                    addition, "journal_identifier", return_value=None), patch.object(
                    addition, "load_filters", return_value=[]), patch.object(
                    addition, "bw", side_effect=service), patch.object(
                    addition, "publish_outputs") as publish, patch.object(
                    addition, "remove_journal"), redirect_stdout(io.StringIO()) as output, \
                    redirect_stderr(io.StringIO()) as error:
                result = addition.main(["--domain", "example.com", "--filters", "input",
                                        "--apply", "--limit", "1", "--journal", "journal"])
            if transition == "unsafe":
                self.assertEqual(result, 1)
                self.assertEqual(error.getvalue(), "UNSAFE_ITEM item-1\n")
                self.assertEqual(output.getvalue(), "APPLIED count=1 skipped=0 unsafe=1\n")
                self.assertEqual(edits, ["item-2"])
                self.assertEqual(publish.call_count, 1)
            else:
                self.assertEqual(result, 0)
                self.assertEqual(error.getvalue(), "")
                self.assertEqual(output.getvalue(), "APPLIED count=0 skipped=1 unsafe=0\n")
                self.assertEqual(edits, [])
                publish.assert_not_called()

    def test_query_references_use_query_boundaries(self):
        """Report Gmail references despite braces and pipe separators, without matching local-part suffixes."""
        address = "new@example.com"
        cases = [("from", "{new@example.com b@example.org}", "REFERENCED"),
                 ("hasTheWord", "from:{new@example.com b@example.org}", "REFERENCED"),
                 ("hasTheWord", "{new@example.com b@example.org}", "REFERENCED"),
                 ("hasTheWord", "b@example.org|new@example.com", "REFERENCED"),
                 ("hasTheWord", "to:(b@example.org|new@example.com)", "DONE"),
                 ("from", "prefixnew@example.com", "UNSET")]
        for property_name, query, status in cases:
            with self.subTest(property_name=property_name, query=query):
                filters = [entry(**{property_name: query})]
                result = outcome(planner.plan, filters, {address: [("Service", "")]}, "example.com")
                self.assertEqual(result[0], "OK")
                self.assertEqual(result[1][1][0][2], status)
                self.assertEqual(result[1][0], filters)

    def test_joined_pipe_negation_is_unsupported(self):
        """Reject ambiguous pipe-negation outside quotes and preserve other pipe conditions exactly."""
        address = "new@example.com"
        unsupported = ["invoice|-to:new@example.com", "to:(x@example.com|-new@example.com)",
                       "invoice|-{to:new@example.com x}"]
        for query in unsupported:
            with self.subTest(query=query):
                filters = [entry(label="Sample", hasTheWord=query)]
                result = outcome(planner.plan, filters,
                                 {address: [("Service", "Sample")]}, "example.com")
                self.assertEqual(result[0], "OK")
                self.assertEqual(result[1][1][0][2], "UNSUPPORTED_FILTER")
                self.assertEqual(result[1][0], filters)
                self.assertFalse(planner.registered(filters[0]["properties"], address))
        for query in ('subject:"invoice|-draft"', '"invoice|-draft"',
                      'subject:One | subject:Two', 'b@example.org|other@example.org'):
            with self.subTest(query=query):
                filters = [entry(label="Sample", hasTheWord=query)]
                result = outcome(planner.plan, filters,
                                 {address: [("Service", "Sample")]}, "example.com")
                self.assertEqual(result[0], "OK")
                self.assertEqual(result[1][1][0][2], "ADDED")
                self.assertEqual(result[1][0][0]["properties"]["hasTheWord"],
                                 f"(({query})) OR to:({address})")

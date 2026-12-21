"""CLI privacy and offline update/verify tests."""

from contextlib import redirect_stdout, redirect_stderr
import io
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import gmail_filters
from filters_xml import parse_filter_export
from test_vault import item


class CommandTests(unittest.TestCase):
    """Test the command logic independently of Linux-only publication primitives."""

    def test_update_and_no_change(self):
        """Publish complete XML once and report NO_CHANGE on a repeat."""
        arguments = SimpleNamespace(domain="example.com", filters="input", report="report",
                                    output_xml="output")
        published = []
        with patch.object(gmail_filters, "load_filters", return_value=[]), patch.object(
                gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                gmail_filters, "parse_json", return_value=[item()]), patch.object(
                gmail_filters, "publish_outputs", side_effect=published.extend), redirect_stdout(
                io.StringIO()) as output:
            self.assertEqual(gmail_filters.update(arguments), 0)
        self.assertIn("UPDATE_READY", output.getvalue())
        self.assertNotIn("example.com", output.getvalue())
        filters = parse_filter_export(published[1][1])
        with patch.object(gmail_filters, "load_filters", return_value=filters), patch.object(
                gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                gmail_filters, "parse_json", return_value=[item()]), patch.object(
                gmail_filters, "publish_outputs") as publish, redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
            self.assertEqual(gmail_filters.update(arguments), 0)
        self.assertIn("NO_CHANGE", output.getvalue())
        self.assertEqual(len(publish.call_args.args[0]), 1)

    def test_verify_multiset(self):
        """Ignore IDs, order and defaults while detecting duplicate and missing filters."""
        expected = [{"id": "old", "properties": {"to": "a@example.com", "sizeUnit": "s_smb"}}]
        actual = [{"id": "new", "properties": {"to": "a@example.com"}}]
        arguments = SimpleNamespace(expected="expected", actual="actual")
        for actual_filters, code in ((actual, 0), ([], 1), (actual * 2, 1)):
            with patch.object(gmail_filters, "load_filters", side_effect=[expected, actual_filters]), \
                    redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                self.assertEqual(gmail_filters.verify(arguments), code)
            self.assertNotIn("example.com", output.getvalue())

    def test_exception_privacy(self):
        """Hide exception details and parser arguments before they reach diagnostics."""
        with patch.object(gmail_filters, "require_supported_platform"), patch.object(
                gmail_filters, "update", side_effect=RuntimeError("SECRET_SENTINEL")), \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
            self.assertEqual(gmail_filters.main(["update", "--domain", "example.com", "--filters",
                                                 "input", "--report", "report", "--output-xml",
                                                 "output"]), 2)
        self.assertEqual(output.getvalue(), "INTERNAL_ERROR\n")

    def test_limit_and_excluded_report(self):
        """Never publish XML above the limit and omit excluded items from the report."""
        arguments = SimpleNamespace(domain="example.com", filters="input", report="report",
                                    output_xml="output")
        original = [{"id": None, "properties": {"label": "Other"}}] * 1000
        for items, expected in (([item()], "LIMIT_EXCEEDED"), ([item("-")], "NO_CHANGE")):
            with patch.object(gmail_filters, "load_filters", return_value=original), patch.object(
                    gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                    gmail_filters, "parse_json", return_value=items), patch.object(
                    gmail_filters, "publish_outputs") as publish, redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                gmail_filters.update(arguments)
            self.assertIn(expected, output.getvalue())
            self.assertEqual(len(publish.call_args.args[0]), 1)
            if expected == "NO_CHANGE":
                self.assertNotIn(b"a@example.com", publish.call_args.args[0][0][1])

    def test_japanese_report_and_no_address(self):
        """Render readable sections, quote hostile names and fail on assigned missing addresses."""
        arguments = SimpleNamespace(domain="example.com", filters="input", report="report",
                                    output_xml="output")
        candidate = item("Sample", "a@example.invalid")
        candidate["name"] = "Sample\n【偽の見出し】\x1b"
        with patch.object(gmail_filters, "load_filters", return_value=[]), patch.object(
                gmail_filters, "read_stream_bounded", return_value=b"[]"), patch.object(
                gmail_filters, "parse_json", return_value=[candidate]), patch.object(
                gmail_filters, "publish_outputs") as publish, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(gmail_filters.update(arguments), 1)
        self.assertIn("NO_ADDRESS=1", output.getvalue())
        report = publish.call_args.args[0][0][1].decode()
        self.assertIn("反映しなかった指定", report)
        self.assertIn("NO_ADDRESS", report)
        self.assertNotIn(candidate["name"], report)
        self.assertIn(r"\n【偽の見出し】\u001b", report)

    def test_report_omits_unchanged(self):
        """Show only changed conditions, sources and prominently marked new labels."""
        before = [{"id": "old", "properties": {"label": "Unchanged sentinel", "to": "old"}}]
        after = before + [{"id": None, "properties": {"label": "日本語", "hasTheWord": "条件"}}]
        report = gmail_filters.render_report(before, after,
                    [("a@example.com", "日本語", "NEW_LABEL", "")],
                    {"a@example.com": [("Sample service", "日本語")]},
                    "UPDATE_READY", gmail_filters.Counter(NEW_LABEL=1), 0).decode()
        self.assertNotIn("Unchanged sentinel", report)
        self.assertIn("Sample service", report)
        self.assertIn("新しいラベル", report)

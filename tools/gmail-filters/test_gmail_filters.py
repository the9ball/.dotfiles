import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import gmail_filters
from filters_xml import parse_filter_export

ON_LINUX = sys.platform == "linux"
SECRET = "secret-sentinel-value"
EXPORT_HEAD = ("<?xml version='1.0' encoding='UTF-8'?><feed xmlns='http://www.w3.org/2005/Atom' "
               "xmlns:apps='http://schemas.google.com/apps/2006'><title>Mail Filters</title>")


def export(*filters):
    """Return export XML bytes for filters given as {name: value} dictionaries."""
    entries = "".join(
        "<entry><category term='filter'/><title>Mail Filter</title><content/>"
        + "".join(f"<apps:property name='{name}' value='{value}'/>"
                  for name, value in properties.items())
        + "</entry>" for properties in filters)
    return (EXPORT_HEAD + entries + "</feed>").encode("utf-8")


@unittest.skipUnless(ON_LINUX, "the CLI runs only on Linux")
class GenerateCommand(unittest.TestCase):
    def setUp(self):
        """Create a private working directory with an address list for two addresses."""
        self.directory = tempfile.mkdtemp()
        self.addCleanup(self.remove_tree)
        self.addresses = self.write("addresses.json", json.dumps({
            "version": 1, "domains": ["example.test"],
            "entries": [{"address": "a@example.test", "label": "Aliases"},
                        {"address": "b@example.test", "label": "Aliases"}]}).encode())
        self.report = os.path.join(self.directory, "report.txt")
        self.xml = os.path.join(self.directory, "import.xml")

    def remove_tree(self):
        """Delete every file the test created and the directory itself."""
        for name in os.listdir(self.directory):
            os.unlink(os.path.join(self.directory, name))
        os.rmdir(self.directory)

    def write(self, name, data):
        """Write an input file into the working directory and return its path."""
        path = os.path.join(self.directory, name)
        with open(path, "wb") as input_file:
            input_file.write(data)
        return path

    def generate(self, filters_data, **overrides):
        """Run `generate` and return (exit code, standard output, standard error)."""
        arguments = {"--filters": self.write("filters.xml", filters_data),
                     "--addresses": self.addresses, "--report": self.report,
                     "--output-xml": self.xml, **overrides}
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = gmail_filters.main(["generate"] + [item for pair in arguments.items()
                                                      for item in pair])
        return code, stdout.getvalue(), stderr.getvalue()

    def read(self, path):
        """Return the text of an output file."""
        with open(path, encoding="utf-8") as output_file:
            return output_file.read()

    def test_import_ready_writes_xml_and_report(self):
        """Missing filters are written to the XML; the summary names no address."""
        code, stdout, _ = self.generate(export())
        self.assertEqual(code, 0)
        self.assertTrue(stdout.startswith("IMPORT_READY additions=2 "))
        self.assertNotIn("@", stdout)
        with open(self.xml, "rb") as xml_file:
            self.assertEqual(parse_filter_export(xml_file.read()), [
                {"to": "a@example.test", "label": "Aliases"},
                {"to": "b@example.test", "label": "Aliases"}])
        self.assertIn("summary: IMPORT_READY", self.read(self.report))

    def test_import_not_needed_writes_only_the_report(self):
        """When everything exists, only the report is written and the exit code is 0."""
        code, stdout, _ = self.generate(export({"to": "a@example.test", "label": "Aliases"},
                                               {"to": "b@example.test", "label": "Aliases"}))
        self.assertEqual((code, stdout.split()[0]), (0, "IMPORT_NOT_NEEDED"))
        self.assertFalse(os.path.exists(self.xml))
        self.assertIn("import_xml=none", stdout)

    def test_action_required_keeps_other_additions(self):
        """A conflict exits 1, explains itself in the report and still exports the other address."""
        code, stdout, _ = self.generate(export({"to": "a@example.test", "label": "Old"}))
        self.assertEqual((code, stdout.split()[0]), (1, "ACTION_REQUIRED"))
        report = self.read(self.report)
        self.assertIn("## C4 LABEL_DIFFERS: a@example.test", report)
        self.assertIn('label="Old"', report)
        with open(self.xml, "rb") as xml_file:
            self.assertEqual([entry["to"] for entry in parse_filter_export(xml_file.read())],
                             ["b@example.test"])

    def test_limit_exceeded_writes_no_xml(self):
        """Exceeding Gmail's filter limit exits 2 with a report and no XML."""
        filters = [{"from": f"s{index}@other.test", "label": "X"} for index in range(999)]
        code, stdout, _ = self.generate(export(*filters))
        self.assertEqual((code, stdout.split()[0]), (2, "LIMIT_EXCEEDED"))
        self.assertFalse(os.path.exists(self.xml))
        self.assertIn("at most 1000 filters", self.read(self.report))

    def test_invalid_input_writes_nothing(self):
        """Invalid inputs and identical output paths exit 2 with a fixed code and no files."""
        cases = {"XML_FORBIDDEN_CONSTRUCT": (b"<?xml version='1.0'?><!DOCTYPE feed><feed/>", {}),
                 "INVALID_OUTPUT_PATH": (export({"to": "a@example.test", "label": "Aliases"},
                                                 {"to": "b@example.test", "label": "Aliases"}),
                                          {"--output-xml": self.report}),
                 "INPUT_UNREADABLE": (export(), {"--addresses": self.addresses + ".missing"})}
        for code_name, (filters_data, overrides) in cases.items():
            with self.subTest(code=code_name):
                code, stdout, stderr = self.generate(filters_data, **overrides)
                self.assertEqual((code, stdout, stderr), (2, "", f"error: {code_name}\n"))
                self.assertFalse(os.path.exists(self.report) or os.path.exists(self.xml))

    def test_unexpected_errors_and_interruptions_are_fixed_codes(self):
        """Unexpected exceptions never print values or tracebacks."""
        for error, expected in ((RuntimeError(SECRET), (2, "error: INTERNAL_FAILURE\n")),
                                (KeyboardInterrupt(), (130, "error: INTERRUPTED\n"))):
            with self.subTest(error=type(error).__name__), \
                    mock.patch.object(gmail_filters.planner, "classify", side_effect=error):
                code, _, stderr = self.generate(export())
                self.assertEqual((code, stderr), expected)

    def test_output_failure_prints_no_summary(self):
        """When publishing fails, nothing is printed to standard output and no file remains."""
        with mock.patch("safe_io.os.fsync", side_effect=OSError("simulated")):
            code, stdout, stderr = self.generate(export())
        self.assertEqual((code, stdout, stderr), (2, "", "error: OUTPUT_FAILED\n"))
        self.assertFalse(os.path.exists(self.report) or os.path.exists(self.xml))

    def test_existing_output_is_not_replaced(self):
        """An existing report file stops the run and keeps its content."""
        self.write("report.txt", b"keep")
        code, _, stderr = self.generate(export())
        self.assertEqual((code, stderr), (2, "error: OUTPUT_EXISTS\n"))
        self.assertEqual(self.read(self.report), "keep")


class ArgumentErrors(unittest.TestCase):
    def test_argument_errors_never_echo_arguments(self):
        """Unknown commands, stray or missing arguments give a fixed code without the values."""
        complete_generate = ["generate", "--filters", "f", "--addresses", "a", "--report", "r",
                             "--output-xml", "x"]
        complete_extract = ["extract", "--domain", "example.test", "--label", "L", "--output", "o"]
        # Without the sentinel both lists parse, so each case reaches the intended error path.
        for complete in (complete_generate, complete_extract):
            gmail_filters.build_parser().parse_args(complete)
        for argv in ([SECRET], ["extract", "--domain", SECRET],
                     complete_generate + [SECRET], complete_generate + [f"--{SECRET}=x"],
                     complete_extract + [SECRET], complete_extract + [f"--{SECRET}"]):
            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(argv=argv), contextlib.redirect_stdout(stdout), \
                    contextlib.redirect_stderr(stderr):
                code = gmail_filters.main(argv, platform="linux")
            self.assertEqual((code, stdout.getvalue(), stderr.getvalue()),
                             (2, "", "error: INVALID_ARGUMENTS\n"))


class PlatformRefusal(unittest.TestCase):
    def test_unsupported_platform_stops_before_reading_input(self):
        """On a non-Linux platform no input is read and the exit code is 2."""
        stdin = mock.Mock()
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = gmail_filters.main(["extract", "--domain", "example.test", "--label", "L",
                                       "--output", "out.json"], stdin=stdin, platform="win32")
        self.assertEqual((code, stderr.getvalue()), (2, "error: UNSUPPORTED_PLATFORM\n"))
        stdin.read.assert_not_called()


@unittest.skipUnless(ON_LINUX, "the CLI runs only on Linux")
class ExtractCommand(unittest.TestCase):
    def test_extract_writes_address_list_and_counts_warnings(self):
        """Extraction writes a valid list and reports warning counts without values."""
        directory = tempfile.mkdtemp()
        output = os.path.join(directory, "addresses.json")
        self.addCleanup(os.rmdir, directory)
        self.addCleanup(lambda: os.path.exists(output) and os.unlink(output))
        items = [{"type": 1, "organizationId": None, "login": {"username": "A@example.test",
                                                               "password": SECRET}},
                 {"type": 1, "organizationId": "o", "login": {"username": "x@example.test"}}]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = gmail_filters.main(
                ["extract", "--domain", "example.test", "--label", "Aliases", "--output", output],
                stdin=io.BytesIO(json.dumps(items).encode()))
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), "EXTRACTED entries=1\n")
        self.assertEqual(stderr.getvalue(), "warning: organization_item_skipped=1\n")
        with open(output, encoding="utf-8") as output_file:
            text = output_file.read()
        self.assertNotIn(SECRET, text)
        self.assertEqual(json.loads(text)["entries"],
                         [{"address": "a@example.test", "label": "Aliases"}])


if __name__ == "__main__":
    unittest.main()

"""Linux subprocess regression tests with synthetic data and real private output files."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from filters_xml import parse_filter_export, render_import
from test_vault import item

ROOT = Path(__file__).resolve().parent
FAKE = '''#!/usr/bin/env python3
"""Emulate bw using synthetic test state only."""
import base64, json, os, pathlib, sys
root = pathlib.Path(__file__).parent
state = root / "state.json"
mode = (root / "mode").read_text()
assert "--nointeraction" in sys.argv
assert not any(secret in str(sys.argv) + str(dict(os.environ))
               for secret in ("SECRET_SENTINEL", "a@example.com", "Sample service", "gmail-label"))
args = sys.argv[1:]
items = json.loads(state.read_text())
if args[0] != "edit":
    assert sys.stdin.read() == ""
if mode == "locked":
    print("SECRET_SENTINEL", file=sys.stderr)
    sys.exit(4)
if args[0] == "list":
    result = items
    print(json.dumps(result))
    if mode == "ineligible":
        items[0]["organizationId"] = "organization"
        state.write_text(json.dumps(items))
    sys.exit(0)
index = next(i for i, item in enumerate(items) if item["id"] == args[2])
if args[0] == "get":
    print(json.dumps(items[index]))
    sys.exit(0)
updated = json.loads(base64.b64decode(sys.stdin.buffer.read(), validate=True))
assert updated["fields"][-1]["linkedId"] is None
field = updated["fields"][-1]
if mode == "null":
    field["value"] = None
if mode == "absent":
    field.pop("value")
    field.pop("linkedId")
if mode == "changed":
    updated["name"] = "Changed service"
if mode == "typechange":
    updated["fields"][0]["type"] = False
if mode == "oldfield":
    updated["fields"][0]["value"] = "Changed"
if mode == "extra":
    field["extra"] = None
if mode == "linked":
    field["linkedId"] = 1
items[index] = updated
state.write_text(json.dumps(items))
if mode == "interrupt":
    os.kill(os.getppid(), 2)
    sys.exit(1)
if mode == "failure":
    sys.exit(3)
print(json.dumps(updated))
'''


@unittest.skipUnless(sys.platform == "linux", "Linux private files and executable fake bw")
class EndToEndTests(unittest.TestCase):
    """Run actual command entry points and filesystem publication on Linux."""

    def setUp(self):
        """Create an owner-only synthetic workspace and subprocess environment."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        self.counter = 0
        self.source = self.directory / "input.xml"
        self.source.write_bytes(render_import([
            {"id": "original", "properties": {"label": "Unchanged", "subject": "Other"}}]))

    def command(self, script, arguments, data=None):
        """Run one bounded subprocess and assert diagnostic privacy."""
        result = subprocess.run([sys.executable, str(ROOT / script), *map(str, arguments)],
                                input=data, capture_output=True, env=self.environment, timeout=15)
        for secret in (b"SECRET_SENTINEL", b"a@example.com", b"Sample service", b"gmail-label"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        return result

    def update(self, source, items):
        """Use fresh output names for each update invocation."""
        self.counter += 1
        report = self.directory / f"report-{self.counter}"
        output = self.directory / f"output-{self.counter}.xml"
        result = self.command("gmail_filters.py", ["update", "--domain", "example.com",
                              "--filters", source, "--report", report, "--output-xml", output],
                              json.dumps(items).encode())
        return result, report, output

    def test_update_verify_repeat_and_failures(self):
        """Round-trip real XML, detect omissions and protect existing output files."""
        result, report, output = self.update(self.source, [item()])
        self.assertEqual(result.returncode, 0)
        text = report.read_text()
        self.assertIn("新しいラベル", text)
        entries = parse_filter_export(output.read_bytes())
        for index, entry in enumerate(entries):
            entry["id"] = f"new-{index}"
            entry["properties"].update(sizeOperator="s_sl", sizeUnit="s_smb")
        actual = self.directory / "actual.xml"
        actual.write_bytes(render_import(list(reversed(entries))))
        verified = self.command("gmail_filters.py", ["verify", "--expected", output,
                                                     "--actual", actual])
        self.assertEqual(verified.stdout, b"MATCH\n")
        repeated, _, unused = self.update(actual, [item()])
        self.assertEqual(repeated.returncode, 0)
        self.assertIn(b"NO_CHANGE", repeated.stdout)
        self.assertFalse(unused.exists())
        missing = self.command("gmail_filters.py", ["verify", "--expected", output,
                                                    "--actual", self.source])
        self.assertEqual(missing.returncode, 1)
        self.assertIn(b"MISMATCH", missing.stdout)
        collision = self.command("gmail_filters.py", ["update", "--domain", "example.com",
                                 "--filters", self.source, "--report", report,
                                 "--output-xml", output], json.dumps([item()]).encode())
        self.assertEqual(collision.returncode, 2)
        self.assertEqual(collision.stderr, b"OUTPUT_EXISTS\n")
        malformed, _, _ = self.update(self.source, None)
        self.assertEqual(malformed.returncode, 2)

    def setup_bw(self, mode, fields=None):
        """Install an executable fake first on PATH with only synthetic persisted data."""
        fake = self.directory / "bw"
        fake.write_text(FAKE)
        fake.chmod(0o700)
        (self.directory / "mode").write_text(mode)
        candidates = [item() | {"id": f"item-{index}", "fields": fields}
                      for index in range(3)]
        (self.directory / "state.json").write_text(json.dumps(candidates))
        self.environment["PATH"] = str(self.directory) + os.pathsep + self.environment["PATH"]

    def addition(self, apply=False, limit=3):
        """Run preview or apply using a stable journal path."""
        arguments = ["--domain", "example.com", "--filters", self.source,
                     "--journal", self.directory / "journal"]
        if apply:
            arguments += ["--apply", "--limit", str(limit)]
        return self.command("add_label_fields.py", arguments)

    def test_preview_limit_rest_repeat_shapes(self):
        """Persist each permitted appended-field shape, including initially absent fields."""
        for mode in ("normal", "null", "absent"):
            self.setup_bw(mode)
            self.assertIn(b"count=3", self.addition().stdout)
            self.assertIn(b"count=1", self.addition(True, 1).stdout)
            self.assertIn(b"count=2", self.addition(True).stdout)
            self.assertIn(b"count=0", self.addition(True).stdout)
        self.setup_bw("absent")
        state = self.directory / "state.json"
        items = json.loads(state.read_text())
        for candidate in items:
            candidate.pop("fields")
        state.write_text(json.dumps(items))
        self.assertEqual(self.addition(True).returncode, 0)

    def test_stops_and_journal_blocks(self):
        """Keep durable journals for every unverified write and block another process."""
        for mode in ("changed", "oldfield", "typechange", "extra", "linked", "failure", "interrupt"):
            self.setup_bw(mode, [{"name": None, "type": 0, "value": "Original"}])
            stopped = self.addition(True, 1)
            self.assertEqual(stopped.returncode, 2)
            journal = self.directory / "journal"
            self.assertEqual(journal.read_text(), "item-0\n")
            again = self.addition(True)
            self.assertEqual(again.returncode, 1)
            self.assertIn(b"UNVERIFIED_ITEM", again.stderr)
            confirmation = self.command("add_label_fields.py", ["--journal", journal,
                                        "--confirm-item", "item-0"])
            self.assertEqual(confirmation.returncode, 0)
            self.assertFalse(journal.exists())
        self.setup_bw("ineligible")
        self.assertIn(b"skipped=1", self.addition(True).stdout)
        self.setup_bw("locked")
        self.assertEqual(self.addition().stderr.strip(), b"BW_FAILED_4")

    def test_update_limit_real_files(self):
        """Publish exactly 1000 filters and refuse a 1001-filter result."""
        entry = {"id": "original", "properties": {"label": "Other", "subject": "Other"}}
        for count, code in ((999, 0), (1000, 2)):
            self.source.write_bytes(render_import([entry] * count))
            result, _, output = self.update(self.source, [item()])
            self.assertEqual(result.returncode, code)
            self.assertEqual(output.exists(), code == 0)
            if code == 2:
                self.assertIn(b"LIMIT_EXCEEDED", result.stderr)

    def test_unsafe_hidden_does_not_consume_limit(self):
        """Executable fake bw leaves unsafe items untouched and applies the full safe-item limit."""
        self.setup_bw("normal")
        state = self.directory / "state.json"
        items = json.loads(state.read_text())
        items[0]["fields"] = [{"name": "Hidden", "type": 1, "value": value}
                               for value in ("One", "Two")]
        state.write_text(json.dumps(items))
        preview = self.addition()
        self.assertEqual(preview.returncode, 1)
        self.assertIn(b"count=2 unsafe=1", preview.stdout)
        self.assertEqual(preview.stderr, b"UNSAFE_ITEM item-0\n")
        applied = self.addition(True, 1)
        self.assertEqual(applied.returncode, 1)
        self.assertIn(b"count=1 skipped=0 unsafe=1", applied.stdout)
        stored = json.loads(state.read_text())
        self.assertEqual(stored[0], items[0])
        self.assertEqual(len(stored[1]["fields"]), 1)
        self.assertFalse((self.directory / "journal").exists())

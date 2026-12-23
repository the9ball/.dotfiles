"""In-memory fake bw enforces base64 input and simulates interrupted writes."""

import base64
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import add_label_fields as addition
from safe_io import InputError
from test_vault import item


class FakeBw:
    """Keep synthetic items in memory and emulate the subprocess protocol."""

    def __init__(self, mode="normal"):
        """Set up a personal item with no label field."""
        self.item = item() | {"fields": []}
        self.mode, self.edits = mode, 0

    def run(self, arguments, input=None, **options):
        """Require base64 for edits and emulate failures after persistence."""
        operation = arguments[1]
        if operation == "list":
            result = [deepcopy(self.item)]
            if self.mode == "ineligible":
                self.item["organizationId"] = "organization"
        elif operation == "get":
            result = deepcopy(self.item)
        else:
            self.item = json.loads(base64.b64decode(input, validate=True))
            self.edits += 1
            if self.mode == "null":
                self.item["fields"][-1]["value"] = None
            if self.mode == "absent":
                self.item["fields"][-1].pop("value")
                self.item["fields"][-1].pop("linkedId")
            if self.mode == "typechange":
                self.item["fields"][0]["type"] = False
            if self.mode == "normalized_metadata":
                self.item["passwordHistory"] = None
                self.item["attachments"][0]["url"] = "new"
            if self.mode == "changed":
                self.item["name"] = "Other synthetic service"
            if self.mode == "interrupt":
                raise KeyboardInterrupt
            if self.mode == "failure":
                return SimpleNamespace(returncode=3, stdout=b"", stderr=b"SECRET_SENTINEL")
            result = self.item
        return SimpleNamespace(returncode=0, stdout=json.dumps(result).encode(), stderr=b"")


class AdditionTests(unittest.TestCase):
    """Exercise write confirmation and durable-journal control independently of the OS."""

    def exercise(self, mode, apply=True):
        """Run the CLI with an in-memory fake bw and journal persistence model."""
        fake, journal = FakeBw(mode), []
        arguments = ["--domain", "example.com", "--filters", "input", "--journal", "journal"]
        if apply:
            arguments += ["--apply", "--limit", "1"]
        with patch.object(addition, "require_supported_platform"), patch.object(
                addition, "load_filters", return_value=[]), patch.object(
                addition.subprocess, "run", side_effect=fake.run), patch.object(
                addition, "journal_identifier", side_effect=lambda path: journal[0] if journal else None), \
                patch.object(addition, "publish_outputs", side_effect=lambda outputs:
                             journal.append(outputs[0][1].decode().strip())), patch.object(
                addition, "remove_journal", side_effect=lambda path: journal.clear()), \
                redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
            code = addition.main(arguments)
            if journal:
                previous_edits = fake.edits
                self.assertEqual(addition.main(arguments), 1)
                self.assertEqual(fake.edits, previous_edits)
                self.assertIn("UNVERIFIED_ITEM", output.getvalue())
        for secret in ("SECRET_SENTINEL", "example.com", "Sample service", "gmail-label"):
            self.assertNotIn(secret, output.getvalue())
        return code, fake.edits, journal

    def test_preview(self):
        """Preview performs no edits and creates no journal."""
        self.assertEqual(self.exercise("normal", False), (0, 0, []))

    def test_success(self):
        """One successful base64 write clears the journal only after verification."""
        self.assertEqual(self.exercise("normal"), (0, 1, []))

    def test_failure_modes(self):
        """Unexpected changes, post-save failure and interruption block subsequent runs."""
        for mode in ("changed", "failure", "interrupt"):
            with self.subTest(mode=mode):
                self.assertEqual(self.exercise(mode), (2, 1, ["item-1"]))

    def test_became_ineligible(self):
        """An item that changed eligibility after listing is skipped."""
        self.assertEqual(self.exercise("ineligible"), (0, 0, []))

class JournalFileTests(unittest.TestCase):
    """Exercise actual private journal persistence on supported Linux filesystems."""

    @unittest.skipUnless(__import__("sys").platform == "linux", "Linux private publication")
    def test_journal_survives_failure_and_confirmation(self):
        """A persisted unverified ID blocks a new invocation until explicitly confirmed."""
        import os
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            journal = str(Path(directory) / "pending")
            fake = FakeBw("failure")
            with patch.object(addition.subprocess, "run", side_effect=fake.run):
                with self.assertRaises(InputError):
                    addition.apply_one("item-1", [], "example.com", journal)
            self.assertEqual(Path(journal).read_bytes(), b"item-1\n")
            self.assertEqual(os.stat(journal).st_mode & 0o777, 0o600)
            with patch.object(addition, "bw", side_effect=AssertionError("must not call")), \
                    redirect_stdout(io.StringIO()) as output, redirect_stderr(output):
                self.assertEqual(addition.main(["--journal", journal]), 1)
            self.assertEqual(output.getvalue(), "UNVERIFIED_ITEM item-1\n")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(addition.main(["--journal", journal,
                                               "--confirm-item", "item-1"]), 0)
            self.assertFalse(Path(journal).exists())


class CliShapeTests(unittest.TestCase):
    """Check CLI normalization and noninteractive invocation independently of Linux."""

    def test_normalized_appended_field(self):
        """Accept only documented empty-field variants after strict original comparison."""
        for mode in ("normal", "null", "absent"):
            fake = FakeBw(mode)
            with patch.object(addition.subprocess, "run", side_effect=fake.run), patch.object(
                    addition, "publish_outputs"), patch.object(addition, "remove_journal"):
                try:
                    result = addition.apply_one("item-1", [], "example.com", "journal")
                except InputError as error:
                    self.fail(f"Unexpected normalization rejection: {error}")
                self.assertTrue(result)

    def test_noninteractive_arguments(self):
        """Give read commands DEVNULL and all commands the global noninteractive option."""
        result = SimpleNamespace(returncode=0, stdout=b"[]", stderr=b"")
        with patch.object(addition.subprocess, "run", return_value=result) as run:
            addition.bw(["list", "items"])
            self.assertIn("--nointeraction", run.call_args.args[0])
            self.assertEqual(run.call_args.kwargs.get("stdin"), addition.subprocess.DEVNULL)
            self.assertNotIn("input", run.call_args.kwargs)
            addition.bw(["edit", "item", "item-1"], b"e30=")
            self.assertEqual(run.call_args.kwargs["input"], b"e30=")
            self.assertNotIn("stdin", run.call_args.kwargs)


    def test_original_json_types_are_strict(self):
        """Reject type changes in original fields even where Python equality would match."""
        fake = FakeBw("typechange")
        fake.item["fields"] = [{"name": "Sample", "type": 0, "value": "Original"}]
        with patch.object(addition.subprocess, "run", side_effect=fake.run), patch.object(
                addition, "publish_outputs"), patch.object(addition, "remove_journal") as remove:
            with self.assertRaises(InputError):
                addition.apply_one("item-1", [], "example.com", "journal")
            remove.assert_not_called()
        for before, after in ((0, False), (1, True), (1, 1.0)):
            self.assertFalse(addition.same_json({"value": before}, {"value": after}))

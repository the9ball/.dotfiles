"""Password-date exceptions, private difference paths and best-effort terminal progress."""

from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import threading
import unittest
from unittest.mock import patch

import add_label_fields as addition
from safe_io import InputError
from test_vault import item


class Terminal(io.StringIO):
    """Synthetic stderr supporting terminal detection and drawing failure injection."""

    def __init__(self, terminal=True, broken=False):
        """Record display capabilities without touching a real terminal."""
        super().__init__()
        self.terminal, self.broken = terminal, broken

    def isatty(self):
        """Expose the selected terminal capability."""
        return self.terminal

    def write(self, text):
        """Capture output or simulate a failed stderr device."""
        if self.broken:
            raise OSError("SECRET_DEVICE")
        return super().write(text)


def before_item():
    """Build the reported CLI shape with synthetic metadata and no password key."""
    candidate = item() | {"fields": [], "passwordHistory": [{"password": "SECRET_HISTORY"}],
                          "attachments": []}
    candidate["login"] = {"username": "a@example.com", "passwordRevisionDate": "old",
                          "fido2Credentials": []}
    return candidate


class ProgressAndVerificationTests(unittest.TestCase):
    """Keep exceptions narrow and progress independent of writes and diagnostics."""

    def apply_pair(self, before, actual):
        """Return success or fixed verification evidence with all I/O mocked."""
        with patch.object(addition, "bw", side_effect=[before, {}, actual]), patch.object(
                addition, "publish_outputs"), patch.object(addition, "remove_journal") as remove:
            try:
                result = addition.apply_one("item-1", [], "example.com", "journal")
            except InputError as error:
                remove.assert_not_called()
                return str(error), getattr(error, "paths", [])
            self.assertTrue(result)
            remove.assert_called_once()
            return "OK", []

    def actual_item(self, before):
        """Append exactly the empty Text field the CLI is expected to retain."""
        actual = deepcopy(before)
        actual["fields"] = list(actual.get("fields") or []) + [
            {"name": "gmail-label", "type": 0, "value": "", "linkedId": None}]
        return actual

    def test_passwordless_date_loss_only(self):
        """Accept only date loss with the same absent, null or empty password representation."""
        for password in ("ABSENT", None, ""):
            before = before_item()
            if password != "ABSENT":
                before["login"]["password"] = password
            for date in ("ABSENT", None):
                actual = self.actual_item(before)
                actual["login"].pop("passwordRevisionDate")
                if date != "ABSENT":
                    actual["login"]["passwordRevisionDate"] = date
                self.assertEqual(self.apply_pair(before, actual), ("OK", []))
        changes = [("SECRET_PASSWORD", "SECRET_PASSWORD", "old", None),
                   ("SECRET_PASSWORD", "ABSENT", "old", None),
                   ("ABSENT", "SECRET_PASSWORD", "old", None),
                   ("ABSENT", "ABSENT", "old", "different"),
                   ("ABSENT", "ABSENT", "ABSENT", "new"),
                   ("ABSENT", "ABSENT", None, "new"),
                   (None, "", "old", None),
                   (None, "ABSENT", "old", None), ("", "ABSENT", "old", None),
                   ("ABSENT", "ABSENT", "ABSENT", None)]
        for old_password, new_password, old_date, new_date in changes:
            before = before_item()
            for key, value in (("password", old_password), ("passwordRevisionDate", old_date)):
                before["login"].pop(key, None)
                if value != "ABSENT":
                    before["login"][key] = value
            actual = self.actual_item(before)
            actual["login"].pop("password", None)
            if new_password != "ABSENT":
                actual["login"]["password"] = new_password
            actual["login"]["passwordRevisionDate"] = new_date
            self.assertEqual(self.apply_pair(before, actual)[0], "VERIFY_FAILED")
        before = before_item()
        actual = self.actual_item(before)
        actual["login"]["passwordRevisionDate"] = None
        actual["login"]["fido2Credentials"] = None
        self.assertEqual(self.apply_pair(before, actual), ("VERIFY_FAILED", ["login.fido2Credentials"]))

    def test_difference_paths_are_private_and_bounded(self):
        """Report only stable schema paths and never field names, values or malformed keys."""
        before = before_item()
        before["fields"] = [{"name": "SECRET_FIELD_NAME", "type": 0, "value": "SECRET_BEFORE"}]
        actual = self.actual_item(before)
        actual["fields"][0]["value"] = "SECRET_AFTER"
        code, paths = self.apply_pair(before, actual)
        self.assertEqual(code, "VERIFY_FAILED")
        self.assertEqual(paths, ["fields[0].value"])
        differences = addition.difference_paths({"SECRET KEY!": "SECRET_BEFORE"},
                                                {"SECRET KEY!": "SECRET_AFTER"})
        self.assertEqual(differences, ["?"])
        self.assertEqual(addition.difference_paths({"SECRET_ITEM_NAME": 0},
                                                   {"SECRET_ITEM_NAME": 1}), ["?"])
        self.assertEqual(addition.difference_paths({"fields": [{"value": 0}] * 20},
                                                   {"fields": [{"value": 1}] * 20}),
                         sorted(f"fields[{index}].value" for index in range(20))[:10])
        for secret in ("SECRET_FIELD_NAME", "SECRET_BEFORE", "SECRET_AFTER", "SECRET KEY!"):
            self.assertNotIn(secret, str(paths + differences))

    def run_main(self, terminal, failure=None):
        """Run two fake writes, retaining a simulated journal on a mid-run failure."""
        journal, edits = [], []
        candidates = [before_item() | {"id": f"item-{index}"} for index in (1, 2)]

        def service(arguments, content=None):
            """Emulate list activity while keeping all item content in memory."""
            self.assertTrue(any(thread.name == "gmail-filter-progress"
                                for thread in threading.enumerate()) or not terminal.terminal)
            return candidates

        def apply(identifier, filters, domain, path):
            """Simulate a write and leave its journal when the second write fails."""
            journal.append(identifier)
            edits.append(identifier)
            if len(edits) == 2 and failure:
                if failure == "interrupt":
                    raise KeyboardInterrupt
                raise addition.verification_failure({"login": {"passwordRevisionDate": "SECRET"}},
                                                      {"login": {"passwordRevisionDate": None}})
            journal.clear()
            return True

        with patch.object(addition, "require_supported_platform"), patch.object(
                addition, "journal_identifier", return_value=None), patch.object(
                addition, "load_filters", return_value=[]), patch.object(addition, "bw", side_effect=service), \
                patch.object(addition, "apply_one", side_effect=apply), redirect_stderr(terminal), \
                redirect_stdout(io.StringIO()) as output:
            result = addition.main(["--domain", "example.com", "--filters", "input",
                                    "--apply", "--limit", "2", "--journal", "journal"])
        self.assertFalse(any(thread.name == "gmail-filter-progress" for thread in threading.enumerate()))
        return result, edits, journal, output.getvalue(), terminal.getvalue()

    def test_progress_does_not_change_writes_or_journals(self):
        """Keep terminal/nonterminal/broken-display execution equivalent on success and interruption."""
        for failure in (None, "failure", "interrupt"):
            baseline = self.run_main(Terminal(False), failure)
            self.assertNotIn("\r", baseline[4])
            for broken in (False, True):
                actual = self.run_main(Terminal(True, broken), failure)
                self.assertEqual(actual[:4], baseline[:4])
                self.assertEqual(actual[1], ["item-1", "item-2"])
                self.assertEqual(actual[2], ["item-2"] if failure else [])
                self.assertEqual(actual[0], 2 if failure else 0)
                if not broken:
                    self.assertIn("\r1/2", actual[4])
                    self.assertIn("\r.", actual[4])
                    if failure:
                        self.assertIn("\r" + ("INTERRUPTED" if failure == "interrupt" else "VERIFY_FAILED"), actual[4])
            if failure == "failure":
                self.assertEqual(baseline[4], "VERIFY_FAILED item-2\nDIFF login.passwordRevisionDate\n")
                self.assertNotIn("SECRET", baseline[4])


    def test_activity_thread_ends_when_listing_stops(self):
        """Stop and join the indicator when list fails or is interrupted before any writes."""
        for failure, code in ((InputError("BW_FAILED_3"), "BW_FAILED_3"),
                              (KeyboardInterrupt(), "INTERRUPTED")):
            stream = Terminal()
            with patch.object(addition, "require_supported_platform"), patch.object(
                    addition, "journal_identifier", return_value=None), patch.object(
                    addition, "load_filters", return_value=[]), patch.object(
                    addition, "bw", side_effect=failure), patch.object(
                    addition, "apply_one") as write, redirect_stderr(stream), redirect_stdout(io.StringIO()):
                self.assertEqual(addition.main(["--domain", "example.com", "--filters", "input",
                                               "--apply", "--limit", "1", "--journal", "journal"]), 2)
            write.assert_not_called()
            self.assertIn("\r" + code, stream.getvalue())
            self.assertFalse(any(thread.name == "gmail-filter-progress" for thread in threading.enumerate()))


    def test_started_indicator_is_joined_on_startup_interruption(self):
        """Retain a started indicator so startup interruptions cannot leave it running."""
        original_start = threading.Thread.start

        def start_then_interrupt(thread):
            """Interrupt immediately after the real helper begins running."""
            original_start(thread)
            raise KeyboardInterrupt

        stream = Terminal()
        with patch.object(threading.Thread, "start", start_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                with addition.Progress(stream).activity():
                    self.fail("An interrupted startup must not continue into the read")
        self.assertFalse(any(thread.name == "gmail-filter-progress" for thread in threading.enumerate()))

class InterruptTerminal(Terminal):
    """Raise one synthetic Ctrl+C at a selected display operation."""

    def __init__(self, trigger):
        """Configure a one-shot write predicate."""
        super().__init__()
        self.trigger, self.fired = trigger, False

    def write(self, text):
        """Interrupt once while retaining all subsequent diagnostics."""
        if not self.fired and self.trigger(text):
            self.fired = True
            raise KeyboardInterrupt
        return super().write(text)


class QCorrectionsTests(unittest.TestCase):
    """Check propagation of Ctrl+C and normalization of every diagnostic route."""

    apply_pair = ProgressAndVerificationTests.apply_pair
    actual_item = ProgressAndVerificationTests.actual_item
    run_main = ProgressAndVerificationTests.run_main

    def test_interrupt_after_completed_item_stops_next_edit(self):
        """A draw interrupt after one verified item must prevent the next write."""
        stream = InterruptTerminal(lambda text: text.startswith("\r1/2"))
        result = self.run_main(stream)
        self.assertEqual(result[0], 2)
        self.assertEqual(result[1], ["item-1"])
        self.assertEqual(result[2], [])
        self.assertIn("INTERRUPTED", result[4])
        self.assertNotIn("APPLIED", result[3])

    def test_interrupt_from_stream_mid_edit_preserves_journal(self):
        """Propagate a stream interrupt after a fake bw edit without starting a second edit."""
        stream = InterruptTerminal(lambda text: text.startswith("\r1/2"))
        journal, edits = [], []
        before = before_item()
        candidates = [before, before | {"id": "item-2"}]

        def service(arguments, content=None):
            """Interrupt after the first edit while its journal is still unverified."""
            if arguments[0] == "list":
                return candidates
            if arguments[0] == "edit":
                edits.append(arguments[2])
                addition.Progress(stream).draw("1/2")
                return {}
            return deepcopy(before)

        with patch.object(addition, "require_supported_platform"), patch.object(
                addition, "journal_identifier", return_value=None), patch.object(
                addition, "load_filters", return_value=[]), patch.object(addition, "bw", side_effect=service), \
                patch.object(addition, "publish_outputs", side_effect=lambda outputs: journal.append("item-1")), \
                patch.object(addition, "remove_journal") as remove, redirect_stderr(stream), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(addition.main(["--domain", "example.com", "--filters", "input",
                                           "--apply", "--limit", "2", "--journal", "journal"]), 2)
        self.assertEqual(edits, ["item-1"])
        self.assertEqual(journal, ["item-1"])
        remove.assert_not_called()
        self.assertIn("INTERRUPTED item-1", stream.getvalue())
        self.assertFalse(any(thread.name == "gmail-filter-progress" for thread in threading.enumerate()))

    def test_interrupt_during_error_cleanup_and_finally(self):
        """Contain interruptions in handlers and final cleanup without losing exit 2."""
        for failure in ("failure", "interrupt", None):
            stream = InterruptTerminal(lambda text: text.startswith("\r ") and "\r1/2" in stream.getvalue())
            result = self.run_main(stream, failure)
            self.assertEqual(result[0], 2)
            self.assertIn("INTERRUPTED", result[4])
            self.assertEqual(result[2], ["item-2"] if failure else [])
        with self.assertRaises(KeyboardInterrupt):
            with redirect_stderr(InterruptTerminal(lambda text: True)):
                addition.diagnostic("SAFE_CODE")

    def test_interrupt_in_terminal_detection(self):
        """Handle Ctrl+C raised by terminal detection before argument processing."""
        stream = Terminal()
        with patch.object(stream, "isatty", side_effect=KeyboardInterrupt), redirect_stderr(stream):
            self.assertEqual(addition.main([]), 2)
        self.assertIn("INTERRUPTED", stream.getvalue())

    def test_real_schema_keys_are_visible(self):
        """Keep paths for the real CLI keys added to the schema allowlist."""
        for key in ("object", "httpAuthenticationEnabled", "permissions", "autofillOnPageLoad",
                    "uriChecksum", "localData", "partial", "delete", "restore"):
            prefix = "login." if key == "httpAuthenticationEnabled" else ""
            self.assertEqual(addition.difference_paths({key: 0}, {key: 1}, prefix.rstrip(".")),
                             [prefix + key])

    def test_all_verification_routes_ignore_accepted_differences(self):
        """Show just the rejected field while all permitted metadata differences coexist."""
        before = before_item()
        before.update(revisionDate="old", passwordHistory=[],
                      attachments=[{"id": "attachment", "url": "old"}],
                      fields=[{"name": "SECRET_NAME", "type": 0, "value": "SECRET_VALUE"}])
        for route in ("existing", "appended", "cardinality", "other"):
            actual = self.actual_item(before)
            actual.update(revisionDate="new", passwordHistory=None,
                          attachments=[{"id": "attachment", "url": "new"}])
            actual["login"]["passwordRevisionDate"] = None
            actual["fields"][-1].pop("linkedId")
            actual["fields"][-1]["value"] = None
            if route == "existing":
                actual["fields"][0]["value"] = "SECRET_CHANGED"
                expected = ["fields[0].value"]
            elif route == "appended":
                actual["fields"][-1]["type"] = 1
                expected = ["fields[1].type"]
            elif route == "cardinality":
                actual["fields"].append({"name": "SECRET_EXTRA", "type": 0, "value": "SECRET"})
                expected = ["fields[2]"]
            else:
                actual["login"]["fido2Credentials"] = None
                expected = ["login.fido2Credentials"]
            code, paths = self.apply_pair(before, actual)
            self.assertEqual(code, "VERIFY_FAILED")
            self.assertEqual(paths, expected)
            self.assertNotIn("SECRET", str(paths))

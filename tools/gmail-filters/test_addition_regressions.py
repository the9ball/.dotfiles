"""Compact public-behavior regressions for journal and write validation."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import unittest
from unittest.mock import patch

import add_label_fields as addition
from test_regressions import outcome
from test_vault import item
from test_planner import entry, ADDRESS


class AdditionRegressionTests(unittest.TestCase):
    """Check fail-closed validation and apply argument gates without platform dependencies."""

    def test_ids_and_targets(self):
        """Reject unsafe identifiers and omit registered recipients from the write targets."""
        for identifier in ("bad id", "-bad", "x" * 81):
            self.assertEqual(outcome(addition.item_identifier, {"id": identifier}), ("ERROR", "InputError"))
        candidate = item() | {"fields": []}
        self.assertFalse(addition.is_target(candidate, [entry(to=ADDRESS)], "example.com"))

    def test_journal_validation(self):
        """Reject links and malformed IDs instead of trusting journal contents."""
        for symlink, data in ((True, b"item-1\n"), (False, b"bad id\n")):
            with patch.object(addition.os.path, "lexists", return_value=True), patch.object(
                    addition.Path, "is_symlink", return_value=symlink), patch.object(
                    addition, "read_bounded", return_value=data):
                self.assertEqual(outcome(addition.journal_identifier, "journal"), ("ERROR", "InputError"))

    def test_write_verification(self):
        """Validate reread identity, appended-field cardinality and contents, and revision tolerance."""
        before = item() | {"fields": [], "revisionDate": "old"}
        appended = {"name": "gmail-label", "type": 0, "value": "", "linkedId": None}
        good = before | {"fields": [appended], "revisionDate": "new"}
        cases = [(before | {"id": "other"}, good | {"id": "other"}, "ERROR"), (before, good, "OK")]
        cases += [(before, before | {"fields": fields}, "ERROR") for fields in
                  ([], [appended, appended], [appended | {"name": "other"}],
                   [appended | {"type": 1}], [appended | {"value": "nonempty"}])]
        for initial, actual, expected in cases:
            with patch.object(addition, "bw", side_effect=[deepcopy(initial), {}, deepcopy(actual)]), \
                    patch.object(addition, "publish_outputs") as publish, patch.object(addition, "remove_journal"):
                result = outcome(addition.apply_one, "item-1", [], "example.com", "journal")
                if initial["id"] != "item-1":
                    publish.assert_not_called()
            self.assertEqual(result, ("OK", True) if expected == "OK" else ("ERROR", "InputError"))

    def test_argument_and_duplicate_gates(self):
        """Reject missing limits, missing journals, duplicate IDs and wrong confirmations before writes."""
        base = ["--domain", "example.com", "--filters", "input"]
        cases = [(base + ["--apply", "--journal", "journal"], None, []),
                 (base + ["--apply", "--journal", "journal", "--limit", "0"], None, []),
                 (base + ["--apply", "--limit", "1"], None, []),
                 (["--journal", "journal", "--confirm-item", "other"], "item-1", []),
                 (base, None, [item() | {"fields": []}] * 2)]
        for arguments, previous, items in cases:
            with patch.object(addition, "require_supported_platform"), patch.object(
                    addition, "journal_identifier", return_value=previous), patch.object(
                    addition, "load_filters", return_value=[]), patch.object(
                    addition, "bw", return_value=items), patch.object(
                    addition, "remove_journal") as remove, redirect_stderr(io.StringIO()), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(outcome(addition.main, arguments), ("OK", 2))
                remove.assert_not_called()

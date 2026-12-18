import os
from pathlib import Path
import tempfile
import unittest

from offline import (InputError, canonical_bytes, extract, normalize_address, parse_json, reconcile,
                     validate_rules, write_private)

VAULT = "10000000-0000-4000-8000-000000000000"
ITEM = "20000000-0000-4000-8000-000000000000"
ITEM2 = "30000000-0000-4000-8000-000000000000"
ADDRESS = "U.ser+tag@example.test"
RULE = {"vault_id": VAULT, "item_id": ITEM, "address": ADDRESS, "label": "Read later",
        "sources": ["username"], "attestation": {"sub": "fixture", "email": "fixture@gmail.com",
        "condition": {"to": ADDRESS}, "route": "r1", "positive": "sha256:" + "1" * 64,
        "negative": "sha256:" + "2" * 64, "bcc": "sha256:" + "3" * 64}}


def entry(item_id=ITEM, username=ADDRESS, fields=None):
    """Return a synthetic vault login item with secret-looking fields that must never be retained."""
    return {"type": 1, "id": item_id, "name": "SECRET-NAME", "notes": "note@example.test",
            "login": {"username": username, "password": "password@example.test",
                      "totp": "totp@example.test"}, "fields": fields}


def scan(*items, include_subdomains=False):
    """Extract a scan from the given vault items for the synthetic vault and domain."""
    return extract({"encrypted": False, "items": list(items)}, vault_id=VAULT,
                   domain="EXAMPLE.TEST", include_subdomains=include_subdomains)


class OfflineTests(unittest.TestCase):
    def test_strict_json(self):
        """Duplicate keys, non-finite numbers, bad encodings, trailing data and deep nesting are rejected."""
        for data in (b'{"x":1,"x":2}', b'NaN', b'1e100000', b'\xff', b'[] []',
                     b'[' * 1500 + b']' * 1500):
            with self.subTest(data=data[:30]), self.assertRaises(InputError):
                parse_json(data)

    def test_strict_vault_shape(self):
        """Encrypted, organization-owned or malformed vaults and fields are rejected."""
        for doc in (None, {"items": []}, {"encrypted": 0, "items": []},
                    {"encrypted": True, "items": []},
                    {"encrypted": False, "items": [{"type": True}]},
                    {"encrypted": False, "items": [{"type": 1, "organizationId": ITEM}]}):
            with self.subTest(doc=doc), self.assertRaises(InputError):
                extract(doc, vault_id=VAULT, domain="example.test")
        with self.assertRaises(InputError):
            scan(entry(fields=[{"type": False, "value": "bad@example.test"}]))

    def test_projection_and_types(self):
        """Only in-scope addresses from login and text fields are kept, and no secret content survives."""
        fields = [{"type": field_type, "name": "SECRET-FIELD",
                   "value": f"secret{field_type}@example.test"}
                  for field_type in (1, 2, 3, 99)]
        fields += [{"type": 0, "name": " EMAIL ", "value": ADDRESS},
                   {"type": 0, "name": "SECRET-EMIAL", "value": "extra@example.test"}]
        row = scan(entry(fields=fields))["items"][0]
        self.assertIn({"address": ADDRESS, "sources": ["email_field", "username"]}, row["candidates"])
        self.assertIn({"address": "extra@example.test", "sources": ["text_field"]}, row["candidates"])
        payload = canonical_bytes(row)
        for sentinel in (b"SECRET", b"secret", b"password", b"totp", b"note@"):
            self.assertNotIn(sentinel, payload)

    def test_error_never_carries_raw(self):
        """An invalid field raises a fixed code that does not include the raw input."""
        with self.assertRaises(InputError) as raised:
            scan(entry(username={"bad": "SENTINEL-SECRET"}))
        self.assertEqual(str(raised.exception), "invalid_searchable_field")

    def test_domain_and_address_literals(self):
        """Only the exact domain, plus descendants when requested, is in scope."""
        user = "U.ser+tag@EXAMPLE.TEST x@a.example.test y@notexample.test z@example.test.evil"
        default = scan(entry(username=user))["items"][0]["candidates"]
        self.assertEqual([candidate["address"] for candidate in default], [ADDRESS])
        descendants = scan(entry(username=user), include_subdomains=True)["items"][0]["candidates"]
        self.assertEqual([candidate["address"] for candidate in descendants], [ADDRESS, "x@a.example.test"])

    def test_address_whole_tokens(self):
        """Only whole, well-formed address tokens count; ambiguous ones become warnings."""
        self.assertEqual(scan(entry(username="Display <U.ser+tag@EXAMPLE.TEST>"))["items"][0]
                         ["candidates"][0]["address"], ADDRESS)
        for token in ("https://x@example.test", "bad..x@example.test", '"x"@example.test',
                      "☃x@example.test", "x@example.test.", "x@example.test/"):
            with self.subTest(token=token):
                row = scan(entry(username=token))["items"][0]
                self.assertEqual(row["candidates"], [])
                self.assertEqual(row["warnings"], ["unsupported_address"])
        with self.assertRaises(InputError):
            normalize_address("x@e.test-")

    def test_missing_duplicate_and_other_types(self):
        """Missing and duplicate IDs are warned about, and non-login items are ignored."""
        other = {"type": 2, "id": ITEM}
        self.assertEqual(scan(entry(), other)["items"][0]["warnings"], ["duplicate_id"])
        row = scan(entry(None))["items"][0]
        self.assertIsNone(row["item_id"])
        self.assertEqual(row["warnings"], ["missing_id"])
        self.assertNotIn("addition", {event["reason"] for event in reconcile(scan(entry(None)), [])["events"]})

    def test_reimport_continuity(self):
        """A reimport is order- and name-independent and reconciles to confirmed or unobserved events."""
        real = entry()
        renamed = {**real, "name": "other"}
        second = entry(ITEM2, username="new@example.test")
        self.assertEqual(scan(real, second), scan(second, renamed))
        self.assertIn("confirmed", {event["reason"] for event in reconcile(scan(real), [RULE])["events"]})
        self.assertEqual([event["reason"] for event in reconcile(scan(), [RULE])["events"]], ["unobserved"])
        self.assertEqual({event["reason"]
                          for event in reconcile(scan(entry(username="new@example.test")), [RULE])["events"]}, {"address_change", "unobserved"})

    def test_source_action_multiple_and_no_candidate(self):
        """Reconcile reports source, action, address, multiple and no-candidate changes without altering the rules."""
        original = canonical_bytes(RULE)
        proposed = {field_name: field_value for field_name, field_value in RULE.items()
                    if field_name != "attestation"}
        proposed["label"] = "Alternative"
        derived = scan(entry(username="new@example.test",
                             fields=[{"type": 0, "name": "email", "value": ADDRESS}]),
                       entry(ITEM2, username=None))
        events = reconcile(derived, [RULE], proposed_rules=[proposed])["events"]
        self.assertEqual({event["reason"] for event in events}, {"action_change", "source_change",
                         "multiple_candidates", "no_candidate", "address_change"})
        self.assertEqual(canonical_bytes(RULE), original)

    def test_invalid_derived_or_confirmed_rejected(self):
        """A scan with extra fields or a rule for another address is rejected."""
        invalid = scan(entry())
        invalid["items"][0]["candidates"][0]["extra"] = "SENTINEL"
        with self.assertRaises(InputError):
            reconcile(invalid, [RULE])
        wrong = {**RULE, "address": "other@example.test"}
        with self.assertRaises(InputError):
            reconcile(scan(entry()), [wrong])

    def test_exclusive_private_output(self):
        """Private output is created once with mode 0600 and never overwritten or written through a symlink."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "output"
            write_private(path, scan(entry()))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            previous = path.read_bytes()
            with self.assertRaises(InputError):
                write_private(path, {})
            link = Path(directory) / "link"
            link.symlink_to(path)
            with self.assertRaises(InputError):
                write_private(link, {})
            self.assertEqual(path.read_bytes(), previous)


    def test_evidence_references_are_distinct_content_digests(self):
        """Confirmed rules accept only distinct lowercase sha256:<hex> evidence references."""
        self.assertEqual(validate_rules([RULE]), [RULE])
        for field, wrong in (("positive", "example1"), ("negative", "sha256:" + "A" * 64),
                             ("bcc", "sha256:" + "3" * 65), ("bcc", RULE["attestation"]["positive"])):
            with self.subTest(field=field, wrong=wrong):
                bad = {**RULE, "attestation": {**RULE["attestation"], field: wrong}}
                with self.assertRaises(InputError):
                    validate_rules([bad])

if __name__ == "__main__":
    unittest.main()

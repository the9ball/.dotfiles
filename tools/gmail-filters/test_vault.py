"""Synthetic vault projection tests."""

import unittest

from safe_io import InputError
from vault import addresses, eligible, has_label, normalize_domain, read_vault


def item(value="Sample", username="a@example.com"):
    """Construct a personal login using synthetic values only."""
    return {"id": "item-1", "type": 1, "name": "Sample service",
            "login": {"username": username, "password": "SECRET_SENTINEL"},
            "fields": [{"name": " gmail-LABEL ", "type": 0, "value": value}]}


class VaultTests(unittest.TestCase):
    """Check eligibility and restricted address extraction."""

    def test_projection(self):
        """Exclude label values and secret fields from address discovery."""
        candidate = item("b@example.com")
        candidate["fields"].append({"name": "Secret", "type": 1, "value": "c@example.com"})
        self.assertEqual(addresses(candidate, "example.com"), {"a@example.com"})
        self.assertTrue(has_label(candidate))
        collected, count = read_vault([candidate], "example.com")
        self.assertEqual(count, 0)
        self.assertEqual(set(collected), {"a@example.com"})
        self.assertNotIn("SECRET_SENTINEL", str(collected))

    def test_eligibility(self):
        """Skip deleted, archived, organization and non-login items."""
        for change in ({"deletedDate": "date"}, {"archivedDate": "date"},
                       {"archived": True}, {"organizationId": "organization"}, {"type": 2}):
            candidate = item() | change
            self.assertFalse(eligible(candidate))
            self.assertFalse(read_vault([candidate], "example.com")[0])

    def test_validation(self):
        """Reject malformed structures with fixed codes."""
        self.assertEqual(normalize_domain("EXAMPLE.COM"), "example.com")
        for domain in ("", "example", "-x.com", "é.com"):
            with self.assertRaises(InputError):
                normalize_domain(domain)
        for candidate in (None, {}, [None], [item() | {"fields": [1]}]):
            with self.assertRaises(InputError):
                read_vault(candidate, "example.com")

    def test_nameless_text_fields(self):
        """Read nameless Text values without treating them as label fields."""
        for field in ({"type": 0, "value": "b@example.com"},
                      {"name": None, "type": 0, "value": "b@example.com"}):
            candidate = item() | {"fields": [field]}
            self.assertEqual(addresses(candidate, "example.com"),
                             {"a@example.com", "b@example.com"})
            self.assertFalse(has_label(candidate))
            self.assertEqual(set(read_vault([candidate], "example.com")[0]),
                             {"a@example.com", "b@example.com"})

    def test_missing_address_specifications(self):
        """Surface only nonempty included specifications lacking the selected domain."""
        for label in ("Sample", "", "-"):
            collected, _ = read_vault([item(label, "a@example.invalid")], "example.com")
            self.assertEqual(bool(collected), label == "Sample")

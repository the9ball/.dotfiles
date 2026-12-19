import json
import unittest

from bitwarden import extract
from planner import validate_address_list
from safe_io import InputError

SECRET = "secret-sentinel-value"


def login(username=None, fields=None, organization=None, **extra):
    """Return a Login item carrying secrets in every field the extractor must not read."""
    item = {"type": 1, "id": "11111111-1111-4111-8111-111111111111",
            "name": f"name {SECRET}@example.test", "notes": f"{SECRET}@example.test",
            "login": {"username": username, "password": f"{SECRET}@example.test",
                      "totp": SECRET, "uris": [{"uri": f"https://{SECRET}@example.test"}]},
            "fields": fields, "organizationId": organization}
    item.update(extra)
    return item


class Extraction(unittest.TestCase):
    def run_extract(self, items, domains=("example.test",), **options):
        """Extract from a list-shaped document with the label "Aliases"."""
        return extract(items, list(domains), "Aliases", **options)

    def test_username_and_text_fields_are_read(self):
        """Addresses come from usernames and Text fields, lowercased and deduplicated."""
        items = [login("Shop@Example.test"),
                 login(None, [{"type": 0, "name": "email", "value": "a@example.test, b@other.test"},
                              {"type": 0, "name": "note", "value": "<SHOP@example.test>"}])]
        document, warnings = self.run_extract(items)
        self.assertEqual(document, {"version": 1, "domains": ["example.test"], "entries": [
            {"address": "a@example.test", "label": "Aliases"},
            {"address": "shop@example.test", "label": "Aliases"}]})
        self.assertEqual(sum(warnings.values()), 0)

    def test_secret_fields_are_never_read(self):
        """Passwords, TOTP, notes, names, URIs and non-Text custom fields never reach the output."""
        items = [login("a@example.test", [
            {"type": 1, "name": "hidden", "value": f"{SECRET}@example.test"},
            {"type": 2, "name": "flag", "value": "true"},
            {"type": 3, "name": "linked", "value": None, "linkedId": 100}]),
            {"type": 2, "secureNote": {"type": 0}, "notes": f"{SECRET}@example.test",
             "organizationId": None},
            {"type": 3, "card": {"number": SECRET}, "organizationId": None}]
        document, _ = self.run_extract(items)
        self.assertNotIn(SECRET, json.dumps(document))
        self.assertEqual([entry["address"] for entry in document["entries"]], ["a@example.test"])

    def test_plaintext_export_shape_is_accepted_and_encrypted_is_refused(self):
        """A plaintext individual export works; encrypted or other shapes are refused."""
        document, _ = extract({"encrypted": False, "folders": [], "items": [login("a@example.test")]},
                              ["example.test"], "Aliases")
        self.assertEqual(len(document["entries"]), 1)
        for shape in ({"encrypted": True, "items": []}, {"items": []}, "text", None):
            with self.subTest(shape=shape), self.assertRaises(InputError):
                extract(shape, ["example.test"], "Aliases")

    def test_organization_items_are_skipped_and_counted(self):
        """Items owned by an organization are not searched but are counted in the warnings."""
        document, warnings = self.run_extract(
            [login("a@example.test", organization="22222222-2222-4222-8222-222222222222"),
             login("b@example.test")])
        self.assertEqual([entry["address"] for entry in document["entries"]], ["b@example.test"])
        self.assertEqual(warnings["organization_item_skipped"], 1)

    def test_domain_scope_and_subdomains(self):
        """Only listed domains match unless subdomains are requested, which adds their hosts."""
        items = [login("a@example.test"), login("b@mail.example.test"), login("c@badexample.test")]
        document, _ = self.run_extract(items)
        self.assertEqual([entry["address"] for entry in document["entries"]], ["a@example.test"])
        document, _ = self.run_extract(items, include_subdomains=True)
        self.assertEqual([entry["address"] for entry in document["entries"]],
                         ["a@example.test", "b@mail.example.test"])
        self.assertEqual(document["domains"], ["example.test", "mail.example.test"])
        validate_address_list(document)

    def test_unsupported_and_quoted_candidates_are_counted_not_used(self):
        """Unsupported addresses and values with quoted or comment syntax are counted only."""
        items = [login("x..y@example.test"),
                 login(None, [{"type": 0, "name": "e", "value": '"Name" <q@example.test>'}])]
        document, warnings = self.run_extract(items)
        self.assertEqual(document["entries"], [])
        self.assertEqual(warnings["unsupported_address"], 2)

    def test_output_is_valid_address_list_and_errors_carry_no_values(self):
        """The output passes list validation, and structural errors carry fixed codes only."""
        document, _ = self.run_extract([login("a@example.test")])
        validate_address_list(document)
        for items in ([{"type": "1"}], [login(f"{SECRET}@example.test", fields=SECRET)],
                      [{"type": 1, "login": SECRET, "organizationId": None}]):
            with self.subTest(items=items), self.assertRaises(InputError) as raised:
                self.run_extract(items)
            self.assertNotIn(SECRET, str(raised.exception))

    def test_more_addresses_than_generate_accepts_are_refused(self):
        """Extraction never writes a list that `generate` would refuse for its size."""
        self.assertEqual(len(self.run_extract(
            [login(f"a{index}@example.test") for index in range(1000)])[0]["entries"]), 1000)
        with self.assertRaises(InputError) as raised:
            self.run_extract([login(f"a{index}@example.test") for index in range(1001)])
        self.assertEqual(str(raised.exception), "TOO_MANY_ADDRESSES")

    def test_invalid_arguments_are_refused(self):
        """Empty domains, invalid domains, invalid labels and non-boolean flags are refused."""
        for arguments in (([], "Aliases", False), (["localhost"], "Aliases", False),
                          (["example.test"], " ", False), (["example.test"], "Aliases", 1)):
            with self.subTest(arguments=arguments), self.assertRaises(InputError):
                extract([], *arguments[:2], include_subdomains=arguments[2])


if __name__ == "__main__":
    unittest.main()

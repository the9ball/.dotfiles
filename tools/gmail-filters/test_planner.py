import unittest

from filters_xml import parse_filter_export, render_import
from planner import (ACTION_REQUIRED, FILTER_LIMIT, IMPORT_NOT_NEEDED, IMPORT_READY,
                     LIMIT_EXCEEDED, classify, mentions_address, mentions_whole_domain,
                     normalize_address, validate_address_list, validate_label)
from safe_io import InputError

DOMAINS = frozenset({"example.test"})


def managed(address, label):
    """Return the properties of a managed filter as Gmail exports it, with default size noise."""
    return {"to": address, "label": label, "sizeOperator": "s_sl", "sizeUnit": "s_smb"}


def decisions(result):
    """Return {address: (classification, reason)} for every listed address in a result."""
    return {decision.address: (decision.classification, decision.reason)
            for decision in result.additions + result.unchanged + result.actions}


def address_list(*pairs, domains=("example.test",)):
    """Return an address list document for (address, label) pairs."""
    return {"version": 1, "domains": list(domains),
            "entries": [{"address": address, "label": label} for address, label in pairs]}


class AddressRules(unittest.TestCase):
    def test_supported_addresses_are_lowercased(self):
        """Supported addresses are accepted and lowercased as a whole."""
        self.assertEqual(normalize_address("Shop.Main+tag_1-x@Example.TEST"),
                         "shop.main+tag_1-x@example.test")

    def test_unsupported_addresses_are_refused(self):
        """Addresses outside the supported subset raise UNSUPPORTED_ADDRESS."""
        for value in (".a@example.test", "a.@example.test", "a..b@example.test", "a{b}@example.test",
                      "a@b@example.test", "a@localhost", "a@-x.test", "あ@example.test",
                      "a" * 65 + "@example.test", "a@" + "b" * 250 + ".test",
                      "\u212a@example.test", "a@example.\u212atest", 1, None):
            with self.subTest(value=value), self.assertRaises(InputError) as raised:
                normalize_address(value)
            self.assertEqual(str(raised.exception), "UNSUPPORTED_ADDRESS")

    def test_labels_must_be_xml_safe_and_bounded(self):
        """Labels reject empty, padded, overlong, control and lone-surrogate values."""
        self.assertEqual(validate_label("Parent/Child あ"), "Parent/Child あ")
        for value in ("", " a", "a ", "a" * 226, "a\tb", "a\x00", "a\x7f", "a\x85b",
                      "a\ud800", "\ufffe", 3):
            with self.subTest(value=value), self.assertRaises(InputError):
                validate_label(value)


class AddressListValidation(unittest.TestCase):
    def test_valid_list_is_normalized(self):
        """A valid list returns its domains and lowercase address-to-label mapping."""
        domains, labels = validate_address_list(address_list(("A@Example.test", "L")))
        self.assertEqual((domains, labels), (DOMAINS, {"a@example.test": "L"}))

    def test_invalid_lists_are_refused(self):
        """Structural problems, foreign domains and case-insensitive duplicates are refused."""
        cases = {
            "unknown key": ({**address_list(), "extra": 1}, "INVALID_ADDRESS_LIST"),
            "boolean version": ({**address_list(), "version": True}, "INVALID_ADDRESS_LIST"),
            "no domains": (address_list(domains=()), "INVALID_ADDRESS_LIST"),
            "duplicate domain": (address_list(domains=("example.test", "EXAMPLE.test")),
                                 "DUPLICATE_DOMAIN"),
            "entry key": ({**address_list(), "entries": [{"address": "a@example.test"}]},
                          "INVALID_ADDRESS_LIST"),
            "outside domains": (address_list(("a@other.test", "L")), "ADDRESS_OUTSIDE_DOMAINS"),
            "case duplicate": (address_list(("a@example.test", "L"), ("A@example.test", "M")),
                               "DUPLICATE_ADDRESS"),
            "bad label": (address_list(("a@example.test", " L")), "INVALID_LABEL"),
            "too many": (address_list(*[(f"a{index}@example.test", "L") for index in range(1001)]),
                         "TOO_MANY_ADDRESSES"),
        }
        for name, (document, code) in cases.items():
            with self.subTest(case=name), self.assertRaises(InputError) as raised:
                validate_address_list(document)
            self.assertEqual(str(raised.exception), code)


class TokenMatching(unittest.TestCase):
    def test_address_tokens(self):
        """Whole-token occurrences match case-insensitively; longer local parts or hosts do not."""
        address = "a@example.test"
        for value in ("a@example.test", "A@Example.Test", "a@example.test OR b@example.test",
                      "{a@example.test b@example.test}", "-to:a@example.test",
                      "mail for a@example.test.", "(a@example.test)", "\"a@example.test\""):
            with self.subTest(value=value):
                self.assertTrue(mentions_address(value, address))
        for value in ("ba@example.test", "b.a@example.test", "a@example.testing",
                      "a@example.test.org", "a@example.test-x", "あa@example.test",
                      "a@example.testあ", "x+a@example.test"):
            with self.subTest(value=value):
                self.assertFalse(mentions_address(value, address))

    def test_whole_domain_tokens(self):
        """Only `@domain` without a local part or the bare domain counts as a domain-wide condition."""
        for value in ("@example.test", "to:@Example.test", "example.test", "x OR example.test.",
                      "(@example.test)"):
            with self.subTest(value=value):
                self.assertTrue(mentions_whole_domain(value, "example.test"))
        for value in ("noreply@example.test", "x@example.test OR y@example.test",
                      "sub.example.test", "@sub.example.test", "example.testing", "myexample.test",
                      "a.b@example.test"):
            with self.subTest(value=value):
                self.assertFalse(mentions_whole_domain(value, "example.test"))


class Classification(unittest.TestCase):
    def classify_one(self, entries, label="Aliases", address="a@example.test"):
        """Classify a single listed address against the given entries."""
        return classify(entries, DOMAINS, {address: label})

    def test_each_row_of_the_table(self):
        """Every row of the ordered classification table produces its class and reason."""
        cases = {
            "missing": ([], ("C2", "MISSING")),
            "present": ([managed("a@example.test", "Aliases")], ("C1", "PRESENT")),
            "present case variant": ([managed("A@EXAMPLE.test", "Aliases")], ("C1", "PRESENT")),
            "complex mention": ([{"hasTheWord": "a@example.test", "label": "X"}],
                                ("C3", "COMPLEX_FILTER_MENTIONS_ADDRESS")),
            "or in to": ([{"to": "a@example.test OR c@example.test", "label": "Aliases"}],
                         ("C3", "COMPLEX_FILTER_MENTIONS_ADDRESS")),
            "negated": ([{"doesNotHaveTheWord": "a@example.test", "label": "X"}],
                        ("C3", "COMPLEX_FILTER_MENTIONS_ADDRESS")),
            "unknown property": ([{"to": "a@example.test", "newCondition": "x", "label": "A"}],
                                 ("C3", "COMPLEX_FILTER_MENTIONS_ADDRESS")),
            "domain wide": ([{"to": "@example.test", "shouldTrash": "true"}],
                            ("C3", "DOMAIN_WIDE_FILTER")),
            "bare domain": ([{"hasTheWord": "example.test", "label": "X"}],
                            ("C3", "DOMAIN_WIDE_FILTER")),
            "other actions": ([{**managed("a@example.test", "Aliases"), "shouldArchive": "true"}],
                              ("C3", "OTHER_ACTIONS_FOR_ADDRESS")),
            "duplicates": ([managed("a@example.test", "Aliases")] * 2, ("C5", "DUPLICATE_FILTERS")),
            "label differs": ([managed("a@example.test", "Old")], ("C4", "LABEL_DIFFERS")),
            "same wrong labels": ([managed("a@example.test", "Old")] * 2,
                                  ("C3", "CONFLICTING_LABELS")),
            "partly matching labels": ([managed("a@example.test", "Aliases"),
                                        managed("a@example.test", "Old")],
                                       ("C3", "CONFLICTING_LABELS")),
        }
        for name, (entries, expected) in cases.items():
            with self.subTest(case=name):
                self.assertEqual(decisions(self.classify_one(entries))["a@example.test"], expected)

    def test_non_ascii_lookalike_is_never_the_managed_filter(self):
        """A filter for KELVIN SIGN + domain is not taken as the existing filter for k@domain."""
        result = self.classify_one([{"to": "\u212a@example.test", "label": "Aliases"}],
                                   address="k@example.test")
        self.assertNotEqual(decisions(result)["k@example.test"][0], "C1")
        self.assertEqual(result.summary, ACTION_REQUIRED)

    def test_unlisted_duplicates_are_all_reported(self):
        """Every unlisted managed filter is reported, duplicates included."""
        result = self.classify_one([managed("old@example.test", "A")] * 2)
        self.assertEqual(len(result.unlisted), 2)

    def test_size_noise_counts_only_with_default_values_and_no_size(self):
        """Default size properties are ignored; a real size condition makes the filter complex."""
        sized = {**managed("a@example.test", "Aliases"), "size": "10"}
        other_unit = {**managed("a@example.test", "Aliases"), "sizeUnit": "s_skb"}
        for entries in ([sized], [other_unit]):
            with self.subTest(entries=entries):
                self.assertEqual(decisions(self.classify_one(entries))["a@example.test"][0], "C3")

    def test_unrelated_filters_never_affect_listed_addresses(self):
        """Filters for other addresses, other domains or with the address only in actions are ignored."""
        entries = [managed("ba@example.test", "X"), managed("myshop@example.test", "X"),
                   {"from": "noreply@example.test", "label": "X"},
                   {"to": "x@example.test OR y@example.test", "label": "X"},
                   {"to": "a@other.test", "label": "X"},
                   {"hasTheWord": "a@example.test.org", "label": "X"},
                   {"from": "boss@other.test", "forwardTo": "a@example.test"}]
        result = classify(entries, DOMAINS, {"a@example.test": "L", "shop@example.test": "L"})
        self.assertEqual(decisions(result), {"a@example.test": ("C2", "MISSING"),
                                             "shop@example.test": ("C2", "MISSING")})

    def test_inspection_only_steps_for_conflicts(self):
        """C3 decisions never prescribe editing or deleting; C4 and C5 do."""
        result = classify([{"to": "@example.test", "label": "X"},
                           managed("b@example.test", "Old"),
                           managed("c@example.test", "L"), managed("c@example.test", "L")],
                          DOMAINS, {"a@example.test": "L"})
        conflict = result.actions[0]
        self.assertEqual((conflict.classification, conflict.reason), ("C3", "DOMAIN_WIDE_FILTER"))
        self.assertTrue(any("this domain's addresses" in step for step in conflict.steps))
        self.assertFalse(any("delete" in step.lower() or "edit" in step.lower()
                             for step in conflict.steps))
        result = classify([managed("b@example.test", "Old"), managed("c@example.test", "L"),
                           managed("c@example.test", "L")],
                          DOMAINS, {"b@example.test": "L", "c@example.test": "L"})
        for decision in result.actions:
            self.assertTrue(any("delete" in step.lower() or "edit" in step.lower()
                                for step in decision.steps))

    def test_summary_codes(self):
        """Summary codes follow additions, actions and the filter limit; unlisted items do not count."""
        unlisted = [managed("old@example.test", "Aliases")]
        self.assertEqual(self.classify_one(unlisted + [managed("a@example.test", "Aliases")])
                         .summary, IMPORT_NOT_NEEDED)
        result = self.classify_one(unlisted)
        self.assertEqual((result.summary, [decision.address for decision in result.additions]),
                         (IMPORT_READY, ["a@example.test"]))
        self.assertEqual(len(result.unlisted), 1)
        self.assertEqual(self.classify_one([managed("a@example.test", "Old")]).summary,
                         ACTION_REQUIRED)
        mixed = classify([managed("b@example.test", "Old")], DOMAINS,
                         {"a@example.test": "L", "b@example.test": "L"})
        self.assertEqual((mixed.summary, len(mixed.additions)), (ACTION_REQUIRED, 1))

    def test_filter_limit_boundary(self):
        """Existing plus added filters may reach the limit but not exceed it."""
        others = [{"from": f"s{index}@other.test", "label": "X"} for index in range(FILTER_LIMIT - 1)]
        self.assertEqual(self.classify_one(others).summary, IMPORT_READY)
        self.assertEqual(self.classify_one(others + [{"from": "x@other.test"}]).summary,
                         LIMIT_EXCEEDED)

    def test_unlisted_reports_only_managed_filters_in_listed_domains(self):
        """Unlisted reporting covers managed filters of listed domains only."""
        result = self.classify_one([managed("old@example.test", "A"), managed("old@other.test", "A"),
                                    {"to": "old2@example.test", "shouldTrash": "true"}])
        self.assertEqual([entry["to"] for entry in result.unlisted], ["old@example.test"])


class RoundTrip(unittest.TestCase):
    def test_imported_then_reexported_filters_are_all_present(self):
        """Generated filters, re-exported with Gmail's extra metadata and case changes, need no import."""
        labels = {"a@example.test": "Aliases", "shop.main+x@example.test": "Shop/Orders あ"}
        first = classify([], DOMAINS, labels)
        generated = render_import([(decision.address, decision.label)
                                   for decision in first.additions]).decode("utf-8")
        reexported = (generated
                      .replace("<feed ", "<feed ", 1)
                      .replace("<updated>1970-01-01T00:00:00Z</updated>",
                               "<updated>2026-12-01T00:00:00Z</updated><author><name>U</name>"
                               "<email>u@example.com</email></author>", 1)
                      .replace("<title>Mail Filter</title>",
                               "<title>Mail Filter</title><id>tag:mail.google.com,2008:filter:1</id>"
                               "<updated>2026-12-01T00:00:00Z</updated>")
                      .replace('<apps:property name="label"',
                               '<apps:property name="sizeOperator" value="s_sl"/>'
                               '<apps:property name="sizeUnit" value="s_smb"/>'
                               '<apps:property name="label"')
                      .replace("a@example.test", "A@Example.test"))
        second = classify(parse_filter_export(reexported.encode("utf-8")), DOMAINS, labels)
        self.assertEqual(second.summary, IMPORT_NOT_NEEDED)
        self.assertEqual(len(second.unchanged), 2)


if __name__ == "__main__":
    unittest.main()

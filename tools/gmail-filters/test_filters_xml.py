import unittest

from filters_xml import MAX_FILTERS, XML_LIMIT, parse_filter_export, render_import
from safe_io import InputError

HEAD = ("<?xml version='1.0' encoding='UTF-8'?><feed xmlns='http://www.w3.org/2005/Atom' "
        "xmlns:apps='http://schemas.google.com/apps/2006'>")
EXPORT_LIKE = """<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns='http://www.w3.org/2005/Atom' xmlns:apps='http://schemas.google.com/apps/2006'>
  <title>Mail Filters</title>
  <id>tag:mail.google.com,2008:filters:z0000001</id>
  <updated>2026-12-01T00:00:00Z</updated>
  <author>
    <name>Sample User</name>
    <email>sample@example.com</email>
  </author>
  <entry>
    <category term='filter'></category>
    <title>Mail Filter</title>
    <id>tag:mail.google.com,2008:filter:z0000001</id>
    <updated>2026-12-01T00:00:00Z</updated>
    <content></content>
    <apps:property name='to' value='alias@example.com'/>
    <apps:property name='label' value='Aliases'/>
    <apps:property name='sizeOperator' value='s_sl'/>
    <apps:property name='sizeUnit' value='s_smb'/>
  </entry>
</feed>
"""


def document(body):
    """Wrap entry markup in a minimal Atom feed and return it as bytes."""
    return (HEAD + body + "</feed>").encode("utf-8")


def entry(*properties, extra=""):
    """Return one entry element with the given (name, value) properties and extra markup."""
    rendered = "".join(f"<apps:property name='{name}' value='{value}'/>"
                       for name, value in properties)
    return f"<entry><category term='filter'/>{extra}{rendered}</entry>"


class LegacyParseFilterExport(unittest.TestCase):
    def assert_refused(self, data, code):
        """Assert that parsing the data fails with the given fixed code."""
        with self.assertRaises(InputError) as raised:
            parse_properties(data)
        self.assertEqual(str(raised.exception), code)

    def assert_parse_succeeds(self, data):
        """Turn an unexpected parser rejection into an assertion failure."""
        try:
            return parse_properties(data)
        except InputError as error:
            self.fail(f"Unexpected parser rejection: {error}")

    def test_export_shaped_document_is_parsed(self):
        """An export with feed metadata, author and per-entry metadata yields its properties."""
        self.assertEqual(self.assert_parse_succeeds(EXPORT_LIKE.encode("utf-8")), [{
            "to": "alias@example.com", "label": "Aliases",
            "sizeOperator": "s_sl", "sizeUnit": "s_smb"}])

    def test_indented_and_single_line_documents_are_equivalent(self):
        """Formatting whitespace between and inside structural elements does not change the result."""
        compact = "".join(line.strip() for line in EXPORT_LIKE.splitlines()).encode("utf-8")
        spaced = EXPORT_LIKE.replace("/>", " >\n    </apps:property>", 1).encode("utf-8")
        expected = self.assert_parse_succeeds(EXPORT_LIKE.encode("utf-8"))
        self.assertEqual(self.assert_parse_succeeds(compact), expected)
        self.assertEqual(self.assert_parse_succeeds(spaced), expected)

    def test_utf8_byte_order_mark_is_accepted(self):
        """A UTF-8 byte order mark before the declaration is allowed."""
        self.assertEqual(len(self.assert_parse_succeeds(b"\xef\xbb\xbf" + EXPORT_LIKE.encode("utf-8"))), 1)

    def test_forbidden_constructs_are_refused(self):
        """DOCTYPE, entity declarations, external entities and processing instructions stop parsing."""
        cases = {
            "doctype": "<?xml version='1.0'?><!DOCTYPE feed><feed/>",
            "entity": "<?xml version='1.0'?><!DOCTYPE feed [<!ENTITY a 'b'>]><feed/>",
            "external": "<?xml version='1.0'?><!DOCTYPE feed SYSTEM 'file:///etc/passwd'><feed/>",
            "instruction": HEAD + "<?stylesheet x?></feed>",
            "comment": HEAD + "<!-- hidden --></feed>",
        }
        for name, text in cases.items():
            with self.subTest(case=name):
                self.assert_refused(text.encode("utf-8"), "XML_FORBIDDEN_CONSTRUCT")

    def test_non_utf8_encodings_are_refused(self):
        """Declared non-UTF-8 encodings and UTF-16/32 byte order marks are refused."""
        declared = EXPORT_LIKE.replace("encoding='UTF-8'", "encoding='Shift_JIS'").encode("utf-8")
        self.assert_refused(declared, "XML_UNSUPPORTED_ENCODING")
        undeclared_utf16 = EXPORT_LIKE.replace(" encoding='UTF-8'", "").encode("utf-16")
        self.assert_refused(undeclared_utf16, "XML_UNSUPPORTED_ENCODING")
        self.assert_refused(EXPORT_LIKE.encode("utf-16-be"), "XML_MALFORMED")
        self.assert_refused(b"\x00\x00\xfe\xff" + b"\x00" * 8, "XML_UNSUPPORTED_ENCODING")
        self.assert_refused(EXPORT_LIKE.encode("utf-8").replace(b"Mail Filters", b"Mail \xff"),
                            "XML_UNSUPPORTED_ENCODING")

    def test_out_of_grammar_structure_is_refused(self):
        """Unknown elements, attributes, namespaces and misplaced parts are never silently dropped."""
        cases = {
            "wrong root namespace": ("<feed xmlns='urn:other'/>", "XML_UNEXPECTED_ELEMENT"),
            "known child wrong namespace": (HEAD + "<title xmlns='urn:other'/></feed>",
                                             "XML_UNEXPECTED_ELEMENT"),
            "unknown feed child": (HEAD + "<generator/></feed>", "XML_UNEXPECTED_ELEMENT"),
            "nested entry": (HEAD + "<entry><category term='filter'/><entry/></entry></feed>",
                             "XML_UNEXPECTED_ELEMENT"),
            "property outside entry": (
                HEAD + "<apps:property name='to' value='a@example.com'/></feed>",
                "XML_UNEXPECTED_ELEMENT"),
            "extra property attribute": (
                HEAD + "<entry><category term='filter'/><apps:property name='to' value='a'"
                " extra='1'/></entry></feed>", "XML_INVALID_PROPERTY"),
            "entry attribute": (HEAD + "<entry x='1'><category term='filter'/></entry></feed>",
                                "XML_UNEXPECTED_ATTRIBUTE"),
            "missing category": (HEAD + "<entry><apps:property name='to' value='a'/></entry></feed>",
                                 "XML_INVALID_ENTRY"),
            "two categories": (HEAD + "<entry><category term='filter'/><category term='filter'/>"
                               "<apps:property name='to' value='a'/></entry></feed>",
                               "XML_UNEXPECTED_ELEMENT"),
            "other category term": (HEAD + "<entry><category term='label'/></entry></feed>",
                                    "XML_INVALID_CATEGORY"),
            "no properties": (HEAD + "<entry><category term='filter'/></entry></feed>",
                              "XML_INVALID_ENTRY"),
            "duplicate property": (document(entry(("to", "a@example.com"),
                                                  ("to", "b@example.com"))).decode(),
                                   "XML_DUPLICATE_PROPERTY"),
            "missing value": (HEAD + "<entry><category term='filter'/>"
                              "<apps:property name='to'/></entry></feed>", "XML_INVALID_PROPERTY"),
            "text in entry": (document(entry(("to", "a@example.com"), extra="hidden")).decode(),
                              "XML_UNEXPECTED_TEXT"),
            "text in property": (HEAD + "<entry><category term='filter'/><apps:property name='to'"
                                 " value='a'>x</apps:property></entry></feed>",
                                 "XML_UNEXPECTED_TEXT"),
            "text after root": (HEAD + "</feed>trailing", "XML_MALFORMED"),
            "two titles": (HEAD + "<title/><title/></feed>", "XML_UNEXPECTED_ELEMENT"),
            "element in title": (HEAD + "<title><b/></title></feed>", "XML_UNEXPECTED_ELEMENT"),
        }
        for name, (text, code) in cases.items():
            with self.subTest(case=name):
                self.assert_refused(text.encode("utf-8"), code)

    def test_limits_are_enforced(self):
        """Oversized input, too many filters and malformed or empty input are refused."""
        self.assert_refused(b" " * (XML_LIMIT + 1), "INPUT_TOO_LARGE")
        too_many = document(entry(("to", "a@example.com")) * (MAX_FILTERS + 1))
        self.assert_refused(too_many, "XML_TOO_MANY_FILTERS")
        self.assertEqual(len(parse_properties(document(entry(("to", "a@example.com"))
                                                           * MAX_FILTERS))), MAX_FILTERS)
        many_properties = "".join(f"<apps:property name='p{index}' value=''/>"
                                  for index in range(50_000))
        self.assert_refused(document(f"<entry><category term='filter'/>{many_properties}</entry>"),
                            "XML_TOO_LARGE")
        self.assert_refused(b"", "XML_MALFORMED")
        self.assert_refused(b"<feed", "XML_MALFORMED")

    def test_errors_never_carry_input_values(self):
        """Error messages are fixed codes without any part of the document."""
        with self.assertRaises(InputError) as raised:
            parse_properties(document(entry(("secret-sentinel", "x"), ("secret-sentinel", "y"))))
        self.assertNotIn("secret-sentinel", str(raised.exception))



def parse_properties(data):
    """Project properties for inherited strict-parser regression cases."""
    return [entry["properties"] for entry in parse_filter_export(data)]

class XmlTests(unittest.TestCase):
    """Check preservation, escaping and strict rejection."""

    def test_round_trip(self):
        """Preserve IDs, order, unknown properties and attribute whitespace."""
        entries = [{"id": "filter-1", "properties": {"label": '日本語\n\t\r"<&', "to":
                    "a@example.com", "unknown": "x"}},
                   {"id": None, "properties": {"label": "Other"}}]
        self.assertEqual(parse_filter_export(render_import(entries)), entries)
        self.assertEqual(parse_filter_export(render_import([])), [])

    def test_rejected_documents(self):
        """Check exact refusal codes for each minimal malformed document."""
        cases = [(b"", "XML_MALFORMED"), (b"<feed", "XML_MALFORMED"),
                 (b"\xff", "XML_UNSUPPORTED_ENCODING"),
                 (b"<!DOCTYPE feed><feed/>", "XML_FORBIDDEN_CONSTRUCT"),
                 (b"<feed/>", "XML_UNEXPECTED_ELEMENT")]
        for data, code in cases:
            with self.subTest(data=data), self.assertRaises(InputError) as raised:
                parse_filter_export(data)
            self.assertEqual(str(raised.exception), code)

    def test_limit(self):
        """Accept 1000 entries and reject 1001 entries."""
        entry = {"id": None, "properties": {"label": "Sample"}}
        self.assertEqual(len(parse_filter_export(render_import([entry] * 1000))), 1000)
        with self.assertRaises(InputError):
            parse_filter_export(render_import([entry] * 1001))

    def test_export_metadata_shape(self):
        """Keep the Gmail-verified feed and entry metadata order for entries with or without IDs."""
        entries = [{"id": identifier, "properties": {"label": "Sample"}}
                   for identifier in ("original", None)]
        xml = render_import(entries).decode()
        self.assertIn("<title>Mail Filters</title>", xml)
        self.assertEqual(xml.count("<title>Mail Filter</title>"), 2)
        self.assertEqual(xml.count("<content></content>"), 2)
        first = xml[xml.index("<entry>"):xml.index("</entry>")]
        self.assertLess(first.index("<category"), first.index("<title>"))
        self.assertLess(first.index("<title>"), first.index("<id>"))
        self.assertLess(first.index("<id>"), first.index("<content>"))
        self.assertLess(first.index("<content>"), first.index("<apps:property"))

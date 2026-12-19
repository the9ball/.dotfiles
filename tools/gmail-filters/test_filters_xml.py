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
    <apps:property name='to' value='alias@example.test'/>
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


class ParseFilterExport(unittest.TestCase):
    def assert_refused(self, data, code):
        """Assert that parsing the data fails with the given fixed code."""
        with self.assertRaises(InputError) as raised:
            parse_filter_export(data)
        self.assertEqual(str(raised.exception), code)

    def test_export_shaped_document_is_parsed(self):
        """An export with feed metadata, author and per-entry metadata yields its properties."""
        self.assertEqual(parse_filter_export(EXPORT_LIKE.encode("utf-8")), [{
            "to": "alias@example.test", "label": "Aliases",
            "sizeOperator": "s_sl", "sizeUnit": "s_smb"}])

    def test_indented_and_single_line_documents_are_equivalent(self):
        """Formatting whitespace between and inside structural elements does not change the result."""
        compact = "".join(line.strip() for line in EXPORT_LIKE.splitlines()).encode("utf-8")
        spaced = EXPORT_LIKE.replace("/>", " >\n    </apps:property>", 1).encode("utf-8")
        expected = parse_filter_export(EXPORT_LIKE.encode("utf-8"))
        self.assertEqual(parse_filter_export(compact), expected)
        self.assertEqual(parse_filter_export(spaced), expected)

    def test_utf8_byte_order_mark_is_accepted(self):
        """A UTF-8 byte order mark before the declaration is allowed."""
        self.assertEqual(len(parse_filter_export(b"\xef\xbb\xbf" + EXPORT_LIKE.encode("utf-8"))), 1)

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
            "unknown feed child": (HEAD + "<generator/></feed>", "XML_UNEXPECTED_ELEMENT"),
            "nested entry": (HEAD + "<entry><category term='filter'/><entry/></entry></feed>",
                             "XML_UNEXPECTED_ELEMENT"),
            "property outside entry": (
                HEAD + "<apps:property name='to' value='a@example.test'/></feed>",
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
            "duplicate property": (document(entry(("to", "a@example.test"),
                                                  ("to", "b@example.test"))).decode(),
                                   "XML_DUPLICATE_PROPERTY"),
            "missing value": (HEAD + "<entry><category term='filter'/>"
                              "<apps:property name='to'/></entry></feed>", "XML_INVALID_PROPERTY"),
            "text in entry": (document(entry(("to", "a@example.test"), extra="hidden")).decode(),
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
        too_many = document(entry(("to", "a@example.test")) * (MAX_FILTERS + 1))
        self.assert_refused(too_many, "XML_TOO_MANY_FILTERS")
        self.assertEqual(len(parse_filter_export(document(entry(("to", "a@example.test"))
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
            parse_filter_export(document(entry(("secret-sentinel", "x"), ("secret-sentinel", "y"))))
        self.assertNotIn("secret-sentinel", str(raised.exception))


class RenderImport(unittest.TestCase):
    def test_rendered_import_parses_back_exactly(self):
        """Generated XML is accepted by the strict parser and carries exactly `to` and `label`."""
        additions = [("a@example.test", 'Quote " & <Less> あ'), ("b@example.test", "B/Nested")]
        self.assertEqual(parse_filter_export(render_import(additions)), [
            {"to": "a@example.test", "label": 'Quote " & <Less> あ'},
            {"to": "b@example.test", "label": "B/Nested"}])

    def test_rendering_is_deterministic_and_empty_feed_is_valid(self):
        """The same additions give identical bytes, and no additions give an empty feed."""
        self.assertEqual(render_import([("a@example.test", "A")]),
                         render_import([("a@example.test", "A")]))
        self.assertEqual(parse_filter_export(render_import([])), [])


if __name__ == "__main__":
    unittest.main()

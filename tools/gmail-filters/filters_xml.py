"""Strict parsing of Gmail filter exports and generation of import XML (standard library only)."""

from xml.parsers import expat
from xml.sax.saxutils import escape

from safe_io import InputError

XML_LIMIT = 4 * 1024 * 1024
MAX_DEPTH = 4
MAX_ELEMENTS = 50_000
MAX_FILTERS = 1000
ATOM = "http://www.w3.org/2005/Atom"
APPS = "http://schemas.google.com/apps/2006"
WHITESPACE = frozenset(" \t\r\n")
FORBIDDEN_BYTE_ORDER_MARKS = (b"\x00\x00\xfe\xff", b"\xff\xfe\x00\x00", b"\xfe\xff", b"\xff\xfe")
# Elements whose text is metadata the tool reads and discards.
TEXT_ELEMENTS = frozenset({"title", "id", "updated", "content", "name", "email"})
# Allowed Atom children of each structural element, with the maximum count (None: unbounded).
FEED_CHILDREN = {"title": 1, "id": 1, "updated": 1, "author": 1, "entry": None}
AUTHOR_CHILDREN = {"name": 1, "email": 1}
ENTRY_CHILDREN = {"category": 1, "title": 1, "id": 1, "updated": 1, "content": 1}
CATEGORY_ATTRIBUTES = frozenset({"term", "scheme", "label"})


class _Element:
    """Parser bookkeeping for one open element: its kind, child counts and text."""

    def __init__(self, kind):
        """Start tracking an element of the given kind with no children or text yet."""
        self.kind = kind
        self.child_counts = {}
        self.text = []
        self.properties = {}
        self.identifier = None


class _FilterExportParser:
    """Validate a Gmail filter export against a closed grammar while expat parses it."""

    def __init__(self):
        """Create the expat parser with namespace processing and fail-closed handlers."""
        self.parser = expat.ParserCreate(encoding="UTF-8", namespace_separator=" ")
        self.parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        self.parser.XmlDeclHandler = self.on_declaration
        self.parser.StartDoctypeDeclHandler = self.refuse
        self.parser.EntityDeclHandler = self.refuse
        self.parser.UnparsedEntityDeclHandler = self.refuse
        self.parser.NotationDeclHandler = self.refuse
        self.parser.ExternalEntityRefHandler = self.refuse
        self.parser.ProcessingInstructionHandler = self.refuse
        self.parser.CommentHandler = self.refuse
        self.parser.StartElementHandler = self.on_start
        self.parser.EndElementHandler = self.on_end
        self.parser.CharacterDataHandler = self.on_text
        self.stack = []
        self.element_count = 0
        self.root_seen = False
        self.filters = []

    def refuse(self, *_):
        """Reject declarations, entities, processing instructions and comments as soon as they appear."""
        raise InputError("XML_FORBIDDEN_CONSTRUCT")

    def on_declaration(self, version, encoding, standalone):
        """Accept only an XML declaration that omits the encoding or names UTF-8."""
        if encoding is not None and encoding.lower() != "utf-8":
            raise InputError("XML_UNSUPPORTED_ENCODING")

    def _child_kind(self, name):
        """Return the grammar kind for a namespaced element name under the current parent."""
        namespace, _, local_name = name.rpartition(" ")
        if not self.stack:
            if self.root_seen or (namespace, local_name) != (ATOM, "feed"):
                raise InputError("XML_UNEXPECTED_ELEMENT")
            return "feed"
        parent = self.stack[-1]
        if parent.kind == "entry" and (namespace, local_name) == (APPS, "property"):
            return "property"
        allowed = {"feed": FEED_CHILDREN, "author": AUTHOR_CHILDREN,
                   "entry": ENTRY_CHILDREN}.get(parent.kind)
        if namespace != ATOM or allowed is None or local_name not in allowed:
            raise InputError("XML_UNEXPECTED_ELEMENT")
        count = parent.child_counts.get(local_name, 0) + 1
        if allowed[local_name] is not None and count > allowed[local_name]:
            raise InputError("XML_UNEXPECTED_ELEMENT")
        parent.child_counts[local_name] = count
        return local_name

    def on_start(self, name, attributes):
        """Open an element after checking its place in the grammar, its attributes and the limits."""
        self.element_count += 1
        # The closed grammar already stops nesting at depth 3; the depth limit is a backstop.
        if self.element_count > MAX_ELEMENTS or len(self.stack) >= MAX_DEPTH:
            raise InputError("XML_TOO_LARGE")
        kind = self._child_kind(name)
        if kind == "feed":
            self.root_seen = True
        if kind == "category":
            if set(attributes) - CATEGORY_ATTRIBUTES or attributes.get("term") != "filter":
                raise InputError("XML_INVALID_CATEGORY")
        elif kind == "property":
            if set(attributes) != {"name", "value"}:
                raise InputError("XML_INVALID_PROPERTY")
            entry = self.stack[-1]
            if attributes["name"] in entry.properties:
                raise InputError("XML_DUPLICATE_PROPERTY")
            entry.properties[attributes["name"]] = attributes["value"]
        elif attributes:
            raise InputError("XML_UNEXPECTED_ATTRIBUTE")
        if kind == "entry" and len(self.filters) >= MAX_FILTERS:
            raise InputError("XML_TOO_MANY_FILTERS")
        self.stack.append(_Element(kind))

    def on_text(self, data):
        """Collect character data for the innermost open element."""
        if not self.stack:
            if not set(data) <= WHITESPACE:
                raise InputError("XML_UNEXPECTED_TEXT")
            return
        self.stack[-1].text.append(data)

    def on_end(self, name):
        """Close an element, enforcing text rules and the per-entry requirements."""
        element = self.stack.pop()
        text = "".join(element.text)
        if element.kind not in TEXT_ELEMENTS and not set(text) <= WHITESPACE:
            raise InputError("XML_UNEXPECTED_TEXT")
        if element.kind == "id" and self.stack and self.stack[-1].kind == "entry":
            self.stack[-1].identifier = text
        if element.kind == "entry":
            if element.child_counts.get("category") != 1 or not element.properties:
                raise InputError("XML_INVALID_ENTRY")
            self.filters.append({"id": element.identifier, "properties": element.properties})

    def parse(self, data):
        """Parse the whole document and return the property dictionary of every filter."""
        try:
            self.parser.Parse(data, True)
        except expat.ExpatError:
            raise InputError("XML_MALFORMED") from None
        if not self.root_seen:
            raise InputError("XML_MALFORMED")
        return self.filters


def parse_filter_export(data):
    """Parse a Gmail filter export and return one {property name: value} dictionary per filter.

    Raises:
        InputError: With a fixed code for oversized, non-UTF-8, malformed or
            out-of-grammar input, including any DOCTYPE, entity declaration or
            processing instruction.
    """
    if not isinstance(data, bytes):
        raise InputError("XML_MALFORMED")
    if len(data) > XML_LIMIT:
        raise InputError("INPUT_TOO_LARGE")
    if data.startswith(FORBIDDEN_BYTE_ORDER_MARKS):
        raise InputError("XML_UNSUPPORTED_ENCODING")
    # Expat still auto-detects BOM-less UTF-16 despite the forced encoding, and
    # such input is NUL-laden but otherwise valid UTF-8, so check both here.
    if b"\x00" in data:
        raise InputError("XML_MALFORMED")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError("XML_UNSUPPORTED_ENCODING") from None
    return _FilterExportParser().parse(data)


def _attribute(value):
    """Return a double-quoted XML attribute value with markup and quotes escaped."""
    return '"' + escape(value, {'"': "&quot;", '\n': '&#10;', '\r': '&#13;', '\t': '&#9;'}) + '"'


def render_import(filters):
    """Render every filter in order, retaining IDs and property order."""
    lines = ["<?xml version='1.0' encoding='UTF-8'?>",
             f"<feed xmlns={_attribute(ATOM)} xmlns:apps={_attribute(APPS)}>",
             "  <title>Mail Filters</title>"]
    for entry in filters:
        lines += ['  <entry>', '    <category term="filter"/>', '    <title>Mail Filter</title>']
        if entry["id"] is not None:
            lines.append("    <id>" + escape(entry["id"]) + "</id>")
        lines.append("    <content></content>")
        for name, value in entry["properties"].items():
            lines.append(f"    <apps:property name={_attribute(name)} value={_attribute(value)}/>")
        lines.append("  </entry>")
    lines.append("</feed>")
    return ("\n".join(lines) + "\n").encode("utf-8")

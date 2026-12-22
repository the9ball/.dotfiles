"""Shared parser and bounded XML-loader tests."""

import unittest
from unittest.mock import patch

import gmail_filters
from filters_xml import XML_LIMIT


class CommandTests(unittest.TestCase):
    """Check retained command helpers without private filesystem operations."""


    def test_parser_redacts_arguments(self):
        """Reject arguments without echoing their private values."""
        parser = gmail_filters.Parser()
        with self.assertRaisesRegex(gmail_filters.InputError, "INVALID_ARGUMENTS"):
            parser.parse_args(["synthetic-private-value"])

    def test_load_filters_uses_bounded_input(self):
        """Read the XML limit and return validated entries through the shared loader."""
        xml = b'<feed xmlns="http://www.w3.org/2005/Atom"/>'
        with patch.object(gmail_filters, 'read_bounded', return_value=xml) as read:
            self.assertEqual(gmail_filters.load_filters('synthetic.xml'), [])
        read.assert_called_once_with('synthetic.xml', XML_LIMIT)

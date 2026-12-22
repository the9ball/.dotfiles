"""Synthetic conversion and write-back checks with no Google dependencies."""

import unittest
from api_model import equivalent, to_internal, write_back
from safe_io import InputError

LABELS = [{'id': 'Label_1', 'name': 'Invented'}]


class ConversionTests(unittest.TestCase):
    """Check preservation and refusal across the API mapping table."""

    def test_array_order_and_unknown_action(self):
        """Ignore action array order and reject unrecognized action keys."""
        self.assertTrue(equivalent({'action': {'addLabelIds': ['B', 'A']}},
                                   {'action': {'addLabelIds': ['A', 'B']}}))
        with self.assertRaisesRegex(InputError, '^UNSUPPORTED_FILTER$'):
            to_internal({'action': {'unknown': True}}, LABELS)

    def test_forwarding_value_and_write_back_validation(self):
        """Preserve forwarding values and reject unsupported planned action changes."""
        original = {'criteria': {}, 'action': {'forward': 'target@example.com'}}
        self.assertEqual(to_internal(original, LABELS)['properties'],
                         {'forwardTo': 'target@example.com'})
        with self.assertRaisesRegex(InputError, '^SELF_CHECK_FAILED$'):
            write_back(original, {'properties': {'forwardTo': 'different@example.com'}}, LABELS)

    def test_round_trip(self):
        """Round-trip every supported criterion and action without semantic changes."""
        criteria = {'from': 'a@example.com', 'to': 'b@example.com', 'subject': 'Synthetic',
                    'query': 'has:attachment', 'negatedQuery': 'draft', 'hasAttachment': True,
                    'excludeChats': True, 'size': 100, 'sizeComparison': 'larger'}
        action = {'addLabelIds': ['Label_1', 'STARRED', 'TRASH', 'IMPORTANT', 'CATEGORY_PERSONAL'],
                  'removeLabelIds': ['INBOX', 'UNREAD', 'SPAM', 'IMPORTANT'], 'forward': 'c@example.com'}
        original = {'id': 'old', 'criteria': criteria, 'action': action}
        internal = to_internal(original, LABELS)
        self.assertEqual(write_back(original, internal, LABELS), {'criteria': criteria, 'action': action})

    def test_normalization(self):
        """Ignore omitted empty fields and array order but retain internal whitespace."""
        self.assertTrue(equivalent({'criteria': {'query': ' x ', 'subject': ''}}, {'criteria': {'query': 'x'}}))
        self.assertFalse(equivalent({'criteria': {'query': 'x  y'}}, {'criteria': {'query': 'x y'}}))

    def test_unknown_shapes(self):
        """Reject unknown criteria, unknown labels, and multiple user labels."""
        for body in ({'criteria': {'unknown': True}}, {'action': {'addLabelIds': ['unknown']}},
                     {'action': {'addLabelIds': ['Label_1', 'Label_2']}}):
            with self.subTest(body=body), self.assertRaises(InputError):
                to_internal(body, LABELS + [{'id': 'Label_2', 'name': 'Other'}])

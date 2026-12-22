"""Lossless Gmail filter conversion and conservative equality checks."""

from copy import deepcopy

from planner import DEFAULTS
from safe_io import InputError

CONDITIONS = {'from': 'from', 'to': 'to', 'subject': 'subject',
              'query': 'hasTheWord', 'negatedQuery': 'doesNotHaveTheWord',
              'hasAttachment': 'hasAttachment', 'excludeChats': 'excludeChats',
              'size': 'size', 'sizeComparison': 'sizeComparison'}
REMOVED = {'INBOX': 'shouldArchive', 'UNREAD': 'shouldMarkAsRead',
           'SPAM': 'shouldNeverSpam', 'IMPORTANT': 'shouldNeverMarkAsImportant'}
ADDED = {'STARRED': 'shouldStar', 'TRASH': 'shouldTrash',
         'IMPORTANT': 'shouldAlwaysMarkAsImportant'}


def normalize(value):
    """Normalize API bodies without changing internal query whitespace."""
    result = {}
    for section in ('criteria', 'action'):
        properties = {}
        for name, item in value.get(section, {}).items():
            if item in ('', None, False, [], {}):
                continue
            if isinstance(item, str) and section == 'criteria':
                item = item.strip()
            if isinstance(item, list):
                item = sorted(item)
            if item != '':
                properties[name] = item
        result[section] = properties
    return result


def equivalent(first, second):
    """Compare canonical filter contents independently of their IDs."""
    return normalize(first) == normalize(second)


def label_names(value, labels):
    """Return all known user labels touched by a filter, including unsupported ones."""
    identifiers = value.get('action', {}).get('addLabelIds', [])
    return {label['name'] for label in labels
            if label['id'] in identifiers and label.get('type', 'user') == 'user'}


def to_internal(value, labels):
    """Convert representable API fields; reject any unknown key or label action."""
    criteria, action = value.get('criteria', {}), value.get('action', {})
    if set(value) - {'id', 'criteria', 'action'} or set(criteria) - CONDITIONS.keys():
        raise InputError('UNSUPPORTED_FILTER')
    if set(action) - {'addLabelIds', 'removeLabelIds', 'forward'}:
        raise InputError('UNSUPPORTED_FILTER')
    properties = {CONDITIONS[name]: str(item).lower() if isinstance(item, bool)
                  else str(item) for name, item in criteria.items() if item not in ('', None, False)}
    names = {label['id']: label for label in labels}
    user_labels = []
    for identifier in action.get('addLabelIds', []):
        if identifier in ADDED:
            properties[ADDED[identifier]] = 'true'
        elif identifier.startswith('CATEGORY_'):
            if 'smartLabelToApply' in properties:
                raise InputError('UNSUPPORTED_FILTER')
            properties['smartLabelToApply'] = identifier
        elif identifier in names and names[identifier].get('type', 'user') == 'user':
            user_labels.append(names[identifier]['name'])
        else:
            raise InputError('UNSUPPORTED_FILTER')
    if len(user_labels) > 1:
        raise InputError('UNSUPPORTED_FILTER')
    if user_labels:
        properties['label'] = user_labels[0]
    for identifier in action.get('removeLabelIds', []):
        if identifier not in REMOVED:
            raise InputError('UNSUPPORTED_FILTER')
        properties[REMOVED[identifier]] = 'true'
    if action.get('forward'):
        properties['forwardTo'] = action['forward']
    return {'id': value.get('id'), 'properties': properties}


def write_back(original, planned, labels):
    """Preserve the original action and nonrewritten criteria, then self-check."""
    properties = planned['properties']
    if original is None:
        matches = [label['id'] for label in labels
                   if label['name'].casefold() == properties['label'].casefold()]
        if len(matches) != 1:
            raise InputError('SELF_CHECK_FAILED')
        result = {'criteria': {}, 'action': {'addLabelIds': matches}}
    else:
        result = deepcopy(original)
        result.pop('id', None)
    criteria = result.setdefault('criteria', {})
    for name in ('from', 'to', 'subject', 'query'):
        criteria.pop(name, None)
        internal = CONDITIONS[name]
        if internal in properties:
            criteria[name] = properties[internal]
    expected = {name: item for name, item in properties.items() if DEFAULTS.get(name) != item}
    if 'label' in expected:
        matching_names = [label['name'] for label in labels
                          if label['name'].casefold() == expected['label'].casefold()]
        if len(matching_names) == 1:
            expected['label'] = matching_names[0]
    if to_internal(result, labels)['properties'] != expected:
        raise InputError('SELF_CHECK_FAILED')
    return result

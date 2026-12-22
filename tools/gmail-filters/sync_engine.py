"""Confirmed, additive filter operations with one durable pending creation."""

from collections import Counter
from copy import deepcopy
import hashlib
import json
import time

from api_model import equivalent, label_names, normalize, to_internal, write_back
from planner import canonical_clause, group_end, plan, rewrite, specification
from safe_io import InputError
from selfcheck import check_plan

RETRY_SECONDS = 600


def canonical(value):
    """Serialize deterministic JSON for hashing and private persistence."""
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def contains(first, second):
    """Recognize exact contents or the planner's additive OR expansion conservatively."""
    if equivalent(first, second):
        return True
    if normalize(first)['action'] != normalize(second)['action']:
        return False
    try:
        condition_only = {'criteria': second.get('criteria', {}), 'action': {}}
        old = to_internal(condition_only, [])['properties']
        expected = rewrite(old, ['to:(sentinel@example.com)'])['hasTheWord']
    except InputError:
        old = second.get('criteria', {})
        if set(old) != {'query'}:
            return False
        expected = old['query'].strip() + ' OR to:(sentinel@example.com)'
    prefix = expected.removesuffix('to:(sentinel@example.com)')
    criteria = normalize(first)['criteria']
    if set(criteria) != {'query'} or not criteria['query'].startswith(prefix):
        return False
    suffix = criteria['query'][len(prefix):]
    while suffix:
        end = group_end(suffix, 3 if suffix.startswith('to:(') else 0)
        if end is None or not canonical_clause(suffix[:end]):
            return False
        suffix = suffix[end:]
        if suffix and not suffix.startswith(' OR '):
            return False
        suffix = suffix[4:] if suffix else ''
    return True


def recovery(filters, journal, now):
    """Return only recovery operations according to the pending-creation table."""
    expected = journal['expected']
    by_identifier = {item['id']: item for item in filters}
    new_identifier = journal.get('new_id')
    if new_identifier in by_identifier and not equivalent(by_identifier[new_identifier], expected):
        identifiers = [new_identifier]
        if journal.get('old'):
            identifiers.append(journal['old']['id'])
        return [], 'NORMALIZED_BY_GMAIL', identifiers
    matches = [item for item in filters if equivalent(item, expected)]
    if len(matches) > 1:
        return [], 'DUPLICATE', [item['id'] for item in matches]
    old = journal.get('old')
    current = by_identifier.get(old['id']) if old else None
    unchanged = old is None or current is not None and equivalent(current, old)
    if matches:
        if old and current and not unchanged:
            return [], 'EXTERNAL_CHANGE', [old['id'], matches[0]['id']]
        operation = {'kind': 'delete_old', 'old': old, 'new': matches[0]} if current else {'kind': 'clear'}
        return [operation], 'RECOVERY', []
    unexpected = [item['id'] for item in filters if item['id'] not in journal['before_ids']]
    if unexpected:
        return [], 'UNKNOWN_CREATION', unexpected
    nearby = [item['id'] for item in filters if old and item['id'] != old['id'] and contains(item, old)]
    if nearby:
        return [], 'EXTERNAL_CHANGE', nearby
    if unchanged:
        if new_identifier or now - journal['requested_at'] >= RETRY_SECONDS:
            return [{'kind': 'clear'}], 'RECOVERY', []
        return [], 'WAIT_RETRY', []
    return [{'kind': 'discard', 'original': old}], 'EXTERNAL_CHANGE', []


def build_plan(account, domain, filters, labels, collected, journal=None, now=None):
    """Build immutable operations and bind confirmation to the complete snapshot."""
    operations, decisions, identifiers = [], [], []
    if journal:
        if journal['account'] != account:
            raise InputError('ACCOUNT_CHANGED')
        operations, status, identifiers = recovery(filters, journal, time.time() if now is None else now)
    else:
        internal, blocked = [], set()
        unattributed = []
        for item in filters:
            try:
                converted = to_internal(item, labels)
                if converted['properties'].get('forwardTo'):
                    blocked.update(label_names(item, labels))
                internal.append(converted)
            except InputError:
                touched = label_names(item, labels)
                blocked.update(touched)
                if not touched:
                    unattributed.append(item['id'])
                    continue
                try:
                    evidence = to_internal({'id': item['id'], 'criteria': item.get('criteria', {}), 'action': {}}, labels)
                    evidence['properties']['label'] = next(iter(sorted(label_names(item, labels))), '')
                    evidence['properties']['unsupported'] = 'true'
                    internal.append(evidence)
                except InputError:
                    pass
        unsupported_folded = {name.casefold() for name in blocked}
        duplicate_labels = set()
        duplicates = []
        for index, first in enumerate(filters):
            for second in filters[index + 1:]:
                if contains(first, second) or contains(second, first):
                    duplicates.append([first['id'], second['id']])
                    duplicate_labels.update(label_names(first, labels))
                    duplicate_labels.update(label_names(second, labels))
                    blocked.update(duplicate_labels)
        canonical_collected, ambiguous = {}, set()
        unmatched_names = {}
        for address, records in collected.items():
            canonical_records = []
            for record in records:
                try:
                    label, condition = specification(record[1])
                except InputError:
                    canonical_records.append(record)
                    continue
                matches = [item['name'] for item in labels
                           if item.get('type', 'user') == 'user'
                           and item['name'].casefold() == label.casefold()]
                if label not in ('', '-') and len(matches) == 1:
                    value = matches[0] + (' | ' + condition if condition is not None else '')
                    record = (record[0], value, *record[2:])
                elif label not in ('', '-') and len(matches) > 1:
                    ambiguous.add(label.casefold())
                if label not in ('', '-') and not matches:
                    unmatched_names.setdefault(label.casefold(), set()).add(label)
                canonical_records.append(record)
            canonical_collected[address] = canonical_records
        ambiguous.update(folded for folded, names in unmatched_names.items() if len(names) > 1)
        # Aggregate the complete input before overlaying label-level safety decisions.
        output, decisions = plan(internal, canonical_collected, domain)
        check_plan(internal, output, decisions, canonical_collected, domain)
        blocked_folded = {name.casefold() for name in blocked} | ambiguous
        decisions = [(address, label,
                      'AMBIGUOUS_LABEL' if label.casefold() in ambiguous else
                      'UNSUPPORTED_FILTER' if label.casefold() in unsupported_folded else 'DUPLICATE', detail)
                     if label.casefold() in blocked_folded else (address, label, code, detail)
                     for address, label, code, detail in decisions]
        original = {item['id']: item for item in filters}
        for entry in output:
            if entry['properties'].get('label', '').casefold() in blocked_folded:
                continue
            previous = original.get(entry['id'])
            if previous and to_internal(previous, labels) == entry:
                continue
            label_name = entry['properties']['label']
            matches = [label for label in labels if label['name'].casefold() == label_name.casefold()]
            if len(matches) > 1:
                raise InputError('AMBIGUOUS_LABEL')
            if not matches and not any(operation.get('name', '').casefold() == label_name.casefold() for operation in operations):
                operations.append({'kind': 'label', 'name': label_name})
            provisional = labels + ([] if matches else [{'id': 'PENDING:' + label_name, 'name': label_name}])
            operations.append({'kind': 'replace' if previous else 'create', 'old': previous,
                               'body': write_back(previous, entry, provisional), 'label': label_name})
        order = {'label': 0, 'replace': 1, 'create': 2}
        operations.sort(key=lambda operation: order[operation['kind']])
        new_count = sum(operation['kind'] == 'create' for operation in operations)
        temporary = any(operation['kind'] == 'replace' for operation in operations)
        status = 'DUPLICATE' if duplicates else 'PLANNED'
        identifiers = unattributed + [identifier for pair in duplicates for identifier in pair]
        if len(filters) + new_count + temporary > 1000:
            operations, status = [], 'LIMIT_EXCEEDED'
    snapshot = {'account': account, 'domain': domain,
                'filters': sorted([{'id': item['id'], **normalize(item)} for item in filters], key=canonical),
                'labels': sorted([{'id': item['id'], 'name': item['name']} for item in labels], key=canonical),
                'journal': journal, 'operations': operations}
    confirmation = hashlib.sha256(canonical(snapshot).encode()).hexdigest()
    return {'confirmation': confirmation, 'operations': operations, 'status': status,
            'original_filters': filters, 'original_labels': labels,
            'ids': identifiers, 'decisions': decisions, 'snapshot': snapshot}


def require_filter(connection, expected):
    """Re-read a filter by ID and stop before deletion if contents changed."""
    actual = connection.get_filter(expected['id'])
    if actual is None or not equivalent(actual, expected):
        raise InputError('MISMATCH')
    return actual


def delete_old(connection, old, new):
    """Confirm both sides, delete once, and verify disappearance."""
    require_filter(connection, old)
    require_filter(connection, new)
    connection.delete_filter(old['id'])
    if connection.get_filter(old['id']) is not None:
        raise InputError('MISMATCH')


def same_filters(expected, actual):
    """Compare complete filter contents as multisets, ignoring server-assigned IDs."""
    return (Counter(canonical(normalize(item)) for item in expected)
            == Counter(canonical(normalize(item)) for item in actual))


def recover(connection, operation, snapshot, store):
    """Run one recovery operation and clear the journal only after verifying every filter.

    Clearing or discarding expects the planned filters unchanged; deleting the old filter
    expects exactly that filter to be gone. On any other state the journal is kept.
    """
    expected = snapshot['filters']
    if operation['kind'] == 'delete_old':
        delete_old(connection, operation['old'], operation['new'])
        expected = [item for item in expected if item['id'] != operation['old']['id']]
    actual = connection.list_filters()
    new_identifier = snapshot['journal'].get('new_id')
    if new_identifier and not any(item['id'] == new_identifier for item in actual):
        # Planning also accepts a created filter that is readable by ID but not yet listed.
        saved = connection.get_filter(new_identifier)
        if saved is not None:
            actual.append(saved)
    if not same_filters(expected, actual):
        return 'MISMATCH'
    store.clear()
    return 'RECOVERED'


def apply_plan(connection, candidate, confirmation, store, progress):
    """Apply a confirmed snapshot without retrying any uncertain mutation."""
    if confirmation != candidate['confirmation']:
        return 'PLAN_CHANGED'
    operations = candidate['operations']
    if not operations:
        return candidate['status']
    snapshot = candidate['snapshot']
    store.backup({'filters': candidate['original_filters'], 'labels': candidate['original_labels']})
    if snapshot['journal']:
        # recovery() plans at most one operation.
        operation, = operations
        result = recover(connection, operation, snapshot, store)
        if result == 'RECOVERED':
            progress(1, 1)
        return result
    expected = deepcopy(snapshot['filters'])
    labels = connection.list_labels()
    for index, operation in enumerate(operations):
        kind = operation['kind']
        if kind == 'label':
            connection.create_label(operation['name'])
            labels = connection.list_labels()
            if sum(label['name'].casefold() == operation['name'].casefold() for label in labels) != 1:
                raise InputError('MISMATCH')
        else:
            old = operation['old']
            if old:
                require_filter(connection, old)
            body = deepcopy(operation['body'])
            body['action']['addLabelIds'] = [
                next(label['id'] for label in labels if label['name'].casefold() == operation['label'].casefold())
                if identifier.startswith('PENDING:') else identifier
                for identifier in body['action'].get('addLabelIds', [])]
            journal = {'account': snapshot['account'], 'before_ids': [item['id'] for item in connection.list_filters()],
                       'kind': kind, 'old': old, 'expected': body, 'requested_at': time.time(),
                       'confirmation': confirmation}
            store.write(journal)
            created = connection.create_filter(body)
            if not isinstance(created.get('id'), str) or not created['id']:
                raise InputError('UNKNOWN_CREATION')
            journal['new_id'] = created['id']
            store.write(journal)
            saved = connection.get_filter(created['id'])
            if not equivalent(created, body) or saved is None or not equivalent(saved, body):
                error = InputError('NORMALIZED_BY_GMAIL')
                error.filter_ids = [created['id']] + ([old['id']] if old else [])
                raise error
            journal['expected'] = {key: value for key, value in saved.items() if key != 'id'}
            store.write(journal)
            if old:
                delete_old(connection, old, saved)
                expected = [item for item in expected if item['id'] != old['id']]
            expected.append(saved)
            store.clear()
        progress(index + 1, len(operations))
    return 'APPLIED' if same_filters(expected, connection.list_filters()) else 'MISMATCH'

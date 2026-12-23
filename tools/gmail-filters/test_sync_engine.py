"""Synthetic recovery decisions and full-snapshot confirmation coverage."""

from copy import deepcopy
import unittest
from unittest.mock import patch
import sync_engine
from sync_engine import apply_plan, build_plan, recovery
from api_model import equivalent
from planner import rewrite
from safe_io import InputError

OLD = {'id': 'old', 'criteria': {'query': 'to:(a@example.com)'}, 'action': {'addLabelIds': ['Label_1']}}
NEW = {'id': 'new', 'criteria': {'query': 'to:(a@example.com) OR to:(b@example.com)'}, 'action': OLD['action']}
LABELS = [{'id': 'Label_1', 'name': 'Invented'}]


class FakeConnection:
    """Model durable Gmail mutations and configurable interrupted responses."""

    def __init__(self, filters=None, labels=None, failure=None):
        """Copy synthetic initial state and select one failure injection point."""
        self.filters = deepcopy([OLD] if filters is None else filters)
        self.labels = deepcopy(LABELS if labels is None else labels)
        self.failure = failure
        self.writes = []

    def list_filters(self):
        """Return a detached snapshot of server-side filters."""
        return deepcopy(self.filters)

    def list_labels(self):
        """Return detached labels including newly created labels."""
        return deepcopy(self.labels)

    def get_filter(self, identifier):
        """Read a filter by its stable synthetic ID."""
        if self.failure == 'get_after_create' and identifier == 'created':
            raise InputError('API_ERROR')
        return next((deepcopy(item) for item in self.filters if item['id'] == identifier), None)

    def create_filter(self, body):
        """Create once, optionally losing the response or normalizing criteria."""
        self.writes.append('create')
        if self.failure == 'before_create':
            raise InputError('API_ERROR')
        created = deepcopy(body) | {'id': 'created'}
        if self.failure == 'normalize':
            created['criteria'] = {'query': 'rewritten'}
        self.filters.append(created)
        if self.failure == 'after_create':
            raise InputError('API_ERROR')
        return deepcopy(created)

    def delete_filter(self, identifier):
        """Delete once, optionally interrupting before or after the mutation."""
        self.writes.append('delete')
        if self.failure == 'before_delete':
            raise InputError('API_ERROR')
        self.filters = [item for item in self.filters if item['id'] != identifier]
        if self.failure == 'after_delete':
            raise InputError('API_ERROR')

    def create_label(self, name):
        """Create a label once and optionally lose the response."""
        self.writes.append('label')
        self.labels.append({'id': 'created_label', 'name': name})
        if self.failure == 'label_response':
            raise InputError('API_ERROR')


class MemoryStore:
    """Record journal durability boundaries without filesystem dependencies."""

    def __init__(self):
        """Start without a pending operation or backup."""
        self.journal = None
        self.backups = []

    def write(self, journal):
        """Capture a detached durable journal revision."""
        self.journal = deepcopy(journal)

    def clear(self):
        """Mark the pending operation as confirmed."""
        self.journal = None

    def backup(self, snapshot):
        """Retain the exact pre-mutation API contents."""
        self.backups.append(deepcopy(snapshot))


def ignore_progress(completed, total):
    """Accept synthetic progress without emitting private test output."""


def candidate(connection, collected=None, journal=None):
    """Build a plan from one fake account's current durable state."""
    return build_plan('owner@example.com', 'example.com', connection.list_filters(), connection.list_labels(),
                      {'b@example.com': [('Synthetic item', 'Invented')]} if collected is None else collected, journal)


class ApplyTests(unittest.TestCase):
    """Check apply ordering, uncertain responses, and capacity boundaries."""

    def test_case_only_existing_recipient_is_done(self):
        """Resolve label case before selecting an already registered recipient."""
        planned = candidate(FakeConnection(), {'a@example.com': [('Synthetic', 'invented')]})
        self.assertEqual(planned['operations'], [])
        self.assertEqual(planned['decisions'][0][2], 'DONE')

    def test_case_only_addition_replaces_and_is_idempotent(self):
        """Replace the canonical label's filter once and propose no repeated creation."""
        connection = FakeConnection()
        collected = {'b@example.com': [('Synthetic', 'invented')]}
        planned = candidate(connection, collected)
        self.assertEqual([row['kind'] for row in planned['operations']], ['replace'])
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'],
                                    MemoryStore(), ignore_progress), 'APPLIED')
        self.assertEqual(candidate(connection, collected)['operations'], [])

    def test_ambiguous_case_labels_preserve_unrelated_addition(self):
        """Block both case-ambiguous label filters while planning an unrelated replacement."""
        labels = LABELS + [{'id': 'Label_upper', 'name': 'Foo', 'type': 'user'},
                           {'id': 'Label_lower', 'name': 'foo', 'type': 'user'}]
        upper = {'id': 'upper', 'criteria': {'to': 'upper@example.com'},
                 'action': {'addLabelIds': ['Label_upper']}}
        lower = {'id': 'lower', 'criteria': {'subject': 'Synthetic'},
                 'action': {'addLabelIds': ['Label_lower']}}
        connection = FakeConnection([OLD, upper, lower], labels)
        collected = {'ambiguous@example.com': [('Ambiguous item', 'foo')],
                     'b@example.com': [('Unrelated item', 'Invented')]}
        planned = candidate(connection, collected)
        self.assertEqual([row[2] for row in planned['decisions']
                          if row[0] == 'ambiguous@example.com'], ['AMBIGUOUS_LABEL'])
        self.assertEqual([operation['kind'] for operation in planned['operations']], ['replace'])
        self.assertEqual(planned['operations'][0]['old']['id'], OLD['id'])
        self.assertEqual(planned['operations'][0]['label'], 'Invented')
        self.assertEqual(connection.list_filters(), [OLD, upper, lower])
        self.assertEqual(connection.writes, [])

    def test_blocking_preserves_full_address_conflict(self):
        """Keep a blocked label's specifications in aggregation and preserve unrelated control work."""
        labels = [{'id': 'Label_1', 'name': 'A'}, {'id': 'Label_2', 'name': 'B'}]
        forwarding = deepcopy(OLD)
        forwarding['action']['forward'] = 'sink@example.invalid'
        connection = FakeConnection([forwarding], labels)
        collected = {'b@example.com': [('Synthetic', 'A'), ('Synthetic', 'A | subject:x'),
                                       ('Synthetic', 'B')]}
        planned = candidate(connection, collected)
        self.assertEqual(planned['operations'], [])
        self.assertIn('CONFLICT', [row[2] for row in planned['decisions']])
        collected['b@example.com'].pop(1)
        control = candidate(connection, collected)
        self.assertEqual([row['label'] for row in control['operations']], ['B'])
        self.assertIn('UNSUPPORTED_FILTER', [row[2] for row in control['decisions']])

    def test_unattributed_unsupported_filter_does_not_stop_other_labels(self):
        """Report unsupported unlabelled filter IDs while allowing unrelated additions."""
        for action in ({'removeLabelIds': ['CATEGORY_UPDATES']}, {'addLabelIds': ['unknown']}):
            with self.subTest(action=action):
                unsupported = {'id': 'unattributed', 'criteria': {'subject': 'Other'}, 'action': action}
                connection = FakeConnection([OLD, unsupported])
                planned = candidate(connection)
                self.assertEqual([row['kind'] for row in planned['operations']], ['replace'])
                self.assertIn('unattributed', planned['ids'])

    def test_deletion_rechecks_both_filters(self):
        """Stop deletion when either original or replacement changed after planning."""
        for expected in (OLD, NEW):
            connection = FakeConnection([OLD, NEW])
            connection.filters = [item | {'criteria': {'query': 'changed'}}
                                  if item['id'] == expected['id'] else item
                                  for item in connection.filters]
            with self.subTest(identifier=expected['id']), self.assertRaisesRegex(InputError, '^MISMATCH$'):
                sync_engine.delete_old(connection, OLD, NEW)
            self.assertEqual(connection.writes, [])

    def test_backup_and_created_identifier_are_durable(self):
        """Retain the backup and new ID when the first post-create read fails."""
        connection, store = FakeConnection(failure='get_after_create'), MemoryStore()
        planned = candidate(connection)
        with self.assertRaises(InputError):
            apply_plan(connection, planned, planned['confirmation'], store, ignore_progress)
        self.assertEqual(len(store.backups), 1)
        self.assertEqual(store.journal.get('new_id'), 'created')

    def test_labels_precede_filter_creation(self):
        """Plan all required labels before any filter creation."""
        planned = candidate(FakeConnection([], []))
        self.assertEqual([operation['kind'] for operation in planned['operations']], ['label', 'create'])

    def test_operation_body_changes_confirmation(self):
        """Bind confirmation to a changed generated operation on an identical snapshot."""
        connection = FakeConnection()
        first = candidate(connection)
        with patch.object(sync_engine, 'write_back', return_value={'criteria': {'query': 'changed'}, 'action': {}}):
            second = candidate(connection)
        self.assertNotEqual(first['confirmation'], second['confirmation'])

    def test_apply_cycle(self):
        """Apply additions before deleting old routing and then plan zero operations."""
        connection, store = FakeConnection(), MemoryStore()
        planned = candidate(connection)
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], store, ignore_progress), 'APPLIED')
        self.assertEqual(connection.writes, ['create', 'delete'])
        self.assertIsNone(store.journal)
        self.assertEqual(candidate(connection)['operations'], [])
        self.assertEqual(store.backups[0]['filters'], [OLD])

    def test_interruptions_preserve_routing(self):
        """At each failed mutation boundary retain old routing or its confirmed superset."""
        for failure in ('before_create', 'after_create', 'get_after_create', 'normalize', 'before_delete', 'after_delete'):
            with self.subTest(failure=failure):
                connection, store = FakeConnection(failure=failure), MemoryStore()
                planned = candidate(connection)
                with self.assertRaises(InputError):
                    apply_plan(connection, planned, planned['confirmation'], store, ignore_progress)
                self.assertIsNotNone(store.journal)
                self.assertTrue(any(item['id'] == 'old' for item in connection.filters) or
                                any(equivalent(item, planned['operations'][0]['body']) for item in connection.filters))
                self.assertLessEqual(connection.writes.count('create'), 1)
                self.assertLessEqual(connection.writes.count('delete'), 1)

    def test_no_change_and_wrong_confirmation(self):
        """Avoid every mutation and backup when no change or no valid confirmation exists."""
        connection, store = FakeConnection(), MemoryStore()
        planned = candidate(connection, {})
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], store, ignore_progress), 'PLANNED')
        planned = candidate(connection)
        self.assertEqual(apply_plan(connection, planned, 'wrong', store, ignore_progress), 'PLAN_CHANGED')
        self.assertEqual(connection.writes, [])
        self.assertEqual(store.backups, [])

    def test_capacity(self):
        """Include the replacement's temporary slot at the 999 and 1000 boundaries."""
        for count, status in ((999, 'PLANNED'), (1000, 'LIMIT_EXCEEDED')):
            filters = [OLD] + [{'id': str(index), 'criteria': {'subject': str(index)}, 'action': {}}
                               for index in range(count - 1)]
            self.assertEqual(candidate(FakeConnection(filters))['status'], status)

    def test_lost_label_response(self):
        """Replanning after uncertain label creation never proposes the label again."""
        connection, store = FakeConnection([], [], 'label_response'), MemoryStore()
        planned = candidate(connection)
        with self.assertRaises(InputError):
            apply_plan(connection, planned, planned['confirmation'], store, ignore_progress)
        self.assertEqual(connection.writes, ['label'])
        self.assertFalse(any(operation['kind'] == 'label' for operation in candidate(connection)['operations']))

    def test_structured_duplicate_and_late_creation(self):
        """Block structured, grouped, and query-only originals after delayed creation."""
        for properties in ({'to': 'a@example.com'}, {'from': 'sender@example.com'},
                           {'from': 'sender@example.com', 'to': 'a@example.com'}, {'hasTheWord': 'subject:(Synthetic)'}):
            old = {'id': 'old', 'criteria': {('query' if name == 'hasTheWord' else name): value for name, value in properties.items()}, 'action': OLD['action']}
            rewritten = rewrite(properties, ['to:(b@example.com)'])
            new = {'id': 'late', 'criteria': {'query': rewritten['hasTheWord']}, 'action': OLD['action']}
            self.assertEqual(candidate(FakeConnection([old, new]))['status'], 'DUPLICATE')

    def test_unsupported_preselection(self):
        """Block a label even when another supported filter already has domain recipients."""
        unsupported = OLD | {'id': 'unsupported', 'criteria': {'unknown': 'value'}}
        planned = candidate(FakeConnection([OLD, unsupported]))
        self.assertEqual(planned['operations'], [])
        self.assertEqual(planned['decisions'][0][2], 'UNSUPPORTED_FILTER')

    def assert_unmatched_case_ambiguity(self, second_address):
        """Block unmatched case variants while retaining an unrelated replacement."""
        for suffix in ('', ' | subject:Synthetic'):
            with self.subTest(second_address=second_address, suffix=suffix):
                connection = FakeConnection()
                collected = {'b@example.com': [('One', 'Foo')],
                             'c@example.com': [('Unrelated', 'Invented')]}
                collected.setdefault(second_address, []).append(('Two', 'foo' + suffix))
                planned = candidate(connection, collected)
                ambiguous = [row for row in planned['decisions'] if row[1].casefold() == 'foo']
                self.assertEqual(len(ambiguous), 2)
                self.assertTrue(all(row[2] == 'AMBIGUOUS_LABEL' for row in ambiguous))
                self.assertEqual([operation['kind'] for operation in planned['operations']], ['replace'])
                self.assertEqual(planned['operations'][0]['label'], 'Invented')
                self.assertEqual(planned['operations'][0]['old'], OLD)
                self.assertTrue(any(row[0] == 'c@example.com' and row[2] != 'AMBIGUOUS_LABEL'
                                    for row in planned['decisions']))
                self.assertEqual(connection.writes, [])

    def test_unmatched_case_variants_same_address_are_ambiguous(self):
        """Block case variants for one address, including conditional conflicts."""
        self.assert_unmatched_case_ambiguity('b@example.com')

    def test_unmatched_case_variants_different_addresses_are_ambiguous(self):
        """Block case variants across items and addresses without blocking other labels."""
        self.assert_unmatched_case_ambiguity('d@example.com')

    def test_identical_unmatched_spelling_creates_once_and_is_idempotent(self):
        """Deduplicate identical spellings and leave one filter after confirmed apply."""
        connection = FakeConnection([], [])
        collected = {'a@example.com': [('One', 'Foo'), ('Two', 'Foo')]}
        planned = candidate(connection, collected)
        self.assertEqual([operation['kind'] for operation in planned['operations']], ['label', 'create'])
        expected = planned['operations'][1]['body']
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], MemoryStore(), ignore_progress), 'APPLIED')
        self.assertEqual(connection.writes, ['label', 'create'])
        self.assertEqual(connection.labels, [{'id': 'created_label', 'name': 'Foo'}])
        self.assertEqual(len(connection.filters), 1)
        self.assertEqual(connection.filters[0]['criteria'], expected['criteria'])
        self.assertEqual(connection.filters[0]['action'], {'addLabelIds': ['created_label']})
        self.assertEqual(candidate(connection, collected)['operations'], [])

    def test_casefold_label_creation(self):
        """Resolve case variants to one existing label and create one stable filter."""
        connection = FakeConnection([], LABELS)
        collected = {'a@example.com': [('One', 'Invented')], 'b@example.com': [('Two', 'invented')]}
        planned = candidate(connection, collected)
        self.assertEqual([operation['kind'] for operation in planned['operations']], ['create'])
        expected = planned['operations'][0]['body']
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], MemoryStore(), ignore_progress), 'APPLIED')
        self.assertEqual(connection.writes, ['create'])
        self.assertEqual(connection.labels, LABELS)
        self.assertEqual(len(connection.filters), 1)
        self.assertTrue(equivalent(connection.filters[0], expected))
        self.assertEqual(candidate(connection, collected)['operations'], [])

    def test_apply_reports_an_unrelated_loss(self):
        """Report a mismatch when another filter disappears during a normal apply."""
        other = {'id': 'other', 'criteria': {'query': 'from:(other@example.com)'}, 'action': OLD['action']}
        connection, store = FakeConnection([OLD, other]), MemoryStore()
        planned = candidate(connection)
        delete = connection.delete_filter

        def delete_both(identifier):
            """Delete the requested filter and lose an unrelated one at the same time."""
            delete(identifier)
            connection.filters = [item for item in connection.filters if item['id'] != 'other']

        connection.delete_filter = delete_both
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], store, ignore_progress), 'MISMATCH')

    def test_confirmed_recovery(self):
        """Delete only the old filter after confirming a pending completed creation."""
        connection, store = FakeConnection([OLD, NEW]), MemoryStore()
        journal = RecoveryTests().journal()
        store.write(journal)
        planned = candidate(connection, {}, journal)
        self.assertEqual(apply_plan(connection, planned, 'wrong', store, ignore_progress), 'PLAN_CHANGED')
        self.assertEqual(connection.writes, [])
        self.assertEqual(apply_plan(connection, planned, planned['confirmation'], store, ignore_progress), 'RECOVERED')
        self.assertEqual(connection.writes, ['delete'])
        self.assertIsNone(store.journal)


class RecoveryVerificationTests(unittest.TestCase):
    """Require the operation-specific final state before a journal is cleared."""

    # filters at planning time and the recovery operation they produce
    CASES = [('clear', [NEW]), ('clear', [OLD]), ('discard', []), ('delete_old', [OLD, NEW])]
    OTHER = {'id': 'other', 'criteria': {'query': 'from:(other@example.com)'}, 'action': OLD['action']}

    def planned(self, kind, filters, **journal_changes):
        """Plan recovery with one unrelated filter present and check the selected operation."""
        journal = RecoveryTests().journal() | {'before_ids': ['old', 'other']} | journal_changes
        connection, store = FakeConnection(filters + [self.OTHER]), MemoryStore()
        store.write(journal)
        planned = candidate(connection, {}, journal)
        self.assertEqual([operation['kind'] for operation in planned['operations']], [kind])
        return connection, store, planned

    def apply(self, connection, store, planned):
        """Apply the confirmed plan and return its result with the reported progress."""
        reported = []
        result = apply_plan(connection, planned, planned['confirmation'], store,
                            lambda completed, total: reported.append((completed, total)))
        return result, reported

    def test_expected_states_recover(self):
        """Clear the journal when only the planned change, if any, happened."""
        for kind, filters in self.CASES:
            with self.subTest(kind=kind, filters=len(filters)):
                connection, store, planned = self.planned(kind, filters)
                self.assertEqual(self.apply(connection, store, planned), ('RECOVERED', [(1, 1)]))
                self.assertIsNone(store.journal)
                self.assertEqual(connection.writes, ['delete'] if kind == 'delete_old' else [])
                remaining = [item for item in filters if kind != 'delete_old' or item['id'] != 'old']
                self.assertEqual(connection.filters, remaining + [self.OTHER])

    def test_unexpected_states_keep_the_journal(self):
        """Report a mismatch when a filter appears, disappears or changes after planning."""
        changed = self.OTHER | {'criteria': {'query': 'from:(changed@example.com)'}}
        appeared = NEW | {'id': 'late', 'criteria': {'query': 'subject:(late)'}}
        states = {'appeared': lambda filters: filters + [appeared],
                  'disappeared': lambda filters: [item for item in filters if item['id'] != 'other'],
                  'changed': lambda filters: [changed if item['id'] == 'other' else item for item in filters]}
        for kind, filters in self.CASES:
            for name, change in states.items():
                with self.subTest(kind=kind, filters=len(filters), state=name):
                    connection, store, planned = self.planned(kind, filters)
                    connection.filters = change(connection.filters)
                    self.assertEqual(self.apply(connection, store, planned), ('MISMATCH', []))
                    self.assertIsNotNone(store.journal)

    def test_late_creation_keeps_the_journal(self):
        """Keep the journal if the uncertain creation completes just before it would be cleared."""
        connection, store, planned = self.planned('clear', [OLD])
        connection.filters.append(deepcopy(NEW))
        self.assertEqual(self.apply(connection, store, planned), ('MISMATCH', []))
        self.assertIsNotNone(store.journal)

    def test_deletion_that_removes_another_filter_is_a_mismatch(self):
        """Distinguish the planned deletion from the loss of any other filter during it."""
        connection, store, planned = self.planned('delete_old', [OLD, NEW])
        delete = connection.delete_filter

        def delete_both(identifier):
            """Delete the requested filter and lose an unrelated one at the same time."""
            delete(identifier)
            connection.filters = [item for item in connection.filters if item['id'] != 'other']

        connection.delete_filter = delete_both
        self.assertEqual(self.apply(connection, store, planned), ('MISMATCH', []))
        self.assertIsNotNone(store.journal)

    def test_known_listed_creation_is_counted_once(self):
        """Recover when the created filter is both recorded in the journal and listed."""
        connection, store, planned = self.planned('delete_old', [OLD, NEW], new_id='new')
        self.assertEqual(self.apply(connection, store, planned), ('RECOVERED', [(1, 1)]))
        self.assertIsNone(store.journal)

    def test_comparison_counts_identical_filters(self):
        """Distinguish one filter from two filters with the same contents."""
        self.assertFalse(sync_engine.same_filters([OLD, OLD | {'id': 'copy'}], [OLD]))
        self.assertTrue(sync_engine.same_filters([OLD, NEW], [NEW, OLD | {'id': 'recreated'}]))

    def test_known_creation_missing_from_the_list(self):
        """Accept a created filter readable by ID but not listed, and reject one that is gone."""
        for readable, expected in ((True, 'RECOVERED'), (False, 'MISMATCH')):
            with self.subTest(readable=readable):
                connection, store, planned = self.planned('delete_old', [OLD, NEW], new_id='new')
                listed = connection.list_filters
                connection.list_filters = lambda: [item for item in listed() if item['id'] != 'new']
                if not readable:
                    delete = connection.delete_filter

                    def delete_with_new(identifier):
                        """Delete the requested filter and lose the created one."""
                        delete(identifier)
                        connection.filters = [item for item in connection.filters if item['id'] != 'new']

                    connection.delete_filter = delete_with_new
                self.assertEqual(self.apply(connection, store, planned)[0], expected)
                self.assertEqual(store.journal is None, readable)


class RecoveryTests(unittest.TestCase):
    """Exercise pending creation outcomes without a live connection."""

    def test_exact_retry_boundary_and_account(self):
        """Clear at exactly 600 seconds and reject journals from another account."""
        self.assertEqual(recovery([OLD], self.journal(), 599)[1], 'WAIT_RETRY')
        self.assertEqual(recovery([OLD], self.journal(), 600)[0], [{'kind': 'clear'}])
        with self.assertRaisesRegex(InputError, '^ACCOUNT_CHANGED$'):
            build_plan('other@example.com', 'example.com', [OLD], LABELS, {}, self.journal())

    def journal(self):
        """Construct a private synthetic replacement journal."""
        return {'account': 'owner@example.com', 'before_ids': ['old'], 'old': OLD,
                'expected': NEW, 'requested_at': 0, 'kind': 'replace'}

    def test_recovery_rows(self):
        """Select deletion, clearing, waiting, duplicate, and external-change states."""
        cases = [([OLD, NEW], 700, 'RECOVERY', 'delete_old'),
                 ([NEW], 700, 'RECOVERY', 'clear'), ([OLD], 700, 'RECOVERY', 'clear'),
                 ([OLD], 100, 'WAIT_RETRY', None), ([], 700, 'EXTERNAL_CHANGE', 'discard'),
                 ([OLD, NEW, NEW | {'id': 'extra'}], 700, 'DUPLICATE', None)]
        for filters, now, status, kind in cases:
            with self.subTest(status=status, kind=kind):
                operations, actual, identifiers = recovery(filters, self.journal(), now)
                self.assertEqual(actual, status)
                self.assertEqual(operations[0]['kind'] if operations else None, kind)

    def test_normalization_and_unknown(self):
        """Retain journals for rewritten known IDs and unknown creation candidates."""
        journal = self.journal() | {'new_id': 'new'}
        changed = NEW | {'criteria': {'query': 'rewritten'}}
        self.assertEqual(recovery([OLD, changed], journal, 700)[1], 'NORMALIZED_BY_GMAIL')
        self.assertEqual(recovery([OLD, changed], self.journal(), 700)[1], 'UNKNOWN_CREATION')
        self.assertEqual(recovery([OLD], journal, 1)[0], [{'kind': 'clear'}])

    def test_changed_old_and_nearby(self):
        """Keep journals when old contents changed or a nearby superset exists."""
        changed = OLD | {'criteria': {'query': 'subject:(External)'}}
        self.assertEqual(recovery([changed, NEW], self.journal(), 700)[1], 'EXTERNAL_CHANGE')
        nearby = NEW | {'criteria': {'query': NEW['criteria']['query'] + ' OR to:(c@example.com)'}}
        operations, status, identifiers = recovery([nearby], self.journal() | {'before_ids': ['old', 'new']}, 700)
        self.assertEqual(operations, [])
        self.assertEqual(identifiers, ['new'])

    def test_new_filter_recovery(self):
        """Clear completed new creations or wait for uncertain absent creations."""
        journal = self.journal() | {'old': None, 'kind': 'create'}
        self.assertEqual(recovery([NEW], journal, 1)[0], [{'kind': 'clear'}])
        self.assertEqual(recovery([], journal, 1)[1], 'WAIT_RETRY')

    def test_confirmation_binds_snapshot(self):
        """Bind account, domain, every filter, labels, journal, and operation body."""
        arguments = ['owner@example.com', 'example.com', [OLD], LABELS, {}]
        baseline = build_plan(*arguments)['confirmation']
        for index, value in ((0, 'other@example.com'), (1, 'example.org'),
                             (2, [OLD | {'id': 'different'}]),
                             (3, [{'id': 'Label_1', 'name': 'Changed'}])):
            changed = deepcopy(arguments)
            changed[index] = value
            self.assertNotEqual(build_plan(*changed)['confirmation'], baseline)

    def test_wrong_confirmation_never_writes(self):
        """Reject confirmation before touching the connection or local store."""
        candidate = build_plan('owner@example.com', 'example.com', [OLD], LABELS, {})
        self.assertEqual(apply_plan(None, candidate, 'wrong', None, None), 'PLAN_CHANGED')

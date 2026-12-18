import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch
import sqlite3

import engine
from engine import (Blocked, MutationNotSent, account_state, apply, canonical_state_path,
                    digest, managed_rows, pending, plan, pull, recover, state)

ACCOUNT = ('test-subject', 'fake-owner@gmail.com')
OTHER = ('wrong-subject', ACCOUNT[1])
VAULT = 'aa3db25c-1027-42d3-acd9-8d9242b0a314'
ITEM = '0a3db25c-1027-42d3-acd9-8d9242b0a314'
EVIDENCE = tuple('sha256:' + digit * 64 for digit in 'abc')


def supported_filesystem(test):
    """Treat synthetic temporary directories as a supported local filesystem for one test."""
    patcher = patch('engine.filesystem_type', return_value='ext4')
    patcher.start()
    test.addCleanup(patcher.stop)


def rule(label='one', address='A+x@example.test'):
    """Return a synthetic confirmed rule with a matching attestation."""
    return {'vault_id': VAULT, 'item_id': ITEM, 'address': address, 'sources': ['username'],
            'label': label, 'attestation': {
                'sub': ACCOUNT[0], 'email': ACCOUNT[1], 'condition': {'to': address},
                'route': 'route-v1', 'positive': EVIDENCE[0], 'negative': EVIDENCE[1],
                'bcc': EVIDENCE[2]
            }}


class Fake:
    def __init__(self):
        """Start with no filters, the default labels and no failure injection."""
        self.rows = {}
        self.calls = []
        self.mode = None
        self.account = ACCOUNT
        self.labels = [{'id': 'Label_1', 'name': 'one', 'type': 'user'},
                       {'id': 'Label_2', 'name': 'two', 'type': 'user'}]
        self.list_count = 0
        self.list_hooks = {}

    def identity(self):
        """Return the account that this fake signs in as."""
        return self.account

    def list_filters(self):
        """Return the filter list, first running any hook registered for this call number."""
        self.list_count += 1
        hook = self.list_hooks.get(self.list_count)
        if hook:
            hook()
        return [{'id': filter_id, **body} for filter_id, body in self.rows.items()]

    def list_labels(self):
        """Return the synthetic user labels, which a test may replace."""
        return copy.deepcopy(self.labels)

    def get_filter(self, filter_id):
        """Return one filter, or a changed body when self.mode asks for it."""
        if self.mode == 'changed-get':
            return {'id': filter_id, **self.rows[filter_id], 'unexpected': True}
        return {'id': filter_id, **self.rows[filter_id]}

    def create_filter(self, payload, account):
        """Simulate filters.create, with failure injection selected by self.mode."""
        assert self.account == account
        if self.mode == 'interrupted-before-send':
            raise KeyboardInterrupt
        if self.mode == 'not-sent':
            raise MutationNotSent('Gmail write not sent; login expired')
        self.calls.append('create')
        filter_id = 'made-' + str(len(self.calls))
        self.rows[filter_id] = copy.deepcopy(payload)
        if self.mode == 'lost-create':
            raise TimeoutError
        if self.mode == 'drift-after-create':
            self.rows['concurrent'] = {'unknown': True}
        if self.mode == 'mismatched-create-response':
            return {'id': filter_id, **payload, 'unexpected': True}
        if self.mode == 'missing-create-id':
            return dict(payload)
        if self.mode == 'reused-create-id':
            return {'id': 'external', **payload}
        return {'id': filter_id, **payload}

    def delete_filter(self, filter_id, account):
        """Simulate filters.delete, with failure injection selected by self.mode."""
        assert self.account == account
        if self.mode == 'interrupted-before-send':
            raise KeyboardInterrupt
        if self.mode == 'not-sent':
            raise MutationNotSent('Gmail write not sent; login expired')
        self.calls.append('delete')
        if self.mode == 'surviving-delete':
            raise TimeoutError
        if self.mode == 'changed-surviving-delete':
            self.rows[filter_id] = {'criteria': {'to': 'changed@example.test'},
                              'action': {'addLabelIds': ['Label_2']}}
            raise TimeoutError
        del self.rows[filter_id]
        if self.mode == 'lost-delete':
            raise TimeoutError
        if self.mode == 'drift-after-delete':
            self.rows['concurrent'] = {'unknown': True}


class Transactions(unittest.TestCase):
    def setUp(self):
        """Enroll a fresh ledger in a temporary directory on a faked supported filesystem."""
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.path = Path(self.temporary_directory.name)
        supported_filesystem(self)
        self.api = Fake()
        with state(self.path, ACCOUNT, enroll=True):
            pass
        self.sequence_number = 0

    def confirmed(self, conn, rules):
        """Return the digest that confirms the plan for the given rules against the current snapshot."""
        return digest(plan(rules, 'route-v1', ACCOUNT, pull(self.api), managed_rows(conn)))

    def write(self, conn, rules, backup=None):
        """Apply the rules with a freshly confirmed plan and return the operation count."""
        self.sequence_number += 1
        return apply(self.api, conn, ACCOUNT, rules, 'route-v1', self.confirmed(conn, rules),
                     backup or self.path / ('backup-' + str(self.sequence_number)))

    def test_canonical_state_rejects_overrides_and_preserves_loss_hold(self):
        """A non-canonical state path is refused, and a lost ledger keeps enrollment on HOLD."""
        with account_state(ACCOUNT, enroll=True, home=self.path):
            pass
        with self.assertRaisesRegex(Blocked, 'NONCANONICAL_STATE'):
            with account_state(ACCOUNT, enroll=True, supplied=self.path / 'another', home=self.path):
                pass
        canonical = canonical_state_path(ACCOUNT, self.path)
        with self.assertRaisesRegex(Blocked, 'STATE_ALREADY_EXISTS'):
            with account_state(ACCOUNT, enroll=True, supplied=canonical, home=self.path):
                pass
        (canonical / 'ledger.sqlite3').unlink()
        with self.assertRaises(FileNotFoundError):
            with account_state(ACCOUNT, home=self.path):
                pass
        with self.assertRaisesRegex(Blocked, 'STATE_ALREADY_EXISTS'):
            with account_state(ACCOUNT, enroll=True, home=self.path):
                pass
        self.assertFalse((canonical / 'ledger.sqlite3').exists())

    def test_missing_enrollment_marker_holds(self):
        """A missing enrollment marker cannot be reopened and does not allow reenrollment."""
        with account_state(ACCOUNT, enroll=True, home=self.path):
            pass
        canonical = canonical_state_path(ACCOUNT, self.path)
        (canonical.parent / (canonical.name + '.enrolled')).unlink()
        with self.assertRaises(FileNotFoundError):
            with account_state(ACCOUNT, home=self.path):
                pass
        with self.assertRaisesRegex(Blocked, 'STATE_ALREADY_EXISTS'):
            with account_state(ACCOUNT, enroll=True, home=self.path):
                pass

        self.assertFalse((canonical.parent / (canonical.name + '.enrolled')).exists())

    def test_durability_must_match_before_send(self):
        """Weakened SQLite durability blocks a write before anything is sent."""
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(conn.execute('PRAGMA synchronous').fetchone(), (3,))
            conn.execute('PRAGMA synchronous=FULL')
            with self.assertRaisesRegex(Blocked, 'STATE_DURABILITY'):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_replace_then_noop(self):
        """Changing a rule's label replaces the filter, and repeating the same rules does nothing."""
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [rule()]), 1)
            self.assertEqual(self.write(conn, [rule('two')]), 2)
            self.assertEqual(self.write(conn, [rule('two')]), 0)
            self.assertEqual(self.api.calls, ['create', 'create', 'delete'])
            self.assertEqual(len(managed_rows(conn)), 1)

    def test_identity_mismatch(self):
        """A different signed-in account blocks apply before any call."""
        with state(self.path, ACCOUNT) as conn:
            self.api.account = OTHER
            with self.assertRaisesRegex(Blocked, 'ACCOUNT_MISMATCH'):
                self.write(conn, [rule()])
            self.assertEqual(self.api.calls, [])

    def test_exact_digest_snapshot_change(self):
        """A remote change after the plan was confirmed invalidates the confirmation."""
        with state(self.path, ACCOUNT) as conn:
            rules = [rule()]
            token = self.confirmed(conn, rules)
            self.api.rows['concurrent'] = {'unknown': True}
            with self.assertRaisesRegex(Blocked, 'PLAN_CHANGED'):
                apply(self.api, conn, ACCOUNT, rules, 'route-v1', token, self.path / 'backup')
            self.assertEqual(self.api.calls, [])

    def test_attestation_replay(self):
        """An attestation that disagrees with the account, route, condition or evidence is rejected."""
        good = rule()
        with state(self.path, ACCOUNT) as conn:
            for field, wrong in [('sub', 'new-sub'), ('email', 'other@gmail.com'),
                                 ('condition', {'to': 'other@example.test'}),
                                 ('route', 'other-route'), ('bcc', '')]:
                with self.subTest(field=field):
                    bad = copy.deepcopy(good)
                    bad['attestation'][field] = wrong
                    with self.assertRaisesRegex(Blocked, 'ATTESTATION_INVALID'):
                        self.write(conn, [bad])
            self.assertEqual(self.api.calls, [])

    def test_duplicate_unmanaged_never_adopted(self):
        """An unmanaged remote filter with the same body is never adopted or duplicated."""
        self.api.rows['external'] = {'criteria': {'to': rule()['address']},
                                     'action': {'addLabelIds': ['Label_1']}}
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'UNMANAGED_OR_DUPLICATE'):
                self.write(conn, [rule()])
            self.assertEqual(managed_rows(conn), {})
            self.assertEqual(self.api.calls, [])

    def test_backup_conflict_no_mutation(self):
        """A backup path that cannot be created stops apply before any intent or write."""
        path = self.path / 'existing'
        path.symlink_to(self.path / 'not-created')
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaises(OSError):
                self.write(conn, [rule()], path)
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_backup_fsync_failure(self):
        """A failing fsync while writing the backup stops apply before any write."""
        with state(self.path, ACCOUNT) as conn, patch('engine.os.fsync', side_effect=OSError):
            with self.assertRaises(OSError):
                self.write(conn, [rule()])
            self.assertEqual(self.api.calls, [])

    def test_before_intent_commit(self):
        """A failure while recording the intent leaves no pending operation and sends nothing."""
        with state(self.path, ACCOUNT) as conn:
            conn.execute("CREATE TRIGGER trap BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT,'no'); END")
            with self.assertRaises(sqlite3.DatabaseError):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_after_remote_success_before_manifest_commit(self):
        """A manifest failure after a successful create leaves a pending HOLD that recover refuses to settle."""
        with state(self.path, ACCOUNT) as conn:
            conn.execute("CREATE TRIGGER trap BEFORE INSERT ON managed BEGIN SELECT RAISE(ABORT,'no'); END")
            with self.assertRaises(sqlite3.DatabaseError):
                self.write(conn, [rule()])
            self.assertEqual(managed_rows(conn), {})
            self.assertIsNotNone(pending(conn))
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_CREATE'):
                recover(self.api, conn, ACCOUNT)
            self.assertEqual(self.api.calls, ['create'])

    def test_ambiguous_create_reopen_replan_new_provenance(self):
        """After an ambiguous create, even a rule with new provenance cannot replay it."""
        self.api.mode = 'lost-create'
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaises(TimeoutError):
                self.write(conn, [rule()])
        self.api.mode = None
        # Even if someone removes the single matching remote object, local
        # uncertainty persists and different provenance cannot induce replay.
        self.api.rows.clear()
        changed = rule()
        changed['item_id'] = '1a3db25c-1027-42d3-acd9-8d9242b0a314'
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'PENDING_OPERATION'):
                self.write(conn, [changed])
            self.assertEqual(conn.execute('SELECT count(*) FROM tombstone').fetchone(), (1,))
            self.assertEqual(self.api.calls, ['create'])

    def test_ambiguous_delete_wrong_account_no_settlement(self):
        """Recover refuses a wrong account and later settles an ambiguous delete locally only."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'lost-delete'
            with self.assertRaises(TimeoutError):
                self.write(conn, [])
            self.api.account = OTHER
            with self.assertRaisesRegex(Blocked, 'ACCOUNT_MISMATCH'):
                recover(self.api, conn, ACCOUNT)
            self.assertIsNotNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 1)
        self.api.account = ACCOUNT
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(recover(self.api, conn, ACCOUNT), 'DELETE_SETTLED_LOCAL_ONLY')
            self.assertEqual(managed_rows(conn), {})
            self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_surviving_delete_never_replayed(self):
        """A delete whose target survived is never replayed and stays on HOLD."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'surviving-delete'
            with self.assertRaises(TimeoutError):
                self.write(conn, [])
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_DELETE'):
                recover(self.api, conn, ACCOUNT)
            self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_external_drift_after_lost_delete(self):
        """External drift after a lost delete keeps recover on HOLD."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'lost-delete'
            with self.assertRaises(TimeoutError):
                self.write(conn, [])
            self.api.rows['external'] = {'unknown': True}
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_DELETE'):
                recover(self.api, conn, ACCOUNT)
            self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_999_to_1000_and_replacement_cap(self):
        """The 1000-filter cap allows reaching 1000 but blocks a replacement that would exceed it."""
        self.api.rows.update({str(index): {'unknown': True} for index in range(999)})
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.assertEqual(len(self.api.rows), 1000)
            with self.assertRaisesRegex(Blocked, 'FILTER_CAP'):
                self.write(conn, [rule('two')])
            self.assertEqual(self.api.calls, ['create'])


    def fresh_state(self, name):
        """Enroll a separate synthetic ledger directory and return its path."""
        path = self.path / name
        path.mkdir(mode=0o700)
        with state(path, ACCOUNT, enroll=True):
            pass
        return path

    def attempt(self, conn, rules):
        """Run apply with an unreviewed digest; a pending HOLD must stop it before planning."""
        return apply(self.api, conn, ACCOUNT, rules, 'route-v1', '0' * 64, self.path / 'unused')

    def history(self, conn):
        """Return the ledger history statuses in order."""
        return [row[0] for row in conn.execute('SELECT status FROM history ORDER BY serial')]

    def reservations(self, conn):
        """Return the number of durable create reservations."""
        return conn.execute('SELECT count(*) FROM tombstone').fetchone()[0]

    def test_not_sent_create_releases_intent_and_reservations(self):
        """A proven not-sent create releases the intent and reservations atomically."""
        self.api.mode = 'not-sent'
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaises(MutationNotSent):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(self.reservations(conn), 0)
            self.assertEqual(self.history(conn), ['prepared', 'not_sent'])
            self.assertEqual(managed_rows(conn), {})
        self.assertEqual(self.api.calls, [])
        self.api.mode = None
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [rule()]), 1)
        self.assertEqual(self.api.calls, ['create'])

    def test_not_sent_delete_releases_intent_and_keeps_ownership(self):
        """A proven not-sent delete keeps the owned filter managed and retryable."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'not-sent'
            with self.assertRaises(MutationNotSent):
                self.write(conn, [])
            self.assertIsNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 1)
            self.assertEqual(self.history(conn)[-1], 'not_sent')
            self.api.mode = None
            self.assertEqual(self.write(conn, []), 1)
            self.assertEqual(managed_rows(conn), {})
        self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_not_sent_release_requires_the_attempts_own_reservation(self):
        """Without the reservation the attempt created, the release refuses and keeps the intent."""
        with state(self.path, ACCOUNT) as conn:
            original = engine.prepare

            def prepare_then_drop_reservation(connection, op):
                """Prepare normally, then remove the reservation row it inserted."""
                original(connection, op)
                with connection:
                    connection.execute('DELETE FROM tombstone')

            self.api.mode = 'not-sent'
            with patch('engine.prepare', prepare_then_drop_reservation):
                with self.assertRaisesRegex(Blocked, 'NOT_SENT_INTENT_MISMATCH'):
                    self.write(conn, [rule()])
            self.assertIsNotNone(pending(conn))
            self.assertNotIn('not_sent', self.history(conn))

    def test_earlier_reservation_is_never_released_by_a_later_not_sent(self):
        """A reservation from an earlier attempt blocks a new attempt before send and survives."""
        with state(self.path, ACCOUNT) as conn:
            body = {'criteria': {'to': rule()['address']}, 'action': {'addLabelIds': ['Label_1']}}
            with conn:
                conn.execute('INSERT INTO tombstone VALUES (?,?)', ('earlier-attempt', digest(body)))
            self.api.mode = 'not-sent'
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_CREATE_HOLD'):
                self.write(conn, [rule()])
            self.assertEqual(self.reservations(conn), 1)
            self.assertIsNone(pending(conn))
        self.assertEqual(self.api.calls, [])

    def test_item_move_by_two_applies_across_restart(self):
        """Moving a rule to another item works as a removal apply then an addition apply."""
        moved = rule()
        moved['item_id'] = '1a3db25c-1027-42d3-acd9-8d9242b0a314'
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            with self.assertRaisesRegex(Blocked, 'UNMANAGED_OR_DUPLICATE_MATCH'):
                self.confirmed(conn, [moved])
            self.assertEqual(self.write(conn, []), 1)
            self.assertEqual(self.reservations(conn), 0)
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [moved]), 1)
            self.assertEqual(len(managed_rows(conn)), 1)
        self.assertEqual(self.api.calls, ['create', 'delete', 'create'])

    def test_not_sent_release_refuses_a_different_pending_intent(self):
        """The release never removes an intent other than the one just prepared."""
        with state(self.path, ACCOUNT) as conn:
            original = engine.prepare

            def prepare_then_alter(connection, op):
                """Prepare normally, then make the stored intent differ from op."""
                original(connection, op)
                with connection:
                    connection.execute("UPDATE intent SET info='{}' WHERE single=1")

            self.api.mode = 'not-sent'
            with patch('engine.prepare', prepare_then_alter):
                with self.assertRaisesRegex(Blocked, 'NOT_SENT_INTENT_MISMATCH'):
                    self.write(conn, [rule()])
            self.assertEqual(pending(conn), {})
            self.assertEqual(self.reservations(conn), 1)

    def test_interrupt_before_delete_send_keeps_hold(self):
        """An interrupted delete keeps its intent; recover settles it only if the filter is gone."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'interrupted-before-send'
            with self.assertRaises(KeyboardInterrupt):
                self.write(conn, [])
            self.api.mode = None
            self.assertEqual(pending(conn)['kind'], 'delete')
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_DELETE_HOLD'):
                recover(self.api, conn, ACCOUNT)
            self.assertEqual(len(managed_rows(conn)), 1)
        self.assertEqual(self.api.calls, ['create'])

    def test_settlement_failure_after_delete_is_recovered_exactly(self):
        """A ledger failure after a successful delete holds, then recover settles without a write."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            with patch('engine.done', side_effect=sqlite3.OperationalError('disk I/O error')):
                with self.assertRaises(sqlite3.OperationalError):
                    self.write(conn, [])
            self.assertIsNotNone(pending(conn))
            self.assertEqual(recover(self.api, conn, ACCOUNT), 'DELETE_SETTLED_LOCAL_ONLY')
            self.assertEqual(managed_rows(conn), {})
        self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_recover_refuses_a_pending_delete_without_its_manifest_row(self):
        """Recover never settles a delete whose ownership row no longer matches the intent."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'lost-delete'
            with self.assertRaises(TimeoutError):
                self.write(conn, [])
            with conn:
                conn.execute('DELETE FROM managed')
            with self.assertRaisesRegex(Blocked, 'MANIFEST_OWNERSHIP_MISMATCH'):
                recover(self.api, conn, ACCOUNT)
            self.assertIsNotNone(pending(conn))

    def test_rule_naming_a_missing_label_is_refused(self):
        """A rule whose label does not exist in Gmail is refused before any write."""
        missing = rule()
        missing['label'] = 'absent'
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'RULE_INVALID'):
                self.write(conn, [missing])
        self.assertEqual(self.api.calls, [])

    def test_interrupt_before_send_keeps_hold_across_restart(self):
        """An interrupt is never proof of not sending, so the create HOLD survives restart."""
        self.api.mode = 'interrupted-before-send'
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaises(KeyboardInterrupt):
                self.write(conn, [rule()])
        self.api.mode = None
        with state(self.path, ACCOUNT) as conn:
            self.assertIsNotNone(pending(conn))
            self.assertEqual(self.reservations(conn), 1)
            with self.assertRaisesRegex(Blocked, 'PENDING_OPERATION_HOLD'):
                self.attempt(conn, [rule()])
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_CREATE_HOLD'):
                recover(self.api, conn, ACCOUNT)
        self.assertEqual(self.api.calls, [])

    def test_uncertain_create_outcomes_hold_across_restart(self):
        """Malformed, mismatched or reused create responses and post-create drift all HOLD."""
        cases = [('mismatched-create-response', 'CREATE_RESPONSE_UNCERTAIN'),
                 ('missing-create-id', 'CREATE_RESPONSE_UNCERTAIN'),
                 ('reused-create-id', 'CREATE_RESPONSE_UNCERTAIN'),
                 ('drift-after-create', 'CREATE_RESULT_UNCERTAIN')]
        for mode, reason in cases:
            with self.subTest(mode=mode):
                self.api = Fake()
                self.api.rows['external'] = {'unknown': True}
                path = self.fresh_state(mode)
                self.api.mode = mode
                with state(path, ACCOUNT) as conn:
                    with self.assertRaisesRegex(Blocked, reason):
                        apply(self.api, conn, ACCOUNT, [rule()], 'route-v1',
                              self.confirmed(conn, [rule()]), path / 'backup')
                self.api.mode = None
                with state(path, ACCOUNT) as conn:
                    self.assertEqual(managed_rows(conn), {})
                    self.assertEqual(self.reservations(conn), 1)
                    with self.assertRaisesRegex(Blocked, 'PENDING_OPERATION_HOLD'):
                        self.attempt(conn, [rule()])
                    with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_CREATE_HOLD'):
                        recover(self.api, conn, ACCOUNT)
                self.assertEqual(self.api.calls, ['create'])

    def test_snapshot_change_between_steps_stops_before_next_write(self):
        """A remote change after one settled create stops before the next write."""
        self.api.list_hooks[5] = lambda: self.api.rows.update(concurrent={'unknown': True})
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'SNAPSHOT_CHANGED'):
                self.write(conn, [rule('one'), rule('two')])
            self.assertIsNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 1)
        self.assertEqual(self.api.calls, ['create'])

    def test_delete_requires_exact_owned_body_from_get(self):
        """A changed body from filters.get stops the delete before any intent."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'changed-get'
            with self.assertRaisesRegex(Blocked, 'DELETE_OWNERSHIP_UNVERIFIED'):
                self.write(conn, [])
            self.assertIsNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 1)
        self.assertEqual(self.api.calls, ['create'])

    def test_delete_result_drift_holds_until_exact_snapshot(self):
        """Drift after a delete holds; recover settles only once the exact snapshot is back."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'drift-after-delete'
            with self.assertRaisesRegex(Blocked, 'DELETE_RESULT_UNCERTAIN'):
                self.write(conn, [])
        self.api.mode = None
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_DELETE_HOLD'):
                recover(self.api, conn, ACCOUNT)
            del self.api.rows['concurrent']
            self.assertEqual(recover(self.api, conn, ACCOUNT), 'DELETE_SETTLED_LOCAL_ONLY')
            self.assertEqual(managed_rows(conn), {})
        self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_changed_surviving_delete_holds_across_restart(self):
        """A surviving ID with a changed body is never settled or replayed after restart."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.mode = 'changed-surviving-delete'
            with self.assertRaises(TimeoutError):
                self.write(conn, [])
        self.api.mode = None
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'AMBIGUOUS_DELETE_HOLD'):
                recover(self.api, conn, ACCOUNT)
            with self.assertRaisesRegex(Blocked, 'PENDING_OPERATION_HOLD'):
                self.attempt(conn, [])
            self.assertIsNotNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 1)
        self.assertEqual(self.api.calls, ['create', 'delete'])

    def test_managed_drift_blocks_every_plan(self):
        """A changed or manually removed owned filter blocks planning, even for no rules."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            (owned,) = managed_rows(conn).values()
            for change in ('changed', 'removed'):
                with self.subTest(change=change):
                    saved = copy.deepcopy(self.api.rows)
                    if change == 'changed':
                        self.api.rows[owned['id']]['action'] = {'addLabelIds': ['Label_2']}
                    else:
                        del self.api.rows[owned['id']]
                    for rules in ([rule()], []):
                        with self.assertRaisesRegex(Blocked, 'MANAGED_DRIFT'):
                            self.confirmed(conn, rules)
                    self.api.rows = saved
        self.assertEqual(self.api.calls, ['create'])

    def test_replacement_interrupted_after_create_completes_by_replan(self):
        """A stop between a settled replacement create and its delete resumes by a new plan."""
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.labels[0]['id'] = 'Label_9'

            def interrupt():
                """Stop the run at the delete step's snapshot read."""
                raise KeyboardInterrupt

            self.api.list_hooks[self.api.list_count + 5] = interrupt
            with self.assertRaises(KeyboardInterrupt):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(len(managed_rows(conn)), 2)
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [rule()]), 1)
            self.assertEqual([entry['body'] for entry in managed_rows(conn).values()],
                             [{'criteria': {'to': rule()['address']},
                               'action': {'addLabelIds': ['Label_9']}}])
        self.assertEqual(self.api.calls, ['create', 'create', 'delete'])
        self.assertEqual(len(self.api.rows), 1)

    def test_replacement_reaching_exactly_1000_succeeds(self):
        """A replacement whose temporary peak is exactly the cap is allowed."""
        self.api.rows.update({str(index): {'unknown': True} for index in range(998)})
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.api.labels[0]['id'] = 'Label_9'
            self.assertEqual(self.write(conn, [rule()]), 2)
        self.assertEqual(len(self.api.rows), 999)
        self.assertEqual(self.api.calls, ['create', 'create', 'delete'])

    def test_two_labels_for_one_address_are_separate_rules(self):
        """The logical rule key includes the label, so one address may add two labels."""
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [rule('one'), rule('two')]), 2)
            self.assertEqual(len(managed_rows(conn)), 2)
            self.assertEqual(self.write(conn, [rule('two')]), 1)
        self.assertEqual(self.api.calls, ['create', 'create', 'delete'])

    def test_evidence_references_must_be_distinct_content_digests(self):
        """Only distinct lowercase sha256:<hex> evidence references are accepted."""
        with state(self.path, ACCOUNT) as conn:
            for field, wrong in [('positive', 'operator-note'), ('negative', 'sha256:' + 'B' * 64),
                                 ('bcc', 'sha256:' + 'c' * 63), ('bcc', EVIDENCE[0])]:
                with self.subTest(field=field, wrong=wrong):
                    bad = copy.deepcopy(rule())
                    bad['attestation'][field] = wrong
                    with self.assertRaisesRegex(Blocked, 'ATTESTATION_INVALID'):
                        self.write(conn, [bad])
        self.assertEqual(self.api.calls, [])

    def test_exclusive_lock_refuses_a_second_session(self):
        """A second session cannot open the ledger while another holds the lock."""
        with state(self.path, ACCOUNT):
            with self.assertRaises(BlockingIOError):
                with state(self.path, ACCOUNT):
                    pass

    def test_interrupted_enrollment_holds_and_cannot_reenroll(self):
        """A crash after the marker but before the schema leaves an unusable, non-reenrollable state."""
        original = sqlite3.connect

        def connect_then_interrupt(*args, **kwargs):
            """Create the database file, then stop before the schema exists."""
            original(*args, **kwargs).close()
            raise KeyboardInterrupt

        with patch('engine.sqlite3.connect', connect_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                with account_state(ACCOUNT, enroll=True, home=self.path):
                    pass
        with self.assertRaises(sqlite3.OperationalError):
            with account_state(ACCOUNT, home=self.path):
                pass
        with self.assertRaisesRegex(Blocked, 'STATE_ALREADY_EXISTS'):
            with account_state(ACCOUNT, enroll=True, home=self.path):
                pass

    def test_backup_reopen_mismatch_stops_before_any_write(self):
        """A backup whose bytes differ on reopen blocks the apply before any intent."""
        real_fsync = engine.os.fsync
        corrupted = []

        def fsync_and_corrupt(fd):
            """Append a byte to the first synced file to simulate a corrupted write."""
            if not corrupted and engine.stat.S_ISREG(engine.os.fstat(fd).st_mode):
                engine.os.write(fd, b'x')
                corrupted.append(fd)
            real_fsync(fd)

        with state(self.path, ACCOUNT) as conn, patch('engine.os.fsync', fsync_and_corrupt):
            with self.assertRaisesRegex(Blocked, 'BACKUP_VERIFICATION_FAILED'):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
        self.assertEqual(self.api.calls, [])

    def test_untrusted_ancestor_or_symlink_is_refused(self):
        """State under a directory others can modify, or via a symlink, is refused."""
        shared = self.path / 'shared'
        shared.mkdir()
        shared.chmod(0o777)
        inner = shared / 'inner'
        inner.mkdir(mode=0o700)
        with self.assertRaisesRegex(Blocked, 'UNTRUSTED_PATH'):
            with state(inner, ACCOUNT, enroll=True):
                pass
        link = self.path / 'link'
        link.symlink_to(self.path, target_is_directory=True)
        with self.assertRaises(OSError):
            with state(link, ACCOUNT):
                pass

    def test_swapped_ledger_file_is_refused(self):
        """A ledger replaced between the descriptor checks and SQLite's open is refused."""
        original = sqlite3.connect

        def swap_then_connect(name, *args, **kwargs):
            """Replace the checked ledger with another file before SQLite opens the name."""
            replacement = Path(name).with_name('replacement')
            replacement.write_bytes(Path(name).read_bytes())
            replacement.chmod(0o600)
            engine.os.replace(replacement, name)
            return original(name, *args, **kwargs)

        with patch('engine.sqlite3.connect', swap_then_connect):
            with self.assertRaisesRegex(Blocked, 'STATE_FILE_CHANGED'):
                with state(self.path, ACCOUNT):
                    pass

    def test_unsupported_or_unknown_filesystem_is_refused(self):
        """State on a network, overlay or undetectable filesystem is refused before use."""
        for kind in ('nfs4', 'overlay', 'tmpfs', None):
            with self.subTest(kind=kind), patch('engine.filesystem_type', return_value=kind):
                with self.assertRaisesRegex(Blocked, 'UNSUPPORTED_FILESYSTEM'):
                    with state(self.path, ACCOUNT):
                        pass
        self.assertEqual(self.api.calls, [])


class FilesystemDetection(unittest.TestCase):
    MOUNTINFO = '\n'.join([
        '22 1 8:1 / / rw - ext4 /dev/sda1 rw',
        '23 22 8:2 / /home rw - xfs /dev/sda2 rw',
        '24 23 0:50 / /home/user/net rw - nfs4 server:/export rw',
        r'25 22 8:3 / /mnt/a\040b rw - btrfs /dev/sda3 rw',
        '26 22 0:60 / /home rw - tmpfs tmpfs rw',
    ]) + '\n'

    def detect(self, path, platform='linux'):
        """Return filesystem_type(path) against the synthetic mount table."""
        with patch('engine.sys.platform', platform), \
                patch('engine.os.path.realpath', side_effect=lambda value: str(value)), \
                patch('builtins.open', mock_open(read_data=self.MOUNTINFO)):
            return engine.filesystem_type(path)

    def test_longest_and_latest_mount_wins(self):
        """The deepest mount point wins, and a later overmount replaces an earlier one."""
        self.assertEqual(self.detect('/var/lib'), 'ext4')
        self.assertEqual(self.detect('/home/user'), 'tmpfs')
        self.assertEqual(self.detect('/home/user/net/state'), 'nfs4')
        self.assertEqual(self.detect('/home2'), 'ext4')

    def test_escaped_mount_points_are_decoded(self):
        """Octal escapes in mount points match the real path."""
        self.assertEqual(self.detect('/mnt/a b/state'), 'btrfs')

    def test_non_linux_platform_is_unknown(self):
        """Platforms without a trustworthy mount table report no filesystem type."""
        self.assertIsNone(self.detect('/home/user', platform='darwin'))

if __name__ == '__main__':
    unittest.main()

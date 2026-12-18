import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sqlite3

from engine import (Blocked, account_state, apply, canonical_state_path, digest,
                    managed_rows, pending, plan, pull, recover, state)

ACCOUNT = ('test-subject', 'fake-owner@gmail.com')
OTHER = ('wrong-subject', ACCOUNT[1])
VAULT = 'aa3db25c-1027-42d3-acd9-8d9242b0a314'
ITEM = '0a3db25c-1027-42d3-acd9-8d9242b0a314'


def rule(label='one', address='A+x@example.test'):
    return {'vault_id': VAULT, 'item_id': ITEM, 'address': address, 'sources': ['username'],
            'label': label, 'attestation': {
                'sub': ACCOUNT[0], 'email': ACCOUNT[1], 'condition': {'to': address},
                'route': 'route-v1', 'positive': 'positive', 'negative': 'negative', 'bcc': 'bcc'
            }}


class Fake:
    def __init__(self):
        self.rows = {}
        self.calls = []
        self.mode = None
        self.account = ACCOUNT

    def identity(self):
        return self.account

    def list_filters(self):
        return [{'id': k, **v} for k, v in self.rows.items()]

    def list_labels(self):
        return [{'id': 'Label_1', 'name': 'one', 'type': 'user'},
                {'id': 'Label_2', 'name': 'two', 'type': 'user'}]

    def get_filter(self, rid):
        return {'id': rid, **self.rows[rid]}

    def create_filter(self, payload, account):
        assert self.account == account
        self.calls.append('create')
        rid = 'made-' + str(len(self.calls))
        self.rows[rid] = copy.deepcopy(payload)
        if self.mode == 'lost-create':
            raise TimeoutError
        return {'id': rid, **payload}

    def delete_filter(self, rid, account):
        assert self.account == account
        self.calls.append('delete')
        if self.mode == 'surviving-delete':
            raise TimeoutError
        del self.rows[rid]
        if self.mode == 'lost-delete':
            raise TimeoutError


class Transactions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.api = Fake()
        with state(self.path, ACCOUNT, enroll=True):
            pass
        self.seq = 0

    def confirmed(self, conn, rules):
        return digest(plan(rules, 'route-v1', ACCOUNT, pull(self.api), managed_rows(conn)))

    def write(self, conn, rules, backup=None):
        self.seq += 1
        return apply(self.api, conn, ACCOUNT, rules, 'route-v1', self.confirmed(conn, rules),
                     backup or self.path / ('backup-' + str(self.seq)))

    def test_canonical_state_rejects_overrides_and_preserves_loss_hold(self):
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
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(conn.execute('PRAGMA synchronous').fetchone(), (3,))
            conn.execute('PRAGMA synchronous=FULL')
            with self.assertRaisesRegex(Blocked, 'STATE_DURABILITY'):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_replace_then_noop(self):
        with state(self.path, ACCOUNT) as conn:
            self.assertEqual(self.write(conn, [rule()]), 1)
            self.assertEqual(self.write(conn, [rule('two')]), 2)
            self.assertEqual(self.write(conn, [rule('two')]), 0)
            self.assertEqual(self.api.calls, ['create', 'create', 'delete'])
            self.assertEqual(len(managed_rows(conn)), 1)

    def test_identity_mismatch(self):
        with state(self.path, ACCOUNT) as conn:
            self.api.account = OTHER
            with self.assertRaisesRegex(Blocked, 'ACCOUNT_MISMATCH'):
                self.write(conn, [rule()])
            self.assertEqual(self.api.calls, [])

    def test_exact_digest_snapshot_change(self):
        with state(self.path, ACCOUNT) as conn:
            rules = [rule()]
            token = self.confirmed(conn, rules)
            self.api.rows['concurrent'] = {'unknown': True}
            with self.assertRaisesRegex(Blocked, 'PLAN_CHANGED'):
                apply(self.api, conn, ACCOUNT, rules, 'route-v1', token, self.path / 'backup')
            self.assertEqual(self.api.calls, [])

    def test_attestation_replay(self):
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
        self.api.rows['external'] = {'criteria': {'to': rule()['address']},
                                     'action': {'addLabelIds': ['Label_1']}}
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaisesRegex(Blocked, 'UNMANAGED_OR_DUPLICATE'):
                self.write(conn, [rule()])
            self.assertEqual(managed_rows(conn), {})
            self.assertEqual(self.api.calls, [])

    def test_backup_conflict_no_mutation(self):
        path = self.path / 'existing'
        path.symlink_to(self.path / 'not-created')
        with state(self.path, ACCOUNT) as conn:
            with self.assertRaises(OSError):
                self.write(conn, [rule()], path)
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_backup_fsync_failure(self):
        with state(self.path, ACCOUNT) as conn, patch('engine.os.fsync', side_effect=OSError):
            with self.assertRaises(OSError):
                self.write(conn, [rule()])
            self.assertEqual(self.api.calls, [])

    def test_before_intent_commit(self):
        with state(self.path, ACCOUNT) as conn:
            conn.execute("CREATE TRIGGER trap BEFORE INSERT ON history BEGIN SELECT RAISE(ABORT,'no'); END")
            with self.assertRaises(sqlite3.DatabaseError):
                self.write(conn, [rule()])
            self.assertIsNone(pending(conn))
            self.assertEqual(self.api.calls, [])

    def test_after_remote_success_before_manifest_commit(self):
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
        self.api.rows.update({str(i): {'unknown': True} for i in range(999)})
        with state(self.path, ACCOUNT) as conn:
            self.write(conn, [rule()])
            self.assertEqual(len(self.api.rows), 1000)
            with self.assertRaisesRegex(Blocked, 'FILTER_CAP'):
                self.write(conn, [rule('two')])
            self.assertEqual(self.api.calls, ['create'])


if __name__ == '__main__':
    unittest.main()

"""CLI privacy checks runnable with the standard library on Windows."""

from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import sync_filters
from test_sync_engine import FakeConnection, MemoryStore, OLD, NEW


@contextmanager
def isolated_sync_inputs():
    """Use empty settings and fail any unexpected attempt to invoke Bitwarden."""
    with patch.object(sync_filters, 'read_settings', return_value={}), patch.object(
            sync_filters, 'synchronized_items', side_effect=AssertionError('unexpected Bitwarden')) as synchronize:
        yield
        synchronize.assert_not_called()


def main(arguments):
    """Run the CLI without consulting working-directory settings or Bitwarden."""
    with isolated_sync_inputs():
        return sync_filters.main(arguments)


class CommandTests(unittest.TestCase):
    """Check that rejected arguments cannot echo sensitive values."""

    def test_journal_replacement_syncs_directory(self):
        """Sync directory entries after replacing the existing journal."""
        store = sync_filters.Store()
        calls = unittest.mock.Mock()
        with patch.object(store, 'read', return_value={'version': 1}), patch.object(
                sync_filters, 'publish_outputs') as publish, patch.object(
                sync_filters.os, 'replace') as replace, patch.object(
                sync_filters, 'sync_directory') as synchronize:
            calls.attach_mock(publish, 'publish')
            calls.attach_mock(replace, 'replace')
            calls.attach_mock(synchronize, 'synchronize')
            store.write({'version': 2})
        self.assertEqual([call[0] for call in calls.mock_calls], ['publish', 'replace', 'synchronize'])

    def test_unexpected_exception_is_redacted(self):
        """Replace unexpected runtime exception values with a fixed public error."""
        output, error = io.StringIO(), io.StringIO()
        with patch.object(sync_filters, 'normalize_domain', side_effect=RuntimeError('secret@example.com')), redirect_stdout(output), redirect_stderr(error):
            result = main(['plan', '--stdin', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report.txt'])
        self.assertEqual(result, 2)
        self.assertEqual(error.getvalue(), 'INTERNAL_ERROR\n')
        self.assertEqual(output.getvalue(), '')

    def test_invalid_arguments_are_redacted(self):
        """Contain argparse details containing a synthetic private address."""
        output, error = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            result = main(['secret@example.com'])
        self.assertEqual(result, 2)
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(error.getvalue(), 'INVALID_ARGUMENTS\n')

    def test_success_output_privacy(self):
        """Keep synthetic addresses, item names, labels, and conditions in reports only."""
        connection, store = FakeConnection(), MemoryStore()
        connection.primary_address = lambda: 'owner@example.com'
        output, error = io.StringIO(), io.StringIO()
        with patch.object(sync_filters, 'locked', return_value=nullcontext()), patch.object(
                sync_filters, 'authorized', return_value=nullcontext(connection)), patch.object(
                sync_filters, 'Store', return_value=store), patch.object(store, 'read', return_value=None, create=True), patch.object(
                sync_filters, 'read_stream_bounded', return_value=b'[]'), patch.object(
                sync_filters, 'publish_outputs') as publish, redirect_stdout(output), redirect_stderr(error):
            result = main(['plan', '--stdin', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report-01.txt'])
        self.assertEqual(result, 0)
        self.assertEqual(publish.call_count, 1)
        for private in ('owner@example.com', 'Invented', 'a@example.com', 'client.json'):
            self.assertNotIn(private, output.getvalue() + error.getvalue())

    def test_missing_list_entry_uses_get(self):
        """Recover a journaled new ID that is readable by ID but absent from listing."""
        connection, store = FakeConnection([OLD]), MemoryStore()
        connection.primary_address = lambda: 'owner@example.com'
        store.journal = {'account': 'owner@example.com', 'before_ids': ['old'], 'old': OLD,
                         'expected': NEW, 'requested_at': 0, 'kind': 'replace', 'new_id': 'new'}
        output, error = io.StringIO(), io.StringIO()
        with patch.object(sync_filters, 'locked', return_value=nullcontext()), patch.object(
                sync_filters, 'authorized', return_value=nullcontext(connection)), patch.object(
                sync_filters, 'Store', return_value=store), patch.object(store, 'read', return_value=store.journal, create=True), patch.object(
                sync_filters, 'read_stream_bounded', return_value=b'[]'), patch.object(
                sync_filters, 'publish_outputs') as publish, patch.object(
                connection, 'get_filter', return_value=NEW) as get_filter, redirect_stdout(output), redirect_stderr(error):
            self.assertEqual(main(['plan', '--stdin', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report-02.txt']), 1)
        get_filter.assert_called_once_with('new')
        report = sync_filters.parse_json(publish.call_args.args[0][0][1])
        self.assertEqual(report['plan']['operations'][0]['kind'], 'delete_old')
        self.assertEqual(connection.writes, [])

    @unittest.skipUnless(sys.platform == 'linux', 'Linux filesystem and flock required')
    def test_private_store_and_lock(self):
        """Reject a second lock and persist a private journal through atomic replacement."""
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chmod(directory, 0o700)
            os.chdir(directory)
            try:
                with sync_filters.locked():
                    with self.assertRaisesRegex(sync_filters.InputError, '^LOCKED$'):
                        with sync_filters.locked():
                            self.fail('Unexpected second lock')
                    store = sync_filters.Store()
                    store.write({'version': 1})
                    store.write({'version': 2})
                    self.assertEqual(store.read(), {'version': 2})
                    self.assertEqual(Path(sync_filters.JOURNAL).stat().st_mode & 0o777, 0o600)
                    store.clear()
                    self.assertIsNone(store.read())
            finally:
                os.chdir(previous)


class CacheCommandTests(unittest.TestCase):
    """Verify logout isolation and token failure propagation through pending operations."""

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux cache file permissions and descriptors')
    def test_cache_client_and_report_collisions_stop_before_authorization(self):
        """Reject CLI cache collisions before authorization while preserving both files."""
        from test_gmail_api import TokenCacheTests
        from unittest.mock import Mock
        import json
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                payload = json.dumps(TokenCacheTests().record()).encode('utf-8')
                for name in ('client.json', 'report.txt'):
                    Path(name).write_bytes(payload)
                    Path(name).chmod(0o600)
                for cache_name in ('client.json', 'report.txt'):
                    output, error = io.StringIO(), io.StringIO()
                    store = Mock()
                    store.read.return_value = None
                    with self.subTest(cache_name=cache_name), patch.object(sync_filters, 'locked', return_value=nullcontext()), patch.object(
                            sync_filters, 'Store', return_value=store), patch.object(
                            sync_filters, 'read_stream_bounded', return_value=b'[]'), patch.object(
                            sync_filters, 'authorized', side_effect=AssertionError('authorization reached')) as authorize, patch.object(
                            sync_filters, 'publish_outputs') as publish, redirect_stdout(output), redirect_stderr(error):
                        result = main(['plan', '--stdin', '--domain', 'example.com', '--client-secret', 'client.json',
                                       '--report', 'report.txt', '--token-cache', cache_name])
                    self.assertEqual(result, 2)
                    self.assertEqual(error.getvalue(), 'UNSAFE_TOKEN_CACHE\n')
                    self.assertEqual(output.getvalue(), '')
                    authorize.assert_not_called()
                    publish.assert_not_called()
                    for name in ('client.json', 'report.txt'):
                        self.assertEqual(Path(name).read_bytes(), payload)
            finally:
                os.chdir(previous)

    def test_logout_bypasses_sync_inputs(self):
        """Handle logout before required arguments, stdin, report, domain and lock."""
        with patch.object(sync_filters, 'require_supported_platform'), patch.object(
                sync_filters, 'logout', return_value=0) as logout, patch.object(
                sync_filters, 'locked') as locked, patch.object(sync_filters, 'read_stream_bounded') as read, patch.object(
                sync_filters, 'normalize_domain') as normalize, patch.object(sync_filters, 'publish_outputs') as publish:
            self.assertEqual(main(['logout', '--token-cache', 'synthetic']), 0)
        logout.assert_called_once_with('synthetic')
        for unused in (locked, read, normalize, publish):
            unused.assert_not_called()

    def test_401_preserves_journal_at_mutation_phases(self):
        """Use real transport errors through create, verification, deletion and recovery."""
        from gmail_api import Connection
        from unittest.mock import Mock
        from test_sync_engine import candidate, ignore_progress
        from sync_engine import apply_plan
        for phase in ('create_filter', 'delete_filter', 'verify', 'recovery'):
            connection, store = FakeConnection(), MemoryStore()
            planned = candidate(connection)
            if phase == 'recovery':
                store.journal = {'account': 'owner@example.com', 'before_ids': ['old'], 'old': OLD,
                                 'expected': NEW, 'requested_at': 0, 'kind': 'replace', 'new_id': 'new'}
                connection.filters.append(NEW)
                planned = candidate(connection, journal=store.journal)
            session = Mock()
            session.request.return_value.status_code = 401
            rejected = Connection(session)
            if phase in ('verify', 'recovery'):
                original = connection.get_filter
                def read(identifier):
                    """Reject new-filter verification using the real transport conversion."""
                    if identifier in ('created', 'new'):
                        return rejected.get_filter(identifier)
                    return original(identifier)
                connection.get_filter = read
            else:
                setattr(connection, phase, getattr(rejected, phase))
            with self.subTest(phase=phase), self.assertRaisesRegex(sync_filters.InputError, '^TOKEN_REJECTED$'):
                apply_plan(connection, planned, planned['confirmation'], store, ignore_progress)
            self.assertIsNotNone(store.journal)
            self.assertIn(OLD, connection.filters)

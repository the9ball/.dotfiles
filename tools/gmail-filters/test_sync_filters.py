"""CLI privacy checks runnable with the standard library on Windows."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import sync_filters
from sync_filters import main
from test_sync_engine import FakeConnection, MemoryStore, OLD, NEW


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
            result = main(['plan', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report.txt'])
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
            result = main(['plan', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report-01.txt'])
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
            self.assertEqual(main(['plan', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report-02.txt']), 1)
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

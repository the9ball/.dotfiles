"""Synthetic checks for planner verification and CLI status preservation."""

from contextlib import nullcontext, redirect_stdout, redirect_stderr
from copy import deepcopy
import io
import logging
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

import gmail_api
import sync_engine
import sync_filters
from safe_io import InputError
from test_sync_engine import FakeConnection, MemoryStore, OLD, candidate
from test_sync_filters import isolated_sync_inputs


class SliceCorrections(unittest.TestCase):
    """Exercise independent checks through the API planner and CLI boundaries."""

    def test_verification_receives_exact_planner_inputs(self):
        """Verify converted entries and only safe records before operation conversion."""
        connection = FakeConnection([OLD])
        with patch.object(sync_engine, 'plan', wraps=sync_engine.plan) as planner, patch.object(
                sync_engine, 'check_plan', wraps=sync_engine.check_plan) as check:
            candidate(connection)
        before, collected, domain = planner.call_args.args
        check.assert_called_once()
        self.assertEqual(check.call_args.args[0], before)
        self.assertEqual(check.call_args.args[3:], (collected, domain))

    def test_corrupt_planner_output_stops_all_operations(self):
        """Reject planner action loss through the real independent verifier."""
        connection = FakeConnection([OLD])
        original = sync_engine.plan

        def corrupt(before, collected, domain):
            """Alter an action after otherwise legitimate recipient planning."""
            after, decisions = original(before, collected, domain)
            after = deepcopy(after)
            after[0]['properties']['label'] = 'Unexpected'
            return after, decisions

        with patch.object(sync_engine, 'plan', side_effect=corrupt):
            with self.assertRaisesRegex(InputError, '^SELF_CHECK_FAILED$'):
                candidate(connection)
        self.assertEqual(connection.writes, [])

    def test_apply_exit_codes(self):
        """Preserve candidate failures after successful independent operations."""
        cases = [('PLANNED', 'APPLIED', 0), ('RECOVERY', 'RECOVERED', 0),
                 ('DUPLICATE', 'APPLIED', 1), ('PLANNED', 'PLAN_CHANGED', 1),
                 ('WAIT_RETRY', 'WAIT_RETRY', 1), ('PLANNED', 'MISMATCH', 1),
                 ('LIMIT_EXCEEDED', 'LIMIT_EXCEEDED', 1),
                 ('PLANNED', InputError('API_ERROR'), 2)]
        for status, result, expected in cases:
            with self.subTest(status=status, result=str(result)):
                connection, store = FakeConnection([OLD]), MemoryStore()
                connection.primary_address = Mock(return_value='owner@example.com')
                planned = candidate(connection)
                planned['status'] = status
                self.assertTrue(planned['operations'])
                with isolated_sync_inputs(), patch.object(sync_filters, 'locked', return_value=nullcontext()), patch.object(
                        sync_filters, 'authorized', return_value=nullcontext(connection)), patch.object(
                        sync_filters, 'Store', return_value=store), patch.object(
                        store, 'read', return_value=None, create=True), patch.object(
                        sync_filters, 'read_stream_bounded', return_value=b'[]'), patch.object(
                        sync_filters, 'read_vault', return_value=({}, 0)), patch.object(
                        sync_filters, 'build_plan', return_value=planned), patch.object(
                        sync_filters, 'publish_outputs'), patch.object(
                        sync_filters, 'apply_plan', side_effect=result if isinstance(result, Exception) else None,
                        return_value=result) as apply, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(sync_filters.main(['apply', '--stdin', '--domain', 'example.com',
                        '--client-secret', 'client.json', '--report', 'report.txt',
                        '--confirm', planned['confirmation']]), expected)
                apply.assert_called_once()

    def test_duplicate_decision_and_exit(self):
        """Report duplicate-blocked labels distinctly and keep unrelated work available."""
        connection = FakeConnection([OLD, deepcopy(OLD) | {'id': 'duplicate'}])
        planned = candidate(connection, {'b@example.com': [('Synthetic', 'Invented')],
                                         'c@example.com': [('Other', 'Other')]})
        self.assertEqual(planned['status'], 'DUPLICATE')
        self.assertIn('DUPLICATE', [row[2] for row in planned['decisions']])
        self.assertTrue(planned['operations'])

    def test_authorization_body_exceptions_propagate(self):
        """Keep body exception identity while revoking and restoring logging."""
        flow_module = ModuleType('google_auth_oauthlib.flow')
        transport_module = ModuleType('google.auth.transport.requests')
        requests_module = ModuleType('requests')
        flow_module.InstalledAppFlow = Mock()
        transport_module.AuthorizedSession = Mock()
        requests_module.post = Mock()
        credentials = flow_module.InstalledAppFlow.from_client_config.return_value.run_local_server.return_value
        credentials.granted_scopes = gmail_api.SCOPES
        credentials_module = ModuleType('google.oauth2.credentials')
        credentials_module.Credentials = Mock(return_value=credentials)
        exceptions_module = ModuleType('google.auth.exceptions')
        exceptions_module.RefreshError = ValueError
        previous = logging.root.manager.disable
        failure = RuntimeError('synthetic-body-failure')
        with patch.dict(sys.modules, {'google_auth_oauthlib.flow': flow_module,
                'google.auth.transport.requests': transport_module, 'requests': requests_module,
                'google.oauth2.credentials': credentials_module, 'google.auth.exceptions': exceptions_module}), patch.object(
                gmail_api, 'client_configuration', return_value={'installed': {}}):
            with self.assertRaises(RuntimeError) as raised:
                with gmail_api.authorized('client.json'):
                    raise failure
        self.assertIs(raised.exception, failure)
        requests_module.post.assert_called_once()
        transport_module.AuthorizedSession.return_value.close.assert_called_once()
        self.assertEqual(logging.root.manager.disable, previous)

"""Injected REST-session tests without importing Google packages."""

from contextlib import redirect_stdout, redirect_stderr
import io
import sys
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
import gmail_api
from gmail_api import BASE, Connection
from safe_io import InputError


class TransportTests(unittest.TestCase):
    """Verify endpoint construction and redacted transport failures."""

    def test_redirect_is_not_success(self):
        """Reject the first non-success HTTP status without exposing its body."""
        session = Mock()
        session.request.return_value.status_code = 300
        session.request.return_value.json.return_value = {}
        with self.assertRaisesRegex(InputError, '^API_ERROR$'):
            Connection(session).list_filters()

    def test_missing_filter_result_without_unexpected_error(self):
        """Return None for missing filters rather than surfacing a transport error."""
        session = Mock()
        session.request.return_value.status_code = 404
        try:
            result = Connection(session).get_filter('missing')
        except InputError:
            self.fail('Missing filter raised a transport error')
        self.assertIsNone(result)

    def test_primary_identity(self):
        """Read exactly one primary alias through the settings endpoint."""
        session = Mock()
        session.request.return_value.status_code = 200
        session.request.return_value.json.return_value = {'sendAs': [{'isPrimary': True, 'sendAsEmail': 'owner@example.com'}]}
        self.assertEqual(Connection(session).primary_address(), 'owner@example.com')
        self.assertEqual(session.request.call_args.args, ('GET', BASE + 'settings/sendAs'))

    def test_error_redaction(self):
        """Suppress response values and session exceptions."""
        session = Mock()
        session.request.side_effect = ValueError('secret@example.com')
        with self.assertRaisesRegex(InputError, '^API_ERROR$'):
            Connection(session).list_filters()

    def test_missing_filter(self):
        """Distinguish a vanished filter from all other HTTP failures."""
        session = Mock()
        session.request.return_value.status_code = 404
        self.assertIsNone(Connection(session).get_filter('synthetic/id'))
        self.assertTrue(session.request.call_args.args[1].endswith('synthetic%2Fid'))

    def test_oauth_invocation_and_revocation(self):
        """Request PKCE and bounded loopback authorization without installing libraries."""
        flow_module = ModuleType('google_auth_oauthlib.flow')
        transport_module = ModuleType('google.auth.transport.requests')
        requests_module = ModuleType('requests')
        flow_module.InstalledAppFlow = Mock()
        flow = flow_module.InstalledAppFlow.from_client_config.return_value
        credentials = flow.run_local_server.return_value
        credentials.token = 'synthetic-secret-token'
        transport_module.AuthorizedSession = Mock()
        requests_module.post = Mock()
        output, error = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, {'google_auth_oauthlib.flow': flow_module,
                                     'google.auth.transport.requests': transport_module,
                                     'requests': requests_module}), patch.object(
                gmail_api, 'client_configuration', return_value={'installed': {}}), redirect_stdout(output), redirect_stderr(error):
            with gmail_api.authorized('synthetic-client.json'):
                pass
        self.assertTrue(flow_module.InstalledAppFlow.from_client_config.call_args.kwargs['autogenerate_code_verifier'])
        options = flow.run_local_server.call_args.kwargs
        self.assertEqual((options['host'], options['port'], options['timeout_seconds']), ('127.0.0.1', 0, 180))
        self.assertFalse(options['open_browser'])
        self.assertEqual(transport_module.AuthorizedSession.call_args.kwargs['max_refresh_attempts'], 0)
        self.assertEqual(requests_module.post.call_args.kwargs['data'], {'token': credentials.token})
        self.assertNotIn(credentials.token, output.getvalue() + error.getvalue())

"""Injected REST-session tests without importing Google packages."""

from contextlib import contextmanager, redirect_stdout, redirect_stderr
import io
import os
import json
import tempfile
from pathlib import Path
from datetime import datetime, timedelta, timezone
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
        credentials.granted_scopes = gmail_api.SCOPES
        credentials.expiry = datetime.now(timezone.utc) + timedelta(hours=1)
        credentials_module = ModuleType('google.oauth2.credentials')
        credentials_module.Credentials = Mock(return_value=credentials)
        exceptions_module = ModuleType('google.auth.exceptions')
        exceptions_module.RefreshError = RuntimeError
        transport_module.AuthorizedSession = Mock()
        requests_module.post = Mock()
        output, error = io.StringIO(), io.StringIO()
        with patch.dict(sys.modules, {'google_auth_oauthlib.flow': flow_module,
                                     'google.auth.transport.requests': transport_module,
                                     'requests': requests_module,
                                     'google.oauth2.credentials': credentials_module,
                                     'google.auth.exceptions': exceptions_module}), patch.object(
                gmail_api, 'client_configuration', return_value={'installed': {}}), redirect_stdout(output), redirect_stderr(error):
            with gmail_api.authorized('synthetic-client.json'):
                pass
        self.assertTrue(flow_module.InstalledAppFlow.from_client_config.call_args.kwargs['autogenerate_code_verifier'])
        options = flow.run_local_server.call_args.kwargs
        self.assertEqual((options['host'], options['port'], options['timeout_seconds']), ('127.0.0.1', 0, 180))
        self.assertFalse(options['open_browser'])
        self.assertEqual(options.get('access_type'), 'online')
        self.assertEqual(transport_module.AuthorizedSession.call_args.kwargs['max_refresh_attempts'], 0)
        self.assertEqual(requests_module.post.call_args.kwargs['data'], {'token': credentials.token})
        self.assertNotIn(credentials.token, output.getvalue() + error.getvalue())

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux open flags')
    def test_missing_client_file_has_fixed_code(self):
        """Report a missing client file with its own code instead of an unexpected exception."""
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(InputError, '^CLIENT_NOT_FOUND$'):
                gmail_api.client_configuration(os.path.join(directory, 'missing.json'))

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux open flags')
    def test_unopenable_client_file_is_unsafe(self):
        """Map other open failures, such as a denied read, to the unsafe-client code."""
        with patch.object(gmail_api.os, 'open', side_effect=PermissionError('private path')):
            with self.assertRaisesRegex(InputError, '^UNSAFE_CLIENT$'):
                gmail_api.client_configuration('client.json')

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux open flags')
    def test_unreadable_client_directory_is_unsafe(self):
        """Map a denied parent-directory open after a successful file open to the unsafe-client code."""
        real_open = os.open

        def deny_directory(path, flags, *arguments, **options):
            """Refuse only the parent-directory open and delegate every other open."""
            if flags & os.O_DIRECTORY:
                raise PermissionError('private directory')
            return real_open(path, flags, *arguments, **options)

        with tempfile.TemporaryDirectory() as directory:
            client = Path(directory) / 'client.json'
            client.write_text('{}')
            client.chmod(0o600)
            with patch.object(gmail_api.os, 'open', side_effect=deny_directory):
                with self.assertRaisesRegex(InputError, '^UNSAFE_CLIENT$'):
                    gmail_api.client_configuration(str(client))

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux open flags')
    def test_non_object_client_json_is_invalid(self):
        """Reject valid JSON whose root or installed section is not an object without an unexpected exception."""
        for content in ('[]', 'null', '"text"', '{"installed": null}', '{"installed": []}'):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                client = Path(directory) / 'client.json'
                client.write_text(content)
                client.chmod(0o600)
                with self.assertRaisesRegex(InputError, '^INVALID_CLIENT$'):
                    gmail_api.client_configuration(str(client))


class TokenCacheTests(unittest.TestCase):
    """Exercise synthetic cache data without Google packages or network calls."""

    def record(self):
        """Return a fresh synthetic access-only cache record."""
        return {'token': 'synthetic-token', 'expiry': (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
                'client_id': 'synthetic-client', 'scopes': list(gmail_api.SCOPES)}

    def test_windows_mount_parent_rejected_before_open(self):
        """Reject resolved Windows mount parents before opening any filesystem path."""
        for parent in ('/mnt/c', '/mnt/c/synthetic'):
            with self.subTest(parent=parent), patch.object(gmail_api.os.path, 'realpath', return_value=parent), patch.object(
                    gmail_api.os, 'O_DIRECTORY', 0, create=True), patch.object(
                    gmail_api.os, 'open', side_effect=OSError('synthetic')) as open_file:
                with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                    with gmail_api.token_cache('synthetic-parent/cache.json'):
                        self.fail('Windows mount accepted')
                open_file.assert_not_called()

    def test_schema_rejections(self):
        """Reject extra keys, malformed UTC dates, and non-array scopes."""
        for changes in ({'refresh_token': 'synthetic'}, {'expiry': 'invalid'}, {'expiry': '2026-01-01T00:00:00'},
                        {'scopes': 'scope'}, {'token': ''}, {'client_id': 3}):
            with self.subTest(changes=changes), self.assertRaisesRegex(InputError, '^INVALID_TOKEN_CACHE$'):
                gmail_api.token_record(self.record() | changes)

    def test_401_survives_error_conversion(self):
        """Preserve rejection codes for reads, writes, deletes, and missing checks."""
        for method in ('GET', 'POST', 'DELETE'):
            session = Mock()
            session.request.return_value.status_code = 401
            with self.subTest(method=method), self.assertRaisesRegex(InputError, '^TOKEN_REJECTED$'):
                Connection(session).request(method, 'settings/filters', missing=True)
            self.assertEqual(session.request.call_count, 1)

    def test_refresh_failure(self):
        """Map injected refresh failures without retaining exception text."""
        session = Mock()
        session.request.side_effect = RuntimeError('synthetic-token')
        with self.assertRaisesRegex(InputError, '^TOKEN_EXPIRED$'):
            Connection(session, RuntimeError).list_filters()

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux directory descriptors')
    def test_atomic_round_trip_and_logout(self):
        """Save private access-only data and revoke and delete it through logout."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            with gmail_api.token_cache(str(path)) as cache:
                gmail_api.save_token(cache, self.record())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(set(json.loads(path.read_text())), {'token', 'expiry', 'client_id', 'scopes'})
            with patch.object(gmail_api, 'revoke_token', return_value=True) as revoke, redirect_stdout(io.StringIO()):
                self.assertEqual(gmail_api.logout(str(path)), 0)
            revoke.assert_called_once_with('synthetic-token')
            self.assertFalse(path.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux permissions and nofollow')
    def test_unsafe_and_invalid_files_remain(self):
        """Reject unsafe modes, symlinks, and malformed records without removal."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            path.write_text('invalid')
            path.chmod(0o644)
            with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                with gmail_api.token_cache(str(path)):
                    self.fail('unsafe mode accepted')
            path.chmod(0o600)
            with self.assertRaisesRegex(InputError, '^INVALID_TOKEN_CACHE$'):
                with gmail_api.token_cache(str(path)):
                    self.fail('invalid data accepted')
            alias = Path(directory) / 'alias'
            alias.symlink_to(path)
            with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                with gmail_api.token_cache(str(alias)):
                    self.fail('symlink accepted')
            self.assertTrue(path.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux directory descriptors')
    def test_write_failure_preserves_old_cache(self):
        """Remove temporary files and preserve the original before replacement fails."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            with gmail_api.token_cache(str(path)) as cache:
                gmail_api.save_token(cache, self.record())
                before = path.read_bytes()
                with patch.object(gmail_api.os, 'replace', side_effect=OSError('synthetic')):
                    with self.assertRaisesRegex(InputError, '^TOKEN_CACHE_WRITE_FAILED$'):
                        gmail_api.save_token(cache, self.record())
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(list(Path(directory).iterdir()), [path])

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux inode identities')
    def test_replacement_is_not_removed(self):
        """Preserve a cache replaced by another invocation."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache.json'
            with gmail_api.token_cache(str(path)) as cache:
                gmail_api.save_token(cache, self.record())
                other = Path(directory) / 'other'
                other.write_text('{}')
                os.replace(other, path)
                self.assertFalse(gmail_api.remove_token(cache))
                self.assertTrue(path.exists())

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux inode identities')
    def test_client_hardlink_collision(self):
        """Refuse a cache alias of the client file before interpreting its data."""
        with tempfile.TemporaryDirectory() as directory:
            client = Path(directory) / 'client.json'
            client.write_text('{}')
            client.chmod(0o600)
            path = Path(directory) / 'cache.json'
            os.link(client, path)
            with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                with gmail_api.token_cache(str(path), (str(client),)):
                    self.fail('client alias accepted')

    def test_logout_outcomes(self):
        """Emit only fixed logout results, including revocation and removal failures."""
        from contextlib import nullcontext
        for record, removed, revoked, expected in ((None, True, True, 'NO_TOKEN_CACHE'),
                (self.record(), True, False, 'LOGGED_OUT'), (self.record(), False, True, 'TOKEN_CACHE_NOT_REMOVED')):
            output = io.StringIO()
            with patch.object(gmail_api, 'token_cache', return_value=nullcontext({'record': record})), patch.object(
                    gmail_api, 'remove_token', return_value=removed), patch.object(
                    gmail_api, 'revoke_token', return_value=revoked), redirect_stdout(output):
                if removed:
                    self.assertEqual(gmail_api.logout('synthetic'), 0)
                    self.assertIn(expected, output.getvalue())
                    if record and not revoked:
                        self.assertIn('REVOKE_FAILED', output.getvalue())
                else:
                    with self.assertRaisesRegex(InputError, '^TOKEN_CACHE_NOT_REMOVED$'):
                        gmail_api.logout('synthetic')
                    self.assertNotIn('LOGGED_OUT', output.getvalue())


class CachedAuthorizationTests(unittest.TestCase):
    """Verify authorization and access-only credential lifecycle with injected modules."""

    @contextmanager
    def oauth(self, granted=None):
        """Inject OAuth, credential construction and transport without installed libraries."""
        from types import SimpleNamespace
        flow_module = ModuleType('google_auth_oauthlib.flow')
        transport = ModuleType('google.auth.transport.requests')
        credentials_module = ModuleType('google.oauth2.credentials')
        exceptions = ModuleType('google.auth.exceptions')
        exceptions.RefreshError = RuntimeError
        fresh = SimpleNamespace(token='synthetic-token', refresh_token='never-save',
                                expiry=datetime.now(timezone.utc) + timedelta(hours=1),
                                granted_scopes=list(gmail_api.SCOPES) if granted is None else granted)
        flow_module.InstalledAppFlow = Mock()
        flow = flow_module.InstalledAppFlow.from_client_config.return_value
        flow.run_local_server.return_value = fresh
        credentials_module.Credentials = Mock(return_value=fresh)
        transport.AuthorizedSession = Mock()
        with patch.dict(sys.modules, {'google_auth_oauthlib.flow': flow_module,
                'google.auth.transport.requests': transport, 'google.oauth2.credentials': credentials_module,
                'google.auth.exceptions': exceptions}), patch.object(gmail_api, 'client_configuration',
                return_value={'installed': {'client_id': 'synthetic-client'}}), patch.object(
                gmail_api, 'revoke_token', return_value=True) as revoke:
            yield flow, credentials_module.Credentials, fresh, transport.AuthorizedSession, revoke

    def test_fresh_session_uses_reconstructed_access_only_credentials(self):
        """Build fresh sessions from access-only credentials with or without caching."""
        for cache in (None, {'record': None}):
            with self.subTest(cached=cache is not None), self.oauth() as (flow, constructor, fresh, session, revoke), patch.object(
                    gmail_api, 'save_token'):
                fresh.token_uri = 'https://synthetic.invalid/token'
                fresh.client_id = 'synthetic-client'
                fresh.client_secret = 'synthetic-secret'
                access_only = Mock()
                constructor.return_value = access_only
                with gmail_api.authorized('synthetic-client', cache):
                    pass
                constructor.assert_called_once_with(token=fresh.token, scopes=list(fresh.granted_scopes), expiry=fresh.expiry)
                session.assert_called_once_with(access_only, max_refresh_attempts=0)
                self.assertIsNot(session.call_args.args[0], fresh)
                self.assertEqual(flow.run_local_server.call_args.kwargs.get('access_type'), 'online')

    def test_first_save_then_reuse(self):
        """Save actual granted scopes once, then reuse access-only credentials without OAuth."""
        cache = {'record': None}
        def save(cache, record):
            """Capture the cache record exactly as the authorization code supplies it."""
            cache['record'] = record
        with self.oauth(gmail_api.SCOPES + ['extra-synthetic-scope']) as (flow, constructor, fresh, session, revoke), patch.object(
                gmail_api, 'save_token', side_effect=save):
            with gmail_api.authorized('synthetic-client', cache):
                pass
            self.assertEqual(set(cache['record']), {'token', 'expiry', 'client_id', 'scopes'})
            self.assertEqual(cache['record']['scopes'], fresh.granted_scopes)
            with gmail_api.authorized('synthetic-client', cache):
                pass
            self.assertEqual(flow.run_local_server.call_count, 1)
            self.assertEqual(flow.run_local_server.call_args.kwargs.get('access_type'), 'online')
            self.assertFalse({'refresh_token', 'token_uri', 'client_secret'} & constructor.call_args.kwargs.keys())
            revoke.assert_not_called()

    def test_cache_misses_authorize(self):
        """Authorize again for expiry, low margin, client mismatch and missing scopes."""
        for changes in ({'expiry': (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()},
                        {'expiry': (datetime.now(timezone.utc) + timedelta(minutes=9)).isoformat()},
                        {'client_id': 'other-client'}, {'scopes': []}):
            record = TokenCacheTests().record() | changes
            with self.subTest(changes=changes), self.oauth() as (flow, constructor, fresh, session, revoke), patch.object(
                    gmail_api, 'save_token') as save:
                with gmail_api.authorized('synthetic-client', {'record': record}):
                    pass
                flow.run_local_server.assert_called_once()
                save.assert_called_once()

    def test_scope_change_warning_is_revoked(self):
        """Revoke the token attached by oauthlib without exposing, saving or using it."""
        for cache in (None, {'record': None}):
            with self.subTest(cached=cache is not None), self.oauth() as (
                    flow, constructor, fresh, session, revoke), patch.object(gmail_api, 'save_token') as save:
                warning = Warning('Scope has changed')
                warning.token = {'access_token': 'rejected-token', 'scope': []}
                flow.run_local_server.side_effect = warning
                output = io.StringIO()
                with redirect_stdout(output), redirect_stderr(output):
                    with self.assertRaisesRegex(InputError, '^AUTHORIZATION_FAILED$') as raised:
                        with gmail_api.authorized('synthetic-client', cache):
                            self.fail('partial consent used')
                self.assertTrue(raised.exception.__suppress_context__)
                self.assertNotIn('rejected-token', output.getvalue())
                revoke.assert_called_once_with('rejected-token')
                save.assert_not_called()
                session.assert_not_called()

    def test_warning_without_usable_token(self):
        """Fail with the fixed code and send no revocation when no access token is attached."""
        for token in (None, 'text', {}, {'access_token': ''}, {'access_token': 7}):
            with self.subTest(token=token), self.oauth() as (flow, constructor, fresh, session, revoke):
                warning = Warning('Scope has changed')
                if token is not None:
                    warning.token = token
                flow.run_local_server.side_effect = warning
                with self.assertRaisesRegex(InputError, '^AUTHORIZATION_FAILED$'):
                    with gmail_api.authorized('synthetic-client'):
                        self.fail('partial consent used')
                revoke.assert_not_called()

    def test_partial_consent_is_revoked(self):
        """Reject partial consent with and without caching before use or persistence."""
        for cache in (None, {'record': None}):
            with self.oauth([]) as (flow, constructor, fresh, session, revoke), patch.object(gmail_api, 'save_token') as save:
                with self.assertRaisesRegex(InputError, '^AUTHORIZATION_FAILED$'):
                    with gmail_api.authorized('synthetic-client', cache):
                        self.fail('partial consent used')
                revoke.assert_called_once_with('synthetic-token')
                save.assert_not_called()
                session.assert_not_called()

    def test_failed_save_revokes(self):
        """Revoke newly authorized access after cache persistence fails."""
        with self.oauth() as (flow, constructor, fresh, session, revoke), patch.object(
                gmail_api, 'save_token', side_effect=InputError('TOKEN_CACHE_WRITE_FAILED')):
            with self.assertRaisesRegex(InputError, '^TOKEN_CACHE_WRITE_FAILED$'):
                with gmail_api.authorized('synthetic-client', {'record': None}):
                    self.fail('unsaved token used')
            revoke.assert_called_once_with('synthetic-token')
            session.assert_not_called()

    def test_rejection_removes_fresh_and_reused_cache(self):
        """Remove either invocation-owned cache after 401 without exposing values."""
        for record in (None, TokenCacheTests().record()):
            output = io.StringIO()
            with self.oauth() as (flow, constructor, fresh, session, revoke), patch.object(
                    gmail_api, 'save_token'), patch.object(gmail_api, 'remove_token', return_value=False) as remove, redirect_stderr(output):
                session.return_value.request.return_value.status_code = 401
                with self.assertRaisesRegex(InputError, '^TOKEN_REJECTED$'):
                    with gmail_api.authorized('synthetic-client', {'record': record}) as connection:
                        connection.list_filters()
                remove.assert_called_once()
                revoke.assert_not_called()
            self.assertEqual(output.getvalue(), 'TOKEN_CACHE_NOT_REMOVED\n')

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux filesystem safety checks')
    def test_linux_path_matrix(self):
        """Refuse unsafe parents and reserved names including hardlink aliases."""
        previous = os.getcwd()
        with tempfile.TemporaryDirectory() as directory:
            os.chdir(directory)
            try:
                for name in ('gmail-filters-journal.json', 'gmail-filters.lock',
                             'gmail-filters-journal-synthetic.json', 'gmail-filters-backup-synthetic.json',
                             '.report.txt.synthetic.tmp'):
                    with self.subTest(name=name), self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                        with gmail_api.token_cache(name):
                            self.fail('reserved name accepted')
                    target = Path(name)
                    target.write_text('{}')
                    target.chmod(0o600)
                    alias = Path('alias')
                    os.link(target, alias)
                    with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                        with gmail_api.token_cache(str(alias)):
                            self.fail('reserved alias accepted')
                    alias.unlink()
                Path('report.txt').write_text('{}')
                Path('report.txt').chmod(0o600)
                os.link('report.txt', 'alias')
                with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                    with gmail_api.token_cache('alias', ('report.txt',)):
                        self.fail('report alias accepted')
                os.chmod(directory, 0o722)
                with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                    with gmail_api.token_cache('cache'):
                        self.fail('writable parent accepted')
                os.chmod(directory, 0o700)
                with patch.object(gmail_api.os.path, 'realpath', return_value='/mnt/c/synthetic'):
                    with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                        with gmail_api.token_cache('cache'):
                            self.fail('Windows mount accepted')
            finally:
                os.chmod(directory, 0o700)
                os.chdir(previous)

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux directory fsync')
    def test_oversize_and_directory_sync_failure(self):
        """Reject valid-prefix oversized data and retain a complete post-replace cache."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'cache'
            path.write_text(json.dumps(TokenCacheTests().record()) + ' ' * 65537 + 'invalid')
            path.chmod(0o600)
            with self.assertRaisesRegex(InputError, '^INVALID_TOKEN_CACHE$'):
                with gmail_api.token_cache(str(path)):
                    self.fail('oversize document accepted')
            path.unlink()
            with gmail_api.token_cache(str(path)) as cache:
                with patch.object(gmail_api.os, 'fsync', side_effect=[None, OSError('synthetic')]):
                    with self.assertRaisesRegex(InputError, '^TOKEN_CACHE_WRITE_FAILED$'):
                        gmail_api.save_token(cache, TokenCacheTests().record())
                self.assertEqual(set(json.loads(path.read_text())), {'token', 'expiry', 'client_id', 'scopes'})
                self.assertEqual(list(Path(directory).iterdir()), [path])

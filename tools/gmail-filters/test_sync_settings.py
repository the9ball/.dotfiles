"""Exercise settings, stdin selection and reserved paths with synthetic data."""

from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import gmail_api
import sync_filters
import test_gmail_api
from safe_io import InputError
from sync_settings import SETTINGS_LIMIT, SETTINGS_NAME, read_settings
from test_sync_engine import FakeConnection
from test_sync_filters import isolated_sync_inputs


class SettingsTests(unittest.TestCase):
    """Verify that settings are read only in an isolated working directory."""

    def setUp(self):
        """Enter an empty temporary working directory and keep the example path."""
        self.example = Path(__file__).resolve().with_name(SETTINGS_NAME + '.example')
        self.settings = Path(SETTINGS_NAME)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temporary.name)

    def write_settings(self, contents, mode=0o600):
        """Create a synthetic settings file with the specified access mode."""
        self.settings.write_bytes(contents)
        self.settings.chmod(mode)

    def test_absent_settings_bypass_platform_check(self):
        """Allow an empty working directory even on an unsupported platform."""
        with patch('safe_io.sys.platform', 'unsupported'):
            self.assertEqual(read_settings(), {})

    def test_present_settings_require_supported_platform(self):
        """Reject existing settings on an unsupported platform."""
        self.write_settings(b'domain = "example.com"')
        with patch('safe_io.sys.platform', 'unsupported'):
            with self.assertRaisesRegex(InputError, '^UNSUPPORTED_PLATFORM$'):
                read_settings()

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux private file permissions')
    def test_template_and_size_limit(self):
        """Read the private template, accept exactly 64 KiB and reject one more byte."""
        contents = self.example.read_bytes().ljust(SETTINGS_LIMIT, b' ')
        self.write_settings(contents)
        self.assertEqual(read_settings(), {'domain': 'example.com', 'client-secret': 'client_secret.json',
                                           'token-cache': 'token-cache.json'})
        self.write_settings(contents + b' ')
        with self.assertRaisesRegex(InputError, '^INVALID_SETTINGS$'):
            read_settings()

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux private file permissions')
    def test_invalid_settings(self):
        """Reject invalid keys, types, empty values and malformed documents with a fixed code."""
        for contents in (b'private-key = "private-value"', b'confirm = "private-value"',
                         b'domain = ""', b'domain = 42', b'[domain]', b'domain =', b'\xff'):
            with self.subTest(contents=contents):
                self.write_settings(contents)
                with self.assertRaisesRegex(InputError, '^INVALID_SETTINGS$'):
                    read_settings()

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux file types and permissions')
    def test_unsafe_settings_entries(self):
        """Reject settings that are public, linked, non-regular or owned by someone else."""
        self.write_settings(b'domain = "example.com"', 0o644)
        with self.assertRaisesRegex(InputError, '^UNSAFE_SETTINGS$'):
            read_settings()
        self.settings.chmod(0o600)
        with patch('safe_io.os.geteuid', side_effect=[os.geteuid(), os.geteuid() + 1]):
            with self.assertRaisesRegex(InputError, '^UNSAFE_SETTINGS$'):
                read_settings()
        self.settings.rename('synthetic-target')
        self.settings.symlink_to('synthetic-target')
        with self.assertRaisesRegex(InputError, '^UNSAFE_SETTINGS$'):
            read_settings()
        self.settings.unlink()
        os.mkfifo(self.settings, 0o600)
        with self.assertRaisesRegex(InputError, '^UNSAFE_SETTINGS$'):
            read_settings()

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux directory modes and cache links')
    def test_work_directory_and_reserved_cache_paths(self):
        """Reserve the settings name even when absent and allow unrelated logout with a dangling link."""
        with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
            with gmail_api.token_cache(self.settings):
                self.fail('reserved cache opened')
        self.assertEqual(list(Path('.').iterdir()), [])
        self.write_settings(b'domain = "example.com"')
        with patch('safe_io.require_supported_filesystem', side_effect=InputError('UNSUPPORTED_FILESYSTEM')):
            with self.assertRaisesRegex(InputError, '^UNSUPPORTED_FILESYSTEM$'):
                read_settings()
        os.chmod('.', 0o755)
        with self.assertRaisesRegex(InputError, '^UNSAFE_WORK_DIRECTORY$'):
            read_settings()
        os.chmod('.', 0o700)
        cache = Path('token.json')
        os.link(self.settings, cache)
        for name in (self.settings, cache):
            with self.assertRaisesRegex(InputError, '^UNSAFE_TOKEN_CACHE$'):
                with gmail_api.token_cache(name):
                    self.fail('reserved cache opened')
        cache.unlink()
        self.settings.unlink()
        self.settings.symlink_to('missing-directory/settings.toml')
        cache.write_text(json.dumps(test_gmail_api.TokenCacheTests().record()), encoding='utf-8')
        cache.chmod(0o600)
        with isolated_sync_inputs(), patch.object(gmail_api, 'revoke_token', return_value=True) as revoke:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(sync_filters.main(['logout', '--token-cache', str(cache)]), 0)
        revoke.assert_called_once()
        self.assertFalse(cache.exists())
        self.assertTrue(self.settings.is_symlink())


class SettingsCommandTests(unittest.TestCase):
    """Check input and settings precedence before authorization and publication."""

    def setUp(self):
        """Stub external operations and capture the CLI's public output."""
        self.output, self.error = io.StringIO(), io.StringIO()
        self.enterContext(redirect_stdout(self.output))
        self.enterContext(redirect_stderr(self.error))
        self.settings = self.enterContext(patch.object(sync_filters, 'read_settings', return_value={}))
        self.synchronize = self.enterContext(patch.object(
            sync_filters, 'synchronized_items', side_effect=AssertionError('unexpected Bitwarden')))
        self.enterContext(patch.object(sync_filters, 'locked', return_value=nullcontext()))
        self.enterContext(patch.object(sync_filters, 'Store', return_value=Mock(read=Mock(return_value=None))))
        connection = FakeConnection()
        connection.primary_address = Mock(return_value='owner@example.com')
        self.authorize = self.enterContext(patch.object(
            sync_filters, 'authorized', return_value=nullcontext(connection)))
        self.cache = self.enterContext(patch.object(sync_filters, 'token_cache', return_value=nullcontext({})))
        self.publish = self.enterContext(patch.object(sync_filters, 'publish_outputs'))
        self.settings.return_value = {
            'domain': 'example.com', 'client-secret': 'configured.json', 'token-cache': 'configured-cache.json'}

    def test_devnull_uses_bitwarden_and_publishes_automatic_report(self):
        """Accept character-device stdin and announce only a successfully published automatic name."""
        self.synchronize.side_effect = [b'[]', b'[]']
        with open(os.devnull) as source, patch.object(sync_filters.sys, 'stdin', source):
            self.assertEqual(sync_filters.main(['plan']), 0)
            name = self.publish.call_args.args[0][0][0]
            self.assertRegex(name, r'^report-plan-\d{8}-\d{6}-\d{6}\.txt$')
            self.assertIn(f'REPORT {name}\n', self.output.getvalue())
            self.cache.assert_called_once_with('configured-cache.json', ('configured.json', name))
            self.authorize.assert_called_once_with('configured.json', {})
            self.publish.side_effect = InputError('OUTPUT_EXISTS')
            self.output.truncate(0)
            self.output.seek(0)
            self.assertEqual(sync_filters.main(['plan']), 2)
        self.assertEqual(self.synchronize.call_count, 2)
        self.assertEqual(self.error.getvalue(), 'OUTPUT_EXISTS\n')
        self.assertEqual(self.output.getvalue(), '')

    def test_stdin_allows_redirected_input_and_cli_values_override_settings(self):
        """Use redirected JSON and the explicit domain, client, cache and report options."""
        with tempfile.TemporaryFile('w+', encoding='utf-8') as source, patch.object(
                sync_filters.sys, 'stdin', source), patch.object(
                sync_filters, 'read_vault', wraps=sync_filters.read_vault) as read_vault:
            source.write('[]')
            source.seek(0)
            self.assertEqual(sync_filters.main(['plan', '--stdin', '--domain', 'override.example',
                             '--client-secret', 'override.json', '--token-cache', '', '--report', 'explicit.txt']), 0)
        read_vault.assert_called_once_with([], 'override.example')
        self.synchronize.assert_not_called()
        self.cache.assert_not_called()
        self.authorize.assert_called_once_with('override.json')
        self.assertNotIn('REPORT ', self.output.getvalue())

    def test_pipe_and_file_need_stdin_option(self):
        """Refuse both kinds of redirection before any settings, cache or external access."""
        reader, writer = os.pipe()
        os.close(writer)
        with os.fdopen(reader) as pipe, tempfile.TemporaryFile('w+') as file:
            for source in (pipe, file):
                with self.subTest(source=source), patch.object(sync_filters.sys, 'stdin', source):
                    self.assertEqual(sync_filters.main(['plan']), 2)
        self.assertEqual(self.error.getvalue(), 'STDIN_OPTION_REQUIRED\n' * 2)
        for unused in (self.settings, self.synchronize, self.cache, self.authorize):
            unused.assert_not_called()

    def test_invalid_settings_and_missing_values_stop_all_commands(self):
        """Surface loader errors and absent required values before touching a cache or Bitwarden."""
        source = self.enterContext(open(os.devnull))
        self.enterContext(patch.object(sync_filters.sys, 'stdin', source))
        for settings_error in ('INVALID_SETTINGS', 'UNSAFE_WORK_DIRECTORY', None):
            self.settings.side_effect = InputError(settings_error) if settings_error else None
            self.settings.return_value = {}
            for arguments in (['plan', '--stdin'], ['apply', '--stdin'], ['logout'],
                              ['plan', '--domain', 'example.com', '--token-cache', 'cache.json'],
                              ['plan', '--client-secret', 'client.json', '--token-cache', 'cache.json']):
                with self.subTest(arguments=arguments, settings_error=settings_error):
                    self.error.truncate(0)
                    self.error.seek(0)
                    self.assertEqual(sync_filters.main(arguments), 2)
                    self.assertEqual(self.error.getvalue(), (settings_error or 'INVALID_ARGUMENTS') + '\n')
        for unused in (self.cache, self.synchronize, self.authorize):
            unused.assert_not_called()

    def test_logout_settings_fallback_and_explicit_bypass(self):
        """Use the configured cache by default and ignore broken settings for an explicit path."""
        with patch.object(sync_filters, 'require_supported_platform'), patch.object(
                sync_filters, 'logout', return_value=0) as logout:
            self.assertEqual(sync_filters.main(['logout']), 0)
            logout.assert_called_once_with('configured-cache.json')
            self.settings.side_effect = InputError('UNSAFE_SETTINGS')
            self.assertEqual(sync_filters.main(['logout', '--token-cache', 'explicit.json']), 0)
            logout.assert_called_with('explicit.json')
        self.settings.assert_called_once_with()
        self.synchronize.assert_not_called()

    def test_reserved_report_and_bitwarden_failure_precede_authorization(self):
        """Protect the settings name as a report and stop on a Bitwarden error before Gmail."""
        self.synchronize.side_effect = InputError('BW_SYNC_FAILED')
        with open(os.devnull) as source, patch.object(sync_filters.sys, 'stdin', source):
            self.assertEqual(sync_filters.main(['apply', '--report', SETTINGS_NAME]), 2)
            self.cache.assert_not_called()
            self.synchronize.assert_not_called()
            self.assertEqual(sync_filters.main(['apply']), 2)
        self.assertEqual(self.error.getvalue(), 'INVALID_OUTPUT_PATH\nBW_SYNC_FAILED\n')
        self.synchronize.assert_called_once_with()
        self.authorize.assert_not_called()
        self.publish.assert_not_called()

"""Ephemeral OAuth and REST transport with value-free public errors."""

from contextlib import contextmanager, redirect_stdout
import logging
import os
import stat
import sys
from urllib.parse import quote

from safe_io import InputError, parse_json, require_supported_filesystem

SCOPES = ['https://www.googleapis.com/auth/gmail.settings.basic',
          'https://www.googleapis.com/auth/gmail.labels']
BASE = 'https://gmail.googleapis.com/gmail/v1/users/me/'


def client_configuration(path):
    """Require a private Linux file and known Google desktop-client endpoints."""
    resolved = os.path.realpath(path)
    if resolved == '/mnt/c' or resolved.startswith('/mnt/c/'):
        raise InputError('UNSAFE_CLIENT')
    descriptor = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        information = os.fstat(descriptor)
        if not stat.S_ISREG(information.st_mode) or information.st_uid != os.geteuid() or information.st_mode & 0o077:
            raise InputError('UNSAFE_CLIENT')
        parent = os.open(os.path.dirname(resolved), os.O_RDONLY | os.O_DIRECTORY)
        try:
            require_supported_filesystem(parent)
        finally:
            os.close(parent)
        with os.fdopen(os.dup(descriptor), 'rb') as stream:
            configuration = parse_json(stream.read(65537))
    finally:
        os.close(descriptor)
    installed = configuration.get('installed', {})
    if installed.get('auth_uri') != 'https://accounts.google.com/o/oauth2/auth' or installed.get('token_uri') != 'https://oauth2.googleapis.com/token':
        raise InputError('INVALID_CLIENT')
    if not installed.get('client_id') or not installed.get('client_secret'):
        raise InputError('INVALID_CLIENT')
    return configuration


@contextmanager
def authorized(path):
    """Authorize via bounded loopback, suppress library output, and revoke on exit."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import AuthorizedSession
    import requests

    configuration = client_configuration(path)
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    session = credentials = None
    try:
        try:
            flow = InstalledAppFlow.from_client_config(configuration, SCOPES, autogenerate_code_verifier=True)
            with redirect_stdout(sys.stderr):
                credentials = flow.run_local_server(
                    host='127.0.0.1', port=0, open_browser=False, timeout_seconds=180,
                    authorization_prompt_message='{url}', success_message='AUTHORIZATION_COMPLETE',
                    redirect_uri_trailing_slash=True)
            session = AuthorizedSession(credentials, max_refresh_attempts=0)
        except InputError:
            raise
        except Exception:
            raise InputError('AUTHORIZATION_FAILED') from None
        yield Connection(session)
    finally:
        if credentials:
            try:
                requests.post('https://oauth2.googleapis.com/revoke',
                              data={'token': credentials.token}, timeout=10)
            except Exception:
                pass
        if session:
            session.close()
        logging.disable(previous_logging)


class Connection:
    """REST methods accepting an injected session for standard-library tests."""

    def __init__(self, session):
        """Retain the authorized or synthetic HTTP session."""
        self.session = session

    def request(self, method, path, body=None, missing=False):
        """Send one request and replace all HTTP and parsing details with fixed codes."""
        try:
            response = self.session.request(method, BASE + path, json=body, timeout=30)
            if response.status_code == 404 and missing:
                return None
            if not 200 <= response.status_code < 300:
                raise InputError('API_ERROR')
            if method == 'DELETE':
                return {}
            result = response.json()
            if not isinstance(result, dict):
                raise InputError('API_ERROR')
            return result
        except Exception:
            raise InputError('API_ERROR') from None

    def primary_address(self):
        """Require exactly one primary send-as identity without widening scopes."""
        matches = [item.get('sendAsEmail') for item in self.request('GET', 'settings/sendAs').get('sendAs', [])
                   if item.get('isPrimary') is True]
        if len(matches) != 1 or not isinstance(matches[0], str) or not matches[0]:
            raise InputError('ACCOUNT_UNCONFIRMED')
        return matches[0]

    def list_filters(self):
        """Read all existing filters without mutating them."""
        return self.request('GET', 'settings/filters').get('filter', [])

    def list_labels(self):
        """Read labels used to resolve filter action IDs."""
        return self.request('GET', 'labels').get('labels', [])

    def get_filter(self, identifier):
        """Read one filter, distinguishing disappearance from transport failure."""
        return self.request('GET', 'settings/filters/' + quote(identifier, safe=''), missing=True)

    def create_filter(self, body):
        """Create once; callers preserve a journal across every uncertain response."""
        return self.request('POST', 'settings/filters', body)

    def delete_filter(self, identifier):
        """Delete once without automatic retries."""
        return self.request('DELETE', 'settings/filters/' + quote(identifier, safe=''))

    def create_label(self, name):
        """Create a nested label using its full supplied name."""
        return self.request('POST', 'labels', {'name': name})

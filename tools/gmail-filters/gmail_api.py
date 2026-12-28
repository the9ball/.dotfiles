"""Ephemeral OAuth and REST transport with value-free public errors."""

from contextlib import contextmanager, redirect_stdout, suppress
from datetime import datetime, timedelta, timezone
import json
import secrets
import logging
import os
import stat
import sys
from urllib.parse import quote

from safe_io import InputError, parse_json, require_supported_filesystem
from sync_settings import SETTINGS_NAME

SCOPES = ['https://www.googleapis.com/auth/gmail.settings.basic',
          'https://www.googleapis.com/auth/gmail.labels']
BASE = 'https://gmail.googleapis.com/gmail/v1/users/me/'


def client_configuration(path):
    """Require a private Linux file and known Google desktop-client endpoints."""
    resolved = os.path.realpath(path)
    if resolved == '/mnt/c' or resolved.startswith('/mnt/c/'):
        raise InputError('UNSAFE_CLIENT')
    try:
        descriptor = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise InputError('CLIENT_NOT_FOUND') from None
    except OSError:
        raise InputError('UNSAFE_CLIENT') from None
    try:
        information = os.fstat(descriptor)
        if not stat.S_ISREG(information.st_mode) or information.st_uid != os.geteuid() or information.st_mode & 0o077:
            raise InputError('UNSAFE_CLIENT')
        try:
            parent = os.open(os.path.dirname(resolved), os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            raise InputError('UNSAFE_CLIENT') from None
        try:
            require_supported_filesystem(parent)
        finally:
            os.close(parent)
        with os.fdopen(os.dup(descriptor), 'rb') as stream:
            configuration = parse_json(stream.read(65537))
    finally:
        os.close(descriptor)
    installed = configuration.get('installed') if isinstance(configuration, dict) else None
    if not isinstance(installed, dict):
        raise InputError('INVALID_CLIENT')
    if installed.get('auth_uri') != 'https://accounts.google.com/o/oauth2/auth' or installed.get('token_uri') != 'https://oauth2.googleapis.com/token':
        raise InputError('INVALID_CLIENT')
    if not installed.get('client_id') or not installed.get('client_secret'):
        raise InputError('INVALID_CLIENT')
    return configuration


def token_record(record):
    """Validate the exact cache schema and return its UTC expiration."""
    try:
        if not isinstance(record, dict) or set(record) != {'token', 'expiry', 'client_id', 'scopes'}:
            raise ValueError
        if any(not isinstance(record[key], str) or not record[key] for key in ('token', 'expiry', 'client_id')):
            raise ValueError
        if not isinstance(record['scopes'], list) or any(not isinstance(scope, str) or not scope for scope in record['scopes']):
            raise ValueError
        expiration = datetime.fromisoformat(record['expiry'])
        if expiration.utcoffset() != timedelta(0):
            raise ValueError
        return expiration
    except (ValueError, TypeError, OverflowError):
        raise InputError('INVALID_TOKEN_CACHE') from None


@contextmanager
def token_cache(path, forbidden=()):
    """Hold one vetted parent descriptor and reject unsafe cache aliases before use."""
    directory = None
    try:
        parent = os.path.realpath(os.path.dirname(path) or '.')
        name = os.path.basename(path)
        if name in ('', '.', '..') or parent == '/mnt/c' or parent.startswith('/mnt/c/'):
            raise InputError('UNSAFE_TOKEN_CACHE')
        directory = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
        information = os.fstat(directory)
        if information.st_uid != os.geteuid() or information.st_mode & 0o022:
            raise InputError('UNSAFE_TOKEN_CACHE')
        require_supported_filesystem(directory)
        reserved = ['gmail-filters-journal.json', 'gmail-filters.lock', *forbidden]
        if (information.st_dev, information.st_ino) == (os.stat('.').st_dev, os.stat('.').st_ino):
            if name == SETTINGS_NAME or name.startswith(('gmail-filters-backup-', 'gmail-filters-journal-', '.')):
                raise InputError('UNSAFE_TOKEN_CACHE')
        existing = None
        try:
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            record = None
        else:
            with os.fdopen(descriptor, 'rb') as stream:
                existing = os.fstat(stream.fileno())
                if not stat.S_ISREG(existing.st_mode) or existing.st_uid != os.geteuid() or existing.st_mode & 0o077:
                    raise InputError('UNSAFE_TOKEN_CACHE')
                with suppress(FileNotFoundError):
                    settings = os.lstat(SETTINGS_NAME)
                    if (stat.S_ISREG(settings.st_mode)
                            and (existing.st_dev, existing.st_ino) == (settings.st_dev, settings.st_ino)):
                        raise InputError('UNSAFE_TOKEN_CACHE')
                data = stream.read(65537)
                if len(data) > 65536:
                    raise InputError('INVALID_TOKEN_CACHE')
            record = data
        reserved += [entry for entry in os.listdir('.') if entry.startswith(('gmail-filters-backup-', 'gmail-filters-journal-', '.'))]
        for other in reserved:
            resolved = os.path.realpath(other)
            other_parent = os.stat(os.path.dirname(resolved) or '.')
            if (information.st_dev, information.st_ino, name) == (other_parent.st_dev, other_parent.st_ino, os.path.basename(resolved)):
                raise InputError('UNSAFE_TOKEN_CACHE')
            if os.path.join(parent, name) == resolved:
                raise InputError('UNSAFE_TOKEN_CACHE')
            try:
                other_information = os.stat(other)
            except FileNotFoundError:
                continue
            if existing and (existing.st_dev, existing.st_ino) == (other_information.st_dev, other_information.st_ino):
                raise InputError('UNSAFE_TOKEN_CACHE')
        if record is not None:
            try:
                record = parse_json(record)
                token_record(record)
            except InputError:
                raise InputError('INVALID_TOKEN_CACHE') from None
        state = {'directory': directory, 'name': name, 'record': record,
                 'identity': (existing.st_dev, existing.st_ino) if existing else None}
    except (OSError, AttributeError, InputError) as error:
        if directory is not None:
            os.close(directory)
        if isinstance(error, InputError) and str(error) == 'INVALID_TOKEN_CACHE':
            raise
        raise InputError('UNSAFE_TOKEN_CACHE') from None
    try:
        yield state
    finally:
        os.close(directory)


def save_token(cache, record):
    """Atomically publish a complete private cache and clean up temporary files."""
    temporary = '.gmail-token-' + secrets.token_hex(8) + '.tmp'
    created = False
    try:
        token_record(record)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             0o600, dir_fd=cache['directory'])
        created = True
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(record, stream)
            stream.flush()
            os.fsync(stream.fileno())
            information = os.fstat(stream.fileno())
        os.replace(temporary, cache['name'], src_dir_fd=cache['directory'], dst_dir_fd=cache['directory'])
        cache.update(record=record, identity=(information.st_dev, information.st_ino))
        os.fsync(cache['directory'])
    except Exception:
        raise InputError('TOKEN_CACHE_WRITE_FAILED') from None
    finally:
        if created:
            try:
                os.unlink(temporary, dir_fd=cache['directory'])
            except FileNotFoundError:
                pass
            except OSError:
                pass


def remove_token(cache):
    """Remove only the cache inode read or written by this invocation."""
    try:
        information = os.stat(cache['name'], dir_fd=cache['directory'], follow_symlinks=False)
        if (information.st_dev, information.st_ino) != cache['identity']:
            return False
        os.unlink(cache['name'], dir_fd=cache['directory'])
        os.fsync(cache['directory'])
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return False


def revoke_token(token):
    """Attempt revocation without exposing request or response details."""
    try:
        import requests
        response = requests.post('https://oauth2.googleapis.com/revoke', data={'token': token}, timeout=10)
        return response.status_code == 200
    except Exception:
        return False


def logout(path):
    """Revoke and remove a validated cache without opening synchronization inputs."""
    with token_cache(path) as cache:
        if cache['record'] is None:
            print('NO_TOKEN_CACHE')
            return 0
        revoked = revoke_token(cache['record']['token'])
        if not remove_token(cache):
            raise InputError('TOKEN_CACHE_NOT_REMOVED')
        print('LOGGED_OUT')
        if not revoked:
            print('REVOKE_FAILED')
        return 0


def revoke_rejected_grant(error):
    """Revoke the token that oauthlib attaches when the granted scopes differ from the request."""
    token = getattr(error, 'token', None)
    access_token = token.get('access_token') if isinstance(token, dict) else None
    if isinstance(access_token, str) and access_token:
        revoke_token(access_token)


@contextmanager
def authorized(path, cache=None):
    """Use access-only credentials, checking granted scopes and cache persistence."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    from google.auth.exceptions import RefreshError

    configuration = client_configuration(path)
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    session = credentials = None
    try:
        try:
            record = cache['record'] if cache else None
            if (record and record['client_id'] == configuration['installed']['client_id']
                    and set(SCOPES) <= set(record['scopes'])
                    and token_record(record) - datetime.now(timezone.utc) >= timedelta(minutes=10)):
                credentials = Credentials(token=record['token'], scopes=record['scopes'],
                                          expiry=token_record(record).replace(tzinfo=None))
            else:
                flow = InstalledAppFlow.from_client_config(configuration, SCOPES, autogenerate_code_verifier=True)
                try:
                    with redirect_stdout(sys.stderr):
                        credentials = flow.run_local_server(
                            host='127.0.0.1', port=0, open_browser=False, timeout_seconds=180,
                            authorization_prompt_message='{url}', success_message='AUTHORIZATION_COMPLETE',
                            redirect_uri_trailing_slash=True, access_type='online')
                except Warning as error:
                    # oauthlib raises before credentials exist, so only the exception holds the token.
                    revoke_rejected_grant(error)
                    raise InputError('AUTHORIZATION_FAILED') from None
                granted = credentials.granted_scopes
                if not isinstance(granted, (list, tuple, set)) or not set(SCOPES) <= set(granted):
                    revoke_token(credentials.token)
                    credentials = None
                    raise InputError('AUTHORIZATION_FAILED')
                if cache is not None:
                    try:
                        expiration = credentials.expiry
                        if expiration.tzinfo is None:
                            expiration = expiration.replace(tzinfo=timezone.utc)
                        save_token(cache, {'token': credentials.token, 'expiry': expiration.astimezone(timezone.utc).isoformat(),
                                           'client_id': configuration['installed']['client_id'], 'scopes': list(granted)})
                    except Exception:
                        revoke_token(credentials.token)
                        raise InputError('TOKEN_CACHE_WRITE_FAILED') from None
                credentials = Credentials(token=credentials.token, scopes=list(granted), expiry=credentials.expiry)
            session = AuthorizedSession(credentials, max_refresh_attempts=0)
        except InputError:
            raise
        except Exception:
            raise InputError('AUTHORIZATION_FAILED') from None
        yield Connection(session, RefreshError)
    except InputError as error:
        if str(error) == 'TOKEN_REJECTED' and cache is not None and not remove_token(cache):
            print('TOKEN_CACHE_NOT_REMOVED', file=sys.stderr)
        raise
    finally:
        if credentials and cache is None:
            revoke_token(credentials.token)
        if session:
            session.close()
        logging.disable(previous_logging)


class Connection:
    """REST methods accepting an injected session for standard-library tests."""

    def __init__(self, session, refresh_error=()):
        """Retain the authorized or synthetic HTTP session."""
        self.session = session
        self.refresh_error = refresh_error

    def request(self, method, path, body=None, missing=False):
        """Send one request and replace all HTTP and parsing details with fixed codes."""
        try:
            response = self.session.request(method, BASE + path, json=body, timeout=30)
            if response.status_code == 401:
                raise InputError('TOKEN_REJECTED')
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
        except InputError:
            raise
        except self.refresh_error:
            raise InputError('TOKEN_EXPIRED') from None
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

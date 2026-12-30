# /// script
# requires-python = ">=3.12"
# dependencies = ["google-auth==2.63.7", "google-auth-oauthlib==1.6.0", "requests==2.34.2"]
# [tool.uv]
# exclude-newer = "2026-12-21T00:00:00Z"
# ///
"""Private Linux CLI for confirmed additive Gmail filter synchronization."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import stat
import sys
from collections import Counter

from bitwarden import synchronized_items
from gmail_api import authorized, logout, token_cache
from gmail_filters import Parser
from safe_io import (InputError, JSON_LIMIT, parse_json, private_work_directory, publish_outputs,
                     read_stream_bounded, require_supported_platform)
from sync_engine import apply_plan, build_plan, canonical
from sync_settings import SETTINGS_NAME, read_settings
from vault import normalize_domain, read_vault

JOURNAL = 'gmail-filters-journal.json'
LOCK = 'gmail-filters.lock'


def sync_directory():
    """Persist directory entry updates after durable journal changes."""
    descriptor = os.open('.', os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


@contextmanager
def locked():
    """Validate the private Linux working directory and reject concurrent execution."""
    with private_work_directory() as directory:
        import fcntl

        descriptor = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
                             0o600, dir_fd=directory)
    try:
        information = os.fstat(descriptor)
        if not stat.S_ISREG(information.st_mode) or information.st_uid != os.geteuid() or information.st_mode & 0o077:
            raise InputError('UNSAFE_LOCK')
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InputError('LOCKED') from None
        yield
    finally:
        os.close(descriptor)


class Store:
    """Persist one owner-only pending operation in fixed working-directory paths."""

    def read(self):
        """Read an existing private regular journal without following symlinks."""
        try:
            descriptor = os.open(JOURNAL, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, 'rb') as stream:
            information = os.fstat(stream.fileno())
            if not stat.S_ISREG(information.st_mode) or information.st_uid != os.geteuid() or information.st_mode & 0o077:
                raise InputError('UNSAFE_JOURNAL')
            return parse_json(read_stream_bounded(stream, JSON_LIMIT))

    def write(self, journal):
        """Publish or atomically replace only the verified fixed journal, then fsync."""
        existing = self.read()
        if existing is None:
            publish_outputs([(JOURNAL, canonical(journal).encode())])
        else:
            temporary = 'gmail-filters-journal-' + secrets.token_hex(8) + '.json'
            publish_outputs([(temporary, canonical(journal).encode())])
            os.replace(temporary, JOURNAL)
            sync_directory()

    def clear(self):
        """Remove the verified journal after confirmed recovery or successful creation."""
        if self.read() is not None:
            os.unlink(JOURNAL)
            sync_directory()

    def backup(self, snapshot):
        """Write a fresh private backup before any authorized mutation."""
        publish_outputs([('gmail-filters-backup-' + secrets.token_hex(8) + '.json',
                          canonical(snapshot).encode())])


ANSWER_LIMIT = 256
PROMPT_BLOCKERS = {'DUPLICATE', 'CONFLICT', 'AMBIGUOUS_LABEL', 'UNSUPPORTED_FILTER', 'INVALID_VALUE'}


def open_terminal():
    """Open the controlling terminal, which stays separate from the vault JSON on standard input."""
    return os.open('/dev/tty', os.O_RDWR | os.O_NOCTTY)


def confirm_on_terminal(operation_count):
    """Ask on the controlling terminal and return True only for an explicit yes answer."""
    if not sys.stdout.isatty():
        raise InputError('CONFIRM_REQUIRED')
    try:
        import termios

        sys.stdout.flush()
        descriptor = open_terminal()
    except Exception:
        raise InputError('CONFIRM_REQUIRED') from None
    try:
        termios.tcflush(descriptor, termios.TCIFLUSH)
        os.write(descriptor, f'APPLY operations={operation_count}? [y/N]: '.encode())
        answer = os.read(descriptor, ANSWER_LIMIT + 1)
        termios.tcflush(descriptor, termios.TCIFLUSH)
    except Exception:
        raise InputError('CONFIRM_REQUIRED') from None
    finally:
        os.close(descriptor)
    # A canonical terminal returns one line per read; a line without its newline here is
    # unterminated or longer than the limit, so it cancels instead of being judged by a fragment.
    line, newline, _ = answer.partition(b'\n')
    if not newline:
        return False
    return line.decode('utf-8', 'replace').strip().lower() in ('y', 'yes')


def progress(completed, total):
    """Print only completed and total operation counts on one terminal line."""
    print(f'\r{completed}/{total}', end='\n' if completed == total else '', file=sys.stderr)


def main(arguments=None):
    """Contain every input and runtime exception before sensitive values can escape."""
    try:
        parser = Parser()
        arguments = list(sys.argv[1:] if arguments is None else arguments)
        if arguments and arguments[0] == 'logout':
            parser.add_argument('command', choices=('logout',))
            parser.add_argument('--token-cache')
            parsed = parser.parse_args(arguments)
            cache_path = parsed.token_cache
            if cache_path is None:
                cache_path = read_settings().get('token-cache')
            if cache_path is None:
                raise InputError('INVALID_ARGUMENTS')
            require_supported_platform()
            return logout(cache_path)
        parser.add_argument('command', choices=('plan', 'apply'))
        parser.add_argument('--token-cache')
        for option in ('domain', 'client-secret', 'report'):
            parser.add_argument('--' + option)
        parser.add_argument('--confirm')
        parser.add_argument('--stdin', action='store_true')
        parsed = parser.parse_args(arguments)
        if not parsed.stdin and not stat.S_ISCHR(os.fstat(sys.stdin.fileno()).st_mode):
            raise InputError('STDIN_OPTION_REQUIRED')
        settings = read_settings()
        for key in ('domain', 'client-secret', 'token-cache'):
            attribute = key.replace('-', '_')
            if getattr(parsed, attribute) is None:
                setattr(parsed, attribute, settings.get(key))
        if parsed.domain is None or parsed.client_secret is None:
            raise InputError('INVALID_ARGUMENTS')
        domain = normalize_domain(parsed.domain)
        automatic_report = parsed.report is None
        if automatic_report:
            timestamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
            parsed.report = f'report-{parsed.command}-{timestamp}.txt'
        if Path(parsed.report).name != parsed.report or parsed.report in (JOURNAL, LOCK, SETTINGS_NAME):
            raise InputError('INVALID_OUTPUT_PATH')
        with (token_cache(parsed.token_cache, (parsed.client_secret, parsed.report))
              if parsed.token_cache else nullcontext(None)) as cache, locked():
            store = Store()
            journal = store.read()
            collected, organizations = read_vault(parse_json(
                read_stream_bounded(sys.stdin.buffer, JSON_LIMIT) if parsed.stdin else synchronized_items()), domain)
            with (authorized(parsed.client_secret, cache) if cache is not None
                  else authorized(parsed.client_secret)) as connection:
                filters = connection.list_filters()
                if journal and journal.get('new_id') and not any(item['id'] == journal['new_id'] for item in filters):
                    saved = connection.get_filter(journal['new_id'])
                    if saved is not None:
                        filters.append(saved)
                candidate = build_plan(connection.primary_address(), domain, filters,
                                       connection.list_labels(), collected, journal)
                report = {'plan': candidate, 'sources': collected, 'organizations': organizations,
                          'unconfigured': [row for row in candidate['decisions'] if row[2] in ('UNSET', 'REFERENCED')],
                          'changes': [{'before': operation.get('old'), 'after': operation.get('body'),
                                       'new_label': operation.get('name')} for operation in candidate['operations']]}
                publish_outputs([(parsed.report, canonical(report).encode())])
                if automatic_report:
                    print('REPORT', parsed.report)
                print(candidate['status'], 'operations=' + str(len(candidate['operations'])))
                for code, count in sorted(Counter(row[2] for row in candidate['decisions']).items()):
                    print(code, count)
                for identifier in candidate['ids']:
                    print('FILTER_ID', identifier)
                print('PLAN', candidate['confirmation'])
                failures = {'DUPLICATE', 'CONFLICT', 'AMBIGUOUS_LABEL', 'UNSUPPORTED_FILTER', 'INVALID_VALUE', 'NO_ADDRESS'}
                if parsed.command == 'plan':
                    return int(bool(journal) or candidate['status'] != 'PLANNED' or
                               any(row[2] in failures for row in candidate['decisions']))
                confirmation = parsed.confirm
                if confirmation is None and candidate['status'] == 'PLANNED' and not any(
                        row[2] in PROMPT_BLOCKERS for row in candidate['decisions']):
                    if candidate['operations'] and not confirm_on_terminal(len(candidate['operations'])):
                        print('CANCELLED')
                        return 1
                    confirmation = candidate['confirmation']
                result = apply_plan(connection, candidate, confirmation, store, progress)
                print(result)
                return int(candidate['status'] not in ('PLANNED', 'RECOVERY') or
                           result not in ('APPLIED', 'RECOVERED', 'PLANNED') or
                           any(row[2] in failures for row in candidate['decisions']))
    except InputError as error:
        print(str(error), file=sys.stderr)
        for identifier in getattr(error, 'filter_ids', []):
            print('FILTER_ID', identifier, file=sys.stderr)
        if str(error) in ('MISMATCH', 'NORMALIZED_BY_GMAIL', 'UNKNOWN_CREATION', 'ACCOUNT_CHANGED'):
            return 1
    except KeyboardInterrupt:
        print('INTERRUPTED', file=sys.stderr)
    except Exception:
        print('INTERNAL_ERROR', file=sys.stderr)
    return 2


if __name__ == '__main__':
    sys.exit(main())

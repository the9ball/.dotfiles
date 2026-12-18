"""A conservative Gmail filter planner and write-ahead executor."""
import hashlib
import json
import re
import sqlite3
import stat
import os
import fcntl
import pwd
import sys
from pathlib import Path
from contextlib import contextmanager

from offline import require_private_dir



CAP = 1000
RULE_FIELDS = {'vault_id', 'item_id', 'address', 'sources', 'label', 'attestation'}
# An evidence reference is the SHA-256 of the operator's private evidence
# record, so the reviewed plan digest also binds that record's content.
EVIDENCE_REFERENCE = re.compile(r'sha256:[0-9a-f]{64}', re.ASCII)
# Local disk filesystems whose flock, SQLite locking and fsync semantics the
# state ledger relies on. Network, overlay, FUSE and memory filesystems are
# refused because they cannot provide those guarantees or durability.
SUPPORTED_FILESYSTEMS = frozenset({'ext4', 'ext3', 'xfs', 'btrfs', 'f2fs', 'zfs'})


class Blocked(Exception):
    """Always raised with a fixed, non-sensitive reason."""


class MutationNotSent(Blocked):
    """Marker for a transport failure that provably happened before a write was sent.

    Only a transport raises this, and only from checks that run before its
    send call. Any other exception during a write, including an interrupt,
    leaves whether Google received the request unknown and keeps the HOLD.
    """


def require(ok, reason):
    """Raise Blocked with the fixed reason unless the condition holds."""
    if not ok:
        raise Blocked(reason)


def jsonbytes(value):
    """Return the canonical ASCII JSON encoding of a value, with sorted keys and no spaces."""
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(',', ':')).encode('ascii')


def digest(value):
    """Return the SHA-256 hex digest of the canonical JSON encoding of a value."""
    return hashlib.sha256(jsonbytes(value)).hexdigest()


def pull(api):
    """Read the complete remote filter and label snapshot, refusing malformed or duplicate entries."""
    rows, labels = api.list_filters(), api.list_labels()
    filters = {}
    for item in rows:
        require(isinstance(item, dict) and isinstance(item.get('id'), str)
                and bool(item['id']) and item['id'] not in filters, 'FILTER_SNAPSHOT_INVALID')
        filters[item['id']] = {field_name: field_value
                               for field_name, field_value in item.items() if field_name != 'id'}
    user_labels, label_ids = {}, set()
    for item in labels:
        require(isinstance(item, dict) and item.get('type') in ('user', 'system')
                and all(isinstance(item.get(field_name), str) and item[field_name]
                        for field_name in ('id', 'name'))
                and item['id'] not in label_ids, 'LABEL_SNAPSHOT_INVALID')
        label_ids.add(item['id'])
        if item['type'] == 'user':
            require(item['name'] not in user_labels, 'LABEL_SNAPSHOT_INVALID')
            user_labels[item['name']] = item['id']
    return {'filters': filters, 'labels': user_labels}


def owned_key(rule):
    """Return the logical rule identity keyed by provenance, literal address and label.

    The key never contains a replaceable local or remote ID, so a replan or a
    new local enrollment cannot mint a fresh identity for the same rule.
    """
    return digest([rule['vault_id'], rule['item_id'], rule['address'], rule['label']])


def plan(rules, route, account, snapshot, managed):
    """Build the exact create/delete plan that an apply must confirm by digest.

    Args:
        rules: Human-confirmed rules, each bound to an attestation whose
            evidence references are SHA-256 digests of private evidence records.
        route: Operator-declared current forwarding route revision.
        account: Enrolled (subject, email) pair.
        snapshot: Complete remote snapshot from pull().
        managed: Owned remote filters from the local ledger.

    Returns:
        The plan, including every definition, the full snapshot and the operations.

    Raises:
        Blocked: Invalid rules or attestations, drift of an owned filter, an
            unmanaged duplicate, or a breach of the filter cap.
    """
    from offline import normalize_address, valid_uuid
    require(isinstance(rules, list) and len(rules) <= CAP and isinstance(route, str)
            and bool(route.strip()), 'RULES_INVALID')
    desired, payloads = {}, set()
    for row in rules:
        require(isinstance(row, dict) and set(row) == RULE_FIELDS, 'RULE_INVALID')
        require(valid_uuid(row['vault_id']) and valid_uuid(row['item_id'])
                and normalize_address(row["address"]) == row["address"] and isinstance(row['label'], str)
                and row['label'] in snapshot['labels']
                and isinstance(row['sources'], list) and bool(row['sources'])
                and all(isinstance(source, str) and source in {'username', 'email_field', 'text_field'}
                        for source in row['sources'])
                and len(row['sources']) == len(set(row['sources'])), 'RULE_INVALID')
        condition = {'to': row['address']}
        attestation = row['attestation']
        require(isinstance(attestation, dict) and set(attestation) == {
            'sub', 'email', 'condition', 'route', 'positive', 'negative', 'bcc'
        } and (attestation['sub'], attestation['email']) == account
            and attestation['route'] == route and attestation['condition'] == condition
            and all(isinstance(attestation[field_name], str)
                    and EVIDENCE_REFERENCE.fullmatch(attestation[field_name])
                    for field_name in ('positive', 'negative', 'bcc'))
            and len({attestation[field_name] for field_name in ('positive', 'negative', 'bcc')}) == 3,
            'ATTESTATION_INVALID')
        payload = {'criteria': condition,
                   'action': {'addLabelIds': [snapshot['labels'][row['label']]]}}
        key, payload_digest = owned_key(row), digest(payload)
        require(key not in desired and payload_digest not in payloads, 'DUPLICATE_RULE')
        payloads.add(payload_digest)
        desired[key] = payload
    creates, deletes = [], []
    for key, entry in sorted(managed.items()):
        require(snapshot['filters'].get(entry['id']) == entry['body'], 'MANAGED_DRIFT')
        if desired.get(key) != entry['body']:
            deletes.append({'key': key, **entry})
    for key, body in sorted(desired.items()):
        if key not in managed or managed[key]['body'] != body:
            require(body not in snapshot['filters'].values(), 'UNMANAGED_OR_DUPLICATE_MATCH')
            creates.append({'key': key, 'body': body})
    require(not creates or len(snapshot['filters']) + len(creates) <= CAP, 'FILTER_CAP')
    return {'account': list(account), 'route': route, 'definitions': rules,
            'before': snapshot, 'managed': managed, 'create': creates, 'delete': deletes}


def _trusted_directory(info):
    """Return whether no other non-root user can rename or replace entries in a directory.

    A directory is trusted when root or the current user owns it and it is not
    group or world writable, or when it is a root-owned sticky directory such
    as /tmp, where other users cannot rename entries they do not own.
    """
    if info.st_uid not in (0, os.geteuid()):
        return False
    writable_by_others = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    return not writable_by_others or (info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX))


def open_trusted_dir(path):
    """Open a directory whose every ancestor is a non-symlink trusted directory.

    Args:
        path: Directory path; '..' components are refused.

    Returns:
        A directory file descriptor that the caller must close.

    Raises:
        Blocked: An ancestor or the directory itself could be replaced by
            another non-root user, so later pathname opens would be unsafe.
        OSError: A component is missing, not a directory, or a symlink.
    """
    path = Path(path).absolute()
    require('..' not in path.parts, 'UNTRUSTED_PATH')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        require(_trusted_directory(os.fstat(fd)), 'UNTRUSTED_PATH')
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
            require(_trusted_directory(os.fstat(fd)), 'UNTRUSTED_PATH')
        return fd
    except BaseException:
        os.close(fd)
        raise


def _decode_mount_field(field):
    r"""Decode the octal escapes (such as \040 for a space) used in mountinfo fields."""
    return re.sub(r'\\([0-7]{3})', lambda match: chr(int(match.group(1), 8)), field)


def filesystem_type(path):
    """Return the filesystem type of the mount that contains an existing path.

    Only Linux exposes the type reliably through /proc/self/mountinfo, so other
    platforms return None and are refused by the caller.
    """
    if not sys.platform.startswith('linux'):
        return None
    target = os.path.realpath(path)
    best_mount, best_type = None, None
    with open('/proc/self/mountinfo', encoding='utf-8', errors='surrogateescape') as mounts:
        for line in mounts:
            fields = line.split()
            if '-' not in fields:
                continue
            separator = fields.index('-')
            mount = _decode_mount_field(fields[4])
            inside = target == mount or target.startswith(mount.rstrip('/') + '/')
            # A later entry for the same or a deeper mount point overmounts earlier ones.
            if inside and (best_mount is None or len(mount) >= len(best_mount)):
                best_mount, best_type = mount, fields[separator + 1]
    return best_type


def require_supported_filesystem(path):
    """Refuse a state or backup location without the required local filesystem guarantees."""
    require(filesystem_type(path) in SUPPORTED_FILESYSTEMS, 'UNSUPPORTED_FILESYSTEM')


def private_dir(path):
    """Open an owner-only (0700) directory on a trusted path and a supported filesystem.

    Returns:
        A directory file descriptor that the caller must close.
    """
    fd = open_trusted_dir(path)
    try:
        require_private_dir(fd)
        require_supported_filesystem(path)
        return fd
    except BaseException:
        os.close(fd)
        raise


def canonical_state_path(account, home=None):
    """Return the canonical per-account state directory path under the OS account's home directory."""
    # The OS account database, not HOME or a CLI flag, selects production state.
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir) if home is None else Path(home)
    key = digest(account[0])
    return home / '.gmail-filters' / key


@contextmanager
def account_state(account, enroll=False, supplied=None, home=None):
    """Open the canonical per-account ledger under the OS account's home directory.

    Args:
        account: Enrolled (subject, email) pair.
        enroll: Create the durable enrollment marker and a new ledger; refused
            if any state for this account already exists.
        supplied: Optional path that must equal the canonical state path.
        home: Home directory override for tests.

    Yields:
        The locked SQLite connection from state().

    Raises:
        Blocked: Non-canonical, untrusted, unsupported or mismatched state.
    """
    path = canonical_state_path(account, home)
    require(supplied is None or Path(supplied).absolute() == path, 'NONCANONICAL_STATE')
    home_fd = open_trusted_dir(path.parent.parent)
    try:
        parent = os.fstat(home_fd)
        require(parent.st_uid == os.geteuid() and not parent.st_mode & 0o022, 'UNTRUSTED_HOME')
        # Refuse an unsupported filesystem before enrollment creates anything.
        require_supported_filesystem(path.parent.parent)
        if enroll:
            try:
                os.mkdir(path.parent.name, 0o700, dir_fd=home_fd)
            except FileExistsError:
                pass
            os.fsync(home_fd)
        root = private_dir(path.parent)
        try:
            marker = path.name + '.enrolled'
            flags = os.O_NOFOLLOW | os.O_NONBLOCK
            if enroll:
                try:
                    os.stat(path.name, dir_fd=root, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise Blocked('STATE_ALREADY_EXISTS')
                # A new marker is durable before creating state. Failure after
                # this point stays on HOLD; it never allows simple reenrollment.
                fd = os.open(marker, flags | os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                             0o600, dir_fd=root)
                with os.fdopen(fd, 'wb') as file:
                    _owner_file(file.fileno())
                    file.write(jsonbytes(account))
                    file.flush()
                    os.fsync(file.fileno())
                os.fsync(root)
                os.mkdir(path.name, 0o700, dir_fd=root)
                os.fsync(root)
            fd = os.open(marker, flags | os.O_RDONLY, dir_fd=root)
            with os.fdopen(fd, 'rb') as file:
                _owner_file(file.fileno())
                require(file.read(4096) == jsonbytes(account), 'STATE_ACCOUNT_MISMATCH')
            with state(path, account, enroll) as conn:
                yield conn
        finally:
            os.close(root)
    finally:
        os.close(home_fd)


def durability(conn):
    """Require the ledger connection to use fully synchronous, rollback-journal durability."""
    require(conn.execute('PRAGMA synchronous').fetchone() == (3,)
            and conn.execute('PRAGMA journal_mode').fetchone() == ('delete',),
            'STATE_DURABILITY_UNVERIFIED')


@contextmanager
def state(path, account, enroll=False):
    """Lock a private state directory and open its durable, account-bound SQLite ledger.

    Args:
        path: Owner-only state directory on a trusted path and supported filesystem.
        account: Enrolled (subject, email) pair that the ledger must record.
        enroll: Create the ledger and its schema; refused if it already exists.

    Yields:
        The SQLite connection, valid while the exclusive lock is held.

    Raises:
        Blocked: Untrusted or unsupported location, a changed state file,
            unverifiable durability, or another account's ledger.
        OSError: The ledger is missing or locked by another process.
    """
    path = Path(path).absolute()
    directory_fd = private_dir(path)
    lock = os.open('lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    conn = None
    try:
        _owner_file(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if enroll:
            flags |= os.O_CREAT | os.O_EXCL
        database_fd = os.open('ledger.sqlite3', flags, 0o600, dir_fd=directory_fd)
        try:
            _owner_file(database_fd)
            for suffix in ('-journal', '-wal', '-shm'):
                try:
                    sidecar = os.open('ledger.sqlite3' + suffix,
                                      os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                      dir_fd=directory_fd)
                except FileNotFoundError:
                    continue
                try:
                    _owner_file(sidecar)
                finally:
                    os.close(sidecar)
            # SQLite opens by pathname. The trusted ancestor chain keeps other
            # users from swapping it; also require that the name SQLite opens
            # is still the checked file under the locked directory.
            conn = sqlite3.connect(str(path / 'ledger.sqlite3'))
            conn.execute('SELECT count(*) FROM sqlite_master').fetchone()
            checked = os.fstat(database_fd)
            for opened in (os.stat(path / 'ledger.sqlite3', follow_symlinks=False),
                           os.stat('ledger.sqlite3', dir_fd=directory_fd, follow_symlinks=False)):
                require((opened.st_dev, opened.st_ino) == (checked.st_dev, checked.st_ino),
                        'STATE_FILE_CHANGED')
            locked = os.fstat(directory_fd)
            current = os.stat(path, follow_symlinks=False)
            require((current.st_dev, current.st_ino) == (locked.st_dev, locked.st_ino),
                    'STATE_FILE_CHANGED')
        finally:
            os.close(database_fd)
        conn.execute('PRAGMA journal_mode=DELETE')
        conn.execute('PRAGMA synchronous=EXTRA')
        durability(conn)
        if enroll:
            conn.executescript("""
            CREATE TABLE account (binding TEXT NOT NULL);
            CREATE TABLE managed (rule TEXT PRIMARY KEY, remote TEXT UNIQUE, body TEXT);
            CREATE TABLE intent (single INTEGER PRIMARY KEY CHECK(single=1), info TEXT);
            CREATE TABLE tombstone (rule TEXT PRIMARY KEY, payload TEXT UNIQUE);
            CREATE TABLE history (serial INTEGER PRIMARY KEY, status TEXT, info TEXT);
            """)
            with conn:
                conn.execute('INSERT INTO account VALUES (?)', (jsonbytes(account).decode(),))
            os.fsync(directory_fd)
        require(conn.execute('SELECT binding FROM account').fetchall()
                == [(jsonbytes(account).decode(),)], 'STATE_ACCOUNT_MISMATCH')
        yield conn
    finally:
        if conn is not None:
            conn.close()
        os.close(lock)
        os.close(directory_fd)


def _owner_file(fd):
    """Require an open descriptor to be a single-link regular file owned by this user with mode 0600."""
    file_status = os.fstat(fd)
    require(stat.S_ISREG(file_status.st_mode) and file_status.st_uid == os.geteuid()
            and stat.S_IMODE(file_status.st_mode) == 0o600 and file_status.st_nlink == 1,
            'PRIVATE_FILE_REQUIRED')


def managed_rows(conn):
    """Return the owned remote filters recorded in the ledger, keyed by logical rule key."""
    return {rule: {'id': remote, 'body': json.loads(body)}
            for rule, remote, body in conn.execute('SELECT rule,remote,body FROM managed')}


def pending(conn):
    """Return the prepared but unsettled operation from the ledger, or None."""
    row = conn.execute('SELECT info FROM intent').fetchone()
    return json.loads(row[0]) if row else None


def verify_account(api, account):
    """Require the live Google identity to equal the enrolled account."""
    require(api.identity() == account, 'ACCOUNT_MISMATCH')


def store_backup(path, plan_value):
    """Durably write and verify a private, exclusive backup of the plan and the remote snapshot."""
    path = Path(path).absolute()
    directory_fd = private_dir(path.parent)
    record = {'plan_sha256': digest(plan_value), 'account': plan_value['account'],
              'snapshot': plan_value['before'], 'managed': plan_value['managed']}
    data = jsonbytes(record) + b'\n'
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory_fd)
        with os.fdopen(fd, 'wb') as backup_file:
            _owner_file(backup_file.fileno())
            backup_file.write(data)
            backup_file.flush()
            os.fsync(backup_file.fileno())
        os.fsync(directory_fd)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        with os.fdopen(fd, 'rb') as backup_file:
            _owner_file(backup_file.fileno())
            require(backup_file.read(len(data) + 1) == data, 'BACKUP_VERIFICATION_FAILED')
    finally:
        os.close(directory_fd)


def prepare(conn, op):
    """Durably record the intent (and, for a create, its reservation) before the remote write is sent."""
    durability(conn)
    raw = jsonbytes(op).decode()
    with conn:
        conn.execute('INSERT INTO intent VALUES (1,?)', (raw,))
        if op['kind'] == 'create':
            conn.execute('INSERT INTO tombstone VALUES (?,?)', (op['key'], digest(op['body'])))
        conn.execute("INSERT INTO history(status,info) VALUES ('prepared',?)", (raw,))


def release_not_sent(conn, op):
    """Atomically undo a prepared intent whose write the transport proved was not sent.

    Removes the intent and, for a create, the reservation row that prepare()
    inserted, and records 'not_sent' in the history. The manifest is never
    touched, so ownership is unchanged.

    Raises:
        Blocked: The pending intent or reservation is not exactly the one
            prepared for this operation; the HOLD then stays in place.
    """
    durability(conn)
    with conn:
        require(pending(conn) == op, 'NOT_SENT_INTENT_MISMATCH')
        if op['kind'] == 'create':
            removed = conn.execute('DELETE FROM tombstone WHERE rule=? AND payload=?',
                                   (op['key'], digest(op['body']))).rowcount
            require(removed == 1, 'NOT_SENT_INTENT_MISMATCH')
        conn.execute("INSERT INTO history(status,info) VALUES ('not_sent',?)",
                     (jsonbytes(op).decode(),))
        conn.execute('DELETE FROM intent WHERE single=1')


def _send_or_release(conn, op, send):
    """Run one prepared write and release its intent only on a proven not-sent failure.

    Args:
        conn: Ledger connection holding the prepared intent for op.
        op: The prepared operation.
        send: Zero-argument callable that performs the single remote write.

    Returns:
        The transport result.

    Raises:
        MutationNotSent: After the intent was released; nothing reached Google.
        BaseException: Any other failure propagates with the intent kept (HOLD).
    """
    try:
        return send()
    except MutationNotSent:
        release_not_sent(conn, op)
        raise


def done(conn, op, remote_id):
    """Settle a completed operation by updating the manifest and history and clearing the intent."""
    raw = jsonbytes({'op': op, 'remote': remote_id}).decode()
    with conn:
        if op['kind'] == 'create':
            conn.execute('INSERT INTO managed VALUES (?,?,?)',
                         (op['key'], remote_id, jsonbytes(op['body']).decode()))
            conn.execute('DELETE FROM tombstone WHERE rule=?', (op['key'],))
        else:
            changed = conn.execute('DELETE FROM managed WHERE rule=? AND remote=? AND body=?',
                                   (op['key'], remote_id, jsonbytes(op['body']).decode())).rowcount
            require(changed == 1, 'MANIFEST_OWNERSHIP_MISMATCH')
        conn.execute("INSERT INTO history(status,info) VALUES ('settled',?)", (raw,))
        conn.execute('DELETE FROM intent WHERE single=1')


def recover(api, conn, account):
    """Settle a pending delete locally only when the remote snapshot proves it completed; creates always stay on HOLD."""
    verify_account(api, account)
    op = pending(conn)
    if not op:
        return 'NO_PENDING'
    require(op['kind'] == 'delete', 'AMBIGUOUS_CREATE_HOLD')
    require(list(account) == op['account'] and managed_rows(conn).get(op['key'])
            == {'id': op['id'], 'body': op['body']}, 'MANIFEST_OWNERSHIP_MISMATCH')
    require(pull(api) == op['after'], 'AMBIGUOUS_DELETE_HOLD')
    verify_account(api, account)
    done(conn, op, op['id'])
    return 'DELETE_SETTLED_LOCAL_ONLY'


def apply(api, conn, account, rules, route, confirmation, backup_path):
    """Execute a digest-confirmed plan one write-ahead operation at a time and return the operation count."""
    verify_account(api, account)
    require(pending(conn) is None, 'PENDING_OPERATION_HOLD')
    initial = pull(api)
    confirmed_plan = plan(rules, route, account, initial, managed_rows(conn))
    require(confirmation == digest(confirmed_plan), 'PLAN_CHANGED_OR_NOT_CONFIRMED')
    operations = confirmed_plan['create'] + confirmed_plan['delete']
    if not operations:
        return 0
    blocked = conn.execute('SELECT rule,payload FROM tombstone').fetchall()
    for create_operation in confirmed_plan['create']:
        require(not any(blocked_key == create_operation['key']
                        or blocked_digest == digest(create_operation['body'])
                        for blocked_key, blocked_digest in blocked),
                'AMBIGUOUS_CREATE_HOLD')
    store_backup(backup_path, confirmed_plan)
    expected = initial
    # A replacement temporarily stores two rows under different internal keys.
    for create in confirmed_plan['create']:
        require(pull(api) == expected, 'SNAPSHOT_CHANGED')
        old = next((candidate for candidate in confirmed_plan['delete']
                    if candidate['key'] == create['key']), None)
        op = dict(create, kind='create', account=list(account), before=expected)
        if old:
            op['old'] = old
        prepare(conn, op)
        result = _send_or_release(conn, op, lambda: api.create_filter(op['body'], account))
        remote_id = result.get('id') if isinstance(result, dict) else None
        require(isinstance(remote_id, str) and bool(remote_id) and remote_id not in expected['filters']
                and result == {'id': remote_id, **op['body']}, 'CREATE_RESPONSE_UNCERTAIN')
        after = {**expected, 'filters': {**expected['filters'], remote_id: op['body']}}
        require(pull(api) == after, 'CREATE_RESULT_UNCERTAIN')
        if old:
            # Archive the prior owned row under a unique internal key; it stays
            # managed if execution stops and is removed only by an exact delete.
            with conn:
                stored = _archive_key(old['key'], old['id'])
                changed = conn.execute('UPDATE managed SET rule=? WHERE rule=? AND remote=?',
                                       (stored, old['key'], old['id'])).rowcount
                require(changed == 1, 'MANIFEST_OWNERSHIP_MISMATCH')
                _settle_create(conn, op, remote_id)
        else:
            done(conn, op, remote_id)
        expected = after
    for delete in confirmed_plan['delete']:
        require(pull(api) == expected, 'SNAPSHOT_CHANGED')
        remote_id = delete['id']
        require(api.get_filter(remote_id) == {'id': remote_id, **delete['body']},
                'DELETE_OWNERSHIP_UNVERIFIED')
        after = {**expected, 'filters': {filter_id: body for filter_id, body in expected['filters'].items()
                                         if filter_id != remote_id}}
        op = dict(delete, kind='delete', account=list(account), before=expected, after=after)
        if any(create_operation['key'] == op['key'] for create_operation in confirmed_plan['create']):
            op['key'] = _archive_key(op['key'], remote_id)
        require(managed_rows(conn).get(op['key']) == {'id': remote_id, 'body': op['body']},
                'DELETE_OWNERSHIP_UNVERIFIED')
        prepare(conn, op)
        _send_or_release(conn, op, lambda: api.delete_filter(remote_id, account))
        require(pull(api) == after, 'DELETE_RESULT_UNCERTAIN')
        done(conn, op, remote_id)
        expected = after
    return len(operations)


def _archive_key(key, remote_id):
    """Return the unique internal ledger key under which a replaced owned filter stays managed."""
    return 'prior:' + digest([key, remote_id])


def _settle_create(conn, op, remote_id):
    """Record a confirmed create in the manifest and history inside the caller's transaction."""
    conn.execute('INSERT INTO managed VALUES (?,?,?)',
                 (op['key'], remote_id, jsonbytes(op['body']).decode()))
    conn.execute('DELETE FROM tombstone WHERE rule=?', (op['key'],))
    conn.execute("INSERT INTO history(status,info) VALUES ('settled',?)",
                 (jsonbytes({'op': op, 'remote': remote_id}).decode(),))
    conn.execute('DELETE FROM intent WHERE single=1')

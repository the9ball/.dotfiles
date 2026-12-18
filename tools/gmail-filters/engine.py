"""A conservative Gmail filter planner and write-ahead executor."""
import hashlib
import json
import sqlite3
import stat
import os
import fcntl
import pwd
from pathlib import Path
from contextlib import contextmanager

from offline import open_dir_nofollow, require_private_dir



CAP = 1000
RULE_FIELDS = {'vault_id', 'item_id', 'address', 'sources', 'label', 'attestation'}


class Blocked(Exception):
    """Always raised with a fixed, non-sensitive reason."""


def require(ok, reason):
    if not ok:
        raise Blocked(reason)


def jsonbytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                      separators=(',', ':')).encode('ascii')


def digest(value):
    return hashlib.sha256(jsonbytes(value)).hexdigest()


def pull(api):
    rows, labels = api.list_filters(), api.list_labels()
    filters = {}
    for item in rows:
        require(isinstance(item, dict) and isinstance(item.get('id'), str)
                and bool(item['id']) and item['id'] not in filters, 'FILTER_SNAPSHOT_INVALID')
        filters[item['id']] = {k: v for k, v in item.items() if k != 'id'}
    user_labels, ids = {}, set()
    for item in labels:
        require(isinstance(item, dict) and item.get('type') in ('user', 'system')
                and all(isinstance(item.get(k), str) and item[k] for k in ('id', 'name'))
                and item['id'] not in ids, 'LABEL_SNAPSHOT_INVALID')
        ids.add(item['id'])
        if item['type'] == 'user':
            require(item['name'] not in user_labels, 'LABEL_SNAPSHOT_INVALID')
            user_labels[item['name']] = item['id']
    return {'filters': filters, 'labels': user_labels}


def owned_key(rule):
    # One managed slot per confirmed literal address and provenance. Changing the
    # label is a replacement; different addresses remain separate unless removed.
    return digest([rule['vault_id'], rule['item_id'], rule['address']])


def plan(rules, route, account, snapshot, managed):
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
                and all(isinstance(s, str) and s in {'username', 'email_field', 'text_field'} for s in row['sources'])
                and len(row['sources']) == len(set(row['sources'])), 'RULE_INVALID')
        condition = {'to': row['address']}
        attest = row['attestation']
        require(isinstance(attest, dict) and set(attest) == {
            'sub', 'email', 'condition', 'route', 'positive', 'negative', 'bcc'
        } and (attest['sub'], attest['email']) == account
            and attest['route'] == route and attest['condition'] == condition
            and all(isinstance(attest[k], str) and 0 < len(attest[k].strip()) <= 512
                    for k in ('positive', 'negative', 'bcc')), 'ATTESTATION_INVALID')
        payload = {'criteria': condition,
                   'action': {'addLabelIds': [snapshot['labels'][row['label']]]}}
        key, ph = owned_key(row), digest(payload)
        require(key not in desired and ph not in payloads, 'DUPLICATE_RULE')
        payloads.add(ph)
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


def private_dir(path):
    fd = open_dir_nofollow(path)
    try:
        require_private_dir(fd)
        return fd
    except BaseException:
        os.close(fd)
        raise


def canonical_state_path(account, home=None):
    # The OS account database, not HOME or a CLI flag, selects production state.
    home = Path(pwd.getpwuid(os.geteuid()).pw_dir) if home is None else Path(home)
    key = digest(account[0])
    return home / '.gmail-filters' / key


@contextmanager
def account_state(account, enroll=False, supplied=None, home=None):
    path = canonical_state_path(account, home)
    require(supplied is None or Path(supplied).absolute() == path, 'NONCANONICAL_STATE')
    home_fd = open_dir_nofollow(path.parent.parent)
    try:
        parent = os.fstat(home_fd)
        require(parent.st_uid == os.geteuid() and not parent.st_mode & 0o022, 'UNTRUSTED_HOME')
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
    require(conn.execute('PRAGMA synchronous').fetchone() == (3,)
            and conn.execute('PRAGMA journal_mode').fetchone() == ('delete',),
            'STATE_DURABILITY_UNVERIFIED')


@contextmanager
def state(path, account, enroll=False):
    path = Path(path).absolute()
    d = private_dir(path)
    lock = os.open('lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=d)
    conn = None
    try:
        _owner_file(lock)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
        if enroll:
            flags |= os.O_CREAT | os.O_EXCL
        dbfd = os.open('ledger.sqlite3', flags, 0o600, dir_fd=d)
        try:
            _owner_file(dbfd)
        finally:
            os.close(dbfd)
        for suffix in ('-journal', '-wal', '-shm'):
            try:
                sidecar = os.open('ledger.sqlite3' + suffix,
                                  os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
            except FileNotFoundError:
                continue
            try:
                _owner_file(sidecar)
            finally:
                os.close(sidecar)
        conn = sqlite3.connect(str(path / 'ledger.sqlite3'))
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
            os.fsync(d)
        require(conn.execute('SELECT binding FROM account').fetchall()
                == [(jsonbytes(account).decode(),)], 'STATE_ACCOUNT_MISMATCH')
        yield conn
    finally:
        if conn is not None:
            conn.close()
        os.close(lock)
        os.close(d)


def _owner_file(fd):
    st = os.fstat(fd)
    require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1, 'PRIVATE_FILE_REQUIRED')


def managed_rows(conn):
    return {rule: {'id': remote, 'body': json.loads(body)}
            for rule, remote, body in conn.execute('SELECT rule,remote,body FROM managed')}


def pending(conn):
    row = conn.execute('SELECT info FROM intent').fetchone()
    return json.loads(row[0]) if row else None


def verify_account(api, account):
    require(api.identity() == account, 'ACCOUNT_MISMATCH')


def store_backup(path, plan_value):
    path = Path(path).absolute()
    d = private_dir(path.parent)
    record = {'plan_sha256': digest(plan_value), 'account': plan_value['account'],
              'snapshot': plan_value['before'], 'managed': plan_value['managed']}
    data = jsonbytes(record) + b'\n'
    try:
        fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=d)
        with os.fdopen(fd, 'wb') as f:
            _owner_file(f.fileno())
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.fsync(d)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=d)
        with os.fdopen(fd, 'rb') as f:
            _owner_file(f.fileno())
            require(f.read(len(data) + 1) == data, 'BACKUP_VERIFICATION_FAILED')
    finally:
        os.close(d)


def prepare(conn, op):
    durability(conn)
    raw = jsonbytes(op).decode()
    with conn:
        conn.execute('INSERT INTO intent VALUES (1,?)', (raw,))
        if op['kind'] == 'create':
            conn.execute('INSERT INTO tombstone VALUES (?,?)', (op['key'], digest(op['body'])))
        conn.execute("INSERT INTO history(status,info) VALUES ('prepared',?)", (raw,))


def done(conn, op, rid):
    raw = jsonbytes({'op': op, 'remote': rid}).decode()
    with conn:
        if op['kind'] == 'create':
            conn.execute('INSERT INTO managed VALUES (?,?,?)',
                         (op['key'], rid, jsonbytes(op['body']).decode()))
            conn.execute('DELETE FROM tombstone WHERE rule=?', (op['key'],))
        else:
            changed = conn.execute('DELETE FROM managed WHERE rule=? AND remote=? AND body=?',
                                   (op['key'], rid, jsonbytes(op['body']).decode())).rowcount
            require(changed == 1, 'MANIFEST_OWNERSHIP_MISMATCH')
        conn.execute("INSERT INTO history(status,info) VALUES ('settled',?)", (raw,))
        conn.execute('DELETE FROM intent WHERE single=1')


def recover(api, conn, account):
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
    verify_account(api, account)
    require(pending(conn) is None, 'PENDING_OPERATION_HOLD')
    initial = pull(api)
    p = plan(rules, route, account, initial, managed_rows(conn))
    require(confirmation == digest(p), 'PLAN_CHANGED_OR_NOT_CONFIRMED')
    operations = p['create'] + p['delete']
    if not operations:
        return 0
    blocked = conn.execute('SELECT rule,payload FROM tombstone').fetchall()
    for c in p['create']:
        require(not any(k == c['key'] or h == digest(c['body']) for k, h in blocked),
                'AMBIGUOUS_CREATE_HOLD')
    store_backup(backup_path, p)
    expected = initial
    # A replacement temporarily stores two rows under different internal keys.
    for create in p['create']:
        require(pull(api) == expected, 'SNAPSHOT_CHANGED')
        old = next((x for x in p['delete'] if x['key'] == create['key']), None)
        op = dict(create, kind='create', account=list(account), before=expected)
        if old:
            op['old'] = old
        prepare(conn, op)
        result = api.create_filter(op['body'], account)
        rid = result.get('id') if isinstance(result, dict) else None
        require(isinstance(rid, str) and bool(rid) and rid not in expected['filters']
                and result == {'id': rid, **op['body']}, 'CREATE_RESPONSE_UNCERTAIN')
        after = {**expected, 'filters': {**expected['filters'], rid: op['body']}}
        require(pull(api) == after, 'CREATE_RESULT_UNCERTAIN')
        if old:
            # Archive the prior owned row under a unique internal key; it stays
            # managed if execution stops and is removed only by an exact delete.
            with conn:
                stored = _archive_key(old['key'], old['id'])
                changed = conn.execute('UPDATE managed SET rule=? WHERE rule=? AND remote=?',
                                       (stored, old['key'], old['id'])).rowcount
                require(changed == 1, 'MANIFEST_OWNERSHIP_MISMATCH')
                _settle_create(conn, op, rid)
        else:
            done(conn, op, rid)
        expected = after
    for delete in p['delete']:
        require(pull(api) == expected, 'SNAPSHOT_CHANGED')
        rid = delete['id']
        require(api.get_filter(rid) == {'id': rid, **delete['body']},
                'DELETE_OWNERSHIP_UNVERIFIED')
        after = {**expected, 'filters': {k: v for k, v in expected['filters'].items() if k != rid}}
        op = dict(delete, kind='delete', account=list(account), before=expected, after=after)
        if any(c['key'] == op['key'] for c in p['create']):
            op['key'] = _archive_key(op['key'], rid)
        require(managed_rows(conn).get(op['key']) == {'id': rid, 'body': op['body']},
                'DELETE_OWNERSHIP_UNVERIFIED')
        prepare(conn, op)
        api.delete_filter(rid, account)
        require(pull(api) == after, 'DELETE_RESULT_UNCERTAIN')
        done(conn, op, rid)
        expected = after
    return len(operations)


def _archive_key(key, rid):
    return 'prior:' + digest([key, rid])


def _settle_create(conn, op, rid):
    conn.execute('INSERT INTO managed VALUES (?,?,?)',
                 (op['key'], rid, jsonbytes(op['body']).decode()))
    conn.execute('DELETE FROM tombstone WHERE rule=?', (op['key'],))
    conn.execute("INSERT INTO history(status,info) VALUES ('settled',?)",
                 (jsonbytes({'op': op, 'remote': rid}).decode(),))
    conn.execute('DELETE FROM intent WHERE single=1')

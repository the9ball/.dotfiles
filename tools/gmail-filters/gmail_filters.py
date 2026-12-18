#!/usr/bin/env python3
"""Privacy-scoped Gmail filter CLI."""
import argparse
import sqlite3
import sys

import engine
import offline
import oauth


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    cmds = p.add_subparsers(dest='cmd', required=True)
    x = cmds.add_parser('extract')
    for a in ('vault', 'vault-id', 'domain', 'output'):
        x.add_argument('--' + a, required=True)
    x.add_argument('--include-subdomains', action='store_true')
    x = cmds.add_parser('reconcile')
    for a in ('scan', 'rules', 'output'):
        x.add_argument('--' + a, required=True)
    x.add_argument('--proposed-rules')
    for name in ('enroll', 'pull', 'diff', 'backup', 'apply', 'recover'):
        x = cmds.add_parser(name)
        x.add_argument('--client', required=True)
        x.add_argument('--account', required=True)
        if name != 'pull':
            x.add_argument('--state', help=argparse.SUPPRESS)
        if name == 'enroll':
            x.add_argument('--first-ever', action='store_true', required=True)
        if name != 'enroll':
            x.add_argument('--subject', required=True)
        if name in ('diff', 'backup', 'apply'):
            x.add_argument('--rules', required=True)
            x.add_argument('--route', required=True)
            x.add_argument('--output')
        if name == 'pull':
            x.add_argument('--output', required=True)
        if name == 'apply':
            mode = x.add_mutually_exclusive_group()
            mode.add_argument('--dry-run', action='store_true')
            mode.add_argument('--execute', action='store_true')
            x.add_argument('--confirm-sha256')
            x.add_argument('--backup-file')
    return p


def run(args, login=oauth.login, *, home=None):
    if args.cmd == 'extract':
        scan = offline.extract(offline.read_json(args.vault), vault_id=args.vault_id,
                               domain=args.domain, include_subdomains=args.include_subdomains)
        offline.write_private(args.output, scan)
        return
    if args.cmd == 'reconcile':
        proposed = offline.read_json(args.proposed_rules) if args.proposed_rules else None
        result = offline.reconcile(offline.read_json(args.scan), offline.read_json(args.rules),
                                   proposed_rules=proposed)
        offline.write_private(args.output, result)
        return
    if args.cmd in ('diff', 'backup', 'apply'):
        rules = offline.read_json(args.rules)
        offline.validate_rules(rules)
        if args.cmd == 'apply' and args.execute:
            engine.require(args.confirm_sha256 and args.backup_file and not args.output,
                           'CONFIRMATION_AND_BACKUP_REQUIRED')
        else:
            engine.require(args.output, 'PRIVATE_OUTPUT_REQUIRED')
    expected = None if args.cmd == 'enroll' else (args.subject, args.account)
    api = login(args.client, expected_account=expected)
    account = api.identity()
    engine.require(account[1] == args.account and (expected is None or account == expected),
                   'ACCOUNT_MISMATCH')
    if args.cmd == 'pull':
        offline.write_private(args.output, {'account': list(account), **engine.pull(api)})
        return
    with engine.account_state(account, enroll=args.cmd == 'enroll',
                              supplied=args.state, home=home) as conn:
        if args.cmd == 'enroll':
            # Stable subject is disclosed only to the interactive operator.
            print(account[0])
            return
        if args.cmd == 'recover':
            print(engine.recover(api, conn, account))
            return
        if args.cmd == 'apply' and args.execute:
            print('Operations settled:', engine.apply(api, conn, account, rules, args.route,
                                                       args.confirm_sha256, args.backup_file))
            return
        engine.require(engine.pending(conn) is None, 'PENDING_OPERATION_HOLD')
        p = engine.plan(rules, args.route, account, engine.pull(api), engine.managed_rows(conn))
        if args.cmd == 'backup':
            engine.store_backup(args.output, p)
        else:
            sha = engine.digest(p)
            offline.write_private(args.output, {'plan_sha256': sha, 'plan': p})
            print(sha)


def main(argv=None):
    try:
        run(parser().parse_args(argv))
        return 0
    except (offline.InputError, oauth.OAuthError, engine.Blocked) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        print('INPUT_STATE_OR_SERVICE_FAILURE', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('INTERRUPTED', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())

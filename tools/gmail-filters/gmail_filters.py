#!/usr/bin/env python3
"""Privacy-scoped Gmail filter CLI."""
import argparse
import sqlite3
import sys

import engine
import offline
import oauth


def parser():
    """Build the command line parser with one subparser per subcommand."""
    argument_parser = argparse.ArgumentParser(description=__doc__)
    subcommands = argument_parser.add_subparsers(dest='cmd', required=True)
    subparser = subcommands.add_parser('extract')
    for option_name in ('vault', 'vault-id', 'domain', 'output'):
        subparser.add_argument('--' + option_name, required=True)
    subparser.add_argument('--include-subdomains', action='store_true')
    subparser = subcommands.add_parser('reconcile')
    for option_name in ('scan', 'rules', 'output'):
        subparser.add_argument('--' + option_name, required=True)
    subparser.add_argument('--proposed-rules')
    for name in ('enroll', 'pull', 'diff', 'backup', 'apply', 'recover'):
        subparser = subcommands.add_parser(name)
        subparser.add_argument('--client', required=True)
        subparser.add_argument('--account', required=True)
        if name != 'pull':
            subparser.add_argument('--state', help=argparse.SUPPRESS)
        if name == 'enroll':
            subparser.add_argument('--first-ever', action='store_true', required=True)
        if name != 'enroll':
            subparser.add_argument('--subject', required=True)
        if name in ('diff', 'backup', 'apply'):
            subparser.add_argument('--rules', required=True)
            subparser.add_argument('--route', required=True)
            subparser.add_argument('--evidence', required=True)
            subparser.add_argument('--output')
        if name == 'pull':
            subparser.add_argument('--output', required=True)
        if name == 'apply':
            mode = subparser.add_mutually_exclusive_group()
            mode.add_argument('--dry-run', action='store_true')
            mode.add_argument('--execute', action='store_true')
            subparser.add_argument('--confirm-sha256')
            subparser.add_argument('--backup-file')
    return argument_parser


def run(args, login=oauth.login, *, home=None):
    """Execute one parsed subcommand; login and home are injectable for tests."""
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
        # Missing or altered evidence stops before login, so before any mutation.
        offline.verify_evidence(rules, args.evidence)
        # Rules attested for another account or route never start a login.
        engine.require(all((rule['attestation']['sub'], rule['attestation']['email'],
                            rule['attestation']['route']) == (args.subject, args.account, args.route)
                           for rule in rules), 'ATTESTATION_INVALID')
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
        built_plan = engine.plan(rules, args.route, account, engine.pull(api),
                                 engine.managed_rows(conn))
        if args.cmd == 'backup':
            engine.store_backup(args.output, built_plan)
        else:
            plan_sha256 = engine.digest(built_plan)
            offline.write_private(args.output, {'plan_sha256': plan_sha256, 'plan': built_plan})
            print(plan_sha256)


def main(argv=None):
    """Run the CLI and map failures to fixed, non-sensitive messages and exit codes."""
    try:
        run(parser().parse_args(argv))
        return 0
    except (offline.InputError, oauth.OAuthError, engine.Blocked) as error:
        print(str(error), file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
        print('INPUT_STATE_OR_SERVICE_FAILURE', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('INTERRUPTED', file=sys.stderr)
        return 130
    except Exception:
        # Any other failure still prints only a fixed code, never a traceback.
        print('INPUT_STATE_OR_SERVICE_FAILURE', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())

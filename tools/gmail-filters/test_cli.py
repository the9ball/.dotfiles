import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import engine
import gmail_filters
from test_engine import ACCOUNT, OTHER, Fake, ITEM, VAULT, rule, supported_filesystem

SCRIPT = Path(__file__).with_name('gmail_filters.py')


def evidence_rule(directory, route='route-v1', overrides=None):
    """Write private evidence records for rule() and return the rule bound to their digests.

    Args:
        directory: Parent directory; an owner-only 'evidence' directory is created in it.
        route: Route revision the records are bound to.
        overrides: Optional {kind: {field: value}} changes applied to a record.

    Returns:
        (rule, evidence directory path).
    """
    evidence = Path(directory) / 'evidence'
    evidence.mkdir(mode=0o700, exist_ok=True)
    confirmed = rule()
    results = {'positive': 'matched', 'negative': 'not_matched', 'bcc': 'matched'}
    for kind, result in results.items():
        record = {'kind': kind, 'result': result, 'sub': ACCOUNT[0], 'email': ACCOUNT[1],
                  'condition': {'to': confirmed['address']}, 'route': route,
                  'checked_on': '2026-12-01'}
        record.update((overrides or {}).get(kind, {}))
        data = json.dumps(record, sort_keys=True).encode()
        digest = hashlib.sha256(data).hexdigest()
        path = evidence / (digest + '.json')
        path.write_bytes(data)
        path.chmod(0o600)
        confirmed['attestation'][kind] = 'sha256:' + digest
    return confirmed, evidence


class ActualCLI(unittest.TestCase):
    def invoke(self, *args):
        """Run the CLI script in a subprocess with a short timeout and return the completed process."""
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False, timeout=5,
                              env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})

    def test_extract_and_reconcile_private_subprocess(self):
        """Extract and reconcile run as a real process and never emit secret vault fields."""
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            raw, scan, rules, output = [directory / name for name in ('raw', 'scan', 'rules', 'result')]
            raw.write_text(json.dumps({'encrypted': False, 'items': [{'type': 1, 'id': ITEM,
                'name': 'secret-name-sentinel', 'login': {'username': 'A+x@example.test',
                    'password': 'secret-pass-sentinel', 'totp': 'secret-totp-sentinel'},
                'fields': [{'type': 1, 'name': 'secret-hidden-name',
                            'value': 'secret-hidden@example.test'}]}]}))
            extraction = self.invoke('extract', '--vault', raw, '--vault-id', VAULT, '--domain',
                                     'example.test', '--output', scan)
            self.assertEqual(extraction.returncode, 0, extraction.stderr)
            self.assertIn('A+x@example.test', scan.read_text())
            self.assertNotIn('secret-', extraction.stdout + extraction.stderr + scan.read_text())
            self.assertEqual(scan.stat().st_mode & 0o777, 0o600)
            rules.write_text(json.dumps([rule()]))
            reconciliation = self.invoke('reconcile', '--scan', scan, '--rules', rules,
                                         '--output', output)
            self.assertEqual(reconciliation.returncode, 0, reconciliation.stderr)
            self.assertNotIn('secret-',
                             reconciliation.stdout + reconciliation.stderr + output.read_text())

    def test_rejected_malformed_input_no_leak_or_partial_output(self):
        """Malformed input fails without leaking its content or leaving partial output."""
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            raw, output = directory / 'raw', directory / 'output'
            raw.write_bytes(b'{"secret-failure-sentinel":1,"secret-failure-sentinel":2}')
            result = self.invoke('extract', '--vault', raw, '--vault-id', VAULT, '--domain',
                                 'example.test', '--output', output)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('secret-failure-sentinel', result.stdout + result.stderr)
            self.assertFalse(output.exists())

    def test_fifo_input_and_symlink_output_path_rejected(self):
        """A FIFO input and an output path through a symlink are both rejected."""
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            raw, real, link = directory / 'raw', directory / 'real', directory / 'link'
            real.mkdir(mode=0o700)
            link.symlink_to(real, target_is_directory=True)
            os.mkfifo(raw, 0o600)
            base = ['extract', '--vault', raw, '--vault-id', VAULT, '--domain', 'example.test']
            result = self.invoke(*base, '--output', directory / 'result')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((directory / 'result').exists())
            raw.unlink()
            raw.write_text('{"encrypted":false,"items":[]}')
            result = self.invoke(*base, '--output', link / 'result')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((real / 'result').exists())

    def test_actual_command_handlers_with_fake_provider(self):
        """The real enroll, dry-run and execute handlers work end to end against the fake."""
        supported_filesystem(self)
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            directory = Path(directory)
            api = Fake()

            def login(path, expected_account):
                """Return the fake provider instead of starting an interactive login."""
                return api

            rules, planfile, backup = [directory / name for name in ('rules', 'plan', 'backup')]
            confirmed, evidence = evidence_rule(directory)
            rules.write_text(json.dumps([confirmed]))
            cli = gmail_filters.parser()
            shared = ['--client', 'synthetic-injected', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=directory)
            signed = [*shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                      '--route', 'route-v1', '--evidence', str(evidence)]
            gmail_filters.run(cli.parse_args(['apply', *signed, '--dry-run', '--output',
                                             str(planfile)]), login, home=directory)
            self.assertEqual(api.calls, [])
            plan_sha256 = json.loads(planfile.read_text())['plan_sha256']
            gmail_filters.run(cli.parse_args(['apply', *signed, '--execute', '--confirm-sha256',
                                             plan_sha256, '--backup-file', str(backup)]), login, home=directory)
            self.assertEqual(api.calls, ['create'])
            self.assertEqual(json.loads(backup.read_text())['plan_sha256'], plan_sha256)


    def test_online_account_mismatch_is_fixed_and_private(self):
        """A wrong signed account stops with a fixed code that leaks no input values."""
        supported_filesystem(self)
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()) as out:
            directory = Path(directory)
            api = Fake()

            def login(path, expected_account):
                """Return the fake provider instead of starting an interactive login."""
                return api

            rules = directory / 'rules'
            confirmed, evidence = evidence_rule(directory)
            rules.write_text(json.dumps([confirmed]))
            cli = gmail_filters.parser()
            shared = ['--client', 'secret-client-sentinel', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=directory)
            api.account = OTHER
            args = cli.parse_args(['diff', *shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                                   '--route', 'route-v1', '--evidence', str(evidence),
                                   '--output', str(directory / 'plan')])
            with self.assertRaises(gmail_filters.engine.Blocked) as raised:
                gmail_filters.run(args, login, home=directory)
            self.assertEqual(str(raised.exception), 'ACCOUNT_MISMATCH')
            self.assertNotIn('secret-', out.getvalue())
            self.assertEqual(api.calls, [])
            self.assertFalse((directory / 'plan').exists())

    def test_missing_altered_or_replayed_evidence_stops_before_login(self):
        """Evidence that is missing, edited, bound elsewhere or wrong stops before any login."""
        def remove_positive(evidence, confirmed):
            """Delete the positive record."""
            (evidence / (confirmed['attestation']['positive'][7:] + '.json')).unlink()

        def edit_negative(evidence, confirmed):
            """Change the negative record's bytes after it was referenced."""
            path = evidence / (confirmed['attestation']['negative'][7:] + '.json')
            path.write_bytes(path.read_bytes().replace(b'2026-12-01', b'2026-12-02'))

        cases = {
            'missing': ({}, 'route-v1', remove_positive, 'evidence_missing'),
            'edited': ({}, 'route-v1', edit_negative, 'evidence_digest_mismatch'),
            'other-route': ({}, 'route-v0', None, 'evidence_binding_mismatch'),
            'other-condition': ({'bcc': {'condition': {'to': 'other@example.test'}}}, 'route-v1',
                                None, 'evidence_binding_mismatch'),
            'wrong-result': ({'negative': {'result': 'matched'}}, 'route-v1', None,
                             'evidence_binding_mismatch'),
            'wrong-kind': ({'positive': {'kind': 'negative'}}, 'route-v1', None,
                           'evidence_binding_mismatch'),
        }
        for name, (overrides, route, damage, reason) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory() as directory:
                directory = Path(directory)
                confirmed, evidence = evidence_rule(directory, route, overrides)
                if route != 'route-v1':
                    confirmed['attestation']['route'] = 'route-v1'
                if damage:
                    damage(evidence, confirmed)
                rules = directory / 'rules'
                rules.write_text(json.dumps([confirmed]))
                logins = []

                def login(path, expected_account):
                    """Record that a login was attempted."""
                    logins.append(path)
                    raise AssertionError('login must not start')

                args = gmail_filters.parser().parse_args([
                    'diff', '--client', 'synthetic-injected', '--account', ACCOUNT[1],
                    '--subject', ACCOUNT[0], '--rules', str(rules), '--route', 'route-v1',
                    '--evidence', str(evidence), '--output', str(directory / 'plan')])
                with self.assertRaises(gmail_filters.offline.InputError) as raised:
                    gmail_filters.run(args, login, home=directory)
                self.assertEqual(str(raised.exception), reason)
                self.assertEqual(logins, [])

    def signed_arguments(self, directory, *extra, route='route-v1'):
        """Write an evidence-bound rule and return diff/apply arguments for it."""
        confirmed, evidence = evidence_rule(directory)
        rules = Path(directory) / 'rules'
        rules.write_text(json.dumps([confirmed]))
        return ['--client', 'synthetic-injected', '--account', ACCOUNT[1],
                '--subject', ACCOUNT[0], '--rules', str(rules), '--route', route,
                '--evidence', str(evidence), *extra], evidence

    def refuse_before_login(self, arguments, reason, error_type):
        """Assert that running the arguments fails with the reason and never logs in."""
        def login(path, expected_account):
            """Fail the test if a login is attempted."""
            raise AssertionError('login must not start')

        with self.assertRaises(error_type) as raised:
            gmail_filters.run(gmail_filters.parser().parse_args(arguments), login)
        self.assertEqual(str(raised.exception), reason)

    def test_execute_requires_confirmation_and_backup_without_output(self):
        """Execute without its digest or backup, or with an output file, stops before login."""
        with tempfile.TemporaryDirectory() as directory:
            for extra in (['--execute', '--backup-file', 'backup'],
                          ['--execute', '--confirm-sha256', '0' * 64],
                          ['--execute', '--confirm-sha256', '0' * 64, '--backup-file', 'backup',
                           '--output', 'plan']):
                with self.subTest(extra=extra):
                    arguments, _ = self.signed_arguments(directory, *extra)
                    self.refuse_before_login(['apply', *arguments],
                                             'CONFIRMATION_AND_BACKUP_REQUIRED', engine.Blocked)

    def test_evidence_directory_and_records_must_be_private(self):
        """A group-readable evidence directory or record is treated as missing evidence."""
        with tempfile.TemporaryDirectory() as directory:
            arguments, evidence = self.signed_arguments(directory, '--output', 'plan')
            evidence.chmod(0o750)
            self.refuse_before_login(['diff', *arguments], 'evidence_missing',
                                     gmail_filters.offline.InputError)
            evidence.chmod(0o700)
            next(evidence.iterdir()).chmod(0o640)
            self.refuse_before_login(['diff', *arguments], 'evidence_missing',
                                     gmail_filters.offline.InputError)

    def test_rules_attested_for_another_route_never_log_in(self):
        """Evidence-valid rules attested for another route stop before login."""
        with tempfile.TemporaryDirectory() as directory:
            arguments, _ = self.signed_arguments(directory, '--output', 'plan', route='route-v2')
            self.refuse_before_login(['diff', *arguments], 'ATTESTATION_INVALID', engine.Blocked)

    def test_diff_refuses_during_a_hold(self):
        """After an uncertain create, diff stops with the hold code and plans nothing."""
        supported_filesystem(self)
        with tempfile.TemporaryDirectory() as directory, contextlib.redirect_stdout(io.StringIO()):
            directory = Path(directory)
            api = Fake()

            def login(path, expected_account):
                """Return the fake provider instead of starting an interactive login."""
                return api

            cli = gmail_filters.parser()
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', '--client', 'synthetic-injected',
                                              '--account', ACCOUNT[1]]), login, home=directory)
            arguments, _ = self.signed_arguments(directory, '--output', str(directory / 'plan'))
            gmail_filters.run(cli.parse_args(['diff', *arguments]), login, home=directory)
            plan_sha256 = json.loads((directory / 'plan').read_text())['plan_sha256']
            api.mode = 'lost-create'
            execute = [argument for argument in arguments
                       if argument not in ('--output', str(directory / 'plan'))]
            with self.assertRaises(TimeoutError):
                gmail_filters.run(cli.parse_args(['apply', *execute, '--execute', '--confirm-sha256',
                                                  plan_sha256, '--backup-file',
                                                  str(directory / 'backup')]), login, home=directory)
            (directory / 'plan').unlink()
            with self.assertRaises(engine.Blocked) as raised:
                gmail_filters.run(cli.parse_args(['diff', *arguments]), login, home=directory)
            self.assertEqual(str(raised.exception), 'PENDING_OPERATION_HOLD')
            self.assertFalse((directory / 'plan').exists())

    def test_unexpected_errors_print_only_a_fixed_code(self):
        """An unexpected exception type is reported as a fixed code without a traceback."""
        with patch('gmail_filters.run', side_effect=RuntimeError('secret-sentinel')), \
                contextlib.redirect_stderr(io.StringIO()) as error_output:
            self.assertEqual(gmail_filters.main(['enroll', '--first-ever', '--client', 'c',
                                                  '--account', ACCOUNT[1]]), 1)
        self.assertEqual(error_output.getvalue().strip(), 'INPUT_STATE_OR_SERVICE_FAILURE')

    @unittest.skipUnless(Path('/dev/shm').is_dir(), 'needs a tmpfs at /dev/shm')
    def test_shipped_state_and_backup_paths_refuse_unsupported_filesystems(self):
        """Unpatched enrollment and backup on tmpfs stop before writing anything."""
        script = (
            'import sys, engine\n'
            'home = sys.argv[1]\n'
            'attempts = [\n'
            '    lambda: engine.account_state(("subject", "e@example.test"), enroll=True,\n'
            '                                 home=home).__enter__(),\n'
            '    lambda: engine.store_backup(home + "/backup", {"account": [], "before": {},\n'
            '                                                    "managed": []}),\n'
            ']\n'
            'for attempt in attempts:\n'
            '    try:\n'
            '        attempt()\n'
            '        print("ACCEPTED")\n'
            '    except engine.Blocked as error:\n'
            '        print(error)\n')
        with tempfile.TemporaryDirectory(dir='/dev/shm') as home:
            result = subprocess.run([sys.executable, '-c', script, home], capture_output=True,
                                    text=True, check=False, timeout=10, cwd=SCRIPT.parent,
                                    env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
            self.assertEqual(result.stdout.split(), ['UNSUPPORTED_FILESYSTEM'] * 2, result.stderr)
            self.assertEqual(os.listdir(home), [])


if __name__ == '__main__':
    unittest.main()

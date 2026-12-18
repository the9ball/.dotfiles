import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import gmail_filters
from test_engine import ACCOUNT, OTHER, Fake, ITEM, VAULT, rule, supported_filesystem

SCRIPT = Path(__file__).with_name('gmail_filters.py')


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
            rules.write_text(json.dumps([rule()]))
            cli = gmail_filters.parser()
            shared = ['--client', 'synthetic-injected', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=directory)
            signed = [*shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                      '--route', 'route-v1']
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
            rules.write_text(json.dumps([rule()]))
            cli = gmail_filters.parser()
            shared = ['--client', 'secret-client-sentinel', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=directory)
            api.account = OTHER
            args = cli.parse_args(['diff', *shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                                   '--route', 'secret-route-sentinel', '--output', str(directory / 'plan')])
            with self.assertRaises(gmail_filters.engine.Blocked) as raised:
                gmail_filters.run(args, login, home=directory)
            self.assertEqual(str(raised.exception), 'ACCOUNT_MISMATCH')
            self.assertNotIn('secret-', out.getvalue())
            self.assertEqual(api.calls, [])
            self.assertFalse((directory / 'plan').exists())

if __name__ == '__main__':
    unittest.main()

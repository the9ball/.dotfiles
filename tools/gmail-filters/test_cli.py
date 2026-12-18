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
        return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                              capture_output=True, text=True, check=False, timeout=5,
                              env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})

    def test_extract_and_reconcile_private_subprocess(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            raw, scan, rules, output = [d / name for name in ('raw', 'scan', 'rules', 'result')]
            raw.write_text(json.dumps({'encrypted': False, 'items': [{'type': 1, 'id': ITEM,
                'name': 'secret-name-sentinel', 'login': {'username': 'A+x@example.test',
                    'password': 'secret-pass-sentinel', 'totp': 'secret-totp-sentinel'},
                'fields': [{'type': 1, 'name': 'secret-hidden-name',
                            'value': 'secret-hidden@example.test'}]}]}))
            p = self.invoke('extract', '--vault', raw, '--vault-id', VAULT, '--domain',
                            'example.test', '--output', scan)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('A+x@example.test', scan.read_text())
            self.assertNotIn('secret-', p.stdout + p.stderr + scan.read_text())
            self.assertEqual(scan.stat().st_mode & 0o777, 0o600)
            rules.write_text(json.dumps([rule()]))
            q = self.invoke('reconcile', '--scan', scan, '--rules', rules, '--output', output)
            self.assertEqual(q.returncode, 0, q.stderr)
            self.assertNotIn('secret-', q.stdout + q.stderr + output.read_text())

    def test_rejected_malformed_input_no_leak_or_partial_output(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            raw, output = d / 'raw', d / 'output'
            raw.write_bytes(b'{"secret-failure-sentinel":1,"secret-failure-sentinel":2}')
            p = self.invoke('extract', '--vault', raw, '--vault-id', VAULT, '--domain',
                            'example.test', '--output', output)
            self.assertNotEqual(p.returncode, 0)
            self.assertNotIn('secret-failure-sentinel', p.stdout + p.stderr)
            self.assertFalse(output.exists())

    def test_fifo_input_and_symlink_output_path_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            raw, real, link = d / 'raw', d / 'real', d / 'link'
            real.mkdir(mode=0o700)
            link.symlink_to(real, target_is_directory=True)
            os.mkfifo(raw, 0o600)
            base = ['extract', '--vault', raw, '--vault-id', VAULT, '--domain', 'example.test']
            result = self.invoke(*base, '--output', d / 'result')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((d / 'result').exists())
            raw.unlink()
            raw.write_text('{"encrypted":false,"items":[]}')
            result = self.invoke(*base, '--output', link / 'result')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((real / 'result').exists())

    def test_actual_command_handlers_with_fake_provider(self):
        """The real enroll, dry-run and execute handlers work end to end against the fake."""
        supported_filesystem(self)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()):
            d = Path(d)
            api = Fake()
            login = lambda path, expected_account: api
            rules, planfile, backup = [d / name for name in ('rules', 'plan', 'backup')]
            rules.write_text(json.dumps([rule()]))
            cli = gmail_filters.parser()
            shared = ['--client', 'synthetic-injected', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=d)
            signed = [*shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                      '--route', 'route-v1']
            gmail_filters.run(cli.parse_args(['apply', *signed, '--dry-run', '--output',
                                             str(planfile)]), login, home=d)
            self.assertEqual(api.calls, [])
            sha = json.loads(planfile.read_text())['plan_sha256']
            gmail_filters.run(cli.parse_args(['apply', *signed, '--execute', '--confirm-sha256',
                                             sha, '--backup-file', str(backup)]), login, home=d)
            self.assertEqual(api.calls, ['create'])
            self.assertEqual(json.loads(backup.read_text())['plan_sha256'], sha)


    def test_online_account_mismatch_is_fixed_and_private(self):
        """A wrong signed account stops with a fixed code that leaks no input values."""
        supported_filesystem(self)
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            d = Path(d)
            api = Fake()
            login = lambda path, expected_account: api
            rules = d / 'rules'
            rules.write_text(json.dumps([rule()]))
            cli = gmail_filters.parser()
            shared = ['--client', 'secret-client-sentinel', '--account', ACCOUNT[1]]
            gmail_filters.run(cli.parse_args(['enroll', '--first-ever', *shared]), login, home=d)
            api.account = OTHER
            args = cli.parse_args(['diff', *shared, '--subject', ACCOUNT[0], '--rules', str(rules),
                                   '--route', 'secret-route-sentinel', '--output', str(d / 'plan')])
            with self.assertRaises(gmail_filters.engine.Blocked) as raised:
                gmail_filters.run(args, login, home=d)
            self.assertEqual(str(raised.exception), 'ACCOUNT_MISMATCH')
            self.assertNotIn('secret-', out.getvalue())
            self.assertEqual(api.calls, [])
            self.assertFalse((d / 'plan').exists())

if __name__ == '__main__':
    unittest.main()

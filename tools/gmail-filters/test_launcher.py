"""Exercise the launcher with synthetic commands and no real services."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == 'linux', 'Requires the supported Linux launcher environment')
class LauncherTests(unittest.TestCase):
    """Verify what the launcher passes on when started through a symbolic link."""

    def setUp(self):
        """Link a copied launcher and create a fake uv that records how it was started."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.checkout = root / 'check out'
        self.work = root / 'work'
        self.commands = root / 'commands'
        for directory in (self.checkout, self.work, self.commands):
            directory.mkdir()
        launcher = self.checkout / 'gmail-filters.sh'
        launcher.write_bytes(Path(__file__).with_name('gmail-filters.sh').read_bytes())
        launcher.chmod(0o755)
        (self.work / 'gmail-filters').symlink_to(launcher)
        self.write_command('uv', f'#!{sys.executable}\nimport json, os, sys\n'
                           'print(json.dumps([sys.argv[1:], os.getcwd(), sys.stdin.read()]))\nsys.exit(7)\n')

    def write_command(self, name, text):
        """Create an executable that takes precedence over the installed command."""
        command = self.commands / name
        command.write_text(text, encoding='utf-8')
        command.chmod(0o755)

    def launch(self, *arguments):
        """Run the linked launcher from the working directory with synthetic input."""
        environment = dict(os.environ, PATH=f'{self.commands}{os.pathsep}{os.environ["PATH"]}')
        return subprocess.run(['./gmail-filters', *arguments], cwd=self.work, env=environment,
                              input='synthetic', capture_output=True, text=True, timeout=30)

    def test_symbolic_link_preserves_the_invocation(self):
        """Find the adjacent tool and keep arguments, directory, standard input and exit code."""
        arguments = ['plan', '--token-cache', '', '--report', 'two words.txt', '*']
        result = self.launch(*arguments)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(json.loads(result.stdout), [
            ['run', '--script', str(self.checkout / 'sync_filters.py'), *arguments],
            str(self.work), 'synthetic'])

    def test_unresolved_launcher_never_starts_a_tool(self):
        """Stop before uv when the launcher's real location cannot be resolved."""
        self.write_command('readlink', '#!/bin/sh\nexit 3\n')
        result = self.launch('plan')
        self.assertEqual((result.returncode, result.stdout), (3, ''))


if __name__ == '__main__':
    unittest.main()

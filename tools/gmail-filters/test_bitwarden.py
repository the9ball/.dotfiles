"""Verify Bitwarden command sequencing, output bounds and process cleanup."""

from contextlib import redirect_stderr, suppress
import io
import os
import select
import signal
import subprocess
import sys
from threading import Timer
import time
import unittest
from unittest.mock import Mock, call, patch

import bitwarden
from safe_io import InputError

SYNC = ['bw', 'sync', '--nointeraction']
LIST = ['bw', 'list', 'items', '--nointeraction']


class BitwardenTests(unittest.TestCase):
    """Substitute local synthetic processes for every Bitwarden invocation."""

    def test_missing_and_failed_commands(self):
        """Contain command failures and avoid listing when synchronization fails."""
        for command_count, result, code in (
                (1, FileNotFoundError('synthetic private output'), 'BW_NOT_FOUND'),
                (1, OSError('synthetic private output'), 'BW_SYNC_FAILED'),
                (1, 1, 'BW_SYNC_FAILED'), (2, 1, 'BW_LIST_FAILED')):
            sync, listing = Mock(stdout=None), Mock(stdout=None)
            sync.wait.return_value = 0 if command_count == 2 else result
            listing.wait.return_value = result
            processes = [result if isinstance(result, OSError) else sync, listing]
            with self.subTest(code=code), patch.object(
                    bitwarden.subprocess, 'Popen', side_effect=processes) as launch, patch.object(
                    bitwarden, '_collect', return_value=b'private output'), patch.object(
                    os, 'killpg', create=True), patch.object(
                    signal, 'SIGKILL', 9, create=True), redirect_stderr(io.StringIO()) as error:
                with self.assertRaisesRegex(InputError, f'^{code}$'):
                    bitwarden.synchronized_items()
            self.assertEqual([call.args[0] for call in launch.call_args_list], [SYNC, LIST][:command_count])
            self.assertEqual(error.getvalue(), 'BW_SYNC\nBW_LIST\n' if command_count == 2 else 'BW_SYNC\n')

    def test_group_is_killed_once_before_reaping(self):
        """Keep the leader unreaped until cleanup after success or a timeout."""
        for timeout in (120, 0):
            operations = Mock()
            operations.wait.return_value = 0
            process = Mock(pid=123, stdout=None, wait=operations.wait)
            with self.subTest(timeout=timeout), patch.object(
                    bitwarden.subprocess, 'Popen', return_value=process), patch.multiple(
                    os, waitid=operations.waitid, killpg=operations.killpg, P_PID=1,
                    WEXITED=2, WNOHANG=4, WNOWAIT=8, create=True), patch.object(
                    signal, 'SIGKILL', 9, create=True), patch.object(
                    bitwarden, 'COMMAND_TIMEOUT', timeout), redirect_stderr(io.StringIO()):
                if timeout:
                    self.assertIsNone(bitwarden._run(['sync'], 'BW_SYNC', 'BW_SYNC_FAILED'))
                else:
                    with self.assertRaisesRegex(InputError, '^BW_TIMEOUT$'):
                        bitwarden.synchronized_items()
            completion = [call.waitid(1, 123, 14)] if timeout else []
            self.assertEqual(operations.mock_calls, completion + [call.killpg(123, 9), call.wait()])

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux process groups and selectable pipes')
    def test_returns_list_bytes_after_noisy_sync(self):
        """Discard sync output and capture only the list JSON with non-interactive child settings."""
        subprocess_launch = subprocess.Popen

        def launch(arguments, **options):
            """Substitute a noisy sync or valid listing while preserving subprocess options."""
            program = "print('not JSON')" if arguments == SYNC else "print('[]')"
            return subprocess_launch([sys.executable, '-I', '-c', program], **options)

        with patch.object(bitwarden.subprocess, 'Popen', side_effect=launch) as processes, redirect_stderr(io.StringIO()) as error:
            self.assertEqual(bitwarden.synchronized_items(), b'[]\n')
        self.assertEqual(error.getvalue(), 'BW_SYNC\nBW_LIST\n')
        for call, command, stdout in zip(processes.call_args_list, (SYNC, LIST),
                                         (subprocess.DEVNULL, subprocess.PIPE), strict=True):
            self.assertEqual(call.args, (command,))
            self.assertEqual(call.kwargs, {'stdin': subprocess.DEVNULL, 'stdout': stdout,
                                           'stderr': subprocess.DEVNULL, 'start_new_session': True})

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux process groups and selectable pipes')
    def test_timeout_and_oversize_reap_group(self):
        """Stop a descendant after oversized output or a deadline waiting on either EOF or exit."""
        subprocess_launch = subprocess.Popen
        for failure, early_eof in (('BW_TIMEOUT', False), ('BW_TIMEOUT', True), ('INPUT_TOO_LARGE', False)):
            processes = []
            reader, writer = os.pipe()
            with self.subTest(failure=failure, early_eof=early_eof), os.fdopen(reader, 'rb', buffering=0) as ready:
                with os.fdopen(writer, 'wb'):
                    program = (
                        "import os, time\nif os.fork():\n"
                        + ("    os.close(1)\n" if early_eof else '')
                        + f"    if {early_eof or failure == 'INPUT_TOO_LARGE'}: os.wait()\nelse:\n"
                        + ("    os.close(1)\n" if early_eof else '')
                        + f"    os.write({writer}, b'R')\n"
                        + ("    for index in range(33):\n        os.write(1, b'x' * 1048576)\n"
                           if failure == 'INPUT_TOO_LARGE' else '')
                        + f"    time.sleep(12)\n    os.write({writer}, b'late')\n"
                    )

                    def launch(arguments, **options):
                        """Start the synthetic listing and wait for its descendant before timing it."""
                        self.assertEqual(arguments, LIST)
                        process = subprocess_launch(
                            [sys.executable, '-I', '-c', program], pass_fds=(writer,), **options)
                        try:
                            self.assertTrue(select.select([ready], [], [], 10)[0],
                                            'synthetic descendant did not signal readiness')
                        except BaseException:
                            with suppress(ProcessLookupError):
                                os.killpg(process.pid, signal.SIGKILL)
                            process.wait()
                            process.stdout.close()
                            raise
                        processes.append(process)
                        return process

                    with patch.object(bitwarden.subprocess, 'Popen', side_effect=launch), patch.object(
                            bitwarden, 'COMMAND_TIMEOUT', 0.2 if failure == 'BW_TIMEOUT' else 10), redirect_stderr(io.StringIO()):
                        with self.assertRaisesRegex(InputError, f'^{failure}$'):
                            bitwarden._run(['list', 'items'], 'BW_LIST', 'BW_LIST_FAILED', capture=True)
                self.assertIsNotNone(processes[0].returncode)
                self.assertTrue(processes[0].stdout.closed)
                self.assertTrue(select.select([ready], [], [], 3)[0])
                self.assertEqual(ready.read(1), b'R')
                self.assertTrue(select.select([ready], [], [], 3)[0])
                self.assertEqual(ready.read(1), b'')

    @unittest.skipUnless(sys.platform == 'linux', 'Requires Linux signals and process groups')
    def test_signals_defer_through_launch_read_and_cleanup(self):
        """Interrupt real child groups promptly and restore the previous signal dispositions."""
        subprocess_launch = subprocess.Popen
        select_output = bitwarden.selectors.DefaultSelector.select
        kill_group = os.killpg
        for number, phase in ((signal.SIGINT, 'read'), (signal.SIGTERM, 'read'),
                              (signal.SIGHUP, 'read'), (signal.SIGINT, 'launch'),
                              (signal.SIGINT, 'cleanup'), (signal.SIGHUP, 'ignored')):
            with self.subTest(number=number, phase=phase):
                reader, writer = os.pipe()
                process = None
                finishes = phase in ('cleanup', 'ignored')
                program = (
                    "import os, time\n"
                    f"if os.fork():\n    if not {finishes}: os.wait()\nelse:\n"
                    f"    os.write({writer}, b'R')\n"
                    + ("    os.write(1, b'[]')\n    os.close(1)\n" if finishes else '')
                    + "    time.sleep(20)\n"
                )

                def launch(arguments, **options):
                    """Wait for a real descendant, then signal while launching if requested."""
                    nonlocal process
                    self.assertEqual(arguments, LIST)
                    self.assertTrue(options['start_new_session'])
                    process = subprocess_launch(
                        [sys.executable, '-I', '-c', program], pass_fds=(writer,), **options)
                    self.assertTrue(select.select([reader], [], [], 10)[0])
                    self.assertEqual(os.read(reader, 1), b'R')
                    if phase == 'launch':
                        signal.raise_signal(number)
                    return process

                def signal_during_read(selector, timeout):
                    """Inject a real signal during output polling."""
                    if phase == 'ignored':
                        signal.raise_signal(number)
                    if phase == 'read':
                        send_signal = Timer(0.01, os.kill, (os.getpid(), number))
                        send_signal.start()
                        try:
                            return select_output(selector, timeout)
                        finally:
                            send_signal.join()
                    return select_output(selector, timeout)

                def signal_during_cleanup(group, kill_signal):
                    """Inject a real signal just before the only group kill."""
                    if phase == 'cleanup':
                        signal.raise_signal(number)
                    kill_group(group, kill_signal)

                def unexpected_signal(_number, _frame):
                    """Fail safely if the command does not install its own handler."""
                    self.fail('signal reached the previous handler')

                previous = {}
                with os.fdopen(reader, 'rb', buffering=0) as ready:
                    try:
                        previous[number] = signal.signal(
                            number, signal.SIG_IGN if phase == 'ignored' else unexpected_signal)
                        if phase == 'ignored':
                            previous[signal.SIGCHLD] = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
                        watched = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGCHLD)
                        handlers = [signal.getsignal(watched_signal) for watched_signal in watched]
                        with os.fdopen(writer, 'wb'), patch.object(
                                bitwarden.subprocess, 'Popen', side_effect=launch), patch.object(
                                bitwarden.selectors.DefaultSelector, 'select', signal_during_read), patch.object(
                                os, 'killpg', side_effect=signal_during_cleanup), patch.object(
                                bitwarden, 'COMMAND_TIMEOUT', 10), redirect_stderr(io.StringIO()):
                            arguments = (['list', 'items'], 'BW_LIST', 'BW_LIST_FAILED')
                            started = time.monotonic()
                            if phase == 'ignored':
                                self.assertEqual(bitwarden._run(*arguments, capture=True), b'[]')
                            else:
                                with self.assertRaises(KeyboardInterrupt):
                                    bitwarden._run(*arguments, capture=True)
                            self.assertLess(time.monotonic() - started, 5, 'Bitwarden did not finish promptly')
                        self.assertEqual([signal.getsignal(watched_signal) for watched_signal in watched], handlers)
                        self.assertIsNotNone(process.returncode)
                        self.assertTrue(process.stdout.closed)
                        self.assertTrue(select.select([ready], [], [], 3)[0])
                        self.assertEqual(ready.read(1), b'')
                    finally:
                        for changed_signal, handler in previous.items():
                            signal.signal(changed_signal, handler)
                        if process is not None and process.returncode is None:
                            with suppress(ProcessLookupError):
                                kill_group(process.pid, signal.SIGKILL)
                            process.wait(timeout=5)
                            process.stdout.close()

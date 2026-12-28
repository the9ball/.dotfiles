"""Synthetic checks for confirming apply on the controlling terminal without a second run."""

from contextlib import nullcontext, redirect_stdout, redirect_stderr
import io
import os
import select
import signal
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

import sync_filters
from test_sync_engine import FakeConnection, MemoryStore, OLD, candidate
from test_sync_filters import isolated_sync_inputs

PROMPT = b'[y/N]: '
TIME_LIMIT = 10


class TerminalOutput(io.StringIO):
    """Capture standard output while reporting it as an interactive terminal."""

    def isatty(self):
        """Report a terminal so that the prompt path is reachable."""
        return True


def refuse_terminal():
    """Fail any unexpected terminal open so that a wrong path ends instead of waiting for input."""
    raise AssertionError('terminal must not be opened')


def arguments(confirm=None):
    """Build apply arguments, adding an explicit confirmation only when given."""
    values = ['apply', '--stdin', '--domain', 'example.com', '--client-secret', 'client.json', '--report', 'report.txt']
    return values + (['--confirm', confirm] if confirm is not None else [])


def run_apply(planned, connection, store, output, confirm=None, error=None):
    """Run the CLI apply path against synthetic Gmail state and an in-memory journal store."""
    connection.primary_address = Mock(return_value='owner@example.com')
    with isolated_sync_inputs(), patch.object(sync_filters, 'locked', return_value=nullcontext()), patch.object(
            sync_filters, 'authorized', return_value=nullcontext(connection)), patch.object(
            sync_filters, 'Store', return_value=store), patch.object(
            store, 'read', return_value=None, create=True), patch.object(
            sync_filters, 'read_stream_bounded', return_value=b'[]'), patch.object(
            sync_filters, 'read_vault', return_value=({}, 0)), patch.object(
            sync_filters, 'build_plan', return_value=planned), patch.object(
            sync_filters, 'publish_outputs'), redirect_stdout(output), redirect_stderr(error or io.StringIO()):
        return sync_filters.main(arguments(confirm))


def read_until_prompt(master, collected=b''):
    """Read terminal output until the prompt appears or the time limit passes."""
    deadline = time.monotonic() + TIME_LIMIT
    while PROMPT not in collected and time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                collected += os.read(master, 1024)
            except OSError:
                break
    return collected


class PromptUnitTests(unittest.TestCase):
    """Exercise prompt conditions with the terminal opener replaced."""

    def setUp(self):
        """Start each case from one planned recipient addition on synthetic state."""
        self.connection, self.store = FakeConnection([OLD]), MemoryStore()
        self.planned = candidate(self.connection)
        self.assertEqual(self.planned['status'], 'PLANNED')
        self.assertTrue(self.planned['operations'])

    def assert_unchanged(self):
        """Require no Gmail write, backup, or journal."""
        self.assertEqual(self.connection.writes, [])
        self.assertEqual(self.store.backups, [])
        self.assertIsNone(self.store.journal)

    def test_output_not_terminal_requires_confirmation(self):
        """Refuse to prompt when the plan summary is redirected away from the terminal."""
        error = io.StringIO()
        with patch.object(sync_filters, 'open_terminal', side_effect=refuse_terminal) as opener:
            self.assertEqual(run_apply(self.planned, self.connection, self.store, io.StringIO(), error=error), 2)
        opener.assert_not_called()
        self.assertEqual(error.getvalue(), 'CONFIRM_REQUIRED\n')
        self.assert_unchanged()

    def test_unavailable_terminal_requires_confirmation(self):
        """Stop with a fixed code when the controlling terminal cannot be opened."""
        error = io.StringIO()
        with patch.object(sync_filters, 'open_terminal', side_effect=OSError('no terminal')):
            self.assertEqual(run_apply(self.planned, self.connection, self.store, TerminalOutput(), error=error), 2)
        self.assertEqual(error.getvalue(), 'CONFIRM_REQUIRED\n')
        self.assert_unchanged()

    def test_recovery_and_failures_keep_two_steps(self):
        """Never prompt for recovery or blocking decisions; report a missing confirmation instead."""
        for status, code in (('RECOVERY', None), ('EXTERNAL_CHANGE', None), ('PLANNED', 'CONFLICT'),
                             ('PLANNED', 'DUPLICATE'), ('PLANNED', 'AMBIGUOUS_LABEL'),
                             ('PLANNED', 'UNSUPPORTED_FILTER'), ('PLANNED', 'INVALID_VALUE')):
            with self.subTest(status=status, code=code):
                connection, store = FakeConnection([OLD]), MemoryStore()
                planned = candidate(connection)
                planned['status'] = status
                if code:
                    planned['decisions'] = planned['decisions'] + [('x@example.com', 'Synthetic', code)]
                output = TerminalOutput()
                with patch.object(sync_filters, 'open_terminal', side_effect=refuse_terminal):
                    self.assertEqual(run_apply(planned, connection, store, output), 1)
                self.assertIn('PLAN_CHANGED', output.getvalue())
                self.assertEqual(connection.writes, [])

    def test_explicit_confirmation_does_not_prompt(self):
        """Keep the scripted confirmation path unchanged."""
        output = TerminalOutput()
        with patch.object(sync_filters, 'open_terminal', side_effect=refuse_terminal):
            self.assertEqual(run_apply(self.planned, self.connection, self.store, output,
                                       self.planned['confirmation']), 0)
        self.assertIn('APPLIED', output.getvalue())

    def test_zero_operations_finish_without_prompt(self):
        """Report the planned state for an empty plan, but still reject a wrong explicit confirmation."""
        empty = candidate(self.connection, {})
        self.assertFalse(empty['operations'])
        output = TerminalOutput()
        with patch.object(sync_filters, 'open_terminal', side_effect=refuse_terminal):
            self.assertEqual(run_apply(empty, self.connection, self.store, output), 0)
            self.assertIn('\nPLANNED\n', output.getvalue())
            wrong = TerminalOutput()
            self.assertEqual(run_apply(empty, self.connection, self.store, wrong, 'wrong'), 1)
            self.assertIn('PLAN_CHANGED', wrong.getvalue())
        self.assert_unchanged()

    def test_missing_address_still_prompts_with_failure_exit(self):
        """Allow the prompt with a non-operation NO_ADDRESS decision while keeping its exit code."""
        self.planned['decisions'] = self.planned['decisions'] + [('', 'Synthetic', 'NO_ADDRESS')]
        with patch.object(sync_filters, 'confirm_on_terminal', return_value=True) as confirm:
            self.assertEqual(run_apply(self.planned, self.connection, self.store, TerminalOutput()), 1)
        confirm.assert_called_once_with(len(self.planned['operations']))
        self.assertTrue(self.connection.writes)


@unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'openpty'), 'Requires a Linux pseudo-terminal')
class PseudoTerminalAnswerTests(unittest.TestCase):
    """Answer the prompt through a real pseudo-terminal with the opener pointed at its slave side."""

    def answer(self, reply, typed_ahead=b'', end=b'\x04\x04'):
        """Run apply while a helper thread answers after the prompt; return exit code, output, state and leftover input."""
        master, slave = os.openpty()
        connection, store = FakeConnection([OLD]), MemoryStore()
        planned = candidate(connection)
        if typed_ahead:
            os.write(master, typed_ahead)

        def respond():
            """Wait for the prompt, send the reply, and end with two EOF marks so an unterminated reply cannot block."""
            read_until_prompt(master)
            os.write(master, reply + end)

        helper = threading.Thread(target=respond, daemon=True)
        helper.start()
        output = TerminalOutput()
        try:
            with patch.object(sync_filters, 'open_terminal', return_value=os.dup(slave)):
                code = run_apply(planned, connection, store, output)
            helper.join(TIME_LIMIT)
            os.set_blocking(slave, False)
            try:
                leftover = os.read(slave, 4096)
            except BlockingIOError:
                leftover = b''
        finally:
            helper.join(TIME_LIMIT)
            os.close(slave)
            os.close(master)
        self.leftover = leftover
        return code, output.getvalue(), connection, store

    def test_yes_applies(self):
        """Apply after an explicit yes."""
        for reply in (b'y\n', b' YES \n'):
            with self.subTest(reply=reply):
                code, output, connection, store = self.answer(reply)
                self.assertEqual(code, 0)
                self.assertIn('APPLIED', output)
                self.assertTrue(connection.writes)

    def test_other_answers_cancel_without_writes(self):
        """Cancel on no, an empty line, unrelated text, EOF, an unterminated yes, or an oversized line."""
        for reply in (b'n\n', b'\n', b'yep\n', b'', b'y', b'y' + b' ' * 1023 + b'no\n', b'y' + b' ' * 300 + b'\n'):
            with self.subTest(reply=reply):
                code, output, connection, store = self.answer(reply)
                self.assertEqual(code, 1)
                self.assertIn('CANCELLED', output)
                self.assertEqual((connection.writes, store.backups, store.journal), ([], [], None))

    def test_oversized_answer_is_not_left_for_the_shell(self):
        """Cancel an oversized line and discard its unread remainder instead of passing it to the shell."""
        code, output, connection, store = self.answer(b'y' + b' ' * 1023 + b'no\n', end=b'')
        self.assertEqual(code, 1)
        self.assertEqual(connection.writes, [])
        self.assertEqual(self.leftover, b'')

    def test_typed_ahead_input_is_discarded(self):
        """Ignore a yes typed before the prompt appeared."""
        code, output, connection, store = self.answer(b'n\n', typed_ahead=b'y\n')
        self.assertEqual(code, 1)
        self.assertEqual(connection.writes, [])


@unittest.skipUnless(sys.platform == 'linux' and hasattr(os, 'fork'), 'Requires a Linux controlling terminal')
class ControllingTerminalTests(unittest.TestCase):
    """Run apply in a child whose controlling terminal is a pseudo-terminal and whose /dev/tty is real."""

    def run_child(self, reply):
        """Fork with a new controlling terminal, answer its prompt, and decode the child's result."""
        import pty

        pid, master = pty.fork()
        if pid == 0:
            status = 99
            try:
                connection, store = FakeConnection([OLD]), MemoryStore()
                code = run_apply(candidate(connection), connection, store, sys.stdout)
                status = code * 16 + bool(connection.writes) + 2 * bool(store.backups) + 4 * (store.journal is not None)
            finally:
                os._exit(status)
        try:
            seen = read_until_prompt(master)
            os.write(master, reply)
            deadline = time.monotonic() + TIME_LIMIT
            while time.monotonic() < deadline:
                finished, status = os.waitpid(pid, os.WNOHANG)
                if finished:
                    return seen, os.waitstatus_to_exitcode(status)
                ready, _, _ = select.select([master], [], [], 0.2)
                if ready:
                    try:
                        os.read(master, 1024)
                    except OSError:
                        pass
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            self.fail('child did not finish in time')
        finally:
            os.close(master)

    def test_answers_through_dev_tty(self):
        """Apply after yes and leave Gmail, backup and journal untouched after no."""
        seen, status = self.run_child(b'y\n')
        self.assertIn(b'APPLY operations=', seen)
        self.assertEqual(status, 0 * 16 + 1 + 2)
        seen, status = self.run_child(b'n\n')
        self.assertEqual(status, 1 * 16)


if __name__ == '__main__':
    unittest.main()

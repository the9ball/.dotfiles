"""Run the non-interactive Bitwarden reads used to synchronize Gmail filters."""

from contextlib import suppress
import os
import selectors
import signal
import subprocess
import sys
import time

from safe_io import InputError, JSON_LIMIT

# An operational limit for stalled calls.
COMMAND_TIMEOUT = 120
POLL_INTERVAL = 0.1


def _collect(process, deadline, received_signals):
    """Wait for the leader and any captured output within the shared deadline."""
    stream = process.stdout
    data = bytearray()
    end_of_output = stream is None
    ready = False
    with selectors.DefaultSelector() as readable:
        if stream is not None:
            readable.register(stream, selectors.EVENT_READ)
        while True:
            if received_signals:
                raise KeyboardInterrupt
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InputError('BW_TIMEOUT')
            if ready:
                chunk = os.read(stream.fileno(), min(65536, JSON_LIMIT + 1 - len(data)))
                end_of_output = not chunk
                data.extend(chunk)
                if len(data) > JSON_LIMIT:
                    raise InputError('INPUT_TOO_LARGE')
            interval = min(POLL_INTERVAL, remaining)
            if end_of_output:
                # Keep the leader unreaped so its group ID cannot be recycled before cleanup.
                if os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                    return bytes(data) if stream is not None else None
                time.sleep(interval)
                ready = False
            else:
                ready = bool(readable.select(interval))


def _run(arguments, marker, failure, capture=False):
    """Run one Bitwarden stage with a deadline and terminate its group on interruption."""
    print(marker, file=sys.stderr)
    previous_handlers = {}
    received_signals = set()

    def record_signal(number, _frame):
        """Record an interruption without disturbing process launch or cleanup."""
        received_signals.add(number)

    try:
        for number in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[number] = signal.signal(number, record_signal)
        with suppress(AttributeError):
            if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
                previous_handlers[signal.SIGHUP] = signal.signal(signal.SIGHUP, record_signal)
        with suppress(AttributeError):
            # An explicitly ignored SIGCHLD would let the kernel reap the leader.
            if signal.getsignal(signal.SIGCHLD) == signal.SIG_IGN:
                previous_handlers[signal.SIGCHLD] = signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        process = subprocess.Popen(['bw', *arguments, '--nointeraction'], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        try:
            data = _collect(process, time.monotonic() + COMMAND_TIMEOUT, received_signals)
        finally:
            try:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
            finally:
                try:
                    status = process.wait()
                finally:
                    if process.stdout is not None:
                        process.stdout.close()
    except FileNotFoundError:
        raise InputError('BW_NOT_FOUND') from None
    except OSError:
        raise InputError(failure) from None
    finally:
        for number, handler in reversed(previous_handlers.items()):
            signal.signal(number, handler)
        if received_signals:
            raise KeyboardInterrupt
    if status:
        raise InputError(failure)
    return data


def synchronized_items():
    """Return the list-items JSON bytes after a successful vault synchronization."""
    _run(['sync'], 'BW_SYNC', 'BW_SYNC_FAILED')
    return _run(['list', 'items'], 'BW_LIST', 'BW_LIST_FAILED', capture=True)

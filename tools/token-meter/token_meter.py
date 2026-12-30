# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///
"""Collect ChatGPT (Codex) and Claude plan usage, send signed mail via Resend, and optionally post to Slack."""

import argparse
import base64
import binascii
from datetime import datetime, timedelta, timezone
import http.client
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid

SUBJECT = "TOKEN-METER-USAGE v1"
PAYLOAD_MARKER = "TOKEN-METER-PAYLOAD-V1"
SIGNATURE_MARKER = "TOKEN-METER-SIGNATURE-V1"
RESEND_URL = "https://api.resend.com/emails"
SLACK_WEBHOOK_ENV = "TOKEN_METER_SLACK_WEBHOOK_URL"
JST = timezone(timedelta(hours=9))
DEFAULT_SECRET_KEY = "~/.config/token-meter/meter.key"
FIVE_HOUR_LABEL = "5時間枠"
WEEKLY_LABEL = "週間枠"
CODEX_LABELS = {300: FIVE_HOUR_LABEL, 7 * 24 * 60: WEEKLY_LABEL}
# The receiver rejects the whole payload when a service exceeds either limit.
MAX_WINDOWS = 8
MAX_LABEL_LENGTH = 40
# Children get only these variables, so that no credential or endpoint setting can replace the
# login saved by each CLI, and no unrelated secret reaches them.
INHERITED_VARIABLES = (
    "PATH", "HOME", "USER", "TMPDIR",
    # Windows needs these to start programs and to find user and temporary directories.
    # Without SYSTEMDRIVE, taskkill takes longer than EXIT_TIMEOUT_SECONDS.
    "SYSTEMROOT", "SYSTEMDRIVE", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
    # aqua shims resolve the real program through these.
    "AQUA_GLOBAL_CONFIG", "AQUA_ROOT_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
    # These select which saved login is used.
    "CODEX_HOME", "CLAUDE_CONFIG_DIR",
)
# These choose the account to report without changing the CLIs that the user runs directly.
ACCOUNT_VARIABLES = {"TOKEN_METER_CODEX_HOME": "CODEX_HOME",
                     "TOKEN_METER_CLAUDE_CONFIG_DIR": "CLAUDE_CONFIG_DIR"}
USAGE_TIMEOUT_SECONDS = 60
SIGN_TIMEOUT_SECONDS = 30
SEND_TIMEOUT_SECONDS = 30
EXIT_TIMEOUT_SECONDS = 5


class CollectorError(Exception):
    """A failure whose message is safe to print: it never carries raw child output."""


def warn(message):
    """Report a non-fatal problem on standard error."""
    print(f"warning: {message}", file=sys.stderr)


def absolute_path(value):
    """Return a configured path as absolute, with a leading ~ expanded."""
    # Unlike Path.expanduser, this keeps an unknown ~user instead of raising an error.
    return Path(os.path.expanduser(value)).absolute()


def child_environment():
    """Return the INHERITED_VARIABLES that are set, with the ACCOUNT_VARIABLES applied."""
    environment = {name: os.environ[name] for name in INHERITED_VARIABLES if name in os.environ}
    for source, target in ACCOUNT_VARIABLES.items():
        if os.environ.get(source):
            environment[target] = str(absolute_path(os.environ[source]))
    return environment


def find_program(name):
    """Return the full path of a program on PATH, or raise CollectorError."""
    # Windows would otherwise prefer a program of the same name in the current directory.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    path = shutil.which(name)
    if path is None:
        raise CollectorError(f"{name} was not found on PATH")
    return path


def start_child(arguments, directory, **options):
    """Start a child without a console window, in a process group that stop_child can end."""
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    try:
        return subprocess.Popen(arguments, cwd=directory, env=child_environment(), **options)
    except OSError as error:
        raise CollectorError(f"{Path(arguments[0]).stem} could not be started") from error


def stop_child(process):
    """End a child and its descendants."""
    # Version managers such as aqua start the real program as a grandchild. Killing only the
    # direct child would leave it running with our pipes open.
    if os.name == "nt":
        try:
            subprocess.run([find_program("taskkill"), "/T", "/F", "/PID", str(process.pid)],
                           env=child_environment(), stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=EXIT_TIMEOUT_SECONDS, check=True)
        except (CollectorError, OSError, subprocess.SubprocessError):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=EXIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        warn("a child process could not be stopped")


def run_child(arguments, directory, timeout):
    """Run a child to completion and return its exit code and UTF-8 standard output."""
    name = Path(arguments[0]).stem
    # A descendant that outlives the child would keep a pipe open and block the reader, so the
    # output goes to a file instead.
    with tempfile.TemporaryFile() as output:
        process = start_child(arguments, directory, stdin=subprocess.DEVNULL, stdout=output,
                              stderr=subprocess.DEVNULL)
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise CollectorError(f"{name} did not finish within {timeout} seconds") from error
        finally:
            if process.poll() is None:
                stop_child(process)
        output.seek(0)
        return process.returncode, output.read().decode("utf-8", errors="replace")


def make_window(label, used_percent, reset_at):
    """Build one payload window from a percentage and an aware reset time."""
    try:
        valid = not isinstance(used_percent, bool) and math.isfinite(used_percent)
    except (TypeError, OverflowError):
        valid = False
    if not valid:
        raise CollectorError(f"{label}: the used percentage is not a number")
    try:
        reset_at = reset_at.astimezone(timezone.utc)
    except OverflowError as error:
        raise CollectorError(f"{label} has an invalid reset time") from error
    return {
        "label": label,
        "used_percent": min(max(used_percent, 0), 100),
        "reset_at": reset_at.isoformat(timespec="seconds"),
    }


def parse_codex_rate_limits(result):
    """Convert an account/rateLimits/read result into payload windows.

    Windows are classified by duration because a plan may report the weekly window as primary.
    """
    if not isinstance(result, dict):
        raise CollectorError("codex returned an unexpected rate limit format")
    buckets = result.get("rateLimitsByLimitId")
    limits = buckets.get("codex") if isinstance(buckets, dict) else None
    limits = limits or result.get("rateLimits")
    if not isinstance(limits, dict):
        raise CollectorError("codex returned an unexpected rate limit format")
    windows = []
    for name in ("primary", "secondary"):
        window = limits.get(name)
        if window is None:
            continue
        if not isinstance(window, dict):
            raise CollectorError("codex returned an unexpected rate limit format")
        duration = window.get("windowDurationMins")
        label = CODEX_LABELS.get(duration) if isinstance(duration, int) else None
        if label is None:
            warn(f"codex: skipped the {name} window because its duration is not 5 hours or 1 week")
            continue
        if window.get("resetsAt") is None:
            warn(f"codex: skipped {label} because it has no reset time")
            continue
        try:
            reset_at = datetime.fromtimestamp(window["resetsAt"], timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError) as error:
            raise CollectorError(f"codex: {label} has an invalid reset time") from error
        windows.append(make_window(label, window.get("usedPercent"), reset_at))
    if not windows:
        raise CollectorError("codex reported no usable rate limit window")
    return windows


def claude_label(limit):
    """Return the payload label for a Claude usage row, or None for a kind this tool ignores."""
    kind = limit.get("kind")
    if kind == "session":
        return FIVE_HOUR_LABEL
    if kind == "weekly_all":
        return WEEKLY_LABEL
    if kind == "weekly_scoped":
        scope = limit.get("scope")
        model = scope.get("model") if isinstance(scope, dict) else None
        name = model.get("display_name") if isinstance(model, dict) else None
        # Unprintable text includes lone surrogates, which cannot be encoded as UTF-8.
        if isinstance(name, str) and name and name.isprintable():
            return f"{WEEKLY_LABEL}（{name}）"
    return None


def parse_claude_limit(limit):
    """Convert one Claude usage row into a payload window, or raise CollectorError."""
    label = claude_label(limit) if isinstance(limit, dict) else None
    if label is None:
        raise CollectorError("its kind is not supported")
    if limit.get("resets_at") is None:
        raise CollectorError(f"{label} has no reset time")
    try:
        reset_at = datetime.fromisoformat(limit["resets_at"])
    except (TypeError, ValueError) as error:
        raise CollectorError(f"{label} has an invalid reset time") from error
    if reset_at.tzinfo is None:
        raise CollectorError(f"{label} has a reset time without a time zone")
    return make_window(label, limit.get("percent"), reset_at)


def fit_receiver_limits(windows):
    """Drop windows beyond the receiver's limits, keeping the plan-wide ones first."""
    fitting = [window for window in windows if len(window["label"]) <= MAX_LABEL_LENGTH]
    fitting.sort(key=lambda window: window["label"] not in (FIVE_HOUR_LABEL, WEEKLY_LABEL))
    kept = fitting[:MAX_WINDOWS]
    if len(kept) < len(windows):
        warn(f"claude: skipped {len(windows) - len(kept)} windows beyond the receiver's limits")
    return kept


def parse_claude_usage(output):
    """Convert the stream-json output of `claude -p /usage` into payload windows."""
    report = None
    for line in output.splitlines():
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict) and message.get("type") == "assistant":
            report = message.get("usage_report") or report
    if not isinstance(report, dict):
        raise CollectorError("claude returned no usage_report; check its version and claude.ai login")
    rate_limits = report.get("rate_limits")
    limits = rate_limits.get("limits") if isinstance(rate_limits, dict) else None
    if not isinstance(limits, list):
        raise CollectorError("claude could not read the plan usage")
    windows = []
    for limit in limits:
        # One broken row, such as a new per-model window, must not hide the other windows.
        try:
            windows.append(parse_claude_limit(limit))
        except CollectorError as error:
            warn(f"claude: skipped a usage row: {error}")
    windows = fit_receiver_limits(windows)
    if not windows:
        raise CollectorError("claude reported no usable rate limit window")
    return windows


def read_codex_result(process, timeout):
    """Perform the app-server handshake and return the account/rateLimits/read result."""
    lines = queue.Queue()

    def read_lines():
        """Forward output lines, then None at end of file, so that waiting can time out."""
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    def send(message):
        """Write one JSON-RPC message to the server."""
        process.stdin.write(json.dumps(message).encode("utf-8") + b"\n")
        process.stdin.flush()

    threading.Thread(target=read_lines, daemon=True).start()
    deadline = time.monotonic() + timeout
    try:
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "token-meter", "version": "1"}}})
        while True:
            # get() returns queued lines even with a zero timeout, so check the deadline first.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            line = lines.get(timeout=remaining)
            if line is None:
                raise CollectorError("codex app-server exited before answering")
            try:
                message = json.loads(line)
            except ValueError:
                continue
            # Requests from the server carry a method and their own IDs; only responses match ours.
            if not isinstance(message, dict) or "method" in message or message.get("id") not in (1, 2):
                continue
            if "error" in message:
                raise CollectorError("codex rejected the usage request; check `codex login status`")
            if message["id"] == 2:
                return message.get("result")
            send({"method": "initialized"})
            send({"id": 2, "method": "account/rateLimits/read"})
    except queue.Empty as error:
        raise CollectorError(f"codex did not answer within {timeout} seconds") from error
    except OSError as error:
        raise CollectorError("codex app-server closed the connection") from error


def close_server(process):
    """End the app-server, letting it exit by itself at the end of its input first."""
    try:
        process.stdin.close()
    except OSError:
        pass
    try:
        process.wait(timeout=EXIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        stop_child(process)


def collect_chatgpt(directory):
    """Read the ChatGPT plan windows through the Codex CLI's own login."""
    process = start_child([find_program("codex"), "app-server"], directory, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        result = read_codex_result(process, USAGE_TIMEOUT_SECONDS)
    finally:
        close_server(process)
    return parse_codex_rate_limits(result)


def collect_claude(directory):
    """Read the Claude plan windows through the Claude Code CLI's own login."""
    # /usage runs locally without a model turn. Customizations, tools, and session files are
    # disabled so that a scheduled run neither triggers user hooks nor leaves history.
    arguments = [find_program("claude"), "-p", "/usage", "--output-format", "stream-json",
                 "--verbose", "--safe-mode", "--no-session-persistence", "--tools", ""]
    exit_code, output = run_child(arguments, directory, USAGE_TIMEOUT_SECONDS)
    if exit_code != 0:
        raise CollectorError(f"claude exited with code {exit_code}")
    return parse_claude_usage(output)


def collect_services(collectors, directory):
    """Run each collector and return the services that succeeded, warning about the others."""
    services = {}
    for name, collector in collectors.items():
        try:
            services[name] = {"windows": collector(directory)}
        except CollectorError as error:
            warn(f"{name} is omitted: {error}")
        except Exception as error:
            # An unforeseen failure of one service must not stop the other. The message of an
            # unknown error may contain private output, so only its type is shown.
            warn(f"{name} is omitted: unexpected {type(error).__name__}")
    if not services:
        raise CollectorError("no service usage could be collected")
    return services


def build_payload(services, fetched_at, nonce):
    """Serialize the usage JSON whose exact bytes are signed and sent."""
    payload = {
        "version": 1,
        "fetched_at": fetched_at.isoformat(timespec="seconds"),
        "nonce": nonce,
        "services": services,
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def check_signature_algorithm(signature):
    """Raise CollectorError unless a minisig file holds an Ed25519 signature."""
    try:
        algorithm = base64.b64decode(signature.splitlines()[1], validate=True)[:2]
    except (IndexError, binascii.Error) as error:
        raise CollectorError("minisign produced an unexpected signature file") from error
    if algorithm not in (b"ED", b"Ed"):
        raise CollectorError("the secret key is not Ed25519; generate it with `minisign -G -E -W`")


def sign_payload(payload, secret_key, directory):
    """Sign the payload with minisign and return the bytes of the minisig file."""
    if not secret_key.is_file():
        raise CollectorError("the secret key file does not exist; see README.md to generate it")
    payload_path = Path(directory) / "usage.json"
    signature_path = Path(directory) / "usage.json.minisig"
    payload_path.write_bytes(payload)
    # -W keeps minisign from waiting for a password during unattended runs.
    exit_code, _ = run_child(
        [find_program("minisign"), "-S", "-W", "-s", str(secret_key), "-m", str(payload_path),
         "-x", str(signature_path)], directory, SIGN_TIMEOUT_SECONDS)
    if exit_code != 0 or not signature_path.is_file():
        raise CollectorError("minisign could not sign; the key must be created with -W")
    # minisign writes CRLF on Windows; send the same form from every platform.
    signature = signature_path.read_bytes().replace(b"\r\n", b"\n")
    check_signature_algorithm(signature)
    return signature


def build_body(payload, signature):
    """Build the mail text that carries the payload and its signature."""
    return "\n".join([
        PAYLOAD_MARKER, base64.b64encode(payload).decode("ascii"),
        SIGNATURE_MARKER, base64.b64encode(signature).decode("ascii"),
    ]) + "\n"


def required_setting(name):
    """Return a non-blank environment variable or raise CollectorError."""
    value = os.environ.get(name, "").strip()
    if not value:
        raise CollectorError(f"the environment variable {name} is not set")
    return value


def build_request(api_key, sender, recipient, body, nonce):
    """Build the Resend request; the nonce doubles as its idempotency key."""
    # http.client would quote a malformed key in its own error message.
    if not (api_key.isascii() and api_key.isprintable()):
        raise CollectorError("RESEND_API_KEY contains characters that a key cannot have")
    message = {"from": sender, "to": [recipient], "subject": SUBJECT, "text": body}
    return urllib.request.Request(
        RESEND_URL, data=json.dumps(message).encode("utf-8"), method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Idempotency-Key": nonce,
            # Resend answers 403 to requests without a User-Agent.
            "User-Agent": "token-meter/1",
        })


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, because urllib would forward the API key to the new location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """Return None so that the redirect surfaces as an HTTPError."""
        return None


def send_request(request):
    """Send the request once and raise CollectorError unless Resend accepts it."""
    opener = urllib.request.build_opener(RejectRedirects)
    try:
        with opener.open(request, timeout=SEND_TIMEOUT_SECONDS):
            return
    except urllib.error.HTTPError as error:
        with error:
            raise CollectorError(f"Resend rejected the mail with HTTP status {error.code}") from error
    except (OSError, http.client.HTTPException) as error:
        raise CollectorError("Resend could not be reached or did not answer in time") from error


def check_slack_url(url):
    """Accept only the standard Slack app UI webhook format, without normalization."""
    if not re.fullmatch(r"https://hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+", url):
        raise CollectorError("Slack webhook URL is invalid")


def jst_minute(value):
    """Convert an aware timestamp to fixed UTC+09:00 with minute precision."""
    return value.astimezone(JST).isoformat(sep=" ", timespec="minutes")[:-6] + " JST"


def build_slack_text(services, fetched_at):
    """Report only plan-wide windows, in fixed service and window order."""
    lines = []
    for source, service in (("claude", "claude"), ("chatgpt", "codex")):
        windows = services.get(source, {}).get("windows", [])
        for label, name in ((FIVE_HOUR_LABEL, "5h"), (WEEKLY_LABEL, "weekly")):
            matching = [window for window in windows if window["label"] == label]
            if len(matching) > 1:
                warn("Slack: skipped duplicate plan-wide window")
            if len(matching) != 1:
                continue
            window = matching[0]
            try:
                reset = jst_minute(datetime.fromisoformat(window["reset_at"]))
            except (OverflowError, ValueError):
                warn("Slack: skipped window with invalid JST reset time")
                continue
            percent = window["used_percent"]
            used = int(percent) + (percent % 1 >= 0.5)
            lines.append(f"[usage] service={service} window={name} used={used}% "
                         f"reset={reset} fetched={jst_minute(fetched_at)}")
    if not lines:
        raise CollectorError("Slack has no usable plan-wide window")
    return "\n".join(lines)


def send_slack(url, text):
    """Post once, with default TLS verification and no proxy or redirects."""
    check_slack_url(url)
    try:
        request = urllib.request.Request(url, data=json.dumps({"text": text}).encode("utf-8"),
                                         method="POST", headers={"Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), RejectRedirects)
        response = opener.open(request, timeout=SEND_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as error:
        # Leave the exception handler before closing a response: an interruption
        # during close must not expose the original HTTP reason phrase.
        response = error
        status = error.code
    except Exception:
        raise CollectorError("Slack delivery is unknown; no automatic retry") from None
    else:
        status = None
    body = None
    failed = False
    try:
        with response:
            if status is None:
                try:
                    status = response.status
                    body = response.read(3) if status == 200 else None
                    # A bounded read can return short at premature EOF without raising IncompleteRead.
                    if body is not None and len(body) < 3 and response.length:
                        failed = True
                except Exception:
                    # Do not leave a raw read exception active during response close.
                    failed = True
    except Exception:
        failed = True
    if failed:
        # A disconnect or failed response read can happen after Slack accepted the post.
        raise CollectorError("Slack delivery is unknown; no automatic retry")
    if status != 200:
        raise CollectorError(f"Slack rejected the post with HTTP status {status}")
    if body != b"ok":
        raise CollectorError("Slack returned an unexpected success response")


def write_artifacts(directory, payload, signature, body):
    """Write the payload, signature, and mail text so that a dry run can be verified."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        for name, content in (("usage.json", payload), ("usage.json.minisig", signature),
                              ("message.txt", body.encode("ascii"))):
            (directory / name).write_bytes(content)
    except OSError as error:
        raise CollectorError("the dry-run output directory could not be written") from error


def parse_arguments(arguments):
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true",
                        help="print the usage JSON, mail text, and optional Slack preview without sending")
    parser.add_argument("--output-dir", type=Path,
                        help="with --dry-run, also write usage.json, its signature, and message.txt")
    options = parser.parse_args(arguments)
    if options.output_dir and not options.dry_run:
        parser.error("--output-dir requires --dry-run")
    return options


def mail_settings(options):
    """Validate required mail settings except during a dry run."""
    return None if options.dry_run else [
        required_setting(name) for name in ("RESEND_API_KEY", "TOKEN_METER_FROM", "TOKEN_METER_TO")]


def report_mail(options, settings, services, fetched_at, nonce, directory):
    """Sign the collected payload and send mail or generate dry-run output."""
    secret_key = absolute_path(os.environ.get("TOKEN_METER_SECRET_KEY") or DEFAULT_SECRET_KEY)
    payload = build_payload(services, fetched_at, nonce)
    signature = sign_payload(payload, secret_key, directory)
    body = build_body(payload, signature)
    if options.dry_run:
        if options.output_dir:
            write_artifacts(options.output_dir, payload, signature, body)
        print(f"{payload.decode('utf-8')}\n\nSubject: {SUBJECT}\n\n{body}", end="")
        return
    send_request(build_request(*settings, body, nonce))
    print(f"sent: {', '.join(services)}")


def report_slack(options, url, services, fetched_at):
    """Validate the webhook and report the plan-wide windows or preview them."""
    check_slack_url(url)
    text = build_slack_text(services, fetched_at)
    if options.dry_run:
        print(f"Slack preview:\n{text}")
    else:
        send_slack(url, text)
        print("Slack sent")


def run(options):
    """Collect once, then attempt each enabled route independently."""
    url = os.environ.get(SLACK_WEBHOOK_ENV, "")
    # Preserve the mail-only early settings check, including empty webhook values.
    settings = None if url else mail_settings(options)
    nonce = uuid.uuid4().hex
    # The CLIs run in an empty directory so that they do not load project settings.
    with tempfile.TemporaryDirectory(prefix="token-meter-", ignore_cleanup_errors=True) as directory:
        services = collect_services({"chatgpt": collect_chatgpt, "claude": collect_claude}, directory)
        fetched_at = datetime.now(timezone.utc)
        if not url:
            report_mail(options, settings, services, fetched_at, nonce, directory)
            return 0
        failed = False
        try:
            report_mail(options, mail_settings(options), services, fetched_at, nonce, directory)
        except CollectorError as error:
            print(f"error: {error}", file=sys.stderr)
            failed = True
        except Exception:
            # Only CollectorError messages are safe diagnostics; unexpected exceptions may expose secrets.
            print("error: mail route failed", file=sys.stderr)
            failed = True
        try:
            report_slack(options, url, services, fetched_at)
        except CollectorError as error:
            print(f"error: {error}", file=sys.stderr)
            failed = True
        except Exception:
            print("error: Slack route failed", file=sys.stderr)
            failed = True
        return int(failed)


def main(arguments=None):
    """Run the command line tool and return its exit code."""
    # Redirected output on Windows otherwise uses a legacy code page.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    options = parse_arguments(arguments)
    try:
        return run(options)
    except CollectorError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        # The full message would put a personal path into the log of a scheduled run.
        print(f"error: a file could not be accessed: {error.strerror}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

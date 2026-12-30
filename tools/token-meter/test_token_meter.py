import base64
import contextlib
from datetime import datetime, timezone
from email.message import Message as Headers
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import unittest
from unittest import mock
import urllib.error
import urllib.request

import token_meter
from token_meter import CollectorError

ED25519_SIGNATURE = (b"untrusted comment: test\n" + base64.b64encode(b"ED" + bytes(72))
                     + b"\ntrusted comment: test\n" + base64.b64encode(bytes(64)) + b"\n")
SLACK_ENV = "TOKEN_METER_SLACK_WEBHOOK_URL"
# Deliberately short synthetic components; never a provisioned URL.
FAKE_WEBHOOK = "https://hooks.slack.com/services/A/B/C"
WINDOWS = [{"label": "5時間枠", "used_percent": 1, "reset_at": "2030-01-01T00:00:00+00:00"}]


class UnexpectedNetwork(BaseException):
    """Escape even the production exception boundary if the test attempts real HTTP."""


def setUpModule():
    """Fail immediately on a real HTTP connection, except the old loopback redirect test."""
    original = http.client.HTTPConnection.connect

    def offline_connect(connection):
        """Reject network access except for the direct legacy loopback test."""
        if (type(connection) is not http.client.HTTPConnection
                or connection.host != "127.0.0.1" or connection._tunnel_host is not None):
            raise UnexpectedNetwork("unexpected external HTTP connection")
        return original(connection)

    patch = mock.patch.object(http.client.HTTPConnection, "connect", offline_connect)
    patch.start()
    unittest.addModuleCleanup(patch.stop)


def codex_window(minutes, percent=5, resets_at=1893456000):
    """Return one app-server rate limit window; the default reset is 2030-01-01T00:00:00Z."""
    return {"usedPercent": percent, "windowDurationMins": minutes, "resetsAt": resets_at}


def claude_row(kind, percent=8, resets_at="2030-01-01T09:00:00+09:00", model=None):
    """Return one usage_report row, scoped to a model when a name is given."""
    scope = {"model": {"display_name": model}} if model else None
    return {"kind": kind, "group": "any", "percent": percent, "resets_at": resets_at,
            "scope": scope, "severity": "normal", "is_active": False}


def claude_output(rows):
    """Return stream-json lines that deliver the given usage rows."""
    return "\n".join(json.dumps(message) for message in (
        {"type": "system", "subtype": "init"},
        {"type": "assistant", "usage_report": {"session": {}, "rate_limits": {"limits": rows}}},
        {"type": "result", "result": "text"}))


def minisign_works():
    """Return whether minisign runs outside the repository, where the signing test uses it."""
    # An aqua shim may be on PATH although its package cannot be resolved from other directories.
    program = shutil.which("minisign")
    return program is not None and subprocess.run(
        [program, "-v"], cwd=tempfile.gettempdir(), env=token_meter.child_environment(),
        capture_output=True, check=False).returncode == 0


class QuietTestCase(unittest.TestCase):
    """Capture warnings so that tests can check them without cluttering the output."""

    def setUp(self):
        """Redirect standard error for the duration of a test."""
        self.stderr = io.StringIO()
        redirect = contextlib.redirect_stderr(self.stderr)
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)


class CodexParsing(QuietTestCase):
    def test_windows_are_labelled_by_duration_and_drop_account_data(self):
        """Both windows are converted, and nothing else from the response is kept."""
        limits = {"primary": codex_window(300, 5), "secondary": codex_window(10080, 6),
                  "planType": "team"}
        windows = token_meter.parse_codex_rate_limits({"rateLimits": limits, "accountId": "secret"})
        self.assertEqual(windows, [
            {"label": "5時間枠", "used_percent": 5, "reset_at": "2030-01-01T00:00:00+00:00"},
            {"label": "週間枠", "used_percent": 6, "reset_at": "2030-01-01T00:00:00+00:00"}])

    def test_weekly_primary_window_keeps_its_label(self):
        """A plan whose primary window is weekly is not reported as the 5-hour window."""
        windows = token_meter.parse_codex_rate_limits(
            {"rateLimits": {"primary": codex_window(10080), "secondary": None}})
        self.assertEqual([window["label"] for window in windows], ["週間枠"])

    def test_codex_bucket_takes_precedence(self):
        """The codex bucket wins over the backward-compatible single bucket."""
        windows = token_meter.parse_codex_rate_limits({
            "rateLimits": {"primary": codex_window(300, 1)},
            "rateLimitsByLimitId": {"codex": {"primary": codex_window(300, 2)}}})
        self.assertEqual(windows[0]["used_percent"], 2)

    def test_unusable_windows_are_skipped_with_a_warning(self):
        """Unknown durations and missing reset times drop only the affected window."""
        for unusable in (codex_window(60), codex_window([]), codex_window(300, resets_at=None)):
            with self.subTest(unusable=unusable):
                self.stderr.truncate(0)
                windows = token_meter.parse_codex_rate_limits(
                    {"rateLimits": {"primary": unusable, "secondary": codex_window(10080)}})
                self.assertEqual([window["label"] for window in windows], ["週間枠"])
                self.assertIn("skipped", self.stderr.getvalue())

    def test_unexpected_results_are_rejected(self):
        """Malformed or empty results raise the documented error type."""
        for result in (None, {}, {"rateLimits": {}}, {"rateLimits": {"primary": 1}},
                       {"rateLimits": {"primary": codex_window(300, "5")}},
                       {"rateLimits": {"primary": codex_window(300, resets_at="soon")}}):
            with self.subTest(result=result), self.assertRaises(CollectorError):
                token_meter.parse_codex_rate_limits(result)


class ClaudeParsing(QuietTestCase):
    def test_rows_are_converted_with_model_scoped_labels(self):
        """Session, weekly, and per-model rows get labels and UTC reset times."""
        windows = token_meter.parse_claude_usage(claude_output([
            claude_row("session", 8), claude_row("weekly_all", 4),
            claude_row("weekly_scoped", 2.5, model="Example")]))
        reset_at = "2030-01-01T00:00:00+00:00"
        self.assertEqual(windows, [
            {"label": "5時間枠", "used_percent": 8, "reset_at": reset_at},
            {"label": "週間枠", "used_percent": 4, "reset_at": reset_at},
            {"label": "週間枠（Example）", "used_percent": 2.5, "reset_at": reset_at}])

    def test_unusable_rows_are_skipped_with_a_warning(self):
        """Unknown kinds, unnamed scopes, and malformed values drop only the affected row."""
        for unusable in (1, claude_row("monthly"), claude_row("weekly_scoped"),
                         claude_row("weekly_scoped", model="\ud800"),
                         claude_row("session", resets_at=None),
                         claude_row("session", resets_at="soon"),
                         claude_row("session", resets_at="0001-01-01T00:00:00+01:00"),
                         claude_row("session", resets_at="2030-01-01T00:00:00"),
                         claude_row("weekly_scoped", percent=None, model="x" * 36)):
            with self.subTest(unusable=unusable):
                self.stderr.truncate(0)
                windows = token_meter.parse_claude_usage(
                    claude_output([unusable, claude_row("weekly_all")]))
                self.assertEqual([window["label"] for window in windows], ["週間枠"])
                self.assertIn("skipped", self.stderr.getvalue())

    def test_windows_beyond_the_receiver_limits_are_skipped(self):
        """Long labels and surplus model rows are dropped, but never the plan-wide windows."""
        longest = "x" * 35
        models = [longest + "x", longest, *"abcdefg"]
        rows = [claude_row("weekly_scoped", model=model) for model in models]
        windows = token_meter.parse_claude_usage(
            claude_output([*rows, claude_row("session"), claude_row("weekly_all")]))
        self.assertEqual([window["label"] for window in windows], [
            "5時間枠", "週間枠", *(f"週間枠（{model}）" for model in (longest, *"abcde"))])
        self.assertEqual(len(f"週間枠（{longest}）"), 40)
        self.assertIn("skipped 3 windows", self.stderr.getvalue())

    def test_windows_at_the_receiver_limit_are_all_kept(self):
        """Exactly eight windows pass without a warning."""
        rows = [claude_row("weekly_scoped", model=model) for model in "abcdefgh"]
        self.assertEqual(len(token_meter.parse_claude_usage(claude_output(rows))), 8)
        self.assertEqual(self.stderr.getvalue(), "")

    def test_missing_or_malformed_reports_are_rejected(self):
        """Text-only output, unavailable limits, and reports without a usable row are errors."""
        text_only = json.dumps({"type": "assistant", "message": {"content": "8% used"}})
        for output in ("", "not json", text_only, claude_output(None), claude_output([]),
                       claude_output([1]), claude_output([claude_row("session", None)]),
                       claude_output([claude_row("session", resets_at="soon")]),
                       claude_output([claude_row("session", resets_at="2030-01-01T00:00:00")])):
            with self.subTest(output=output), self.assertRaises(CollectorError):
                token_meter.parse_claude_usage(output)


class WindowValues(unittest.TestCase):
    def test_percentage_is_limited_to_the_payload_range(self):
        """Values outside 0-100 are clamped, and non-numbers are rejected."""
        now = datetime.now(timezone.utc)
        for value, expected in ((-1, 0), (0, 0), (99.5, 99.5), (100, 100), (130, 100)):
            self.assertEqual(token_meter.make_window("x", value, now)["used_percent"], expected)
        for value in (None, True, "5", float("nan"), 10 ** 400):
            with self.subTest(value=value), self.assertRaises(CollectorError):
                token_meter.make_window("x", value, now)


# A stand-in for `codex app-server`: it interleaves a notification, a server request that reuses
# our ID, and a non-JSON line, and answers only after a correct handshake.
FAKE_SERVER = """
import json, sys
def receive(): return json.loads(sys.stdin.readline())
def reply(message): print(json.dumps(message), flush=True)
assert receive()["method"] == "initialize"
print("noise", flush=True)
reply({"method": "configWarning"})
reply({"id": 1, "result": {}})
assert receive() == {"method": "initialized"}
assert receive()["method"] == "account/rateLimits/read"
reply({"id": 2, "method": "server/request"})
reply(json.loads(sys.argv[1]))
"""


class ChildProcesses(QuietTestCase):
    def start_server(self, program, *arguments):
        """Start a Python stand-in for the app-server and clean it up after the test."""
        process = token_meter.start_child(
            [sys.executable, "-c", program, *arguments], tempfile.gettempdir(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(process.stdout.close)
        self.addCleanup(token_meter.close_server, process)
        return process

    def test_handshake_returns_the_matching_response(self):
        """Notifications, server requests, and noise are not mistaken for the answer."""
        process = self.start_server(FAKE_SERVER, json.dumps({"id": 2, "result": {"value": 1}}))
        self.assertEqual(token_meter.read_codex_result(process, 20), {"value": 1})

    def test_server_failures_raise_collector_errors(self):
        """An error response, an early exit, and silence are reported without raw output."""
        refusal = json.dumps({"id": 2, "error": {"message": "private detail"}})
        for program, timeout, expected in (
                (FAKE_SERVER, 20, "rejected"), ("", 20, "codex app-server"),
                ("import time; time.sleep(30)", 0.2, "did not answer")):
            with self.subTest(expected=expected):
                process = self.start_server(program, refusal)
                with self.assertRaisesRegex(CollectorError, expected) as raised:
                    token_meter.read_codex_result(process, timeout)
                self.assertNotIn("private detail", str(raised.exception))
                token_meter.stop_child(process)

    def test_unrelated_messages_do_not_extend_the_deadline(self):
        """A server that keeps sending notifications without answering still times out."""
        chatter = "import time\nwhile True: print('{\"method\": \"x\"}', flush=True)"
        process = self.start_server(chatter)
        # Without a deadline the loop would never end, so stop the server as a fallback.
        fallback = threading.Timer(10, token_meter.stop_child, [process])
        fallback.start()
        self.addCleanup(fallback.cancel)
        with self.assertRaisesRegex(CollectorError, "did not answer"):
            token_meter.read_codex_result(process, 1)
        token_meter.stop_child(process)

    def test_claude_failure_is_not_parsed(self):
        """Output of a failed claude run is not used, even if it looks valid."""
        output = claude_output([claude_row("session")])
        with (mock.patch.object(token_meter, "find_program", return_value="claude"),
              mock.patch.object(token_meter, "run_child", return_value=(1, output)),
              self.assertRaisesRegex(CollectorError, "code 1")):
            token_meter.collect_claude("directory")

    def test_timeout_ends_grandchildren(self):
        """The real program behind a shim is ended too, not only the shim."""
        program = "import pathlib, time; time.sleep(4); pathlib.Path('survived').touch()"
        shim = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {program!r}])"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            with self.assertRaisesRegex(CollectorError, "did not finish"):
                token_meter.run_child([sys.executable, "-c", shim], directory, 2)
            time.sleep(4)
            self.assertFalse(Path(directory, "survived").exists())

    @unittest.skipUnless(os.name == "nt", "taskkill is used only on Windows")
    def test_failed_taskkill_falls_back_to_ending_the_child(self):
        """A child is ended directly when taskkill reports an error."""
        process = token_meter.start_child(
            [sys.executable, "-c", "import time; time.sleep(30)"], tempfile.gettempdir())
        self.addCleanup(process.kill)
        failure = subprocess.CalledProcessError(1, "taskkill")
        with mock.patch.object(token_meter.subprocess, "run", side_effect=failure) as run:
            token_meter.stop_child(process)
        self.assertTrue(run.call_args.kwargs["check"])
        self.assertIsNotNone(process.poll())

    @unittest.skipUnless(os.name == "nt", "only Windows searches the current directory")
    def test_programs_in_the_current_directory_are_ignored(self):
        """A program beside the caller is not started in place of the one on PATH."""
        with tempfile.TemporaryDirectory() as directory, contextlib.chdir(directory):
            Path("token-meter-example.exe").touch()
            with self.assertRaisesRegex(CollectorError, "not found"):
                token_meter.find_program("token-meter-example")

    def test_surviving_descendant_does_not_block_a_finished_child(self):
        """The result is returned even while a background descendant still holds the output."""
        program = ("import subprocess, sys; print('done', flush=True);"
                   "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])")
        started = time.monotonic()
        exit_code, output = token_meter.run_child(
            [sys.executable, "-c", program], tempfile.gettempdir(), 6)
        self.assertEqual((exit_code, output.split()), (0, ["done"]))
        self.assertLess(time.monotonic() - started, 5)

    def test_children_receive_only_the_listed_variables(self):
        """Credentials, endpoint overrides, and unknown variables stay in this process."""
        # Print names only, because the output is stored in a file and may include real variables.
        program = "import os; print(os.environ['CODEX_HOME'], *os.environ)"
        withheld = {name: "secret" for name in (
            "RESEND_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL",
            "OPENAI_API_KEY", "CODEX_ACCESS_TOKEN", "TOKEN_METER_TO", SLACK_ENV, "UNRELATED_VARIABLE")}
        with mock.patch.dict(os.environ, {**withheld, "CODEX_HOME": "home"}):
            exit_code, output = token_meter.run_child(
                [sys.executable, "-c", program], tempfile.gettempdir(), 20)
        value, *names = output.split()
        self.assertEqual((exit_code, value), (0, "home"))
        self.assertFalse(withheld.keys() & set(names))

    def test_account_selection_and_program_lookup_are_inherited(self):
        """The variables that choose the account and locate the CLIs keep their values."""
        inherited = {name: name.lower() for name in (
            "PATH", "HOME", "CODEX_HOME", "CLAUDE_CONFIG_DIR", "AQUA_GLOBAL_CONFIG")}
        with mock.patch.dict(os.environ, {**inherited, "UNRELATED_VARIABLE": "x"}, clear=True):
            self.assertEqual(token_meter.child_environment(), inherited)

    def test_collector_accounts_replace_the_inherited_ones(self):
        """Collector-only settings win, expand the home directory, and are ignored when empty."""
        home = str(Path(tempfile.gettempdir()).absolute())
        environment = {"HOME": home, "USERPROFILE": home, "CODEX_HOME": "work",
                       "TOKEN_METER_CODEX_HOME": "~/codex", "TOKEN_METER_CLAUDE_CONFIG_DIR": "~/claude"}
        with mock.patch.dict(os.environ, environment, clear=True):
            self.assertEqual(token_meter.child_environment(), {
                "HOME": home, "USERPROFILE": home, "CODEX_HOME": str(Path(home, "codex")),
                "CLAUDE_CONFIG_DIR": str(Path(home, "claude"))})
            os.environ["TOKEN_METER_CODEX_HOME"] = "~unknown-user/codex"
            self.assertTrue(token_meter.child_environment()["CODEX_HOME"].endswith("codex"))
            os.environ["TOKEN_METER_CODEX_HOME"] = ""
            self.assertEqual(token_meter.child_environment()["CODEX_HOME"], "work")


class Services(QuietTestCase):
    def test_a_failed_service_is_omitted(self):
        """One failure leaves the other service in the report and is explained."""
        services = token_meter.collect_services({
            "chatgpt": mock.Mock(side_effect=CollectorError("logged out")),
            "claude": mock.Mock(return_value=WINDOWS)}, "directory")
        self.assertEqual(services, {"claude": {"windows": WINDOWS}})
        self.assertIn("chatgpt is omitted: logged out", self.stderr.getvalue())

    def test_an_unexpected_error_affects_one_service_and_hides_its_message(self):
        """An unforeseen failure is isolated, and only its type is shown."""
        services = token_meter.collect_services({
            "chatgpt": mock.Mock(side_effect=RuntimeError("private detail")),
            "claude": mock.Mock(return_value=WINDOWS)}, "directory")
        self.assertEqual(list(services), ["claude"])
        self.assertIn("chatgpt is omitted: unexpected RuntimeError", self.stderr.getvalue())
        self.assertNotIn("private detail", self.stderr.getvalue())

    def test_no_service_is_an_error(self):
        """Nothing is signed or sent when every service failed."""
        with self.assertRaises(CollectorError):
            token_meter.collect_services(
                {"claude": mock.Mock(side_effect=CollectorError("x"))}, "directory")


class Message(unittest.TestCase):
    def test_payload_follows_the_agreed_format(self):
        """The payload holds exactly the agreed fields."""
        payload = token_meter.build_payload(
            {"claude": {"windows": WINDOWS}}, datetime(2030, 1, 1, tzinfo=timezone.utc), "n")
        self.assertEqual(json.loads(payload), {
            "version": 1, "fetched_at": "2030-01-01T00:00:00+00:00", "nonce": "n",
            "services": {"claude": {"windows": WINDOWS}}})

    def test_body_has_four_lines_that_decode_to_the_inputs(self):
        """Each marker is followed by one base64 line, even for long input."""
        payload = "枠".encode() * 500
        lines = token_meter.build_body(payload, ED25519_SIGNATURE).splitlines()
        self.assertEqual(lines[::2], ["TOKEN-METER-PAYLOAD-V1", "TOKEN-METER-SIGNATURE-V1"])
        self.assertEqual([base64.b64decode(line) for line in lines[1::2]],
                         [payload, ED25519_SIGNATURE])

    def test_request_carries_the_message_and_required_headers(self):
        """The request goes to Resend with authentication, a nonce, and a User-Agent."""
        request = token_meter.build_request("key", "from@example.com", "to@example.com", "body", "n")
        self.assertEqual((request.get_method(), request.full_url),
                         ("POST", "https://api.resend.com/emails"))
        self.assertEqual(json.loads(request.data), {
            "from": "from@example.com", "to": ["to@example.com"],
            "subject": "TOKEN-METER-USAGE v1", "text": "body"})
        self.assertEqual(dict(request.header_items()), {
            "Authorization": "Bearer key", "Content-type": "application/json",
            "Idempotency-key": "n", "User-agent": "token-meter/1"})


    def test_malformed_keys_are_rejected_without_being_shown(self):
        """A badly pasted key is an error that does not repeat the key."""
        for api_key in ("secret\nsecret", "secret鍵"):
            with self.subTest(api_key=api_key), self.assertRaises(CollectorError) as raised:
                token_meter.build_request(api_key, "from", "to", "body", "n")
            self.assertNotIn("secret", str(raised.exception))


class Sending(unittest.TestCase):
    def test_failures_are_reported_without_the_response_body(self):
        """HTTP and connection failures become errors that omit private details."""
        http_error = urllib.error.HTTPError("url", 403, "x", {}, io.BytesIO(b"private detail"))
        for failure, expected in ((http_error, "HTTP status 403"),
                                  (urllib.error.URLError("private detail"), "could not be reached"),
                                  (TimeoutError("private detail"), "could not be reached"),
                                  (http.client.BadStatusLine("private detail"),
                                   "could not be reached")):
            with (self.subTest(expected=expected),
                  mock.patch("urllib.request.OpenerDirector.open", side_effect=failure),
                  self.assertRaisesRegex(CollectorError, expected) as raised):
                token_meter.send_request(mock.Mock())
            self.assertNotIn("private detail", str(raised.exception))

    def test_redirects_are_refused(self):
        """A redirect is an error, and the API key never reaches the new location."""
        requested_paths = []

        class Redirect(http.server.BaseHTTPRequestHandler):
            """Redirect every request to another path of the same server."""

            def respond(self):
                """Record the path and answer with a redirect, or success at the new location."""
                requested_paths.append(self.path)
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(200 if self.path == "/new" else 302)
                self.send_header("Location", "/new")
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = respond

            def log_message(self, *arguments):
                """Keep the test output quiet."""

        server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}/old", data=b"x")
        with (mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}),
              self.assertRaisesRegex(CollectorError, "HTTP status 302")):
            token_meter.send_request(request)
        self.assertEqual(requested_paths, ["/old"])


class SlackSending(unittest.TestCase):
    def test_unmocked_connection_is_forbidden(self):
        """Reject external or tunneled connections without dialing."""
        for connection, tunnel in (
                (http.client.HTTPSConnection("hooks.slack.com"), False),
                (http.client.HTTPSConnection("127.0.0.1"), False),
                (http.client.HTTPSConnection("127.0.0.1"), True),
                (http.client.HTTPConnection("127.0.0.1"), True),
                (http.client.HTTPConnection("other.invalid"), False)):
            if tunnel:
                connection.set_tunnel("hooks.slack.com", 443)
            with mock.patch.object(connection, "_create_connection", side_effect=UnexpectedNetwork) as dial:
                with self.assertRaises(UnexpectedNetwork):
                    connection.connect()
                dial.assert_not_called()

    def response(self, status, body):
        """Build a synthetic HTTP response for the real urllib opener."""
        response = io.BytesIO(body)
        response.status = response.code = status
        response.length = None
        response.reason = "synthetic"
        response.headers = Headers()
        response.info = lambda: response.headers
        response.geturl = lambda: response.url
        response.headers["Location"] = "https://other.invalid/" + FAKE_WEBHOOK
        return response

    def test_url_guard_rejects_nonstandard_inputs_before_transport(self):
        """Reject invalid webhook URLs before constructing an HTTP transport."""
        for url in (" ", FAKE_WEBHOOK + "\n", FAKE_WEBHOOK + "\r", FAKE_WEBHOOK + " ",
                    FAKE_WEBHOOK + "?", FAKE_WEBHOOK + "#", FAKE_WEBHOOK + "/",
                    FAKE_WEBHOOK + "%41", FAKE_WEBHOOK + ".", FAKE_WEBHOOK + "\\",
                    FAKE_WEBHOOK + "é", FAKE_WEBHOOK + "\x00",
                    FAKE_WEBHOOK.replace("https", "http"), FAKE_WEBHOOK.replace("/services/", "/"),
                    FAKE_WEBHOOK.replace("hooks.slack.com", "hooks.slack.com.invalid"),
                    FAKE_WEBHOOK.replace("hooks.slack.com", "hooksXslack.com"),
                    FAKE_WEBHOOK.replace("hooks.slack.com", "hooks.slackXcom"),
                    FAKE_WEBHOOK.replace("hooks.slack.com", "user@hooks.slack.com"),
                    FAKE_WEBHOOK.replace("hooks.slack.com", "hooks.slack.com:443"),
                    FAKE_WEBHOOK.replace("/B/", "//"),
                    FAKE_WEBHOOK.replace("https:", "HTTPS:"),
                    FAKE_WEBHOOK.replace("slack.com", "slack-gov.com")):
            with (self.subTest(url=url),
                  mock.patch("http.client.HTTPSConnection") as transport,
                  self.assertRaisesRegex(CollectorError, "^Slack webhook URL is invalid$")):
                token_meter.send_slack(url, "synthetic")
            transport.assert_not_called()

    def test_actual_opener_uses_direct_https_once_and_closes_response(self):
        """Verify direct HTTPS, default TLS, one POST, bounded read, and closure."""
        response = self.response(200, b"ok")
        with (mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.invalid:9999",
                                          "https_proxy": "http://proxy.invalid:9999",
                                          "HTTP_PROXY": "http://proxy.invalid:9999",
                                          "NO_PROXY": "", "no_proxy": ""}),
              mock.patch("http.client.HTTPSConnection") as transport,
              mock.patch.object(response, "read", wraps=response.read) as read):
            transport.return_value.getresponse.return_value = response
            token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
        read.assert_called_once_with(3)
        transport.assert_called_once()
        transport.return_value.set_tunnel.assert_not_called()
        self.assertEqual(transport.call_args.args, ("hooks.slack.com",))
        self.assertEqual(transport.call_args.kwargs["timeout"], 30)
        context = transport.call_args.kwargs.get("context")
        if context is not None:
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
        request = transport.return_value.request
        request.assert_called_once()
        self.assertEqual(request.call_args.args[:2], ("POST", "/services/A/B/C"))
        self.assertEqual(json.loads(request.call_args.args[2]), {"text": "synthetic"})
        self.assertEqual(request.call_args.args[3]["Content-Type"], "application/json")
        self.assertTrue(response.closed)

    def test_http_statuses_and_body_are_safe_and_never_retried(self):
        """Reject unsuccessful replies without exposing secrets or retrying."""
        cases = [(status, b"private " + FAKE_WEBHOOK.encode(), f"Slack rejected the post with HTTP status {status}")
                 for status in (201, 204, 300, 301, 302, 303, 304, 305, 306, 307, 308, 399, 400, 429, 500)]
        cases += [(200, body, "Slack returned an unexpected success response") for body in
                  (b"", b"ok\n", b"okay", FAKE_WEBHOOK.encode())]
        for status, body, expected in cases:
            with self.subTest(status=status, expected=expected):
                with (mock.patch("http.client.HTTPSConnection") as transport,
                      self.assertRaisesRegex(CollectorError, rf"\A{expected}\Z") as raised):
                    response = self.response(status, body)
                    response.reason = FAKE_WEBHOOK
                    transport.return_value.getresponse.return_value = response
                    token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
                self.assertNotIn(FAKE_WEBHOOK, str(raised.exception))
                transport.assert_called_once()
                transport.return_value.request.assert_called_once()
                self.assertTrue(response.closed)

    def test_close_failures_never_chain_sensitive_http_or_read_errors(self):
        """Close outside raw HTTP/read exception handlers, including on interruption."""
        for status, read_fails in ((403, False), (200, False), (200, True)):
            for failure in (KeyboardInterrupt(), RuntimeError(FAKE_WEBHOOK)):
                with self.subTest(status=status, read_fails=read_fails, failure=type(failure).__name__):
                    response = self.response(status, b"ok")
                    response.reason = FAKE_WEBHOOK
                    expected = KeyboardInterrupt if isinstance(failure, KeyboardInterrupt) else CollectorError
                    with (mock.patch("http.client.HTTPSConnection") as transport,
                          mock.patch.object(response, "read", side_effect=RuntimeError(FAKE_WEBHOOK) if read_fails
                                            else None, return_value=b"ok") as read,
                          mock.patch.object(response, "close", side_effect=failure) as close,
                          self.assertRaises((KeyboardInterrupt, Exception)) as raised):
                        transport.return_value.getresponse.return_value = response
                        token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
                    transport.return_value.request.assert_called_once()
                    self.assertEqual(read.call_count, int(status == 200))
                    close.assert_called_once()
                    self.assertIsInstance(raised.exception, expected)
                    self.assertIsNone(raised.exception.__context__)
                    self.assertNotIn(FAKE_WEBHOOK, "".join(traceback.format_exception(raised.exception)))
                    if expected is CollectorError:
                        self.assertEqual(str(raised.exception), "Slack delivery is unknown; no automatic retry")

    def test_truncated_content_length_does_not_accept_an_ok_prefix(self):
        """Reject incomplete HTTP success bodies even when they begin with ok."""
        # Use HTTPResponse's real bounded-read implementation, not BytesIO.read alone.
        for length, body, accepted in ((2, b"ok", True), (3, b"ok", False), (2, b"o", False)):
            with self.subTest(length=length, body=body), mock.patch("http.client.HTTPSConnection") as transport:
                socket = mock.Mock()
                socket.makefile.return_value = io.BytesIO(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {length}\r\n\r\n".encode() + body)
                response = http.client.HTTPResponse(socket)
                response.begin()
                transport.return_value.getresponse.return_value = response
                if accepted:
                    token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
                else:
                    with self.assertRaisesRegex(CollectorError,
                                                "^Slack delivery is unknown; no automatic retry$"):
                        token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
                transport.assert_called_once()
                self.assertTrue(response.closed)

    def test_ambiguous_failures_are_unknown_and_never_retried(self):
        """Report failures around sending and reading as unknown without retrying."""
        for failure in (TimeoutError(FAKE_WEBHOOK), ssl.SSLError(FAKE_WEBHOOK),
                        http.client.RemoteDisconnected(FAKE_WEBHOOK),
                        ConnectionResetError(FAKE_WEBHOOK), RuntimeError(FAKE_WEBHOOK)):
            for boundary in ("request", "getresponse", "read"):
                response = self.response(200, b"ok")
                with (self.subTest(failure=type(failure).__name__, boundary=boundary),
                      mock.patch("http.client.HTTPSConnection") as transport,
                      mock.patch.object(response, "read") as read,
                      self.assertRaisesRegex(CollectorError,
                                             "^Slack delivery is unknown; no automatic retry$") as raised):
                    connection = transport.return_value
                    connection.getresponse.return_value = response
                    if boundary == "read":
                        read.side_effect = failure
                    else:
                        getattr(connection, boundary).side_effect = failure
                    token_meter.send_slack(FAKE_WEBHOOK, "synthetic")
                self.assertNotIn(FAKE_WEBHOOK, "".join(traceback.format_exception(raised.exception)))
                transport.assert_called_once()
                connection.request.assert_called_once()
                if boundary == "read":
                    self.assertTrue(response.closed)


class SlackText(QuietTestCase):
    def test_plan_wide_order_clamp_round_and_jst(self):
        """Format only plan-wide windows in fixed order with rounding and JST times."""
        claude = token_meter.parse_claude_usage(claude_output([
            claude_row("weekly_scoped", model="Example"), claude_row("weekly_all", 130),
            claude_row("session", 2.5, "2030-01-01T20:59:30Z")]))
        codex = token_meter.parse_codex_rate_limits({"rateLimits": {
            "primary": codex_window(10080, -1), "secondary": codex_window(300, 2.49)}})
        services = {"chatgpt": {"windows": codex}, "claude": {"windows": claude}}
        fetched = datetime(2030, 1, 1, 17, 5, 59, tzinfo=timezone.utc)
        text = token_meter.build_slack_text(services, fetched)
        self.assertEqual(text.splitlines(), [
            "[usage] service=claude window=5h used=3% reset=2030-01-02 05:59 JST fetched=2030-01-02 02:05 JST",
            "[usage] service=claude window=weekly used=100% reset=2030-01-01 09:00 JST fetched=2030-01-02 02:05 JST",
            "[usage] service=codex window=5h used=2% reset=2030-01-01 09:00 JST fetched=2030-01-02 02:05 JST",
            "[usage] service=codex window=weekly used=0% reset=2030-01-01 09:00 JST fetched=2030-01-02 02:05 JST"])
        self.assertNotEqual(text, token_meter.build_slack_text(
            services, fetched.replace(minute=6)))

    def test_duplicate_and_jst_overflow_drop_only_the_affected_windows(self):
        """Skip duplicate and unrepresentable windows without dropping other windows."""
        claude = token_meter.parse_claude_usage(claude_output([
            claude_row("session"), claude_row("session"), claude_row("weekly_all", 5,
                        "9999-12-31T20:00:00Z"), claude_row("weekly_scoped", model="Example"),
            claude_row("weekly_all", None)]))
        services = {"claude": {"windows": claude}, "chatgpt": {"windows": WINDOWS}}
        text = token_meter.build_slack_text(services, datetime(2030, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(text.splitlines(), [
            "[usage] service=codex window=5h used=1% reset=2030-01-01 09:00 JST fetched=2030-01-01 09:00 JST"])
        self.assertIn("skipped duplicate plan-wide window", self.stderr.getvalue())
        self.assertIn("skipped window with invalid JST reset time", self.stderr.getvalue())
        self.assertEqual(len(claude), 4)


class Signing(unittest.TestCase):
    def test_only_ed25519_signatures_are_accepted(self):
        """Both Ed25519 forms pass; SLH-DSA and malformed files are rejected."""
        for algorithm in (b"ED", b"Ed"):
            token_meter.check_signature_algorithm(b"comment\n" + base64.b64encode(algorithm + b"x"))
        for signature in (b"", b"comment\n???", b"comment\n" + base64.b64encode(b"SLH-DSA")):
            with self.subTest(signature=signature), self.assertRaises(CollectorError):
                token_meter.check_signature_algorithm(signature)

    @unittest.skipUnless(minisign_works(), "minisign cannot be run")
    def test_real_minisign_signs_and_rejects_the_default_key_type(self):
        """A key made as documented yields a verifiable signature; a default 2.x key does not."""
        with tempfile.TemporaryDirectory() as directory:
            for name, options in (("ed", ["-E"]), ("default", [])):
                subprocess.run([shutil.which("minisign"), "-G", *options, "-W", "-p", f"{name}.pub",
                                "-s", f"{name}.key"], cwd=directory, env=token_meter.child_environment(),
                                check=True, capture_output=True)
            signature = token_meter.sign_payload(b"payload", Path(directory, "ed.key"), directory)
            self.assertNotIn(b"\r", signature)
            Path(directory, "usage.json.minisig").write_bytes(signature)
            subprocess.run([shutil.which("minisign"), "-V", "-p", "ed.pub", "-m", "usage.json"],
                           cwd=directory, env=token_meter.child_environment(),
                           check=True, capture_output=True)
            with self.assertRaisesRegex(CollectorError, "not Ed25519"):
                token_meter.sign_payload(b"payload", Path(directory, "default.key"), directory)


class CommandLine(QuietTestCase):
    def run_main(self, arguments, environment, *, chatgpt=WINDOWS, claude=WINDOWS,
                 mail_error=None, sign_error=None, slack_error=None):
        """Run main with fake collection and signing; return its exit code, output, and sender."""
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
        stderr = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")
        with (mock.patch.dict(os.environ, environment),
              mock.patch.object(token_meter, "collect_chatgpt",
                                side_effect=chatgpt if isinstance(chatgpt, Exception) else None,
                                return_value=chatgpt) as self.chatgpt,
              mock.patch.object(token_meter, "collect_claude",
                                side_effect=claude if isinstance(claude, Exception) else None,
                                return_value=claude) as self.claude,
              mock.patch.object(token_meter, "sign_payload", return_value=ED25519_SIGNATURE,
                                side_effect=sign_error) as sign,
              mock.patch.object(token_meter, "send_request", side_effect=mail_error) as send,
              mock.patch.object(token_meter, "send_slack", side_effect=slack_error) as self.slack,
              contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr)):
            if SLACK_ENV not in environment:
                os.environ.pop(SLACK_ENV, None)
            exit_code = token_meter.main(arguments)
            stdout.flush()
            stderr.flush()
        return exit_code, (stdout.buffer.getvalue() + stderr.buffer.getvalue()).decode(), sign, send

    def test_dry_run_writes_verifiable_files_without_sending(self):
        """A dry run needs no mail settings, prints the message, and writes the same content."""
        environment = {"RESEND_API_KEY": "", "TOKEN_METER_FROM": "", "TOKEN_METER_TO": "",
                       "TOKEN_METER_SECRET_KEY": "custom.key"}
        with tempfile.TemporaryDirectory() as directory:
            output_directory = Path(directory, "new")
            exit_code, output, sign, send = self.run_main(
                ["--dry-run", "--output-dir", str(output_directory)], environment)
            payload = (output_directory / "usage.json").read_bytes()
            body = (output_directory / "message.txt").read_text(encoding="ascii")
            self.assertEqual((output_directory / "usage.json.minisig").read_bytes(),
                             ED25519_SIGNATURE)
        self.assertEqual(exit_code, 0)
        self.assertEqual(sign.call_args.args[:2], (payload, Path("custom.key").absolute()))
        self.assertEqual(body, token_meter.build_body(payload, ED25519_SIGNATURE))
        self.assertIn(body, output)
        send.assert_not_called()

    def test_sending_uses_the_settings_and_payload_nonce(self):
        """A normal run sends one request whose idempotency key is the payload nonce."""
        exit_code, _, sign, send = self.run_main([], {
            "RESEND_API_KEY": "key", "TOKEN_METER_FROM": "from@example.com",
            "TOKEN_METER_TO": "to@example.com"})
        self.assertEqual(exit_code, 0)
        request = send.call_args.args[0]
        message = json.loads(request.data)
        self.assertEqual((message["from"], message["to"]), ("from@example.com", ["to@example.com"]))
        self.assertEqual(request.get_header("Idempotency-key"),
                         json.loads(sign.call_args.args[0])["nonce"])

    def test_secret_key_path_expands_the_home_directory(self):
        """Both the default path and a custom path may start with a tilde."""
        for setting, expected in (("", ".config/token-meter/meter.key"), ("~/my.key", "my.key")):
            with self.subTest(setting=setting):
                _, _, sign, _ = self.run_main(["--dry-run"], {"TOKEN_METER_SECRET_KEY": setting})
                self.assertEqual(sign.call_args.args[1], Path.home() / expected)

    def test_file_errors_do_not_show_the_path(self):
        """An inaccessible file ends the run with an error that omits its location."""
        with mock.patch.object(token_meter, "build_payload",
                               side_effect=PermissionError(13, "Permission denied", "/private")):
            exit_code, output, _, send = self.run_main(["--dry-run"], {})
        self.assertEqual(exit_code, 1)
        self.assertIn("Permission denied", output)
        self.assertNotIn("/private", output)
        send.assert_not_called()

    def test_output_directory_requires_a_dry_run(self):
        """The option is refused for a run that would send mail."""
        with self.assertRaises(SystemExit) as raised:
            token_meter.parse_arguments(["--output-dir", "x"])
        self.assertEqual(raised.exception.code, 2)

    def test_missing_settings_stop_before_signing(self):
        """Each missing mail setting is named, and nothing is signed or sent."""
        complete = {"RESEND_API_KEY": "key", "TOKEN_METER_FROM": "from", "TOKEN_METER_TO": "to"}
        for name in complete:
            with self.subTest(name=name):
                exit_code, output, sign, send = self.run_main([], {**complete, name: " "})
                self.assertEqual(exit_code, 1)
                self.assertIn(name, output)
                sign.assert_not_called()
                send.assert_not_called()

    def test_parent_webhook_is_not_inherited_and_explicit_empty_keeps_legacy(self):
        """Keep inherited or explicitly empty webhook settings out of mail-only runs."""
        with mock.patch.dict(os.environ, {SLACK_ENV: FAKE_WEBHOOK}):
            for environment in ({}, {SLACK_ENV: ""}):
                code, output, _, send = self.run_main(["--dry-run"], environment)
                self.assertEqual(code, 0)
                self.assertNotIn("Slack", output)
                self.slack.assert_not_called()
                send.assert_not_called()

    def test_independent_routes_and_safe_errors(self):
        """Keep enabled delivery routes independent and unexpected errors private."""
        settings = {"RESEND_API_KEY": "key", "TOKEN_METER_FROM": "sender",
                    "TOKEN_METER_TO": "recipient", SLACK_ENV: FAKE_WEBHOOK}
        failure = RuntimeError(FAKE_WEBHOOK)
        for mail_error, sign_error, slack_error, overrides in (
                (None, None, None, {}), (failure, None, None, {}),
                (None, failure, None, {}), (None, None, failure, {"RESEND_API_KEY": ""}),
                (None, None, None, {"RESEND_API_KEY": ""}), (None, None, failure, {})):
            with self.subTest(mail=bool(mail_error), sign=bool(sign_error),
                              slack=bool(slack_error), overrides=overrides):
                code, output, sign, send = self.run_main([], {**settings, **overrides},
                    mail_error=mail_error, sign_error=sign_error, slack_error=slack_error)
                mail_ok = not (mail_error or sign_error or overrides)
                self.assertEqual(code, int(not mail_ok or bool(slack_error)))
                self.assertEqual("sent: chatgpt, claude" in output, mail_ok)
                self.assertEqual("Slack sent" in output, not bool(slack_error))
                self.assertNotIn(FAKE_WEBHOOK, output)
                if mail_error or sign_error:
                    self.assertIn("error: mail route failed", output)
                if overrides:
                    self.assertIn("error: the environment variable RESEND_API_KEY is not set", output)
                self.slack.assert_called_once()
                self.chatgpt.assert_called_once()
                self.claude.assert_called_once()
                self.assertEqual(send.call_count, int(not (sign_error or overrides)))
                self.assertEqual(sign.call_count, int(not overrides))
                if not overrides:
                    fetched = json.loads(sign.call_args.args[0])["fetched_at"]
                    self.assertIn("fetched=" + token_meter.jst_minute(datetime.fromisoformat(fetched)),
                                  self.slack.call_args.args[1])

    def test_safe_mail_diagnostics_are_preserved_with_slack_enabled(self):
        """Print real mail CollectorErrors without customer settings, key paths, or response bodies."""
        settings = {"RESEND_API_KEY": "key", "TOKEN_METER_FROM": "sender",
                    "TOKEN_METER_TO": "recipient", SLACK_ENV: FAKE_WEBHOOK}
        response = urllib.error.HTTPError(FAKE_WEBHOOK, 403, FAKE_WEBHOOK, {},
                                          io.BytesIO(FAKE_WEBHOOK.encode()))
        with tempfile.TemporaryDirectory() as directory:
            key_path = str(Path(directory, "missing-key"))
            for overrides, sign_error, mail_error, expected in (
                    ({"RESEND_API_KEY": "key\n" + FAKE_WEBHOOK}, None, None,
                     "RESEND_API_KEY contains characters that a key cannot have"),
                    ({"TOKEN_METER_SECRET_KEY": key_path}, token_meter.sign_payload, None,
                     "the secret key file does not exist; see README.md to generate it"),
                    ({}, None, token_meter.send_request,
                     "Resend rejected the mail with HTTP status 403")):
                with (self.subTest(expected=expected),
                      mock.patch("urllib.request.OpenerDirector.open", side_effect=response) as post):
                    code, output, _, send = self.run_main([], {**settings, **overrides},
                        sign_error=sign_error, mail_error=mail_error)
                    self.assertEqual(code, 1)
                    self.assertIn(f"error: {expected}", output)
                    self.assertNotIn("error: mail route failed", output)
                    self.assertNotIn(FAKE_WEBHOOK, output)
                    self.assertNotIn(key_path, output)
                    self.assertIn("Slack sent", output)
                    self.slack.assert_called_once()
                    self.assertEqual(send.call_count, int(mail_error is not None))
                    self.assertEqual(post.call_count, int(mail_error is not None))

    def test_collectors_partial_failure_and_model_only_windows(self):
        """Deliver collected valid windows while handling partial and total collection failure."""
        settings = {"RESEND_API_KEY": "key", "TOKEN_METER_FROM": "sender",
                    "TOKEN_METER_TO": "recipient", SLACK_ENV: FAKE_WEBHOOK}
        failure = CollectorError("synthetic")
        model_only = token_meter.parse_claude_usage(
            claude_output([claude_row("weekly_scoped", model="Example")]))
        for chatgpt, claude, code, mail, slack in (
                (failure, WINDOWS, 0, 1, 1), (WINDOWS, failure, 0, 1, 1),
                (failure, failure, 1, 0, 0), (failure, model_only, 1, 1, 0)):
            with self.subTest(code=code, mail=mail, slack=slack):
                result, _, _, send = self.run_main([], settings, chatgpt=chatgpt, claude=claude)
                self.assertEqual((result, send.call_count, self.slack.call_count), (code, mail, slack))

    def test_dry_run_routes_and_artifacts(self):
        """Preview independently without HTTP or changes to the existing mail artifacts."""
        settings = {"RESEND_API_KEY": "", "TOKEN_METER_FROM": "", "TOKEN_METER_TO": ""}
        model_only = token_meter.parse_claude_usage(
            claude_output([claude_row("weekly_scoped", model="Example")]))
        for url, sign_error, windows, code, preview in (
                (FAKE_WEBHOOK, None, WINDOWS, 0, True), (FAKE_WEBHOOK + "?", None, WINDOWS, 1, False),
                (FAKE_WEBHOOK, RuntimeError(FAKE_WEBHOOK), WINDOWS, 1, True),
                (FAKE_WEBHOOK, None, model_only, 1, False)):
            with self.subTest(code=code, preview=preview), tempfile.TemporaryDirectory() as directory:
                result, output, sign, send = self.run_main(
                    ["--dry-run", "--output-dir", directory], {**settings, SLACK_ENV: url},
                    chatgpt=CollectorError("synthetic"), claude=windows, sign_error=sign_error)
                self.assertEqual(result, code)
                self.assertEqual("Slack preview:" in output, preview)
                self.assertNotIn(FAKE_WEBHOOK, output)
                self.slack.assert_not_called()
                send.assert_not_called()
                if not sign_error:
                    self.assertEqual({p.name for p in Path(directory).iterdir()},
                                     {"usage.json", "usage.json.minisig", "message.txt"})
                    payload = Path(directory, "usage.json").read_bytes()
                    self.assertEqual(Path(directory, "message.txt").read_bytes(),
                                     token_meter.build_body(payload, ED25519_SIGNATURE).encode())
                else:
                    self.assertEqual(list(Path(directory).iterdir()), [])

    def test_invalid_url_does_not_stop_mail(self):
        """Continue mail when Slack URL validation fails."""
        code, output, _, send = self.run_main([], {
            "RESEND_API_KEY": "key", "TOKEN_METER_FROM": "sender", "TOKEN_METER_TO": "recipient",
            SLACK_ENV: " "})
        self.assertEqual(code, 1)
        self.assertIn("Slack webhook URL is invalid", output)
        send.assert_called_once()
        self.slack.assert_not_called()


if __name__ == "__main__":
    unittest.main()

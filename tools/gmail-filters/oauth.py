"""Private interactive Google login; pinned endpoints and a single volatile bearer."""
import contextlib
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import stat
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass
from pathlib import Path

from engine import MutationNotSent
from offline import open_dir_nofollow

_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_CERTS = "https://www.googleapis.com/oauth2/v1/certs"
_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
_GMAIL = "https://gmail.googleapis.com/gmail/v1/users/"
_EMAIL_SCOPE = "https://www.googleapis.com/auth/userinfo.email"
_SCOPES = (
    "openid", _EMAIL_SCOPE, "https://www.googleapis.com/auth/gmail.settings.basic",
    "https://www.googleapis.com/auth/gmail.labels",
)
_LIMIT = 16 * 1024 * 1024


class OAuthError(ValueError):
    """Fixed diagnostic; never embeds a response or auth value."""


class NotSent(OAuthError, MutationNotSent):
    """A Gmail write failed before its request was handed to the HTTP sender.

    Raised only for checks that run before the send call: token lifetime,
    the exact-bearer userinfo identity check, and request validation. Any
    failure from the send call itself is a plain OAuthError, because the
    request may have reached Google.
    """


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file_pointer, status_code, message, headers, new_url):
        """Refuse every redirect so a bearer is never forwarded to another location."""
        return None


def _request(method, url, headers, body):
    """Send one bounded HTTPS request without proxies or redirects and return (status, headers, data)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(urllib.request.Request(url, body, headers, method=method),
                         timeout=20) as response:
            data = response.read(_LIMIT + 1)
            if len(data) > _LIMIT:
                raise OAuthError("remote response too large")
            return response.status, response.headers, data
    except Exception:
        raise OAuthError("Google request failed; no automatic retry") from None


def _reason(error):
    """Return a fixed, non-sensitive reason; only OAuthError messages are fixed text."""
    return str(error) if isinstance(error, OAuthError) else "invalid request"


def _pairs(pairs):
    """Build a JSON object from key/value pairs, rejecting duplicate keys."""
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError()
        result[name] = value
    return result


def _invalid(_):
    """Reject a non-finite JSON constant such as NaN or Infinity."""
    raise ValueError()


def _json(data):
    """Strictly decode a JSON object from bytes with a fixed error on any failure."""
    try:
        document = json.loads(data.decode("utf-8"), object_pairs_hook=_pairs,
                              parse_constant=_invalid)
        if not isinstance(document, dict):
            raise ValueError()
        return document
    except Exception:
        raise OAuthError("invalid JSON response or OAuth configuration") from None


def _identity(claims):
    """Return the (subject, email) pair of a verified personal Gmail account, or raise OAuthError."""
    subject, email = claims.get("sub"), claims.get("email")
    if (not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,255}", subject)
            or not isinstance(email, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.]{0,63}@gmail\.com", email)
            or claims.get("email_verified") is not True or "hd" in claims):
        raise OAuthError("verified personal Gmail account required")
    return subject, email


def _item_id(value):
    """Validate a Gmail filter ID and return its URL-quoted path segment."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_=.-]{1,512}", value):
        raise OAuthError("invalid Gmail filter ID")
    if value in (".", ".."):
        raise OAuthError("invalid Gmail filter ID")
    return urllib.parse.quote(value, safe="")


@dataclass(frozen=True, repr=False)
class GmailTransport:
    _bearer: str
    _account: tuple[str, str]
    _expires: float
    _send: object = _request

    def _token(self):
        """Return the bearer after checking that it has not expired and has a valid shape."""
        if time.monotonic() + 5 >= self._expires:
            raise OAuthError("login expired; authenticate again without retrying a write")
        if not re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", self._bearer):
            raise OAuthError("invalid access token")
        return self._bearer

    def _bound(self, token, expected):
        """Verify through userinfo that the exact bearer identifies the expected enrolled account."""
        if expected != self._account:
            raise OAuthError("Google account differs from the enrolled account")
        status, _, data = self._send("GET", _USERINFO, {"Authorization": "Bearer " + token}, None)
        if status != 200 or _identity(_json(data)) != expected:
            raise OAuthError("Google bearer does not identify the enrolled account")
        if self._token() != token:
            raise OAuthError("Google token changed after identity verification")
        return expected

    def identity(self):
        """Return the (subject, email) pair that the current bearer identifies."""
        return self._bound(self._token(), self._account)

    def _gmail(self, method, suffix, account, body=None):
        """Send one Gmail API request after an exact-bearer identity check.

        Args:
            method: HTTP method; POST and DELETE are writes.
            suffix: Path below the pinned users/{email} prefix.
            account: Enrolled (subject, email) pair the bearer must identify.
            body: Optional JSON request body.

        Returns:
            The decoded JSON response, or None for a delete.

        Raises:
            NotSent: A write failed before the request reached the sender.
            OAuthError: Any other failure, including every failure of the send.
        """
        try:
            token = self._token()
            # The immutable local token value is used in both calls; no refresh path.
            _, email = self._bound(token, account)
            url = _GMAIL + urllib.parse.quote(email, safe="") + suffix
            headers = {"Authorization": "Bearer " + token}
            payload = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                payload = json.dumps(body, allow_nan=False, separators=(",", ":")).encode()
        except (OAuthError, ValueError, TypeError) as error:
            if method in ("POST", "DELETE"):
                raise NotSent("Gmail write not sent; " + _reason(error)) from None
            raise
        status, _, raw = self._send(method, url, headers, payload)
        if method == "DELETE":
            if status not in (200, 204) or (raw.strip() and _json(raw) != {}):
                raise OAuthError("unexpected Gmail delete response")
            return None
        if status not in (200, 201):
            raise OAuthError("unexpected Gmail response")
        return _json(raw)

    def _list(self, suffix, key):
        """Fetch one complete, single-page Gmail listing and return its list of objects."""
        response_object = self._gmail("GET", suffix, self._account)
        values = response_object.get(key, [])
        if (response_object.get("nextPageToken") or not isinstance(values, list)
                or any(not isinstance(value, dict) for value in values)):
            raise OAuthError("incomplete or invalid Gmail listing")
        return values

    def list_filters(self):
        """Return every Gmail filter, refusing an incomplete listing."""
        return self._list("/settings/filters", "filter")

    def list_labels(self):
        """Return every Gmail label, refusing an incomplete listing."""
        return self._list("/labels", "labels")

    def get_filter(self, filter_id):
        """Return one Gmail filter by ID."""
        return self._gmail("GET", "/settings/filters/" + _item_id(filter_id), self._account)

    def create_filter(self, payload, account):
        """Create one recipient filter that adds one existing user label.

        Raises:
            NotSent: The payload is outside the supported closed schema or a
                pre-send check failed; nothing was sent.
            OAuthError: The send failed or returned an unexpected response.
        """
        if (not isinstance(payload, dict) or set(payload) != {"criteria", "action"}
                or not isinstance(payload["criteria"], dict)
                or set(payload["criteria"]) != {"to"}
                or not isinstance(payload["criteria"]["to"], str)
                or not payload["criteria"]["to"]
                or not isinstance(payload["action"], dict)
                or set(payload["action"]) != {"addLabelIds"}):
            raise NotSent("only recipient filters adding one existing label are supported")
        label_ids = payload["action"]["addLabelIds"]
        if (not isinstance(label_ids, list) or len(label_ids) != 1
                or not isinstance(label_ids[0], str)
                or not re.fullmatch(r"Label_[0-9]+", label_ids[0])):
            raise NotSent("only recipient filters adding one existing user label are supported")
        return self._gmail("POST", "/settings/filters", account, payload)

    def delete_filter(self, filter_id, account):
        """Delete one filter by ID after the same pre-send checks as create.

        Raises:
            NotSent: The ID is invalid or a pre-send check failed; nothing was sent.
            OAuthError: The send failed or returned an unexpected response.
        """
        try:
            quoted_id = _item_id(filter_id)
        except OAuthError as error:
            raise NotSent(str(error)) from None
        self._gmail("DELETE", "/settings/filters/" + quoted_id, account)


def _client(path):
    """Read and validate the private OAuth Desktop client file and return (client_id, client_secret)."""
    with contextlib.ExitStack() as resources:
        path = Path(path)
        parent = open_dir_nofollow(path.parent)
        resources.callback(os.close, parent)
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        resources.callback(os.close, fd)
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise OAuthError("desktop client configuration must be a private mode-0600 file")
        raw = resources.enter_context(os.fdopen(fd, "rb", closefd=False)).read(32_769)
        if len(raw) > 32_768:
            raise OAuthError("desktop client configuration too large")
    config = _json(raw)
    desktop = config.get("installed")
    if set(config) != {"installed"} or not isinstance(desktop, dict):
        raise OAuthError("OAuth Desktop app configuration required")
    client_id, client_secret = desktop.get("client_id"), desktop.get("client_secret")
    if (not isinstance(client_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id)
            or not isinstance(client_secret, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{1,512}", client_secret)
            or desktop.get("auth_uri") not in (_AUTH, "https://accounts.google.com/o/oauth2/auth")
            or desktop.get("token_uri") != _TOKEN):
        raise OAuthError("invalid OAuth Desktop app configuration")
    return client_id, client_secret


class _Loopback(http.server.HTTPServer):
    allow_reuse_address = False

    def get_request(self):
        """Accept a connection and bound how long a slow client may block the loopback server."""
        client_socket, address = super().get_request()
        client_socket.settimeout(2)
        return client_socket, address


class _Callback(http.server.BaseHTTPRequestHandler):
    def log_message(self, message_format, *args):
        """Suppress request logging so callback details never reach the terminal."""
        pass

    def do_GET(self):
        """Accept exactly one valid callback carrying the expected state and an authorization code."""
        target = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(target.query, max_num_fields=16)
        expected = self.server.oauth_state
        states, codes = params.get("state", []), params.get("code", [])
        valid = (
            self.headers.get_all("Host") == [f"127.0.0.1:{self.server.server_port}"]
            and not target.scheme and not target.netloc and target.path == "/"
            and len(states) == len(codes) == 1
            and states[0].isascii() and hmac.compare_digest(states[0], expected)
            and re.fullmatch(r"[A-Za-z0-9_./~+-]{1,4096}", codes[0])
            and "error" not in params
        )
        if valid:
            self.server.oauth_code = codes[0]
        self.send_response(200 if valid else 400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b"Login received. Return to the CLI." if valid else b"Invalid callback.")


class _QuietLoopback(_Loopback):
    def handle_error(self, request, client_address):
        """Discard server errors silently so callback details are never printed."""
        pass


@dataclass(frozen=True)
class _CertificateResponse:
    status: int
    headers: object
    data: bytes


def _certificate(url, method="GET", body=None, headers=None, **kwargs):
    """Fetch Google's signing certificates through the pinned request path and refuse any other endpoint."""
    if (url, method, body) != (_CERTS, "GET", None):
        raise OAuthError("unexpected Google signing certificate endpoint")
    return _CertificateResponse(*_request(method, url, headers or {}, body))


def _id_claims(raw, client_id, nonce):
    """Verify the signed ID token and its audience and nonce, and return its claims."""
    from google.oauth2 import id_token

    claims = id_token.verify_oauth2_token(raw, _certificate, audience=client_id)
    actual_nonce = claims.get("nonce")
    if (not isinstance(actual_nonce, str) or not actual_nonce.isascii()
            or not hmac.compare_digest(actual_nonce, nonce)
            or claims.get("aud") != client_id
            or claims.get("azp", client_id) != client_id):
        raise OAuthError("Google ID token audience or nonce mismatch")
    return claims


def _token_result(result):
    """Validate the token endpoint response and return (expires_in, access_token, id_token)."""
    expires, raw_scope, bearer, raw_id = (result.get(key) for key in
                                         ("expires_in", "scope", "access_token", "id_token"))
    if not isinstance(raw_scope, str):
        raise OAuthError("Google did not report granted OAuth scopes")
    granted = {_EMAIL_SCOPE if item == "email" else item for item in raw_scope.split()}
    if (granted != set(_SCOPES) or result.get("token_type", "").lower() != "bearer"
            or type(expires) is not int or not 1 <= expires <= 86400
            or not isinstance(bearer, str) or not isinstance(raw_id, str)):
        raise OAuthError("Google did not grant exactly the required credentials and scopes")
    return expires, bearer, raw_id


def login(client_file, expected_account=None):
    """Interactive Desktop app OAuth. Never persist tokens or automatically refresh."""
    try:
        from google_auth_oauthlib.flow import Flow

        client_id, client_secret = _client(client_file)
        nonce = secrets.token_urlsafe(32)
        with _QuietLoopback(("127.0.0.1", 0), _Callback) as callback:
            callback.oauth_code = None
            callback.oauth_state = secrets.token_urlsafe(32)
            redirect = f"http://127.0.0.1:{callback.server_port}"
            flow = Flow.from_client_config(
                {"installed": {"client_id": client_id, "client_secret": client_secret,
                               "auth_uri": _AUTH, "token_uri": _TOKEN}},
                scopes=_SCOPES, redirect_uri=redirect, autogenerate_code_verifier=True,
            )
            authorization, state = flow.authorization_url(
                access_type="online", prompt="select_account", nonce=nonce,
                state=callback.oauth_state,
                include_granted_scopes="false",
            )
            if (state != callback.oauth_state or not flow.code_verifier
                    or not webbrowser.open(authorization, new=2)):
                raise OAuthError("open a local browser for private Google login")
            deadline = time.monotonic() + 180
            while callback.oauth_code is None and time.monotonic() < deadline:
                callback.timeout = min(1, max(0, deadline - time.monotonic()))
                callback.handle_request()
            code = callback.oauth_code
        if code is None:
            raise OAuthError("Google login timed out")
        fields = {"code": code, "client_id": client_id, "client_secret": client_secret,
                  "code_verifier": flow.code_verifier, "redirect_uri": redirect,
                  "grant_type": "authorization_code"}
        start = time.monotonic()
        _, _, raw = _request(
            "POST", _TOKEN, {"Content-Type": "application/x-www-form-urlencoded"},
            urllib.parse.urlencode(fields).encode("ascii"),
        )
        expires, bearer, raw_id = _token_result(_json(raw))
        claims = _id_claims(raw_id, client_id, nonce)
        # Validate at_hash if Google included it; exact-bearer userinfo also
        # independently proves subject + verified email before building trust.
        if "at_hash" in claims:
            import base64
            digest = hashlib.sha256(bearer.encode("ascii")).digest()[:16]
            encoded = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
            if claims["at_hash"] != encoded:
                raise OAuthError("Google ID token was issued for another bearer")
        account = _identity(claims)
        if expected_account is not None and expected_account != account:
            raise OAuthError("signed Google account differs from the enrolled account")
        transport = GmailTransport(bearer, account, start + expires)
        transport.identity()
        return transport
    except OAuthError:
        raise
    except Exception:
        raise OAuthError("Google login failed; credentials and callback details suppressed") from None

"""Synthetic-only auth and exact-bearer transport checks."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import oauth

ACCOUNT = ("subject1", "synthetic@gmail.com")
BEARER = "synthetic.bearer"
GOOD = {"sub": ACCOUNT[0], "email": ACCOUNT[1], "email_verified": True}
BODY = {"criteria": {"to": "alias@example.test"}, "action": {"addLabelIds": ["Label_2"]}}


class OAuthTransportTests(unittest.TestCase):
    def session(self, claims=GOOD, status=200, response=None):
        """Build a transport over a recording fake sender and return it with the recorded calls."""
        calls = []

        def send(method, url, headers, data):
            """Record the request, answer userinfo with the claims and every other request with the configured response."""
            calls.append((method, url, headers, data))
            if url == oauth._USERINFO:
                return 200, {}, json.dumps(claims).encode()
            if method == "DELETE":
                return 204, {}, b""
            return status, {}, json.dumps(response if response is not None else BODY).encode()

        client = oauth.GmailTransport(BEARER, ACCOUNT, time.monotonic() + 600, send)
        return client, calls

    def test_create_and_delete_each_use_exact_checked_bearer(self):
        """Each write is preceded by a userinfo check and sends the same bearer."""
        client, calls = self.session()
        client.create_filter(BODY, ACCOUNT)
        client.delete_filter("id_42=", ACCOUNT)
        root = oauth._GMAIL + "synthetic%40gmail.com/settings/filters"
        self.assertEqual([(method, url) for method, url, _, _ in calls], [
            ("GET", oauth._USERINFO), ("POST", root),
            ("GET", oauth._USERINFO), ("DELETE", root + "/id_42%3D"),
        ])
        self.assertEqual([entry[2]["Authorization"] for entry in calls], ["Bearer " + BEARER] * 4)
        self.assertEqual(json.loads(calls[1][3]), BODY)
        self.assertNotIn(BEARER, repr(client))

    def test_subject_email_verified_and_hd_checked_before_any_mutation(self):
        """A wrong subject, email, verification flag or hosted domain stops a write after the userinfo call only."""
        for defect in ({"sub": "other"}, {"email": "other@gmail.com"},
                       {"email_verified": "true"}, {"email_verified": 1},
                       {"email": "synthetic@example.test"}, {"hd": "example.test"}):
            with self.subTest(defect=defect):
                for mutation, value in (("create_filter", BODY), ("delete_filter", "managed_id")):
                    client, calls = self.session(GOOD | defect)
                    with self.assertRaises(oauth.OAuthError):
                        getattr(client, mutation)(value, ACCOUNT)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0][1], oauth._USERINFO)

    def test_different_enrolled_account_stops_before_api(self):
        """A write for a different enrolled account makes no API call."""
        client, calls = self.session()
        with self.assertRaises(oauth.OAuthError):
            client.delete_filter("managed_id", ("different", ACCOUNT[1]))
        self.assertFalse(calls)

    def test_token_change_after_userinfo_blocks_write(self):
        """A bearer that changes after the userinfo check blocks the write."""
        client, calls = self.session()
        with patch.object(oauth.GmailTransport, "_token", side_effect=[BEARER, "other-token"]):
            with self.assertRaises(oauth.OAuthError):
                client.create_filter(BODY, ACCOUNT)
        self.assertEqual(len(calls), 1)

    def test_no_generic_paths_or_label_and_forward_writes(self):
        """Path-like IDs and forwarding actions are rejected without any call."""
        client, calls = self.session()
        for identifier in ("../labels", "x?ignore=", "..", "https://wrong.example"):
            with self.subTest(identifier=identifier), self.assertRaises(oauth.OAuthError):
                client.delete_filter(identifier, ACCOUNT)
        bad = BODY | {"action": {"forward": "other@example.test"}}
        with self.assertRaises(oauth.OAuthError):
            client.create_filter(bad, ACCOUNT)
        self.assertFalse(calls)

    def test_failed_write_has_no_retry_or_redirection(self):
        """A failed write is never retried, never leaks the bearer, and redirects are refused."""
        for status in (302, 401, 429, 500):
            with self.subTest(status=status):
                client, calls = self.session(status=status, response={"diagnostic": BEARER})
                with self.assertRaises(oauth.OAuthError) as raised:
                    client.create_filter(BODY, ACCOUNT)
                self.assertNotIn(BEARER, str(raised.exception))
                self.assertEqual([method for method, *_ in calls], ["GET", "POST"])
        self.assertIsNone(oauth._NoRedirect().redirect_request(
            None, None, 307, "Redirect", {}, "https://unexpected.example/",
        ))

    def test_write_failures_before_the_send_call_are_not_sent(self):
        """Every pre-send failure of a write is NotSent and makes no Gmail call."""
        cases = [
            ("identity", GOOD | {"sub": "other"}, ACCOUNT, BODY, "managed_id"),
            ("unverified", GOOD | {"email_verified": False}, ACCOUNT, BODY, "managed_id"),
            ("account", GOOD, ("different", ACCOUNT[1]), BODY, "managed_id"),
            ("payload-or-id", GOOD, ACCOUNT, BODY | {"action": {"forward": "x@example.test"}}, ".."),
        ]
        for name, claims, account, body, filter_id in cases:
            for mutation, value in (("create_filter", body), ("delete_filter", filter_id)):
                with self.subTest(case=name, mutation=mutation):
                    client, calls = self.session(claims)
                    with self.assertRaises(oauth.NotSent):
                        getattr(client, mutation)(value, account)
                    self.assertEqual({method for method, *_ in calls} - {"GET"}, set())

    def test_expired_token_and_failed_userinfo_are_not_sent(self):
        """Token expiry and a failed userinfo request stop a write before it is sent."""
        expired = oauth.GmailTransport(BEARER, ACCOUNT, time.monotonic() - 1, Mock())
        with self.assertRaises(oauth.NotSent):
            expired.create_filter(BODY, ACCOUNT)
        expired._send.assert_not_called()
        failing = Mock(side_effect=oauth.OAuthError("Google request failed; no automatic retry"))
        transport = oauth.GmailTransport(BEARER, ACCOUNT, time.monotonic() + 600, failing)
        with self.assertRaises(oauth.NotSent):
            transport.delete_filter("managed_id", ACCOUNT)
        self.assertEqual([call.args[1] for call in failing.call_args_list], [oauth._USERINFO])

    def test_token_change_after_userinfo_is_not_sent(self):
        """A bearer change between the identity check and the send is NotSent."""
        client, calls = self.session()
        with patch.object(oauth.GmailTransport, "_token", side_effect=[BEARER, "other-token"]):
            with self.assertRaises(oauth.NotSent):
                client.create_filter(BODY, ACCOUNT)
        self.assertEqual([method for method, *_ in calls], ["GET"])

    def test_failures_of_the_send_call_are_never_not_sent(self):
        """A failure from the write's own send call or response stays uncertain."""
        for status in (401, 500):
            with self.subTest(status=status):
                client, _ = self.session(status=status)
                with self.assertRaises(oauth.OAuthError) as raised:
                    client.create_filter(BODY, ACCOUNT)
                self.assertNotIsInstance(raised.exception, oauth.NotSent)

        def send_failing_on_write(method, url, headers, data):
            """Answer userinfo, then fail the write as a transport error would."""
            if url == oauth._USERINFO:
                return 200, {}, json.dumps(GOOD).encode()
            raise oauth.OAuthError("Google request failed; no automatic retry")

        transport = oauth.GmailTransport(BEARER, ACCOUNT, time.monotonic() + 600,
                                         send_failing_on_write)
        for mutation, value in (("create_filter", BODY), ("delete_filter", "managed_id")):
            with self.subTest(mutation=mutation):
                with self.assertRaises(oauth.OAuthError) as raised:
                    getattr(transport, mutation)(value, ACCOUNT)
                self.assertNotIsInstance(raised.exception, oauth.NotSent)

    def test_read_failures_are_never_not_sent(self):
        """NotSent is reserved for writes; failed reads keep their ordinary error."""
        client, _ = self.session(GOOD | {"sub": "other"})
        with self.assertRaises(oauth.OAuthError) as raised:
            client.list_filters()
        self.assertNotIsInstance(raised.exception, oauth.NotSent)

    def test_expiry_has_no_hidden_refresh(self):
        """An expired token fails without any request or refresh."""
        send = Mock()
        transport = oauth.GmailTransport(BEARER, ACCOUNT, time.monotonic() - 1, send)
        with self.assertRaises(oauth.OAuthError):
            transport.identity()
        send.assert_not_called()

    def test_list_cannot_silently_accept_incomplete_snapshot(self):
        """A paged or malformed listing is refused, while an empty complete one is accepted."""
        client, _ = self.session(response={"filter": [], "nextPageToken": "remaining"})
        with self.assertRaises(oauth.OAuthError):
            client.list_filters()
        client, _ = self.session(response={"filter": ["unexpected"]})
        with self.assertRaises(oauth.OAuthError):
            client.list_filters()
        for key, action in (("filter", "list_filters"), ("labels", "list_labels")):
            client, _ = self.session(response={key: []})
            self.assertEqual(getattr(client, action)(), [])

    def test_client_rejects_swapped_endpoint_mode_and_symlink(self):
        """The client file is refused when it is a symlink, not mode 0600, or names another token endpoint."""
        with tempfile.TemporaryDirectory() as directory:
            client_path = Path(directory, "client.json")
            data = {"installed": {
                "client_id": "synthetic.apps.googleusercontent.com",
                "client_secret": "synthetic_value",
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": oauth._TOKEN,
            }}
            client_path.write_text(json.dumps(data))
            client_path.chmod(0o600)
            self.assertEqual(oauth._client(client_path)[0], data["installed"]["client_id"])
            alias = Path(directory, "alias.json")
            alias.symlink_to(client_path)
            with self.assertRaises(OSError):
                oauth._client(alias)
            client_path.chmod(0o644)
            with self.assertRaises(oauth.OAuthError):
                oauth._client(client_path)
            client_path.chmod(0o600)
            data["installed"]["token_uri"] = "https://unexpected.example/"
            client_path.write_text(json.dumps(data))
            with self.assertRaises(oauth.OAuthError):
                oauth._client(client_path)

    def test_grants_are_exact_and_expiration_not_boolean(self):
        """Only the exact required scopes and an integer lifetime are accepted from the token response."""
        scopes = " ".join(oauth._SCOPES).replace(oauth._EMAIL_SCOPE, "email")
        valid = {"expires_in": 3600, "scope": scopes, "token_type": "Bearer",
                 "access_token": BEARER, "id_token": "synthetic.idtoken"}
        self.assertEqual(oauth._token_result(valid), (3600, BEARER, "synthetic.idtoken"))
        for override in (
            {"expires_in": True}, {"scope": "openid"},
            {"scope": scopes + " https://www.googleapis.com/auth/gmail.readonly"},
            {"token_type": "Basic"}, {"id_token": None},
        ):
            with self.subTest(override=override), self.assertRaises(oauth.OAuthError):
                oauth._token_result(valid | override)


if __name__ == "__main__":
    unittest.main()

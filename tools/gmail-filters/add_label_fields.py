"""Add empty label fields through bw stdin, retaining an unverified-item journal."""

from contextlib import contextmanager
import threading
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from gmail_filters import Parser, load_filters
from planner import registered
from safe_io import (InputError, parse_json, publish_outputs, read_bounded,
                     require_supported_platform)
from vault import addresses, eligible, has_label, normalize_domain

SCHEMA_KEYS = frozenset({
    "id", "organizationId", "folderId", "type", "name", "notes", "favorite", "reprompt",
    "fields", "login", "secureNote", "card", "identity", "sshKey", "passwordHistory",
    "creationDate", "revisionDate", "deletedDate", "archivedDate", "archived", "collectionIds",
    "organizationUseTotp", "edit", "viewPassword", "attachments", "username", "password",
    "passwordRevisionDate", "totp", "uris", "uri", "match", "fido2Credentials", "credentialId",
    "keyType", "keyAlgorithm", "keyCurve", "keyValue", "rpId", "userHandle", "userName",
    "counter", "rpName", "userDisplayName", "discoverable", "value", "linkedId", "url",
    "fileName", "size", "sizeName", "key", "lastUsedDate", "brand", "number", "expMonth",
    "expYear", "code", "cardholderName", "title", "firstName", "middleName", "lastName",
    "address1", "address2", "address3", "city", "state", "postalCode", "country", "company",
    "email", "phone", "ssn", "passportNumber", "licenseNumber", "privateKey", "publicKey",
    "keyFingerprint", "object", "httpAuthenticationEnabled", "permissions",
    "autofillOnPageLoad", "uriChecksum", "localData", "partial", "delete", "restore",
})
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,79}")


def verification_failure(expected, actual):
    """Create a fixed-code error with only sanitized schema paths attached."""
    error = InputError("VERIFY_FAILED")
    error.paths = difference_paths(expected, actual)
    return error


def diagnostic(*parts):
    """Write value-free diagnostics without letting a broken display alter execution."""
    try:
        print(*parts, file=sys.stderr)
    except Exception:
        pass


def difference_paths(expected, actual, prefix=""):
    """Return stable schema paths only, sanitizing keys and never including values."""
    paths = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            safe_key = key if key in SCHEMA_KEYS and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key, re.ASCII) else "?"
            path = prefix + ("." if prefix else "") + safe_key
            if key not in expected or key not in actual:
                paths.append(path)
            else:
                paths.extend(difference_paths(expected[key], actual[key], path))
    elif isinstance(expected, list) and isinstance(actual, list):
        for index in range(max(len(expected), len(actual))):
            path = f"{prefix}[{index}]"
            if index >= len(expected) or index >= len(actual):
                paths.append(path)
            else:
                paths.extend(difference_paths(expected[index], actual[index], path))
    elif not same_json(expected, actual):
        paths.append(prefix or "?")
    return sorted(set(paths))[:10]


class Progress:
    """Best-effort terminal-only progress that never participates in write decisions."""

    def __init__(self, stream):
        """Detect terminal capability without allowing display errors to escape."""
        self.stream, self.width = stream, 0
        self.current_identifier = None
        self.interrupted = False
        try:
            self.enabled = bool(stream.isatty())
        except Exception:
            self.enabled = False

    def draw(self, text):
        """Redraw one counts-only line, disabling display after any drawing failure."""
        if self.enabled:
            try:
                self.stream.write("\r" + text.ljust(self.width))
                self.stream.flush()
                self.width = len(text)
            except Exception:
                self.enabled = False
                self.width = 0

    def clear(self):
        """Clear an active progress line before ordinary output."""
        if self.width:
            self.draw("")
            self.draw("")
            self.width = 0

    @contextmanager
    def activity(self):
        """Animate an unknown-length read and always stop its helper before returning."""
        stopped = threading.Event()

        def animate():
            """Display a simple activity indicator until the read finishes."""
            ticks = 0
            while not stopped.wait(0.1):
                ticks = ticks % 3 + 1
                try:
                    self.draw("." * ticks)
                except KeyboardInterrupt:
                    self.interrupted = True
                    return

        thread = None
        try:
            if self.enabled:
                self.draw(".")
                try:
                    thread = threading.Thread(target=animate, daemon=True, name="gmail-filter-progress")
                    thread.start()
                except Exception:
                    pass
            yield
        finally:
            stopped.set()
            if thread is not None and thread.ident is not None:
                thread.join()
            self.clear()
            if self.interrupted:
                raise KeyboardInterrupt


def item_identifier(item):
    """Require a bounded identifier safe for argv and stop diagnostics."""
    identifier = item.get("id")
    if not isinstance(identifier, str) or not IDENTIFIER.fullmatch(identifier):
        raise InputError("INVALID_ITEM_ID")
    return identifier


def bw(arguments, content=None):
    """Capture all CLI output in memory and suppress subprocess diagnostics."""
    options = {"input": content} if content is not None else {"stdin": subprocess.DEVNULL}
    result = subprocess.run(["bw", *arguments, "--nointeraction"], **options, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise InputError(f"BW_FAILED_{abs(result.returncode)}")
    return parse_json(result.stdout)


def is_target(item, filters, domain):
    """Recheck eligibility, absence of a label field and lack of registered recipients."""
    return (eligible(item) and not has_label(item)
            and not any(registered(entry["properties"], address)
                        for address in addresses(item, domain) for entry in filters))


def journal_identifier(path):
    """Read only a validated ID from an existing journal, never following symlinks."""
    if not os.path.lexists(path):
        return None
    if Path(path).is_symlink():
        raise InputError("INVALID_JOURNAL")
    try:
        value = read_bounded(path, 81).decode("ascii").strip()
    except (UnicodeError, InputError):
        raise InputError("INVALID_JOURNAL") from None
    if not IDENTIFIER.fullmatch(value):
        raise InputError("INVALID_JOURNAL")
    return value


def remove_journal(path):
    """Remove a verified journal and durably record its removal."""
    os.unlink(path)
    descriptor = os.open(os.path.dirname(path) or ".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def same_json(first, second):
    """Compare JSON structure and scalar types, distinguishing booleans and numbers."""
    return json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


def unsafe_item(item):
    """Compare each nonempty Hidden value with the first Hidden value of that name."""
    seen = {}
    for field in item.get("fields") or []:
        name, value = field.get("name"), field.get("value")
        if field.get("type") == 1 and name:
            if name not in seen:
                seen[name] = value
            elif value and seen[name] != value:
                return True
    return False


def comparable_item(item):
    """Ignore only revision metadata, empty password history and server attachment URLs."""
    result = deepcopy({key: value for key, value in item.items()
                       if key not in ("fields", "revisionDate")})
    if result.get("passwordHistory") is None or result.get("passwordHistory") == []:
        result.pop("passwordHistory", None)
    if isinstance(result.get("attachments"), list):
        result["attachments"] = [{key: value for key, value in attachment.items() if key != "url"}
                                 if isinstance(attachment, dict) else attachment
                                 for attachment in result["attachments"]]
    return result


def comparison_pair(before, actual):
    """Use identical narrowly normalized data for verification and difference diagnostics."""
    original = comparable_item(before)
    original["fields"] = deepcopy(list(before.get("fields") or [])) + [
        {"name": "gmail-label", "type": 0, "value": "", "linkedId": None}]
    if not isinstance(actual, dict):
        return original, actual
    verified = comparable_item(actual)
    verified["fields"] = deepcopy(actual.get("fields"))
    fields = verified["fields"]
    appended_index = len(original["fields"]) - 1
    if (isinstance(fields, list) and len(fields) > appended_index
            and isinstance(fields[appended_index], dict)):
        appended = fields[appended_index]
        if appended.get("value") in (None, ""):
            appended["value"] = ""
        if appended.get("linkedId") is None:
            appended["linkedId"] = None
    old_login, new_login = original.get("login"), verified.get("login")
    if (isinstance(old_login, dict) and isinstance(new_login, dict)
            and old_login.get("password") in (None, "") and new_login.get("password") in (None, "")
            and old_login.get("passwordRevisionDate") is not None
            and new_login.get("passwordRevisionDate") is None):
        old_login.pop("passwordRevisionDate", None)
        new_login.pop("passwordRevisionDate", None)
    return original, verified


def apply_one(identifier, filters, domain, journal):
    """Write one revalidated item; leave its journal on any unverified outcome."""
    before = bw(["get", "item", identifier])
    if not isinstance(before, dict) or item_identifier(before) != identifier:
        raise InputError("INVALID_ITEM")
    if not is_target(before, filters, domain):
        return False
    if unsafe_item(before):
        return "UNSAFE_ITEM"
    expected = deepcopy(before)
    expected["fields"] = list(expected.get("fields") or []) + [
        {"name": "gmail-label", "value": "", "type": 0, "linkedId": None}]
    encoded = base64.b64encode(json.dumps(expected).encode("utf-8"))
    publish_outputs([(journal, (identifier + "\n").encode("ascii"))])
    bw(["edit", "item", identifier], encoded)
    actual = bw(["get", "item", identifier])
    if not isinstance(actual, dict):
        raise verification_failure(*comparison_pair(before, actual))
    original_fields = before.get("fields") or []
    actual_fields = actual.get("fields")
    if (not isinstance(actual_fields, list) or len(actual_fields) != len(original_fields) + 1
            or not same_json(actual_fields[:-1], original_fields)):
        raise verification_failure(*comparison_pair(before, actual))
    appended = actual_fields[-1]
    if (not isinstance(appended, dict) or appended.get("name") != "gmail-label"
            or type(appended.get("type")) is not int or appended["type"] != 0
            or appended.get("value") not in ("", None) or appended.get("linkedId") is not None
            or set(appended) - {"name", "type", "value", "linkedId"}):
        raise verification_failure(*comparison_pair(before, actual))
    original, verified = comparison_pair(before, actual)
    if not same_json(original, verified):
        raise verification_failure(original, verified)
    remove_journal(journal)
    return True


def _run(arguments, progress):
    """Run preview or bounded apply, reporting only counts, codes and stopped IDs."""
    stopped_identifier = None
    try:
        require_supported_platform()
        parser = Parser()
        parser.add_argument("--domain")
        parser.add_argument("--filters")
        parser.add_argument("--journal")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int)
        parser.add_argument("--confirm-item")
        parsed = parser.parse_args(arguments)
        if parsed.apply and (not parsed.journal or not parsed.limit or parsed.limit < 1):
            raise InputError("INVALID_ARGUMENTS")
        previous = journal_identifier(parsed.journal) if parsed.journal else None
        if parsed.confirm_item:
            if not previous or parsed.confirm_item != previous or parsed.apply:
                raise InputError("INVALID_CONFIRMATION")
            remove_journal(parsed.journal)
            print("CONFIRMED")
            return 0
        if previous:
            diagnostic("UNVERIFIED_ITEM", previous)
            return 1
        if not parsed.domain or not parsed.filters:
            raise InputError("INVALID_ARGUMENTS")
        domain, filters = normalize_domain(parsed.domain), load_filters(parsed.filters)
        with progress.activity():
            items = bw(["list", "items"])
        if not isinstance(items, list):
            raise InputError("INVALID_VAULT")
        candidates = [item for item in items if is_target(item, filters, domain)]
        targets = [item_identifier(item) for item in candidates]
        unsafe = 0
        if len(set(targets)) != len(targets):
            raise InputError("INVALID_VAULT")
        targets = []
        for item in candidates:
            identifier = item_identifier(item)
            if unsafe_item(item):
                unsafe += 1
                progress.clear()
                diagnostic("UNSAFE_ITEM", identifier)
            else:
                targets.append(identifier)
        if not parsed.apply:
            print(f"TARGETS count={len(targets)} unsafe={unsafe}")
            return int(bool(unsafe))
        changed = skipped = 0
        total = min(parsed.limit, len(targets))
        progress.draw(f"0/{total}")
        for identifier in targets:
            if changed + skipped >= parsed.limit:
                break
            stopped_identifier = identifier
            progress.current_identifier = identifier
            result = apply_one(identifier, filters, domain, parsed.journal)
            if result == "UNSAFE_ITEM":
                unsafe += 1
                progress.clear()
                diagnostic("UNSAFE_ITEM", identifier)
            elif result:
                changed += 1
            else:
                skipped += 1
            stopped_identifier = None
            progress.current_identifier = None
            progress.draw(f"{changed + skipped}/{total}")
        progress.clear()
        print(f"APPLIED count={changed} skipped={skipped} unsafe={unsafe}")
        return int(bool(unsafe))
    except InputError as error:
        progress.clear()
        diagnostic(str(error), stopped_identifier or "")
        for path in getattr(error, "paths", []):
            diagnostic("DIFF", path)
    except KeyboardInterrupt:
        progress.clear()
        diagnostic("INTERRUPTED", stopped_identifier or "")
    except Exception:
        progress.clear()
        diagnostic("INTERNAL_ERROR", stopped_identifier or "")
    finally:
        progress.clear()
    return 2


def main(arguments=None):
    """Contain interrupts from initialization, drawing, error handling and final cleanup."""
    progress = None
    try:
        progress = Progress(sys.stderr)
        return _run(arguments, progress)
    except KeyboardInterrupt:
        if progress is not None:
            try:
                progress.clear()
            except (Exception, KeyboardInterrupt):
                pass
            progress.enabled = False
            progress.width = 0
        try:
            diagnostic("INTERRUPTED", progress.current_identifier if progress else "")
        except KeyboardInterrupt:
            pass
        return 2


if __name__ == "__main__":
    sys.exit(main())

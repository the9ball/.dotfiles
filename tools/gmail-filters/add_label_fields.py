"""Add empty label fields through bw stdin, retaining an unverified-item journal."""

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

IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,79}")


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
        raise InputError("VERIFY_FAILED")
    original_fields = before.get("fields") or []
    actual_fields = actual.get("fields")
    if (not isinstance(actual_fields, list) or len(actual_fields) != len(original_fields) + 1
            or not same_json(actual_fields[:-1], original_fields)):
        raise InputError("VERIFY_FAILED")
    appended = actual_fields[-1]
    if (not isinstance(appended, dict) or appended.get("name") != "gmail-label"
            or type(appended.get("type")) is not int or appended["type"] != 0
            or appended.get("value") not in ("", None) or appended.get("linkedId") is not None
            or set(appended) - {"name", "type", "value", "linkedId"}):
        raise InputError("VERIFY_FAILED")
    original, verified = comparable_item(before), comparable_item(actual)
    if not same_json(original, verified):
        raise InputError("VERIFY_FAILED")
    remove_journal(journal)
    return True


def main(arguments=None):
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
            print("UNVERIFIED_ITEM", previous, file=sys.stderr)
            return 1
        if not parsed.domain or not parsed.filters:
            raise InputError("INVALID_ARGUMENTS")
        domain, filters = normalize_domain(parsed.domain), load_filters(parsed.filters)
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
                print("UNSAFE_ITEM", identifier, file=sys.stderr)
            else:
                targets.append(identifier)
        if not parsed.apply:
            print(f"TARGETS count={len(targets)} unsafe={unsafe}")
            return int(bool(unsafe))
        changed = skipped = 0
        for identifier in targets:
            if changed + skipped >= parsed.limit:
                break
            stopped_identifier = identifier
            result = apply_one(identifier, filters, domain, parsed.journal)
            if result == "UNSAFE_ITEM":
                unsafe += 1
                print("UNSAFE_ITEM", identifier, file=sys.stderr)
            elif result:
                changed += 1
            else:
                skipped += 1
            stopped_identifier = None
        print(f"APPLIED count={changed} skipped={skipped} unsafe={unsafe}")
        return int(bool(unsafe))
    except InputError as error:
        print(str(error), stopped_identifier or "", file=sys.stderr)
    except KeyboardInterrupt:
        print("INTERRUPTED", stopped_identifier or "", file=sys.stderr)
    except Exception:
        print("INTERNAL_ERROR", stopped_identifier or "", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

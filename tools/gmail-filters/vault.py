"""Read only the permitted projection of personal login items."""

import re

from safe_io import InputError

ADDRESS = re.compile(r"(?<![a-zA-Z0-9.!#$%&\x27*+/=?^_`{|}~@-])[a-z0-9+_][a-z0-9+_-]*(?:\.[a-z0-9+_-]+)*@"
                     r"[a-z0-9-]+(?:\.[a-z0-9-]+)+(?![\w.@-])", re.I | re.ASCII)


def normalize_domain(value):
    """Validate and lowercase an ASCII domain."""
    if not isinstance(value, str) or not value.isascii() or len(value) > 253:
        raise InputError("INVALID_DOMAIN")
    parts = value.lower().split(".")
    if len(parts) < 2 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                             for part in parts):
        raise InputError("INVALID_DOMAIN")
    return value.lower()


def eligible(item):
    """Validate a listed item and identify active personal login items."""
    if not isinstance(item, dict):
        raise InputError("INVALID_ITEM")
    return (item.get("type") == 1 and not item.get("organizationId")
            and not item.get("deletedDate") and not item.get("archivedDate")
            and not item.get("archived", False))


def text_fields(item):
    """Yield names and values only from Text fields, rejecting malformed structures."""
    fields = item.get("fields") or []
    if not isinstance(fields, list):
        raise InputError("INVALID_FIELDS")
    for field in fields:
        if not isinstance(field, dict):
            raise InputError("INVALID_FIELDS")
        if field.get("type") != 0:
            continue
        name, value = field.get("name"), field.get("value")
        if name is None:
            name = ""
        if not isinstance(name, str) or (value is not None and not isinstance(value, str)):
            raise InputError("INVALID_FIELDS")
        yield name, value or ""


def addresses(item, domain):
    """Extract domain addresses from username and non-label Text field values."""
    login = item.get("login")
    if not isinstance(login, dict):
        raise InputError("INVALID_LOGIN")
    username = login.get("username") or ""
    if not isinstance(username, str):
        raise InputError("INVALID_LOGIN")
    values = [username]
    values.extend(value for name, value in text_fields(item)
                  if name.strip().lower() != "gmail-label")
    return {match.group().lower() for value in values for match in ADDRESS.finditer(value)
            if match.group().lower().split("@")[1] == domain}


def has_label(item):
    """Check for any gmail-label field, regardless of its type."""
    fields = item.get("fields") or []
    if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
        raise InputError("INVALID_FIELDS")
    return any(isinstance(field.get("name"), str)
               and field["name"].strip().lower() == "gmail-label" for field in fields)


def read_vault(items, domain):
    """Return address specifications and organization count without reading secrets."""
    if not isinstance(items, list):
        raise InputError("INVALID_VAULT")
    collected, organization_count = {}, 0
    for identity, item in enumerate(items):
        if not isinstance(item, dict):
            raise InputError("INVALID_ITEM")
        if item.get("organizationId"):
            organization_count += 1
        if not eligible(item):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            raise InputError("INVALID_ITEM")
        specifications = [value for field_name, value in text_fields(item)
                          if field_name.strip().lower() == "gmail-label"] or [""]
        found = addresses(item, domain)
        if not found:
            assigned = [value for value in specifications if value.strip() not in ("", "-")]
            if assigned:
                collected.setdefault("", []).append((name, " / ".join(assigned), tuple(assigned)))
        for address in found:
            collected.setdefault(address, []).extend((name, value, identity) for value in specifications)
    return collected, organization_count

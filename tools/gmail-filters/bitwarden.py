"""Derive the address list from Bitwarden items without keeping any other vault data."""

from collections import Counter
import re

from planner import (normalize_address, normalize_domain, validate_address_list,
                     validate_label)
from safe_io import InputError

MAX_ITEMS = 100_000
MAX_FIELDS = 1024
MAX_FIELD_CHARACTERS = 65_536
LOGIN_ITEM = 1
TEXT_FIELD = 0
# Whitespace, comma, semicolon and angle brackets separate address tokens in a field value.
TOKEN = re.compile(r"[^\s,;<>]+")
# Quotes, parentheses and backslashes mean comment or quoted syntax this tool does not interpret.
QUOTED_SYNTAX = frozenset('"()\\')


def _items(document):
    """Return the item list from `bw list items` output or a plaintext individual export."""
    if isinstance(document, list):
        items = document
    elif (isinstance(document, dict) and document.get("encrypted") is False
          and isinstance(document.get("items"), list)):
        items = document["items"]
    else:
        raise InputError("UNSUPPORTED_VAULT_FORMAT")
    if len(items) > MAX_ITEMS:
        raise InputError("INPUT_TOO_LARGE")
    return items


def _in_scope(address, domains, include_subdomains):
    """Return whether an address belongs to a listed domain, or a descendant if allowed."""
    host = address.split("@")[1]
    return host in domains or (include_subdomains
                               and any(host.endswith("." + domain) for domain in domains))


def _collect(value, domains, include_subdomains, addresses, warnings):
    """Add in-scope addresses found in one searchable value; count unsupported candidates."""
    if value is None:
        return
    if not isinstance(value, str) or len(value) > MAX_FIELD_CHARACTERS:
        raise InputError("INVALID_SEARCHABLE_FIELD")
    quoted = any(character in value for character in QUOTED_SYNTAX)
    for match in TOKEN.finditer(value):
        token = match.group()
        if "@" not in token:
            continue
        try:
            address = normalize_address(token)
        except InputError:
            warnings["unsupported_address"] += 1
            continue
        if quoted:
            warnings["unsupported_address"] += 1
            continue
        if _in_scope(address, domains, include_subdomains):
            addresses.add(address)


def extract(document, domains, label, include_subdomains=False):
    """Build an address list from Bitwarden items.

    Only personal Login items are searched, and only their username and the
    values of Text-type custom fields. Passwords, TOTP seeds, notes, URIs,
    item names and Hidden/Boolean/Linked fields are never read. Organization
    items are skipped and counted.

    Args:
        document: Parsed `bw list items` output or plaintext individual export.
        domains: Domains to search for.
        label: The label assigned to every extracted address.
        include_subdomains: Also accept addresses on subdomains of `domains`.

    Returns:
        (address list document, Counter of warning codes).

    Raises:
        InputError: With a fixed code for any unsupported structure, or
            TOO_MANY_ADDRESSES when more than 1000 addresses are found.
    """
    if not isinstance(domains, (list, tuple)) or not domains or type(include_subdomains) is not bool:
        raise InputError("INVALID_ARGUMENTS")
    domains = sorted({normalize_domain(domain) for domain in domains})
    label = validate_label(label)
    warnings = Counter()
    addresses = set()
    for item in _items(document):
        if not isinstance(item, dict) or type(item.get("type")) is not int:
            raise InputError("INVALID_VAULT_ITEM")
        if item.get("organizationId") is not None:
            warnings["organization_item_skipped"] += 1
            continue
        if item["type"] != LOGIN_ITEM:
            continue
        login = item.get("login")
        fields = item.get("fields")
        if not isinstance(login, dict):
            raise InputError("INVALID_LOGIN")
        if fields is None:
            fields = []
        if not isinstance(fields, list) or len(fields) > MAX_FIELDS:
            raise InputError("INVALID_CUSTOM_FIELDS")
        _collect(login.get("username"), domains, include_subdomains, addresses, warnings)
        for custom_field in fields:
            if not isinstance(custom_field, dict) or type(custom_field.get("type")) is not int:
                raise InputError("INVALID_CUSTOM_FIELD")
            if custom_field["type"] == TEXT_FIELD:
                _collect(custom_field.get("value"), domains, include_subdomains,
                         addresses, warnings)
    hosts = {address.split("@")[1] for address in addresses}
    document = {"version": 1, "domains": sorted(set(domains) | hosts),
                "entries": [{"address": address, "label": label} for address in sorted(addresses)]}
    # The list must be accepted by `generate` (including its MAX_ENTRIES limit, which raises
    # TOO_MANY_ADDRESSES); never publish one it would refuse.
    validate_address_list(document)
    return document, warnings

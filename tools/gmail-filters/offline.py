"""Offline vault projection and confirmed-rule reconciliation (no network)."""

from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import re
import stat
import uuid

LIMIT = 32 * 1024 * 1024
MAX_ROWS = 100_000
MAX_FIELD = 65_536
SOURCES = {"username", "email_field", "text_field"}
WARNINGS = {"unsupported_address", "missing_id", "duplicate_id"}
TOKEN = re.compile(r'[^\s,;<>]+')
ATOM = r"[A-Za-z0-9!#$%&'*+\-/=?^_`{|}~]+"
LOCAL = re.compile(ATOM + r"(?:\." + ATOM + ")*", re.ASCII)
LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", re.ASCII)
# SHA-256 of a private evidence record; binding content keeps a reviewed plan
# digest from silently covering edited evidence.
EVIDENCE_REFERENCE = re.compile(r"sha256:[0-9a-f]{64}", re.ASCII)


class InputError(ValueError):
    """Only fixed error codes; never interpolates input values."""


def _pairs(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise InputError("duplicate_json_key")
        result[k] = v
    return result


def _constant(_):
    raise InputError("nonfinite_json_number")


def _float(value):
    number = float(value)
    if not (-float("inf") < number < float("inf")):
        raise InputError("nonfinite_json_number")
    return number


def parse_json(data):
    try:
        if not isinstance(data, bytes):
            raise InputError("invalid_json_input")
        if len(data) > LIMIT:
            raise InputError("json_too_large")
        decoded = data.decode("utf-8")
        # Bound nesting before invoking the decoder; ignore tokens inside strings.
        nesting = 0
        in_string = escaped = False
        for char in decoded:
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in "[{":
                nesting += 1
                if nesting > 64:
                    raise InputError("json_too_deep")
            elif char in "]}":
                nesting -= 1
                if nesting < 0:
                    raise InputError("invalid_json_input")
        return json.loads(decoded, object_pairs_hook=_pairs,
                          parse_constant=_constant, parse_float=_float)
    except InputError:
        raise
    except (OSError, ValueError, RecursionError, OverflowError):
        raise InputError("invalid_json_input") from None


def open_dir_nofollow(path):
    """Open each ancestor without following symlinks or accepting '..'."""
    path = Path(path).absolute()
    if '..' in path.parts or len(path.parts) < 1:
        raise OSError('unsafe path')
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def require_private_dir(fd):
    info = os.fstat(fd)
    if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise OSError('private directory required')


def read_json(path):
    path = Path(path)
    try:
        parent = open_dir_nofollow(path.parent)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as file:
                if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                    raise OSError('regular file required')
                data = file.read(LIMIT + 1)
        finally:
            os.close(parent)
    except OSError:
        raise InputError("invalid_json_input") from None
    return parse_json(data)


def canonical_bytes(value):
    try:
        return (json.dumps(value, sort_keys=True, ensure_ascii=True,
                           allow_nan=False, separators=(",", ":")) + "\n").encode("ascii")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise InputError("invalid_json_output") from None


def write_private(path, value):
    data = canonical_bytes(value)
    path = Path(path)
    if len(data) > LIMIT:
        raise InputError("json_too_large")
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise InputError("private_output_unsupported")
    try:
        parent = open_dir_nofollow(path.parent)
        try:
            require_private_dir(parent)
            fd = os.open(path.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as file:
                info = os.fstat(file.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                    raise OSError("private output file required")
                file.write(data)
                file.flush()
                os.fsync(file.fileno())
            os.fsync(parent)
        finally:
            os.close(parent)
    except OSError:
        raise InputError("private_output_failed") from None


def valid_uuid(value):
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return False
    return parsed.int != 0 and str(parsed) == value


def normalize_domain(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 253
            or not value.isascii() or "." not in value
            or not all(LABEL.fullmatch(x) for x in value.split("."))):
        raise InputError("invalid_domain")
    return value.lower()


def normalize_address(value):
    if not isinstance(value, str) or not 3 <= len(value) <= 254 or value.count("@") != 1:
        raise InputError("invalid_address")
    local, domain = value.split("@")
    if len(local) > 64 or not LOCAL.fullmatch(local):
        raise InputError("invalid_address")
    return local + "@" + normalize_domain(domain)


def _scope(address, domain, subdomains):
    host = address.rsplit("@", 1)[1]
    return host == domain or (subdomains and host.endswith("." + domain))


def _extract_text(value, source, domain, subdomains, addresses, warnings):
    if value is None:
        return
    if not isinstance(value, str) or len(value) > MAX_FIELD:
        raise InputError("invalid_searchable_field")
    for match in TOKEN.finditer(value):
        token = match.group()
        if "@" not in token:
            continue
        try:
            address = normalize_address(token)
        except InputError:
            warnings.add("unsupported_address")
            continue
        # Delimiters are whitespace, comma, semicolon and angle brackets.
        # Do not treat address-looking fragments in quoted strings/comments as standalone.
        if any(c in value for c in '"()\\'):
            warnings.add("unsupported_address")
            continue
        if _scope(address, domain, subdomains):
            addresses[address].add(source)


def extract(vault, *, vault_id, domain, include_subdomains=False):
    """Derive candidates without retaining any raw Bitwarden input field."""
    domain = normalize_domain(domain)
    if not valid_uuid(vault_id):
        raise InputError("invalid_vault_id")
    if type(include_subdomains) is not bool:
        raise InputError("invalid_subdomain_flag")
    if (not isinstance(vault, dict) or vault.get("encrypted") is not False
            or not isinstance(vault.get("items"), list)
            or len(vault["items"]) > MAX_ROWS):
        raise InputError("invalid_individual_vault")
    items = vault["items"]
    if any(not isinstance(i, dict) or type(i.get("type")) is not int for i in items):
        raise InputError("invalid_vault_item")
    if any(i.get("organizationId") is not None for i in items):
        raise InputError("invalid_individual_vault")
    ids = Counter(i["id"] for i in items if valid_uuid(i.get("id")))
    rows = []
    for item in items:
        if item["type"] != 1:
            continue
        item_id = item.get("id")
        warnings = set()
        addresses = defaultdict(set)
        if not valid_uuid(item_id):
            warnings.add("missing_id")
            item_id = None
        elif ids[item_id] != 1:
            warnings.add("duplicate_id")
            item_id = None
        login = item.get("login")
        fields = item.get("fields")
        if not isinstance(login, dict):
            raise InputError("invalid_login")
        if fields is None:
            fields = []
        if not isinstance(fields, list) or len(fields) > 1024:
            raise InputError("invalid_custom_fields")
        _extract_text(login.get("username"), "username", domain, include_subdomains,
                      addresses, warnings)
        for field in fields:
            if not isinstance(field, dict) or type(field.get("type")) is not int:
                raise InputError("invalid_custom_field")
            if field["type"] != 0:
                continue
            name = field.get("name")
            source = "email_field" if isinstance(name, str) and name.strip().lower() == "email" else "text_field"
            _extract_text(field.get("value"), source, domain, include_subdomains, addresses, warnings)
        rows.append({"item_id": item_id, "warnings": sorted(warnings),
                     "candidates": [{"address": address, "sources": sorted(sources)}
                                    for address, sources in sorted(addresses.items())]})
    return {"version": 1, "vault_id": vault_id, "domain": domain,
            "include_subdomains": include_subdomains,
            "items": sorted(rows, key=canonical_bytes)}


def _valid_sources(value):
    return (isinstance(value, list) and 0 < len(value) <= len(SOURCES)
            and all(isinstance(s, str) and s in SOURCES for s in value)
            and len(set(value)) == len(value))


def validate_scan(scan):
    if (not isinstance(scan, dict)
            or set(scan) != {"version", "vault_id", "domain", "include_subdomains", "items"}
            or type(scan["version"]) is not int or scan["version"] != 1
            or not valid_uuid(scan["vault_id"])
            or normalize_domain(scan["domain"]) != scan["domain"]
            or type(scan["include_subdomains"]) is not bool
            or not isinstance(scan["items"], list) or len(scan["items"]) > MAX_ROWS):
        raise InputError("invalid_scan")
    seen = set()
    for item in scan["items"]:
        if (not isinstance(item, dict) or set(item) != {"item_id", "warnings", "candidates"}
                or not isinstance(item["warnings"], list)
                or not all(isinstance(w, str) and w in WARNINGS for w in item["warnings"])
                or len(item["warnings"]) != len(set(item["warnings"]))
                or not isinstance(item["candidates"], list)):
            raise InputError("invalid_scan_item")
        item_id = item["item_id"]
        id_warnings = set(item["warnings"]) & {"missing_id", "duplicate_id"}
        if item_id is not None:
            if not valid_uuid(item_id) or item_id in seen or id_warnings:
                raise InputError("invalid_scan_item")
            seen.add(item_id)
        elif len(id_warnings) != 1:
            raise InputError("invalid_scan_item")
        addresses = set()
        for candidate in item["candidates"]:
            if (not isinstance(candidate, dict) or set(candidate) != {"address", "sources"}
                    or normalize_address(candidate["address"]) != candidate["address"]
                    or not _scope(candidate["address"], scan["domain"], scan["include_subdomains"])
                    or candidate["address"] in addresses or not _valid_sources(candidate["sources"])):
                raise InputError("invalid_scan_candidate")
            addresses.add(candidate["address"])

def rule_key(rule):
    return tuple(rule[k] for k in ("vault_id", "item_id", "address", "label"))


def _text(value, max_chars):
    return (isinstance(value, str) and 0 < len(value) <= max_chars
            and value.strip() == value and all(c.isprintable() for c in value))


def validate_rules(rules, *, proposed=False):
    """Validate confirmed (or proposed) rules without reading any remote state.

    Confirmed rules carry an attestation whose positive, negative and BCC
    evidence references are distinct SHA-256 digests of private evidence records.

    Raises:
        InputError: With a fixed code for any invalid or duplicate rule.
    """
    if not isinstance(rules, list) or len(rules) > MAX_ROWS:
        raise InputError("invalid_rules")
    fields = {"vault_id", "item_id", "address", "label", "sources"}
    if not proposed:
        fields.add("attestation")
    seen = set()
    for r in rules:
        if (not isinstance(r, dict) or set(r) != fields or not valid_uuid(r["vault_id"])
                or not valid_uuid(r["item_id"]) or normalize_address(r["address"]) != r["address"]
                or not _text(r["label"], 225) or not _valid_sources(r["sources"])):
            raise InputError("invalid_rule")
        key = rule_key(r)
        if key in seen:
            raise InputError("duplicate_rule")
        seen.add(key)
        if not proposed:
            a = r["attestation"]
            if (not isinstance(a, dict)
                    or set(a) != {"sub", "email", "condition", "route", "positive", "negative", "bcc"}
                    or a["condition"] != {"to": r["address"]}
                    or not all(_text(a[k], 256) for k in ("sub", "route"))
                    or not all(isinstance(a[k], str) and EVIDENCE_REFERENCE.fullmatch(a[k])
                               for k in ("positive", "negative", "bcc"))
                    or len({a[k] for k in ("positive", "negative", "bcc")}) != 3
                    or normalize_address(a["email"]) != a["email"]
                    or a["email"].rsplit("@", 1)[1] != "gmail.com"):
                raise InputError("invalid_attestation")
    return rules


def reconcile(scan, rules, *, proposed_rules=None):
    """Report observations without changing the human-confirmed source of truth."""
    validate_scan(scan)
    validate_rules(rules)
    if proposed_rules is not None:
        validate_rules(proposed_rules, proposed=True)
    vault_id = scan["vault_id"]
    by_item = defaultdict(list)
    for r in rules:
        if r["vault_id"] == vault_id:
            by_item[r["item_id"]].append(r)
    proposals = defaultdict(set)
    for r in proposed_rules or []:
        if r["vault_id"] == vault_id:
            proposals[(r["item_id"], r["address"])].add(r["label"])
    seen_ids = set()
    events = []

    def event(item_id, reason, **info):
        events.append({"item_id": item_id, "reason": reason, **info})

    for item in scan["items"]:
        item_id = item["item_id"]
        for warning in item["warnings"]:
            event(item_id, warning)
        candidates = item["candidates"]
        if not candidates:
            event(item_id, "no_candidate")
        if len(candidates) > 1:
            event(item_id, "multiple_candidates")
        if item_id is None:
            continue
        seen_ids.add(item_id)
        known = by_item[item_id]
        observed = {c["address"] for c in candidates}
        for c in candidates:
            address = c["address"]
            matches = [r for r in known if r["address"] == address]
            if not matches:
                event(item_id, "address_change" if known else "addition", **c)
            for r in matches:
                if set(r["sources"]) != set(c["sources"]):
                    event(item_id, "source_change", **c, label=r["label"])
                else:
                    event(item_id, "confirmed", **c, label=r["label"])
            old_labels = {r["label"] for r in matches}
            for label in sorted(proposals[(item_id, address)] - old_labels):
                event(item_id, "action_change" if matches else "addition", **c, label=label)
        for r in known:
            if r["address"] not in observed:
                event(item_id, "unobserved", address=r["address"], label=r["label"])
    for item_id, known in by_item.items():
        if item_id not in seen_ids:
            for r in known:
                event(item_id, "unobserved", address=r["address"], label=r["label"])
    return {"version": 1, "vault_id": vault_id, "events": sorted(events, key=canonical_bytes)}

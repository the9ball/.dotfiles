"""Tokenize recipient queries and plan deterministic, additive filter updates."""

from copy import deepcopy
import re
import unicodedata

from safe_io import InputError
from vault import ADDRESS

ACTIONS = frozenset({"label", "shouldArchive", "shouldMarkAsRead", "shouldStar", "shouldTrash",
                     "shouldNeverSpam", "shouldAlwaysMarkAsImportant",
                     "shouldNeverMarkAsImportant", "smartLabelToApply", "forwardTo"})
DEFAULTS = {"sizeOperator": "s_sl", "sizeUnit": "s_smb"}
CONDITIONS = {"from", "to", "subject", "hasTheWord"}
# Query references and exclusions must not inherit vault extraction boundaries.
QUERY_ADDRESS = re.compile(r"[a-z0-9+_-]+(?:\.[a-z0-9+_-]+)*@"
                             r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I | re.ASCII)


def tokenize(value):
    """Tokenize operators, quoted literals and delimiters without discarding unknown text."""
    if any(unicodedata.category(character) == "Cc" for character in value):
        raise InputError("INVALID_QUERY")
    tokens = re.findall(r'"[^"\\]*"|[(){}:\-]|[^\s(){}:\"]+', value)
    if "".join(tokens) != re.sub(r"\s+", "", value):
        # Whitespace inside quotes is significant and must remain intact.
        stripped = re.sub(r'"[^"\\]*"', 'Q', value)
        replaced = re.sub(r'"[^"\\]*"', 'Q', "".join(tokens))
        if re.sub(r"\s+", "", stripped) != replaced:
            raise InputError("INVALID_QUERY")
    return tokens


def recipient_tokens(value, default_to=False):
    """Return positive and negative recipient literals; reject unsupported grammar."""
    tokens = tokenize(value)
    if any("|-" in token for token in tokens if not token.startswith('"')):
        raise InputError("INVALID_QUERY")
    positive, negative = set(), set()
    position = 0

    def sequence(context, negated=False, closing=None, blocked=False):
        """Consume a nested query with inherited operator and negation context."""
        nonlocal position
        needs_operand = True
        while position < len(tokens):
            token = tokens[position]
            if token in (")", "}"):
                if token != closing or needs_operand:
                    raise InputError("INVALID_QUERY")
                position += 1
                return
            if token in ("OR", "AND"):
                if needs_operand:
                    raise InputError("INVALID_QUERY")
                needs_operand = True
                position += 1
                continue
            local_negative = negated
            if token == "-":
                local_negative = True
                position += 1
                if position == len(tokens):
                    raise InputError("INVALID_QUERY")
                token = tokens[position]
            local_context = context
            local_blocked = blocked
            if position + 1 < len(tokens) and tokens[position + 1] == ":":
                local_context = not blocked and token.lower() == "to"
                local_blocked = blocked or token.lower() != "to"
                position += 2
                if position == len(tokens):
                    raise InputError("INVALID_QUERY")
                token = tokens[position]
            position += 1
            if token in ("(", "{"):
                sequence(local_context, local_negative, ")" if token == "(" else "}",
                         local_blocked)
            elif token in (":", "-", ")", "}"):
                raise InputError("INVALID_QUERY")
            elif token not in ("OR", "AND"):
                literal = token.strip('"').lower()
                if local_negative:
                    negative.update(match.group().lower() for match in QUERY_ADDRESS.finditer(literal))
                elif local_context:
                    positive.update(part.strip() for part in re.split(r"[,;|<>]", literal)
                                    if ADDRESS.fullmatch(part.strip()))
            needs_operand = False
        if closing is not None or (tokens and needs_operand):
            raise InputError("INVALID_QUERY")

    sequence(default_to)
    return positive, negative


def recipients(properties):
    """Return registered and negated addresses; malformed queries are unsupported."""
    positive, negative = set(), set()
    for name in ("to", "hasTheWord"):
        found, denied = recipient_tokens(properties.get(name, ""), name == "to")
        positive.update(found)
        negative.update(denied)
    negative.update(match.group().lower() for match in QUERY_ADDRESS.finditer(
        properties.get("doesNotHaveTheWord", "")))
    return positive, negative


def registered(properties, address):
    """Fail closed when deciding whether a filter positively registers an address."""
    try:
        positive, negative = recipients(properties)
        return address in positive and address not in negative
    except InputError:
        return False


def mentions_address(value, address):
    """Match a complete address token for reference reporting only."""
    return any(match.group().lower() == address for match in QUERY_ADDRESS.finditer(value))


def specification(value):
    """Validate a label specification and preserve the supplied Gmail condition."""
    if any(not (ord(character) in (9, 10, 13) or 0x20 <= ord(character) <= 0xD7FF
                    or 0xE000 <= ord(character) <= 0xFFFD or 0x10000 <= ord(character) <= 0x10FFFF)
           for character in value):
        raise InputError("INVALID_VALUE")
    value = value.lstrip()
    if value.startswith("|") or value.rstrip().endswith(" |"):
        raise InputError("INVALID_VALUE")
    if value.strip() in ("", "-"):
        return value.strip(), None
    label, separator, condition = value.partition(" | ")
    if not separator:
        label = label.rstrip()
    if not label or label == "-" or label != label.strip() or len(label) > 225:
        raise InputError("INVALID_VALUE")
    stack = []
    for token in tokenize(label):
        if token in ("(", "{"):
            stack.append(token)
        elif token in (")", "}"):
            if not stack or stack.pop() != ("(" if token == ")" else "{"):
                raise InputError("INVALID_VALUE")
    if stack:
        raise InputError("INVALID_VALUE")
    if separator:
        recipient_tokens(condition)
    return label, condition if separator else None


def clause(address, condition):
    """Construct the canonical additive recipient clause."""
    return f"(to:({address}) ({condition}))" if condition else f"to:({address})"


def group_end(value, start=0):
    """Return the exclusive end of one balanced group, respecting quoted brackets."""
    stack, quoted = [], False
    for index in range(start, len(value)):
        character = value[index]
        if character == '"':
            quoted = not quoted
        if quoted:
            continue
        if character in "({":
            stack.append(character)
        elif character in ")}":
            if not stack or stack.pop() != ("(" if character == ")" else "{"):
                return None
            if not stack:
                return index + 1
    return None


def canonical_clause(value):
    """Recognize exactly one generated recipient clause and optional grouped condition."""
    if value.startswith("to:("):
        end = group_end(value, 3)
        return end == len(value) and ADDRESS.fullmatch(value[4:-1]) is not None
    if not value.startswith("(to:(") or group_end(value) != len(value):
        return False
    inner = value[1:-1]
    end = group_end(inner, 3)
    if end is None or ADDRESS.fullmatch(inner[4:end - 1]) is None:
        return False
    remainder = inner[end:]
    return remainder.startswith(" (") and group_end(remainder, 1) == len(remainder)


def rewrite(properties, additions):
    """Keep existing actions and group the entire old condition before adding clauses."""
    conditions = {name: value for name, value in properties.items()
                  if name not in ACTIONS and DEFAULTS.get(name) != value}
    if not conditions or set(conditions) - CONDITIONS:
        raise InputError("UNSUPPORTED_FILTER")
    for value in conditions.values():
        if not value.strip():
            raise InputError("UNSUPPORTED_FILTER")
        recipient_tokens(value)
    old = " ".join(f"({value})" if name == "hasTheWord" else f"{name}:({value})"
                   for name, value in conditions.items())
    query = conditions.get("hasTheWord", "")
    # Recognize a top-level OR sequence, then verify every suffix is our own clause.
    pieces, start, depth, quoted = [], 0, 0, False
    for index, character in enumerate(query):
        if character == '"':
            quoted = not quoted
        if not quoted:
            depth += (character in "({") - (character in ")}")
            if depth == 0 and query[index:index + 4] == " OR ":
                pieces.append(query[start:index])
                start = index + 4
    pieces.append(query[start:])
    first_group = False
    depth, quoted = 0, False
    for index, character in enumerate(pieces[0]):
        if character == '"':
            quoted = not quoted
        if not quoted:
            depth += (character in "({") - (character in ")}")
            if depth == 0:
                first_group = (pieces[0].startswith("(") and index == len(pieces[0]) - 1)
                break
    flat = (set(conditions) == {"hasTheWord"}
            and (canonical_clause(pieces[0]) or first_group)
            and all(canonical_clause(piece) for piece in pieces[1:]))
    result = {name: value for name, value in properties.items() if name not in CONDITIONS}
    result["hasTheWord"] = " OR ".join(([query] if flat else [f"({old})"]) + additions)
    return result


def plan(filters, collected, domain):
    """Aggregate all specifications before deciding against the original filter set."""
    output, decisions, pending, new_labels = deepcopy(filters), [], {}, {}
    for address, values in sorted(collected.items()):
        if not address:
            for record in values:
                name, value = record[:2]
                individual_values = record[2] if len(record) > 2 else (value,)
                try:
                    for individual_value in individual_values:
                        specification(individual_value)
                except InputError:
                    decisions.append(("", "", "INVALID_VALUE", (name, tuple(individual_values))))
                else:
                    decisions.append(("", "", "NO_ADDRESS", (name, value)))
            continue
        groups = {}
        for record in values:
            name, value = record[:2]
            identity = record[2] if len(record) > 2 else name
            groups.setdefault(identity, []).append((name, value))
        specifications = set()
        valid_items = 0
        for records in sorted(groups.values(), key=repr):
            try:
                parsed = {specification(value) for _, value in records}
            except InputError:
                decisions.append((address, "", "INVALID_VALUE",
                                  (records[0][0], tuple(sorted(value for _, value in records)))))
                continue
            valid_items += 1
            specifications.update(parsed)
        if not valid_items:
            continue
        specifications.discard(("", None))
        conflict = (("-", None) in specifications and len(specifications) > 1)
        for label, condition in specifications:
            conflict |= condition is not None and (label, None) in specifications
        if conflict:
            decisions.append((address, "", "CONFLICT", ""))
            continue
        if specifications == {("-", None)}:
            decisions.append((address, "", "EXCLUDED", ""))
            continue
        if not specifications:
            properties = [entry["properties"] for entry in filters]
            status = "DONE" if any(registered(item, address) for item in properties) else (
                "REFERENCED" if any(mentions_address(value, address)
                                    for item in properties for name, value in item.items()
                                    if name not in ACTIONS) else "UNSET")
            decisions.append((address, "", status, ""))
        for label, condition in sorted(specifications, key=str):
            candidates = [index for index, entry in enumerate(filters)
                          if entry["properties"].get("label") == label]
            try:
                for index in candidates:
                    properties = filters[index]["properties"]
                    positive, denied = recipients(properties)
                    if address in denied:
                        raise InputError("UNSUPPORTED_FILTER")
                done = any(registered(filters[index]["properties"], address)
                           for index in candidates)
                if done:
                    status = "DONE"
                elif not candidates:
                    new_labels.setdefault(label, []).append(clause(address, condition))
                    status = "NEW_LABEL"
                else:
                    selected = candidates
                    if len(selected) > 1:
                        selected = [index for index in candidates if any(
                            found.endswith("@" + domain)
                            for found in recipients(filters[index]["properties"])[0])]
                    if len(selected) != 1:
                        raise InputError("AMBIGUOUS_LABEL")
                    index = selected[0]
                    rewrite(filters[index]["properties"], [])
                    if address in recipients(filters[index]["properties"])[1]:
                        raise InputError("UNSUPPORTED_FILTER")
                    pending.setdefault(index, []).append(clause(address, condition))
                    status = "ADDED"
            except InputError as error:
                status = str(error) if str(error) == "AMBIGUOUS_LABEL" else "UNSUPPORTED_FILTER"
            decisions.append((address, label, status,
                              "条件は照合していない" if status == "DONE" and condition else ""))
    blocked = {}
    for index, additions in pending.items():
        candidate = rewrite(filters[index]["properties"], additions)
        positive, negative = recipients(candidate)
        original_positive, original_negative = recipients(filters[index]["properties"])
        new_collisions = (positive & negative) - (original_positive & original_negative)
        if new_collisions:
            blocked[candidate.get("label")] = new_collisions
        else:
            output[index]["properties"] = candidate
    for label, additions in sorted(new_labels.items()):
        candidate = {"label": label, "hasTheWord": " OR ".join(additions)}
        positive, negative = recipients(candidate)
        if positive & negative:
            blocked[label] = positive & negative
        else:
            output.append({"id": None, "properties": candidate})
    decisions = [(address, label, "UNSUPPORTED_FILTER", "条件内の否定が対象の宛先と衝突しています")
                 if label in blocked and status in ("ADDED", "NEW_LABEL")
                 else (address, label, status, detail)
                 for address, label, status, detail in decisions]
    return output, decisions

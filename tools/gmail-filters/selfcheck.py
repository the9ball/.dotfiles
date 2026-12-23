"""Independent structural checks before publishing a planned complete export."""

from planner import (ACTIONS, CONDITIONS, DEFAULTS, clause, plan,
                     registered, specification, group_end, canonical_clause)
from safe_io import InputError


def valid_specifications(records):
    """Project valid item groups without discarding other items sharing the recipient."""
    groups = {}
    for record in records:
        identity = record[2] if len(record) > 2 else record[0]
        groups.setdefault(identity, []).append(record[1])
    result = set()
    for values in groups.values():
        try:
            result.update({specification(value) for value in values})
        except InputError:
            continue
    return result


def flat_prefix(query):
    """Check complete top-level groups and generated suffixes using balanced boundaries."""
    pieces, start, stack, quoted = [], 0, [], False
    for index, character in enumerate(query):
        if character == '"':
            quoted = not quoted
        if quoted:
            continue
        if character in "({":
            stack.append(character)
        elif character in ")}":
            if not stack:
                return False
            stack.pop()
        if not stack and query[index:index + 4] == " OR ":
            pieces.append(query[start:index])
            start = index + 4
    pieces.append(query[start:])
    return (not stack and not quoted and bool(pieces[0])
            and ((pieces[0].startswith("(") and group_end(pieces[0]) == len(pieces[0]))
                 or canonical_clause(pieces[0]))
            and all(canonical_clause(piece) for piece in pieces[1:]))


def check_plan(before, after, decisions, collected, domain):
    """Refuse structural damage, unjustified clauses, unsafe recipients or a non-idempotent plan."""
    try:
        expected = {}
        for address, label, status, _ in decisions:
            if status not in ("ADDED", "NEW_LABEL"):
                continue
            clauses = [clause(address, condition) for found_label, condition in
                       sorted(valid_specifications(collected[address]), key=str) if found_label == label]
            targets = [i for i, entry in enumerate(after)
                       if entry["properties"].get("label") == label
                       and registered(entry["properties"], address)
                       and (i >= len(before) if status == "NEW_LABEL" else
                            i < len(before) and entry != before[i])]
            if len(targets) != 1:
                raise ValueError
            bucket = expected.setdefault(targets[0], [])
            bucket.extend(generated for generated in clauses if generated not in bucket)
        for index, original in enumerate(before):
            candidate = after[index]
            if index not in expected:
                if candidate != original:
                    raise ValueError
                continue
            old, new = original["properties"], candidate["properties"]
            if original["id"] != candidate["id"] or {k: v for k, v in old.items() if k not in CONDITIONS} != {
                    k: v for k, v in new.items() if k != "hasTheWord"}:
                raise ValueError
            conditions = {k: v for k, v in old.items() if k not in ACTIONS and DEFAULTS.get(k) != v}
            wrapped = "(" + " ".join(f"({v})" if k == "hasTheWord" else f"{k}:({v})"
                                      for k, v in conditions.items()) + ")"
            prefixes = [wrapped]
            if set(conditions) == {"hasTheWord"} and flat_prefix(conditions["hasTheWord"]):
                prefixes.append(conditions["hasTheWord"])
            query = new.get("hasTheWord", "")
            if not any(query == prefix + " OR " + " OR ".join(expected[index]) for prefix in prefixes):
                raise ValueError
        for index in range(len(before), len(after)):
            entry = after[index]
            if (index not in expected or entry["id"] is not None
                    or set(entry["properties"]) != {"label", "hasTheWord"}
                    or entry["properties"]["hasTheWord"] != " OR ".join(expected[index])):
                raise ValueError
        repeated, repeated_decisions = plan(after, collected, domain)
        if repeated != after or any(row[2] in ("ADDED", "NEW_LABEL") for row in repeated_decisions):
            raise ValueError
    except Exception:
        raise InputError("SELF_CHECK_FAILED") from None

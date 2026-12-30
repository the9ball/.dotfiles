"""Offline allocation proposals for synthetic, normalized quota snapshots."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from hashlib import sha256
from itertools import combinations
import json
import sys

D = Decimal
F = Fraction
ROLES = {"primary", "review"}
PHASES = {"implementation", "review"}
SUCCESS = {"high": F(".9"), "medium": F(".7"), "low": F(".5")}
HANDOFF = {"none": F(0), "low": F(".1"), "high": F(".3")}


def require(condition):
    """Reject a malformed or inconsistent synthetic input."""
    if not condition:
        raise ValueError("invalid synthetic input")


def fields(obj, names, optional=()):
    """Validate the exact required and optional keys of an object."""
    require(type(obj) is dict and set(names.split()) <= obj.keys()
            and obj.keys() <= set(names.split()) | set(optional))
    return obj


def array(value):
    """Require a JSON array without coercing another input type."""
    require(type(value) is list)
    return value


def string(value):
    """Require a nonblank identifier or string value."""
    require(type(value) is str and bool(value.strip()))
    return value


def flag(value):
    """Require an actual JSON boolean."""
    require(type(value) is bool)
    return value


def number(value, minimum=0, maximum=None, integral=False, positive=False):
    """Check numeric type, finiteness, and requested bounds without coercion."""
    require(type(value) in ((int,) if integral else (int, D)))
    decimal = D(value)
    require(decimal.is_finite())
    parts = decimal.as_tuple()
    # Bound exact rational conversion before constructing powers of ten.
    require(len(parts.digits) <= 100 and abs(parts.exponent) <= 100)
    require(value >= minimum and (maximum is None or value <= maximum)
            and (not positive or value > 0))
    return value


def enum(value, choices):
    """Require a string drawn from the declared choices."""
    require(type(value) is str and value in choices)
    return value


def stamp(value):
    """Normalize a UTC ISO timestamp or reject a non-UTC value."""
    t = datetime.fromisoformat(string(value))
    require(t.utcoffset() == timedelta(0))
    return t.astimezone(timezone.utc)


def seconds(delta):
    """Convert a timed interval to exact rational seconds."""
    return F(delta.days * 86400 + delta.seconds) + F(delta.microseconds, 1000000)


def unique(items):
    """Build a keyed mapping, rejecting every duplicate key."""
    result = {}
    for key, value in items:
        require(key not in result)
        result[key] = value
    return result


def strings(values):
    """Validate a list of distinct nonblank strings."""
    return set(unique((string(v), None) for v in array(values)))


def window(obj):
    """Return the composite identity of a quota window."""
    return string(obj["group"]), string(obj["window"])


def amounts(values, field):
    """Validate per-window percentages and index them by window identity."""
    return unique((window(fields(v, f"group window {field}")), F(number(v[field], maximum=100)))
                  for v in array(values))


def key(obj):
    """Validate and normalize the four-part task identity."""
    fields(obj, "repo task_id phase target")
    return string(obj["repo"]), string(obj["task_id"]), enum(obj["phase"], PHASES), string(obj["target"])


def family(obj):
    """Return a possibly unknown model family and its verification flag."""
    fields(obj, "family verified")
    return (None if obj["family"] is None else string(obj["family"])), flag(obj["verified"])


@dataclass
class Agent:
    family: tuple
    active: bool
    roles: set
    kinds: set
    repos: set
    slots: int
    handoff: Fraction
    required: dict
    exempt: set


@dataclass
class Task:
    key: tuple
    kind: str
    difficulty: str
    priority: int
    deadline: datetime | None
    dependencies: bool
    authorized: bool
    allowed: set
    existing: list
    seats: int


def load_agent(obj):
    """Validate one execution route and its window declarations."""
    fields(obj, "id family verified active roles kinds repos slots handoff required_windows exempt_model_windows")
    roles = strings(obj["roles"])
    require(roles <= ROLES)
    required = unique((window(fields(v, "group window model_specific")), flag(v["model_specific"]))
                      for v in array(obj["required_windows"]))
    exempt = set(unique((window(fields(v, "group window")), None)
                        for v in array(obj["exempt_model_windows"])))
    require(not required.keys() & exempt)
    return string(obj["id"]), Agent(family({"family": obj["family"], "verified": obj["verified"]}),
        flag(obj["active"]), roles, strings(obj["kinds"]), strings(obj["repos"]),
        number(obj["slots"], integral=True), HANDOFF[enum(obj["handoff"], HANDOFF)], required, exempt)


def load_task(obj):
    """Validate task constraints, allowed roles and independence evidence."""
    fields(obj, "key kind difficulty priority dependencies_resolved authorized allowed existing_families review_seats",
           ("deadline",))
    k = key(obj["key"])
    seats = number(obj["review_seats"], integral=True)
    require(k[2] != "review" or seats > 0)
    # Validate each permission pair before constructing the unique route-role set.
    allowed = set(unique(((string(v["agent"]), enum(v["role"], ROLES)), None)
                         for v in map(lambda v: fields(v, "agent role"), array(obj["allowed"]))))
    existing = list(map(family, array(obj["existing_families"])))
    # Unknown identities do not identify the same person or family.
    unique((f[0], f) for f in existing if f[0] is not None)
    return k, Task(k, string(obj["kind"]), string(obj["difficulty"]), number(obj["priority"], 1, integral=True),
                   stamp(obj["deadline"]) if "deadline" in obj else None,
                   flag(obj["dependencies_resolved"]), flag(obj["authorized"]), allowed, existing, seats)


def load_observation(obj):
    """Validate an observation and index it by window and time."""
    fields(obj, "group window period_hours used_pct observed_at reset_at")
    observed, reset = stamp(obj["observed_at"]), stamp(obj["reset_at"])
    return (window(obj), observed), (F(number(obj["period_hours"], positive=True)) * 3600,
                                     F(number(obj["used_pct"], maximum=100)), reset)


def load_cost(obj):
    """Validate one role-specific estimate and its per-window consumption."""
    fields(obj, "agent role kind difficulty windows duration_hours success")
    return (string(obj["agent"]), enum(obj["role"], ROLES), string(obj["kind"]), string(obj["difficulty"])), (
        amounts(obj["windows"], "predicted_p90_pct"), F(number(obj["duration_hours"], positive=True)) * 3600,
        SUCCESS[enum(obj["success"], SUCCESS)])


def load_inflight(obj):
    """Validate the identity, state and outstanding amounts of a reservation."""
    fields(obj, "key agent role state windows")
    return (key(obj["key"]), enum(obj["role"], ROLES), string(obj["agent"])), (
        enum(obj["state"], {"running", "reserved", "done"}), amounts(obj["windows"], "remaining_reserved_pct"))


def pairs(items):
    """Reject duplicate JSON object keys during decoding."""
    return unique(items)


def decode(raw):
    """Parse the input and validate all cross-record and shared-window invariants."""
    data = fields(json.loads(raw, object_pairs_hook=pairs, parse_float=D,
                             parse_constant=lambda _: require(False)),
                  "as_of agents quota_windows cost_estimates inflight tasks", ("fixed_primary",))
    now = stamp(data["as_of"])
    agents = unique(map(load_agent, array(data["agents"])))
    tasks = unique(map(load_task, array(data["tasks"])))
    require(len({(k[0], k[1], k[3]) for k in tasks}) == len(tasks))
    observations = unique(map(load_observation, array(data["quota_windows"])))
    costs = unique(map(load_cost, array(data["cost_estimates"])))
    inflight = unique(map(load_inflight, array(data["inflight"])))
    fixed = string(data["fixed_primary"]) if "fixed_primary" in data else None
    require(fixed is None or fixed in agents)
    all_windows = {}
    group_windows = defaultdict(set)
    for agent in agents.values():
        for w, model in list(agent.required.items()) + [(w, True) for w in agent.exempt]:
            require(all_windows.get(w, model) == model)
            all_windows[w] = model
            group_windows[w[0]].add(w)
    for w, _ in observations:
        require(w[0] in group_windows)
        group_windows[w[0]].add(w)
    for agent in agents.values():
        declared = agent.required.keys() | agent.exempt
        for group in {w[0] for w in declared}:
            require(group_windows[group] <= declared)
    for (aid, _, _, _), (consumption, _, _) in costs.items():
        require(aid in agents and consumption.keys() <= agents[aid].required.keys())
    count = Counter()
    for (k, role, aid), (_, consumption) in inflight.items():
        require(k in tasks and aid in agents and consumption.keys() == agents[aid].required.keys())
        count[k, role] += 1
    for k, task in tasks.items():
        require(all(aid in agents for aid, _ in task.allowed))
        if any(count[k, role] for role in ROLES):
            require(count[k, "primary"] == (k[2] == "implementation") and count[k, "review"] == task.seats)
    latest = {}
    for (w, observed), (period, usage, reset) in sorted(observations.items()):
        latest[w] = (observed, period, usage, reset)
    return now, agents, tasks, latest, costs, inflight, fixed


def known(f):
    """Recognize a model family with affirmative verification."""
    return f[0] is not None and f[1]


def summed(combo, estimates):
    """Aggregate every role's predicted consumption by shared window."""
    result = defaultdict(F)
    for pair in combo:
        for w, amount in estimates[pair][0].items():
            result[w] += amount
    return result


def independent(combo, agents, task):
    """Check review-family separation from implementers and other seats."""
    reviewers = [agents[aid].family for aid, role in combo if role == "review"]
    if not reviewers:
        return True
    primaries = [agents[aid].family for aid, role in combo if role == "primary"]
    blocked = {f[0] for f in task.existing + primaries}
    return (all(known(f) and f[0] not in blocked for f in reviewers)
            and len({f[0] for f in reviewers}) == len(reviewers)
            and all(known(f) for f in primaries))


def allocate(parsed, strategy, digest):
    """Allocate entire role combinations in task order using one selection strategy."""
    now, agents, tasks, latest, costs, inflight, fixed = parsed
    reservations, slots = defaultdict(F), Counter()
    for (_, _, aid), (state, consumption) in inflight.items():
        slots[aid] += state != "done"
        for w, amount in consumption.items():
            reservations[w] += amount
    fresh = {w: 0 <= seconds(now - obs) <= 3600 and reset > now
             for w, (obs, _, _, reset) in latest.items()}
    results = []
    # Undated tasks sort last; priority and identity break equal-deadline ties.
    for k, task in sorted(tasks.items(), key=lambda item: (
            item[1].deadline or datetime.max.replace(tzinfo=timezone.utc), item[1].priority, item[0])):
        if any(ik == k for ik, _, _ in inflight):
            continue
        roles = ["primary", "review"] if k[2] == "implementation" else ["review"]
        if not task.seats and "review" in roles:
            roles.remove("review")
        available = {w: max(F(0), 90 - usage - reservations[w])
                     for w, (_, _, usage, _) in latest.items() if fresh[w]}
        reasons, eligible, estimates = {}, defaultdict(list), {}
        for aid, a in sorted(agents.items()):
            for role in roles:
                pair = aid, role
                why = []
                cost = costs.get((aid, role, task.kind, task.difficulty))
                if not task.dependencies:
                    why.append("dependency")
                if not task.authorized or pair not in task.allowed:
                    why.append("authorization")
                if not a.active or role not in a.roles or task.kind not in a.kinds or k[0] not in a.repos:
                    why.append("capability")
                if (not all(known(f) for f in task.existing)
                        or k[2] == "review" and not task.existing
                        or (role == "review" or task.seats) and not known(a.family)):
                    why.append("independence")
                if role == "review" and a.family[0] in {f[0] for f in task.existing}:
                    why.append("independence")
                if slots[aid] >= a.slots:
                    why.append("concurrency")
                if task.deadline is not None and task.deadline <= now:
                    why.append("deadline")
                if not a.required or not cost or cost[0].keys() != a.required.keys() or not a.required.keys() <= available.keys():
                    why.append("UNKNOWN")
                if why:
                    reasons[pair] = sorted(set(why))
                else:
                    estimates[pair] = cost
                    eligible[role].append(pair)
        if strategy == "fixed" and k[2] == "implementation":
            eligible["primary"] = [p for p in eligible["primary"] if p[0] == fixed]
        # The remaining-capacity baseline ranks by its weakest mandatory quota window.
        rank = lambda p: (-min(available[w] for w in agents[p[0]].required), p[0])
        if strategy == "remaining":
            for role in roles:
                eligible[role].sort(key=rank)
        group_reasons = defaultdict(set)
        primary_options = [(p,) for p in eligible["primary"]] if k[2] == "implementation" else [()]
        choices = []
        capacity_only = False
        for primary in primary_options:
            # Do not create a combinations iterator for an impossible seat count.
            if task.seats > len(eligible["review"]):
                break
            for reviewers in combinations(eligible["review"], task.seats):
                combo = primary + reviewers
                if not independent(combo, agents, task):
                    for p in combo:
                        group_reasons[p].add("independence")
                    continue
                if any(slots[aid] + n > agents[aid].slots for aid, n in Counter(p[0] for p in combo).items()):
                    for p in combo:
                        group_reasons[p].add("concurrency")
                    continue
                duration = sum(estimates[p][1] for p in primary) + max(
                    (estimates[p][1] for p in reviewers), default=F(0))
                remaining = seconds(task.deadline - now) if task.deadline else F(259200)
                if task.deadline and duration > remaining:
                    for p in combo:
                        group_reasons[p].add("deadline")
                    continue
                usage = summed(combo, estimates)
                if any(available[w] == 0 or n > available[w] for w, n in usage.items()):
                    capacity_only = True
                    for p in combo:
                        group_reasons[p].add("exhausted")
                    continue
                # Keep ratios and score exact through selection, rounding only the JSON output.
                pressure = {w: n / available[w] * (1 + min(F(1), max(F(0), seconds(latest[w][3] - now) / latest[w][1])))
                            for w, n in usage.items()}
                peak = max(pressure.values(), default=F(0))
                score = peak + 1 - min(estimates[p][2] for p in combo) + min(F(1), duration / remaining) + max(
                    agents[p[0]].handoff for p in combo)
                choices.append((score, combo, usage, pressure, peak, duration))
        if choices:
            # Use the full ordered role IDs to resolve equal quota strategy scores.
            chosen = min(choices, key=lambda x: (x[0], x[1])) if strategy == "quota" else choices[0]
            score, combo, usage, pressure, peak, duration = chosen
            for aid, _ in combo:
                slots[aid] += 1
            for w, amount in usage.items():
                reservations[w] += amount
            results.append({"key": k, "status": "proposed", "assignments": [
                {"agent": aid, "role": role} for aid, role in combo],
                "windows": [{"group": w[0], "window": w[1], "predicted_p90_pct": float(usage[w]),
                             "available_pct": float(available[w]), "pressure": float(pressure[w])}
                            for w in sorted(usage)], "pressure": float(peak), "score": float(score),
                "duration_hours": float(duration / 3600)})
        else:
            details = [{"agent": aid, "role": role, "reasons": reasons.get((aid, role)) or
                        sorted(group_reasons[aid, role]) or ["counterpart-unavailable"]}
                       for aid in sorted(agents) for role in roles]
            task_reasons = {r for item in details for r in item["reasons"] if r != "counterpart-unavailable"}
            if len(eligible["review"]) < task.seats:
                task_reasons.add("insufficient-seats")
            if not task.dependencies:
                task_reasons.add("dependency")
            if not task.authorized or not task.allowed:
                task_reasons.add("authorization")
            if task.deadline is not None and task.deadline <= now:
                task_reasons.add("deadline")
            if not agents:
                task_reasons.add("capability")
            results.append({"key": k, "status": "hold", "quota_hold": capacity_only,
                            "reasons": sorted(task_reasons),
                            "excluded": details})
    observation = []
    next_times = [now]
    for w in sorted({w for a in agents.values() for w in a.required}):
        if w in latest:
            obs, _, _, reset = latest[w]
            status = "fresh" if fresh[w] else "UNKNOWN"
            next_time = min(obs + timedelta(hours=1), reset) if fresh[w] else now
            observation.append({"group": w[0], "window": w[1], "status": status,
                                "observed_at": obs.isoformat(), "reset_at": reset.isoformat(),
                                "next_observe_at": next_time.isoformat()})
        else:
            next_time = now
            observation.append({"group": w[0], "window": w[1], "status": "UNKNOWN",
                                "next_observe_at": now.isoformat()})
        next_times.append(next_time)
    return {"input_sha256": digest, "strategy": strategy, "results": results, "freshness": observation,
            "next_observe_at": min(next_times[1:] or next_times).isoformat()}


def metrics(output):
    """Measure proposals, quota-only holds and maximum observed proposal pressure."""
    results = output["results"]
    proposed = [r for r in results if r["status"] == "proposed"]
    return {"proposals": len(proposed), "quota_holds": sum(r.get("quota_hold", False) for r in results),
            "max_pressure": max((r["pressure"] for r in proposed), default=0)}


def quality(m):
    """Express the ordered comparison criteria as a maximizable tuple."""
    return m["proposals"], -m["quota_holds"], -m["max_pressure"]


def run(raw, compare=False):
    """Return deterministic proposals and optionally compare the two baseline strategies."""
    parsed = decode(raw)
    digest = sha256(raw).hexdigest()
    output = allocate(parsed, "quota", digest)
    if not compare:
        return output
    require(parsed[-1] is not None)
    measures = {s: metrics(o) for s, o in [("quota", output)] + [
        (s, allocate(parsed, s, digest)) for s in ("fixed", "remaining")]}
    value = quality(measures["quota"])
    relations = {s: "better" if value > quality(measures[s]) else
                 "worse" if value < quality(measures[s]) else "equal" for s in ("fixed", "remaining")}
    verdict = ("improved" if "better" in relations.values() and "worse" not in relations.values()
               else "equal" if all(v == "equal" for v in relations.values()) else "no_improvement")
    return {**output, "comparison": measures, "relations": relations, "verdict": verdict}


def main(argv=None):
    """Read synthetic input and emit JSON or exit 2 without a proposal on error."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="synthetic JSON file, or - for stdin")
    parser.add_argument("--compare", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            raw = sys.stdin.buffer.read()
        else:
            with open(args.input, "rb") as source:
                raw = source.read()
        output = json.dumps(run(raw, args.compare), allow_nan=False, ensure_ascii=True, sort_keys=True)
    except (OSError, UnicodeError, ValueError, ArithmeticError, TypeError, OverflowError, RecursionError):
        print("invalid synthetic input", file=sys.stderr)
        return 2
    print(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())

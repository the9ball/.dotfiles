"""Synthetic tests; never call remote services or use host data."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

import quota_dispatcher as q

NOW = "2026-01-01T00:00:00Z"
RESET = "2026-01-07T00:00:00Z"
REPO = "demo/project"


def window(g, w="week", pct=None, field="predicted_p90_pct"):
    """Build a synthetic window reference or amount."""
    result = {"group": g, "window": w}
    return result if pct is None else {**result, field: pct}


def agent(a, g=None, **changes):
    """Build a verified synthetic execution route with optional overrides."""
    return dict({"id": a, "family": a, "verified": True, "active": True,
                 "roles": ["primary", "review"], "kinds": ["code"], "repos": [REPO],
                 "slots": 20, "handoff": "none",
                 "required_windows": [{**window(g or a), "model_specific": False}],
                 "exempt_model_windows": []}, **changes)


def observed(g, used=40, w="week", **changes):
    """Build a UTC synthetic utilization observation."""
    return dict({**window(g, w), "period_hours": 168, "used_pct": used,
                 "observed_at": NOW, "reset_at": RESET}, **changes)


def cost(a, group=None, pct=8, role="primary", **changes):
    """Build a role-specific synthetic estimate."""
    return dict({"agent": a, "role": role, "kind": "code", "difficulty": "normal",
                 "windows": [window(group or a, pct=pct)], "duration_hours": 1,
                 "success": "high"}, **changes)


def task(t="1", seats=0, phase="implementation", target="v1", **changes):
    """Build a synthetic task with explicit allowed role pairs."""
    return dict({"key": {"repo": REPO, "task_id": t, "phase": phase, "target": target},
                 "kind": "code", "difficulty": "normal", "priority": 1,
                 "dependencies_resolved": True, "authorized": True,
                 "allowed": [{"agent": a, "role": r} for a in "ABC" for r in ("primary", "review")],
                 "existing_families": [], "review_seats": seats}, **changes)


def sample():
    """Provide an independent three-agent snapshot for each case."""
    return {"as_of": NOW, "agents": [agent(a) for a in "ABC"],
            "quota_windows": [observed(a) for a in "ABC"],
            "cost_estimates": [cost(a, role=r) for a in "ABC" for r in ("primary", "review")],
            "inflight": [], "tasks": [task()], "fixed_primary": "A"}


def raw(data):
    """Encode synthetic data as input bytes."""
    return json.dumps(data).encode()


def propose(data):
    """Run the quota allocation and return the task results."""
    return q.run(raw(data))["results"]


def assignments(result):
    """Extract the ordered agent-role pairs for assertions."""
    return [(v["agent"], v["role"]) for v in result["assignments"]]


def inflight(t, a, role="primary", state="reserved", pct=0, group=None):
    """Build a synthetic running, reserved or completed role row."""
    return {"key": t["key"], "agent": a, "role": role, "state": state,
            "windows": [window(group or a, pct=pct, field="remaining_reserved_pct")]}


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        """Start each test with a fresh valid snapshot."""
        self.data = sample()

    def hold(self, reason, quota=False):
        """Require a hold with the expected reason and quota classification."""
        r = propose(self.data)[0]
        self.assertEqual(r["status"], "hold")
        self.assertIn(reason, r["reasons"])
        self.assertEqual(r["quota_hold"], quota)

    def test_plan_example(self):
        """Check the plan's reset-aware numerical selection example."""
        self.data["quota_windows"][1].update(used_pct=60, reset_at="2026-01-02T00:00:00Z")
        self.data["cost_estimates"][2]["windows"][0]["predicted_p90_pct"] = 4
        r = propose(self.data)[0]
        self.assertEqual(assignments(r), [("B", "primary")])
        self.assertAlmostEqual(r["pressure"], 4 / 30 * (1 + 1 / 7))

    def test_exact_mathematical_tie_and_ratio_caps(self):
        """Break mathematically equal scores by ID, not rounded intermediates."""
        self.data["tasks"][0]["allowed"] = [{"agent": a, "role": "primary"} for a in "AB"]
        self.data["quota_windows"][0].update(used_pct=41, reset_at="2026-01-04T00:00:00Z")
        self.data["quota_windows"][1].update(used_pct=41, reset_at="2026-01-05T00:00:00Z")
        self.data["cost_estimates"][0]["windows"][0]["predicted_p90_pct"] = 33
        self.data["cost_estimates"][2]["windows"][0]["predicted_p90_pct"] = 30
        r = propose(self.data)[0]
        self.assertEqual(assignments(r), [("A", "primary")])
        self.assertAlmostEqual(r["pressure"], 330 / 343)

        self.data = sample()
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["quota_windows"][0]["reset_at"] = "2026-01-15T00:00:00Z"
        self.data["cost_estimates"][0]["duration_hours"] = 144
        r = propose(self.data)[0]
        self.assertAlmostEqual(r["pressure"], 2 * 8 / 50)
        self.assertAlmostEqual(r["score"], 2 * 8 / 50 + 0.1 + 1)
        self.assertEqual(r["duration_hours"], 144)

    def test_review_combo_and_reproducibility(self):
        """Require all review seats and stable repeated output."""
        self.data["tasks"][0]["review_seats"] = 2
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary"), ("B", "review"), ("C", "review")])
        self.assertEqual(q.run(raw(self.data)), q.run(raw(self.data)))

    def test_score_minimum_success_and_maximum_handoff(self):
        """Use the weakest success and largest handoff across all seats."""
        self.data["tasks"][0].update(review_seats=1, allowed=[
            {"agent": "A", "role": "primary"},
            {"agent": "B", "role": "review"}, {"agent": "C", "role": "review"}])
        self.data["cost_estimates"][3]["success"] = "medium"
        # Equal window pressure: 8 / 50 * (1 + 6 / 7).
        pressure = 8 / 50 * (1 + 6 / 7)
        for handoff, reviewer, penalty in (("low", "C", 0.2), ("high", "B", 0.3)):
            with self.subTest(handoff=handoff):
                self.data["agents"][2]["handoff"] = handoff
                r = propose(self.data)[0]
                self.assertEqual(assignments(r), [("A", "primary"), (reviewer, "review")])
                self.assertAlmostEqual(r["score"], pressure + 2 / 72 + penalty)

    def test_all_exhausted_even_zero(self):
        """Check that zero predicted consumption cannot use a depleted window."""
        for o in self.data["quota_windows"]:
            o["used_pct"] = 90
        for c in self.data["cost_estimates"]:
            c["windows"][0]["predicted_p90_pct"] = 0
        self.hold("exhausted", True)

    def test_authorization(self):
        """Ensure only specifically allowed agent-role pairs may be selected."""
        self.data["tasks"][0]["allowed"] = []
        self.hold("authorization")
        self.data["tasks"][0]["allowed"] = [{"agent": "C", "role": "primary"}]
        self.assertEqual(assignments(propose(self.data)[0]), [("C", "primary")])

    def test_each_capability_and_task_authorization_gate(self):
        """A valid sole permission does not override other mandatory gates."""
        for changes, expected in (
                ({"active": False}, "capability"), ({"roles": ["review"]}, "capability"),
                ({"kinds": ["docs"]}, "capability"), ({"repos": ["other/project"]}, "capability"),
                ({}, "authorization")):
            with self.subTest(changes=changes, expected=expected):
                self.data = sample()
                self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
                self.data["agents"][0].update(changes)
                if expected == "authorization":
                    self.data["tasks"][0]["authorized"] = False
                self.hold(expected)

    def test_multi_window(self):
        """Ensure one exhausted mandatory window excludes a candidate."""
        for a in self.data["agents"]:
            a["required_windows"].append({**window(a["id"], "day"), "model_specific": False})
        for c in self.data["cost_estimates"]:
            c["windows"].append(window(c["agent"], "day", 0))
        self.data["quota_windows"].extend(observed(a, 90, "day") for a in "ABC")
        self.hold("exhausted", True)

    def test_shared_group_combined(self):
        """Check combined consumption of roles spending the same quota."""
        self.data["tasks"][0]["review_seats"] = 2
        self.data["agents"][1] = agent("B", "A")
        self.data["quota_windows"].pop(1)
        self.data["quota_windows"][0]["used_pct"] = 75
        for c in self.data["cost_estimates"][2:4]:
            c["windows"] = [window("A", pct=8)]
        self.hold("exhausted", True)

    def test_virtual_reservation(self):
        """Ensure an earlier proposal reserves capacity for subsequent tasks."""
        self.data["tasks"].append(task("2"))
        self.data["tasks"][0]["allowed"] = self.data["tasks"][1]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["quota_windows"][0]["used_pct"] = 75
        first, second = propose(self.data)
        self.assertEqual(first["status"], "proposed")
        self.assertTrue(second["quota_hold"])

    def test_batch_slot_consumption_and_conflicting_priority(self):
        """Earlier proposals reserve slots; priority wins over a lower ID."""
        self.data["agents"][0]["slots"] = 1
        allowed = [{"agent": "A", "role": "primary"}]
        self.data["tasks"] = [task("a", priority=2, allowed=allowed),
                              task("z", priority=1, allowed=allowed)]
        first, second = propose(self.data)
        self.assertEqual(first["key"][1], "z")
        self.assertEqual(assignments(first), [("A", "primary")])
        self.assertEqual((second["key"][1], second["status"]), ("a", "hold"))
        self.assertIn("concurrency", second["reasons"])
        self.assertFalse(second["quota_hold"])

    def test_deadline_precedes_priority(self):
        """Dated work precedes higher-priority work without a deadline."""
        self.data["tasks"] = [task("a", priority=1),
                              task("z", priority=2, deadline="2026-01-02T00:00:00Z")]
        self.assertEqual([r["key"][1] for r in propose(self.data)], ["z", "a"])

    def test_multiple_outstanding_reservations_accumulate(self):
        """Two 25-point reservations consume all availability at 40% usage."""
        prior = [task("0"), task("2")]
        self.data["tasks"].extend(prior)
        self.data["inflight"] = [inflight(t, "A", state="done", pct=25) for t in prior]
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("exhausted", True)

    def test_observation_states(self):
        """Reject stale, future, reset or missing observations as unknown."""
        for change in [{"observed_at": "2025-12-31T22:59:59Z"},
                       {"observed_at": "2026-01-01T00:00:01Z"}, {"reset_at": NOW}]:
            with self.subTest(change=change):
                self.data = sample()
                for o in self.data["quota_windows"]:
                    o.update(change)
                self.hold("UNKNOWN")
        self.data["quota_windows"] = []
        self.hold("UNKNOWN")

    def test_latest_and_freshness_boundary(self):
        """Check latest-observation selection and the inclusive freshness boundary."""
        self.data["quota_windows"][0]["observed_at"] = "2025-12-31T23:00:00Z"
        self.data["quota_windows"].insert(0, observed("A", 89))
        self.assertEqual(assignments(propose(self.data)[0]), [("B", "primary")])
        self.data["quota_windows"].pop(0)
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary")])

    def test_reobserve_uses_earliest_expiry_or_now(self):
        """Each fresh window expires at the earlier of age limit and reset."""
        self.data["quota_windows"][0]["reset_at"] = "2026-01-01T00:30:00Z"
        self.data["quota_windows"][1]["observed_at"] = "2025-12-31T23:40:00Z"
        result = q.run(raw(self.data))
        self.assertEqual([w["next_observe_at"] for w in result["freshness"]],
                         ["2026-01-01T00:30:00+00:00", "2026-01-01T00:40:00+00:00",
                          "2026-01-01T01:00:00+00:00"])
        self.assertEqual(result["next_observe_at"], "2026-01-01T00:30:00+00:00")
        self.data["quota_windows"].pop(1)
        result = q.run(raw(self.data))
        self.assertEqual(result["freshness"][1]["status"], "UNKNOWN")
        self.assertEqual(result["next_observe_at"], "2026-01-01T00:00:00+00:00")
        self.data["quota_windows"] = [observed(a, observed_at="2025-12-31T22:59:59Z") for a in "ABC"]
        self.assertEqual(q.run(raw(self.data))["next_observe_at"], "2026-01-01T00:00:00+00:00")

    def test_missing_estimate(self):
        """Prevent allocation when cost estimates are absent."""
        self.data["cost_estimates"] = []
        self.hold("UNKNOWN")

    def test_done_reservation_not_slot(self):
        """Charge outstanding completed consumption without using a concurrency slot."""
        previous = task("0")
        self.data["tasks"].append(previous)
        self.data["inflight"] = [inflight(previous, "A", state="done", pct=45)]
        self.data["agents"][0]["slots"] = 1
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("exhausted", True)
        self.data["inflight"][0]["windows"][0]["remaining_reserved_pct"] = 0
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary")])

    def test_independence(self):
        """Hold work when required model identity evidence is unknown."""
        for unverified in ("ABC", "A", "B"):
            with self.subTest(unverified=unverified):
                self.data = {**sample(), "agents": [agent(a, verified=a not in unverified) for a in "ABC"]}
                self.data["tasks"][0]["review_seats"] = 1
                if unverified != "ABC":
                    self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}, {"agent": "B", "role": "review"}]
                self.hold("independence")
        self.data = sample()
        self.data["tasks"][0]["existing_families"] = [{"family": None, "verified": False}]
        self.hold("independence")

    def test_unknown_existing_families_and_primary_without_review(self):
        """Unknown existing identities HOLD; a primary without review need not be verified."""
        for existing in ([{"family": None, "verified": False}] * 2,
                         [{"family": None, "verified": True}]):
            for phase, seats in (("implementation", 0), ("review", 1)):
                with self.subTest(existing=existing, phase=phase):
                    self.data = sample()
                    self.data["tasks"] = [task(phase=phase, seats=seats, existing_families=existing)]
                    result = subprocess.run(
                        [sys.executable, "-B", str(Path(__file__).with_name("quota_dispatcher.py")), "-"],
                        input=raw(self.data), capture_output=True, timeout=5)
                    self.assertEqual(result.returncode, 0)
                    outcome = json.loads(result.stdout)["results"][0]
                    self.assertEqual(outcome["status"], "hold")
                    self.assertIn("independence", outcome["reasons"])
        self.data = sample()
        self.data["tasks"][0]["existing_families"] = [{"family": "A", "verified": True}] * 2
        with self.assertRaises(ValueError):
            propose(self.data)
        self.data = sample()
        self.data["agents"][0]["verified"] = False
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        result = propose(self.data)[0]
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(assignments(result), [("A", "primary")])

    def test_missing_counterpart_is_not_independence_failure(self):
        """Preserve the actual exclusion when a different required role is unavailable."""
        for reason in ("authorization", "UNKNOWN", "concurrency"):
            with self.subTest(reason=reason):
                self.data = sample()
                self.data["tasks"][0].update(review_seats=1, allowed=[
                    {"agent": "A", "role": "primary"}, {"agent": "B", "role": "review"}])
                if reason == "authorization":
                    self.data["tasks"][0]["allowed"].pop()
                elif reason == "UNKNOWN":
                    self.data["quota_windows"].pop(1)
                else:
                    self.data["agents"][1]["slots"] = 0
                self.hold(reason)
                result = propose(self.data)[0]
                self.assertNotIn("independence", result["reasons"])
                self.assertNotIn("counterpart-unavailable", result["reasons"])
                self.assertEqual(next(v["reasons"] for v in result["excluded"]
                                      if (v["agent"], v["role"]) == ("A", "primary")),
                                 ["counterpart-unavailable"])

    def test_insufficient_review_seat_supply(self):
        """Distinguish too few eligible seats from actual model-family conflicts."""
        self.data["tasks"][0]["review_seats"] = 4
        self.hold("insufficient-seats")
        result = propose(self.data)[0]
        self.assertEqual(("independence" in result["reasons"], result["quota_hold"]), (False, False))
        self.data["tasks"][0]["review_seats"] = 3
        self.hold("independence")
        self.assertNotIn("insufficient-seats", propose(self.data)[0]["reasons"])

    def test_independence_family_distinct(self):
        """Reject combinations with repeated reviewer families."""
        self.data["tasks"][0]["review_seats"] = 2
        self.data["agents"][2]["family"] = "B"
        self.hold("independence")

    def test_review_only_and_rework(self):
        """Check standalone review and new-target implementation rework."""
        self.data["tasks"] = [task(phase="review", seats=2, existing_families=[{"family": "A", "verified": True}])]
        self.assertEqual(assignments(propose(self.data)[0]), [("B", "review"), ("C", "review")])
        self.data["tasks"][0]["existing_families"] = []
        self.hold("independence")
        self.data["tasks"] = [task(seats=2, target="v2", existing_families=[{"family": "A", "verified": True}])]
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary"), ("B", "review"), ("C", "review")])

    def test_review_concurrency(self):
        """Require concurrency capacity for every review seat."""
        self.data["tasks"][0]["review_seats"] = 2
        self.data["agents"][2]["slots"] = 0
        self.hold("concurrency")
        for state in ("running", "reserved"):
            self.data = sample()
            self.data["tasks"][0]["review_seats"] = 2
            prior = task("0", 1)
            self.data["tasks"].append(prior)
            self.data["inflight"] = [inflight(prior, "A", state="done"), inflight(prior, "C", "review", state)]
            self.data["agents"][2]["slots"] = 1
            self.hold("concurrency")

    def test_order_deadline_priority_key_target(self):
        """Check task ordering, expired deadlines and distinct targets."""
        self.data["tasks"] = [task("m", priority=2), task("z", deadline="2026-01-01T02:00:00Z"),
                              task("a", priority=1), task("a", target="v2"), task("x", deadline=NOW)]
        results = propose(self.data)
        self.assertEqual([(r["key"][1], r["key"][3]) for r in results],
                         [("x", "v1"), ("z", "v1"), ("a", "v1"), ("a", "v2"), ("m", "v1")])
        self.assertIn("deadline", results[0]["reasons"])

    def test_duration_dep(self):
        """Check dependency resolution and the combined duration boundary."""
        self.data["tasks"][0].update(review_seats=1, deadline="2026-01-01T01:59:59Z")
        self.hold("deadline")
        self.data["tasks"][0]["deadline"] = "2026-01-01T02:00:00Z"
        self.assertEqual(propose(self.data)[0]["duration_hours"], 2)
        self.data["tasks"][0]["dependencies_resolved"] = False
        self.hold("dependency")

        # Parallel review seats use their maximum, not the sum of durations.
        self.data = sample()
        self.data["tasks"][0].update(review_seats=2, deadline="2026-01-01T04:00:00Z",
                                   allowed=[{"agent": "A", "role": "primary"},
                                            {"agent": "B", "role": "review"},
                                            {"agent": "C", "role": "review"}])
        self.data["cost_estimates"][3]["duration_hours"] = 2
        self.data["cost_estimates"][5]["duration_hours"] = 3
        result = propose(self.data)[0]
        self.assertEqual(result["status"], "proposed")
        self.assertEqual(result["duration_hours"], 4)

    def test_reject_invalid_shapes(self):
        """Exercise invalid types, keys, identities and cross-record relationships."""
        # Each transform corrupts one valid snapshot; paired transforms create invalid role cardinalities.
        cases = [
            lambda d: d.pop("as_of"), lambda d: d.update(extra=1),
            lambda d: d["agents"][0].update(slots=True),
            lambda d: d["agents"][0].update(active="false"),
            lambda d: d["agents"][0].update(slots=1.5),
            lambda d: d["inflight"].append(inflight(task(), "A", state="x")),
            lambda d: d["quota_windows"][0].update(used_pct=True),
            lambda d: d["tasks"][0]["allowed"].append({"agent": "missing", "role": "primary"}),
            lambda d: d.update(fixed_primary="missing"),
            lambda d: d["tasks"][0]["allowed"].append({"agent": "A", "role": "unknown"}),
            lambda d: d["tasks"][0]["key"].update(task_id="   "),
            lambda d: d["quota_windows"][0].update(used_pct=101),
            lambda d: d["quota_windows"].append(deepcopy(d["quota_windows"][0])),
            lambda d: d["tasks"].append(task(phase="review", seats=1)),
            lambda d: d["tasks"].append(task("2", phase="review")),
            lambda d: d["cost_estimates"][0].update(agent="unknown"),
            lambda d: d["quota_windows"].append(observed("unreferenced")),
            lambda d: d["agents"][0].update(required_windows=[]),
            lambda d: d["cost_estimates"][0]["windows"].append(window("A", "unknown", 0)),
            lambda d: d["inflight"].append(inflight(task("missing"), "A")),
            lambda d: d["inflight"].append(inflight(task(), "unknown")),
            lambda d: d["inflight"].append({**inflight(task(), "A"), "windows": []}),
            lambda d: (d["tasks"][0].update(review_seats=1), d["inflight"].append(inflight(task(), "A"))),
            lambda d: (d["tasks"][0].update(review_seats=1), d["inflight"].append(inflight(task(), "A", "review"))),
        ]
        for i, alter in enumerate(cases):
            with self.subTest(i=i):
                data = sample()
                alter(data)
                with self.assertRaises(ValueError):
                    q.run(raw(data))
        duplicate = raw(sample())[:-1] + b', "as_of": "2026-01-01T00:00:00Z"}'
        nan = sample()
        nan["quota_windows"][0]["used_pct"] = float("nan")
        for invalid in (duplicate, raw(nan)):
            with self.assertRaises(ValueError):
                q.run(invalid)

    def test_numeric_and_cross_record_rejections(self):
        """Reject invalid bounds and cardinalities on otherwise valid snapshots."""
        cases = [
            lambda d: d["agents"][0].update(slots=-1),
            lambda d: d["tasks"][0].update(priority=0),
            lambda d: d["tasks"][0].update(review_seats=-1),
            lambda d: d["quota_windows"][0].update(used_pct=-1),
            lambda d: d["quota_windows"][0].update(period_hours=0),
            lambda d: (d["quota_windows"][0].update(period_hours=0),
                       d["tasks"][0].update(authorized=False)),
            lambda d: d["cost_estimates"][0].update(duration_hours=0),
            lambda d: d["cost_estimates"][0]["windows"][0].update(predicted_p90_pct=-1),
            lambda d: d["cost_estimates"][0]["windows"][0].update(predicted_p90_pct=101),
            lambda d: d["inflight"].append(inflight(task(), "A", pct=-1)),
            lambda d: d["inflight"].append(inflight(task(), "A", pct=101)),
            lambda d: d.update(as_of="2026-01-01T01:00:00+01:00"),
            lambda d: d.update(tasks=[task(phase="review", seats=0,
                                            existing_families=[{"family": "A", "verified": True}])]),
            lambda d: (d["tasks"][0].update(review_seats=1), d["inflight"].extend([
                inflight(task(), "A"), inflight(task(), "B", "review"), inflight(task(), "C", "review")])),
            lambda d: (d["agents"][0]["required_windows"][0].update(model_specific=True),
                       d["agents"][0]["exempt_model_windows"].append(window("A"))),
        ]
        for i, alter in enumerate(cases):
            with self.subTest(i=i):
                data = sample()
                alter(data)
                with self.assertRaises(ValueError):
                    q.run(raw(data))

    def test_unobserved_declared_shared_window_still_required(self):
        """A window declared by B but not observed must also be declared by A."""
        self.data["agents"][1] = agent("B", "A")
        self.data["agents"][1]["required_windows"].append({**window("A", "day"), "model_specific": False})
        self.data["quota_windows"].pop(1)
        for c in self.data["cost_estimates"][2:4]:
            c["windows"] = [window("A", pct=8)]
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_model_exemption(self):
        """Allow a declared model-specific exemption but reject contradictory flags."""
        self.data["agents"][1] = agent("B", "A")
        self.data["quota_windows"].pop(1)
        for c in self.data["cost_estimates"][2:4]:
            c["windows"] = [window("A", pct=8)]
        self.data["agents"][0]["required_windows"].append({**window("A", "model"), "model_specific": True})
        self.data["agents"][1]["exempt_model_windows"] = [window("A", "model")]
        self.data["quota_windows"].append(observed("A", 0, "model"))
        self.assertEqual(assignments(propose(self.data)[0]), [("B", "primary")])
        self.data["agents"][0]["required_windows"][1]["model_specific"] = False
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_cli_and_no_service_calls(self):
        """Check CLI outcomes and absence of service or file access by allocation."""
        path = Path(__file__).with_name("quota_dispatcher.py")
        result = subprocess.run([sys.executable, "-B", str(path), "-"], input=raw(self.data), capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(q.run(raw(self.data)))))
        bad = subprocess.run([sys.executable, "-B", str(path), "-"], input=b'{}', capture_output=True)
        self.assertEqual((bad.returncode, bad.stdout), (2, b""))
        with patch("builtins.open", side_effect=AssertionError("write/read")), patch("socket.socket", side_effect=AssertionError("network")):
            q.run(raw(self.data))

    def test_cli_deep_json_impossible_seats_and_ascii_output(self):
        """Malformed depth exits 2; valid extreme seat count and escaping exit 0."""
        path = Path(__file__).with_name("quota_dispatcher.py")
        cmd = [sys.executable, "-B", str(path), "-"]
        depth = sys.getrecursionlimit() + 100
        bad = subprocess.run(cmd, input=b"[" * depth + b"0" + b"]" * depth,
                             capture_output=True, timeout=5)
        self.assertEqual((bad.returncode, bad.stdout), (2, b""))
        self.assertNotIn(b"Traceback", bad.stderr)
        # Decoders differ in their nesting limit; pin the CLI exception boundary.
        with patch("sys.stdin") as stdin, patch.object(q, "run", side_effect=RecursionError), \
                patch("builtins.print") as report:
            stdin.buffer.read.return_value = b"{}"
            try:
                code = q.main(["-"])
            except RecursionError:
                self.fail("CLI leaked a decoder recursion error")
            self.assertEqual(code, 2)
            report.assert_called_once_with("invalid synthetic input", file=sys.stderr)
        self.data["tasks"][0]["review_seats"] = sys.maxsize + 1
        with patch.object(q, "combinations", side_effect=AssertionError("impossible seat count")):
            self.hold("insufficient-seats")
        result = subprocess.run(cmd, input=raw(self.data), capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0)
        self.assertIn("insufficient-seats", json.loads(result.stdout)["results"][0]["reasons"])
        self.data = sample()
        self.data["tasks"][0]["key"]["task_id"] = "\ud800-é"
        # A literal isolated surrogate survives JSON escaping; no encoding traceback.
        result = subprocess.run(cmd, input=raw(self.data), capture_output=True, timeout=5,
                                env={**os.environ, "PYTHONIOENCODING": "ascii"})
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout)["results"][0]["key"][1],
                         self.data["tasks"][0]["key"]["task_id"])

    def test_empty_windows_unknown_without_other_evidence(self):
        """Treat a route without mandatory windows as unknown."""
        self.data["agents"] = [agent("A", required_windows=[])]
        self.data["quota_windows"] = []
        self.data["cost_estimates"] = []
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("UNKNOWN")

    def test_empty_required_windows_with_empty_cost(self):
        """An explicit empty estimate does not make an empty window list usable."""
        self.data["agents"][0]["required_windows"] = []
        self.data["quota_windows"].pop(0)
        self.data["cost_estimates"][:2] = [cost("A", role=r, windows=[]) for r in ("primary", "review")]
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("UNKNOWN")

    def test_remaining_strategy_weakest_window_and_output_fields(self):
        """Rank by minimum mandatory availability; pin raw digest and per-window values."""
        self.data["tasks"][0]["allowed"] = [{"agent": a, "role": "primary"} for a in "AB"]
        self.data["agents"][0]["required_windows"].append({**window("A", "day"), "model_specific": False})
        self.data["quota_windows"][0]["used_pct"] = 0
        self.data["quota_windows"].append(observed("A", 80, "day"))
        self.data["cost_estimates"][0]["windows"].append(window("A", "day", 1))
        encoded = raw(self.data) + b"\n"
        remaining = q.allocate(q.decode(encoded), "remaining", sha256(encoded).hexdigest())
        self.assertEqual(assignments(remaining["results"][0]), [("B", "primary")])
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["agents"][0]["handoff"] = "high"
        self.data["cost_estimates"][0]["success"] = "low"
        encoded = raw(self.data) + b"\n"
        output = q.run(encoded)
        self.assertEqual(output["input_sha256"], sha256(encoded).hexdigest())
        r = output["results"][0]
        self.assertEqual(assignments(r), [("A", "primary")])
        by_window = {w["window"]: w for w in r["windows"]}
        for name, predicted, available in (("week", 8, 90), ("day", 1, 10)):
            with self.subTest(window=name):
                w = by_window[name]
                self.assertEqual((w["predicted_p90_pct"], w["available_pct"]), (predicted, available))
                self.assertAlmostEqual(w["pressure"], predicted / available * (1 + 6 / 7))
        self.assertAlmostEqual(r["score"], 1 / 10 * (1 + 6 / 7) + .5 + 1 / 72 + .3)

    def test_cli_rational_conversion_limits(self):
        """Bound decimal coefficient and exponent before exact rational conversion."""
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("quota_dispatcher.py")), "-"]
        original = raw(self.data)
        for field, literal in ((b'"used_pct": 40', b'1e-10000000'),
                               (b'"period_hours": 168', b'1e99999999999'),
                               (b'"used_pct": 40', b'1' * 101 + b'e-99'),
                               (b'"used_pct": 40', b'1e-101'),
                               (b'"period_hours": 168', b'1e101')):
            with self.subTest(field=field, literal=literal):
                payload = original.replace(field, field.split(b":")[0] + b": " + literal, 1)
                result = subprocess.run(cmd, input=payload, capture_output=True, timeout=5)
                self.assertEqual((result.returncode, result.stdout, result.stderr),
                                 (2, b"", b"invalid synthetic input\n"))
        for field, literal in ((b'"used_pct": 40', b'1e-100'),
                               (b'"period_hours": 168', b'1e100'),
                               (b'"used_pct": 40', b'0.' + b'1' * 100)):
            with self.subTest(field=field, literal=literal):
                payload = original.replace(field, field.split(b":")[0] + b": " + literal, 1)
                result = subprocess.run(cmd, input=payload, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0)
                self.assertEqual(json.loads(result.stdout)["input_sha256"], sha256(payload).hexdigest())

    def test_unlisted_observation_and_model_estimate_rejected(self):
        """Reject undeclared observations and costs for exempt windows."""
        self.data["quota_windows"].append(observed("A", 0, "day"))
        with self.assertRaises(ValueError):
            q.run(raw(self.data))
        self.data = sample()
        self.data["agents"][0]["exempt_model_windows"] = [window("A", "model")]
        self.data["cost_estimates"][0]["windows"].append(window("A", "model", 0))
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_review_only_inflight_primary_rejected(self):
        """Reject an implementation row on standalone review work."""
        review = task(phase="review", seats=1, existing_families=[{"family": "B", "verified": True}])
        self.data["tasks"] = [review]
        self.data["inflight"] = [inflight(review, "A"), inflight(review, "C", "review")]
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_partial_estimate_and_observation_never_zero(self):
        """Require every window's explicit cost and observation."""
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["agents"][0]["required_windows"].append({**window("A", "day"), "model_specific": False})
        self.data["quota_windows"].append(observed("A", 0, "day"))
        self.hold("UNKNOWN")
        self.data["cost_estimates"][0]["windows"].append(window("A", "day", 0))
        self.assertEqual(propose(self.data)[0]["status"], "proposed")
        self.data["quota_windows"].pop()
        self.hold("UNKNOWN")

    def test_fixture_invariants_and_frozen_expected_results(self):
        """Replay fixture proposals against quotas, slots, and expected metrics."""
        data = json.loads(Path(__file__).with_name("comparison_fixture.json").read_text())
        encoded = raw(data)
        result = q.run(encoded, True)
        self.assertEqual(result, q.run(encoded, True))
        self.assertEqual(len(result["results"]), 20)
        self.assertEqual(len({tuple(r["key"]) for r in result["results"]}), 20)
        remaining = {o["group"]: 90 - o["used_pct"] for o in data["quota_windows"]}
        slots = {a["id"]: a["slots"] for a in data["agents"]}
        expected = ["BC", "B", "BC", "B", "BC", "B", "BC", "B",
                    "BA", "B", "CA", "A", "BA", "C", "CA", "B", "", "", "", ""]
        for task_obj, r, planned in zip(data["tasks"], result["results"], expected):
            with self.subTest(task=task_obj["key"]["task_id"]):
                self.assertEqual(tuple(r["key"]), tuple(task_obj["key"][k] for k in
                                 ("repo", "task_id", "phase", "target")))
                self.assertEqual(r["status"], "proposed" if planned else "hold")
                if planned:
                    self.assertEqual(assignments(r), [(a, "primary" if i == 0 else "review")
                                                       for i, a in enumerate(planned)])
                else:
                    self.assertNotIn("assignments", r)
            if r["status"] != "proposed":
                continue
            chosen = assignments(r)
            self.assertEqual(len(chosen), 1 + task_obj["review_seats"])
            self.assertEqual(len({a for a, _ in chosen}), len(chosen))
            for a, role in chosen:
                self.assertIn({"agent": a, "role": role}, task_obj["allowed"])
                slots[a] -= 1
                self.assertGreaterEqual(slots[a], 0)
                c = next(c for c in data["cost_estimates"] if c["agent"] == a and c["role"] == role)
                amount = c["windows"][0]["predicted_p90_pct"]
                self.assertGreater(remaining[a], 0)
                self.assertGreaterEqual(remaining[a], amount)
                remaining[a] -= amount
        for strategy, proposals, holds, peak in (
                ("quota", 16, 4, 8 / 7), ("fixed", 4, 16, 13 / 7),
                ("remaining", 15, 5, 13 / 9)):
            with self.subTest(strategy=strategy):
                metrics = result["comparison"][strategy]
                self.assertEqual((metrics["proposals"], metrics["quota_holds"]), (proposals, holds))
                self.assertAlmostEqual(metrics["max_pressure"], peak)
        self.assertEqual(result["verdict"], "improved")

    def test_comparison_hold_pressure_order_and_worse_relation(self):
        """Prioritize proposal count, quota-only holds, then peak; worse is not improved."""
        metric = lambda p, h, pressure: {"proposals": p, "quota_holds": h, "max_pressure": pressure}
        self.assertGreater(q.quality(metric(2, 3, 5)), q.quality(metric(1, 0, 0)))
        self.assertGreater(q.quality(metric(2, 0, 5)), q.quality(metric(2, 1, 0)))
        self.assertGreater(q.quality(metric(2, 0, 1)), q.quality(metric(2, 0, 2)))
        self.assertEqual(q.metrics({"results": [
            {"status": "hold", "quota_hold": True}, {"status": "hold", "quota_hold": False},
            {"status": "proposed", "pressure": 2}, {"status": "proposed", "pressure": 1}]}),
            metric(2, 1, 2))
        self.data["agents"][0]["slots"] = 1
        self.data["quota_windows"][1]["used_pct"] = 0
        self.data["cost_estimates"][2]["windows"][0]["predicted_p90_pct"] = 70
        allowed = [{"agent": a, "role": "primary"} for a in "AB"]
        self.data["tasks"] = [task("1", allowed=allowed),
                              task("2", allowed=[{"agent": "A", "role": "primary"}])]
        result = q.run(raw(self.data), True)
        self.assertEqual(result["comparison"]["quota"]["proposals"], 1)
        self.assertEqual(result["comparison"]["remaining"]["proposals"], 2)
        self.assertEqual(result["relations"]["remaining"], "worse")
        self.assertEqual(result["verdict"], "no_improvement")
        self.data["fixed_primary"] = "C"
        result = q.run(raw(self.data), True)
        self.assertEqual(result["relations"], {"fixed": "better", "remaining": "worse"})
        self.assertEqual(result["verdict"], "no_improvement")

    def test_comparison(self):
        """Check baseline comparison labels and priority of proposal count."""
        result = q.run(raw(self.data), True)
        self.assertEqual(set(result["comparison"]), {"quota", "fixed", "remaining"})
        self.assertEqual(result["verdict"], "equal")
        self.data.pop("fixed_primary")
        with self.assertRaises(ValueError):
            q.run(raw(self.data), True)
        self.assertEqual(q.run(raw(self.data))["results"][0]["status"], "proposed")
        self.assertEqual(q.quality({"proposals": 2, "quota_holds": 3, "max_pressure": 5}) >
                         q.quality({"proposals": 1, "quota_holds": 0, "max_pressure": 0}), True)


if __name__ == "__main__":
    unittest.main()

"""Synthetic tests; never call remote services or use host data."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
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
    result = {"group": g, "window": w}
    return result if pct is None else {**result, field: pct}


def agent(a, g=None, **changes):
    return dict({"id": a, "family": a, "verified": True, "active": True,
                 "roles": ["primary", "review"], "kinds": ["code"], "repos": [REPO],
                 "slots": 20, "handoff": "none",
                 "required_windows": [{**window(g or a), "model_specific": False}],
                 "exempt_model_windows": []}, **changes)


def observed(g, used=40, w="week", **changes):
    return dict({**window(g, w), "period_hours": 168, "used_pct": used,
                 "observed_at": NOW, "reset_at": RESET}, **changes)


def cost(a, group=None, pct=8, role="primary", **changes):
    return dict({"agent": a, "role": role, "kind": "code", "difficulty": "normal",
                 "windows": [window(group or a, pct=pct)], "duration_hours": 1,
                 "success": "high"}, **changes)


def task(t="1", seats=0, phase="implementation", target="v1", **changes):
    return dict({"key": {"repo": REPO, "task_id": t, "phase": phase, "target": target},
                 "kind": "code", "difficulty": "normal", "priority": 1,
                 "dependencies_resolved": True, "authorized": True,
                 "allowed": [{"agent": a, "role": r} for a in "ABC" for r in ("primary", "review")],
                 "existing_families": [], "review_seats": seats}, **changes)


def sample():
    return {"as_of": NOW, "agents": [agent(a) for a in "ABC"],
            "quota_windows": [observed(a) for a in "ABC"],
            "cost_estimates": [cost(a, role=r) for a in "ABC" for r in ("primary", "review")],
            "inflight": [], "tasks": [task()], "fixed_primary": "A"}


def raw(data):
    return json.dumps(data).encode()


def propose(data):
    return q.run(raw(data))["results"]


def assignments(result):
    return [(v["agent"], v["role"]) for v in result["assignments"]]


def inflight(t, a, role="primary", state="reserved", pct=0, group=None):
    return {"key": t["key"], "agent": a, "role": role, "state": state,
            "windows": [window(group or a, pct=pct, field="remaining_reserved_pct")]}


class DispatcherTests(unittest.TestCase):
    def setUp(self):
        self.data = sample()

    def hold(self, reason, quota=False):
        r = propose(self.data)[0]
        self.assertEqual(r["status"], "hold")
        self.assertIn(reason, r["reasons"])
        self.assertEqual(r["quota_hold"], quota)

    def test_plan_example(self):
        self.data["quota_windows"][1].update(used_pct=60, reset_at="2026-01-02T00:00:00Z")
        self.data["cost_estimates"][2]["windows"][0]["predicted_p90_pct"] = 4
        r = propose(self.data)[0]
        self.assertEqual(assignments(r), [("B", "primary")])
        self.assertAlmostEqual(r["pressure"], 4 / 30 * (1 + 1 / 7))

    def test_review_combo_and_reproducibility(self):
        self.data["tasks"][0]["review_seats"] = 2
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary"), ("B", "review"), ("C", "review")])
        self.assertEqual(q.run(raw(self.data)), q.run(raw(self.data)))

    def test_all_exhausted_even_zero(self):
        for o in self.data["quota_windows"]:
            o["used_pct"] = 90
        for c in self.data["cost_estimates"]:
            c["windows"][0]["predicted_p90_pct"] = 0
        self.hold("exhausted", True)

    def test_authorization(self):
        self.data["tasks"][0]["allowed"] = []
        self.hold("authorization")
        self.data["tasks"][0]["allowed"] = [{"agent": "C", "role": "primary"}]
        self.assertEqual(assignments(propose(self.data)[0]), [("C", "primary")])

    def test_multi_window(self):
        for a in self.data["agents"]:
            a["required_windows"].append({**window(a["id"], "day"), "model_specific": False})
        for c in self.data["cost_estimates"]:
            c["windows"].append(window(c["agent"], "day", 0))
        for a in "ABC":
            self.data["quota_windows"].append(observed(a, 90, "day"))
        self.hold("exhausted", True)

    def test_shared_group_combined(self):
        self.data["tasks"][0]["review_seats"] = 2
        self.data["agents"][1] = agent("B", "A")
        self.data["quota_windows"].pop(1)
        self.data["quota_windows"][0]["used_pct"] = 75
        for c in self.data["cost_estimates"][2:4]:
            c["windows"] = [window("A", pct=8)]
        self.hold("exhausted", True)

    def test_virtual_reservation(self):
        self.data["tasks"].append(task("2"))
        self.data["tasks"][0]["allowed"] = self.data["tasks"][1]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["quota_windows"][0]["used_pct"] = 75
        first, second = propose(self.data)
        self.assertEqual(first["status"], "proposed")
        self.assertTrue(second["quota_hold"])

    def test_observation_states(self):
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
        self.data["quota_windows"][0]["observed_at"] = "2025-12-31T23:00:00Z"
        self.data["quota_windows"].append(observed("A", 89))
        self.assertEqual(assignments(propose(self.data)[0]), [("B", "primary")])
        self.data["quota_windows"].pop()
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary")])

    def test_missing_estimate(self):
        self.data["cost_estimates"] = []
        self.hold("UNKNOWN")

    def test_done_reservation_not_slot(self):
        previous = task("0")
        self.data["tasks"].append(previous)
        self.data["inflight"] = [inflight(previous, "A", state="done", pct=45)]
        self.data["agents"][0]["slots"] = 1
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("exhausted", True)
        self.data["inflight"][0]["windows"][0]["remaining_reserved_pct"] = 0
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary")])

    def test_independence(self):
        self.data["tasks"][0]["review_seats"] = 1
        for a in self.data["agents"]:
            a["verified"] = False
        self.hold("independence")
        self.data = sample()
        self.data["tasks"][0]["existing_families"] = [{"family": None, "verified": False}]
        self.hold("independence")

    def test_missing_counterpart_is_not_independence_failure(self):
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
                self.assertEqual(next(v["reasons"] for v in result["excluded"]
                                      if (v["agent"], v["role"]) == ("A", "primary")),
                                 ["counterpart-unavailable"])

    def test_independence_family_distinct(self):
        self.data["tasks"][0]["review_seats"] = 2
        self.data["agents"][2]["family"] = "B"
        self.hold("independence")

    def test_review_only_and_rework(self):
        self.data["tasks"] = [task(phase="review", seats=2, existing_families=[{"family": "A", "verified": True}])]
        self.assertEqual(assignments(propose(self.data)[0]), [("B", "review"), ("C", "review")])
        self.data["tasks"][0]["existing_families"] = []
        self.hold("independence")
        self.data["tasks"] = [task(seats=2, target="v2", existing_families=[{"family": "A", "verified": True}])]
        self.assertEqual(assignments(propose(self.data)[0]), [("A", "primary"), ("B", "review"), ("C", "review")])

    def test_review_concurrency(self):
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
        self.data["tasks"] = [task("m", priority=2), task("z", deadline="2026-01-01T02:00:00Z"),
                              task("a", priority=1), task("a", target="v2"), task("x", deadline=NOW)]
        results = propose(self.data)
        self.assertEqual([(r["key"][1], r["key"][3]) for r in results],
                         [("x", "v1"), ("z", "v1"), ("a", "v1"), ("a", "v2"), ("m", "v1")])
        self.assertIn("deadline", results[0]["reasons"])

    def test_duration_dep(self):
        self.data["tasks"][0].update(review_seats=1, deadline="2026-01-01T01:59:59Z")
        self.hold("deadline")
        self.data["tasks"][0]["deadline"] = "2026-01-01T02:00:00Z"
        self.assertEqual(propose(self.data)[0]["duration_hours"], 2)
        self.data["tasks"][0]["dependencies_resolved"] = False
        self.hold("dependency")

    def test_reject_invalid_shapes(self):
        cases = [
            lambda d: d.pop("as_of"), lambda d: d.update(extra=1),
            lambda d: d["agents"][0].update(slots=True),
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
        for invalid in [b'{"as_of": "x", "as_of": "x"}', b'{"foo": NaN}']:
            with self.assertRaises(ValueError):
                q.run(invalid)

    def test_model_exemption(self):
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
        path = Path(__file__).with_name("quota_dispatcher.py")
        result = subprocess.run([sys.executable, "-B", str(path), "-"], input=raw(self.data), capture_output=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), json.loads(json.dumps(q.run(raw(self.data)))))
        bad = subprocess.run([sys.executable, "-B", str(path), "-"], input=b'{}', capture_output=True)
        self.assertEqual((bad.returncode, bad.stdout), (2, b""))
        with patch("builtins.open", side_effect=AssertionError("write/read")), patch("socket.socket", side_effect=AssertionError("network")):
            q.run(raw(self.data))

    def test_empty_windows_unknown_without_other_evidence(self):
        self.data["agents"] = [agent("A", required_windows=[])]
        self.data["quota_windows"] = []
        self.data["cost_estimates"] = []
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.hold("UNKNOWN")

    def test_unlisted_observation_and_model_estimate_rejected(self):
        self.data["quota_windows"].append(observed("A", 0, "day"))
        with self.assertRaises(ValueError):
            q.run(raw(self.data))
        self.data = sample()
        self.data["agents"][0]["exempt_model_windows"] = [window("A", "model")]
        self.data["cost_estimates"][0]["windows"].append(window("A", "model", 0))
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_review_only_inflight_primary_rejected(self):
        review = task(phase="review", seats=1, existing_families=[{"family": "B", "verified": True}])
        self.data["tasks"] = [review]
        self.data["inflight"] = [inflight(review, "A"), inflight(review, "C", "review")]
        with self.assertRaises(ValueError):
            q.run(raw(self.data))

    def test_partial_estimate_and_observation_never_zero(self):
        self.data["tasks"][0]["allowed"] = [{"agent": "A", "role": "primary"}]
        self.data["agents"][0]["required_windows"].append({**window("A", "day"), "model_specific": False})
        self.data["quota_windows"].append(observed("A", 0, "day"))
        self.hold("UNKNOWN")
        self.data["cost_estimates"][0]["windows"].append(window("A", "day", 0))
        self.assertEqual(propose(self.data)[0]["status"], "proposed")
        self.data["quota_windows"].pop()
        self.hold("UNKNOWN")

    def test_fixture_invariants_and_frozen_expected_results(self):
        data = json.loads(Path(__file__).with_name("comparison_fixture.json").read_text())
        encoded = raw(data)
        result = q.run(encoded, True)
        self.assertEqual(result, q.run(encoded, True))
        self.assertEqual(len(result["results"]), 20)
        self.assertEqual(len({tuple(r["key"]) for r in result["results"]}), 20)
        remaining = {o["group"]: 90 - o["used_pct"] for o in data["quota_windows"]}
        slots = {a["id"]: a["slots"] for a in data["agents"]}
        for task_obj, r in zip(data["tasks"], result["results"]):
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
        self.assertEqual([(m["proposals"], m["quota_holds"]) for m in
                          (result["comparison"]["quota"], result["comparison"]["fixed"], result["comparison"]["remaining"])],
                         [(16, 4), (4, 16), (15, 5)])
        self.assertEqual(result["verdict"], "improved")

    def test_comparison(self):
        result = q.run(raw(self.data), True)
        self.assertEqual(set(result["comparison"]), {"quota", "fixed", "remaining"})
        self.assertEqual(result["verdict"], "equal")
        self.assertEqual(q.quality({"proposals": 2, "quota_holds": 3, "max_pressure": 5}) >
                         q.quality({"proposals": 1, "quota_holds": 0, "max_pressure": 0}), True)


if __name__ == "__main__":
    unittest.main()

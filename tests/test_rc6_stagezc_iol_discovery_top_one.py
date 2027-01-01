"""Real planner fixtures: synthetic catalog/clock/capacity, no provider or orders."""
import builtins
from datetime import datetime, timedelta, timezone
import random
import unittest
from unittest.mock import patch

from rc6_dynamic_universe import orchestrator as planner
from rc6_dynamic_universe.common import digest, identity
from rc6_paper_selection_contract import CAPACITY_READY

OPEN = datetime(2026, 10, 5, 13, 30, tzinfo=timezone.utc)


def make_fixture(count, *, seed=323, measured=0, all_tie=False, opened_count=0):
    rng = random.Random(seed)
    scores = [rng.randrange(10000) if not all_tie else 1 for _ in range(count)]
    assets = [{"ticker": f"SYN{i:06d}", "instrument_type": "ACCIONES",
               "market": "BYMA", "currency": "ARS", "settlement": "A-24HS",
               "status": "AVAILABLE", "capability": "READY_PAPER_SPOT"}
              for i in range(count)]
    keys = [identity(asset) for asset in assets]
    rows = [{"identity": key, "tradeable": i < measured, "tradeability_score": score,
             "rank": i + 1, "components": {}, "reason_codes": ["LOW_ACTIVITY"]}
            for i, (key, score) in enumerate(zip(keys, scores))]
    payload = {"cutoff": (OPEN - timedelta(days=3)).isoformat(),
               "frozen_at": (OPEN - timedelta(minutes=15)).isoformat(),
               "session_open": OPEN.isoformat(), "rows": rows}
    cap = {"status": CAPACITY_READY, "mode": "PRODUCTION_PAPER", "safe_limit": 8,
           "configuration_fingerprint": "synthetic", "evidence_digest": "synthetic",
           "slots_by_endpoint": {"current": 8, "book": 8},
           "generated_at": OPEN.isoformat(), "expires_at": (OPEN + timedelta(hours=3)).isoformat(),
           "measured_identities": keys[:measured]}
    opened = list(reversed(keys[-opened_count:])) if opened_count else []
    return assets, keys, scores, {"at": OPEN, "session_open": OPEN,
            "frozen": {"payload": payload, "digest": digest(payload)},
            "capacity": cap, "market_provider": "IOL_REST", "opened": opened}


def make_plan(assets, kwargs, *, module=planner):
    return module.UniverseOrchestrator(assets, policy=module.EnginePolicy(
        engine="EQUITY_SPOT", warmup_samples=3)).plan(**kwargs)


def discover_counts():
    stats = {"sorts": 0, "mins": 0, "keys": 0, "comparisons": 0}
    class Comparable:
        def __init__(self, key):
            self.key = key
        def __lt__(self, other):
            stats["comparisons"] += 1
            return self.key < other.key
    def is_discovery(key):
        return getattr(key, "__name__", "") in {"discovery_order", "strict_discovery_order"}
    def wrap(key):
        def measured(item):
            stats["keys"] += 1
            return Comparable(key(item))
        return measured
    def counted_sorted(iterable, *, key=None, reverse=False):
        if is_discovery(key):
            stats["sorts"] += 1
            key = wrap(key)
        return builtins.sorted(iterable, key=key, reverse=reverse)
    def counted_min(*args, **kwargs):
        key = kwargs.get("key")
        if is_discovery(key):
            stats["mins"] += 1
            kwargs["key"] = wrap(key)
        return builtins.min(*args, **kwargs)
    return stats, counted_sorted, counted_min


class DiscoveryTopOneTests(unittest.TestCase):
    def test_runtime_planner_examines_each_due_candidate_once_with_one_slot(self):
        assets, keys, scores, kwargs = make_fixture(900, opened_count=2)
        stats, counted_sorted, counted_min = discover_counts()
        with patch.object(planner, "sorted", counted_sorted, create=True), \
             patch.object(planner, "min", counted_min, create=True):
            report = make_plan(assets, kwargs)
        expected = builtins.min((key for key in keys if key not in kwargs["opened"]),
                                key=lambda key: (-scores[keys.index(key)], key))
        self.assertEqual(report["selected"], kwargs["opened"] + [expected])
        self.assertEqual(report["opened_priority"], kwargs["opened"])
        self.assertEqual(report["real_orders_sent"], 0)
        self.assertEqual(report["real_routes"], "NOT_CALLED")
        self.assertTrue(all(row["entry_authority"] is False for row in report["telemetry"]))
        self.assertEqual(stats["keys"], len(keys) - 2)
        self.assertEqual(stats["comparisons"], len(keys) - 3)
        self.assertEqual((stats["sorts"], stats["mins"]), (0, 1))

    def test_ties_and_checkpoint_rotation_preserve_lexical_fairness_and_exit(self):
        assets, keys, _, kwargs = make_fixture(9, all_tie=True, opened_count=2)
        first = make_plan(assets, kwargs)
        self.assertEqual(first["selected"], kwargs["opened"] + [keys[0]])
        later = make_plan(assets, kwargs | {"at": OPEN + timedelta(seconds=1), "previous": first})
        self.assertTrue(later["checkpoint_reused"])
        self.assertEqual(later["selected"], kwargs["opened"] + [keys[1]])
        self.assertEqual(later["opened_priority"], first["opened_priority"])
        self.assertEqual(first["instruments"][digest(keys[1])]["selected_at"], None)

    def test_no_capacity_or_closed_phase_never_erase_exit_priority_semantics(self):
        assets, keys, _, kwargs = make_fixture(12, opened_count=2)
        closed = make_plan(assets, kwargs | {"phase": "CLOSED"})
        self.assertEqual(closed["selected"], [])
        invalid_cap = kwargs["capacity"] | {"status": "UNVERIFIED"}
        held = make_plan(assets, kwargs | {"capacity": invalid_cap})
        self.assertEqual(held["selected"], kwargs["opened"])
        no_slot = make_plan(assets, kwargs | {"capacity": kwargs["capacity"] | {"safe_limit": 3}})
        self.assertEqual(no_slot["selected"], kwargs["opened"])
        self.assertEqual(no_slot["capacity_overflow_open_positions"], 0)

    def test_non_total_score_order_preserves_existing_legacy_result(self):
        # A JSON string "nan" can reach float() despite a canonical digest.
        # Python's legacy sort and min disagree on [0, nan, 1].
        assets, keys, _, kwargs = make_fixture(3)
        for row, value in zip(kwargs["frozen"]["payload"]["rows"], (0, "nan", 1)):
            row["tradeability_score"] = value
        kwargs["frozen"]["digest"] = digest(kwargs["frozen"]["payload"])
        report = make_plan(assets, kwargs)
        self.assertEqual(report["selected"], [keys[0]])
        self.assertTrue(all(row["entry_authority"] is False for row in report["telemetry"]))

    def test_due_clock_invalid_still_fails_closed_when_one_slot(self):
        assets, keys, _, kwargs = make_fixture(8, all_tie=True)
        first = make_plan(assets, kwargs)
        first["instruments"][digest(keys[-1])]["selected_at"] = "NOT_A_TIMESTAMP"
        with self.assertRaises((ValueError, TypeError)):
            make_plan(assets, kwargs | {"at": OPEN + timedelta(seconds=1), "previous": first})


if __name__ == "__main__":
    unittest.main(verbosity=2)

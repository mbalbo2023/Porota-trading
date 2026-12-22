"""Bound same-cut shared allocation work without changing scheduling semantics."""
from copy import deepcopy

import pytest

from rc6_dynamic_universe.common import digest
from rc6_dynamic_universe.orchestrator import (
    EnginePolicy, apply_shared_allocation, reconcile_endpoint_slots,
)


def key(i):
    return (f"T{i}", "ACCIONES", "BCBA", "ARS", "CI")


class CountingRows(list):
    def __init__(self, rows):
        super().__init__(rows)
        self.visits = 0

    def __iter__(self):
        for row in super().__iter__():
            self.visits += 1
            yield row


def build_plan(n=1000, count=40, *, rows_type=list):
    all_keys = [key(i) for i in range(n)]
    chosen = all_keys[-count:]
    telemetry = [
        {"identity": k, "state": "WARM", "rejection_reason": ["OLD"],
         "selected_at": "tentative", "tradeability_score": i}
        for i, k in enumerate(all_keys)
    ]
    return {
        "telemetry": rows_type(telemetry),
        "selected": chosen,
        "opened_priority": [],
        "checkpoint_reused": True,
        "instruments": {digest(k): {"selected_at": "tentative"} for k in chosen},
    }


def test_one_roster_pass_per_allocation_stage_and_restore_clock():
    plan = build_plan(rows_type=CountingRows)
    policy = EnginePolicy()
    n = len(plan["telemetry"])
    prior = {"engines": {policy.engine: {"instruments": {
        digest(k): {"selected_at": "previous"} for k in plan["selected"]
    }}}}
    schedule = reconcile_endpoint_slots([(plan, policy)], {"intraday": 3, "book": 3})
    assert plan["telemetry"].visits == n
    assert [t["identity"] for t in schedule["tasks"]] == [key(999), key(998), key(997)]
    apply_shared_allocation([(plan, policy)], schedule, prior)
    assert plan["telemetry"].visits == 2 * n
    assert plan["selected"] == [key(997), key(998), key(999)]  # source order
    assert len(plan["aggregate_rejected"]) == 37
    for row in list.__iter__(plan["telemetry"]):
        if row["identity"] in set(plan["aggregate_rejected"]):
            assert row["selected_at"] == "previous"
            assert row["rejection_reason"] == ["OLD", "SCANNER_CAPACITY"]
            assert row["capacity_rejection"] == "SHARED_BUDGET_EXHAUSTED"
            assert plan["instruments"][digest(row["identity"])]["selected_at"] == "previous"


def test_duplicate_legacy_rows_keep_last_state_first_score_and_all_rejection_updates():
    p = build_plan(3, 3)
    policy = EnginePolicy()
    p["telemetry"][0].update(state="DISCOVERY", tradeability_score=100)
    p["telemetry"].append({**deepcopy(p["telemetry"][0]), "state": "HOT", "tradeability_score": -1})
    p["telemetry"][1].update(state="HOT", tradeability_score=50)
    # First T0 score 100 beats T1; last T0 state HOT takes priority.
    s = reconcile_endpoint_slots([(p, policy)], {"intraday": 1, "book": 1})
    assert [(t["identity"], t["priority"]) for t in s["tasks"]] == [(key(0), "SCALPING_HOT")]
    p["opened_priority"] = [key(1)]
    s = reconcile_endpoint_slots([(p, policy)], {"intraday": 0, "book": 0})
    assert s["tasks"][0]["identity"] == key(1) and s["tasks"][0]["reservation_overflow"]
    apply_shared_allocation([(p, policy)], s)
    assert [r["capacity_rejection"] for r in p["telemetry"] if r["identity"] == key(0)] == [
        "SHARED_BUDGET_EXHAUSTED", "SHARED_BUDGET_EXHAUSTED"]
    assert p["instruments"][digest(key(0))]["selected_at"] is None


def test_malformed_unselected_row_still_fails_closed():
    p = build_plan(5, 1)
    del p["telemetry"][0]["state"]
    with pytest.raises(KeyError, match="state"):
        reconcile_endpoint_slots([(p, EnginePolicy())], {"intraday": 1, "book": 1})

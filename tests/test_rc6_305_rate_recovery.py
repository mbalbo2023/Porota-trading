"""Unchanged AUTO rates after a transport error need fresh, positive service proof."""
from datetime import datetime, timedelta
import json
import sqlite3

import pytest

from iol_shadow_collector_rc6 import CollectionPolicy, RateGovernor
from rc6_dynamic_universe import iol_capacity as capacity


START = datetime.fromisoformat("2026-12-16T13:35:00+00:00")
GENERATION = "a" * 64
BUDGET = dict(calls_per_minute=60, scanner_batch_limit=9, scanner_calls_per_instrument=3,
              batches_per_minute=2, planned_exit_calls=2, planned_auth_calls=1,
              uncached_exit_calls=2, exit_scope_sha256="b" * 64)


class Owner:
    def __init__(self, error="500"):
        self.clock = 0
        self.governor = RateGovernor(
            CollectionPolicy(max_calls_per_minute=120, min_interval_seconds=.5),
            clock=lambda: self.clock, sleep=self.advance, adaptive=True)
        self.read(error, valid=False)

    def advance(self, seconds):
        self.clock += seconds

    def read(self, status="200", *, valid=True, market=True):
        self.governor.acquire()
        self.advance(1)
        if status == "429":
            self.governor.trip(60)
        self.governor.record_response(market_read=market, status=status, elapsed=1., valid=valid)

    def successful(self, count):
        for _ in range(count):
            self.governor.note_unfunded_reads(4)
            self.read()

    def metrics(self):
        return dict(provider="IOL_REST", authenticated=True, trade_stream_state="SUBSCRIBED",
                    session_generation=GENERATION, wire_attempts=self.governor.calls_total,
                    rate_limited_attempts=self.governor.calls_429,
                    wire_budget=self.governor.snapshot(reserved_exit=2, reserved_auth=1))

    def cycle(self):
        self.advance(10)
        start = (START + timedelta(seconds=self.clock)).isoformat()
        self.successful(6)
        end = (START + timedelta(seconds=self.clock)).isoformat()
        pairs = [[[symbol, "ACCIONES", "BYMA", "ARS", "A-24HS"], start, end, end, GENERATION]
                 for symbol in ("A", "B")]
        return dict(capacity.cycle_evidence(self.metrics(), pairs, BUDGET, complete=True),
                    started_at=start, finished_at=end)


@pytest.mark.parametrize("error", ["500", "503", "TRANSPORT_ERROR"])
def test_stable_post_error_window_and_three_distinct_scans_are_both_required(error):
    owner = Owner(error)
    owner.successful(60)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]
    owner.successful(1)
    wire = owner.metrics()["wire_budget"]
    assert wire["transport_recovery"]["clean_ms"] == 60000
    assert wire["rate_reason"] == "TRANSPORT_OR_SERVER_ERROR"
    assert (wire["capacity_per_minute"], wire["rate_changes_total"]) == (60, 1)
    assert wire["last_rate_window"]["before_per_minute"] == wire["last_rate_window"]["after_per_minute"] == 60
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail)")
        for n in (1, 2, 3):
            receipt = owner.cycle()
            start, end = receipt.pop("started_at"), receipt.pop("finished_at")
            payload = dict(iol_capacity_cycle=receipt, iol_wire_budget=owner.metrics()["wire_budget"])
            db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)", (n, start, end, json.dumps(payload)))
            cycles = capacity.read_cycles(db, through=end)
            result = capacity.safe_iol_capacity(cycles, as_of=end)
            assert result["safe_limit"] == (1 if n == 3 else 0)
        assert result["observation"]["distinct_pairs_per_cycle"] == [2, 2, 2]
        assert result["production_limit_modified"] is False and result["real_orders_sent"] == 0
        assert capacity.paper_capacity(cycles, owner.metrics(), BUDGET, as_of=end)["safe_limit"] == 1
        db.execute("""UPDATE universe_cycle_metrics SET detail=json_remove(
                      detail,'$.iol_capacity_cycle.rate_control.transport_recovery') WHERE id=2""")
        assert capacity.safe_iol_capacity(capacity.read_cycles(db), as_of=end)["safe_limit"] == 0
    owner.read("503", valid=False)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]
    assert capacity.paper_capacity(cycles, owner.metrics(), BUDGET, as_of=end)["safe_limit"] == 0


def test_next_stable_window_rebinds_and_a_later_429_revokes_the_receipt():
    owner = Owner()
    owner.successful(61)
    cycles = [owner.cycle() for _ in range(4)]
    before, after = (row["rate_control"]["transport_recovery"] for row in cycles[-2:])
    assert before["first_attempt"] == after["first_attempt"]
    assert before["through_attempt"] < after["through_attempt"]
    cut = cycles[-1]["finished_at"]
    assert capacity.safe_iol_capacity(cycles[-3:], as_of=cut)["safe_limit"] == 1
    owner.read("429", valid=False)
    assert owner.metrics()["wire_budget"]["cooldown_seconds"] > 0
    owner.advance(61)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]
    assert capacity.paper_capacity(cycles[-3:], owner.metrics(), BUDGET, as_of=cut)["safe_limit"] == 0


def test_earlier_feedback_and_idle_time_cannot_substitute_for_post_failure_reads():
    owner = Owner()
    owner.successful(61)
    assert "transport_recovery" in owner.metrics()["wire_budget"]
    owner.advance(60)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]
    owner.successful(1)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]


@pytest.mark.parametrize("fault", ["invalid", "oauth", "404", "401", "429", "transport", "idle", "missing"])
def test_interruption_or_missing_receipt_cannot_complete_a_clean_minute(fault):
    owner = Owner()
    owner.successful(59)
    if fault == "idle":
        owner.advance(90)
    elif fault == "missing":
        owner.governor.acquire()
    elif fault == "oauth":
        owner.read(market=False)
    elif fault == "invalid":
        owner.read(valid=False)
    else:
        owner.read("TRANSPORT_ERROR" if fault == "transport" else fault, valid=False)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]
    if fault == "429":
        owner.advance(61)
    owner.successful(4)
    assert "transport_recovery" not in owner.metrics()["wire_budget"]


@pytest.mark.parametrize("fault", [
    "absent", "early", "pre_error", "future", "other_revision", "other_episode", "latency",
    "no_reads", "cooldown", "429", "moved_rate", "reused_pair", "no_scope", "stale", "changed_window",
])
def test_ambiguous_or_unsupported_recovery_keeps_zero_slots(fault):
    owner = Owner()
    owner.successful(61)
    cycles = [owner.cycle() for _ in range(3)]
    cycle = cycles[-1]
    rate = cycle["rate_control"]
    proof = rate["transport_recovery"]
    if fault == "absent":
        del rate["transport_recovery"]
    elif fault == "early":
        proof["clean_ms"] = 59999
    elif fault == "pre_error":
        proof["first_attempt"] = proof["failed_attempt"]
    elif fault == "future":
        proof["through_attempt"] = cycle["wire_attempts"] + 1
    elif fault == "stale":
        proof["observed_attempt"] -= 1
    elif fault == "changed_window":
        proof["clean_ms"] += 1
    elif fault == "other_revision":
        proof["rate_changes_total"] += 1
    elif fault == "other_episode":
        proof.update(failed_attempt=2, first_attempt=3, through_attempt=63)
    elif fault == "latency":
        rate["last_rate_window"]["mean_service_ms"] = 2000
    elif fault == "no_reads":
        rate["last_rate_window"]["successful_reads"] = 0
    elif fault == "cooldown":
        rate["cooldown_seconds"] = 1
    elif fault == "429":
        cycle["rate_limited_attempts"] = 1
    elif fault == "moved_rate":
        rate["last_rate_window"]["before_per_minute"] = 120
    elif fault == "reused_pair":
        for pair, previous in zip(cycle["pairs"], cycles[-2]["pairs"]):
            pair[1] = previous[1]
    elif fault == "no_scope":
        cycle["budget"] = {k: v for k, v in BUDGET.items() if k not in ("exit_scope_sha256", "uncached_exit_calls")}
    result = capacity.safe_iol_capacity(cycles, as_of=cycle["finished_at"])
    assert result["safe_limit"] == 0 and result["status"] == "NO_VERIFICADO"

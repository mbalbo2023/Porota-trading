"""Synthetic scanner receipts. These exercise PAPER paths without a live market."""
from datetime import timedelta
from decimal import Decimal
import json

import pytest

import bf_production_paper_observer as scanner
from be_paper_engine import PaperBroker, PaperStore, Quote
from rc6_dynamic_universe import iol_capacity
from rc6_dynamic_universe.iol_coverage import (
    assign_signal_observations, follow_fresh_discovery, prioritize_ws_reads, scanner_rotation, scanner_turns,
)
from rc6_dynamic_universe.iol_dispatch import DEFERRED, Dispatch
from tests.test_rc6_equity_native_paper_contract import PRICES, _quote, _setup, synthetic_policy
from tests.test_rc6_iol_dispatch import AT, GEN


FAMILIES = ("ACCIONES", "BONOS", "CEDEARS", "ETFS", "LETRAS", "OBLIGACIONES", "OPCIONES")


def _keys(families=FAMILIES):
    return [(f"TEST{index}", family, "BYMA", "ARS", term)
            for index, family in enumerate(families) for term in ("INMEDIATA", "A-24HS")]


def _trades(keys, at):
    return [dict(identity=key, state="TRADE_OBSERVED", trade_at=at, received_at=at) for key in keys]


def _started(plan, selected):
    scopes = {tuple(row["request"]): row for row in plan["read_scopes"]}
    dispatch = Dispatch(selected, scopes, plan, GEN)
    for request in selected:
        dispatch.record(request, AT.isoformat(), "QUOTE_READ", "TEST_ONLY", read_started=True)
    return {"active_plan": plan, "paper_family_scan": {"outcomes": dispatch.finish(AT.isoformat())}}


def test_bounded_sqlite_rotation_serves_all_scanner_families_and_terms(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.db")
    keys = _keys()
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
    monkeypatch.setattr(scanner.financial_catalog, "iol_spot_catalog", lambda *_a, **_kw: keys)
    metrics = {"session_generation": GEN, "wire_budget": {"rate_mode": "AUTO",
               "capacity_per_minute": 120, "min_interval_seconds": .5, "available_scanner": 3}}
    visited = set()
    for cycle in range(16):
        at = (AT + timedelta(seconds=cycle * 5)).isoformat()
        monkeypatch.setattr(scanner, "now_iso", lambda: at)
        selected, total, _, after, plan = scanner._cycle_plan(
            store, iol=True, iol_metrics=metrics, iol_trades=_trades(keys, at))
        assert len(selected) == plan["iol_dispatch_limit"] == 1
        assert total == len(keys)
        demand = plan["iol_adaptive_batch"]
        assert demand["requested_reads"] == total
        assert demand["deferred_by_capacity"] == total - 1
        assert demand["demand_by_family"] == {family: 2 for family in FAMILIES}
        receipt = _started(plan, selected)
        visited.add(tuple(receipt["paper_family_scan"]["outcomes"][0]["identity"]))
        with store.connect() as db:
            db.execute("INSERT INTO universe_cycle_metrics(cursor_after,detail) VALUES(?,?)",
                       (after, json.dumps(receipt)))
    assert visited == set(keys)
    assert not scanner_rotation(receipt, "b" * 64)["lanes"]


def test_equity_safe_limit_rotates_exact_measured_keys_only(monkeypatch):
    keys = _keys(("ACCIONES", "CEDEARS", "ETFS"))
    exact = {(k[0], k[1], k[4]): k for k in keys}
    engine = {"selected": keys, "telemetry": [dict(identity=k, state="WARM", entry_authority=False, exit_priority=False,
              pipeline={"TRADEABLE": True, "STRATEGY_ELIGIBLE": True}) for k in keys]}
    monkeypatch.setattr(iol_capacity, "_verified_paper_engine", lambda *_args: engine)
    capacity = {"status": "PAPER_OPERATIONAL_CAPACITY", "mode": "PRODUCTION_PAPER", "safe_limit": 1, "reason_codes": [],
                "evidence_digest": GEN, "measured_identities": keys}
    previous, served = {}, []
    for _ in range(len(keys)):
        plan = {"iol_read_rotation": scanner_rotation(previous, GEN), "iol_rest_budget": {"scanner_batch_limit": 1},
                "opening_identities": [], "cold": [], "read_scopes": [], "warm_slots": 1,
                "feasible": True, "iol_adaptive_batch": {"dispatch_limit": 1}}
        selected, plan = iol_capacity.prioritize_paper_equities(
            tuple(exact)[:1], plan, exact, [], capacity, {}, as_of=AT)
        assert len(selected) == plan["iol_paper_selection"]["promoted_slots"] == 1
        assert plan["iol_equity_turns"] == [] and plan["opening_identities"] == []
        served.append(selected[0])
        previous = _started(plan, selected)
    assert set(served) == set(exact)


def test_cold_replacement_cannot_spend_the_same_hot_signal_slot_twice():
    equity, cold, bond = _keys(("ACCIONES", "BONOS"))[:3]
    eq, original, replacement = [(k[0], k[1], k[4]) for k in (equity, cold, bond)]
    plan = {"cold": [original], "warm": [], "pinned": [], "opening_identities": [],
            "next_iol_subscriptions": [], "warm_slots": 1, "feasible": True,
            "iol_equity_turns": [{"identity": equity}], "iol_signal_observation": [eq],
            "iol_adaptive_batch": {"dispatch_limit": 2}, "read_scopes": [
                dict(request=eq, identity=equity, priority="STRATEGY_HOT"),
                dict(request=original, identity=cold, priority="DISCOVERY")]}
    coverage = {"priority": (equity, cold), "discovery": (bond,)}
    assert follow_fresh_discovery(plan, coverage, {bond: "TRADE_FRESH"}) == (original, replacement)
    assert plan["iol_specialized_openings"] == [] and plan["iol_signal_budget"]["equity_hot"] == 1
    entry = scanner._scanner_quote_entry_options(replacement, focus={"matched": []},
        feasibility={"active_plan": plan, "feasible": True}, confirmed_pair=True, cedear_window=(True, ""))
    assert entry["observation_only"] and not entry["allow_new_openings"]


def test_released_discovery_capacity_does_not_increase_recurring_grants():
    keys = _keys(("ACCIONES",))
    exact = {(k[0], k[1], k[4]): k for k in keys}
    plan = {"cold": [], "pinned": [], "feasible": True, "warm_slots": 1,
            "opening_identities": list(exact), "iol_adaptive_batch": {"dispatch_limit": 2}}
    served = prioritize_ws_reads(tuple(exact), plan, exact, [], _trades(keys, AT), at=AT)
    turns = [scanner._scanner_quote_entry_options(req, focus={"matched": list(exact)},
        feasibility={"active_plan": plan, "feasible": True}, confirmed_pair=True, cedear_window=(True, ""))
        for req in served]
    assert plan["iol_signal_budget"]["deferred_recurring"] == [served[1]]
    assert turns[0]["allow_new_openings"] and turns[1]["observation_only"]


def test_second_ranking_does_not_displace_the_previous_native_or_recurring_turn():
    keys = _keys(("ACCIONES", "LETRAS"))[:3]
    exact = {(k[0], k[1], k[4]): k for k in keys}
    promoted, recurring, native = exact
    plan = {"warm_slots": 2, "feasible": True, "opening_identities": [promoted, recurring],
            "iol_recurring_turns": [recurring], "iol_specialized_openings": [native],
            "read_scopes": [{"request": r, "identity": key} for r, key in exact.items()]}
    assign_signal_observations(plan, tuple(exact))
    assert plan["iol_recurring_turns"] == [recurring] and plan["iol_specialized_openings"] == [native]
    assert plan["iol_signal_budget"]["deferred_recurring"] == [promoted]


@pytest.mark.parametrize("family", FAMILIES)
def test_observed_buy_is_not_a_gate_or_fill_and_preserves_real_veto(tmp_path, monkeypatch, family):
    store = PaperStore(tmp_path / "scanner.db")
    broker = PaperBroker(store)
    key = _keys((family,))[0]
    request = (key[0], family, key[4])
    quote = Quote(*request, *(Decimal("100") for _ in range(5)), AT.isoformat(), currency="ARS", market="BYMA")
    monkeypatch.setattr(broker, "decide", lambda _q: ("BUY", Decimal("0.85"), "test", {"strategy": "TEST_NATIVE"}))
    plan = {"opening_identities": [], "iol_signal_observation": [request]}
    options = scanner._scanner_quote_entry_options(request, focus={"matched": []},
        feasibility={"active_plan": plan, "feasible": True}, confirmed_pair=True, cedear_window=(True, ""))
    row = dict(identity=key, request=request, priority="WARM", stage="PAPER_ENTRY", fresh_pair=True,
               reason=options["opening_block_reason"], scanner_reason=options["scanner_opening_block_reason"],
               observation_only=True, allow_new_openings=False)
    broker.on_quote(quote, scanner_receipt=row, **options)
    duplicate = {}
    broker.on_quote(quote, scanner_receipt=duplicate, **options)
    assert duplicate["decision_state"] == "NO_NEW_DECISION" and "decision_key" not in duplicate
    scanner._link_scanner_gates(store, [row])
    counts = scanner_turns([row], plan)[family]
    assert counts == {"DECISIONS": 1, "OBSERVATION_ONLY": 1, "OBSERVED_BUY": 1}
    assert row["action"] == "HOLD" and row["observed_action"] == "BUY"
    with store.connect() as db:
        features = json.loads(db.execute("SELECT features_json FROM paper_decisions").fetchone()[0])
        assert not db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0]
        assert not db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]
    assert features["entry_gate_trace"]["first_veto"] == row["first_veto"] == "COLD_DISCOVERY_NO_SIGNAL_BUDGET"
    if family in {"BONOS", "OBLIGACIONES", "LETRAS", "OPCIONES"}:
        assert row["strategy_id"] == "TEST_NATIVE"


def test_real_paper_ledger_link_requires_exact_gate_and_physical_simulated_fill(tmp_path, synthetic_policy):
    store, broker, terms = _setup(tmp_path, symbol="ALUA", family="ACCIONES")
    key = ("ALUA", "ACCIONES", "BYMA", "ARS", "A-24HS")
    request = (key[0], key[1], key[4])
    for minute, price in enumerate(PRICES):
        quote = _quote(*key[:2], terms, price, minute)
        store.add_quote(quote)
        row = dict(identity=key, request=request, priority="HOT", stage="PAPER_ENTRY", fresh_pair=True,
                   allow_new_openings=True, reason="PAPER_BROKER_CALLED", quote_at=quote.observed_at)
        broker.on_quote(quote, scanner_receipt=row)
    mismatch = dict(row, identity=(*key[:4], "INMEDIATA"))
    scanner._link_scanner_gates(store, [row, mismatch])
    counts = scanner_turns([row], {"opening_identities": [request]})[key[1]]
    assert counts == {"ENTRY_EVALUATION": 1, "DECISIONS": 1, "NATIVE_BUY": 1, "GATES": 1, "BUY_SIMULATED": 1}
    assert row["gate_result"] == "OPENED_SIMULATED" and row["fill_id"] and row["filled_at"]
    assert mismatch["gate_result"] == "NO_VERIFICADO" and "fill_id" not in mismatch


def test_unstarted_outcomes_do_not_advance_the_cursor_or_claim_evaluation():
    keys = _keys(("ETFS",))
    exact = {(k[0], k[1], k[4]): k for k in keys}
    plan = {"iol_read_rotation": scanner_rotation({}, GEN)}
    dispatch = Dispatch(tuple(exact), {r: {"identity": k, "priority": "WARM"} for r, k in exact.items()}, plan, GEN)
    dispatch.record(next(iter(exact)), AT, "BEFORE_REST", DEFERRED)
    dispatch.abort_reason = "IOL_HTTP_401"
    outcomes = dispatch.finish(AT)
    assert scanner_turns(outcomes, plan)["ETFS"] == {"DEFERRED": 1, "NOT_DISPATCHED": 1}
    assert [row["first_veto"] for row in outcomes] == [DEFERRED, "IOL_HTTP_401"]
    assert not scanner_rotation({"active_plan": plan, "paper_family_scan": {"outcomes": outcomes}}, GEN)["lanes"]


def test_gate_block_is_recorded_for_the_exact_buy_without_claiming_a_fill(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "blocked.db")
    broker = PaperBroker(store)
    key = _keys(("ACCIONES",))[0]
    request = key[0], key[1], key[4]
    quote = Quote(*request, *(Decimal("100") for _ in range(5)), AT.isoformat(), currency="ARS", market="BYMA")
    monkeypatch.setattr(broker, "decide", lambda _q: ("BUY", Decimal("0.8"), "fixture", {"performance_lineage": {}}))
    monkeypatch.setattr(broker, "_candidate_economics", lambda *_args: {"passed": False, "reason_code": "TEST_GATE"})
    monkeypatch.setattr(broker, "economics_mode", "BINDING")
    row = dict(identity=key, request=request, priority="HOT", stage="PAPER_ENTRY", fresh_pair=True,
               allow_new_openings=True, reason="PAPER_BROKER_CALLED", quote_at=quote.observed_at)
    broker.on_quote(quote, scanner_receipt=row)
    scanner._link_scanner_gates(store, [row])
    counts = scanner_turns([row], {"opening_identities": [request]})[key[1]]
    assert counts == {"ENTRY_EVALUATION": 1, "DECISIONS": 1, "NATIVE_BUY": 1, "GATES": 1}
    assert row["gate_result"] == "BLOCKED" and row["first_veto"] == "TEST_GATE"
    assert "fill_id" not in row

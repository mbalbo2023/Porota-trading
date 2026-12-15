"""Opening owner snapshots and scanner outcomes must reconcile before reusing service."""
from collections import Counter
from datetime import timedelta
import json
import sqlite3

import pytest

from rc6_dynamic_universe.iol_capacity import cycle_evidence, paper_capacity, read_cycles, safe_iol_capacity
from rc6_dynamic_universe.iol_coverage import scanner_turns
from rc6_dynamic_universe.iol_dispatch import DEFERRED, Dispatch
from rc6_iol_market_gateway import exit_scope_digest, exit_wire_demand
from tests.test_rc6_iol_migration_offhost import AT, GGAL


def window(*, fault=None, counts=(1, 1, 2), capacity=120, served=4, partial=True,
           session_sample=False, database=":memory:"):
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at, finished_at, detail)")
        for i, count in enumerate(counts):
            at = (AT - timedelta(seconds=30 * (2-i))).isoformat()
            generation = "a" * 64
            opened = [(f"B{n}", "BONOS", "BYMA", "ARS", "A-24HS") for n in range(count)]
            scope = exit_scope_digest(opened)
            cold = exit_wire_demand(count)
            protected = count * 13  # one cold asset plus 12 books per position
            limit = (capacity - protected - 21) // 6
            budget = dict(calls_per_minute=capacity, scanner_calls_per_instrument=3, batches_per_minute=2,
                          scanner_batch_limit=limit, planned_collector_calls=20,
                          exit_scope_sha256=scope, uncached_exit_calls=cold, planned_exit_calls=protected)
            wire = dict(rate_mode="AUTO", rate_reason="INITIAL_PROFILE", rate_changes_total=0,
                        cooldown_seconds=0, capacity_per_minute=capacity, initial_calls_per_minute=capacity,
                        reserved_auth=1, collector_slots_per_minute=20,
                        available_scanner=limit*3, available_non_exit=limit*3 + 20)
            before = dict(provider="IOL_REST", session_generation=generation, authenticated=True,
                          trade_stream_state="SUBSCRIBED", catalog_scope_state="CURRENT",
                          planned_exit_calls_per_minute=cold, rate_limited_attempts=0,
                          exit_wire_plan=dict(scope_sha256=scope, position_count=count,
                                              uncached_calls=cold, protected_calls=protected),
                          wire_attempts=30*i, wire_budget=wire)
            if session_sample:
                active = (("GGAL", "GD30", "GD38", "AAPL", "BYMA", "SUPV"), ("TXAR", "SPCX", "GD30"), ("TXAR",))[i]
                served = len(active)
                families = dict(GD30="BONOS", GD38="BONOS", AAPL="CEDEARS", SPCX="CEDEARS")
                keys = [(sym, families.get(sym, "ACCIONES"), *GGAL[2:]) for sym in active]
                keys.extend((f"D{n}", *GGAL[1:]) for n in range(15 if i == 0 else 0))
            else:
                keys = [(f"A{n}", *GGAL[1:]) for n in range(served + (2 if partial and i == 1 else 0))]
            after = dict(before, wire_attempts=30*i + served*3)
            complete = served == len(keys)
            scopes = {(k[0], k[1], k[4]): dict(identity=k, priority="WARM") for k in keys}
            dispatch = Dispatch(scopes, scopes, {}, generation)
            pairs = []
            for n, request in enumerate(scopes):
                if n < served:
                    dispatch.record(request, at, "PAPER_ENTRY", "PAPER_BROKER_CALLED", read_started=True,
                                    trade_at=at, book_at=at, quote_at=at, fresh_pair=True, allow_new_openings=True)
                    if keys[n][1] != "BONOS":
                        pairs.append([keys[n], at, at, at, generation])
                else:
                    dispatch.record(request, at, "BEFORE_REST", DEFERRED)
            outcomes = dispatch.finish(at)
            scanner_turns(outcomes, {})
            started = dict(Counter(k[1] for k in keys[:served]))
            scan = dict(source_sha="e"*40, source_tree="f"*40, complete=complete,
                        hold_reason=None if complete else DEFERRED, interrupted_before_dispatch=0,
                        selected=dict(Counter(k[1] for k in keys)), reads_started=started,
                        fresh_pairs=started, outcomes=outcomes)
            if i == 1 and fault:
                fault(before, after, scan, pairs)
            receipt = cycle_evidence(after, pairs, budget, complete=complete, owner_before=before, scan=scan)
            detail = dict(iol_capacity_cycle=receipt, iol_wire_budget=wire, paper_family_scan=scan,
                          active_plan=dict(iol_rest_budget=budget, iol_dispatch_limit=len(keys)))
            db.execute("INSERT INTO universe_cycle_metrics(started_at, finished_at, detail) VALUES(?,?,?)",
                       (at, at, "plan=" + json.dumps(detail, sort_keys=True)))
        cycles = read_cycles(db)
    return cycles, before | {"wire_attempts": 100}


def test_session_299_mixed_6_of_21_then_3_of_3_then_1_of_1_no_bond_or_deferred_credit(tmp_path, monkeypatch):
    from rc6_trader_dashboard.capacity import _three_cycles
    from rc6_trader_dashboard.datasets import capacity_observation
    from rc6_trader_dashboard.projection import Projection, Store

    path = tmp_path / "session.db"
    monkeypatch.setenv("POROTA_BUILD_SHA", "e"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "f"*40)
    cycles, owner = window(session_sample=True, counts=(1, 1, 1), capacity=319, database=path)
    result = paper_capacity(cycles, owner, cycles[-1]["budget"], as_of=AT)
    assert result["safe_limit"] == 1
    measurement = capacity_observation(result, AT.isoformat(), AT)
    assert measurement["completed_cycles"] == 2 and measurement["serviced_cycles"] == 3
    assert measurement["deferred_before_rest"] == 15
    assert measurement["distinct_pairs_per_cycle"] == "4 / 2 / 1"
    assert {key[0] for key in result["measured_identities"]} == {"GGAL", "AAPL", "BYMA", "SUPV", "TXAR", "SPCX"}
    with Store(path, now=AT) as store:
        html = _three_cycles(Projection(store))
    assert "lote parcial · 15 postergadas antes de REST · consumo 6/21" in html
    assert "consumo 3/3" in html and "consumo 1/1" in html
    with sqlite3.connect(path) as db:
        db.execute("""UPDATE universe_cycle_metrics SET detail=replace(detail, 'BEFORE_REST', 'QUOTE_READ') WHERE id=1""")
        assert safe_iol_capacity(read_cycles(db), as_of=AT)["safe_limit"] == 0
    with Store(path, now=AT) as store:
        assert "consumo 6/21" not in _three_cycles(Projection(store))


def test_serviced_pairs_survive_verified_exit_rotation_and_a_deferred_tail():
    cycles, owner = window()
    budget = cycles[-1]["budget"]
    result = paper_capacity(cycles, owner, budget, as_of=AT)
    assert result["safe_limit"] == 3
    assert result["completed_cycles"] == 2 and cycles[1]["complete"] is False
    observation = result["observation"]
    assert observation["distinct_pairs_per_cycle"] == [4, 4, 4]
    assert observation["safety_reserved"] == 1
    assert observation["exit_scope_changes"] == 1 and observation["protected_uncached_exit_calls"] == 48
    assert observation["deferred_before_rest"] == 2 and observation["serviced_cycles"] == 3
    assert result["real_orders_sent"] == 0 and result["production_limit_modified"] is False
    assert paper_capacity(cycles, owner, cycles[0]["budget"], as_of=AT)["safe_limit"] == 0
    owner["wire_budget"]["available_scanner"] = 3
    assert paper_capacity(cycles, owner, budget, as_of=AT)["safe_limit"] == 1
    owner["wire_budget"]["available_scanner"] = 2
    assert paper_capacity(cycles, owner, budget, as_of=AT)["safe_limit"] == 0


def test_partial_without_portfolio_change_never_credits_unstarted_work():
    cycles, _ = window(counts=(1, 1, 1), served=2)
    assert safe_iol_capacity(cycles, as_of=AT)["safe_limit"] == 1
    cycles[1]["funded_dispatch"]["deferred"] = 0
    assert safe_iol_capacity(cycles, as_of=AT)["safe_limit"] == 0


def test_scope_change_cannot_transfer_a_cached_exit_lease():
    # Six starts fit the warm minute. No fresh slot survives the cold reserve.
    cycles, _ = window(counts=(1, 1, 4), partial=False)
    result = safe_iol_capacity(cycles, as_of=AT)
    assert result["reason_codes"] == ["IOL_CAPACITY_NO_SCANNER_SLOT"]
    assert result["observation"]["protected_uncached_exit_calls"] == 96
    assert result["safe_limit"] == 0


@pytest.mark.parametrize("fault", [
    lambda a, b, s, p: a["exit_wire_plan"].update(scope_sha256="0"*64),
    lambda a, b, s, p: a.update(catalog_scope_state="UNKNOWN"),
    lambda a, b, s, p: a.update(session_generation="1"*64),
    lambda a, b, s, p: a["wire_budget"].update(available_scanner=17),
    lambda a, b, s, p: b.update(rate_limited_attempts=1),
    lambda a, b, s, p: b.update(wire_attempts=41),
    lambda a, b, s, p: b.update(authenticated=False),
    lambda a, b, s, p: s.update(source_tree="0"*40),
    lambda a, b, s, p: s.update(hold_reason="IOL_HTTP_401"),
    lambda a, b, s, p: s.update(interrupted_before_dispatch=1),
    lambda a, b, s, p: s["outcomes"][-1].update(priority="OPENED_CRITICAL"),
    lambda a, b, s, p: s["outcomes"][-1].update(read_started=True),
    lambda a, b, s, p: s["outcomes"][-1].update(fresh_pair=True),
    lambda a, b, s, p: s["outcomes"][-1].update(stage="NOT_DISPATCHED"),
    lambda a, b, s, p: s["outcomes"][-1].update(reason="HTTP_BLOCKED"),
    lambda a, b, s, p: s["outcomes"][0].update(quote_at=AT.isoformat()),
    lambda a, b, s, p: s.update(fresh_pairs={"ACCIONES":6}),
    lambda a, b, s, p: p.clear(),
])
def test_a_deferred_tail_requires_all_dispatch_and_owner_proofs(fault):
    cycles, _ = window(fault=fault)
    assert safe_iol_capacity(cycles, as_of=AT)["safe_limit"] == 0

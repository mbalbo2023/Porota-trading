"""RC6 #297 · distinguish the IOL plan, the current dispatch and actual wire demand."""
from datetime import timedelta
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as observer
from rc6_dynamic_universe import iol_capacity
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_market_gateway import ROLE_ENDPOINTS, scanner_exit_budget
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register


@pytest.mark.parametrize("room", [0, 9, 54])
def test_iol_readiness_uses_the_planned_window_and_reservations_independent_of_ppi(
        tmp_path, monkeypatch, room):
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    monkeypatch.setattr(observer, "INTERVAL", 60)
    monkeypatch.setattr(observer, "PPI_CALL_BUDGET_SECONDS", 99)
    keys = [(f"TEST{i:04}", *GGAL[1:]) for i in range(500)]
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: keys)
    store = observer.PaperStore(str(tmp_path / "readiness.sqlite"))
    observer._support_schema(store)
    positions_read = []
    monkeypatch.setattr(store, "open_positions", lambda: positions_read.append(True) or [])
    metrics = dict(provider="IOL_REST", session_generation="a"*64, authenticated=True,
                   trade_stream_state="SUBSCRIBED", catalog_scope_state="CURRENT",
                   trade_coverage=dict(continuous_subscribed=100),
                   wire_budget=dict(rate_mode="AUTO", capacity_per_minute=61, reserved_exit=2,
                                    reserved_auth=1, collector_slots_per_minute=4,
                                    min_interval_seconds=60/61, available_scanner=room))
    rows = [dict(identity=key, state="TRADE_OBSERVED", trade_at=AT.isoformat(), received_at=AT.isoformat())
            for key in keys[:20]]
    focus, selected, _, _, _, report = observer._runtime_readiness(store, iol_metrics=metrics, iol_trades=rows)
    plan = report["active_plan"]
    assert len(positions_read) == 1
    active, full = plan["active_budget"], plan["full_catalog_budget"]
    assert plan["iol_rest_budget"]["scanner_batch_limit"] == 9  # (61 - 2 - 1 - 4) // (3 * 2)
    assert len(selected) == plan["iol_dispatch_limit"] == min(room // 3, 9)
    assert report["estimated_cycle_seconds"] == round(active["cycle_seconds"], 2)
    assert report["estimated_samples_per_window"] == active["estimated_samples_per_window"]
    assert report["rotation_pool"] == full["active_observable_requested"]
    assert report["rotation_slots"] == full["slots"]
    assert report["rotation_turns"] == full["full_cycle_turns"]
    assert report["rotation_estimated_samples_per_window"] == full["estimated_samples_per_window"]
    assert report["rotation_feasible"] is False and not focus["allow_new_openings"]
    assert report["feasible"] == plan["feasible"] and report["focus_count"] <= len(selected)
    with store.connect() as db:
        receipts = db.execute("SELECT detail FROM api_health WHERE component IN "
                              "('PAPER_SIGNAL_ROTATION','PAPER_SIGNAL_SAMPLING')").fetchall()
        assert len(receipts) == 2
        for detail, in receipts:
            assert len(detail) < 1000
            saved = json.loads(detail[detail.index("{"):])
            assert saved == {k:v for k,v in report.items() if k != "active_plan"}
            assert saved["dispatch_interval_seconds"] == 30 and saved["dispatch_limit"] == len(selected)
            assert saved["rotation_basis"] == "IOL_REST_PLAN"
            assert (saved["planned_exit_calls"], saved["planned_auth_calls"], saved["planned_collector_calls"]) == (2, 1, 4)


def test_gateway_auto_does_not_report_unfunded_demand_with_matching_exit_cache(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=25) as (gateway, client, transport, advance):
        register(client, "scanner")
        register(client, "exit_reader")
        other = ("BMA", *GGAL[1:])
        gateway.refresh_scope({"scanner": (GGAL, other), "exit_reader": (GGAL,)}, opened=(GGAL,))
        clock = gateway._rest.governor
        clock.adaptive = True
        gateway._rest.authenticate()
        advance(3)
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        native = iol_trade_stream_key(other)
        def trades():
            return [(native, {"transport_key": list(native), "trade_at": transport.now.isoformat(),
                              "received_at": transport.now.isoformat(), "scalping_span": True})]
        gateway.trade_stream = SimpleNamespace(state="SUBSCRIBED", recent_trades=trades)
        positions = [dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), GGAL))]
        warm = client.owner_status()
        assert warm["planned_exit_calls_per_minute"] == 24
        assert scanner_exit_budget(positions, warm)[0] == 13
        for forged in ({"position_count": True}, {"uncached_calls": 24.0},
                       {"protected_calls": 12}, {"scope_sha256": "f"*64}):
            invalid = {**warm, "exit_wire_plan": {**warm["exit_wire_plan"], **forged}}
            assert scanner_exit_budget(positions, invalid) == (24, None)
        assert warm["wire_budget"]["available_non_exit"] >= 3
        before = len(transport.calls)
        assert client.recent_trades(limit=1)[0]["identity"] == list(other)
        assert clock._unfunded_reads == 0
        assert client.owner_status()["wire_budget"]["reserved_exit"] == warm["wire_budget"]["reserved_exit"]
        advance(121)
        transport.now += timedelta(seconds=121)
        assert scanner_exit_budget(positions, client.owner_status())[0] == 24
        client.recent_trades(limit=1)
        client.recent_trades(limit=1)
        assert clock._unfunded_reads == len(ROLE_ENDPOINTS["scanner"])
        assert len(transport.calls) == before


def test_three_cycles_show_actual_dispatch_limit_separately_from_nominal_funding(tmp_path, monkeypatch):
    from rc6_trader_dashboard.capacity import _three_cycles
    from rc6_trader_dashboard.projection import Store, Projection
    monkeypatch.setenv("POROTA_BUILD_SHA", "c"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "d"*40)
    path = tmp_path / "cycles.db"
    with sqlite3.connect(path) as c:
        c.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at, finished_at, detail)")
        for step in range(3, 0, -1):
            a = AT - timedelta(seconds=step * 20)
            budget = dict(scanner_batch_limit=9, planned_exit_calls=2, planned_auth_calls=1,
                          planned_collector_calls=4, calls_per_minute=61, batches_per_minute=2,
                          scanner_calls_per_instrument=3)
            cap = dict(schema=iol_capacity.SCHEMA, provider="IOL_REST", generation="a"*64,
                       complete=True, authenticated=True, subscribed=True, budget=budget)
            payload = dict(active_plan={"iol_dispatch_limit": 2, "iol_rest_budget": budget},
                           iol_capacity_cycle=cap, paper_family_scan={
                               "source_sha":"c"*40, "source_tree":"d"*40, "complete":True,
                               "outcomes":[dict(request=["GGAL","ACCIONES","A-24HS"], read_started=True,
                                                fresh_pair=True, scanner_turn="ENTRY_EVALUATION")],
                               "selected":{"ACCIONES":1}, "reads_started":{"ACCIONES":1}, "fresh_pairs":{"ACCIONES":1}})
            c.execute("INSERT INTO universe_cycle_metrics(started_at,finished_at,detail) VALUES(?,?,?)",
                      (a.isoformat(),(a+timedelta(seconds=5)).isoformat(),json.dumps(payload)))
    with Store(path, now=AT) as db:
        html = _three_cycles(Projection(db))
        assert html.count("consumo 1/2") == 3 and html.count("techo por lote 9") == 3
        assert html.count("EXIT 2") == 3
    with sqlite3.connect(path) as c:
        c.execute("UPDATE universe_cycle_metrics SET detail=json_set(detail,'$.active_plan.iol_dispatch_limit',0) WHERE id=3")
    with Store(path, now=AT) as db:
        assert "consumo 1/" not in _three_cycles(Projection(db))
    with sqlite3.connect(path) as c:
        # Even agreeing copies cannot fund 54 scanner calls with only 53 left.
        c.execute("""UPDATE universe_cycle_metrics SET detail=json_set(detail,
                     '$.active_plan.iol_dispatch_limit',2,
                     '$.active_plan.iol_rest_budget.planned_exit_calls',3,
                     '$.iol_capacity_cycle.budget.planned_exit_calls',3) WHERE id=3""")
    with Store(path, now=AT) as db:
        assert "consumo 1/" not in _three_cycles(Projection(db))

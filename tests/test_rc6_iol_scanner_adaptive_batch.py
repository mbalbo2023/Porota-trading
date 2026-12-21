from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as observer
from be_paper_engine import PaperStore
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import iol_trade_stream_key
from rc6_iol_market_gateway import PREPARE_TRADES_LIMIT, RECENT_SCANNER_LIMIT, exit_scope_digest
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register


def test_live_scanner_ranking_respects_ipc_bytes_and_can_return_more_than_25(tmp_path, tmp_path_factory):
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        keys = [(f"{'X'*34}{n:06}", "OBLIGACIONES", "BYMA", "ARS", "INMEDIATA")
                for n in range(RECENT_SCANNER_LIMIT)]
        native = AT.replace(microsecond=123456) - timedelta(seconds=1)
        rows = [(iol_trade_stream_key(key), {"transport_key": list(iol_trade_stream_key(key)),
                "trade_at": native.isoformat(), "received_at": native.isoformat(),
                "quote_at": native.isoformat(), "quote_received_at": native.isoformat(),
                "spread_bps": 10.123456789012345}) for key in keys]
        server.trade_stream = SimpleNamespace(state="SUBSCRIBED", sync_catalog=lambda _: None, retire=lambda _: None,
                                              recent_trades=lambda: tuple(rows))
        server.refresh_scope({"scanner": keys, "exit_reader": ()})
        register(client, "scanner")
        calls = len(transport.calls)
        response = client.recent_trades(limit=RECENT_SCANNER_LIMIT)
        assert PREPARE_TRADES_LIMIT < len(response) < len(rows)
        assert len(set(tuple(row["identity"]) for row in response)) == len(response)
        assert all(len(row["identity"][0]) == 40 for row in response)
        assert len(transport.calls) == calls
        with pytest.raises(IOLRestError):
            client.recent_trades(limit=RECENT_SCANNER_LIMIT + 1)
        with pytest.raises(IOLRestError):
            client.prepare_trades(keys[:PREPARE_TRADES_LIMIT + 1])


@pytest.mark.parametrize("scenario", ["measured", "slow_rest", "slow_local", "few_events", "rolling_room", "fixed"])
def test_dispatch_uses_fresh_demand_effective_reservations_and_service_window(tmp_path, monkeypatch, scenario):
    store = PaperStore(tmp_path / "paper.db")
    keys = [(f"TEST{n:03}", *GGAL[1:]) for n in range(180)]
    positions = [dict(zip(("symbol", "asset_class", "market", "currency", "settlement"), key)) for key in keys[:4]]
    monkeypatch.setattr(store, "open_positions", lambda: positions)
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: keys)
    monkeypatch.setattr(observer, "ACTIVE_SYMBOL_LIMIT", 20)
    monkeypatch.setattr(observer, "INTERVAL", 60)
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    generation = "b" * 64
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
        if scenario == "slow_local":
            prior = {"iol_scan_timings_ms": {"measured_at": AT.isoformat(), "generation": generation,
                     "readiness": 1000, "stages": {"dispatched_key_ms": {"p95": 2400}}}}
            db.execute("INSERT INTO universe_cycle_metrics VALUES(1,0,?)", (json.dumps(prior),))
    metrics = {"authenticated": True, "session_generation": generation, "provider": "IOL_REST",
        "trade_stream_state": "SUBSCRIBED", "catalog_scope_state": "CURRENT",
        "planned_exit_calls_per_minute": 96, "exit_wire_plan": {"uncached_calls": 96, "position_count": 4,
          "protected_calls": 54, "scope_sha256": exit_scope_digest(keys[:4])},
        "trade_coverage": {"continuous_subscribed": 550},
        "wire_usage": {"latency_sample_count": 165, "latency_ms_p95": 1600 if scenario == "slow_rest" else 166.72},
        "wire_budget": {"rate_mode": "FIXED" if scenario == "fixed" else "AUTO", "capacity_per_minute": 546,
          "reserved_auth": 1, "collector_slots_per_minute": 20, "min_interval_seconds": 60/546,
          "available_scanner": 21 if scenario == "rolling_room" else 341}}
    ranked = keys[40:42] if scenario == "few_events" else keys[40:130]
    rows = [{"identity": key, "state": "TRADE_OBSERVED", "trade_at": AT.isoformat(),
             "received_at": AT.isoformat(), "quote_at": AT.isoformat(), "spread_bps": 8}
            for key in ranked]
    stale = (AT - timedelta(seconds=121)).isoformat()
    rows.append({"identity": keys[-1], "state": "TRADE_OBSERVED", "trade_at": stale,
                 "received_at": AT.isoformat()})
    confirmed = {ranked[0]: (AT, AT)}
    selected, _, _, _, plan = observer._cycle_plan(store, iol=True, iol_metrics=metrics,
                                                  iol_trades=rows, iol_confirmed=confirmed)
    budget = plan["iol_rest_budget"]
    assert budget["planned_exit_calls"] == 54
    assert len(selected) <= plan["iol_dispatch_limit"] <= budget["scanner_batch_limit"]
    assert selected[:4] == tuple((key[0], key[1], key[4]) for key in keys[:4])
    assert budget["scanner_batch_limit"] * 3 * 2 + 54 + 1 + 20 <= 546
    if scenario == "fixed":
        assert len(selected) == 20 and "iol_adaptive_batch" not in plan
        return
    rule = plan["iol_adaptive_batch"]
    assert rule["fresh_candidates"] == len(ranked) - 1
    if scenario == "measured":
        assert 25 < len(selected) <= 30 / (3 * .16672)
    elif scenario == "slow_rest":
        assert len(selected) == 6
    elif scenario == "slow_local":
        assert len(selected) == 12
    elif scenario == "few_events":
        assert len(selected) == 6 and plan["iol_dispatch_limit"] == 6
        assert sum(row["priority"] == "DISCOVERY" for row in plan["read_scopes"]) == 1
    else:
        assert len(selected) == 7
    hot = {tuple(row["identity"]) for row in plan["read_scopes"] if row["priority"] == "HOT"}
    assert hot and hot <= set(ranked[1:])
    probes = [row for row in plan["read_scopes"] if row["priority"] == "DISCOVERY"]
    reserved = int(scenario in {"slow_rest", "slow_local"})
    assert len(plan["cold"]) == rule["reserved_discovery"] == reserved
    assert len(probes) == (1 if scenario == "few_events" else reserved)
    if reserved:
        assert selected[4] == plan["cold"][0] == probes[0]["request"]
        assert selected[4] not in plan["opening_identities"]
        assert probes[0]["identity"] in ranked[1:]
    assert len(hot) == min(len(ranked)-1, len(selected)-4-reserved)


def test_warm_basket_survives_service_jitter_with_the_same_funded_capacity(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.sqlite")
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
    keys = [(f"TEST{n:03}", *GGAL[1:]) for n in range(320)]
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *args, **kwargs: keys)
    monkeypatch.setattr(observer, "INTERVAL", 30)
    monkeypatch.setattr(observer, "perf_counter", lambda: 0)
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    metrics = {"wire_budget": {"rate_mode": "AUTO", "capacity_per_minute": 120,
                              "available_scanner": 100, "min_interval_seconds": .5},
               "wire_usage": {"latency_sample_count": 10, "latency_ms_p95": 520}}

    _, _, _, cursor, first = observer._cycle_plan(store, iol=True, iol_metrics=metrics)
    with store.connect() as db:
        db.execute("INSERT INTO universe_cycle_metrics VALUES(1,?,?)",
                   (cursor, json.dumps({"active_plan": first})))
    metrics["wire_usage"]["latency_ms_p95"] = 525
    monkeypatch.setattr(observer, "now_iso", lambda: (AT + timedelta(seconds=30)).isoformat())
    _, _, _, _, second = observer._cycle_plan(store, iol=True, iol_metrics=metrics)

    assert second["warm_slots"] == first["warm_slots"] > 0
    assert first["active_budget"]["cycle_seconds"] < second["active_budget"]["cycle_seconds"]
    assert len(first["warm"]) == len(second["warm"])
    assert second["basket_reused"]
    assert second["started_at"] == first["started_at"]
    assert second["opening_identities"] == first["opening_identities"]


def test_warm_resize_preserves_only_the_funded_exact_scope_until_expiry():
    from rc6_performance.scanner import sampling_plan

    keys = [(f"NEW{i}", "ACCIONES", "A-24HS") for i in range(300)]

    def plan(previous=None, *, seconds=50, limit=8, at=AT, scope="exact", catalog=keys):
        return sampling_plan(catalog, [], [], cycle_seconds=seconds, limit=limit,
            required_samples=6, window_seconds=5400, now=at, continuity_scope=scope,
            previous=json.loads(json.dumps(previous)))[3]

    first = plan()
    smaller = plan(first, seconds=50.1, at=AT + timedelta(seconds=30))
    assert len(first["warm"]) == 126 and len(smaller["warm"]) == 119
    assert first["warm"][:119] == smaller["warm"] and smaller["warm_retained"] == 119
    expanded = plan(smaller, limit=10, catalog=keys[1:], at=AT + timedelta(seconds=60))
    assert expanded["warm_retained"] == 118 and expanded["warm"][:118] == smaller["warm"][1:]
    assert len(set(expanded["warm"])) == 162 and keys[0] not in expanded["warm"]
    assert first["started_at"] == expanded["started_at"] and expanded["active_budget"]["status"] == "FEASIBLE"
    assert not plan(expanded, scope="changed", at=AT + timedelta(seconds=90))["basket_reused"]
    assert not plan(expanded, at=AT + timedelta(seconds=5400))["basket_reused"]
    empty = plan(first, limit=0, at=AT + timedelta(seconds=10))
    assert not empty["warm"] and not empty["opening_identities"]


def test_elastic_ack_and_real_discovery_start_control_cadence_and_checkpoint(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.db")
    with store.connect() as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,cursor_after,detail)")
    keys = [(f"OBS{i:04}", *GGAL[1:]) for i in range(1000)]
    monkeypatch.setattr(observer.financial_catalog, "iol_spot_catalog", lambda *a, **kw: keys)
    monkeypatch.setattr(observer, "now_iso", lambda: AT.isoformat())
    monkeypatch.setattr(observer, "INTERVAL", 60)
    metrics = {"session_generation": "f"*64, "trade_coverage": {"continuous_subscribed": 0, "live_subscribed": 500},
               "wire_budget": {"rate_mode": "AUTO", "capacity_per_minute": 60, "available_scanner": 30}}
    events = [{"identity": k, "state": "TRADE_OBSERVED", "trade_at": AT, "received_at": AT} for k in keys[-30:]]
    symbols, _, before, after, plan = observer._cycle_plan(store, iol=True, iol_metrics=metrics, iol_trades=events)
    assert plan["cadence_seconds"] == 30 and before == after == 0
    assert len(symbols) == plan["iol_dispatch_limit"] and len(symbols) >= 2
    cold, = plan["cold"]
    assert symbols[0] == cold and cold[0] == keys[-30][0] and cold not in plan["opening_identities"]
    row = dict(request=cold, read_started=True, priority="DISCOVERY")
    for hold in [[], [dict(row, read_started=False)], [dict(row, request=symbols[-1])],
                 [dict(row, priority="OPENED_CRITICAL")]]:
        assert observer._confirmed_discovery_cursor(plan, hold, before) == before
    assert observer._confirmed_discovery_cursor(plan, [row], before) == 971
    assert plan["iol_adaptive_batch"]["discovery_started"] is True


@pytest.mark.parametrize("priority", ["WARM", "HOT", "STRATEGY_HOT"])
def test_observation_label_distinguishes_fresh_unfunded_signal_from_cold(priority):
    request = (GGAL[0], GGAL[1], GGAL[4])
    plan = dict(opening_identities=[], iol_signal_observation=[request],
                read_scopes=[dict(request=request, priority=priority)])
    options = observer._scanner_quote_entry_options(request, focus={"matched": []},
        feasibility={"feasible": True, "active_plan": plan}, confirmed_pair=True, cedear_window=(True, ""))
    assert options["observation_only"] and not options["allow_new_openings"]
    assert options["scanner_opening_block_reason"] == "OBSERVATION_NO_SIGNAL_BUDGET"


def test_gateway_hints_respect_sector_ambiguity_expiry_and_leave_exit_untouched(tmp_path, monkeypatch):
    import es_policy_context_rc6 as policy
    from bv_paper_runtime import _iol_gateway_scopes
    from rc6_iol_market_gateway import SCANNER_ASSET_TTL_SECONDS
    from rc6_sector_coverage import StreamCandidateHints
    from tests.test_rc6_sector_coverage_dashboard import seed

    store = PaperStore(str(seed(tmp_path, monkeypatch)))
    hints = StreamCandidateHints()
    now = AT.replace(year=2026, month=12, day=14)
    original = policy._explicit_sector_map
    calls = []
    def sector(*a, **kw):
        calls.append(kw["at"])
        return original(*a, **kw)
    monkeypatch.setattr(policy, "_explicit_sector_map", sector)
    scan, _, _, _ = _iol_gateway_scopes(store, now=now, hints=hints)
    assert hints.candidates == {("MERV", "ETFS", "BYMA", "ARS", term) for term in ("A-24HS", "INMEDIATA")}
    assert hints.candidates < scan["scanner"]
    assert scan["scanner"] == scan["exit_reader"]
    assert not any(k[0].startswith("X00") for k in hints.candidates)
    _iol_gateway_scopes(store, now=now + timedelta(seconds=1), hints=hints)
    assert calls == [now]
    _iol_gateway_scopes(store, now=now + timedelta(seconds=SCANNER_ASSET_TTL_SECONDS), hints=hints)
    assert len(calls) == 2
    etf = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    other = (etf[0], "CEDEARS", *etf[2:])
    catalog = {etf: {}, other: {}}
    hints.refresh(store, catalog, frozenset(catalog), now)
    assert not hints.candidates
    monkeypatch.setattr(policy, "_explicit_sector_map", lambda *a, **kw: (_ for _ in ()).throw(ValueError()))
    assert _iol_gateway_scopes(store, now=now, hints=hints)[0] == scan
    assert not hints.candidates


def test_gateway_family_turns_survive_missing_optional_sector_hints(tmp_path, tmp_path_factory):
    """A bounded scanner roster may not hide a family when advisory hints are empty."""
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory) as (server, client, transport, _):
        keys = [("AAA", *GGAL[1:]), ("BBB", *GGAL[1:]),
                ("ZZZ", "CEDEARS", *GGAL[2:])]
        rows = [(iol_trade_stream_key(key), {
            "transport_key": list(iol_trade_stream_key(key)),
            "trade_at": AT.isoformat(), "received_at": AT.isoformat()}) for key in keys]
        server.trade_stream = SimpleNamespace(state="SUBSCRIBED", sync_catalog=lambda _: None,
                                              retire=lambda _: None, recent_trades=lambda: tuple(rows))
        server.refresh_scope({"scanner": keys, "exit_reader": ()})
        register(client, "scanner")
        assert not server._live_candidates
        before = len(transport.calls)
        response = client.recent_trades(limit=2)
        assert [tuple(row["identity"]) for row in response] == [keys[0], keys[2]]
        server.refresh_scope(server.allowed, opened=(keys[1],))
        response = client.recent_trades(limit=3)
        assert [tuple(row["identity"]) for row in response] == [keys[1], keys[0], keys[2]]
        assert len(transport.calls) == before

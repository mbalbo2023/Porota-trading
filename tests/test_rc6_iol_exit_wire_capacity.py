"""Reproduce four positions, the shared collector and a half-minute scanner."""
from datetime import timedelta

from bf_production_paper_observer import _cycle_plan
from be_paper_engine import PaperStore
from rc6_dynamic_universe.iol_capacity import cycle_evidence, paper_capacity, safe_iol_capacity
from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads
from rc6_iol_market_gateway import scanner_exit_budget
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register


def test_physical_exit_reader_leases_release_only_backed_wire_capacity(tmp_path, tmp_path_factory, monkeypatch):
    import bf_production_paper_observer as scanner

    keys = [(symbol, *GGAL[1:]) for symbol in ("GGAL", "BMA", "PAMP", "YPFD", "ALUA", "TECO2", "CEPU", "LOMA")]
    fields = ("symbol", "asset_class", "market", "currency", "settlement")
    positions = [dict(zip(fields, key)) for key in keys[:4]]
    store = PaperStore(tmp_path / "four.sqlite")
    with store.connect() as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS universe_cycle_metrics(cursor_after, detail, id)")
    monkeypatch.setattr(store, "open_positions", lambda: positions)
    monkeypatch.setattr(scanner.financial_catalog, "iol_spot_catalog", lambda *args, **kwargs: keys)
    monkeypatch.setattr(scanner, "INTERVAL", 30)
    monkeypatch.setattr(scanner, "now_iso", lambda: AT.isoformat())

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=120, collector_slots=20) as fixture:
        server, client, transport, advance = fixture
        server.refresh_scope({"scanner": keys, "exit_reader": keys}, opened=keys[:4])
        register(client, "exit_reader")
        cold = client.owner_status()
        initial = _cycle_plan(store, iol=True, iol_metrics=cold)[-1]
        assert initial["iol_rest_budget"]["planned_exit_calls"] == 96
        assert initial["iol_rest_budget"]["scanner_batch_limit"] == 1
        assert initial["cadence_seconds"] == 60

        for key in keys[:4]:
            transport.symbol = key[0]
            client.market_read("asset", key, consumer="exit_reader", priority="EXIT_CRITICAL")
            client.market_read("depth", key, consumer="exit_reader", priority="EXIT_CRITICAL")
        warm = client.owner_status()
        assert scanner_exit_budget(positions, warm)[0] == 52  # 48 new books + 4 cold metadata calls
        plan = _cycle_plan(store, iol=True, iol_metrics=warm)[-1]
        budget = plan["iol_rest_budget"]
        assert plan["cadence_seconds"] == 30 and budget["scanner_batch_limit"] == 7
        assert budget["scanner_batch_limit"] * 3 * 2 + 52 + budget["planned_collector_calls"] + 1 <= 120
        assert scanner_exit_budget(positions[:-1] + [dict(zip(fields, keys[4]))], warm) == (96, None)
        assert warm["wire_budget"]["reserved_exit"] >= 8
        assert transport.calls.count("depth") == 4

        advance(121)
        expired = client.owner_status()
        assert scanner_exit_budget(positions, expired)[0] == 96
        assert _cycle_plan(store, iol=True, iol_metrics=expired)[-1]["iol_rest_budget"]["scanner_batch_limit"] == 1
        server.refresh_scope(server.allowed, opened=keys[1:5])
        assert scanner_exit_budget(positions, client.owner_status()) == (96, None)


def test_scanner_preserves_observed_cycle_in_hold_and_binds_capacity_to_exact_portfolio():
    metrics = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
               "session_generation": "d" * 64, "rate_limited_attempts": 0, "wire_attempts": 30}
    budget = {"calls_per_minute": 120, "scanner_calls_per_instrument": 3, "scanner_batch_limit": 7,
              "planned_exit_calls": 52, "batches_per_minute": 2, "planned_collector_calls": 20,
              "exit_scope_sha256": "a" * 64, "uncached_exit_calls": 96}
    cycles = []
    for step in range(3):
        at = AT + timedelta(seconds=30 * step)
        pairs = [[(symbol, *GGAL[1:]), at, at, at, "d" * 64] for symbol in ("GGAL", "BMA")]
        cycle = cycle_evidence({**metrics, "wire_attempts": 6 * step}, pairs,
                               {**budget, "planned_exit_calls": 52 + step}, complete=True)
        cycles.append({**cycle, "started_at": at, "finished_at": at})
    assert safe_iol_capacity(cycles, as_of=at)["safe_limit"] == 1
    assert paper_capacity(cycles, metrics, budget, as_of=at)["safe_limit"] == 1
    assert paper_capacity(cycles, metrics, {**budget, "exit_scope_sha256": "b" * 64}, as_of=at)["safe_limit"] == 0
    cycles[-1].update(complete=False, pairs=[], budget={**budget, "scanner_batch_limit": 0})
    hold = safe_iol_capacity(cycles, as_of=at)
    assert hold["safe_limit"] == 0 and hold["reason_codes"] == ["IOL_CAPACITY_NO_SCANNER_SLOT"]
    assert hold["observation"] == {"observed_at": at.isoformat(), "calls_per_minute": 120,
                                   "scanner_batch_limit": 0, "planned_exit_calls": 52,
                                   "planned_collector_calls": 20, "latest_pair_count": 0, "completed_cycles": 2}


def test_mature_ws_window_can_take_an_idle_focus_slot_while_exit_and_discovery_are_preserved():
    keys = [(symbol, *GGAL[1:]) for symbol in ("GGAL", "BMA", "PAMP", "YPFD")]
    requests = [(key[0], key[1], key[4]) for key in keys]
    exact = dict(zip(requests, keys))
    row = {"identity": keys[-1], "state": "TRADE_OBSERVED", "trade_at": AT, "received_at": AT,
           "scalping_span": True}
    plan = {"pinned": requests[:2], "cold": requests[2:3]}
    chosen = prioritize_ws_reads(requests[:3], plan, exact, requests[:1], [row], at=AT)
    assert chosen == (requests[0], requests[-1], requests[2])
    assert [scope["priority"] for scope in plan["read_scopes"]] == ["OPENED_CRITICAL", "WARM", "DISCOVERY"]


def test_receipt_publishes_effective_rate_and_measured_expirations_in_capacity_detail():
    from rc6_trader_dashboard.components import lookup
    from rc6_trader_dashboard.datasets import capacity_observation
    from rc6_trader_dashboard.view_common import CAPACITY_DETAIL

    metrics = {"provider": "IOL_REST", "authenticated": True, "session_generation": "b" * 64,
               "trade_stream_state": "SUBSCRIBED", "wire_budget": {"rate_mode": "AUTO",
               "rate_reason": "PENDING_WS_CONFIRMATIONS", "capacity_per_minute": 139,
               "initial_calls_per_minute": 120, "rate_changes_total": 2}}
    cycle = {**cycle_evidence(metrics, [], {}, complete=False), "started_at": AT, "finished_at": AT,
             "sampled_ws_events": {"expired_without_pair": 3, "mature_expired_without_pair": 1,
                                   "status": "CONTINUOUS", "scope_cycle": 12}}
    cut = safe_iol_capacity([cycle], as_of=AT)
    assert cut["safe_limit"] == 0
    row = {"scanner": capacity_observation(cut, AT.isoformat(), AT)}
    displayed = {field.key: lookup(row, field.key) for field in CAPACITY_DETAIL(row)}
    assert displayed["scanner.rate_mode"] == "Adaptativo"
    assert displayed["scanner.capacity_per_minute"] == 139
    assert displayed["scanner.events.expired_without_pair"] == 3
    assert displayed["scanner.events.mature_expired_without_pair"] == 1

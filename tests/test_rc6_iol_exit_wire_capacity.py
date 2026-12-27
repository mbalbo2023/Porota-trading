"""Reproduce four positions, the shared collector and a half-minute scanner."""
from datetime import timedelta
import json
import sqlite3

import pytest

from bf_production_paper_observer import _cycle_plan
from be_paper_engine import PaperStore
from rc6_dynamic_universe.iol_capacity import cycle_evidence, paper_capacity, read_cycles, safe_iol_capacity
from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads
from rc6_iol_market_gateway import scanner_exit_budget
from tests.test_rc6_iol_migration_offhost import AT, GGAL, open_fixture_iol_gateway, register


def test_equity_scanner_uses_current_funded_paper_priority_and_reverts_on_gateway_429(tmp_path, monkeypatch):
    import bf_production_paper_observer as scanner
    from cg_paper_workspace import artifact_root
    from rc6_iol_market_gateway import exit_scope_digest, exit_wire_demand
    from rc6_paper_evidence_files import EvidenceFiles
    from rc6_dynamic_universe.common import digest
    LIVE_SELECTION_FILE = "live-selection.json.gz"
    LIVE_SELECTION_SCHEMA = "rc6.live-selection.v1"
    from rc6_paper_selection_contract import (FILE, root, ledger_source_identity, operational_report, envelope)

    keys = [(f"TEST{i:02}", *GGAL[1:]) for i in range(12)]
    requests = [(key[0], key[1], key[4]) for key in keys]
    opened = keys[0]
    identity_fields = ("symbol", "asset_class", "market", "currency", "settlement")
    store = PaperStore(tmp_path / "funded.sqlite")
    monkeypatch.setattr(store, "open_positions", lambda: [dict(zip(identity_fields, opened))])
    monkeypatch.setattr(scanner.financial_catalog, "iol_spot_catalog", lambda *args, **kwargs: keys)
    monkeypatch.setattr(scanner, "INTERVAL", 30)
    monkeypatch.setattr(scanner, "ACTIVE_SYMBOL_LIMIT", 8)
    monkeypatch.setattr(scanner, "now_iso", lambda: AT.isoformat())
    release, tree, generation = "b" * 40, "c" * 40, "d" * 64
    monkeypatch.setenv("POROTA_BUILD_SHA", release)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", tree)
    reserve = exit_wire_demand(1)
    owner = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
             "session_generation": generation, "wire_attempts": 96, "rate_limited_attempts": 0,
             "catalog_scope_state": "CURRENT", "planned_exit_calls_per_minute": reserve,
             "exit_wire_plan": {"scope_sha256": exit_scope_digest((opened,)), "position_count": 1,
                                "protected_calls": reserve, "uncached_calls": reserve},
             "wire_budget": {"rate_mode": "FIXED", "rate_reason": "FIXED_CONFIGURATION", "cooldown_seconds": 0,
                             "rate_changes_total": 0, "initial_calls_per_minute": 120,
                             "capacity_per_minute": 120, "reserved_auth": 1, "collector_slots_per_minute": 20,
                             "available_scanner": 24, "available_non_exit": 44}}
    with store.connect() as db:
        db.execute("CREATE TABLE IF NOT EXISTS universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at, finished_at, cursor_after, detail)")

    baseline, *_, base_plan = _cycle_plan(store, iol=True, iol_metrics=owner)
    assert base_plan["iol_paper_selection"]["status"] == "BASELINE"
    protected = {tuple(request) for request in base_plan["opening_identities"] + base_plan["cold"]}
    request = next(item for item in reversed(baseline[2:]) if item in base_plan["opening_identities"])
    target = keys[requests.index(request)]
    budget = base_plan["iol_rest_budget"]
    sample = [target, *[key for key in keys if key != target][:3]]
    cycles = []
    with store.connect() as db:
        for step in range(4):
            clock = (AT - timedelta(seconds=92 - 30 * step)).isoformat()
            pairs = [[key, clock, clock, clock, generation] for key in sample]
            receipt = cycle_evidence({**owner, "wire_attempts": 12 * (step + 1)}, pairs, budget, complete=True)
            cycles.append({**receipt, "started_at": clock, "finished_at": clock})
            db.execute("INSERT INTO universe_cycle_metrics(started_at,finished_at,cursor_after,detail) VALUES(?,?,?,?)",
                       (clock, clock, 0, json.dumps({"iol_capacity_cycle": receipt, "paper_family_scan": {
                           "source_sha": release, "source_tree": tree}})))
    published_at = AT - timedelta(seconds=10)
    capacity = safe_iol_capacity(cycles[:3], as_of=published_at)
    assert capacity["safe_limit"] == 3
    hot = {"identity": target, "state": "HOT", "signal_result": "SAMPLES_READY",
           "entry_authority": False, "exit_priority": False,
           "strategy_source_at": published_at.isoformat(), "book_at": published_at.isoformat(),
           "pipeline": {"STRATEGY_ELIGIBLE": True, "TRADEABLE": True, "SIGNAL_READY": True}}
    engine = {"phase": "OPEN", "preopen_digest": "e" * 64, "capacity": capacity,
              "telemetry": [hot], "selected": [target], "opened_priority": []}
    report = {"as_of": published_at.isoformat(), "status": "OBSERVATION_PLAN_READY", "phase": "OPEN", "mode": "OBSERVE_ONLY",
              "session": published_at.date().isoformat(), "production_limits_modified": False,
              "source_identity": ledger_source_identity(store.path), "runtime_configuration": "f"*64,
              "source_database_effect": "READ_ONLY", "real_orders_sent": 0, "real_routes": "NOT_CALLED",
              "provider_requests": 0, "factual_execution": "NOT_CALLED",
              "engines": {"EQUITY_SPOT": engine, "SCALPING": engine}}
    legacy_report = {**report, "status": "SHADOW_OBSERVING", "mode": "SHADOW"}
    with EvidenceFiles(artifact_root(store.path) / "dynamic-shadow") as files:
        files.write(LIVE_SELECTION_FILE, {"schema": LIVE_SELECTION_SCHEMA, "report": legacy_report, "sha256": digest(legacy_report),
                                         "source_sha": release, "source_tree": tree})

    # A valid legacy SHADOW publication cannot fund an operational PAPER turn.
    ignored, *_, ignored_plan = _cycle_plan(store, iol=True, iol_metrics=owner)
    assert ignored == baseline
    assert ignored_plan["iol_paper_selection"]["status"] == "BASELINE"
    assert ignored_plan["iol_paper_selection"]["reason_codes"] == ["PAPER_SELECTION_NOT_PUBLISHED"]
    with pytest.raises(ValueError, match="PAPER_SELECTION_CORE_SAFETY_INVALID"):
        operational_report(legacy_report)
    published = operational_report(report)
    with EvidenceFiles(root(store.path)) as files:
        files.write(FILE, envelope(published, {"status": "RETENTION_UNAVAILABLE"}, source_sha=release, source_tree=tree))

    chosen, *_, plan = _cycle_plan(store, iol=True, iol_metrics=owner)
    applied = plan["iol_paper_selection"]
    assert applied["status"] == "APPLIED" and applied["promoted_slots"] == 1
    assert applied["live_evidence_digest"] != applied["evidence_digest"]
    assert chosen[:2] == (requests[0], request)
    assert all(item in chosen for item in baseline if item in protected)
    assert len(chosen) == len(baseline) <= plan["iol_dispatch_limit"]
    assert plan["opening_identities"] == base_plan["opening_identities"]
    assert request in plan["opening_identities"]
    assert plan["read_scopes"][0]["priority"] == "OPENED_CRITICAL"
    assert reserve == plan["iol_rest_budget"]["planned_exit_calls"]

    fallback, *_, held = _cycle_plan(store, iol=True, iol_metrics={**owner, "rate_limited_attempts": 1})
    assert fallback == baseline
    assert held["iol_paper_selection"]["status"] == "BASELINE"
    assert held["iol_paper_selection"]["reason_codes"] == ["IOL_CAPACITY_RATE_LIMITED"]
    assert held["opening_identities"] == base_plan["opening_identities"]
    expires_at = AT + timedelta(seconds=88)
    assert capacity["expires_at"] == expires_at.isoformat()
    monkeypatch.setattr(scanner, "now_iso", lambda: expires_at.isoformat())
    expired, *_, expired_plan = _cycle_plan(store, iol=True, iol_metrics=owner)
    assert expired == baseline
    assert expired_plan["iol_paper_selection"]["reason_codes"] == ["IOL_CAPACITY_STALE_OR_FUTURE"]
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def test_repeated_trade_with_newer_books_and_wire_reads_does_not_prove_a_new_pair():
    cycles, _ = adaptive_window()
    first = cycles[0]["pairs"]
    now = cycles[-1]["finished_at"]
    for later in cycles[1:]:
        for initial_pair, pair in zip(first, later["pairs"]):
            pair[1] = initial_pair[1]
    result = safe_iol_capacity(cycles, as_of=now)
    assert result["reason_codes"] == ["IOL_CAPACITY_INSUFFICIENT_DISTINCT_PAIRS"]
    assert result["observation"]["latest_pair_count"] == 2
    assert result["observation"]["distinct_pairs_per_cycle"] == [2, 0, 0]
    assert result["safe_limit"] == 0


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


def test_native_turn_uses_spare_capacity_after_a_spot_observation():
    from bf_production_paper_observer import _iol_activity_order, _scanner_quote_entry_options

    keys = [(symbol, *GGAL[1:]) for symbol in ("GGAL", "BMA", "PAMP", "LOMA", "SUPV", "TECO2")]
    keys.append(("GD30", "BONOS", "BYMA", "ARS", "A-24HS"))
    exact = {(key[0], key[1], key[4]): key for key in keys}
    exit_position, funded_spot, mature_spot, discovery, observation, notified, bond = exact
    trades = [{"identity": exact[request], "state": "TRADE_OBSERVED", "trade_at": AT,
               "received_at": AT, "scalping_span": request == mature_spot,
               **({"quote_at": AT, "spread_bps": 10} if request == observation else {})}
              for request in (funded_spot, mature_spot, bond, observation, notified)]
    plan = {"pinned": [exit_position], "cold": [discovery],
            "opening_identities": [exit_position, funded_spot], "warm_slots": 2,
            "feasible": True, "iol_adaptive_batch": {"dispatch_limit": len(exact)}}
    chosen = prioritize_ws_reads(tuple(exact), plan, exact, [exit_position], trades, at=AT)
    assert chosen == (exit_position, mature_spot, bond, funded_spot, observation, notified, discovery)
    assert plan["opening_identities"] == [exit_position, funded_spot]
    assert plan["iol_signal_observation"] == [mature_spot, bond, observation, notified]
    assert plan["iol_specialized_openings"] == [bond]

    ordered, hits = _iol_activity_order(chosen, plan, [{"identity": exact[notified]}])
    assert hits == 1
    assert ordered == (exit_position, mature_spot, bond, funded_spot, notified, observation, discovery)

    def entry(request, confirmed):
        return _scanner_quote_entry_options(
            request, focus={"matched": [funded_spot]},
            feasibility={"feasible": True, "active_plan": plan},
            confirmed_pair=confirmed, cedear_window=(True, ""))

    assert entry(mature_spot, True)["observation_only"] is True
    assert entry(mature_spot, True)["allow_new_openings"] is False
    assert entry(bond, False)["allow_new_openings"] is False
    assert entry(bond, True)["allow_new_openings"] is True


def test_stream_activity_can_advance_a_funded_identity_without_prior_trade():
    from bf_production_paper_observer import _iol_activity_order

    pending, observation = [(symbol, *GGAL[1:]) for symbol in ("BMA", "YPFD")]
    funded, unfunded = [(key[0], key[1], key[4]) for key in (pending, observation)]
    plan = {"opening_identities": [funded], "iol_adaptive_batch": {"dispatch_limit": 2},
            "read_scopes": [{"request": funded, "identity": pending, "priority": "DISCOVERY"},
                            {"request": unfunded, "identity": observation, "priority": "HOT"}]}

    selected = (unfunded, funded)
    assert _iol_activity_order(selected, plan, [{"identity": observation}]) == (selected, 1)
    assert _iol_activity_order(selected, plan, [{"identity": pending}]) == ((funded, unfunded), 1)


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


def adaptive_window():
    """Two public matched identities from #100. The portfolio binding is a fixture."""
    generation = "a" * 64
    observed = (
        ("19:23:38.508746", "19:23:57.450418", 430, 39, 653, 80,
         ("19:23:33", "19:23:43.751742", "19:23:44.259423"), ("19:23:35", "19:23:44.711665", "19:23:46.234798")),
        ("19:23:59.247815", "19:24:21.929145", 546, 39, 705, 90,
         ("19:24:01", "19:24:01.272988", "19:24:02.220958"), ("19:24:00", "19:24:03.341987", "19:24:07.294971")),
        ("19:24:22.916727", "19:24:36.352785", 546, 54, 754, 101,
         ("19:24:13", "19:24:25.458991", "19:24:26.036695"), ("19:24:12", "19:24:24.865589", "19:24:27.288084")),
    )
    def at(value):
        return "2026-12-04T" + value + "+00:00"

    cycles = []
    wire = {"rate_mode": "AUTO", "rate_reason": "PACED_DEMAND_AND_SUCCESSFUL_SERVICE",
            "initial_calls_per_minute": 120, "capacity_per_minute": 546, "rate_changes_total": 5,
            "cooldown_seconds": 0.0, "available_scanner": 341, "available_non_exit": 352,
            "last_rate_window": {"before_per_minute": 430, "after_per_minute": 546, "successful_reads": 174,
                                 "paced_successful_reads": 116, "unfunded_ws_read_demand": 0}}
    owner = {"provider": "IOL_REST", "authenticated": True, "trade_stream_state": "SUBSCRIBED",
             "session_generation": generation, "rate_limited_attempts": 0, "wire_budget": wire}
    for start, end, calls, exit_calls, attempts, reuses, supv, alua in observed:
        budget = {"calls_per_minute": calls, "scanner_calls_per_instrument": 3, "scanner_batch_limit": 20,
                  "batches_per_minute": 2, "planned_exit_calls": exit_calls, "planned_collector_calls": 20,
                  "uncached_exit_calls": 72, "exit_scope_sha256": "c" * 64}
        pairs = [[(symbol, *GGAL[1:]), *map(at, clocks), generation] for symbol, clocks in (("SUPV", supv), ("ALUA", alua))]
        live = {**owner, "wire_attempts": attempts, "wire_usage": {"scanner_asset_reuses_total": reuses}}
        cycles.append({**cycle_evidence(live, pairs, budget, complete=True), "started_at": at(start), "finished_at": at(end)})
    return cycles, live


def test_auto_plan_bridges_wire_rate_change_inside_first_cycle_and_before_live_paper():
    cycles, owner = adaptive_window()
    with sqlite3.connect(":memory:") as db:
        db.execute("CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at, finished_at, detail)")
        for cycle in cycles:
            compact = {k: v for k, v in cycle.items() if k not in {"started_at", "finished_at"}}
            # #245 kept transition/cooldown in the physical wire snapshot beside the compact cycle.
            compact["rate_control"] = {k: v for k, v in compact["rate_control"].items()
                                       if k not in {"last_rate_window", "cooldown_seconds"}}
            db.execute("INSERT INTO universe_cycle_metrics(started_at,finished_at,detail) VALUES(?,?,?)",
                       (cycle["started_at"], cycle["finished_at"], "factibilidad=" + json.dumps({
                           "iol_capacity_cycle": compact, "iol_wire_budget": owner["wire_budget"]})))
        loaded = read_cycles(db)
    at = loaded[-1]["finished_at"]
    shadow = safe_iol_capacity(loaded, as_of=at)
    assert shadow["safe_limit"] == 1 and shadow["completed_cycles"] == 3
    assert {key[0] for key in shadow["measured_identities"]} == {"ALUA", "SUPV"}
    live_budget = loaded[-1]["budget"]
    expected_paper = {**shadow, "mode": "PRODUCTION_PAPER", "status": "PAPER_OPERATIONAL_CAPACITY"}
    assert paper_capacity(loaded, owner, live_budget, as_of=at) == expected_paper
    growth = {**owner["wire_budget"], "capacity_per_minute": 560, "rate_changes_total": 6,
              "last_rate_window": {"before_per_minute": 546, "after_per_minute": 560,
                                   "successful_reads": 25, "paced_successful_reads": 14}}
    assert paper_capacity(loaded, {**owner, "wire_budget": growth},
                          {**live_budget, "calls_per_minute": 560}, as_of=at) == expected_paper


@pytest.mark.parametrize("case, expected", [
    ("measured", "PAPER_OPERATIONAL_CAPACITY"),
    ("reserved", "IOL_CAPACITY_NO_SCANNER_SLOT"),
    ("invalid_measurement", "IOL_CAPACITY_RATE_CONTROL_UNVERIFIED"),
])
def test_auto_plan_bridges_proven_service_reduction_inside_a_batch(case, expected):
    cycles, _ = adaptive_window()
    for cycle in cycles:
        cycle["budget"]["calls_per_minute"] = 635
        cycle["rate_control"].update(capacity_per_minute=635, rate_changes_total=17)
        if case == "reserved":
            cycle["budget"].update(scanner_batch_limit=2, planned_exit_calls=586, uncached_exit_calls=586)
    cycles[-1]["rate_control"].update(
        capacity_per_minute=592, rate_changes_total=18, rate_reason="MEASURED_SERVICE_LATENCY",
        last_rate_window={"before_per_minute": 635, "after_per_minute": 592,
                          "successful_reads": 203, "paced_successful_reads": 78,
                          "mean_service_ms": 101.351 if case != "invalid_measurement" else 90.0},
    )
    result = safe_iol_capacity(cycles, as_of=cycles[-1]["finished_at"])
    if expected == "PAPER_OPERATIONAL_CAPACITY":
        assert result["status"] == expected
        assert result["safe_limit"] == 1 and result["completed_cycles"] == 3
    else:
        assert result["safe_limit"] == 0 and result["reason_codes"] == [expected]


@pytest.mark.parametrize("case", ["fixed", "legacy", "no_scope", "different_scope", "different_seed",
                                  "generation", "lost_step", "counter_reset", "unproven_growth", "cooldown",
                                  "latency_drop", "transport_backoff", "429", "overcommitted"])
def test_auto_bridge_rejects_unfunded_or_unrelated_changes(case):
    cycles, _ = adaptive_window()
    first, middle, last = cycles
    if case == "fixed":
        for row in cycles:
            row["rate_control"].update(rate_mode="FIXED", rate_reason="FIXED_CONFIGURATION",
                                       initial_calls_per_minute=row["budget"]["calls_per_minute"],
                                       capacity_per_minute=row["budget"]["calls_per_minute"], rate_changes_total=0)
    elif case == "legacy":
        for row in cycles:
            del row["rate_control"]
    elif case == "no_scope":
        for row in cycles:
            del row["budget"]["exit_scope_sha256"], row["budget"]["uncached_exit_calls"]
    elif case == "different_scope":
        middle["budget"]["exit_scope_sha256"] = "e" * 64
    elif case == "different_seed":
        middle["rate_control"]["initial_calls_per_minute"] = 90
    elif case == "generation":
        middle["generation"] = "b" * 64
    elif case == "lost_step":
        middle["rate_control"]["rate_changes_total"] += 2
    elif case == "counter_reset":
        middle["rate_control"]["rate_changes_total"] -= 1
    elif case == "unproven_growth":
        first["rate_control"]["last_rate_window"]["before_per_minute"] = 429
    elif case == "cooldown":
        last["rate_control"]["cooldown_seconds"] = 3.0
    elif case == "latency_drop":
        last["budget"]["calls_per_minute"] = 430
        last["rate_control"].update(capacity_per_minute=430, rate_changes_total=6, rate_reason="MEASURED_SERVICE_LATENCY")
    elif case == "transport_backoff":
        middle["rate_control"]["rate_reason"] = "TRANSPORT_OR_SERVER_ERROR"
    elif case == "429":
        last["rate_limited_attempts"] += 1
    else:
        last["budget"]["scanner_batch_limit"] = 180
    assert safe_iol_capacity(cycles, as_of=last["finished_at"])["safe_limit"] == 0


def test_live_rate_room_and_source_counters_remain_independent_of_admission():
    cycles, owner = adaptive_window()
    latest = cycles[-1]
    at, budget = latest["finished_at"], latest["budget"]
    scope = {"scope_started_at": cycles[0]["started_at"], "scope_totals": {
        "new_events": 4, "confirmed": 1, "expired_without_pair": 2, "mature_expired_without_pair": 1,
        "new_when_no_slot": True, "overflow_samples": -1}}
    latest["sampled_ws_events"] = scope
    before = safe_iol_capacity(cycles, as_of=at)
    assert before["observation"]["sampled_ws_events"]["scope_totals"] == {
        "new_events": 4, "confirmed": 1, "expired_without_pair": 2, "mature_expired_without_pair": 1}
    invalid = {**scope, "scope_started_at": "2030-01-01T00:00:00Z"}
    latest["sampled_ws_events"] = invalid
    assert "scope_totals" not in safe_iol_capacity(cycles, as_of=at)["observation"]["sampled_ws_events"]
    assert before["safe_limit"] == 1
    for change in ({"available_scanner": 2}, {"available_scanner": None}, {"available_non_exit": 1}, {"cooldown_seconds": 2},
                   {"rate_reason": "HTTP_429"}, {"rate_changes_total": 7}):
        limited = {**owner, "wire_budget": {**owner["wire_budget"], **change}}
        assert paper_capacity(cycles, limited, budget, as_of=at)["safe_limit"] == 0


def test_single_wire_budget_with_live_position_is_reserved_for_exit(tmp_path, tmp_path_factory):
    """A previously funded scanner pair cannot consume the sole post-backoff read."""
    from iol_rest_readonly_rc6 import IOLRestError
    from iol_market_collector_rc6 import CollectionPolicy, RateGovernor

    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, rate=120) as fixture:
        gateway, client, transport, advance = fixture
        register(client, "scanner")
        register(client, "exit_reader")
        gateway.refresh_scope(gateway.allowed, opened=(GGAL,))
        # Authenticate while normal service is available. Drop to the AUTO
        # floor without renewing or duplicating this account's owner.
        client.market_read("asset", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        advance(121)
        transport.now += timedelta(seconds=121)
        prior = gateway._rest.governor
        gateway._rest.governor = RateGovernor(
            CollectionPolicy(max_calls_per_minute=1, min_interval_seconds=60),
            clock=prior.clock, sleep=prior.sleep, max_wait_seconds=1, adaptive=True)
        before = len(transport.calls)
        with pytest.raises(IOLRestError, match="IOL_GATEWAY_RATE_HOLD"):
            client.market_read("quote", GGAL, consumer="scanner", priority="HOT")
        assert len(transport.calls) == before
        status = client.owner_status()["wire_budget"]
        assert status["capacity_per_minute"] == status["reserved_exit"] == 1
        assert status["available_non_exit"] == 0
        client.market_read("depth", GGAL, consumer="exit_reader", priority="EXIT_CRITICAL")
        assert len(transport.calls) == before + 1
        assert client.owner_status()["wire_budget"]["used_last_minute"] == 1
        # An empty portfolio may use the one-read recovery probe; the extra
        # EXIT protection belongs only to a genuinely open book.
        gateway.refresh_scope(gateway.allowed, opened=())
        advance(61)
        transport.now += timedelta(seconds=61)
        status = client.owner_status()["wire_budget"]
        assert status["reserved_exit"] == 0 and status["available_non_exit"] == 1

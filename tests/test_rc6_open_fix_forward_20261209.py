import json
from dataclasses import replace
from decimal import Decimal

import pytest

from be_paper_engine import FCI_PAPER_TICK_DETAIL_LIMIT, PaperBroker, PaperStore, Quote
import bf_production_paper_observer as scanner
from rc6_dynamic_universe.iol_capacity import paired_sample, safe_iol_capacity
from rc6_dynamic_universe.iol_coverage import prioritize_ws_reads
from rc6_dynamic_universe.runtime import read_runtime
import rc6_fund_paper_runtime as funds
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_rc6_iol_exit_wire_capacity import adaptive_window
from tests.test_rc6_iol_migration_offhost import AT, GGAL
from tests.fixtures.rc6_paper_market_fixtures import make_store


def test_mixed_iol_catalog_keeps_the_valid_identity_and_explains_the_rejection(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.sqlite")
    with store.connect() as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS universe_cycle_metrics (id, cursor_after, detail)")
    bad_bond = ("BDC36 OTC ARS", "BONOS", "BYMA", "ARS", "A-24HS")
    bad_obligation = ("ON GN MEDI (144A)", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
    monkeypatch.setattr(scanner.financial_catalog, "iol_spot_catalog", lambda *_args, **_kw:
                        {key: {} for key in (GGAL, bad_bond, bad_obligation)})
    monkeypatch.setattr(scanner, "now_iso", lambda: AT.isoformat())

    _, eligible, _, _, plan = scanner._cycle_plan(store, iol=True)
    coverage = plan["iol_stream_coverage"]
    received = []

    class Reader:
        def prepare_trades(self, items):
            received.extend(items)
            return len(items)

    scanner._advance_iol_discovery(Reader(), coverage)
    assert received == [GGAL]
    assert eligible == 1
    assert coverage["prepared"] is True
    assert plan["iol_catalog_identity_rejections"] == {
        "reason": "IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED",
        "by_family": {"BONOS": 1, "OBLIGACIONES": 1},
    }
    assert plan["iol_rest_budget"]["exit_scope_sha256"]


def test_gateway_value_error_becomes_a_hold_and_cannot_kill_the_scanner():
    class Reader:
        def prepare_trades(self, _items):
            raise ValueError("IOL_GATEWAY_EXACT_IDENTITY_UNSUPPORTED")

    coverage = {"priority": [GGAL], "discovery": [], "prepared": False}
    assert scanner._advance_iol_discovery(Reader(), coverage) == ({}, None)
    assert coverage["preparation_hold_reason"] == "IOL_GATEWAY_PREPARATION_UNVERIFIED"
    assert coverage["scheduled_subscriptions"] == 0
    assert coverage["prepared"] is False


def test_capacity_recovers_after_a_proven_service_reduction_without_overcommitting():
    cycles, _ = adaptive_window()
    prior, current = cycles[-2:]
    previous = prior["rate_control"]["capacity_per_minute"]
    current["budget"]["calls_per_minute"] = 500
    current["rate_control"].update(
        capacity_per_minute=500, rate_reason="MEASURED_SERVICE_LATENCY",
        rate_changes_total=prior["rate_control"]["rate_changes_total"] + 1,
        last_rate_window={"before_per_minute": previous, "after_per_minute": 500,
                          "successful_reads": 40, "paced_successful_reads": 4, "mean_service_ms": 120.0})
    now = current["finished_at"]
    assert safe_iol_capacity(cycles, as_of=now)["safe_limit"] == 1
    current["rate_control"]["last_rate_window"]["mean_service_ms"] = 100.0
    assert safe_iol_capacity(cycles, as_of=now)["safe_limit"] == 0


def test_iol_batch_reserves_measured_startup_before_dispatching_symbols():
    generation = "b" * 64
    timing = {"generation": generation, "measured_at": AT.isoformat(),
              "readiness": 100, "dispatch_setup": 2400,
              "stages": {"dispatched_key_ms": {"p95": 950}}}
    per_key, setup = scanner._iol_batch_service(
        {"session_generation": generation}, {"iol_scan_timings_ms": timing},
        AT.isoformat(), .1, 3, 200)
    assert per_key == .95
    assert setup == 2.4


def test_adaptive_dispatch_preserves_funded_signals_and_cold_without_expanding_the_batch():
    identities = [(symbol, *GGAL[1:]) for symbol in ("GGAL", "YPFD", "BMA", "PAMP", "SUPV")]
    requests = [(key[0], key[1], key[4]) for key in identities]
    exit_position, funded, observation, overflow, discovery = requests
    exact = dict(zip(requests, identities))
    evidence = [{"identity": exact[request], "state": "TRADE_OBSERVED", "trade_at": AT, "received_at": AT,
                 **({"quote_at": AT, "spread_bps": 10} if request != funded else {})}
                for request in (observation, overflow, funded)]
    plan = {"pinned": [exit_position], "cold": [discovery], "opening_identities": [exit_position, funded],
            "warm_slots": 2, "feasible": True, "iol_adaptive_batch": {"dispatch_limit": 4}}
    result = prioritize_ws_reads((exit_position, observation, overflow, discovery),
                                plan, exact, [exit_position], evidence, at=AT)
    assert result == (exit_position, funded, observation, discovery)
    assert plan["opening_identities"] == [exit_position, funded]
    assert plan["iol_signal_observation"] == [observation]
    assert {row["request"]: row["priority"] for row in plan["read_scopes"]} == {
        exit_position: "OPENED_CRITICAL", funded: "WARM", observation: "HOT", discovery: "DISCOVERY"}


@pytest.mark.parametrize("feasible", [True, False])
def test_a_fresh_cold_read_is_evaluated_with_the_existing_budget_without_an_opening_turn(feasible):
    exact = {
        (GGAL[0], GGAL[1], GGAL[4]): GGAL,
        ("GD30", "BONOS", "A-24HS"): ("GD30", "BONOS", "BYMA", "ARS", "A-24HS"),
    }
    opening, cold = exact
    plan = {"pinned": [], "cold": [cold], "opening_identities": [opening] if feasible else [],
            "warm_slots": int(feasible), "feasible": feasible,
            "iol_adaptive_batch": {"dispatch_limit": len(exact)}}
    trades = [{"identity": identity, "state": "TRADE_OBSERVED", "trade_at": AT, "received_at": AT}
              for identity in exact.values()]
    assert prioritize_ws_reads(tuple(exact), plan, exact, [], trades, at=AT) == tuple(exact)
    assert cold in plan["iol_signal_observation"]
    assert plan["iol_specialized_openings"] == []
    for confirmed in (False, True):
        result = scanner._scanner_quote_entry_options(cold, focus={"matched": []},
            feasibility={"feasible": feasible, "active_plan": plan}, confirmed_pair=confirmed,
            cedear_window=(True, ""))
        assert result["allow_new_openings"] is False
        assert result["observation_only"] is confirmed
        assert result["scanner_opening_block_reason"] == (
            "COLD_DISCOVERY_NO_SIGNAL_BUDGET" if feasible else "SCANNER_INFEASIBLE")


@pytest.mark.parametrize("planned,confirmed", [(True, True), (False, True), (True, False)])
def test_funded_observation_requires_a_confirmed_pair_and_keeps_paper_buy_blocked(tmp_path, monkeypatch, planned, confirmed):
    store = PaperStore(tmp_path / "paper.sqlite")
    quote = Quote("GGAL", "ACCIONES", "A-24HS", Decimal("100"), Decimal("99"), Decimal("101"),
                  Decimal("100"), Decimal("100"), AT.isoformat(), currency="ARS", market="BYMA")
    broker = PaperBroker(store)
    monkeypatch.setattr(broker, "decide", lambda _quote: ("BUY", Decimal("0.8"), "fixture", {}))
    request = (quote.symbol, quote.asset_class, quote.settlement)
    feasibility = {"feasible": True, "active_plan": {
        "opening_identities": [], "iol_signal_observation": [request] if planned else [],
    }}
    broker.on_quote(quote, **scanner._scanner_quote_entry_options(
        request, focus={"matched": []}, feasibility=feasibility,
        confirmed_pair=confirmed, cedear_window=(True, "")))
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        decision = db.execute("SELECT action,reason,features_json FROM paper_decisions").fetchone()
        assert db.execute("SELECT COUNT(*) FROM trade_gate_evaluations").fetchone()[0] == 0
        if planned and confirmed:
            assert tuple(decision)[:2] == ("HOLD", "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY")
            assert json.loads(decision["features_json"])["observed_signal"]["action"] == "BUY"
        else:
            expected = "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED" if planned else "COLD_DISCOVERY_NO_SIGNAL_BUDGET"
            assert tuple(decision)[:2] == ("HOLD", expected)
            assert "observed_signal" not in json.loads(decision["features_json"])
    with Store(store.path, now=AT) as dashboard:
        display = Projection(dashboard).decisions().rows[0]
    assert display["economics"] == "NOT_EVALUATED"
    if planned:
        assert "fuera del turno de entrada PAPER" in display["first_filter"]
        assert display["evidence"]["inputs_used"]["scanner_opening_block_reason"] == "COLD_DISCOVERY_NO_SIGNAL_BUDGET"
        if not confirmed:
            assert display["result_display"] == "OBSERVATION_PAIR_UNVERIFIED"
            assert "asignó cupo de observación" in display["first_filter"]
            assert "Faltó confirmar un par fresco" in display["first_filter"]


@pytest.mark.parametrize("family", ["BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES"])
def test_specialized_funded_turn_reaches_the_engine_only_after_native_confirmation(family):
    request = ("TEST", family, "INMEDIATA")
    identity = (*request[:2], "BYMA", "ARS", request[2])
    at = AT.isoformat()
    quote = Quote(*request, Decimal("100"), Decimal("99"), Decimal("101"),
                  Decimal("100"), Decimal("100"), at, currency="ARS", market="BYMA",
                  metadata_source="IOL_REST", book_at=at, trade_at=at, last_kind="TRADE",
                  iol_trade_evidence={"identity": list(identity), "gateway_generation": "a" * 64})

    def entry_options(value, funded, feasible=True):
        plan = {"opening_identities": [], "iol_signal_observation": [request] if funded else [],
                "iol_specialized_openings": [request] if funded and feasible else []}
        return scanner._scanner_quote_entry_options(request, focus={"matched": []},
            feasibility={"feasible": feasible, "active_plan": plan},
            confirmed_pair=bool(paired_sample(value, identity)), cedear_window=(True, ""))

    assert entry_options(quote, True)["allow_new_openings"]
    assert not entry_options(quote, False)["allow_new_openings"]
    assert not entry_options(quote, True, feasible=False)["allow_new_openings"]
    for invalid in (replace(quote, opening_block_reason="CONTRACT_UNVERIFIED"),
                    replace(quote, iol_trade_evidence={"identity": list(GGAL)}),
                    replace(quote, bid_size=Decimal("0"))):
        decision = entry_options(invalid, True)
        assert decision["opening_block_reason"] == "IOL_SIGNAL_OBSERVATION_PAIR_UNVERIFIED"
        assert not decision["allow_new_openings"]


def test_specialized_turn_rotates_and_reads_an_option_dependency_within_the_same_budget():
    identities = [GGAL, ("GBAC", "ACCIONES", "BYMA", "ARS", "INMEDIATA"),
                  ("BONO", "BONOS", "BYMA", "ARS", "A-24HS"),
                  ("LETRA", "LETRAS", "BYMA", "ARS", "A-24HS"),
                  ("BONON", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"),
                  ("OPCION", "OPCIONES", "BYMA", "ARS", "INMEDIATA")]
    exact = {(key[0], key[1], key[4]): key for key in identities}
    exit_position, parent, bond, letter, obligation, option = tuple(exact)
    rows = [{"identity": key, "state": "TRADE_OBSERVED", "trade_at": AT, "received_at": AT}
            for key in reversed(identities)]
    option_catalog = {identities[-1]: {"raw": {"financial_contract_v17": {"underlying": parent[0]}}}}
    dependencies = scanner._iol_option_dependencies(option_catalog, exact, identities)
    assert dependencies == {option: parent}
    previous = None
    for expected in (bond, letter, obligation, option, bond):
        plan = {"pinned": [exit_position], "cold": [], "opening_identities": [exit_position, parent],
                "warm_slots": 1, "feasible": True, "iol_adaptive_batch": {"dispatch_limit": 2}}
        selected = prioritize_ws_reads((exit_position, parent), plan, exact, [exit_position], rows,
            at=AT, option_underlyings=dependencies, previous_specialized_family=previous)
        assert selected == (exit_position, parent if expected == option else expected)
        assert plan["iol_specialized_turn"]["candidate"] == expected
        if expected != option:
            assert plan["iol_signal_observation"] == [expected]
        previous = plan["iol_specialized_turn"]["family"]

    exact[(parent[0], "CEDEARS", parent[2])] = (parent[0], "CEDEARS", *identities[1][2:])
    assert scanner._iol_option_dependencies(option_catalog, exact, identities) == {}


def test_signal_observation_leaves_the_native_entry_decision_key_available(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.sqlite")
    quote = Quote("GGAL", "ACCIONES", "A-24HS", Decimal("100"), Decimal("99"), Decimal("101"),
                  Decimal("100"), Decimal("100"), AT.isoformat(), currency="ARS", market="BYMA")
    broker = PaperBroker(store)
    monkeypatch.setattr(broker, "decide", lambda _quote: ("BUY", Decimal("0.8"), "Señal observada", {}))
    economics_keys = []

    def economics(_quote, features):
        economics_keys.append(features["native_decision_key"])
        raise ValueError("fixture economy rejection")

    monkeypatch.setattr(broker, "_candidate_economics", economics)
    request = (quote.symbol, quote.asset_class, quote.settlement)
    broker.on_quote(quote, **scanner._scanner_quote_entry_options(
        request, focus={"matched": []}, confirmed_pair=True, cedear_window=(True, ""),
        feasibility={"feasible": True, "active_plan": {
            "opening_identities": [], "iol_signal_observation": [request]}}))
    broker.on_quote(quote, **scanner._scanner_quote_entry_options(
        request, focus={"matched": [request]}, confirmed_pair=True, cedear_window=(True, ""),
        feasibility={"feasible": True, "active_plan": {"opening_identities": [request]}}))
    with store.connect() as db:
        observed, native = db.execute("""SELECT action,reason,decision_key,features_json
            FROM paper_decisions ORDER BY id""").fetchall()
        assert tuple(observed)[:2] == ("HOLD", "IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY")
        assert json.loads(observed["features_json"])["observed_signal"]["action"] == "BUY"
        assert native["action"] == "BUY" and economics_keys == [native["decision_key"]]
        assert observed["decision_key"] != native["decision_key"]
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    with Store(store.path, now=AT) as dashboard:
        rows = {row["decision_key"]: row for row in Projection(dashboard).decisions().rows}
        decision = rows[observed["decision_key"]]
        assert (decision["result_display"], decision["signal"], decision["economics"]) == (
            "OBSERVATION_ONLY", "BUY", "NOT_EVALUATED")
        assert decision["action"] == "HOLD" and "economics_detail" not in decision
        assert decision["observed_signal_reason"] == "Señal observada"
        candidate = rows[native["decision_key"]]
        assert (candidate["result_display"], candidate["economics"]) == ("BLOCKED", "ECONOMICS_UNAVAILABLE")
        assert candidate["economics_detail"]["error"] == "fixture economy rejection"


def test_live_shadow_does_not_scan_the_trade_archive_when_capacity_is_unaccredited(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path, count=2)

    def windows(_connection, _at, *, identities):
        assert identities == ()
        return {}

    monkeypatch.setattr("rc6_iol_intraday.read_windows", windows)
    live = read_runtime(store.path, as_of=AT, market_provider="IOL_REST", live_selection=True)
    assert live["catalog"]
    assert live["iol_windows"] == {}


def test_fci_tick_persists_the_complete_json_and_preserves_the_generic_event_limit(tmp_path, monkeypatch):
    store = PaperStore(tmp_path / "paper.sqlite")
    outcomes = [{"symbol": f"FUND{n:03}", "state": "HOLD", "code": "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"}
                for n in range(40)]

    def tick(_store, _at, report):
        report["instrument_results"] = outcomes[:]
        return "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"

    monkeypatch.setattr(funds, "_tick", tick)
    written = funds.run_tick(store, AT)
    store.event("GENERIC", "x" * 1500)
    with store.connect() as connection:
        receipts = {row["event_type"]: row["detail"] for row in
                    connection.execute("SELECT event_type,detail FROM paper_events")}
    assert 1000 < len(receipts["FCI_PAPER_TICK"]) <= FCI_PAPER_TICK_DETAIL_LIMIT
    assert json.loads(receipts["FCI_PAPER_TICK"]) == written
    assert len(receipts["GENERIC"]) == 1000

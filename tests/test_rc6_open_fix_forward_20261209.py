from datetime import datetime, timedelta
import json

import pytest

from be_paper_engine import FCI_PAPER_TICK_DETAIL_LIMIT, PaperStore
import bf_production_paper_observer as scanner
from rc6_dynamic_universe.iol_capacity import safe_iol_capacity
from rc6_dynamic_universe.runtime import read_runtime
import rc6_fund_paper_runtime as funds
from scripts import porota_rootless_host as host
from tests.test_rc6_fund_native_paper import OPEN, native, states
from tests.test_rc6_iol_exit_wire_capacity import adaptive_window
from tests.test_rc6_iol_migration_offhost import AT, GGAL
from tests.test_rc6_shadow_runtime_wiring import make_store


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


def test_same_session_native_fund_carries_the_original_unpriced_liability(native):
    store, _, _, _, _, tick, _ = native
    tick()
    at = datetime.fromisoformat(OPEN)
    with store.connect() as connection:
        assert host.pending_native_fund_handoff(connection, at) == 1
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_OPEN_FUND"):
            host.pending_native_fund_handoff(connection, at + timedelta(days=1))
    assert states(store) == ["SUBSCRIBE_REQUESTED"]

"""Normal native PAPER entry/lifecycle, using the real release and owner gate.

Only filesystem locations and the clock are injected. No admission function,
signer, source quarantine or risk check is replaced with a successful stub.
All market values are explicit test observations, never claimed live facts.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import sqlite3

import pytest

from be_paper_engine import PaperStore
from bv_paper_runtime import broker_from_environment
import rc6_fund_paper_runtime as runtime
import rc6_paper_family_lifecycle as lifecycle
import rc6_paper_admission_gate as spot_gate
from rc6_fund_nav_history import frozen_histories, frozen_native_assets, market_capture, merge_history
from scripts import porota_rootless_host as host
from scripts import rc6_operator_paper_rearm as operator
from tests.test_rc6_a180_operator_rearm import prepared
from tests.test_rc6_iol_native_fund_history import capture, bar


OPEN = "2026-12-09T13:00:00-03:00"
SYMBOL = "IOLCAMA"
DESCRIPTION = "IOL Cash Management"
KEY = runtime.PREFIX + OPEN[:10] + ":" + SYMBOL


def test_exact_requested_nav_is_separate_from_redemption_window(monkeypatch):
    entry = {"symbol":SYMBOL, "schema":runtime.NATIVE_SCHEMA, "paper_policy":runtime.NATIVE_PAPER_POLICY,
             "redemption_terms":{"business_days":1}}
    row = dict(detail_json=json.dumps({"fci_entry_v1":entry}), instrument=SYMBOL, state="REDEEM_REQUESTED",
               opening_at=OPEN, redemption_at=OPEN)
    seen = []
    def mark(ref, source, day, at):
        seen.append(day)
        return {"valuation_date":day.isoformat()}
    monkeypatch.setattr(runtime, "_native_mark", mark)
    before = datetime.fromisoformat("2026-12-10T09:59:59-03:00")
    status = runtime.pending_native_observation(row, before, {})
    assert status["obligation_clock"] == "WAIT_SETTLEMENT_WINDOW"
    assert status["obligation_nav"] == "DATED_MARK_OBSERVED" and seen == [date(2026,12,9)]
    status = runtime.pending_native_observation(row, before+timedelta(seconds=1), {})
    assert status["obligation_clock"] == "SETTLEMENT_WINDOW"
    assert status["expected_valuation_date"] == "2026-12-09"
    sub = runtime.pending_native_observation(dict(row, state="SUBSCRIBE_REQUESTED"), datetime.fromisoformat(OPEN), {})
    assert sub["obligation_nav"] == "NOT_DUE" and sub["obligation_clock"] == "BEFORE_PUBLICATION"
    with pytest.raises(ValueError):
        runtime.pending_native_observation(dict(row,instrument="OTHER"), before,{})


def test_t0_requires_actual_publication_and_t1_still_waits_for_next_business_session():
    from co_market_sessions_hf6 import byma_eod_publication_floor
    day = date(2026, 12, 10)
    floor = byma_eod_publication_floor(day)
    policy = runtime.NATIVE_PAPER_POLICY
    assert not runtime._redemption_window(floor - timedelta(microseconds=1), day, day, policy)
    assert runtime._redemption_window(floor, day, day, policy)
    assert not runtime._redemption_window(floor, day, date(2026, 12, 11), policy)
    assert not runtime._redemption_window(datetime.fromisoformat("2026-12-12T12:00:00-03:00"), day, day, policy)


def test_same_day_redemption_credits_one_exact_published_mark_and_survives_restart(native):
    store, broker, clock, reference, publish, tick, _ = native
    symbol = "ADBARFA"
    meta = frozen_native_assets()[symbol]
    reference.unlink()
    def quote(day, price):
        publish(day, price, symbol=symbol, description=meta["description"])
    quote("2026-12-04", frozen_histories()[symbol]["2026-12-04"]["nav"])
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    key = runtime.PREFIX + OPEN[:10] + ":" + symbol
    clock[0] = "2026-12-10T12:00:00-03:00"
    quote("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    assert tick()["state"] == "REDEEM_REQUESTED"
    assert tick()["code"] == "FCI_NATIVE_PAPER_REDEMPTION_WAITING_WINDOW"
    before = broker._cash(clock[0], "ARS")
    clock[0] = "2026-12-10T19:10:00-03:00"
    assert tick()["code"] == runtime.REDEMPTION_WAITING_NAV
    assert broker._cash(clock[0], "ARS") == before
    quote("2026-12-10", "11")
    assert tick()["state"] == "REDEEMED"
    after = broker._cash(clock[0], "ARS")
    assert after > before
    runtime.run_tick(PaperStore(store.path), datetime.fromisoformat(clock[0]))
    assert states(store, key).count("REDEEMED") == 1
    assert broker._cash(clock[0], "ARS") == after
    from rc6_trader_dashboard.projection import Store, Projection
    from rc6_trader_dashboard.fund_movements import render_movements
    with Store(Path(store.path), now=datetime.fromisoformat(clock[0])) as reader:
        page = render_movements(Projection(reader), None)
        assert "Rescate acreditado" in page and "Efectivo acreditado" in page, page
        assert "ADBARFA" in page and "11,000000" in page
        assert "Rescates acreditados · 1" in page and "Ciclos activos · 0" in page
        assert not reader.errors


def test_nav_attempt_empty_then_deferred_without_inventing_a_mark(tmp_path):
    store = PaperStore(str(tmp_path / "paper.db"))
    at = datetime.fromisoformat("2026-12-12T12:00:00-03:00")
    history = capture(SYMBOL, "ARS", [], at, description=DESCRIPTION)
    read = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS", "stage": "DAILY_BARS",
            "state": "NO_BARS_RETURNED", "response_sha256": history["last_response_sha256"],
            "attempted_at": history["last_read_at"]}
    ref = {"fci_asset_references": {SYMBOL: {"asset": SYMBOL, "market": "BCBA", "currency": "ARS",
           "description": DESCRIPTION, "observed_at": at.isoformat(), "transport": "IOL_REST"}},
           "fci_nav_histories": {SYMBOL: history}, "fci_nav_reads": {SYMBOL: read}}
    report = {}
    runtime._native_tick(store, at, ref, report)
    item = report["instrument_results"][0]
    assert item["nav_attempt_state"] == "NO_BARS_RETURNED" and item["nav_attempt_at"] == at.isoformat()
    assert item["state"] == "HOLD" and item["real_routes_used"] == []
    assert "nav_value" not in item and "nav_known_at" not in item and "source" not in item
    later = at + timedelta(minutes=5)
    ref["fci_nav_reads"][SYMBOL] = {
        "symbol": SYMBOL, "market": "BCBA", "requested_currency": "ARS", "stage": "ASSET_INFO",
        "state": "DEFERRED", "scope": "SHARED_SOURCE", "retry_policy": "NEXT_NORMAL_COLLECTOR_TICK",
        "reason": "PRIVATE_PROVIDER_DATA", "attempted_at": later.isoformat()}
    runtime._native_tick(store, later, ref, report)
    deferred = report["instrument_results"][0]
    assert deferred["nav_attempt_at"] == later.isoformat() and deferred["nav_attempt_stage"] == "ASSET_INFO"
    assert deferred["nav_attempt_state"] == "DEFERRED" and deferred["code"] == item["code"]
    assert "PRIVATE_PROVIDER_DATA" not in json.dumps(report)
    ref["fci_nav_reads"] = []
    runtime._native_tick(store, later, ref, report)
    legacy = report["instrument_results"][0]
    assert "nav_attempt_at" not in legacy and legacy["code"] == item["code"]
    assert legacy["redemption_known_at"] == item["redemption_known_at"]


def test_nav_attempt_duplicate_success_does_not_displace_symbols_from_a_full_tick(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    lifecycle.FamilyPaperExecutor(store)
    monkeypatch.setattr(operator, "OPERATOR_DIR_RUNTIME", tmp_path / "missing")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    at = datetime.fromisoformat("2026-12-12T12:00:00.123456-03:00")
    assets, histories, reads = {}, {}, {}
    for i in range(64):
        symbol = f"FUND{i:036d}"
        assets[symbol] = {"asset": symbol, "market": "BCBA", "currency": "ARS", "transport": "IOL_REST",
                          "description": symbol, "observed_at": at.isoformat()}
        stamp = (at - timedelta(days=1)).replace(microsecond=0)
        histories[symbol] = capture(symbol, "ARS", [bar(stamp, "123456789012345678.1234567890123456")], at,
                                    description=symbol)
        reads[symbol] = {"symbol": symbol, "market": "BCBA", "currency": "ARS", "stage": "DAILY_BARS",
                         "attempted_at": at.isoformat(), "state": "BARS_OBSERVED",
                         "response_sha256": histories[symbol]["last_response_sha256"]}
    reads[symbol].update(state="READ_FAILED", reason="IOL_FUND_DAILY_BARS_UNVERIFIED")
    (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps({
        "schema": "rc6-iol-family-reference-v1", "source": "IOL_REST", "decision_effect": "OBSERVE_ONLY",
        "real_money_authorized": False, "fci_asset_references": assets, "fci_nav_histories": histories,
        "fci_nav_reads": reads}))
    report = runtime.run_tick(store, at)
    assert len(report["instrument_results"]) == 64 and "truncated_instruments" not in report
    assert all(item["last_read_at"] == at.isoformat() for item in report["instrument_results"])
    assert report["instrument_results"][-1]["nav_attempt_state"] == "READ_FAILED"
    with store.connect() as db:
        row = db.execute("SELECT detail FROM paper_events WHERE event_type='FCI_PAPER_TICK'").fetchone()
        assert json.loads(row[0])["instrument_results"] == report["instrument_results"]


@pytest.fixture
def native(tmp_path, monkeypatch):
    if os.geteuid() != 0:
        pytest.skip("Owner gate requires namespace UID0; run this module with unshare -Ur or in the release container")
    directory, marker, frozen, _ = prepared(tmp_path)
    monkeypatch.setattr(operator, "OPERATOR_DIR_RUNTIME", directory)
    monkeypatch.setattr(operator, "MARKER_RUNTIME", marker)
    monkeypatch.setattr(operator, "FROZEN_RUNTIME", frozen)
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000000")
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.001")
    store = PaperStore(str(tmp_path / "native-paper.db"))
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    lifecycle.FamilyPaperExecutor(store)
    broker = broker_from_environment(store)
    clock = [OPEN]
    monkeypatch.setattr(lifecycle, "_now", lambda: clock[0])
    path = tmp_path / "iol_family_reference_latest.json"

    def publish(day="2026-12-04", price="12.815083", *, symbol=SYMBOL, description=DESCRIPTION, empty=False):
        at = datetime.fromisoformat(clock[0])
        ref = json.loads(path.read_text()) if path.exists() else {
            "schema": "rc6-iol-family-reference-v1", "source": "IOL_REST",
            "decision_effect": "OBSERVE_ONLY", "real_money_authorized": False,
            "fci_asset_references": {}, "fci_nav_histories": {}, "fci_nav_reads": {}}
        prior = ref["fci_nav_histories"].get(symbol)
        if day == at.date().isoformat():
            asset = {"symbol": symbol, "currency": "ARS", "market": "BCBA", "type": "FCI", "description": description}
            bars = [] if empty else [bar(datetime.fromisoformat(day + "T19:06:00-03:00"), price)]
            response = {"symbol": symbol, "market": "BCBA", "bars": bars, "total_bars": len(bars)}
            observed = market_capture(asset, response, at.date(), at.date(), received_at=at)
        else:
            observed = capture(symbol, "ARS", [] if empty else [bar(datetime.fromisoformat(day + "T17:30:00-03:00"), price)],
                               at, description=description)
        history = merge_history(prior, observed)
        ref["fci_nav_histories"][symbol] = history
        ref["fci_asset_references"][symbol] = {"asset": symbol, "market": "BCBA", "currency": "ARS",
            "description": description, "transport": "IOL_REST", "observed_at": at.isoformat()}
        ref["fci_nav_reads"][symbol] = {"symbol": symbol, "market": "BCBA", "currency": "ARS",
            "attempted_at": at.isoformat(), "state": observed["last_read_state"],
            "response_sha256": observed["last_response_sha256"]}
        path.write_text(json.dumps(ref))
        return ref

    def tick(at=None):
        if at:
            clock[0] = at
        return runtime.run_tick(PaperStore(store.path), datetime.fromisoformat(clock[0]))

    publish()
    return store, broker, clock, path, publish, tick, directory


def states(store, key=KEY):
    with store.connect() as db:
        return [row[0] for row in db.execute("SELECT to_state FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid", (key,))]


def test_same_session_native_fund_carries_the_original_unpriced_liability(native):

    store, _, _, _, _, tick, _ = native
    tick()
    at = datetime.fromisoformat(OPEN)
    with store.connect() as connection:
        assert host.pending_native_fund_handoff(connection, at) == 1
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_OPEN_FUND"):
            host.pending_native_fund_handoff(connection, at + timedelta(days=1))
    assert states(store) == ["SUBSCRIBE_REQUESTED"]


def test_published_same_day_nav_allocates_the_original_subscription_once(native):

    store, _, clock, _, publish, tick, _ = native
    tick()
    hold = tick("2026-12-09T18:20:00-03:00")
    assert hold["code"] == runtime.SUBSCRIPTION_WAITING_NAV
    assert states(store) == ["SUBSCRIBE_REQUESTED"]
    clock[0] = "2026-12-09T19:10:00-03:00"
    publish("2026-12-09", "12.830271")

    result = tick("2026-12-09T19:15:00-03:00")
    assert result["code"] == "FCI_NATIVE_PAPER_SETTLED"
    assert (result["nav_valuation_date"], result["nav_value"]) == ("2026-12-09", "12.830271")
    assert result["nav_known_at"] == "2026-12-09T19:10:00-03:00"
    tick("2026-12-09T19:20:00-03:00")
    assert states(store) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"]
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-10T00:15:00-03:00")) == 1
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_OPEN_FUND"):
            host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-10T09:45:00-03:00"))


@pytest.mark.parametrize("soft_stop,continuity_limit,opened_count,blocked", [
    ("1.5", 32, 2, "FCI_EMERGENCY_POSITION_CAP"),
    ("1.5", 1, 1, "FCI_CONTINUITY_POSITION_CAP"),
    ("0.15", 32, 1, "CANDIDATE_EXCEEDS_REMAINING_CONCURRENT_RISK"),
])
def test_native_funds_follow_paper_risk_and_emergency_cap_over_legacy_limit(
        native, monkeypatch, soft_stop, continuity_limit, opened_count, blocked):
    store, broker, _, reference, publish, tick, _ = native
    monkeypatch.setenv("PAPER_MAX_OPEN_POSITIONS", "1")
    monkeypatch.setenv("PAPER_EMERGENCY_MAX_OPEN_POSITIONS", "2")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", soft_stop)
    monkeypatch.setattr(runtime, "MAX_OPEN_PER_FAMILY", continuity_limit)
    funds = ("ADBAICA", "ADBARFA", "CNXPOPA")
    assets = frozen_native_assets()
    marks = frozen_histories()
    reference.unlink()
    for symbol in funds:
        publish(price=marks[symbol]["2026-12-04"]["nav"], symbol=symbol, description=assets[symbol]["description"])
    results = tick()["instrument_results"]
    assert [row["state"] for row in results] == ["SUBSCRIBE_REQUESTED"] * opened_count + ["HOLD"] * (3 - opened_count)
    assert all(row["code"] == blocked for row in results[opened_count:]), results
    with store.connect() as db:
        openings = db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE to_state='SUBSCRIBE_REQUESTED'")
        for (raw,) in openings:
            inputs = json.loads(raw)["fci_entry_v1"]["risk_inputs"]
            assert inputs["emergency_position_cap"] == 2
            assert inputs["emergency_position_cap_source"] == "OVERRIDE"
            assert inputs["fund_continuity_position_cap"] == continuity_limit
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    assert broker._cash(OPEN, "ARS") == Decimal("1000000") - Decimal("1000") * opened_count


@pytest.mark.parametrize("handoff_at", [
    "2026-12-09T18:23:00-03:00",
    "2026-12-09T23:57:38-03:00",
    "2026-12-10T00:32:00-03:00",
])
def test_postclose_native_fund_handoff_preserves_and_resumes_all_five_liabilities(
        native, monkeypatch, handoff_at):

    store, broker, clock, reference, publish, tick, _ = native
    funds = ("ADBAICA", "ADBARFA", "CNXPOPA", "CONIOLA", "CONRETO")
    assets = frozen_native_assets()
    marks = frozen_histories()
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    reference.unlink()
    for symbol in funds:
        publish(price=marks[symbol]["2026-12-04"]["nav"], symbol=symbol, description=assets[symbol]["description"])
    opened = tick()
    statuses = {row["symbol"]: row["state"] for row in opened["instrument_results"]}
    reasons = {row["symbol"]: row["code"] for row in opened["instrument_results"]}
    assert statuses == dict.fromkeys(funds, "SUBSCRIBE_REQUESTED"), reasons
    lifecycle_ids = [runtime.PREFIX + OPEN[:10] + ":" + symbol for symbol in funds]
    opening_cash = broker._cash(OPEN, "ARS")
    assert opening_cash < Decimal("1000000")
    clock[0] = handoff_at
    cutoff = datetime.fromisoformat(clock[0])
    pending = tick()
    expected_code = "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV"
    assert pending["code"] == expected_code
    for row in pending["instrument_results"]:
        assert row["state"] == "SUBSCRIBE_REQUESTED"
        assert row["code"] == expected_code
        assert row["lifecycle_state"] == "SUBSCRIBE_REQUESTED"
        assert row["expected_valuation_date"] == OPEN[:10]

    class HostClock(datetime):
        @classmethod
        def now(cls, tz):
            return cutoff.astimezone(tz)

    monkeypatch.setattr(host, "datetime", HostClock)
    path = Path(store.path)
    before = host.database_snapshot(path)
    with host.paper_exit_handoff(path, before, allow_native_fund_handoff=True) as carried:
        assert carried == len(funds)
        assert all(states(store, key) == ["SUBSCRIBE_REQUESTED"] for key in lifecycle_ids)
        with store.connect() as writer:
            writer.execute("PRAGMA busy_timeout=0")
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                writer.execute("BEGIN IMMEDIATE")
    assert host.database_snapshot(path) == before
    assert broker._cash(clock[0], "ARS") == opening_cash

    clock[0] = "2026-12-10T12:00:00-03:00"
    for symbol in funds:
        publish("2026-12-09", "10", symbol=symbol, description=assets[symbol]["description"])
    restarted = PaperStore(store.path)
    resumed = runtime.run_tick(restarted, datetime.fromisoformat(clock[0]))
    assert {row["symbol"]: row["state"] for row in resumed["instrument_results"]} == dict.fromkeys(funds, "SETTLED")
    assert all(states(restarted, key) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"]
               for key in lifecycle_ids)
    assert broker._cash(clock[0], "ARS") == opening_cash
    assert host.database_snapshot(path) == before

    requested = {row["symbol"]: row for row in tick()["instrument_results"]}
    waiting = {row["symbol"]: row for row in tick()["instrument_results"]}
    with store.connect() as connection:
        assert host.pending_native_fund_handoff(connection, datetime.fromisoformat(clock[0])) == 5
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_OPEN_FUND_WINDOW"):
            host.pending_native_fund_handoff(connection, datetime.fromisoformat("2026-12-11T10:30:00-03:00"))
    for symbol in funds:
        assert requested[symbol]["state"] == "REDEEM_REQUESTED"
        assert waiting[symbol]["code"] == "FCI_NATIVE_PAPER_REDEMPTION_WAITING_WINDOW"
        assert waiting[symbol]["expected_valuation_date"] == "2026-12-10"
        assert waiting[symbol]["redemption_due_date"] == ("2026-12-10" if symbol == "ADBARFA" else "2026-12-11")
        assert waiting[symbol]["redemption_earliest_settlement_date"] == waiting[symbol]["redemption_due_date"]
    assert broker._cash(clock[0], "ARS") == opening_cash

    clock[0] = "2026-12-11T10:00:00-03:00"
    missing = {row["symbol"]: row for row in tick()["instrument_results"]}
    for symbol in funds:
        assert missing[symbol]["code"] == "FCI_NATIVE_PAPER_REDEMPTION_WAITING_NAV"
        assert missing[symbol]["lifecycle_state"] == "REDEEM_REQUESTED"
        assert missing[symbol]["expected_valuation_date"] == "2026-12-10"
        publish("2026-12-10", "11", symbol=symbol, description=assets[symbol]["description"])
    assert broker._cash(clock[0], "ARS") == opening_cash

    credited = {row["symbol"]: row for row in tick()["instrument_results"]}
    paid = Decimal("1000000") - opening_cash
    closing_cash = opening_cash + (paid * Decimal("1.10")).quantize(Decimal("0.01"))
    assert broker._cash(clock[0], "ARS") == closing_cash
    executor = lifecycle.FamilyPaperExecutor(PaperStore(store.path))
    for symbol, key in zip(funds, lifecycle_ids):
        assert credited[symbol]["state"] == "REDEEMED"
        assert executor.advance_native_fund(key)["idempotent"]
        assert states(store, key).count("REDEEMED") == 1
    assert broker._cash(clock[0], "ARS") == closing_cash


def test_subscription_missing_nav_requires_a_verified_empty_read_for_its_date(native):
    store, broker, clock, path, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T10:00:00-03:00"
    day = date.fromisoformat(OPEN[:10])
    ref = publish(empty=True)
    waiting = "FCI_NATIVE_PAPER_SUBSCRIPTION_WAITING_NAV"
    assert tick()["code"] == waiting  # A generic refresh is separate from the exact-date lookup.

    identity = {"symbol": SYMBOL, "market": "BCBA", "currency": "ARS"}
    ref["fci_nav_reads"][SYMBOL] = {**identity, "requested_valuation_date": day.isoformat(),
        "state": "DEFERRED", "stage": "DAILY_BARS", "attempted_at": clock[0],
        "scope": "SHARED_SOURCE", "retry_policy": "NEXT_NORMAL_COLLECTOR_TICK"}
    path.write_text(json.dumps(ref))
    assert tick()["code"] == waiting

    clock[0] = "2026-12-10T11:05:00-03:00"
    exact = market_capture({**identity, "type": "FCI", "description": DESCRIPTION},
                           {**identity, "bars": [], "total_bars": 0}, day, day,
                           received_at=datetime.fromisoformat(clock[0]))
    ref["fci_nav_histories"][SYMBOL] = merge_history(ref["fci_nav_histories"][SYMBOL], exact)
    exact_read = {**identity, "requested_valuation_date": day.isoformat(), "state": "NO_BARS_RETURNED",
                  "stage": "DAILY_BARS", "attempted_at": clock[0], "response_sha256": "0" * 64}
    ref["fci_nav_reads"][SYMBOL] = exact_read
    path.write_text(json.dumps(ref))
    assert tick()["code"] == waiting  # The exact receipt must bind to the captured response.

    exact_read["response_sha256"] = exact["last_response_sha256"]
    path.write_text(json.dumps(ref))
    result = tick()["instrument_results"][0]
    assert result["code"] == "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"
    assert result["state"] == "HOLD"
    assert result["expected_valuation_date"] == day.isoformat()
    assert result["lifecycle_id"] == KEY
    assert result["lifecycle_state"] == "SUBSCRIBE_REQUESTED"
    assert result["nav_valuation_date"] == "2026-12-04"
    assert states(store) == ["SUBSCRIBE_REQUESTED"]
    assert broker._cash(clock[0], "ARS") == Decimal("999000")


def test_due_redemption_intent_does_not_wait_for_an_optional_daily_mark(native):
    store, broker, clock, _, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T16:00:00-03:00"
    publish("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    assert tick()["state"] == "SETTLED"  # The request still has a cutoff.

    clock[0] = "2026-12-11T10:00:00-03:00"
    result = tick()
    assert result["state"] == "REDEEM_REQUESTED"
    assert result["expected_valuation_date"] == "2026-12-11"
    assert "NAV_MARKED" not in states(store)
    assert broker._cash(clock[0], "ARS") == Decimal("999000")

    clock[0] = "2026-12-14T10:00:00-03:00"
    publish("2026-12-10", "20")
    result = tick()
    assert result["state"] == "REDEEM_REQUESTED"
    assert result["code"] == "FCI_NATIVE_PAPER_REDEMPTION_WAITING_NAV"
    assert broker._cash(clock[0], "ARS") == Decimal("999000")
    publish("2026-12-11", "11")
    assert tick()["state"] == "REDEEMED"
    assert broker._cash(clock[0], "ARS") == Decimal("1000100")
    assert states(store).count("REDEEMED") == 1
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("when,settled", [
    ("2026-12-10T09:10:00-03:00", False),
    ("2026-12-10T18:23:00-03:00", False),
    ("2026-12-11T00:32:00-03:00", False),
    ("2026-12-10T09:10:00-03:00", True),
])
def test_postclose_handoff_blocks_preopen_older_and_priced_positions(native, when, settled):

    store, _, clock, _, publish, tick, _ = native
    tick()
    if settled:
        clock[0] = "2026-12-10T00:12:00-03:00"
        publish("2026-12-09", "10")
        assert tick()["state"] == "SETTLED"
    with store.connect() as connection:
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_OPEN_FUND"):
            host.pending_native_fund_handoff(connection, datetime.fromisoformat(when))


def test_postclose_handoff_rejects_a_ledger_clock_after_the_current_instant(native):

    store, _, _, _, _, tick, _ = native
    tick()
    with store.connect() as connection:
        connection.execute("UPDATE paper_family_lifecycle SET updated_at=? WHERE lifecycle_id=?",
                           ("2026-12-09T20:00:00-03:00", KEY))
        with pytest.raises(host.Hold, match="PAPER_EXIT_CONTINUITY_FUND_LEDGER_UNVERIFIED"):
            host.pending_native_fund_handoff(connection, datetime.fromisoformat("2026-12-09T18:23:00-03:00"))


def test_native_entry_uses_real_owner_release_gate_without_spot_go_or_signer(native):
    store, broker, clock, path, publish, tick, directory = native
    assert operator.evaluate_rearm(now=datetime.fromisoformat(OPEN))[0]
    assert not spot_gate.admission_status(now=datetime.fromisoformat(OPEN))[0]
    assert not (directory / runtime.ENTRY).exists()
    assert not (directory / "paper-fci-settlement-authority-v1.json").exists()
    # Exercise the actual scheduled worker route, not just the pure allocator.
    from tests.test_rc6_iol_caucion_book_runtime import _read_tick
    _read_tick(store, datetime.fromisoformat(OPEN))
    assert states(store) == ["SUBSCRIBE_REQUESTED"]
    assert broker._cash(OPEN, "ARS") == Decimal("999000")
    with store.connect() as db:
        detail = json.loads(db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE lifecycle_id=?", (KEY,)).fetchone()[0])
        assert detail["fci_entry_v1"]["paper_policy"]["provenance"] == "RELEASE_PAPER_ASSUMPTIONS_NOT_BROKER_TERMS"
        assert detail["fund_terms"]["broker_subscription_min"] == "NO_VERIFICADO"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_native_cash_nav_rescue_maturity_and_restart_are_idempotent(native):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    store, broker, clock, path, publish, tick, _ = native
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: tick(), range(2)))
    assert sum(row["code"] == "FCI_PAPER_SUBSCRIPTION_RECORDED" for row in results) == 1, results
    assert broker._cash(OPEN, "ARS") == 999000
    risk = portfolio_capacity(broker, "ARS", OPEN, candidate_risk=Decimal("24001"))
    assert risk.open_stop_risk == 1000 and not risk.admitted
    assert states(store) == ["SUBSCRIBE_REQUESTED"]
    clock[0] = "2026-12-10T12:00:00-03:00"
    publish("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    assert tick()["state"] == "REDEEM_REQUESTED"
    assert tick()["state"] == "REDEEM_REQUESTED"
    assert broker._cash(clock[0], "ARS") == 999000
    assert lifecycle.fund_risk_snapshot(store, "ARS", clock[0])["redeeming"] == 1000
    clock[0] = "2026-12-11T09:59:00-03:00"
    publish("2026-12-10", "11")
    assert tick()["state"] == "REDEEM_REQUESTED"
    clock[0] = "2026-12-11T10:00:00-03:00"
    assert tick()["state"] == "REDEEMED"
    assert broker._cash(clock[0], "ARS") == Decimal("1000100")
    assert lifecycle.fund_risk_snapshot(store, "ARS", clock[0])["realized"] == 100
    assert portfolio_capacity(broker, "ARS", clock[0], candidate_risk=Decimal("1")).open_stop_risk == 0
    for _ in range(2):
        # Reopening the same dataset cannot repeat the payment or remove cash.
        reopened = PaperStore(store.path)
        assert lifecycle.fund_cash_effect(reopened, "ARS", clock[0]) == 100
    assert states(store) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED", "REDEEM_REQUESTED", "REDEEMED"]


@pytest.mark.parametrize("fault,expected", [
    ("stale", "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"),
    ("ambiguous", "FCI_NATIVE_IDENTITY_OR_READ_AMBIGUOUS"),
    ("cash", "FCI_STRATEGY_LIABILITY_OR_EXPOSURE_LIMIT"),
    ("unpublished", "FCI_NATIVE_REDEMPTION_TERM_UNPUBLISHED"),
    ("counter", "PAPER_RUNTIME_STATE_NOT_SAFE"),
    ("pause", "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"),
])
def test_native_negative_guards_never_debit(native, fault, expected):
    store, broker, clock, path, publish, tick, directory = native
    ref = json.loads(path.read_text())
    if fault == "stale":
        ref["fci_nav_histories"][SYMBOL]["marks"].clear()
    elif fault == "ambiguous":
        ref["fci_asset_references"][SYMBOL]["description"] = "Another fund class"
    elif fault == "cash":
        with store.connect() as db:
            db.execute("INSERT INTO paper_family_lifecycle VALUES('held','FUTUROS','TEST','ARS','OPEN',?,'-999000','{}')", (OPEN,))
    elif fault == "unpublished":
        publish(symbol="BAVPESA", description="Unpublished Term Fund")
        ref = json.loads(path.read_text())
        for group in ("fci_asset_references", "fci_nav_histories", "fci_nav_reads"):
            del ref[group][SYMBOL]
    elif fault == "counter":
        store.state(mode="PRODUCTION_PAPER", real_orders_sent=1)
    elif fault == "pause":
        (directory / operator.RECEIPT_NAME).unlink()
    path.write_text(json.dumps(ref))
    result = tick()
    assert result["code"] == expected, result
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events WHERE family='FCI'").fetchone()


def test_bad_symbol_and_empty_refresh_do_not_block_healthy_symbol(native):
    store, broker, clock, path, publish, tick, _ = native
    clock[0] = "2026-12-09T13:05:00-03:00"
    ref = publish(empty=True)
    assert ref["fci_nav_histories"][SYMBOL]["marks"]["2026-12-04"]["known_at"] == OPEN
    publish(symbol="BAVPESA", description="Unpublished Term Fund")
    ref = json.loads(path.read_text())
    ref["fci_asset_references"]["BROKEN"] = None
    path.write_text(json.dumps(ref))
    result = tick()
    per_symbol = {row["symbol"]: row for row in result["instrument_results"]}
    assert per_symbol[SYMBOL]["state"] == "SUBSCRIBE_REQUESTED"
    assert per_symbol["BAVPESA"]["code"] == "FCI_NATIVE_REDEMPTION_TERM_UNPUBLISHED"
    assert per_symbol["BROKEN"]["code"] == "FCI_NATIVE_IDENTITY_OR_HISTORY_MISSING"
    assert broker._cash(clock[0], "ARS") == 999000
    clock[0] = "2026-12-10T12:00:00-03:00"
    ref = publish("2026-12-09", "10")
    ref["fci_asset_references"].update({"AAA" + str(index): None for index in range(65)})
    path.write_text(json.dumps(ref))
    report = tick()
    assert report["instrument_results"][0]["symbol"] == SYMBOL
    assert report["instrument_results"][0]["state"] == "SETTLED"
    assert len(report["instrument_results"]) <= 64 and report["unevaluated_instruments"] > 0


def test_holiday_payment_waits_for_business_day_and_verified_redemption_nav(native):
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    store, broker, clock, path, publish, tick, _ = native
    clock[0] = "2026-12-22T13:00:00-03:00"
    path.unlink()
    publish("2026-12-21", "10")
    key = runtime.PREFIX + clock[0][:10] + ":" + SYMBOL
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-23T12:00:00-03:00"
    publish("2026-12-22", "10")
    assert tick()["state"] == "SETTLED"
    assert tick()["state"] == "REDEEM_REQUESTED"
    clock[0] = "2026-12-25T12:00:00-03:00"
    publish("2026-12-23", "9.9")
    assert tick()["state"] == "REDEEM_REQUESTED"
    assert broker._cash(clock[0], "ARS") == 999000
    clock[0] = "2026-12-28T10:00:00-03:00"
    assert tick()["state"] == "REDEEMED"
    assert states(store, key)[-1] == "REDEEMED"
    assert broker._cash(clock[0], "ARS") == 999990
    risk = portfolio_capacity(broker, "ARS", clock[0], candidate_risk=Decimal("1"))
    assert risk.open_stop_risk == 0 and risk.realized_loss_consumed == 10


def test_native_redemption_cash_tamper_is_rejected_by_canonical_cash_projection(native):
    store, broker, clock, path, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T12:00:00-03:00"
    publish("2026-12-09", "10")
    tick()
    tick()
    clock[0] = "2026-12-11T12:00:00-03:00"
    publish("2026-12-10", "10")
    assert tick()["state"] == "REDEEMED"
    with store.connect() as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount='1001' WHERE lifecycle_id=? AND to_state='REDEEMED'", (KEY,))
    with pytest.raises(ValueError, match="FCI_RUNTIME_REDEMPTION_SOURCE_UNVERIFIED"):
        broker._cash(clock[0], "ARS")


def test_nav_marking_uses_fund_day_and_preserves_rounding_cash(native, monkeypatch):
    store, broker, clock, path, publish, tick, _ = native
    # A different explicit holding policy exercises daily valuation before the
    # scheduled redemption. No source or admission gate is stubbed.
    monkeypatch.setitem(runtime.NATIVE_PAPER_POLICY, "holding_horizon_business_days", 3)
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T12:00:00-03:00"
    publish("2026-12-09", "10.3")
    assert tick()["state"] == "SETTLED"
    snap = lifecycle.fund_risk_snapshot(store, "ARS", clock[0])
    assert snap["exposure"] == 1000 and snap["unrealized"] == 0 and not snap["stale"]
    clock[0] = "2026-12-11T12:00:00-03:00"
    publish("2026-12-10", "10.4")
    assert tick()["state"] == "NAV_MARKED"
    snap = lifecycle.fund_risk_snapshot(store, "ARS", clock[0])
    assert snap["exposure"] > 1000 and snap["unrealized"] == snap["exposure"] - 1000
    assert not snap["stale"] and broker._cash(clock[0], "ARS") == 999000
    before = states(store)
    assert tick()["state"] == "NAV_MARKED"
    assert states(store) == before
    # A later source conflict cannot rewrite the already recorded decision.
    ref = json.loads(path.read_text())
    ref["fci_nav_histories"][SYMBOL]["marks"]["2026-12-10"]["conflict_known_at"] = clock[0]
    path.write_text(json.dumps(ref))
    assert tick()["code"] == "FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"
    assert states(store) == before and broker._cash(clock[0], "ARS") == 999000
    assert lifecycle.fund_risk_snapshot(store, "ARS", clock[0])["exposure"] == snap["exposure"]


@pytest.mark.parametrize("stage", ["ASSET_INFO", "DAILY_BARS"])
def test_shared_source_deferred_does_not_refresh_or_invalidate_known_fund_nav(native, stage):
    store, broker, clock, path, publish, tick, _ = native
    ref = json.loads(path.read_text())
    known = ref["fci_nav_histories"][SYMBOL]["marks"]["2026-12-04"]["known_at"]
    clock[0] = "2026-12-09T13:05:00-03:00"
    read = {"symbol": SYMBOL, "market": "BCBA", "state": "DEFERRED", "stage": stage,
            "attempted_at": clock[0], "reason": "IOL_GATEWAY_SOURCE_CYCLE_BUDGET_EXHAUSTED",
            "scope": "SHARED_SOURCE", "retry_policy": "NEXT_NORMAL_COLLECTOR_TICK"}
    if stage == "DAILY_BARS":
        read["currency"] = "ARS"
        ref["fci_asset_references"][SYMBOL]["observed_at"] = clock[0]
    else:
        read["requested_currency"] = "ARS"
    ref["fci_nav_reads"][SYMBOL] = read
    path.write_text(json.dumps(ref))
    result = tick()
    assert result["state"] == "SUBSCRIBE_REQUESTED", result
    assert result["instrument_results"][0]["nav_known_at"] == known
    assert broker._cash(clock[0], "ARS") == 999000


def test_native_entry_keeps_more_recent_native_nav_separate_from_settlement_floor(native):
    store, broker, clock, path, publish, tick, _ = native
    ref = publish("2026-12-07", "13")
    # No synthetic/exact BYMA-floor bar is required when a more recent
    # causal native NAV is the only valuation the provider actually returned.
    del ref["fci_nav_histories"][SYMBOL]["marks"]["2026-12-04"]
    path.write_text(json.dumps(ref))
    result = tick()
    assert result["state"] == "SUBSCRIBE_REQUESTED", result
    with store.connect() as db:
        entry = json.loads(db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE lifecycle_id=?", (KEY,)).fetchone()[0])["fci_entry_v1"]
    assert entry["mark"]["valuation_date"] == "2026-12-07" and entry["mark"]["nav"] == "13"
    assert entry["source_min_required_date"] == "2026-12-04"
    assert entry["paper_policy"]["nav_reference_model"] == "LAST_KNOWN_NAV_PAPER_MODEL"
    assert broker._cash(clock[0], "ARS") == 999000


def test_native_marking_keeps_nonsettlement_nav_but_redemption_day_remains_exact(native, monkeypatch):
    store, broker, clock, path, publish, tick, _ = native
    ref = publish("2026-12-07", "13")
    identity = {"symbol": SYMBOL, "description": DESCRIPTION}
    assert runtime._native_mark(ref, identity, date(2026, 12, 4), datetime.fromisoformat(OPEN), latest=True)["valuation_date"] == "2026-12-07"
    with pytest.raises(ValueError, match="FCI_NAV_REQUIRED_VALUATION_DAY_MISSING"):
        runtime._native_mark(ref, identity, date(2026, 12, 5), datetime.fromisoformat(OPEN))
    monkeypatch.setitem(runtime.NATIVE_PAPER_POLICY, "holding_horizon_business_days", 3)
    clock[0] = "2026-12-22T13:00:00-03:00"
    path.unlink()
    publish("2026-12-21", "10")
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-23T12:00:00-03:00"
    publish("2026-12-22", "10")
    assert tick()["state"] == "SETTLED"
    clock[0] = "2026-12-28T12:00:00-03:00"
    publish("2026-12-23", "10.1")
    publish("2026-12-24", "10.2")
    result = tick()
    assert result["state"] == "NAV_MARKED", result
    key = runtime.PREFIX + "2026-12-22:" + SYMBOL
    with store.connect() as db:
        detail = json.loads(db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE lifecycle_id=? AND to_state='NAV_MARKED'", (key,)).fetchone()[0])
    assert detail["mark"]["valuation_date"] == "2026-12-24"
    assert not lifecycle.fund_risk_snapshot(store, "ARS", clock[0])["stale"]

def test_delayed_nav_handoff_tracks_valuation_day_and_rejects_silent_revisions(native):
    store, _, clock, _, publish, tick, _ = native
    tick()
    clock[0] = "2026-12-10T00:12:00-03:00"
    publish("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    with store.connect() as db:
        assert host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-10T00:32:00-03:00")) == 1
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=json_set(detail_json, '$.mark.nav','11') WHERE to_state='NAV_APPLIED'")
        with pytest.raises(host.Hold):
            host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-10T00:32:00-03:00"))


def test_friday_valuation_settled_on_saturday_preserves_monday_rescue(native):
    store, _, clock, _, publish, tick, _ = native
    clock[0] = "2026-12-11T11:00:00-03:00"
    publish("2026-12-10", "10")
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-12T00:47:49-03:00"
    publish("2026-12-11", "11")
    assert tick()["state"] == "SETTLED"
    with store.connect() as db:
        for t in ("12T09:42", "12T13:00", "13T23:55", "14T09:04"):
            assert host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-" + t + ":00-03:00")) == 1
        with pytest.raises(host.Hold, match="OPEN_FUND_WINDOW"):
            host.pending_native_fund_handoff(db, datetime.fromisoformat("2026-12-14T09:05:00-03:00"))
    assert tick("2026-12-14T10:15:00-03:00")["state"] == "REDEEM_REQUESTED"


def test_rejected_clock_reaches_real_worker_and_treasury_before_settlement(native):
    from rc6_fund_nav_history import (EXACT_NAV_WINDOW_POLICY, NAV_CLOCK_REJECTED, confirm_historical_nav,
                                      nav_bar_digest)
    from rc6_iol_daily_bar import DAILY_BAR_POLICY_VERSION
    from rc6_iol_family_reference import _FundCloseRejected
    from rc6_trader_dashboard.fund_movements import render_movements
    from rc6_trader_dashboard.projection import Projection, Store

    symbol = "ADBARFA"
    store, broker, clock, path, publish, tick, _ = native
    path.unlink()
    description = frozen_native_assets()[symbol]["description"]
    publish("2026-12-04", frozen_histories()[symbol]["2026-12-04"]["nav"],
            symbol=symbol, description=description)
    entered = tick()
    assert entered["state"] == "SUBSCRIBE_REQUESTED"
    key = entered["lifecycle_id"]
    ref = json.loads(path.read_text())
    identity = dict(symbol=symbol, market="BCBA", currency="ARS")
    now = datetime.fromisoformat("2026-12-10T00:38:28-03:00")
    day = datetime.fromisoformat(clock[0]).date()
    ref["fci_nav_reads"][symbol] = dict(identity, state="READ_FAILED", reason=NAV_CLOCK_REJECTED,
        stage="DAILY_BARS", attempted_at=now.isoformat(), requested_valuation_date=day.isoformat(),
        normalization_policy=DAILY_BAR_POLICY_VERSION, nav_window_policy=EXACT_NAV_WINDOW_POLICY)
    path.write_text(json.dumps(ref))
    cash = broker._cash(clock[0], "ARS")
    pending = tick(now.isoformat())
    assert pending["nav_attempt_reason"] == NAV_CLOCK_REJECTED
    assert states(store, key) == ["SUBSCRIBE_REQUESTED"] and broker._cash(clock[0], "ARS") == cash
    with Store(Path(store.path), now=now) as reader:
        html = render_movements(Projection(reader), pending)
        assert "no acredita el cierre del 09/12" in html and "Se conserva el importe comprometido" in html
        assert not reader.errors

    later = now + timedelta(hours=1)
    closing = datetime.fromisoformat(f"{day}T17:48:52-03:00")
    asset = dict(identity, type="FCI", description=description)
    response = dict(identity, bars=[bar(closing, "10.21")], total_bars=1)
    first = market_capture(asset, response, day, day, received_at=now)
    read = ref["fci_nav_reads"][symbol]
    read["nav_close_rejection"] = _FundCloseRejected(day, closing, now, first["last_response_sha256"],
        nav_bar_digest(symbol, "ARS", first["marks"][day.isoformat()])).proof
    observed = market_capture(asset, response, day, day, received_at=later)
    mark = observed["marks"][day.isoformat()]
    observed["marks"][day.isoformat()] = confirm_historical_nav(read, symbol, "ARS", mark)
    histories = ref["fci_nav_histories"]
    histories[symbol] = merge_history(histories[symbol], observed)
    ref["fci_nav_reads"][symbol] = dict(identity, state="BARS_OBSERVED", stage="DAILY_BARS",
        attempted_at=later.isoformat(), response_sha256=observed["last_response_sha256"],
        requested_valuation_date=day.isoformat())
    path.write_text(json.dumps(ref))
    resumed = tick(later.isoformat())
    assert resumed["state"] == "SETTLED" and "nav_attempt_reason" not in resumed
    tick()
    assert states(store, key) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"]
    assert broker._cash(clock[0], "ARS") == cash
    with Store(Path(store.path), now=later) as reader:
        html = render_movements(Projection(reader), resumed)
        assert "17:48:52 ART" in html and "00:38:28 ART" in html and "01:38:28 ART" in html
        assert "Primera lectura del valor" in html and not reader.errors
    with store.connect() as db:
        replay = runtime.validate_native_lifecycle(db, key, later)
        assert replay["state"] == "SETTLED" and replay["mark"]["nav"] == "10.21"
        db.execute("""UPDATE paper_family_lifecycle_events SET detail_json=json_set(detail_json,
                      '$.mark.nav_confirmation.bar_sha256', 'invalid') WHERE to_state='SETTLED'""")
        with pytest.raises(ValueError, match="FCI_NATIVE_MARK_INVALID"):
            runtime.validate_native_lifecycle(db, key, later)


def _transfer(store):
    import hashlib

    home = host.private_dir(Path(store.path).parent / "handoff-owner")
    owner = host.Identity(os.getuid(), os.getgid(), "paper", home)
    host.private_dir(owner.state)
    source = dict(source_sha="a" * 40, source_tree="b" * 40, image_id="sha256:" + "c" * 64,
                  operating_mode="PRODUCTION_PAPER", execution_mode="SIMULATION")
    release_path = owner.state / "releases" / source["source_sha"] / "release.json"
    host.write_json(release_path, dict(source, schema="porota.release.v1", real_order_capability="BLOCKED",
                                       real_orders_sent_required=0))
    current = dict(source, schema="porota.rootless.deploy.v1", attempt="101-1", market_provider="IOL_REST",
                   roles=dict(observer="1" * 64, dashboard="2" * 64, shadow="3" * 64), shadow_isolated=True,
                   real_orders_sent=0, state="VALIDADO_RUNTIME", database=host.database_snapshot(Path(store.path)),
                   release_manifest_sha256=hashlib.sha256(release_path.read_bytes()).hexdigest())
    host.write_json(owner.state / "current.json", current)
    successor = dict(attempt="102-1", market_provider="IOL_REST", source_sha="d" * 40, source_tree="e" * 40,
                     image_id="sha256:" + "f" * 64)
    return host.NativeFundTransfer(owner, current, successor)


def test_native_owner_proves_release_dataset_and_delayed_debit_even_after_spot_close(native):
    from dataclasses import replace

    store, _, clock, _, publish, tick, _ = native
    clock[0] = "2026-12-14T10:04:00-03:00"
    publish("2026-12-11", "10")
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    previous = _transfer(store)
    at = datetime.fromisoformat("2026-12-15T10:32:00-03:00")
    with store.connect() as db:
        for instant in (at, at.replace(hour=13, minute=52), at.replace(hour=17, minute=0), at+timedelta(days=1)):
            assert host.pending_native_fund_handoff(db, instant, predecessor=previous) == 1
        for field in previous.current:
            with pytest.raises(host.Hold, match="FUND_OWNER_UNVERIFIED"):
                host.pending_native_fund_handoff(db, at, predecessor=replace(
                    previous, current={**previous.current, field: None}))
        for field in previous.successor:
            with pytest.raises(host.Hold, match="FUND_OWNER_UNVERIFIED"):
                host.pending_native_fund_handoff(db, at, predecessor=replace(
                    previous, successor={**previous.successor, field: None}))
        with pytest.raises(host.Hold, match="FUND_OWNER_UNVERIFIED"):
            host.pending_native_fund_handoff(db, at, predecessor=previous.current)
        wrong_db = dict(previous.current, database={**previous.current["database"], "inode": 0})
        host.write_json(previous.identity.state / "current.json", wrong_db)
        with pytest.raises(host.Hold, match="FUND_OWNER_UNVERIFIED"):
            host.pending_native_fund_handoff(db, at, predecessor=replace(previous, current=wrong_db))
        host.write_json(previous.identity.state / "current.json", previous.current)
        db.execute("UPDATE paper_family_lifecycle SET ledger_total='0' WHERE family='FCI'")
        with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
            host.pending_native_fund_handoff(db, at, predecessor=previous)
        db.rollback()
        release = previous.identity.state / "releases" / previous.current["source_sha"] / "release.json"
        host.write_json(release, {"real_order_capability": "UNKNOWN"})
        with pytest.raises(host.Hold, match="MANIFEST_CHANGED"):
            host.pending_native_fund_handoff(db, at, predecessor=previous)


def test_native_settled_owner_protects_due_redemption_until_its_own_cutoff(native):
    store, _, clock, _, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-09T19:21:00-03:00"
    publish("2026-12-09", "12.827")
    assert tick()["state"] == "SETTLED"
    previous = _transfer(store)
    with store.connect() as db:
        for hhmm in ("10:25", "13:19", "14:00", "15:01", "17:30"):
            at = datetime.fromisoformat("2026-12-10T" + hhmm + ":00-03:00")
            assert host.pending_native_fund_handoff(db, at, predecessor=previous) == 1
        for hhmm in ("13:20", "13:59"):
            at = datetime.fromisoformat("2026-12-10T" + hhmm + ":00-03:00")
            with pytest.raises(host.Hold, match="FUND_WINDOW"):
                host.pending_native_fund_handoff(db, at, predecessor=previous)


def test_native_owner_handoff_pending_due_and_settled_preserves_cash_and_writer(native, monkeypatch):
    store, broker, clock, _, publish, tick, _ = native
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    clock[0] = "2026-12-11T10:10:00-03:00"
    publish("2026-12-10", "10")
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    key = runtime.PREFIX + "2026-12-11:" + SYMBOL
    clock[0] = "2026-12-14T10:10:00-03:00"
    publish("2026-12-11", "11")
    assert tick()["state"] == "SETTLED"
    assert tick()["state"] == "REDEEM_REQUESTED"
    assets = frozen_native_assets()
    for symbol in ("ADBAICA", "ADBARFA"):
        publish("2026-12-11", "10", symbol=symbol, description=assets[symbol]["description"])
    tick()
    clock[0] = "2026-12-14T19:30:00-03:00"
    publish("2026-12-14", "12")
    publish("2026-12-14", "10", symbol="ADBAICA", description=assets["ADBAICA"]["description"])
    tick()
    clock[0] = "2026-12-15T09:53:00-03:00"
    before = broker._cash(clock[0], "ARS")
    path = Path(store.path)
    identity = host.database_snapshot(path)

    class HostClock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.fromisoformat(clock[0]).astimezone(tz)

    monkeypatch.setattr(host, "datetime", HostClock)
    with pytest.raises(host.Hold, match="OPEN_FUND_WINDOW"):
        with host.paper_exit_handoff(path, identity, allow_native_fund_handoff=True, read_only=True):
            pytest.fail("Unscoped owner change")
    previous = _transfer(store)
    for read_only in (True, False):
        counts, report = {}, {}
        with host.paper_exit_handoff(path, identity, allow_native_fund_handoff=True, read_only=read_only,
                                    predecessor=previous, carried_by_state=counts,
                                    transfer_receipt=report) as carried:
            assert carried == 3 and counts == dict(SUBSCRIBE_REQUESTED=1, SETTLED=1, REDEEM_REQUESTED=1)
            assert report["fund_handoff_policy"] == "RC6_NATIVE_PAPER_JOURNAL_V1"
            assert report["predecessor_attempt"] == previous.current["attempt"]
            assert report["predecessor_source_sha"] == previous.current["source_sha"]
            assert report["due_within_handoff_t1"] == report["prior_date_subscriptions"] == 1
            assert report["native_events"] == 10 and len(report["native_ledger_sha256"]) == 64
            if not read_only:
                with store.connect() as writer:
                    writer.execute("PRAGMA busy_timeout=0")
                    with pytest.raises(sqlite3.OperationalError, match="locked"):
                        writer.execute("BEGIN IMMEDIATE")
    assert broker._cash(clock[0], "ARS") == before
    assert states(store, key)[-1] == "REDEEM_REQUESTED"
    tick()
    assert broker._cash(clock[0], "ARS") == before
    tick("2026-12-15T10:00:01-03:00")
    assert states(store, key).count("REDEEMED") == 1
    assert broker._cash(clock[0], "ARS") > before
    pending = runtime.PREFIX + "2026-12-14:ADBARFA"
    assert states(store, pending) == ["SUBSCRIBE_REQUESTED"]
    with store.connect() as db:
        assert host.pending_native_fund_handoff(db, datetime.fromisoformat(clock[0]),
                                                predecessor=previous) == 2
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    # The successor has legitimately appended a redemption, but rewriting
    # an earlier event must fail even when all recomputed totals still match.
    assert previous.confirm(path) == report["native_ledger_sha256"]
    with store.connect() as db:
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=detail_json || ' ' "
                   "WHERE lifecycle_id=? AND to_state='SUBSCRIBE_REQUESTED'", (key,))
    with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
        previous.confirm(path)


@pytest.mark.parametrize("count", [5, 7])
def test_same_book_reserves_each_native_subscription_once_before_spot_sizing(
        native, monkeypatch, count):
    """Same signed FCI path for both concentration levels seen on 9–15 December."""
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity

    store, _, _, reference, publish, tick, _ = native
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "1.5")
    assets = frozen_native_assets()
    marks = frozen_histories()
    reference.unlink()
    funds = ("ADBAICA", "ADBARFA", "CNXPOPA", "CONIOLA", "CONRETO", "ADRDOLA", "PRCPPEB")[:count]
    for symbol in funds:
        publish(price=marks[symbol]["2026-12-04"]["nav"], symbol=symbol, description=assets[symbol]["description"])
    results = tick()["instrument_results"]
    assert {r["symbol"]: r["state"] for r in results} == dict.fromkeys(funds, "SUBSCRIBE_REQUESTED")
    for _ in range(2):
        # A restart retains the full principal without reserving it a second time.
        broker = broker_from_environment(PaperStore(store.path))
        candidate = portfolio_capacity(broker, "ARS", OPEN, candidate_risk=Decimal("2000"))
        assert candidate.soft_stop_budget == 15000
        assert candidate.open_stop_risk == 2000 * count
        assert candidate.remaining_before_candidate == 15000 - 2000 * count
        assert candidate.admitted is (count == 5)
        assert broker._cash(OPEN, "ARS") == 1000000 - 2000 * count
        with store.connect() as db:
            assert db.execute("SELECT count(*) FROM paper_family_lifecycle_events "
                              "WHERE to_state='SUBSCRIBE_REQUESTED'").fetchone()[0] == count
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    # A synthetic one-unit loss, including the cost of both legs, crosses
    # the threshold while cash still covers the lot. FCI needs no spot GO.
    from dh_paper_dynamic_risk_gate_hf6 import candidate_stop_risk
    for family in ("ACCIONES", "CEDEARS"):
        loss = candidate_stop_risk(broker, entry_price="40000", stop_price="39200",
                                   modeled_stop_fill=Decimal("39200"), quantity=1,
                                   cash_multiplier=1, asset_class=family, currency="ARS")
        assert 1000 < loss < 2000
        projected = portfolio_capacity(broker, "ARS", OPEN, candidate_risk=loss)
        assert projected.admitted is (count == 5)
        assert projected.remaining_before_candidate == candidate.remaining_before_candidate
        assert not spot_gate.admission_status(now=datetime.fromisoformat(OPEN))[0]
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 0


@pytest.mark.parametrize("preexisting", [0, 7])
def test_iol_shared_budget_protects_other_families_without_releasing_unpaid_cash(
        native, monkeypatch, preexisting):
    """#301 book vs the widened PAPER envelope. Keep predecessor commitments intact."""
    from scripts.porota_rootless_host import runtime_environments
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity

    store, _, _, reference, publish, tick, _ = native
    assets = frozen_native_assets()
    histories = frozen_histories()
    reference.unlink()
    symbols = ("ADBAICA", "ADBARFA", "CNXPOPA", "CONIOLA", "CONRETO", "ADRDOLA", "PRCPPEB")
    monkeypatch.setenv("PAPER_RISK_PER_TRADE", "0.002")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "1.5")
    monkeypatch.delenv("PAPER_FCI_MAX_BUDGET_SHARE", raising=False)
    for symbol in symbols:
        publish(price=histories[symbol]["2026-12-04"]["nav"], symbol=symbol,
                description=assets[symbol]["description"])
    if preexisting:
        assert sum(row["state"] == "SUBSCRIBE_REQUESTED" for row in tick()["instrument_results"]) == 7
        publish()  # An additional eligible class cannot roll the concentration forward.
    environment, dashboard = runtime_environments(
        {"PAPER_DAILY_SOFT_STOP_PCT": "1.5", "PAPER_FCI_MAX_BUDGET_SHARE": "1"},
        {"DASHBOARD_ACCESS_TOKEN": "fixture"}, "a"*40, "b"*40, provider="IOL_REST")
    for key, expected in (("PAPER_DAILY_SOFT_STOP_PCT", "2.0"), ("MAX_DAILY_LOSS_PCT", "2.5"),
                          ("PAPER_FCI_MAX_BUDGET_SHARE", "0.50"), ("PAPER_RISK_PER_TRADE", "0.002"),
                          ("PAPER_SCALPING_RISK_PER_TRADE", "0.001")):
        assert environment[key] == dashboard[key] == expected
        monkeypatch.setenv(key, expected)
    for _ in range(2):
        results = tick()["instrument_results"]
        expected_count = preexisting or 5
        assert sum(item["code"] == "FCI_SHARED_RISK_RESERVE" for item in results) == len(results)-expected_count, results
        broker = broker_from_environment(PaperStore(store.path))
        cap = portfolio_capacity(broker, "ARS", OPEN, candidate_risk=Decimal("2000"))
        assert cap.soft_stop_budget == 20000 and cap.open_stop_risk == expected_count * 2000
        assert cap.remaining_before_candidate == 20000 - expected_count * 2000 and cap.admitted
        assert broker._cash(OPEN, "ARS") == 1000000 - expected_count * 2000
        with store.connect() as db:
            rows = db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE to_state='SUBSCRIBE_REQUESTED' ORDER BY rowid").fetchall()
            assert len(rows) == expected_count
            if not preexisting:
                guard = json.loads(rows[-1][0])["fci_entry_v1"]["risk_inputs"]["family_allocation"]
                assert Decimal(guard["principal_before"]) == 8000
                assert Decimal(guard["principal_ceiling"]) == 10000
            assert db.execute("SELECT count(*) FROM paper_family_lifecycle_events WHERE to_state='REDEEMED'").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def _treasury_policy(monkeypatch):
    monkeypatch.setenv("PAPER_FCI_TREASURY_POLICY", "ARS_CLASSIC_T0_REVIEW_V1")
    monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.50")
    monkeypatch.setenv("PAPER_DAILY_SOFT_STOP_PCT", "2.0")


def test_release_limits_automatic_treasury_to_verified_liquid_classes(native, monkeypatch):
    from scripts.porota_rootless_host import runtime_environments
    env, dashboard = runtime_environments({}, {"DASHBOARD_ACCESS_TOKEN": "fixture"}, "a"*40, "b"*40, provider="IOL_REST")
    assert dashboard["PAPER_FCI_TREASURY_POLICY"] == env["PAPER_FCI_TREASURY_POLICY"] == "ARS_CLASSIC_T0_REVIEW_V1"
    _treasury_policy(monkeypatch)
    store, _, clock, reference, publish, tick, _ = native
    reference.unlink()
    clock[0] = "2026-12-09T10:00:00-03:00"
    for symbol in ("ADBARFA", "ADRDOLA", "CONIOLA", "PRCPPEB", "CNXPOPA"):
        publish(price=frozen_histories()[symbol]["2026-12-04"]["nav"], symbol=symbol,
                description=frozen_native_assets()[symbol]["description"])
    assert {item["code"] for item in tick()["instrument_results"]} == {"FCI_TREASURY_AWAIT_SPOT"}
    by_symbol = {item["symbol"]: item["code"] for item in tick(OPEN)["instrument_results"]}
    assert {symbol for symbol, code in by_symbol.items() if code == "FCI_PAPER_SUBSCRIPTION_RECORDED"} == {"ADRDOLA","PRCPPEB"}
    assert {symbol for symbol, code in by_symbol.items() if code == "FCI_TREASURY_CLASS_INELIGIBLE"} == {"CONIOLA","CNXPOPA","ADBARFA"}
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_family_lifecycle").fetchone()[0] == 2


def test_classic_treasury_reviews_daily_without_churning_or_anticipating_the_nav(native, monkeypatch):
    store, broker, clock, reference, publish, tick, _ = native
    _treasury_policy(monkeypatch)
    symbol = "PRCPPEB"
    key = runtime.PREFIX + OPEN[:10] + ":" + symbol
    reference.unlink()
    def quote(day, price):
        publish(day, price, symbol=symbol, description=frozen_native_assets()[symbol]["description"])
    quote("2026-12-04", frozen_histories()[symbol]["2026-12-04"]["nav"])
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T10:00:00-03:00"
    quote("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    cash = broker._cash(clock[0], "ARS")
    assert tick()["code"] == "FCI_TREASURY_KEEP_LIQUID"
    assert tick("2026-12-11T11:00:00-03:00")["code"] == "FCI_TREASURY_REVIEW_NAV_REQUIRED"
    quote("2026-12-10", "10.07")
    assert tick()["code"] == "FCI_TREASURY_KEEP_LIQUID"
    assert tick()["state"] == "NAV_MARKED"
    clock[0] = "2026-12-14T11:00:00-03:00"
    quote("2026-12-11", "9.91")
    result = tick()
    assert result["state"] == "REDEEM_REQUESTED" and result["code"] == "FCI_TREASURY_EXIT_NAV_EROSION"
    assert states(store, key).count("NAV_MARKED") == 2
    assert broker._cash(clock[0], "ARS") == cash
    assert tick("2026-12-14T19:20:00-03:00")["code"] == runtime.REDEMPTION_WAITING_NAV
    quote("2026-12-14", "9.93")
    assert tick()["state"] == "REDEEMED"
    assert broker._cash(clock[0], "ARS") == cash + Decimal("993.00")
    assert states(store, key).count("REDEEMED") == 1


def test_legacy_holding_outside_cash_mandate_exits_for_strategy_and_keeps_payment_guard(native, monkeypatch):
    store, broker, clock, _, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    _treasury_policy(monkeypatch)
    clock[0] = "2026-12-10T10:00:00-03:00"
    publish("2026-12-09","10")
    assert tick()["state"] == "SETTLED"
    assert tick()["code"] == "FCI_TREASURY_EXIT_MANDATE"
    assert broker._cash(clock[0],"ARS") == 999000
    with store.connect() as db:
        event = db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE to_state='REDEEM_REQUESTED'").fetchone()
        assert json.loads(event[0])["review"]["code"] == "FCI_TREASURY_EXIT_MANDATE"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("share", ["NaN", "-1", "0", "1.01", "", None])
def test_invalid_share_never_turns_off_the_active_release_cap(monkeypatch, share):
    from types import SimpleNamespace
    import rc6_fund_treasury as treasury
    _treasury_policy(monkeypatch)
    if share is None:
        monkeypatch.delenv("PAPER_FCI_MAX_BUDGET_SHARE")
    else:
        monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", share)
    with pytest.raises(ValueError, match="FCI_TREASURY_SHARE_INVALID"):
        treasury.family_allocation(Decimal(0), SimpleNamespace(soft_stop_budget=Decimal("20000")), Decimal(1000))


def test_known_identity_and_class_term_are_both_required_for_cash_parking(monkeypatch):
    import rc6_fund_treasury as treasury
    from rc6_fund_nav_history import observed_iol_redemption_terms
    at = datetime.fromisoformat(OPEN)
    _treasury_policy(monkeypatch)
    chan = observed_iol_redemption_terms("ADRDOLA", "ARS", at)
    desc = frozen_native_assets()["ADRDOLA"]["description"]
    with pytest.raises(ValueError, match=treasury.UNKNOWN):
        treasury.classify("ADRDOLA", "unrelated", chan, at)
    with pytest.raises(ValueError, match=treasury.UNSUITABLE):
        treasury.classify("ADRDOLA", desc, {**chan, "business_days": 1}, at)
    with pytest.raises(ValueError, match="FCI_TREASURY_NAV_DECLINING"):
        treasury.entry_filter("ADRDOLA", desc, chan, {"2026-12-03":{"known_at": OPEN, "nav":"20"}},
                              {"valuation_date":"2026-12-04","nav":"19.99"}, at)


@pytest.fixture
def marked(native, monkeypatch):
    store, broker, clock, _, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-09T19:21:00-03:00"
    publish("2026-12-09", "12.85")
    assert tick()["state"] == "SETTLED"
    for now, day, value in ((11, 10, "12.90"), (14, 11, "12.95")):
        # Revalue before the request window. Do not force a redemption.
        clock[0] = f"2026-12-{now}T09:10:00-03:00"
        publish(f"2026-12-{day}", value)
        for _ in range(2):
            result = tick()
            assert result["state"] == "NAV_MARKED", result
    assert states(store) == ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED",
                             "NAV_MARKED", "NAV_MARKED"]
    assert broker._cash(clock[0], "ARS") == Decimal("999000")

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime.fromisoformat(clock[0]).astimezone(tz)

    monkeypatch.setattr(host, "datetime", Clock)
    return native, _transfer(store)


def test_repeated_marks_preserve_writer_until_retirement_and_prefix_after_resume(marked, monkeypatch):
    (store, broker, clock, _, publish, tick, _), previous = marked
    path = Path(store.path)
    snapshot = host.database_snapshot(path)
    with pytest.raises(host.Hold, match="OPEN_FUND"):
        with host.paper_exit_handoff(path, snapshot, read_only=True, allow_native_fund_handoff=True):
            pytest.fail("A marked prior holding needs a verified transfer")
    for read_only in (True, False):
        counts, report = {}, {}
        with host.paper_exit_handoff(path, snapshot, read_only=read_only,
                                    allow_native_fund_handoff=True, predecessor=previous,
                                    carried_by_state=counts, transfer_receipt=report) as carried:
            assert carried == 1 and counts == {"NAV_MARKED": 1}
            assert report["native_events"] == 6
            assert report["prior_date_subscriptions"] == 0
            if not read_only:
                with sqlite3.connect(path, timeout=0) as writer:
                    with pytest.raises(sqlite3.OperationalError, match="locked"):
                        writer.execute("BEGIN IMMEDIATE")
    # Another valuation is a permitted suffix. Changing the earlier journal
    # bytes is forbidden even if total principal and all displayed NAVs match.
    clock[0] = "2026-12-15T09:10:00-03:00"
    publish("2026-12-14", "13")
    assert tick()["state"] == "NAV_MARKED"
    assert previous.confirm(path) == report["native_ledger_sha256"]
    _treasury_policy(monkeypatch)
    # The new profile can request redemption of the legacy class, without
    # spending its units, crediting its proceeds or rewriting the debit.
    assert tick("2026-12-15T10:01:00-03:00")["code"] == "FCI_TREASURY_EXIT_MANDATE"
    assert states(store)[-1] == "REDEEM_REQUESTED"
    assert previous.confirm(path) == report["native_ledger_sha256"]
    assert broker._cash(clock[0], "ARS") == Decimal("999000")
    with store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=detail_json || ' ' "
                   "WHERE event_id=?", (KEY + ":NAV_MARKED:2026-12-10",))
    with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
        previous.confirm(path)


def test_revaluation_honors_cutoff_and_never_authorizes_admin_cancel(marked):
    from scripts.rc6_paper_deploy_preflight import inspect_book
    (store, _, clock, *_), previous = marked
    with store.connect() as db:
        for hhmm in ("13:19", "14:00"):
            at = datetime.fromisoformat("2026-12-14T" + hhmm + ":00-03:00")
            assert host.pending_native_fund_handoff(db, at, predecessor=previous) == 1
        for hhmm in ("13:20", "13:59"):
            at = datetime.fromisoformat("2026-12-14T" + hhmm + ":00-03:00")
            with pytest.raises(host.Hold, match="FUND_WINDOW"):
                host.pending_native_fund_handoff(db, at, predecessor=previous)
    admin = inspect_book(store.path, as_of=clock[0])
    assert admin["status"] == "BLOCKED_RECONCILIATION"
    assert "FCI_SUBSCRIPTION_REDEMPTION_OR_NAV_OUTSTANDING" in admin["reasons"]


@pytest.mark.parametrize("fault", ["missing_mark", "wrong_execution", "missing_execution", "wrong_clock", "repeated_date", "wrong_id"])
def test_repeated_valuation_fails_closed_with_corrupt_history(marked, fault):
    (store, _, clock, *_), previous = marked
    at = datetime.fromisoformat(clock[0])
    with store.connect() as db:
        key = KEY + ":NAV_MARKED:2026-12-10"
        raw, = db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE event_id=?", (key,)).fetchone()
        event = json.loads(raw)
        new_id = key
        if fault == "missing_mark":
            del event["mark"]
            new_id = KEY + ":NAV_MARKED:"
        elif fault == "wrong_execution":
            event["execution"] = "UNKNOWN"
        elif fault == "missing_execution":
            del event["execution"]
        elif fault == "wrong_clock":
            event["mark"]["known_at"] = at.isoformat()
        elif fault == "repeated_date":
            prior, = db.execute("SELECT detail_json FROM paper_family_lifecycle_events WHERE to_state='SETTLED'").fetchone()
            event["mark"] = json.loads(prior)["mark"]
            new_id = KEY + ":NAV_MARKED:2026-12-09"
        elif fault == "wrong_id":
            new_id = KEY + ":NAV_MARKED:2026-12-09"
        db.execute("UPDATE paper_family_lifecycle_events SET detail_json=?, event_id=? WHERE event_id=?",
                   (json.dumps(event), new_id, key))
        if fault != "wrong_id":
            with pytest.raises(ValueError, match="FCI_NATIVE_"):
                runtime.validate_native_lifecycle(db, KEY, at)
        with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
            host.pending_native_fund_handoff(db, at, predecessor=previous)


def test_handoff_count_treats_marked_units_as_a_subset_of_holdings():
    counts = dict(SUBSCRIBE_REQUESTED=2, NAV_MARKED=3, SETTLED=4, REDEEM_REQUESTED=5)
    assert host._fund_handoff_counts(14, counts) == {
        "pending_native_fund_subscriptions": 2, "settled_native_fund_holdings": 7,
        "pending_native_fund_redemptions": 5, "nav_marked_holdings_subset": 3,
    }
    with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
        host._fund_handoff_counts(15, counts)


def manager_for(store, previous, monkeypatch):
    # Only the physical container state is synthetic. Release manifest, DB,
    # observer ID, attempt, exact private owner and origin ledger are real fixtures.
    class Manager(host.Host):
        state = {"Running": True, "Restarting": False}

        def check_role(self, document, role):
            assert role == "observer" and document["roles"][role] == "1" * 64
            return {"State": self.state}

    path = Path(store.path)
    monkeypatch.setattr(host, "DB_RELATIVE", path.name)
    return Manager(path.parent, previous.identity, docker=object())


def test_observer_stopping_after_preflight_does_not_hide_a_corrupt_prior_mark(marked, monkeypatch):
    (store, *_), previous = marked
    manager = manager_for(store, previous, monkeypatch)
    snapshot = host.database_snapshot(store.path)
    with manager.exit_handoff(previous.current, snapshot, same_iol=True, predecessor=previous, read_only=True) as n:
        assert n == 1
    manager.state["Running"] = False
    with store.connect() as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount='1' WHERE event_id=?",
                   (KEY + ":NAV_MARKED:2026-12-10",))
    with pytest.raises(host.Hold, match="FUND_LEDGER_UNVERIFIED"):
        with manager.exit_handoff(previous.current, snapshot, same_iol=True, predecessor=previous):
            pytest.fail("Unverified stopped observer ledger")


def test_stopped_fix_forward_requires_full_manifest_and_a_fresh_stopped_check(marked, monkeypatch):
    (store, _, clock, *_), previous = marked
    manager = manager_for(store, previous, monkeypatch)
    snapshot = host.database_snapshot(store.path)
    owner_path = previous.identity.state / "current.json"
    previous.current.update(state="NO_VERIFICADO", fix_forward_ready=True)
    host.write_json(owner_path, previous.current)

    def handoff(**options):
        return manager.exit_handoff(previous.current, snapshot, same_iol=True, predecessor=previous, **options)

    # The public API never certifies the stopped predecessor or rearms it.
    with pytest.raises(host.Hold, match="CURRENT_RELEASE_UNVERIFIED"):
        host.read_release_state(previous.identity)
    with pytest.raises(host.Hold, match="CURRENT_RELEASE_UNVERIFIED"):
        with handoff(read_only=True):
            pytest.fail("Running observer has no stopped recovery path")

    manager.state["Running"] = False
    previous.current["fix_forward_ready"] = False
    host.write_json(owner_path, previous.current)
    with pytest.raises(host.Hold, match="CURRENT_RELEASE_UNVERIFIED"):
        with handoff(read_only=True):
            pytest.fail("An incomplete failed attempt cannot transfer")
    previous.current["fix_forward_ready"] = True
    host.write_json(owner_path, previous.current)
    cutover = handoff()
    manager.state["Restarting"] = True
    with pytest.raises(host.Hold, match="OBSERVER_UNVERIFIED"):
        with cutover:
            pytest.fail("Observer restarted before the writer lock")
    manager.state["Restarting"] = False

    # A failed predecessor remains subject to the same redemption cutoff.
    clock[0] = "2026-12-14T13:35:00-03:00"
    with pytest.raises(host.Hold, match="FUND_WINDOW"):
        with handoff():
            pytest.fail("Crossed the redemption cutoff")
    clock[0] = "2026-12-14T14:12:00-03:00"
    for read_only in (True, False):
        report, counts = {}, {}
        with handoff(read_only=read_only, transfer_receipt=report, carried_by_state=counts) as n:
            assert n == 1 and counts == {"NAV_MARKED": 1}
            assert report["stopped_observer_rechecked"] is True
            if not read_only:
                with sqlite3.connect(store.path, timeout=0) as writer:
                    with pytest.raises(sqlite3.OperationalError, match="locked"):
                        writer.execute("BEGIN IMMEDIATE")
    assert previous.confirm(store.path) == report["native_ledger_sha256"]
    release = previous.identity.state / "releases" / previous.current["source_sha"] / "release.json"
    host.write_json(release, {"real_order_capability": "UNKNOWN"})
    with pytest.raises(host.Hold, match="MANIFEST_CHANGED"):
        with handoff():
            pytest.fail("Unverified release bytes")


def test_stopped_without_funds_keeps_recovery_and_does_not_claim_a_flat_book(native, monkeypatch):
    store, *_ = native
    previous = _transfer(store)
    manager = manager_for(store, previous, monkeypatch)
    manager.state["Running"] = False
    report = {}
    with manager.exit_handoff(previous.current, host.database_snapshot(store.path), same_iol=True,
                              predecessor=previous, transfer_receipt=report) as n:
        assert n is None and report == {}


def test_production_profile_missing_treasury_policy_cannot_restore_clock_sales(monkeypatch):
    import rc6_fund_treasury as treasury
    monkeypatch.setenv("DASHBOARD_OPERATION_MODE", "PRODUCTION_PAPER")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.delenv("PAPER_FCI_TREASURY_POLICY", raising=False)
    with pytest.raises(ValueError, match="FCI_TREASURY_POLICY_INVALID"):
        treasury.enabled()


def test_treasury_trim_only_once_when_other_units_are_already_leaving(native, monkeypatch):
    store, broker, clock, path, publish, tick, _ = native
    _treasury_policy(monkeypatch)
    path.unlink()
    symbols = ("ADRDOLA", "PRCPPEB")
    for symbol in symbols:
        publish(price=frozen_histories()[symbol]["2026-12-04"]["nav"], symbol=symbol,
                description=frozen_native_assets()[symbol]["description"])
    assert all(item["state"] == "SUBSCRIBE_REQUESTED" for item in tick()["instrument_results"])
    clock[0] = "2026-12-10T11:00:00-03:00"
    for symbol in symbols:
        publish("2026-12-09", "10", symbol=symbol, description=frozen_native_assets()[symbol]["description"])
    assert all(item["state"] == "SETTLED" for item in tick()["instrument_results"])
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    active = broker_from_environment(PaperStore(store.path))
    cap = portfolio_capacity(active, "ARS", clock[0], candidate_risk=Decimal("1000"))
    assert cap.soft_stop_budget == 20000
    monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.05")
    first = tick()["instrument_results"]
    assert sorted(item["code"] for item in first) == ["FCI_TREASURY_EXIT_BUDGET","FCI_TREASURY_KEEP_LIQUID"]
    assert sorted(item["state"] for item in tick()["instrument_results"]) == ["REDEEM_REQUESTED","SETTLED"]
    assert broker._cash(clock[0], "ARS") == 998000
    assert portfolio_capacity(active, "ARS", clock[0], candidate_risk=Decimal("1000")).open_stop_risk == 2000


@pytest.fixture
def treasury_holding(native, monkeypatch):
    """A classic T+0 holding with a dated settlement and unspent liability."""
    store, broker, clock, reference, publish, tick, _ = native
    _treasury_policy(monkeypatch)
    monkeypatch.setenv("DASHBOARD_OPERATION_MODE", "PRODUCTION_PAPER")
    symbol = "PRCPPEB"
    key = runtime.PREFIX + OPEN[:10] + ":" + symbol
    reference.unlink()

    def nav(day, value):
        return publish(day, value, symbol=symbol, description=frozen_native_assets()[symbol]["description"])

    nav("2026-12-04", frozen_histories()[symbol]["2026-12-04"]["nav"])
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-10T10:00:00-03:00"
    nav("2026-12-09", "10")
    assert tick()["state"] == "SETTLED"
    assert tick()["code"] == "FCI_TREASURY_KEEP_LIQUID"
    return store, broker, clock, reference, nav, tick, key


@pytest.mark.parametrize("marked", [False, True])
def test_rebuilt_reference_cannot_reprice_a_previously_booked_nav(treasury_holding, marked):
    store, broker, clock, reference, nav, tick, key = treasury_holding
    day, price = "2026-12-09", "10"
    if marked:
        clock[0] = "2026-12-11T10:00:00-03:00"
        day, price = "2026-12-10", "10.2"
        nav(day, price)
        assert tick()["state"] == "NAV_MARKED"
    before = states(store, key)
    clock[0] = clock[0].replace("10:00:00", "11:31:00")
    # A cold reconstruction cannot see the earlier observation in its own
    # cache. Its otherwise valid lower quote would signal a false impairment.
    reference.unlink()
    nav(day, "9.90")
    assert tick()["code"] == runtime.SAME_DAY_NAV_CONFLICT
    assert states(store, key) == before
    assert broker._cash(clock[0], "ARS") == Decimal("999000")
    with store.connect() as db:
        replay = runtime.validate_native_lifecycle(db, key, clock[0])
        assert Decimal(replay["mark"]["nav"]) == Decimal(price)
    # A different capture time and equivalent decimal are not a revision.
    reference.unlink()
    nav(day, str(Decimal(price).quantize(Decimal("0.0001"))))
    assert tick()["code"] == "FCI_TREASURY_KEEP_LIQUID"
    assert states(store, key) == before


def test_rebuilt_reference_cannot_regress_over_a_newer_nonsettlement_close(treasury_holding):
    store, broker, clock, reference, nav, tick, key = treasury_holding
    clock[0] = "2026-12-14T10:00:00-03:00"
    nav("2026-12-13", "10.20")
    assert tick()["state"] == "NAV_MARKED"
    before = states(store, key)
    # Both dates clear Monday's Friday floor. A cache containing only the
    # Friday bar must not supersede Sunday's already-validated close.
    clock[0] = "2026-12-14T11:31:00-03:00"
    reference.unlink()
    nav("2026-12-11", "9.90")
    assert tick()["code"] == "FCI_TREASURY_REVIEW_NAV_REQUIRED"
    assert states(store, key) == before
    assert broker._cash(clock[0], "ARS") == Decimal("999000")


@pytest.mark.parametrize("trigger", ["cash", "budget", "exact_buffer"])
def test_missing_optional_nav_does_not_hide_independent_redemption_needs(treasury_holding, monkeypatch, trigger):
    store, broker, clock, _, nav, tick, key = treasury_holding
    clock[0] = "2026-12-11T11:00:00-03:00"
    cash = broker._cash(clock[0], "ARS")
    if trigger == "budget":
        # An independent, tighter allocation can be known even when a
        # delayed valuation prevents daily P&L or a new subscription.
        monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.04")
        row = broker_from_environment(store).daily_risk.evaluate(clock[0])["ARS"]
        assert row["state"] == "STALE_MARKS" and Decimal(row["baseline_equity"]) == 1000000
    else:
        # A legacy obligation without a posted cash event stays reserved by
        # obligation_snapshot_from_ledger. Exercise the one-cent boundary.
        reserve = cash - Decimal("1000") + (Decimal(".01") if trigger == "cash" else 0)
        with store.connect() as db:
            db.execute("""INSERT INTO paper_family_lifecycle
                VALUES ('legacy-reserve','FCI','OTHER','ARS','SETTLED',?,?,'{}')""",
                       (clock[0], str(-reserve)))
    result = tick()
    if trigger == "exact_buffer":
        assert result["code"] == "FCI_TREASURY_REVIEW_NAV_REQUIRED"
        assert states(store, key)[-1] == "SETTLED"
        return
    assert result["code"] == "FCI_TREASURY_EXIT_BUDGET"
    assert states(store, key)[-1] == "REDEEM_REQUESTED"
    with store.connect() as db:
        event = db.execute("SELECT metadata_json FROM paper_family_lifecycle WHERE lifecycle_id=?", (key,)).fetchone()
        review = json.loads(event[0])["review"]
        assert review["dated_net"] is None and review["nav_date"] is None
        if trigger == "cash":
            assert Decimal(review["required_cash"]) - Decimal(review["free_cash"]) == Decimal(".01")
        else:
            assert Decimal(review["eligible_principal"]) > Decimal(review["ceiling"])
    # No release from a request, an earlier close, or the passage of time.
    nav("2026-12-10", "10.2")
    assert tick("2026-12-11T19:21:00-03:00")["code"] == runtime.REDEMPTION_WAITING_NAV
    funds = lifecycle.fund_risk_snapshot(store, "ARS", clock[0])
    assert funds["realized"] - funds["cash_effect"] == 1000
    assert broker._cash(clock[0], "ARS") == cash
    nav("2026-12-11", "10.10")
    assert tick()["state"] == "REDEEMED"
    assert states(store, key).count("REDEEM_REQUESTED") == states(store, key).count("REDEEMED") == 1
    assert broker._cash(clock[0], "ARS") == cash + Decimal("1010.00")


@pytest.mark.parametrize("stamp,expected", [
    ("2026-12-16T12:59:59+00:00", "FCI_NATIVE_SUBSCRIPTION_NOT_OPEN"),
    ("2026-12-16T10:00:00-03:00", ""),
    ("2026-12-16T13:59:59-03:00", ""),
    ("2026-12-16T17:00:00+00:00", "FCI_NATIVE_SUBSCRIPTION_CLOSED"),
    ("2026-12-20T09:59:59-03:00", "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN"),
])
def test_native_subscription_clock_is_distinct_from_redemption_and_calendar(stamp, expected):
    now = datetime.fromisoformat(stamp)
    assert runtime._native_session_error(now, runtime.NATIVE_PAPER_POLICY) == expected
    settlement = expected if expected == "FCI_NATIVE_CALENDAR_CLOSED_OR_UNKNOWN" else ""
    assert runtime._native_session_error(now, runtime.NATIVE_PAPER_POLICY, entry=False) == settlement


@pytest.mark.parametrize("hhmm,expected,wording", [
    ("09:28", "FCI_NATIVE_SUBSCRIPTION_NOT_OPEN", "abre a las 10:00 ART"),
    ("14:00", "FCI_NATIVE_SUBSCRIPTION_CLOSED", "cerró a las 14:00 ART"),
])
def test_treasury_explains_native_window_without_placing_a_subscription(tmp_path, monkeypatch, hhmm,
                                                                        expected, wording):
    from rc6_trader_dashboard.projection import Projection, Store
    from rc6_trader_dashboard.views_trading import fund_paper_status

    at = datetime.fromisoformat(f"2026-12-16T{hhmm}:19-03:00")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_ROOT", str(tmp_path))
    monkeypatch.setattr(lifecycle, "_now", at.isoformat)
    monkeypatch.setattr("be_paper_engine.now_iso", at.isoformat)
    ref = dict(schema="rc6-iol-family-reference-v1", source="IOL_REST",
               decision_effect="OBSERVE_ONLY", real_money_authorized=False,
               fci_asset_references={SYMBOL: {"currency": "ARS"}})
    (tmp_path / "iol_family_reference_latest.json").write_text(json.dumps(ref))
    store = PaperStore(str(tmp_path / "paper.db"))
    lifecycle.FamilyPaperExecutor(store)
    receipt = runtime.run_tick(store, at)
    assert receipt["state"] == "HOLD" and receipt["real_routes_used"] == []
    assert receipt["code"] == expected
    assert receipt["instrument_results"][0]["code"] == expected
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_family_lifecycle_events").fetchone()[0] == 0
    with Store(Path(store.path), now=at) as reader:
        html = fund_paper_status(Projection(reader))
        assert f"data-fci-reason='{expected}'" in html and wording in html
        assert "Pasó el corte de suscripción de la clase" not in html
        assert not reader.errors


def test_independent_native_fci_first_page_reconciles_actual_lifecycle_producer(native):
    """Synthetic source only, real native writer and actual read-only producer."""
    from rc6_trader_dashboard.projection import Store
    from scripts.rc6_trader_fci_source_audit import audit_fci_source, acceptable_fci_source

    store, _, clock, _, publish, tick, _ = native
    assert tick()["state"] == "SUBSCRIBE_REQUESTED"
    clock[0] = "2026-12-09T19:10:00-03:00"
    publish("2026-12-09", "12.8302711234567890")
    clock[0] = "2026-12-09T19:15:00-03:00"
    assert tick()["state"] == "SETTLED"
    cut = datetime.fromisoformat(clock[0])
    with Store(Path(store.path), now=cut) as reader:
        proof = audit_fci_source(reader.connection, cut)
        assert proof["state"] == "OBSERVED", proof
        assert proof["active"]["total"] == proof["active"]["matched"] == 1
        assert proof["full_fci_ledger_state"] == "NO_VERIFICADO"
        assert acceptable_fci_source(proof)


# RC6 #323: native UID0 worker integration. The source-product suite retains
# an independent UID1000-compatible mathematical fixture; this same-image
# replay exercises the real owner-gated lifecycle instead of skipping it.
def test_native_rc6_323_fci_prior_nav_gain_remains_in_daily_risk_until_payment(treasury_holding, monkeypatch):
    from decimal import Decimal as D
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    from rc6_paper_family_lifecycle import fund_risk_snapshot, fund_redemption_prior_net
    from rc6_fund_treasury import family_allocation
    store, broker, clock, ref, nav, tick, key = treasury_holding
    clock[0] = '2026-12-11T10:00:00-03:00'
    nav('2026-12-10', '10.20')
    assert tick()['state'] == 'NAV_MARKED'
    # Monday's opening equity includes the immutable gain observed Friday.
    # The new NAV is higher still, but intraday gains must not enlarge reserve.
    clock[0] = '2026-12-14T10:00:00-03:00'
    nav('2026-12-11', '10.30')
    assert tick()['state'] == 'NAV_MARKED'
    now = clock[0]
    risk = broker.daily_risk.evaluate(now)['ARS']
    assert risk['state'] == 'READY'
    with store.connect() as db:
        start = datetime.fromisoformat('2026-12-14T00:00:00-03:00')
        prior_net = fund_redemption_prior_net(db, key, start)
        assert prior_net == D('20')
        funds = fund_risk_snapshot(store, 'ARS', now, connection=db)
        principal = funds['realized'] - funds['cash_effect']
        assert principal == D('1000')
        assert funds['exposure'] == D('1030')
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0
    cap = portfolio_capacity(broker, 'ARS', now)
    assert D(risk['baseline_equity']) == D('1000020')
    assert D(risk['last_equity']) == D('1000030')
    assert cap.open_stop_risk == D('1020'), cap
    old_limit = cap.soft_stop_budget - principal
    assert not portfolio_capacity(broker, 'ARS', now, candidate_risk=old_limit).admitted
    corrected = cap.soft_stop_budget - D('1020')
    assert portfolio_capacity(broker, 'ARS', now, candidate_risk=corrected).admitted
    # Cash and the separate family principal share remain unchanged.
    assert broker._cash(now, 'ARS') == D('999000')
    alloc = family_allocation(principal, cap, D(0))
    assert D(alloc['family_allocation']['principal_before']) == D('1000')

    # Requesting redemption releases neither the daily reserve nor cash.
    monkeypatch.setenv("PAPER_FCI_MAX_BUDGET_SHARE", "0.001")
    clock[0] = '2026-12-14T11:30:00-03:00'
    assert tick()['state'] == 'REDEEM_REQUESTED'
    assert portfolio_capacity(broker, 'ARS', clock[0]).open_stop_risk == D('1020')
    assert broker._cash(clock[0], 'ARS') == D('999000')
    # A lifetime gain of 15 after an opening gain of 20 is today's loss 5.
    clock[0] = '2026-12-14T19:10:00-03:00'
    nav('2026-12-14', '10.15')
    assert tick()['state'] == 'REDEEMED'
    settled = portfolio_capacity(broker, 'ARS', clock[0])
    assert settled.open_stop_risk == D(0)
    assert settled.realized_loss_consumed == D('5')
    assert broker._cash(clock[0], 'ARS') == D('1000015')
    # Fixture deliberately has no USD allocation: preserve that veto and
    # establish currency isolation directly from the independent ledger.
    from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError
    with pytest.raises(ConcurrentRiskGateError, match='DAILY_RISK_NO_CAPITAL'):
        portfolio_capacity(broker, 'USD', clock[0], candidate_risk=D('1'))
    with store.connect() as db:
        usd = fund_risk_snapshot(store, 'USD', clock[0], connection=db)
        assert usd['cash_effect'] == usd['realized'] == usd['exposure'] == 0
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


@pytest.mark.parametrize('bad', [None, 'NaN', 'Infinity'])
def test_native_rc6_323_unverified_opening_basis_holds_capacity_without_releasing_principal(treasury_holding, monkeypatch, bad):
    from decimal import Decimal as D
    from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError, portfolio_capacity
    import rc6_paper_family_lifecycle as lifecycle
    store, broker, clock, _, _, _, key = treasury_holding
    # Isolate only the reserve bridge's use of the already validated prefix.
    # DailyRisk still calls its real code; the held fund is unpaid.
    monkeypatch.setattr(lifecycle, 'fund_redemption_prior_net', lambda *args: bad)
    with pytest.raises(ConcurrentRiskGateError, match='FCI_DAILY_OPENING_BASIS_UNVERIFIED'):
        portfolio_capacity(broker, 'ARS', clock[0], candidate_risk=D('1'))
    assert broker._cash(clock[0], 'ARS') == D('999000')
    with store.connect() as db:
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


@pytest.mark.parametrize('prior', [Decimal('-20'), Decimal(0)])
def test_native_rc6_323_prior_loss_or_zero_does_not_release_original_principal(treasury_holding, monkeypatch, prior):
    from decimal import Decimal as D
    from dh_paper_dynamic_risk_gate_hf6 import portfolio_capacity
    import rc6_paper_family_lifecycle as lifecycle
    store, broker, clock, _, _, _, key = treasury_holding
    monkeypatch.setattr(lifecycle, 'fund_redemption_prior_net', lambda *args: prior)
    cap = portfolio_capacity(broker, 'ARS', clock[0], candidate_risk=D('1'))
    assert cap.open_stop_risk == D('1000')
    assert broker._cash(clock[0], 'ARS') == D('999000')

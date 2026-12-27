from datetime import datetime, timedelta, timezone

from bf_production_paper_observer import _iol_activity_order
from rc6_iol_trade_stream import IOLTradeStreamPool, _receive
from rc6_shadow_runtime import cold_audit
from rc6_shadow_runtime.persistence import (
    EvidenceFiles, LIVE_SELECTION_FILE, LIVE_SELECTION_SCHEMA, digest, read_live_selection,
)


NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def test_websocket_reception_clock_precedes_decode_and_includes_unmatched_trade(monkeypatch):
    from rc6_iol_trade_stream import json

    steps = []
    loads = json.loads

    class Socket:
        def recv(self, *, timeout):
            steps.append("socket")
            return '{"type":"T","code":200}'

    def read_clock():
        steps.append("receive clock")
        return NOW

    def decode(*args, **options):
        steps.append("decode")
        return loads(*args, **options)

    monkeypatch.setattr(json, "loads", decode)
    frame, arrived, decoded_ms = _receive(Socket(), 1, clock=read_clock)
    assert steps == ["socket", "receive clock", "decode"]
    assert frame["type"] == "T" and arrived == NOW
    pool = IOLTradeStreamPool(lambda: None)
    key = ("YPFD", "BCBA", "T1")
    pool.record_trade_activity(key, {"trade_at": (NOW - timedelta(seconds=107)).isoformat(),
        "received_at": (NOW + timedelta(milliseconds=2)).isoformat(), "price": "1", "shares": "1"},
        arrived, decoded_ms)
    timing = pool.trade_latency()
    assert timing["distinct_frames"] == 1
    assert timing["event_to_socket_ms"]["p95"] == 107000
    assert timing["socket_to_callback_ms"]["p95"] == 2


def test_warm_hot_activity_is_scoped_and_deduplicates_a_repeated_frame():
    pool = IOLTradeStreamPool(lambda: None)
    hot, other = ("YPFD", "BCBA", "T1"), ("GGAL", "BCBA", "T1")
    cursor, rows = pool.wait_trade_activity((hot,), None, 0)
    assert not rows
    fact = {"trade_at": NOW.isoformat(), "received_at": NOW.isoformat(),
            "price": "100", "shares": "12", "day_nominals": "40"}
    pool.record_trade_activity(other, fact, NOW, 0)
    pool.record_trade_activity(hot, fact, NOW, 0)
    pool.record_trade_activity(hot, fact, NOW, 0)
    cursor, rows = pool.wait_trade_activity((hot,), cursor, 0)
    assert cursor == 2 and rows == [(hot, NOW, NOW)]
    # Two distinct transactions may have the same second in IOL D.
    pool.record_trade_activity(hot, dict(fact, day_nominals="52"), NOW, 0)
    assert pool.wait_trade_activity((hot,), cursor, 0)[0] == 3


def test_iol_event_reorders_only_an_exact_existing_slot_and_preserves_exit():
    held = ("GGAL", "ACCIONES", "A-24HS")
    warm = ("YPFD", "ACCIONES", "A-24HS")
    discovery = ("MORI", "ACCIONES", "A-24HS")
    chosen = ("YPFD", "ACCIONES", "BYMA", "ARS", "A-24HS")
    plan = {"read_scopes": [
        {"request": held, "identity": ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"),
         "priority": "OPENED_CRITICAL"},
        {"request": warm, "identity": chosen, "priority": "WARM"}]}
    order, hits = _iol_activity_order((discovery, held, warm), plan, [
        {"identity": chosen}, {"identity": ("MORI", "ACCIONES", "BYMA", "USD", "A-24HS")}])
    assert order == (held, warm, discovery)
    assert hits == 1


def test_same_trade_meets_freshness_when_woken_by_stream_event(monkeypatch):
    import bf_production_paper_observer as scanner

    # Identical event and wire cost. The legacy 30s interval spends the
    # remaining freshness waiting for a scan; the stream wakes the same slot.
    age_at_cycle_start = 104
    clock = [4.0]
    monkeypatch.setattr(scanner.time, "monotonic", lambda: clock[0])
    identity = ("YPFD", "ACCIONES", "BYMA", "ARS", "A-24HS")
    request = ("YPFD", "ACCIONES", "A-24HS")
    row = {"identity": list(identity), "trade_at": NOW.isoformat(),
           "received_at": (NOW + timedelta(seconds=108)).isoformat()}

    class Reader:
        def wait_trade_activity(self, keys, *, after, wait_ms):
            assert keys == (identity,) and after == 6 and 0 < wait_ms <= 3500
            clock[0] += 0.2
            return 7, [row]

    plan = {"cadence_seconds": 30, "opening_identities": [request],
            "read_scopes": [{"request": request, "identity": identity, "priority": "HOT"}],
            "iol_rest_budget": {"scanner_calls_per_instrument": 3}}
    cursor, pending = scanner._wait_iol_activity(Reader(), plan, 6, dispatch_started=0,
                                                 metrics={"wire_budget": {"min_interval_seconds": .5}})
    assert cursor == 7 and pending == (row,)
    assert age_at_cycle_start + clock[0] + 2 < 120 < age_at_cycle_start + plan["cadence_seconds"] + 2


def test_slow_scanner_cycle_reads_queued_trade_without_waiting(monkeypatch):
    import bf_production_paper_observer as scanner

    monkeypatch.setattr(scanner.time, "monotonic", lambda: 43.9)
    identity = ("YPFD", "ACCIONES", "BYMA", "ARS", "A-24HS")
    row = {"identity": list(identity)}

    class Reader:
        def wait_trade_activity(self, keys, *, after, wait_ms):
            assert keys == (identity,) and after == 7 and wait_ms == 0
            return 8, [row]

    plan = {"cadence_seconds": 30, "read_scopes": [
        {"request": (identity[0], identity[1], identity[-1]), "identity": identity, "priority": "WARM"}],
        "iol_rest_budget": {"scanner_calls_per_instrument": 3}}
    cursor, pending = scanner._wait_iol_activity(Reader(), plan, 7, dispatch_started=0,
                                                 metrics={"wire_budget": {"min_interval_seconds": .5}})
    assert cursor == 8 and pending == (row,)


def test_live_selection_remains_bounded_and_independent_of_missing_archive(tmp_path, monkeypatch):
    sha, tree = "a" * 40, "b" * 40
    monkeypatch.setenv("POROTA_BUILD_SHA", sha)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", tree)
    report = {"as_of": NOW.isoformat(), "status": "SHADOW_OBSERVING", "phase": "OPEN",
              "mode": "SHADOW", "source_database_effect": "READ_ONLY",
              "factual_execution": "NOT_CALLED", "real_routes": "NOT_CALLED", "real_orders_sent": 0,
              "provider_requests": 0, "engines": {}}
    with EvidenceFiles(tmp_path) as files:
        files.write(LIVE_SELECTION_FILE, {"schema": LIVE_SELECTION_SCHEMA, "report": report,
                    "sha256": digest(report), "source_sha": sha, "source_tree": tree})
    assert read_live_selection(tmp_path, as_of=NOW)["state"] == "LIVE_SELECTION"
    assert read_live_selection(tmp_path, as_of=NOW + timedelta(seconds=121))["state"] == "UNAVAILABLE"
    monkeypatch.setenv("POROTA_BUILD_SHA", "c" * 40)
    assert read_live_selection(tmp_path, as_of=NOW)["state"] == "UNAVAILABLE"


def test_shadow_publishes_live_selection_without_opening_cold_archive(tmp_path, monkeypatch):
    from rc6_shadow_runtime.worker import ShadowRuntime
    from tests.test_rc6_shadow_runtime_wiring import make_store, OPEN, PRE

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, _ = make_store(tmp_path, count=2)
    worker = ShadowRuntime(store.path, evidence_root=tmp_path / "shadow", source_roots=[],
                           spool_audit=True, defer_audit=True)

    def reject_cold_access(*args, **kwargs):
        raise AssertionError("The intraday planner opened the COLD archive")

    monkeypatch.setattr(cold_audit, "Directory", reject_cold_access)
    worker.tick(PRE, live_selection=True)
    report = worker.tick(OPEN, live_selection=True)
    assert report["status"] == "SHADOW_OBSERVING"
    assert read_live_selection(worker.root, as_of=OPEN)["report"] == report
    assert set(report["engines"]) == {"EQUITY_SPOT", "SCALPING"}
    assert not (worker.root / "CURRENT.json").exists()


def test_iol_live_read_keeps_ready_identities_and_fresh_snapshot_window(tmp_path):
    from dataclasses import replace
    from rc6_dynamic_universe.runtime import read_runtime
    from tests.test_rc6_shadow_runtime_wiring import make_store, quote

    store, assets = make_store(tmp_path, count=2)
    with store.connect() as connection:
        connection.execute("UPDATE financial_instrument_catalog SET capability='ready_paper_spot' WHERE ticker='S0'")
        for index in range(20):
            connection.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"COLD{index}", "ACCIONES", "BYMA", "ARS", "A-24HS", "FIXTURE", "fixture",
                 NOW.isoformat(), "test", "AVAILABLE", "READYXPAPER_SPOT", "{}"))
    older = NOW - timedelta(seconds=121)
    recent = NOW - timedelta(seconds=12)
    for at in (older, recent):
        store.add_quote(replace(quote(assets[0], at), metadata_source="IOL_REST"))

    archive = read_runtime(store.path, as_of=NOW, market_provider="IOL_REST")
    live = read_runtime(store.path, as_of=NOW, row_limit=10,
                        market_provider="IOL_REST", live_selection=True)
    assert len(archive["full_catalog"]) == 22 and live["full_catalog"] is None
    assert live["catalog"] == archive["catalog"] and len(live["catalog"]) == 2
    assert [row["source_at"] for row in archive["observations"]] == [recent.isoformat(), older.isoformat()]
    assert [row["source_at"] for row in live["observations"]] == [recent.isoformat()]


def _snapshot_read_fixture(tmp_path):
    from dataclasses import replace
    from bs_instrument_contracts import InstrumentContract
    from tests.test_rc6_shadow_runtime_wiring import make_store, quote
    from decimal import Decimal
    store, assets = make_store(tmp_path, count=2)
    asset = assets[0]
    at = NOW - timedelta(seconds=12)
    contract = InstrumentContract(asset["ticker"], asset["instrument_type"], "ARS", "BYMA",
                                  asset["settlement"], Decimal(1), Decimal(1), "FIXTURE")
    usable = replace(quote(asset, at), metadata_source="IOL_REST", contract=contract,
                     iol_trade_evidence={"identity": list(contract.key), "receipt": "fixture"},
                     iol_native_rest_book={"synthetic": True})
    store.add_quote(usable)
    # Most recent response supersedes even a previously usable book; a
    # different currency must never be chosen as fallback for this identity.
    withdrawn = replace(usable, observed_at=(NOW-timedelta(seconds=1)).isoformat(),
                        bid=Decimal(0), ask=Decimal(0), bid_size=Decimal(0),
                        ask_size=Decimal(0), opening_block_reason="FIXTURE_WITHDRAWN")
    store.add_quote(withdrawn)
    store.add_quote(replace(usable, currency="USD", contract=replace(contract, currency="USD")))
    return store, dict(symbol=asset["ticker"], asset_class=asset["instrument_type"],
                       settlement=asset["settlement"], currency="ARS", market="BYMA")


def _frozen_snapshot_read_result(store, identity, latest_quote_row, quote_from_snapshot):
    from contextlib import closing
    from dataclasses import asdict
    from pathlib import Path
    import sqlite3
    from rc6_dynamic_universe.runtime import read_runtime

    with closing(sqlite3.connect(Path(store.path).as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        row = latest_quote_row(db, identity)
        assert row["id"] == 2
        quote = quote_from_snapshot(row)
        assert quote.opening_block_reason == "FIXTURE_WITHDRAWN"
        assert quote.currency == "ARS" and quote.bid == quote.ask == 0
        assert quote.iol_trade_evidence["receipt"] == "fixture"
        assert latest_quote_row(db, {**identity, "market": "UNKNOWN"}) is None
        assert latest_quote_row(db, {**identity, "currency": "EUR"}) is None
        assert quote_from_snapshot(None) is None
        return {"row_id": row["id"], "quote": asdict(quote),
                "live_read": read_runtime(store.path, as_of=NOW, market_provider="IOL_REST",
                                          live_selection=True, query_budget_seconds=2.0)}


def test_snapshot_read_port_preserves_frozen_quote_and_observation_receipt(tmp_path):
    from be_paper_engine import PaperStore
    from rc6_quote_snapshot_read_contract import latest_quote_row, quote_from_snapshot
    from rc6_dynamic_universe.common import digest
    import sqlite3
    from pathlib import Path
    import pytest

    store, identity = _snapshot_read_fixture(tmp_path)
    # Complete fixture writes before comparing the source bytes.
    with sqlite3.connect(store.path) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = Path(store.path).read_bytes()
    assert PaperStore.latest_quote_row is latest_quote_row
    assert PaperStore.quote_from_snapshot is quote_from_snapshot
    result = _frozen_snapshot_read_result(store, identity, latest_quote_row, quote_from_snapshot)
    assert digest(result) == "0009a26346ddda8131f7e3869ed72b60f62386834eb2ced6abc201cb4194e6bc"
    assert len(result["live_read"]["observations"]) > 0
    assert result["live_read"]["safety"]["real_orders_sent"] == 0
    assert Path(store.path).read_bytes() == before
    with pytest.raises((KeyError, TypeError)):
        quote_from_snapshot({"contract_json": None})

from datetime import datetime, timedelta, timezone

from bf_production_paper_observer import _iol_activity_order
from rc6_iol_trade_stream import IOLTradeStreamPool, _receive


NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def test_websocket_reception_clock_precedes_decode_without_telemetry(monkeypatch):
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
    frame, arrived = _receive(Socket(), 1, clock=read_clock)
    assert steps == ["socket", "receive clock", "decode"]
    assert frame["type"] == "T" and arrived == NOW
    pool = IOLTradeStreamPool(lambda: None)
    key = ("YPFD", "BCBA", "T1")
    fact = {"trade_at": (NOW - timedelta(seconds=107)).isoformat(),
            "received_at": (NOW + timedelta(milliseconds=2)).isoformat(),
            "price": "1", "shares": "1"}
    cursor, rows = pool.wait_trade_activity((key,), None, 0)
    assert (cursor, rows) == (0, ())
    pool.record_trade_activity(key, fact, NOW - timedelta(seconds=108))
    pool.record_trade_activity(key, fact, NOW + timedelta(milliseconds=3))
    assert pool.wait_trade_activity((key,), cursor, 0) == (0, [])
    pool.record_trade_activity(key, fact, arrived)
    assert pool.wait_trade_activity((key,), cursor, 0) == (
        1, [(key, NOW - timedelta(seconds=107), NOW + timedelta(milliseconds=2))])
    assert not hasattr(pool, "_trade_timings")
    assert not hasattr(pool, "trade_latency")


def test_gateway_pool_preserves_health_without_profile():
    from types import SimpleNamespace
    from rc6_iol_market_gateway import IOLMarketGateway

    class Pool:
        def coverage_metrics(self, *, include_keys):
            assert include_keys is False
            return {"catalog_transport_keys": 3, "continuous_desired": 2,
                    "pool_state": "WAITING_FOR_SESSION"}

        def trade_latency(self):
            raise AssertionError("retired diagnostics called")

    result = IOLMarketGateway._trade_pool_metrics(SimpleNamespace(trade_stream=Pool()))
    assert result["catalog_transport_keys"] == 3
    assert result["continuous_desired"] == 2
    assert result["pool_state"] == "WAITING_FOR_SESSION"
    assert "trade_latency" not in result


def test_warm_hot_activity_is_scoped_and_deduplicates_a_repeated_frame():
    pool = IOLTradeStreamPool(lambda: None)
    hot, other = ("YPFD", "BCBA", "T1"), ("GGAL", "BCBA", "T1")
    cursor, rows = pool.wait_trade_activity((hot,), None, 0)
    assert not rows
    fact = {"trade_at": NOW.isoformat(), "received_at": NOW.isoformat(),
            "price": "100", "shares": "12", "day_nominals": "40"}
    pool.record_trade_activity(other, fact, NOW)
    pool.record_trade_activity(hot, fact, NOW)
    pool.record_trade_activity(hot, fact, NOW)
    cursor, rows = pool.wait_trade_activity((hot,), cursor, 0)
    assert cursor == 2 and rows == [(hot, NOW, NOW)]
    # Two distinct transactions may have the same second in IOL D.
    pool.record_trade_activity(hot, dict(fact, day_nominals="52"), NOW)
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






def test_iol_live_read_keeps_ready_identities_and_fresh_snapshot_window(tmp_path):
    from dataclasses import replace
    from rc6_dynamic_universe.runtime import read_runtime
    from tests.rc6_paper_selector_fixtures import make_store, quote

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
    from tests.rc6_paper_selector_fixtures import make_store, quote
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

"""Scanner failures retain their local/provider origin without exception text."""
from decimal import Decimal
import errno
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bf_production_paper_observer as observer
from be_paper_engine import PaperStore, Quote
from iol_rest_readonly_rc6 import IOLRestError
from rc6_ppi_shared_feed import SharedFeedUnavailable


AT = "2026-12-09T14:00:00+00:00"
IDENTITY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
PRIVATE = "private account bearer token /private/account.db"


@pytest.mark.parametrize("error,expected", [
    (OSError(errno.ENOSPC, PRIVATE), "SCANNER_OS_ERROR"),
    (sqlite3.OperationalError(PRIVATE), "SCANNER_SQLITE_ERROR"),
    (sqlite3.IntegrityError(PRIVATE), "SCANNER_SQLITE_ERROR"),
    (TimeoutError(PRIVATE), "SCANNER_TIMEOUT"),
    (ValueError(PRIVATE), "SCANNER_INVALID_INPUT"),
    (RuntimeError(PRIVATE), "SCANNER_INTERNAL_ERROR"),
    (IOLRestError("IOL_REST_HTTP_ERROR", status_code=401), "IOL_HTTP_401"),
    (IOLRestError("IOL_REST_HTTP_ERROR", status_code=403), "IOL_HTTP_403"),
    (IOLRestError("IOL_REST_HTTP_ERROR", status_code=429), "IOL_HTTP_429"),
    (IOLRestError("IOL_LAST_TRADE_CLOCK_UNVERIFIED"), "IOL_LAST_TRADE_CLOCK_UNVERIFIED"),
    (IOLRestError(PRIVATE), "IOL_MARKET_OBSERVATION_FAILED"),
    (SharedFeedUnavailable(PRIVATE), "IOL_GATEWAY_UNAVAILABLE"),
])
def test_local_failures_do_not_become_iol_outages(error, expected):
    assert observer._scanner_iol_error(error) == expected
    assert PRIVATE not in json.dumps(observer._scanner_exception_type(error))


def test_causal_receipt_is_atomic_redacted_and_queryable_through_existing_index(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    monkeypatch.setattr(observer, "now_iso", lambda: AT)
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    try:
        with sqlite3.connect(":memory:") as connection:
            connection.execute('SELECT * FROM "' + PRIVATE + '"')
    except sqlite3.OperationalError as cause:
        wrapped = RuntimeError(PRIVATE)
        wrapped.__cause__ = cause
    reason = observer._record_scanner_failure(
        store, "GGAL", wrapped, iol=True, phase="PAPER_ENTRY", identity=IDENTITY,
        quote_observed_at=AT, cycle_started=AT)
    with store.connect() as connection:
        rows = connection.execute("SELECT event_at,event_type,detail FROM paper_events ORDER BY id").fetchall()
        plan = connection.execute("EXPLAIN QUERY PLAN SELECT detail FROM paper_events "
            "WHERE event_type=? AND julianday(event_at)>=julianday(?)", ("SCANNER_FAILURE", AT)).fetchall()
        assert connection.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    assert reason == "SCANNER_INTERNAL_ERROR"
    assert [row[1] for row in rows] == ["DATA_ERROR", "SCANNER_FAILURE"]
    assert rows[0][0] == rows[1][0] == AT
    assert rows[0][2] == "GGAL: SCANNER_INTERNAL_ERROR"
    receipt = json.loads(rows[1][2])
    assert receipt["identity"] == list(IDENTITY)
    assert receipt["quote_observed_at"] == receipt["cycle_started"] == AT
    assert receipt["phase"] == "PAPER_ENTRY"
    assert receipt["exception"] == {"module": "sqlite3", "class": "OperationalError", "sqlite_code": "SQLITE_ERROR"}
    assert receipt["raised"] == {"module": "builtins", "class": "RuntimeError"}
    assert receipt["cause_code"] == "SCANNER_SQLITE_ERROR"
    assert receipt["source_sha"] == "a" * 40
    assert PRIVATE not in rows[1][2]
    assert any("idx_rc6_paper_event_type_at_jd" in row[3] for row in plan)


def test_receipt_does_not_overflow_legacy_event_budget_or_infer_an_invalid_identity(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "paper.db"))
    monkeypatch.setattr(observer, "now_iso", lambda: AT)
    exception_class = type("E" * 48, (IOLRestError,), {"__module__": "m" * 64})
    error = exception_class("IOL_" + "E" * 100)
    error.__cause__ = error  # Malformed exception links must terminate.
    observer._record_scanner_failure(store, "G" * 48, error, iol=True,
        phase="QUOTE_READ", identity=["X" * 48] * 5, quote_observed_at=AT, cycle_started=AT)
    observer._record_scanner_failure(store, PRIVATE, OSError(PRIVATE), iol=True,
        phase=PRIVATE, identity=[PRIVATE] * 5, quote_observed_at=PRIVATE)
    with store.connect() as connection:
        rows = connection.execute("SELECT detail FROM paper_events WHERE event_type='SCANNER_FAILURE'").fetchall()
    assert all(len(row[0]) <= 1000 for row in rows)
    assert json.loads(rows[0][0])["identity"] == ["X" * 48] * 5
    invalid = json.loads(rows[1][0])
    assert "identity" not in invalid and "quote_observed_at" not in invalid
    assert invalid["symbol"] == "UNVERIFIED" and invalid["phase"] == "UNKNOWN"
    assert PRIVATE not in rows[1][0]


@pytest.mark.parametrize("failure_at,error,expected", [
    ("QUOTE_READ", IOLRestError("IOL_REST_HTTP_ERROR", status_code=429), "IOL_HTTP_429"),
    ("PAPER_ENTRY", OSError(errno.ENOSPC, PRIVATE), "SCANNER_OS_ERROR"),
    ("PAPER_ENTRY", sqlite3.OperationalError(PRIVATE), "SCANNER_SQLITE_ERROR"),
    ("PAPER_ENTRY", TimeoutError(PRIVATE), "SCANNER_TIMEOUT"),
])
def test_running_scanner_persists_the_phase_where_a_failure_occurs(
        tmp_path, monkeypatch, failure_at, error, expected):
    import bv_paper_runtime as runtime
    import rc6_iol_market_gateway as gateway

    database = str(tmp_path / "observer.db")
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(observer, "DB_PATH", database)
    monkeypatch.setattr(observer, "STOP", False)
    monkeypatch.setattr(observer, "now_iso", lambda: AT)
    monkeypatch.setattr(observer.signal, "signal", lambda *_: None)
    monkeypatch.setattr(observer.operations, "service_tick", lambda *_: None)
    monkeypatch.setattr(observer, "_market_phase", lambda: "OPEN")
    monkeypatch.setattr(observer, "_public_probe", lambda *_, **__: None)
    monkeypatch.setattr(observer, "_publish_economic_report_health", lambda *_: None)
    monkeypatch.setattr(observer, "_scanner_trade_temporal_rejection", lambda *_, **__: False)
    monkeypatch.setattr(observer, "_refresh_iol_trade_before_dispatch", lambda *_, **__: None)
    monkeypatch.setattr(observer, "_scanner_opening_capacity", lambda *_, **__: (True, ""))
    reader = SimpleNamespace(metrics={"authenticated": True}, recent_trades=lambda: (), close=lambda: None)
    monkeypatch.setattr(gateway, "connect_iol_gateway_reader", lambda *_, **__: reader)
    quote = Quote(*IDENTITY[:2], IDENTITY[4], *(Decimal("100") for _ in range(5)), AT,
                  currency="ARS", market="BYMA", metadata_source="IOL_REST")
    calls = []

    def read(*_, **__):
        if failure_at == "QUOTE_READ":
            raise error
        return quote

    def enter(*_, **__):
        calls.append("entry")
        raise error

    broker = SimpleNamespace(on_quote=enter, settle_cauciones=lambda: None, mark_equity=lambda *_: None)
    monkeypatch.setattr(runtime, "broker_from_environment", lambda *_, **__: broker)
    monkeypatch.setattr(observer, "_read_scanner_quote", read)
    request = (IDENTITY[0], IDENTITY[1], IDENTITY[4])
    plan = {"catalog_status": "AVAILABLE", "read_scopes": [
        {"request": request, "identity": IDENTITY, "priority": "HOT"}]}
    monkeypatch.setattr(observer, "_runtime_readiness",
                        lambda *_, **__: ({"matched": []}, [request], 1, 0, 0, {"active_plan": plan}))

    def stop(*_, **__):
        observer.STOP = True
        return None, ()

    monkeypatch.setattr(observer, "_wait_iol_activity", stop)
    monkeypatch.setattr(observer, "time", SimpleNamespace(
        **{name: getattr(observer.time, name) for name in ("time", "monotonic", "perf_counter")}, sleep=stop))
    assert observer.run() == 0
    with PaperStore(database).connect() as connection:
        legacy = connection.execute("SELECT detail FROM paper_events WHERE event_type='DATA_ERROR'").fetchall()
        receipts = connection.execute("SELECT detail FROM paper_events WHERE event_type='SCANNER_FAILURE'").fetchall()
        assert connection.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    assert [row[0] for row in legacy] == ["GGAL: " + expected]
    assert len(receipts) == 1
    receipt = json.loads(receipts[0][0])
    assert receipt["phase"] == failure_at and receipt["reason"] == expected
    assert receipt["identity"] == list(IDENTITY)
    assert receipt.get("quote_observed_at") == (AT if failure_at == "PAPER_ENTRY" else None)
    assert calls == (["entry"] if failure_at == "PAPER_ENTRY" else [])
    assert PRIVATE not in receipts[0][0]

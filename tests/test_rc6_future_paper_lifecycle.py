import json
import sqlite3
from datetime import datetime
from decimal import Decimal
import pytest

import rc6_paper_admission_gate as gate

from bs_instrument_contracts import InstrumentContract
from be_paper_engine import PaperStore
from rc6_paper_family_lifecycle import (
    FamilyPaperExecutor, future_cash_effect, future_risk_snapshot,
)


class Store:
    def __init__(self, path):
        self.path = str(path)

    def connect(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection


@pytest.mark.parametrize("funded", [True, False])
def test_settlement_separates_cash_and_margin_then_releases_actual_reserve(tmp_path, funded):
    store = Store(tmp_path / "margin.sqlite")
    executor = FamilyPaperExecutor(store)
    contract = dlr()
    opened_at = "2026-10-05T12:00:00-03:00"
    first_at = "2026-10-05T12:01:00-03:00"
    second_at = "2026-10-05T12:02:00-03:00"
    close_at = "2026-10-05T12:03:00-03:00"
    executor.open_future(contract, lifecycle_id="F", event_id="OPEN", entry_price="1500",
                         quantity="1", entry_cost="100", occurred_at=opened_at)
    first = dict(lifecycle_id="F", event_id="SETTLE-1", mark_price="1510",
                 occurred_at=first_at, book_at=first_at, settlement=True)
    executor.mark_future(contract, **first, cash_guard=lambda _db: "100" if funded else "-1")
    replay = executor.mark_future(
        contract, **first, cash_guard=lambda _db: pytest.fail("retry moved collateral again"))
    assert replay["idempotent"]
    snapshot = future_risk_snapshot(store, "ARS", first_at)
    assert snapshot["collateral"] == Decimal("1510000" if funded else "1500000")
    assert snapshot["margin_deficit"] == Decimal("0" if funded else "10000")
    assert snapshot["cash_effect"] == Decimal("-1500100" if funded else "-1490100")
    assert snapshot["cash_effect"] + snapshot["collateral"] == snapshot["realized"] == Decimal("9900")
    assert future_risk_snapshot(store, "ARS", first_at, exclusive=True)["collateral"] == Decimal("1500000")

    executor.mark_future(contract, lifecycle_id="F", event_id="SETTLE-2", mark_price="1490",
                         occurred_at=second_at, book_at=second_at, settlement=True)
    snapshot = future_risk_snapshot(store, "ARS", second_at)
    assert snapshot["collateral"] == Decimal("1490000")
    assert snapshot["margin_deficit"] == 0
    assert snapshot["cash_effect"] + snapshot["collateral"] == snapshot["realized"] == Decimal("-10100")

    close = dict(lifecycle_id="F", event_id="CLOSE", exit_price="1485", exit_cost="100",
                 occurred_at=close_at, book_at=close_at)
    executor.close_future(contract, **close)
    assert executor.close_future(contract, **close)["idempotent"]
    final = future_risk_snapshot(store, "ARS", close_at)
    assert final["collateral"] == final["margin_deficit"] == 0
    assert final["cash_effect"] == final["realized"] == Decimal("-15200")
    with store.connect() as db:
        terminal = db.execute("SELECT amount FROM paper_family_lifecycle_events WHERE event_id='CLOSE'").fetchone()
        assert Decimal(terminal["amount"]) == Decimal("1484900")
        assert db.execute("SELECT COUNT(*) FROM paper_family_lifecycle_events").fetchone()[0] == 7


def dlr():
    return InstrumentContract(
        "DLR/OCT26", "FUTUROS", "ARS", "A3", "INMEDIATA",
        Decimal("1000"), Decimal("1"), "CONTRACT_EVIDENCE_V2_BOUND",
        expires_at="2026-10-30T15:00:00-03:00",
        minimum_quantity=Decimal("1"),
        paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE",
        paper_margin_rate=Decimal("1"),
        underlying="DOLAR_A3500",
    )


def test_runtime_future_executor_cannot_bypass_preopen_on_direct_call(tmp_path, monkeypatch):
    path = tmp_path / "runtime.sqlite"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setattr(gate, "RUNTIME_RECEIPT", tmp_path / "missing.json")
    # The effective runtime must contain its PRODUCTION_PAPER/0 identity and
    # cannot be simulated using a bare family-only fixture schema.
    executor = FamilyPaperExecutor(PaperStore(str(path)))
    request = dict(lifecycle_id="FUT-1", event_id="OPEN-1", entry_price="1500",
                   quantity="1", entry_cost="100", occurred_at="2026-10-03T12:00:00-03:00")
    with pytest.raises(ValueError, match="PAPER_ADMISSION_GUARD_MISSING"):
        executor.open_future(dlr(), **request)
    # The 29-Oct operator veto is permanent until an explicit rearm. Test its
    # precedence and independently test the older missing-receipt guard on an
    # unpaused historical day; neither must authorize a PAPER opening.
    monkeypatch.setattr(gate, "OPERATOR_PAUSED_TRADE_DAYS_AR", frozenset())
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)

    # The executor invokes admission_status() using the actual gate clock,
    # not occurred_at. Never let real CI date or provider env select which
    # independent guard is exercised by a historical fixture.
    class GateClock(datetime):
        at = datetime.fromisoformat("2026-10-29T11:00:00-03:00")

        @classmethod
        def now(cls, tz=None):
            assert tz is not None
            return cls.at.astimezone(tz)

    monkeypatch.setattr(gate, "datetime", GateClock)
    with pytest.raises(ValueError, match="OPERATOR_NO_GO_PENDING_EXPLICIT_REARM"):
        executor.open_future(dlr(), admission_guard=lambda _c: "", **request)
    GateClock.at = datetime.fromisoformat("2026-12-26T11:00:00-03:00")
    with pytest.raises(ValueError, match="PAPER_CURRENT_SOURCE_UNVERIFIED"):
        executor.open_future(dlr(), admission_guard=lambda _c: "", **request)
    assert gate.admission_status(now=datetime.fromisoformat("2026-10-26T11:00:00-03:00"),
                                 candidate_sha="a" * 40, receipt_path=tmp_path / "missing.json") == (
                                     False, "PAPER_PREOPEN_RECEIPT_UNSAFE")
    with executor.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_future_positions").fetchone()[0] == 0

    monkeypatch.setattr(gate, "admission_status", lambda: (True, ""))
    # No operator GO can bypass the A3 Saturday gate, even with a permissive
    # callback. A successful synthetic historical OPEN is covered by the
    # independent, non-runtime fixture below.
    with pytest.raises(ValueError, match="MARKET_CLOSED_OR_CALENDAR_UNKNOWN"):
        executor.open_future(dlr(), admission_guard=lambda _c: "", **request)
    monkeypatch.setattr(gate, "admission_status", lambda: (False, "NO_GO_PAPER_SCALPING"))
    with pytest.raises(ValueError, match="NO_GO_PAPER_SCALPING"):
        executor.open_future(dlr(), admission_guard=lambda _c: "", **request)
    with executor.store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_future_positions").fetchone()[0] == 0


def test_operator_pause_rejects_missing_receipt_without_weakening_other_gates(tmp_path):
    # A125's veto has precedence over any receipt lookup on the exact day.
    # This is an explicit fixture, not an assertion against today's clock.
    stamp = datetime.fromisoformat("2026-10-27T11:00:00-03:00")
    assert gate.admission_status(now=stamp, candidate_sha="a" * 40,
                                 receipt_path=tmp_path / "missing.json") == (
                                     False, "OPERATOR_PAPER_PAUSE_2026_10_27")
    assert gate.admission_status(now=datetime.fromisoformat("2026-10-28T11:00:00-03:00"),
                                 candidate_sha="a" * 40,
                                 receipt_path=tmp_path / "missing.json") == (
                                     False, "OPERATOR_PAPER_PAUSE_2026_10_28")
    assert gate.admission_status(now=datetime.fromisoformat("2026-10-29T11:00:00-03:00"),
                                 candidate_sha="a" * 40,
                                 receipt_path=tmp_path / "missing.json") == (
                                     False, "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM")


def test_day_28_go_receipt_cannot_unlock_day_29_without_fresh_authority(tmp_path):
    receipt = tmp_path / "old-go.json"
    receipt.write_text(json.dumps({
        "schema": "RC6_PAPER_PREOPEN_GATE_V1", "status": "GO_PAPER_SCALPING",
        "phase": "T_MINUS_10", "candidate_sha": "a" * 40,
        "trade_day_ar": "2026-10-28", "issued_at_ar": "2026-10-29T10:21:00-03:00",
    }))
    assert gate.admission_status(now=datetime.fromisoformat("2026-10-28T11:00:00-03:00"),
                                 candidate_sha="a" * 40, receipt_path=receipt) == (
                                     False, "OPERATOR_PAPER_PAUSE_2026_10_28")
    assert gate.admission_status(now=datetime.fromisoformat("2026-10-29T11:00:00-03:00"),
                                 candidate_sha="a" * 40, receipt_path=receipt) == (
                                     False, "OPERATOR_NO_GO_PENDING_EXPLICIT_REARM")


def test_future_lifecycle_reserve_mark_variation_close_and_cash(tmp_path):
    store = Store(tmp_path / "future.sqlite")
    executor = FamilyPaperExecutor(store)
    contract = dlr()

    opened = executor.open_future(
        contract, lifecycle_id="FUT-1", event_id="OPEN-1",
        entry_price="1500", quantity="1", entry_cost="100",
        occurred_at="2026-10-03T12:00:00-03:00")
    assert opened["state"] == "ACTIVE"
    assert opened["margin_reserved"] == "1500000"
    assert opened["real_routes_used"] == []
    assert future_cash_effect(store, "ARS", "2026-10-03T12:00:01-03:00") == Decimal("-1500100")

    mark = executor.mark_future(
        contract, lifecycle_id="FUT-1", event_id="MARK-1",
        mark_price="1510", book_at="2026-10-03T12:30:00-03:00",
        occurred_at="2026-10-03T12:30:01-03:00")
    assert Decimal(mark["unrealized_pnl"]) == Decimal("10000")
    risk = future_risk_snapshot(
        store, "ARS", "2026-10-03T12:30:30-03:00", max_mark_age_seconds=120)
    assert risk["realized"] == Decimal("-100")
    assert risk["unrealized"] == Decimal("10000")
    assert risk["collateral"] == Decimal("1500000")
    assert risk["stale"] is False
    assert risk["carry"] is False

    varied = executor.mark_future(
        contract, lifecycle_id="FUT-1", event_id="SETTLE-1",
        mark_price="1510", book_at="2026-10-03T13:00:00-03:00",
        occurred_at="2026-10-03T13:00:01-03:00", settlement=True,
        detail={"source": "EXPLICIT_TEST_SETTLEMENT"})
    assert Decimal(varied["variation_realized"]) == Decimal("10000")
    assert Decimal(varied["unrealized_pnl"]) == 0
    assert future_cash_effect(store, "ARS", "2026-10-03T13:00:02-03:00") == Decimal("-1490100")

    executor.mark_future(
        contract, lifecycle_id="FUT-1", event_id="MARK-2",
        mark_price="1520", book_at="2026-10-03T14:00:00-03:00",
        occurred_at="2026-10-03T14:00:01-03:00")
    closed = executor.close_future(
        contract, lifecycle_id="FUT-1", event_id="CLOSE-1",
        exit_price="1520", book_at="2026-10-03T14:20:00-03:00",
        occurred_at="2026-10-03T14:20:01-03:00",
        exit_cost="100", reason="EOD")
    assert closed["state"] == "CLOSED"
    assert Decimal(closed["realized_pnl"]) == Decimal("19800")
    assert future_cash_effect(store, "ARS", "2026-10-03T14:20:02-03:00") == Decimal("19800")

    repeated = executor.close_future(
        contract, lifecycle_id="FUT-1", event_id="CLOSE-1",
        exit_price="1520", book_at="2026-10-03T14:20:00-03:00",
        occurred_at="2026-10-03T14:20:01-03:00",
        exit_cost="100", reason="EOD")
    assert repeated["idempotent"] is True
    assert repeated["real_routes_used"] == []


def test_future_lifecycle_rejects_short_or_nonfull_notional_policy(tmp_path):
    store = Store(tmp_path / "future.sqlite")
    executor = FamilyPaperExecutor(store)
    contract = dlr()
    try:
        executor.open_future(
            contract, lifecycle_id="FUT-S", event_id="OPEN-S",
            entry_price="1500", quantity="1",
            occurred_at="2026-10-03T12:00:00-03:00", side="SHORT")
    except ValueError as exc:
        assert str(exc) == "FUTURES_PAPER_LONG_ONLY"
    else:
        raise AssertionError("short future must fail closed")

    partial = InstrumentContract(
        "DLR/OCT26", "FUTUROS", "ARS", "A3", "INMEDIATA",
        Decimal("1000"), Decimal("1"), "TEST",
        expires_at="2026-10-30T15:00:00-03:00",
        minimum_quantity=Decimal("1"),
        paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE",
        paper_margin_rate=Decimal("0.2"),
        underlying="DOLAR_A3500",
    )
    try:
        executor.open_future(
            partial, lifecycle_id="FUT-P", event_id="OPEN-P",
            entry_price="1500", quantity="1",
            occurred_at="2026-10-03T12:00:00-03:00")
    except ValueError as exc:
        assert str(exc) == "FUTURES_FULL_NOTIONAL_RESERVE_REQUIRED"
    else:
        raise AssertionError("partial notional reserve must fail closed")


def test_future_cash_checks_only_the_two_required_schema_tables(tmp_path):
    from contextlib import closing
    store = Store(tmp_path / 'scope.sqlite')
    FamilyPaperExecutor(store)
    at = '2026-10-05T12:00:00-03:00'
    with closing(store.connect()) as db:
        db.execute('CREATE TABLE unrelated_history(id INTEGER)')
        reads = []
        db.set_trace_callback(lambda sql: reads.append(sql) if 'FROM sqlite_master' in sql else None)
        assert future_cash_effect(store, 'ARS', at, connection=db) == 0
        assert len(reads) == 1
        assert 'name IN' in reads[0]
        assert 'paper_family_lifecycle_events' in reads[0] and 'paper_family_lifecycle' in reads[0]
    # A view is not the required table, and missing schema still fails closed.
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute('CREATE TABLE paper_family_lifecycle(id INTEGER)')
        db.execute('CREATE VIEW paper_family_lifecycle_events AS SELECT 1')
        with pytest.raises(RuntimeError, match='FUTURES_PARENT_SCHEMA_REQUIRED'):
            future_cash_effect(store, 'ARS', at, connection=db)

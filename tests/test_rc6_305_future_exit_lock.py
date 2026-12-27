"""Futures must still have exit coverage at the financial write lock."""
from datetime import timedelta
from decimal import Decimal
from functools import partial
import json

import pytest

import be_paper_engine as engine
import bm_exit_supervisor as guard
from bs_instrument_contracts import utc_microseconds
from bv_paper_runtime import broker_from_environment
from rc6_paper_admission_gate import visor_futures_admission_guard
from rc6_paper_family_lifecycle import future_cash_effect, future_positions
from tests import test_rc6_visor_futures as visor


runtime_receipts = visor.visor_runtime


def _financial_state(broker, now):
    with broker.store.connect() as db:
        rows = {name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                for name in ("paper_daily_risk", "paper_risk_capital", "paper_family_lifecycle_events",
                             "paper_future_positions", "paper_future_marks", "paper_fills")}
        rows["cash"] = broker._cash(now, connection=db)
        return rows


def _ready_dlr(runtime_receipts, monkeypatch, *, expires_in_us=20_000_000):
    store, clock, _ = runtime_receipts
    monkeypatch.setattr(guard, "iol_exit_proof_required", lambda: True)
    socket = "a" * 64
    monkeypatch.setattr(guard, "iol_exit_socket_digest", lambda _: socket)
    feed = visor.VisorFuturesFeed(book_seconds=120, trade_seconds=900)
    broker = broker_from_environment(store, clock_fn=lambda: clock[0].isoformat(),
                                     admission_guard=partial(visor_futures_admission_guard, feed=feed))
    broker.a3_future_feed = feed
    assert broker.require_supervisor and guard.iol_exit_proof_required()
    feed.start_session(visor.instant("17:11:00"))
    for i in range(8):
        price = 1500 + 10 * i
        stamp = visor.instant(f"17:{11+i}:02")
        feed.record(visor.frame(100 + i, f"17:{11+i}:01", bid=str(price), offer=str(price + 1)), stamp)
        quote = feed.active_quotes(stamp)["DLR/ENE27"]
        store.add_quote(quote)
    start = clock[0]
    expiry = utc_microseconds(start) + expires_in_us
    proof = f"iol_exit_proof={guard.exit_scope_digest([])}:{socket}:{expiry}"
    with store.connect() as db:
        db.execute("INSERT INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (start.isoformat(),))
        db.execute("UPDATE paper_exit_reader_state SET detail=?", (proof,))
    return broker, quote, feed, proof


@pytest.mark.parametrize(("change", "expected"), [
    ("reader", "EXIT_READER_UNAVAILABLE"),
    ("supervisor", "EXIT_SUPERVISOR_UNAVAILABLE"),
    ("stale", "EXIT_READER_STALE"),
    ("future", "EXIT_READER_FUTURE"),
    ("missing", "EXIT_READER_COVERAGE_UNVERIFIED"),
    ("gateway", "EXIT_READER_GATEWAY_CHANGED"),
    ("expired", "EXIT_READER_COVERAGE_EXPIRED"),
    ("portfolio", "EXIT_READER_PORTFOLIO_CHANGED"),
    ("revoked", "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID"),
    ("stable", "FUTURES_PAPER_OPENED_SIMULATED"),
])
def test_dlr_revalidates_exit_in_existing_transaction(runtime_receipts, monkeypatch, change, expected):
    store, clock, daily = runtime_receipts
    broker, quote, feed, proof = _ready_dlr(
        runtime_receipts, monkeypatch, expires_in_us=999_999 if change == "expired" else 20_000_000)
    start = clock[0]

    # Another worker commits between the first READY and BEGIN IMMEDIATE.
    original_open = broker.family_paper.open_future
    before = {}

    def interleave(*args, **kwargs):
        preview = kwargs["detail"]["exit_admission"]
        assert preview["reason"] == "READY" and not preview["locked"]
        clock[0] += timedelta(seconds=1)
        with store.connect() as db:
            if change in ("reader", "revoked"):
                db.execute("UPDATE paper_exit_reader_state SET state='VERIFYING'")
            elif change == "supervisor":
                db.execute("UPDATE paper_supervisor_state SET state='DEGRADED'")
            elif change == "stale":
                db.execute("UPDATE paper_exit_reader_state SET heartbeat_at=?",
                           ((start - timedelta(seconds=20)).isoformat(),))
            elif change == "future":
                db.execute("UPDATE paper_exit_reader_state SET heartbeat_at=?",
                           ((clock[0] + timedelta(microseconds=1)).isoformat(),))
            elif change == "missing":
                db.execute("UPDATE paper_exit_reader_state SET detail=''")
            elif change == "gateway":
                monkeypatch.setattr(guard, "iol_exit_socket_digest", lambda _: "c" * 64)
            elif change == "portfolio":
                db.execute("UPDATE paper_exit_reader_state SET detail=?",
                           (proof.replace(guard.exit_scope_digest([]), "b" * 64),))
        if change == "revoked":
            daily.unlink()
        before.update(_financial_state(broker, clock[0]))
        return original_open(*args, **kwargs)

    monkeypatch.setattr(broker.family_paper, "open_future", interleave)
    original_locked = broker._future_locked_admission
    statements = []

    def locked(*args, **kwargs):
        db = kwargs["connection"]
        assert db.in_transaction and args[1] == clock[0].isoformat()
        db.set_trace_callback(statements.append)
        try:
            with monkeypatch.context() as local:
                local.setattr(store, "connect", lambda: pytest.fail("second store connection under write lock"))
                return original_locked(*args, **kwargs)
        finally:
            db.set_trace_callback(None)

    monkeypatch.setattr(broker, "_future_locked_admission", locked)
    broker.on_quote(quote)
    assert before
    with store.connect() as db:
        gate = db.execute("SELECT final_result,reason,decision_key FROM trade_gate_evaluations").fetchone()
        assert tuple(gate[:2]) == ("OPENED_SIMULATED" if change == "stable" else "BLOCKED", expected)
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        key = "PAPER_ADMISSION:" + gate[2]
        if change != "stable":
            assert _financial_state(broker, clock[0]) == before
            assert not db.execute("SELECT 1 FROM decision_evidence_snapshots WHERE decision_key=?", (key,)).fetchone()
            key = gate[2]
        else:
            assert db.execute("SELECT count(*) FROM paper_future_positions WHERE status='ACTIVE'").fetchone()[0] == 1
        if change == "revoked":
            return
        payload = json.loads(db.execute(
            "SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key=?", (key,)).fetchone()[0])
    for table in ("paper_exit_reader_state", "paper_supervisor_state"):
        assert sum(f"FROM {table}" in sql for sql in statements) == 1
    assert not any(sql.startswith("BEGIN") for sql in statements)
    receipt = payload["inputs_used"]["exit_admission"]
    assert receipt["locked"] is True and receipt["evaluated_at"] == clock[0].isoformat()
    assert receipt["reason"] == ("READY" if change == "stable" else expected)
    assert payload["inputs_used"]["signal_exit_admission"]["evaluated_at"] == start.isoformat()
    if change == "stable":
        assert receipt["reader_age_us"] == 1_000_000 and payload["admission_at"] == receipt["evaluated_at"]
        _assert_open_cut(store, clock[0])
        # Existing active DLR positions still use the independent A3 clock.
        with store.connect() as db:
            db.execute("UPDATE paper_exit_reader_state SET state='DEGRADED'")
        clock[0] = visor.instant("17:18:06")
        feed.record(visor.frame(108, "17:18:05", bid="1770", offer="1770.5"), clock[0])
        broker.supervise_futures(clock[0].isoformat())
        with store.connect() as db:
            assert db.execute("SELECT status FROM paper_future_positions").fetchone()[0] == "CLOSED"
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def _assert_open_cut(store, at):
    before = at - timedelta(microseconds=1)
    with store.connect() as db:
        assert future_cash_effect(store, "ARS", before, connection=db) == 0
        assert not future_positions(store, "ARS", as_of=before, connection=db)
        (position,) = future_positions(store, "ARS", as_of=at, connection=db)
        assert position["opened_at"] == position["last_mark_at"] == at.isoformat()
        events = db.execute("SELECT to_state, occurred_at FROM paper_family_lifecycle_events ORDER BY rowid")
        assert [tuple(row) for row in events] == [("OPEN", at.isoformat()), ("MARGIN_RESERVED", at.isoformat())]
        assert future_cash_effect(store, "ARS", at, connection=db) == (
            -Decimal(position["margin_reserved"]) - Decimal(position["entry_cost"]))


def _delay_writer(broker, clock, monkeypatch, method, seconds):
    """Advance the simulated session only when SQLite starts the financial transaction."""
    original = getattr(broker.family_paper, method)
    connect = broker.store.connect

    def delayed(*args, **kwargs):
        def with_wait():
            db = connect()

            def trace(statement):
                if statement == "BEGIN IMMEDIATE":
                    clock[0] += timedelta(seconds=seconds)

            db.set_trace_callback(trace)
            return db

        with monkeypatch.context() as local:
            local.setattr(broker.store, "connect", with_wait)
            return original(*args, **kwargs)

    monkeypatch.setattr(broker.family_paper, method, delayed)


def test_open_uses_same_locked_clock_for_cash_evidence_and_risk(runtime_receipts, monkeypatch):
    store, clock, _ = runtime_receipts
    broker, quote, _, _ = _ready_dlr(runtime_receipts, monkeypatch)
    start = clock[0]
    _delay_writer(broker, clock, monkeypatch, "open_future", 1)
    cash, cash_at = broker._cash, []

    def available(*args, **kwargs):
        if kwargs.get("for_execution"):
            assert kwargs["connection"].in_transaction
            cash_at.append(kwargs["as_of"])
        return cash(*args, **kwargs)

    risk, risk_at = broker.daily_risk.evaluate, []

    def evaluate(at, *args, **kwargs):
        risk_at.append(utc_microseconds(at))
        return risk(at, *args, **kwargs)

    monkeypatch.setattr(broker, "_cash", available)
    monkeypatch.setattr(broker.daily_risk, "evaluate", evaluate)
    broker.on_quote(quote)
    assert clock[0] == start + timedelta(seconds=1)
    assert cash_at == [clock[0].isoformat()]
    assert risk_at[-1] == utc_microseconds(clock[0])
    _assert_open_cut(store, clock[0])
    with store.connect() as db:
        payload = json.loads(db.execute("""SELECT payload_json FROM decision_evidence_snapshots
            WHERE decision_key LIKE 'PAPER_ADMISSION:%'""").fetchone()[0])
    assert payload["admission_at"] == payload["inputs_used"]["exit_admission"]["evaluated_at"] == clock[0].isoformat()
    assert payload["inputs_used"]["signal_exit_admission"]["evaluated_at"] == start.isoformat()
    assert payload["quote_used"]["book_at"] == quote.book_at


@pytest.mark.parametrize("delay", [-1, 121])
def test_clock_reversal_and_book_expiry_under_lock_cannot_reserve(runtime_receipts, monkeypatch, delay):
    store, clock, _ = runtime_receipts
    broker, quote, _, _ = _ready_dlr(runtime_receipts, monkeypatch)
    _delay_writer(broker, clock, monkeypatch, "open_future", delay)
    broker.on_quote(quote)
    with store.connect() as db:
        assert db.execute("SELECT final_result FROM trade_gate_evaluations").fetchone()[0] == "BLOCKED"
        assert not db.execute("SELECT 1 FROM paper_future_positions").fetchone()
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events").fetchone()
        assert not db.execute("""SELECT 1 FROM decision_evidence_snapshots
            WHERE decision_key LIKE 'PAPER_ADMISSION:%'""").fetchone()


@pytest.mark.parametrize("expires_in_us", [999_999, 20_000_000])
def test_cash_reconciliation_preserves_post_cash_admission_clock(runtime_receipts, monkeypatch, expires_in_us):
    store, clock, _ = runtime_receipts
    broker, quote, _, _ = _ready_dlr(runtime_receipts, monkeypatch, expires_in_us=expires_in_us)
    cash = broker._cash

    def slow(*args, **kwargs):
        result = cash(*args, **kwargs)
        if kwargs.get("for_execution"):
            clock[0] += timedelta(seconds=1)
        return result

    monkeypatch.setattr(broker, "_cash", slow)
    broker.on_quote(quote)
    if expires_in_us == 20_000_000:
        _assert_open_cut(store, clock[0])
        return
    with store.connect() as db:
        gate = db.execute("SELECT final_result,reason FROM trade_gate_evaluations").fetchone()
        assert tuple(gate) == ("BLOCKED", "EXIT_READER_COVERAGE_EXPIRED")
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events").fetchone()
        assert not db.execute("SELECT 1 FROM paper_future_positions").fetchone()


def test_atomic_open_rejects_digest_valid_receipt_at_signal_time(runtime_receipts, monkeypatch):
    store, clock, _ = runtime_receipts
    broker, quote, _, _ = _ready_dlr(runtime_receipts, monkeypatch)
    _delay_writer(broker, clock, monkeypatch, "open_future", 1)
    snapshot = engine._atomic_admission_snapshot

    def backdated(*args, **kwargs):
        payload = snapshot(*args, **kwargs)
        payload["admission_at"] = payload["inputs_used"]["signal_exit_admission"]["evaluated_at"]
        return payload

    monkeypatch.setattr(engine, "_atomic_admission_snapshot", backdated)
    broker.on_quote(quote)
    with store.connect() as db:
        gate = db.execute("SELECT final_result, reason FROM trade_gate_evaluations").fetchone()
        assert tuple(gate) == ("BLOCKED", "FUTURES_RUNTIME_ADMISSION_SNAPSHOT_UNVERIFIED")
        assert not db.execute("SELECT 1 FROM paper_family_lifecycle_events").fetchone()
        assert not db.execute("SELECT 1 FROM paper_future_positions").fetchone()
        assert not db.execute("""SELECT 1 FROM decision_evidence_snapshots
            WHERE decision_key LIKE 'PAPER_ADMISSION:%'""").fetchone()


@pytest.mark.parametrize("method", ["mark_future", "close_future"])
def test_exit_receipts_and_cash_use_each_financial_writer_clock(runtime_receipts, monkeypatch, method):
    store, clock, _ = runtime_receipts
    broker, quote, feed, _ = _ready_dlr(runtime_receipts, monkeypatch)
    broker.on_quote(quote)
    _delay_writer(broker, clock, monkeypatch, method, 1)
    observed = clock[0] = visor.instant("17:18:06")
    feed.record(visor.frame(108, "17:18:05", bid="1770", offer="1770.5"), observed)
    broker.supervise_futures(observed.isoformat())
    assert clock[0] == observed + timedelta(seconds=1)
    with store.connect() as db:
        phase = "MARK" if method == "mark_future" else "CLOSE"
        proof = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key LIKE ?",
                                      ("PAPER_FUTURE_" + phase + ":%",)).fetchone()[0])
        assert proof["recorded_at"] == clock[0].isoformat()
        assert proof["quote"]["book_at"] == observed.isoformat()
        assert db.execute("SELECT closed_at FROM paper_future_positions").fetchone()[0] == clock[0].isoformat()
        close = db.execute("SELECT occurred_at FROM paper_family_lifecycle_events WHERE to_state='CLOSE'")
        assert close.fetchone()[0] == clock[0].isoformat()
        intent = db.execute("SELECT state,due_at,supervised_at FROM paper_future_exit_intents").fetchone()
        assert intent["state"] == "CLOSED" and intent["supervised_at"] == clock[0].isoformat()
        if method == "close_future":
            assert intent["due_at"] == observed.isoformat()
        before = clock[0] - timedelta(microseconds=1)
        assert future_cash_effect(store, "ARS", before, connection=db) < 0
        assert future_cash_effect(store, "ARS", clock[0], connection=db) > 0
        assert future_positions(store, "ARS", as_of=before, connection=db, active_only=True)
        assert not future_positions(store, "ARS", as_of=clock[0], connection=db, active_only=True)
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_eod_crossed_while_waiting_for_mark_uses_separate_settlement_and_close(runtime_receipts, monkeypatch):
    store, clock, _ = runtime_receipts
    broker, quote, feed, _ = _ready_dlr(runtime_receipts, monkeypatch)
    broker.on_quote(quote)
    _delay_writer(broker, clock, monkeypatch, "mark_future", 1)
    _delay_writer(broker, clock, monkeypatch, "close_future", 1)
    observed = clock[0] = visor.instant("17:49:59")
    feed.record(visor.frame(108, "17:49:58", bid="1572", offer="1573"), observed)
    broker.supervise_futures(observed.isoformat())
    with store.connect() as db:
        marks = db.execute("SELECT observed_at,book_at,is_settlement FROM paper_future_marks ORDER BY rowid")
        assert [tuple(m) for m in marks] == [
            (visor.instant("17:50:00").isoformat(), observed.isoformat(), 0),
            (visor.instant("17:50:01").isoformat(), observed.isoformat(), 1)]
        closed = db.execute("SELECT closed_at,close_reason FROM paper_future_positions").fetchone()
        assert tuple(closed) == (visor.instant("17:50:02").isoformat(), "EOD_PAPER")
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0



def test_dlr_exit_veto_never_scores_optional_signal(runtime_receipts, monkeypatch):
    store, clock, _ = runtime_receipts
    broker, quote, _, _ = _ready_dlr(runtime_receipts, monkeypatch)
    with store.connect() as db:
        db.execute("UPDATE paper_exit_reader_state SET state='DEGRADED'")
    monkeypatch.setattr(broker, "_future_score", lambda *a, **kw: pytest.fail("optional score under EXIT veto"))
    import rc6_exit_signal_shadow
    monkeypatch.setattr(rc6_exit_signal_shadow, "observe", lambda *a, **kw: pytest.fail("inline learning"))
    broker.on_quote(quote)
    with store.connect() as db:
        row = db.execute("SELECT action,reason,features_json FROM paper_decisions").fetchone()
        assert tuple(row[:2]) == ("HOLD", "EXIT_READER_UNAVAILABLE")
        data = json.loads(row[2])
        assert data["exit_signal_shadow"]["state"] == "NO_VERIFICADO"
        assert "signal" not in data["exit_signal_shadow"]
        assert data["exit_admission"]["reader_state"] == "DEGRADED"
        assert not db.execute("SELECT 1 FROM paper_future_positions").fetchone()
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

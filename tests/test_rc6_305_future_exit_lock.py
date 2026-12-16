"""Futures must still have exit coverage at the financial write lock."""
from datetime import timedelta
from functools import partial
import json

import pytest

import bm_exit_supervisor as guard
from bs_instrument_contracts import utc_microseconds
from bv_paper_runtime import broker_from_environment
from rc6_paper_admission_gate import visor_futures_admission_guard
from tests import test_rc6_visor_futures as visor


runtime_receipts = visor.visor_runtime


def _financial_state(broker, now):
    with broker.store.connect() as db:
        rows = {name: [tuple(row) for row in db.execute(f"SELECT * FROM {name} ORDER BY rowid")]
                for name in ("paper_daily_risk", "paper_risk_capital", "paper_family_lifecycle_events",
                             "paper_future_positions", "paper_future_marks", "paper_fills")}
        rows["cash"] = broker._cash(now, connection=db)
        return rows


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
    expiry = utc_microseconds(start) + (999_999 if change == "expired" else 20_000_000)
    proof = f"iol_exit_proof={guard.exit_scope_digest([])}:{socket}:{expiry}"
    with store.connect() as db:
        db.execute("INSERT INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (start.isoformat(),))
        db.execute("UPDATE paper_exit_reader_state SET detail=?", (proof,))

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
        # Existing active DLR positions still use the independent A3 clock.
        with store.connect() as db:
            db.execute("UPDATE paper_exit_reader_state SET state='DEGRADED'")
        clock[0] = visor.instant("17:18:06")
        feed.record(visor.frame(108, "17:18:05", bid="1770", offer="1770.5"), clock[0])
        broker.supervise_futures(clock[0].isoformat())
        with store.connect() as db:
            assert db.execute("SELECT status FROM paper_future_positions").fetchone()[0] == "CLOSED"
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

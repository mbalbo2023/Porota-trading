"""Regression for the 14 Dec AO29 interleaving between a broker and EXIT."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import admission_error
from test_production_paper_v1634 import quote


BASE = datetime.fromisoformat("2026-12-14T14:35:29.900976+00:00")


def stamp(us=0):
    return (BASE + timedelta(microseconds=us)).isoformat()


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    ledger = PaperStore(str(tmp_path / "clock.db"))
    with ledger.connect() as db:
        db.execute("INSERT INTO paper_supervisor_state VALUES (1,?,'RUNNING','')", (stamp(-5_512_762),))
        db.execute("INSERT INTO paper_exit_reader_state VALUES (1,?,'READY','')", (stamp(),))
    return ledger


def test_reader_published_while_opening_sqlite_is_evaluated_at_the_observed_cut(store, monkeypatch):
    # Before opening the broker connection, an independent writer publishes READY.
    # A clock read before connecting saw .900976; the reader then wrote .904720.
    q = replace(quote("AO29", at=stamp(-423_157)), asset_class="BONOS")
    current = [stamp()]
    original = store.connect
    broker = PaperBroker(store, clock_fn=lambda: current[0], require_supervisor=True, daily_loss_pct=None)

    def connect():
        if current[0] == stamp():
            with original() as writer:
                writer.execute("UPDATE paper_exit_reader_state SET heartbeat_at=?", (stamp(3744),))
            current[0] = stamp(3800)
        return original()

    monkeypatch.setattr(store, "connect", connect)
    _, _, reason, features = broker.decide(q)
    assert reason != "EXIT_READER_STALE"
    checks = features["entry_gate_trace"]["checks"]
    gate = next(row for row in checks if row["gate"] == "MARKET_ADMISSION")
    assert gate["passed"] and gate["inputs"]["at"] == stamp(3800)
    receipt = gate["inputs"]["exit_evidence"]
    assert receipt["evaluated_at"] == stamp(3800)
    assert receipt["reader_heartbeat_at"] == stamp(3744)
    assert receipt["reader_age_us"] == 56
    assert not store.open_positions()


@pytest.mark.parametrize("role,us,expected", [
    ("reader", 1, "EXIT_READER_FUTURE"),
    ("supervisor", 1, "EXIT_SUPERVISOR_FUTURE"),
    ("reader", -20_000_000, ""),
    ("reader", -20_000_001, "EXIT_READER_STALE"),
    ("reader", -20_051_779, "EXIT_READER_STALE"),
    ("reader", -22_105_876, "EXIT_READER_STALE"),
    ("supervisor", -20_000_001, "EXIT_SUPERVISOR_STALE"),
])
def test_no_tolerance_no_clock_clamping_and_explicit_event_time_is_fixed(store, role, us, expected):
    table = "paper_exit_reader_state" if role == "reader" else "paper_supervisor_state"
    with store.connect() as db:
        db.execute(f"UPDATE {table} SET heartbeat_at=?", (stamp(us),))
    evidence = {}
    assert admission_error(store, stamp(), evidence=evidence) == expected
    assert evidence[role + "_age_us"] == -us
    broker = PaperBroker(store, require_supervisor=True, daily_loss_pct=None)
    assert broker.admission_error(quote(at=stamp()), stamp()) == expected


def test_buy_denied_after_signal_records_the_actual_reader_and_clock(store, monkeypatch):
    with store.connect() as db:
        db.execute("UPDATE paper_exit_reader_state SET heartbeat_at=?", (stamp(3744),))
    broker = PaperBroker(store, require_supervisor=True, clock_fn=lambda: stamp())
    monkeypatch.setattr(broker, "decide", lambda q: ("BUY", Decimal(".8"), "signal", {}))
    broker.on_quote(quote(at=stamp()))
    with store.connect() as db:
        gate = db.execute("SELECT reason,detail_json FROM trade_gate_evaluations").fetchone()
        assert gate["reason"] == "EXIT_READER_FUTURE"
        receipt = json.loads(gate["detail_json"])["exit_admission"]
        assert receipt["reason"] == gate["reason"] and receipt["reader_age_us"] == -3744
        assert receipt["evaluated_at"] == stamp()
        snapshot = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchone()[0])
        assert snapshot["inputs_used"]["exit_admission"] == receipt
        assert not db.execute("SELECT 1 FROM paper_fills").fetchall()


def test_signal_exit_receipt_is_frozen_before_an_unrelated_buy_veto(store, monkeypatch):
    q = replace(quote("AO29", at=stamp()), asset_class="BONOS")
    broker = PaperBroker(store, require_supervisor=True, clock_fn=lambda: BASE, daily_loss_pct=None)
    monkeypatch.setattr(broker, "_decide_fixed_income", lambda *_: ("BUY", Decimal(".82"), "signal", {}))
    broker.on_quote(q, allow_new_openings=False, evaluate_when_blocked=True,
                    opening_block_reason="SCANNER_INFEASIBLE")
    with store.connect() as db:
        decision = json.loads(db.execute("SELECT features_json FROM paper_decisions").fetchone()[0])
        receipt = decision["signal_exit_admission"]
        assert receipt["evaluated_at"] == stamp() and receipt["reader_age_us"] == 0
        assert db.execute("SELECT reason FROM trade_gate_evaluations").fetchone()[0] == "SCANNER_INFEASIBLE"
        assert not db.execute("SELECT 1 FROM paper_fills").fetchall()


def test_slow_sqlite_read_cannot_keep_an_expired_quote_or_exit_proof_alive(store, monkeypatch):
    import bm_exit_supervisor as guard
    from bs_instrument_contracts import utc_microseconds

    monkeypatch.setattr(guard, "iol_exit_proof_required", lambda: True)
    monkeypatch.setattr(guard, "iol_exit_socket_digest", lambda _: "b" * 64)
    proof = f"iol_exit_proof={guard.exit_scope_digest([])}:{'b' * 64}:{utc_microseconds(BASE) + 1_000_000}"
    with store.connect() as db:
        db.execute("UPDATE paper_exit_reader_state SET detail=?", (proof,))
    original = store.connect
    current = [stamp()]

    def connect():
        current[0] = stamp(1_000_001)
        return original()

    monkeypatch.setattr(store, "connect", connect)
    for limit, expected in ((1, "RECEIPT_STALE_OR_FUTURE"), (2, "EXIT_READER_COVERAGE_EXPIRED")):
        current[0] = stamp()
        broker = PaperBroker(store, require_supervisor=True, clock_fn=lambda: current[0],
                             quote_max_age_seconds=limit)
        assert broker.decide(quote(at=stamp()))[2] == expected


def test_locked_buy_uses_existing_write_transaction_and_retains_evidence(store, monkeypatch):
    broker = PaperBroker(store, require_supervisor=True, clock_fn=lambda: stamp(1))
    original = broker._specialized_decision_error

    def change_reader(connection, *args):
        assert connection.in_transaction
        connection.execute("UPDATE paper_exit_reader_state SET state='VERIFYING'")
        return original(connection, *args)

    monkeypatch.setattr(broker, "_specialized_decision_error", change_reader)
    features = {}
    assert broker._open(quote(at=stamp()), Decimal(".8"), features) == (False, "EXIT_READER_UNAVAILABLE", None)
    assert features["exit_admission"]["locked"] is True
    assert features["exit_admission"]["reader_state"] == "VERIFYING"
    assert not store.open_positions()


def test_accepted_paper_fill_contains_its_locked_exit_receipt(store):
    broker = PaperBroker(store, require_supervisor=True, clock_fn=lambda: stamp(1))
    opened, reason, paper_id = broker._open(quote(at=stamp()), Decimal(".8"), {})
    assert opened, reason
    with store.connect() as db:
        payload = json.loads(db.execute(
            "SELECT payload_json FROM decision_evidence_snapshots WHERE decision_key=?",
            ("PAPER_FILL:" + paper_id,)).fetchone()[0])
        receipt = payload["inputs_used"]["exit_admission"]
        assert receipt["locked"] and receipt["reason"] == "READY"
        assert receipt["evaluated_at"] == payload["admission_at"] == stamp(1)
        assert receipt["reader_age_us"] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0

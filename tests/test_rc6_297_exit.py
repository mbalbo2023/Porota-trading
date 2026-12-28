"""Native PAPER EXIT veto, fresh recheck and atomic admission."""

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore
from test_rc6_exit_admission_factual_veto import AT, native


def stamp(seconds):
    return (datetime.fromisoformat(AT) + timedelta(seconds=seconds)).isoformat()


@pytest.fixture
def scanner(tmp_path, monkeypatch):
    # Only the IOL transport and economic model are synthetic. Existing EXIT
    # snapshots, decision keys, gates and scanner receipts are used as-is.
    monkeypatch.delenv("POROTA_RUNTIME_SCHEMA_READY", raising=False)
    clock = [AT]
    store = PaperStore(str(tmp_path / "paper.db"))
    broker = PaperBroker(store, clock_fn=lambda: clock[0], require_supervisor=True,
                         daily_loss_pct=None)
    calls = []
    policy = dict(state="PASS", open_positions=1, limit=2)

    def buy(q, at):
        calls.append(at)
        return "BUY", Decimal(1), "FI_NATIVE_INTRADAY_MODEL_CANDIDATE", {}

    def refuse(q, score, features):
        # A valid signal and capacity can still be refused by a later gate.
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            _, error = broker._timed_admission(q, connection=db, features=features)
            assert not error
            features["sector_locked"] = policy.copy()
        return False, "SYNTHETIC_LATER_VETO", None

    monkeypatch.setattr(broker, "_decide_fixed_income", buy)
    monkeypatch.setattr(broker, "_candidate_economics", lambda *a: {"passed": True})
    monkeypatch.setattr(broker, "admit_paper_candidate", refuse)

    def tick(second, *, ready=True, generation="a", event=None, reader=None,
             funded=True, fresh=True, settlement="A-24HS"):
        clock[0] = at = stamp(second)
        event_at = stamp(second if event is None else event)
        with store.connect() as db:
            db.execute("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?,'RUNNING','')", (at,))
            db.execute("INSERT OR REPLACE INTO paper_exit_reader_state VALUES(1,?,?,'')",
                       (stamp(reader) if reader is not None else at, "READY" if ready else "DEGRADED"))
        original = native("BONOS")
        identity = [original.symbol, "BONOS", original.market, original.currency, settlement]
        evidence = dict(original.iol_trade_evidence, gateway_generation=generation * 64, identity=identity,
                        trade_at=event_at, received_at=event_at, quote_received_at=at)
        q = replace(original, settlement=settlement, observed_at=at, book_at=event_at, trade_at=event_at,
                    iol_trade_evidence=evidence)
        row = dict(identity=identity, fresh_pair=fresh, read_started=True,
                   trade_at=event_at, book_at=event_at, quote_at=at)
        broker.on_quote(q, scanner_receipt=row, allow_new_openings=funded,
                        opening_block_reason="" if funded else "NO_BUDGET", observation_only=not funded)
        return row
    return tick, store, policy, calls


def test_native_veto_and_fresh_recheck_do_not_run_legacy_observer(scanner):
    tick, store, _, calls = scanner
    blocked = tick(0, ready=False)
    assert blocked["action"] == "HOLD"
    assert "exit_signal_shadow" not in blocked
    assert "exit_shadow_recovery" not in blocked
    assert calls == []
    recovered = tick(10)
    assert recovered["action"] == "BUY"
    assert "exit_shadow_recovery" not in recovered
    assert calls == [stamp(10)]
    with store.connect() as db:
        assert [r[0] for r in db.execute("SELECT action FROM paper_decisions ORDER BY id")] == ["HOLD", "BUY"]
        assert db.execute("SELECT reason FROM trade_gate_evaluations").fetchone()[0] == "SYNTHETIC_LATER_VETO"
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_native_recheck_preserves_one_turn_not_a_fill(scanner):
    from rc6_dynamic_universe.iol_coverage import scanner_turns
    tick, store, _, calls = scanner
    first = tick(0, ready=False)
    current = tick(10)
    assert first["action"] == "HOLD" and current["action"] == "BUY"
    assert first["decision_key"] != current["decision_key"]
    assert calls == [stamp(10)]
    key = current["identity"]
    current.update(stage="PAPER_ENTRY", priority="WARM", allow_new_openings=True,
                   reason="PAPER_BROKER_CALLED", request=[key[0], key[1], key[4]])
    assert scanner_turns([current], {})[key[1]] == {
        "ENTRY_EVALUATION": 1, "NATIVE_BUY": 1, "DECISIONS": 1}
    assert not store.open_positions()
    with store.connect() as db:
        assert not db.execute("SELECT * FROM paper_fills").fetchall()
        assert db.execute("SELECT reason FROM trade_gate_evaluations").fetchone()[0] == "SYNTHETIC_LATER_VETO"

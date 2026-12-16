"""Keep the actual daily-risk clock separate from the candidate quote."""
import json

import pytest

from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError, portfolio_capacity
from tests.test_rc6_final_shared_risk import START, NEXT, make_broker, spot_quote


@pytest.mark.parametrize("locked", [True, False])
def test_rejected_admission_carries_independent_clock(tmp_path, monkeypatch, locked):
    import bm_exit_supervisor

    broker = make_broker(tmp_path, [NEXT])
    broker.require_supervisor = True
    monkeypatch.setattr(bm_exit_supervisor, "admission_at_snapshot",
                        lambda store, clock_fn, **kwargs: (clock_fn(), ""))
    record = dict(currency="ARS", evaluated_at=NEXT, input_at=NEXT, reused=False,
                  issues=[dict(origin="POSITION", symbol="TXAR", reason="BOOK_STALE")],
                  truncated=False)
    monkeypatch.setattr(broker.daily_risk, "evaluate", lambda *a, **k: {
        "ARS": {"state": "STALE_MARKS", "stale_marks": record}})
    candidate = spot_quote(START)
    features = {}
    with broker.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        clock, error = broker._timed_admission(candidate, connection=db if locked else None, features=features)
    assert clock == NEXT and error == "DAILY_RISK_STALE_MARKS"
    broker.store.record_gates(candidate, "decision-1", "APPROVE", "OFF", "BLOCKED", "BLOCKED",
                              error, detail=features)
    with broker.store.connect() as db:
        evidence = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots "
                                         "WHERE decision_key='decision-1'").fetchone()[0])
    assert evidence["quote_used"]["observed_at"] == START
    assert evidence["inputs_used"]["daily_risk_block"] == dict(record, stage="ADMISSION", locked=locked)
    assert "exit_admission" not in features


@pytest.mark.parametrize("locked", [True, False])
def test_capacity_preserves_mark_provenance_and_does_not_treat_preview_as_commit(tmp_path, monkeypatch, locked):
    broker = make_broker(tmp_path, [NEXT])
    calls = []
    record = dict(currency="ARS", evaluated_at=NEXT, input_at=NEXT, reused=False,
                  issues=[dict(origin="FCI", symbol=None, reason="NAV_STALE")], truncated=False)

    def evaluate(at, *, connection, quotes, projection_only=False):
        calls.append((connection.in_transaction, projection_only))
        return {"ARS": {"state": "STALE_MARKS", "stale_marks": record}}

    monkeypatch.setattr(broker.daily_risk, "evaluate", evaluate)
    with broker.store.connect() as db:
        if locked:
            db.execute("BEGIN IMMEDIATE")
        with pytest.raises(ConcurrentRiskGateError, match="^DAILY_RISK_STALE_MARKS$") as exc:
            portfolio_capacity(broker, "ARS", NEXT, connection=db if locked else None)
    assert calls == [(True, not locked)]
    features = {}
    exc.value.record_block(features, "CAPACITY")
    assert features["daily_risk_block"] == dict(record, stage="CAPACITY", locked=locked)
    other = {}
    ConcurrentRiskGateError("OTHER").record_block(other, "CAPACITY")
    assert other == {}

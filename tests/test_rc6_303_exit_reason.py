"""Reconcile a debt exit with its intent, independently of the sale posting."""
from datetime import datetime, timedelta
import json

import pytest

from bs_instrument_contracts import utc_microseconds
from rc6_paper_retrospective import materialize
from rc6_trader_dashboard.components import value_html
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import CLOSE_DETAIL
from tests.test_rc6_paper_retrospective import native, position, read_report


AT = datetime.fromisoformat("2026-12-15T14:09:49.637146+00:00")
NOW = AT + timedelta(minutes=15)
POSTING = "FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT"


def seed(store, *, family="BONOS", fault="", review=False, cause="MAX_HOLD_PAPER"):
    stamp = AT.isoformat()
    opened = (AT - timedelta(minutes=30, seconds=7)).isoformat()
    closed = (AT + timedelta(seconds=52)).isoformat()
    clock = (AT + timedelta(microseconds=1)).isoformat() if fault == "clock" else stamp
    policy = {"max_hold_minutes": 30, "end_of_day": True, "exit_at": (AT-timedelta(seconds=7)).isoformat()}
    evidence = dict(eod_due=False, hold_cause="MAX_HOLD_PAPER", price_state="WITHIN_THRESHOLDS",
                    state="EXIT_DUE", detail="private account detail")
    if review:
        plan = dict(schema="rc6.fi-intraday-review.v1", review_at=policy["exit_at"],
                    deadline_at=(AT+timedelta(minutes=10)).isoformat(),
                    identity=["GGAL",family,"BYMA","ARS","INMEDIATA"])
        policy.update(intraday_review=plan, exit_at=plan["deadline_at"], max_hold_minutes=360)
        evidence["first_max_hold_review"] = dict(plan, decision="HOLD", evaluated_at=plan["review_at"],
            reason="FI_REVIEW_QUALIFIED", qualified=True, immediate_exit_net="-0.21", continuation_net="0.26",
            stressed_net="-0.35", net_advantage_after_stress="0.33", private="private account detail")
        evidence["max_hold_review"] = dict(plan, decision="EXIT", evaluated_at=clock,
                                            reason="FI_REVIEW_BID_REVERSAL", private="private account detail")
        if fault == "deadline":
            for k in ("max_hold_review", "first_max_hold_review"):
                evidence[k]["deadline_at"] = closed
        if fault == "identity":
            policy["intraday_review"]["identity"][0] = "AL30"
        if fault == "advantage":
            evidence["first_max_hold_review"]["net_advantage_after_stress"] = "0.34"
        if fault == "partial":
            evidence["first_max_hold_review"].update(continuation_net="-0.04",
                net_advantage_after_stress="0.03", full_recovery=False, projected_move="0.17", stress_debit="0.14")
    if cause == "STOP_PAPER":
        evidence.update(price_state="STOP_PAPER", hold_cause=None)
    with store.connect() as db:
        position(db, "bond", opened=opened, closed=closed)
        db.execute("""UPDATE paper_positions SET asset_class=?,close_reason=?,features_json=?""",
                   (family, POSTING, json.dumps(dict(exit_policy=policy, fixed_income_exit_plan=policy))))
        if fault != "intent":
            db.execute("INSERT INTO paper_exit_intents VALUES('bond','CLOSED',?,?,'',?,1)",
                       ("TAKE_PROFIT_PAPER" if fault == "cause" else cause, stamp, closed))
        db.execute("INSERT INTO paper_exit_assessments VALUES('bond',?,?,?,?)",
                   ("LATEST" if fault == "original" else "ORIGINAL", clock,
                    utc_microseconds(clock) + (fault == "microseconds"), json.dumps(evidence)))


def inspect(store):
    report = read_report(materialize(at=NOW))
    with Store(store.path, now=NOW) as ro:
        proj = Projection(ro)
        row, = proj.positions(closed=True).rows
        diary, = proj.performance(today=True).rows
        assert not ro.errors
    return report["operations"][0]["exit_assessment"], row, diary


@pytest.mark.parametrize("family", ["BONOS", "LETRAS", "OBLIGACIONES"])
@pytest.mark.parametrize("cause", ["MAX_HOLD_PAPER", "STOP_PAPER"])
def test_settlement_is_not_the_reason_for_the_first_intent(native, family, cause):
    _, store = native
    seed(store, family=family, cause=cause)
    exit, row, diary = inspect(store)
    assert exit["original_exit_reason"] == row["exit_original_cause"] == cause
    assert exit["ledger_close_reason"] == row["close_reason"] == POSTING
    assert exit["intent_due_at"] == AT.isoformat() != row["closed_at"]
    assert diary["exit_reasons"] == f"{cause} (1/1)"
    assert "private account" not in json.dumps(exit)
    if cause == "MAX_HOLD_PAPER":
        assert "FIRST_TRIGGER_NOT_RETAINED" not in exit["missing_inputs"]
        assert "30 min" in row["close_analysis"]["mandato"]
        assert "Sin" in row["close_analysis"]["revisión de permanencia"]
        assert "umbrales" in row["close_analysis"]["precio al decidir"]
    with store.connect() as db:
        assert db.execute("SELECT close_reason FROM paper_positions").fetchone()[0] == POSTING
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["clock", "intent", "original", "cause", "microseconds"])
def test_later_assessment_or_unmatched_intent_cannot_explain_a_sale(native, fault):
    _, store = native
    seed(store, fault=fault)
    exit, row, diary = inspect(store)
    assert exit["original_exit_reason"] is row["exit_original_cause"] is None
    assert exit["ledger_close_reason"] == row["close_reason"] == POSTING
    assert "0/1" in diary["reason_coverage"] and not diary["exit_reasons"]
    assert row["reason"] != POSTING and not row.get("exit_due_at")


def test_partial_recovery_remains_a_valid_continuation_receipt(native):
    _, store = native
    seed(store, review=True, fault="partial")
    exit, row, _ = inspect(store)
    first = exit["first_max_hold_review"]
    assert first["decision"] == "HOLD" and first["net_advantage_after_stress"] == "0.03"
    assert first["continuation_net"] == "-0.04" and first["full_recovery"] is False
    field, = (f for f in CLOSE_DETAIL(row) if f.key == "close_analysis")
    assert "ventaja de continuar tras estrés" in value_html(row, field)


@pytest.mark.parametrize("fault", ["", "deadline", "identity", "advantage"])
def test_first_continuation_and_eventual_sale_are_separate_observations(native, fault):
    _, store = native
    seed(store, review=True, fault=fault)
    exit, row, _ = inspect(store)
    field, = (f for f in CLOSE_DETAIL(row) if f.key == "close_analysis")
    html = value_html(row, field)
    assert exit["original_exit_reason"] == "MAX_HOLD_PAPER"
    assert "private account" not in json.dumps(exit) + html
    if fault == "advantage":
        assert not exit.get("first_max_hold_review") and "ventaja de continuar tras estrés" not in html
        assert exit["max_hold_review"]["decision"] == "EXIT"
    elif fault:
        assert not exit.get("first_max_hold_review") and "FI_REVIEW_BID_REVERSAL" not in html
        assert not exit.get("max_hold_review")
    else:
        assert exit["first_max_hold_review"]["decision"] == "HOLD"
        assert exit["max_hold_review"]["decision"] == "EXIT"
        assert "FI_REVIEW_BID_REVERSAL" in html and "ARS" in html
        assert "ventaja de continuar tras estrés" in html

"""One EOD reassessment, one audited next session, zero synthetic fills."""
from dataclasses import replace
import json

import pytest

from be_paper_engine import D, PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from rc6_spot_carry import prior_session_reference
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors


def at(day, time):
    return f"2026-08-{day}T{time}:00-03:00"


def book(day, time, price):
    return replace(quote(at=at(day,time), price=price, bid_size="10000"), metadata_source="IOL_REST")


@pytest.fixture
def broker(tmp_path, monkeypatch, reviewed_spot_sectors):
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY","RISK_CHECKED_NEXT_SESSION")
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES","360")
    return PaperBroker(PaperStore(str(tmp_path/"paper.db")), session_policy=PaperSessionPolicy())


def prepare(broker, gap="102", rising=True, opened="12:00"):
    if gap:
        broker.store.add_quote(book("27","16:50","100"))
        broker.store.add_quote(book("28","10:30",gap))
    result = broker._open(quote(at=at("28",opened)), D(".85"), {})
    assert result[0], result
    p = broker.store.open_positions()[0]
    for n in range(8):
        q = book("28",f"16:{43+n}", str(D("100")+n*D(".3")) if rising else "100")
        broker.store.add_quote(q)
    return p,q


def sup(broker, q):
    return PositionExitSupervisor(broker, clock_fn=lambda:q.observed_at,
            session_policy=broker.session_policy, max_hold_minutes=360)


def receipt(broker):
    with broker.store.connect() as db:
        return json.loads(db.execute("SELECT receipt_json FROM paper_spot_carry").fetchone()[0])


def test_carry_restarts_weekend_and_closes_at_remaining_trading_minutes(broker):
    p,q = prepare(broker)
    verdict = sup(broker,q).supervise(p,q,q.observed_at)
    proof = receipt(broker)
    assert proof["decision"] == "CARRY", proof
    assert verdict.state == "OPEN"
    assert proof["resume_at"] == at("31","10:30")
    assert proof["deadline_at"] == at("31","11:30")
    assert D(proof["net_advantage_after_stress"]) > 0
    assert D(proof["reference_net"]) <= D(proof["immediate_exit_net"])
    restarted = PaperBroker(PaperStore(broker.store.path), session_policy=broker.session_policy)
    assert sup(restarted,q).supervise(p,None,at("29","11:00")).cause is None
    with restarted.store.connect() as db:
        assert prior_session_reference(db,p,at("31","00:00")) == D(proof["reference_net"])
        assert db.execute("SELECT count(*) FROM paper_fills").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM paper_spot_carry").fetchone()[0] == 1
    opening = book("31","10:31","102")
    restarted.store.add_quote(opening)
    restarted.daily_risk.evaluate(opening.observed_at)
    verdict = sup(restarted,opening).supervise(p,opening,opening.observed_at)
    assert verdict.state == "OPEN", verdict
    end = book("31","11:30","102")
    restarted.store.add_quote(end)
    verdict = sup(restarted,end).supervise(p,end,end.observed_at)
    assert verdict.state == "CLOSED" and verdict.cause == "OVERNIGHT_CARRY_EXIT"
    assert len(restarted.store.recent_closed()) == 1
    with restarted.store.connect() as db:
        trace = json.loads(db.execute("""SELECT evidence_json FROM paper_exit_assessments
            WHERE phase='ORIGINAL'""").fetchone()[0])["exit_clock"]
        assert trace["original_clock"] == "EOD_PAPER" and trace["intent_minus_deadline_s"] == 0
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()
        fills = [dict(row) for row in db.execute("SELECT * FROM paper_fills ORDER BY id")]
        assert [row["side"] for row in fills] == ["BUY_SIMULATED", "SELL_SIMULATED"]
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    closed, = restarted.store.recent_closed()
    assert D(closed["net_pnl"]) == D(closed["gross_pnl"]) - sum(D(row["costs"]) for row in fills)
    assert receipt(restarted) == proof


@pytest.mark.parametrize("params,reason",[
    ({"gap":None},"CARRY_GAP_HISTORY_UNVERIFIED"),
    ({"gap":"96"},"CARRY_NET_AFTER_GAP_INSUFFICIENT"),
    ({"rising":False},"CARRY_SIGNAL_NOT_POSITIVE"),
    ({"opened":"10:55"},"MAX_HOLD_BEFORE_NEXT_SESSION"),
])
def test_insufficient_evidence_or_max_hold_preserves_eod(broker,params,reason):
    p,q = prepare(broker,**params)
    verdict = sup(broker,q).supervise(p,q,q.observed_at)
    assert verdict.cause == "EOD_PAPER"
    assert receipt(broker)["reason"] == reason


def test_stop_after_approval_supersedes_carry(broker):
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    stop = book("28","16:55","90")
    broker.store.add_quote(stop)
    assert sup(broker,stop).supervise(p,stop,stop.observed_at).cause == "STOP_PAPER"


def test_exit_intent_before_recovery_cannot_be_reversed(broker):
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,None,q.observed_at).cause == "EOD_PAPER"
    assert sup(broker,q).supervise(p,q,q.observed_at).cause == "EOD_PAPER"
    assert receipt(broker)["decision"] == "EXIT"


def test_risk_and_depth_cannot_be_bypassed(broker):
    p,q = prepare(broker)
    broker.max_total_exposure_pct = D("0")
    assert sup(broker,q).supervise(p,q,q.observed_at).cause == "EOD_PAPER"
    assert receipt(broker)["reason"] == "CARRY_CASH_OR_EXPOSURE"


def test_intraday_mode_and_legacy_flag_cannot_bypass_eod(broker, monkeypatch):
    p,q = prepare(broker)
    monkeypatch.setenv("PAPER_EOD_POLICY","CARRY_ELIGIBLE")
    features = json.loads(p["features_json"])
    features["execution_style"] = "SCALPING_PAPER"
    p["features_json"] = json.dumps(features)
    result = sup(broker,q).supervise(p,q,q.observed_at)
    assert result.cause == "EOD_PAPER"
    with broker.store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_spot_carry").fetchone()[0] == 0


def test_no_rebate_assumed_for_carry_but_preserved_for_intraday(broker):
    q = quote(at=at("28","12:00"))
    broker.intraday_fee_rebate = True
    spot = broker._candidate_economics(q,{})
    fast = broker._candidate_economics(q,{"execution_style":"SCALPING_PAPER"})
    assert spot["full_leg_rate"] == spot["rebated_leg_rate"]
    assert D(fast["full_leg_rate"]) > D(fast["rebated_leg_rate"])


def test_unverified_year_does_not_defer_a_close():
    from datetime import date
    from rc6_spot_carry import _next_day
    with pytest.raises(ValueError,match="NEXT_SESSION_UNVERIFIED"):
        _next_day(date(2026,12,30))


@pytest.mark.parametrize("arrival,expected", [("10:30","CARRY"), ("10:31","EXIT"), ("10:32","EXIT")])
def test_gap_sample_has_to_be_available_before_remaining_time_expires(broker, arrival, expected):
    broker.store.add_quote(book("27","16:50","100"))
    early = book("28","10:30","102")
    broker.store.add_quote(replace(early, observed_at=at("28",arrival)))
    p,q = prepare(broker, gap=None, opened="11:01")
    verdict = sup(broker,q).supervise(p,q,q.observed_at)
    proof = receipt(broker)
    assert proof["remaining_trading_seconds"] == 60
    assert proof["decision"] == expected, proof
    if expected == "EXIT":
        assert verdict.cause == "EOD_PAPER"
        assert proof["reason"] == "CARRY_GAP_OUTSIDE_REMAINING_WINDOW"
        assert proof["gap_pairs_outside_deadline"] == 1
    else:
        assert "gap_sensitivity" not in proof
        assert proof["gap_inputs"]["observed_sessions"] == 1
        assert len(proof["gap_inputs"]["scenario_nets"]) == 1
        assert D(proof["reference_net"]) <= D(proof["immediate_exit_net"])


def test_single_winning_gap_inputs_frozen_without_alternative_decision(broker):
    broker.store.add_quote(book("26","16:50","100"))
    broker.store.add_quote(book("27","10:30","100"))
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    proof = receipt(broker)
    assert proof["decision"] == "CARRY"
    assert "gap_sensitivity" not in proof
    inputs = proof["gap_inputs"]
    assert set(inputs) == {"schema", "observed_sessions", "scenario_nets"}
    assert inputs["observed_sessions"] == 2
    assert len(inputs["scenario_nets"]) == len(proof["gap_pairs"]) == 2
    assert sum(map(D, inputs["scenario_nets"])) / 2 == D(proof["modeled_gap_net_mean"])


def test_changed_session_does_not_extend_or_reauthorize_a_carry(broker):
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    original = receipt(broker)
    from datetime import time
    resumed = sup(broker,q)
    resumed.session_policy = PaperSessionPolicy(open_time=time(10,35))
    observed = resumed.supervise(p,None,at("31","10:33"))
    assert observed.cause == "OVERNIGHT_CARRY_EXIT" and observed.state == "EXIT_PENDING_MARKET_CLOSED"
    assert receipt(broker) == original


def test_future_risk_snapshot_cannot_validate_reopening(broker):
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    first = book("31","10:31","102")
    broker.store.add_quote(first)
    broker.daily_risk.evaluate(at("31","10:32"))
    verdict = sup(broker,first).supervise(p,first,first.observed_at)
    assert verdict.cause == "OVERNIGHT_CARRY_EXIT"
    with broker.store.connect() as db:
        original = json.loads(db.execute("""SELECT evidence_json FROM paper_exit_assessments
            WHERE phase='ORIGINAL'""").fetchone()[0])
    assert original["spot_carry"]["reason"] == "CARRY_RISK_CLOCK_UNVERIFIED"
    assert original["hold_cause"] is None


def test_economic_ratio_and_gate_authority_are_separate(broker):
    # Proportional PAPER example, not an account-specific tariff or a
    # prediction that either threshold will be hit before the deadline.
    q = quote(at=at("28","12:00"))
    broker.intraday_fee_rebate = True
    broker.target_gain_pct = D(".05")
    broker.stop_loss_pct = D(".02")
    broker.slippage = D(".0002")
    broker.min_net_reward_risk = D("1.20")
    broker.economics_mode = "REPORT_ONLY"
    features = {}
    assert broker._economic_admission(q, features) == ""
    review = features["economics"]
    assert not review["passed"] and features["economics_mode"] == "REPORT_ONLY"
    assert D(review["net_reward_risk"]).quantize(D(".00001")) == D(".94132")
    assert D(review["breakeven_win_rate"]).quantize(D(".0001")) == D(".5151")
    broker.economics_mode = "BINDING"
    assert broker._economic_admission(q, {}) == "ECONOMICS_BINDING_NET_REWARD_RISK_INSUFFICIENT"
    fast = {"execution_style":"SCALPING_PAPER"}
    assert broker._economic_admission(q, fast) == ""
    assert D(fast["economics"]["net_reward_risk"]).quantize(D(".00001")) == D("1.42838")


def test_carry_gap_capture_budget_does_not_change_paper_decision(broker, monkeypatch):
    import rc6_spot_carry as carry
    monkeypatch.setattr(carry,"MAX_GAP_INPUTS",0)
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    proof = receipt(broker)
    assert proof["decision"] == "CARRY"
    assert D(proof["net_advantage_after_stress"]) > 0
    assert "gap_sensitivity" not in proof
    assert proof["gap_inputs"] == dict(schema=carry.GAP_INPUT_SCHEMA, observed_sessions=1,
                                       reason="CARRY_GAP_INPUT_BUDGET_EXCEEDED")


def test_real_carry_receipt_is_evaluated_only_by_postclose_materializer(broker, monkeypatch):
    from datetime import datetime
    import sqlite3
    from pathlib import Path
    from contextlib import closing
    import rc6_counterfactual_close as close
    import sys
    # The audited December global postclose slot is admitted; do not
    # bypass the existing calendar/closed-market guards in this test.
    dates = {"26":"2026-11-30","27":"2026-12-01","28":"2026-12-02"}
    monkeypatch.setattr(sys.modules[__name__],"at",lambda day,clock: f"{dates[day]}T{clock}:00-03:00")
    broker.store.add_quote(book("26","16:50","100"))
    broker.store.add_quote(book("27","10:30","100"))
    p,q = prepare(broker)
    assert sup(broker,q).supervise(p,q,q.observed_at).state == "OPEN"
    proof = receipt(broker)
    assert "gap_sensitivity" not in proof
    # Synthetic fixture only; actual native PAPER receipt/event unchanged.
    path = Path(broker.store.path)
    monkeypatch.setenv("PAPER_V17_DB_PATH",str(path))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    with broker.store.connect() as db:
        db.execute("UPDATE observer_state SET mode='PRODUCTION_PAPER',real_orders_sent=0,session_state='MARKET_CLOSED' WHERE id=1")
    target = close._reports(path,None)/close.DB_NAME
    assert not target.exists()
    closed = datetime.fromisoformat("2026-12-02T18:25:00-03:00")
    assert close.materialize(at=closed)["daily_admission"] == "PUBLISHED"
    with closing(sqlite3.connect(target)) as db:
        result, = db.execute("SELECT result_json FROM carry_gap_evaluations").fetchone()
        learned = json.loads(result)
    assert learned["decision"] == "EXIT" and learned["paper_decision"] == "CARRY"
    assert D(learned["leave_one_session_out_min_advantage"]) <= 0
    assert receipt(broker) == proof

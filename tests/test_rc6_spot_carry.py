"""One EOD reassessment, one audited next session, zero synthetic fills."""
from dataclasses import replace
import json

import pytest

from be_paper_engine import D, PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from rc6_spot_carry import prior_session_reference
from test_production_paper_v1634 import quote


def at(day, time):
    return f"2026-08-{day}T{time}:00-03:00"


def book(day, time, price):
    return replace(quote(at=at(day,time), price=price, bid_size="10000"), metadata_source="IOL_REST")


@pytest.fixture
def broker(tmp_path, monkeypatch):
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
        comparison = json.loads(db.execute("""SELECT detail FROM paper_events
            WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'""").fetchone()[0])
        assert D(comparison["actual_minus_eod_mark"]) == D(comparison["actual_net"]) - D(proof["immediate_exit_net"])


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

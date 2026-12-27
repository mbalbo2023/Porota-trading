"""PAPER only. Synthetic book paths replayed through the deployed exit route."""
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
import json

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors


AT = datetime.fromisoformat("2026-08-28T16:30:00-03:00")


@pytest.fixture
def broker(tmp_path, monkeypatch, reviewed_spot_sectors):
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", "RISK_CHECKED_NEXT_SESSION")
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "360")
    return PaperBroker(PaperStore(str(tmp_path / "paper.db")), session_policy=PaperSessionPolicy())


def add(broker, at, price, **kw):
    q = replace(quote(price=str(price), bid_size="10000", at=at.isoformat()), metadata_source="IOL_REST", **kw)
    broker.store.add_quote(q)
    return q


def path(broker, due=AT, slope=".37", final="101.00", count=8):
    result = broker._open(quote(at=(due - timedelta(hours=6)).isoformat()), D(".85"), {})
    assert result[0], result
    p = broker.store.open_positions()[0]
    for i in reversed(range(count)):
        q = add(broker, due - timedelta(minutes=i), D(final) - i * D(slope))
        assert q.bid > D(p["stop_price"])
    return p, q


def run(broker, p, q, *, limit=360, at=None):
    now = at or q.observed_at
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda:now, session_policy=broker.session_policy,
                                        max_hold_minutes=limit)
    return supervisor.supervise(p, q, now)


def assessment(broker, phase="LATEST"):
    with broker.store.connect() as db:
        return json.loads(db.execute("SELECT evidence_json FROM paper_exit_assessments WHERE phase=?",
                                     (phase,)).fetchone()[0])


def test_review_losing_bid_and_hard_deadline_survive_restart(broker):
    p, q = path(broker)
    result = run(broker, p, q)
    assert result.state == "OPEN" and result.cause is None, result
    proof = assessment(broker)["max_hold_review"]
    assert proof["decision"] == "HOLD" and D(proof["immediate_exit_net"]) < 0
    assert D(proof["continuation_net"]) > 0
    assert proof["deadline_at"] == (AT + timedelta(minutes=7)).isoformat()
    assert len(proof["snapshots"]) == 8
    from tests.test_rc6_spot_horizon import shadow_replay
    closed_as_of = AT.replace(hour=18,minute=0,second=0).isoformat()
    original_path = shadow_replay(broker,p["paper_id"],closed_as_of)["path"]
    restarted = PaperBroker(PaperStore(broker.store.path), session_policy=broker.session_policy)
    assert run(restarted, p, q).state == "OPEN"
    assert shadow_replay(restarted,p["paper_id"],closed_as_of)["path"] == original_path
    later = add(restarted, AT + timedelta(minutes=1), "101.4")
    assert run(restarted, p, later).state == "OPEN"
    last = add(restarted, AT + timedelta(minutes=7), "101.8")
    assert run(restarted, p, last).cause == "MAX_HOLD_PAPER"
    evidence = assessment(restarted, "ORIGINAL")
    assert evidence["max_hold_review"]["reason"] == "INTRADAY_DEADLINE_REACHED"
    assert evidence["exit_clock"]["intent_minus_deadline_s"] == 0
    with restarted.store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_spot_carry").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW'").fetchone()[0] == 1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert [row[0] for row in db.execute("SELECT side FROM paper_fills ORDER BY id")] == ["BUY_SIMULATED", "SELL_SIMULATED"]
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()
    comparison = shadow_replay(restarted,p["paper_id"],closed_as_of)["comparison"]
    assert D(comparison["actual_minus_max_hold_mark"]) == D(comparison["actual_net"]) - D(proof["immediate_exit_net"])


@pytest.mark.parametrize("price,cause", [
    ("100.8", "MAX_HOLD_PAPER"), ("95", "STOP_PAPER"), ("110", "TAKE_PROFIT_PAPER"),
])
def test_exit_on_first_deterioration_and_observe_price_priority(broker, price, cause):
    p, q = path(broker)
    assert run(broker, p, q).state == "OPEN"
    later = add(broker, AT + timedelta(seconds=10), price)
    assert run(broker, p, later).cause == cause
    evidence = assessment(broker, "ORIGINAL")
    if cause == "MAX_HOLD_PAPER":
        assert evidence["max_hold_review"]["reason"] == "INTRADAY_BID_REVERSAL"
    else:
        assert evidence["price_state"] == cause


@pytest.mark.parametrize("args,reason", [
    ({"slope":"0"}, "INTRADAY_SIGNAL_NOT_POSITIVE"),
    ({"slope":".23","final":"100.1"}, "INTRADAY_RECOVERY_INSUFFICIENT"),
    ({"count":7}, "CARRY_BID_SIGNAL_UNVERIFIED"),
])
def test_a_loss_does_not_authorize_waiting(broker, args, reason):
    p, q = path(broker, **args)
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    assert assessment(broker, "ORIGINAL")["max_hold_review"]["reason"] == reason


def test_exposure_still_vetoes_valid_momentum(broker):
    p, q = path(broker)
    broker.max_total_exposure_pct = D("0")
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    assert assessment(broker, "ORIGINAL")["max_hold_review"]["reason"] == "CARRY_CASH_OR_EXPOSURE"


def test_eod_cannot_roll_review_overnight(broker):
    due = AT.replace(minute=48)
    broker.intraday_fee_rebate = False
    p, q = path(broker, due, final="102.2")
    assert run(broker, p, q).state == "OPEN"
    assert assessment(broker)["max_hold_review"]["deadline_at"] == AT.replace(minute=50).isoformat()
    later = add(broker, due + timedelta(minutes=2), "101.4")
    assert run(broker, p, later).cause == "EOD_PAPER"
    assert assessment(broker, "ORIGINAL")["spot_carry"]["reason"] == "MAX_HOLD_BEFORE_NEXT_SESSION"


def test_legacy_and_prior_intent_are_never_extended(broker, monkeypatch):
    monkeypatch.delenv("PAPER_SPOT_CARRY_POLICY")
    p, q = path(broker)
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", "RISK_CHECKED_NEXT_SESSION")
    assert "max_hold_review" not in json.loads(p["features_json"])["exit_policy"]
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"


def test_prior_missing_book_persists_exit_even_after_recovery(broker):
    p, q = path(broker)
    assert run(broker, p, None, at=q.observed_at).state == "EXIT_PENDING_NO_QUOTE"
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"


def test_newer_snapshot_revokes_review_even_for_an_earlier_fresh_book(broker):
    p, q = path(broker)
    add(broker, AT + timedelta(microseconds=1), "101.3")
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    assert assessment(broker, "ORIGINAL")["max_hold_review"]["reason"] == "CARRY_BOOK_REVISED"


def test_scalping_native_candidate_has_independent_window_and_no_overnight(monkeypatch):
    """Exercise the existing synthetic A222 candidate, gates and guarded BUY."""
    import bv_paper_runtime as runtime
    import cf_intraday_scalping as scalping
    import rc6_paper_admission_gate as preopen
    from tests import test_rc6_a222_spot_scalping_guarded_release as fixture

    case = fixture.A222GuardedScalpingTests()
    case.setUp()
    try:
        record, terms = case._scalping_buy_candidate(financial_contract=fixture._contract(10),
                                                     with_volume_contract=False)
        case._seed_synthetic_exit_availability()
        for key, value in {
            "PAPER_SCALPING_MODE":"ACTIVE_PAPER", "PAPER_ECONOMIC_GATE_MODE":"BINDING",
            "PAPER_SECTOR_CONCENTRATION_POLICY":"OBSERVATION_ONLY",
            "PAPER_SCALPING_TARGET_GAIN_PCT":"0.05", "PAPER_SPOT_CARRY_POLICY":"RISK_CHECKED_NEXT_SESSION",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(runtime, "now_iso", lambda: fixture.AT.isoformat())
        monkeypatch.setattr(preopen, "admission_status", lambda *_a, **_k: (True, ""))
        assert scalping.promote_paper_candidate(case.store, record, at=fixture.AT) == "OPENED_SIMULATED"
        p, = case.store.open_positions()
        policy = json.loads(p["features_json"])["exit_policy"]
        assert "eod_disposition" not in policy
        assert policy["max_hold_review"]["samples"] == 15
        assert policy["max_hold_review"]["hold_minutes"] == 30
        assert policy["max_hold_review"]["deadline_at"] == (fixture.AT + timedelta(minutes=44)).isoformat()
        broker = PaperBroker(case.store, session_policy=PaperSessionPolicy())
        for index in range(15):
            bid = D("106.8") + D(".01")*index if index < 12 else D("108.35") + D(".05")*(index-12)
            q = replace(fixture._quote(at=fixture.AT + timedelta(minutes=16+index)), **terms)
            q = replace(q, bid=bid, ask=bid+D(".05"), metadata_source="IOL_REST")
            assert q.bid > D(p["stop_price"])
            case.store.add_quote(q)
        result = run(broker, p, q)
        assert result.state == "OPEN", assessment(broker)
        assert D(assessment(broker)["max_hold_review"]["immediate_exit_net"]) < 0
        final = replace(q, book_at=policy["max_hold_review"]["deadline_at"],
                        observed_at=policy["max_hold_review"]["deadline_at"])
        case.store.add_quote(final)
        assert run(broker, p, final).cause == "SCALPING_MAX_HOLD_PAPER"
        with case.store.connect() as db:
            assert db.execute("SELECT count(*) FROM paper_spot_carry").fetchone()[0] == 0
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    finally:
        case.doCleanups()


def test_etf_review_uses_frozen_exact_fee_and_grid_not_legacy_rate(monkeypatch, tmp_path):
    from tests import test_rc6_etf_cost_cycle as fixture

    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", "RISK_CHECKED_NEXT_SESSION")
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "60")
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    store, clock = PaperStore(str(tmp_path / "etf.db")), [fixture.AT]
    policy = fixture.synthetic_terms(minimum="10")
    broker, p, _ = fixture.fill_entry(store, clock, policy, monkeypatch)
    monkeypatch.setattr(broker, "_cost", lambda *a, **k: pytest.fail("legacy ETF cost"))
    for i in range(8):
        clock[0] = fixture.AT + timedelta(minutes=53+i)
        bid = D("98.2") + D(".30") * i
        q = replace(fixture.quote(clock[0], bid=bid, ask=bid+D(".1")), metadata_source="IOL_REST")
        store.add_quote(q)
    result = run(broker, p, q)
    assert result.state == "OPEN", assessment(broker)
    mark = assessment(broker)["max_hold_review"]["mark"]
    assert D(mark["exit_cost"]) == policy.leg_cost(q.bid*D(p["quantity"]), decision_at=clock[0])
    assert D(mark["net_mark"]) < 0


def test_future_equity_never_relaxes_risk_budget(broker):
    p, q = path(broker)
    with broker.store.connect() as db:
        db.execute("""INSERT INTO paper_equity_by_currency VALUES(NULL,?,'ARS','0','0','0','0','0','0','0','1000000')""",
                   ((AT + timedelta(microseconds=1)).isoformat(),))
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    assert assessment(broker, "ORIGINAL")["max_hold_review"]["reason"] == "CARRY_CAPITAL_CLOCK_UNVERIFIED"


@pytest.mark.parametrize("next_price,expected", [("101.8","69.9500"), ("100.8","-29.2400")])
def test_shadow_paired_paths_include_adverse_outcome_without_lookahead(broker, monkeypatch, tmp_path,
                                                                     next_price, expected):
    """The first n observations and BUY are identical. The next bid is withheld."""
    with monkeypatch.context() as legacy:
        legacy.delenv("PAPER_SPOT_CARRY_POLICY")
        old = PaperBroker(PaperStore(str(tmp_path / "baseline.db")), session_policy=broker.session_policy)
        original, at_limit = path(old)
        assert run(old, original, at_limit).cause == "MAX_HOLD_PAPER"
        immediate = D(old.store.recent_closed()[0]["net_pnl"])
    p, q = path(broker)
    assert all(p[key] == original[key] for key in ("quantity", "entry_cost", "entry_price", "opened_at",
                                                  "stop_price", "target_price"))
    assert q == at_limit and immediate == D("-9.4100")
    assert run(broker, p, q).state == "OPEN"
    opening = assessment(broker)["max_hold_review"]
    assert D(opening["immediate_exit_net"]) == immediate
    # Test two different future paths after exactly the same review decision.
    seconds = 420 if D(next_price) > q.bid else 10
    later = add(broker, AT + timedelta(seconds=seconds), next_price)
    assert run(broker, p, later).state == "CLOSED"
    closed = broker.store.recent_closed()[0]
    assert D(closed["net_pnl"]) == D(expected)
    from rc6_trader_dashboard.paper_evidence import _exit_mandate
    evidence = assessment(broker, "ORIGINAL")
    report = {}
    row = dict(closed, features=json.loads(p["features_json"]), exit_original_assessment=evidence,
               exit_due_at=later.observed_at)
    _exit_mandate(row, report)
    assert report["límite intradiario"] == opening["deadline_at"]
    assert ("retrocedió" in report["revisión de permanencia"]) == (D(expected) < immediate)
    _exit_mandate(dict(row, exit_due_at=q.observed_at), report)
    assert report["revisión de permanencia"].startswith("Sin comprobante")


def test_short_window_cannot_be_valued_as_a_full_momentum_move(broker):
    p, q = path(broker, AT.replace(minute=49))
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    proof = assessment(broker, "ORIGINAL")["max_hold_review"]
    assert D(proof["remaining_window_fraction"]) == D(1)/7
    assert proof["reason"] == "INTRADAY_RECOVERY_INSUFFICIENT"


def test_eod_records_signal_evidence_for_missing_bids(broker):
    assert broker._open(quote(at=AT.replace(hour=12, minute=0).isoformat()), D(".85"), {})[0]
    p = broker.store.open_positions()[0]
    q = add(broker, AT.replace(minute=50), "101")
    assert run(broker, p, q).cause == "EOD_PAPER"
    with broker.store.connect() as db:
        proof = json.loads(db.execute("SELECT receipt_json FROM paper_spot_carry").fetchone()[0])
    assert proof["reason"] == "CARRY_BID_SIGNAL_UNVERIFIED"
    assert proof["bid_evidence"]["valid_distinct"] == 1
    assert proof["bid_evidence"]["required"] == 8
    assert proof["bid_evidence"]["spaced"] == 0
    assert proof["bid_evidence"]["latest_matches"] is True


@pytest.mark.parametrize("path", [{"eod_disposition":"REASSESS_AT_EOD"}, {"max_hold_review":{"samples":15}}])
def test_fixed_clock_replay_does_not_claim_to_reproduce_a_live_review(tmp_path, path):
    from tests import test_rc6_shadow_lab_runtime as fixture

    db = fixture.source(tmp_path)
    before = fixture.warm(db)
    exit_policy = {"mode":"SIMULATED", "stop_loss_price":"98", "take_profit_price":"105",
                   "end_of_day":True, "max_hold_minutes":360, **path}
    fixture.add_entry(db, features={"exit_policy":exit_policy})
    report, _ = fixture.tick(db, fixture.clock(391), before)
    names = {variant["policy"] for variant in report["entries"][0]["variants"]}
    assert "FIXED_CLOCK_BASELINE" in names and "FACTUAL_BASELINE" not in names
    assert report["source_database_effect"] == "READ_ONLY" and report["real_orders_sent"] == 0


def test_etf_carry_admission_never_spends_an_uncertain_intraday_rebate(tmp_path, monkeypatch):
    from tests import test_rc6_etf_cost_cycle as fixture

    store, clock = PaperStore(str(tmp_path / "etf_costs.db")), [fixture.AT]
    broker = fixture.broker(store, clock, intraday_fee_rebate=True)
    policy = fixture.synthetic_terms(rebate="COMMISSION_ON_SMALLER_INTRADAY_LEG")
    monkeypatch.setattr(fixture.costs, "paper_cost_contract", lambda *a, **k: policy)
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", "RISK_CHECKED_NEXT_SESSION")
    slow = broker._candidate_economics(fixture.quote(), {}, quantity=D(10))
    fast = broker._candidate_economics(fixture.quote(), {"execution_style":"SCALPING_PAPER"}, quantity=D(10))
    assert slow["intraday_rebate_eligible"] and fast["intraday_rebate_eligible"]
    assert D(slow["stop_exit_cost"]) == policy.leg_cost(D(980), decision_at=clock[0])
    assert D(slow["stop_exit_cost"]) > D(fast["stop_exit_cost"])


def _closing_loss(broker, opening, *, opened=AT.replace(hour=12, minute=0)):
    due = AT.replace(minute=50)
    for i in (2, 1):
        add(broker, due - timedelta(days=i), "100")
        add(broker, due.replace(hour=10, minute=30) - timedelta(days=i-1), opening)
    assert broker._open(quote(at=opened.isoformat()), D(".85"), {})[0]
    p = broker.store.open_positions()[0]
    for i in reversed(range(8)):
        q = add(broker, due - timedelta(minutes=i), D("101.00") - D(".37")*i)
    return p, q


@pytest.mark.parametrize("opening,decision", [("102", "CARRY"), ("98", "EXIT")])
def test_identical_eod_loss_can_carry_only_with_supporting_gap_and_risk(broker, opening, decision):
    p, q = _closing_loss(broker, opening)
    result = run(broker, p, q)
    with broker.store.connect() as db:
        receipt = json.loads(db.execute("SELECT receipt_json FROM paper_spot_carry").fetchone()[0])
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    assert D(receipt["immediate_exit_net"]) == D("-9.41")
    assert receipt["decision"] == decision
    assert len(receipt["gap_pairs"]) == 2
    if decision == "CARRY":
        assert result.state == "OPEN" and result.cause is None
        assert D(receipt["modeled_gap_net_mean"]) > 0 and D(receipt["net_advantage_after_stress"]) > 0
        assert receipt["gap_sensitivity"]["decision"] == "CARRY"
    else:
        assert result.cause == "EOD_PAPER"
        assert receipt["reason"] == "CARRY_NET_AFTER_GAP_INSUFFICIENT"


def test_absent_depth_still_latches_intent_if_the_bid_rebounds(broker):
    p, q = path(broker)
    failed = replace(q, bid_size=D("0"))
    broker.store.add_quote(failed)
    v = run(broker, p, failed)
    assert v.cause == "MAX_HOLD_PAPER" and v.state == "EXIT_PENDING_NO_LIQUIDITY"
    later = add(broker, AT + timedelta(seconds=2), "101.5")
    assert run(broker, p, later).state == "CLOSED"
    with broker.store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_MAX_HOLD_REVIEW'").fetchone()


@pytest.mark.parametrize("size", ["0", "1", "10000"])
@pytest.mark.parametrize("price", ["95", "106"], ids=["stop", "target"])
@pytest.mark.parametrize("overnight", [False, True], ids=["maxhold", "carry"])
def test_uncaught_intervening_cross_disallows_continuation_even_when_not_selected(broker, size, price, overnight):
    p, q = _closing_loss(broker, "102") if overnight else path(broker)
    crossed = add(broker, datetime.fromisoformat(q.book_at) - timedelta(seconds=30), price, bid_size=D(size))
    assert not D(p["stop_price"]) < crossed.bid < D(p["target_price"])
    broker.store.add_quote(q)
    result = run(broker, p, q)
    assert result.cause == ("EOD_PAPER" if overnight else "MAX_HOLD_PAPER")
    if overnight:
        with broker.store.connect() as db:
            proof = json.loads(db.execute("SELECT receipt_json FROM paper_spot_carry").fetchone()[0])
        assert proof["decision"] == "EXIT" and proof["reason"] == "CARRY_PRIOR_THRESHOLD_CROSS"
    else:
        proof = assessment(broker, "ORIGINAL")["max_hold_review"]
        assert proof["reason"] == "INTRADAY_PRIOR_THRESHOLD_CROSS"
    crossing = proof["prior_threshold_cross"]
    assert D(crossing["bid"]) == crossed.bid and D(crossing["bid_size"]) == D(size)
    assert crossing["trigger"] == ("STOP_PAPER" if price == "95" else "TAKE_PROFIT_PAPER")
    # Only the subsequent executable book can produce the simulated sale.
    with broker.store.connect() as db:
        sold, = db.execute("SELECT filled_at FROM paper_fills WHERE side='SELL_SIMULATED'").fetchall()
        assert sold[0] == q.observed_at and sold[0] != crossed.observed_at
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_revised_signal_sample_cannot_erase_a_valid_observed_stop(broker):
    p, q = path(broker)
    earlier = AT - timedelta(seconds=30)
    add(broker, earlier, "95", bid_size=D(0))
    add(broker, earlier, "101")
    broker.store.add_quote(q)
    assert run(broker, p, q).cause == "MAX_HOLD_PAPER"
    crossing = assessment(broker, "ORIGINAL")["max_hold_review"]["prior_threshold_cross"]
    assert crossing["trigger"] == "STOP_PAPER" and D(crossing["bid_size"]) == 0


def test_pre_entry_bid_cannot_revoke_an_eligible_overnight_review(broker):
    opened = AT.replace(minute=20)
    p, q = _closing_loss(broker, "102", opened=opened)
    add(broker, opened - timedelta(seconds=1), "95", bid_size=D(0))
    broker.store.add_quote(q)
    assert run(broker, p, q).state == "OPEN"
    with broker.store.connect() as db:
        assert db.execute("SELECT decision FROM paper_spot_carry").fetchone()[0] == "CARRY"

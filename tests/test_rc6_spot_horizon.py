"""RC6 spot horizon, immutable temporal attribution and bid-only protection."""
from dataclasses import replace
import json
import sqlite3

import pytest

from be_paper_engine import D, PaperBroker, PaperStore, STRATEGY_VERSION
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from rc6_spot_horizon import entry_horizon
from test_production_paper_v1634 import quote
from tests.rc6_reviewed_sector_fixtures import reviewed_spot_sectors


@pytest.fixture
def broker(tmp_path, monkeypatch, reviewed_spot_sectors):
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "360")
    monkeypatch.setenv("PAPER_EOD_POLICY", "FORCE_CLOSE")
    return PaperBroker(PaperStore(str(tmp_path / "paper.db")), session_policy=PaperSessionPolicy())


def at(time, day="28"):
    return f"2026-08-{day}T{time}:00-03:00"


def position(broker):
    assert broker._open(quote(at=at("11:00")), D(".8"), {})[0]
    return broker.store.open_positions()[0]


def book(time, price, size="10000"):
    return replace(quote(at=at(time), price=price, bid_size=size), metadata_source="IOL_REST")


def read(broker, phase="LATEST"):
    with broker.store.connect() as db:
        return json.loads(db.execute(
            "SELECT evidence_json FROM paper_exit_assessments WHERE phase=?", (phase,)).fetchone()[0])


def shadow_replay(broker, paper_id=None, closed_at=None):
    from rc6_shadow_runtime.spot_exit_replay import run_closed, read_position
    as_of = closed_at or at("18:00")
    for _ in range(20):
        state = run_closed(broker.store.path, as_of)
        if state["state"] == "DRAINED":
            break
    assert state["state"] == "DRAINED", state
    if paper_id is None:
        with broker.store.connect() as db:
            paper_id = db.execute("SELECT paper_id FROM paper_positions").fetchone()[0]
    result = read_position(broker.store.path, paper_id)
    assert result["state"] in {"PARTIAL_OBSERVATIONS","REPLAYED_FACTS"}, result
    return result

def test_native_signal_freezes_clock_and_unchanged_rejection(broker):
    for n in range(8):
        q = quote(price=str(100+n), at=at(f"11:{n:02d}"))
        broker.store.add_quote(q)
    observed = broker.decide(q)
    shadow = observed[3]["entry_horizon_shadow"]
    assert shadow["decision_effect"] == "OBSERVE_ONLY"
    assert shadow["clocks"]["first_deadline"] == at("16:50")
    assert shadow["signal_span_s"] == 420
    assert shadow["prior_sessions"]["shadow_filter"] == "NO_VERIFICADO"
    assert D(shadow["flat_bid_at_deadline_net_return"]) < 0
    assert D(shadow["bid_move_to_breakeven"]) > 0
    broker.record_observation_rejection(q, "OBSERVATION_ONLY", observed_signal=observed)
    with broker.store.connect() as db:
        frozen = json.loads(db.execute("SELECT payload_json FROM decision_evidence_snapshots").fetchone()[0])
        assert frozen["decision"]["action"] == "HOLD"
        for field in ("entry_horizon_shadow", "candidate", "hard_safety"):
            assert frozen["inputs_used"][field] == observed[3][field]
        assert not db.execute("SELECT * FROM paper_fills").fetchall()


@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS", "ETFS"])
@pytest.mark.parametrize("trend", [1, -1])
def test_iol_native_signal_keeps_causal_inputs_and_never_runs_inline_learning(broker,monkeypatch,family,trend):
    import be_paper_engine as engine
    import rc6_spot_horizon as horizon
    import historical_candle_shadow_rc6 as candles
    import cv_history_store_adapter_hf6 as history

    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER",raising=False)
    monkeypatch.setenv("PAPER_HISTORICAL_CANDLE_SHADOW","ON")
    for n in range(8):
        q=replace(quote(price=str(100+trend*n),at=at(f"11:{n:02d}")),asset_class=family)
        broker.store.add_quote(q)
    # Test the math/enrichment boundary on one already frozen causal vector.
    # Provider admission/receipt tests elsewhere own the exact IOL source
    # assertions; changing provider cannot turn these fixture rows into IOL.
    vector=broker.store.signal_prices(q,q.observed_at,limit=20,window_minutes=broker.signal_window_minutes)
    monkeypatch.setattr(broker.store,"signal_prices",lambda *a,**kw:vector)
    calls=[]
    monkeypatch.setattr(horizon,"entry_horizon",lambda *a,**kw: calls.append("horizon") or {"mode":"SHADOW","state":"READY"})
    monkeypatch.setattr(history,"default_history_store",lambda: calls.append("history") or object())
    monkeypatch.setattr(candles,"collect",lambda *a,**kw: calls.append("candles") or {"mode":"SHADOW","shadow_score_delta":"0.15"})
    def signal():
        return broker._signal_at(q,q.observed_at,family,"ARS",{},
            lambda gate,passed,**kw:passed,
            lambda stage,veto,reason,features=None,**kw:("HOLD",kw.get("score",D(0)),reason,features or {}))
    # The same IOL mode on both sides: isolate only the formerly unconditional
    # enrichment switch, not source routing, economic or receipt semantics.
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    with monkeypatch.context() as former:
        former.setattr(engine,"_inline_entry_shadow_enabled",lambda q: True)
        baseline=signal()
    assert calls==(["horizon"] if family!="ETFS" else [])+["history","candles"]
    calls.clear()
    actual=signal()
    assert not calls
    assert actual[:3]==baseline[:3]
    assert actual[0]==("BUY" if trend>0 else "HOLD")
    optional={"entry_horizon_shadow","historical_candle_shadow","decision_shadow"}
    assert {k:v for k,v in actual[3].items() if k not in optional}=={
        k:v for k,v in baseline[3].items() if k not in optional}
    assert actual[3]["entry_signal_inputs"]==baseline[3]["entry_signal_inputs"]
    assert "decision_shadow" not in actual[3]
    for key in optional-{"decision_shadow"}:
        if key=="entry_horizon_shadow" and family=="ETFS":
            assert key not in actual[3]
        else:
            marker=actual[3][key]
            assert marker["state"]=="NO_VERIFICADO" and marker["decision_effect"]=="OBSERVE_ONLY"
            assert marker["evaluation_policy"]=="CLOSED_LEARNING_ONLY"


def test_iol_source_cannot_enable_inline_entry_learning_if_provider_config_is_missing(monkeypatch):
    from be_paper_engine import _inline_entry_shadow_enabled
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER",raising=False)
    q=quote(at=at("11:00"))
    assert _inline_entry_shadow_enabled(q) is True
    assert _inline_entry_shadow_enabled(replace(q,metadata_source="IOL_REST")) is False


@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS"])
def test_prior_includes_fees_temporal_and_stop_excludes_future_currency_and_reentry(broker, family):
    q = replace(quote(at=at("12:40")), asset_class=family)
    with broker.store.connect() as db:
        for key, day, reason, net, currency in [
                ("eod","26","EOD_PAPER","-8","ARS"), ("stop","27","STOP_PAPER","-20","ARS"),
                ("other","27","TAKE_PROFIT_PAPER","1000","USD_MEP"),
                ("retry","28","STOP_PAPER","-25","ARS"),
                ("future","31","TAKE_PROFIT_PAPER","1000","ARS")]:
            policy = {"exit_policy": {"max_hold_minutes":360, "eod_at":at("16:50",day)}}
            db.execute("""INSERT INTO paper_positions (paper_id,source,strategy_version,symbol,
                asset_class,market,currency,currency_source,settlement,status,quantity,entry_price,entry_cost,
                stop_price,target_price,opened_at,closed_at,close_reason,net_pnl,features_json)
                VALUES(?,'PRODUCTION_PAPER',?,?,?,'BYMA',?,'TEST_FIXTURE','A-24HS','CLOSED',
                '10','100','8','98','104',?,?,?,?,?)""",
                (key, STRATEGY_VERSION, q.symbol, family, currency, at("11:30",day),
                 at("16:50" if reason == "EOD_PAPER" else "12:30",day), reason, net, json.dumps(policy)))
    signal = {"eod_at":at("16:50"), "temporal_contract":{}}
    shadow = entry_horizon(broker, q, q.observed_at, signal, STRATEGY_VERSION)
    prior = shadow["prior_sessions"]
    assert prior["count"] == 2 and prior["temporal_count"] == 1
    assert D(prior["net_mean_return"]) == D("-.014")
    assert D(prior["by_exit"]["EOD_PAPER"]["net_contribution"]) == D("-.004")
    assert prior["shadow_filter"] == "ABSTAIN"
    assert shadow["same_session_prior_exit"]["after_stop"]
    assert shadow["same_session_prior_exit"]["elapsed_s"] == 600


def test_bid_path_causal_full_depth_deduplicated_shadow_only(broker):
    p = position(broker)
    sup = PositionExitSupervisor(broker, clock_fn=lambda: at("11:06"))
    for q in [book("11:01","102","0"), book("11:02","102"), book("11:02","102"),
              book("11:03","101.8"), book("11:04","100")]:
        assert sup.supervise(p, q, q.observed_at).state == "OPEN"
    path = shadow_replay(broker,p["paper_id"])["path"]
    assert path["marks"] == 3
    assert path["mfe"]["book_at"] == at("11:02")
    assert path["mae"]["book_at"] == at("11:04")
    assert path["protect_on_first_net_decline"]["book_at"] == at("11:03")
    assert D(path["protect_on_first_net_decline"]["net_mark"]) > 0
    assert path["first_nonpositive_after_gain"]["book_at"] == at("11:04")
    assert broker.store.open_positions()[0]["max_favorable"] == "0"
    with broker.store.connect() as db:
        assert not db.execute("SELECT * FROM paper_fills WHERE side='SELL_SIMULATED'").fetchall()
    final = book("11:05","95")
    assert sup.supervise(p, final, final.observed_at).cause == "STOP_PAPER"
    assert D(shadow_replay(broker,p["paper_id"])["path"]["last_mark"]["net_mark"]) == D(broker.store.recent_closed()[0]["net_pnl"])


def test_earliest_clock_and_binding_cause_distinct_across_restart(broker):
    p = position(broker)
    sup = PositionExitSupervisor(broker, clock_fn=lambda:at("16:55"),
            session_policy=broker.session_policy, max_hold_minutes=300)
    assert sup.supervise(p, None, at("16:55")).cause == "EOD_PAPER"
    original = read(broker, "ORIGINAL")
    clock = original["exit_clock"]
    assert clock["first_clock"] == "MAX_HOLD_PAPER"
    assert clock["intent_minus_deadline_s"] == 55*60
    assert clock["binding_cause"] == "EOD_PAPER"
    failed = book("16:56","95","0")
    assert sup.supervise(p, failed, failed.observed_at).state == "EXIT_PENDING_NO_LIQUIDITY"
    sup.close_fn = lambda *args, **kwargs: False
    q = book("16:57","95")
    assert sup.supervise(p, q, q.observed_at).state == "EXIT_PENDING_EXECUTION"
    recovered = PositionExitSupervisor(broker, clock_fn=lambda:at("16:58"),
            session_policy=broker.session_policy, max_hold_minutes=300)
    q = book("16:58","100")
    assert recovered.supervise(p,q,q.observed_at).state == "CLOSED"
    assert read(broker, "ORIGINAL") == original
    latest = read(broker)
    assert latest["exit_clock"]["attempts_before"] == 1
    assert shadow_replay(broker,p["paper_id"])["path"]["first_observed_cross"]["book_at"] == at("16:56")
    assert shadow_replay(broker,p["paper_id"])["path"]["first_full_lot_cross"]["book_at"] == at("16:57")
    assert broker.store.recent_closed()[0]["close_reason"] == "EOD_PAPER"
    with broker.store.connect() as db:
        assert db.execute("SELECT attempts FROM paper_exit_intents").fetchone()[0] == 2
        history = db.execute("SELECT * FROM paper_events WHERE event_type='PAPER_SPOT_EXIT_CLOCK'").fetchall()
        assert len(history) == 5


def test_restart_cannot_extend_frozen_max_hold(broker, monkeypatch):
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "45")
    p = position(broker)
    monkeypatch.setenv("PAPER_MAX_HOLD_MINUTES", "360")
    q = book("11:45", "100")
    sup = PositionExitSupervisor(broker, clock_fn=lambda: q.observed_at,
                                 session_policy=broker.session_policy, max_hold_minutes=360)
    verdict = sup.supervise(p, q, q.observed_at)
    assert verdict.cause == "MAX_HOLD_PAPER" and verdict.state == "CLOSED"
    clock = read(broker, "ORIGINAL")["exit_clock"]
    assert clock["first_deadline"] == at("11:45") and clock["intent_minus_deadline_s"] == 0


def test_restart_cannot_extend_frozen_eod(broker):
    p = position(broker)
    q = book("16:50", "100")
    sup = PositionExitSupervisor(broker, clock_fn=lambda: q.observed_at,
                                 session_policy=PaperSessionPolicy(exit_minutes=1), max_hold_minutes=360)
    assert sup.supervise(p, q, q.observed_at).cause == "EOD_PAPER"
    assert read(broker, "ORIGINAL")["exit_clock"]["eod_at"] == at("16:50")


def test_shadows_compare_planned_windows_weight_sessions_and_include_costs(broker, monkeypatch):
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", "RISK_CHECKED_NEXT_SESSION")
    broker.intraday_fee_rebate = True
    q = quote(at=at("12:00"))
    signal = {"eod_at":at("16:50"), "temporal_contract":{}}
    with broker.store.connect() as db:
        for key, day, opened, net in [
                ("long_winner","24","11:00","200"), ("old_policy","24","13:00","200"),
                ("first","25","12:00","-20"), ("second","25","13:00","10"),
                ("late_fill","26","13:00","-10"), ("next","31","13:00","200")]:
            policy = {"exit_policy": {"max_hold_minutes":360, "eod_at":at("16:50",day),
                                      "eod_disposition":"REASSESS_AT_EOD" if key != "old_policy" else None}}
            db.execute("""INSERT INTO paper_positions (paper_id,source,strategy_version,symbol,
                asset_class,market,currency,currency_source,settlement,status,quantity,entry_price,entry_cost,
                stop_price,target_price,opened_at,closed_at,close_reason,net_pnl,features_json)
                VALUES(?,'PRODUCTION_PAPER',?,?,'ACCIONES','BYMA','ARS','TEST_FIXTURE','A-24HS','CLOSED',
                '10','100','8','98','104',?,?,'EOD_PAPER',?,?)""",
                (key, STRATEGY_VERSION, q.symbol, at(opened,day),
                 at("16:58" if key == "late_fill" else "16:50",day), net, json.dumps(policy)))
    shadow = entry_horizon(broker, q, q.observed_at, signal, STRATEGY_VERSION)
    matched = shadow["matched_window"]
    assert shadow["prior_sessions"]["shadow_filter"] == "KEEP_BASELINE"
    assert matched["shadow_filter"] == "ABSTAIN"
    assert matched["operations"] == 3 and matched["sessions"] == 2
    assert D(matched["session_mean_net_return"]) == D("-.0075")
    assert D(matched["leave_one_session_out_max"]) == D("-.005")
    sensitivity = shadow["no_rebate_sensitivity"]
    assert D(sensitivity["bid_move_to_breakeven"]) > D(shadow["bid_move_to_breakeven"]) > 0
    assert D(sensitivity["net_return_flat_bid"]) < D(shadow["flat_bid_at_deadline_net_return"]) < 0
    assert D(sensitivity["bid_move_to_target"]) > broker.target_gain_pct
    assert D(sensitivity["net_return_at_target"]) < broker.target_gain_pct


def test_abstention_filter_is_nonbinding_and_measured_against_actual_net(broker):
    q = quote(at=at("12:00"))
    shadow = {"matched_window":{"shadow_filter":"ABSTAIN", "sessions":2}}
    assert broker._open(q, D(".85"), {"entry_horizon_shadow":shadow})[0]
    p = broker.store.open_positions()[0]
    target = book("12:01", "110")
    sup = PositionExitSupervisor(broker, clock_fn=lambda: target.observed_at)
    assert sup.supervise(p,target,target.observed_at).cause == "TAKE_PROFIT_PAPER"
    with broker.store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()
        event = shadow_replay(broker,p["paper_id"])["comparison"]
    assert event["first_net_above_cost_at"] == target.book_at
    assert event["full_lot_net_positive_observed"]
    assert D(event["matched_abstention_minus_actual"]) == -D(event["actual_net"]) < 0


def test_sign_must_survive_each_session_omission():
    from rc6_spot_horizon import _session_sensitivity
    assert _session_sensitivity({"one":(D("-1"),9)})["shadow_filter"] == "NO_VERIFICADO"
    assert _session_sensitivity({"one":(D("-2"),1),"two":(D("1"),1)})["shadow_filter"] == "NO_VERIFICADO"
    assert _session_sensitivity({"one":(D("2"),1),"two":(D("1"),1)})["shadow_filter"] == "KEEP_BASELINE"


def test_protection_freezes_first_later_book_even_if_depth_fails(broker):
    p = position(broker)
    sup = PositionExitSupervisor(broker, clock_fn=lambda: at("11:06"))
    for q in [book("11:02", "102"), book("11:03", "101.8"), book("11:03", "101.8"),
              book("11:04", "101", "0"), book("11:05", "102")]:
        sup.supervise(p, q, q.observed_at)
    later = shadow_replay(broker,p["paper_id"])["path"]["after_protection"]
    assert later["book_at"] == at("11:04") and later["signal_at"] == at("11:03")
    assert later["status"] == "NO_VERIFICADO" and "point" not in later
    assert len(broker.store.open_positions()) == 1


def test_paper_exit_never_calls_shadow_even_if_shadow_broken(broker,monkeypatch):
    import rc6_spot_horizon
    from rc6_shadow_runtime.spot_exit_replay import run_closed, read_position, _path
    def prohibited(*args,**kwargs):
        raise AssertionError("PAPER must not run SHADOW computation")
    monkeypatch.setattr(rc6_spot_horizon,"record_path",prohibited)
    monkeypatch.setattr(rc6_spot_horizon,"settlement_comparison",prohibited)
    monkeypatch.setattr(rc6_spot_horizon,"_observe",prohibited)
    p=position(broker)
    sup=PositionExitSupervisor(broker,clock_fn=lambda:at("11:03"))
    q=book("11:02","95")
    assert sup.supervise(p,q,q.observed_at).state=="CLOSED"
    assert read(broker,"ORIGINAL")["exit_clock"]["binding_cause"]=="STOP_PAPER"
    assert run_closed(broker.store.path,at("11:03"))=={"state":"NOT_DUE","processed":0}
    assert not _path(broker.store.path).exists()
    assert read_position(broker.store.path,p["paper_id"])["state"]=="NO_VERIFICADO"
    with broker.store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0
        assert [r[0] for r in db.execute("SELECT side FROM paper_fills ORDER BY id")]==["BUY_SIMULATED","SELL_SIMULATED"]
        assert [r[0] for r in db.execute("SELECT kind FROM paper_spot_exit_facts ORDER BY id")]==["START","OBSERVATION","END"]
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()


def test_closed_replay_does_not_write_any_paper_row_and_restarts_idempotently(broker):
    from rc6_shadow_runtime.spot_exit_replay import run_closed, read_position
    p=position(broker)
    q=book("11:02","95")
    sup=PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at)
    assert sup.supervise(p,q,q.observed_at).state=="CLOSED"
    with broker.store.connect() as db:
        original="\n".join(db.iterdump())
    result=shadow_replay(broker,p["paper_id"])
    assert result["state"]=="REPLAYED_FACTS"
    assert run_closed(broker.store.path,at("18:01"))["processed"]==0
    assert read_position(broker.store.path,p["paper_id"])==result
    assert read_position(broker.store.path,p["paper_id"],now=at("17:59"))["state"]=="NO_VERIFICADO"
    with broker.store.connect() as db:
        assert "\n".join(db.iterdump())==original
        for verb in ("UPDATE paper_spot_exit_facts SET payload_json='tampered'","DELETE FROM paper_spot_exit_facts"):
            with pytest.raises(sqlite3.IntegrityError,match="IMMUTABLE_SPOT_EXIT_FACT"):
                db.execute(verb)


def test_capture_gap_never_vetoes_sell_and_never_becomes_replay(broker,monkeypatch):
    import rc6_spot_exit_facts as facts
    from rc6_shadow_runtime.spot_exit_replay import run_closed,read_position
    p=position(broker)
    original=facts._append
    def fail_observation(db,paper_id,kind,at,body,book_us=None):
        if kind=="OBSERVATION":
            raise ValueError("fixture gap")
        return original(db,paper_id,kind,at,body,book_us)
    monkeypatch.setattr(facts,"_append",fail_observation)
    q=book("11:02","95")
    sup=PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at)
    assert sup.supervise(p,q,q.observed_at).state=="CLOSED"
    assert read(broker)["exit_clock"]["binding_cause"]=="STOP_PAPER"
    assert run_closed(broker.store.path,at("18:00"))["state"]=="DRAINED"
    report=read_position(broker.store.path,p["paper_id"])
    assert report["state"]=="NO_VERIFICADO"
    assert report["reason"]=="SPOT_EXIT_FACT_GAP"
    assert "path" not in report



def test_operational_non_iol_fallback_never_runs_inline_learning(broker, monkeypatch):
    import rc6_spot_horizon as horizon
    import historical_candle_shadow_rc6 as candles
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    monkeypatch.setattr(horizon, "entry_horizon", lambda *a, **kw: pytest.fail("runtime horizon"))
    monkeypatch.setattr(candles, "collect", lambda *a, **kw: pytest.fail("runtime candles"))
    for n in range(8):
        q = quote(price=str(100+n), at=at(f"11:{n:02d}"))
        broker.store.add_quote(q)
    broker.clock_fn = lambda: q.observed_at
    action, _, _, features = broker.decide(q)
    assert action == "BUY"
    assert features["entry_horizon_shadow"]["state"] == "NO_VERIFICADO"
    assert features["historical_candle_shadow"]["state"] == "NO_VERIFICADO"

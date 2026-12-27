"""Native PAPER factual exit clocks and immutable observation receipts."""
from dataclasses import replace
import json
import sqlite3

import pytest

from be_paper_engine import D, PaperBroker, PaperStore, STRATEGY_VERSION
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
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


@pytest.mark.parametrize("family", ["ACCIONES", "CEDEARS", "ETFS"])
@pytest.mark.parametrize("trend", [1, -1])
def test_native_signal_keeps_causal_inputs_without_retired_learning(broker, monkeypatch, family, trend):
    import builtins
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name.startswith("rc6_shadow_runtime") or name in ("rc6_spot_horizon",
                "historical_candle_shadow_rc6", "es_shadow_binding_contract_rc6"):
            pytest.fail("retired learning imported by PAPER: " + name)
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    monkeypatch.setenv("PAPER_HISTORICAL_CANDLE_SHADOW", "ON")
    for n in range(8):
        q = replace(quote(price=str(100+trend*n),at=at(f"11:{n:02d}")), asset_class=family)
        broker.store.add_quote(q)
    vector = broker.store.signal_prices(q,q.observed_at,limit=20,
                                            window_minutes=broker.signal_window_minutes)
    monkeypatch.setattr(broker.store, "signal_prices", lambda *a, **kw: vector)
    for provider in ("IOL_REST", ""):
        monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", provider)
        action, score, reason, features = broker._signal_at(q,q.observed_at,family,"ARS",{},
            lambda gate,passed,**kw:passed,
            lambda stage,veto,reason,features=None,**kw:("HOLD",kw.get("score",D(0)),reason,features or {}))
        assert action == ("BUY" if trend > 0 else "HOLD")
        assert features["entry_signal_inputs"]
        assert not {"entry_horizon_shadow","historical_candle_shadow","decision_shadow"} & features.keys()


def test_exit_never_imports_retired_learning_and_facts_are_immutable(broker,monkeypatch):
    import builtins
    original = builtins.__import__
    def guarded(name, *args, **kwargs):
        if name.startswith("rc6_shadow_runtime") or name == "rc6_spot_horizon":
            pytest.fail("PAPER must not import retired replay")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins,"__import__",guarded)
    p=position(broker)
    q=book("11:02","95")
    sup=PositionExitSupervisor(broker,clock_fn=lambda:q.observed_at)
    assert sup.supervise(p,q,q.observed_at).state=="CLOSED"
    assert read(broker,"ORIGINAL")["exit_clock"]["binding_cause"]=="STOP_PAPER"
    with broker.store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0
        assert [r[0] for r in db.execute("SELECT side FROM paper_fills ORDER BY id")]==["BUY_SIMULATED","SELL_SIMULATED"]
        assert [r[0] for r in db.execute("SELECT kind FROM paper_spot_exit_facts ORDER BY id")]==["START","OBSERVATION","END"]
        assert not db.execute("SELECT 1 FROM paper_events WHERE event_type='PAPER_SPOT_SHADOW_COMPARISON'").fetchone()
        original_dump="\n".join(db.iterdump())
        for verb in ("UPDATE paper_spot_exit_facts SET payload_json='tampered'","DELETE FROM paper_spot_exit_facts"):
            with pytest.raises(sqlite3.IntegrityError,match="IMMUTABLE_SPOT_EXIT_FACT"):
                db.execute(verb)
        assert "\n".join(db.iterdump())==original_dump


def test_capture_gap_never_vetoes_sell_and_is_durable(broker,monkeypatch):
    import rc6_spot_exit_facts as facts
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
    with broker.store.connect() as db:
        assert [r[0] for r in db.execute("SELECT kind FROM paper_spot_exit_facts ORDER BY id")]==["START","GAP","END"]
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0

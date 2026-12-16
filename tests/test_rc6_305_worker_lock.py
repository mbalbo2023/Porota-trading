"""Regression for the simultaneous candle and scanner lock exits on 16 December."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

import bf_production_paper_observer as scanner
import bl_candle_engine as candles
from be_paper_engine import PaperStore
from tests.test_rc6_299_service_receipts import RECEIPT, HEARTBEAT


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = PaperStore(str(tmp_path / "local.db"))
    scanner._support_schema(s)
    connect = s.connect

    def short():
        c = connect()
        c.execute("PRAGMA busy_timeout=1")
        return c

    monkeypatch.setattr(s, "connect", short)
    return s


def lock_error(code):
    e = sqlite3.OperationalError("PRIVATE_QUERY")
    e.sqlite_errorcode = code
    return e


class Stop:
    def __init__(self, release):
        self.waits = []
        self.release = release

    def is_set(self):
        return len(self.waits) >= 2

    def wait(self, seconds):
        self.waits.append(seconds)
        if len(self.waits) == 1:
            self.release()


def test_two_candle_iterations_and_progress_after_real_lock(store, monkeypatch, caplog):
    worker = candles.SampleMaterializer(store)
    seen = []
    statuses = []
    tick, status = worker.tick, worker.status
    def track(at, **kwargs):
        seen.append(at)
        return tick(at, **kwargs)
    def record(at, state, *rest):
        statuses.append(state)
        return status(at, state, *rest)
    monkeypatch.setattr(worker, "tick", track)
    monkeypatch.setattr(worker, "status", record)
    monkeypatch.setattr(candles, "SampleMaterializer", lambda _:worker)
    at = datetime(2026,12,16,19,50,tzinfo=timezone.utc)
    times = iter((at + timedelta(seconds=i)).isoformat() for i in range(10))
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        stop = Stop(db.rollback)
        candles.run_worker(store, stop, clock_fn=lambda:next(times))
        assert tuple(db.execute("SELECT state,cursor FROM candle_worker_state").fetchone()) == ("STOPPED",0)
    assert len(seen) == 2 and seen[0] != seen[1] and statuses == ["STOPPED"]
    assert stop.waits[0] == 2 and "CANDLE_WRITE_DEFERRED" in caplog.text


@pytest.mark.parametrize("code", [sqlite3.SQLITE_BUSY_SNAPSHOT, sqlite3.SQLITE_LOCKED_SHAREDCACHE])
def test_secondary_status_and_shutdown_do_not_escape_under_contention(code,monkeypatch,caplog):
    class Worker:
        ticks = 0
        labels = []
        def tick(self,*a,**kw):
            self.ticks += 1
            if self.ticks == 1:raise ValueError("PRIVATE_INPUT")
            raise lock_error(code)

        def status(self, at, state, *rest):
            self.labels.append(state)
            raise lock_error(code)

    w = Worker()
    monkeypatch.setattr(candles,"SampleMaterializer",lambda _:w)
    stop = Stop(lambda:None)
    candles.run_worker(None,stop,clock_fn=lambda:"2026-12-16T19:50:00+00:00")
    assert stop.waits == [2,2] and w.labels == ["ERROR","STOPPED"]
    assert "PRIVATE" not in caplog.text and "CANDLE_WRITE_DEFERRED" in caplog.text


def test_heartbeats_cannot_be_forged_or_replayed(store,capsys):
    with closing(store.connect()) as db:
        db.execute("BEGIN IMMEDIATE")
        assert scanner._write_scanner_metrics(store,"UNIVERSE",RECEIPT,heartbeat=HEARTBEAT) is None
        assert scanner._resume_scanner_heartbeat(store) is False
        assert db.execute("SELECT heartbeat_at FROM observer_state").fetchone()[0] is None
        db.rollback()
        assert scanner._resume_scanner_heartbeat(store) is True
        hb,state,real=db.execute("SELECT heartbeat_at,process_state,real_orders_sent FROM observer_state").fetchone()
        assert hb and hb!=HEARTBEAT["heartbeat_at"] and state=="DEGRADED" and real==0
        assert db.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0]==0
        assert db.execute("SELECT count(*) FROM api_health").fetchone()[0]==0
        assert scanner._write_scanner_metrics(store, "UNIVERSE", RECEIPT,heartbeat=dict(HEARTBEAT,heartbeat_at=hb)) is True
        assert db.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0]==1
    lines=capsys.readouterr().err.splitlines()
    assert "PRIVATE" not in "".join(lines)
    assert any(json.loads(s)["event"]=="SCANNER_HEARTBEAT_DEFERRED" for s in lines if s.startswith("{"))


def test_real_order_guard_and_uncertain_commit_still_abort(store,monkeypatch):
    store.state(real_orders_sent=1)
    with pytest.raises(RuntimeError,match="COUNTER_REGRESSION"):
        scanner._resume_scanner_heartbeat(store)

    @contextmanager
    def failed_commit(**kwargs):
        with closing(store.connect()) as c,c:
            c.execute("BEGIN IMMEDIATE")
            yield c
            raise lock_error(sqlite3.SQLITE_BUSY)

    monkeypatch.setattr(store,"_state_transaction",failed_commit)
    with pytest.raises(sqlite3.OperationalError):
        scanner._write_scanner_metrics(store,"UNIVERSE",RECEIPT,heartbeat=HEARTBEAT)
    with closing(store.connect()) as c:
        assert c.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0]==0
        assert c.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==1


@pytest.mark.parametrize("code",[sqlite3.SQLITE_FULL,sqlite3.SQLITE_IOERR,sqlite3.SQLITE_CORRUPT,None])
def test_non_lock_failures_propagate(code,store,monkeypatch):
    def fail(*args,**kwargs):
        raise lock_error(code)

    monkeypatch.setattr(store,"_state_transaction",fail)
    with pytest.raises(sqlite3.OperationalError):
        scanner._write_scanner_metrics(store,"UNIVERSE",RECEIPT,heartbeat=HEARTBEAT)
    with pytest.raises(sqlite3.OperationalError):
        scanner._resume_scanner_heartbeat(store)
    worker=candles.SampleMaterializer(store)
    monkeypatch.setattr(worker,"status",fail)
    with pytest.raises(sqlite3.OperationalError):
        candles._publish_candle_state(worker, "2026-12-16T19:50:00+00:00", "STOPPED")


def test_missed_cycle_waits_for_independent_degraded_heartbeat_before_new_scan(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from itertools import count
    import bv_paper_runtime as runtime
    import rc6_iol_market_gateway as gateway

    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "0")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    database = str(tmp_path / "scanner.db")
    monkeypatch.setattr(scanner, "DB_PATH", database)
    monkeypatch.setattr(scanner, "STOP", False)
    ticks = count()
    now = datetime(2026,12,16,19,40,tzinfo=timezone.utc)
    monkeypatch.setattr(scanner,"now_iso",lambda:(now+timedelta(milliseconds=next(ticks))).isoformat())
    monkeypatch.setattr(scanner.signal,"signal",lambda *_:None)
    monkeypatch.setattr(scanner.operations,"service_tick",lambda *_:None)
    monkeypatch.setattr(scanner,"_market_phase",lambda:"OPEN")
    monkeypatch.setattr(scanner,"_announce_phase",lambda *_:None)
    monkeypatch.setattr(scanner,"_public_probe",lambda *_,**kw:None)
    monkeypatch.setattr(scanner,"_publish_economic_shadow_health",lambda *_:None)
    reader=SimpleNamespace(metrics={"authenticated":True},recent_trades=lambda:(),close=lambda:None)
    monkeypatch.setattr(gateway,"connect_iol_gateway_reader",lambda *a,**kw:reader)
    broker=SimpleNamespace(settle_cauciones=lambda:None,mark_equity=lambda *_:None)
    monkeypatch.setattr(runtime,"broker_from_environment",lambda *a,**kw:broker)
    order=[]
    def plan(*args, **kwargs):
        order.append("scan")
        assert order in (["scan"], ["scan","busy","held","recovered","scan"])
        return {"matched":[]},[],0,0,0,{"active_plan":{"catalog_status":"AVAILABLE","read_scopes":[]}}
    monkeypatch.setattr(scanner,"_runtime_readiness",plan)
    orig=PaperStore._state_transaction
    @contextmanager
    def collide(self,**kwargs):
        if kwargs.get("session_state")=="MARKET_OPEN" and order==["scan"]:
            order.append("busy")
            raise lock_error(sqlite3.SQLITE_BUSY)
        if order and order[-1]=="busy":
            assert kwargs["process_state"]=="DEGRADED"
            order.append("held")
            raise lock_error(sqlite3.SQLITE_BUSY)
        with orig(self,**kwargs) as db:
            if order and order[-1]=="held":
                assert kwargs["process_state"]=="DEGRADED"
                order.append("recovered")
            yield db
    monkeypatch.setattr(PaperStore,"_state_transaction",collide)
    def stop(*args,**kw):
        if order.count("scan")==2:
            scanner.STOP=True
        else:
            assert order[-1] in ("busy","held")
        return None,()
    monkeypatch.setattr(scanner,"_wait_iol_activity",stop)
    monkeypatch.setattr(scanner,"time",SimpleNamespace(
        **{name:getattr(scanner.time,name) for name in ("time","monotonic","perf_counter")},sleep=stop))
    assert scanner.run()==0
    assert order==["scan","busy","held","recovered","scan"]
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0]==1
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0]==0

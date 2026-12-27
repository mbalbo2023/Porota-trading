"""WAL contention must not discard scans or join unrelated runs in SHADOW."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
import json
import sqlite3
from threading import Event

import pytest

from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema, _write_scanner_metrics
from rc6_dynamic_universe import iol_capacity as capacity
from tests.test_rc6_299_capacity import AT, window


RECEIPT = (AT.isoformat(), AT.isoformat(), 25, 3, 1, 2, 1.5, 0, 3, 1, "PRIVATE_DETAIL")
HEARTBEAT = dict(heartbeat_at=AT.isoformat(), process_state="DEGRADED", real_orders_sent=0)


@pytest.fixture
def store(tmp_path):
    result = PaperStore(str(tmp_path / "paper.db"))
    _support_schema(result)
    return result


def _finish(store):
    return _write_scanner_metrics(store, "UNIVERSE", RECEIPT, heartbeat=HEARTBEAT)


def test_blocked_cycle_shares_one_required_writer_and_does_not_replay_health(store, monkeypatch):
    started = Event()
    sql = []
    connect = store.connect

    def trace(statement):
        sql.append(statement)
        if statement.startswith("UPDATE observer_state"):
            started.set()

    def tracked():
        c = connect()
        c.set_trace_callback(trace)
        return c

    monkeypatch.setattr(store, "connect", tracked)
    with closing(connect()) as blocker, ThreadPoolExecutor(max_workers=1) as pool:
        blocker.execute("BEGIN IMMEDIATE")
        try:
            pending = pool.submit(_finish, store)
            assert started.wait(3)
            # The former optional 200 ms writer acquisition lost this receipt.
            with pytest.raises(TimeoutError):
                pending.result(timeout=.3)
            assert blocker.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0] == 0
        finally:
            blocker.rollback()
        assert pending.result(timeout=3) is True
        assert tuple(blocker.execute("SELECT heartbeat_at,real_orders_sent FROM observer_state").fetchone()) == (
            AT.isoformat(), 0)
        assert tuple(blocker.execute("SELECT * FROM universe_cycle_metrics").fetchone())[1:] == RECEIPT
        assert blocker.execute("SELECT count(*) FROM api_health").fetchone()[0] == 0
    assert sum(s.startswith("BEGIN") for s in sql) == 1
    assert sql.count("COMMIT") == 1
    assert sql.index("PRAGMA busy_timeout=0") < sql.index("SAVEPOINT scanner_receipt")
    assert sql.index("RELEASE scanner_receipt") < sql.index("PRAGMA busy_timeout=20000") < sql.index("COMMIT")


def test_metric_savepoint_isolates_retention_without_disclosing_content(store, capsys):
    with closing(store.connect()) as db, db:
        db.executemany("INSERT INTO symbol_cycle_metrics VALUES(?, 'a', 'b', 0, 'c', 'd')",
                       ((n,) for n in range(1, 10002)))
        db.execute("""CREATE TRIGGER reject_retention BEFORE DELETE ON symbol_cycle_metrics
                      BEGIN SELECT RAISE(ABORT, 'PRIVATE retention failure'); END""")
    assert _finish(store) is False
    event = json.loads(capsys.readouterr().err)
    assert event["event"] == "SCANNER_METRICS_DEFERRED" and not event["persisted"]
    assert event["selected"] == 3 and "PRIVATE" not in json.dumps(event)
    with closing(store.connect()) as db:
        assert db.execute("SELECT heartbeat_at FROM observer_state").fetchone()[0] == AT.isoformat()
        assert db.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM symbol_cycle_metrics").fetchone()[0] == 10001


def test_heartbeat_regression_stops_before_any_receipt_and_unknown_failures_propagate(store):
    with closing(store.connect()) as db, db:
        db.execute("DROP TABLE symbol_cycle_metrics")
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        _finish(store)
    store.state(real_orders_sent=1)
    with pytest.raises(RuntimeError, match="PAPER_REAL_ORDERS_COUNTER_REGRESSION"):
        _finish(store)
    with closing(store.connect()) as db:
        assert tuple(db.execute("SELECT heartbeat_at,real_orders_sent FROM observer_state").fetchone()) == (None, 1)
        assert db.execute("SELECT count(*) FROM universe_cycle_metrics").fetchone()[0] == 0


@pytest.mark.parametrize("link", ["valid", "missing_cycle", "restart", "missing_marker"])
def test_fast_cycles_may_not_bridge_an_absent_receipt_or_a_restart(tmp_path, link):
    path = tmp_path / "window.db"
    window(database=path)
    with closing(sqlite3.connect(path)) as db, db:
        previous = None
        raw = []
        for n, start, end, payload in db.execute("SELECT * FROM universe_cycle_metrics ORDER BY id").fetchall():
            row = json.loads(payload[payload.index("{"):])
            scan, receipt = row["paper_family_scan"], row["iol_capacity_cycle"]
            if n == 3 and link == "restart":
                previous = None
            if n == 3 and link == "missing_cycle":
                previous = (AT - timedelta(seconds=10)).isoformat()
            if n != 3 or link != "missing_marker":
                scan["previous_scanner_started_at"] = previous
            proof = receipt["funded_dispatch"]
            proof.pop("binding")
            proof["scan_digest"] = capacity.digest(scan)
            proof["binding"] = capacity._dispatch_binding(receipt, proof)
            payload = json.dumps(row)
            raw.append((start, end, payload))
            db.execute("UPDATE universe_cycle_metrics SET detail=? WHERE id=?", (payload, n))
            previous = start
        cycles = capacity.read_cycles(db)
    result = capacity.safe_iol_capacity(cycles, as_of=AT)
    report = capacity.measured_dispatch(raw, engine="SCANNER", now=AT,
                                        source_sha="e"*40, source_tree="f"*40)
    assert result["safe_limit"] == (3 if link == "valid" else 0)
    assert report["state"] == ("OBSERVED" if link == "valid" else "NO_VERIFICADO")
    if link != "valid":
        assert len(cycles) == 1 and result["reason_codes"] == ["IOL_CAPACITY_WARMING"]

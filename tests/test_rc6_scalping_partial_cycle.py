from datetime import datetime, timedelta, timezone
import json
import sqlite3
from threading import Event
from types import SimpleNamespace

import pytest

from be_paper_engine import PaperStore
import cf_intraday_scalping as scalping


AT = datetime(2026, 12, 4, 18, 9, tzinfo=timezone.utc)
KEYS = [(symbol, "ACCIONES", "BYMA", "ARS", "A-24HS") for symbol in ("GGAL", "YPFD")]


def sqlite_fault():
    with sqlite3.connect(":memory:") as connection:
        connection.execute("SELECT * FROM missing_private_fixture_table")


@pytest.mark.parametrize("fault_stage", ["before-evaluation", "after-two-commits"])
def test_iol_sqlite_failure_preserves_completed_exact_evaluation_keys(tmp_path, monkeypatch, fault_stage):
    store = PaperStore(tmp_path / "partial-cycle.db")
    scalping.init_schema(store)
    stop = Event()
    reader = SimpleNamespace(recent_trades=lambda: [], close=lambda: None)
    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *args, **kwargs: reader)
    monkeypatch.setattr(scalping, "_iol_scalping_priority", lambda *args, **kwargs: KEYS)
    monkeypatch.setattr("bu_instrument_catalog.iol_spot_catalog", lambda *args, **kwargs: {key: key for key in KEYS})
    points = [{"event_at": scalping._stamp(AT - timedelta(minutes=14-i)), "price": "100", "volume": "1",
               "first_received_at": scalping._stamp(AT - timedelta(minutes=14-i)),
               "last_verified_at": scalping._stamp(AT - timedelta(minutes=14-i)), "source": "IOL_REST_TRADE_SAMPLE"}
              for i in range(15)]
    windows = {key: {"fresh_trade_at": AT, "points": points} for key in KEYS}
    def read_windows(*args, **kwargs):
        if fault_stage == "before-evaluation":
            sqlite_fault()
        return windows
    monkeypatch.setattr(scalping.iol_intraday, "read_windows", read_windows)
    monkeypatch.setattr(scalping.iol_intraday, "inputs", lambda window: (window["points"], {}))
    monkeypatch.setattr(scalping, "_merge_iol_stream_windows", lambda *args, **kwargs: {})
    def evaluate(store, key, *, at, iol_windows):
        action = "BUY_CANDIDATE" if key == KEYS[1] else "HOLD"
        with store.connect() as connection:
            connection.execute("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scalping._stamp(at), *key, action, "0.8", "100", "1", 15, "fixture", "{}"))
        return action
    monkeypatch.setattr(scalping, "evaluate_candidate", evaluate)
    monkeypatch.setattr(scalping, "promote_paper_candidate", lambda *args, **kwargs: sqlite_fault())
    def finish(*args):
        stop.set()
        return ()
    monkeypatch.setattr(scalping, "_wait_iol_confirmations", finish)
    scalping._run_iol_scalping(store, stop, clock_fn=lambda: AT, interval=60, batch_limit=40)
    with store.connect() as connection:
        cycle_row = connection.execute("SELECT * FROM intraday_scalping_iol_cycles").fetchone()
        candidates = connection.execute("SELECT * FROM scalping_candidates").fetchall()
        assert connection.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
    cycle = json.loads(cycle_row["detail"])
    expected = KEYS if fault_stage == "after-two-commits" else []
    assert cycle_row["evaluated_count"] == cycle["evaluated_count"] == len(candidates) == len(expected)
    assert cycle["evaluated"] == [list(key) for key in expected]
    assert cycle["evaluated_at"] == scalping._stamp(AT)
    assert cycle["incomplete"] is True and cycle["count_scope"] == "COMPLETED_EVALUATIONS_LOWER_BOUND"
    assert cycle["phase"] == ("PROMOTE_PAPER_CANDIDATE" if expected else "LOCAL_WINDOWS")
    assert cycle["attempted_key"] == (list(KEYS[1]) if expected else None)
    assert cycle["error_class"] == "OperationalError"
    assert cycle["sqlite_errorcode"] == sqlite3.SQLITE_ERROR and cycle["sqlite_errorname"] == "SQLITE_ERROR"
    assert "missing_private_fixture_table" not in cycle_row["detail"]

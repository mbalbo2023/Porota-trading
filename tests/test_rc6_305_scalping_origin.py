"""The writer's release and the gateway session are independent evidence."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import sqlite3
from threading import Event

import pytest

from be_paper_engine import PaperStore
import cf_intraday_scalping as scalping
from rc6_dynamic_universe.iol_capacity import measured_dispatch
from rc6_ppi_shared_feed import SharedFeedUnavailable


START = datetime.fromisoformat("2026-12-16T15:51:20.206321+00:00")
SHA, TREE, OWNER = "a"*40, "b"*40, "c"*64
GGAL = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
MSFT = ("MSFT", "CEDEARS", "BYMA", "ARS", "A-24HS")
SNDK = ("SNDK", *MSFT[1:])


def run_cycles(tmp_path, monkeypatch, middle, *, sha=SHA, tree=TREE, trace=None):
    store = PaperStore(tmp_path / "paper.db")
    scalping.init_schema(store)
    stop, tick = Event(), 0
    monkeypatch.setenv("POROTA_BUILD_SHA", sha)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", tree)

    def clock():
        return START + timedelta(seconds=10*tick)

    class Reader:
        @property
        def metrics(self):
            mode = middle if tick == 1 else "verified"
            if mode in ("offline", "sqlite"):
                raise SharedFeedUnavailable("private diagnostic")
            return dict(provider="OTHER" if mode == "other" else "IOL_REST",
                        authenticated=mode != "unauthenticated",
                        session_generation="bad generation" if mode == "invalid" else OWNER)

        def recent_trades(self):
            return []

        def close(self):
            pass

    def windows(*args, **kwargs):
        if tick == 1 and middle == "sqlite":
            raise sqlite3.OperationalError("private diagnostic")
        point = {"event_at": START.isoformat(), "last_verified_at": START.isoformat(),
                 "first_received_at": START.isoformat(), "price": "100", "volume": "1",
                 "interval_start": (START-timedelta(seconds=30)).isoformat()}
        missing = {SNDK, MSFT} if tick == 1 and trace is not None else {SNDK}
        return {key: dict(fresh_trade_at=START, points=[] if key in missing else [point],
                          confirmation_after_id=9) for key in (GGAL, MSFT, SNDK)}

    def merge(*args, watch):
        if tick == 0:
            watch[MSFT] = 9
        return {}

    def evaluate(store, key, **kwargs):
        if key == GGAL:
            return "IOL_SCALPING_REST_CONFIRMATION_PENDING"
        assert key == MSFT and tick == 0
        return "HOLD"

    def advance(*args):
        nonlocal tick
        tick += 1
        if tick == 3:
            stop.set()
        return ()

    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *a, **kw: Reader())
    def eligible(*a, identity=None, **kw):
        if trace is not None:
            trace.append((tick, identity))
        return {key: key for key in (GGAL, MSFT) if not identity or key == identity}

    monkeypatch.setattr("bu_instrument_catalog.iol_spot_catalog", eligible)
    monkeypatch.setattr(scalping.iol_intraday, "read_windows", windows)
    monkeypatch.setattr(scalping, "_merge_iol_stream_windows", merge)
    monkeypatch.setattr(scalping, "evaluate_candidate", evaluate)
    monkeypatch.setattr(scalping, "_wait_iol_confirmations", advance)
    scalping._run_iol_scalping(store, stop, clock_fn=clock, interval=60, batch_limit=40)
    with closing(store.connect()) as db:
        rows = db.execute("""SELECT attempted_at,completed_at,detail FROM intraday_scalping_iol_cycles
                             ORDER BY attempted_at""").fetchall()
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM paper_positions").fetchone()[0] == 0
    assert len(rows) == 3 and all(len(row[2].encode()) <= 32768 for row in rows)
    assert "private diagnostic" not in rows[1][2]
    view = measured_dispatch(rows, engine="SCALPING", source_sha=SHA, source_tree=TREE, now=clock())
    assert view["entry_authority"] is False
    return json.loads(rows[1][2]), view["state"]


@pytest.mark.parametrize("middle", ["offline", "unauthenticated", "other", "invalid", "verified"])
def test_local_outcomes_bind_release_even_when_gateway_generation_is_unknown(tmp_path, monkeypatch, middle):
    cycle, state = run_cycles(tmp_path, monkeypatch, middle)
    assert cycle["source_sha"] == SHA and cycle["source_tree"] == TREE
    assert cycle["cycle_trigger"] == "FULL_SELECTION" and cycle["incomplete"] is False
    assert cycle["dispatched_count"] == cycle["fresh_count"] == 3
    assert cycle["native_window_count"] == cycle["evaluated_count"] == 0
    assert cycle["limit_source"] == "BASELINE" and "measured_safe_limit" not in cycle
    assert all(row["source"] == "IOL_REST_TRADE_SAMPLE" for row in cycle["variant_results"])
    assert {tuple(row["identity"]): row["result"] for row in cycle["variant_results"]} == {
        GGAL: "IOL_SCALPING_REST_CONFIRMATION_PENDING",
        MSFT: "IOL_SCALPING_TRADE_ALREADY_EVALUATED",
        SNDK: "IOL_INTERVAL_VOLUME_UNVERIFIED"}
    if middle == "offline":
        assert cycle["capacity_reason"] == cycle["priority_reason"] == "IOL_SCALPING_GATEWAY_STATUS_UNAVAILABLE"
    if middle == "verified":
        assert cycle["scan_generation"] == OWNER and state == "OBSERVED"
    else:
        assert cycle.get("scan_generation") is None and state == "NO_VERIFICADO"


def test_sqlite_incomplete_cycle_retains_producer_and_no_session(tmp_path, monkeypatch):
    cycle, state = run_cycles(tmp_path, monkeypatch, "sqlite")
    assert cycle["phase"] == "LOCAL_WINDOWS" and cycle["incomplete"] is True
    assert cycle["source_sha"] == SHA and cycle["source_tree"] == TREE
    assert cycle.get("scan_generation") is None and state == "NO_VERIFICADO"


@pytest.mark.parametrize("sha, tree", [("private build", TREE), (SHA, "private tree"), ("", "")])
def test_missing_or_malformed_release_cannot_be_replaced_by_authenticated_session(tmp_path, monkeypatch, sha, tree):
    cycle, state = run_cycles(tmp_path, monkeypatch, "verified", sha=sha, tree=tree)
    assert state == "NO_VERIFICADO" and cycle["scan_generation"] == OWNER
    assert not (cycle.get("source_sha") and cycle.get("source_tree"))
    assert "private" not in json.dumps(cycle)


def test_one_scalping_window_reads_one_key_and_multiple_windows_stay_batched(tmp_path, monkeypatch):
    calls = []
    run_cycles(tmp_path, monkeypatch, "verified", trace=calls)
    assert calls == [(0, None), (1, GGAL), (2, None)]

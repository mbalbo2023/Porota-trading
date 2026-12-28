"""Regression for timestamp jitter, factual closed minutes, observable quotas and writer locks."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3
from threading import Event

import pytest

import cf_intraday_scalping as scalping
from be_paper_engine import PaperStore
from rc6_scalping_clock import closed_minutes
from rc6_signal_contracts import spaced_event_indices

AT = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)


def test_recovers_real_chain_when_closest_predecessor_is_a_dead_end():
    # At 225 the nearest choice is 160. Going back from 160, 110 is
    # too near, 0 too far. 110 is a valid predecessor for 225.
    offsets = [0, 110, 160, 225] + [225 + 60 * i for i in range(1, 13)]
    clocks = [AT + timedelta(seconds=i) for i in offsets]

    def select(events):
        return spaced_event_indices(events, 15, minimum_gap_seconds=60, maximum_gap_seconds=120)

    assert select(clocks) == [0, 1, *range(3, 16)]
    assert select(clocks[:1] + clocks[2:]) == []
    assert select(clocks + clocks[-1:]) == []
    assert select(clocks + [clocks[-1] + timedelta(seconds=121)]) == []
    assert select([AT + timedelta(seconds=30 * i) for i in range(29)]) == list(range(0, 29, 2))


def _trade(end, length=60, price=100, volume=2):
    return {"event_at": end.isoformat(), "first_received_at": end.isoformat(),
            "last_verified_at": end.isoformat(), "interval_start": (end - timedelta(seconds=length)).isoformat(),
            "price": Decimal(price), "volume": Decimal(volume)}


def test_factual_closed_minutes_capture_cutoff_without_alternative_signal_or_cost():
    points = [_trade(AT - timedelta(seconds=i*30), 30) for i in range(29, -1, -1)]
    points[-1]["price"] = 102
    points += [_trade(AT + timedelta(seconds=10), 10, price=400, volume=1000)]
    at = AT + timedelta(seconds=20)
    receipt = closed_minutes({"points": points}, at)
    assert receipt["schema"] == "rc6.scalping-minute-observation.v2"
    assert receipt["state"] == "OBSERVED" and receipt["observed"] == 15
    assert not receipt["entry_authority"] and not receipt["missing"]
    assert receipt["nominals_in_observed_intervals"] == "60"
    assert receipt["bars"][-1] == {"index": 14, "event_at": AT.isoformat(), "close": "102",
                                   "observed_nominals": "4"}
    assert not {"close_range_fraction", "close_return_fraction", "momentum",
                "full_range_above_cost", "intraday_range_above_cost"} & receipt.keys()
    from rc6_scalping_clock import cycle_intervals
    summary = cycle_intervals({"points": points}, at)
    assert summary["closed_minutes"] == 15 and summary["volume_in_minutes"] == "60"
    assert "momentum" not in summary and "full_range_above_cost" not in summary
    with pytest.raises(TypeError):
        closed_minutes({"points": points}, at, comparison={})
    points[1]["last_verified_at"] = (at + timedelta(seconds=1)).isoformat()
    assert closed_minutes({"points": points}, at)["state"] == "INTERVAL_CLOCK_UNVERIFIED"


def test_never_fills_a_missing_minute_or_assigns_cross_boundary_nominals():
    points = [_trade(AT - timedelta(minutes=i)) for i in range(14, 1, -1)]
    points.append(_trade(AT, 120, volume=10000))
    receipt = closed_minutes({"points": points}, AT)
    assert receipt["state"] == "INCOMPLETE" and receipt["missing"] == [13]
    assert receipt["nominals_in_observed_intervals"] == "26"
    assert receipt["cross_boundary_minutes"] == [13, 14]
    assert receipt["bars"][-1]["observed_nominals"] is None
    assert "momentum" not in receipt
    points[-1]["interval_start"] = (AT - timedelta(seconds=121)).isoformat()
    assert closed_minutes({"points": points}, AT)["state"] == "INTERVAL_CLOCK_UNVERIFIED"


@pytest.mark.parametrize("safe,expected", [(None, 40), (2, 2), (42, 42), (51, 50)])
def test_local_ranking_records_each_known_deferral_without_expanding_on_missing_proof(
        tmp_path, monkeypatch, safe, expected):
    from rc6_dynamic_universe import iol_capacity
    store = PaperStore(tmp_path / "paper.db")
    scalping.init_schema(store)
    keys = [(f"X{i}", "ACCIONES", "BYMA", "ARS", "A-24HS") for i in range(50)]
    stop = Event()
    queried = []

    class Reader:
        scalping_ranking_limit = 50
        metrics = {}

        def recent_trades(self, *, limit):
            assert limit == 50
            return [{"identity": key, "trade_at": AT.isoformat(), "received_at": AT.isoformat(),
                     "state": "TRADE_OBSERVED", "scalping_span": True} for key in keys]

        def scalping_trades(self, key):
            queried.append(key)
            return [], "b" * 64

        def close(self):
            pass

    def priority(capacity, report, *, as_of, limit):
        assert limit == 50
        return (None, "IOL_CAPACITY_UNVERIFIED") if safe is None else ((), "IOL_SCALPING_PAPER_NO_HOT_KEYS")

    monkeypatch.setattr(iol_capacity, "read_paper_selection", lambda *a, **k: (
        {"safe_limit": safe, "evidence_digest": "a" * 64, "live_evidence_digest": "b" * 64}, {}))
    monkeypatch.setattr(iol_capacity, "paper_scalping_priority", priority)
    monkeypatch.setattr("rc6_iol_market_gateway.connect_iol_gateway_reader", lambda *a, **k: Reader())
    monkeypatch.setattr(scalping, "_wait_iol_confirmations", lambda *a: stop.set() or ())
    scalping._run_iol_scalping(store, stop, clock_fn=lambda: AT, interval=60, batch_limit=40)
    assert queried == keys[:expected]
    with store.connect() as db:
        cycle = json.loads(db.execute("SELECT detail FROM intraday_scalping_iol_cycles").fetchone()[0])
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0
    from rc6_scalping_retrospective import _variant_exclusions
    census = _variant_exclusions(cycle, {"attempted_at": cycle["attempted_at"],
        "completed_at": cycle["evaluated_at"], "evaluated_count": 0, "evaluated": []},
        len(json.dumps(cycle).encode()))
    assert [row["identity"] for row in census] == keys
    assert cycle["prioritized_count"] == 50
    assert cycle["dispatched_count"] == cycle["batch_limit"] == expected
    assert cycle["deferred_count"] == 50 - expected
    assert not cycle["evaluated_count"]
    rows = cycle["variant_results"]
    assert [tuple(item["identity"]) for item in rows] == keys
    assert all(item["result"] == "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY" for item in rows[:expected])
    reason = "IOL_SCALPING_BASELINE_DEFERRED" if safe is None else "IOL_SCALPING_CAPACITY_DEFERRED"
    assert all(item["result"] == reason and item["local_trade_at"] == AT.isoformat() for item in rows[expected:])


def test_writer_recovers_cycle_exactly_once_without_a_false_fresh_heartbeat(tmp_path):
    store = PaperStore(tmp_path / "paper.db")
    scalping.init_schema(store)
    pending = []
    writer = sqlite3.connect(store.path)
    cycle = {"attempted_at": scalping._stamp(AT - timedelta(seconds=2)), "evaluated_count": 1}
    try:
        writer.execute("BEGIN IMMEDIATE")
        assert scalping._heartbeat(store, at=AT, state="RUNNING", cursor=0, pending_cycles=pending,
                                  detail=json.dumps(cycle), iol_cycle=cycle) is False
        assert len(pending) == 1
        assert not writer.execute("SELECT * FROM intraday_scalping_worker_state").fetchall()
    finally:
        writer.rollback()
        writer.close()
    recovery = AT + timedelta(seconds=60)
    for _ in range(2):
        assert scalping._heartbeat(store, at=recovery, state="STOPPED", cursor=0, pending_cycles=pending)
        assert not pending
    with store.connect() as db:
        rows = db.execute("SELECT * FROM intraday_scalping_iol_cycles").fetchall()
        assert len(rows) == 1 and tuple(rows[0]) == (cycle["attempted_at"], scalping._stamp(AT), 1, json.dumps(cycle))
        assert tuple(db.execute("SELECT heartbeat_at,state,real_orders_sent FROM intraday_scalping_worker_state").fetchone()
                     ) == (scalping._stamp(recovery), "STOPPED", 0)


def test_native_snapshot_hash_covers_deferred_config_and_fixed_cost_veto(tmp_path, monkeypatch):
    import hashlib
    from rc6_counterfactual_profiles import (ENTRY_RECEIPT, DEFERRED_RECEIPT, CF_CONSERVATIVE_V1,
                                     materialize_deferred, frozen_profiles)
    store = PaperStore(tmp_path / "paper.db")
    scalping.init_schema(store)
    points = [dict(_trade(AT - timedelta(minutes=i)), source="PPI") for i in range(14, -1, -1)]
    record = dict(ticker="GGAL", instrument_type="ACCIONES", market="BYMA", currency="ARS", settlement="A-24HS")
    quote = dict(symbol="GGAL", asset_class="ACCIONES", market="BYMA", currency="ARS", settlement="A-24HS",
                 observed_at=AT.isoformat(), trade_at=AT.isoformat(), book_at=AT.isoformat(),
                 bid="100", ask="100.05", bid_size="1000", ask_size="1000", last="100", metadata_source="PPI")
    economics = {"temporal_contract": scalping.event_window_contract(points, AT), "binding": True,
                 "observed_event_window_range_fraction": "0.01", "required_move_fraction": "0.02",
                 "spread_fraction": "0.0005"}
    def no_replay(*args, **kwargs):
        raise AssertionError("SCALPING attempted synchronous counterfactual computation")
    import builtins
    real_import = builtins.__import__

    def without_prospective_reader(name, *args, **kwargs):
        if name in {"rc6_counterfactual_profiles", "rc6_counterfactual_close",
                    "rc6_counterfactual_results"}:
            raise AssertionError("native writer attempted to load the deferred counterfactual reader")
        return real_import(name, *args, **kwargs)

    with monkeypatch.context() as m, store.connect() as db:
        m.setattr("rc6_counterfactual_profiles.evaluate_profiles", no_replay)
        m.setattr(builtins, "__import__", without_prospective_reader)
        scalping._record_native_entry_snapshot(db, record, points, quote, {}, action="HOLD",
            score=Decimal("0.80"), reason="ECONOMICS_BINDING_RANGE_BELOW_COST", economics=economics,
            evaluated=scalping._stamp(AT))
        digest, payload = db.execute("SELECT payload_sha256,payload_json FROM decision_evidence_snapshots").fetchone()
    assert hashlib.sha256(payload.encode()).hexdigest() == digest
    saved = json.loads(payload)
    assert ENTRY_RECEIPT not in saved["inputs_used"]
    assert saved["inputs_used"][DEFERRED_RECEIPT]["entry_authority"] is False
    receipt = frozen_profiles(materialize_deferred(saved, AT + timedelta(days=1)))
    assert receipt["decision_at"] == saved["decision_at"] == scalping._stamp(AT)
    assert receipt["entry_authority"] is False and saved["decision"]["action"] == "HOLD"
    assert CF_CONSERVATIVE_V1 in receipt["profiles"] and len(receipt["profiles"]) >= 2
    for profile in receipt["profiles"].values():
        assert profile["state"] == "VERIFIED", profile
        assert profile["action"] == "HOLD" and "ECONOMICS_BINDING_RANGE_BELOW_COST" in profile["reason"]

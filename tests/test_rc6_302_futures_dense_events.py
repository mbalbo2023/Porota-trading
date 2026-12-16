"""Dense DLR prints must not hide a complete, causal 8-event vector."""
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.test_rc6_299_futures_spacing import AT, replay

DENSE = tuple(range(600, -1, -10))
READY = "FUTURES_SCORE_BELOW_VERSIONED_THRESHOLD"  # constant prices
IDS = [19,25,31,37,43,49,55,61]


def signal(broker, quote, at=AT):
    action, score, reason, details = broker._future_score(quote, at, {}, {})
    assert action == "HOLD"
    return reason, details["entry_signal_inputs"]


def test_clock_prefix_needs_more_than_twenty_prints_to_find_seven_minutes(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, DENSE, minimum=6)
    old = broker.store.signal_prices(q, AT, limit=20)
    assert broker._signal_prices_for_scoring(old,q,AT)[1]["reason_code"] == "SIGNAL_EVENT_SPAN_INSUFFICIENT"
    why, inputs = signal(broker,q)
    assert why == READY
    assert [p["source_row_id"] for p in inputs["price_samples"]] == IDS
    assert inputs["temporal_contract"]["scored_span_seconds"] == 420
    assert inputs["temporal_contract"]["vector_selection"] == "A3_VISOR_MINIMUM_EVENT_SPACING_V1"
    assert inputs["price_samples"][-1]["source_at"] == q.trade_at
    with broker.store.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert not db.execute("SELECT 1 FROM paper_fills").fetchone()


@pytest.mark.parametrize("fault", ["old_session","clock","sequence","contract","retracted","future","market"])
def test_extra_history_is_not_a_way_around_source_proof(tmp_path, monkeypatch, fault):
    broker, q = replay(tmp_path, monkeypatch, DENSE)
    if fault == "old_session":
        q.a3_book_evidence["subscribed_at"] = (AT - timedelta(seconds=350)).isoformat()
    elif fault == "market":
        with broker.store.connect() as db:
            db.execute("UPDATE market_snapshots SET market='BYMA' WHERE id<=25")
    elif fault == "retracted":
        with broker.store.connect() as db:
            db.execute("UPDATE market_snapshots SET last_kind='UNKNOWN' WHERE id<=25")
    elif fault == "future":
        with broker.store.connect() as db:
            db.execute("UPDATE market_snapshots SET observed_at=? WHERE id<=25",
                       ((AT+timedelta(microseconds=1)).isoformat(),))
    else:
        with broker.store.connect() as db:
            # Within the extended tail but outside both the old 20 and final 8.
            if fault == "sequence":
                db.execute("UPDATE market_snapshots SET id=70 WHERE id=22")
            elif fault == "clock":
                db.execute("UPDATE market_snapshots SET observed_at=?,book_at=? WHERE id=22",
                           (AT.isoformat(), AT.isoformat()))
            else:
                db.execute("UPDATE market_snapshots SET contract_json=NULL WHERE id=22")
    reason, inputs = signal(broker,q)
    assert reason.startswith(("SIGNAL_", "FUTURES_NATIVE_WARMUP"))
    assert len(inputs["price_samples"]) <= 20


def test_revision_one_microsecond_after_cutoff_does_not_erase_history(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, DENSE)
    superseded = replace(q, observed_at=(AT+timedelta(microseconds=1)).isoformat(),last_kind="UNKNOWN")
    broker.store.add_quote(superseded)
    assert signal(broker,q)[0] == READY
    assert signal(broker,q,AT+timedelta(microseconds=1))[0] != READY


def test_bounded_index_access_retains_newest_terminal_and_revisions(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, DENSE)
    connect = broker.store.connect
    with connect() as db:
        # Same symbol, same window, stale prefix written later in SQLite.
        columns = ",".join(row[1] for row in db.execute("PRAGMA table_info(market_snapshots)") if row[1]!="id")
        db.execute(f"""WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1 FROM n WHERE i<8000)
            INSERT INTO market_snapshots({columns}) SELECT {columns} FROM market_snapshots,n WHERE id=1""")
    traces, ticks = [], []
    def traced():
        db = connect()
        db.set_trace_callback(traces.append)
        db.set_progress_handler(lambda: ticks.append(1) or 0,1000)
        return db
    monkeypatch.setattr(broker.store,"connect",traced)
    reason, inputs = signal(broker,q)
    assert reason == READY
    assert [p["source_row_id"] for p in inputs["price_samples"]] == IDS
    reads = [s for s in traces if "FROM market_snapshots" in s]
    assert len(reads)==1 and "LIMIT" in reads[0]
    with connect() as db:
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN "+reads[0])]
    assert any("SEARCH market_snapshots USING INDEX idx_snapshot_trade_window" in line for line in plan), plan
    assert not any("TEMP B-TREE" in line for line in plan), plan
    assert len(ticks)<150, len(ticks)


def test_already_valid_last_twenty_keep_same_selection_despite_old_noise(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, tuple(range(630, -1, -30)))
    with broker.store.connect() as db:
        db.execute("UPDATE market_snapshots SET contract_json=NULL WHERE id=1")
    old = broker.store.signal_prices(q, AT, limit=20)
    selected, check = broker._signal_prices_for_scoring(old, q, AT)
    assert check["temporal_ready"]
    reason, inputs = signal(broker, q)
    assert reason == READY and inputs["price_samples"] == selected.observations


def test_rising_prices_reach_the_unchanged_score_gate_without_sending_an_order(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, DENSE)
    with broker.store.connect() as db:
        db.execute("UPDATE market_snapshots SET last='1660.5' WHERE id<=43")
    action, score, reason, details = broker._future_score(q, AT, {}, {})
    assert (action, reason) == ("BUY", "FUTURES_SPECIALIZED_DLR_SIGNAL")
    assert details["visor_history"]["extended"] and details["samples"] == 8
    expected_long = (5 * Decimal("1660.5") + 3 * q.last) / 8
    assert score == Decimal("0.5") + 40 * (q.last / expected_long - 1) - 10 * (q.ask / q.bid - 1)
    with broker.store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_fills").fetchone()
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_spaced_native_vector_cannot_backfill_a_retracted_terminal(tmp_path, monkeypatch):
    broker, q = replay(tmp_path, monkeypatch, tuple(range(600, -1, -60)), minimum=6)
    assert signal(broker, q)[0] == READY
    at = AT + timedelta(microseconds=1)
    broker.store.add_quote(replace(q, observed_at=at.isoformat(), last_kind="UNKNOWN"))
    assert signal(broker, q)[0] == READY
    action, score, reason, features = broker._future_score(q, at, {}, {})
    assert (action, score, reason) == ("HOLD", 0, "SIGNAL_TEMPORAL_EVIDENCE_UNVERIFIED")
    temporal = features["entry_signal_inputs"]["temporal_contract"]
    assert temporal["reason_code"] == reason and temporal["temporal_ready"] is False
    assert "candidate" not in features

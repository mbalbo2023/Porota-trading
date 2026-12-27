"""Offhost exact-cut proof for the periodic PAPER projection writer."""
from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

from be_paper_engine import PaperBroker
from cg_paper_workspace import runtime_store
from rc6_performance.snapshot_writer import ProjectionWriter, SnapshotUnavailable
from rc6_performance.writer_timing import WriterTiming
from test_daily_risk_outbox_v17 import seed_closed

START = '2026-08-28T11:00:00-03:00'
LATER = '2026-08-28T11:02:00-03:00'


def broker(tmp_path):
    return PaperBroker(runtime_store(tmp_path/'paper.db'), initial_cash='10000',
                       daily_loss_pct='1')


def prove_writer_free(store, c):
    assert c.in_transaction and c.execute("PRAGMA query_only").fetchone()[0] == 1
    with closing(store.connect()) as competing:
        competing.execute("PRAGMA busy_timeout=0")
        competing.execute("BEGIN IMMEDIATE")
        competing.rollback()


def test_no_row_upgrade_really_owns_writer_and_cannot_publish_stale_cut(tmp_path):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    with closing(b.store.connect()) as c, c, WriterTiming("DAILY_RISK") as timing:
        writer = ProjectionWriter(c, timing, "DAILY_RISK")
        prove_writer_free(b.store, c)
        writer.acquire()
        assert c.total_changes == 0
        with closing(b.store.connect()) as competitor:
            competitor.execute("PRAGMA busy_timeout=0")
            with pytest.raises(sqlite3.OperationalError) as busy:
                competitor.execute("BEGIN IMMEDIATE")
            assert busy.value.sqlite_errorcode & 0xff == sqlite3.SQLITE_BUSY
    with closing(b.store.connect()) as c, c, WriterTiming("DAILY_RISK") as timing:
        writer = ProjectionWriter(c, timing, "DAILY_RISK")
        seed_closed(b.store, net='-120')
        with pytest.raises(SnapshotUnavailable, match="PAPER_PROJECTION_SNAPSHOT_BUSY"):
            writer.acquire()
        assert c.total_changes == 0
        c.rollback()


def test_periodic_risk_proves_read_cut_and_preserves_exact_receipt(tmp_path, monkeypatch):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    original = b._positions_at
    seen = []

    def trace(at, c):
        prove_writer_free(b.store, c)
        seen.append(c)
        return original(at, c)

    monkeypatch.setattr(b, "_positions_at", trace)
    observed = b.daily_risk.evaluate(LATER, periodic=True)
    assert len(seen) == 1
    assert observed['ARS']['evaluated_at'] == LATER
    assert observed['ARS']['state'] == 'READY'
    monkeypatch.setattr(b, "_positions_at", original)
    with closing(b.store.connect()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        expected = b.daily_risk.evaluate(LATER, connection=c, projection_only=True)
    assert observed == expected


def test_competing_loss_recomputes_locked_latches_and_notifies_once(tmp_path, monkeypatch):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    original = b._positions_at
    seen = []

    def inject_loss(at, c):
        is_read = c.execute("PRAGMA query_only").fetchone()[0]
        seen.append(is_read)
        rows = original(at, c)
        if is_read:
            seed_closed(b.store, net='-120')
        return rows

    monkeypatch.setattr(b, "_positions_at", inject_loss)
    risk = b.daily_risk.evaluate(LATER, periodic=True)['ARS']
    assert seen[0] == 1 and 0 in seen[1:]
    assert risk['state'] == 'LATCHED'
    assert Decimal(risk['daily_pnl']) == Decimal('-120')
    with closing(b.store.connect()) as c:
        assert c.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_DAILY_LOSS'").fetchone()[0] == 1
        assert c.execute("SELECT count(*) FROM paper_notification_outbox WHERE kind='PAPER_DAILY_LOSS'").fetchone()[0] == 1
        assert c.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_new_loss_in_same_snapshot_keeps_transactional_latch(tmp_path, monkeypatch):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    seed_closed(b.store, net='-120')
    original = b._positions_at
    seen = []

    def trace(at, c):
        seen.append(c.execute("PRAGMA query_only").fetchone()[0])
        return original(at, c)

    monkeypatch.setattr(b, "_positions_at", trace)
    assert b.daily_risk.evaluate(LATER, periodic=True)['ARS']['state'] == 'LATCHED'
    assert seen[0] == 1 and 0 in seen[1:]
    with closing(b.store.connect()) as c:
        assert c.execute("SELECT count(*) FROM paper_events WHERE event_type='PAPER_DAILY_LOSS'").fetchone()[0] == 1


def test_custom_risk_triggers_use_original_sequential_writer(tmp_path, monkeypatch):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    with closing(b.store.connect()) as c, c:
        c.execute("""CREATE TRIGGER fixture_risk_detail AFTER UPDATE ON paper_daily_risk
                     BEGIN UPDATE paper_daily_risk SET detail='fixture-trigger'
                     WHERE day=NEW.day AND currency=NEW.currency; END""")
    original = b._positions_at
    seen = []

    def trace(at, c):
        seen.append(c.execute("PRAGMA query_only").fetchone()[0])
        return original(at, c)

    monkeypatch.setattr(b, "_positions_at", trace)
    rows = b.daily_risk.evaluate(LATER, periodic=True)
    assert seen and all(value == 0 for value in seen)
    assert rows['ARS']['detail'] == 'fixture-trigger'


def test_limit_change_and_day_rollover_not_hidden_by_projection(tmp_path):
    b = broker(tmp_path)
    b.daily_risk.evaluate(START)
    changed = PaperBroker(b.store, initial_cash='10000', daily_loss_pct='2')
    assert changed.daily_risk.evaluate(LATER, periodic=True)['ARS']['state'] == 'CONFIG_CHANGED'
    new_day = '2026-08-29T00:01:00-03:00'
    row = changed.daily_risk.evaluate(new_day, periodic=True)['ARS']
    assert row['state'] == 'READY'
    assert row['day'] == '2026-08-29'


def test_equity_projection_releases_read_phase_writer_and_recomputes_conflict(tmp_path, monkeypatch):
    b = broker(tmp_path)
    original = b._positions_at
    seen = []

    def trace(at, c):
        flag = c.execute("PRAGMA query_only").fetchone()[0]
        seen.append(flag)
        rows = original(at, c)
        if flag:
            prove_writer_free(b.store, c)
            seed_closed(b.store, net='-120')
        return rows

    monkeypatch.setattr(b, "_positions_at", trace)
    result = b.mark_equity({}, as_of=LATER, periodic=True)
    assert seen == [1, 0]
    assert result['ARS']['realized_pnl'] == Decimal('-120')
    with closing(b.store.connect()) as c:
        assert c.execute("SELECT count(*) FROM paper_equity").fetchone()[0] == 1
        assert c.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    monkeypatch.setattr(b, "_positions_at", original)
    with closing(b.store.connect()) as c:
        c.execute("BEGIN IMMEDIATE")
        expected = b._mark_equity_locked({}, LATER, c)
        c.rollback()
    assert result == expected


def test_equity_non_contention_failure_never_retries_or_writes(tmp_path, monkeypatch):
    b = broker(tmp_path)
    calls = []
    def broken(at, c):
        calls.append(c.execute("PRAGMA query_only").fetchone()[0])
        raise ValueError("LEDGER_INVALID_FIXTURE")
    monkeypatch.setattr(b, "_positions_at", broken)
    with pytest.raises(ValueError, match="LEDGER_INVALID_FIXTURE"):
        b.mark_equity({}, as_of=LATER, periodic=True)
    assert calls == [1]
    with closing(b.store.connect()) as c:
        assert c.execute("SELECT count(*) FROM paper_equity").fetchone()[0] == 0

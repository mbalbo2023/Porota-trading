"""RC6 hot SQLite ownership: no GC-timed release or borrowed transaction closure."""
from contextlib import closing
from decimal import Decimal
import gc
import os
from pathlib import Path
import sqlite3

import pytest

from be_paper_engine import PaperBroker
from cg_paper_workspace import runtime_store
from test_production_paper_v1634 import quote


def _open_db_handles(path):
    # Linux deployed runtime. Ignore vanished proc entries and unrelated test DBs.
    results = []
    for entry in Path('/proc/self/fd').iterdir():
        try:
            target = os.readlink(entry)
        except FileNotFoundError:
            continue
        if target in {path, path+'-wal', path+'-shm'}:
            results.append(target)
    return results


def test_hot_owner_contexts_close_all_handles_without_gc(tmp_path):
    store = runtime_store(tmp_path/'paper.db')
    broker = PaperBroker(store, daily_loss_pct=None)
    candidate = quote()
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        assert not _open_db_handles(store.path)
        for i in range(4):
            store.add_quote(candidate)
            assert store.prices(candidate.symbol) == [candidate.last]*(i+1)
            assert not store.open_position(candidate.symbol)
            assert store.open_positions() == []
            assert store.exit_positions() == ([], [])
            assert store.recent_closed() == []
            assert store.signal_prices(candidate, candidate.observed_at)
            assert broker._cash(candidate.observed_at) == Decimal('1000000')
            assert broker._risk_capital('ARS')[0] == Decimal('1000000')
            store.event('TEST_OWNED_CONNECTION', 'fixture')
            assert store.record_decision(f'owner-{i}', candidate, 'HOLD', Decimal('0'), 'fixture', {})
            assert not _open_db_handles(store.path)
        with closing(store.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 4
            assert db.execute("SELECT COUNT(*) FROM paper_decisions").fetchone()[0] == 4
            assert db.execute("SELECT COUNT(*) FROM paper_events WHERE event_type='TEST_OWNED_CONNECTION'").fetchone()[0] == 4
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    finally:
        if was_enabled:
            gc.enable()


def test_owned_exception_rolls_back_but_borrowed_cash_cut_stays_live(tmp_path):
    store = runtime_store(tmp_path/'paper.db')
    broker = PaperBroker(store, daily_loss_pct=None)
    with closing(store.connect()) as outer:
        outer.execute("BEGIN IMMEDIATE")
        outer.execute("CREATE TABLE caller_uncommitted(id INTEGER)")
        assert broker._cash(quote().observed_at, connection=outer) == Decimal('1000000')
        assert outer.in_transaction
        assert outer.execute("SELECT COUNT(*) FROM caller_uncommitted").fetchone()[0] == 0
        outer.rollback()
    with closing(store.connect()) as db, db:
        db.execute("""CREATE TRIGGER reject_owned_event BEFORE INSERT ON paper_events
            WHEN NEW.event_type='TEST_OWNED_CONNECTION' BEGIN SELECT RAISE(ABORT, 'synthetic'); END""")
    with pytest.raises(sqlite3.IntegrityError, match='synthetic'):
        store.event('TEST_OWNED_CONNECTION', 'fixture')
    assert not _open_db_handles(store.path)
    with closing(store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM paper_events").fetchone()[0] == 0
        assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='caller_uncommitted'").fetchone()


def test_standalone_daily_risk_owns_and_closes_writer(tmp_path):
    store = runtime_store(tmp_path/'paper.db')
    broker = PaperBroker(store, daily_loss_pct='1')
    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        assert not _open_db_handles(store.path)
        for _ in range(4):
            assert broker.daily_risk.evaluate(quote().observed_at)['ARS']['state'] == 'READY'
            assert not _open_db_handles(store.path)
        # Caller-owned DB remains in its own transaction when passed explicitly.
        with closing(store.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            assert broker.daily_risk.evaluate(quote().observed_at, connection=db)['ARS']['state'] == 'READY'
            assert db.in_transaction
            db.rollback()
    finally:
        if was_enabled:
            gc.enable()


@pytest.mark.parametrize('latch', [False, True])
def test_capacity_preview_closes_writer_persists_latch_and_never_closes_borrowed_cut(tmp_path, latch):
    from dh_paper_dynamic_risk_gate_hf6 import ConcurrentRiskGateError, portfolio_capacity
    from test_daily_risk_outbox_v17 import seed_closed

    store = runtime_store(tmp_path/'capacity.db')
    broker = PaperBroker(store, initial_cash='10000', daily_loss_pct='1')
    at = '2026-08-28T11:02:00-03:00'
    if latch:
        seed_closed(store, net='-500')

    def check(connection=None):
        if latch:
            with pytest.raises(ConcurrentRiskGateError, match='DAILY_RISK_LATCHED'):
                portfolio_capacity(broker, 'ARS', at, connection=connection)
        else:
            result = portfolio_capacity(broker, 'ARS', at, connection=connection)
            assert result.realized_loss_consumed == 0 and result.open_stop_risk == 0

    gc.collect()
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        assert not _open_db_handles(store.path)
        for _ in range(4):
            check()
            assert not _open_db_handles(store.path)
        with closing(store.connect()) as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE caller_uncommitted(id INTEGER)')
            check(connection=db)
            assert db.in_transaction
            assert db.execute('SELECT COUNT(*) FROM caller_uncommitted').fetchone()[0] == 0
            assert db.execute("SELECT state FROM paper_daily_risk WHERE currency='ARS'").fetchone()[0] == (
                'LATCHED' if latch else 'READY')
            db.rollback()
        assert not _open_db_handles(store.path)
        with closing(store.connect()) as db:
            assert db.execute("SELECT COUNT(*) FROM paper_events WHERE event_type='PAPER_DAILY_LOSS'").fetchone()[0] == int(latch)
            assert db.execute("SELECT COUNT(*) FROM paper_notification_outbox WHERE kind='PAPER_DAILY_LOSS'").fetchone()[0] == int(latch)
            assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='caller_uncommitted'").fetchone()
    finally:
        if was_enabled:
            gc.enable()


def test_equity_mark_reuses_pinned_snapshot_without_secondary_connection(tmp_path, monkeypatch):
    from tests.test_rc6_final_shared_risk import make_broker, open_ok, spot_quote
    monkeypatch.setenv('PAPER_SECTOR_CONCENTRATION_POLICY', 'OBSERVATION_ONLY')
    original_quote = spot_quote('2026-12-15T14:17:28+00:00')
    clock = [original_quote.observed_at]
    broker = make_broker(tmp_path, clock)
    open_ok(broker, original_quote)
    clock[0] = '2026-12-15T14:17:33+00:00'
    mark = spot_quote(clock[0], bid='1100', ask='1101')
    broker.store.add_quote(mark)
    with closing(broker.store.connect()) as db:
        db.execute('BEGIN IMMEDIATE')
        # The pinned writer is the source of valuation (and already excludes
        # competing writers). A second connection must not be opened.
        monkeypatch.setattr(broker.store, 'connect', lambda: pytest.fail('equity escaped pinned snapshot'))
        result = broker._mark_equity_locked({}, clock[0], db)
        assert result['ARS']['exposure'] > Decimal('0')
        assert db.execute('SELECT mark_price FROM paper_position_marks').fetchone()[0] == '1100'
        assert db.in_transaction
        db.rollback()

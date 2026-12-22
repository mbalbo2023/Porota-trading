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

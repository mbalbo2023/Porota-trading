"""Exact signed FI sale regression: the PAPER writer clock is not a preview."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import sqlite3
from threading import Event

import pytest
from be_paper_engine import PaperBroker
from rc6_fixed_income_paper_market_sale import apply_paper_market_sale
import rc6_fixed_income_sale_authority as authority
from test_rc6_fi_market_sale_authority import AT, MILLISECOND, RELEASE, setup


@pytest.mark.parametrize("advance,expected", [
    (timedelta(milliseconds=100), "COMMITTED"),
    (timedelta(seconds=2), "FI_NATIVE_SALE_EXACT_PPI_BOOK_PIT_REQUIRED"),
    (timedelta(milliseconds=-1), "FI_NATIVE_SALE_WRITER_CLOCK_REGRESSION"),
    (None, "FI_NATIVE_SALE_WRITER_CLOCK_UNAVAILABLE"),
])
def test_signed_sale_resamples_clock_under_runtime_writer(tmp_path, monkeypatch, advance, expected):
    store, paper_id, key, decision, book, _, _ = setup(
        tmp_path, monkeypatch, ticker="AL30", family="BONOS")
    book(30, 100)
    witness = authority.attest_market_sale_book2(store.path, decision_key=decision,
                                                 signing_key_path=key, release=RELEASE)
    preview = AT + 50 * MILLISECOND
    current = preview + advance if advance is not None else None
    tried = Event()
    released = Event()
    connections = []
    true_connect = store.connect
    holder = sqlite3.connect(store.path, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")

    def traced_connect():
        db = true_connect()
        def trace(statement):
            if statement.upper() == "BEGIN IMMEDIATE":
                connections.append(db)
                tried.set()
        db.set_trace_callback(trace)
        return db

    def release_writer():
        assert tried.wait(5), "sale never attempted writer acquisition"
        holder.commit()
        released.set()

    observed = []
    def runtime_clock():
        assert tried.is_set() and released.wait(5) and any(db.in_transaction for db in connections)
        observed.append(current)
        return current.isoformat()

    broker = PaperBroker(store, clock_fn=runtime_clock if current is not None else None, quote_max_age_seconds=1)
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    monkeypatch.setattr(store, "connect", traced_connect)
    pool = ThreadPoolExecutor(max_workers=1)
    pending = pool.submit(release_writer)
    try:
        if expected == "COMMITTED":
            result = apply_paper_market_sale(store, broker, paper_id=paper_id,
                applied_at=preview, witness=witness)
            assert result['applied_at'] == current.isoformat()
            assert result == apply_paper_market_sale(store, broker, paper_id=paper_id,
                applied_at=preview, witness=witness)
        else:
            with pytest.raises(ValueError, match=expected):
                apply_paper_market_sale(store, broker, paper_id=paper_id,
                    applied_at=preview, witness=witness)
        assert observed == ([current, current] if expected == "COMMITTED" else
                            [current] if current is not None else [])
        pending.result(timeout=5)
    finally:
        tried.set()
        pending.result(timeout=5)
        pool.shutdown()
        holder.close()
    with true_connect() as db:
        sales = db.execute("SELECT filled_at FROM paper_fills WHERE side='SELL_SIMULATED'").fetchall()
        assert [r[0] for r in sales] == ([current.isoformat()] if expected == "COMMITTED" else [])
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert db.execute("SELECT status FROM paper_positions WHERE paper_id=?", (paper_id,)).fetchone()[0] == (
            "CLOSED" if expected == "COMMITTED" else "OPEN")

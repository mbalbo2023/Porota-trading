"""Exact statement-count and economic parity for one pinned PAPER ledger cut."""
from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

from be_paper_engine import PaperBroker
from cg_paper_workspace import runtime_store
import cd_spot_ledger as ledger
from test_daily_risk_outbox_v17 import seed_closed
from test_production_paper_v1634 import partial_spot
from test_rc6_fixed_income_event_ledger import lot, apply, receipt, BOOKED

CUT = '2026-08-28T11:02:00-03:00'


def reference(c, at):
    opened, closed = [], []
    for row in c.execute('SELECT * FROM paper_positions ORDER BY opened_at,paper_id'):
        remaining, realized = ledger.partition(c, row, at)
        if remaining:
            opened.append(remaining)
        closed.extend(realized)
    return opened, closed


def test_large_pinned_ledger_batches_all_roots_and_preserves_exact_rows(tmp_path):
    store = runtime_store(tmp_path/'paper.db')
    seed_closed(store, key='seed', net='10')
    with closing(store.connect()) as c, c:
        c.executemany("""INSERT INTO paper_positions(
            paper_id,source,strategy_version,symbol,asset_class,settlement,status,
            quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
            exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,currency,market)
            SELECT ?,source,strategy_version,?,asset_class,settlement,status,
            quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
            exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json,currency,market
            FROM paper_positions WHERE paper_id='seed'""",
            [(f'lot-{i:04}', f'sym-{i:04}') for i in range(360)])
        c.execute("""INSERT INTO paper_fills
            (paper_id,source,side,filled_at,quantity,price,costs,slippage)
            SELECT paper_id,source,'SELL_SIMULATED',closed_at,quantity,exit_price,exit_cost,'0'
            FROM paper_positions WHERE paper_id!='seed'""")
        c.execute("BEGIN") if not c.in_transaction else None
        traces = []
        c.set_trace_callback(traces.append)
        expected = reference(c, CUT)
        old_queries = len(traces)
        traces.clear()
        actual = ledger.positions_at(c, CUT)
        batch_queries = len(traces)
        c.set_trace_callback(None)
        assert len(actual[1]) == 361
        assert sum(Decimal(x['net_pnl']) for x in actual[1]) == Decimal('3610')
        assert actual == expected
        assert old_queries == 1084 # roots + 3 statements per ordinary root
        assert batch_queries == 6 # roots/schema + two batches x two queries


def test_partial_and_complete_cuts_and_corruption_match_reference(partial_spot):
    b, p, q, sell = partial_spot('INMEDIATA', 'ARS', daily_loss_pct='100')
    assert b._close(p, sell(), 'TEST_PARTIAL')
    assert b._close(b.store.open_positions()[0], sell(2, '100','105'), 'TEST_FINAL')
    with closing(b.store.connect()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        for at in (q.observed_at, sell().observed_at, sell(2).observed_at):
            assert ledger.positions_at(c, at) == reference(c, at)
        c.execute("UPDATE paper_spot_sales SET entry_cost='999' WHERE paper_id=?", (p['paper_id'],))
        for method in (reference, ledger.positions_at):
            with pytest.raises(ValueError, match='Costo de entrada parcial'):
                method(c, sell(2).observed_at)


def test_legacy_missing_sales_table_keeps_single_fill_validation(tmp_path):
    store = runtime_store(tmp_path/'legacy.db')
    seed_closed(store, key='simple', net='10')
    with closing(store.connect()) as c, c:
        c.execute("DROP TABLE paper_spot_sales")
        c.execute("BEGIN IMMEDIATE") if not c.in_transaction else None
        assert ledger.positions_at(c, CUT) == reference(c, CUT)
        c.execute("UPDATE paper_fills SET costs='9' WHERE side='SELL_SIMULATED'")
        for method in (reference, ledger.positions_at):
            with pytest.raises(ValueError, match="Cierre simple incompatible"):
                method(c, CUT)


def test_native_fi_retains_specialized_partition_path(tmp_path, monkeypatch):
    store, settled = lot(tmp_path)
    apply(store, receipt(settled, kind='AMORTIZATION', event_id='batch-fi',
                         redeemed='30', cash='30', unit='1', currency='ARS'))
    original = ledger.partition
    calls = []
    def observed(c, row, at=None):
        calls.append(row['paper_id'])
        return original(c, row, at)
    monkeypatch.setattr(ledger, 'partition', observed)
    with closing(store.connect()) as c, c:
        c.execute("BEGIN")
        assert ledger.positions_at(c, BOOKED) == reference(c, BOOKED)
        assert calls == ['PAPER-AL30', 'PAPER-AL30']


def test_unpinned_connection_retains_independent_original_path(tmp_path, monkeypatch):
    store = runtime_store(tmp_path/'paper.db')
    seed_closed(store, key='simple', net='10')
    with closing(store.connect()) as c:
        assert not c.in_transaction
        monkeypatch.setattr(ledger, '_ordinary_rows_at_cut', lambda *a: pytest.fail('unpinned batch'))
        assert ledger.positions_at(c, CUT) == reference(c, CUT)


def test_auxiliary_budget_never_truncates_and_falls_back_exactly(tmp_path, monkeypatch):
    store = runtime_store(tmp_path/'budget.db')
    seed_closed(store, key='first', net='10')
    seed_closed(store, key='second', net='20')
    original = ledger.partition
    calls = []
    def traced(c, row, at):
        calls.append(row['paper_id'])
        return original(c, row, at)
    with closing(store.connect()) as c, c:
        c.execute("BEGIN")
        expected = reference(c, CUT)
        monkeypatch.setattr(ledger, '_PROJECTION_AUX_ROW_BUDGET', 1)
        monkeypatch.setattr(ledger, 'partition', traced)
        assert ledger.positions_at(c, CUT) == expected
        assert calls == ['first','second']

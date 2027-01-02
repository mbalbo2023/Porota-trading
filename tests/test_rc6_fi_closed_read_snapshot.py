"""Closed FI reconciliation must read one SQLite view and release its handle."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from bs_instrument_contracts import contract_from_metadata
from rc6_fixed_income_event_reducer import PositionSeed
from rc6_fixed_income_paper_bridge import reconcile_closed_paper_store
from rc6_performance.costs import paper_cost_contract

CONNECT = sqlite3.connect
OPENED = '2026-10-27T14:00:00+00:00'
CLOSED = '2026-10-27T14:30:00+00:00'
AS_OF = '2026-10-27T15:00:00+00:00'


class ClosedFixedIncomeReadTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / 'paper.sqlite'
        self.readers = []
        self.addCleanup(self.cleanup_readers)
        contract = contract_from_metadata('AL30','BONOS',{
            'market':'BYMA','currency':'ARS','settlement':'A-24HS',
            'cash_multiplier':'0.01','quantity_step':'1','minimum_quantity':'1',
            'metadata_source':'SYNTHETIC_PPI_EXACT_CONTRACT'})
        policy = paper_cost_contract('BONOS','ARS',OPENED)
        features = {'financial_contract':asdict(contract),'contract_cash_multiplier':'0.01',
                    'economics':{'modeled_tariff':'FULL_PER_LEG_CONSERVATIVE_NO_INTRADAY_REBATE',
                                 'cost_contract':policy.diagnostic()}}
        with closing(CONNECT(self.db)) as c,c:
            self.assertEqual(c.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
            c.executescript('''CREATE TABLE paper_positions(
                paper_id TEXT PRIMARY KEY,source TEXT NOT NULL,symbol TEXT NOT NULL,asset_class TEXT NOT NULL,
                market TEXT NOT NULL,currency TEXT NOT NULL,settlement TEXT NOT NULL,status TEXT NOT NULL,
                quantity TEXT NOT NULL,entry_price TEXT NOT NULL,entry_cost TEXT NOT NULL,opened_at TEXT NOT NULL,
                closed_at TEXT,exit_price TEXT,exit_cost TEXT,gross_pnl TEXT,net_pnl TEXT,features_json TEXT NOT NULL);
                CREATE TABLE paper_fills(
                id INTEGER PRIMARY KEY AUTOINCREMENT,paper_id TEXT NOT NULL,source TEXT NOT NULL,
                side TEXT NOT NULL,filled_at TEXT NOT NULL,quantity TEXT NOT NULL,price TEXT NOT NULL,
                costs TEXT NOT NULL);''')
            c.execute('INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                      ('PAPER-AL30','PRODUCTION_PAPER','AL30','BONOS','BYMA','ARS','A-24HS','CLOSED',
                       '100','100','0.61',OPENED,CLOSED,'105','0.64','5','3.75',json.dumps(features,default=str)))
            c.executemany('INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs) VALUES(?,?,?,?,?,?,?)',
                          [('PAPER-AL30','PRODUCTION_PAPER','BUY_SIMULATED',OPENED,'100','100','0.61'),
                           ('PAPER-AL30','PRODUCTION_PAPER','SELL_SIMULATED',CLOSED,'100','105','0.64')])
        self.seed = PositionSeed('PAPER-AL30','AL30','BONOS','BYMA','A-24HS','ARS','100','VN',OPENED,
                                 'SYNTHETIC_ADMISSION','b'*64)

    def cleanup_readers(self):
        for reader in self.readers:
            reader.close()

    def reader_factory(self, *, before_fills=None):
        readers = self.readers
        class Reader(sqlite3.Connection):
            def execute(self, sql, *args, **kwargs):
                if 'SELECT * FROM paper_fills' in sql and before_fills is not None:
                    before_fills()
                return super().execute(sql, *args, **kwargs)
        def connect(*args, **kwargs):
            conn = CONNECT(*args, **kwargs, factory=Reader)
            readers.append(conn)
            return conn
        return connect

    def test_reconciliation_uses_one_wal_read_snapshot(self):
        writes = []
        def commit_reconciled_new_values():
            with closing(CONNECT(self.db)) as writer,writer:
                writer.execute("UPDATE paper_positions SET exit_price='106',exit_cost='0.65',gross_pnl='6',net_pnl='4.74'")
                writer.execute("UPDATE paper_fills SET price='106',costs='0.65' WHERE side='SELL_SIMULATED'")
            writes.append(True)
        with patch('rc6_fixed_income_paper_bridge.sqlite3.connect', side_effect=self.reader_factory(before_fills=commit_reconciled_new_values)):
            result = reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)
        self.assertEqual(writes,[True])
        self.assertEqual(result.trade_net_pnl,Decimal('3.75'))
        self.assertFalse(result.entry_authority)
        with closing(CONNECT(self.db)) as actual:
            self.assertEqual(actual.execute('SELECT net_pnl FROM paper_positions').fetchone()[0],'4.74')

    def test_owned_connection_closes_after_success_even_if_reference_remains(self):
        with patch('rc6_fixed_income_paper_bridge.sqlite3.connect',side_effect=self.reader_factory()):
            result = reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)
        self.assertEqual(result.trade_net_pnl,Decimal('3.75'))
        self.assertEqual(len(self.readers),1)
        with self.assertRaises(sqlite3.ProgrammingError):
            self.readers[0].execute('SELECT 1')

    def test_owned_connection_closes_after_missing_root(self):
        with closing(CONNECT(self.db)) as writer,writer:
            writer.execute('DELETE FROM paper_positions')
        with patch('rc6_fixed_income_paper_bridge.sqlite3.connect',side_effect=self.reader_factory()):
            with self.assertRaisesRegex(ValueError,'FIXED_INCOME_PAPER_POSITION_NOT_FOUND'):
                reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)
        self.assertEqual(len(self.readers),1)
        with self.assertRaises(sqlite3.ProgrammingError):
            self.readers[0].execute('SELECT 1')

    def test_unchanged_valid_lot_arithmetic_still_reconciles(self):
        result = reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)
        self.assertEqual(result.entry_cash,Decimal('100.61'))
        self.assertEqual(result.exit_cash,Decimal('104.36'))
        self.assertEqual(result.trade_net_pnl,Decimal('3.75'))
        self.assertFalse(result.entry_authority)

    def test_genuinely_inconsistent_same_cut_still_rejects(self):
        with closing(CONNECT(self.db)) as writer,writer:
            writer.execute("UPDATE paper_fills SET price='106' WHERE side='SELL_SIMULATED'")
        with self.assertRaisesRegex(ValueError,'Cierre simple incompatible'):
            reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)

    def test_missing_root_still_rejects(self):
        with closing(CONNECT(self.db)) as writer,writer:
            writer.execute('DELETE FROM paper_positions')
        with self.assertRaisesRegex(ValueError,'FIXED_INCOME_PAPER_POSITION_NOT_FOUND'):
            reconcile_closed_paper_store(self.db,self.seed,[],as_of=AS_OF)

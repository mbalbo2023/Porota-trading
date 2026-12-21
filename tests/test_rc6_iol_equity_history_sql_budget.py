"""Real local SQLite deadline/lock/scope regression for optional local read.
The provider proof validator is mocked only in this isolated synthetic fixture;
actual SQLite schema, indexed query, JSON decoding, generation and clock filters
run without mocking the database or connecting to a provider.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import json
import os
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, monotonic_ns, sleep
from unittest.mock import patch
import unittest

from be_paper_engine import PaperStore, Quote
from rc6_signal_contracts import instant_us

NOW=datetime(2026,12,21,15,tzinfo=timezone.utc)
P=Decimal('100')
GEN='a'*64


def populated_store(path,n=601):
    store=PaperStore(str(path))
    def evidence(clock):
        return dict(identity=['PAMP','ACCIONES','BYMA','ARS','A-24HS'],gateway_generation=GEN,
                    trade_at=clock,received_at=clock,quote_received_at=clock,price=str(P))
    quote=Quote('PAMP','ACCIONES','A-24HS',P,P,P,Decimal(1000),Decimal(1000),NOW.isoformat(),
                currency='ARS',market='BYMA',metadata_source='IOL_REST',book_at=NOW.isoformat(),
                trade_at=NOW.isoformat(),last_kind='TRADE',iol_trade_evidence=evidence(NOW.isoformat()))
    rows=[]
    for i in range(n):
        clock=(NOW-timedelta(seconds=(n-1-i)*10)).isoformat()
        rows.append(('PRODUCTION_PAPER',clock,'PAMP','ACCIONES','A-24HS','100','100','100','1000','1000',
                     'ARS','BYMA',clock,clock,'TRADE','IOL_REST',json.dumps(evidence(clock))))
    with sqlite3.connect(path) as db:
        db.executemany('''INSERT INTO market_snapshots(source,observed_at,symbol,asset_class,settlement,last,bid,ask,
          bid_size,ask_size,currency,market,book_at,trade_at,last_kind,metadata_source,iol_trade_evidence)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',rows)
    return store,quote


class SqlBudgetTest(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env=patch.dict(os.environ,{'POROTA_RUNTIME_SCHEMA_READY':'0'});self.env.start();self.addCleanup(self.env.stop)
        self.path=Path(self.temp.name)/'observer.db'
        self.store,self.quote=populated_store(self.path)
        self.proof=patch('rc6_paper_admission_gate.iol_market_quote_reason',return_value='');self.proof.start();self.addCleanup(self.proof.stop)

    def test_optional_read_has_same_suffix_and_query_only_zero_wait(self):
        original=self.store.signal_prices(self.quote,NOW,20,90)
        expanded=self.store.signal_prices(self.quote,NOW,512,90,read_budget_seconds=.2)
        self.assertEqual(len(original),20);self.assertEqual(len(expanded),512)
        self.assertEqual(expanded[-20:],original)
        self.assertEqual(expanded.observations[-20:],original.observations)
        with self.store._bounded_signal_read(monotonic_ns()+200_000_000) as c:
            self.assertEqual(c.execute('PRAGMA busy_timeout').fetchone()[0],0)
            self.assertEqual(c.execute('PRAGMA query_only').fetchone()[0],1)
            with self.assertRaises(sqlite3.OperationalError):c.execute('DELETE FROM market_snapshots')
        with sqlite3.connect(self.path) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM market_snapshots').fetchone()[0],601)

    def test_unavailable_sqlite_lock_never_waits_normal_twenty_seconds(self):
        # Separate rollback-journal fixture establishes a real SQLite EXCLUSIVE
        # lock; the optional read must not wait and must not negotiate WAL mode.
        path=Path(self.temp.name)/'locked.db'
        c=sqlite3.connect(path)
        try:
            c.execute('CREATE TABLE x(v)');c.commit(); c.execute('BEGIN EXCLUSIVE')
            c.execute('INSERT INTO x VALUES(1)')
            store=PaperStore.__new__(PaperStore);store._ready_main_path=str(path);store._ready_main_inode=None
            start=monotonic()
            with self.assertRaises(sqlite3.OperationalError):
                with store._bounded_signal_read(monotonic_ns()+200_000_000):pass
            self.assertLess(monotonic()-start,.5)
        finally:c.rollback();c.close()

    def test_slow_actual_sql_progress_is_interrupted(self):
        def slow_register(c):
            def slow_clock(v):
                sleep(.001)
                return instant_us(v) if v else None
            c.create_function('rc6_instant_us',1,slow_clock,deterministic=True)
        start=monotonic()
        with patch('rc6_signal_contracts.register_exact_time',side_effect=slow_register):
            with self.assertRaises(sqlite3.OperationalError) as caught:
                self.store.signal_prices(self.quote,NOW,512,90,read_budget_seconds=.01)
        self.assertEqual(getattr(caught.exception,'sqlite_errorname',None),'SQLITE_INTERRUPT')
        self.assertLess(monotonic()-start,.5)
        # This optional failure does not break the ordinary read path or mutate data.
        self.assertEqual(len(self.store.signal_prices(self.quote,NOW,20,90)),20)

if __name__=='__main__':unittest.main()

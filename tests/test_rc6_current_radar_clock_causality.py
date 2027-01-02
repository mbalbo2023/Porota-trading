"""Current native PAPER radar uses only causally available observation clocks."""
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from rc6_dynamic_universe.common import digest
from rc6_dynamic_universe.runtime import read_runtime
from rc6_market_quote_contract import Quote
from rc6_paper_selector_core import PaperSelectionCore
from test_rc6_stageY_radar_retired_source import CUT, PRE, IDENTITY, OTHER, obs

# A deliberately synthetic database with the exact columns read by the native
# runtime bridge; not a copy or mutation of any live ledger.
def seed(path, *, trade, received):
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
          CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER);
          INSERT INTO observer_state VALUES (1,'PRODUCTION_PAPER',0);
          CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,
            currency TEXT,settlement TEXT,status TEXT,capability TEXT);
          CREATE TABLE paper_positions(paper_id TEXT,symbol TEXT,asset_class TEXT,market TEXT,
            currency TEXT,settlement TEXT,status TEXT);
          CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT,source TEXT,observed_at TEXT,
            symbol TEXT,asset_class TEXT,settlement TEXT,last TEXT,bid TEXT,ask TEXT,bid_size TEXT,
            ask_size TEXT,currency TEXT,market TEXT,book_at TEXT,trade_at TEXT,last_kind TEXT,metadata_source TEXT);
        """)
        db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'AVAILABLE','READY_PAPER')", IDENTITY)
        symbol,family,market,currency,settlement=IDENTITY
        db.execute("""INSERT INTO market_snapshots(source,observed_at,symbol,asset_class,settlement,last,
          bid,ask,bid_size,ask_size,currency,market,book_at,trade_at,last_kind,metadata_source)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
          ('FIXTURE',received.isoformat(),symbol,family,settlement,'100','99','101','20','20',
           currency,market,received.isoformat(),trade.isoformat(),'TRADE','IOL_REST'))

class CurrentRadarCausality(unittest.TestCase):
    def radar(self, observations, old=None, *, at=CUT):
        return PaperSelectionCore._radar(type('TestCore',(),{'row_limit':200})(), observations,
            old or {}, at, at-timedelta(minutes=20))

    def test_reader_matches_native_quote_clock_contract(self):
        for trade,received,expected in (
            (CUT-timedelta(seconds=2),CUT-timedelta(seconds=1),True),
            (CUT-timedelta(seconds=1),CUT-timedelta(seconds=2),False),
            (CUT,CUT,True),
            (CUT+timedelta(seconds=1),CUT,False),
        ):
            with self.subTest(trade=trade,received=received):
                with tempfile.TemporaryDirectory() as directory:
                    path=Path(directory)/'paper.sqlite'
                    seed(path,trade=trade,received=received)
                    result=read_runtime(path,as_of=CUT,market_provider='IOL_REST',
                        live_selection=True,query_budget_seconds=1)
                row,=result['observations']
                quote=Quote('GGAL','ACCIONES','A-24HS',Decimal(100),Decimal(99),Decimal(101),
                    Decimal(20),Decimal(20),received.isoformat(),metadata_source='IOL_REST',
                    trade_at=trade.isoformat(),book_at=received.isoformat(),last_kind='TRADE')
                self.assertIs(row['useful'],not bool(quote.time_error(CUT,require_trade=True)))
                self.assertIs(row['useful'],expected)
                self.assertIs(row['book_useful'],True) # An independent fresh book may still be useful.
                self.assertIs(row['entry_authority'],False)

    def test_radar_rejects_pre_received_or_future_clock(self):
        for trade,received in (
            (CUT-timedelta(seconds=1),CUT-timedelta(seconds=2)),
            (CUT+timedelta(seconds=1),CUT),
            (CUT,CUT+timedelta(seconds=1)),
        ):
            with self.subTest(trade=trade,received=received):
                row=obs('IOL_REST',trade)
                row['received_at']=received.isoformat()
                self.assertEqual(self.radar([row])['counters'],{})
                self.assertEqual(self.radar([row])['points'],[])

    def test_unversioned_counter_lineage_does_not_survive_new_causal_cut(self):
        older=obs('IOL_REST',CUT-timedelta(seconds=60),trades=97)
        invalid=obs('IOL_REST',CUT-timedelta(seconds=30),trades=98)
        invalid['received_at']=(CUT-timedelta(seconds=31)).isoformat()
        legacy={'points':[older,invalid],'counters':{digest(IDENTITY):98},
                'last_trade':{digest(IDENTITY):invalid['source_at']}}
        preserved=deepcopy(legacy)
        result=self.radar([obs('IOL_REST',CUT)],legacy)
        self.assertEqual(legacy,preserved)
        self.assertEqual(result['counters'],{digest(IDENTITY):1})
        self.assertEqual(len(result['points']),2)
        self.assertNotIn('trades',result['points'][0]['fields'])
        self.assertEqual(result['points'][-1]['fields']['trades'],1)

    def test_same_new_lineage_preserves_native_repeat_and_public_reference(self):
        first=obs('IOL_REST',CUT-timedelta(seconds=1))
        previous=self.radar([first])
        result=self.radar([first,obs('IOL_REST',CUT),
            obs('BYMA_PUBLIC_SCRAPER',CUT,identity=OTHER,trades=40,endpoint='radar')],previous)
        self.assertEqual(result['counters'],{digest(IDENTITY):2})
        self.assertEqual(len(result['points']),3)
        self.assertEqual(sorted(p['fields']['trades'] for p in result['points'] if p['source']=='IOL_REST'),[1,2])
        public=next(p for p in result['points'] if p['source']=='BYMA_PUBLIC_SCRAPER')
        self.assertNotIn('trades',public['fields'])
        historical=self.radar([obs('PPI_MARKETDATA_CURRENT',PRE)],at=PRE)
        self.assertEqual(historical['counters'],{digest(IDENTITY):1})

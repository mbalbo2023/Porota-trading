"""PIT FI path cap ignores only strictly future evidence; no live broker."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from be_paper_engine import PaperStore, Quote
from bs_instrument_contracts import InstrumentContract
from rc6_fixed_income_iol_evidence import create_iol_book
from rc6_readonly_unix_transport import _sha
from rc6_fixed_income_horizon import _path

D = Decimal
NOW = datetime(2026,12,9,15,30,tzinfo=timezone.utc)
CONTRACT = InstrumentContract("MOCKFI","BONOS","ARS","BYMA","A-24HS",D(".01"),D(1),
                              "PPI_CATALOG:SYNTHETIC",minimum_quantity=D(1))
KEY = CONTRACT.key
POSITION = {"opened_at":(NOW-timedelta(minutes=30)).isoformat(),
            "quantity":"1","stop_price":"90","target_price":"120"}


def quote(clock, bid, *, observed=None, ns=1):
    observed=observed or clock
    ask=bid+1
    asset={"symbol":KEY[0],"type":"BONOS","market":"BCBA","currency":"ARS"}
    depth={"symbol":KEY[0],"market":"BCBA","settlement_term":"T1","currency":"ARS",
           "last_updated":clock.isoformat(),"bids":[{"price":str(bid),"size":100}],
           "asks":[{"price":str(ask),"size":100}]}
    native=create_iol_book(KEY,asset=asset,asset_at=observed.isoformat(),depth=depth,
                          depth_at=observed.isoformat(),depth_monotonic_ns=ns,
                          generation="a"*64,consumer="exit_reader",depth_sha256=_sha(depth))
    return Quote(KEY[0],KEY[1],KEY[4],D(bid),D(bid),D(ask),D(100),D(100),observed.isoformat(),
                 contract=CONTRACT,currency=KEY[3],market=KEY[2],metadata_source="IOL_REST",
                 book_at=clock.isoformat(),iol_native_rest_book=native)


def baseline(store):
    quotes=[quote(NOW-timedelta(seconds=120),100,ns=1),
            quote(NOW-timedelta(seconds=60),101,ns=2),quote(NOW,102,ns=3)]
    for q in quotes:store.add_quote(q)
    return quotes[-1]


def duplicate_latest(store, count):
    # Valid duplicate receipt copies in the actual SQLite snapshot schema.
    cols=("source,observed_at,symbol,asset_class,settlement,last,bid,ask,bid_size,ask_size,"
          "currency,market,book_at,trade_at,last_kind,contract_json,metadata_source,"
          "opening_block_reason,ppi_native_rest_book,iol_trade_evidence,iol_native_rest_book")
    with store.connect() as db:
        last=db.execute("SELECT MAX(id) FROM market_snapshots").fetchone()[0]
        db.executemany(f"INSERT INTO market_snapshots({cols}) SELECT {cols} FROM market_snapshots WHERE id=?",
                       [(last,)]*count)


def evaluate(store,q):
    broker=SimpleNamespace(store=store,quote_max_age_seconds=120,participation=D("1"))
    receipt={}
    result=_path(broker,POSITION,q,NOW,receipt)
    return result,receipt


class CutoffCap(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store=PaperStore(str(Path(self.tmp.name)/"isolated.sqlite"))
        self.q=baseline(self.store)

    def test_later_observations_of_same_source_instant_do_not_exhaust_causal_cap(self):
        clean=evaluate(self.store,self.q)
        # The book existed at cutoff, not its later receipt; SQLite julianday rounds this +1us.
        later=quote(NOW,103,observed=NOW+timedelta(microseconds=1),ns=4)
        self.store.add_quote(later)
        duplicate_latest(self.store,512)
        self.assertEqual(evaluate(self.store,self.q),clean)

    def test_later_book_and_receipt_do_not_exhaust_causal_cap(self):
        clean=evaluate(self.store,self.q)
        later=quote(NOW+timedelta(seconds=1),103,ns=4)
        self.store.add_quote(later)
        duplicate_latest(self.store,512)
        self.assertEqual(evaluate(self.store,self.q),clean)

    def test_causal_flood_remains_truncated(self):
        duplicate_latest(self.store,510)
        with self.assertRaisesRegex(ValueError,"FI_REVIEW_PATH_TRUNCATED"):
            evaluate(self.store,self.q)

    def test_newer_causal_book_and_crossing_remain_vetoes(self):
        # Evaluate the prior q at the same worker cut; a later known book must veto.
        prior=quote(NOW-timedelta(seconds=1),102,ns=4)
        with self.assertRaisesRegex(ValueError,"FI_REVIEW_REVISED_BOOK"):
            evaluate(self.store,prior)
        self.store.add_quote(quote(NOW-timedelta(seconds=30),89,ns=5))
        with self.assertRaisesRegex(ValueError,"FI_REVIEW_PRIOR_THRESHOLD"):
            evaluate(self.store,self.q)

if __name__=="__main__":unittest.main(verbosity=2)

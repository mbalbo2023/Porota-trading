"""Active passive-review collector must not truncate invalid catalog tickers."""
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from be_paper_engine import PaperStore
import bu_instrument_catalog as catalog
import rc6_iol_catalog_review as review
from iol_rest_readonly_rc6 import IOLRestError

AT=datetime(2026,12,9,15,tzinfo=timezone.utc)
BAD="MOCKFI|AAA"
GOOD="MOCKFI"
GOOD_KEY=(GOOD,"BONOS","BYMA","USD_CCL","A-24HS")
BAD_KEY=(BAD,*GOOD_KEY[1:])


class WireSpy:
    def __init__(self):
        self.calls=[]
    def call(self,method,args):
        self.calls.append((method,dict(args)))
        raise IOLRestError("IOL_HTTP_404_ASSET",status_code=404)


class DelimiterTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.store=PaperStore(str(self.root/"local.sqlite"))
        catalog.init_schema(self.store)
        self.client=WireSpy()

    def seed(self,key):
        # Actual normalizer deliberately retains provider ticker text for
        # discovery/diagnosis, including non-routable separators.
        record=catalog.normalize_record(
            {"ticker":key[0],"type":key[1],"market":key[2],"currency":key[3]},
            key[4],AT.isoformat(),"SYNTHETIC_PROVIDER")
        self.assertEqual(record["ticker"],key[0])
        self.assertEqual(record["settlement_source"],"REQUEST_CANDIDATE")
        with closing(self.store.connect()) as db,db:
            catalog.persist(db,record)
        with closing(self.store.connect()) as db:
            self.assertIn("|".join(key),review._excluded(db))

    def tick(self):
        return review.collect_review(self.client,db_path=self.store.path,root=self.root,now=AT)

    def test_invalid_delimiter_does_not_query_valid_prefix(self):
        self.seed(BAD_KEY)
        spent=self.tick()
        self.assertEqual(self.client.calls,[])
        self.assertFalse(spent)
        row=review._load(self.root)["|".join(BAD_KEY)]
        self.assertEqual(row["reason"],"IOL_SYMBOL_NOT_ROUTABLE")

    def test_invalid_prefix_collision_does_not_spend_valid_siblings_turn(self):
        self.seed(BAD_KEY)
        self.seed(GOOD_KEY)
        self.assertTrue(self.tick())
        self.assertEqual(self.client.calls,[("get_asset_info",{"symbol":GOOD,"market":"BCBA"})])
        rows=review._load(self.root)
        self.assertEqual(rows["|".join(BAD_KEY)]["reason"],"IOL_SYMBOL_NOT_ROUTABLE")
        self.assertEqual(rows["|".join(GOOD_KEY)]["reason"],"IOL_HTTP_404_ASSET")
        self.assertFalse(self.tick())
        self.assertEqual(len(self.client.calls),1)

    def test_valid_symbol_keeps_single_regular_turn(self):
        self.seed(GOOD_KEY)
        self.assertTrue(self.tick())
        self.assertEqual(self.client.calls,[("get_asset_info",{"symbol":GOOD,"market":"BCBA"})])
        self.assertEqual(review._load(self.root)["|".join(GOOD_KEY)]["reason"],"IOL_HTTP_404_ASSET")
        self.assertFalse(self.tick())

if __name__=="__main__":
    unittest.main(verbosity=2)

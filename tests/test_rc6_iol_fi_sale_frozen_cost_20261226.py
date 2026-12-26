"""Native FI sale preserves immutable buy policy across fee cutover."""
import json
import sqlite3
import unittest
from datetime import datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace

from rc6_fixed_income_paper_market_sale import _frozen_sale_cost, _sale_fee_label
from rc6_iol_public_secondary_cost_model import KNOWN_AT
from rc6_performance.costs import paper_cost_contract

AT = datetime.fromisoformat(KNOWN_AT)
BEFORE = AT - timedelta(microseconds=1)
AFTER = AT + timedelta(days=2)
KEY = ("GD30","BONOS","BYMA","ARS","A-24HS")
CONTRACT = SimpleNamespace(key=KEY,cash_multiplier=D(".01"))


def cost(at, channel="IOL_REST"):
    return paper_cost_contract(KEY[1],KEY[3],at,symbol=KEY[0],market=KEY[2],
                               settlement=KEY[4],market_data_channel=channel)


class TestFrozenNativeFiSale(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""CREATE TABLE paper_learning_samples(paper_id TEXT,features_json TEXT);
            CREATE TABLE paper_fills(paper_id TEXT,side TEXT,quantity TEXT,price TEXT,costs TEXT,filled_at TEXT,source TEXT);""")
        self.store=SimpleNamespace(financial_admission_snapshot=self.admission)
        self.frozen=None

    def admission(self, db, key, digest, *, paper_id):
        self.assertIs(db,self.db)
        self.assertEqual((key,digest,paper_id),("admission-key","frozen-sha","PAPER-test"))
        return self.frozen

    def position(self, opened, c=None, frozen=True):
        self.db.execute("DELETE FROM paper_learning_samples")
        self.db.execute("DELETE FROM paper_fills")
        pos={"paper_id":"PAPER-test","symbol":KEY[0],"asset_class":KEY[1],
             "market":KEY[2],"currency":KEY[3],"settlement":KEY[4],
             "currency_source":"IOL_REST","opened_at":opened.isoformat(),
             "quantity":"10","entry_price":"10000","entry_cost":"6.10"}
        if c is None:
            pos["features_json"]="{}"
            return pos
        fee=c.leg_cost(D(10000)*D(10)*CONTRACT.cash_multiplier,decision_at=opened)
        pos["entry_cost"]=str(fee)
        econ={"cost_contract":c.diagnostic()}
        pos["features_json"]=json.dumps({"economics":econ})
        sample={"economics":econ}
        if frozen:
            sample.update(financial_admission_snapshot_key="admission-key",
                          financial_admission_snapshot_sha256="frozen-sha")
        self.db.execute("INSERT INTO paper_learning_samples VALUES (?,?)",(pos["paper_id"],json.dumps(sample)))
        self.db.execute("INSERT INTO paper_fills VALUES (?,?,?,?,?,?,?)",
            (pos["paper_id"],"BUY_SIMULATED",pos["quantity"],pos["entry_price"],pos["entry_cost"],
             pos["opened_at"],"PRODUCTION_PAPER"))
        self.frozen={"inputs_used":{"economics":econ},"quote_used":pos,"admission_at":pos["opened_at"]}
        return pos

    def resolve(self,pos,at=AFTER,native=True):
        return _frozen_sale_cost(self.store,self.db,pos,CONTRACT,cost(at),at,native_iol=native)

    def test_existing_frozen_buy_policy_not_repriced_after_public_tariff(self):
        old=cost(BEFORE)
        pos=self.position(BEFORE,old)
        actual=self.resolve(pos)
        self.assertEqual(actual.diagnostic(),old.diagnostic())
        self.assertNotEqual(actual.policy_version,cost(AFTER).policy_version)
        self.assertEqual(actual.leg_cost(D(10000),decision_at=AFTER),D("61.00"))

    def test_new_native_buy_full_digest_and_locked_same_policy(self):
        new=cost(AT)
        pos=self.position(AT,new)
        preview=self.resolve(pos)
        locked=self.resolve(pos,AFTER+timedelta(microseconds=1))
        self.assertEqual(preview.diagnostic()["policy_sha256"],locked.diagnostic()["policy_sha256"])
        self.assertEqual(preview.diagnostic(),new.diagnostic())
        self.assertNotEqual(preview.diagnostic()["schedule_sha256"],preview.diagnostic()["policy_sha256"])
        self.assertEqual(preview.leg_cost(D(10000),decision_at=AFTER),D("51.00"))

    def test_only_older_unversioned_exit_keeps_predecessor_compatibility(self):
        pos=self.position(BEFORE)
        actual=self.resolve(pos)
        self.assertEqual(actual.diagnostic(),cost(BEFORE,channel=None).diagnostic())
        pos=self.position(AT)
        with self.assertRaisesRegex(ValueError,"FI_NATIVE_SALE_FROZEN_COST_RECEIPT_INVALID"):
            self.resolve(pos)

    def test_tampered_buy_or_snapshot_cannot_price_exit(self):
        pos=self.position(AT,cost(AT))
        self.db.execute("UPDATE paper_fills SET costs='0'")
        with self.assertRaisesRegex(ValueError,"FI_NATIVE_SALE_FROZEN_COST_RECEIPT_INVALID"):
            self.resolve(pos)
        pos=self.position(AT,cost(AT))
        self.frozen["admission_at"]=BEFORE.isoformat()
        with self.assertRaisesRegex(ValueError,"FI_NATIVE_SALE_FROZEN_COST_RECEIPT_INVALID"):
            self.resolve(pos)

    def test_historical_sale_unchanged_no_new_read(self):
        old=cost(BEFORE,channel=None)
        actual=_frozen_sale_cost(None,None,None,None,old,BEFORE,native_iol=True)
        self.assertIs(actual,old)
        self.assertEqual(_sale_fee_label(BEFORE,native_iol=True), "PAPER_COST_MODEL_NOT_PPI_ACCOUNT_FEE")
        self.assertEqual(_sale_fee_label(AFTER,native_iol=True), "PAPER_FROZEN_BUY_COST_NOT_ACCOUNT_FEE")

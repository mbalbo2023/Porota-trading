"""Exact official-series parent admission: SQL proof, not Python history materialization."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from contextlib import contextmanager

import bu_instrument_catalog as catalog
from bs_instrument_contracts import InstrumentContract
import cp_contract_evidence_v2_hf6 as v2
from rc6_paper_admission_gate import _iol_option_official_contract_reason

AT = datetime(2026, 12, 30, 14, 30, tzinfo=timezone.utc)
OPT = ("NEWOPT", "OPCIONES", "BYMA", "ARS", "INMEDIATA")
PARENT = ("NEWPARENT", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
HOLD = "OPTION_CURRENT_UNDERLYING_UNVERIFIED"
PARENT_COLUMNS = ("ticker", "instrument_type", "market", "currency", "settlement", "status")


class OfficialParentProof(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="rc6-option-parent-fixture-")
        self.addCleanup(td.cleanup)
        self.path = Path(td.name) / "paper.db"
        self.parent_rows = []
        self.store = SimpleNamespace(path=str(self.path), connect=self.connect)
        catalog.init_schema(self.store)
        with self.connect() as db:
            db.executescript("""CREATE TABLE candidate_universe(ticker TEXT,instrument_type TEXT,
                settlement TEXT,market TEXT,can_simulate INTEGER,status TEXT,detail TEXT,last_checked_at TEXT,
                PRIMARY KEY(ticker,instrument_type,market));
                CREATE TABLE iol_catalog_receipts(ticker TEXT,instrument_type TEXT,market TEXT,
                currency TEXT,settlement TEXT,asset_received_at TEXT,settlement_received_at TEXT,
                asset_sha256 TEXT,settlement_sha256 TEXT,rejected_at TEXT,
                PRIMARY KEY(ticker,instrument_type,market,currency,settlement));""")
        v2.init_schema(self.store)
        self.seed(OPT)
        self.seed(PARENT)
        with self.connect() as db:
            catalog.sync_candidate_universe(db, AT.isoformat())
        self.spec = InstrumentContract(OPT[0],OPT[1],OPT[3],OPT[2],OPT[4],Decimal(100),Decimal(1),
            "CONTRACT_EVIDENCE_V2_BOUND",minimum_quantity=Decimal(1),underlying=PARENT[0],
            strike=Decimal(123),option_right="CALL",expires_at=(AT+timedelta(days=10)).isoformat())
        v2.record_snapshot(self.store,family=OPT[1],ticker=OPT[0],market=OPT[2],currency=OPT[3],
            settlement=OPT[4],source_class="BYMA_OFFICIAL_DOCUMENTATION",
            source_ref="https://www.byma.com.ar/offhost-fixture",evidence={
                "identity":list(OPT),"underlying_identity":list(PARENT),"series_adjustment_state":"VERIFIED_CURRENT_SERIES",
                "currency":"ARS","cash_multiplier":"100","quantity_step":"1","minimum_quantity":"1",
                "underlying":PARENT[0],"strike":"123","option_right":"CALL","expires_at":self.spec.expires_at},
            observed_at=(AT-timedelta(hours=1)).isoformat(),effective_at=(AT-timedelta(days=1)).isoformat())

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path)
        def row_factory(cursor, row):
            names = tuple(col[0] for col in cursor.description)
            if names in (PARENT_COLUMNS, ("exact_available", "conflicting")):
                self.parent_rows.append(row)
            return sqlite3.Row(cursor, row)
        db.row_factory = row_factory
        try:
            with db:
                yield db
        finally:
            db.close()

    def seed(self, key):
        row = catalog.normalize_complementary_record({
            "ticker":key[0],"instrument_type":key[1],"market":key[2],"currency":key[3],"settlement":key[4],
            "source":"IOL_COMPLEMENTARY","observed_at":(AT-timedelta(days=1)).isoformat()},
            AT.isoformat(),"IOL_ONLY_HINT")
        with self.connect() as db:
            catalog.persist(db,row)
        return row

    def many_same_scope(self):
        # The real writer retains unknown-but-nonempty settlement variants;
        # all have the exact same ticker/family/market/currency. No manual
        # injected malformed row is needed to reproduce the cardinality.
        with self.connect() as db:
            for i in range(128):
                row = catalog.normalize_complementary_record({
                    "ticker":PARENT[0],"instrument_type":PARENT[1],"market":PARENT[2],
                    "currency":PARENT[3],"settlement":f"TESTTERM{i:03d}",
                    "source":"IOL_COMPLEMENTARY"}, AT.isoformat(), "IOL_ONLY_HINT")
                catalog.persist(db,row)
            count = db.execute("SELECT count(*) FROM financial_instrument_catalog WHERE ticker=?",
                (PARENT[0],)).fetchone()[0]
            self.assertEqual(count,129)

    def reason(self):
        self.parent_rows.clear()
        return _iol_option_official_contract_reason(self.store,None,self.spec,AT)

    def test_real_writer_many_same_scope_proves_exact_and_transfers_one_row(self):
        self.many_same_scope()
        self.assertEqual(self.reason(),"")
        self.assertEqual(len(self.parent_rows),1)

    def test_conflicting_coordinate_after_same_scope_is_not_truncated(self):
        self.many_same_scope()
        self.seed((PARENT[0],"ZZZ_CONFLICT","BYMA","ARS","INMEDIATA"))
        self.assertEqual(self.reason(), HOLD)
        self.assertEqual(len(self.parent_rows),1)

    def test_stale_conflict_remains_veto(self):
        key=(PARENT[0],"CEDEARS","BYMA","ARS","INMEDIATA")
        self.seed(key)
        with self.connect() as db:
            db.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)",key)
        self.assertEqual(self.reason(),HOLD)

    def test_exact_stale_with_available_other_settlement_does_not_authorize(self):
        self.seed((*PARENT[:4],"A-24HS"))
        with self.connect() as db:
            db.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)",PARENT)
        self.assertEqual(self.reason(),HOLD)

    def test_missing_exact_with_available_other_settlement_does_not_authorize(self):
        self.seed((*PARENT[:4],"A-24HS"))
        with self.connect() as db:
            db.execute("DELETE FROM financial_instrument_catalog WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)",PARENT)
        self.assertEqual(self.reason(),HOLD)

    def test_known_currency_or_market_mismatch_veto(self):
        for key in ((PARENT[0],PARENT[1],"A3",PARENT[3],PARENT[4]),
                    (PARENT[0],PARENT[1],PARENT[2],"USD",PARENT[4])):
            with self.subTest(key=key):
                self.seed(key)
                self.assertEqual(self.reason(),HOLD)
                with self.connect() as db:
                    db.execute("DELETE FROM financial_instrument_catalog WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)",key)

    def test_observed_reference_conflict_not_a_veto(self):
        key=(PARENT[0],"CEDEARS","BYMA","ARS","INMEDIATA")
        self.seed(key)
        with self.connect() as db:
            db.execute("UPDATE financial_instrument_catalog SET status='OBSERVED_REFERENCE' WHERE (ticker,instrument_type,market,currency,settlement)=(?,?,?,?,?)",key)
        self.assertEqual(self.reason(),"")

    def test_unknown_currency_or_market_and_other_ticker_do_not_veto(self):
        self.seed((PARENT[0],"CEDEARS","UNKNOWN","ARS","INMEDIATA"))
        self.seed((PARENT[0],"CEDEARS","BYMA","UNKNOWN","INMEDIATA"))
        self.seed(("OTHER","CEDEARS","BYMA","ARS","INMEDIATA"))
        # Simulate stale incomplete historical publication; old filter
        # excluded rows with unknown currency/market even if marked STALE.
        with self.connect() as db:
            db.execute("UPDATE financial_instrument_catalog SET status='STALE' WHERE ticker=? AND (market='UNKNOWN' OR currency='UNKNOWN')",(PARENT[0],))
        self.assertEqual(self.reason(),"")

if __name__ == "__main__":
    unittest.main()

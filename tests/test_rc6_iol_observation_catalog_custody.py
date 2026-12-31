"""Catalog reads are bounded by unique output and deterministically closed."""
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import rc6_iol_observation_collect as runtime


class CatalogCustody(unittest.TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db=Path(self.tmp.name)/"observer.db"
        original=sqlite3.connect
        with original(self.db) as c:
            c.execute("CREATE TABLE financial_instrument_catalog(ticker,status,instrument_type)")
            c.execute("CREATE TABLE contract_evidence(ticker)")
            c.execute("CREATE TABLE candidate_universe(ticker,instrument_type)")
            c.executemany("INSERT INTO financial_instrument_catalog VALUES(?,?,?)", [
                ("AAA","AVAILABLE","ACCIONES"),(" aaa ","AVAILABLE","ACCIONES"),
                ("BBB","AVAILABLE","ETF"),("NO","DISABLED","ACCIONES"),("","AVAILABLE","FCI")])
            c.executemany("INSERT INTO contract_evidence VALUES(?)", [("Ccc",),("*",),("bbb",)])
            c.executemany("INSERT INTO candidate_universe VALUES(?,?)", [("ddd","FCI"),("AAA","ACCIONES"),("OUT","INVALID")])
        p=patch.object(runtime,"DEFAULT_DB",str(self.db))
        p.start()
        self.addCleanup(p.stop)

    def test_catalog_selection_parity_and_union(self):
        self.assertEqual(runtime._read_operational_catalog(),["AAA","BBB"])
        self.assertEqual(runtime._read_auditable_catalog(),["AAA","BBB","CCC","DDD"])

    def test_sql_error_closes_both_catalog_connections(self):
        original=sqlite3.connect
        for method in (runtime._read_operational_catalog,runtime._read_auditable_catalog):
            closed=[]
            class Connection(sqlite3.Connection):
                def execute(self,sql,*args):
                    if "financial_instrument_catalog" in sql:
                        raise sqlite3.OperationalError("fixture")
                    return super().execute(sql,*args)
                def close(self):
                    closed.append(True)
                    return super().close()
            with self.subTest(method=method.__name__), patch.object(runtime.sqlite3,"connect",side_effect=lambda *a,**k:original(*a,**k,factory=Connection)):
                self.assertIsNone(method())
                self.assertEqual(closed,[True])

if __name__=="__main__":
    unittest.main()

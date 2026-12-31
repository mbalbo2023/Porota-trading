"""Last-mile runtime PAPER must reuse sole-row zero proof in caller transaction."""
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from cg_paper_workspace import mark_new_database
from rc6_paper_runtime_safety import runtime_admission_context

CANONICAL = """CREATE TABLE observer_state(
 id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL,
 process_state TEXT NOT NULL, session_state TEXT NOT NULL,
 ppi_auth TEXT NOT NULL, heartbeat_at TEXT, last_market_data_at TEXT,
 real_orders_sent INTEGER NOT NULL DEFAULT 0,
 http_allowed INTEGER NOT NULL DEFAULT 0,
 http_blocked INTEGER NOT NULL DEFAULT 0,
 detail TEXT NOT NULL DEFAULT ''
)"""
# Deliberately invalid schema with no CHECK or affinity, not live DDL.
MALFORMED = "CREATE TABLE observer_state(id,mode,real_orders_sent)"
SAFE = (True, "")
UNSAFE = (True,"PAPER_RUNTIME_STATE_NOT_SAFE")


class ExactRuntimeLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.configured = Path(self.tmp.name)/"runtime.db"
        self.patcher = patch.dict(os.environ,{"PAPER_V17_DB_PATH":str(self.configured)})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.db=sqlite3.connect(self.configured)
        self.addCleanup(self.db.close)
        self.store=SimpleNamespace(path=self.configured)
        mark_new_database(self.db)
        self.db.commit()

    def set_rows(self, rows, *, ddl=MALFORMED):
        self.db.execute("DROP TABLE IF EXISTS observer_state")
        self.db.execute(ddl)
        self.db.executemany("INSERT INTO observer_state(id,mode,real_orders_sent) VALUES(?,?,?)",rows)
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")

    def check(self):
        return runtime_admission_context(self.store,connection=self.db)

    def test_valid_canonical_schema_and_exit_same_gate(self):
        self.db.execute(CANONICAL)
        self.db.execute("INSERT INTO observer_state(id,mode,process_state,session_state,ppi_auth,real_orders_sent) VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN','OK',0)")
        # The declared DDL itself rejects extra row; drift cases are synthetic.
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("INSERT INTO observer_state(id,mode,process_state,session_state,ppi_auth,real_orders_sent) VALUES(2,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN','OK',0)")
        self.db.commit()
        self.db.execute("BEGIN IMMEDIATE")
        before=self.db.total_changes
        self.assertEqual(self.check(),SAFE)
        self.assertEqual(self.check(),SAFE) # same predicate at valid runtime lifecycle write/exit
        self.assertIs(self.db.in_transaction,True)
        self.assertEqual(self.db.total_changes,before)

    def test_malformed_extra_row_conflicting_counter_holds(self):
        self.set_rows([(1,"PRODUCTION_PAPER",0),(2,"PRODUCTION_PAPER",7)])
        self.assertEqual(self.check(),UNSAFE)

    def test_malformed_extra_row_even_zero_holds(self):
        self.set_rows([(1,"PRODUCTION_PAPER",0),(2,"PRODUCTION_PAPER",0)])
        self.assertEqual(self.check(),UNSAFE)

    def test_bad_storage_class_id_holds(self):
        self.set_rows([(1.0,"PRODUCTION_PAPER",0)])
        self.assertEqual(self.check(),UNSAFE)

    def test_malformed_same_id_duplicate_already_holds(self):
        self.set_rows([(1,"PRODUCTION_PAPER",0),(1,"PRODUCTION_PAPER",0)])
        self.assertEqual(self.check(),UNSAFE)

    def test_nonzero_mode_and_typed_counter_hold(self):
        for row in [(1,"PRODUCTION_PAPER",1),(1,"SIMULATION",0),(1,"PRODUCTION_PAPER","0"),(1,"PRODUCTION_PAPER",0.0),(1,"PRODUCTION_PAPER",None),(2,"PRODUCTION_PAPER",0)]:
            with self.subTest(row=row):
                self.set_rows([row]); self.assertEqual(self.check(),UNSAFE); self.db.rollback()

    def test_empty_ledger_holds(self):
        self.set_rows([])
        self.assertEqual(self.check(),UNSAFE)

    def test_missing_table_remains_identity_unavailable(self):
        self.db.execute("BEGIN IMMEDIATE")
        self.assertEqual(self.check(),(True,"PAPER_RUNTIME_IDENTITY_UNAVAILABLE"))

    def test_valid_rows_but_untrusted_dataset_still_hold(self):
        self.set_rows([(1,"PRODUCTION_PAPER",0)])
        self.db.execute("UPDATE paper_workspace SET imported_legacy=1")
        self.assertEqual(self.check(),(True,"PAPER_RUNTIME_DATASET_UNTRUSTED"))

    def test_lock_required_and_only_path_probe_contract(self):
        self.assertEqual(self.check(),(True,"PAPER_RUNTIME_WRITE_LOCK_REQUIRED"))
        self.assertEqual(runtime_admission_context(self.store),SAFE)
        self.assertIs(self.db.in_transaction,False)

    def test_fixture_distinct_path_and_no_db_unchanged(self):
        fixture=Path(self.tmp.name)/"fixture.db"
        # No DB yet. Function must not bootstrap it, nor inspect runtime state.
        self.assertEqual(runtime_admission_context(SimpleNamespace(path=fixture)),(False,""))
        self.assertFalse(fixture.exists())
        with sqlite3.connect(fixture) as db:
            self.assertEqual(runtime_admission_context(SimpleNamespace(path=fixture),connection=db),(False,""))

    def test_symlink_never_fixture_bypass(self):
        alias=Path(self.tmp.name)/"alias.db";alias.symlink_to(self.configured)
        self.assertEqual(runtime_admission_context(SimpleNamespace(path=alias)),(True,"PAPER_RUNTIME_IDENTITY_UNAVAILABLE"))


if __name__=="__main__": unittest.main()

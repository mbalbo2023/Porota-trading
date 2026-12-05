"""Regression checks for a three-fill carry-in and for invalid or absent data."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from be_paper_engine import PaperStore
from bl_candle_engine import fingerprint
from rc6_paper_session_audit import session_spot_execution_evidence


class SessionAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "observer.db"
        store = PaperStore(str(self.path))
        store.init_db()
        self.pid = "PAPER-" + "d" * 32
        src = "PRODUCTION_PAPER"
        opening = "2026-12-03T14:00:00+00:00"
        first = "2026-12-04T15:00:00+00:00"
        last = "2026-12-04T16:00:00+00:00"
        identity = dict(symbol="TEST", family="ACCIONES", market="BYMA", currency="ARS", settlement="A-24HS")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,settlement,
                status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,exit_price,
                exit_cost,gross_pnl,net_pnl,close_reason,features_json,currency,market)
                VALUES(?,?,?,'TEST','ACCIONES','A-24HS','CLOSED','3','10','3','7','12',?,?,
                    '12','3','6','0','EOD_PAPER',?,'ARS','BYMA')""",
                (self.pid,src,"paper-momentum-test",opening,last,json.dumps({"sensitive_unused":"private-value"})))
            for i, (when,side,qty,fee,px) in enumerate(((opening,"BUY_SIMULATED","3","3","10"),
                                                         (first,"SELL_SIMULATED","1","1","12"),
                                                         (last,"SELL_SIMULATED","2","2","12")),1):
                db.execute("INSERT INTO paper_fills VALUES(?,?,?,?,?,?,?,?,?)",(i,self.pid,src,side,when,qty,px,fee,"0"))
                book = json.dumps({"bid":"12","ask":"13","bid_size":"50","ask_size":"80","private":"private-book"})
                db.execute("INSERT INTO paper_book_consumption VALUES(?,?,?,?,?,?)",
                    (i,fingerprint(identity),when,side,qty,book))
                if i>1:
                    db.execute("INSERT INTO paper_spot_sales VALUES(?,?,?,?,?,?,?,?,?)",
                        (i,self.pid,qty,str(2*int(qty)), "0",str(11*int(qty)),None,"TEST","EOD_PAPER"))

    def audit(self):
        return session_spot_execution_evidence(self.path,"2026-12-04",datetime(2026,12,5,6,tzinfo=timezone.utc))

    def test_reads_carry_partial_book_cost_no_ledger_write(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        before = hashlib.sha256(self.path.read_bytes()).hexdigest()
        data = self.audit()
        p = data["positions"][0]
        self.assertTrue(data["coverage_matches"],data["states"])
        self.assertTrue(p["reconciled"])
        self.assertEqual((p["quantity_start"],p["quantity_end"],p["net_pnl"]),("3","0","0"))
        self.assertEqual([k["id"] for k in p["fills"] if k["in_session"]],[2,3])
        self.assertEqual([k["assigned_entry_cost"] for k in p["fills"]],[None,"1","2"])
        self.assertTrue(all(k["book_link_verified"] for k in p["fills"]))
        self.assertIsNone(p["mfe_pct"])
        self.assertNotIn("private-", json.dumps(data))
        self.assertEqual(before,hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_only_new_evidence_resolves_ids_and_includes_ungated_decision(self):
        when = "2026-12-04T15:00:00Z"
        with closing(sqlite3.connect(self.path)) as db, db:
            for n, ticker in [(500,"TEST"),(501,"BBAR")]:
                key = "paper-momentum:"+ticker+":ACCIONES:A-24HS:ARS:BYMA:"+when
                db.execute("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (n,"PRODUCTION_PAPER","paper-momentum-v17",key,when,ticker,"BUY","0.8","Momentum positivo y friccion admisible","{}"))
                if n==500:
                    db.execute("""INSERT INTO trade_gate_evaluations
                        VALUES(1,?,?,?,'APPROVE','NOT_USED','APPROVE','OPENED_SIMULATED','OPENED_SIMULATED',?,'{}')""",
                        (when,key,ticker,self.pid))
        result = session_spot_execution_evidence(self.path,"2026-12-04",datetime(2026,12,5,6,tzinfo=timezone.utc),
                    decisions_only=True, decision_scope={"first":500,"last":501,"globally_complete":False})
        self.assertEqual([r["id"] for r in result["buy_attempts"]],[500,501])
        self.assertEqual(result["buy_attempts"][0]["identity"],["TEST","ACCIONES","BYMA","ARS","A-24HS"])
        self.assertIsNone(result["buy_attempts"][1]["gate_id"])
        self.assertFalse(result["attempt_scope"]["all_decisions_global"])
        self.assertNotIn("positions",result)
        self.assertNotIn("fills",result["admission_quotes"][0])

    def seed_exit_attempts(self):
        # A callback's timestamp may precede the writer's contemporaneous event
        # timestamp even though its event is committed later.
        due = "2026-12-04T15:58:00Z"
        part = "2026-12-04T15:59:30Z"
        final = "2026-12-04T16:00:00Z"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE paper_fills SET filled_at=? WHERE id=2", (part,))
            db.execute("""INSERT INTO paper_exit_intents VALUES(?,'CLOSED','EOD_PAPER',?,'',?,3)""",
                       (self.pid,due,final))
            def event(when, kind, detail, pid=None, source="PRODUCTION_PAPER"):
                db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                           (when,source,kind,pid or self.pid,detail))
            event(due,"PAPER_EXIT_STATE","EXIT_DUE; EOD_PAPER; secret-text")
            event("2026-12-04T15:58:00.050000Z","EXIT_PENDING_NO_LIQUIDITY","Sin profundidad para un lote de salida")
            event(due,"PAPER_EXIT_STATE","EXIT_PENDING_EXECUTION; EOD_PAPER; El ejecutor no confirmó un cierre")
            event(due,"PAPER_EXIT_STATE","EXIT_DUE; EOD_PAPER; ignore-shadow",source="SHADOW")
            event('2026-12-04T15:58:04Z',"EXIT_BOOK_ERROR","TEST: PRIVATE; reason=private-text")
            event('2026-12-04T15:58:05Z',"EXIT_PENDING_COST_CONTRACT","not-our-row",pid="PAPER-"+"e"*32)
            event('2026-12-04T15:59:29Z',"PAPER_EXIT_STATE","EXIT_DUE; EOD_PAPER; private")
            event(part,"PAPER_FILLED_SELL","raw-not-for-export")
            event('2026-12-04T15:59:59Z',"PAPER_EXIT_STATE","EXIT_DUE; EOD_PAPER; private")
            event(final,"PAPER_FILLED_SELL","raw-not-for-export")
            event('2026-12-04T16:00:01Z',"PAPER_EXIT_STATE","EXIT_PENDING_EXECUTION; EOD_PAPER; outside window")

    def test_eod_retries_reconcile_ids_and_hide_private_payloads(self):
        self.seed_exit_attempts()
        result = self.audit()["eod_exit_attempts"][self.pid]
        self.assertEqual(result["state"],"OBSERVED")
        self.assertEqual((result["stored_attempts"],result["no_fill_attempts"],result["fill_ids"]),(3,1,[2,3]))
        self.assertEqual([a["outcome"] for a in result["attempts"]],["NO_FILL","FILLED","FILLED"])
        self.assertEqual(result["attempts"][0]["writer_events"][0]["kind"],"DEPTH_BELOW_ONE_LOT")
        self.assertEqual(result["attempts"][0]["terminal_reason"],"CLOSE_NOT_CONFIRMED")
        self.assertEqual([e["kind"] for e in result["other_events"]],["EXIT_BOOK_ERROR"])
        self.assertNotIn("PRIVATE",json.dumps(result))
        self.assertNotIn("private",json.dumps(result))
        self.assertNotIn("raw-",json.dumps(result))
        followup=session_spot_execution_evidence(self.path,"2026-12-04",datetime(2026,12,5,6,tzinfo=timezone.utc),
                                                 decisions_only=True)
        self.assertEqual(followup["eod_exit_attempts"][self.pid],result)

    def test_eod_missing_records_or_index_do_not_become_complete_attempt_series(self):
        self.seed_exit_attempts()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM paper_events WHERE event_type='PAPER_EXIT_STATE' AND detail LIKE 'EXIT_PENDING_EXECUTION%'")
        result=self.audit()["eod_exit_attempts"][self.pid]
        self.assertEqual(result["state"],"NO_VERIFICADO")
        self.assertIn("ATTEMPT_WITHOUT_TERMINAL_EVENT",result["gaps"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP INDEX idx_shadow_event_type_at_jd")
        result=self.audit()["eod_exit_attempts"][self.pid]
        self.assertEqual(result["state"],"NO_VERIFICADO")
        self.assertEqual(result["reason"],"SQLITE_ERROR")

    def test_wrong_ledger_and_book_are_not_certified(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("UPDATE paper_positions SET net_pnl='99'")
            db.execute("UPDATE paper_book_consumption SET instrument_key='mismatch' WHERE fill_id=3")
        data = self.audit()
        self.assertFalse(data["coverage_matches"])
        p = data["positions"][0]
        self.assertFalse(p["reconciled"])
        self.assertFalse(p["fills"][-1]["book_link_verified"])
        self.assertNotIn("consumed_book",p["fills"][-1])

    def test_orphan_prevents_success(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO paper_fills VALUES(9,'PAPER-MISSING','PRODUCTION_PAPER','SELL_SIMULATED',
                '2026-12-04T19:00:00Z','1','9','0','0')""")
        data = self.audit()
        self.assertFalse(data["coverage_matches"])
        self.assertEqual((data["fill_denominator"]["orphan"],data["distinct_session_fill_ids"]),(1,2))

    def test_subsequent_activity_excluded(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""INSERT INTO paper_fills VALUES(9,'PAPER-MISSING','PRODUCTION_PAPER','SELL_SIMULATED',
                '2026-12-05T03:00:00Z','1','9','0','0')""")
        self.assertTrue(self.audit()["coverage_matches"])


if __name__ == "__main__":
    unittest.main()

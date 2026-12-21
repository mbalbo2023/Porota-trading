import ast, json, sqlite3, time as clock, re
from datetime import datetime, timezone, timedelta
from collections import Counter
from pathlib import Path
import unittest
from read_live_wheel_20261221 import OBSERVER

g=dict(globals())
helper=OBSERVER[OBSERVER.index("# Audit-only:"):OBSERVER.index('assert os.getenv("EXECUTION_MODE")')]
exec(compile(helper,"decision_helper","exec"),g)

LOW=datetime.fromisoformat("2026-12-21T00:00:00-03:00")
CUT=datetime.fromisoformat("2026-12-21T16:55:00-03:00")


class DecisionDb(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE paper_decisions(
              id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,
              strategy_version TEXT NOT NULL, decision_key TEXT NOT NULL UNIQUE,
              decided_at TEXT NOT NULL, symbol TEXT NOT NULL, action TEXT NOT NULL,
              score TEXT NOT NULL, reason TEXT NOT NULL, features_json TEXT NOT NULL);
        CREATE INDEX idx_paper_retrospective_intents ON paper_decisions(id)
              WHERE source='PRODUCTION_PAPER' AND action IN ('BUY','SELL');
        CREATE INDEX idx_decision_hold_session ON paper_decisions(julianday(decided_at))
              WHERE source='PRODUCTION_PAPER' AND action='HOLD';
        """)
        self.n=0
    def add(self, action="HOLD", at=CUT, symbol="SECRET_RAW_SYMBOL", family="ACCIONES",
            reason="SIGNAL_WARMUP", features="{}", key=None, source="PRODUCTION_PAPER"):
        self.n+=1
        if key is None:key=f"strategy:{symbol}:{family}:INMEDIATA:ARS:BYMA:{self.n}:{action}"
        self.db.execute("INSERT INTO paper_decisions VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                        (source,"fixture",key,at if isinstance(at,str) else at.isoformat(),symbol,action,"1",reason,features))

    def check(self, seconds=4):
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        self.db.execute("BEGIN")
        before=self.db.total_changes
        result=g["decision_day_audit"](self.db,LOW,CUT,clock.monotonic()+seconds)
        self.assertEqual(self.db.total_changes,before)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("PRAGMA query_only").fetchone(),(1,))
        return result

    def test_exact_index_scope_and_day_boundaries(self):
        for i in range(20000):
            self.add(at=LOW-timedelta(days=1,seconds=i),features='{"padding":"'+('x'*512)+'"}')
        for i in range(2000):
            self.add(action="BUY",at=LOW-timedelta(days=2,seconds=i))
        self.add(at=LOW)
        self.add(at=LOW-timedelta(microseconds=1))
        self.add(at=CUT)
        self.add(at=CUT+timedelta(microseconds=1))
        self.add(action="BUY",at=LOW, family="CEDEARS", reason="BASELINE_SCORE_THRESHOLD")
        self.add(action="SELL",at=CUT, key="FI_SELL:SECRET_REQUEST_ID",
                 features='{"family":"BONOS","fixed_income_market_sale":{"identity":["SECRET","BONOS","BYMA","ARS","A-24HS"]}}',
                 reason="EXIT_READER_UNAVAILABLE")
        self.add(action="HOLD",source="SHADOW")
        self.add(action="OTHER")
        old_plan=self.db.execute("""EXPLAIN QUERY PLAN SELECT decided_at,decision_key,action,reason FROM paper_decisions
                    WHERE source='PRODUCTION_PAPER' AND julianday(decided_at)>=julianday(?) AND julianday(decided_at)<=julianday(?) LIMIT 15001""",
                    (LOW.isoformat(),CUT.isoformat())).fetchall()
        self.assertIn("SCAN paper_decisions",old_plan[0][3])
        self.assertNotIn("USING INDEX",old_plan[0][3])
        result=self.check()
        self.assertEqual(result["status"],"OBSERVED",result)
        self.assertEqual(result["rows"],4)
        scopes=result["sections"]
        self.assertEqual([s["plan"] for s in scopes],["HOLD_INDEX_RANGE","INTENT_PARTIAL_INDEX_SCAN"])
        self.assertEqual(scopes[0]["out_of_exact_window"],2)
        counts={tuple(r["key"]):r["n"] for r in result["by_action"]}
        self.assertEqual(counts,{("ACCIONES","HOLD"):2,("CEDEARS","BUY"):1,("BONOS","SELL"):1})
        self.assertNotIn("SECRET",json.dumps(result))
        print("PLAN_OLD_TABLE_SCAN_NEW_HOLD_INDEX_INTENT_INDEX",result["vm_sampled"],"VM_STEPS",result["rows"],"EXACT_DAY_ROWS")

    def test_unknown_reason_family_not_leaked(self):
        self.add(key="FI_SELL:PRIVATEKEY",action="SELL",reason="SECRET_TEXT",
                 features='{"family":"BONOS","fixed_income_market_sale":{"identity":["SECRET","LETRAS"]}}')
        self.add(reason="SECRET_TOKEN",key="wrong-format")
        r=self.check()
        self.assertEqual(r["status"],"OBSERVED")
        self.assertEqual(sum(s["unclassified_families"] for s in r["sections"]),2)
        self.assertEqual(sum(s["unclassified_reasons"] for s in r["sections"]),2)
        self.assertNotIn("SECRET",json.dumps(r))
        self.assertNotIn("PRIVATEKEY",json.dumps(r))

    def test_budget_interrupt_is_not_complete(self):
        for i in range(3000):self.add(at=LOW-timedelta(days=1))
        for i in range(3000):self.add(action="BUY",at=LOW-timedelta(days=1))
        self.add()
        original=g["DECISION_VM_BUDGET"]
        try:
            g["DECISION_VM_BUDGET"]=4000
            r=self.check()
        finally:g["DECISION_VM_BUDGET"]=original
        self.assertEqual(r["status"],"NO_VERIFICADO")
        self.assertTrue(any(s["partial_reason"] in ("DECISION_SQLITE_INTERRUPT","DECISION_READ_BUDGET") for s in r["sections"]))

    def test_pagination_cap_never_falsely_complete(self):
        for i in range(5):self.add(at=CUT-timedelta(seconds=i))
        self.add(action="BUY")
        original=g["DECISION_CAP"]
        try:
            g["DECISION_CAP"]=3
            r=self.check()
        finally:g["DECISION_CAP"]=original
        self.assertEqual(r["rows"],3)
        self.assertEqual(r["status"],"NO_VERIFICADO")
        self.assertEqual(r["sections"][0]["partial_reason"],"DECISION_ROW_CAP")
        self.assertEqual(r["sections"][1]["partial_reason"],"DECISION_GLOBAL_ROW_CAP")

    def test_naive_clock_never_counted(self):
        self.add(at=CUT.astimezone(timezone.utc).replace(tzinfo=None).isoformat())
        r=self.check()
        self.assertEqual(r["status"],"NO_VERIFICADO")
        self.assertEqual(r["rows"],0)
        self.assertEqual(r["sections"][0]["unverified_clocks"],1)

    def test_index_absence_fails_typed(self):
        self.db.execute("DROP INDEX idx_decision_hold_session")
        self.add()
        r=self.check()
        self.assertEqual(r["status"],"NO_VERIFICADO")
        self.assertEqual(r["sections"][0]["partial_reason"],"DECISION_SQLITE_UNVERIFIED")
        self.assertEqual(r["sections"][1]["status"],"OBSERVED")


if __name__=="__main__":unittest.main()

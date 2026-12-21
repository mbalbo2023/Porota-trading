import hashlib
import json
import sqlite3
import unittest
from datetime import datetime, timezone
from reason_version_witness import (
    REASON_SOURCE,REASON_DIGEST,GATE_STATE,GATE_ID,GATE_AT,VERSION_QUERY,
    NATIVE,GATE,observed_reason_versions,same_key_reason_versions,summarize_versions,
    extend_visible_clock_mapping)
from same_row_decisions import same_rows

T="2026-12-21T18:44:00.123456+00:00"
T2="2026-12-21T18:44:00.654321+00:00"
NOW=datetime(2026,12,21,20,tzinfo=timezone.utc)


def digest(source,key,rowid,clock,reason):
    return hashlib.sha256(json.dumps(
        ["rc6.dashboard.decision-reason.v1",source,key,rowid,clock,reason],
        separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


def ui_fixture(source,dig,state,gateid=None,clock=None):
    fields=[(REASON_SOURCE,source),(REASON_DIGEST,dig),(GATE_STATE,state)]
    times=[]
    if gateid is not None:
        fields.extend([(GATE_ID,str(gateid)),(GATE_AT,"21/12/2026 15:44:00 ART")])
        times=[(GATE_AT,[clock])]
    return {"dialogs":[{"target":"row1","content":{"fields":fields,
                     "version_field_clocks":times}}]}


class VersionWitness(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY AUTOINCREMENT,decision_key TEXT UNIQUE,
            symbol TEXT,strategy_version TEXT,decided_at TEXT,action TEXT,source TEXT,reason TEXT);
        CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY AUTOINCREMENT,decision_key TEXT UNIQUE,
            symbol TEXT,evaluated_at TEXT,reason TEXT);
        """)
        self.db.execute("INSERT INTO paper_decisions VALUES(NULL,?,?,?,?,?,?,?)",
                        ("K","ABC","S1",T,"HOLD","TEST","Razón privada – signal"))
        self.db.commit()

    def gate(self,reason="CURRENT REASON",clock=T,symbol="ABC"):
        self.db.execute("INSERT OR REPLACE INTO trade_gate_evaluations VALUES(NULL,?,?,?,?)",
                        ("K",symbol,clock,reason))
        self.db.commit()
        return self.db.execute("SELECT id FROM trade_gate_evaluations WHERE decision_key='K'").fetchone()[0]

    def native_view(self):
        return ui_fixture(NATIVE,digest(NATIVE,"K",1,T,"Razón privada – signal"),"SIN_EVALUACION_DE_ENTRADA_AL_CORTE")

    def gate_view(self,gateid,clock=T,reason="CURRENT REASON"):
        return ui_fixture(GATE,digest(GATE,"K",gateid,clock,reason),"VERSION_AL_CORTE",gateid,clock)

    def witness(self,item):
        obs=observed_reason_versions(item,["row1"])
        self.db.execute("PRAGMA query_only=ON")
        self.db.execute("BEGIN")
        try:
            facts=same_rows(self.db,["K"],NOW)
            self.assertEqual(len(facts),1)
            per_row=same_key_reason_versions(self.db,["K"],obs)
            summary=summarize_versions(per_row,1)
            self.assertEqual(set(per_row[0]),{"ordinal","status"})
            serial=json.dumps(summary)
            self.assertNotIn("Razón privada",serial)
            self.assertNotIn("CURRENT REASON",serial)
            self.assertNotIn(T,serial)
            self.assertNotIn("digest",serial)
            return summary
        finally:
            self.db.rollback()
            self.db.execute("PRAGMA query_only=OFF")

    def test_native_hold_without_gate_exact_raw_prose(self):
        proof=self.witness(self.native_view())
        self.assertTrue(proof["complete"])
        self.assertEqual(proof["native_hold_matches"],1)

    def test_exact_gate(self):
        g=self.gate()
        proof=self.witness(self.gate_view(g))
        self.assertTrue(proof["complete"])
        self.assertEqual(proof["rows"][0]["status"],"MATCH_GATE_VERSION")

    def test_gate_replace_same_clock_is_drift_not_mismatch(self):
        g=self.gate()
        item=self.gate_view(g)
        self.gate("SECOND")
        proof=self.witness(item)
        self.assertFalse(proof["complete"])
        self.assertEqual(proof["version_drift"],1)
        self.assertEqual(proof["exact_mismatch"],0)

    def test_same_id_clock_reason_conflict_is_mismatch(self):
        g=self.gate()
        item=self.gate_view(g)
        self.db.execute("UPDATE trade_gate_evaluations SET reason='ALTERED'")
        self.db.commit()
        proof=self.witness(item)
        self.assertEqual(proof["exact_mismatch"],1)
        self.assertEqual(proof["version_drift"],0)

    def test_exact_microseconds_not_same_displayed_second(self):
        g=self.gate()
        item=self.gate_view(g)
        self.db.execute("UPDATE trade_gate_evaluations SET evaluated_at=?",(T2,))
        self.db.commit()
        proof=self.witness(item)
        self.assertEqual(proof["version_drift"],1)

    def test_native_match_gate_appeared_still_explicit_drift(self):
        item=self.native_view()
        self.gate()
        proof=self.witness(item)
        self.assertFalse(proof["complete"])
        self.assertEqual(proof["native_reason_matches_with_drift"],1)
        self.assertEqual(proof["exact_mismatch"],0)

    def test_forged_native_digest_is_exact_mismatch(self):
        item=self.native_view()
        item["dialogs"][0]["content"]["fields"][1]=(REASON_DIGEST,"a"*64)
        self.assertEqual(self.witness(item)["exact_mismatch"],1)

    def test_missing_exact_clock_not_comparable(self):
        g=self.gate()
        item=self.gate_view(g)
        item["dialogs"][0]["content"]["version_field_clocks"]=[]
        self.assertEqual(self.witness(item)["not_comparable"],1)

    def test_duplicate_digest_not_comparable(self):
        item=self.native_view()
        item["dialogs"][0]["content"]["fields"].append((REASON_DIGEST,"a"*64))
        self.assertEqual(self.witness(item)["not_comparable"],1)

    def test_join_symbol_conflict_not_false_match(self):
        g=self.gate(symbol="OTHER")
        self.assertEqual(self.witness(self.gate_view(g))["exact_mismatch"],1)

    def test_indexed_same_key_query_plan(self):
        plans=[row[3].upper() for row in self.db.execute("EXPLAIN QUERY PLAN "+VERSION_QUERY,("K",))]
        self.assertEqual(len(plans),2)
        self.assertTrue(all("SEARCH" in p and "INDEX" in p and "SCAN" not in p for p in plans))

    def test_only_visible_clock_mapping_added(self):
        anchor="        fields: collect('dt,th[data-label]', node => [node.innerText, node.nextElementSibling?.innerText || '']),"
        got=extend_visible_clock_mapping(anchor)
        self.assertIn("filter(visible).map(t=>t.dateTime)",got)
        self.assertIn("version_field_clocks",got)
        with self.assertRaises(ValueError): extend_visible_clock_mapping(got)

if __name__=="__main__":
    unittest.main()

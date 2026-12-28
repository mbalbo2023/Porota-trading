"""Off-host regressions: exact row versions, immutable first captures, no writes."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from rc6_trader_dashboard.components import definition_list
from rc6_trader_dashboard.paper_evidence import reason_version
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.view_common import decision_detail

T = "2026-12-21T18:44:00+00:00"


class DecisionReasonVersionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "paper.sqlite"
        with sqlite3.connect(self.db) as c:
            c.executescript("""
            CREATE TABLE paper_decisions (id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT, strategy_version TEXT, decision_key TEXT UNIQUE, decided_at TEXT,
                symbol TEXT, action TEXT, score TEXT, reason TEXT, features_json TEXT);
            CREATE TABLE trade_gate_evaluations (id INTEGER PRIMARY KEY AUTOINCREMENT,
                evaluated_at TEXT, decision_key TEXT UNIQUE, symbol TEXT,
                technical_gate TEXT, ai_gate TEXT, patrimonial_gate TEXT, final_result TEXT,
                reason TEXT, paper_id TEXT, detail_json TEXT);
            CREATE TABLE decision_evidence_snapshots (decision_key TEXT PRIMARY KEY,
                captured_at TEXT, schema_version TEXT, payload_sha256 TEXT, payload_json TEXT);
            """)
            c.execute("PRAGMA journal_mode=WAL")
        self.features = json.dumps({"asset_class":"ACC","market":"BYMA","currency":"ARS","settlement":"24hs"})

    def native(self, key="A", *, action="BUY", reason="NATIVE SIGNAL", source="PRODUCTION_PAPER"):
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT INTO paper_decisions VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                      (source,"TEST1",key,T,key,action,"0.4",reason,self.features))

    def gate(self, key="A", reason="FIRST_GATE", *, symbol=None):
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT OR REPLACE INTO trade_gate_evaluations VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
                      (T,key,symbol or key,"APPROVE","NOT_USED","BLOCKED","HOLD",reason,None,"{}"))

    def first(self, key="A", reason="FIRST_GATE", *, symbol=None,
              phase="NATIVE_DECISION", valid=True):
        data = {"decision_key":key, "schema":"rc6.decision-inputs.v1", "capture_phase":phase,
                "captured_at":T,"decision":{"symbol":symbol or key,"reason":reason},
                "quote_used":{"symbol":symbol or key,"asset_class":"ACC","market":"BYMA",
                              "currency":"ARS","settlement":"24hs","observed_at":T,"book_at":T}}
        raw = json.dumps(data,sort_keys=True,separators=(",",":"))
        digest = hashlib.sha256(raw.encode()).hexdigest() if valid else "0"*64
        with sqlite3.connect(self.db) as c:
            c.execute("INSERT OR IGNORE INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",
                      (key,T,data["schema"],digest,raw))
        return digest

    def view(self, key="A"):
        with Store(self.db) as s:
            page = Projection(s).decisions()
            self.assertEqual(page.state, "AVAILABLE")
            self.assertFalse(s.errors)
            row=next(r for r in page.rows if r["decision_key"] == key)
            return row, definition_list(row, decision_detail(row))

    def test_unknown_or_retired_source_never_blends_into_native_factual_decisions(self):
        self.native("native")
        self.gate("native")
        self.native("retired", source="SHADOW", reason="NOT_NATIVE")
        self.gate("retired", reason="NOT_NATIVE_GATE")
        self.native("unknown", source="TEST", reason="NOT_ATTESTED")
        self.native("legacy", source="LEGACY_IMPORT")
        with Store(self.db) as s:
            projection = Projection(s)
            rows = projection.decisions().rows
            self.assertEqual({r["decision_key"] for r in rows}, {"native", "legacy"})
            self.assertEqual({r["decision_key"] for r in projection.decisions(paper_only=True).rows}, {"native"})
            self.assertFalse(s.errors)

    def test_replace_same_clock_same_key_retains_pit_and_discloses_new_exact_version(self):
        self.native()
        self.gate()
        frozen = self.first()
        before, html1 = self.view()
        self.gate(reason="SECOND_GATE")
        after, html2 = self.view()
        self.assertEqual(before["reason"], "FIRST_GATE")
        self.assertEqual(after["reason"], "SECOND_GATE")
        self.assertEqual(after["native_reason"], "NATIVE SIGNAL")
        self.assertEqual(after["first_capture_reason"], "FIRST_GATE")
        self.assertEqual(after["first_capture_sha256"], frozen)
        self.assertEqual(before["gate_version_at"], after["gate_version_at"])
        self.assertNotEqual(before["gate_version_id"], after["gate_version_id"])
        self.assertNotEqual(before["reason_version"], after["reason_version"])
        self.assertEqual(after["reason_source"], "trade_gate_evaluations")
        self.assertEqual(after["gate_version_state"], "VERSION_AL_CORTE")
        self.assertEqual(after["reason_version"], reason_version(
            "trade_gate_evaluations", after["gates"], clock_field="evaluated_at"))
        for visible in ("SECOND_GATE","NATIVE SIGNAL","FIRST_GATE",after["reason_version"],
                        frozen,"VERSION_AL_CORTE","ID de versión de evaluación factual al corte"):
            self.assertIn(visible, html2)
        self.assertIn(before["reason_version"], html1)
        self.assertNotIn(before["reason_version"], html2)

    def test_hold_without_gate_has_exact_native_reason_not_fabricated_gate(self):
        self.native(action="HOLD",reason="EXIT_READER_UNAVAILABLE")
        self.first(reason="EXIT_READER_UNAVAILABLE")
        row, html = self.view()
        self.assertEqual(row["reason_source"], "paper_decisions")
        self.assertEqual(row["gate_version_state"], "SIN_EVALUACION_DE_ENTRADA_AL_CORTE")
        self.assertIsNone(row["gate_version_id"])
        self.assertIsNone(row["gate_reason_version"])
        self.assertEqual(row["first_capture_reason"], row["native_reason"])
        self.assertEqual(len(row["reason_version"]),64)
        self.assertIn(row["reason_version"],html)
        self.assertEqual(row["economics"], "NOT_EVALUATED")

    def test_buy_without_gate_is_not_claimed_verified(self):
        self.native()
        row, html = self.view()
        self.assertEqual(row["gate_version_state"],"SIN_RECIBO_DE_EVALUACION_AL_CORTE")
        self.assertEqual(row["reason_source"],"paper_decisions")
        self.assertEqual(row["result_display"],"BUY_CANDIDATE")
        self.assertIsNone(row["first_capture_reason"])
        self.assertIn(row["reason_version"],html)

    def test_conflicting_symbol_fails_closed_instead_of_blending_facts(self):
        self.native()
        self.gate(symbol="OTHER",reason="WRONG_GATE")
        row, html = self.view()
        self.assertEqual(row["gate_version_state"],"IDENTIDAD_DE_EVALUACION_EN_CONFLICTO")
        self.assertEqual(row["reason"],"NATIVE SIGNAL")
        self.assertEqual(row["result_display"],"BUY_CANDIDATE")
        self.assertNotIn("WRONG_GATE",html)
        self.assertIsNone(row["gate_version_id"])

    def test_missing_gate_schema_does_not_upgrade_hold_to_known_skipped_stage(self):
        self.native(action="HOLD")
        with sqlite3.connect(self.db) as c:
            c.execute("DROP TABLE trade_gate_evaluations")
        row,_ = self.view()
        self.assertEqual(row["gate_version_state"],"ESQUEMA_DE_EVALUACION_SIN_ACREDITAR")
        self.assertNotEqual(row["economics"],"NOT_EVALUATED")

    def test_invalid_receipt_or_wrong_symbol_or_wrong_phase_not_claimed_verified(self):
        for key,kwargs in [("A",{"valid":False}),("B",{"symbol":"OTHER"}),
                           ("C",{"phase":"ATOMIC_PAPER_ADMISSION"})]:
            self.native(key)
            self.first(key, **kwargs)
            row,_ = self.view(key)
            self.assertIsNone(row["first_capture_reason"])
            self.assertIsNone(row["first_capture_at"])
            self.assertIsNone(row["first_capture_sha256"])
            self.assertEqual(len(row["reason_version"]),64)

    def test_digest_detects_reason_change_even_if_table_id_clock_repeated(self):
        source = dict(decision_key="X",id=1,evaluated_at=T,reason="same clock")
        one = reason_version("trade_gate_evaluations", source, clock_field="evaluated_at")
        source["reason"]="changed"
        two = reason_version("trade_gate_evaluations", source, clock_field="evaluated_at")
        self.assertNotEqual(one,two)
        source["evaluated_at"]="NOT_CLOCK"
        self.assertIsNone(reason_version("trade_gate_evaluations", source, clock_field="evaluated_at"))

    def test_writer_between_decision_and_gate_select_cannot_change_rendered_version(self):
        self.native()
        self.gate()
        self.first()
        prior,_ = self.view()
        triggered = []
        def writer(sql):
            if ('FROM "trade_gate_evaluations" WHERE "decision_key"' in sql and not triggered):
                self.gate(reason="MUTATED_AFTER_READ_CUT")
                triggered.append(True)
        with Store(self.db,trace=writer) as s:
            current=Projection(s).decisions().rows[0]
            self.assertFalse(s.errors)
        self.assertTrue(triggered)
        self.assertEqual(current["reason_version"],prior["reason_version"])
        self.assertEqual(current["reason"],"FIRST_GATE")
        later,_=self.view()
        self.assertEqual(later["reason"],"MUTATED_AFTER_READ_CUT")
        self.assertNotEqual(later["reason_version"],current["reason_version"])
        self.assertEqual(later["first_capture_sha256"],current["first_capture_sha256"])

    def test_gate_version_matches_an_independent_sql_digest(self):
        self.native()
        self.gate(reason="Motivo – observación")
        row,_ = self.view()
        with sqlite3.connect(self.db) as c:
            key,row_id,at,reason=c.execute(
                "SELECT decision_key,id,evaluated_at,reason FROM trade_gate_evaluations WHERE decision_key=?",
                ("A",)).fetchone()
        canonical = json.dumps(["rc6.dashboard.decision-reason.v1",
                                "trade_gate_evaluations",key,row_id,at,reason],
                               separators=(",",":"),ensure_ascii=False)
        self.assertEqual(row["reason_version"],hashlib.sha256(canonical.encode("utf-8")).hexdigest())
        self.assertEqual(row["gate_version_id"],row_id)

    def test_reason_hash_is_of_raw_source_not_localized_visible_text(self):
        self.native(action="HOLD", reason="DATASET_NOT_PUBLISHED")
        row, html = self.view()
        self.assertIn("La fuente no publicó el conjunto de datos requerido.",html)
        with sqlite3.connect(self.db) as c:
            c.row_factory=sqlite3.Row
            source=dict(c.execute("SELECT * FROM paper_decisions").fetchone())
        self.assertEqual(row["reason_version"],reason_version("paper_decisions",source,clock_field="decided_at"))
        self.assertIn(row["reason_version"],html)

if __name__ == "__main__":
    unittest.main()

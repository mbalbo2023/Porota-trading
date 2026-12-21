import hashlib,json,sqlite3,unittest
from retrospective_mode_witness import read_modes,load_targets,REPORT_PATH,RELEASE,POSITION_FIELDS
from pathlib import Path
T="2026-12-14T12:00:00+00:00"
CAP="2026-12-14T12:00:01+00:00"
CLOSE="2026-12-14T14:00:00+00:00"
CUT="2026-12-21T18:39:51.996052+00:00"
class WitnessTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
        INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,source TEXT,strategy_version TEXT,
          symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,status TEXT,opened_at TEXT,closed_at TEXT);
        CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY AUTOINCREMENT,decision_key TEXT UNIQUE,
          evaluated_at TEXT,technical_gate TEXT,ai_gate TEXT,patrimonial_gate TEXT,final_result TEXT,
          paper_id TEXT,symbol TEXT,detail_json TEXT);
        CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,
          schema_version TEXT,payload_sha256 TEXT,payload_json TEXT);
        """)
        self.target=dict(paper_id="PRIVATE-ID",source="PRODUCTION_PAPER",strategy_version="V",
                         symbol="PRIVATE-SYMBOL",asset_class="ACCIONES",market="BYMA",currency="ARS",
                         settlement="A-24HS",status="CLOSED",opened_at=T,closed_at=CLOSE,
                         gate=dict(id=1,decision_key="PRIVATE-KEY",evaluated_at=T,technical_gate="APPROVE",
                                  ai_gate="NOT_USED",patrimonial_gate="APPROVE",final_result="OPENED_SIMULATED"),
                         atomic_key="PAPER_ADMISSION:PRIVATE-KEY",captured_at=CAP,admission_at=T,report_cut=CUT)
        self.db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        tuple(self.target[k] for k in POSITION_FIELDS))
        self.db.commit()
    def gate(self,mode="SHADOW",passed=False):
        detail={"economics":{"passed":passed}}
        if mode is not None:detail["economics_mode"]=mode
        g=self.target["gate"]
        self.db.execute("INSERT OR REPLACE INTO trade_gate_evaluations VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                        (g["decision_key"],g["evaluated_at"],g["technical_gate"],g["ai_gate"],g["patrimonial_gate"],
                         g["final_result"],self.target["paper_id"],self.target["symbol"],json.dumps(detail)))
        self.db.commit()
    def atomic(self,mode="SHADOW",passed=False,*,wrong_symbol=False,corrupt=False):
        t=self.target
        inputs={"economics":{"passed":passed}}
        if mode is not None:inputs["economics_mode"]=mode
        body=dict(schema="rc6.decision-inputs.v1",capture_phase="ATOMIC_PAPER_ADMISSION",
                  decision_key=t["atomic_key"],native_decision_key=t["gate"]["decision_key"],
                  decision={"paper_id":t["paper_id"],"final_result":"OPENED_SIMULATED"},
                  runtime={"source":"PRODUCTION_PAPER","execution_mode":"PRODUCTION_PAPER_SIMULATED","real_money_authorized":False},
                  captured_at=CAP,admission_at=T,entry_fill_recorded_at=CAP,
                  quote_used={k:t[k] for k in ("symbol","asset_class","market","currency","settlement")},
                  inputs_used=inputs)
        if wrong_symbol:body["quote_used"]["symbol"]="OTHER"
        raw=json.dumps(body,sort_keys=True,separators=(",",":"))
        h=hashlib.sha256(raw.encode()).hexdigest()
        t["atomic_sha"]=h
        self.db.execute("INSERT OR REPLACE INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",
                        (t["atomic_key"],CAP,"rc6.decision-inputs.v1",h if not corrupt else "0"*64,raw))
        self.db.commit()
    def run_witness(self):
        self.target.setdefault("atomic_sha","0"*64)
        self.db.execute("PRAGMA query_only=ON");self.db.execute("BEGIN")
        try:
            got=read_modes(self.db,[self.target])
            self.assertEqual(got["scope_count"],1)
            self.assertNotIn("PRIVATE",json.dumps(got))
            return got
        finally:
            self.db.rollback();self.db.execute("PRAGMA query_only=OFF")
    def test_shadow_is_observation_not_binding_violation(self):
        self.gate();self.atomic()
        got=self.run_witness()
        self.assertEqual(got["mode_counts"],{"SHADOW":1})
        self.assertEqual(got["classifications"],{"SHADOW_FAILURE_OBSERVATIONAL":1})
        self.assertEqual(got["mode_evidence_counts"],{"ATOMIC_AND_EXACT_GATE":1})
    def test_binding_is_review_not_shadow_inference(self):
        self.gate("BINDING");self.atomic("BINDING")
        self.assertEqual(self.run_witness()["classifications"],{"BINDING_FAILURE_ADMITTED_REVIEW":1})
    def test_gate_replaced_preserves_atomic_original_mode(self):
        self.gate();self.atomic();self.gate("BINDING")
        got=self.run_witness()
        self.assertEqual(got["gate_version_counts"],{"GATE_VERSION_DRIFT":1})
        self.assertEqual(got["mode_counts"],{"SHADOW":1})
        self.assertEqual(got["mode_evidence_counts"],{"ATOMIC_ONLY":1})
    def test_disagreement_same_gate_version_fails_closed(self):
        self.gate("BINDING");self.atomic("SHADOW")
        self.assertEqual(self.run_witness()["classifications"],{"RECEIPT_CONFLICT":1})
    def test_no_recorded_mode_no_default(self):
        self.gate(None);self.atomic(None)
        self.assertEqual(self.run_witness()["mode_counts"],{"NO_VERIFICADO":1})
    def test_exact_gate_only_is_separate(self):
        self.gate("SHADOW");self.atomic(None)
        self.assertEqual(self.run_witness()["mode_evidence_counts"],{"EXACT_RETAINED_GATE_ONLY":1})
    def test_atomic_digest_mismatch_not_overwritten_by_gate(self):
        self.gate("SHADOW");self.atomic("SHADOW",corrupt=True)
        self.assertEqual(self.run_witness()["classifications"],{"RECEIPT_CONFLICT":1})
    def test_atomic_identity_conflict_is_not_mode_proof(self):
        self.gate("SHADOW");self.atomic("SHADOW",wrong_symbol=True)
        self.assertEqual(self.run_witness()["mode_counts"],{"NO_VERIFICADO":1})
    def test_atomic_outcome_conflict(self):
        self.gate("SHADOW");self.atomic("SHADOW",passed=True)
        self.assertEqual(self.run_witness()["classifications"],{"RECEIPT_CONFLICT":1})
    def test_query_only_guard(self):
        self.gate();self.atomic()
        with self.assertRaises(ValueError):read_modes(self.db,[self.target])
    def test_paper_zero_guard(self):
        self.gate();self.atomic()
        self.db.execute("UPDATE observer_state SET real_orders_sent=1");self.db.commit()
        with self.assertRaises(ValueError):self.run_witness()
    def test_exact_zip_target_selection(self):
        path=Path("/tmp/rc6-master-309/runtime311.zip")
        if not path.is_file():self.skipTest("exact source artifact not retained")
        targets=load_targets(path)
        self.assertEqual(len(targets),9)
        self.assertEqual(sum(t["asset_class"]=="ACCIONES" for t in targets),5)

if __name__=="__main__":unittest.main()

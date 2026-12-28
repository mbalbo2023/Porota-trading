import json
import hashlib
import sqlite3
from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from rc6_paper_retrospective import _entry, _economics_context, _atomic_entry
from rc6_trader_dashboard.paper_evidence import _economics_terms
from rc6_trader_dashboard.view_common import DECISIONS,decision_detail
from rc6_trader_dashboard.components import definition_list

def gate(mode,passed=False):
    detail={"economics":{"passed":passed}}
    if mode is not None:detail["economics_mode"]=mode
    return dict(id=1,decision_key="TEST_ONLY",evaluated_at="2026-12-14T12:00:00+00:00",
                technical_gate="APPROVE",ai_gate="NOT_USED",patrimonial_gate="APPROVE",
                final_result="OPENED_SIMULATED",detail_json=json.dumps(detail))

class ContextTests(unittest.TestCase):
    def entry(self,mode,atomic_mode,*,atomic_pass=False):
        atomic=dict(state="RECORDED_ATOMIC_ADMISSION",atomic_economics_mode=atomic_mode,
                    atomic_economics_passed=atomic_pass)
        with patch("rc6_paper_retrospective._atomic_entry",return_value=atomic):
            return _entry(None,{"paper_id":"TEST_ID","asset_class":"ACCIONES"},{},{"TEST_ID":[gate(mode)]},None,None)

    def test_same_boolean_two_modes_different_effect_without_rewriting_raw_result(self):
        shadow=self.entry("SHADOW","SHADOW")
        binding=self.entry("BINDING","BINDING")
        self.assertEqual(shadow["economic_correctness"],"RECORDED_GATE_FAILED")
        self.assertEqual(binding["economic_correctness"],"RECORDED_GATE_FAILED")
        self.assertEqual(shadow["economic_admission_effect"],"REPORT_ONLY_FAILURE_RECORDED")
        self.assertEqual(binding["economic_admission_effect"],"BINDING_FAILURE_ADMISSION_REVIEW")
        self.assertEqual(shadow["gate_receipts"][0]["economics_mode"],"SHADOW")
        self.assertEqual(shadow["edge_state"],"NO_VERIFICADO")

    def test_unknown_mode_not_defaulted(self):
        missing=self.entry(None,None)
        self.assertEqual(missing["recorded_economics_mode"],"NO_VERIFICADO")
        self.assertEqual(missing["economic_admission_effect"],"NO_VERIFICADO")

    def test_mismatched_modes_or_outcome_conflict(self):
        self.assertEqual(self.entry("BINDING","SHADOW")["economic_admission_effect"],"ECONOMIC_RECEIPT_CONFLICT")
        self.assertEqual(self.entry("SHADOW","SHADOW",atomic_pass=True)["economic_admission_effect"],"ECONOMIC_RECEIPT_CONFLICT")

    def test_original_mode_only_when_single_gate(self):
        result=self.entry(None,"SHADOW")
        self.assertEqual(result["economics_mode_source"],"ATOMIC_ADMISSION")
        result=_economics_context([gate(None),gate(None)],{"atomic_economics_mode":"SHADOW"},{False},True)
        self.assertEqual(result["recorded_economics_mode"],"NO_VERIFICADO")

    def test_gate_only_evidence_explicit(self):
        got=self.entry("SHADOW",None)
        self.assertEqual(got["economics_mode_source"],"RETAINED_GATE")

    def test_ui_raw_same_visible_mode_distinct_and_binding_badge(self):
        out=[]
        for mode in ("SHADOW","BINDING",None):
            row={"action":"BUY","economics":"NO_VERIFICADO","final":"OPENED_SIMULATED"}
            g={"economics":{"passed":False}}
            if mode:g["economics_mode"]=mode
            _economics_terms(row,g)
            self.assertEqual(row["economics"],"FAIL")
            html=definition_list(row,DECISIONS)
            detail=definition_list(row,decision_detail(row))
            out.append((html,detail))
        self.assertIn("FAIL · SHADOW",out[0][0])
        self.assertIn("no veto de admisión",out[0][1])
        self.assertIn("FAIL · BINDING",out[1][0])
        self.assertIn("badge-blocked",out[1][0])
        self.assertIn("FAIL · modo sin acreditar",out[2][0])
        self.assertIn("no acredita si el filtro era vinculante",out[2][1])

    def test_atomic_mode_requires_real_receipt_integrity_and_identity(self):
        t="2026-12-14T12:00:00+00:00"
        cap="2026-12-14T12:00:01+00:00"
        pos=dict(paper_id="TEST_ID",symbol="TEST",asset_class="ACCIONES",market="BYMA",
                 currency="ARS",settlement="A-24HS",opened_at=t)
        key="PAPER_ADMISSION:TEST_KEY"
        body=dict(schema="rc6.decision-inputs.v1",capture_phase="ATOMIC_PAPER_ADMISSION",
                  decision_key=key,native_decision_key="TEST_KEY",captured_at=cap,admission_at=t,
                  entry_fill_recorded_at=cap,decision={"paper_id":"TEST_ID","final_result":"OPENED_SIMULATED"},
                  quote_used={k:pos[k] for k in ("symbol","asset_class","market","currency","settlement")},
                  runtime={"execution_mode":"PRODUCTION_PAPER_SIMULATED","real_money_authorized":False},
                  inputs_used={"economics_mode":"SHADOW","economics":{"passed":False}})
        raw=json.dumps(body,separators=(",",":")); digest=hashlib.sha256(raw.encode()).hexdigest()
        with sqlite3.connect(":memory:") as db:
            db.execute("CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,payload_json TEXT,payload_sha256 TEXT)")
            db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",(key,cap,raw,digest))
            reader=SimpleNamespace(tables={"decision_evidence_snapshots"},conn=db,body_bytes=0)
            features={"financial_admission_snapshot_key":key,"financial_admission_snapshot_sha256":digest,
                      "native_decision_key":"TEST_KEY"}
            result=_atomic_entry(reader,pos,features,None,datetime.fromisoformat(cap))
            self.assertEqual(result["state"],"RECORDED_ATOMIC_ADMISSION")
            self.assertEqual(result["atomic_economics_mode"],"SHADOW")
            self.assertFalse(result["atomic_economics_passed"])
            features["financial_admission_snapshot_sha256"]="0"*64
            invalid=_atomic_entry(reader,pos,features,None,datetime.fromisoformat(cap))
            self.assertNotIn("atomic_economics_mode",invalid)

    def test_no_economics_evaluated_preserves_state(self):
        row={"action":"HOLD","economics":"NOT_EVALUATED","final":"HOLD"}
        _economics_terms(row,{})
        self.assertEqual(row["economics_display"],"NOT_EVALUATED")
if __name__=="__main__":unittest.main()


def test_gate_payload_decoded_once_even_when_economics_conflict_checks_all_rows():
    from rc6_paper_retrospective import _object
    rows = [gate("SHADOW") for _ in range(9)] + [gate("BINDING")]
    with patch("rc6_paper_retrospective._atomic_entry", return_value={}), \
         patch("rc6_paper_retrospective._object", wraps=_object) as decode:
        result = _entry(None, {"paper_id": "SYNTH", "asset_class": "ACCIONES"}, {},
                        {"SYNTH": rows}, None, None)
    assert decode.call_count == len(rows)
    assert result["gate_receipts_truncated"] is True
    assert result["economic_admission_effect"] == "ECONOMIC_RECEIPT_CONFLICT"


def test_current_report_only_and_historical_tokens_are_not_merged_as_receipts():
    for mode in ("SHADOW", "REPORT_ONLY"):
        result = _economics_context([gate(mode)], {"atomic_economics_mode": mode}, {False}, True)
        assert result["recorded_economics_mode"] == mode
        assert result["economic_admission_effect"] == "REPORT_ONLY_FAILURE_RECORDED"
    conflict = _economics_context([gate("SHADOW")], {"atomic_economics_mode": "REPORT_ONLY"}, {False}, True)
    assert conflict["economic_admission_effect"] == "ECONOMIC_RECEIPT_CONFLICT"

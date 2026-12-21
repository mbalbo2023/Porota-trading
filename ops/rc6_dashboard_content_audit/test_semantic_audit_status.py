"""Synthetic regression using the actual #311 post-GO ten-row scope."""
from semantic_audit_status import source_reason, signal_scope, reason_row_scope
import unittest

class TestAuditStatus(unittest.TestCase):
    def test_closed_only_guard_is_explicit_gap(self):
        source={"status":"NO_VERIFICADO", "reason":"OUTSIDE_WHEEL_ONLY"}
        comparison={"matched":False,"rows_observed":10,"rows_expected":0}
        self.assertEqual(signal_scope(source, comparison), {
            "source_reason":"OUTSIDE_WHEEL_ONLY", "comparison_state":"NO_VERIFICADO",
            "comparison_scope":"SOURCE_WITNESS_UNAVAILABLE", "economic_edge_validated":False})
        self.assertIs(comparison["matched"],False)
    def test_unknown_raw_exception_never_persisted(self):
        for value in [None, "VALUE=private", "secret arbitrary exception", "ValueError", [], {}]:
            self.assertEqual(source_reason({"status":"NO_VERIFICADO","reason":value}),"SOURCE_REASON_UNAVAILABLE")
    def test_known_transport_and_validation_failures(self):
        for value in ("SOURCE_TRANSPORT_FAILED", "SOURCE_RESPONSE_TOO_LARGE", "COHORT_RATE_CONTRADICTION", "COLD_FIELD_UNAVAILABLE"):
            self.assertEqual(source_reason({"status":"NO_VERIFICADO","reason":value}),value)
    def test_observed_data_wrong_vs_unknown_differ(self):
        d=signal_scope({"status":"OBSERVED"},{"matched":False}); self.assertEqual(d["comparison_scope"],"OBSERVED_SOURCE_PARITY_NOT_ESTABLISHED")
        self.assertEqual(d["source_reason"],None)
        d=signal_scope({"status":"OBSERVED"},{"matched":True}); self.assertEqual(d["comparison_state"],"VALIDADO_RUNTIME")
        self.assertFalse(d["economic_edge_validated"])
    def test_six_matches_four_missing_row_versions(self):
        proof={"rows_compared":10,"rows_expected":10,"checks":{"row_count":True, **{f"row_{i}_reason": True for i in (1,3,4,5,7,8)}}}
        result=reason_row_scope(proof)
        self.assertEqual(result["reason_rows_postrender_matched"],6)
        self.assertEqual(result["reason_rows_not_comparable"],4)
        self.assertEqual(result["reason_rows_postrender_different"],0)
        self.assertEqual([r["row"] for r in result["reason_row_scope"] if r["observation"]=="NOT_COMPARABLE"],[2,6,9,10])
        self.assertTrue(all(r["reason_version_at_render"]=="NO_VERIFICADO" for r in result["reason_row_scope"]))
    def test_reason_mutation_is_not_incorrect_decision_verdict(self):
        result=reason_row_scope({"rows_compared":1,"rows_expected":1,"checks":{"row_count":True,"row_1_reason":False}})
        self.assertEqual(result["reason_row_scope"][0]["observation"],"DIFFERENT_POST_RENDER")
        self.assertEqual(result["reason_scope_state"],"NO_VERIFICADO")
    def test_bad_denominator_does_not_pass(self):
        for n,e in [(0,0),(9,10),(11,11),(True,1)]:
            result=reason_row_scope({"rows_compared":n,"rows_expected":e,"checks":{"row_count":True}})
            self.assertEqual(result["reason_row_scope"],[])
            self.assertEqual(result["reason_scope_state"],"NO_VERIFICADO")

if __name__=="__main__": unittest.main()

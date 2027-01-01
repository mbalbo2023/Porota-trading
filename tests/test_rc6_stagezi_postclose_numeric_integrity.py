"""Numeric integrity of actual snapshot→postclose review and atomic JSON output.
Read-only synthetic data, no provider calls or host writes.
"""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import os
import unittest

import rc6_snapshot as snap
import rc6_postclose_review as review

NOW=datetime.fromisoformat("2026-09-18T18:00:00-03:00")
CURRENT=datetime.fromisoformat("2026-12-28T18:00:00-03:00")


def row(amount,currency="ARS",symbol="MOCK",now=NOW):
    return {"symbol":symbol,"currency":currency,"opened_at":now.replace(hour=10).isoformat(),
            "closed_at":now.replace(hour=15).isoformat(),"net_pnl":amount,"close_reason":"EOD_PAPER"}


def payload(*rows):
    return {"state":{"mode":"PRODUCTION_PAPER","real_orders_sent":0},
            "closed":list(rows),"decisions":[{"action":"OBSERVE"}]}


def baseline_snapshot():
    return snap.build_snapshot("postclose",NOW,payload(row("10.25")))


class PostcloseNumericIntegrity(unittest.TestCase):
    def test_invalid_closed_pnl_cannot_be_partial_total_or_verified(self):
        for bad in ("NaN","Infinity","-Infinity",True,"1e9999","1e-9999","garbage",None):
            with self.subTest(bad=bad):
                data=payload(row("10.25"),row(bad,symbol="BROKEN"),row("2.50","USD_MEP",symbol="USD"))
                copy=deepcopy(data)
                output=snap.build_snapshot("postclose",NOW,data)
                self.assertEqual(output["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIn("CLOSED_OPERATION_PNL_UNVERIFIED",output["urgent_alerts"])
                self.assertEqual(output["metrics"]["net_pnl_by_currency"],{"ARS":None,"USD_MEP":2.5})
                self.assertIsNone(output["metrics"]["net_pnl_ars"])
                self.assertEqual(output["metrics"]["closed_operations"],3)
                self.assertIsNone(output["metrics"]["win_rate_pct"])
                self.assertIsNone(output["metrics"]["winners"])
                self.assertIsNone(output["metrics"]["losers"])
                self.assertIsNone(output["metrics"]["breakeven"])
                self.assertIsNone(output["operations"][1]["net_pnl"])
                self.assertEqual(data,copy)
                result=review.build_review(output,NOW)
                self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIsNone(result["metrics"]["net_pnl_ars"])
                json.dumps(output,allow_nan=False);json.dumps(result,allow_nan=False)

    def test_currency_sum_overflow_never_writes_infinity(self):
        result=snap.build_snapshot("postclose",NOW,payload(row("1e308"),row("1e308"),row("2.5","USD_MEP")))
        self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
        self.assertIn("CLOSED_PNL_AGGREGATE_UNVERIFIED",result["urgent_alerts"])
        self.assertEqual(result["metrics"]["net_pnl_by_currency"],{"ARS":None,"USD_MEP":2.5})
        self.assertEqual(result["metrics"]["winners"],3)
        self.assertEqual(result["metrics"]["win_rate_pct"],100.0)
        json.dumps(result,allow_nan=False)

    def test_zero_is_not_unknown_and_currency_separation_is_unchanged(self):
        built=snap.build_snapshot("postclose",NOW,payload(row("0"),row("-2.5"),row("9","USD_MEP")))
        self.assertEqual(built["status"],"VERIFIED")
        self.assertEqual(built["metrics"]["net_pnl_by_currency"],{"ARS":-2.5,"USD_MEP":9.0})
        self.assertEqual(built["metrics"]["winners"],1)
        self.assertEqual(built["metrics"]["losers"],1)
        self.assertEqual(built["metrics"]["breakeven"],1)
        result=review.build_review(built,NOW)
        self.assertEqual(result["status"],"VERIFIED")
        self.assertEqual(result["metrics"]["net_pnl_ars"],-2.5)
        empty=snap.build_snapshot("postclose",NOW,payload())
        self.assertEqual(empty["metrics"]["net_pnl_ars"],0.0)
        self.assertIsNone(empty["metrics"]["win_rate_pct"])
        self.assertEqual(review.build_review(empty,NOW)["status"],"VERIFIED")

    def test_explicit_count_zero_is_not_overwritten_and_invalid_counts_hold(self):
        empty=snap.build_snapshot("postclose",NOW,payload())
        empty["metrics"]["decisions_observed"]=0
        empty["decision_count"]=4
        self.assertEqual(review.build_review(empty,NOW)["metrics"]["decisions_observed"],0)
        for bad in (False,True,"0",0.0,-1,1.2,None,0):
            with self.subTest(count=bad):
                value=baseline_snapshot();value["metrics"]["closed_operations"]=bad
                result=review.build_review(value,NOW)
                self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIn("POSTCLOSE_METRICS_UNVERIFIED",result["findings"])
                self.assertIsNone(result["metrics"]["closed_operations"])
        for bad in (True,"2",1.5,-1,None):
            with self.subTest(decisions=bad):
                value=baseline_snapshot();value["metrics"]["decisions_observed"]=bad
                result=review.build_review(value,NOW)
                self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIsNone(result["metrics"]["decisions_observed"])

    def test_direct_review_does_not_certify_malformed_metrics_or_operation_values(self):
        for field,bad in (("net_pnl_ars","NaN"),("net_pnl_ars",True),
                          ("net_pnl_ars","1e-9999"),("net_pnl_ars",None),
                          ("win_rate_pct","Infinity"),("win_rate_pct",-1),("win_rate_pct",101),
                          ("win_rate_pct",True),("win_rate_pct",None)):
            with self.subTest(field=field,bad=bad):
                value=baseline_snapshot();value["metrics"][field]=bad
                result=review.build_review(value,NOW)
                self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIsNone(result["metrics"][field])
                self.assertIn("POSTCLOSE_METRICS_UNVERIFIED",result["findings"])
                json.dumps(result,allow_nan=False)
        value=baseline_snapshot();value["operations"][0]["net_pnl_ars"]=float("nan")
        result=review.build_review(value,NOW)
        self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
        self.assertIsNone(result["operations"][0]["net_pnl_ars"])
        self.assertIsNone(result["metrics"]["net_pnl_ars"])
        self.assertIsNone(result["metrics"]["win_rate_pct"])
        json.dumps(result,allow_nan=False)
        value=baseline_snapshot();value["operations"][0]["net_pnl_ars"]="10.25"
        result=review.build_review(value,NOW)
        self.assertEqual(result["status"],"VERIFIED")
        self.assertEqual(result["operations"][0]["net_pnl_ars"],"10.25")

    def test_unknown_currency_cannot_be_reported_as_measured_zero_or_partial_sum(self):
        for currency,amount in ((None,"7"),("NO_VERIFICADO","7"),("EUR","7"),("NO_VERIFICADO","NaN")):
            with self.subTest(currency=currency,amount=amount):
                data=payload(row("10.25"),row(amount,currency,symbol="UNKNOWN"))
                snapshot=snap.build_snapshot("postclose",NOW,data)
                self.assertEqual(snapshot["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIn("CLOSED_OPERATION_CURRENCY_MISSING",snapshot["urgent_alerts"])
                self.assertIsNone(snapshot["metrics"]["net_pnl_ars"])
                self.assertIsNone(snapshot["metrics"]["net_pnl_by_currency"]["ARS"])
                self.assertIsNone(snapshot["metrics"]["net_pnl_by_currency"]["NO_VERIFICADO"])
                self.assertEqual(snapshot["operations"][1]["currency"],"NO_VERIFICADO")
                result=review.build_review(snapshot,NOW)
                self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
                self.assertIsNone(result["metrics"]["net_pnl_ars"])
        single=snap.build_snapshot("postclose",NOW,payload(row("7",None)))
        self.assertIsNone(single["metrics"]["net_pnl_ars"])

    def test_non_ars_overflow_and_corrupt_aggregate_hold_review_without_hiding_ars(self):
        data=payload(row("10.25"),row("1e308","USD_MEP"),row("1e308","USD_MEP"))
        snapshot=snap.build_snapshot("postclose",NOW,data)
        self.assertEqual(snapshot["status"],"INSUFFICIENT_EVIDENCE")
        self.assertIn("CLOSED_PNL_AGGREGATE_UNVERIFIED",snapshot["urgent_alerts"])
        self.assertEqual(snapshot["metrics"]["net_pnl_ars"],10.25)
        self.assertIsNone(snapshot["metrics"]["net_pnl_by_currency"]["USD_MEP"])
        result=review.build_review(snapshot,NOW)
        self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
        self.assertEqual(result["metrics"]["net_pnl_ars"],10.25)
        # A corrupted external snapshot cannot bypass this guard by omitting alerts.
        forged=baseline_snapshot()
        forged["metrics"]["net_pnl_by_currency"]["USD_MEP"]="Infinity"
        result=review.build_review(forged,NOW)
        self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
        self.assertIn("POSTCLOSE_METRICS_UNVERIFIED",result["findings"])
        self.assertEqual(result["metrics"]["net_pnl_ars"],10.25)
        self.assertFalse(result["real_orders_authorized"])

    def test_atomic_json_guard_preserves_previous_verified_bytes(self):
        for writer in (snap.write_snapshot,review.write_review):
            with self.subTest(writer=writer.__name__), TemporaryDirectory() as directory:
                path=Path(directory)/"latest.json"
                writer({"status":"VERIFIED","value":1},path)
                original=path.read_bytes()
                with self.assertRaises(ValueError):
                    writer({"status":"VERIFIED","detail":{"bad":float("inf")}},path)
                self.assertEqual(path.read_bytes(),original)
                self.assertEqual(list(path.parent.iterdir()),[path])

    def test_current_iol_pending_is_not_used_to_mask_invalid_numeric_evidence(self):
        with patch.dict(os.environ,{"POROTA_RC6_MARKET_PROVIDER":"IOL_REST"}):
            good=snap.build_snapshot("postclose",CURRENT,payload(row("1",now=CURRENT)))
            self.assertEqual(good["status"],"PROVISIONAL_POSTCLOSE_SOURCE_PENDING")
            bad=snap.build_snapshot("postclose",CURRENT,payload(row("NaN",now=CURRENT)))
            self.assertEqual(bad["status"],"INSUFFICIENT_EVIDENCE")
            self.assertEqual(bad["postclose_eod_source"]["state"],"PROVISIONAL_POSTCLOSE_SOURCE_PENDING")
            result=review.build_review(bad,CURRENT)
            self.assertEqual(result["status"],"INSUFFICIENT_EVIDENCE")
            self.assertEqual(result["postclose_eod_source"]["state"],"PROVISIONAL_POSTCLOSE_SOURCE_PENDING")
            self.assertFalse(result["real_orders_authorized"])

if __name__=="__main__":
    unittest.main(verbosity=2)

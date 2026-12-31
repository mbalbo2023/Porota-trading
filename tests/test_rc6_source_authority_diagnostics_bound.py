"""Unavailable observations cannot poison or grow the field diagnostic."""
from datetime import datetime, timedelta, timezone
from unittest import TestCase
import json
import weakref

from rc6_source_authority_contract import resolve_field

AT = datetime(2026, 12, 31, 12, tzinfo=timezone.utc)


def row(value, received, *, native=None, source="PPI", path="same"):
    return {"source": source, "source_path": path, "value": value,
            "source_at": native if native is not None else received,
            "received_at": received, "valid": True}


class SourceAuthorityBound(TestCase):
    def test_nonfinite_latest_invalidates_older_path_without_crashing(self):
        for bad in (float("nan"), float("inf"), {"nested":float("-inf")}):
            with self.subTest(bad=repr(bad)):
                result = resolve_field([
                    row(12, AT - timedelta(seconds=5)),
                    row(bad, AT - timedelta(seconds=1)),
                ], as_of=AT)
                self.assertEqual(result["status"], "NO_VERIFICADO")
                self.assertIsNone(result["value"])
                self.assertFalse(result["entry_authority"])
                self.assertEqual(result["candidates"][0]["rejection_reason"], "SOURCE_VALUE_INVALID")
                json.dumps(result, allow_nan=False)

    def test_future_nonfinite_stays_unavailable_and_serializable(self):
        result = resolve_field([row(12, AT - timedelta(seconds=4)),
                               row(float("nan"), AT + timedelta(seconds=1))], as_of=AT)
        self.assertEqual(result["value"], 12)
        self.assertEqual(result["candidates"][1]["rejection_reason"], "NOT_AVAILABLE_AT_CUTOFF")
        json.dumps(result, allow_nan=False)

    def test_future_evidence_retention_bounded_without_losing_counts_or_order(self):
        class Value:
            def __init__(self, i):
                self.i = i
            def __str__(self):
                return str(self.i)
        refs = []
        maximum_live = 0
        def values():
            nonlocal maximum_live
            for i in range(1000):
                value = Value(i)
                refs.append(weakref.ref(value))
                maximum_live = max(maximum_live, sum(ref() is not None for ref in refs))
                yield row(value, AT + timedelta(seconds=1), path=str(i))
        result = resolve_field(values(), as_of=AT)
        self.assertEqual(result["candidate_count"], 1000)
        self.assertEqual(result["input_count"], 1000)
        self.assertTrue(result["evidence_truncated"])
        self.assertEqual([r["source_path"] for r in result["candidates"]], [str(i) for i in range(16)])
        self.assertLessEqual(maximum_live, 19)

    def test_unrepresentable_numeric_comparison_is_not_a_resolver_crash(self):
        large = 10**400
        result = resolve_field([row(large, AT, source="PPI"),
                               row(large + 1, AT, source="IOL")], as_of=AT)
        self.assertEqual(result["source"], "PPI")
        self.assertEqual(result["value"], large)
        self.assertTrue(result["review_required"])
        self.assertFalse(result["entry_authority"])

    def test_invalid_tolerance_rejected_before_any_fast_path(self):
        for tolerance in (-1e-6, float("nan"), float("inf"), float("-inf")):
            for values in ((1,1),(1,2),(10**400,10**400)):
                with self.subTest(tolerance=tolerance,values=tuple(map(str,values))):
                    with self.assertRaisesRegex(ValueError,"INVALID_TOLERANCE_FRACTION"):
                        resolve_field([row(values[0],AT,source="PPI"),row(values[1],AT,source="IOL")],
                                      as_of=AT,tolerance_fraction=tolerance)

    def test_equal_exact_huge_integers_still_agree(self):
        value = 10**400
        result = resolve_field([row(value,AT,source="PPI"),row(value,AT,source="IOL")],
                               as_of=AT,tolerance_fraction=0)
        self.assertEqual(result["value"],value)
        self.assertFalse(result["review_required"])
        self.assertFalse(result["entry_authority"])

    def test_current_consumer_keeps_fixed_two_percent_conflict_review(self):
        from rc6_source_consolidation import consolidate_observation
        def quote(value):
            return {"family":"ACCIONES","ticker":"GGAL","market":"BYMA",
                    "currency":"ARS","settlement":"A-24HS","last":value,
                    "source_at":"2026-10-29T15:00:00+00:00",
                    "received_at":"2026-10-29T15:00:01+00:00"}
        for complement,review,primary_value in ((101,False,100.0),(70,True,None)):
            with self.subTest(complement=complement):
                result=consolidate_observation([quote(100)],[quote(complement)],as_of="2026-10-29T15:00:02+00:00")
                item=result["rows"][0]
                self.assertEqual(item["field_provenance"]["last"]["review_required"],review)
                self.assertEqual(item["validated_effective_fields"]["last"]["value"],primary_value)
                self.assertEqual(item["selection_eligible"],not review)
                self.assertFalse(item["entry_authority"])

import unittest
import json
from rc6_dynamic_universe.sources import source_observations
from rc6_dynamic_universe.common import digest

AT="2026-10-02T14:31:00+00:00"
def observation(**kwargs):
    row={"symbol":"NEW","family":"ACCIONES","market":"BYMA","currency":"ARS","term":"T1",
         "timestamp":"2026-10-02T14:30:40+00:00","captured_at":"2026-10-02T14:30:45+00:00",
         "last":100,"price_unit":"PER_SHARE","volume":1000,"volume_unit":"SHARES"}|kwargs
    return source_observations({"records":[row]},source="BYMA",as_of=AT)["observations"][0]

class SpreadFiniteTest(unittest.TestCase):
    def test_overflow_derived_spread_only(self):
        for bid,ask in [(1e-308,1e308),(1,1e308),(5e-324,1)]:
            with self.subTest(bid=bid,ask=ask):
                row=observation(price_unit=None,volume_unit=None,bid=bid,ask=ask)
                self.assertNotIn("spread_bps",row["fields"])
                self.assertFalse(row["useful"])
                self.assertEqual(row["reason"],"NUMERIC_FIELDS_OR_UNITS_UNVERIFIED")
                self.assertEqual(len(digest(row)),64)
    def test_other_valid_fields_preserved(self):
        row=observation(bid=1e-308,ask=1e308)
        self.assertEqual(row["fields"],{"price":100,"volume":1000})
        self.assertTrue(row["useful"])
        self.assertEqual(len(digest(row)),64)
    def test_normal_spread_identical(self):
        row=observation(price_unit=None,volume_unit=None,bid=99,ask=101)
        self.assertAlmostEqual(row["fields"]["spread_bps"],202.020202)
        self.assertTrue(row["useful"])
    def test_supplied_spread_remains_authority(self):
        row=observation(price_unit=None,volume_unit=None,bid=1e-308,ask=1e308,spread_bps=12.0)
        self.assertEqual(row["fields"],{"spread_bps":12.0})
        self.assertTrue(row["useful"])
    def test_overflow_reaches_anomaly_fingerprint_without_poisoning_report(self):
        from rc6_dynamic_universe.tradeability import anomaly_events
        row=observation(price_unit=None,volume_unit=None,bid=1e-308,ask=1e308)
        # Identical source-field normalization used by live.plan_observations.
        normalized=dict(zip(("ticker","instrument_type","market","currency","settlement"),row["identity"]))
        normalized.update(row["fields"])
        normalized.update(observed_at=row["source_at"],published_at=row["received_at"],
                          session="2026-10-02",source=row["source"],usable=row["useful"],
                          minute_of_session=30)
        report=anomaly_events([], [normalized], as_of=AT)
        self.assertEqual(len(report["inputs_hash"]),64)
        self.assertEqual(report["events"][0]["rejection_reason_codes"],["INSUFFICIENT_USEFUL_OBSERVATIONS"])
        self.assertFalse(report["events"][0]["promotion_candidate"])
        self.assertFalse(report["events"][0]["entry_authority"])

if __name__=="__main__":
    unittest.main()

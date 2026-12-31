"""Market-day causality: after 21 ART UTC crosses into tomorrow."""
import unittest
from rc6_dynamic_universe.tradeability import rank_tradeability, freeze_preopen, anomaly_events


ASSET = {"ticker":"A", "instrument_type":"ACCIONES", "family":"ACCIONES", "market":"BYMA",
         "currency":"ARS", "settlement":"A-24HS"}
# 5 Oct 21:20 ART = 6 Oct 00:20 UTC, before the next market session.
CUT = "2026-10-06T00:20:00+00:00"
FUTURE_QUOTE = {**ASSET, "session":"2026-10-06", "observed_at":"2026-10-06T00:10:00+00:00",
                "published_at":"2026-10-06T00:10:01+00:00", "usable":True,
                "source":"PPI_CURRENT_BOOK", "spread_bps":10, "depth_units":20, "depth_unit":"SHARES"}


class ArtSessionCutTests(unittest.TestCase):
    def test_next_market_day_is_not_audited_prior_session(self):
        with self.assertRaisesRegex(ValueError, 'AUDITED_SESSION_AFTER_CUTOFF'):
            rank_tradeability([ASSET], [], [], cutoff=CUT, sessions=['2026-10-05','2026-10-06'])

    def test_next_market_day_quote_label_is_rejected_by_rank_and_anomaly(self):
        report = rank_tradeability([ASSET], [], [FUTURE_QUOTE], cutoff=CUT, sessions=['2026-10-05'])
        self.assertEqual(report['rejected_future_count'], 1)
        self.assertEqual(report['rows'][0]['provenance']['observation_rows'], 0)
        events = anomaly_events([], [FUTURE_QUOTE], as_of=CUT)
        self.assertEqual(events['rejected_future_count'], 1)
        self.assertEqual(events['events'], [])

    def test_previous_market_day_may_be_frozen_after_utc_midnight_cut(self):
        report = rank_tradeability([ASSET], [], [], cutoff=CUT, sessions=['2026-10-05'])
        result = freeze_preopen(report, frozen_at='2026-10-06T13:15:00+00:00',
                                session_open='2026-10-06T13:30:00+00:00', capacity_fingerprint='cap')
        self.assertEqual(result.payload['sessions'], ['2026-10-05'])
        self.assertEqual(result.payload['mode'], 'OBSERVE_ONLY')
        self.assertEqual(result.payload['real_orders_sent'], 0)


if __name__ == '__main__':
    unittest.main()

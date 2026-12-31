"""IOL observation binds *all* ordered REST receipt clocks before returning PAPER quotes."""
from datetime import datetime, timedelta, timezone
import unittest

from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import IOLMarketReader
from rc6_iol_market_gateway import IOLGatewayMarketReader
from rc6_iol_trade_stream import TRADE_EVIDENCE, last_trade

IDENTITY = ("GGAL", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
START = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)

def at(second):
    return START + timedelta(seconds=second)

def observation(*, asset=0, quote=1, depth=2, decision=3, exit_only=False, gateway=True):
    venue = dict(symbol="GGAL", market="BCBA", currency="ARS")
    _, evidence = last_trade({"type": "T", "code": 200,
                              "msg": {"S": "GGAL", "M": "BCBA", "T": "T0",
                                      "D": at(0).isoformat(), "P": 100, "X": 10}}, at(0))
    evidence.update(identity=list(IDENTITY), gateway_generation="a" * 64,
                    quote_received_at=at(quote).isoformat())
    values = {
        "asset": ({**venue, "type": "ACCIONES"}, at(asset)),
        "quote": ({**venue, "settlement_term": "T0", "prices": {"current": 100},
                   "volume": {"shares": 10}, TRADE_EVIDENCE: evidence}, at(quote)),
        "depth": ({**venue, "settlement_term": "T0", "last_updated": at(0).isoformat(),
                   "size_unit": "SHARES", "bids": [{"price": 99, "size": 10}],
                   "asks": [{"price": 101, "size": 10}]}, at(depth)),
    }
    if gateway:
        class PinnedFixtureClient:
            # Authentic transport receipts are verified by the upstream client;
            # simulate that boundary raising no identity or hash error.
            def market_read(self, endpoint, identity, **kwargs):
                if identity != IDENTITY:
                    raise AssertionError("unexpected identity")
                return values[endpoint]
        reader = IOLGatewayMarketReader(PinnedFixtureClient(), clock=lambda: at(decision),
                                        consumer="exit_reader" if exit_only else "scanner")
    else:
        reader = IOLMarketReader(None, capture=lambda endpoint, identity: values[endpoint],
                                 trade_clock=lambda payload: at(0),
                                 clock=lambda: at(decision))
    return reader.observe(IDENTITY, exit_only=exit_only)

class MarketCaptureChronology(unittest.TestCase):
    def test_gateway_current_receipt_cannot_follow_depth(self):
        with self.assertRaisesRegex(IOLRestError, "IOL_MARKET_CLOCK_UNVERIFIED"):
            observation(quote=4, depth=2, decision=3)

    def test_gateway_current_receipt_cannot_precede_asset(self):
        with self.assertRaisesRegex(IOLRestError, "IOL_MARKET_CLOCK_UNVERIFIED"):
            observation(asset=2, quote=1, depth=3, decision=4)

    def test_exit_book_cannot_precede_asset(self):
        with self.assertRaisesRegex(IOLRestError, "IOL_MARKET_CLOCK_UNVERIFIED"):
            observation(asset=4, depth=2, decision=3, exit_only=True)

    def test_direct_current_receipt_cannot_follow_depth(self):
        with self.assertRaisesRegex(IOLRestError, "IOL_MARKET_CLOCK_UNVERIFIED"):
            observation(quote=4, depth=2, decision=3, gateway=False)

    def test_ordered_and_equal_clocks_preserve_valid_reads(self):
        for gateway in (True, False):
            for exit_only in (True, False):
                for clocks in ((0,1,2,3),(0,0,0,0),(-60,1,2,3)):
                    asset, quote, depth, decision = clocks
                    with self.subTest(gateway=gateway, exit_only=exit_only, clocks=clocks):
                        result = observation(asset=asset, quote=quote, depth=depth,
                                             decision=decision, exit_only=exit_only, gateway=gateway)
                        self.assertEqual(result.quote.observed_at, at(depth).isoformat())
                        self.assertEqual(result.quote.last_kind, "REFERENCE" if exit_only else "TRADE")

    def test_future_book_relative_to_decision_remains_rejected(self):
        with self.assertRaisesRegex(IOLRestError, "RECEIPT_STALE_OR_FUTURE"):
            observation(asset=0, quote=1, depth=4, decision=3)

if __name__ == "__main__":
    unittest.main()

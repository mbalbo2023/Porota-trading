"""Local RED/GREEN for IOL exact book selection; no broker or network access."""
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import unittest
from unittest.mock import patch

import rc6_iol_market_data as market
from iol_rest_readonly_rc6 import IOLRestError

NOW = datetime(2026, 12, 30, 15, 0, 0, tzinfo=timezone.utc)
NATIVE = "2026-12-30T14:59:57+00:00"
IDENTITY = ("MOCK", "ACCIONES", "BYMA", "ARS", "A-24HS")


def payloads(n=8):
    base = dict(symbol=IDENTITY[0], market="BCBA", currency="ARS", settlement_term="T1")
    trade = dict(identity=list(IDENTITY), price="100", shares="500", trade_at=NATIVE,
                 received_at=NATIVE, gateway_generation="a" * 64, quote_received_at=NOW.isoformat())
    # Best level last on each side. Worst labels must never affect best.
    bids = [dict(price=str(Decimal(99) - Decimal(n-1-i)/Decimal(n)),
                 size=str(i+1), size_unit="UNITS" if i != n-1 else "SHARES") for i in range(n)]
    asks = [dict(price=str(Decimal(101) + Decimal(n-1-i)/Decimal(n)),
                 size=str(i+2), sizeUnit="UNITS" if i != n-1 else "SHARES") for i in range(n)]
    return {"asset": dict(base, type="ACCIONES", units_per_lot=1),
            "quote": {**base, "prices": {"current": "100"}, "volume": {"shares": "500"},
                      market.TRADE_EVIDENCE: trade},
            "depth": dict(base, bids=bids, asks=asks, last_updated=NATIVE)}


def observe(module, values, calls=None, *, exit_only=False):
    def capture(endpoint, identity):
        if calls is not None:
            calls.append((endpoint, identity))
        return values[endpoint], NOW
    reader = module.IOLMarketReader(None, clock=lambda: NOW,
                                    gateway_evidence=True, capture=capture)
    return reader.observe(IDENTITY, exit_only=exit_only)


class DepthSelection(unittest.TestCase):
    def test_observe_validates_every_numeric_once_preserves_projection_and_input(self):
        n = 80
        values = payloads(n)
        original = deepcopy(values)
        calls = []
        with patch.object(market, "_positive", wraps=market._positive) as parsed:
            result = observe(market, values, calls)
        self.assertEqual(parsed.call_count, 4*n+1,
                         "best-level numeric fields parsed again for size unit")
        self.assertEqual(calls, [(name, IDENTITY) for name in ("asset", "quote", "depth")])
        self.assertEqual(values, original)
        q = result.quote
        self.assertEqual((q.bid, q.ask, q.bid_size, q.ask_size),
                         (Decimal(99), Decimal(101), Decimal(n), Decimal(n+1)))
        native = q.iol_trade_evidence
        self.assertEqual(native["depth_basis"]["unit"], "SHARES")
        self.assertEqual(native["depth_trace"]["labels"], "-SS")
        self.assertEqual(native["depth_basis"]["digest"], result.book.data_sha256)
        row = dict(book_at=q.book_at, observed_at=q.observed_at, bid=q.bid, ask=q.ask,
                   bid_size=q.bid_size, ask_size=q.ask_size)
        self.assertIsNone(market.depth_trace_error(native, IDENTITY, row))
        row["bid_size"] = q.bid_size+1
        self.assertEqual(market.depth_trace_error(native, IDENTITY, row), "IOL_DEPTH_PROJECTION_MISMATCH")

    def test_preserves_best_only_unit_outcomes(self):
        for envelope, left, right, reason, labels in (
                (None, None, None, "IOL_UNIT_MISSING", "---"),
                (None, "SHARES", None, "IOL_UNIT_ONE_SIDE", "-S-"),
                ("SHARES", "SHARES", "UNITS", "IOL_UNIT_CONFLICT", "SSU"),
                ("private-native", None, None, "IOL_UNIT_UNSUPPORTED", "X--"),
                (None, "UNITS", "UNITS", None, "-UU"),
                ("SHARES", None, None, None, "S--")):
            with self.subTest(labels=labels):
                values = payloads()
                depth = values["depth"]
                for row, field, value in ((depth, "size_unit", envelope),
                                          (depth["bids"][-1], "size_unit", left),
                                          (depth["asks"][-1], "sizeUnit", right)):
                    if value is None:
                        row.pop(field, None)
                    else:
                        row[field] = value
                e = observe(market, values).quote.iol_trade_evidence
                self.assertEqual(e["depth_trace"]["labels"], labels)
                self.assertEqual(e.get("depth_unit_reason"), reason)
                if not reason:
                    self.assertEqual(e["depth_basis"]["unit"], "SHARES" if envelope else "UNITS")
                else:
                    self.assertNotIn("depth_basis", e)
                self.assertNotIn("private-native", str(e))

    def test_duplicate_nonbest_accepted_and_best_ambiguous_on_either_side(self):
        for bid in (True, False):
            worst, best = (90, 99) if bid else (110, 101)
            with self.subTest(bid=bid):
                rows = [dict(price=worst,size=10), dict(price=worst,size=20), dict(price=best,size=30)]
                self.assertEqual(market._best_level(rows, bid=bid), (Decimal(best), Decimal(30)))
                with self.assertRaisesRegex(IOLRestError, "^IOL_BOOK_BEST_LEVEL_AMBIGUOUS$"):
                    market._best_level(rows+[dict(price=best,size=40)], bid=bid)

    def test_error_precedence_and_bad_worse_level_fail_closed(self):
        for bid in (True, False):
            worst,best = (90,99) if bid else (110,101)
            pair=[dict(price=best,size=10), dict(price=best,size=20)]
            for rows, reason in (
                (pair+[dict(price=worst,size=False)], "IOL_MARKET_NUMERIC_UNVERIFIED"),
                (pair+[dict(price=worst,size=False), "row"], "IOL_BOOK_TWO_SIDED_UNVERIFIED"),
                ([dict(price=best,size=10),dict(price=worst,size=0)], "IOL_MARKET_NUMERIC_UNVERIFIED"),
                ([], "IOL_BOOK_TWO_SIDED_UNVERIFIED")):
                with self.subTest(bid=bid, reason=reason):
                    with self.assertRaisesRegex(IOLRestError, "^"+reason+"$"):
                        market._best_level(rows,bid=bid)

    def test_exit_only_uses_only_book_and_asset_not_trade_evidence(self):
        values=payloads()
        calls=[]
        result=observe(market, values, calls, exit_only=True)
        self.assertEqual([p[0] for p in calls],["asset","depth"])
        self.assertIsNone(result.current)
        self.assertIsNone(result.quote.iol_trade_evidence)
        self.assertEqual(result.quote.opening_block_reason,"IOL_EXIT_OBSERVATION_ONLY")


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""The authenticated T/REST quote proof must not be altered by binary float."""
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from rc6_iol_trade_stream import last_trade, matched_trade


class _Reply(BytesIO):
    status = 200


class _LocalOpener:
    def __init__(self, raw):
        self.raw = raw
        self.requests = 0

    def open(self, request, *, timeout):
        assert request.get_method() == "GET"
        self.requests += 1
        return _Reply(self.raw)


def _rest(tmp_path, raw):
    opener = _LocalOpener(raw)
    client = IOLRestReadOnly(Path(tmp_path), opener=opener, clock=lambda: 0)
    client.active = {"access_token": "fixture-only-token", "renew_at": 60}
    return client, opener


def _quote_wire(*, price, shares, other="0"):
    return (
        '{"data":{"symbol":"GGAL","market":"BCBA","settlement_term":"T1",'
        '"prices":{"current":' + price + ',"open":' + other + '},'
        '"volume":{"shares":' + shares + '},"currency":"ARS"},"error":null}'
    ).encode()


class QuoteWirePrecisionTest(unittest.TestCase):
    def test_lossy_match_fields_are_rejected_before_gateway_receipt(self):
        for price, shares in (
            ("1.0000000000000001", "10"),
            ("1", "10.0000000000000001"),
            ("1e-999", "10"),
            ("1", "1e999"),
        ):
            with self.subTest(price=price, shares=shares), TemporaryDirectory() as tmp_path:
                client, opener = _rest(tmp_path, _quote_wire(price=price, shares=shares))
                with self.assertRaisesRegex(IOLRestError, "IOL_REST_QUOTE_MATCH_NUMBER_UNVERIFIED"):
                    client.read_market_data("quote", "GGAL", "BCBA", "T1")
                self.assertEqual(opener.requests, 1)

    def test_valid_native_match_values_and_types_are_unchanged(self):
        for price, shares, expected_price, expected_shares in (
            ("12.34000", "10e0", 12.34, 10.0),
            ("12", "9007199254740993", 12, 9007199254740993),
            ('"12.3400000000000001"', "10", "12.3400000000000001", 10),
        ):
            with self.subTest(price=price, shares=shares), TemporaryDirectory() as tmp_path:
                client, opener = _rest(tmp_path, _quote_wire(
                    price=price, shares=shares, other="1.0000000000000001"))
                body = client.read_market_data("quote", "GGAL", "BCBA", "T1")
                self.assertIs(type(body["prices"]["current"]), type(expected_price))
                self.assertIs(type(body["volume"]["shares"]), type(expected_shares))
                self.assertEqual(body["prices"]["current"], expected_price)
                self.assertEqual(body["volume"]["shares"], expected_shares)
                # No loss check for unrelated informational fields of the quote.
                self.assertEqual(body["prices"]["open"], 1.0)
                received = datetime(2026, 12, 21, 15, 0, tzinfo=timezone.utc)
                _, trade = last_trade({"type": "T", "code": 200,
                                      "msg": {"S": "GGAL", "M": "BCBA", "T": "T1",
                                              "D": received.isoformat(), "P": expected_price,
                                              "X": expected_shares}}, received)
                self.assertEqual(matched_trade(trade, body, received), received.isoformat())
                self.assertEqual(opener.requests, 1)

    def test_depth_wire_is_not_subject_to_quote_matching_guard(self):
        with TemporaryDirectory() as tmp_path:
            client, opener = _rest(tmp_path, _quote_wire(price="1.0000000000000001", shares="10"))
            body = client.read_market_data("depth", "GGAL", "BCBA", "T1")
            self.assertEqual(body["prices"]["current"], 1.0)
            self.assertEqual(opener.requests, 1)


if __name__ == "__main__":
    unittest.main()

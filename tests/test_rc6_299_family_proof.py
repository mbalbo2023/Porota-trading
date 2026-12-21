"""MERV lots, S26F7 identity and repo evidence, with no broker or account access."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from iol_rest_readonly_rc6 import IOLRestError, IOLRestReadOnly
from rc6_iol_market_data import IOLMarketReader, TRADE_EVIDENCE, validate_asset_identity
from tests.test_rc6_native_caucion_paper_model import runtime as repo_runtime


class LocalEtfLotTest(unittest.TestCase):
    def setUp(self):
        self.at = datetime(2026, 12, 15, 17, 30, tzinfo=timezone.utc)
        self.key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
        self.asset = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                      "asset_type": "FONDOS COTIZ.", "default_settlement_term": "T1",
                      "trading_info": {"lot_size": 1, "minimum_quantity": 1, "minimum_investment": 0}}
        wire = {"symbol": "MERV", "market": "BCBA", "settlement_term": "T1", "lot_size": 1}
        self.quote = {**wire, "currency": "ARS", "prices": {"current": 50}, "volume": {"shares": 10}}
        self.depth = {**wire, "last_updated": self.at.isoformat(),
                      "bids": [{"price": 49, "size": 5}], "asks": [{"price": 51, "size": 2}]}

    def read(self, *, exit_only=False):
        rest = IOLRestReadOnly(".", allow_renew=False)
        replies = {"/broker/assets/MERV": self.asset, "/broker/market-data/MERV/quote": self.quote,
                   "/broker/market-data/MERV/depth": self.depth}
        rest._get = Mock(side_effect=lambda path, params: replies[path])
        reader = IOLMarketReader(rest, clock=lambda: self.at, gateway_evidence=True)
        self.quote[TRADE_EVIDENCE] = {"identity": list(self.key), "price": "50", "shares": "10",
                                      "received_at": self.at.isoformat(), "trade_at": self.at.isoformat()}
        result = reader.observe(self.key, exit_only=exit_only)
        self.assertEqual(rest._get.call_count, 2 if exit_only else 3)
        return result.quote

    def test_scanner_matches_three_native_lots_but_does_not_assume_size_unit(self):
        for term, wire in (("A-24HS", "T1"), ("INMEDIATA", "T0")):
            with self.subTest(term=term):
                self.key = (*self.key[:4], term)
                self.quote["settlement_term"] = self.depth["settlement_term"] = wire
                quote = self.read()
                self.assertEqual(quote.settlement, term)
                self.assertEqual(quote.iol_trade_evidence["depth_unit_reason"], "IOL_UNIT_MISSING")
                self.assertEqual(quote.iol_trade_evidence["local_etf_lot"]["source"], "IOL_REST_ASSET_QUOTE_DEPTH")
                self.assertEqual(self.read(exit_only=True).opening_block_reason, "IOL_EXIT_OBSERVATION_ONLY")

    def test_missing_or_contradictory_native_lot_cannot_authorize_a_trade(self):
        for location in (self.asset["trading_info"], self.quote, self.depth):
            for invalid in (None, False, True, 0, 2, 0.1, "1"):
                if invalid is None:
                    location.pop("lot_size")
                else:
                    location["lot_size"] = invalid
                with self.subTest(value=invalid), self.assertRaisesRegex(IOLRestError, "IOL_LOCAL_ETF_"):
                    self.read()
                location["lot_size"] = 1
        self.depth["lot_size"] = 2
        with self.assertRaisesRegex(IOLRestError, "IOL_LOCAL_ETF_"):
            self.read(exit_only=True)

    def test_explicit_conflict_minimum_and_family_guards(self):
        self.asset["units_per_lot"] = 100
        with self.assertRaisesRegex(IOLRestError, "IOL_LOCAL_ETF_UNIT_UNVERIFIED"):
            self.read()
        self.asset.pop("units_per_lot")
        self.asset["trading_info"]["minimum_investment"] = 10
        self.assertEqual(self.read().iol_trade_evidence["local_etf_amount_minimum"]["amount"], "10")
        self.asset["trading_info"]["minimum_quantity"] = 10
        with self.assertRaisesRegex(IOLRestError, "IOL_LOCAL_ETF_QUANTITY_TERMS_NOT_MODELED"):
            self.read()
        self.asset["trading_info"]["minimum_quantity"] = 1
        self.asset["asset_type"] = "INDICE"
        with self.assertRaisesRegex(IOLRestError, "IOL_ASSET_FAMILY_UNVERIFIED"):
            self.read()
        with self.assertRaisesRegex(IOLRestError, "IOL_LOCAL_ETF_UNIT_UNVERIFIED"):
            validate_asset_identity({"symbol": "MERV", "market": "BCBA", "type": "ACCIONES", "currency": "ARS",
                                     "provider_trading_info": {"lot_size": 1}},
                                    ("MERV", "ACCIONES", "BYMA", "ARS", "A-24HS"))

    def test_explicit_units_are_still_supported(self):
        self.asset["units_per_lot"] = 1
        self.asset.pop("trading_info")
        self.quote.pop("lot_size")
        self.depth.pop("lot_size")
        self.assertEqual(self.read().last, 50)


def test_merv_rest_unit_goes_through_gateway_and_exit_without_extra_calls(tmp_path, tmp_path_factory):
    from rc6_iol_market_gateway import IOLGatewayMarketReader
    from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, register

    key = ("MERV", "ETFS", "BYMA", "ARS", "A-24HS")
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, key) as (server, client, http, advance):
        http.now = datetime(2026, 12, 15, 17, 30, tzinfo=timezone.utc)
        http.responses["MERV"] = {"symbol": "MERV", "market": "BCBA", "currency": "ARS",
                                  "asset_type": "FONDOS COTIZ.", "default_settlement_term": "T1",
                                  "trading_info": {"lot_size": 1, "minimum_quantity": 1}}
        http.overrides.update(quote={"lot_size": 1}, depth={"lot_size": 1})
        tick = {"trade_at": (http.now - timedelta(seconds=3)).isoformat(),
                "received_at": (http.now - timedelta(seconds=2)).isoformat(),
                "price": str(http.price), "shares": "100"}
        server.trade_stream = SimpleNamespace(want=lambda key: None, observation=lambda key: (tick, ""),
                                              state="SUBSCRIBED")
        for role in ("scanner", "exit_reader"):
            register(client, role)
        scanner = IOLGatewayMarketReader(client, consumer="scanner", clock=lambda: http.now)
        exits = IOLGatewayMarketReader(client, consumer="exit_reader", clock=lambda: http.now)
        observed = scanner.observe(key, priority="HOT")
        assert observed.quote.iol_trade_evidence["local_etf_lot"]["depth_sha256"] == observed.book.data_sha256
        assert http.calls == ["token", "MERV", "quote", "depth"]
        advance(60)
        assert exits.observe(key, exit_only=True, priority="EXIT_CRITICAL").quote.last_kind == "REFERENCE"
        assert http.calls[4:] == ["MERV", "depth"]


class DebtIdentityTest(unittest.TestCase):
    def test_exact_letter_rejects_contradictory_quote_aliases(self):
        from rc6_iol_debt_receipts import dated_reference

        key = ("S26F7", "LETRAS", "BYMA", "ARS", "A-24HS")
        fixture = Path(__file__).parent / "fixtures" / "iol_debt_receipts_20261215"
        parts = json.loads((fixture / "S26F7.json").read_bytes())
        clock = (fixture / "S26F7.utc").read_text()
        for view in (parts[3], parts[3]["trade"]):
            for field, invalid in (("settlement_term", "T0"), ("settlement", "INMEDIATA"),
                                   ("asset_type", "ACCIONES"), ("term", "T0"), ("market", "NYSE")):
                view[field] = invalid
                with self.subTest(field=field), self.assertRaisesRegex(ValueError, "DEBT_RECEIPT_QUOTE_IDENTITY"):
                    dated_reference(key, json.dumps(parts).encode(), clock)
                del view[field]
        parts[3].update(settlement_term="T1", settlement="A-24HS", asset_type="LETRA / NOTA")
        self.assertIn("record", dated_reference(key, json.dumps(parts).encode(), clock))


def test_repo_cache_rejects_conflicting_economics_or_missing_sides(repo_runtime, tmp_path, tmp_path_factory):
    from rc6_caucion_repo_book import iol_offers_from_store
    from tests.test_rc6_299_repo_levels import TOP, capture
    from tests.test_rc6_native_caucion_paper_model import AT, publish

    store, source = repo_runtime
    rows, _ = capture(tmp_path, tmp_path_factory, [TOP, {**TOP, "bid": {"rate": 30.0, "amount": 50000}}])
    comparison = rows[0]["first_level_comparison"]
    publish(source, rows)
    offers, errors = iol_offers_from_store(store, at=AT)
    from rc6_caucion_repo_book import COUNTERPARTY_FILL_UNVERIFIED
    assert not offers and errors == [COUNTERPARTY_FILL_UNVERIFIED]
    for changed in ({"bid_diff": ["RATE"]}, {"ask_diff": ["AMOUNT"]}, {"ask_diff": ["OTHER"]},
                    {"bid_count": 1}, {"ask_count": 0}, {"rows": True}, {"parsed_rows_sha256": ""},
                    {"bid_diff": []}, {"other": "UNVERIFIED"}):
        publish(source, [{**rows[0], "first_level_comparison": {**comparison, **changed}}])
        assert iol_offers_from_store(store, at=AT) == ([], ["IOL_REPO_REFERENCE_COMPARISON_UNVERIFIED"]), changed
    rows[0]["provider_book_sides"]["ask"] = None
    publish(source, rows)
    assert iol_offers_from_store(store, at=AT) == ([], ["IOL_REPO_REFERENCE_COMPARISON_UNVERIFIED"])

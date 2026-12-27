"""Causal and exact IOL PAPER fee model; no account or live route."""
import os
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import patch

from rc6_iol_public_equity_cost_model import (
    BASIS, BYMA_OBSERVED_AT, IOL_OBSERVED_AT, KNOWN_AT, UNSUPPORTED_BASIS, cost_contract, manifest,
)
from rc6_performance.costs import (
    VersionedPaperCostContract, paper_cost_contract, paper_quote_cost_contract,
)


AT = datetime.fromisoformat(KNOWN_AT)
BEFORE = AT - timedelta(microseconds=1)


def native(family="ACCIONES", currency="ARS", symbol="YPFD", market="BYMA",
           settlement="INMEDIATA", at=AT, channel="IOL_REST"):
    quote = SimpleNamespace(symbol=symbol, asset_class=family, market=market,
                            currency=currency, settlement=settlement,
                            metadata_source=channel)
    return paper_quote_cost_contract(quote, at)


class TestNativePublicEquityCost(unittest.TestCase):
    def test_exact_local_equity_uses_independent_public_scenario(self):
        # A native exact quote neither imports nor needs the retired schedule.
        with patch("au_fee_schedule.arancel_de", side_effect=AssertionError("legacy schedule called")):
            for family, symbol in (("ACCIONES", "YPFD"), ("CEDEARS", "AVGO")):
                for settlement in ("INMEDIATA", "A-24HS"):
                    with self.subTest(family=family, settlement=settlement):
                        cost = native(family, symbol=symbol, settlement=settlement)
                        self.assertEqual(cost.fee_assumption_basis, BASIS)
                        self.assertEqual(cost.binding_error(AT), "")
                        self.assertEqual(cost.account_terms, "NO_VERIFICADO")
                        self.assertEqual(cost.linear_leg_rate(decision_at=AT), D(".006655"))
                        self.assertEqual(cost.leg_cost(D("10000"), decision_at=AT), D("66.55"))
                        self.assertEqual(cost.leg_components(D("10000"), decision_at=AT), {
                            "commission": D("50"), "rights": D("5"), "clearing": D(0),
                            "premium_rights": D(0), "vat": D("11.55"),
                        })
                        receipt = cost.diagnostic()
                        self.assertEqual(receipt["market_data"]["identity"],
                                         [symbol, family, "BYMA", "ARS", settlement])
                        self.assertEqual(receipt["tariff_provenance"]["account_segment"], "NO_VERIFICADO")
                        self.assertEqual(receipt["paper_model"], manifest())
                        self.assertEqual(VersionedPaperCostContract.from_diagnostic(receipt), cost)

    def test_source_public_not_personal_and_no_credit_without_actual_eligibility(self):
        cost = native()
        evidence, assumptions = manifest()["public_evidence"], manifest()["assumptions"]
        self.assertEqual(evidence["source"], "https://www.invertironline.com/tarifas")
        self.assertEqual(evidence["observed_at"], IOL_OBSERVED_AT)
        self.assertEqual(evidence["capture_http_status"], 200)
        self.assertEqual(evidence["capture_bytes"], 788695)
        self.assertEqual(evidence["capture_raw_sha256"],
                         "31a8948f7910eec039d597159982f88c0f5fd24c0da887d02696526fd0b3b46b")
        self.assertFalse(evidence["historical_effective_date_verified"])
        rights = manifest()["byma_rights_evidence"]
        self.assertEqual(rights["observed_at"], BYMA_OBSERVED_AT)
        self.assertEqual(rights["capture_pdf_sha256"],
                         "eedef8ae7ef3590ac86349cff464701bc15b003e21241d8ae79c90490abc4af9")
        self.assertEqual(D(rights["negotiation_component_fraction"])
                         + D(rights["post_trade_component_fraction"]), cost.rights)
        self.assertFalse(rights["day_trading_client_pass_through_verified"])
        self.assertEqual(rights["usd_fx_reference"], "BNA_SELLER_CLOSE_PREVIOUS_DAY_OF_TRADE")
        self.assertFalse(rights["usd_rights_pass_through_verified"])
        self.assertFalse(assumptions["account_segment_verified"])
        self.assertFalse(assumptions["cost_upper_bound_proved"])
        self.assertEqual(assumptions["custody"], "EXCLUDED_UNKNOWN_NOT_ACCOUNT_ATTESTED")
        self.assertEqual(assumptions["no_rebate_leg_rates_scenarios"],
                         {"GOLD": "0.006655", "PLATINUM": "0.004235", "BLACK": "0.001815"})
        self.assertEqual(cost.sale_cost(
            buy_notional=D("10000"), sell_notional=D("10500"), buy_quantity=D(10),
            sell_quantity=D(10), bought_at=AT, decision_at=AT, intraday_eligible=True),
            (D("69.88"), D(0)))
        self.assertEqual(cost.rebate_policy, "NONE")
        with self.assertRaisesRegex(ValueError, "COST_REBATE_NOT_ELIGIBLE"):
            cost.leg_cost(D("10000"), decision_at=AT, rebated=True)

    def test_historical_receipt_not_backdated_or_repriced(self):
        # The earlier commission source alone is not sufficient; the later
        # rights source arrived at nanosecond precision. At the microsecond
        # containing the observation the new binding model is still unavailable.
        self.assertEqual(BEFORE.isoformat(), "2026-12-26T16:05:28.816163+00:00")
        self.assertEqual(native(at=IOL_OBSERVED_AT).fee_assumption_basis,
                         "HISTORICAL_PPI_PUBLIC_ASSUMPTIONS")
        old = native(at=BEFORE)
        self.assertEqual(old.fee_assumption_basis, "HISTORICAL_PPI_PUBLIC_ASSUMPTIONS")
        old_receipt = old.diagnostic()
        self.assertEqual(old_receipt["tariff_provenance"]["tariff_provider"], "PPI")
        self.assertEqual(VersionedPaperCostContract.from_diagnostic(old_receipt).diagnostic(), old_receipt)
        self.assertNotEqual(old_receipt["policy_sha256"], native().diagnostic()["policy_sha256"])
        self.assertEqual(native().binding_error(BEFORE), "COST_POLICY_NOT_KNOWN_OR_EFFECTIVE")
        with self.assertRaisesRegex(ValueError, "COST_POLICY_NOT_KNOWN_OR_EFFECTIVE"):
            cost_contract(("YPFD", "ACCIONES", "BYMA", "ARS", "INMEDIATA"), BEFORE)
        # Existing position keeps the original model after publication.
        rehydrated = VersionedPaperCostContract.from_diagnostic(old_receipt)
        self.assertEqual(rehydrated.leg_cost(D("10000"), decision_at=AT),
                         old.leg_cost(D("10000"), decision_at=BEFORE))
        self.assertNotEqual(rehydrated.leg_cost(D("10000"), decision_at=AT),
                            native().leg_cost(D("10000"), decision_at=AT))

    def test_native_unbound_variant_may_not_take_legacy_rate(self):
        with patch("au_fee_schedule.arancel_de", side_effect=AssertionError("legacy fallback called")):
            for kw, reason in (
                ({"currency": "USD"}, "CURRENCY"), ({"currency": "USD_MEP"}, "CURRENCY"),
                ({"currency": "USD_CCL"}, "CURRENCY"), ({"market": "A3"}, "VENUE"),
                ({"settlement": "A-48HS"}, "SETTLEMENT"),
            ):
                with self.subTest(variant=kw):
                    cost = native(**kw)
                    self.assertEqual(cost.fee_assumption_basis, UNSUPPORTED_BASIS)
                    self.assertIsNone(cost.rights)
                    self.assertIsNone(cost.commission)
                    self.assertIsNone(cost.rebate_policy)
                    self.assertIsNone(cost.fx_rate)
                    self.assertIsNone(cost.fx_source)
                    if reason == "CURRENCY":
                        self.assertEqual(cost.diagnostic()["paper_assumptions"]["cross_currency_rights"],
                                         "BYMA_ARS_RIGHTS_BNA_PREVIOUS_DAY_SELLER_CLOSE_NOT_BOUND")
                    error = "IOL_PUBLIC_EQUITY_COST_" + reason + "_UNVERIFIED"
                    self.assertEqual(cost.binding_error(AT), error)
                    with self.assertRaisesRegex(ValueError, error):
                        cost.leg_cost(D("10000"), decision_at=AT)
                    self.assertEqual(VersionedPaperCostContract.from_diagnostic(cost.diagnostic()), cost)
            with self.assertRaisesRegex(ValueError, "IOL_PUBLIC_EQUITY_COST_IDENTITY_UNVERIFIED"):
                native(symbol=None)

    def test_current_active_opaque_or_missing_source_fails_closed(self):
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}), \
                patch("au_fee_schedule.arancel_de", side_effect=AssertionError("legacy fallback called")):
            for channel in (None, "PPI", "UNKNOWN"):
                with self.subTest(channel=channel), self.assertRaisesRegex(
                        ValueError, "IOL_PUBLIC_EQUITY_COST_SOURCE_UNVERIFIED"):
                    native(channel=channel)
        # Pure historical receipt constructors remain explicitly separate.
        historical = paper_cost_contract("ACCIONES", "ARS", BEFORE)
        self.assertIsNone(historical.market_data_identity)

    def test_fabricated_source_component_or_rebate_rejected_even_before_digest(self):
        cost = native()
        for terms in ({"rights": D(0)}, {"rights": None},
                      {"commission": D(".001")}, {"known_at": BEFORE.isoformat()},
                      {"source": "IOL_ACCOUNT"}, {"rebate_policy": "COMMISSION_ON_SMALLER_INTRADAY_LEG"},
                      {"account_terms": "IOL_GOLD_VERIFIED"}):
            with self.subTest(terms=terms), self.assertRaises(ValueError):
                replace(cost, **terms)
        receipt = cost.diagnostic()
        receipt["paper_model"]["assumptions"]["intraday_discount"] = "VERIFIED"
        with self.assertRaisesRegex(ValueError, "PAPER_COST_POLICY_SNAPSHOT_INVALID"):
            VersionedPaperCostContract.from_diagnostic(receipt)

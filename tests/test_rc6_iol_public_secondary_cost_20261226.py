"""Public IOL/BYMA fee economics without retired tariff or mutable account claims."""
import os
import unittest
from dataclasses import replace
import json
from datetime import datetime, timedelta
from decimal import Decimal as D
from types import SimpleNamespace
from unittest.mock import patch

from rc6_iol_public_secondary_cost_model import (
    BASIS, KNOWN_AT, UNSUPPORTED_BASIS, cost_contract, manifest, native_debt_review_cost,
)
from rc6_performance.costs import (
    VersionedPaperCostContract, paper_cost_contract, paper_quote_cost_contract,
)

AT = datetime.fromisoformat(KNOWN_AT)
BEFORE = AT - timedelta(microseconds=1)
DEBT = (
    (("GD30", "BONOS", "BYMA", "ARS", "A-24HS"), "51.00"),
    (("YMCJO", "OBLIGACIONES", "BYMA", "ARS", "A-24HS"), "51.00"),
    (("S31O6", "LETRAS", "BYMA", "ARS", "A-24HS"), "20.10"),
)
OPTION = ("GFGC5000D", "OPCIONES", "BYMA", "ARS", "INMEDIATA")


def quote(key, channel="IOL_REST"):
    return SimpleNamespace(symbol=key[0], asset_class=key[1], market=key[2],
                           currency=key[3], settlement=key[4], metadata_source=channel)


class TestNativeSecondaryCost(unittest.TestCase):
    def test_current_debt_and_option_no_retired_schedule(self):
        with patch("au_fee_schedule.arancel_de", side_effect=AssertionError("retired schedule called")):
            for key, expected in (*DEBT, (OPTION, "84.70")):
                with self.subTest(key=key):
                    cost = paper_quote_cost_contract(quote(key), AT)
                    self.assertEqual(cost.fee_assumption_basis, BASIS)
                    self.assertEqual(cost.binding_error(AT), "")
                    self.assertEqual(cost.leg_cost(D(10000), decision_at=AT), D(expected))
                    self.assertEqual(cost.account_terms, "NO_VERIFICADO")
                    self.assertEqual(cost.rebate_policy, "NONE")
                    self.assertEqual(VersionedPaperCostContract.from_diagnostic(cost.diagnostic()), cost)
                    self.assertEqual(cost.sale_cost(
                        buy_notional=D(10000), sell_notional=D(10000), buy_quantity=D(1),
                        sell_quantity=D(1), bought_at=AT, decision_at=AT, intraday_eligible=True),
                        (D(expected), D(0)))
            option = paper_quote_cost_contract(quote(OPTION), AT)
            self.assertEqual(option.leg_components(D(10000), decision_at=AT), {
                "commission": D(50), "rights": D(0), "premium_rights": D(20),
                "clearing": D(0), "vat": D("14.70"),
            })

    def test_native_debt_review_uses_exact_same_current_schedule_as_quote(self):
        for key, amount in DEBT:
            current = native_debt_review_cost(key, AT).diagnostic()
            observed = paper_quote_cost_contract(quote(key), AT).diagnostic()
            self.assertEqual(current, observed)
            self.assertEqual(current["schedule_sha256"], observed["schedule_sha256"])
            prior = native_debt_review_cost(key, BEFORE).diagnostic()
            prior_observed = paper_quote_cost_contract(quote(key), BEFORE).diagnostic()
            self.assertEqual(prior["schema_version"], 1)
            self.assertEqual(prior["policy_sha256"], prior_observed["schedule_sha256"])

    def test_causal_clock_and_historical_receipts(self):
        for key, _ in (*DEBT, (OPTION, "84.70")):
            old = paper_quote_cost_contract(quote(key), BEFORE)
            self.assertEqual(old.fee_assumption_basis, "HISTORICAL_PPI_PUBLIC_ASSUMPTIONS")
            self.assertEqual(VersionedPaperCostContract.from_diagnostic(old.diagnostic()), old)
            self.assertEqual(old.leg_cost(D(10000), decision_at=AT),
                             old.leg_cost(D(10000), decision_at=BEFORE))
            self.assertEqual(paper_quote_cost_contract(quote(key), AT).binding_error(BEFORE),
                             "COST_POLICY_NOT_KNOWN_OR_EFFECTIVE")
            with self.assertRaisesRegex(ValueError, "COST_POLICY_NOT_KNOWN_OR_EFFECTIVE"):
                cost_contract(key, BEFORE)

    def test_unsupported_variant_and_source_fail_closed(self):
        with patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}), \
                patch("au_fee_schedule.arancel_de", side_effect=AssertionError("legacy fallback")):
            for base, _ in (*DEBT, (OPTION, "84.70")):
                for currency in ("USD", "USD_MEP", "USD_CCL"):
                    key = (*base[:3], currency, base[4])
                    cost = paper_quote_cost_contract(quote(key), AT)
                    self.assertEqual(cost.fee_assumption_basis, UNSUPPORTED_BASIS)
                    self.assertEqual(cost.binding_error(AT), "IOL_PUBLIC_SECONDARY_COST_CURRENCY_UNVERIFIED")
                    self.assertIsNone(cost.rights)
                    self.assertIsNone(cost.fx_rate)
                    self.assertEqual(cost.diagnostic()["paper_assumptions"]["cross_currency_rights"],
                                     "BYMA_ARS_RIGHTS_BNA_PREVIOUS_DAY_SELLER_CLOSE_NOT_BOUND")
                with self.assertRaisesRegex(ValueError, "IOL_PUBLIC_SECONDARY_COST_SOURCE_UNVERIFIED"):
                    paper_quote_cost_contract(quote(base, channel=None), AT)
            wrong_term = (*OPTION[:4], "A-24HS")
            self.assertEqual(paper_quote_cost_contract(quote(wrong_term), AT).binding_error(AT),
                             "IOL_PUBLIC_SECONDARY_COST_SETTLEMENT_UNVERIFIED")

    def test_scenario_assumptions_are_not_account_or_series_authority_and_resist_tamper(self):
        policy = manifest()
        self.assertFalse(policy["entry_authority"])
        self.assertFalse(policy["assumptions"]["account_terms_verified"])
        self.assertTrue(policy["assumptions"]["options_scope_requires_independent_effective_series_and_private_underlying"])
        self.assertEqual(policy["source_evidence"]["byma"]["private_cedear_option_rights_basis"],
                         "PREMIUM_ONLY_NOT_EXERCISE_OR_PUBLIC_OPTION")
        option = paper_quote_cost_contract(quote(OPTION), AT)
        for kwargs in ({"commission": D(0)}, {"premium_rights": D(0)}, {"rights": D(".0005")},
                       {"rebate_policy": "COMMISSION_ON_SMALLER_INTRADAY_LEG"}, {"known_at": BEFORE.isoformat()}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                replace(option, **kwargs)

    def test_native_fi_signal_uses_same_full_fee_and_never_calls_old_scenario(self):
        import rc6_fixed_income_paper_contract as debt
        key = DEBT[0][0]
        cost = paper_quote_cost_contract(quote(key), AT)
        # Explicit fixture for this fee boundary: no real market, DB, clock,
        # nominal claims or orders. Existing contract/settlement tests own them.
        model_at = datetime.fromisoformat("2026-12-28T14:30:00+00:00")
        terms = {"known_at": KNOWN_AT, "maturity": "2027-03-01", "lot": D(1),
                 "quantity_step": D(1), "minimum_quantity": D(1),
                 "flows": [{"payment_date": "2027-03-01"}]}
        book = {"captured_at": model_at.isoformat(), "quote": {"provider_book_at": model_at.isoformat()}}
        with patch.object(debt, "byma_paper_spot_open", return_value=True), \
             patch.object(debt, "modeled_sale_settlement_date", return_value="2026-12-29"), \
             patch.object(debt, "_book_prices", return_value=(model_at,D("100"),D("100.01"),D(100),D(100),"TEST")), \
             patch.object(debt, "_fee_contract", side_effect=AssertionError("legacy scenario called")):
            result = debt._step({"basis": debt.OBSERVED, "detail": {}}, key, terms, model_at,
                                book, cost_policy=cost)
            row = result["detail"]
            self.assertEqual(row["signal_fee_basis"], "IOL_BYMA_PUBLIC_GOLD_NO_REBATE")
            self.assertEqual(D(row["entry_fee"]), cost.leg_cost(D(row["entry_gross"]), decision_at=model_at))
            self.assertEqual(row["fee_policy_sha256"], cost.diagnostic()["policy_sha256"])
            # The live candidate performs only factual entry costing; the
            # historical alternative-exit ladder must never be regenerated.
            # Actual disposition fees are covered by the native EXIT tests.
            total = D(row["entry_gross"]) + cost.leg_cost(D(row["entry_gross"]), decision_at=model_at)
            self.assertEqual(D(row["signal_entry_cash"]), total)
            self.assertEqual(D(result["entry_cash"]), total)
            self.assertEqual(result["state"], "ENTRY_CANDIDATE")
            self.assertNotIn("scenarios", row)
            self.assertNotIn("hypothetical_exit_cash", json.dumps(result, default=str))

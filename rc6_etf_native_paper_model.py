"""Exact local MERV PAPER assumptions, never an account tariff or market feed.

The published IOL Gold commission includes ETFs. The remaining components
below are explicit simulation assumptions; they are not inferred broker fees.
The model cannot price a foreign ETF, another symbol, FX or an earlier trade.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
import json

from bs_instrument_contracts import aware_datetime

SCHEMA = "rc6.local-etf-native-paper-cost-model.v1"
KNOWN_AT = "2026-12-08T23:35:58+00:00"
BASIS = "NATIVE_LOCAL_ETF_PAPER_GOLD_MODEL_V1"
TARIFF_URL = "https://www.invertironline.com/Servicios/Tarifas"
PRODUCT_URL = "https://www.invertironline.com/productos/etf-merval"
FUND_URL = "https://www.fondosfima.com.ar/es/etf"


def exact_variant(identity):
    return (isinstance(identity, (tuple, list)) and len(identity) == 5
            and identity[0] == "MERV" and identity[1] in {"ETFS", "ACCIONES"}
            and tuple(identity[2:]) in {
                ("BYMA", "ARS", "INMEDIATA"), ("BYMA", "ARS", "A-24HS")})


def available(identity, at):
    return exact_variant(identity) and aware_datetime(at) >= aware_datetime(KNOWN_AT)


def manifest():
    """Deterministic provenance is stored with every frozen cost contract."""
    return {
        "schema": SCHEMA, "known_at": KNOWN_AT, "effective_at": KNOWN_AT,
        "authority": "RELEASE_PAPER_ASSUMPTIONS_NOT_BROKER_TERMS",
        "scope": "MERV_LOCAL_BYMA_ARS_T0_T1_ONLY", "paper_only": True,
        "public_evidence": {
            "commission_source": TARIFF_URL, "product_source": PRODUCT_URL,
            "fund_information": FUND_URL, "observed_at": KNOWN_AT,
            "commission_scenario": "PUBLIC_IOL_GOLD_NOT_VERIFIED_ACCOUNT_SEGMENT",
            "published_commission_fraction": "0.005",
            "intraday_rule": "SAME_SYMBOL_DAY_SETTLEMENT_CURRENCY_QUANTITY_NOT_ABOVE_BUY",
        },
        "assumptions": {
            "rights_fraction": "0.0005", "rights_basis": "LOCAL_SPOT_SENSITIVITY_NOT_ETF_RATE_ATTESTED",
            "vat_fraction": "0.21", "commission_vat": True, "rights_vat": True,
            "minimum_commission": "0", "clearing_fraction": "0", "premium_rights_fraction": "0",
            "minimum_and_extra_components": "EXPLICIT_MODEL_VALUES_NOT_PUBLISHED_ACCOUNT_TERMS",
            "intraday_rebate_basis": "EXISTING_SMALLER_NOTIONAL_LEG_CONVENTION_NOT_EXACT_IOL_INVOICE",
            "cash_multiplier": "1", "native_asset_units_per_lot_required": "1",
            "quantity_step": "1", "minimum_quantity": "1",
            "quantity_policy": "INTEGER_NATIVE_FUND_UNITS_PAPER_MODEL_NOT_ACCOUNT_MINIMUM",
            "published_quantity_constraints": "REJECT_CONFLICTS_OR_UNMODELED_CASH_MINIMUM",
            "price_precision": "EXISTING_PAPER_FOUR_DECIMAL_MODEL_NOT_EXCHANGE_TICK",
            "custody": "EXCLUDED_NOT_ACCOUNT_ATTESTED", "cost_upper_bound_proved": False,
            "account_segment_verified": False, "edge_oos_verified": False,
        },
        "real_routes_used": [],
    }


def policy_digest():
    return sha256(json.dumps(manifest(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source():
    return "PAPER:MERV_IOL_PUBLIC_GOLD_COMMISSION_SCENARIO:OTHER_COMPONENTS_MODEL:ACCOUNT_UNVERIFIED:" + policy_digest()


def validate_contract(contract):
    """A frozen model cannot be widened or changed by a forged receipt."""
    expected = {
        "family": "ETFS", "currency": "ARS", "policy_version": SCHEMA,
        "known_at": KNOWN_AT, "effective_at": KNOWN_AT, "source": _source(),
        "commission": Decimal(".005"), "rights": Decimal(".0005"), "clearing": Decimal(0),
        "premium_rights": Decimal(0), "vat": Decimal(".21"), "commission_vat": True,
        "rights_vat": True, "clearing_vat": False, "premium_rights_vat": False,
        "minimum_commission": Decimal(0), "tiers": (),
        "rebate_policy": "COMMISSION_ON_SMALLER_INTRADAY_LEG", "fee_currency": "ARS",
        "fx_rate": Decimal(1), "fx_source": "IDENTITY_SAME_SIMULATED_LEDGER_CURRENCY",
        "fee_quantum": Decimal(".01"), "rounding": "ROUND_HALF_EVEN",
        "scope": "EXPLICIT_PAPER_ASSUMPTIONS", "account_terms": "NO_VERIFICADO", "fee_assumption_basis": BASIS,
    }
    if (not exact_variant(contract.market_data_identity)
            or any(getattr(contract, key) != value for key, value in expected.items())):
        raise ValueError("ETF_NATIVE_MODEL_POLICY_OR_SCOPE_CHANGED")


def cost_contract(identity, at):
    """Construct a complete simulator policy after exact scope/time checks."""
    from rc6_performance.costs import VersionedPaperCostContract
    if not exact_variant(identity):
        raise ValueError("ETF_NATIVE_MODEL_EXACT_LOCAL_VARIANT_REQUIRED")
    if not available(identity, at):
        raise ValueError("COST_POLICY_NOT_KNOWN_OR_EFFECTIVE")
    return VersionedPaperCostContract(
        family="ETFS", currency="ARS", policy_version=SCHEMA,
        effective_at=KNOWN_AT, known_at=KNOWN_AT,
        source=_source(),
        commission=Decimal("0.005"), rights=Decimal("0.0005"), clearing=Decimal(0),
        premium_rights=Decimal(0), vat=Decimal("0.21"), commission_vat=True, rights_vat=True,
        clearing_vat=False, premium_rights_vat=False, minimum_commission=Decimal(0), tiers=(),
        rebate_policy="COMMISSION_ON_SMALLER_INTRADAY_LEG", fee_currency="ARS", fx_rate=Decimal(1),
        fx_source="IDENTITY_SAME_SIMULATED_LEDGER_CURRENCY", fee_quantum=Decimal("0.01"),
        rounding="ROUND_HALF_EVEN", market_data_identity=tuple(identity), fee_assumption_basis=BASIS,
    )

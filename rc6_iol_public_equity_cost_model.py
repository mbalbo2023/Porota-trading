"""Forward-only native local equity PAPER tariff scenario, not account terms.

The official IOL and BYMA sources were observed on the clocks below. They do not
establish the actual account segment, invoice, historical tariff or total
custody/clearing costs. A modeled zero is explicit; no intraday discount is
anticipated or credited without an independently validated fee receipt.
"""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
import json
import re
from bs_instrument_contracts import aware_datetime

SCHEMA = "rc6.iol-local-equity-public-paper-model.v1"
IOL_OBSERVED_AT = "2026-12-26T15:59:36.397660+00:00"
BYMA_OBSERVED_AT = "2026-12-26T16:05:28.816163853Z"
# Python/SQLite decision clock is microsecond-resolution. Round UP, never
# truncate a nanosecond source observation into an earlier binding instant.
KNOWN_AT = "2026-12-26T16:05:28.816164+00:00"
BYMA_RIGHTS_URL = (
    "https://cdn.prod.website-files.com/6697a441a50c6b926e1972e0/"
    "6b0f323b1bdd72ff36cc5e6e_BYMA-Derechos-Mercado-sobre-Operaciones-upload-2026-12-01.pdf"
)
TARIFF_URL = "https://www.invertironline.com/tarifas"
BASIS = "NATIVE_IOL_LOCAL_EQUITY_PUBLIC_GOLD_MODEL_V1"
UNSUPPORTED_BASIS = "NATIVE_IOL_EQUITY_COST_SCOPE_UNVERIFIED"
FAMILIES = frozenset({"ACCIONES", "CEDEARS"})
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,31}\Z")


def forward_date(at):
    return aware_datetime(at) >= aware_datetime(KNOWN_AT)


def exact_variant(identity):
    return (isinstance(identity, (tuple, list)) and len(identity) == 5
            and isinstance(identity[0], str) and SYMBOL.fullmatch(identity[0]) is not None
            and identity[0] != "MERV"  # exact local ETF has its separate contract
            and identity[1] in FAMILIES
            and tuple(identity[2:]) in {
                ("BYMA", "ARS", "INMEDIATA"), ("BYMA", "ARS", "A-24HS")})


def scope_error(identity):
    if identity[2] != "BYMA":
        return "IOL_PUBLIC_EQUITY_COST_VENUE_UNVERIFIED"
    if identity[3] != "ARS":
        return "IOL_PUBLIC_EQUITY_COST_CURRENCY_UNVERIFIED"
    if identity[4] not in ("INMEDIATA", "A-24HS"):
        return "IOL_PUBLIC_EQUITY_COST_SETTLEMENT_UNVERIFIED"
    return "IOL_PUBLIC_EQUITY_COST_SCOPE_UNVERIFIED"


def manifest():
    return {
        "schema": SCHEMA, "known_at": KNOWN_AT, "effective_at": KNOWN_AT,
        "authority": "RELEASE_PAPER_SCENARIO_NOT_ACCOUNT_TERMS",
        "scope": "IOL_NATIVE_ACCIONES_CEDEARS_BYMA_ARS_T0_T1_SECONDARY_ONLY",
        "public_evidence": {
            "source": TARIFF_URL, "observed_at": IOL_OBSERVED_AT,
            "capture_http_status": 200, "capture_bytes": 788695,
            "capture_raw_sha256": "31a8948f7910eec039d597159982f88c0f5fd24c0da887d02696526fd0b3b46b",
            "capture_normalized_text_sha256": "277dbe63e14f722cafbae5a84a38c1a5b904032e2e6963955a63590e492c6b47",
            "capture_schema": "rc6.iol.public-tariff-observation.v1",
            "capture_http_requests": 1,
            "capture_artifact": {
                "workflow_run": "51971857796", "artifact_id": "17920364918",
                "url": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51971857796/artifacts/17920364918",
                "zip_sha256": "2b57d234338753f599384943ff824fd136f1e5148f2d4260aff52b47a5cac41c"},
            "last_modified": None, "historical_effective_date_verified": False,
            "public_table_checks_passed": 9,
            "account_tariff_verified": False, "operator_or_entry_authority": False,
            "real_orders_sent": 0,
            "observation": "PUBLIC_WEB_TARIFF_TABLE_NO_ACCOUNT_ACCESS",
            "commission_scenarios": {"GOLD": "0.005", "PLATINUM": "0.003", "BLACK": "0.001"},
            "rights_fraction": "0.0005", "rights_vat": True,
            "qualification": "PREVIOUS_MONTH_VOLUME_ACCOUNT_SEGMENT_UNVERIFIED",
            "other_client_segments_up_to_fraction": "0.01",
            "tax_note": "PUBLIC_GENERAL_VAT_RULE_EXCEPT_EXEMPT_INSTRUMENTS",
            "intraday_public_conditions": "SAME_SYMBOL_DAY_SETTLEMENT_CURRENCY_QUANTITY_NOT_ABOVE_PRIOR",
            "additional_custody": "PUBLIC_TABLE_STATES_ADDITIONAL_CUSTODY_COSTS",
        },
        "byma_rights_evidence": {
            "source": BYMA_RIGHTS_URL, "observed_at": BYMA_OBSERVED_AT,
            "capture_http_status": 200, "capture_http_requests": 1, "capture_bytes": 116571,
            "capture_pdf_sha256": "eedef8ae7ef3590ac86349cff464701bc15b003e21241d8ae79c90490abc4af9",
            "capture_extracted_text_sha256": "0c60256dad23db7c1de90934e303261c045c57ea24ecfe3a0627d08e4e63c7f1",
            "capture_schema": "rc6.byma.public-rights-observation.v1",
            "capture_artifact": {
                "workflow_run": "51972587827", "artifact_id": "17921755969",
                "url": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51972587827/artifacts/17921755969",
                "zip_sha256": "36dc8db3611820f223f752dce4f71875f0fbba944bd88aac4fb369454b68159d"},
            "document_title_month": "2026-09", "historical_effective_date_verified": False,
            "secondary_ppt_equity_cedear_rights_fraction": "0.0005",
            "negotiation_component_fraction": "0.0003", "post_trade_component_fraction": "0.0002",
            "rights_vat": True, "vat_exception": "PUBLIC_SECURITIES_AND_CORPORATE_BONDS",
            "day_trading_discount_post_trade_only": {"ACCIONES": "0.35", "CEDEARS": "0.30"},
            "day_trading_client_pass_through_verified": False,
            "usd_rights_base_currency": "ARS",
            "usd_fx_reference": "BNA_SELLER_CLOSE_PREVIOUS_DAY_OF_TRADE",
            "usd_rights_pass_through_verified": False,
            "account_terms_verified": False, "entry_authority": False, "real_orders_sent": 0,
        },
        "causal_clock": "CEILING_MICROSECOND_OF_LATEST_EVIDENCE",
        "assumptions": {
            "scenario": "GOLD", "account_segment_verified": False, "cost_upper_bound_proved": False,
            "commission_fraction": "0.005", "rights_fraction": "0.0005",
            "vat_fraction": "0.21", "commission_vat": True, "rights_vat": True,
            "minimum_commission": "0", "clearing_fraction": "0", "premium_rights_fraction": "0",
            "minimum_and_extra_components": "EXPLICIT_MODEL_VALUES_NOT_ACCOUNT_TERMS",
            "rights_includes_post_trade": True,
            "usd_rights_authority": "HOLD_BNA_PRIOR_DAY_FX_AND_ARS_FEE_DEBIT_NOT_BOUND",
            "byma_day_trading_rebate": "NONE_PASS_THROUGH_UNVERIFIED",
            "custody": "EXCLUDED_UNKNOWN_NOT_ACCOUNT_ATTESTED",
            "intraday_discount": "NONE_NO_EXACT_FEE_RECEIPT",
            "tier_sensitivities": "DIAGNOSTIC_ONLY_NOT_TIER_SELECTION_OR_ACCOUNT_PROOF",
            "no_rebate_leg_rates_scenarios": {
                "GOLD": "0.006655", "PLATINUM": "0.004235", "BLACK": "0.001815"},
            "rounding_policy": "ONE_COMBINED_PAPER_FEE_PER_FILL_TO_CENT",
        },
        "paper_only": True, "entry_authority": False, "real_routes_used": [],
    }


def policy_digest():
    return sha256(json.dumps(manifest(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _source(supported):
    return ("PAPER:IOL_PUBLIC_LOCAL_EQUITY_GOLD_SCENARIO:NOT_ACCOUNT_TARIFF:" if supported else
            "PAPER:IOL_PUBLIC_EQUITY_COST_SCOPE_UNVERIFIED:") + policy_digest()


def _terms(identity, supported):
    family, currency = identity[1], identity[3]
    terms = dict(family=family, currency=currency, policy_version=SCHEMA,
        effective_at=KNOWN_AT, known_at=KNOWN_AT, source=_source(supported),
        commission=Decimal(".005") if supported else None,
        rights=Decimal(".0005") if supported else None,
        clearing=Decimal(0) if supported else None, premium_rights=Decimal(0) if supported else None,
        vat=Decimal(".21") if supported else None, commission_vat=True if supported else None,
        rights_vat=True if supported else None, clearing_vat=False if supported else None,
        premium_rights_vat=False if supported else None,
        minimum_commission=Decimal(0) if supported else None, tiers=() if supported else None,
        rebate_policy="NONE" if supported else None, fee_currency=currency,
        fx_rate=Decimal(1) if supported else None,
        fx_source="IDENTITY_SAME_SIMULATED_LEDGER_CURRENCY" if supported else None,
        fee_quantum=Decimal(".01"), rounding="ROUND_HALF_EVEN",
        market_data_identity=tuple(identity), fee_assumption_basis=BASIS if supported else UNSUPPORTED_BASIS)
    return terms


def validate_contract(contract):
    """Canonical deserialization must not widen or invent the model scope."""
    identity = contract.market_data_identity
    if (not isinstance(identity, tuple) or len(identity) != 5
            or identity[1] not in FAMILIES or identity[0] == "MERV"):
        raise ValueError("IOL_EQUITY_COST_POLICY_IDENTITY_INVALID")
    supported = exact_variant(identity)
    expected = _terms(identity, supported)
    expected.update(scope="EXPLICIT_PAPER_ASSUMPTIONS", account_terms="NO_VERIFICADO")
    if any(getattr(contract, field) != value for field, value in expected.items()):
        raise ValueError("IOL_EQUITY_COST_POLICY_OR_SCOPE_CHANGED")


def cost_contract(identity, at):
    from rc6_performance.costs import VersionedPaperCostContract
    if not forward_date(at):
        raise ValueError("COST_POLICY_NOT_KNOWN_OR_EFFECTIVE")
    if not isinstance(identity, (list, tuple)) or len(identity) != 5 or not all(
            isinstance(value, str) and value for value in identity):
        raise ValueError("IOL_PUBLIC_EQUITY_COST_IDENTITY_UNVERIFIED")
    return VersionedPaperCostContract(**_terms(identity, exact_variant(identity)))

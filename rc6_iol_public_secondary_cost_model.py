"""Release-bound IOL/BYMA ARS secondary debt/private option PAPER sensitivity.

This models transaction fees, not account tariff, issuer tax treatment, series
identity or an entry authorization. Independent nominal/option and cash/risk
admission remain binding. Source evidence is immutable, no runtime web reads.
"""
from decimal import Decimal
from hashlib import sha256
from functools import lru_cache
import json
import re

from bs_instrument_contracts import aware_datetime

SCHEMA = "rc6.iol-local-secondary-debt-private-option-public-paper-model.v1"
BASIS = "NATIVE_IOL_LOCAL_SECONDARY_PUBLIC_GOLD_MODEL_V1"
UNSUPPORTED_BASIS = "NATIVE_IOL_LOCAL_SECONDARY_COST_SCOPE_UNVERIFIED"
KNOWN_AT = "2026-12-26T16:05:28.816164+00:00"
IOL_OBSERVED_AT = "2026-12-26T15:59:36.397660+00:00"
BYMA_OBSERVED_AT = "2026-12-26T16:05:28.816163853Z"
FAMILIES = frozenset({"BONOS", "OBLIGACIONES", "LETRAS", "OPCIONES"})
SYMBOL = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,31}\Z")

# Exempt-instrument commission treatment is an explicit PAPER convention,
# not a fiscal opinion or verification of a particular account/instrument.
_TABLE = {
    "BONOS": ("0.005", "0.003", "0.001", "0.0001", False),
    "OBLIGACIONES": ("0.005", "0.003", "0.001", "0.0001", False),
    "LETRAS": ("0.002", "0.0015", "0.001", "0.00001", False),
    "OPCIONES": ("0.005", "0.003", "0.001", "0.002", True),
}


def forward_date(at):
    return aware_datetime(at) >= aware_datetime(KNOWN_AT)


def exact_variant(key):
    return (isinstance(key, (tuple, list)) and len(key) == 5
            and isinstance(key[0], str) and SYMBOL.fullmatch(key[0]) is not None
            and key[1] in FAMILIES and tuple(key[2:4]) == ("BYMA", "ARS")
            and key[4] == ("INMEDIATA" if key[1] == "OPCIONES" else "A-24HS"))


def scope_error(key):
    if key[2] != "BYMA":
        return "IOL_PUBLIC_SECONDARY_COST_VENUE_UNVERIFIED"
    if key[3] != "ARS":
        return "IOL_PUBLIC_SECONDARY_COST_CURRENCY_UNVERIFIED"
    if key[4] != ("INMEDIATA" if key[1] == "OPCIONES" else "A-24HS"):
        return "IOL_PUBLIC_SECONDARY_COST_SETTLEMENT_UNVERIFIED"
    return "IOL_PUBLIC_SECONDARY_COST_SCOPE_UNVERIFIED"


def manifest():
    rows = {}
    for family, (gold, platinum, black, rights, vat) in _TABLE.items():
        rows[family] = {
            "commission_scenarios": {"GOLD": gold, "PLATINUM": platinum, "BLACK": black},
            "secondary_rights_fraction": rights, "rights_vat": vat,
            "commission_vat_paper_assumption": vat,
            "no_rebate_leg_scenarios": {
                tier: str((Decimal(rate) + Decimal(rights)) * (Decimal("1.21") if vat else 1))
                for tier, rate in (("GOLD", gold), ("PLATINUM", platinum), ("BLACK", black))},
        }
    return {
        "schema": SCHEMA, "known_at": KNOWN_AT, "effective_at": KNOWN_AT,
        "scope": {
            "debt": "NATIVE_ARS_BYMA_SECONDARY_T1_PUBLIC_BONDS_ON_TREASURY_LETRAS",
            "options": "NATIVE_ARS_BYMA_T0_PRIVATE_EQUITY_CEDEAR_PREMIUM_EXISTING_STRATEGY_ONLY",
        },
        "source_evidence": {
            "iol": {
                "source": "https://www.invertironline.com/tarifas", "observed_at": IOL_OBSERVED_AT,
                "raw_sha256": "31a8948f7910eec039d597159982f88c0f5fd24c0da887d02696526fd0b3b46b",
                "normalized_text_sha256": "277dbe63e14f722cafbae5a84a38c1a5b904032e2e6963955a63590e492c6b47",
                "artifact_url": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51971857796/artifacts/17920364918",
                "zip_sha256": "2b57d234338753f599384943ff824fd136f1e5148f2d4260aff52b47a5cac41c",
                "commission_tax_basis": "GENERAL_VAT_EXCEPT_EXEMPT_INSTRUMENTS",
                "option_rights_public_row": "S_AND_P_MERVAL_ONLY_NOT_GENERIC_SERIES_AUTHORITY",
                "custody": "ADDITIONAL_UNQUANTIFIED",
            },
            "byma": {
                "source": "https://cdn.prod.website-files.com/6697a441a50c6b926e1972e0/6b0f323b1bdd72ff36cc5e6e_BYMA-Derechos-Mercado-sobre-Operaciones-upload-2026-12-01.pdf",
                "observed_at": BYMA_OBSERVED_AT,
                "pdf_sha256": "eedef8ae7ef3590ac86349cff464701bc15b003e21241d8ae79c90490abc4af9",
                "text_sha256": "0c60256dad23db7c1de90934e303261c045c57ea24ecfe3a0627d08e4e63c7f1",
                "artifact_url": "https://github.com/mbalbo2023/Porota-trading/actions/runs/51972587827/artifacts/17921755969",
                "zip_sha256": "36dc8db3611820f223f752dce4f71875f0fbba944bd88aac4fb369454b68159d",
                "rights_tax_basis": "PUBLIC_SECURITIES_AND_ON_EXEMPT",
                "private_cedear_option_rights_basis": "PREMIUM_ONLY_NOT_EXERCISE_OR_PUBLIC_OPTION",
                "usd_rights_base": "ARS_BNA_PRIOR_DAY_SELLER_CLOSE_NOT_BOUND",
            },
        },
        "families": rows,
        "assumptions": {
            "scenario": "GOLD", "account_terms_verified": False,
            "historical_effective_date_verified": False, "cost_upper_bound_proved": False,
            "commission_tax": "EXEMPT_DEBT_PAPER_CONVENTION_NOT_FISCAL_OR_ACCOUNT_ATTESTATION",
            "debt_scope_requires_independent_nominal_and_issuer_evidence": True,
            "options_scope_requires_independent_effective_series_and_private_underlying": True,
            "rights_are_not_double_counted": True,
            "minimum_and_extra_components": "EXPLICIT_MODEL_ZERO_NOT_ACCOUNT_TERMS",
            "custody": "EXCLUDED_UNKNOWN_NOT_ACCOUNT_ATTESTED",
            "rebate": "NONE_NO_EXACT_CLIENT_FEE_RECEIPT",
            "fx": "ARS_ONLY_NO_CROSS_CURRENCY_RIGHTS_BINDING",
        },
        "paper_only": True, "entry_authority": False, "real_routes_used": [],
    }


@lru_cache(maxsize=1)
def _digest():
    return sha256(json.dumps(manifest(), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _terms(key, supported):
    family, currency = key[1], key[3]
    gold, _, _, rights, vat = _TABLE[family]
    option = family == "OPCIONES"
    return dict(
        family=family, currency=currency, policy_version=SCHEMA,
        effective_at=KNOWN_AT, known_at=KNOWN_AT,
        source="PAPER:IOL_BYMA_PUBLIC_SECONDARY_GOLD_SCENARIO:" + _digest(),
        commission=Decimal(gold) if supported else None,
        rights=Decimal(0 if option else rights) if supported else None,
        clearing=Decimal(0) if supported else None,
        premium_rights=Decimal(rights if option else 0) if supported else None,
        vat=Decimal(".21") if supported else None,
        commission_vat=vat if supported else None,
        rights_vat=(vat and not option) if supported else None,
        clearing_vat=False if supported else None,
        premium_rights_vat=option if supported else None,
        minimum_commission=Decimal(0) if supported else None, tiers=() if supported else None,
        rebate_policy="NONE" if supported else None, fee_currency=currency,
        fx_rate=Decimal(1) if supported else None,
        fx_source="IDENTITY_SAME_SIMULATED_LEDGER_CURRENCY" if supported else None,
        fee_quantum=Decimal(".01"), rounding="ROUND_HALF_EVEN",
        market_data_identity=tuple(key), fee_assumption_basis=BASIS if supported else UNSUPPORTED_BASIS)


def validate_contract(contract):
    key = contract.market_data_identity
    if (not isinstance(key, tuple) or len(key) != 5 or key[1] not in FAMILIES):
        raise ValueError("IOL_SECONDARY_COST_POLICY_IDENTITY_INVALID")
    expected = _terms(key, exact_variant(key))
    expected.update(scope="EXPLICIT_PAPER_ASSUMPTIONS", account_terms="NO_VERIFICADO")
    if any(getattr(contract, field) != value for field, value in expected.items()):
        raise ValueError("IOL_SECONDARY_COST_POLICY_OR_SCOPE_CHANGED")


def cost_contract(key, at):
    from rc6_performance.costs import VersionedPaperCostContract
    if not forward_date(at):
        raise ValueError("COST_POLICY_NOT_KNOWN_OR_EFFECTIVE")
    if (not isinstance(key, (list, tuple)) or len(key) != 5
            or not all(isinstance(value, str) and value for value in key)
            or key[1] not in FAMILIES):
        raise ValueError("IOL_PUBLIC_SECONDARY_COST_IDENTITY_UNVERIFIED")
    return VersionedPaperCostContract(**_terms(key, exact_variant(key)))


def native_debt_review_cost(identity, at):
    """Current native reviewed fee digest, keeping earlier schema-1 replay."""
    from rc6_performance.costs import paper_cost_contract
    return paper_cost_contract(identity[1], identity[3], at, symbol=identity[0],
        market=identity[2], settlement=identity[4],
        market_data_channel="IOL_REST" if forward_date(at) else None)

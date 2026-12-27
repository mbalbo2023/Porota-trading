"""Exact PPI -> A3 standard DLR contract policy for PAPER futures.

Scope is deliberately narrow: standard monthly DLR 2026 identities only.
No spread/suffix variant is inferred, no broker margin is invented, and no
real-order route is exposed. Contract size/quotation/financial settlement and
the 2026 DLR expiry calendar come from current A3 documentation. Porota's
100% notional reserve is an internal PAPER policy, not a broker margin claim.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time
from decimal import Decimal
import hashlib
import json
import re
from typing import Mapping
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, decimal_value, utc_microseconds
from rc6_multisource_discovery import canonical_market, canonical_settlement


# Exact archival API aliases; only historical provider derivation stays here.
from rc6_a3_future_contract_policy import (
    A3_TZ, STANDARD_DLR, DLR_2026_EXPIRY_DAYS, VISOR_DLR_EXPIRY_DAYS,
    VISOR_CONTRACT_SOURCE, VISOR_CONTRACT_KNOWN_AT, A3_DLR_SOURCE_REF,
    A3_DLR_PRICE_TICK_SOURCE, A3_DLR_PRICE_TICK_KNOWN_AT,
    PAPER_OPEN, PAPER_CLOSE, PAPER_NO_ENTRY_MINUTES, PAPER_EXIT_MINUTES,
    _BCRA_2026_CONSERVATIVE_NO_ENTRY, standard_dlr_terms, future_contract_terms,
    standard_dlr_cem_symbol, paper_session_state, admission_error, exit_due,
    assert_paper_only_invariants,
)

EXTERNAL_EVIDENCE_SCHEMA = "rc6.a3.dlr.external-evidence-review.v1"
MAX_EXTERNAL_EVIDENCE_BYTES = 262_144
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_FORBIDDEN_EXTERNAL_AUTHORITY = frozenset({
    "real_order_id", "broker_order_id", "cash_posted", "margin_posted",
    "paper_settlement_authorized", "paper_margin_authorized", "real_routes_used",
})
PAPER_ONLY = True
ENTRY_AUTHORITY = False
REAL_ROUTES_USED = ()


@dataclass(frozen=True)
class DlrExternalEvidenceReview:
    """Offline source/PIT diagnostic, never clearing, margin or exit rights."""

    status: str
    reason_code: str
    identity_matched: bool = False
    source_kind: str | None = None
    paper_only: bool = True
    entry_authority: bool = False
    paper_settlement_authorized: bool = False
    paper_margin_authorized: bool = False
    real_routes_used: tuple = ()


def _external_hold(reason):
    return DlrExternalEvidenceReview("BLOQUEADO", reason)


def _raw(row):
    value = row.get("metadata_json")
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _upper(value):
    return str(value or "").strip().upper()


def standard_dlr_future_evidence(row):
    """Build a contract only from exact current PPI identity + A3 static rules."""
    raw = _raw(row)
    if (row.get("status") != "AVAILABLE"
            or _upper(row.get("instrument_type")) != "FUTUROS"
            or str(row.get("capability") or "") != "NEEDS_FUTURES_MARGIN_AND_CONTRACT"
            or canonical_market(row.get("market")) != "A3"
            or _upper(row.get("currency")) != "ARS"
            or canonical_settlement(row.get("settlement"), "FUTUROS") != "INMEDIATA"
            or _upper(raw.get("_discovery_source")) != "PPI_PRIMARY"
            or raw.get("_contract_conflicts")):
        return None
    terms = standard_dlr_terms(row.get("ticker"))
    if not terms:
        return None
    return {
        "cash_multiplier": "1000",
        "paper_quantity_min": "1",
        "paper_quantity_step": "1",
        "broker_minimum_quantity": "NO_VERIFICADO",
        "broker_quantity_step": "NO_VERIFICADO",
        **terms,
        "contract_size": "USD 1000",
        "quotation_basis": "ARS_PER_USD",
        "settlement_type": "FINANCIAL_CASH_SETTLEMENT",
        "series_policy": "STANDARD_MONTHLY_DLR_2026_ONLY",
        "price_tick_historical_effectivity": "NO_VERIFICADO",
        "settlement_price_rule": "REQUIRES_DESIGNATED_SOURCE_RULE_PER_SERIES_AND_DATE",
        "broker_calendar_halts_limits": "NO_VERIFICADO",
        "paper_margin_policy": "CONSERVATIVE_NOTIONAL_RATE",
        "paper_margin_rate": "1",
        "broker_margin_requirement": "NO_VERIFICADO_DYNAMIC",
        "paper_side_scope": "LONG_ONLY_V1",
        "policy_scope": "PRODUCTION_PAPER_SIMULATION_ONLY",
        "readiness_guard": (
            "EXACT_CURRENT_PPI_PRIMARY_IDENTITY+STANDARD_DLR_2026+"
            "A3_STATIC_CONTRACT+FULL_NOTIONAL_PAPER_RESERVE"
        ),
    }


def review_dlr_external_reference(row, reference, *, source_bytes, as_of):
    """Replay a claimed A3/clearing notice against exact, known DLR terms.

    Even matching source bytes and point-in-time fields cannot authenticate a
    provider or establish settlement/margin rights: mocks, archived documents,
    and real notices all remain ``NO_VERIFICADO`` until the separate release
    and accounting owners provide their own authorizations. No ledger access.
    Unknown 2027/variant series are NEVER promoted by this diagnostic.
    """
    try:
        at = aware_datetime(as_of)
    except (ValueError, TypeError, OverflowError):
        return _external_hold("FUTURE_EVIDENCE_AS_OF_INVALID")
    terms = standard_dlr_future_evidence(row) if isinstance(row, Mapping) else None
    if terms is None:
        return _external_hold("FUTURE_SERIES_OR_PPI_IDENTITY_UNVERIFIED")
    # Static price-grid evidence only became available at its retrieval time;
    # replaying an earlier date may not borrow that future knowledge.
    if utc_microseconds(at) < utc_microseconds(terms["price_tick_known_at"]):
        return _external_hold("FUTURE_STATIC_TERMS_NOT_KNOWN_AT_PIT")
    if not isinstance(reference, Mapping) or reference.get("schema") != EXTERNAL_EVIDENCE_SCHEMA:
        return _external_hold("FUTURE_EXTERNAL_EVIDENCE_SCHEMA_UNVERIFIED")
    if any(name in reference for name in _FORBIDDEN_EXTERNAL_AUTHORITY):
        return _external_hold("FUTURE_REFERENCE_ECONOMIC_AUTHORITY_FORBIDDEN")
    if (reference.get("source") != "A3_ARGENTINA_CLEARING_OFFICIAL"
            or not isinstance(reference.get("source_reference"), str)
            or not reference["source_reference"].strip()):
        return _external_hold("FUTURE_EXTERNAL_SOURCE_UNVERIFIED")
    digest = reference.get("document_sha256")
    if (not isinstance(digest, str) or not _SHA256.fullmatch(digest)
            or not isinstance(source_bytes, bytes)
            or not 0 < len(source_bytes) <= MAX_EXTERNAL_EVIDENCE_BYTES
            or hashlib.sha256(source_bytes).hexdigest() != digest):
        return _external_hold("FUTURE_EXTERNAL_SOURCE_BYTES_MISMATCH")
    identity = reference.get("identity")
    if not isinstance(identity, Mapping):
        return _external_hold("FUTURE_EXTERNAL_SERIES_IDENTITY_UNVERIFIED")
    expected = {"ticker": _upper(row.get("ticker")), "family": "FUTUROS",
                "market": "A3", "currency": "ARS", "settlement": "INMEDIATA",
                "underlying": "DOLAR_A3500", "contract_size": "USD 1000",
                "settlement_type": "FINANCIAL_CASH_SETTLEMENT"}
    if any(identity.get(name) != value for name, value in expected.items()):
        return _external_hold("FUTURE_EXTERNAL_SERIES_IDENTITY_MISMATCH")
    try:
        if (decimal_value(identity.get("cash_multiplier"), "DLR multiplier", positive=True)
                != Decimal("1000")
                or utc_microseconds(identity.get("expires_at"))
                != utc_microseconds(terms["expires_at"])):
            return _external_hold("FUTURE_EXTERNAL_CONTRACT_TERMS_MISMATCH")
        effective = utc_microseconds(reference.get("effective_at"))
        published = utc_microseconds(reference.get("published_at"))
        received = utc_microseconds(reference.get("received_at"))
    except (ValueError, TypeError, OverflowError):
        return _external_hold("FUTURE_EXTERNAL_TERMS_OR_CLOCK_INVALID")
    if any(value is None for value in (effective, published, received)):
        return _external_hold("FUTURE_EXTERNAL_TERMS_OR_CLOCK_INVALID")
    if not effective <= published <= received <= utc_microseconds(at):
        return _external_hold("FUTURE_EXTERNAL_PIT_SEQUENCE_INVALID")
    kind = reference.get("kind")
    try:
        if kind == "FINAL_SETTLEMENT_PRICE":
            if effective < utc_microseconds(terms["expires_at"]):
                return _external_hold("FUTURE_FINAL_SETTLEMENT_BEFORE_EXPIRY")
            if (reference.get("price_rule") != "PRESERVE_PUBLISHED_DECIMAL"
                    or reference.get("price_currency") != "ARS_PER_USD"):
                return _external_hold("FUTURE_SETTLEMENT_PRICE_RULE_UNVERIFIED")
            decimal_value(reference.get("official_settlement_price"),
                          "DLR official settlement", positive=True)
        elif kind == "MARGIN_SCHEDULE":
            if reference.get("margin_currency") != "ARS":
                return _external_hold("FUTURE_MARGIN_CURRENCY_UNVERIFIED")
            decimal_value(reference.get("official_margin_per_contract"),
                          "DLR official margin", positive=True)
        else:
            return _external_hold("FUTURE_EXTERNAL_EVIDENCE_KIND_UNKNOWN")
    except (ValueError, TypeError, OverflowError):
        return _external_hold("FUTURE_EXTERNAL_ECONOMIC_VALUE_INVALID")
    return DlrExternalEvidenceReview(
        "NO_VERIFICADO", "FUTURE_EXTERNAL_AUTHENTICATION_AND_CLEARING_REQUIRED",
        identity_matched=True, source_kind=kind)



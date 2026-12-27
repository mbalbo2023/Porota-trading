"""Pinned fixed-income terms and exact point-in-time eligibility.

Consumes supplied receipts/archive only, never calls a provider, engine,
entry model or executes orders. One owner shared by native acquisition
and the native PAPER contract. Dated identities and historical bytes are
unchanged; blockers emitted by PAPER use native model codes.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from bs_instrument_contracts import CASH_CURRENCIES, aware_datetime, decimal_value
from rc6_iol_identity_primitives import SYMBOL, iol_payment_currency
from rc6_iol_debt_nominals import valid_nominal_provenance
from rc6_multisource_discovery import canonical_family, canonical_market, canonical_settlement
import rc6_fixed_income_paper_issuer as debt_issuer


MARKET_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_market_20261205.json")
MARKET_SHA256 = "7b228cf1dc73714539745556c9d02a127d7afb4b425eddcb2e6b9511bfe35af3"
SCHEDULE_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_coverage_20261205.json")
SCHEDULE_SHA256 = "2c2f83399cd2b45249713e804182513760e33f12082fad5bfa883ba4968c412e"
SUPPLEMENT_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_coverage_20261212.json")
SUPPLEMENT_SHA256 = "c7df5a96ef3c190c86ecf919f46fb790b5fc31f10b15b3f04977524575f628cc"
ADAPTIVE_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_adaptive_20261212.json")
ADAPTIVE_SHA256 = "2b8684e38584f550f4435a27b16fa9b33ea4272a855d1ce20cafd85a7874ffcf"
REVIEW_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_coverage_20261213.json")
REVIEW_SHA256 = "d0cda32a24c18935041d74cbfdbbe40ffc937586e35adb6779b0b838ae3a12d1"
QUOTE_RECOVERY_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_coverage_20261215.json")
QUOTE_RECOVERY_SHA256 = "e1de1e1b141ee9e8b245a01ebe6786ecee4392ca6bd8f20f2edca74126502f74"
LECAP_FILE = (Path(__file__).parent / "reference_data/financial").joinpath("debt_schedule_lecap_20261215.json")
LECAP_SHA256 = "a1ab6ce829eb30d965f2fdd898cd4538ff4dc5d5f0038ae77dc59238793f63e1"
SUPPLEMENTS = ((SUPPLEMENT_FILE, SUPPLEMENT_SHA256), (ADAPTIVE_FILE, ADAPTIVE_SHA256),
               (REVIEW_FILE, REVIEW_SHA256), (QUOTE_RECOVERY_FILE, QUOTE_RECOVERY_SHA256),
               (LECAP_FILE, LECAP_SHA256))
FAMILIES = ("BONOS", "LETRAS", "OBLIGACIONES")


_FLOW_CONFLICTS = {
    "TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH": "FI_MODEL_IOL_PRINCIPAL_RESIDUAL_MISMATCH",
    "TERMINAL_FLOW_UNVERIFIED": "FI_MODEL_IOL_FINAL_PAYMENT_MATURITY_MISMATCH",
    "MATURITY_MISMATCH": "FI_MODEL_IOL_MATURITY_MISMATCH",
    "FLOW_UNIT_MISMATCH": "FI_MODEL_FLOW_UNITS_UNVERIFIED",
    "FLOW_BALANCE_CONSERVATION_INVALID": "FI_MODEL_IOL_BALANCE_CONSERVATION_INVALID",
    "FLOW_COMPONENT_MISMATCH": "FI_MODEL_IOL_FLOW_COMPONENT_MISMATCH",
    "FLOW_TOTAL_MISMATCH": "FI_MODEL_IOL_FLOW_TOTAL_MISMATCH",
    "FLOW_DATE_OR_PERIOD_MISMATCH": "FI_MODEL_IOL_FLOW_DATE_OR_PERIOD_MISMATCH",
    "FLOW_PERIOD_SEQUENCE_INVALID": "FI_MODEL_IOL_FLOW_PERIOD_SEQUENCE_INVALID",
    "FLOW_DATE_OUTSIDE_CONTRACT": "FI_MODEL_IOL_FLOW_DATE_OUTSIDE_CONTRACT",
    "FLOW_SETTLEMENT_MISMATCH": "FI_MODEL_IOL_FLOW_SETTLEMENT_MISMATCH",
    "FLOW_SINGLE_PAYMENT_UNVERIFIED": "FI_MODEL_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED",
}


# Only the finite reason set published in the pinned dated schedule assets.
# Do not mutate the archive, recalculate its digest or apply this map to an
# untrusted provider error. Reject an unknown archival code without granting
# a new schedule or promoting it to a recognized conflict.
_DATED_REASON_CODES = {
    "FI_SHADOW_IOL_FINAL_PAYMENT_MATURITY_MISMATCH": "FI_MODEL_IOL_FINAL_PAYMENT_MATURITY_MISMATCH",
    "FI_SHADOW_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED": "FI_MODEL_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED",
    "FI_SHADOW_IOL_MATURITY_MISMATCH": "FI_MODEL_IOL_MATURITY_MISMATCH",
    "FI_SHADOW_IOL_ONE_NOMINAL_UNAVAILABLE": "FI_MODEL_IOL_ONE_NOMINAL_UNAVAILABLE",
    "FI_SHADOW_IOL_PRINCIPAL_RESIDUAL_MISMATCH": "FI_MODEL_IOL_PRINCIPAL_RESIDUAL_MISMATCH",
    "FI_SHADOW_IOL_PROJECTION_NOT_FOUND": "FI_MODEL_IOL_PROJECTION_NOT_FOUND",
    "FI_SHADOW_PROVIDER_ANALYTICS_UNAVAILABLE": "FI_MODEL_PROVIDER_ANALYTICS_UNAVAILABLE",
    "FI_SHADOW_PROVIDER_CER_PAYMENT_UNVERIFIED": "FI_MODEL_PROVIDER_CER_PAYMENT_UNVERIFIED",
    "FI_SHADOW_PROVIDER_FLOW_BALANCE_CONSERVATION_INVALID": "FI_MODEL_PROVIDER_FLOW_BALANCE_CONSERVATION_INVALID",
    "FI_SHADOW_PROVIDER_FLOW_DATE_OR_PERIOD_MISMATCH": "FI_MODEL_PROVIDER_FLOW_DATE_OR_PERIOD_MISMATCH",
    "FI_SHADOW_PROVIDER_FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED": "FI_MODEL_PROVIDER_FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED",
    "FI_SHADOW_PROVIDER_QUOTE_UNIT_UNAVAILABLE": "FI_MODEL_PROVIDER_QUOTE_UNIT_UNAVAILABLE",
    "FI_SHADOW_PROVIDER_SIMULATION_UNAVAILABLE": "FI_MODEL_PROVIDER_SIMULATION_UNAVAILABLE",
    "FI_SHADOW_PROVIDER_TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH": "FI_MODEL_PROVIDER_TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH",
}


def _archived_reason(receipt):
    reason = receipt.get("reason") if receipt else None
    if not reason:
        return None
    return _DATED_REASON_CODES.get(reason, "FI_MODEL_ARCHIVED_REJECTION_UNRECOGNIZED")


_INCOMPLETE_REVIEW = frozenset({
    "LOT_UNIT_UNVERIFIED", "SIMULATED_NOMINALS_UNVERIFIED", "PAYMENT_CURRENCY_UNVERIFIED",
    "CAPTURE_CLOCK_UNVERIFIED", "CALCULATION_CLOCK_UNVERIFIED", "CALCULATION_COHORT_MISMATCH",
    "FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED", "FLOW_ROW_INVALID", "FLOW_EVIDENCE_INCOMPLETE",
})


def _number(value):
    try:
        return decimal_value(value, "FI_MODEL_INPUT", positive=True)
    except ValueError:
        raise ValueError("FI_MODEL_NUMERIC_INPUT_INVALID") from None



def _maturity_day(raw):
    try:
        return date.fromisoformat(str(raw)[:10]).isoformat()
    except ValueError:
        raise ValueError("FI_MODEL_MATURITY_DATE_UNVERIFIED") from None



@lru_cache(maxsize=1)
def _market():
    raw = MARKET_FILE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MARKET_SHA256:
        raise ValueError("FI_MODEL_MARKET_REFERENCE_DIGEST")
    return json.loads(raw)



def _source_date(raw):
    try:
        return aware_datetime(raw).astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("FI_MODEL_CLOCK_OUT_OF_RANGE") from None



@lru_cache(maxsize=1 + len(SUPPLEMENTS))
def _coverage(path=SCHEDULE_FILE, digest=SCHEDULE_SHA256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("FI_MODEL_SCHEDULE_REFERENCE_DIGEST")
    result = {}
    for row in json.loads(raw)["instruments"]:
        if _archived_reason(row) == "FI_MODEL_ARCHIVED_REJECTION_UNRECOGNIZED":
            raise ValueError("FI_MODEL_ARCHIVED_REJECTION_UNRECOGNIZED")
        key = tuple(row["identity"])
        if key in result:
            raise ValueError("FI_MODEL_SCHEDULE_AMBIGUOUS")
        result[key] = {**row, "schedule_sha256": digest}
    return result



def _coverage_at(at):
    """A later provider lookup cannot retroactively fill an earlier decision."""
    coverage = _coverage().copy()
    for path, digest in SUPPLEMENTS:
        for key, row in _coverage(path, digest).items():
            known = _source_date(row["known_at"])
            prior = coverage.get(key)
            if known > at or (prior and _source_date(prior["known_at"]) > known):
                continue
            # An unavailable endpoint is not a contradiction of prior economics.
            if ("record" in row or not prior or "record" not in prior
                    or _archived_reason(row) in _FLOW_CONFLICTS.values()):
                coverage[key] = row
    return coverage



def _key(row):
    term = row.get("settlement")
    return (row.get("ticker"), canonical_family(row.get("instrument_type")), canonical_market(row.get("market")),
            str(row.get("currency") or ""), canonical_settlement(term) if term else "")



def _receipt_groups(snapshot, at):
    keys, routes = {}, {}
    for row in snapshot.get("records", ()) or ():
        if not isinstance(row, dict):
            continue
        key = _key(row)
        if key[1] not in FAMILIES or not isinstance(key[0], str) or not SYMBOL.fullmatch(key[0]):
            continue
        try:
            if row.get("observed_at") and _source_date(row["observed_at"]) > at:
                continue
        except ValueError:
            pass  # Keep the candidate visible with its clock blocker.
        # A book request carries only symbol, venue and term. Conflicting cash
        # currencies or families on that route cannot be selected by the request.
        route = key[0], key[2], key[4]
        keys[key] = route
        routes.setdefault(route, []).append(row)
    return {key: routes[route] for key, route in keys.items()}



class _RejectedSchedule(ValueError):
    """An explicit provider conflict supersedes an older, positive schedule."""

    def __init__(self, reason, received):
        super().__init__(reason)
        self.received = received



def _schedule(matched, source, key, fallback, at, *, receipt=None):
    """Enforce issuer checks on the selected receipt, including archived and prior terms."""
    if fallback and len(matched) == 1:
        try:
            debt_issuer.check_terms(key, fallback, at)
        except debt_issuer.IssuerConflict:
            # A wrong maturity must not permanently veto its own repair.
            # Require a complete newer receipt rather than borrowing any
            # price basis, lot, maturity or payment from the rejected one.
            analytics = matched[0].get("fixed_income_analytics")
            flows = analytics.get("flows") if isinstance(analytics, dict) else None
            if isinstance(flows, dict) and flows:
                received = _source_date(flows.get("received_at"))
                if _source_date(fallback["known_at"]) < received <= at:
                    if _key(matched[0]) != key:
                        raise ValueError("FI_MODEL_SCHEDULE_IDENTITY_MISMATCH")
                    fallback = None
    terms = _provider_schedule(matched, source, key, fallback, at, receipt=receipt)
    if (receipt and _archived_reason(receipt) in _FLOW_CONFLICTS.values()
            and tuple(receipt["identity"]) == key and _source_date(receipt["known_at"]) <= at):
        # Republishing the same disputed maturity cannot clear a conflict.
        # A later collection time cannot refresh an older flow receipt either.
        reviewed = _source_date(receipt["known_at"])
        received = _source_date(terms["known_at"])
        if terms is not fallback and matched:
            received = _source_date(matched[0]["fixed_income_analytics"]["flows"]["received_at"])
        if (received <= reviewed or
                (receipt.get("analytics_maturity_date") and
                 receipt["analytics_maturity_date"] == terms["maturity"])):
            raise _RejectedSchedule(_archived_reason(receipt), reviewed)
    return debt_issuer.check_terms(key, terms, at)



def _provider_schedule(matched, source, key, fallback, at, *, receipt=None):
    """Prefer an exact, later reconciled MCP schedule when the mounted collector supplies one."""
    if not matched:
        if fallback is None:
            raise ValueError("FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED")
        return fallback
    if len(matched) != 1:
        raise ValueError("FI_MODEL_SCHEDULE_AMBIGUOUS")
    observed = None
    if matched[0].get("observed_at") is not None:
        try:
            observed = _source_date(matched[0]["observed_at"])
        except ValueError:
            raise ValueError("FI_MODEL_CONTRACT_CLOCK_REQUIRED") from None
    analytics = matched[0].get("fixed_income_analytics") or {}
    if not isinstance(analytics, dict):
        raise ValueError("FI_MODEL_FLOW_UNITS_UNVERIFIED")
    flows = analytics.get("flows") or {}
    if not flows:
        conflict = _FLOW_CONFLICTS.get(analytics.get("provider_flow_reason"))
        if conflict and analytics.get("provider_flow_status") == "NO_VERIFICADO":
            if (matched[0].get("source") != "IOL_COMPLEMENTARY" or
                    matched[0].get("transport", source) != "IOL_MCP"):
                raise ValueError("FI_MODEL_FLOW_PROVENANCE_UNVERIFIED")
            received = _source_date(analytics.get("provider_flow_received_at") or observed)
            if received <= at and (not fallback or received >= _source_date(fallback["known_at"])):
                raise _RejectedSchedule(conflict, received)
        if fallback is None:
            # A negative review can explain a missing schedule. It cannot
            # replace a verified schedule or override an explicit conflict.
            code = analytics.get("provider_flow_reason")
            if (isinstance(code, str) and code in _INCOMPLETE_REVIEW and observed is not None
                    and analytics.get("provider_flow_status") == "NO_VERIFICADO"
                    and _key(matched[0]) == key and matched[0].get("source") == "IOL_COMPLEMENTARY"
                    and matched[0].get("transport", source) == "IOL_MCP"):
                try:
                    received = _source_date(analytics.get("provider_flow_received_at"))
                    captured = max(observed, received)
                except (TypeError, ValueError, OverflowError):
                    captured = None
                earlier = receipt and _source_date(receipt["known_at"]) <= at
                if (captured and captured <= at and (not earlier or (
                        _archived_reason(receipt) not in _FLOW_CONFLICTS.values()
                        and _source_date(receipt["known_at"]) < received))):
                    raise _RejectedSchedule("FI_MODEL_PROVIDER_" + code, captured)
            raise ValueError("FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED")
        return fallback
    if (matched[0].get("source") != "IOL_COMPLEMENTARY" or
            matched[0].get("transport", source) != "IOL_MCP"):
        raise ValueError("FI_MODEL_FLOW_PROVENANCE_UNVERIFIED")
    if (not isinstance(flows, dict) or analytics.get("provider_flow_status") != "RECONCILED_PROVIDER_CALCULATION" or
            not valid_nominal_provenance(analytics, matched[0].get("financial_contract_v17")) or
            flows.get("unit") != "CASH_PER_NOMINAL" or flows.get("entry_authority") is not False):
        raise ValueError("FI_MODEL_FLOW_UNITS_UNVERIFIED")
    received = _source_date(flows.get("received_at"))
    known = max(observed, received) if observed else received
    if known > at:
        if fallback is None:
            raise ValueError("FI_MODEL_TERMS_NOT_KNOWN")
        return fallback
    if fallback and received <= _source_date(fallback["known_at"]):
        return fallback
    earliest = _source_date(flows.get("source_at"))
    clocks = [_source_date(flows.get(k)) for k in ("analytics_calculated_at", "simulation_calculated_at")]
    if not earliest == min(clocks) <= max(clocks) <= received <= earliest + timedelta(days=1):
        raise ValueError("FI_MODEL_FLOW_CLOCK_INVALID")
    rows = flows.get("value")
    if not isinstance(rows, list) or not 0 < len(rows) <= 250:
        raise ValueError("FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED")
    currency = flows.get("payment_currency")
    stated = analytics.get("simulation_payment_currency")
    provider_currency = analytics.get("provider_payment_currency")
    if (currency not in CASH_CURRENCIES or (stated is not None and stated != currency)
            or (provider_currency is not None and iol_payment_currency(provider_currency) != currency)):
        raise ValueError("FI_MODEL_FLOW_CURRENCY_UNVERIFIED")
    if fallback is None:
        if observed is None:
            raise ValueError("FI_MODEL_CONTRACT_CLOCK_REQUIRED")
        if not isinstance(matched[0].get("financial_contract_v17"), dict) or not matched[0]["financial_contract_v17"]:
            raise ValueError("FI_MODEL_QUOTE_BASIS_UNVERIFIED")
        if stated != currency:
            raise ValueError("FI_MODEL_FLOW_CURRENCY_UNVERIFIED")
        maturity = _maturity_day(analytics.get("maturity_date"))
        lot = _number(matched[0].get("units_per_lot"))
        if lot != lot.to_integral_value() or lot > 1000000:
            raise ValueError("FI_MODEL_LOT_MISMATCH")
        fallback = {"lot": lot, "maturity": maturity, "flows": [{"currency": currency}]}
    try:
        days = [date.fromisoformat(row["payment_date"]) for row in rows]
    except (TypeError, KeyError, ValueError):
        raise ValueError("FI_MODEL_FLOW_CONFLICT") from None
    if (days != sorted(set(days)) or days[-1].isoformat() != fallback["maturity"] or
            currency != fallback["flows"][0]["currency"] or
            any(row.get("currency") != currency or _number(row["amount"]) <= 0 for row in rows)):
        raise ValueError("FI_MODEL_FLOW_CONFLICT")
    result = {**fallback, "flows": rows, "known_at": known.isoformat(), "source_at": earliest.isoformat(),
              "isin": matched[0].get("isin") or analytics.get("isin"),
              "reference": "IOL_FAMILY_REFERENCE:" + key[0] + ":" + received.isoformat()}
    # Coupon geography and yields belong to their source trading series.
    # Drop any dated yield when the new observation does not support it.
    tir = analytics.get("model_tir") if analytics.get("simulation_symbol") == key[0] else None
    result.update(provider_payment_currency=analytics.get("provider_payment_currency", currency),
                  analytics_symbol=analytics.get("analytics_symbol", key[0]),
                  simulation_symbol=analytics.get("simulation_symbol", key[0]),
                  tir=tir, tir_at=flows.get("simulation_calculated_at") if tir is not None else None)
    contract = matched[0].get("financial_contract_v17")
    if contract:
        if not isinstance(contract, dict):
            raise ValueError("FI_MODEL_LOT_MISMATCH")
        proof = contract.get("fixed_income_evidence") or {}
        if (not isinstance(proof, dict) or
                any(proof.get(k) is None for k in ("iol_lot_price", "iol_unit_price", "amount_invested_ars"))):
            raise ValueError("FI_MODEL_QUOTE_BASIS_UNVERIFIED")
        lot = fallback["lot"]
        if (tuple(contract.get(k) for k in ("family", "market", "currency", "settlement")) != tuple(key[1:]) or
                _number(contract.get("cash_multiplier")) * lot != 1 or
                proof.get("quote_basis") != "EXPLICIT_IOL_LOT_PRICE_WITH_UNIT_PRICE_CROSSCHECK" or
                _number(proof.get("quote_basis_nominal")) != lot):
            raise ValueError("FI_MODEL_LOT_MISMATCH")
        if _maturity_day(proof.get("maturity_date")) != result["maturity"]:
            raise ValueError("FI_MODEL_FLOW_CONFLICT")
        for field in ("minimum_quantity", "quantity_step"):
            value = contract.get(field)
            if value is None and contract.get("paper_quantity_policy") == "ONE_NOMINAL_SIMULATION_UNIT":
                value = 1
            if value is None:
                raise ValueError("FI_MODEL_QUANTITY_RULE_UNVERIFIED")
            value = _number(value)
            if value != value.to_integral_value():
                raise ValueError("FI_MODEL_QUANTITY_RULE_UNVERIFIED")
            result[field] = value
        price = _number(proof.get("iol_lot_price"))
        unit = _number(proof.get("iol_unit_price"))
        if (abs(price / unit - lot) > lot * Decimal(".005") or
                abs(_number(proof.get("amount_invested_ars")) / unit - 1) > Decimal(".02")):
            raise ValueError("FI_MODEL_LOT_MISMATCH")
        result["anchor"] = str(price)
    return result



def _archived_schedule(receipt, key, at):
    if not receipt or "record" not in receipt or _source_date(receipt["known_at"]) > at:
        return None
    if tuple(receipt["identity"]) != key or _key(receipt["record"]) != key:
        raise ValueError("FI_MODEL_SCHEDULE_IDENTITY_MISMATCH")
    terms = _provider_schedule([receipt["record"]], "IOL_MCP", key, None, at)
    terms["reference"] = receipt.get("schedule_sha256", SCHEDULE_SHA256) + ":" + key[0]
    return terms

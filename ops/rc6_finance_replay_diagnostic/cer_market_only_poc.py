"""Offhost CER secondary-market window proof. No broker, DB, gateway or order.

Pinned issuer/negative-review receipts are genuine. Every GREEN case uses
synthetic entitlement and contract fixtures. This is never entry/exit authority.
"""
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
from pathlib import Path

import ak_byma_calendar as calendar
from bs_instrument_contracts import InstrumentContract, aware_datetime, decimal_value
from cf_sale_settlement import conservative_unconfirmed_availability, modeled_sale_settlement_date
from co_market_sessions_hf6 import TZ, byma_paper_spot_open
from rc6_fixed_income_iol_evidence import iol_contract_reason
from rc6_fixed_income_paper_model import nominal_terms
from rc6_shadow_runtime import debt_execution as debt, debt_issuer

KEY = ("X29E7", "LETRAS", "BYMA", "ARS", "A-24HS")
CER_VETO = "FI_SHADOW_PROVIDER_CER_PAYMENT_UNVERIFIED"
FIXTURE_SCHEMA = "SYNTHETIC_TEST_ONLY.cer-entitlement.v1"
FIELDS = frozenset({"schema", "identity", "issuer_sha256", "known_at", "issuer_reference",
                    "schedule_complete", "payment_dates", "payment_currency",
                    "earliest_entitlement_boundary", "market_end"})


def fixture_contract():
    return InstrumentContract(KEY[0], KEY[1], KEY[3], KEY[2], KEY[4], Decimal(".01"),
                              Decimal(1), "OFFHOST_SYNTHETIC_CONTRACT_ONLY",
                              minimum_quantity=Decimal(1))


def _pinned(path, digest):
    if sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("CER_SOURCE_DIGEST_MISMATCH")


def issuer_market_profile(identity, contract, at):
    at = aware_datetime(at)
    identity = tuple(identity)
    if identity != KEY or iol_contract_reason(identity, contract):
        raise ValueError("CER_EXACT_CONTRACT_REQUIRED")
    _pinned(debt_issuer.DEC15_FILE, debt_issuer.DEC15_SHA256)
    _pinned(debt.LECAP_FILE, debt.LECAP_SHA256)
    ref, receipt = debt_issuer._known(identity, at), debt._coverage_at(at).get(identity)
    if not ref or not receipt:
        raise ValueError("CER_ISSUER_REFERENCE_NOT_KNOWN")
    # Only absence of the indexed amount is separable; contradictions veto.
    if (receipt.get("reason") != CER_VETO
            or receipt.get("issuer_reference_sha256") != ref["issuer_digest"]
            or ref["indexation"] != "CER" or ref["series"] != "LECER"
            or ref["payment_currency"] != identity[3]):
        raise ValueError("CER_ISSUER_CONTRACT_MISMATCH")
    lot = decimal_value(ref["quote_vn"], "issuer VN basis", positive=True)
    if lot * contract.cash_multiplier != 1:
        raise ValueError("CER_LOT_UNIT_MISMATCH")
    return {"identity": list(identity), "issuer_sha256": ref["issuer_digest"],
            "review_sha256": receipt["schedule_sha256"], "issuer_known_at": ref["known_at"],
            "issuer_reference": ref["sources"][0], "issue_date": ref["issue_date"],
            "maturity": ref["maturity"], "payment_currency": ref["payment_currency"],
            "lot_vn": str(lot), "indexation": "CER", "fixing_lag_business_days": ref["business_day_lag"],
            "payment_amount_status": CER_VETO, "payment_amount": None, "payments_booked": False}


def _settlement(at, identity):
    day = at.astimezone(TZ).date()
    if day.year not in calendar.ANIOS_AUDITADOS:
        raise ValueError("CER_CALENDAR_YEAR_UNVERIFIED")
    # Publication has date precision only; never infer same-day knowledge.
    if day <= calendar.CALENDARIO_ACTUALIZADO_EL:
        raise ValueError("CER_CALENDAR_NOT_KNOWN_AT_PIT")
    if not byma_paper_spot_open(at):
        raise ValueError("CER_SESSION_CLOSED")
    kw = dict(family=identity[1], market=identity[2], currency=identity[3])
    raw = modeled_sale_settlement_date(identity[4], at, **kw)
    boundary = conservative_unconfirmed_availability(identity[4], at, **kw)
    if not raw or boundary is None:
        raise ValueError("CER_SETTLEMENT_CALENDAR_UNVERIFIED")
    return date.fromisoformat(raw), boundary


def _review_fixture(raw, pin, profile, at):
    if raw is None:
        raise ValueError("CER_ENTITLEMENT_WINDOW_UNVERIFIED")
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 8192 or sha256(raw).hexdigest() != pin:
        raise ValueError("CER_ENTITLEMENT_FIXTURE_DIGEST_MISMATCH")
    obj = json.loads(raw)
    if not isinstance(obj, dict) or set(obj) != FIELDS:
        raise ValueError("CER_ENTITLEMENT_FIXTURE_SCHEMA_INVALID")
    if obj["schema"] != FIXTURE_SCHEMA:
        raise ValueError("CER_OFFHOST_FIXTURE_ONLY")
    if any(obj[k] != profile[k] for k in ("identity", "issuer_sha256", "issuer_reference", "payment_currency")):
        raise ValueError("CER_ENTITLEMENT_IDENTITY_UNVERIFIED")
    if not aware_datetime(profile["issuer_known_at"]) <= aware_datetime(obj["known_at"]) <= at:
        raise ValueError("CER_ENTITLEMENT_CLOCK_UNVERIFIED")
    if obj["schedule_complete"] is not True or obj["payment_dates"] != [profile["maturity"]]:
        raise ValueError("CER_SINGLE_PAYMENT_WINDOW_UNVERIFIED")
    cutoff, end = (date.fromisoformat(obj[k]) for k in ("earliest_entitlement_boundary", "market_end"))
    if not (date.fromisoformat(profile["issue_date"]) < min(cutoff, end)
            <= max(cutoff, end) <= date.fromisoformat(profile["maturity"])):
        raise ValueError("CER_ENTITLEMENT_BOUNDARY_CONFLICT")
    return cutoff, end


def diagnostic(identity, contract, entry_at, hard_exit_at, *, entitlement_fixture=None, fixture_sha256=None):
    """Hard deadline (not 30m review) and both modeled liquidations, no amount."""
    result = dict(schema="offhost.cer-secondary-window-proof.v1", state="HOLD", authority="OFFHOST_DIAGNOSTIC_ONLY",
                  entry_authority=False, sell_authority=False, forecast_verified=False, expected_net_exit=None,
                  payments_booked=False, paper_only=True, real_routes_used=[], real_orders_sent=0,
                  contract_basis="SYNTHETIC_OFFHOST" if getattr(contract, "metadata_source", "") ==
                  "OFFHOST_SYNTHETIC_CONTRACT_ONLY" else "CALLER_SUPPLIED_UNVERIFIED",
                  window_math_passed=False, entitlement_authority=False,
                  calendar_sha256=sha256(Path(calendar.__file__).read_bytes()).hexdigest())
    try:
        entry_at, hard_exit_at = map(aware_datetime, (entry_at, hard_exit_at))
        result.update(entry_at=entry_at.isoformat(), hard_exit_at=hard_exit_at.isoformat())
        if not entry_at < hard_exit_at or entry_at.astimezone(TZ).date() != hard_exit_at.astimezone(TZ).date():
            raise ValueError("CER_INTRADAY_HARD_DEADLINE_INVALID")
        profile = issuer_market_profile(identity, contract, entry_at)
        result["issuer_profile"] = profile
        entered, _ = _settlement(entry_at, identity)
        sold, boundary = _settlement(hard_exit_at, identity)
        result.update(entry_modeled_settlement_date=str(entered), sale_modeled_settlement_date=str(sold),
                      sale_conservative_boundary=boundary.isoformat(),
                      settlement_authority="EXISTING_PAPER_CALENDAR_MODEL_ONLY")
        if max(entered, sold) >= date.fromisoformat(profile["maturity"]):
            raise ValueError("CER_SETTLEMENT_REACHES_MATURITY")
        result["preliminary_settlement_precedes_maturity"] = True
        # Maturity alone is NOT an entitlement boundary. Strict prior dates;
        # same-day ex-date/payment/market termination is ambiguous.
        cutoff, end = _review_fixture(entitlement_fixture, fixture_sha256, profile, entry_at)
        if max(entered, sold) >= min(cutoff, end):
            raise ValueError("CER_SETTLEMENT_OVERLAPS_ENTITLEMENT_WINDOW")
        result.update(state="WINDOW_MATH_PASS_SYNTHETIC_TEST_ONLY", window_math_passed=True,
                      entitlement_fixture_sha256=fixture_sha256, fixture_entitlement_boundary=str(cutoff),
                      fixture_market_end=str(end), reason="SECONDARY_MARKET_WINDOW_DOES_NOT_REQUIRE_INDEXED_AMOUNT")
    except (TypeError, ValueError, KeyError, ArithmeticError, AttributeError, OverflowError) as exc:
        result["reason"] = str(exc)
    return result


def fixture_receipt(*, boundary="2027-01-15", market_end="2027-01-20", **override):
    """Arbitrary synthetic boundaries, expressly NOT issuer or venue receipts."""
    data = dict(schema=FIXTURE_SCHEMA, identity=list(KEY), issuer_sha256=debt_issuer.DEC15_SHA256,
                issuer_reference=debt_issuer._registry()[KEY]["sources"][0],
                known_at="2026-12-15T18:12:00+00:00", schedule_complete=True,
                payment_dates=["2027-01-29"], payment_currency="ARS",
                earliest_entitlement_boundary=boundary, market_end=market_end)
    data.update(override)
    raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return raw, sha256(raw).hexdigest()


def demo():
    rows = []
    for day in (16, 17, 18):
        at = datetime(2026, 12, day, 11, tzinfo=TZ)  # synthetic clocks on real calendar
        end, q = at + timedelta(hours=3), fixture_contract()
        try:
            nominal_terms(KEY, q, at, snapshot={})
            legacy = "UNEXPECTED_PASS"
        except ValueError as exc:
            legacy = str(exc)
        raw, pin = fixture_receipt()
        rows.append(dict(session_date_art=str(at.date()), legacy_gate=legacy,
                         actual_pinned_issuer_only=diagnostic(KEY, q, at, end),
                         synthetic_entitlement_control=diagnostic(KEY, q, at, end,
                                                               entitlement_fixture=raw, fixture_sha256=pin)))
    return dict(poc_only=True, source_observations="Real pinned terms, synthetic contract and test clocks. No market/provider calls.",
                actual_issuer_only_status="ENTITLEMENT_WINDOW_NOT_VERIFIED",
                synthetic_control_status="TEST_ONLY_NO_MARKET_AUTHORITY", rows=rows)


if __name__ == "__main__":
    print(json.dumps(demo(), indent=2, sort_keys=True))

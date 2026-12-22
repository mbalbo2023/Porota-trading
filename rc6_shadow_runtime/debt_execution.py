"""Intraday fixed-income SHADOW cases on dated contract terms and IOL observations."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_FLOOR
from functools import lru_cache
from pathlib import Path

from bs_instrument_contracts import CASH_CURRENCIES, aware_datetime, decimal_value
from cf_sale_settlement import modeled_sale_settlement_date
from co_market_sessions_hf6 import TZ, byma_paper_spot_open
from iol_rest_readonly_rc6 import SYMBOL
from rc6_fixed_income_iol_evidence import MAX_BOOK_AGE_SECONDS
from rc6_iol_debt_nominals import valid_nominal_provenance
from rc6_iol_family_reference import iol_payment_currency
from rc6_multisource_discovery import (
    FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256, canonical_family, canonical_market,
    canonical_settlement, dated_family_source_record,
)
from rc6_performance.costs import paper_cost_contract
from rc6_shadow_runtime import debt_issuer


MARKET_FILE = Path(__file__).with_name("debt_market_20261205.json")
MARKET_SHA256 = "7b228cf1dc73714539745556c9d02a127d7afb4b425eddcb2e6b9511bfe35af3"
SCHEDULE_FILE = Path(__file__).with_name("debt_schedule_coverage_20261205.json")
SCHEDULE_SHA256 = "2c2f83399cd2b45249713e804182513760e33f12082fad5bfa883ba4968c412e"
SUPPLEMENT_FILE = Path(__file__).with_name("debt_schedule_coverage_20261212.json")
SUPPLEMENT_SHA256 = "c7df5a96ef3c190c86ecf919f46fb790b5fc31f10b15b3f04977524575f628cc"
ADAPTIVE_FILE = Path(__file__).with_name("debt_schedule_adaptive_20261212.json")
ADAPTIVE_SHA256 = "2b8684e38584f550f4435a27b16fa9b33ea4272a855d1ce20cafd85a7874ffcf"
REVIEW_FILE = Path(__file__).with_name("debt_schedule_coverage_20261213.json")
REVIEW_SHA256 = "d0cda32a24c18935041d74cbfdbbe40ffc937586e35adb6779b0b838ae3a12d1"
QUOTE_RECOVERY_FILE = Path(__file__).with_name("debt_schedule_coverage_20261215.json")
QUOTE_RECOVERY_SHA256 = "e1de1e1b141ee9e8b245a01ebe6786ecee4392ca6bd8f20f2edca74126502f74"
LECAP_FILE = Path(__file__).with_name("debt_schedule_lecap_20261215.json")
LECAP_SHA256 = "a1ab6ce829eb30d965f2fdd898cd4538ff4dc5d5f0038ae77dc59238793f63e1"
SUPPLEMENTS = ((SUPPLEMENT_FILE, SUPPLEMENT_SHA256), (ADAPTIVE_FILE, ADAPTIVE_SHA256),
               (REVIEW_FILE, REVIEW_SHA256), (QUOTE_RECOVERY_FILE, QUOTE_RECOVERY_SHA256),
               (LECAP_FILE, LECAP_SHA256))
OBSERVED = "OBSERVED_INPUT_MODEL"
REPLAY = "HISTORICAL_REPLAY"
FAMILIES = ("BONOS", "LETRAS", "OBLIGACIONES")
HORIZON = timedelta(minutes=30)
BOOK_TTL = timedelta(seconds=MAX_BOOK_AGE_SECONDS)
MAX_QUANTITY = Decimal(10)  # VN, per case
MAX_CASH_ARS = Decimal(25000)  # independent SHADOW allocation per instrument
CENTS = Decimal("0.01")
BOOK_FIELDS = ("bid", "ask", "bid_size", "ask_size", "last", "provider_book_at", "provider_observed_at")


def _number(value):
    try:
        return decimal_value(value, "FI_SHADOW_INPUT", positive=True)
    except ValueError:
        raise ValueError("FI_SHADOW_NUMERIC_INPUT_INVALID") from None


def _maturity_day(raw):
    try:
        return date.fromisoformat(str(raw)[:10]).isoformat()
    except ValueError:
        raise ValueError("FI_SHADOW_MATURITY_DATE_UNVERIFIED") from None


def _money(value):
    return format(value.quantize(CENTS), "f")


@lru_cache(maxsize=1)
def _market():
    raw = MARKET_FILE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != MARKET_SHA256:
        raise ValueError("FI_SHADOW_MARKET_REFERENCE_DIGEST")
    return json.loads(raw)


def _source_date(raw):
    try:
        return aware_datetime(raw).astimezone(timezone.utc)
    except OverflowError:
        raise ValueError("FI_SHADOW_CLOCK_OUT_OF_RANGE") from None


@lru_cache(maxsize=1 + len(SUPPLEMENTS))
def _coverage(path=SCHEDULE_FILE, digest=SCHEDULE_SHA256):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("FI_SHADOW_SCHEDULE_REFERENCE_DIGEST")
    result = {}
    for row in json.loads(raw)["instruments"]:
        key = tuple(row["identity"])
        if key in result:
            raise ValueError("FI_SHADOW_SCHEDULE_AMBIGUOUS")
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
                    or row.get("reason") in _FLOW_CONFLICTS.values()):
                coverage[key] = row
    return coverage


def _exact(key, row):
    return (row.get("symbol"), canonical_family(row.get("asset_type")), row.get("market"),
            row.get("currency"), str(row.get("term") or "").upper()) == (
                key[0], key[1], "BCBA", key[3], "T1")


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


def collect_debt_book(client, catalog, prior, rotation, now=None, *, capture_book=True):
    """Keep the native asset witness; capture a SHADOW book only when required."""
    if type(capture_book) is not bool:
        raise ValueError("FI_SHADOW_BOOK_CAPTURE_MODE_INVALID")
    at = now or datetime.now(timezone.utc)
    existing = dict(prior.get("fixed_income_shadow_books") or {})
    if not byma_paper_spot_open(at) or at < _source_date(_market()["known_at"]):
        return existing
    witnesses = {tuple(w["identity"]) for w in _market()["instruments"].values()}
    groups = _receipt_groups(prior, at)
    coverage = _coverage_at(at)
    keys, routes = {}, {}
    for row in catalog:
        key = _key(row)
        if key[2] == "BYMA" and key[4] == "A-24HS":
            routes.setdefault(key[0], set()).add(key)
        if key[2:] != ("BYMA", "ARS", "A-24HS") or key[1] not in FAMILIES:
            continue
        if key not in witnesses:
            try:
                base = _archived_schedule(coverage.get(key), key, at)
                _schedule(groups.get(key, []), prior.get("source"), key, base, at, receipt=coverage.get(key))
            except (KeyError, TypeError, ValueError, ArithmeticError):
                continue
        if len(groups.get(key, [])) <= 1:
            keys.setdefault(key[0], set()).add(key)
    eligible = sorted(symbol for symbol, variants in keys.items() if len(variants) == len(routes[symbol]) == 1)
    if not eligible:
        return existing
    index = int(rotation.get("debt_book", 0)) % len(eligible)
    symbol = eligible[index]
    rotation["debt_book"] = (index + 1) % len(eligible)
    asset = client.call("get_asset_info", {"symbol": symbol, "market": "BCBA"})
    book = {"symbol": asset.get("symbol"), "market": asset.get("market"), "currency": asset.get("currency"),
            "asset_type": asset.get("type"), "term": "T1", "units_per_lot": asset.get("units_per_lot"),
            "source": "IOL_REST"}
    if not _exact(next(iter(keys[symbol])), book):
        raise ValueError("FI_SHADOW_ASSET_IDENTITY_MISMATCH")
    # Even without a legacy SHADOW case, this original asset read contributes
    # native catalog evidence. Do not change its identity, rotation or clock.
    # The extra quote/depth is a distinct, observational SHADOW work class.
    if not capture_book:
        return existing
    started = now or datetime.now(timezone.utc)
    quote = client.call("get_asset_quote", {"symbol": symbol, "market": "BCBA", "term": "T1"})
    if quote.get("currency") != book["currency"]:
        raise ValueError("FI_SHADOW_QUOTE_CURRENCY_MISMATCH")
    existing[symbol] = {**book, "captured_at": (now or datetime.now(timezone.utc)).isoformat(),
                        "capture_started_at": started.isoformat(),
                        "capture_kind": "DIRECT_IOL_GATEWAY_QUOTE_AND_DEPTH",
                        "quote": {field: quote.get(field) for field in BOOK_FIELDS}}
    return existing


class _RejectedSchedule(ValueError):
    """An explicit provider conflict supersedes an older, positive schedule."""

    def __init__(self, reason, received):
        super().__init__(reason)
        self.received = received


_FLOW_CONFLICTS = {
    "TERMINAL_PRINCIPAL_RESIDUAL_MISMATCH": "FI_SHADOW_IOL_PRINCIPAL_RESIDUAL_MISMATCH",
    "TERMINAL_FLOW_UNVERIFIED": "FI_SHADOW_IOL_FINAL_PAYMENT_MATURITY_MISMATCH",
    "MATURITY_MISMATCH": "FI_SHADOW_IOL_MATURITY_MISMATCH",
    "FLOW_UNIT_MISMATCH": "FI_SHADOW_FLOW_UNITS_UNVERIFIED",
    "FLOW_BALANCE_CONSERVATION_INVALID": "FI_SHADOW_IOL_BALANCE_CONSERVATION_INVALID",
    "FLOW_COMPONENT_MISMATCH": "FI_SHADOW_IOL_FLOW_COMPONENT_MISMATCH",
    "FLOW_TOTAL_MISMATCH": "FI_SHADOW_IOL_FLOW_TOTAL_MISMATCH",
    "FLOW_DATE_OR_PERIOD_MISMATCH": "FI_SHADOW_IOL_FLOW_DATE_OR_PERIOD_MISMATCH",
    "FLOW_PERIOD_SEQUENCE_INVALID": "FI_SHADOW_IOL_FLOW_PERIOD_SEQUENCE_INVALID",
    "FLOW_DATE_OUTSIDE_CONTRACT": "FI_SHADOW_IOL_FLOW_DATE_OUTSIDE_CONTRACT",
    "FLOW_SETTLEMENT_MISMATCH": "FI_SHADOW_IOL_FLOW_SETTLEMENT_MISMATCH",
    "FLOW_SINGLE_PAYMENT_UNVERIFIED": "FI_SHADOW_IOL_FLOW_SINGLE_PAYMENT_UNVERIFIED",
}


_INCOMPLETE_REVIEW = frozenset({
    "LOT_UNIT_UNVERIFIED", "SIMULATED_NOMINALS_UNVERIFIED", "PAYMENT_CURRENCY_UNVERIFIED",
    "CAPTURE_CLOCK_UNVERIFIED", "CALCULATION_CLOCK_UNVERIFIED", "CALCULATION_COHORT_MISMATCH",
    "FLOW_ROWS_UNAVAILABLE_OR_MISMATCHED", "FLOW_ROW_INVALID", "FLOW_EVIDENCE_INCOMPLETE",
})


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
                        raise ValueError("FI_SHADOW_SCHEDULE_IDENTITY_MISMATCH")
                    fallback = None
    terms = _provider_schedule(matched, source, key, fallback, at, receipt=receipt)
    if (receipt and receipt.get("reason") in _FLOW_CONFLICTS.values()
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
            raise _RejectedSchedule(receipt["reason"], reviewed)
    return debt_issuer.check_terms(key, terms, at)


def _provider_schedule(matched, source, key, fallback, at, *, receipt=None):
    """Prefer an exact, later reconciled MCP schedule when the mounted collector supplies one."""
    if not matched:
        if fallback is None:
            raise ValueError("FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED")
        return fallback
    if len(matched) != 1:
        raise ValueError("FI_SHADOW_SCHEDULE_AMBIGUOUS")
    observed = None
    if matched[0].get("observed_at") is not None:
        try:
            observed = _source_date(matched[0]["observed_at"])
        except ValueError:
            raise ValueError("FI_SHADOW_CONTRACT_CLOCK_REQUIRED") from None
    analytics = matched[0].get("fixed_income_analytics") or {}
    if not isinstance(analytics, dict):
        raise ValueError("FI_SHADOW_FLOW_UNITS_UNVERIFIED")
    flows = analytics.get("flows") or {}
    if not flows:
        conflict = _FLOW_CONFLICTS.get(analytics.get("provider_flow_reason"))
        if conflict and analytics.get("provider_flow_status") == "NO_VERIFICADO":
            if (matched[0].get("source") != "IOL_COMPLEMENTARY" or
                    matched[0].get("transport", source) != "IOL_MCP"):
                raise ValueError("FI_SHADOW_FLOW_PROVENANCE_UNVERIFIED")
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
                        receipt.get("reason") not in _FLOW_CONFLICTS.values()
                        and _source_date(receipt["known_at"]) < received))):
                    raise _RejectedSchedule("FI_SHADOW_PROVIDER_" + code, captured)
            raise ValueError("FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED")
        return fallback
    if (matched[0].get("source") != "IOL_COMPLEMENTARY" or
            matched[0].get("transport", source) != "IOL_MCP"):
        raise ValueError("FI_SHADOW_FLOW_PROVENANCE_UNVERIFIED")
    if (not isinstance(flows, dict) or analytics.get("provider_flow_status") != "RECONCILED_PROVIDER_CALCULATION" or
            not valid_nominal_provenance(analytics, matched[0].get("financial_contract_v17")) or
            flows.get("unit") != "CASH_PER_NOMINAL" or flows.get("entry_authority") is not False):
        raise ValueError("FI_SHADOW_FLOW_UNITS_UNVERIFIED")
    received = _source_date(flows.get("received_at"))
    known = max(observed, received) if observed else received
    if known > at:
        if fallback is None:
            raise ValueError("FI_SHADOW_TERMS_NOT_KNOWN")
        return fallback
    if fallback and received <= _source_date(fallback["known_at"]):
        return fallback
    earliest = _source_date(flows.get("source_at"))
    clocks = [_source_date(flows.get(k)) for k in ("analytics_calculated_at", "simulation_calculated_at")]
    if not earliest == min(clocks) <= max(clocks) <= received <= earliest + timedelta(days=1):
        raise ValueError("FI_SHADOW_FLOW_CLOCK_INVALID")
    rows = flows.get("value")
    if not isinstance(rows, list) or not 0 < len(rows) <= 250:
        raise ValueError("FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED")
    currency = flows.get("payment_currency")
    stated = analytics.get("simulation_payment_currency")
    provider_currency = analytics.get("provider_payment_currency")
    if (currency not in CASH_CURRENCIES or (stated is not None and stated != currency)
            or (provider_currency is not None and iol_payment_currency(provider_currency) != currency)):
        raise ValueError("FI_SHADOW_FLOW_CURRENCY_UNVERIFIED")
    if fallback is None:
        if observed is None:
            raise ValueError("FI_SHADOW_CONTRACT_CLOCK_REQUIRED")
        if not isinstance(matched[0].get("financial_contract_v17"), dict) or not matched[0]["financial_contract_v17"]:
            raise ValueError("FI_SHADOW_QUOTE_BASIS_UNVERIFIED")
        if stated != currency:
            raise ValueError("FI_SHADOW_FLOW_CURRENCY_UNVERIFIED")
        maturity = _maturity_day(analytics.get("maturity_date"))
        lot = _number(matched[0].get("units_per_lot"))
        if lot != lot.to_integral_value() or lot > 1000000:
            raise ValueError("FI_SHADOW_LOT_MISMATCH")
        fallback = {"lot": lot, "maturity": maturity, "flows": [{"currency": currency}]}
    try:
        days = [date.fromisoformat(row["payment_date"]) for row in rows]
    except (TypeError, KeyError, ValueError):
        raise ValueError("FI_SHADOW_FLOW_CONFLICT") from None
    if (days != sorted(set(days)) or days[-1].isoformat() != fallback["maturity"] or
            currency != fallback["flows"][0]["currency"] or
            any(row.get("currency") != currency or _number(row["amount"]) <= 0 for row in rows)):
        raise ValueError("FI_SHADOW_FLOW_CONFLICT")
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
            raise ValueError("FI_SHADOW_LOT_MISMATCH")
        proof = contract.get("fixed_income_evidence") or {}
        if (not isinstance(proof, dict) or
                any(proof.get(k) is None for k in ("iol_lot_price", "iol_unit_price", "amount_invested_ars"))):
            raise ValueError("FI_SHADOW_QUOTE_BASIS_UNVERIFIED")
        lot = fallback["lot"]
        if (tuple(contract.get(k) for k in ("family", "market", "currency", "settlement")) != tuple(key[1:]) or
                _number(contract.get("cash_multiplier")) * lot != 1 or
                proof.get("quote_basis") != "EXPLICIT_IOL_LOT_PRICE_WITH_UNIT_PRICE_CROSSCHECK" or
                _number(proof.get("quote_basis_nominal")) != lot):
            raise ValueError("FI_SHADOW_LOT_MISMATCH")
        if _maturity_day(proof.get("maturity_date")) != result["maturity"]:
            raise ValueError("FI_SHADOW_FLOW_CONFLICT")
        for field in ("minimum_quantity", "quantity_step"):
            value = contract.get(field)
            if value is None and contract.get("paper_quantity_policy") == "ONE_NOMINAL_SIMULATION_UNIT":
                value = 1
            if value is None:
                raise ValueError("FI_SHADOW_QUANTITY_RULE_UNVERIFIED")
            value = _number(value)
            if value != value.to_integral_value():
                raise ValueError("FI_SHADOW_QUANTITY_RULE_UNVERIFIED")
            result[field] = value
        price = _number(proof.get("iol_lot_price"))
        unit = _number(proof.get("iol_unit_price"))
        if (abs(price / unit - lot) > lot * Decimal(".005") or
                abs(_number(proof.get("amount_invested_ars")) / unit - 1) > Decimal(".02")):
            raise ValueError("FI_SHADOW_LOT_MISMATCH")
        result["anchor"] = str(price)
    return result


def _archived_schedule(receipt, key, at):
    if not receipt or "record" not in receipt or _source_date(receipt["known_at"]) > at:
        return None
    if tuple(receipt["identity"]) != key or _key(receipt["record"]) != key:
        raise ValueError("FI_SHADOW_SCHEDULE_IDENTITY_MISMATCH")
    terms = _provider_schedule([receipt["record"]], "IOL_MCP", key, None, at)
    terms["reference"] = receipt.get("schedule_sha256", SCHEDULE_SHA256) + ":" + key[0]
    return terms


def _book(sources, snapshot, key, at):
    direct = snapshot.get("fixed_income_shadow_books") or {}
    candidates = [direct[key[0]]] if isinstance(direct, dict) and isinstance(direct.get(key[0]), dict) else []
    sweep = sources.get("IOL_MCP") or {}
    if isinstance(sweep, dict):
        candidates.extend(row for row in sweep.get("symbols", ()) if isinstance(row, dict)
                          and row.get("source") == "IOL_REST" and row.get("symbol") == key[0])
    eligible = [row for row in candidates if row.get("source") == "IOL_REST" and _exact(key, row)]
    if not eligible:
        raise ValueError("FI_SHADOW_BOOK_MISSING")
    # A later sweep must not displace a receipt available at this decision.
    try:
        dated = [(_source_date(row.get("captured_at")), row) for row in eligible]
    except ValueError:
        raise ValueError("FI_SHADOW_BOOK_CLOCK_INVALID") from None
    latest_at = max((clock for clock, _ in dated if clock <= at), default=None)
    if latest_at is None:
        raise ValueError("FI_SHADOW_BOOK_CLOCK_INVALID")
    same_time = [row for clock, row in dated if clock == latest_at]
    latest = same_time[0]
    if any(not isinstance(row.get("quote"), dict) for row in same_time):
        raise ValueError("FI_SHADOW_BOOK_MISSING")
    unavailable = {"SOURCE_UNAVAILABLE", "EMPTY_UNEXPECTED"}
    if any((row.get("source_state") in unavailable) != (latest.get("source_state") in unavailable)
           or row.get("units_per_lot") != latest.get("units_per_lot")
           or (not latest["quote"].get("provider_book_at") and
               row.get("capture_kind") != latest.get("capture_kind"))
           or tuple(row["quote"].get(k) for k in BOOK_FIELDS)
           != tuple(latest["quote"].get(k) for k in BOOK_FIELDS) for row in same_time):
        raise ValueError("FI_SHADOW_BOOK_AMBIGUOUS")
    if latest.get("source_state") in unavailable:
        raise ValueError("FI_SHADOW_BOOK_MISSING")
    return latest


def _book_prices(row, at, terms, basis):
    quote = row["quote"]
    if not isinstance(quote, dict) or not all(quote.get(k) is not None for k in ("bid", "ask")):
        raise ValueError("FI_SHADOW_BOOK_MISSING")
    received = _source_date(row["captured_at"])
    direct = row.get("capture_kind") == "DIRECT_IOL_GATEWAY_QUOTE_AND_DEPTH"
    if direct and not timedelta(0) <= received - _source_date(row.get("capture_started_at")) <= timedelta(seconds=30):
        raise ValueError("FI_SHADOW_BOOK_CLOCK_INVALID")
    if basis == REPLAY:
        book_at, clock_basis = _source_date(quote["modeled_book_at"]), "HISTORICAL_TRADE_HYPOTHETICAL_SPREAD"
    elif quote.get("provider_book_at"):
        book_at, clock_basis = _source_date(quote["provider_book_at"]), "IOL_NATIVE_BOOK_UPDATE"
    elif direct:
        book_at, clock_basis = received, "DIRECT_GET_RECEIPT_NATIVE_DEPTH_TIME_UNKNOWN"
    else:
        raise ValueError("FI_SHADOW_BOOK_CLOCK_INVALID")
    if not book_at <= at or book_at > received or (basis == OBSERVED and received > at):
        raise ValueError("FI_SHADOW_BOOK_CLOCK_INVALID")
    if at - book_at > BOOK_TTL:
        raise ValueError("FI_SHADOW_BOOK_STALE")
    if not byma_paper_spot_open(at) or not byma_paper_spot_open(book_at):
        raise ValueError("FI_SHADOW_SESSION_CLOSED")
    bid, ask = _number(quote.get("bid")), _number(quote.get("ask"))
    if ask < bid:
        raise ValueError("FI_SHADOW_BOOK_CROSSED")
    if basis == OBSERVED:
        # REST's top has no native price-unit field. A jump of a factor 100
        # cannot silently turn a per-VN quote into a per-100 cash amount.
        lot = terms["lot"]
        if row.get("units_per_lot") is not None and _number(row["units_per_lot"]) != lot:
            raise ValueError("FI_SHADOW_LOT_MISMATCH")
        if not terms.get("anchor"):
            raise ValueError("FI_SHADOW_QUOTE_BASIS_UNVERIFIED")
        anchor = _number(terms["anchor"])
        native_quote = quote.get("provider_observed_at")
        quote_at = _source_date(native_quote) if native_quote else received
        if (not native_quote and not direct) or not quote_at <= received or at - quote_at > timedelta(minutes=15):
            raise ValueError("FI_SHADOW_QUOTE_CLOCK_INVALID")
        last = _number(quote.get("last"))
        if not anchor / 2 <= min(bid, last) <= max(ask, last) <= anchor * 2:
            raise ValueError("FI_SHADOW_QUOTE_BASIS_UNVERIFIED")
        if quote.get("bid_size") is None or quote.get("ask_size") is None:
            raise ValueError("FI_SHADOW_DEPTH_INSUFFICIENT")
        bid_size, ask_size = _number(quote.get("bid_size")), _number(quote.get("ask_size"))
    else:
        # Recorded trades carry no historical depth. No trade size is
        # represented as a limit order. Liquidity in the replay is conditional.
        bid_size = ask_size = None
    return book_at, bid, ask, bid_size, ask_size, clock_basis


def _row(key, date_key, basis, terms):
    remaining = [row for row in terms["flows"] if row["payment_date"] >= date_key]
    next_flow = {**remaining[0], "unit": "CASH_PER_VN_PROJECTED"} if remaining else None
    return {"family": key[1], "instrument": key[0], "currency": key[3], "state": "HOLD",
            "reference": "|".join(["FI-INTRADAY-V1", basis, *key, date_key]),
            "basis": basis, "source_at": terms["source_at"], "reason": "FI_SHADOW_BOOK_MISSING",
            "detail": {"identity": list(key), "lot_vn": str(terms["lot"]) if terms["lot"] else None,
                       "max_allocation_ars": str(MAX_CASH_ARS), "max_quantity_vn": str(MAX_QUANTITY),
                       "depth_basis": ("DISPLAYED_SIZE_ASSUMED_VN_TEN_PERCENT_LIMIT" if basis == OBSERVED
                                       else "HYPOTHETICAL_TEN_VN_NO_HISTORICAL_DEPTH"),
                       "schedule_known_at": terms["known_at"], "schedule_source_at": terms["source_at"],
                       "provider_payment_currency": terms.get("provider_payment_currency"),
                       "analytics_symbol": terms.get("analytics_symbol"), "simulation_symbol": terms.get("simulation_symbol"),
                       "fee_basis": "IOL_PUBLIC_GOLD_ESTIMATE_ACCOUNT_UNVERIFIED",
                       "book_basis": ("IOL_REST_TOP_ASSUMED_PER_VERIFIED_QUOTED_LOT" if basis == OBSERVED
                                      else "IOL_TRADE_PLUS_MINUS_10_BPS_HYPOTHETICAL_NO_DEPTH"),
                       "projected_payment": next_flow, "projected_payments_remaining": len(remaining),
                       "model_tir_at_reference": terms.get("tir"), "tir_source_at": terms.get("tir_at"),
                       "tir_currency": terms["flows"][0]["currency"] if terms.get("tir") is not None else None,
                       "schedule_authority": "DATED_IOL_PROJECTION_ISSUER_TERMS_UNVERIFIED",
                       "coupon_cash_booked": False},
            "evidence": {"schedule": terms["reference"], "authority": "SHADOW_ONLY",
                         "market_data": "IOL_REST" if basis == OBSERVED else "IOL_MCP_INTRADAY_TRADES",
                         "broker_quantity_rule": "NO_VERIFICADO", "entry_authority": False},
            "events": []}


def _fee_contract(key, at):
    baseline = paper_cost_contract(key[1], key[3], at)
    tariff = _market()["tariff"]
    shadow = replace(baseline, policy_version="IOL_GOLD_SHADOW_SECONDARY_DEBT_20261205",
        known_at=tariff["known_at"], effective_at=tariff["known_at"], source=tariff["source"],
        commission=Decimal(tariff["commission"]), rights=Decimal(tariff["rights"]),
        commission_vat=tariff["vat_on_commission"], rights_vat=tariff["vat_on_rights"],
        clearing=Decimal(0), premium_rights=Decimal(0), clearing_vat=False, premium_rights_vat=False,
        minimum_commission=Decimal(0), tiers=())
    return shadow, baseline


def _scenario(bid, qty, lot, entry, policy, at):
    result = []
    for name, shock in (("UP_3_PERCENT", "1.03"), ("UNCHANGED", "1"), ("DOWN_3_PERCENT", ".97")):
        gross = (bid * Decimal(shock) * qty / lot).quantize(CENTS)
        proceeds = gross - policy.leg_cost(gross, decision_at=at, rebated=True)
        result.append({"scenario": name, "hypothetical_exit_cash": _money(proceeds),
                       "hypothetical_net_pnl": _money(proceeds - entry)})
    return result


def _dated_price_scenarios(case, key, receipt):
    """Price-only sensitivity, with a dated last trade and no presumed depth or payments."""
    observation = receipt.get("dated_last_trade")
    if not observation:
        return
    trade_at = _source_date(observation["trade_at"])
    lot = _number(observation["lot_vn"])
    price, unit = _number(observation["lot_price"]), _number(observation["unit_price"])
    if price != unit * lot or observation["currency"] != key[3]:
        return
    # The public fee estimate became known on 5 Dec. Reprice the 4 Dec
    # observation only after the fee and the reference were received.
    known = _source_date(receipt["known_at"])
    policy, _ = _fee_contract(key, known)
    if policy.binding_error(known):
        return
    gross = unit.quantize(CENTS)
    case["detail"].update(scenarios=_scenario(price, Decimal(1), lot, gross + policy.leg_cost(
        gross, decision_at=known), policy, known), scenario_quantity_vn="1",
        scenario_basis="DATED_LAST_TRADE_PLUS_MINUS_3_PERCENT_NO_DEPTH_OR_COUPONS",
        scenario_trade_at=trade_at.isoformat(), scenario_unit_price=str(unit))


def _step(case, key, terms, at, book, opened=None, *, propose=None):
    """Open on an eligible liquid book. Exit against a later bid at the target, stop or time limit."""
    if _source_date(terms["known_at"]) > at:
        raise ValueError("FI_SHADOW_TERMS_NOT_KNOWN")
    day = at.astimezone(TZ).date()
    if not byma_paper_spot_open(at):
        raise ValueError("FI_SHADOW_SESSION_CLOSED")
    start = _source_date(opened["entry_at"]).astimezone(TZ).date() if opened else day
    due = [flow for flow in terms["flows"] if date.fromisoformat(flow["payment_date"]) >= start]
    if not due or day >= date.fromisoformat(terms["maturity"]):
        raise ValueError("FI_SHADOW_MATURITY_OR_SCHEDULE_EXHAUSTED")
    settlement = modeled_sale_settlement_date(key[4], at, family=key[1], market=key[2], currency=key[3])
    if not settlement:
        raise ValueError("FI_SHADOW_SETTLEMENT_DATE_UNVERIFIED")
    if date.fromisoformat(due[0]["payment_date"]) <= date.fromisoformat(settlement):
        raise ValueError("FI_SHADOW_DISTRIBUTION_RECEIPT_REQUIRED")
    case["detail"]["projected_payment"] = {**due[0], "unit": "CASH_PER_VN_PROJECTED"}
    book_at, bid, ask, bid_size, ask_size, clock_basis = _book_prices(book, at, terms, case["basis"])
    case["source_at"] = book_at.isoformat()
    spread = (ask - bid) / ask * 10000
    lot = terms["lot"]
    cost, historical_cost = _fee_contract(key, at)
    replay = case["basis"] == REPLAY
    costed_at = _source_date(cost.known_at) if replay else at
    if cost.binding_error(costed_at):
        raise ValueError("FI_SHADOW_FEE_UNKNOWN")
    meta = case["detail"]
    meta.update(bid=str(bid), ask=str(ask), spread_bps=str(spread.quantize(CENTS)),
                book_clock_basis=clock_basis, provider_book_at=book["quote"].get("provider_book_at"),
                modeled_settlement_date=settlement, cash_basis="MODELED_T1_CONSIDERATION",
                captured_at=book["captured_at"], fee_policy_sha256=cost.diagnostic()["policy_sha256"],
                fee_known_at=cost.known_at, commission_rate=str(cost.commission), rights_rate=str(cost.rights),
                custody_costs="EXCLUDED_ACCOUNT_CUSTODY_UNVERIFIED",
                fee_source=cost.source, vat_basis="EXEMPT_INSTRUMENT_ASSUMPTION_LEY_23576_ART_36_BIS")
    if opened:
        entry_at = _source_date(opened["entry_at"])
        if _number(opened["detail"]["lot_vn"]) != lot:
            raise ValueError("FI_SHADOW_POSITION_CONTRACT_CHANGED")
        entered = _number(opened["entry_cash"])
        qty = _number(opened["detail"]["quantity_vn"])
        if book_at <= _source_date(opened["detail"]["entry_book_at"]) or at <= entry_at:
            raise ValueError("FI_SHADOW_WAIT_LATER_BOOK")
        if bid_size is not None and qty > bid_size * Decimal(".10"):
            raise ValueError("FI_SHADOW_EXIT_DEPTH")
        gross = (bid * qty / lot).quantize(CENTS)
        same_day = start == day  # same exact key and quantity throughout this SHADOW case
        fee = cost.leg_cost(gross, decision_at=costed_at, rebated=same_day)
        net = gross - fee - entered
        # The 5-Dec commission schedule may reprice a 4-Dec retrospective cash
        # example. The historical selection must never see that later tariff.
        signal_entry = _number(opened["detail"]["signal_entry_cash"])
        signal_net = gross - historical_cost.leg_cost(gross, decision_at=at) - signal_entry if replay else net
        if signal_net >= signal_entry * Decimal(".01"):
            reason = "FI_SHADOW_TARGET_EXIT"
        elif signal_net <= -signal_entry * Decimal(".02"):
            reason = "FI_SHADOW_STOP_EXIT"
        elif at - entry_at >= HORIZON:
            reason = "FI_SHADOW_HORIZON_EXIT"
        else:
            raise ValueError("FI_SHADOW_HOLDING")
        return {**case, "reference": opened["reference"], "state": "CLOSED", "reason": reason,
                "entry_at": opened["entry_at"], "exit_at": at.isoformat(), "entry_cash": _money(entered),
                "exit_cash": _money(gross - fee), "net_pnl": _money(net),
                "detail": {**opened["detail"], **meta, "exit_fee": _money(fee), "exit_gross": _money(gross),
                           "exit_commission_rebated_intraday": same_day,
                           "exit_book_at": book_at.isoformat()},
                "events": list(opened["events"]) + [{"kind": "SHADOW_SELL", "at": at.isoformat(),
                           "cash": _money(gross - fee), "currency": key[3]}]}
    if spread > 50:
        raise ValueError("FI_SHADOW_SPREAD_LIMIT")
    if not byma_paper_spot_open(at + HORIZON):
        raise ValueError("FI_SHADOW_EXIT_SESSION_CLOSED")
    qty = MAX_QUANTITY
    if bid_size is not None:
        qty = min(qty, (min(bid_size, ask_size) * Decimal(".10")).to_integral_value(rounding=ROUND_FLOOR))
    step = terms.get("quantity_step", Decimal(1))
    qty = (qty / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if qty < terms.get("minimum_quantity", Decimal(1)):
        raise ValueError("FI_SHADOW_DEPTH_INSUFFICIENT")
    if propose is not None:
        # The optional native PAPER strategy chooses the lot before pricing
        # the signal and freezing any exit plan. SHADOW keeps its own sizing.
        proposal = propose(qty)
        proposed = _number(proposal["quantity_vn"])
        if proposed > qty or proposed % step or proposed < terms.get("minimum_quantity", Decimal(1)):
            raise ValueError("FI_MODEL_PROPOSAL_INVALID")
        qty = proposed
        meta["quantity_proposal"] = proposal
    gross = (ask * qty / lot).quantize(CENTS)
    fee = cost.leg_cost(gross, decision_at=costed_at)
    entered = gross + fee
    signal_entry = gross + historical_cost.leg_cost(gross, decision_at=at) if replay else entered
    if not 0 < signal_entry <= MAX_CASH_ARS:
        raise ValueError("FI_SHADOW_ALLOCATION_LIMIT")
    meta.update(quantity_vn=str(qty), entry_book_at=book_at.isoformat(), entry_book_clock_basis=clock_basis,
                entry_fee=_money(fee), signal_entry_cash=_money(signal_entry),
                signal_fee_basis="HISTORICAL_PAPER_SCHEDULE_KNOWN_AT_ENTRY" if replay else "IOL_GOLD_MODEL",
                entry_gross=_money(gross), entry_ask=str(ask),
                scenarios=_scenario(bid, qty, lot, entered, cost, costed_at))
    return {**case, "state": "OPEN", "reason": "FI_SHADOW_LIQUIDITY_ENTRY", "entry_cash": _money(entered),
            "entry_at": at.isoformat(), "events": [{"kind": "SHADOW_BUY", "at": at.isoformat(),
                         "cash": "-" + _money(entered), "currency": key[3]}]}


def _replay(key, terms, receipt, known_at):
    opened = None
    for timestamp, raw_price, _ in receipt.get("sampled_prints", ()):
        at = datetime.fromtimestamp(timestamp, timezone.utc)
        day = at.astimezone(TZ).date().isoformat()
        price = _number(raw_price)
        book = {"captured_at": known_at.isoformat(), "quote": {"modeled_book_at": at.isoformat(),
                "bid": price * Decimal(".999"), "ask": price * Decimal("1.001")}}
        case = _row(key, day, REPLAY, terms)
        try:
            result = _step(case, key, terms, at, book, opened)
        except ValueError:
            continue
        if result["state"] == "CLOSED":
            result["source_at"] = max(known_at, _source_date(_market()["tariff"]["known_at"])).isoformat()
            result["evidence"].update(market_data_sha256=MARKET_SHA256,
                tape_received_at=known_at.isoformat(), point_in_time="RETROSPECTIVE_VENUE_EVENT_SEQUENCE",
                settlement_basis="EXACT_CATALOG_DEFAULT_ASSUMED_FOR_SYMBOL_HISTORY")
            return result
        opened = result
    return None


def _holding_comparison(key, case, terms, at):
    """Entry-time sensitivity at the same bid. No future price or income is known."""
    detail = case["detail"]
    qty = _number(detail["quantity_vn"])
    gross = (_number(detail["bid"]) * qty / terms["lot"]).quantize(CENTS)
    cash = _number(case["entry_cash"])
    fee, _ = _fee_contract(key, at)
    intraday = fee.leg_cost(gross, decision_at=at, rebated=True)
    later = fee.leg_cost(gross, decision_at=at)
    flow = detail["projected_payment"]
    payment = date.fromisoformat(flow["payment_date"])
    result = {"review_event": {"BONOS": "BOND_PAYMENT", "OBLIGACIONES": "CORPORATE_PAYMENT",
                              "LETRAS": "BILL_PAYMENT"}[key[1]],
              "known_at": at.isoformat(), "quote_currency": key[3], "payment_currency": flow["currency"],
              "days_to_payment": (payment - at.astimezone(TZ).date()).days,
              "payment_date": flow["payment_date"], "entitlement_verified": False,
              "intraday_same_bid_pnl": _money(gross - intraday - cash),
              "later_same_bid_pnl": _money(gross - later - cash),
              "projected_income_included": False, "entry_authority": False, "overnight_authority": False}
    # Only fixed, independently checked Treasury bullets can be compared
    # to the entry cash. Never convert currencies or treat a coupon as par.
    ref = debt_issuer.single_payment(key, at)
    if (ref and terms.get("issuer_check", {}).get("digest") == ref["issuer_digest"]
            and len(terms["flows"]) == 1 and flow["currency"] == key[3] == ref["payment_currency"]
            and flow["payment_date"] == ref["maturity"]
            and abs(_number(flow["amount"]) - ref["final_per_vn"]) <= Decimal("1e-12")):
        result.update(review_event="FIXED_TREASURY_MATURITY",
                      maturity_difference_before_fees=_money(qty * ref["final_per_vn"] - cash),
                      redemption_fees_verified=False)
    return result


def evaluate(sources, as_of, *, continuation_only=False):
    at = _source_date(as_of)
    sources = sources or {}
    active = {}
    for row in sources.get("OPEN_FAMILY_CASES", ()):
        if isinstance(row, dict) and row.get("basis") == OBSERVED and row.get("state") == "OPEN":
            identity = (row.get("detail") or {}).get("identity")
            if isinstance(identity, list) and len(identity) == 5 and identity[1] in FAMILIES:
                active.setdefault(tuple(identity), []).append(row)
    if continuation_only and not active:
        return []
    snapshot = sources.get("IOL_FAMILY_REFERENCE")
    if not isinstance(snapshot, dict):
        snapshot = {}
    prior = dated_family_source_record(FAMILY_SOURCE_RECORD, FAMILY_SOURCE_RECORD_SHA256)
    prior_at = _source_date(prior["source_collection_through_utc"])
    market = _market()
    market_at = _source_date(market["known_at"])
    day = at.astimezone(TZ).date().isoformat()
    groups = _receipt_groups(snapshot, at)
    cases, terms_by_key, dated_candidates = [], {}, {}
    if at >= prior_at:
        for family in FAMILIES:
            for variant in prior["families"][family]["variants"]:
                key = tuple(variant["identity"])
                if continuation_only and key not in active:
                    continue
                if key[2:] == ("BYMA", "ARS", "A-24HS"):
                    dated_candidates[key] = prior_at
                if (key[2:] != ("BYMA", "ARS", "A-24HS") or
                        variant["provider_flow_check"]["status"] != "RECONCILED_PROVIDER_CALCULATION"):
                    continue
                base = {"lot": _number(variant["quote"]["display_units_per_lot"]),
                        "maturity": variant["issuer_maturity_date"], "known_at": prior_at.isoformat(),
                        "source_at": variant["provider_flow_measure"]["source_calculated_at"],
                        "flows": variant["provider_calculated_flows_per_nominal"], "reference": FAMILY_SOURCE_RECORD_SHA256}
                receipt = market["instruments"].get(key[0]) if at >= market_at else None
                if receipt and tuple(receipt["identity"]) == key:
                    if not continuation_only and at >= _source_date(market["tariff"]["known_at"]):
                        replay = _replay(key, base, receipt, market_at)
                        if replay:
                            cases.append(replay)
                    base = {**base, "lot": _number(receipt["lot_vn"]), "known_at": market_at.isoformat(),
                            "source_at": receipt["analytics_at"], "flows": receipt["flows_per_nominal"],
                            "reference": MARKET_SHA256, "anchor": receipt["last_lot_ars"],
                            "tir": receipt["model_tir"], "tir_at": receipt["simulation_at"]}
                terms_by_key[key] = base
    missing = {"lot": None, "known_at": None, "source_at": None, "flows": [], "reference": None}
    coverage = _coverage_at(at)
    # Publish each new review, including rejections without a book. This
    # does not insert anything into the PPI catalog or authorize trading.
    for key, receipt in coverage.items():
        if receipt["schedule_sha256"] != SCHEDULE_SHA256:
            dated_candidates.setdefault(key, _source_date(receipt["known_at"]))
    books = snapshot.get("fixed_income_shadow_books") or {}
    quoted = set()
    if isinstance(books, dict):
        for k, receipt in coverage.items():
            book = books.get(k[0])
            if isinstance(book, dict) and _exact(k, book) and _source_date(receipt["known_at"]) <= at:
                quoted.add(k)
    keys = set(active) if continuation_only else set(groups) | set(terms_by_key) | set(active) | quoted | set(dated_candidates)
    for key in sorted(keys):
        base = terms_by_key.get(key)
        receipt = coverage.get(key)
        opened = active.get(key, [])
        case = _row(key, day, OBSERVED, base or missing)
        terms, issuer_conflict = None, None
        if not base and key in dated_candidates:
            case["source_at"] = dated_candidates[key].isoformat()
            origin = (receipt["schedule_sha256"] if receipt and
                      _source_date(receipt["known_at"]) == dated_candidates[key] else FAMILY_SOURCE_RECORD_SHA256)
            case["evidence"].update(identity_source=origin,
                                    identity_known_at=case["source_at"])
        try:
            if key[2:] != ("BYMA", "ARS", "A-24HS"):
                raise ValueError("FI_SHADOW_VARIANT_UNSUPPORTED")
            archive = _archived_schedule(receipt, key, at)
            if archive and (not base or _source_date(archive["known_at"]) > _source_date(base["known_at"])):
                base = archive
            terms = _schedule(groups.get(key, ()), snapshot.get("source"), key, base, at, receipt=receipt)
            case = _row(key, day, OBSERVED, terms)
            if len(opened) > 1:
                raise ValueError("FI_SHADOW_OPEN_CASE_AMBIGUOUS")
            if not byma_paper_spot_open(at):
                raise ValueError("FI_SHADOW_SESSION_CLOSED")
            book = _book(sources, snapshot, key, at)
            received = _source_date(book.get("captured_at"))
            if received <= at:
                case["detail"]["captured_at"] = received.isoformat()
                native = book["quote"].get("provider_book_at")
                clock = _source_date(native) if native else received
                case["source_at"] = min(clock, received).isoformat()
            case = _step(case, key, terms, at, book, opened[0] if opened else None)
        except (TypeError, KeyError, ValueError, ArithmeticError) as exc:
            reason = str(exc) if str(exc).startswith("FI_SHADOW_") else "FI_SHADOW_EVIDENCE_INVALID"
            if isinstance(exc, debt_issuer.IssuerConflict):
                issuer_conflict = exc
                case = _row(key, day, OBSERVED, missing)
                case["source_at"] = exc.known_at
                case["evidence"].update(schedule_check=exc.reference,
                                        issuer_reference_sha256=debt_issuer._registry()[key]["issuer_digest"])
            if isinstance(exc, _RejectedSchedule):
                case = _row(key, day, OBSERVED, missing)
                case["source_at"] = exc.received.isoformat()
                case["evidence"].update(flow_review_received_at=case["source_at"], flow_review_source="IOL_MCP")
            if (reason == "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED" and receipt and receipt.get("reason")
                    and _source_date(receipt["known_at"]) <= at):
                reason = receipt["reason"]
                case["source_at"] = receipt["known_at"]
                case["evidence"].update(schedule_check=receipt["schedule_sha256"] + ":" + key[0],
                                        schedule_checked_at=receipt["known_at"])
                _dated_price_scenarios(case, key, receipt)
            if len(opened) == 1:
                case = {**opened[0], "detail": {**opened[0]["detail"], "last_hold_reason": reason}}
            else:
                case["reason"] = reason
        if continuation_only:
            cases.append(case)
            continue
        hold = case["reason"] if case["state"] == "HOLD" else case["detail"].get("last_hold_reason")
        review = debt_issuer.investment_review(key, at, day, terms, receipt, hold, issuer_conflict)
        if case["state"] == "OPEN" and not opened:
            review["holding_comparison"] = _holding_comparison(key, case, terms, at)
        elif len(opened) == 1 and not issuer_conflict and terms:
            old = opened[0]["detail"].get("investment_review")
            evidence = opened[0].get("evidence")
            if (isinstance(old, dict) and isinstance(evidence, dict)
                    and evidence.get("schedule") == terms["reference"]
                    and isinstance(old.get("holding_comparison"), dict)
                    and old["holding_comparison"].get("overnight_authority") is False
                    and old["holding_comparison"].get("entry_authority") is False):
                review["holding_comparison"] = old["holding_comparison"]
        case["detail"]["investment_review"] = review
        if issuer_conflict:
            case["source_at"] = review["known_at"]
            case["detail"].update(projected_payment=None, projected_payments_remaining=0,
                                  model_tir_at_reference=None, tir_source_at=None, tir_currency=None)
        cases.append(case)
    if continuation_only:
        return cases
    for family in FAMILIES:
        if not any(row["family"] == family for row in cases):
            cases.append({"family": family, "instrument": family, "currency": "ARS", "state": "HOLD",
                          "basis": OBSERVED, "source_at": None,
                          "reference": "FI-IDENTITY-MISSING:" + family,
                          "reason": "FI_SHADOW_EXACT_IDENTITY_REQUIRED", "events": [],
                          "detail": {"identity": None, "coupon_cash_booked": False},
                          "evidence": {"authority": "SHADOW_ONLY", "entry_authority": False}})
    return cases

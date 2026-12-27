"""FCI cash parking in the worker's isolated SHADOW book, using observed daily NAVs."""
from datetime import date, datetime, time
from dataclasses import replace
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path
import re

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_CLOSE, TZ, byma_paper_spot_open
from rc6_cafci_fci_reference import FCI_COMPARISON_SHA256, dated_iol_fund_comparison
from rc6_fund_nav_history import (ARCHIVE_KNOWN_AT, TERMS_SHA256, business_date, frozen_class_terms,
                                  frozen_histories, frozen_native_assets, observed_history, same_fund_description)
from rc6_fund_paper_allocator import FundAllocationBudget, project_fund_subscription_cash
from rc6_fund_paper_reconciler import reconcile_shadow_fund_cash
from rc6_fund_paper_strategy import FundCashStrategyRisk, STRATEGY, fund_liquidity_limit_reasons
from rc6_paper_family_lifecycle import PaperFundTerms


POLICY = "FCI_LOCAL_SHADOW_CASH_PARKING_V1"
HISTORICAL_MODEL = "FCI_CLASS_SUBSCRIPTION_REDEMPTION_MODEL_V1"
FORWARD, REPLAY = "FORWARD_SHADOW", "HISTORICAL_REPLAY"
NATIVE_FORWARD = "IOL_SYMBOL_FORWARD_SCENARIO"
TENURE = "IOL_NAV_HOLD_MONTHS"
NATIVE_POLICY = "FCI_IOL_DAILY_SYMBOL_SIMULATION_V1"
CONDITIONAL_POLICY = "FCI_CAFCI_CONDITIONAL_CLASS_SIMULATION_V1"
NATIVE, ENRICHED, CONDITIONAL = "IOL_NATIVE_SYMBOL_DAILY", "IOL_DAILY_WITH_CAFCI_CLASS", "CAFCI_CLASS_CONDITIONAL_NO_IOL_BINDING"
_CANDIDATES = Path(__file__).with_name("fci_cafci_candidates_20261204.json")
_CANDIDATES_SHA = "cf7e8a8abe5333f6d3ad627529b366ec88d6a6636a89d4bccfc65e2ce2083025"
_IOL_REDEMPTION = Path(__file__).with_name("fci_iol_redemption_20261205.json")
_IOL_REDEMPTION_SHA = "a9c291fff7523fd5b8102e56f8bfa21a9bb88b30e42a88cdb0dc2acd6f406853"
_SCENARIO_CASH = {"ARS": Decimal("1000.00"), "USD": Decimal("100.00"),
                  "USD_MEP": Decimal("100.00"), "USD_CCL": Decimal("100.00")}
_BUDGET = FundAllocationBudget(Decimal("2000.00"), Decimal("1000.00"), Decimal("1000.00"),
                               Decimal("1000.00"), 10, 1)
_RISK = FundCashStrategyRisk(Decimal(0), Decimal("1000.00"), 86400, Decimal("0.5"))
_CUTOFF = time(15)


def _window(at):
    return byma_paper_spot_open(at) and at.astimezone(TZ).time() < _CUTOFF


@lru_cache(maxsize=1)
def _iol_redemption_panel():
    raw = _IOL_REDEMPTION.read_bytes()
    if sha256(raw).hexdigest() != _IOL_REDEMPTION_SHA:
        raise ValueError("FCI_IOL_REDEMPTION_PANEL_DIGEST_INVALID")
    panel = json.loads(raw)
    if panel["schema"] != "rc6.iol-fund-channel-redemption.v1":
        raise ValueError("FCI_IOL_REDEMPTION_PANEL_SCHEMA_INVALID")
    return panel


def _channel_terms(terms, at):
    """Apply IOL's published redemption window to new decisions after observation."""
    panel = _iol_redemption_panel()
    listed = panel["funds"].get(terms["instrument"])
    captured = aware_datetime(panel["known_at"])
    if captured > at or not listed or listed["currency"] != terms["currency"]:
        return terms
    days = listed["business_days"]
    if type(days) is not int or days not in (0, 1, 2):
        raise ValueError("FCI_IOL_REDEMPTION_DAYS_INVALID")
    return {**terms, "channel_settlement_days": days, "settlement_days": days,
            "class_settlement_days": terms["settlement_days"] if terms.get("cafci_class_id") else None,
            "cash_strategy_eligible": (terms.get("currency") == "ARS" and terms.get("category_code") == "3"
                                       and terms.get("horizon_code") == "1" and terms.get("money_market_type") == "Clásico"
                                       and days == 0),
            "terms_known_at": max(aware_datetime(terms["terms_known_at"]), captured).isoformat(),
            "provenance": {**terms["provenance"], "redemption_terms": "IOL_PUBLIC_CHANNEL_DATED",
                           "redemption_terms_known_at": captured.isoformat(), "redemption_terms_url": panel["source_url"],
                           "redemption_terms_extract_sha256": _IOL_REDEMPTION_SHA,
                           "cash_payment": "MODELED_AT_BYMA_CLOSE_AFTER_IOL_CHANNEL_REDEMPTION_DAYS"}}


def _forward_budget(realized):
    if not isinstance(realized, str) or not re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,2})?", realized):
        raise ValueError("FCI_SHADOW_CASH_BALANCE_UNVERIFIED")
    available = _BUDGET.available_cash_ars + Decimal(realized)
    amount = min(_BUDGET.maximum_position_ars, available - _BUDGET.minimum_cash_buffer_ars,
                 available * _RISK.max_fund_exposure_fraction).quantize(Decimal(".01"), rounding=ROUND_DOWN)
    if amount <= 0:
        raise ValueError("FCI_SHADOW_CASH_BUFFER_LIMIT")
    return replace(_BUDGET, available_cash_ars=available, requested_subscription_ars=amount)


def _opening_cash(terms, budget):
    currency = terms["currency"]
    amount = budget.requested_subscription_ars if budget else _SCENARIO_CASH[currency]
    contract = PaperFundTerms(terms["instrument"], "FCI", currency, "BYMA", "LOCAL_SHADOW", POLICY,
                              paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
                              paper_subscription_min=Decimal(terms["minimum_subscription"]))
    fee = (amount * Decimal(terms["subscription_fee_pct"]) / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    contract.subscription_amount(amount - fee)
    if budget:
        reasons = fund_liquidity_limit_reasons(budget, _RISK)
        cash = project_fund_subscription_cash(subscription_net_ars=amount-fee, fee_ars=fee,
            available_cash_ars=budget.available_cash_ars, minimum_cash_buffer_ars=budget.minimum_cash_buffer_ars,
            maximum_position_ars=budget.maximum_position_ars)
        if currency != "ARS" or reasons or not cash.within_cash_limit or not cash.within_position_limit:
            raise ValueError("FCI_SHADOW_CASH_LIMIT")
    return format(amount, ".2f")


def _base(symbol, currency, basis, reference, source_at):
    return {"family": "FCI", "instrument": symbol, "currency": currency, "strategy": STRATEGY if basis == FORWARD else HISTORICAL_MODEL,
            "basis": basis, "reference": reference, "source_at": source_at,
            "execution": "SIMULATION", "account_terms": "NO_VERIFICADO", "entry_authority": False}


def _status(symbol, currency, state, reason, at, *, source_at=None):
    row = _base(symbol, currency, FORWARD, f"fci:assessment:{symbol}", source_at or at.isoformat())
    return {**row, "state": state, "reason": reason,
            "source_clock_basis": "SOURCE_CAPTURE" if source_at else "WORKER_EVALUATION_ONLY"}


def _public_terms(symbol, item, comparison, at):
    document = frozen_class_terms()
    public = document["classes"].get(symbol, {})
    if (aware_datetime(document["known_at"]) > at or item.get("status") != "UNIQUE_NAV_MATCH"
            or any(public.get(key) != item.get(key) for key in ("cafci_class_id", "cnv_fund_id", "currency", "class_name"))
            or public.get("quality_holds") != []):
        raise ValueError("FCI_SHADOW_CLASS_TERMS_UNVERIFIED")
    for field in ("minimum_subscription", "subscription_fee_pct", "redemption_fee_pct"):
        if public.get(field) is None:
            raise ValueError("FCI_SHADOW_" + field.upper() + "_UNKNOWN")
    if type(public.get("settlement_days")) is not int or not 0 <= public["settlement_days"] <= 10:
        raise ValueError("FCI_SHADOW_SETTLEMENT_DAYS_UNKNOWN_OR_OUTSIDE_MODEL")
    liquid = (public["currency"] == "ARS" and public["category_code"] == "3" and
              public["horizon_code"] == "1" and public["money_market_type"] == "Clásico" and public["settlement_days"] == 0)
    return {**public, "instrument": symbol, "broker_symbol": symbol, "broker_symbol_binding": "IOL_CAFCI_TWO_DATED_NAVS_UNIQUE",
            "valuation_basis": ENRICHED, "terms_known_at": comparison["known_at"], "policy": POLICY, "cash_strategy_eligible": liquid,
            "provenance": {"identity": "IOL_CAFCI_TWO_DATED_NAVS_UNIQUE", "class_match_sha256": FCI_COMPARISON_SHA256,
                           "nav_comparison_known_at": comparison["known_at"], "public_terms_sha256": document["source_sha256"],
                           "public_terms_extract_sha256": TERMS_SHA256, "commercial_rules": "LOCAL_SHADOW_MODEL",
                           "cutoff_art": "15:00",
                           "cash_payment": "MODELED_AT_BYMA_CLOSE_AFTER_REPORTED_SETTLEMENT_DAYS",
                           "fees": "REPORTED_ENTRY_PERCENT_OF_RESERVED_CASH_EXIT_PERCENT_OF_UNIT_PROCEEDS",
                           "unit_rounding": "0.0000001_ROUND_DOWN", "cash_rounding": "0.01_ROUND_HALF_UP",
                           "account_receipt": False}}


def _subscription(terms, basis, day, at, source_at, support, budget=None):
    policy = POLICY if basis == FORWARD else terms.get("scenario_policy", HISTORICAL_MODEL)
    case_id = terms["cafci_class_id"] if terms.get("cafci_class_id") else terms["instrument"]
    ref = f'fci:{policy}:{basis}:{case_id}:{day}'
    return {**_base(terms["instrument"], terms["currency"], basis, ref, source_at), **terms,
            "policy": policy, "strategy": STRATEGY if basis == FORWARD else policy, "entry_cash": _opening_cash(terms, budget),
            "entry_at": at.isoformat(), "entry_valuation_date": day, "signal_reference": support,
            "state": "OPEN", "reason": "FCI_SHADOW_SUBSCRIPTION_NAV_PENDING"}


def _economics(opened, entry_nav, exit_nav=None):
    return reconcile_shadow_fund_cash(opened["entry_cash"], entry_nav, exit_nav,
                                      subscription_fee_pct=opened["subscription_fee_pct"],
                                      redemption_fee_pct=opened["redemption_fee_pct"])


def _allocate(opened, mark):
    return {**opened, **_economics(opened, mark["nav"]), "entry_nav": mark["nav"],
            "entry_nav_reference": mark["reference"], "entry_nav_known_at": mark["known_at"],
            "reason": "FCI_SHADOW_REDEMPTION_WINDOW_PENDING"}


def _request_redemption(opened, at):
    return {**opened, "redemption_requested_at": at.isoformat(), "exit_valuation_date": at.astimezone(TZ).date().isoformat(),
            "reason": "FCI_SHADOW_REDEMPTION_NAV_PENDING"}


def _value_redemption(opened, mark):
    value = _economics(opened, opened["entry_nav"], mark["nav"])
    # The marked redemption is a receivable. No money or P&L is booked until the simulated payment.
    due = business_date(date.fromisoformat(mark["valuation_date"]), opened["settlement_days"])
    return {**opened, "exit_nav": mark["nav"], "exit_nav_reference": mark["reference"],
            "exit_nav_known_at": mark["known_at"], "redemption_cash": value["redemption_cash"],
            "redemption_rounding_cash": value["redemption_rounding_cash"], "cash_available_date": due.isoformat(),
            "maturity_at": datetime.combine(due, BYMA_PAPER_SPOT_CLOSE, TZ).isoformat(),
            "reason": "FCI_SHADOW_REDEMPTION_CASH_PENDING"}


def _pay(opened, at):
    return {**opened, **_economics(opened, opened["entry_nav"], opened["exit_nav"]),
            "state": "CLOSED", "reason": "FCI_SHADOW_REDEMPTION_SETTLED", "exit_at": at.isoformat()}


def _events(row):
    replay = row["basis"] == REPLAY
    def posting(kind, at, cash="0.00", **details):
        return {"kind": kind, "at": at, "cash_delta": cash, "currency": row["currency"], **details}

    def valuation_clock(side):
        if replay:
            return datetime.combine(date.fromisoformat(row[side + "_valuation_date"]), BYMA_PAPER_SPOT_CLOSE, TZ).isoformat()
        return row[side + "_nav_known_at"]

    events = [posting("SHADOW_SUBSCRIPTION_RESERVED", row["entry_at"], "-" + row["entry_cash"])]
    if row.get("units"):
        events.append(posting("SHADOW_UNITS_ALLOCATED", valuation_clock("entry"),
                              units=row["units"], nav_reference=row["entry_nav_reference"],
                              known_at=row["entry_nav_known_at"]))
    if row.get("redemption_requested_at"):
        events.append(posting("SHADOW_REDEMPTION_REQUESTED", row["redemption_requested_at"]))
    if row.get("exit_nav"):
        events.append(posting("SHADOW_REDEMPTION_MARKED", valuation_clock("exit"),
                              nav_reference=row["exit_nav_reference"], known_at=row["exit_nav_known_at"]))
    if row["state"] == "CLOSED":
        events.append(posting("SHADOW_CASH_SETTLED", row["exit_at"], row["exit_cash"]))
    return {**row, "events": events}


def _retrospective(terms, comparison, at):
    marks = frozen_histories()[terms["instrument"]]
    return _daily_replay(terms, marks, comparison["known_at"], comparison["broker_observation_sha256"], at,
                         "FIRST_JOINT_IOL_CAFCI_CAPTURE")


def _daily_replay(terms, marks, known, support, at, clock_basis):
    # Earliest pair of consecutive sessions, independently of the direction or amount of the return.
    days = sorted(marks)
    pair = next(((a, b) for a, b in zip(days, days[1:])
                 if business_date(date.fromisoformat(a), 1).isoformat() == b), None)
    if not pair:
        raise ValueError("FCI_SHADOW_REPLAY_MISSING_NEXT_VALUATION")
    start, end = pair
    observed = max(map(aware_datetime, (known, marks[start]["known_at"], marks[end]["known_at"])))
    if observed > at:
        raise ValueError("FCI_SHADOW_NAV_NOT_YET_KNOWN")
    entry, request = (datetime.combine(date.fromisoformat(d), time(12), TZ) for d in (start, end))
    result = _subscription(terms, REPLAY, start, entry, observed.isoformat(), support)
    result = _value_redemption(_request_redemption(_allocate(result, marks[start]), request), marks[end])
    maturity = aware_datetime(result["maturity_at"])
    if maturity <= at:
        result = _pay(result, maturity)
    return _events({**result, "model_clock": "RETROSPECTIVE_LOCAL_NOON_REQUESTS",
                    "capital_scope": "ISOLATED_PER_SYMBOL_SCENARIO" if terms.get("valuation_basis") == NATIVE else "ISOLATED_PER_CLASS_SCENARIO",
                    "valuation_date": end, "observed_nav": marks[end]["nav"], "observed_nav_known_at": marks[end]["known_at"],
                    "observed_nav_reference": marks[end]["reference"], "source_clock_basis": clock_basis,
                    "point_in_time_strategy_performance": False})


def _forward(terms, pending, cash_free, realized, history, marks, at, *, basis=FORWARD):
    local = at.astimezone(TZ)
    symbol, currency = terms["instrument"], terms["currency"]
    if len(pending) > 1:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_MULTIPLE_OPEN_RESERVATIONS", at)
    known = (history or {}).get("last_read_at")
    if pending:
        # The worker re-presents its durable open row. Keep the original debit, identity and fill clocks.
        row = dict(pending[0])
        if (row.get("state") != "OPEN" or row.get("cafci_class_id") != terms.get("cafci_class_id")
                or row.get("currency") != currency or row.get("instrument") != symbol or row.get("basis") != basis
                or row.get("policy") != (POLICY if basis == FORWARD else NATIVE_POLICY) or aware_datetime(row["entry_at"]) > at):
            raise ValueError("FCI_SHADOW_OPEN_IDENTITY_MISMATCH")
        for key in ("entry_valuation_date", "exit_valuation_date"):
            previous = (history or {}).get("marks", {}).get(row.get(key), {})
            if previous.get("conflict_known_at") and aware_datetime(previous["conflict_known_at"]) <= at:
                return {**row, "reason": "FCI_SHADOW_NAV_REVISION_REVIEW"}
        if not row.get("entry_nav"):
            mark = marks.get(row["entry_valuation_date"])
            if not mark or aware_datetime(mark["known_at"]) < aware_datetime(row["entry_at"]):
                return row
            row = _allocate(row, mark)
            row["source_at"] = max(aware_datetime(row["source_at"]), aware_datetime(mark["known_at"])).isoformat()
        if not row.get("redemption_requested_at"):
            if (not _window(at) or local.date().isoformat() <= row["entry_valuation_date"]
                    or local.date().isoformat() < row.get("review_from", "")):
                return row
            row = _request_redemption(row, at)
        if not row.get("exit_nav"):
            mark = marks.get(row["exit_valuation_date"])
            if not mark or aware_datetime(mark["known_at"]) < aware_datetime(row["redemption_requested_at"]):
                return row
            row = _value_redemption(row, mark)
            row["source_at"] = max(aware_datetime(row["source_at"]), aware_datetime(mark["known_at"])).isoformat()
        return _pay(row, at) if at >= aware_datetime(row["maturity_at"]) else row
    if basis == FORWARD and not terms["cash_strategy_eligible"]:
        reason = "FCI_CASH_STRATEGY_ARS_ONLY" if currency != "ARS" else "FCI_CASH_STRATEGY_REQUIRES_CLASSIC_MONEY_MARKET_T0"
        return _status(symbol, currency, "EVALUATED", reason, at, source_at=known)
    if not _window(at):
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED", at, source_at=known)
    prior = business_date(local.date(), -1).isoformat()
    if prior in (history or {}).get("marks", {}) and prior not in marks:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_NAV_REVISION_REVIEW", at, source_at=known)
    if prior not in marks:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_FRESH_NAV_REQUIRED", at, source_at=known)
    # A VCP belongs to its valuation session. A new HTTP read cannot change that session.
    signal = marks[prior]
    known = max(aware_datetime(signal["known_at"]), aware_datetime(terms["terms_known_at"])).isoformat()
    if basis in (NATIVE_FORWARD, TENURE):
        return {**_subscription(terms, basis, local.date().isoformat(), at, known, signal["reference"]),
                "capital_scope": "ISOLATED_PER_SYMBOL_SCENARIO"}
    if not cash_free:
        return _status(symbol, currency, "EVALUATED", "FCI_SHADOW_CASH_ALREADY_RESERVED", at, source_at=known)
    try:
        budget = _forward_budget(realized)
        opened = _subscription(terms, FORWARD, local.date().isoformat(), at, known, marks[prior]["reference"], budget)
    except ValueError as exc:
        return _status(symbol, currency, "HOLD", str(exc), at, source_at=known)
    return {**opened, "capital_scope": "ONE_SHARED_ARS_SHADOW_RESERVATION", "minimum_cash_buffer": str(budget.minimum_cash_buffer_ars),
            "cash_available_before": str(budget.available_cash_ars), "cash_available_after_entry": str(budget.available_cash_ars - Decimal(opened["entry_cash"]))}


def _latest(row, marks, archive, history):
    # A completed later native valuation may be visible even when subscriptions are closed.
    conflicted = set((history or {}).get("marks", {})) - set(marks)
    if conflicted:
        row["nav_conflict_dates"] = sorted(conflicted)
    all_dates = (set(archive) | set(marks)) - conflicted
    if all_dates:
        key = max(all_dates)
        mark = marks.get(key) or archive[key]
        row.update(observed_nav=mark["nav"], valuation_date=key, observed_nav_known_at=mark["known_at"],
                   observed_nav_reference=mark["reference"])
    row["daily_bars_observed"] = len(all_dates)
    row["last_iol_read_at"] = (history or {}).get("last_read_at")
    return row


@lru_cache(maxsize=1)
def _candidate_document():
    raw = _CANDIDATES.read_bytes()
    if sha256(raw).hexdigest() != _CANDIDATES_SHA:
        raise ValueError("FCI_CAFCI_CANDIDATE_DIGEST_INVALID")
    data = json.loads(raw)
    if data["schema"] != "rc6.cafci-conditional-class-scenarios.v1" or data["broker_symbol_binding"] != "NO_VERIFICADO":
        raise ValueError("FCI_CAFCI_CANDIDATE_SCOPE_INVALID")
    return data


def _conditional_classes(at):
    document = _candidate_document()
    known = document["known_at"]
    if aware_datetime(known) > at:
        return []
    rows = []
    for item in document["classes"]:
        symbol, currency = "CAFCI" + str(item["cafci_class_id"]), item["currency"]
        terms = {**item, "instrument": symbol, "valuation_basis": CONDITIONAL,
                 "scenario_policy": CONDITIONAL_POLICY, "broker_symbol_binding": "NO_VERIFICADO",
                 "terms_known_at": known, "cash_strategy_eligible": False,
                 "provenance": {"identity": "CAFCI_CLASS_ID_ONLY", "source_sha256": document["source_sha256"],
                               "source_extract_sha256": _CANDIDATES_SHA, "account_receipt": False,
                               "fees": "CAFCI_PUBLISHED_PERCENT", "cash_payment": "MODELED_AT_BYMA_CLOSE_AFTER_REPORTED_SETTLEMENT_DAYS"}}
        if (item["quality_holds"] or item["valuation_date"] != document["report_date"]
                or item["previous_date"] != document["previous_date"] or not item["previous_nav"]):
            hold = _status(symbol, currency, "HOLD", "FCI_CAFCI_CANDIDATE_NAV_STALE", at, source_at=known)
            rows.append({**hold, **terms, "basis": REPLAY, "strategy": CONDITIONAL_POLICY,
                         "observed_nav": item["nav"], "observed_nav_known_at": known})
            continue
        marks = {day: {"valuation_date": day, "nav": nav, "known_at": known,
                       "reference": f'{document["source_sha256"]}:{symbol}:{day}'}
                 for day, nav in ((item["previous_date"], item["previous_nav"]), (item["valuation_date"], item["nav"]))}
        rows.append(_daily_replay(terms, marks, known, document["source_sha256"], at, "CAFCI_CLASS_PUBLICATION_CAPTURE"))
    return rows


def _native_terms(symbol, currency, description, known):
    # Local scenario assumptions are independent of the broker's account terms and the candidate share classes.
    return {"instrument": symbol, "currency": currency, "broker_symbol": symbol, "broker_description": description,
            "cafci_class_id": None, "class_name": None, "broker_symbol_binding": "NO_VERIFICADO",
            "valuation_basis": NATIVE, "scenario_policy": NATIVE_POLICY, "terms_known_at": known,
            "cash_strategy_eligible": False, "terms_source": "LOCAL_SHADOW_ASSUMPTIONS",
            "minimum_subscription": "0.01", "subscription_fee_pct": "0",
            "redemption_fee_pct": "0", "settlement_days": 1,
            "provenance": {"identity": "IOL_NATIVE_FCI_SYMBOL_MARKET_CURRENCY", "account_receipt": False,
                           "commercial_rules": "LOCAL_SHADOW_ONLY", "fees": "ASSUMED_ZERO_NOT_ACCOUNT_VERIFIED",
                           "cash_payment": "SIMULATED_NEXT_BUSINESS_DAY_AT_CLOSE", "cutoff_art": "15:00"}}


def _entry_read_hold(read):
    if read.get("state") == "SYMBOL_NOT_FOUND":
        return "FCI_IOL_SYMBOL_NOT_FOUND"
    if read.get("state") == "READ_FAILED" and "IDENTITY" in str(read.get("reason") or ""):
        return "FCI_IOL_DAILY_IDENTITY_CONFLICT"
    return None


def _native_rows(terms, history, marks, pending, read, at, *, continuation_only=False):
    symbol, currency = terms["instrument"], terms["currency"]
    known = terms["terms_known_at"]
    rows = []
    if not continuation_only and len(marks) >= 2:
        try:
            replay = _daily_replay(terms, marks, known, "IOL_REST_DAILY_BARS:" + symbol, at, "IOL_DAILY_BARS_CAPTURE")
            rows.append({**replay, "last_iol_read_at": history["last_read_at"], "daily_bars_observed": len(marks)})
        except ValueError as exc:
            if str(exc) != "FCI_SHADOW_REPLAY_MISSING_NEXT_VALUATION":
                raise
    terms = _channel_terms(terms, at)
    blocked = _entry_read_hold(read)
    if not pending and (not marks or blocked):
        reason = blocked or {"HISTORY_NOT_FOUND": "FCI_IOL_DAILY_ENDPOINT_NOT_FOUND",
                  "READ_FAILED": "FCI_IOL_DAILY_READ_FAILED", "NO_BARS_RETURNED": "FCI_IOL_DAILY_SERIES_EMPTY"}.get(
                      read.get("state") or (history or {}).get("last_read_state"), "FCI_IOL_DAILY_NAV_REQUIRED")
        decision = _status(symbol, currency, "HOLD", reason, at, source_at=read.get("attempted_at") or known)
    else:
        decision = _forward(terms, pending, True, None, history, marks, at, basis=NATIVE_FORWARD)
        if decision["state"] in {"OPEN", "CLOSED"}:
            decision = _events(decision)
    row = {**terms, **decision, "basis": NATIVE_FORWARD, "strategy": NATIVE_POLICY}
    if row["state"] in {"HOLD", "EVALUATED"}:
        row["reference"] = "fci:native-assessment:" + symbol
    row = _latest(row, marks, {}, history)
    if not pending and _window(at):
        row["expected_valuation_date"] = business_date(at.astimezone(TZ).date(), -1).isoformat()
    if read:
        row.update(last_iol_attempt_at=read["attempted_at"], daily_read_state=read.get("state"), daily_read_reason=read.get("reason"))
    rows.append(row)
    return rows


def _monthly(terms, history, marks, pending, read, at, *, continuation_only=False):
    """Shadow only. Separate subscriptions, never debit the treasury sleeve."""
    from .tenure import TERMS, anniversary
    terms = _channel_terms(terms, at)
    if not pending and (not marks or _entry_read_hold(read) or not _window(at)):
        return []
    scenarios = []
    for months in TERMS:
        prior = [r for r in pending if r.get("tenure_months") == months]
        if not prior and (continuation_only or _entry_read_hold(read)):
            continue
        if prior and any(not same_fund_description(r.get("broker_description"), terms["broker_description"])
                         or r.get("currency") != terms["currency"] for r in prior):
            continue
        row = _forward(terms, prior, True, None, history, marks, at, basis=TENURE)
        if row["state"] not in {"OPEN", "CLOSED"}:
            continue
        if not prior:
            row = {**row, "tenure_months": months, "reference": row["reference"] + f":{months}m",
                   "review_from": anniversary(date.fromisoformat(row["entry_valuation_date"]), months).isoformat()}
        scenarios.append(_events(row))
    return scenarios


def _receipt_at(value, field, at):
    if not isinstance(value, dict):
        return False
    try:
        return aware_datetime(value[field]) <= at
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def evaluate(sources, as_of, *, continuation_only=False):
    """Return replay, funding decision and instrument-level coverage without contacting providers."""
    at = aware_datetime(as_of)
    reports = sources.get("IOL_FAMILY_REFERENCE")
    reports = reports if isinstance(reports, dict) else {}
    histories, assets, reads = (reports[k] if isinstance(reports.get(k), dict) else {}
                               for k in ("fci_nav_histories", "fci_asset_references", "fci_nav_reads"))
    active = [row for row in sources.get("OPEN_FAMILY_CASES", ()) if isinstance(row, dict) and row.get("family") == "FCI"]
    if continuation_only:
        active = [row for row in active if row.get("basis") in (NATIVE_FORWARD, FORWARD, TENURE)]
        if not active:
            return []
    cash_free = not any(row.get("basis") == FORWARD for row in active)
    rows = []
    # Each static enrichment has its own availability. A native daily history is usable without either file.
    try:
        comparison = dated_iol_fund_comparison()
        items = comparison["funds"] if aware_datetime(comparison["known_at"]) <= at else {}
    except (OSError, KeyError, TypeError, ValueError):
        comparison, items = {}, {}
    try:
        archive, archive_assets = (frozen_histories(), frozen_native_assets()) if aware_datetime(ARCHIVE_KNOWN_AT) <= at else ({}, {})
    except (OSError, KeyError, TypeError, ValueError):
        archive, archive_assets = {}, {}
    universe = set(items) | set(archive_assets) | set(histories) | set(assets) | set(reads) | {
        r["instrument"] for r in active if r.get("basis") in (NATIVE_FORWARD, FORWARD, TENURE)}
    if continuation_only:
        universe = {r["instrument"] for r in active}
    # One treasury allocation per tick, in stable class order among equivalently eligible funds.
    for symbol in sorted(universe, key=lambda key: ((items.get(key) or {}).get("cafci_class_id", 0), key)):
        item, history, asset = items.get(symbol, {}), histories.get(symbol), assets.get(symbol) or {}
        pending = [case for case in active if case.get("instrument") == symbol]
        read = reads.get(symbol) or {}
        if not _receipt_at(read, "attempted_at", at) or (read.get("symbol"), read.get("market")) != (symbol, "BCBA"):
            read = {}
        if (not _receipt_at(asset, "observed_at", at)
                or (asset.get("asset"), asset.get("market"), asset.get("transport")) != (symbol, "BCBA", "IOL_REST")):
            asset = {}
        archived_asset = archive_assets.get(symbol, {})
        if not (item or archived_asset or history or asset or pending):
            if read:
                currency = read.get("currency") or read.get("requested_currency")
                issue = _entry_read_hold(read) or {"HISTORY_NOT_FOUND": "FCI_IOL_DAILY_ENDPOINT_NOT_FOUND"}.get(
                    read.get("state"), "FCI_IOL_DAILY_READ_FAILED")
                row = _status(symbol, currency if currency in _SCENARIO_CASH else "", "HOLD", issue, at, source_at=read["attempted_at"])
                rows.append({**row, "basis": NATIVE_FORWARD, "reference": "fci:native-assessment:" + symbol,
                             "strategy": NATIVE_POLICY, "valuation_basis": NATIVE, "requested_symbol": symbol,
                             "currency_basis": "IOL_ASSET_INFO" if read.get("currency") else "LOOKUP_REQUEST_ONLY",
                             "cafci_class_id": None, "broker_symbol_binding": "NO_VERIFICADO", "daily_bars_observed": 0,
                             "last_iol_attempt_at": read["attempted_at"], "daily_read_state": read.get("state"),
                             "daily_read_reason": read.get("reason")})
            continue
        terms = None
        archived = archive.get(symbol, {})
        if item.get("status") == "UNIQUE_NAV_MATCH":
            try:
                terms = _public_terms(symbol, item, comparison, at)
                if archived and not continuation_only:
                    rows.append(_retrospective(terms, comparison, at))
            except (OSError, KeyError, TypeError, ValueError):
                terms = None
        if continuation_only and not history:
            continue
        if history is not None and not isinstance(history, dict):
            rows.append(_status(symbol, item.get("currency") or "", "HOLD", "FCI_DAILY_HISTORY_CAPTURE_INVALID", at))
            continue
        currency = ((history or {}).get("currency") or asset.get("currency") or archived_asset.get("currency") or item.get("currency")
                    or (pending[0].get("currency") if pending else None))
        if currency not in _SCENARIO_CASH:
            rows.append(_status(symbol, currency or "", "HOLD", "FCI_IOL_NATIVE_IDENTITY_UNVERIFIED", at))
            continue
        try:
            live_marks = observed_history(history, symbol, currency, at) if history else {}
            if read:
                # A newer accepted history resolves its failed read. A newer master also resolves a missing symbol.
                accepted = (history or {}).get("last_read_at")
                if read.get("stage") == "ASSET_INFO" and asset:
                    accepted = max(filter(None, (accepted, asset["observed_at"])), key=aware_datetime)
                if accepted and aware_datetime(accepted) > aware_datetime(read["attempted_at"]):
                    read = {}
            if continuation_only and _entry_read_hold(read):
                continue
            # Never apply a former class or its commercial terms to an unlinked native listing.
            if history and terms and (history.get("cafci_class_id") != terms["cafci_class_id"] or
                                      history.get("class_match_sha256") != FCI_COMPARISON_SHA256):
                terms, archived = None, {}
            if asset and (not history or aware_datetime(asset["observed_at"]) >= aware_datetime(history["last_read_at"])):
                if history and (asset["currency"] != currency
                                or not same_fund_description(asset.get("description"), history["broker_description"])):
                    raise ValueError("FCI_IOL_MASTER_HISTORY_IDENTITY_CHANGED")
                if terms and (asset["currency"] != terms["currency"] or
                              not same_fund_description(asset.get("description"), item["broker_description"])):
                    terms, archived = None, {}
            native_pending = [case for case in pending if case.get("basis") == NATIVE_FORWARD]
            monthly = [case for case in pending if case.get("basis") == TENURE]
            if continuation_only:
                native_pending = [case for case in native_pending if case["currency"] == currency
                                  and same_fund_description(case.get("broker_description"), history["broker_description"])]
            if not terms or native_pending or monthly:
                if history:
                    known, description = history["last_read_at"], history["broker_description"]
                elif (asset.get("asset"), asset.get("market"), asset.get("transport")) == (symbol, "BCBA", "IOL_REST"):
                    known, description = asset["observed_at"], asset.get("description")
                elif archived_asset:
                    known, description = ARCHIVE_KNOWN_AT, archived_asset["description"]
                elif item:
                    known, description = comparison["broker_known_at"], item.get("broker_description")
                elif native_pending:
                    known, description = native_pending[0]["source_at"], native_pending[0].get("broker_description")
                else:
                    raise ValueError("FCI_IOL_NATIVE_IDENTITY_UNVERIFIED")
                if aware_datetime(known) > at or not isinstance(description, str):
                    raise ValueError("FCI_IOL_NATIVE_IDENTITY_UNVERIFIED")
                # Retain native prices across loss of the optional class data, only for the same IOL listing.
                matching_archive = (archived_asset.get("currency") == currency
                                    and same_fund_description(archived_asset.get("description"), description))
                original_marks = archive.get(symbol, {}) if matching_archive else {}
                disputed = set((history or {}).get("marks", {})) - set(live_marks)
                native_marks = {**{day: mark for day, mark in original_marks.items() if day not in disputed}, **live_marks}
                observed = history
                if not observed and matching_archive:
                    observed = {"last_read_at": ARCHIVE_KNOWN_AT, "last_read_state": "BARS_OBSERVED" if original_marks else "NO_BARS_RETURNED",
                                "marks": original_marks}
                native_terms = _native_terms(symbol, currency, description, known)
                if native_pending or (not continuation_only and not terms):
                    rows.extend(_native_rows(native_terms, observed, native_marks, native_pending, read, at,
                                             continuation_only=continuation_only))
                # A live IOL daily series is required. Archived marks cannot
                # initiate a new long-horizon subscription.
                if history and (monthly or (not continuation_only and not terms)) and sources.get("TENURE_OBSERVE") is True:
                    rows.extend(_monthly(native_terms, history, live_marks, monthly, read, at,
                                         continuation_only=continuation_only))
            if terms:
                terms = _channel_terms(terms, at)
                disputed = set((history or {}).get("marks", {})) - set(live_marks)
                marks = {**{day: mark for day, mark in archived.items() if day not in disputed}, **live_marks}
                strategy_cases = [case for case in pending if case.get("basis") == FORWARD]
                if continuation_only and not strategy_cases:
                    continue
                blocked = _entry_read_hold(read)
                if not strategy_cases and blocked:
                    row = _status(symbol, currency, "HOLD", blocked, at, source_at=read["attempted_at"])
                else:
                    row = _forward(terms, strategy_cases, cash_free, sources.get("FCI_FORWARD_REALIZED_ARS"), history, marks, at)
                if row["state"] in {"OPEN", "CLOSED"}:
                    row = _events(row)
                    cash_free = False
                else:
                    row = {**terms, **row}
                if not strategy_cases and terms["cash_strategy_eligible"] and _window(at):
                    row["expected_valuation_date"] = business_date(at.astimezone(TZ).date(), -1).isoformat()
                row = _latest(row, live_marks, archived, history)
                if not history and archived:
                    row["last_iol_read_at"] = comparison["broker_known_at"]
                if read:
                    row.update(last_iol_attempt_at=read["attempted_at"], daily_read_state=read.get("state"),
                               daily_read_reason=read.get("reason"))
                rows.append(row)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
            reason = str(exc) if str(exc).startswith("FCI_") else "FCI_SHADOW_NAV_SOURCE_OR_OPEN_CASE_INVALID"
            rows.append(_status(symbol, currency, "HOLD", reason, at))
    if continuation_only:
        return rows
    try:
        rows.extend(_conditional_classes(at))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        rows.append(_status("CAFCI", "", "HOLD", "FCI_CAFCI_CANDIDATE_SOURCE_UNVERIFIED", at))
    return rows or [_status("FCI", "", "HOLD", "FCI_IOL_DAILY_NAV_REQUIRED", at)]

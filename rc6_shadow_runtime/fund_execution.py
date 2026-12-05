"""FCI cash parking in the worker's isolated SHADOW book, using observed daily NAVs."""
from datetime import date, datetime, time
from dataclasses import replace
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
import re

from bs_instrument_contracts import aware_datetime
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_CLOSE, TZ, byma_paper_spot_open
from rc6_cafci_fci_reference import FCI_COMPARISON_SHA256, dated_iol_fund_comparison
from rc6_fund_nav_history import TERMS_SHA256, business_date, frozen_class_terms, frozen_histories, observed_history
from rc6_fund_paper_allocator import FundAllocationBudget, project_fund_subscription_cash
from rc6_fund_paper_reconciler import reconcile_shadow_fund_cash
from rc6_fund_paper_strategy import FundCashStrategyRisk, STRATEGY, fund_liquidity_limit_reasons
from rc6_paper_family_lifecycle import PaperFundTerms


POLICY = "FCI_LOCAL_SHADOW_CASH_PARKING_V1"
HISTORICAL_MODEL = "FCI_CLASS_SUBSCRIPTION_REDEMPTION_MODEL_V1"
FORWARD, REPLAY = "FORWARD_SHADOW", "HISTORICAL_REPLAY"
_BUDGET = FundAllocationBudget(Decimal("2000.00"), Decimal("1000.00"), Decimal("1000.00"),
                               Decimal("1000.00"), 10, 1)
_RISK = FundCashStrategyRisk(Decimal(0), Decimal("1000.00"), 86400, Decimal("0.5"))
_CUTOFF = time(15)


def _window(at):
    return byma_paper_spot_open(at) and at.astimezone(TZ).time() < _CUTOFF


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
    amount = budget.requested_subscription_ars if budget else {"ARS": Decimal("1000.00"), "USD": Decimal("100.00")}[currency]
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
    return {**public, "instrument": symbol, "policy": POLICY, "cash_strategy_eligible": liquid,
            "provenance": {"identity": "IOL_CAFCI_TWO_DATED_NAVS_UNIQUE", "class_match_sha256": FCI_COMPARISON_SHA256,
                           "nav_comparison_known_at": comparison["known_at"], "public_terms_sha256": document["source_sha256"],
                           "public_terms_extract_sha256": TERMS_SHA256, "commercial_rules": "LOCAL_SHADOW_MODEL",
                           "cutoff_art": "15:00",
                           "cash_payment": "MODELED_AT_BYMA_CLOSE_AFTER_REPORTED_SETTLEMENT_DAYS",
                           "fees": "REPORTED_ENTRY_PERCENT_OF_RESERVED_CASH_EXIT_PERCENT_OF_UNIT_PROCEEDS",
                           "unit_rounding": "0.0000001_ROUND_DOWN", "cash_rounding": "0.01_ROUND_HALF_UP",
                           "account_receipt": False}}


def _subscription(terms, basis, day, at, source_at, support, budget=None):
    policy = POLICY if basis == FORWARD else HISTORICAL_MODEL
    ref = f'fci:{policy}:{basis}:{terms["cafci_class_id"]}:{day}'
    return {**_base(terms["instrument"], terms["currency"], basis, ref, source_at), **terms,
            "policy": policy, "entry_cash": _opening_cash(terms, budget),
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
    # A fixed first-two-session cash-parking rule. Prices do not select the dates or the class.
    start, end = sorted(marks)[:2]
    day = date.fromisoformat(start)
    if business_date(day, 1).isoformat() != end:
        raise ValueError("FCI_SHADOW_REPLAY_MISSING_NEXT_VALUATION")
    entry, request = (datetime.combine(date.fromisoformat(d), time(12), TZ) for d in (start, end))
    result = _subscription(terms, REPLAY, start, entry, comparison["known_at"], comparison["broker_observation_sha256"])
    result = _value_redemption(_request_redemption(_allocate(result, marks[start]), request), marks[end])
    maturity = aware_datetime(result["maturity_at"])
    if maturity <= at:
        result = _pay(result, maturity)
    return _events({**result, "model_clock": "RETROSPECTIVE_LOCAL_NOON_REQUESTS", "capital_scope": "ISOLATED_PER_CLASS_SCENARIO",
                    "source_clock_basis": "FIRST_JOINT_IOL_CAFCI_CAPTURE", "point_in_time_strategy_performance": False})


def _forward(terms, pending, cash_free, realized, history, marks, at):
    local = at.astimezone(TZ)
    symbol, currency = terms["instrument"], terms["currency"]
    if len(pending) > 1:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_MULTIPLE_OPEN_RESERVATIONS", at)
    known = (history or {}).get("last_read_at")
    if pending:
        # The worker re-presents its durable open row. Keep the original debit, identity and fill clocks.
        row = dict(pending[0])
        if (row.get("state") != "OPEN" or row.get("cafci_class_id") != terms["cafci_class_id"] or row.get("currency") != "ARS"
                or row.get("policy") != POLICY or aware_datetime(row["entry_at"]) > at):
            raise ValueError("FCI_SHADOW_OPEN_IDENTITY_MISMATCH")
        if known:
            row["source_at"] = max(aware_datetime(row["source_at"]), aware_datetime(known)).isoformat()
        for key in ("entry_valuation_date", "exit_valuation_date"):
            previous = (history or {}).get("marks", {}).get(row.get(key), {})
            if previous.get("conflict_known_at") and aware_datetime(previous["conflict_known_at"]) <= at:
                return {**row, "reason": "FCI_SHADOW_NAV_REVISION_REVIEW"}
        if not row.get("entry_nav"):
            mark = marks.get(row["entry_valuation_date"])
            if not mark or aware_datetime(mark["known_at"]) < aware_datetime(row["entry_at"]):
                return row
            row = _allocate(row, mark)
        if not row.get("redemption_requested_at"):
            if not _window(at) or local.date().isoformat() <= row["entry_valuation_date"]:
                return row
            row = _request_redemption(row, at)
        if not row.get("exit_nav"):
            mark = marks.get(row["exit_valuation_date"])
            if not mark or aware_datetime(mark["known_at"]) < aware_datetime(row["redemption_requested_at"]):
                return row
            row = _value_redemption(row, mark)
        return _pay(row, at) if at >= aware_datetime(row["maturity_at"]) else row
    if not terms["cash_strategy_eligible"]:
        reason = "FCI_CASH_STRATEGY_ARS_ONLY" if currency != "ARS" else "FCI_CASH_STRATEGY_REQUIRES_CLASSIC_MONEY_MARKET_T0"
        return _status(symbol, currency, "EVALUATED", reason, at, source_at=known)
    if not _window(at):
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_SUBSCRIPTION_WINDOW_CLOSED", at, source_at=known)
    prior = business_date(local.date(), -1).isoformat()
    if prior in (history or {}).get("marks", {}) and prior not in marks:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_NAV_REVISION_REVIEW", at, source_at=known)
    if not known or aware_datetime(known).astimezone(TZ).date() != local.date() or prior not in marks:
        return _status(symbol, currency, "HOLD", "FCI_SHADOW_FRESH_NAV_REQUIRED", at, source_at=known)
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
    return row


def evaluate(sources, as_of):
    """Return replay, funding decision and instrument-level coverage without contacting providers."""
    at = aware_datetime(as_of)
    try:
        comparison = dated_iol_fund_comparison()
        if aware_datetime(comparison["known_at"]) > at:
            return [_status("FCI", "", "HOLD", "FCI_SHADOW_CLASS_NOT_YET_KNOWN", at)]
        archive = frozen_histories()
        frozen_class_terms()
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return [_status("FCI", "", "HOLD", "FCI_SHADOW_DATED_SOURCE_UNVERIFIED", at)]
    envelope = sources.get("IOL_FAMILY_REFERENCE")
    all_history = envelope.get("fci_nav_histories", {}) if isinstance(envelope, dict) else {}
    active = [row for row in sources.get("OPEN_FAMILY_CASES", ()) if isinstance(row, dict)
              and (row.get("family"), row.get("basis")) == ("FCI", FORWARD)]
    cash_free = not active
    rows = []
    # Equivalent eligible classes compete for one sleeve in stable CAFCI ID order, independent of returns.
    for symbol, item in sorted(comparison["funds"].items(), key=lambda pair: pair[1].get("cafci_class_id", 0)):
        currency = item["currency"]
        if item["status"] != "UNIQUE_NAV_MATCH":
            hold = _status(symbol, currency, "HOLD", "FCI_EXACT_NAV_CLASS_UNVERIFIED", at, source_at=comparison["known_at"])
            rows.append({**hold, "class_comparison_status": item["status"], "matching_classes": item["matching_classes"]})
            continue
        try:
            terms = _public_terms(symbol, item, comparison, at)
            rows.append(_retrospective(terms, comparison, at))
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            reason = str(exc) if str(exc).startswith("FCI_") else "FCI_SHADOW_CLASS_TERMS_UNVERIFIED"
            rows.append(_status(symbol, currency, "HOLD", reason, at, source_at=comparison["known_at"]))
            continue
        try:
            history = all_history.get(symbol)
            marks = observed_history(history, symbol, currency, at) if history else {}
            pending = [case for case in active if case.get("instrument") == symbol]
            row = _forward(terms, pending, cash_free, sources.get("FCI_FORWARD_REALIZED_ARS"), history, marks, at)
            if row["state"] in {"OPEN", "CLOSED"}:
                row = _events(row)
                cash_free = False
            row.update(class_name=item["class_name"], cafci_class_id=item["cafci_class_id"], category=terms["category"],
                       cash_strategy_eligible=terms["cash_strategy_eligible"], settlement_days=terms["settlement_days"])
            rows.append(_latest(row, marks, archive.get(symbol, {}), history))
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
            rows.append(_status(symbol, currency, "HOLD", "FCI_SHADOW_NAV_SOURCE_OR_OPEN_CASE_INVALID", at))
            continue
    return rows

"""Shared point-in-time indicative scenario calculation, never entry authority.

An unchanged bid is a hypothetical exit, not a forecast. The caller must
prove issuer, OOS and native exit admission independently. No write paths.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Iterable

from rc6_market_quote_contract import Quote
from bq_exit_policy import PaperSessionPolicy
from bs_instrument_contracts import (InstrumentContract, aware_datetime, cash_currency,
                                     decimal_value, family_name, utc_microseconds)
from rc6_fixed_income_scenario_contract import (IndicativeScenario, ContractProof, ProjectedFlow, RiskLimits,
                                                INDICATIVE_RESULT)
from rc6_performance.costs import paper_cost_contract


PAPER_ONLY = True
ENTRY_AUTHORITY = False
REAL_ROUTES_USED = ()
FAMILIES = frozenset({"BONOS", "LETRAS", "OBLIGACIONES"})
BOOK_SOURCES = frozenset({"PPI_PRIMARY", "IOL_MCP", "IOL_REST", "BYMA_PUBLIC", "SYNTHETIC_TEST"})
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
ZERO = Decimal(0)


def _clock(value, name):
    try:
        result = utc_microseconds(value)
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("FI_MODEL_" + name + "_INVALID") from exc
    if result is None:
        raise ValueError("FI_MODEL_" + name + "_INVALID")
    return result


def _provenance(ref, digest, source_at, known_at, cutoff):
    if not isinstance(ref, str) or not ref.strip() or not SHA256.fullmatch(str(digest)):
        raise ValueError("FI_MODEL_SOURCE_PROOF_REQUIRED")
    if not _clock(source_at, "SOURCE_AT") <= _clock(known_at, "KNOWN_AT") <= cutoff:
        raise ValueError("FI_MODEL_FUTURE_OR_REVISED_SOURCE")


def _amount(value, label, *, positive=True):
    try:
        return decimal_value(value, label, positive=positive, nonnegative=not positive)
    except ValueError as exc:
        raise ValueError("FI_MODEL_" + label + "_INVALID") from exc


def _identity(quote: Quote, contract: InstrumentContract):
    family = family_name(quote.asset_class)
    if family not in FAMILIES or contract.family != family or quote.market != "BYMA":
        raise ValueError("FI_MODEL_FAMILY_OR_MARKET_UNSUPPORTED")
    monetary = quote.monetary_identity()
    key = (quote.symbol, family, quote.market, monetary[0], quote.settlement)
    if contract.key != key or quote.contract != contract or contract.minimum_quantity is None:
        raise ValueError("FI_MODEL_EXACT_NOMINAL_CONTRACT_REQUIRED")
    if contract.quantity_step != contract.quantity_step.to_integral_value():
        raise ValueError("FI_MODEL_VN_STEP_NOT_INTEGRAL")
    return key


def _blocked(key, at, exit_at, mode, qty, reason, *, flows=(), policy_sha=None):
    return IndicativeScenario(key, at, exit_at, mode, qty, None, None, flows, None,
                          None, policy_sha, (), "BLOCKED", reason, "HOLD")


def evaluate_indicative(quote: Quote, proof: ContractProof, flows: Iterable[ProjectedFlow],
                    limits: RiskLimits, *, quantity_vn, decision_at, planned_exit_at,
                    exit_mode="MARKET_EXIT", book_reference, book_sha256,
                    book_source_kind) -> IndicativeScenario:
    """Score a static-bid carry or fixed-redemption scenario with PIT inputs.

    A positive result is a research hypothesis. No OOS validation, live exit
    liquidity, actual account tariff, or future fixing is implied.
    """
    if not isinstance(quote, Quote) or not isinstance(proof, ContractProof):
        raise ValueError("FI_MODEL_QUOTE_AND_CONTRACT_REQUIRED")
    if book_source_kind not in BOOK_SOURCES:
        raise ValueError("FI_MODEL_BOOK_SOURCE_KIND_UNVERIFIED")
    contract = proof.contract
    if not isinstance(contract, InstrumentContract):
        raise ValueError("FI_MODEL_CONTRACT_REQUIRED")
    key = _identity(quote, contract)
    at = aware_datetime(decision_at).isoformat()
    exit_at = aware_datetime(planned_exit_at).isoformat()
    cutoff, horizon = _clock(at, "DECISION_AT"), _clock(exit_at, "EXIT_AT")
    if horizon <= cutoff or exit_mode not in {"MARKET_EXIT", "MATURITY_REDEMPTION"}:
        raise ValueError("FI_MODEL_EXIT_HORIZON_OR_MODE_INVALID")
    _provenance(proof.source_reference, proof.source_sha256,
                proof.source_at, proof.known_at, cutoff)
    _provenance(book_reference, book_sha256, quote.book_at, quote.observed_at, cutoff)
    if not isinstance(limits, RiskLimits) or not isinstance(limits.max_holding_days, int) or (
        limits.max_holding_days < 1 or
        (aware_datetime(exit_at) - aware_datetime(at)).total_seconds() > limits.max_holding_days * 86400
    ):
        raise ValueError("FI_MODEL_RISK_HORIZON_INVALID")
    qty = _amount(quantity_vn, "QUANTITY_VN")
    if qty < contract.minimum_quantity or qty % contract.quantity_step:
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_VN_LOT_INVALID")
    if quote.time_error(at, require_trade=True, max_age_seconds=120,
                        max_trade_age_seconds=900):
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_BOOK_OR_TRADE_CLOCK_INVALID")
    if PaperSessionPolicy().admission_error(quote, at):
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_ENTRY_SESSION_CLOSED")
    if (exit_mode == "MARKET_EXIT"
            and PaperSessionPolicy().execution_error(quote, exit_at)):
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_EXIT_SESSION_CLOSED")
    ask, bid = _amount(quote.ask, "ASK"), _amount(quote.bid, "BID")
    depth = _amount(quote.ask_size, "ASK_SIZE", positive=False)
    if exit_mode == "MARKET_EXIT":
        depth = min(depth, _amount(quote.bid_size, "BID_SIZE", positive=False))
    if bid > ask or depth <= 0:
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_BOOK_INVALID")
    participation = _amount(limits.participation, "PARTICIPATION")
    if participation > 1 or qty > depth * participation:
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_DEPTH_INSUFFICIENT")
    spread_bps = (ask - bid) / ask * 10000
    if spread_bps > _amount(limits.max_spread_bps, "MAX_SPREAD_BPS"):
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_SPREAD_LIMIT")
    slip = _amount(limits.slippage_fraction, "SLIPPAGE", positive=False)
    stress = _amount(limits.stress_bid_drop, "STRESS", positive=False)
    if slip >= 1 or stress >= 1:
        raise ValueError("FI_MODEL_STRESS_OR_SLIPPAGE_INVALID")
    try:
        if book_source_kind == "IOL_REST":
            # Match the native reviewed EXIT/placement fee model, including
            # its exact variant and historical cutover/schedule identity.
            from rc6_iol_public_secondary_cost_model import native_debt_review_cost
            policy = native_debt_review_cost(key, at)
        else:
            policy = paper_cost_contract(key[1], key[3], at)
        fee_error = policy.binding_error(at)
        diagnostic = policy.diagnostic()
        policy_sha = diagnostic.get("schedule_sha256", diagnostic["policy_sha256"])
    except (ValueError, TypeError):
        return _blocked(key, at, exit_at, exit_mode, qty, "FI_MODEL_PAPER_COST_UNAVAILABLE")
    if fee_error:
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_" + fee_error, policy_sha=policy_sha)
    flow_rows = tuple(flows)
    if not flow_rows:
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_CASHFLOW_SCHEDULE_REQUIRED", policy_sha=policy_sha)
    totals: dict[str, Decimal] = {}
    obligations: set[str] = set()
    scheduled: list[tuple[str, str, str, str]] = []
    redemptions = 0
    for flow in flow_rows:
        if not isinstance(flow, ProjectedFlow) or flow.kind not in {"COUPON", "AMORTIZATION"}:
            raise ValueError("FI_MODEL_FLOW_KIND_INVALID")
        if not flow.obligation_id or flow.obligation_id in obligations:
            raise ValueError("FI_MODEL_FLOW_OBLIGATION_INVALID")
        obligations.add(flow.obligation_id)
        _provenance(flow.source_reference, flow.source_sha256,
                    flow.source_at, flow.known_at, cutoff)
        due = _clock(flow.due_at, "FLOW_DUE_AT")
        if due <= cutoff or due > horizon:
            raise ValueError("FI_MODEL_FLOW_OUTSIDE_HOLDING_HORIZON")
        currency = cash_currency(flow.payment_currency)
        if flow.kind == "COUPON" and due == horizon and exit_mode == "MARKET_EXIT":
            return _blocked(key, at, exit_at, exit_mode, qty,
                            "FI_MODEL_EXIT_DAY_ENTITLEMENT_UNVERIFIED", policy_sha=policy_sha)
        scheduled.append((flow.obligation_id, flow.kind,
                          aware_datetime(flow.due_at).isoformat(), currency))
        amount = _amount(flow.cash_per_vn, "FLOW_CASH_PER_VN") * qty
        totals[currency] = totals.get(currency, ZERO) + amount
        if flow.kind == "AMORTIZATION":
            redemptions += 1
            if exit_mode != "MATURITY_REDEMPTION" or due != horizon:
                return _blocked(key, at, exit_at, exit_mode, qty,
                                "FI_MODEL_AMORTIZATION_REQUIRES_MATURITY_LIFECYCLE",
                                flows=tuple(sorted(totals.items())), policy_sha=policy_sha)
    projection = tuple(sorted(totals.items()))
    if (exit_mode == "MATURITY_REDEMPTION" and redemptions != 1) or (
        exit_mode == "MARKET_EXIT" and redemptions
    ):
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_EXIT_CASHFLOW_INCOMPLETE", flows=projection,
                        policy_sha=policy_sha)
    if any(currency != key[3] for currency in totals):
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_CROSS_CURRENCY_NO_VERIFIED_FX", flows=projection,
                        policy_sha=policy_sha)
    unit = contract.cash_multiplier
    entry_price, exit_price = ask * (1 + slip), bid * (1 - slip)
    entry_gross = entry_price * qty * unit
    entry_fee = policy.leg_cost(entry_gross, decision_at=at)
    entry_cash = entry_gross + entry_fee
    available = _amount(limits.cash_available, "CASH_AVAILABLE")
    allocation = _amount(limits.max_allocation, "MAX_ALLOCATION")
    loss_budget = _amount(limits.max_loss_budget, "MAX_LOSS_BUDGET")
    if entry_cash > min(available, allocation):
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_CASH_OR_ALLOCATION_LIMIT", flows=projection,
                        policy_sha=policy_sha)
    if exit_mode == "MARKET_EXIT":
        exit_gross = exit_price * qty * unit
        exit_cash = exit_gross - policy.leg_cost(exit_gross, decision_at=at)
        stress_gross = bid * (1 - stress) * (1 - slip) * qty * unit
        stressed = stress_gross - policy.leg_cost(stress_gross, decision_at=at)
        stress_loss = max(ZERO, entry_cash - stressed)
    else:
        exit_cash = ZERO  # No secondary-market sale or fictitious exit fee.
        stress_loss = entry_cash  # Full principal at risk on default.
    if stress_loss > loss_budget:
        return _blocked(key, at, exit_at, exit_mode, qty,
                        "FI_MODEL_STRESS_RISK_BUDGET", flows=projection,
                        policy_sha=policy_sha)
    scenario_net = exit_cash + totals.get(key[3], ZERO) - entry_cash
    positive = scenario_net > 0
    return IndicativeScenario(key, at, exit_at, exit_mode, qty, entry_cash,
                          exit_cash, projection, scenario_net, stress_loss,
                          policy_sha, tuple(sorted(scheduled)), INDICATIVE_RESULT,
                          "STATIC_BID_OR_FIXED_REDEMPTION_SCENARIO",
                          "POSITIVE_SCENARIO" if positive else "NONPOSITIVE_SCENARIO",
                          observed_book_source=book_source_kind)

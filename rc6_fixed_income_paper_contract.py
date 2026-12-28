"""PAPER nominal and liquidity contract with factual candidate receipts.

Source: the version-locked algorithms used by FI_NATIVE_INTRADAY_*_PAPER_V1
in product 9c450798. The underlying dated reference-file digests, limits,
decimal rounding and economic policy are unchanged. Candidate receipt v2
omits hypothetical exit shocks and never describes a modeled entry as a fill.
This module has no experimental runtime or publication dependency,
no provider requests, no entry/exit executor and no experimental evaluator.
It consumes explicit IOL reference/quote data supplied by PAPER.
The historical fee-policy identifier remains a digest preimage for v1
economics; the frozen source assets and previously persisted receipts are
not rewritten.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR

from cf_sale_settlement import modeled_sale_settlement_date
from co_market_sessions_hf6 import TZ, byma_paper_spot_open
from rc6_fixed_income_iol_evidence import MAX_BOOK_AGE_SECONDS
from rc6_performance.costs import paper_cost_contract
from rc6_fixed_income_terms_contract import (
    MARKET_FILE, MARKET_SHA256, SCHEDULE_FILE, SCHEDULE_SHA256,
    SUPPLEMENT_FILE, SUPPLEMENT_SHA256, ADAPTIVE_FILE, ADAPTIVE_SHA256,
    REVIEW_FILE, REVIEW_SHA256, QUOTE_RECOVERY_FILE, QUOTE_RECOVERY_SHA256,
    LECAP_FILE, LECAP_SHA256, SUPPLEMENTS, FAMILIES, _FLOW_CONFLICTS,
    _INCOMPLETE_REVIEW, _number, _maturity_day, _market, _source_date, _coverage,
    _coverage_at, _key, _receipt_groups, _RejectedSchedule, _schedule,
    _provider_schedule, _archived_schedule, SYMBOL, debt_issuer,
)


OBSERVED = "OBSERVED_INPUT_MODEL"
CASE_SCHEMA = "rc6.fi-observed-entry-candidate.v2"
HORIZON = timedelta(minutes=30)
BOOK_TTL = timedelta(seconds=MAX_BOOK_AGE_SECONDS)
MAX_QUANTITY = Decimal(10)  # VN, per case
MAX_CASH_ARS = Decimal(25000)  # frozen PAPER v1 modeled ceiling per instrument
CENTS = Decimal("0.01")


def _money(value):
    return format(value.quantize(CENTS), "f")



def _book_prices(row, at, terms, basis):
    quote = row["quote"]
    if not isinstance(quote, dict) or not all(quote.get(k) is not None for k in ("bid", "ask")):
        raise ValueError("FI_MODEL_BOOK_MISSING")
    received = _source_date(row["captured_at"])
    direct = row.get("capture_kind") == "DIRECT_IOL_GATEWAY_QUOTE_AND_DEPTH"
    if direct and not timedelta(0) <= received - _source_date(row.get("capture_started_at")) <= timedelta(seconds=30):
        raise ValueError("FI_MODEL_BOOK_CLOCK_INVALID")
    if basis != OBSERVED:
        raise ValueError("FI_MODEL_OBSERVED_BASIS_REQUIRED")
    if quote.get("provider_book_at"):
        book_at, clock_basis = _source_date(quote["provider_book_at"]), "IOL_NATIVE_BOOK_UPDATE"
    elif direct:
        book_at, clock_basis = received, "DIRECT_GET_RECEIPT_NATIVE_DEPTH_TIME_UNKNOWN"
    else:
        raise ValueError("FI_MODEL_BOOK_CLOCK_INVALID")
    if not book_at <= at or book_at > received or received > at:
        raise ValueError("FI_MODEL_BOOK_CLOCK_INVALID")
    if at - book_at > BOOK_TTL:
        raise ValueError("FI_MODEL_BOOK_STALE")
    if not byma_paper_spot_open(at) or not byma_paper_spot_open(book_at):
        raise ValueError("FI_MODEL_SESSION_CLOSED")
    bid, ask = _number(quote.get("bid")), _number(quote.get("ask"))
    if ask < bid:
        raise ValueError("FI_MODEL_BOOK_CROSSED")
    # REST's top has no native price-unit field. A jump of a factor 100
    # cannot silently turn a per-VN quote into a per-100 cash amount.
    lot = terms["lot"]
    if row.get("units_per_lot") is not None and _number(row["units_per_lot"]) != lot:
        raise ValueError("FI_MODEL_LOT_MISMATCH")
    if not terms.get("anchor"):
        raise ValueError("FI_MODEL_QUOTE_BASIS_UNVERIFIED")
    anchor = _number(terms["anchor"])
    native_quote = quote.get("provider_observed_at")
    quote_at = _source_date(native_quote) if native_quote else received
    if (not native_quote and not direct) or not quote_at <= received or at - quote_at > timedelta(minutes=15):
        raise ValueError("FI_MODEL_QUOTE_CLOCK_INVALID")
    last = _number(quote.get("last"))
    if not anchor / 2 <= min(bid, last) <= max(ask, last) <= anchor * 2:
        raise ValueError("FI_MODEL_QUOTE_BASIS_UNVERIFIED")
    if quote.get("bid_size") is None or quote.get("ask_size") is None:
        raise ValueError("FI_MODEL_DEPTH_INSUFFICIENT")
    bid_size, ask_size = _number(quote.get("bid_size")), _number(quote.get("ask_size"))
    return book_at, bid, ask, bid_size, ask_size, clock_basis



def _row(key, date_key, basis, terms):
    if basis != OBSERVED:
        raise ValueError("FI_MODEL_OBSERVED_BASIS_REQUIRED")
    remaining = [row for row in terms["flows"] if row["payment_date"] >= date_key]
    next_flow = {**remaining[0], "unit": "CASH_PER_VN_PROJECTED"} if remaining else None
    return {"schema": CASE_SCHEMA, "family": key[1], "instrument": key[0], "currency": key[3], "state": "HOLD",
            "reference": "|".join(["FI-INTRADAY-V2", basis, *key, date_key]),
            "basis": basis, "source_at": terms["source_at"], "reason": "FI_MODEL_BOOK_MISSING",
            "detail": {"identity": list(key), "lot_vn": str(terms["lot"]) if terms["lot"] else None,
                       "max_allocation_ars": str(MAX_CASH_ARS), "max_quantity_vn": str(MAX_QUANTITY),
                       "depth_basis": "DISPLAYED_SIZE_ASSUMED_VN_TEN_PERCENT_LIMIT",
                       "schedule_known_at": terms["known_at"], "schedule_source_at": terms["source_at"],
                       "provider_payment_currency": terms.get("provider_payment_currency"),
                       "analytics_symbol": terms.get("analytics_symbol"), "simulation_symbol": terms.get("simulation_symbol"),
                       "fee_basis": "IOL_PUBLIC_GOLD_ESTIMATE_ACCOUNT_UNVERIFIED",
                       "book_basis": "IOL_REST_TOP_ASSUMED_PER_VERIFIED_QUOTED_LOT",
                       "projected_payment": next_flow, "projected_payments_remaining": len(remaining),
                       "model_tir_at_reference": terms.get("tir"), "tir_source_at": terms.get("tir_at"),
                       "tir_currency": terms["flows"][0]["currency"] if terms.get("tir") is not None else None,
                       "schedule_authority": "DATED_IOL_PROJECTION_ISSUER_TERMS_UNVERIFIED",
                       "coupon_cash_booked": False},
            "evidence": {"schedule": terms["reference"], "authority": "MODEL_INPUT_ONLY",
                         "market_data": "IOL_REST",
                         "broker_quantity_rule": "NO_VERIFICADO", "entry_authority": False},
            "events": []}



def _fee_contract(key, at):
    baseline = paper_cost_contract(key[1], key[3], at)
    tariff = _market()["tariff"]
    dated_cost = replace(baseline, policy_version="IOL_GOLD_SHADOW_SECONDARY_DEBT_20261205",
        known_at=tariff["known_at"], effective_at=tariff["known_at"], source=tariff["source"],
        commission=Decimal(tariff["commission"]), rights=Decimal(tariff["rights"]),
        commission_vat=tariff["vat_on_commission"], rights_vat=tariff["vat_on_rights"],
        clearing=Decimal(0), premium_rights=Decimal(0), clearing_vat=False, premium_rights_vat=False,
        minimum_commission=Decimal(0), tiers=())
    return dated_cost




def _step(case, key, terms, at, book, *, propose=None, cost_policy=None):
    """Evaluate the frozen versioned PAPER entry model on one observed IOL book."""
    if case["basis"] != OBSERVED:
        raise ValueError("FI_MODEL_OBSERVED_BASIS_REQUIRED")
    if _source_date(terms["known_at"]) > at:
        raise ValueError("FI_MODEL_TERMS_NOT_KNOWN")
    day = at.astimezone(TZ).date()
    if not byma_paper_spot_open(at):
        raise ValueError("FI_MODEL_SESSION_CLOSED")
    start = day
    due = [flow for flow in terms["flows"] if date.fromisoformat(flow["payment_date"]) >= start]
    if not due or day >= date.fromisoformat(terms["maturity"]):
        raise ValueError("FI_MODEL_MATURITY_OR_SCHEDULE_EXHAUSTED")
    settlement = modeled_sale_settlement_date(key[4], at, family=key[1], market=key[2], currency=key[3])
    if not settlement:
        raise ValueError("FI_MODEL_SETTLEMENT_DATE_UNVERIFIED")
    if date.fromisoformat(due[0]["payment_date"]) <= date.fromisoformat(settlement):
        raise ValueError("FI_MODEL_DISTRIBUTION_RECEIPT_REQUIRED")
    case["detail"]["projected_payment"] = {**due[0], "unit": "CASH_PER_VN_PROJECTED"}
    book_at, bid, ask, bid_size, ask_size, clock_basis = _book_prices(book, at, terms, case["basis"])
    case["source_at"] = book_at.isoformat()
    spread = (ask - bid) / ask * 10000
    lot = terms["lot"]
    if cost_policy is None:
        cost = _fee_contract(key, at)
    else:
        from rc6_iol_public_secondary_cost_model import BASIS
        if (cost_policy.market_data_identity != key or cost_policy.fee_assumption_basis != BASIS
                or cost_policy.rebate_policy != "NONE"):
            raise ValueError("FI_NATIVE_PUBLIC_COST_POLICY_MISMATCH")
        cost = cost_policy
    costed_at = at
    if cost.binding_error(costed_at):
        raise ValueError("FI_MODEL_FEE_UNKNOWN")
    meta = case["detail"]
    meta.update(bid=str(bid), ask=str(ask), spread_bps=str(spread.quantize(CENTS)),
                book_clock_basis=clock_basis, provider_book_at=book["quote"].get("provider_book_at"),
                modeled_settlement_date=settlement, cash_basis="MODELED_T1_CONSIDERATION",
                captured_at=book["captured_at"], fee_policy_sha256=cost.diagnostic()["policy_sha256"],
                fee_known_at=cost.known_at, commission_rate=str(cost.commission), rights_rate=str(cost.rights),
                custody_costs="EXCLUDED_ACCOUNT_CUSTODY_UNVERIFIED",
                fee_source=cost.source, vat_basis=("EXEMPT_INSTRUMENT_PAPER_CONVENTION_ACCOUNT_UNVERIFIED"
                    if cost_policy is not None else "EXEMPT_INSTRUMENT_ASSUMPTION_LEY_23576_ART_36_BIS"))
    if spread > 50:
        raise ValueError("FI_MODEL_SPREAD_LIMIT")
    if not byma_paper_spot_open(at + HORIZON):
        raise ValueError("FI_MODEL_EXIT_SESSION_CLOSED")
    qty = MAX_QUANTITY
    if bid_size is not None:
        qty = min(qty, (min(bid_size, ask_size) * Decimal(".10")).to_integral_value(rounding=ROUND_FLOOR))
    step = terms.get("quantity_step", Decimal(1))
    qty = (qty / step).to_integral_value(rounding=ROUND_FLOOR) * step
    if qty < terms.get("minimum_quantity", Decimal(1)):
        raise ValueError("FI_MODEL_DEPTH_INSUFFICIENT")
    if propose is not None:
        # The optional native PAPER strategy chooses the lot before pricing
        # the signal and freezing its exit plan.
        proposal = propose(qty)
        proposed = _number(proposal["quantity_vn"])
        if proposed > qty or proposed % step or proposed < terms.get("minimum_quantity", Decimal(1)):
            raise ValueError("FI_MODEL_PROPOSAL_INVALID")
        qty = proposed
        meta["quantity_proposal"] = proposal
    gross = (ask * qty / lot).quantize(CENTS)
    fee = cost.leg_cost(gross, decision_at=costed_at)
    entered = gross + fee
    signal_entry = entered
    if not 0 < signal_entry <= MAX_CASH_ARS:
        raise ValueError("FI_MODEL_ALLOCATION_LIMIT")
    meta.update(quantity_vn=str(qty), entry_book_at=book_at.isoformat(), entry_book_clock_basis=clock_basis,
                entry_fee=_money(fee), signal_entry_cash=_money(signal_entry),
                signal_fee_basis=("IOL_BYMA_PUBLIC_GOLD_NO_REBATE" if cost_policy is not None else "IOL_GOLD_MODEL"),
                entry_gross=_money(gross), entry_ask=str(ask))
    return {**case, "state": "ENTRY_CANDIDATE", "reason": "FI_MODEL_LIQUIDITY_ENTRY", "entry_cash": _money(entered),
            "entry_at": at.isoformat(), "events": [{"kind": "MODELED_ENTRY_CANDIDATE", "at": at.isoformat(),
                         "cash": "-" + _money(entered), "currency": key[3]}]}

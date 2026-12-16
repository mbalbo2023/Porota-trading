"""Restriction and periodic review of automatic ARS cash parking in PAPER.

Public classification can veto an unsuitable use of cash. It never grants an
identity, subscription, executable NAV, or authority to credit the ledger.
"""
from datetime import datetime
from decimal import Decimal
import json
import os

from bs_instrument_contracts import aware_datetime, decimal_value
from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ
from rc6_cafci_fci_reference import FCI_COMPARISON_SHA256, fund_class_observation
from rc6_fund_nav_history import TERMS_SHA256, business_date, frozen_class_terms


POLICY = "ARS_CLASSIC_T0_REVIEW_V1"
UNKNOWN = "FCI_TREASURY_CLASS_UNVERIFIED"
UNSUITABLE = "FCI_TREASURY_CLASS_INELIGIBLE"


def enabled():
    value = os.getenv("PAPER_FCI_TREASURY_POLICY")
    if value is None:
        if (os.getenv("DASHBOARD_OPERATION_MODE") == "PRODUCTION_PAPER"
                and os.getenv("POROTA_RC6_MARKET_PROVIDER") == "IOL_REST"):
            raise ValueError("FCI_TREASURY_POLICY_INVALID")
        return False  # Legacy profile and historical replays.
    if value != POLICY:
        raise ValueError("FCI_TREASURY_POLICY_INVALID")
    return True


def share():
    raw = os.getenv("PAPER_FCI_MAX_BUDGET_SHARE")
    if raw is None and not enabled():
        return None
    try:
        value = decimal_value(raw, "share", positive=True)
        if value <= 1:
            return value
    except ValueError:
        pass
    raise ValueError("FCI_TREASURY_SHARE_INVALID")


def family_allocation(retained, capacity, candidate):
    fraction = share()
    if fraction is None:
        return {}
    # Settled and redeeming units can change market value. The risk debit
    # released at payment is the original principal, never that mark.
    ceiling = capacity.soft_stop_budget * fraction
    if retained < 0 or retained + candidate > ceiling:
        raise ValueError("FCI_SHARED_RISK_RESERVE")
    return {"family_allocation": {"principal_before": str(retained), "principal_ceiling": str(ceiling),
                                  "share": str(fraction), "soft_budget": str(capacity.soft_stop_budget)}}


def classify(symbol, description, channel, at):
    observed = fund_class_observation(symbol, "ARS", at, broker_description=description)
    doc = frozen_class_terms()
    row = doc["classes"].get(symbol)
    if (not observed or not row or aware_datetime(doc["known_at"]) > at or row.get("quality_holds") != []
            or any(observed.get(k) != row.get(k) for k in ("cafci_class_id", "cnv_fund_id", "currency", "class_name"))
            or channel.get("symbol") != symbol or channel.get("currency") != "ARS"
            or aware_datetime(channel["known_at"]) > at):
        raise ValueError(UNKNOWN)
    if ((row["category_code"], row["horizon_code"], row["money_market_type"]) != ("3", "1", "Clásico")
            or row["settlement_days"] != 0 or channel["business_days"] != 0):
        raise ValueError(UNSUITABLE)
    return {"policy": POLICY, "class_id": row["cafci_class_id"], "known_at": observed["known_at"],
            "reference_only": True, "comparison_sha256": FCI_COMPARISON_SHA256, "terms_sha256": TERMS_SHA256}


def entry_filter(symbol, description, channel, marks, mark, at):
    if not enabled():
        return {}
    if at.astimezone(TZ).time() < BYMA_PAPER_SPOT.regular_open:
        raise ValueError("FCI_TREASURY_AWAIT_SPOT")
    proof = classify(symbol, description, channel, at)
    # A new debit should not immediately replace an impaired holding.
    previous = [d for d, m in marks.items() if d < mark["valuation_date"]
                and "conflict_known_at" not in m and aware_datetime(m["known_at"]) <= at]
    if previous and Decimal(mark["nav"]) < Decimal(marks[max(previous)]["nav"]):
        raise ValueError("FCI_TREASURY_NAV_DECLINING")
    return {"treasury_filter": proof}


def review(store, db, entry, at, paid, net, mark):
    """Return evidence at the review clock. An exit here requests units only."""
    from bv_paper_runtime import broker_from_environment
    from di_caucion_cash_sweep_runtime_hf6 import obligation_snapshot_from_ledger, required_reserve

    proof = {"policy": POLICY, "reviewed_at": at.isoformat(), "principal": str(paid),
             "dated_net": str(net) if net is not None else None,
             "nav_date": mark["valuation_date"] if mark else None}

    def result(code, request=False):
        return dict(proof, code="FCI_TREASURY_" + code, request=request)

    try:
        classify(entry["symbol"], entry["description"], entry["redemption_terms"], at)
    except ValueError as exc:
        if str(exc) == UNSUITABLE:
            return result("EXIT_MANDATE", True)
        raise
    # The purpose of classic money market parking is preservation of ARS
    # principal. A completed NAV must actually impair it after rounding.
    if mark is not None and net < paid:
        return result("EXIT_NAV_EROSION", True)
    broker = broker_from_environment(store)
    cash = broker._cash(at, "ARS", connection=db, for_execution=True)
    # Reserve cash for known obligations through the next review opportunity.
    local = at.astimezone(TZ)
    deadline = datetime.combine(business_date(local.date(), 1), local.timetz())
    obligations = obligation_snapshot_from_ledger(store, observed_at=at, liquidity_deadline=deadline, connection=db)
    reserve = required_reserve(obligations, currency="ARS", liquidity_deadline=deadline)
    floor = Decimal(entry["paper_policy"]["minimum_cash_buffer_ars"]) + reserve
    proof.update(free_cash=str(cash), required_cash=str(floor))
    if cash < floor:
        return result("EXIT_BUDGET", True)
    # Do not liquidate sound holdings just because departing non-treasury
    # funds are still unpaid. Actual capacity continues to charge them in full.
    row = db.execute("""SELECT baseline_equity,evaluated_at FROM paper_daily_risk
                        WHERE currency='ARS' AND day=?""", (local.date().isoformat(),)).fetchone()
    if row and row[0] is not None and aware_datetime(row[1]) <= at:
        baseline = decimal_value(row[0], "FCI_EQUITY", positive=True)
        ceiling = baseline * broker.daily_risk.soft_limit_pct * share() / 100
        keep = Decimal(0)
        from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX
        for amount, raw, updated in db.execute("""SELECT e.amount,e.detail_json,l.updated_at FROM paper_family_lifecycle l
            JOIN paper_family_lifecycle_events e ON e.lifecycle_id=l.lifecycle_id
            WHERE l.family='FCI' AND l.currency='ARS' AND l.state NOT IN ('REDEEMED','REDEEM_REQUESTED')
              AND l.lifecycle_id GLOB ? AND e.family='FCI' AND e.to_state='SUBSCRIBE_REQUESTED'""",
              (FCI_PARKING_PREFIX + "*",)):
            other = json.loads(raw).get("fci_entry_v1")
            if (aware_datetime(updated) > at or not isinstance(other, dict)
                    or not all(k in other for k in ("symbol", "description", "redemption_terms"))):
                raise ValueError(UNKNOWN)
            try:
                classify(other["symbol"], other["description"], other["redemption_terms"], at)
            except ValueError as exc:
                if str(exc) == UNSUITABLE:
                    continue
                raise
            keep += -decimal_value(amount, "FCI_DEBIT")
        proof.update(eligible_principal=str(keep), ceiling=str(ceiling))
        if keep > ceiling:
            return result("EXIT_BUDGET", True)
    # A delayed mark prevents judging the return, but cannot hide an
    # independent cash or principal breach. A request releases neither.
    if mark is None:
        return result("REVIEW_NAV_REQUIRED")
    return result("KEEP_LIQUID")

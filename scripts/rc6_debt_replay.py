"""Offline SHADOW sizing on retained FI_NATIVE_MARKET capacity rejections.

Use python -m scripts.rc6_debt_replay --probe ZIP SHA256 --decisions ZIP SHA256
--day YYYY-MM-DD [--ledger ZIP SHA256]. Inputs are read-only Actions exports. The census can
come from a different observed release. Only exact contemporaneous terms and
fees are used. Each counterfactual keeps the original cash, liquidity and
exposure ceilings. No portfolio path, sale, P&L or trading authority.
"""
from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
import json
import re

from bs_instrument_contracts import InstrumentContract, aware_datetime, decimal_value
from rc6_fixed_income_paper_model import nominal_terms, quantity_proposal
from rc6_performance.costs import paper_cost_contract
from rc6_shadow_runtime.debt_capacity import preselect
from rc6_shadow_runtime.debt_execution import CENTS, FAMILIES, TZ, _fee_contract
from scripts.rc6_family_risk import _report, read_member, require, fund_book, clock, Scenario

REASON = "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"


def replay(row):
    require(row.get("bound") is True and row.get("reason") == REASON, "FI_REPLAY_UNBOUND")
    at = aware_datetime(row["t"])
    spec = InstrumentContract(row["sym"], row["family"], row["currency"], "BYMA", row["settlement"],
                              row["multiplier"], row["step"], "PAPER_GATE_RECEIPT",
                              minimum_quantity=row["minimum"])
    require(spec.family in FAMILIES and spec.key[2:] == ("BYMA", "ARS", "A-24HS")
            and spec.minimum_quantity is not None, "FI_REPLAY_IDENTITY")
    known = aware_datetime(row["nominal_source_known_at"])
    if row.get("local_issuer") is True:
        # The #238 probe recomputed this local reference from the bounded
        # IOL snapshot at each original decision clock on the Droplet.
        require(spec.key == ("DNC5O", "OBLIGACIONES", "BYMA", "ARS", "A-24HS")
                and spec.minimum_quantity == spec.quantity_step == 1 and spec.cash_multiplier == Decimal(".01")
                and row.get("same_provider_source") is True and row.get("recomputed") is True
                and aware_datetime(row["recomputed_at"]) == known <= at
                and re.fullmatch("[a-f0-9]{64}", row.get("terms_sha256") or ""), "FI_REPLAY_DROPLET")
        lot = 1 / spec.cash_multiplier
    else:
        terms = nominal_terms(spec.key, spec, at, snapshot={})
        require(terms["reference"].split(":")[0] == row.get("nominal_source_reference")
                and aware_datetime(terms["known_at"]) == known <= at, "FI_REPLAY_REFERENCE")
        lot = terms["lot"]
    reviewed = spec.quantity(row["plan_vn"])
    ask = decimal_value(row["price"], "snapshot ask", positive=True)
    require(ask == decimal_value(row["ask"], "model ask") and reviewed == spec.quantity(row["model_vn"])
            and lot == decimal_value(row["lot_vn"], "lot"), "FI_REPLAY_MODEL")
    # The signal uses its own tariff model at the ask. Admission uses the
    # account simulator's separate fee contract on the slipped buy price.
    gross = (ask * reviewed / lot).quantize(CENTS)
    signal, _ = _fee_contract(spec.key, at)
    require(gross + signal.leg_cost(gross, decision_at=at) == decimal_value(row["entry_cash"], "signal"),
            "FI_REPLAY_SIGNAL_COST")
    cost = paper_cost_contract(spec.family, spec.currency, at, symbol=spec.symbol, market=spec.market,
                               settlement=spec.settlement, market_data_channel="IOL_REST")
    require(row.get("fee_digest") == cost.diagnostic()["policy_sha256"], "FI_REPLAY_FEE")
    limits = {k.upper(): decimal_value(row["qty_by_" + k], k, nonnegative=True)
              for k in ("risk", "cash", "liquidity", "position_cap", "total_cap")}
    require([k for k, v in limits.items() if v < reviewed] == row.get("insufficient_limits")
            and [k for k, v in limits.items() if v == min(limits.values())] == row.get("binding_limits"),
            "FI_REPLAY_LIMITS")
    # broker_from_environment uses PaperBroker's 2 bps entry slippage.
    # Recheck the entire risk boundary with this assumption in preselect.
    entry = (ask * Decimal("1.0002")).quantize(Decimal(".0001"))
    result = preselect(contract=spec, cost=cost, at=at, entry_price=entry, sizing=row,
                       model={"identity": spec.key, "quantity_vn": reviewed, "lot_vn": lot})
    require(result["reason"] != "FI_SHADOW_CAPACITY_UNVERIFIED", "FI_REPLAY_SIZING")
    result["proposal"] = quantity_proposal(spec, cost, at, depth_limit=reviewed, entry_price=entry,
                                           initial_cash="1000000", risk_pct=".002")
    return result


def funding(probe, ledger, day, rows):
    """Capacity sensitivities only. Do not grant earlier cash or redemption credit."""
    from rc6_fund_nav_history import observed_iol_redemption_terms, frozen_native_assets
    from rc6_fund_treasury import classify, UNSUITABLE

    report = _report(probe)
    require(ledger["release_sha"] == probe["source_sha"] and ledger["state"] == "COMPLETE"
            and ledger["safety"]["native_real_orders_sent"] == 0 and ledger["safety"]["mode"] == "PRODUCTION_PAPER"
            and ledger["coverage"]["all_retained_rows_read"] is True
            and clock(ledger["known_at"]) <= clock(probe["chunks"][0]["observed_at_utc"])
            and not report["causal"]["integrity"]
            and Decimal(report["profile"]["PAPER_RISK_PER_TRADE"]) == Decimal(".002"), "FI_REPLAY_LEDGER")
    # A single constant session basis is required. Never substitute closing
    # equity or the capital of another day for a missing budget.
    budgets = {(Decimal(r["lot"]["budget"]), Decimal(r["lot"]["soft_pct"]))
               for r in report["causal"]["equity"] if r.get("lot") and r.get("binding") is True
               and r.get("inputs_agree") is True and clock(r["art"]).date().isoformat() == day}
    require(len(budgets) == 1, "FI_REPLAY_BUDGET")
    budget, soft = budgets.pop()
    require(budget > 0 and soft == Decimal("1.5"), "FI_REPLAY_SOFT_LIMIT")
    events = sorted((e for e in ledger["specialized"]["family_events"] if e["family"] == "FCI"),
                    key=lambda e: clock(e["occurred_at"]))
    first, last = min(clock(r["t"]) for r in rows), max(clock(r["t"]) for r in rows)
    held, _ = fund_book(events, first, Scenario(), 0)
    require(held == fund_book(events, last, Scenario(), 0)[0]
            and all(not first < clock(e["occurred_at"]) <= last for e in events)
            and last <= clock(ledger["known_at"]), "FI_REPLAY_FUND_WINDOW")
    states = {e["lifecycle_id"]: e["to_state"] for e in events if clock(e["occurred_at"]) <= first}
    funds = {f["lifecycle_id"]: f for f in ledger["specialized"]["family_lifecycles"] if f["family"] == "FCI"}
    release, pending = {}, {}
    for key, principal in held.items():
        fund = funds[key]
        symbol = fund["instrument"]
        require(fund["currency"] == "ARS" and key.endswith(":" + symbol), "FI_REPLAY_FUND_IDENTITY")
        try:
            classify(symbol, frozen_native_assets()[symbol]["description"],
                     observed_iol_redemption_terms(symbol, "ARS", first), first)
        except ValueError as exc:
            require(str(exc) == UNSUITABLE, "FI_REPLAY_FUND_CLASS")
            group = pending if states[key] == "REDEEM_REQUESTED" else release
            group[key] = principal
    return {"budget": str(budget), "additional_soft_budget": str(budget * (2 - soft) / soft),
            "off_mandate_count": len(release), "off_mandate": str(sum(release.values())),
            "pending_count": len(pending), "pending": str(sum(pending.values())), "cash_credited": False}


def compare(probe, decisions, day, ledger=None):
    rows = _report(probe)["debt_lots"]
    census = _report(decisions)["twenty"]["buys"][day]
    expected = {family: groups.get("BLOCKED." + REASON, 0) for family, groups in census.items()
                if family in FAMILIES}
    require(isinstance(rows, list) and 0 < len(rows) <= 1000
            and len(rows) == len({r["id"] for r in rows})
            and Counter(r["family"] for r in rows) == Counter(expected), "FI_REPLAY_CENSUS")
    cut = min(aware_datetime(item["chunks"][0]["observed_at_utc"]) for item in (probe, decisions))
    result = {}
    assumptions = funding(probe, ledger, day, rows) if ledger else {}
    for row in rows:
        at = aware_datetime(row["t"])
        require(at <= cut and at.astimezone(TZ).date().isoformat() == day, "FI_REPLAY_DATE")
        trial = replay(row)
        family = result.setdefault(row["family"], {"proposed_vn": Counter(), "shortfalls": Counter(),
                                                  "states": Counter(), "by_symbol": {},
                                                  "pre_review_v1": Counter(), "windows": Counter()})
        family["states"][trial["state"]] += 1
        family["shortfalls"]["+".join(trial["reviewed_shortfalls"])] += 1
        family["by_symbol"].setdefault(row["sym"], Counter())[trial["state"]] += 1
        if trial["quantity_vn"]:
            family["proposed_vn"][trial["quantity_vn"]] += 1
        proposal = trial["proposal"]
        family["pre_review_v1"][proposal["quantity_vn"]] += 1
        if assumptions:
            require(row["insufficient_limits"] == ["RISK"], "FI_REPLAY_OTHER_GATE")
            free, cap = Decimal(row["concurrent_risk_remaining"]), Decimal(row["per_trade_risk_budget"])
            raised = free + Decimal(assumptions["additional_soft_budget"])
            after = raised + Decimal(assumptions["off_mandate"])
            for policy, value in (("legacy", trial["reviewed_cash"]), ("v1", proposal["principal_at_risk"])):
                family["windows"][policy + "_over_trade_cap"] += int(Decimal(value) > cap)
                for scenario, remaining in (("existing", free), ("soft_2", raised), ("after_funds", after),
                                             ("after_payment", after + Decimal(assumptions["pending"]))):
                    family["windows"][policy + "_" + scenario] += int(Decimal(value) <= min(remaining, cap))
    return {"scope": "SHADOW_INDEPENDENT_REJECTIONS", "entry_authority": False, "day": day,
            "rows": len(rows), "assumed_entry_slippage_bps": "2", "families": result,
            "v1_initial_ars": "1000000", "trade_risk_fraction": "0.002", "funding": assumptions,
            "probe_source_sha": probe["source_sha"], "census_source_sha": decisions["source_sha"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "decisions"):
        parser.add_argument("--" + name, required=True, nargs=2, metavar=("ZIP", "SHA256"))
    parser.add_argument("--day", required=True)
    parser.add_argument("--ledger", nargs=2, metavar=("ZIP", "SHA256"))
    args = parser.parse_args()
    result = compare(read_member(args.probe, "inspect.json"),
                     read_member(args.decisions, "inspect.json"), args.day,
                     read_member(args.ledger, "reports/rc6_paper_retrospective_latest.json") if args.ledger else None)
    result["artifact_sha256"] = {"probe": args.probe[1], "decisions": args.decisions[1]}
    if args.ledger:
        result["artifact_sha256"]["ledger"] = args.ledger[1]
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

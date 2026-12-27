"""Offline SHADOW sensitivity of Equity minimum lots to new FCI commitments.

Inputs are the read-only #1093 Actions receipts, never a live database. Each
session starts from its actual carry. Each rejected decision is a separate
counterfactual, keeping every other actual investment and loss. Windows are
not cumulative orders or P&L. No hypothetical sale, carry release, cash
credit or fee rebate. Only explicit 2% scenarios change the soft budget.
The 2.5% hard stop is unchanged. The replay does not simulate breaking
or clearing a latched daily stop.

Run python -m scripts.rc6_family_risk with --probe, --ledger and --decisions.
Each takes a local ZIP and the corresponding Actions SHA-256. The causal probe
and retrospective must be from the same release. A separate decision census
binds the retained set, including rejections without enough sizing data.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from bs_instrument_contracts import aware_datetime, decimal_value
from de_concurrent_risk_capacity_hf6 import (
    capacity, derive_emergency_position_cap, emergency_position_guard, full_trade_stop_risk,
)
from rc6_performance.costs import paper_cost_contract
from rc6_paper_family_lifecycle import FCI_PARKING_PREFIX, TRANSITIONS

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
ZERO = Decimal(0)
EQUITY = ("ACCIONES", "CEDEARS")


def require(valid, code):
    if not valid:
        raise ValueError(code)


def amount(raw):
    return decimal_value(raw, "PAPER_RISK_AMOUNT", nonnegative=True)


def clock(raw):
    return aware_datetime(raw).astimezone(TZ)


@dataclass(frozen=True)
class Scenario:
    # Explicit modeled inputs. The stored stop, fee digest and risk budget must
    # agree with this scenario before a decision can contribute to the result.
    soft_stop_pct: Decimal = Decimal("1.5")
    trade_fraction: Decimal = Decimal("0.002")
    scalping_fraction: Decimal = Decimal("0.001")
    hard_stop_pct: Decimal = Decimal("2.5")
    slippage_bps: Decimal = Decimal("2")

    def defer(self, *, principal, requested, reserve_units, half_budget=None):
        """Limit new parking to the residual after reserving per-family risk.

        A requested native FCI amount is the worker's rounded-down risk unit.
        Use it as a conservative capital proxy at that instant. The resulting
        ceiling is only a restriction on actual subscription requests, never
        permission to spend or evidence of the account balance.
        """
        require(ZERO < self.trade_fraction <= 1 and ZERO < self.soft_stop_pct <= 100
                and ZERO <= self.slippage_bps < 10000, "SCENARIO_INPUTS")
        require(type(reserve_units) is int and 0 <= reserve_units <= len(EQUITY), "RESERVE_UNITS")
        principal = amount(principal)
        unit = decimal_value(requested, "FCI_REQUEST", positive=True)
        if half_budget is not None:
            require(not reserve_units and amount(half_budget) > ZERO, "FCI_BUDGET")
            return principal + unit > half_budget
        if not reserve_units:
            return False
        # The worker rounds down to cents. Do not round reserves down as well.
        reserve = (unit + Decimal("0.01")) * reserve_units
        view = capacity(baseline_equity=unit / self.trade_fraction, soft_stop_pct=self.soft_stop_pct,
                        realized_loss_consumed=ZERO, open_stop_risk=principal, candidate_stop_risk=unit)
        return not view.admitted or view.remaining_after_candidate < reserve


def fund_book(events, through, scenario, reserve_units, *, half_budget=None):
    """Reconstruct original and alternative FCI principal at a decision cut."""
    held, deferred, states, seen = {}, {}, {}, set()
    last_event = None
    for event in events:
        when = clock(event["occurred_at"])
        if when > through or event["family"] != "FCI":
            continue
        key, state = event["lifecycle_id"], event["to_state"]
        require(event["event_id"] not in seen and (last_event is None or when >= last_event)
                and event["from_state"] == states.get(key)
                and state in TRANSITIONS["FCI"].get(states.get(key), ()), "FCI_EVENT_ORDER")
        seen.add(event["event_id"])
        last_event = when
        states[key] = state
        if state == "SUBSCRIBE_REQUESTED":
            value = -decimal_value(event["amount"], "FCI_DEBIT")
            require(value > ZERO, "FCI_DEBIT")
            # All prior commitments remain in both ledgers until payment.
            if when.date() == through.date() and scenario.defer(
                    principal=sum(held.values(), ZERO), requested=value,
                    reserve_units=reserve_units, half_budget=half_budget):
                deferred[key] = value
            else:
                held[key] = value
        elif state == "REDEEMED":
            # Do not continue across a counterfactual payment. Its absence
            # would require rebuilding realized P&L, cash and daily baseline.
            require(key in held and amount(event["amount"]) > ZERO, "FCI_PAYMENT_UNMATCHED")
            del held[key]
        else:
            require((key in held or key in deferred) and amount(event["amount"]) == 0,
                    "FCI_STATE_UNMATCHED")
    return held, deferred


def minimum_lot(row, scenario):
    """Reprice the original lot with both per-fill costs and adverse slippage."""
    lot, at = row["lot"], clock(row["art"])
    require(row["family"] in EQUITY and lot["currency"] == "ARS" and lot["market"] == "BYMA"
            and row["engine"] in {"SPOT", "SCALPING"}, "REPLAY_IDENTITY")
    contract = paper_cost_contract(row["family"], lot["currency"], at,
                                   symbol=row["symbol"], market=lot["market"],
                                   settlement=lot["settlement"], market_data_channel="IOL_REST")
    require(contract.diagnostic()["policy_sha256"] == lot["fee_digest"]
            and contract.linear_leg_rate(decision_at=at) == amount(lot["full_rate"]), "FEE_CHANGED")
    step, factor = amount(lot["step"]), amount(lot["factor"])
    quantity = amount(lot.get("minimum", step))
    require(step >= 1 and quantity > 0 and quantity % step == 0 and factor > 0, "INVALID_LOT")
    slip = scenario.slippage_bps / 10000

    def fill(price, buy):
        raw = price * (1 + slip if buy else 1 - slip)
        if "tick" not in lot:
            return raw.quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
        tick = decimal_value(lot["tick"], "TICK", positive=True)
        return (raw / tick).to_integral_value(rounding=ROUND_CEILING if buy else ROUND_FLOOR) * tick

    ask = decimal_value(lot["ask"], "ASK", positive=True)
    entry = fill(ask, True)
    require(entry >= ask, "ENTRY_BELOW_ASK")
    stop = amount(lot["stop"])
    stop_fraction = Decimal("0.008") if row["engine"] == "SCALPING" else Decimal("0.02")
    require(entry * (1 - stop_fraction) == stop, "STOP_CHANGED")
    stop_fill = fill(stop, False)
    notional = entry * quantity * factor
    entry_cost = contract.leg_cost(notional, decision_at=at)
    exit_cost = contract.leg_cost(stop_fill * quantity * factor, decision_at=at)
    risk = full_trade_stop_risk(entry_price=entry, modeled_stop_fill=stop_fill, quantity=quantity,
                               cash_multiplier=factor, entry_cost=entry_cost, modeled_exit_cost=exit_cost)
    return quantity, risk, notional + entry_cost


def compare_lot(row, books, scenario, reserve_units, *, raised=False, limit_funds=False):
    """Hold cash, participation, position and total-exposure sizing fixed."""
    lot, at = row["lot"], clock(row["art"])
    quantity, costed_risk, cash = minimum_lot(row, scenario)
    budget, observed_open, losses = map(amount, (lot["budget"], lot["open"], lot["loss"]))
    soft = Decimal("2") if raised else scenario.soft_stop_pct
    require(ZERO < scenario.soft_stop_pct <= soft < scenario.hard_stop_pct
            and (not raised or reserve_units == 0) and (not limit_funds or raised), "SCENARIO_POLICY")
    # The daily baseline is fixed at start of session. Never use a later
    # position valuation, closing P&L or requested amount to raise this budget.
    baseline = budget * 100 / scenario.soft_stop_pct
    revised = baseline * soft / 100
    held, deferred = fund_book(books["events"], at, scenario, reserve_units,
                               half_budget=revised / 2 if limit_funds else None)
    principal = sum(held.values(), ZERO)
    avoided = sum(deferred.values(), ZERO)
    remaining = max(ZERO, budget - observed_open - losses)
    require(amount(lot["soft_pct"]) == scenario.soft_stop_pct and remaining == amount(lot["remaining"])
            and min(remaining, amount(row["max_trade"])) == amount(row["risk"])
            and principal + avoided <= observed_open, "RISK_LEDGER_MISMATCH")
    require(amount(row["size"]) == 0 and costed_risk > amount(row["risk"]), "ORIGINAL_VETO_MISMATCH")
    view = capacity(baseline_equity=baseline, soft_stop_pct=soft, realized_loss_consumed=losses,
                    open_stop_risk=observed_open - avoided, candidate_stop_risk=costed_risk)
    require(baseline * scenario.soft_stop_pct / 100 == budget, "SOFT_STOP_CHANGED")
    fraction = scenario.scalping_fraction if row["engine"] == "SCALPING" else scenario.trade_fraction
    observed_cap, _ = derive_emergency_position_cap(
        soft_stop_pct=scenario.soft_stop_pct, risk_per_trade_fraction=fraction)
    require(observed_cap == amount(lot["emergency"]), "AUTO_CAP_MISMATCH")
    cap, _ = derive_emergency_position_cap(soft_stop_pct=soft, risk_per_trade_fraction=fraction)
    slots = sum(start <= at and (end is None or at < end) for start, end in books["positions"])
    # The original receipt's total-exposure quantity omitted FCI. It was
    # rounded down at the modeled fill. At the lower ask, the whole lots
    # left after one order give a lower bound on the remaining notional.
    # Apply the entire retained principal here. The historical ZIP does not
    # contain marks, so this is a sensitivity, not a locked NAV valuation.
    spare_qty = amount(row["total"]) - quantity
    after_lot = spare_qty * amount(lot["ask"]) * amount(lot["factor"])
    checks = {
        "global": view.admitted, "per_trade": costed_risk <= amount(row["max_trade"]),
        "cash": amount(row["cash"]) >= quantity, "liquidity": amount(row["book"]) >= quantity,
        "per_position": amount(row["per_position"]) >= quantity,
        "historical_total": spare_qty >= 0,
        "total_with_fci_principal": after_lot >= principal,
        "shared_emergency": not emergency_position_guard(len(held) + slots, emergency_cap=cap),
    }
    return {"constraints": [name for name, passed in checks.items() if not passed],
            "deferred": len(deferred), "principal_not_committed": str(avoided),
            "cap": cap, "open_count": len(held) + slots,
            "funds_over_limit": limit_funds and principal > revised / 2,
            "risk_remaining_before": str(view.remaining_before_candidate),
            "min_cash": str(cash), "min_risk": str(costed_risk)}


def _report(probe):
    chunk, = probe["chunks"]
    require(probe["state"] == "OBSERVED" and probe["read_only"] is True and probe["orders_guard"] == "BLOCKED"
            and probe["operating_mode"] == "PRODUCTION_PAPER" and probe["execution_mode"] == "SIMULATION"
            and probe["shadow_isolated"] is True and chunk["query_only"] is True
            and type(chunk["real_orders_sent"]) is int and chunk["real_orders_sent"] == 0,
            "UNVERIFIED_PROBE")
    return chunk["report"]


def _matched_rejections(equity, risks):
    # An earlier probe need not have the same installed SHA, but its recorded
    # decisions must have the same identity, result and coverage.
    by_id = {row["id"]: row for row in equity}
    require(len(by_id) == len(equity) == len(risks)
            and set(by_id) == {x[0] for x in risks}, "INCONSISTENT_CENSUS")
    rows = []
    for key, day, family, symbol, gate, reason, principal, snapshot in risks:
        row = by_id[key]
        require([clock(row["art"]).date().isoformat(), row["family"], row["symbol"]] == [day, family, symbol]
                and row["binding"] is True and row["inputs_agree"] is True, "INVALID_MATCH")
        lot = row.get("lot", {})
        if reason != "NO_LOT_RIESGO":
            require(lot.get("reason") != "NO_LOT_RIESGO", "VETO_MISMATCH")
            continue
        require(lot.get("reason") == reason and gate == row["gate"] == "BLOCKED"
                and row["mode"] == "SHADOW" and type(row["passed"]) is bool, "UNVERIFIED_REJECTION")
        ratio = decimal_value(row["ratio"], "REWARD_RISK")
        require(row["passed"] is (ratio > 0 and ratio >= amount(row["threshold"])), "ECONOMICS_CHANGED")
        if snapshot is not None:
            require([amount(x) for x in snapshot] ==
                    [amount(lot[k]) for k in ("budget", "open", "loss", "remaining")], "RISK_CHANGED")
        rows.append((row, amount(principal)))
    return sorted(rows, key=lambda pair: clock(pair[0]["art"]))


def compare(probe, retrospective, decisions, scenario=Scenario()):
    """Summarize conditional windows only. Financial ledger data stays local."""
    report = _report(probe)["causal"]
    census = _report(decisions)["twenty"]
    require(probe["source_sha"] == retrospective["release_sha"] and not report["integrity"]
            and retrospective["safety"]["mode"] == "PRODUCTION_PAPER"
            and type(retrospective["safety"]["native_real_orders_sent"]) is int
            and retrospective["safety"]["native_real_orders_sent"] == 0
            and retrospective["state"] == "COMPLETE" and retrospective["coverage"]["all_retained_rows_read"] is True
            and clock(retrospective["known_at"]) <= clock(probe["chunks"][0]["observed_at_utc"]),
            "UNVERIFIED_RECEIPTS")
    # This version models ARS parking only. Other open positions count toward
    # the shared emergency guard; their stop risk remains in the native snapshot.
    specialized = retrospective["specialized"]
    funds = [x for x in specialized["family_lifecycles"] if x["family"] == "FCI"]
    events = sorted((x for x in specialized["family_events"] if x["family"] == "FCI"),
                    key=lambda x: clock(x["occurred_at"]))
    require(all(x["currency"] == "ARS" for x in funds), "UNMODELED_FUND_CURRENCY")
    # A manual subscription cannot be deferred by the automatic worker.
    require(all(x["lifecycle_id"].startswith(FCI_PARKING_PREFIX) and
                x["ledger_state"] == "RECORDED_NATIVE_EVENTS" for x in funds), "UNMODELED_FUND_BOOK")
    require(len({x["lifecycle_id"] for x in funds}) == len(funds)
            and {x["lifecycle_id"] for x in funds} == {x["lifecycle_id"] for x in events},
            "FCI_LEDGER_UNMATCHED")
    positions_source = [*retrospective["operations"], *specialized["futures"]]
    require(all(x["ledger_state"] == "RECONCILED" for x in positions_source), "UNRECONCILED_POSITIONS")
    positions = [(clock(x["opened_at"]), clock(x["closed_at"]) if x["closed_at"] else None)
                 for x in positions_source]
    require(all(end is None or start <= end for start, end in positions), "POSITION_CLOCK")
    books = {"events": events, "positions": positions}
    results = {}
    session_budgets = {}
    rows = _matched_rejections(report["equity"], census["risks"])
    require(rows, "VETO_SAMPLE_EMPTY")
    for row, expected_principal in rows:
        at = clock(row["art"])
        require(at <= min(clock(retrospective["known_at"]), clock(decisions["chunks"][0]["observed_at_utc"])),
                "DECISION_AFTER_LEDGER")
        held, _ = fund_book(events, at, scenario, 0)
        require(sum(held.values(), ZERO) == expected_principal, "PRINCIPAL_MISMATCH")
        budget = amount(row["lot"]["budget"])
        require(session_budgets.setdefault(at.date(), budget) == budget, "DAILY_BASELINE_CHANGED")
        for key, options in (
                ("original_parking", {"reserve_units": 0}),
                ("one_shared_unit", {"reserve_units": 1}),
                ("one_unit_per_family", {"reserve_units": 2}),
                ("soft_2pct_same_book", {"reserve_units": 0, "raised": True}),
                ("soft_2pct_fci_half", {"reserve_units": 0, "raised": True, "limit_funds": True})):
            counts = results.setdefault(at.date().isoformat(), {}).setdefault(key, Counter())
            outcome = compare_lot(row, books, scenario, **options)
            counts["auto_cap_" + row["engine"]] = outcome["cap"]
            counts["peak_positions"] = max(counts["peak_positions"], outcome["open_count"])
            counts["prior_funds_above_limit"] += int(outcome["funds_over_limit"])
            counts["evaluated"] += 1
            counts["peak_deferred_requests"] = max(counts["peak_deferred_requests"], outcome["deferred"])
            counts.update("limited_by_" + reason for reason in outcome["constraints"])
            fits = not outcome["constraints"]
            exit_ready = row["lot"].get("exit") == "READY"
            counts["passed_sizing"] += int(fits)
            counts["exit_unverified"] += int(row["lot"].get("exit") is None)
            counts["exit_blocked"] += int(not exit_ready and row["lot"].get("exit") is not None)
            counts["passed_sizing_and_exit"] += int(fits and exit_ready)
            counts["passed_economics"] += int(row["passed"])
            counts["passed_all_observed"] += int(fits and exit_ready and row["passed"])
            if fits:
                counts["sized_" + row["family"]] += 1
    return {"mode": "SHADOW", "entry_authority": False, "real_routes_used": [],
            "policy": "EQUITY_SOFT_STOP_AND_NEW_FCI_SENSITIVITY",
            "assumptions": {name: str(value) for name, value in vars(scenario).items()},
            "scope": "INDEPENDENT_MIN_LOT_WINDOWS_NOT_FILLS_OR_PNL",
            "limits": "FCI_PRINCIPAL_TOTAL_CAP_SENSITIVITY_NO_NAV_LOCK_SECTOR_EXIT_OR_PNL_REPLAY",
            "retained_equity": len(report["equity"]), "risk_rejections_with_lot": len(rows),
            "sessions": results}


def read_member(archive, name):
    path, expected = archive
    with Path(path).open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == expected, "ARTIFACT_DIGEST")
        with ZipFile(stream) as z:
            require(z.namelist().count(name) == 1 and z.getinfo(name).file_size <= 25 * 1024 * 1024,
                    "ARTIFACT_MEMBER")
            return json.loads(z.read(name))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "ledger", "decisions"):
        parser.add_argument("--" + name, required=True, nargs=2, metavar=("ZIP", "SHA256"))
    args = parser.parse_args()
    result = compare(read_member(args.probe, "inspect.json"),
                     read_member(args.ledger, "reports/rc6_paper_retrospective_latest.json"),
                     read_member(args.decisions, "inspect.json"))
    result["artifact_sha256"] = {"probe": args.probe[1], "ledger": args.ledger[1], "decisions": args.decisions[1]}
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()

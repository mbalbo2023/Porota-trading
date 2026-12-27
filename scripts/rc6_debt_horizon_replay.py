"""Offline SHADOW comparison for the eight 14–15 December 2026 PAPER sales.

Use python -m scripts.rc6_debt_horizon_replay --probe ZIP SHA256 --ledger ZIP SHA256
with the #247 read-only export and the #302 retrospective. This is a sensitivity
of the review, not a reconstruction of broker permissions or subsequent fills.
The observer checked original IOL books before redaction. Both exports must match.
"""
import argparse
from collections import Counter
from datetime import timedelta
from decimal import Decimal as D
import json
import re

from be_paper_engine import PaperBroker
from bq_exit_policy import PaperSessionPolicy
from bs_instrument_contracts import InstrumentContract, decimal_value
from rc6_fixed_income_horizon import scenario
from rc6_performance.costs import paper_cost_contract
from rc6_signal_contracts import spaced_event_indices
from scripts.rc6_family_risk import _report, clock, read_member, require


class _Sensitivity:
    _spot_fill_price = PaperBroker._spot_fill_price
    slippage = D(".0002")
    participation = D(".10")


def _positive(x):
    return decimal_value(x, "FI_HORIZON_VALUE", positive=True)


def _prepare(path, original):
    """Compare only evidence received on or before the first binding assessment."""
    opened, reviewed, evaluated, planned = (clock(path[k]) for k in ("opened", "reviewed", "evaluated", "planned"))
    age, rows = path["book_age"], path["observations"]
    require(type(age) is int and age > 0 and evaluated <= opened < planned <= reviewed
            and planned == evaluated + timedelta(minutes=30)
            and original["hold_cause"] == "MAX_HOLD_PAPER" and original["market_source"] == "IOL_REST"
            and original["price_state"] == "WITHIN_THRESHOLDS" and original["eod_due"] is False,
            "FI_HORIZON_CLOCK")
    require(rows and len(rows) < 600 and path["counts"] == {"valid.before": len(rows)}, "FI_HORIZON_COVERAGE")
    anchors = [r for r in rows if clock(r[1]) == clock(original["book_at"])
               and clock(r[2]) == clock(original["received_at"])]
    require(len(anchors) == 1, "FI_HORIZON_ANCHOR")
    final, = anchors
    last = clock(final[1])
    require(clock(original["book_at"]) == last and clock(original["received_at"]) == clock(final[2])
            and _positive(original["bid"]) == _positive(final[3])
            and _positive(original["bid_size"]) == _positive(final[5]), "FI_HORIZON_ANCHOR")
    qty = _positive(path["quantity"])
    stop, target = _positive(path["stop_price"]), _positive(path["target_price"])
    before = max(opened, last - timedelta(seconds=2*age))
    points, old_id = {}, 0
    cross = conflict = False
    for i, book, seen, bid, ask, depth, offers, role, digest in rows:
        at, received = clock(book), clock(seen)
        bid = _positive(bid)
        require(type(i) is int and i > old_id and role in ("SCANNER", "EXIT_READER")
                and re.fullmatch("[0-9a-f]{64}", digest) and bid <= _positive(ask)
                and reviewed - timedelta(seconds=3*age) <= received <= reviewed
                and at <= received <= at + timedelta(seconds=age), "FI_HORIZON_EVIDENCE")
        old_id = i
        if at < before:
            continue
        cross |= not stop < bid < target
        conflict |= at > last or (at in points and points[at][0] != bid)
        points[at] = bid, _positive(depth) * _Sensitivity.participation >= qty
    if original["state"] != "EXIT_DUE":
        return {"result": "PENDING_NATIVE_EVIDENCE"}
    if final[0] != rows[-1][0]:
        return {"result": "NEWER_RECEIPT_BEFORE_REVIEW"}
    if cross or conflict:
        return {"result": "PRICE_OR_REVISION_VETO"}
    if reviewed > min(last, planned) + timedelta(seconds=age):
        return {"result": "LATE"}
    times = sorted(t for t, (_, deep) in points.items() if deep)
    indices = spaced_event_indices(times, 3, minimum_gap_seconds=60, maximum_gap_seconds=age)
    if not indices or times[-1] != last:
        return {"result": "INSUFFICIENT_BIDS"}
    chosen = [times[i] for i in indices]
    bids = [points[t][0] for t in chosen]
    gaps = [(b-a).total_seconds() for a, b in zip(chosen, chosen[1:])]
    return {"result": "PRICED", "bids": bids, "ask": _positive(final[4]), "gaps": gaps}


def _decision(path, original):
    sample = _prepare(path, original)
    if sample["result"] != "PRICED":
        return sample
    at = clock(path["reviewed"])
    session = PaperSessionPolicy()
    _, end = session.bounds(at)
    deadline = min(clock(path["evaluated"]) + timedelta(minutes=360), end - timedelta(minutes=session.exit_minutes))
    require(at < deadline and end.date() == clock(path["opened"]).date(), "FI_HORIZON_SESSION")
    proxy = _Sensitivity()
    proxy.target_gain_pct = _positive(path["target_price"]) / _positive(path["entry_price"]) - 1
    spec = InstrumentContract(path["symbol"], "BONOS", "ARS", "BYMA", "A-24HS",
                              _positive(path["cash_multiplier"]), D(1), "PAPER_SHADOW_VN", minimum_quantity=D(1))
    costs = paper_cost_contract("BONOS", "ARS", at, symbol=spec.symbol, market=spec.market, settlement=spec.settlement)
    price = scenario(sample["bids"], sample["ask"], elapsed_s=sample["gaps"],
                     remaining_s=(deadline-at).total_seconds(), entry_price=path["entry_price"],
                     entry_cost=path["entry_cost"], quantity=path["quantity"], contract=spec,
                     at=at, broker=proxy, costs=costs)
    return dict(result="NET_ADVANTAGE" if price["qualified"] else "NET_INSUFFICIENT", sensitivity=price)


def compare(probe, report):
    paths = _report(probe)["debt_paths"]
    require(probe["source_sha"] == report["release_sha"] and report["safety"]["native_real_orders_sent"] == 0,
            "FI_HORIZON_SOURCE")
    actual = [op for op in report["operations"] if op["asset_class"] == "BONOS"
              and clock(op["opened_at"]).date().isoformat() in ("2026-12-14", "2026-12-15")]
    ledger = {(op["symbol"],clock(op["opened_at"])): op for op in actual}
    require(len(paths) == len(ledger) == len(actual) == 8, "FI_HORIZON_CENSUS")
    results = []
    for path in paths:
        op = ledger.pop((path["symbol"], clock(path["opened"])), None)
        require(op is not None and op["ledger_state"] == "RECONCILED" and op["status"] == "CLOSED"
                and op["source"] == "PRODUCTION_PAPER" and op["currency"] == "ARS"
                and op["settlement"] == "A-24HS" and op["market"] == "BYMA"
                and clock(op["closed_at"]) == clock(path["closed"]) >= clock(path["reviewed"])
                and all(D(op[k]) == D(path[k]) for k in ("quantity","entry_price","entry_cost","stop_price",
                                                          "target_price","net_pnl","exit_price","exit_cost")),
                "FI_HORIZON_LEDGER")
        original = op["exit_assessment"]["original_assessment"]
        require(clock(original["evaluated_at"]) == clock(path["reviewed"]), "FI_HORIZON_REVIEW")
        results.append({"symbol": path["symbol"], "evaluated_at": path["reviewed"],
                        "baseline": "MAX_HOLD_PAPER", "observations": len(path["observations"]),
                        **_decision(path, original["evidence"])})
    return {"mode": "SHADOW", "decision_effect": "OBSERVE_ONLY", "cases": results,
            "results": dict(Counter(row["result"] for row in results)),
            "observations": sum(row["observations"] for row in results),
            "model": "ARS_BYMA_T1_10PCT_DEPTH_2BPS_SLIPPAGE_ONE_VN_NO_TICK_NO_REBATE",
            "full_risk_replayed": False, "fill_simulated": False, "alternative_pnl": None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("probe", "ledger"):
        parser.add_argument("--" + key, required=True, nargs=2, metavar=("ZIP", "SHA256"))
    args = parser.parse_args()
    output = compare(read_member(args.probe, "inspect.json"),
                     read_member(args.ledger, "reports/rc6_paper_retrospective_latest.json"))
    output["sha256"] = {"probe": args.probe[1], "ledger": args.ledger[1]}
    print(json.dumps(output, sort_keys=True, indent=2))

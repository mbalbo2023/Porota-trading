"""Read-only SHADOW utilization of the extra 0.5 percentage point, 15 Dec.

Run with PYTHONPATH set to a clean #1411 product checkout and pass the
#238, #226 and #301 ZIPs in order. No network, execution, reinvestment or
profit assumption. Not a new allocator or a calibration of family limits.
"""
import argparse
from collections import Counter
from decimal import Decimal
import json

from de_concurrent_risk_capacity_hf6 import derive_emergency_position_cap
from scripts.rc6_debt_replay import compare, replay
from scripts.rc6_family_risk import clock, read_member, require

D = Decimal
PROBE = "f4f8f96dadda4e5665d44c0bc9c711e1548efb76b8a2eb131c8e9c321394cd29"
CENSUS = "c34511987160334614bafebb06b2d438abe1cb94aa3e83363c69c8148850c8ec"
LEDGER = "96c572030ce4925a6f78441c414444f46b8670148f5a28bbedf8b4e6af9db5c9"


def sequence(rows, extra, incumbent, cap, *, preselect, allocation):
    # Charge the entire modeled debit against the increment. The original
    # reservations and available risk stay off limits, even before TXAR.
    used = Counter()
    peak = 0
    seen = set()
    decisions = Counter()
    accepted = []
    for row, trial in rows:
        family, sym = row["family"], row["sym"]
        key = family, sym
        size = D(trial["proposal"]["principal_at_risk"] if preselect else trial["reviewed_cash"])
        require(size.is_finite() and size > 0, "INVALID_DEBIT")
        live = [ticker for ticker, first, last in incumbent if first <= clock(row["t"]) < last]
        if key in seen or sym in live:
            decisions["already_reserved"] += 1
        elif len(live) + len(seen) >= cap:
            decisions["emergency_cap"] += 1
        elif size > D(row["per_trade_risk_budget"]):
            decisions["above_position_limit"] += 1
        elif size + sum(used.values()) > extra:
            decisions["increment_exhausted"] += 1
        elif (allocation == "one_unit" and used[family] > 0 and len(used) == 1
              and extra - sum(used.values()) - size < D(row["per_trade_risk_budget"])):
            decisions["one_unit_reserved_for_the_other_family"] += 1
        elif allocation == "halves" and size + used[family] > extra / 2:
            decisions["above_half"] += 1
        else:
            used[family] += size
            seen.add(key)
            accepted.append(dict(id=row["id"], family=family, symbol=sym, debit=str(size),
                                 art=clock(row["t"]).isoformat()))
            decisions["reserved"] += 1
        peak = max(peak, len(live)+len(seen))
    require(sum(decisions.values()) == len(rows) and len(seen) == len(accepted)
            and peak <= cap and sum(used.values()) <= extra, "PARTITION")
    return dict(counts=decisions, peak_total=peak, by_family=Counter(r["family"] for r in accepted),
                debits={k:str(v) for k,v in used.items()}, available=str(extra-sum(used.values())),
                reservations=accepted)


def analyze(probe_path, census_path, ledger_path):
    probe = read_member((probe_path, PROBE), "inspect.json")
    census = read_member((census_path, CENSUS), "inspect.json")
    ledger = read_member((ledger_path, LEDGER), "reports/rc6_paper_retrospective_latest.json")
    base = compare(probe, census, "2026-12-15", ledger)
    extra = D(base["funding"]["additional_soft_budget"])
    data = probe["chunks"][0]["report"]["debt_lots"]
    require(extra == D("4526.0220189") and base["rows"] == len(data) == 451 and
            len({(r["family"],r["sym"]) for r in data}) == 40, "SAMPLE")
    rows = [(row,replay(row)) for row in sorted(data, key=lambda r:(clock(r["t"]),r["id"]))]
    cap, _ = derive_emergency_position_cap(soft_stop_pct="2", risk_per_trade_fraction="0.002")
    require(cap == 10 and not ledger["specialized"]["futures"] and
            len(ledger["operations"]) == 174 and all(op["closed_at"] for op in ledger["operations"]), "ROSTER")
    incumbent = [(op["symbol"],clock(op["opened_at"]),clock(op["closed_at"])) for op in ledger["operations"]]
    # one_unit preserves one contemporaneous per-trade risk unit before a
    # second commitment in the same family until both families have a lot.
    scenarios = {lots+"_"+split:sequence(rows, extra, incumbent, cap, preselect=lots=="preselected",
                                          allocation=split)
                 for lots in ("original","preselected") for split in ("shared","halves","one_unit")}
    # Frozen experiment for issue #1093. Any changed allocation needs review.
    expected = {"preselected_shared":{"BONOS":9},
                "preselected_halves":{"BONOS":6, "OBLIGACIONES":1},
                "preselected_one_unit":{"BONOS":8, "OBLIGACIONES":1}}
    require(all(scenarios[k]["by_family"] == v for k,v in expected.items()), "EXPERIMENT_CHANGED")
    return dict(mode="SHADOW", order="decision time then id", additional_budget=str(extra),
                day="2026-12-15", rows=len(rows), emergency_cap=cap, policy="one reservation per distinct symbol, no releases",
                scope="increment only, no re-evaluation of cash, marks, sector, exit or economics",
                scenarios=scenarios, fills_simulated=False, pnl=None, entry_authority=False, real_orders_sent=0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("probe", "census", "ledger"):
        parser.add_argument(name)
    args = parser.parse_args()
    print(json.dumps(analyze(args.probe,args.census,args.ledger), sort_keys=True, indent=2))

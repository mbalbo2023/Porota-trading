"""15 Dec SHADOW sensitivity. Four authenticated ZIPs: 238, 226, 301 and 260.
Run with PYTHONPATH pointing at the PR #1412 product. Stdout is one CSV row
per independent decision, not a sequence of fills. No provider or database.
"""
from collections import Counter
import csv
from datetime import timedelta
from decimal import Decimal as D
import re
import sys

from bq_exit_policy import PaperSessionPolicy
from rc6_performance.costs import paper_cost_contract
from rc6_shadow_runtime.debt_execution import HORIZON
from scripts.rc6_debt_replay import replay
from scripts.rc6_family_risk import clock, read_member, require
from replay_debt_capacity_20261215 import PROBE, analyze


EXIT = "738791dda0ff685d211a499ce7c336a088f7442e69f7e2649b03f5e41a1d7946"
RELEASE = "db75e9d5721b9788bffb7c8568c47d098a664d0e"


def assess(row, obs, extra):
    at, review = clock(row["t"]), clock(obs["review"])
    require((row["id"], row["sym"], row["family"], at, at + HORIZON) ==
            (obs["id"], obs["symbol"], obs["family"], clock(obs["decision"]), review),
            "WRONG_WINDOW")
    trial = replay(row)
    proposal = trial["proposal"]
    debit, qty = D(proposal["principal_at_risk"]), D(proposal["quantity_vn"])
    cap, free = D(row["per_trade_risk_budget"]), D(row["concurrent_risk_remaining"])
    require(qty > 0 and debit > 0 and proposal["account_capacity_granted"] is False
            and all(qty <= D(row["qty_by_"+k]) for k in ("cash","liquidity","position_cap","total_cap")),
            "INVALID_PROPOSAL")
    session = PaperSessionPolicy()
    _, finish = session.bounds(at)
    inside = review < finish - timedelta(minutes=session.exit_minutes)
    out = dict(decision_id=row["id"], time_art=at.isoformat(), family=row["family"],
               symbol=row["sym"], currency=row["currency"], settlement=row["settlement"],
               reviewed_vn=row["plan_vn"], proposed_vn=str(qty), fee_in=proposal["entry_fee"],
               debit=str(debit), original_capacity=debit <= min(free, cap),
               raised_capacity=debit <= min(free+extra, cap), review_art=review.isoformat(),
               status=obs["status"] if inside else "SESSION_CUTOFF", fee_out="", net_at_bid="")
    if not inside or obs["status"] != "QUOTED":
        return out
    require(re.fullmatch("[0-9a-f]{64}", obs["evidence"]) and obs["consumer"] in ("SCANNER","EXIT_READER")
            and at < clock(obs["book"]) <= clock(obs["received"]) <= review
            and review-clock(obs["book"]) <= timedelta(seconds=120), "INVALID_BID_CLOCK")
    if any(D(obs[key]) != D(row[key]) for key in ("minimum","step","multiplier")):
        out["status"] = "CONTRACT_MISMATCH"
        return out
    if D(obs["bid_size"])*D(".10") < qty:
        out["status"] = "DEPTH"
        return out
    # The 30-minute review uses two full legs without an assumed fee rebate.
    price = (D(obs["bid"])*D(".9998")).quantize(D(".0001"))
    cash = price*qty*D(row["multiplier"])
    costs = paper_cost_contract(row["family"],row["currency"],review,symbol=row["sym"],
                                market="BYMA",settlement=row["settlement"],market_data_channel="IOL_REST")
    require(costs.diagnostic()["policy_sha256"] == row["fee_digest"], "TARIFF_CHANGED")
    fee = costs.leg_cost(cash,decision_at=review)
    out.update(status="SHADOW_MARK",fee_out=str(fee),net_at_bid=str(cash-fee-debit))
    return out


def rows(probe, census, ledger, exits):
    seq = analyze(probe, census, ledger)
    base = read_member((probe, PROBE), "inspect.json")["chunks"][0]["report"]["debt_lots"]
    observed = read_member((exits, EXIT), "inspect.json")
    block, = observed["chunks"]
    require(observed["source_sha"] == RELEASE and observed["read_only"] and block["query_only"]
            and block["real_orders_sent"] == observed["provider_requests"] == 0, "UNVERIFIED_HOST")
    # Only this independently bounded query is used. The #260 budget check used
    # an earlier wall clock and failed. Funding comes from #238/#226/#301.
    sample = block["report"]["exit_sample"]
    quotes = {r["id"]:r for r in sample["rows"]}
    require(sample["age"]==120 and len(quotes)==len(sample["rows"])==len(base)==451
            and set(quotes)=={r["id"] for r in base}, "INCOMPLETE_SAMPLE")
    scenarios = {k: {row["id"] for row in s["reservations"]} for k,s in seq["scenarios"].items()
                 if k.startswith("preselected_")}
    for row in sorted(base, key=lambda r:(clock(r["t"]),r["id"])):
        out = assess(row,quotes[row["id"]],D(seq["additional_budget"]))
        yield dict(out, **{name:row["id"] in ids for name,ids in scenarios.items()})


if __name__ == "__main__":
    cases = list(rows(*sys.argv[1:]))
    writer = csv.DictWriter(sys.stdout, fieldnames=cases[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(cases)
    for family in ("BONOS","OBLIGACIONES"):
        print(family, Counter(c["status"] for c in cases if c["family"] == family), file=sys.stderr)

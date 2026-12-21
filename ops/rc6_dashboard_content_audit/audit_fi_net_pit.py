"""Diagnostic FI sample, no market queries, model fitting, ledger or product mutation.

Join historical wheel evidence against reconciled fixed-income admission receipts.
Counterfactual costs hold recorded executions fixed, not a replay/alternate book.
Prior-session matching is descriptive on the selected factual sample, not OOS.
"""
from __future__ import annotations
import argparse
from collections import defaultdict
from datetime import datetime
from decimal import Decimal as D
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo
from zipfile import ZipFile
from rc6_performance.costs import paper_cost_contract
from rc6_shadow_runtime.debt_execution import _fee_contract

FI = frozenset(("BONOS", "LETRAS", "OBLIGACIONES"))
SCOPE = "FI_LIQUIDITY_EXPERIMENT_ONLY"
MODEL = "rc6.fi-native-iol-intraday-paper-model.v1"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
DAY = ("2026-12-16", "2026-12-17", "2026-12-18")
FIELDS = ("symbol", "asset_class", "settlement", "currency", "market")

def dec(value):
    if isinstance(value, bool):
        raise ValueError("INVALID_DECIMAL")
    v = D(str(value))
    if not v.is_finite():
        raise ValueError("INVALID_DECIMAL")
    return v

def instant(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("NAIVE_CLOCK")
    return t

def ref(value):
    return sha256(str(value).encode()).hexdigest()[:24]

def fail(reason):
    raise ValueError(reason)

def key(row):
    return tuple(row[field] for field in FIELDS)

def read_member(path, member):
    if path.suffix == ".zip":
        with ZipFile(path) as z:
            raw = z.read(member)
    else:
        raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()

def exact_two_fills(fills):
    if len(fills) != 2 or {f.get("side") for f in fills} != {"BUY_SIMULATED", "SELL_SIMULATED"}:
        fail("ROUND_TRIP_NOT_EXACT_TWO_FILLS")
    return next(f for f in fills if f["side"] == "BUY_SIMULATED"), next(f for f in fills if f["side"] == "SELL_SIMULATED")

def datum(pos, observed, fs):
    """Reconcile one position across the two independent extracted receipts."""
    if (ref(pos["paper_id"]) != observed["ref"] or key(pos) != tuple(observed["key"])
            or pos["source"] != "PRODUCTION_PAPER" or pos["status"] != "CLOSED"
            or pos["ledger_state"] != "RECONCILED"
            or any(instant(pos[k]) != instant(observed[k]) for k in ("opened_at","closed_at"))
            or dec(pos["realized_net_pnl"]) != dec(observed["net"])):
        fail("POSITION_CENSUS_OR_LEDGER_MISMATCH")
    b,s = exact_two_fills(pos["fills"])
    bw,sw = exact_two_fills(fs)
    for f,w in ((b,bw),(s,sw)):
        if (f.get("source") != "PRODUCTION_PAPER" or f.get("paper_id") != pos["paper_id"]
                or f.get("side") != w.get("side") or instant(f["filled_at"]) != instant(w["filled_at"])
                or tuple(w["key"]) != key(pos)
                or any(dec(f[k]) != dec(w[k]) for k in ("price","quantity","costs","slippage"))):
            fail("FILL_CENSUS_MISMATCH")
    if (instant(b["filled_at"]) != instant(pos["opened_at"])
            or instant(s["filled_at"]) != instant(pos["closed_at"])
            or instant(b["filled_at"]) >= instant(s["filled_at"])
            or not dec(b["quantity"]) == dec(s["quantity"]) == dec(pos["quantity"]) > 0
            or dec(b["price"]) <= 0 or dec(s["price"]) <= 0
            or min(dec(b["costs"]), dec(s["costs"])) < 0
            or min(dec(b["slippage"]), dec(s["slippage"])) < 0):
        fail("FILL_CHAIN_UNVERIFIED")
    e=pos["entry_assessment"]
    t=e.get("recorded_economics",{})
    if (e.get("state") != "RECORDED_ATOMIC_ADMISSION" or e.get("fill_state") != "RECONCILED"
            or e.get("economic_correctness") != "RECORDED_GATE_PASSED"
            or e.get("edge_state") != "NO_VERIFICADO"
            or e.get("edge_reason") != "FI_LIQUIDITY_EXPERIMENT_NO_EDGE_ASSERTED"
            or instant(e["admission_at"]) != instant(b["filled_at"])
            or t.get("pass_scope") != SCOPE or t.get("paper_model") != MODEL
            or t.get("scenario_is_forecast") is not False or t.get("passed") is not True):
        fail("ATOMIC_LIQUIDITY_SCOPE_UNVERIFIED")
    factor,qty=dec(t["cash_multiplier"]),dec(b["quantity"])
    if factor <= 0:
        fail("CASH_MULTIPLIER_UNVERIFIED")
    bn,sn=dec(b["price"])*qty*factor,dec(s["price"])*qty*factor
    realized=dec(observed["net"])
    fees=dec(b["costs"])+dec(s["costs"])
    outlay=dec(t["entry_outlay"])
    immediate=dec(t["observed_liquidation_net"])
    gross=sn-bn
    if (outlay <= 0 or outlay != bn+dec(b["costs"])
            or dec(t["full_principal_risk"]) != outlay
            or dec(t["observed_liquidation_cash"])-outlay != immediate
            or gross-fees != realized or gross != dec(pos["realized_gross_pnl"])):
        fail("ADMISSION_OR_REALIZED_ARITHMETIC_MISMATCH")
    symbol,family,term,currency,market=key(pos)
    if (term,currency,market)!=("A-24HS","ARS","BYMA") or pos["currency_source"]!="IOL_REST":
        fail("NATIVE_EXACT_ARS_T1_SCOPE_REQUIRED")
    # Recompute using canonical versioned PAPER cost at recorded fill clocks.
    native_b=paper_cost_contract(family,currency,b["filled_at"],symbol=symbol,
       market=market,settlement=term,market_data_channel="IOL_REST")
    native_s=paper_cost_contract(family,currency,s["filled_at"],symbol=symbol,
       market=market,settlement=term,market_data_channel="IOL_REST")
    if (native_b.binding_error(b["filled_at"]) or native_s.binding_error(s["filled_at"])
            or native_b.market_data_identity!=(symbol,family,market,currency,term)
            or native_s.market_data_identity!=native_b.market_data_identity):
        fail("NATIVE_COST_CONTRACT_UNVERIFIED")
    bf=native_b.leg_cost(bn,decision_at=b["filled_at"])
    sf=native_s.leg_cost(sn,decision_at=s["filled_at"])
    if bf!=dec(b["costs"]) or sf!=dec(s["costs"]):
        fail("RECOMPUTED_FULL_LEG_FEES_DO_NOT_MATCH")
    # Same recorded executions, no guarantee the other tariff is really executable.
    same_day=instant(b["filled_at"]).astimezone(ART).date()==instant(s["filled_at"]).astimezone(ART).date()
    _,rebate=native_s.sale_cost(buy_notional=bn,sell_notional=sn,buy_quantity=qty,
        sell_quantity=qty,bought_at=b["filled_at"],decision_at=s["filled_at"],intraday_eligible=same_day)
    gold_b,_=_fee_contract((symbol,family,market,currency,term),b["filled_at"])
    gold_s,_=_fee_contract((symbol,family,market,currency,term),s["filled_at"])
    if (gold_b.binding_error(b["filled_at"]) or gold_s.binding_error(s["filled_at"])
            or instant(gold_b.known_at)>instant(b["filled_at"])
            or instant(gold_s.known_at)>instant(s["filled_at"])):
        fail("SHADOW_TARIFF_UNKNOWN_AT_FILL")
    goldfees=gold_b.leg_cost(bn,decision_at=b["filled_at"])+gold_s.leg_cost(sn,decision_at=s["filled_at"],rebated=same_day)
    date_art=instant(b["filled_at"]).astimezone(ART).date().isoformat()
    return {"ref":ref(pos["paper_id"]),"key":list(key(pos)),"date_art":date_art,
            "strategy_scope":SCOPE,"native_model":MODEL,
            "admission_at":e["admission_at"],"closed_at":pos["closed_at"],
            "entry_outlay":outlay,"observed_liquidation_net":immediate,
            "observed_liquidation_net_return":immediate/outlay,
            "realized_gross_after_slippage":gross,"realized_fees":fees,
            "realized_net":realized,"realized_net_return":realized/outlay,
            "fixed_path_native_rebate_hypothesis":realized+rebate,
            "fixed_path_shadow_gold_fee_hypothesis":gross-goldfees,
            "fixed_path_shadow_gold_fees":goldfees,
            "current_expected_exit_net":None,"forecast_state":"NO_VERIFICADO_NO_FROZEN_FORECAST"}

def attach_prior_sessions(rows):
    for row in rows:
        prior=[p for p in rows if (p["key"],p["native_model"],p["strategy_scope"]) ==
          (row["key"],row["native_model"],row["strategy_scope"])
          and p["date_art"]<row["date_art"] and instant(p["closed_at"])<instant(row["admission_at"])]
        # Strict previous sessions only, all exact key and model. No threshold
        # determines admission; the observed selected sample is not independent.
        row["prior_exact_session_sample"]={"n":len(prior),"wins":sum(p["realized_net"]>0 for p in prior),
                "mean_realized_net_return":sum((p["realized_net_return"] for p in prior),D(0))/len(prior) if prior else None,
                "status":"DESCRIPTIVE_SELECTED_SAMPLE_NOT_INDEPENDENT_OOS" if prior else "NO_VERIFICADO_NO_PRIOR_EXACT_SAMPLE"}

def summarize(rows):
    n=len(rows)
    total=lambda field: sum((r[field] for r in rows),D(0))
    count=lambda field: sum(r[field]>0 for r in rows)
    prior=[r for r in rows if r["prior_exact_session_sample"]["n"]]
    positive=[r for r in prior if r["prior_exact_session_sample"]["mean_realized_net_return"]>0]
    return {"n":n,"factual_realized_gross_after_slippage":total("realized_gross_after_slippage"),
        "factual_realized_fees":total("realized_fees"),"factual_realized_net":total("realized_net"),
        "factual_wins":count("realized_net"),"gross_positive_net_negative":sum(r["realized_gross_after_slippage"]>0>r["realized_net"] for r in rows),
        "atomic_liquidation_negative":sum(r["observed_liquidation_net"]<0 for r in rows),
        "atomic_liquidation_net_median_bps":median(r["observed_liquidation_net_return"]*10000 for r in rows) if rows else None,
        "fixed_path_shadow_gold_fee_hypothesis_net":total("fixed_path_shadow_gold_fee_hypothesis"),
        "fixed_path_shadow_gold_fee_hypothesis_fees":total("fixed_path_shadow_gold_fees"),
        "fixed_path_shadow_gold_fee_hypothesis_wins":count("fixed_path_shadow_gold_fee_hypothesis"),
        "fixed_path_native_rebate_hypothesis_net":total("fixed_path_native_rebate_hypothesis"),
        "fixed_path_native_rebate_hypothesis_wins":count("fixed_path_native_rebate_hypothesis"),
        "prior_session_exact_sample_available":len(prior),
        "prior_session_exact_sample_missing":n-len(prior),
        "positive_prior_mean_count":len(positive),
        "positive_prior_mean_factual_wins":sum(r["realized_net"]>0 for r in positive),
        "forecast_verified_count":0}

def audit(wheels,report):
    if (report.get("state")!="COMPLETE" or report.get("totals",{}).get("unreconciled_spot_positions")!=0
        or wheels.get("status")!="OBSERVED" or wheels.get("read_only") is not True
        or wheels.get("real_orders_sent")!=0):
        fail("SOURCE_INCOMPLETE")
    roster={}
    for p in report["operations"]:
        h=ref(p["paper_id"])
        if h in roster: fail("DUPLICATE_HASHED_REFERENCE")
        roster[h]=p
    rows=[]; gaps=[]; census={}
    for day in wheels["days"]:
        d=day["session_date_art"]
        if d not in DAY: continue
        fills=defaultdict(list)
        for f in day["ledger"]["fills"]: fills[f["ref"]].append(f)
        counted=set()
        for pos in day["ledger"]["positions"]:
            if pos["key"][1] not in FI or not pos["closed_at"]: continue
            if not instant(day["start_utc"])<=instant(pos["closed_at"])<instant(day["end_exclusive_utc"]): continue
            if pos["ref"] in counted: fail("DUPLICATE_WHEEL_LOT")
            counted.add(pos["ref"])
            try:
                rows.append(datum(roster[pos["ref"]],pos,fills[pos["ref"]]))
            except (ValueError,KeyError,ArithmeticError,TypeError) as exc:
                gaps.append({"ref":pos["ref"],"key":pos["key"],"date_art":d,
                             "reason":str(exc) if isinstance(exc,ValueError) else type(exc).__name__})
        census[d]=len(counted)
    if set(census)!=set(DAY): fail("MISSING_WHEEL")
    attach_prior_sessions(rows)
    return {"schema":"fi_net_pit_selected_sample_diagnostic_v1","mode":"SHADOW_DIAGNOSTIC_ONLY","entry_authority":False,
        "provider_requests":0,"real_orders_sent":0,"historical_census":census,
        "expected_net_model":"NO_VERIFICADO_NO_INDEPENDENT_FROZEN_EXPECTATION",
        "scope_note":"Actual executed FI experiments selected by PAPER; never treat cost repricing or prior-session descriptive returns as actual SHADOW trade, forecast or independent OOS proof.",
        "cost_hypotheses_note":"Same recorded execution prices, slippage and quantity; native full fee reprice matched cents; archived SHADOW Gold and same-day PAPER rebate are hypothetical unverified-account fee sensitivities, not alternate fills, not a ledger change.",
        "prior_sample_note":"Strictly earlier ART sessions and closed before admission; exact 5-key and experimental model; posthoc projection of historically available ledger outcomes only, not evidence a real model existed.",
        "observed_reconciled_sample":summarize(rows),"days":[{"day":d,"census":census[d],"metrics":summarize([r for r in rows if r["date_art"]==d]),
            "families":{family:summarize([r for r in rows if r["date_art"]==d and r["key"][1]==family]) for family in sorted(FI)}} for d in DAY],
        "sample_gaps":gaps,"rows":sorted(rows,key=lambda r:r["admission_at"])}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wheels",type=Path,required=True)
    p.add_argument("--retrospective",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    args=p.parse_args()
    w,wh=read_member(args.wheels,"wheels_16_18.json")
    r,rh=read_member(args.retrospective,"reports/rc6_paper_retrospective_latest.json")
    result=audit(w,r)
    result["evidence"]={"wheel_json_sha256":wh,"retrospective_json_sha256":rh,"retrospective_release_sha":r["release_sha"],"report_known_at":r["known_at"]}
    args.out.write_text(json.dumps(result,default=str,sort_keys=True,indent=2)+"\n")
    print(json.dumps({k:result[k] for k in ("historical_census","observed_reconciled_sample","sample_gaps")},default=str))
if __name__=="__main__":
    main()

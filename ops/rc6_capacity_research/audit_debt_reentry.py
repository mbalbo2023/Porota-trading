"""Read-only, offline audit of repeated fixed-income PAPER admissions.

A replay over the factual accepted tape is NOT a new market path. The only
feature of hypothesis H1 is a prior accepted same-key same-ART-session
closed loss with close clock strictly before the current decision. Outcome
fields are attached only after the action is chosen. This deliberately
does not call a broker or invent the absent new-edge proof.
"""
from collections import Counter, defaultdict
from decimal import Decimal as D
import argparse
import json
from compare_historical_outcomes import pin, day, when, money, require, data_csv

FI = frozenset(("BONOS", "LETRAS", "OBLIGACIONES"))
DAYS = ("2026-12-16", "2026-12-17", "2026-12-18")


def proposal(prior, at, identity):
    """No time-window constant: the ART session is already a policy boundary.

    This is an observe-only proposal, not PAPER admission authority. Absence
    of prior loss is not evidence of positive edge (KEEP_BASELINE only).
    """
    if prior is None:
        return "KEEP_BASELINE"
    require(tuple(prior["key"]) == identity, "PRIOR_IDENTITY_MISMATCH")
    require(when(prior["closed_at"]) < when(at), "PRIOR_NOT_KNOWN_BEFORE_CUT")
    require(day(prior["opened_at"]) == day(at) == day(prior["closed_at"]),
        "PRIOR_SESSION_MISMATCH")
    return "ABSTAIN_AFTER_RECORDED_LOSS" if money(prior["net"]) < 0 else "KEEP_BASELINE"


def rollup(rows):
    fees=sum((money(r["fees"]) for r in rows),D(0))
    net=sum((money(r["observed_net"]) for r in rows),D(0))
    return {"n":len(rows),"wins":sum(money(r["observed_net"])>0 for r in rows),
        "observed_net":net,"observed_fees":fees,"observed_gross_after_slippage_before_fees":net+fees}


def audit_day(row):
    session=row["session_date_art"]
    ledger, decisions=row["ledger"],row["decisions"]
    require(ledger["status"]==decisions["status"]=="OBSERVED","PROBE_NOT_OBSERVED")
    lots,admissions,legs=defaultdict(list),defaultdict(list),defaultdict(list)
    refs=set()
    for p in ledger["positions"]:
        if p["key"][1] not in FI: continue
        require(len(p["key"])==5 and p["ref"] not in refs and p["current_record_status"]=="CLOSED"
            and day(p["opened_at"])==session==day(p["closed_at"])
            and when(p["opened_at"])<when(p["closed_at"]), "DEBT_POSITION_SCOPE_OR_CLOCK")
        refs.add(p["ref"]); lots[tuple(p["key"])].append(p)
    for f in ledger["fills"]:
        if f["ref"] in refs: legs[f["ref"]].append(f)
    all_buy=[]
    for i in decisions["intents"]:
        if i["action"]=="BUY" and len(i.get("key",[]))==6 and i["key"][2] in FI:
            require(day(i["at"])==session, "BUY_SESSION")
            all_buy.append(i)
            if i["result"]=="OPENED_SIMULATED":
                admissions[tuple(i["key"][1:])].append(i)
    require(set(lots)==set(admissions),"UNMATCHED_ADMISSION_KEY")
    pairs=[]
    # Sort per identity, require exactly one matched decision for each
    # accepted position, and no tied/overlapping lifecycle.
    for key, group in sorted(lots.items()):
        group.sort(key=lambda p: when(p["opened_at"]))
        ints=sorted(admissions[key],key=lambda i:when(i["at"]))
        require(len(group)==len(ints),"ADMISSION_COUNT_MISMATCH")
        factual_prior=counterfactual_prior=None
        replay_pending_close=None
        for p,i in zip(group,ints):
            fills=legs[p["ref"]]
            require(len(fills)==2 and set(f["side"] for f in fills)=={"BUY_SIMULATED","SELL_SIMULATED"},
                "PARTIAL_OR_INCOMPLETE_LIFECYCLE")
            buy,sell=sorted(fills,key=lambda f:when(f["filled_at"]))
            require(buy["side"]=="BUY_SIMULATED" and sell["side"]=="SELL_SIMULATED"
                and tuple(buy["key"])==tuple(sell["key"])==key
                and when(i["at"])<=when(buy["filled_at"])==when(p["opened_at"])
                <when(sell["filled_at"])==when(p["closed_at"])
                and money(buy["quantity"])==money(sell["quantity"])>0
                and money(buy["costs"])>=0 and money(sell["costs"])>=0,"FILL_IDENTITY_OR_CLOCK")
            if factual_prior:
                require(when(factual_prior["closed_at"])<when(i["at"]),"AMBIGUOUS_PRIOR_DECISION_CLOCK")
            factual=proposal(factual_prior,i["at"],key)
            # For the replay's own hypothetical ledger, only a previously
            # kept factual lot can become the known prior outcome. Excluded
            # trades never update replay state.
            if replay_pending_close:
                require(when(replay_pending_close["closed_at"])<when(i["at"]),"REPLAY_PRIOR_NOT_CLOSED")
                counterfactual_prior=replay_pending_close
                replay_pending_close=None
            replay=proposal(counterfactual_prior,i["at"],key)
            if replay=="KEEP_BASELINE":
                replay_pending_close=p
            gap=None; same_qty=None
            if factual_prior:
                dt=when(i["at"])-when(factual_prior["closed_at"])
                gap=D(dt.days*86400+dt.seconds)+D(dt.microseconds)/1000000
                old=next(f for f in legs[factual_prior["ref"]] if f["side"]=="SELL_SIMULATED")
                same_qty=money(old["quantity"])==money(buy["quantity"])
            pairs.append({"key":key,"decision_at":i["at"],"opened_at":p["opened_at"],
                "closed_at":p["closed_at"],"ref":p["ref"],"prior_ref":factual_prior["ref"] if factual_prior else None,
                "prior_closed_at":factual_prior["closed_at"] if factual_prior else None,
                "prior_net":factual_prior["net"] if factual_prior else None,
                "prior_to_decision_gap_s":gap,"same_prior_quantity":same_qty,
                "factual_observe_proposal":factual,"frozen_tape_proposal":replay,
                "new_economic_hypothesis_receipt":"NO_VERIFICADO_NOT_IN_PROBE",
                "observed_net":p["net"],"fees":money(buy["costs"])+money(sell["costs"]),
                "observed_close_reason":p["close_reason"],"alternate_fill":None})
            factual_prior=p
    rejected=[r for r in pairs if r["factual_observe_proposal"].startswith("ABSTAIN")]
    replay_rejected=[r for r in pairs if r["frozen_tape_proposal"].startswith("ABSTAIN")]
    # Count BUY candidates where the gate's causal feature is present, even
    # if the actual path was already blocked by another gate. Their outcomes
    # are absent and must never be imputed.
    all_observed_feature=Counter()
    for i in all_buy:
        key=tuple(i["key"][1:])
        older=[p for p in lots[key] if when(p["closed_at"])<when(i["at"])] if key in lots else []
        prior=max(older,key=lambda p:when(p["closed_at"])) if older else None
        if proposal(prior,i["at"],key).startswith("ABSTAIN"):
            all_observed_feature[i["result"]]+=1
    require(rollup(pairs)["n"]==sum(s["closed"] for s in ledger["summary"] if s["family"] in FI)
        and rollup(pairs)["observed_net"]==sum((money(s["net"]) for s in ledger["summary"] if s["family"] in FI),D(0))
        and rollup(pairs)["observed_fees"]==sum((money(s["fees"]) for s in ledger["summary"] if s["family"] in FI),D(0)),
        "PROBE_DEBT_CENSUS_RECONCILIATION")
    return {"session_date_art":session,"actual_debt":rollup(pairs),
        "reentries_after_known_loss":rollup(rejected),
        "same_quantity_reentries":sum(r["same_prior_quantity"] for r in rejected),
        "reentry_decision_gap_s":[min(r["prior_to_decision_gap_s"] for r in rejected),
                                max(r["prior_to_decision_gap_s"] for r in rejected)] if rejected else None,
        "reentry_family_counts":dict(Counter(r["key"][1] for r in rejected)),
        "all_factual_BUY_with_prior_loss_feature_by_recorded_result":dict(all_observed_feature),
        "frozen_tape_excluded_observed_outcomes":rollup(replay_rejected),
        "frozen_tape_kept_observed_outcomes":rollup([r for r in pairs if r not in replay_rejected]),
        "new_hypothesis_receipts_in_probe":None,"alternative_fill_pnl":None,
        "oos_edge_status":"NO_VERIFICADO","pairs":pairs}


def audit(probe, annotated16):
    require(probe["read_only"] is True and probe["query_only"] is True
        and probe["real_orders_sent"]==0, "UNSAFE_SOURCE")
    require(tuple(d["session_date_art"] for d in probe["days"])==DAYS,"SESSION_CENSUS")
    rows=[audit_day(d) for d in probe["days"]]
    factual=rows[0]["pairs"]
    # Published independently reconciled cash-gap source is only for 16.
    # Join the same instrument and opening clock; never invent factor on 17/18.
    annotated_by={(tuple(row[k] for k in ("symbol","family","settlement","currency","market")),when(row["apertura_utc"])): row
        for row in annotated16}
    require(len(annotated_by)==len(annotated16)==len(factual),"CASH_GAP_BASELINE_CENSUS")
    cash_gaps=[]
    for p in factual:
        a=annotated_by[tuple(p["key"]), when(p["opened_at"])]
        require(when(a["cierre_utc"])==when(p["closed_at"]) and money(a["neto"])==money(p["observed_net"]),"CASH_GAP_PAIR_MISMATCH")
        if a["recompra_menos_venta_anterior"]:
            require(p["same_prior_quantity"] is True,"CASH_GAP_QUANTITY_MISMATCH")
            cash_gaps.append(money(a["recompra_menos_venta_anterior"]))
    selected=[p for r in rows for p in r["pairs"] if p["factual_observe_proposal"].startswith("ABSTAIN")]
    return {"schema":"debt_reentry_observe_offhost_v1","source_sha":probe["source_sha"],
        "source_tree":probe["source_tree"],"real_orders_sent":0,"entry_authority":False,
        "provider_requests":0,"mode":"SHADOW_ONLY",
        "causal_feature":"prior_same_identity_closed_loss_strictly_before_intention_same_ART_session",
        "assumptions":"no new verified edge receipt is supplied; missing receipts never certify a new edge",
        "observed_selection_total":rollup(selected),"days":rows,
        "published_16_cash_gap":{"paired_n":len(cash_gaps),"positive":sum(g>0 for g in cash_gaps),"sum_cash_gap_ars":sum(cash_gaps,D(0)),
            "scope":"actual cash outlay difference; neither holding counterfactual nor available settlement credit"},
        "alternative_market_path":"NO_VERIFICADO","candidate_total_pnl":None,"oos_independence":"NO_VERIFICADO_POST_HOC_3_SESSIONS"}

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe",required=True,nargs=2)
    parser.add_argument("--annotated16",required=True,nargs=2)
    a=parser.parse_args()
    print(json.dumps(audit(json.loads(pin(*a.probe)),data_csv(*a.annotated16)),sort_keys=True,default=str,allow_nan=False))

"""Offline, read-only paired capacity audit; no broker, SQLite or network.

The 16 December 2026 data are the historical #1093 published sanitized CSVs.
The candidate's common count changes WHEN a full cap becomes visible and
ensures currency-independent occupancy; it does not raise the risk/slot
limit or prove an alternative fill. Replay factual occupancy only. Optional
17/18 read-only receipts remain separate from counterfactual outcomes;
never report zero or generate replacements if they are absent/incomplete.
The caller must pin each input by SHA-256.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
from csv import DictReader
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

ART = ZoneInfo("America/Argentina/Buenos_Aires")
D = Decimal
DAY16 = "2026-12-16"
DAYS = (DAY16, "2026-12-17", "2026-12-18")
DEFECT_SCOPE = ("SPOT_FCI_OMISSION_IN_PREVIEW", "FUTURES_CURRENCY_FILTER_IN_GLOBAL_LOCK")


def require(test, code):
    if not test:
        raise ValueError(code)


def pin(path, expected):
    require(bool(re.fullmatch("[0-9a-f]{64}", expected)), "INPUT_SHA256_REQUIRED")
    data = Path(path).read_bytes()
    require(sha256(data).hexdigest() == expected, "INPUT_SHA256_MISMATCH")
    return data


def data_csv(path, expected):
    return list(DictReader(StringIO(pin(path, expected).decode("utf-8"))))


def when(text):
    value = datetime.fromisoformat(text)
    require(value.tzinfo is not None and value.utcoffset() is not None, "AWARE_CLOCK_REQUIRED")
    return value


def day(text):
    return when(text).astimezone(ART).date().isoformat()


def money(text):
    result = D(text)
    require(result.is_finite(), "INVALID_AMOUNT")
    return result


def key(row):
    return (row["symbol"],row["family"],row.get("settlement",row.get("term")),row.get("currency",row.get("unit")),row["market"])


def _snapshot(rows, funds, cap):
    """Compute factual slots before each fill, not hypothetical fills."""
    active = Counter()
    events, accepted = [], {}
    net = high = drawdown = fees = D(0)
    peak = funds
    closed = wins = 0
    by_family = defaultdict(lambda: Counter())
    prev = None
    for row in rows:
        at = when(row["utc"])
        require(day(row["utc"]) == DAY16 and (prev is None or prev < at), "HISTORICAL_FILL_CLOCK")
        prev = at
        family, ident, action = row["family"], key(row), row["action"]
        before = funds + sum(active.values())
        require(int(row["slots_before"]) == before and before <= cap, "HISTORICAL_SLOTS_MISMATCH")
        if action == "ENTER":
            require(before < cap and row["fill"] not in accepted, "FACTUAL_ADMISSION_INCONSISTENT")
            # At this actual cut, old preview and both locked/new guards allow.
            accepted[row["fill"]] = row
            active[ident] += 1
        elif action == "EXIT":
            require(active[ident] > 0, "ORPHAN_EXIT")
            active[ident] -= 1
            value = money(row["realized_change"])
            net += value
            high = max(high, net)
            drawdown = max(drawdown, high-net)
            closed += 1
            wins += value > 0
            metric = by_family[(family,row["unit"])]
            metric["closed"] += 1
            metric["wins"] += int(value>0)
            metric["net"] += value
        else:
            raise ValueError("UNEXPECTED_FACTUAL_ACTION")
        current = funds + sum(active.values())
        peak = max(peak, current)
        require(current <= cap and money(row["net_closed"]) == net and money(row["closed_drawdown"]) == drawdown,
                "FACTUAL_NET_OR_CAP_MISMATCH")
        fees = money(row["fees_cumulative"])
        events.append((at,current))
    require(sum(active.values())==0, "SESSION_NOT_CLOSED")
    return events, accepted, {"n":closed,"wins":wins,"net":net,"fees":fees,"closed_drawdown":drawdown,
        "peak_slots":peak,"metrics": [{"family":f,"currency":cur,**c}
                                      for (f,cur),c in sorted(by_family.items())]}


def audit16(decisions, trajectory, debt, spot, *, funds, cap):
    """Retained 16-day census (not a general-purpose trading replay)."""
    require(type(funds) is int and type(cap) is int and 0 <= funds < cap, "INVALID_HISTORICAL_CAP")
    decisions_by_id={r["id"]:r for r in decisions}
    require(len(decisions)==len(decisions_by_id)==281 and all(day(r["utc"])==DAY16 for r in decisions),
            "HISTORICAL_DECISION_CENSUS")
    factual=[r for r in trajectory if r["arm"]=="OBSERVED"]
    require(len(factual)==78 and len({r["fill"] for r in factual})==78, "HISTORICAL_FILL_CENSUS")
    events, accepted, result=_snapshot(factual,funds,cap)
    opened={d["id"] for d in decisions if d["resultado"]=="OPENED_SIMULATED"}
    links={r["id"]:(r["fill_compra"],r,key(r),r["apertura_utc"]) for r in debt}
    for r in spot:
        require(r["decision_id"] not in links, "DUPLICATE_DECISION_LINK")
        links[r["decision_id"]]=(r["fill_id"],r,key(r),r["admission_utc"])
    require(set(links)==opened and set(accepted)=={x[0] for x in links.values()} and len(links)==39,
            "HISTORICAL_FILL_LINK_CENSUS")
    paired_positions=[]
    for decision_id,(fill_id,linked,ident,cut) in links.items():
        r=accepted[fill_id]
        observed=decisions_by_id[decision_id]
        require(key(observed)==ident==key(r) and when(observed["utc"])<=when(cut)
                and when(r["utc"])==when(cut), "HISTORICAL_FILL_LINK_MISMATCH")
        # At the recorded fill cut, both guards allow all retained factual
        # opens. This is not an original preview clock or counterfactual fill.
        require(int(r["slots_before"])-funds < cap and int(r["slots_before"]) < cap, "PAIRED_GUARD_CHANGE")
        if "fill_venta" in linked:
            exits=[x for x in factual if x["fill"]==linked["fill_venta"]]
            actual_net=money(linked["neto"])
        else:
            exits=[x for x in factual if x["action"]=="EXIT" and key(x)==ident]
            actual_net=money(linked["net_when_closed"])
        require(len(exits)==1 and exits[0]["action"]=="EXIT" and key(exits[0])==ident
                and when(exits[0]["utc"])>when(cut)
                and actual_net==money(exits[0]["realized_change"]), "HISTORICAL_EXIT_LINK_MISMATCH")
        paired_positions.append({"decision_id":decision_id,"key":ident,"opened_at":cut,
            "closed_at":exits[0]["utc"],"observed_net":actual_net,
            "old_preview_count_at_fill":int(r["slots_before"])-funds,
            "new_preview_count_at_fill":int(r["slots_before"]),
            "factual_cut_under_cap":True,"alternative_execution":None})

    reasons=Counter(r["causa"] for r in decisions if r["resultado"]!="OPENED_SIMULATED")
    cap_attempts=[r for r in decisions if r["resultado"]!="OPENED_SIMULATED"
                  and "EMERGENCY_POSITION_CAP" in r["causa"]]
    require(len(cap_attempts)==14, "HISTORICAL_VETO_CENSUS")
    cut_counts=Counter()
    for r in cap_attempts:
        # The native signal/decision clock is not necessarily the atomic
        # admission clock. Distinguish only the factual book at this earlier cut.
        current=funds
        for at, slots in events:
            if at > when(r["utc"]): break
            current=slots
        base=current-funds >= cap
        candidate=current >= cap
        cut_counts["preview_old_blocks" if base else "preview_old_has_room"]+=1
        cut_counts["preview_new_blocks" if candidate else "preview_new_has_room"]+=1
    return {"status":"FACTUAL_COHORT_RECONCILED","session_date_art":DAY16,
            "decision_attempts":len(decisions),"original_accepted":len(opened),
            "retained_at_factual_fill_cut":len(accepted),"locked_cap":cap,"FCI_slots":funds,
            "cap_vetoes_observed":len(cap_attempts),"decision_cut_preview":dict(cut_counts),
            "original_other_reasons":dict(reasons),"factual_metrics":result,"paired_positions":paired_positions,
            "new_fills":None,"candidate_cartera_pnl":None,
            "scope":"PAIRED_FACTUAL_FILL_CUTS_AND_VETO_TIMES_ONLY; no future or alternative fills",
            "limitations":["preview clock may differ from decision or recorded fill clock",
                           "no 16 Dec all-family scanner ranking inputs; new equity read fairness cannot be credited with trade",
                           "no exact future/FCI currency variation in this cohort; tested synthetically elsewhere"]}


def interval_estimates(r, buys):
    """Read factual intervals; count boundaries as uncertainty, never assume exact gate order."""
    ledger,funds=r.get("ledger",{}),r.get("fund_events",{})
    if (ledger.get("status")!="OBSERVED" or funds.get("status")!="OBSERVED"
            or "futures_intervals" not in ledger or "active_at_start" not in funds):
        return None
    def interval_count(positions,t, exclude=None):
        lower=upper=0
        for p in positions:
            if exclude is not None and p.get("ref")==exclude:
                continue
            start=when(p["opened_at"])
            stop=when(p["closed_at"]) if p.get("closed_at") else None
            require(stop is None or start<=stop,"PROBE_INTERVAL_ORDER")
            lower+=int(start<t and (stop is None or t<stop))
            upper+=int(start<=t and (stop is None or t<=stop))
        return lower,upper

    initial={p["ref"] for p in funds["active_at_start"]}
    require(len(initial)==len(funds["active_at_start"]),"DUPLICATE_FCI_STATE")
    events=sorted(funds["events"],key=lambda v:when(v["at"]))
    for e in events:
        require(day(e["at"])==r["session_date_art"],"FCI_EVENT_SCOPE")
    def counts_at(t, self_ref=None):
        s_lo,s_hi=interval_count(ledger["positions"],t,self_ref)
        f_lo,f_hi=interval_count(ledger["futures_intervals"],t)
        active=set(initial)
        possible=[]
        for event in events:
            at=when(event["at"])
            if at>t: break
            if at==t and not possible: possible.append(len(active))
            ref=event["ref"]
            if event["state"] in ("SUBSCRIBE_REQUESTED","SUBSCRIBE"):
                require(ref not in active,"FCI_DOUBLE_SUBSCRIPTION")
                active.add(ref)
            elif event["state"]=="REDEEMED":
                require(ref in active,"FCI_ORPHAN_PAYMENT")
                active.remove(ref)
            else:
                require(ref in active,"FCI_ORPHAN_TRANSITION")
            if at==t: possible.append(len(active))
        n_lo,n_hi=(min(possible),max(possible)) if possible else (len(active),len(active))
        return s_lo+f_lo+n_lo,s_hi+f_hi+n_hi,n_lo,n_hi
    ranges=Counter(); cap_rejected=Counter(); boundary=0
    cap10=Counter(); actual_fill_cap10=Counter()
    fci_at_decision=Counter()
    for b in buys:
        t=when(b["at"])
        lo,hi,n_lo,n_hi=counts_at(t)
        boundary+=int(lo!=hi)
        ranges[str(lo)+":"+str(hi)]+=1
        fci_at_decision[str(n_lo)+":"+str(n_hi)]+=1
        # This is a deterministic conditional test of the new common guard,
        # not a claim that earlier PIT checks or scanner ranking would pass.
        cap10["would_pass_capacity_only" if hi<10 else
            "would_fail_capacity_only" if lo>=10 else "boundary_uncertain"]+=1
        if "EMERGENCY_POSITION_CAP" in str(b.get("veto") or b.get("reason") or ""):
            cap_rejected[str(lo)+":"+str(hi)]+=1
    for p in ledger["positions"]:
        if day(p["opened_at"])!=r["session_date_art"]:
            continue
        lo,hi,_,_=counts_at(when(p["opened_at"]),self_ref=p["ref"])
        actual_fill_cap10["would_pass_capacity_only" if hi<10 else
            "would_fail_capacity_only" if lo>=10 else "boundary_uncertain"]+=1
    return {"basis":"FACTUAL_INTERVAL_ESTIMATE; uncertainty at equal event clocks, no configured cap inferred",
            "buy_count":len(buys),"boundary_ambiguous":boundary,"all_slot_ranges":dict(ranges),
            "fci_slots_at_buy_intents":dict(fci_at_decision),
            "observed_cap_veto_slot_ranges":dict(cap_rejected),
            "conditional_cap_10_at_buy_intents":dict(cap10),
            "conditional_cap_10_at_recorded_own_fill_excluded":dict(actual_fill_cap10),
            "conditional_cap_10_basis":"same-cap scenario only (16 public cap=10; 17/18 PIT cap unverified); capacity-only at recorded clock; no decision replay or alternate fill",
            "candidate_verdict":None}


def audit_probe(probe):
    """Consume bounded READ_ONLY receipts. No asserted equivalence of dates or SHAs."""
    require(probe.get("read_only") is True and probe.get("query_only") is True
            and type(probe.get("real_orders_sent")) is int
            and probe["real_orders_sent"]==0, "READ_ONLY_PROBE_GUARD")
    for field in ("source_sha","source_tree"):
        require(isinstance(probe.get(field),str) and re.fullmatch("[0-9a-f]{40}",probe[field]),
                "PROBE_SOURCE_REQUIRED")
    by_day={}
    for r in probe["days"]:
        dt=r["session_date_art"]
        require(dt in DAYS and dt not in by_day, "PROBE_SESSION_SCOPE")
        ledger,decisions=r.get("ledger",{}),r.get("decisions",{})
        out={"session_date_art":dt,"status":"NO_VERIFICADO",
             "new_fills":None,"candidate_cartera_pnl":None,
             "scope":"FACTUAL_LEDGER_ONLY; no paired cap claim without recorded PIT count"}
        if ledger.get("status")=="OBSERVED":
            seen=set(); summary=defaultdict(Counter)
            for p in ledger["positions"]:
                require(p["ref"] not in seen and len(p["key"])==5,"PROBE_POSITION_IDENTITY")
                seen.add(p["ref"])
                closed=p.get("closed_at")
                if closed and day(closed)==dt:
                    currency,family=p["key"][3],p["key"][1]
                    net=money(p["net"])
                    group=summary[(family,currency)]
                    group["closed"]+=1; group["wins"]+=int(net>0); group["net"]+=net
            pub={(s["family"],s["currency"]):s for s in ledger["summary"] if s.get("closed",0)}
            require(set(pub)==set(summary),"PROBE_FAMILY_CURRENCY_COHORT")
            for k,group in summary.items():
                require(group["closed"]==pub[k]["closed"] and group["wins"]==pub[k].get("wins",0)
                        and group["net"]==money(pub[k]["net"]), "PROBE_SUMMARY_MISMATCH")
            out.update(status="FACTUAL_POSITION_SUMMARY_RECONCILED",metrics=[{"family":k[0],"currency":k[1],**v}
                                                                 for k,v in sorted(summary.items())],
                       observed_fills=len(ledger["fills"]),
                       close_reason_counts=dict(Counter(str(p.get("close_reason") or "NO_VERIFICADO")
                            for p in ledger["positions"] if p.get("closed_at") and day(p["closed_at"])==dt)),
                       published_fees=[{"family":k[0],"currency":k[1],"fees":pub[k].get("fees")}
                            for k in sorted(pub)],
                       observed_position_results=[{"key":p["key"],"opened_at":p["opened_at"],
                           "closed_at":p["closed_at"],"observed_net":p.get("net"),
                           "entry_lineage":p.get("entry_lineage"),"alternative_execution":None}
                           for p in ledger["positions"]])
        if decisions.get("status")=="OBSERVED":
            ints=[i for i in decisions["intents"] if i["action"]=="BUY"]
            require(all(day(i["at"])==dt for i in ints), "PROBE_INTENT_CLOCK")
            families=defaultdict(Counter)
            for i in ints:
                if isinstance(i.get("key"),list) and len(i["key"])==6:
                    families[i["key"][2]][str(i.get("veto") or i.get("reason") or "NO_VERIFICADO")]+=1
            out.update(original_buy_attempts=len(ints),buy_by_family_and_reason=dict(families),
                       outcomes=dict(Counter(str(i.get("result") or "NO_VERIFICADO") for i in ints)),
                       reasons=dict(Counter(str(i.get("veto") or i.get("reason") or "NO_VERIFICADO") for i in ints)),
                       slot_estimates=interval_estimates(r,ints),
                       recorded_source_counts=dict(Counter(str(i.get("recorded_lineage",{}).get("sha") or "NO_VERIFICADO") for i in ints)))
        out["paired_guard_exact"]="NO_VERIFICADO_WITHOUT_PIT_ADMISSION_SLOTS"
        out["reader_source_sha"]=probe["source_sha"];out["reader_source_tree"]=probe["source_tree"]
        by_day[dt]=out
    return by_day


def main():
    cli=ArgumentParser(description=__doc__)
    for name in ("decisions16","trajectory16","debt16","spot16"):
        cli.add_argument("--"+name,required=True,nargs=2,metavar=("CSV","SHA256"))
    cli.add_argument("--probe",nargs=2,metavar=("JSON","SHA256"))
    # The published receipt pins these 16 Dec values, not current configuration.
    cli.add_argument("--funds16",required=True,type=int)
    cli.add_argument("--cap16",required=True,type=int)
    a=cli.parse_args()
    out={DAY16:audit16(*(data_csv(*getattr(a,name)) for name in ("decisions16","trajectory16","debt16","spot16")),
                     funds=a.funds16,cap=a.cap16)}
    if a.probe:
        runtime=audit_probe(json.loads(pin(*a.probe)))
        if DAY16 in runtime:
            published=out[DAY16]["factual_metrics"]
            probe16=runtime.pop(DAY16)
            require(probe16["status"]=="FACTUAL_POSITION_SUMMARY_RECONCILED"
                and sum(m["closed"] for m in probe16["metrics"])==published["n"]
                and sum(m["wins"] for m in probe16["metrics"])==published["wins"]
                and sum(m["net"] for m in probe16["metrics"])==published["net"]
                and probe16["observed_fills"]==2*published["n"],"RUNTIME_HISTORICAL_BASELINE_MISMATCH")
            out[DAY16]["independent_runtime_receipt"]=probe16
        out.update(runtime)
    for dt in DAYS:
        out.setdefault(dt,{"session_date_art":dt,"status":"NO_VERIFICADO","reason":"READ_ONLY_RECEIPT_REQUIRED",
                           "new_fills":None,"candidate_cartera_pnl":None})
    print(json.dumps({"mode":"READ_ONLY_OFFHOST","scope":DEFECT_SCOPE,"days":list(out.values()),
                      "broker_calls":False,"new_orders_generated":False,"candidate_pnl_claim":False},
                     default=str,sort_keys=True,allow_nan=False))


if __name__=="__main__":
    main()

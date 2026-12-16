"""Frozen-path SHADOW comparison for 16 Dec, using the 15 Dec reserve hypothesis.
T+1, ARS, full sales only. Freeze observed fills and exit times, never unlock a veto.
Track the loss and reserve after each event. No trade or account write capability.
Only ATTEMPT arms B/C on confirmed debt repeats. Equity fills stay fixed.
"""
from collections import Counter, defaultdict
from decimal import Decimal as D
import json
from pathlib import Path
import sys

from deuda_20261216 import read, DT
from rueda_20261216 import write
from sensibilidad_20261216 import cash, risk_at, spot_reserves, verify_source

DEBT={"BONOS","LETRAS","OBLIGACIONES"}
ARMS=("OBSERVED","UNIT_IF_ONLY","UNIT_IF_MISSING","UNIT_AND_SLOT_IF_MISSING")
Z=D(0)


def reject(arm, family, present, room_after, unit, slots_after, cap):
    assert arm in ARMS and unit>0 and 0<=slots_after<=cap
    held=set(present)&DEBT
    if arm=="OBSERVED" or family not in held or held==DEBT:
        return ""
    if arm=="UNIT_IF_ONLY" and len(held)!=1:
        return ""
    if room_after<unit:
        return "KEEP_UNIT"
    if arm=="UNIT_AND_SLOT_IF_MISSING" and slots_after>=cap:
        return "KEEP_SLOT"
    return ""


def bound(r, f):
    assert f['slice_fields']=="time qty price fee net net_day" and not f["truncated"]
    assert not r['gates_cut']['truncated'] and not r['gates_cut']['issues']
    assert f["cap"]==10 and f["policy"]=="PRE_REVIEW_FULL_PRINCIPAL_V1"
    assert D(f['soft_budget'])==D(f["baseline"])*D(f["soft"])/100 and D(f["trade"])==D(".002")
    positions={p["ref"]:p for p in f["positions"]}
    assert len(positions)==len(f["positions"])
    rows=[x for x in f["rows"] if x.get("actual")]
    debt={x["actual"]["ref"]:x for x in rows}
    assert len(debt)==len(rows)>0 and set(debt)=={k for k,p in positions.items() if p["family"] in DEBT}
    reserve=spot_reserves(r,f)
    assert not set(reserve)&set(debt) and set(reserve)|set(debt)==set(positions)
    principal=D("10863.55")
    funds=6
    for ref,x in debt.items():
        assert x["stage"]=="VERIFIED" and x["gate"]=="OPENED_SIMULATED" and x["locked"]
        p=positions[ref]
        assert x['key']==[p["symbol"],p['family'],"BYMA","ARS","A-24HS"]
        assert x["before"]["at"]==x["actual"]["opened"]==p["opened"]
        assert x["before"]["slots"].get("FCI")==funds and D(x["before"]["fund_principal"])==principal
        assert cash(x,D(x["vn"]))==(D(p["opening_risk"]),D(p["fee"]))
        assert D(p["opening_risk"])==D(x["debit"]) and D(p["qty"])==D(x["vn"])
        assert D(x["limits"]["per_trade_risk_budget"])==D(x["limits"]["risk_capital"])*D(f["trade"])
        assert risk_at(x,f["positions"],f,reserve)==D(x["risk"]["remaining_before_candidate"])
    flow=sorted(r["decisions_today"]["fills"],key=lambda a:(DT(a['at']),a['id']))
    assert len({z['id'] for z in flow})==len(flow)==len({DT(z['at']) for z in flow})
    assert {z['ref'] for z in flow}==set(positions)
    assert len(flow)==sum(1+len(p["slices"]) for p in positions.values())
    seen=set()
    for z in flow:
        ref=z["ref"]
        p=positions[ref]
        assert (ref,z['side']) not in seen and DT(z["at"])<=DT(f["asof"])
        seen.add((ref,z['side']))
        assert p["unit"]=="ARS" and z["key"]==[p["symbol"],p["family"],"A-24HS","ARS","BYMA"]
        assert D(z["quantity"])==D(p["qty"])>0 and D(z["costs"])>=0
        assert len(p['slices'])==int(bool(p['closed']))
        if z["side"]=="BUY_SIMULATED":
            assert z["at"]==p["opened"] and D(z["price"])==D(p["entry"]) and D(z["costs"])==D(p["fee"])
        else:
            assert z["side"]=="SELL_SIMULATED" and (ref,"BUY_SIMULATED") in seen
            t,q,price,cost,net,day=p["slices"][0]
            assert t==p["closed"]==z["at"] and D(q)==D(p["qty"])
            assert D(price)==D(z["price"]) and D(cost)==D(z["costs"])
            assert (D(price)-D(p["entry"]))*D(q)*D(p["multiplier"])-D(cost)-D(p["fee"])==D(net)==D(day)==D(z["net_pnl"])
    return positions,debt,flow,principal,funds


def evaluate(r,f):
    positions,debt,flow,principal,funds=bound(r,f)
    out=[]
    results={}
    for arm in ARMS:
        capital=D(f["soft_budget"])
        active={}
        excluded={}
        outcomes=Counter()
        entrants=Counter()
        closed=Counter()
        trace=defaultdict(list)
        losses=fees=net=drawdown=high=peak=peak_cost=Z
        most=funds
        for z in flow:
            ref=z["ref"]
            p=positions[ref]
            x=debt.get(ref)
            family=p["family"]
            start=z['side']=="BUY_SIMULATED"
            def exposure():
                return principal+sum(D(positions[k]["opening_risk"]) for k in active)
            risk=D(p["opening_risk"])
            debit=D(p["entry"])*D(p["qty"])*D(p["multiplier"])+D(p["fee"])
            assert 0<risk<=debit
            free=capital-exposure()-losses
            used=funds+len(active)
            unit=None
            delta=None
            if start:
                assert used<f['cap'] and ref not in active and ref not in excluded
                reason=""
                if x:
                    unit=D(x['limits']['per_trade_risk_budget'])
                    if arm=="OBSERVED":
                        assert D(x["risk"]["remaining_before_candidate"])==free and used==x["before"]["total_slots"]
                        assert D(x["risk"]["remaining_after_candidate"])==free-risk
                    reason=reject(arm,family,(positions[k]["family"] for k in active),free-risk,
                                  unit,used+1,f['cap'])
                assert free>=risk
                if reason:
                    excluded[ref]=reason
                    outcomes[reason]+=1
                    trace[reason].append(z["id"])
                else:
                    active[ref]=debit
                    entrants[family]+=1
                    fees+=D(p["fee"])
                label=reason or "ENTER"
            elif ref in excluded:
                label="EXCLUDED_EXIT"
            else:
                assert ref in active
                del active[ref]
                fees+=D(z["costs"])
                delta=D(z["net_pnl"])
                net+=delta
                high=max(high,net)
                drawdown=max(drawdown,high-net)
                losses+=max(Z,-delta)
                closed[family]+=1
                label="EXIT"
            peak=max(peak,exposure())
            peak_cost=max(peak_cost,principal+sum(active.values()))
            most=max(most,funds+len(active))
            out.append([arm,z['id'],z['at'],p['symbol'],family,z['key'][2],z["key"][3],z["key"][4],
                        label,used,free,unit,risk,exposure(),losses,delta,fees,net,drawdown])
        assert set(active)=={k for k,p in positions.items() if not p["closed"] and k not in excluded}
        assert sum(entrants.values())==len(active)+sum(closed.values())
        results[arm]=dict(entrants=entrants,closed=closed,open=len(active),exclusions=outcomes,ids=trace,
                          peak_slots=most,peak_risk=peak,peak_debit=peak_cost,fees=fees,losses=losses,
                          closed_net=net,closed_drawdown=drawdown)
    return out,results


def run(path,digest,seq):
    assert __debug__ and seq.isdigit()
    verify_source()
    r,f=read(path,digest)
    rows,res=evaluate(r,f)
    fields="arm fill utc symbol family term unit market action slots_before risk_free_before reserve_unit opening_risk risk_after realized_losses realized_change fees_cumulative net_closed closed_drawdown".split()
    write(Path("trayectorias_20261216_"+seq+".csv"),fields,rows)
    print(json.dumps(dict(digest=digest,asof=f['asof'],rules=res,entry_authority=False,real_orders_sent=0),default=str))


if __name__=="__main__":
    run(*sys.argv[1:])

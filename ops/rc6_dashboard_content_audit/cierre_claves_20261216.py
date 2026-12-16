"""Join observed turns, exact decisions and realised sales to the point-in-time EOD read scope.
No carry-back of the point-in-time release or eligibility. No inference from absent events.
Usage: cierre_claves_20261216.py receipts/NNN.zip sha256:... NNN
"""
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path
from datetime import datetime
import csv
import json
import sys
from rueda_20261216 import KEY, TZ, observed, write, dec_key

def keyed(parts):
    _, *v=dec_key(parts)
    assert len(v)==5 and all(v) and v[2] in {"BYMA","BCBA","A3","ROFEX"}
    return tuple(v)

def index(contracts, summary, decisions):
    assert contracts["entry_authority"] is False and contracts["status"]=="AT_CUT_ONLY" and contracts["real_orders_sent"]==0
    assert len(contracts["keys"])==len({tuple(x[:5]) for x in contracts["keys"]})
    market={tuple(x[:5]):x[5:] for x in contracts["keys"]}
    assert all(len(k)==5 and all(k) and type(q) is bool and type(w) is int and w>=int(q) for k,(q,w) in market.items())
    assert Counter(k[1] for k in market)==contracts["families"]
    assert sum(v[0] for v in market.values())==contracts["wire"]
    turns={tuple(r[t] for t in KEY):r for r in summary}
    assert len(turns)==len(summary)
    assert sum(sum(v["why"].values()) for v in decisions["holds"])==decisions["hold_count"]
    assert len({v['id'] for v in decisions["intents"]})==len(decisions["intents"])
    ledger=defaultdict(Counter)
    causes=defaultdict(Counter)
    strategies=defaultdict(Counter)
    for x in decisions["holds"]:
        k=keyed(x["key"])
        n=sum(x["why"].values())
        ledger[k]["hold"]+=n
        strategies[k][x["key"][0]]+=n
        causes[k].update({"HOLD."+w:c for w,c in x["why"].items()})
    for x in decisions["intents"]:
        if x["action"]=="SELL":continue  # not bound to a contract in the export, take only actual sales below
        assert x["action"]=="BUY"
        k=keyed(x["key"])
        ledger[k]["buy"]+=1
        strategies[k][x["key"][0]]+=1
        causes[k]["BUY."+(x["gate"] or "NO_GATE")+"."+(x["veto"] or "NO_REASON")]+=1
        if x["gate"]=="OPENED_SIMULATED":ledger[k]["admit"]+=1
    opened={}
    sold=set()
    ids=set()
    for x in sorted(decisions["fills"],key=lambda y:y["id"]):
        assert x["id"] not in ids
        ids.add(x["id"])
        k=keyed(["FILL",*x["key"]])
        ref=x["ref"]
        if x["side"]=="BUY_SIMULATED":
            assert ref not in opened and x["at"]==x["opened"]
            opened[ref]=(k,x["quantity"],x["closed"],x["net_pnl"])
            ledger[k]["entries"]+=1
        else:
            assert x["side"]=="SELL_SIMULATED" and ref not in sold and x["at"]==x["closed"]
            assert opened[ref]==(k,x["quantity"],x["closed"],x["net_pnl"])
            sold.add(ref)
            ledger[k]["exits"]+=1
            ledger[k]["realised"]+=Decimal(x["net_pnl"])
            ledger[k]["win" if Decimal(x["net_pnl"])>0 else "loss" if Decimal(x["net_pnl"])<0 else "flat"]+=1
    assert all(bool(x[2])==(ref in sold) for ref,x in opened.items())
    assert all(data["entries"]==data["admit"] for data in ledger.values())
    joined=[]
    families=defaultdict(Counter)
    def codes(c):return "|".join(f"{k}={v}" for k,v in sorted(c.items()))
    for k in sorted(market.keys() | turns.keys() | ledger.keys()):
        c=families[k[1]]
        e=ledger[k]
        w,aliases=market.get(k,(None,None))
        r=turns.get(k,{})
        s,p,a=(int(r.get(col,0)) for col in ("scanner_turns","scalping_turns","native_n"))
        t=s+p
        seen=bool(e["buy"]+e["hold"]+a)
        c["in_scope"]+=k in market
        c["wire"]+=w is True
        c["multiple_wire_keys"]+=bool(w and aliases>1)
        c["turned_in_scope"]+=bool(t and k in market)
        c["decision_in_scope"]+=bool(seen and k in market)
        c["turned_outside"]+=bool(t and k not in market)
        c["decision_outside"]+=bool(seen and k not in market)
        c["turned_total"]+=bool(t)
        c["natives"]+=a
        c.update(e)
        status="CON_DECISION" if seen else "SOLO_TURNO" if t else "SIN_TURNO_NI_DECISION_OBSERVADOS"
        joined.append([*k,k in market,w,aliases,r.get("scope_1021"),status,s,p,a,r.get("native_actions"),r.get("native_reasons"),
                       r.get("scanner_veto"),r.get("scanner_reason"),r.get("scalping_veto"),r.get("scalping_reason"),
                       e["hold"],e["buy"],e["entries"],e["exits"],e["realised"] if e["exits"] else None,codes(strategies[k]),codes(causes[k])])
    return joined,families

if __name__=="__main__":
    assert __debug__
    r=observed(Path(sys.argv[1]),sys.argv[2])
    m=r["market_scope"]
    assert datetime.fromisoformat(m["asof"]).astimezone(TZ).strftime("%F-%H")=="2026-12-16-17"
    with Path(__file__).with_name("acumulado_20261216_1700.csv").open(newline="",encoding="utf8") as f:
        items,counts=index(m,list(csv.DictReader(f)),r["decisions_today"])
    write(Path(f"claves_20261216_{int(sys.argv[3])}.csv"),KEY+[
        "scope_at_cut","wire_key_supported","keys_same_symbol_family_term","scope_1021","observed_1030_1700",
        "scanner_turns","scalping_turns","native_n","native_actions","native_reasons",
        "scanner_veto","scanner_reason","scalping_veto","scalping_reason","holds","buys","bought","sold","realised_ccy","strategies","reasons"],items)
    print(json.dumps(counts,default=str,sort_keys=True))

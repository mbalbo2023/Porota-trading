"""Join hourly rows from completed scanner/scalping cycles. No imputed activity.
Run from the evidence checkout, passing the last completed ART hour, e.g. 15.
Scope at 10:21 applies to spot stocks and CEDEARs only. A missing turn is not
a denial or evidence that a contract could have traded.
"""
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo

from censo_20261216 import catalogue
from rueda_20261216 import KEY, write

ART=ZoneInfo("America/Argentina/Buenos_Aires")
DAY=datetime(2026,12,16,tzinfo=ART)
DT=datetime.fromisoformat
BASE=Path(__file__).parent


def key(r):
    return tuple(r[k] for k in KEY)


def rows(stem, hour):
    p=BASE/f"{stem}_20261216_{hour}.csv"
    with p.open(encoding="utf-8", newline="") as f:
        yield from csv.DictReader(f)


def code(counts):
    return "|".join(f"{k}={v}" for k,v in sorted(counts.items()) if k and v)


def join(end):
    assert __debug__ and 11<=end<=18
    origins=catalogue()
    allkeys=set(origins)
    idx={}
    counts=Counter()
    native={}
    bykey=defaultdict(list)
    bynative=defaultdict(list)
    scopes=Counter()
    unknown=[]
    for h in range(10,end):
        label=f"{h:02}"+("30" if h==10 else "00")
        lo=DAY+timedelta(hours=h,minutes=30 if h==10 else 0)
        hi=DAY+timedelta(hours=h+1)
        here={}
        for c in rows("ciclos",label):
            k=(c["engine"],int(c["id"]))
            assert k[0] in ("SCALPING","SCANNER") and k not in idx
            assert lo<=DT(c["end"])<hi and DT(c["start"])<=DT(c["end"])
            if not c["n"]:
                unknown.append(k)
            else:
                assert c["complete"] in ("0","1") and re.fullmatch("[0-9a-f]{64}",c["digest"])
            here[k]=idx[k]=c
        seen=set()
        turns=Counter()
        for e in rows("eventos",label):
            c=(e["component"],int(e["id"]))
            assert c in here and all(here[c][f]==e[f] for f in ("digest","start","end","complete"))
            order=int(e["ordinal"])
            assert (c,order) not in seen and 1<=order<=int(here[c]["n"])
            seen.add((c,order))
            counts[c]+=1
            k=key(e)
            turns[k,c[0]]+=1
            bykey[k].append(e)
        assert all(counts[k]==int(c['n'] or 0) for k,c in here.items())
        items=Counter()
        for r in rows("nativos",label):
            k=key(r)
            assert r["id"] not in native and lo<=DT(r["at"])<hi and all(k)
            native[r["id"]]=r
            bynative[k].append(r)
            items[k]+=1
        published=set()
        for r in rows("censo",label):
            k=key(r)
            assert k not in published and origins.get(k,"OTRA_CLAVE")==r["scope_1021"]
            assert turns[k,"SCANNER"]==int(r["scanner_turns"]) and turns[k,"SCALPING"]==int(r["scalping_turns"])
            assert items[k]==int(r["native_n"])
            published.add(k)
        assert published==set(origins)|set(items)|{k for k,e in turns}
        allkeys.update(published)
    for comp in ["SCANNER","SCALPING"]:
        ids=sorted(i for (s,i) in idx if s==comp)
        assert ids==list(range(20871 if comp=="SCANNER" else 4547,ids[-1]+1))
        scopes[comp+".cycles"]=len(ids)
        scopes[comp+".turns"]=sum(counts[(comp,i)] for i in ids)
        scopes[comp+".complete"]=sum(idx[comp,i]["complete"]=="1" for i in ids)
    resolved=[]
    for k in sorted(allkeys):
        origin=origins.get(k,"OTRA_CLAVE")
        turns=sorted(bykey[k],key=lambda x:(DT(x["end"]),int(x["id"]),int(x["ordinal"])))
        nat=bynative[k]
        scope=origin=="IOL_REVIEW_SCOPE"
        if scope:
            scopes["equity.eligible"]+=1
            scopes["equity.turn"]+=bool(turns)
            scopes["equity.native"]+=bool(nat)
        summary=[*k,origin]
        for component in ["SCANNER","SCALPING"]:
            a=[x for x in turns if x["component"]==component]
            if scope:
                scopes["equity."+component]+=bool(a)
            def histogram(field):
                return code(Counter(x[field] for x in a))
            observed=[x for x in a if x["started"]]
            fresh=[x for x in a if x["fresh"]]
            summary.extend([len(a),a[0]["end"] if a else "",a[-1]["end"] if a else "",
                            sum(x["started"]=="1" for x in observed) if observed else None,
                            sum(x["fresh"]=="1" for x in fresh) if fresh else None,
                            sum(x["trigger"]=="REST_CONFIRMATION" for x in a),
                            *[histogram(v) for v in ("engine","turn","veto","result","reason","action","gate","gate_veto")]])
        evaluated=sum(x["engine"]=="SCALPING" and x["result"]=="EVALUATED" for x in turns)
        summary.extend([len(nat),code(Counter(x["action"] for x in nat)),code(Counter(x["reason"] for x in nat)),evaluated-len(nat)])
        scopes['scalping.difference_keys']+=int(evaluated!=len(nat))
        scopes["native"]+=len(nat)
        scopes["buy"]+=sum(x["action"]=="BUY" for x in turns)
        scopes["admitted"]+=sum(x["gate"]=="OPENED_SIMULATED" for x in turns)
        resolved.append(summary)
    assert sum(len(t) for t in bykey.values())==sum(counts.values()) and scopes["native"]==len(native)
    assert sum(scopes[c+".turns"] for c in ("SCANNER","SCALPING"))==sum(counts.values())
    cols="turns first_end_utc last_end_utc started_true fresh_true confirmations engine turn veto result reason action gate gate_veto".split()
    write(Path(f"acumulado_20261216_{end}00.csv"),[*KEY,"scope_1021",
          *[c+"_"+k for c in ("scanner","scalping") for k in cols],
          "native_n","native_actions","native_reasons","evaluations_minus_native"],resolved)
    print(json.dumps(dict(through_hour_exclusive=end,keys=len(resolved),cycles=len(idx),events=sum(counts.values()),
                          evidence=scopes,unbound_cycles=unknown,entry_authority=False,real_orders_sent=0)))


if __name__=="__main__":
    join(int(sys.argv[1]))

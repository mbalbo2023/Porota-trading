"""Off-host only. Check independent PAPER cuts against the exact runtime. Bounded, sanitized output."""
from collections import Counter
from datetime import datetime
from decimal import Decimal as D
import hashlib
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile


def emit(key, value):
    print("CROSS_" + key, json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':'), default=str))


def read(path, expected):
    path=Path(path)
    with path.open("rb") as f:
        assert hashlib.file_digest(f,"sha256").hexdigest()==expected.removeprefix("sha256:")
    with ZipFile(path) as z:
        assert z.namelist().count("inspect.json")==1 and z.getinfo("inspect.json").file_size<16*1024**2
        a=json.loads(z.read("inspect.json"))
    return a


def verified(x, run):
    assert x["state"]=="OBSERVED" and x["read_only"] is True and x["orders_guard"]=="BLOCKED"
    assert x["execution_mode"]=="SIMULATION" and x["operating_mode"]=="PRODUCTION_PAPER"
    assert x["shadow_isolated"] and x["roles_running"] and run["state"]=="VALIDADO_RUNTIME"
    assert all(x[k]==run[k] for k in ("deployment_sha","image_id","source_sha","source_tree"))
    c,=x["chunks"]
    assert x["provider_requests"]==x["postflight"]["orders"]==c["real_orders_sent"]==run["real_orders_sent"]==0
    assert c["query_only"] and datetime.fromisoformat(c['observed_at_utc'])>datetime.fromisoformat(run["deployment_phases"]["physical_installation"]["observed_at"])
    r=c["report"]
    nav=r["fund_dates"]
    assert nav["runtime_receipt_match"] and nav["sha256"]==run["paper_exit_continuity"]["native_ledger_sha256"]
    assert r['gate_ten']['source_match'] and r["gate_ten"]["date"]=="2026-12-16"
    emit("RELEASE",[c['observed_at_utc'],x["source_sha"],x["source_tree"],x["deployment_sha"],x["image_id"],c["real_orders_sent"]])
    return r


def stress(a):
    result=[]
    for s in a.get("scenario",[]):
        v=[s.get(n) for n in ("evaluated_at","decision","reason","immediate_exit_net","continuation_net",
             "stressed_net","net_advantage_after_stress","full_recovery","distinct_bids","spaced","projected_move")]
        if s.get("immediate_exit_net") is not None:
            now,later,down,delta=map(D,v[3:7])
            assert later-now-max(D(0),now-down)==delta
            assert s["qualified"] is (D(s["projected_move"])>0 and delta>0)
            assert s["scenario_is_forecast"] is False and s["projected_payments_booked"] is False
            if v[2]=="FI_REVIEW_NET_INSUFFICIENT":assert not s["qualified"]
        result.append(v+[[[z[1],z[3],z[4],z[5]] for z in s.get('books',[])]])
    return result


def report(r):
    b=r["gates_cut"]
    assert not b["entry_authority"]
    d=r["decisions_today"]
    base={row['id']:row for row in d['intents'] if row['action']=='BUY'}
    groups=Counter()
    issues=Counter()
    lat=r["exit_latency"]
    periods=lat.get('pulses',[])
    perf={row[0]:row for row in lat.get('rows',[])}
    for x in b["rows"]:
        ident=x["id"]
        assert x["sym"]==base[ident]["key"][1] and x["at"]==base[ident]["at"]
        assert x["gate"]==base[ident]["gate"]
        if not x.get("eq"):issues['frozen_verdict']+=1
        if not x.get("evaluation_equal"):issues['evaluation']+=1
        if x.get("size",0)>32768:issues["large_detail"]+=1
        if x.get("alias"):issues["legacy"]+=1
        p=x.get("published") or {}
        if p.get("state") in ("PASS","FAIL"):
            fail=p["state"]=="FAIL"
            assert fail is p["would_block"] and fail==(p["open_positions"]>=p["limit"])
            if fail and p['authority']=='BINDING':
                assert p["execute_block"] and x["gate"]=="BLOCKED"
            if x.get("mapping") and x["mapping"]!=p["sector"]:issues['mapping']+=1
        groups[(p.get("sector"),p.get("state"),p.get("open_positions"),p.get("limit"),x["gate"])]+=1
        if ident==148174 or (x.get('reason') or '').startswith('EXIT_'):
            emit("EXIT_BUY",x)
            for t in periods:
                if ident in t[7]:emit('EXIT_LINK',[t,[perf[i] for i in t[-1] if i in perf]])
    prior=b.get("prior",[])
    assert not set(x["id"] for x in prior)&set(x["id"] for x in b["rows"])
    assert all(x["binding_only"] and x["gate"]=="BLOCKED" and x["at"]==base[x["id"]]["at"] for x in prior)
    emit("SECTOR",dict(seen=len(b['rows']),rebound=len(prior),expected=len(base),truncated=b['truncated'],issues=b["issues"],
        comparison=dict(issues),groups=[[list(k),v] for k,v in groups.items()]))
    emit("SALES",b["sales"][:30])
    x=r.get("fi_proof") or {}
    complete=not x.get("error") and {"fi_seen","coverage","truncated","rows"}<=set(x)
    if not complete:
        emit("GAP",["FI_UNVERIFIED",x.get("sqlite_code"),x.get("location")])
    else:
        emit("PART",dict(book_rows=x.get("book_rows"),book_limit=x.get("book_limit"),book_ms=x.get("book_ms"),seen=x['fi_seen'],coverage=x['coverage'],truncated=x['truncated'],after=x.get('after'),next=x.get('next_after')))
        for z in x['rows']:
            if z['stage']!='VERIFIED':emit("GAP",[z["id"],z['stage'],z.get("error")]);continue
            a=z.get('actual') or {}
            if a:
                emit('BUY',[z['id'],z['key'],z['debit'],a["opened"],a.get('closed'),a.get('cause'),a.get('net'),a.get('reviews'),stress(a)])
        emit('MARKS',[[z['id'],z['key'][0],z.get('mark',{}).get('status'),z.get('mark',{}).get('net_at_bid')] for z in x['rows'][:80]])
    emit('FILLS',[[v["id"],v['key'],v["side"],v["at"],v["quantity"],v["price"],v["costs"],v["net_pnl"]] for v in d["fills"][:40]])
    emit('INCIDENTS',r.get('incidents'))
    emit('PASSIVE',r.get('merv_passive'))
    emit('LATENCY',{k:lat.get(k)for k in ('bounded','issues','history_truncated','indexed_events','origin')})
    emit('TURNS',[[x['cut'],x['slots'],x.get('reason')] for x in r.get('capacity_history',{}).get('cuts',[])])
    emit('PROGRESS',r['performance_progress'].get('polls'))
    if 'insert_window' in r:emit("INSERT",r['insert_window'])
    important={"BONOS","LETRAS","OBLIGACIONES"}
    counts=Counter();last={}
    for z in d["intents"]:
        if z["action"]=="BUY" and len(z["key"])==6:
            counts[(z["key"][2],z.get("veto") or z.get("gate"))]+=1
            if z["key"][2] not in important or z.get("gate")=="OPENED_SIMULATED":last[z["id"]]=z
    emit("NEW_ORDERS",list(last.values())[-25:])
    emit("GATE_COUNTS",[[k,n]for k,n in counts.items()])
    emit("SERVICE",r.get("worker_evidence",{}).get("candles"))
    emit("PUBLISH",{k:v for k,v in r['performance_progress'].get("rows",{}).items() if k in ('universe_cycle_metrics','decision_evidence_snapshots','paper_fills')})
    identities=Counter()
    for e in d["holds"]:
        if len(e["key"])==6:
            for reason,hits in e["why"].items():
                identities[(e["key"][2],reason)]+=hits
    emit("WHY",[[list(k),v] for k,v in identities.most_common(80)])
    if not complete:raise ValueError("FI_PROOF_UNVERIFIED")
    if prior:
        assert x["previous_blocked"]==len(prior) and x["all_fi"]==len(prior)+x["fi_seen"]
        assert x["all_fi"]==sum(v["key"][2] in important for v in base.values())
        assert not b["truncated"] and not b["issues"] and len(b["rows"])+len(prior)==len(base)
        assert not x["truncated"] and all(z["stage"]=="VERIFIED" for z in x['rows'])
    emit("REBOUND",dict(blocked=len(prior),debt=x.get("all_fi"),processed=len(x["rows"]),original=x.get("previous_sha256")))
    emit("EXIT_SCOPE",dict(anomalies=Counter(str(i.get("reason"))+"."+str(i.get("line")) for i in lat.get("anomalies",[])),
        keys=Counter(v[1] for v in lat.get("keys",{}).values()),rows=len(lat.get("rows",[]))))
    emit("OPEN_GAPS",[[i["id"],i["key"],i["gate"],i["veto"]]for i in list(base.values())[-30:]])


if __name__=="__main__":
    assert __debug__
    run=json.loads(Path(sys.argv[1]).read_bytes())
    paths=sys.argv[2:]
    assert len(paths)>0 and len(paths)%2==0
    for i in range(0,len(paths),2):
        receipt=json.loads(Path(paths[i]).read_bytes()) if paths[i+1]=='CURRENT' else read(*paths[i:i+2])
        r=verified(receipt,run)
        if "gates_cut" in r:report(r)

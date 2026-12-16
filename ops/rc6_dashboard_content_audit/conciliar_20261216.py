"""Forensic reconciliation of the Dec 16 cut. Arguments: checkout CSV directory, ZIP directory, output.
Keep complete rows, committed partials and unbound keys separate. Never promote evidence into trade authority.
"""
from collections import Counter
import csv
from datetime import datetime as DT, timedelta
from hashlib import sha1,sha256
import io,json,sys
from pathlib import Path
from zipfile import ZipFile

ARTIFACTS = {
    "312": "4541998bce53ed6f6aa372171a7cbc2d5ba01cdd43cb41c82b70e08e20e175b3",
    "313": "bbf969fa157ccbe6234e71e5ac07560e3a5dbb52320e850385d8856221a67803",
    "316": "8a3f74d5b80254c01507d62b71569d0a19ff0fb59eb9f629dac9817503d25943"
}
BLOBS = {
    "ciclos_20261216_1030.csv": "3d2ccacf2b7737b1bdaa9d5d6263aee4407ad52d",
    "ciclos_20261216_1100.csv": "5356f86f147d5fb321ae044d940043a75a1ad2ac",
    "ciclos_20261216_1200.csv": "518cdc4c6bb1719490f3d2b5a3799172c332572f",
    "ciclos_20261216_1300.csv": "1e8867d432e9fef36a45f1991fd0593b73b1a286",
    "ciclos_20261216_1400.csv": "055228123035245051501acebec4eb149ad42222",
    "ciclos_20261216_1500.csv": "09a08ca10232e0903a2b29e0a956de09c4084b0b",
    "eventos_20261216_1030.csv": "ec6b83fc116c234151c47b1281153e82f429da53",
    "eventos_20261216_1100.csv": "83070eda566ea1b287ee4b304f9b027775a756bc",
    "eventos_20261216_1200.csv": "4ec539e25e8ddad98ff886fdbdaae7e0fd7b6574",
    "eventos_20261216_1300.csv": "d78a1cabdf716662515444e45e1fdaf892ee501e",
    "eventos_20261216_1400.csv": "108b2a800ac8aa52d2731b54d8678cccf00498c4",
    "eventos_20261216_1500.csv": "3aa4ae44364445ad3264e89479f80ae329cbdc23",
    "nativos_20261216_1030.csv": "d032220608d672b511200330b5480d931b7817fd",
    "nativos_20261216_1100.csv": "50a345d3b0e353e056917c8d9f10658209838505",
    "nativos_20261216_1200.csv": "61599bbd338a4a54c7890464d9e1116f49ca5f93",
    "nativos_20261216_1300.csv": "cb7bbc50e9a1831779c5e32d886fa6a2f4dc1b68",
    "nativos_20261216_1400.csv": "916008805ed7519b322be3d8ebb90c138039f94f",
    "nativos_20261216_1500.csv": "74814250d6a60e8c7ca9a461d00f496f001864d4"
}
KEY = 'symbol family market currency settlement'.split()
VERSION = ["08f9a136deb51a80b087960865fd1d7a6cb4c71b","e308014261182503e5c12baf32cac50d44a2e2ee","ed2d41ab621c51c541e8ca2b7d688e60eb07d49e","sha256:18f048888923e4749ffa0681db38df3de64f4720957bfa825849cf154503b532"]


def read_zip(path,n):
    p=path/f"{n}.zip"
    assert sha256(p.read_bytes()).hexdigest()==ARTIFACTS[str(n)]
    with ZipFile(p) as z:
        assert not z.testzip() and len(set(z.namelist()))==len(z.namelist())
        if n==313:
            return {k:z.read(k) for k in z.namelist() if k.endswith('_1600.csv')}
        x=json.loads(z.read("inspect.json"))
    assert [x[k] for k in ("source_sha","source_tree","deployment_sha","image_id")]==VERSION
    c,=x["chunks"]
    assert c["query_only"] and x["read_only"] and x["orders_guard"]=="BLOCKED" and x["shadow_isolated"]
    assert x["operating_mode"]=="PRODUCTION_PAPER" and x["execution_mode"]=="SIMULATION"
    assert c["real_orders_sent"]==x["postflight"]["orders"]==x["provider_requests"]==0
    assert c["observed_at_utc"].startswith("2026-12-16T20:")
    return c["report"]


def exact(r):
    k=tuple(r[col] for col in KEY)
    assert len(k)==5 and all(k)
    return k


def load_files(src,last):
    def lines(stem):
        for label in ["1030","1100","1200","1300","1400","1500","1600"]:
            f=f"{stem}_20261216_{label}.csv"
            if label=="1600":
                raw=last[f]
            else:
                raw=(src/f).read_bytes()
                assert sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==BLOBS[f]
            yield from csv.DictReader(io.StringIO(raw.decode(),newline=""))
    spans=[r for r in lines("ciclos") if r["engine"]=="SCALPING"]
    assert len(spans)==len({r["id"] for r in spans})==772
    assert [int(x["id"]) for x in spans]==list(range(4547,5319))
    turns=[r for r in lines("eventos") if r["engine"]=="SCALPING" and r["result"]=="EVALUATED"]
    native=list(lines("nativos"))
    assert len(native)==len({r["id"] for r in native})==576
    assert len(turns)==len({(r["id"],r["ordinal"]) for r in turns})==574
    return spans,turns,native


def classify(s,extra,native,turns):
    n=int(native["id"])
    k=exact(native)
    m=[r for r in turns if r["id"]==s["id"] and exact(r)==k]
    if m:
        row,=m
        assert row["digest"]==s["digest"] and row["complete"]==s["complete"]=="1"
        assert s["digest"] and all(row[f]==s[f] for f in ("start","end"))
        assert row["component"]==s["engine"]
        return "COMPLETE_KEY_AND_WINDOW",row["ordinal"],s["digest"]
    receipt,=[r for r in extra if str(r["cycle"])==s["id"]]
    assert receipt["entry_authority"] is False and receipt["completed_keys"]==receipt["count"]==1
    hit,=receipt["native"]
    assert n==hit["id"] and k==tuple(hit["key"]) and hit["exact_key"] is True and hit["exact_clock"] is True
    assert native["at"]==receipt["at"]==hit["at"] and native["action"]==hit["action"]=="HOLD"
    assert native["reason"]==hit["reason"]
    if receipt["release_match"]:
        assert s["digest"]==receipt["sha256"] and s["complete"]=="0" and receipt["incomplete"]
        assert receipt["present"]==[True,True] and receipt["error"]=="SQLITE_BUSY" and not hit["variants"]
        assert receipt["code"]==s["reason"]=="IOL_SCALPING_SQLITE_CYCLE_INCOMPLETE"
        return "PARTIAL_COMMITTED_KEY",None,receipt["sha256"]
    assert receipt["present"]==[False,False] and not receipt["incomplete"] and not s["digest"]
    assert hit["variants"]==["EVALUATED"]
    return "UNBOUND_BUILD_KEY",None,receipt["sha256"]


def audit(spans,turns,native,extra):
    import copy
    assert [c["cycle"] for c in extra]==[4789,5145,5283]
    assert extra[0]["native"]==[] and not extra[0]["release_match"] and extra[0]["count"]==0
    assert not extra[0]["completed_keys"] and extra[0]["variants"]==3
    matched=set()
    counts=Counter()
    output=[]
    rejected=0
    for r in sorted(native,key=lambda z:int(z["id"])):
        cyc,=[s for s in spans if DT.fromisoformat(s["start"])<=DT.fromisoformat(r["at"])<=DT.fromisoformat(s["end"])]
        state,ordinal,digest=classify(cyc,extra,r,turns)
        if ordinal:
            link=(cyc["id"],ordinal)
            assert link not in matched
            matched.add(link)
        else:
            for field,bad in [("action","BUY"),("currency","USD"),("at",cyc["end"]),("id","0")]:
                try:classify(cyc,extra,dict(r,**{field:bad}),turns)
                except (AssertionError,ValueError): rejected+=1
                else: raise AssertionError("forged native association")
            changed=copy.deepcopy(extra)
            next(x for x in changed if str(x["cycle"])==cyc["id"])["release_match"]=state!="PARTIAL_COMMITTED_KEY"
            try: classify(cyc,changed,r,turns)
            except AssertionError: rejected+=1
            else:raise AssertionError("wrong release class")
        counts[state]+=1
        output.append([r["id"],r["at"],*exact(r),r["action"],r["reason"],cyc["id"],ordinal,state,digest,0])
    assert len(matched)==len(turns) and rejected==10
    assert counts=={"COMPLETE_KEY_AND_WINDOW":574,"UNBOUND_BUILD_KEY":1,"PARTIAL_COMMITTED_KEY":1}
    return output,dict(groups=counts,rejected=rejected)


def late_events(r):
    q=r["exit_latency"]
    assert q["unit"]=="us" and not q["history_truncated"]
    assert q["link"]=="TEMPORAL_ONLY_NO_ROUND_ID"
    assert q["origin"]=="2026-12-16T10:30:00-03:00"
    sold={x["ref"]:x for x in r["decisions_today"]["fills"] if x["side"]=="SELL_SIMULATED"}
    assert len(sold)==39
    out={}
    def offset(t):
        delta=DT.fromisoformat(t)-DT.fromisoformat(q["origin"])
        return delta//timedelta(microseconds=1)
    for event in q["anomalies"]:
        assert event["reason"]=="OBSERVED_AFTER_CLOSE"
        f=sold[event["ref"]]
        assert f["key"][0]==event["symbol"] and offset(f["at"])==event["closed"]
        assert offset(f["opened"])==event["opened"] and event["recorded"]>=event["seen"]>event["closed"]
        out[f["key"][0]]=[event["event"],event["snapshot"],event["seen"]-event["closed"]]
    assert len(out)==len(q["anomalies"])==4
    a,=[v for v in r["carry_review"]["rows"] if v["key"][0]=="ALUA"]
    start=offset(a["at"])
    stop=offset(sold[a["ref"]]["at"])
    series=sorted((row[4],row[0],row[-1]) for row in q["rows"] if row[2]==a["ref"] and start<row[4]<stop)
    first,last=series
    return dict(late=out,alua_span_us=stop-start,alua_event_interval_us=last[0]-first[0],
                alua_events=[i[1] for i in series],alua_insert_us=[i[2] for i in series],causal_attribution=False)


def main(src,zipped,dest):
    assert __debug__
    a,b,c=(read_zip(zipped,n) for n in (312,313,316))
    assert a["decisions_today"]["fills"]==c["decisions_today"]["fills"]
    spans,turns,native=load_files(src,b)
    rows,stats=audit(spans,turns,native,c["scalping_cut"])
    stats.update(late_events(a))
    stats.update(orders=0,host_access=False,entry_authority=False)
    dest.mkdir(exist_ok=True)
    with (dest/"scalping_20261216_316.csv").open("w",encoding="utf8",newline="") as fp:
        w=csv.writer(fp,lineterminator="\n")
        w.writerow(["id","evaluated_at",*KEY,"action","reason","cycle","ordinal","status","receipt_sha256","entry_authority"])
        w.writerows(rows)
    (dest/"balance_20261216_316.json").write_text(json.dumps(stats,sort_keys=True,indent=2)+"\n")
    print("CROSS_CHECK",json.dumps(stats,sort_keys=True))


if __name__=="__main__":
    main(*map(Path,sys.argv[1:]))

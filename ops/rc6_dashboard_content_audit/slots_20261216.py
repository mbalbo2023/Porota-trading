"""Correlate the actual GitHub creation times and the native PAPER series on the same ART clock.
A control-plane event, a host observation and a native cycle are independent facts.
"""
from collections import Counter
import csv
from datetime import datetime, timedelta
from hashlib import sha1, sha256
import io
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfo

ART=ZoneInfo("America/Argentina/Buenos_Aires")
def at(value):
    x=datetime.fromisoformat(value.replace("Z","+00:00"))
    assert x.tzinfo and x.utcoffset() is not None
    return x.astimezone(ART)


def windowed(runs,lo,hi):
    seen={}
    for row in runs:
        if row.get("workflow_id")!=384354765 or row.get("head_branch")!="main" or row.get("event")!="schedule" or row.get("run_attempt")!=1:
            continue
        uid=row["id"]
        assert type(uid) is int and uid>0
        when=at(row["created_at"])
        assert seen.setdefault(uid,when)==when
    return sorted(t for t in seen.values() if lo<=t<hi)


def require_independent(receipts,lo,hi):
    observed=[]
    for r in receipts:
        if r.get("read_only") is True and r.get("host_access") is True and type(r.get("real_orders_sent")) is int and r["real_orders_sent"]==0:
            observed.append(r)
    return len(set(windowed(observed,lo,hi)))>=2


def guard(t):
    event=dict(id=1,created_at=t.isoformat(),workflow_id=384354765,head_branch="main",event="schedule",run_attempt=1,
               host_access=True,read_only=True,real_orders_sent=0)
    valid={**event,"id":2,"created_at":(t+timedelta(minutes=10)).isoformat()}
    ok=lambda pair:require_independent(pair,t,t+timedelta(minutes=20))
    assert ok([event,valid])
    for diff in (dict(id=1,created_at=t.isoformat()),dict(event="push"),dict(run_attempt=2),dict(event="workflow_dispatch"),
                 dict(workflow_id=404918197),dict(host_access=False),dict(read_only=False),dict(real_orders_sent=False),
                 dict(real_orders_sent=None),dict(real_orders_sent=1),dict(created_at=(t+timedelta(minutes=20)).isoformat())):
        assert not ok([event,{**valid,**diff}])


def reconcile(root,receipts,dest,runs):
    origin=at("2026-12-16T10:30:00-03:00")
    spot_end=origin.replace(hour=17,minute=0)
    end=origin.replace(hour=18,minute=15)
    guard(origin)
    def read(n,key):
        with ZipFile(receipts/(n+".zip")) as z:
            assert not z.testzip() and len(z.namelist())==len(set(z.namelist()))
            return json.loads(z.read(key))

    watchdog=read("a358","a358-watchdog.json")
    canary=read("a386","a386_canary.json")
    assert watchdog["workflow_state"]=="active" and watchdog["api_day_covered"] is True
    assert watchdog["mature_expected_slots"]==46 and watchdog["genuine_in_session"]==0
    assert canary["safety_scope"]=="GITHUB_RUN_METADATA_ONLY" and not canary["native_event_inside_cadence_grace"]
    before=at(watchdog["observed_at_utc"])
    genuine=[x for x in runs if origin.date()==at(x["created_at"]).date() and at(x["created_at"])<=before]
    arrived=windowed(genuine,origin,end)
    assert not arrived and len(genuine)==3 and all(not x["host_access"] for x in genuine)
    assert not require_independent(genuine,origin,end)
    rows=[]
    for label in ("1030","1100","1200","1300","1400","1500","1600"):
        fn="ciclos_20261216_"+label+".csv"
        if label=="1600":
            with ZipFile(receipts/"313.zip") as z:
                raw=z.read(fn)
        else:
            raw=(root/fn).read_bytes()
            assert sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()==BLOBS[fn]
        rows.extend(csv.DictReader(io.StringIO(raw.decode())))
    assert len(rows)==len({(row["engine"],row["id"]) for row in rows})==1574
    extra=read("316","inspect.json")["chunks"][0]["report"]["scalping_cut"]
    for r in rows:
        r["t"]=at(r["start"])
        assert origin<=r["t"]<spot_end and at(r["end"])>=r["t"]
        if not r["digest"]:
            e,=[e for e in extra if str(e["cycle"])==r["id"] and r["t"]<=at(e["at"])<=at(r["end"])]
            assert not e["release_match"] and e["entry_authority"] is False and r["engine"]=="SCALPING"
            r["complete"]="UNBOUND"
        else:
            assert re.fullmatch("[0-9a-f]{64}",r["digest"]) and r["complete"] in ("0","1")
    causes=Counter(r["reason"] for r in rows if r["engine"]=="SCANNER" and r["complete"]=="0")
    assert causes=={"IOL_SERVICE_WINDOW_DEFERRED":98,"IOL_SESSION_UNVERIFIED":7,"IOL_GATEWAY_RATE_HOLD":3}
    schedule=[]
    for index in range(46):
        slot=origin+timedelta(minutes=7+10*index)
        assert slot<end
        hi=min(slot+timedelta(minutes=10),end)
        sample=[r for r in rows if slot<=r["t"]<hi]
        f=Counter(r["engine"] for r in sample if r["complete"]=="1")
        schedule.append(dict(slot=slot.isoformat(),control=0,native="OUTSIDE_SPOT" if slot>=spot_end else "OBSERVED",
                             scanner=f["SCANNER"],scalping=f["SCALPING"],partial=sum(r["complete"]=="0" for r in sample),
                             unbound=sum(r["complete"]=="UNBOUND" for r in sample)))
    spans=[row for row in schedule if row["native"]=="OBSERVED"]
    assert len(spans)==39
    measures={}
    for engine in ("SCANNER","SCALPING"):
        events=sorted(r["t"] for r in rows if r["engine"]==engine)
        measures[engine]={"starts":len(events),"complete":sum(r["engine"]==engine and r["complete"]=="1" for r in rows),
                          "max_start_gap":max((b-a).total_seconds() for a,b in zip(events,events[1:]))}
    result=dict(scanner_incomplete=dict(causes),mature=46,in_window=0,off_session=3,spot=len(spans),both_complete=sum(min(r["scanner"],r["scalping"])>0 for r in spans),
                control_recovered=False,outside_spot=7,measures=measures,host_access=False,entry_authority=False)
    dest.mkdir(exist_ok=True)
    (dest/"coverage.json").write_text(json.dumps(result,sort_keys=True))
    with open(dest/"slots.csv","w",newline="") as fp:
        out=csv.DictWriter(fp,fieldnames=list(schedule[0]),lineterminator="\n")
        out.writeheader()
        out.writerows(schedule)
    print("SLOT_COVERAGE",json.dumps(result,sort_keys=True))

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

RUNS=[
  {
    "id": 49911455115,
    "created_at": "2026-12-16T21:39:26Z",
    "workflow_id": 384354765,
    "event": "schedule",
    "run_attempt": 1,
    "head_branch": "main",
    "host_access": False
  },
  {
    "id": 49764304623,
    "created_at": "2026-12-16T09:29:05Z",
    "workflow_id": 384354765,
    "event": "schedule",
    "run_attempt": 1,
    "head_branch": "main",
    "host_access": False
  },
  {
    "id": 49735045218,
    "created_at": "2026-12-16T06:27:47Z",
    "workflow_id": 384354765,
    "event": "schedule",
    "run_attempt": 1,
    "head_branch": "main",
    "host_access": False
  }
]
DIGESTS={
  "313": "bbf969fa157ccbe6234e71e5ac07560e3a5dbb52320e850385d8856221a67803",
  "316": "8a3f74d5b80254c01507d62b71569d0a19ff0fb59eb9f629dac9817503d25943",
  "a358": "a6f44acd16c77aaba725a049d5f57df6ccd385228f49431fb984038e9b9d6772",
  "a386": "4f7518004bfe87f61590b55901f45bf3531e3354c1d016ffe51bf8de5daf4a42"
}

if __name__=="__main__":
    source,receipts,dest=map(Path,sys.argv[1:])
    for key,value in DIGESTS.items():
        assert sha256((receipts/(key+".zip")).read_bytes()).hexdigest()==value
    for run in RUNS:
        actual=json.loads((receipts/(str(run["id"])+".json")).read_bytes())
        assert all(actual[k]==v for k,v in run.items() if k!="host_access")
    reconcile(source,receipts,dest,RUNS)

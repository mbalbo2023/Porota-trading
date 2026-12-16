"""Independent checks of failed debt reviews using the receipt and all exported books."""
from collections import Counter
from datetime import timedelta
from decimal import Decimal as D
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile

from audit_replay_20261216 import read, verified
from sensibilidad_20261216 import DT, verify_source
from rc6_signal_contracts import spaced_event_indices


def paths(clocks, age):
    if len(clocks)<3:
        return []
    last=clocks[-1]
    return [(i,j,len(clocks)-1) for j,t in enumerate(clocks[:-1])
            if 60 <= (last-t).total_seconds() <= age
            for i,u in enumerate(clocks[:j]) if 60 <= (t-u).total_seconds() <= age]


def check(trace, age):
    series=trace["series"]
    end=DT(trace["evaluated_at"])
    final=DT(series["last"])
    first=DT(series["start"])
    assert first<=final<=end and final-first<=timedelta(seconds=2*age)
    seen={}
    ids=set()
    previous=None
    for i,book,observed,bid,volume,receipt in series["points"]:
        assert i not in ids and i>0 and (previous is None or previous>i)
        ids.add(i)
        previous=i
        clock=DT(book)
        assert first<=clock<=final and clock<=DT(observed)<=end
        assert D(trace["stop"])<D(bid)<D(trace["target"]) and D(volume)>=0
        assert re.fullmatch("[0-9a-f]{64}",receipt)
        assert seen.setdefault(clock,(D(bid),D(volume)))[0]==D(bid)
    clocks=sorted(t for t,(_,volume) in seen.items() if volume*D(".10")>=D(series["qty"]))
    assert len(clocks)==int(trace["distinct_bids"])
    alternatives=paths(clocks,age)
    production=spaced_event_indices(clocks,3,minimum_gap_seconds=60,maximum_gap_seconds=age)
    assert len(production)==int(trace["spaced"])
    assert (tuple(production) in alternatives) if alternatives else not production
    terminal_ok=bool(clocks and clocks[-1]==final and seen[final][0]==D(series["bid"]))
    assert not (alternatives and terminal_ok)
    gaps=[(b-a).total_seconds() for a,b in zip(clocks,clocks[1:])]
    return dict(eligible=len(clocks),rows=len(ids),triples=len(alternatives),last_eligible=terminal_ok,
                span=(clocks[-1]-clocks[0]).total_seconds() if clocks else None,gaps=gaps)


def guard():
    # A last pair alone is insufficient. Bound both gaps including subsecond edges.
    t=DT("2026-12-16T10:00:00-03:00")
    for deltas in ((0,60,120),(0,60,180),(0,59.999999,120),(0,120,240.000001),(0,62,85,122),()):
        times=[t+timedelta(seconds=v) for v in deltas]
        found=paths(times,120)
        result=spaced_event_indices(times,3,minimum_gap_seconds=60,maximum_gap_seconds=120)
        assert (tuple(result) in found) if found else not result


def run(runtime, path, digest):
    verify_source()
    with ZipFile(runtime) as z:
        runinfo=json.loads(z.read("runtime.json"))
    r=verified(read(path,digest),runinfo)
    f=r["fi_proof"]
    assert not f["truncated"] and f["age"]==120 and f["depth_pct"]==10 and not f["entry_authority"]
    summary=Counter()
    for row in f["rows"]:
        assert row["stage"]=="VERIFIED"
        for s in (row.get("actual") or {}).get("scenario",[]):
            summary[s["reason"]]+=1
            if s["reason"]!="FI_REVIEW_BIDS_UNVERIFIED":
                continue
            assert DT(s["series"]["start"])==max(DT(row["actual"]["opened"]),
                                                DT(s["series"]["last"])-timedelta(seconds=2*f["age"]))
            assert D(s["series"]["qty"])==D(row["vn"])
            print(row["id"],row["key"][0],json.dumps(check(s,f["age"])))
    print(Path(path).stem,dict(summary),"entry_authority=False, real_orders_sent=0")


if __name__=="__main__":
    assert __debug__
    guard()
    if len(sys.argv)>1:
        run(*sys.argv[1:])

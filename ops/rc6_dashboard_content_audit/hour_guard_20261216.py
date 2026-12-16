"""Opening census. Exercise clock boundaries, release check, order and identity isolation offline."""
import ast
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo


def check():
    root=Path(__file__).with_name("read_wheel_now.py")
    body,=[ast.literal_eval(n.value) for n in ast.parse(root.read_bytes()).body
           if isinstance(n,ast.Assign) and getattr(n.targets[0],"id",None)=="OBSERVER"]
    wanted={"code","safe","stamp","hour_census"}
    fs=[node for node in ast.walk(ast.parse(body)) if isinstance(node,ast.FunctionDef) and node.name in wanted]
    assert len(fs)==len(wanted)
    db=sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail);
      CREATE TABLE intraday_scalping_iol_cycles(attempted_at TEXT PRIMARY KEY,completed_at,detail);
      CREATE TABLE scalping_candidates(id INTEGER PRIMARY KEY,evaluated_at,symbol,asset_class,market,currency,settlement,action,score,points,reason);
      CREATE INDEX idx_shadow_candidate_evaluated_jd ON scalping_candidates(julianday(evaluated_at),id);
    """)
    source,tree='b'*40,'c'*40
    identity=["TEST","ACCIONES","BYMA","ARS","A-24HS"]
    db.execute("INSERT INTO universe_cycle_metrics VALUES (21068,'2026-12-16T14:59:45.237458+00:00','2026-12-16T14:59:45.237458+00:00',NULL)")
    db.execute("INSERT INTO intraday_scalping_iol_cycles(rowid,attempted_at,completed_at) VALUES (4697,'2026-12-16T14:59:21.482235+00:00','2026-12-16T14:59:21.482235+00:00')")
    for i,(hh,t,tag) in enumerate([("14:59:59","FULL_SELECTION",source),("15:00:00","FULL_SELECTION",source),
                                  ("15:59:58","REST_CONFIRMATION",source),("15:59:59","FULL_SELECTION","a"*40),
                                  ("16:00:00","REST_CONFIRMATION",source)]):
        at="2026-12-16T"+hh+"+00:00"
        ref=dict(source_sha=tag,source_tree=tree)
        it=dict(identity=identity,request=["TEST","ACCIONES","A-24HS"],read_started=True,first_veto="VETO",fresh_pair=False)
        item=dict(identity=[*identity[:-1],"INMEDIATA"],result="EVALUATED")
        scanner={"paper_family_scan":dict(ref,complete=True,outcomes=[it])}
        scalper=dict(ref,incomplete=False,cycle_trigger=t,variant_results=[item])
        db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(21069+i,at,at,'log '+json.dumps(scanner)))
        db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?)",(at,at,json.dumps(scalper)))
        db.execute("INSERT INTO scalping_candidates VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (i,at,*item["identity"],"HOLD","0.34",7,"LIMIT"))
    db.commit()
    # New read-only in-memory handle, matching the deployed probe's total_changes invariant.
    read=sqlite3.connect(":memory:")
    db.backup(read)
    read.execute("PRAGMA query_only=ON")
    read.execute("BEGIN")
    now=datetime.fromisoformat("2026-12-16T16:01:00Z")
    env=dict(globals(),db=read,now=now,local=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")))
    exec(compile(ast.Module(body=fs,type_ignores=[]),"census","exec"),env)
    argv=sys.argv
    try:
        sys.argv=["probe",source,tree]
        out=env['hour_census']()
    finally:
        sys.argv=argv
    assert len(out['cycles'])==6 and len(out['native'])==3 and len(out['turns'])==4
    assert out['gaps']=={'SCANNER_SOURCE':1,'SCALPING_SOURCE':1}
    assert len(out['keys'])==2 and len(out['patterns'])==3
    assert [z[2] for z in out['turns']]==[0,0,1,1]
    assert {out['patterns'][z[3]][1] for z in out['turns'][2:]}=={"REST_CONFIRMATION","FULL_SELECTION"}
    assert read.total_changes==0
    assert out["anchor"]==[21068,4697] and out["minimum_id"]==[20868,4497]
    for table,column,minimum in (("universe_cycle_metrics","id",20868),("intraday_scalping_iol_cycles","rowid",4497)):
        plan=read.execute("EXPLAIN QUERY PLAN SELECT * FROM "+table+" WHERE "+column+">=?",(minimum,)).fetchone()[3]
        assert "SEARCH" in plan and "PRIMARY KEY" in plan
    print("PASS native clock boundaries, separate terms, REST confirmations and earlier build")
    sub,=[x for x in ast.walk(ast.parse(body))if isinstance(x,ast.FunctionDef) and x.name=="prefix"]
    exec(compile(ast.Module(body=[sub],type_ignores=[]),"prefix","exec"),env)
    old=dict(id=4,at="2026-12-16T14:05:30+00:00",key=["BB","BONOS","BYMA","ARS","A-24HS"],
             proof="d"*64,gate="BLOCKED",eq=True,reason="VETO")
    pin=hashlib.sha256(json.dumps([[4,old['at'],old['key'],old['proof'],'BLOCKED','VETO']],separators=(",",":")).encode()).hexdigest()
    assert env['prefix']([old,dict(old,id=6),dict(old,id=3,gate="OPENED_SIMULATED")],6,1,pin)=={4}
    for bad in ([],[dict(old,eq=False)],[dict(old,at="2026-12-16T14:05:31+00:00")],[dict(old,proof="f"*64)],
                [dict(old,gate="OPENED_SIMULATED")],[dict(old,reason="NEW")],[old,old]):
        try:env['prefix'](bad,6,1,pin)
        except AssertionError:pass
        else:raise AssertionError("accepted an unbound prefix")
    print("PASS reused decisions require the same ID, binding, time, gate, reason and digest")
    read.close()
    db.close()


if __name__=="__main__":
    check()

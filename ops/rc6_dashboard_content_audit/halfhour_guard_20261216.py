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
    wanted={"code","safe","stamp","first_half_hour"}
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
    for i,(hh,t,tag) in enumerate([("13:29:59","FULL_SELECTION",source),("13:30:00","FULL_SELECTION",source),
                                  ("13:59:58","REST_CONFIRMATION",source),("13:59:59","FULL_SELECTION","a"*40),
                                  ("14:00:00","REST_CONFIRMATION",source)]):
        at="2026-12-16T"+hh+"+00:00"
        ref=dict(source_sha=tag,source_tree=tree)
        it=dict(identity=identity,request=["TEST","ACCIONES","A-24HS"],read_started=True,first_veto="VETO",fresh_pair=False)
        item=dict(identity=[*identity[:-1],"INMEDIATA"],result="EVALUATED")
        scanner={"paper_family_scan":dict(ref,complete=True,outcomes=[it])}
        scalper=dict(ref,incomplete=False,cycle_trigger=t,variant_results=[item])
        db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",(i,at,at,'log '+json.dumps(scanner)))
        db.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?)",(at,at,json.dumps(scalper)))
        db.execute("INSERT INTO scalping_candidates VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (i,at,*item["identity"],"HOLD","0.34",7,"LIMIT"))
    db.commit()
    # New read-only in-memory handle, matching the deployed probe's total_changes invariant.
    read=sqlite3.connect(":memory:")
    db.backup(read)
    read.execute("PRAGMA query_only=ON")
    read.execute("BEGIN")
    now=datetime.fromisoformat("2026-12-16T14:01:00Z")
    env=dict(globals(),db=read,now=now,local=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")))
    exec(compile(ast.Module(body=fs,type_ignores=[]),"census","exec"),env)
    argv=sys.argv
    try:
        sys.argv=["probe",source,tree]
        out=env['first_half_hour']()
    finally:
        sys.argv=argv
    assert len(out['cycles'])==6 and len(out['native'])==3 and len(out['turns'])==4
    assert out['gaps']=={'SCANNER_SOURCE':1,'SCALPING_SOURCE':1}
    assert len(out['keys'])==2 and len(out['patterns'])==3
    assert [z[2] for z in out['turns']]==[0,0,1,1]
    assert {out['patterns'][z[3]][1] for z in out['turns'][2:]}=={"REST_CONFIRMATION","FULL_SELECTION"}
    assert read.total_changes==0
    print("PASS native clock boundaries, separate terms, REST confirmations and earlier build")
    read.close()
    db.close()


if __name__=="__main__":
    check()

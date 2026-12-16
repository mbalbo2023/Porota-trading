"""Check post-session binding without a live broker, provider or writable book."""
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import ast
import hashlib
import json
import sqlite3
from rc6_spot_carry import KEY, POLICY

code=stamp=lambda s:s
now=datetime(2026,12,16,20,5,tzinfo=timezone.utc)
source=ast.parse(Path(__file__).with_name("read_wheel_now.py").read_text())
obs,=[ast.literal_eval(n.value) for n in source.body if isinstance(n,ast.Assign) and getattr(n.targets[0],"id","")=="OBSERVER"]
fn,=[s for s in ast.walk(ast.parse(obs)) if isinstance(s,ast.FunctionDef) and s.name=="carry_review"]
exec(compile(ast.Module(body=[fn],type_ignores=[]),"carry","exec"),globals())
p=("p1","ALUA","ACCIONES","BYMA","ARS","A-24HS","2026-12-16T16:30:00+00:00","952")
a=dict(id=1,side="BUY_SIMULATED",reason="EOD_PAPER",key=["ALUA","ACCIONES","A-24HS","ARS","BYMA"],
       state="CLOSED",ref=hashlib.sha256(b"p1").hexdigest()[:24])
report=dict(decisions_today=dict(fills=[a]))
at="2026-12-16T19:50:01+00:00"

def run(mode):
    global db
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
    CREATE TABLE paper_positions(paper_id,symbol,asset_class,market,currency,settlement,opened_at,entry_price,quantity,source,features_json);
    CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id,source);
    CREATE TABLE paper_spot_carry(paper_id,evaluated_at,decision,resume_at,deadline_at,reference_net,receipt_json);
    CREATE TABLE paper_events(event_type,event_at,paper_id,source,detail);
    CREATE INDEX idx_shadow_event_type_at_jd ON paper_events(event_type,julianday(event_at));
    """)
    db.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,'PRODUCTION_PAPER','{}')",(*p,"5"))
    db.execute("INSERT INTO paper_fills VALUES(1,'p1','PRODUCTION_PAPER')")
    val=dict(schema="rc6.paper-spot-carry.v1",policy=POLICY,quantity="5",identity=dict(zip(KEY,p)),decision="EXIT",
             evaluated_at=at,reason="CARRY_NET_AFTER_GAP_INSUFFICIENT",immediate_exit_net="-10.60")
    if mode=="identity":val["identity"]["currency"]="USD"
    if mode=="future":val["evaluated_at"]="2026-12-17T00:00:00+00:00"
    raw=json.dumps(val)
    if mode!="absent":
        db.execute("INSERT INTO paper_spot_carry VALUES('p1',?,'EXIT',NULL,NULL,NULL,?)",(val["evaluated_at"],raw))
        for i in range(2 if mode=="duplicate" else 1):
            db.execute("INSERT INTO paper_events VALUES('PAPER_SPOT_CARRY',?,'p1',?,?)",
                       (val["evaluated_at"],"SHADOW" if mode=="shadow" else "PRODUCTION_PAPER",raw))
    db.commit()
    replica=sqlite3.connect(":memory:")
    db.backup(replica)
    db.close()
    db=replica
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    try:
        return carry_review()["rows"][0]
    finally:
        db.close()

if __name__=="__main__":
    assert __debug__
    assert run("exact")["immediate_exit_net"]=="-10.60"
    assert run("absent")["decision"] is None
    for mode in ("duplicate","future","shadow","identity"):
        try:run(mode)
        except AssertionError:continue
        raise AssertionError(mode)
    print("PASS carry control, absent row, duplicate, future timestamp, SHADOW and currency")

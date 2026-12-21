"""One shot exact old owner + same-release gate READ_ONLY, no writable SQLite handle."""
import argparse, json, re
from pathlib import Path

OLD = dict(deployment_sha="79590451218674e55534c81b913f9b360bdf858c",
           source_sha="1f3b52e5efe7a2b2e5ec67fc33f143fb891fb40e",
           source_tree="dfd110a22afa3f08a878d842d648bec0a3196e2b",
           image_id="sha256:b71d211a826820acc6937f8db781c7ef90ddf46b832211a68b892ec7724baf1d",
           attempt="50730849026-1")
SUCCESSOR = dict(deployment_sha="83dd407352c8cbdde078e740ebaa1e7e2f807467",
                 source_sha="e28e11e3b85bf42b192b043f0ffcdb8b6340a389",
                 source_tree="a9eb4b435b3a315be5f51280f2a9af242355bc28",
                 image_id="sha256:6da6da0b36ff8a427b3d7d0dfb6c97640b575221195003d4e6f9f3a3cefdce6c",
                 attempt="50856325962-1",market_provider="IOL_REST")
HOST = r'''
import os,sys,pwd,time,sqlite3,json,hashlib,re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

assert __debug__
u=pwd.getpwuid(os.getuid())
assert u.pw_name=="porotaadmin" and os.getuid()==os.geteuid()>0
root=Path("/opt/porota-trading")
source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/OLD["source_sha"]/"source"
assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
def blob(p):
    raw=p.read_bytes()
    return hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\x00"+raw).hexdigest()
assert blob(source/"scripts/porota_rootless_host.py")=="8b95b8673be1d3af99bbd037a814273356f1bc56"
assert blob(source/"scripts/rc6_paper_deploy_preflight.py")=="ead7929a4db5a5bed09d6a6c7cdc33d97507b907"
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import (DB_RELATIVE,Identity,read_release_state,
    database_snapshot,paper_exit_handoff,NativeFundTransfer,Hold)
from scripts.porota_rootless_jobs import verified_host,scheduler_lock
user=Identity.current()
def bound(state):
    return all(state[k]==v for k,v in OLD.items()) and state["operating_mode"]=="PRODUCTION_PAPER" and state["execution_mode"]=="SIMULATION" and state["real_orders_sent"]==0 and state["health"]["orders_guard"]=="BLOCKED" and state["shadow_isolated"] is True
with scheduler_lock(user):
    state,_=read_release_state(user)
    assert bound(state)
host,current,_=verified_host(root,user)
assert current==state
roles={}
for role in ("observer","dashboard","shadow"):
    ctr=host.check_role(state,role)
    assert ctr["State"]["Running"] and ctr["Image"]==state["image_id"]
    roles[role]={"running":True,"restart_count":ctr["RestartCount"],"oom":ctr["State"]["OOMKilled"]}
path=root/DB_RELATIVE
assert database_snapshot(path)==state["database"]
original_connect=sqlite3.connect
stats=defaultdict(lambda:{"calls":0,"ms":0.0})
errors=[]
def stage(sql):
    s=" ".join(sql.upper().split())
    if s.startswith("BEGIN"):return "BEGIN_READ_ONLY"
    if s.startswith("PRAGMA DATABASE_LIST"):return "OWNER_DB_LIST"
    if s.startswith("PRAGMA"):return "PRAGMA_READ"
    for name,label in (("PAPER_FAMILY_LIFECYCLE_EVENTS","FCI_EVENTS"),("PAPER_FAMILY_LIFECYCLE","FCI_PARENT"),
      ("PAPER_FUTURE_POSITIONS","FUTURES"),("PAPER_CAUCIONES","CAUCIONES"),("PAPER_POSITIONS","SPOT"),
      ("PAPER_WORKSPACE","DB_IDENTITY"),("OBSERVER_STATE","PAPER_SAFETY")):
        if name in s:return label
    return "OTHER_SELECT"
def err(e,label,op):
    name=getattr(e,"sqlite_errorname",None)
    code=getattr(e,"sqlite_errorcode",None)
    errors.append({"stage":label,"operation":op,"type":type(e).__name__,
                   "sqlite_errorname":name if isinstance(name,str) and re.fullmatch(r"SQLITE_[A-Z0-9_]{1,50}",name) else None,
                   "sqlite_errorcode":code if type(code) is int else None})
def measured(label,op,fn):
    key=label+":"+op;start=time.monotonic()
    try:return fn()
    except sqlite3.Error as e:
        err(e,label,op);raise
    finally:
        stats[key]["calls"]+=1
        stats[key]["ms"]+=round((time.monotonic()-start)*1000,3)
class ProbeCursor(sqlite3.Cursor):
    label="UNSET"
    def execute(self,sql,parameters=()):
        raw=" ".join(sql.upper().split())
        assert raw.startswith(("SELECT ","PRAGMA ","BEGIN")) and not raw.startswith("BEGIN IMMEDIATE")
        self.label=stage(sql)
        parent=super().execute
        return measured(self.label,"execute",lambda:parent(sql,parameters))
    def fetchone(self):
        return measured(self.label,"fetchone",super().fetchone)
    def fetchall(self):
        return measured(self.label,"fetchall",super().fetchall)
    def __next__(self):
        return measured(self.label,"iterate",super().__next__)
class ProbeConnection(sqlite3.Connection):
    def cursor(self,*a,**kw):
        assert not a and not kw
        return super().cursor(factory=ProbeCursor)
    def execute(self,sql,parameters=()):
        return self.cursor().execute(sql,parameters)
def connect(database,*a,**kw):
    assert kw.get("uri") is True and str(database).endswith("?mode=ro") and not a
    kw["factory"]=ProbeConnection
    conn=measured("SQLITE_CONNECT","connect",lambda:original_connect(database,*a,**kw))
    sqlite3.Connection.execute(conn,"PRAGMA query_only=ON")
    assert sqlite3.Connection.execute(conn,"PRAGMA query_only").fetchone()==(1,)
    return conn
result={"status":"NO_VERIFICADO","read_only":True,"query_only":True,
        "scope":"READ_ONLY_GATE_FRESH_OBSERVATION_NOT_RW_LOCK_CAUSE","old":OLD,"successor":SUCCESSOR,
        "roles":roles,"real_orders_sent":0,"host_mutations":0,"provider_requests":0}
transfer=NativeFundTransfer(user,state,SUCCESSOR)
counts={};receipt={};start=time.monotonic()
try:
    sqlite3.connect=connect
    with paper_exit_handoff(path,state["database"],allow_native_fund_handoff=True,
                            carried_by_state=counts,read_only=True,predecessor=transfer,
                            transfer_receipt=receipt) as funds:
        result.update(status="OBSERVED",gate="PASS",pending_funds=funds,fund_states=counts,
                      native_events=receipt.get("native_events"),
                      native_ledger_sha256=receipt.get("native_ledger_sha256"))
except Hold as e:
    msg=str(e)
    result.update(status="OBSERVED",gate=msg if re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",msg) else "HOLD")
    if isinstance(e.__cause__,sqlite3.Error) and not errors:err(e.__cause__,"UNCLASSIFIED","cause")
except sqlite3.Error as e:
    err(e,"UNCLASSIFIED","cause")
finally:
    sqlite3.connect=original_connect
    result.update(gate_elapsed_ms=round((time.monotonic()-start)*1000,3),sql_timings=dict(stats),
                  sqlite_errors=errors[:20])
# Fresh explicit counts; no ledger values and no raw native payload.
with original_connect(path.as_uri()+"?mode=ro",uri=True,timeout=3) as db:
    db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
    db.set_progress_handler(lambda:int(time.monotonic()>limit),1000);limit=time.monotonic()+3
    assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchall()==[("PRODUCTION_PAPER",0)]
    result["exposure"]={name:db.execute("SELECT COUNT(*) FROM "+table+" WHERE status=?",(status,)).fetchone()[0]
        for name,table,status in (("spot","paper_positions","OPEN"),("caucion","paper_cauciones","OPEN"),("future","paper_future_positions","ACTIVE"))}
    result["fund_states_fresh"]=dict(db.execute("SELECT state,COUNT(*) FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED' GROUP BY state"))
    result["journal_mode"]=db.execute("PRAGMA journal_mode").fetchone()[0]
    assert db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()==(1,)
with scheduler_lock(user):
    after,_=read_release_state(user)
    assert after==state and bound(after) and database_snapshot(path)==state["database"]
result["at_utc"]=datetime.now(timezone.utc).isoformat()
print(json.dumps(result,sort_keys=True,allow_nan=False))
'''

def main():
    import os,sys
    p=argparse.ArgumentParser()
    p.add_argument("--receipt",type=Path,required=True)
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    r=json.loads(a.receipt.read_bytes())
    assert all(r[k]==v for k,v in OLD.items())
    assert r["health"]["orders_guard"]=="BLOCKED" and r["real_orders_sent"]==0
    assert r["operating_mode"]=="PRODUCTION_PAPER" and r["execution_mode"]=="SIMULATION" and r["shadow_isolated"] is True
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection,ssh_run
    src="OLD="+repr(OLD)+"\nSUCCESSOR="+repr(SUCCESSOR)+"\n"+HOST
    evidence={"status":"NO_VERIFICADO"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            r=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=src.encode(),timeout=40)
        if r.returncode==0 and len(r.stdout)<=100000:
            evidence=json.loads(r.stdout)
    except (ValueError,OSError):pass
    a.out.write_text(json.dumps(evidence,sort_keys=True,allow_nan=False)+"\n")
    print("EXACT_FCI_GATE_READ_ONLY",evidence.get("status"),evidence.get("gate"),
          "sqlite_error_codes",[e.get("sqlite_errorname") for e in evidence.get("sqlite_errors",[])],
          "elapsed_ms",evidence.get("gate_elapsed_ms"))
    return 0 if evidence.get("status")=="OBSERVED" else 1

if __name__=="__main__":
    raise SystemExit(main())

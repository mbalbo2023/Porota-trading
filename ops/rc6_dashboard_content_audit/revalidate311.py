"""One-shot exact installed release gate via canonical scheduler; no bypass."""
import json,os,sys
from pathlib import Path
from scripts.porota_actions_host import connection,ssh_run,scheduler_postflight,validate_runtime_receipt
r=json.loads(Path(sys.argv[1]).read_bytes())
intent=json.loads(Path(sys.argv[2]).read_bytes())
assert intent["intent_status"]=="PAPER_REARM_AUTHORIZED" and intent["persisted_run_id"]==50873324211 and intent["source_sha"]==r["source_sha"] and intent["source_tree"]==r["source_tree"]
validate_runtime_receipt(r,r,0)
expected={k:r[k] for k in ("source_sha","source_tree","image_id","deployment_sha","attempt")}
observer=r'''
import os,sqlite3,json
from cg_paper_workspace import database_path
from rc6_paper_admission_gate import paper_admission_check
assert os.environ["EXECUTION_MODE"]=="SIMULATION" and os.environ["REAL_ORDER_CAPABILITY"]=="BLOCKED"
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
 db.execute("PRAGMA query_only=ON")
 assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
 a=paper_admission_check()
 print(json.dumps({"allowed":a.allowed,"reason":a.reason,"t10_state":a.t10_state,"real_orders_sent":0}))
'''
def observe(ssh):
 host=r'''
import json,os,pwd,sys
from pathlib import Path
e=json.loads(sys.argv[1])
u=pwd.getpwuid(os.getuid());assert u.pw_name=="porotaadmin" and os.getuid()==os.geteuid()
source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/e["source_sha"]/"source"
assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import Identity
from scripts.porota_rootless_jobs import scheduler_lock,verified_host
i=Identity.current()
with scheduler_lock(i):
 m,s,_=verified_host(Path("/opt/porota-trading"),i)
 assert all(s[k]==v for k,v in e.items())
 assert (s["operating_mode"],s["execution_mode"],s["shadow_isolated"],s["real_orders_sent"],s["health"]["orders_guard"])==("PRODUCTION_PAPER","SIMULATION",True,0,"BLOCKED")
 for role in ("observer","dashboard","shadow"):
  c=m.check_role(s,role);assert c["State"]["Running"] and c["Image"]==e["image_id"]
 result=m.docker.command_result("container","exec",s["roles"]["observer"],"python","-B","-c",sys.argv[2],timeout=12)
 assert result.returncode==0
 print(result.stdout)
'''
 p=ssh_run(ssh,["/usr/bin/python3","-I","-B","-c",host,json.dumps(expected),observer],timeout=35)
 assert p.returncode==0 and len(p.stdout)<4096
 return json.loads(p.stdout)
out={"coordinates":expected,"intent_run":50873324211,"status":"NO_VERIFICADO"}
try:
 with connection(os.environ) as (ssh,_,_):
  before=observe(ssh);out["before"]=before
  assert before["real_orders_sent"]==0
  if not before["allowed"] and before["reason"]=="PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID" and before["t10_state"]=="T10_OTHER_RELEASE":
   out["canonical_probe"]=scheduler_postflight(ssh,r,"paper_opening","PAPER_RELEASE_REVALIDATION")
  else:out["canonical_probe"]={"state":"SKIPPED","reason":"CURRENT_GATE_DOES_NOT_REQUIRE_THIS_OPERATION"}
  out["after"]=observe(ssh)
  assert out["after"]["real_orders_sent"]==0
  out["status"]="OBSERVED"
except Exception as ex:out["error"]=type(ex).__name__
Path(sys.argv[3]).write_text(json.dumps(out,sort_keys=True)+"\n")
print("GATE_REVALIDATION",out["status"])
sys.exit(out["status"]!="OBSERVED")

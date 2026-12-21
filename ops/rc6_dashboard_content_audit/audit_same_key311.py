"""Exact installed dashboard decision rows vs SQLite by same key, no writes."""
import json,os,sys,time,traceback
from pathlib import Path
from datetime import datetime,timezone
from scripts import rc6_dashboard_playwright_postdeploy as release
from scripts.porota_actions_host import connection,ssh_run
import read_dashboard as ui
from semantic_compare import row_expectations,ledger_row_witness,table_detail_expectations,interpret,detail_title_and_table_coverage
from same_row_decisions import visible_keys
from reason_version_witness import extend_visible_clock_mapping, observed_reason_versions, summarize_versions
HOST=r'''
import json,sys,os,pwd,subprocess
from pathlib import Path
u=pwd.getpwuid(os.getuid());assert u.pw_name=="porotaadmin" and os.getuid()==os.geteuid()>0
source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/EXPECTED["source_sha"]/"source"
assert source.is_dir() and not any(p.is_symlink() for p in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import Identity,DB_RELATIVE,database_snapshot
from scripts.porota_rootless_jobs import scheduler_lock,verified_host
i=Identity.current();root=Path("/opt/porota-trading")
with scheduler_lock(i):
 m,s,_=verified_host(root,i)
 assert all(s[k]==v for k,v in EXPECTED.items())
 assert (s["operating_mode"],s["execution_mode"],s["shadow_isolated"],s["real_orders_sent"],s["health"]["orders_guard"])==("PRODUCTION_PAPER","SIMULATION",True,0,"BLOCKED")
 assert database_snapshot(root/DB_RELATIVE)==s["database"]
 cmd=("/usr/bin/docker","--host",f"unix://{i.socket}","container","exec","-i",s["roles"]["observer"],"python","-B","-")
 p=subprocess.run(cmd,input=OBSERVER.encode(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=False,timeout=12,env=i.environment(),cwd="/")
 assert p.returncode==0 and len(p.stdout)<16384
 print(p.stdout.decode())
'''
OBSERVER_TAIL=r'''
import sqlite3,os,json,time
from cg_paper_workspace import database_path
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==(SOURCE,TREE)
os.nice(8)
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
 db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
 assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
 deadline=time.monotonic()+3
 db.set_progress_handler(lambda:int(time.monotonic()>deadline),3000)
 facts=same_rows(db,KEYS,datetime.now(timezone.utc))
 # Compare raw reason on the host; the Actions runner gets only ordinal
 # statuses, not raw reason, gate IDs/clocks or reason digests.
 for fact in facts: fact["reason"]=None
 versions=same_key_reason_versions(db,KEYS,OBSERVED)
 print(json.dumps({"facts":facts,"versions":versions,"real_orders_sent":0,"query_only":True}))
'''
def facts(runtime,keys,observed):
 expected={k:runtime[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt","roles")}
 source=Path(__file__).with_name("same_row_decisions.py").read_text()
 source+="\n"+Path(__file__).with_name("reason_version_witness.py").read_text()
 observer=source+"\nOBSERVED="+repr(observed)+"\nKEYS="+repr(keys)+"\nSOURCE="+repr(expected["source_sha"])+"\nTREE="+repr(expected["source_tree"])+"\n"+OBSERVER_TAIL
 script="EXPECTED="+repr(expected)+"\nOBSERVER="+repr(observer)+"\n"+HOST
 with connection(os.environ) as (ssh,_,_):
  p=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=script.encode(),timeout=25)
 assert p.returncode==0 and len(p.stdout)<16384
 d=json.loads(p.stdout)
 assert d["real_orders_sent"]==0 and d["query_only"] is True and len(d["facts"])==len(keys)
 return d["facts"],summarize_versions(d["versions"],len(keys))
def utc():return datetime.now(timezone.utc).isoformat()
runtime=release.decode_receipt(Path(sys.argv[1]).read_bytes())
coords=release.coordinates(runtime);release.validate_runtime_receipt(runtime,coords,0)
out={"state":"NO_VERIFICADO","started":utc(),"source_sha":runtime["source_sha"],"device":{},"real_orders_sent":0}
try:
 ui.TEXT=extend_visible_clock_mapping(ui.TEXT)
 with release.dashboard_tunnel(coords,os.environ) as base,ui.sync_playwright() as api:
  with api.chromium.launch(channel="chrome") as browser:
   ctx=browser.new_context(service_workers="block",accept_downloads=False)
   ctx.route("**/*",lambda r:r.continue_() if r.request.method=="GET" and r.request.url.startswith(base+"/") else r.abort())
   page=ctx.new_page();page.set_default_timeout(4500)
   for device,w,h in (("desktop",1440,900),("tablet",800,1100)):
    page.set_viewport_size({"width":w,"height":h})
    page.goto(base+"/en-vivo/decisiones",wait_until="domcontentloaded",timeout=8500)
    root=page.locator("#terminal-content");header=page.locator("#terminal-header")
    rows=row_expectations(root);item=ui.contents(page,root,time.monotonic()+35,table_reader=table_detail_expectations)
    keys=visible_keys(item,rows)
    observed=observed_reason_versions(item,rows)
    sql_facts,version_proof=facts(runtime,keys,observed)
    snap={"decision_rows":sql_facts}
    proof=ledger_row_witness(item,rows,snap,"/en-vivo/decisiones")
    immutable={k:v for k,v in proof["checks"].items() if not k.endswith("_reason")}
    # Legacy comparator deliberately received no reason hashes. Its scope
    # gap count is replaced by the exact version witness, not silently accepted.
    proof.pop("reason_scope_gaps",None)
    ui_result=interpret(item,rows,header.evaluate(ui.TEXT))
    table=detail_title_and_table_coverage(item["table_contract"],item)
    out["device"][device]={"proof":proof,"immutable_matched":all(immutable.values()),"reason_version_proof":version_proof,"ui_verified":ui_result["verified"],"table":{k:v for k,v in table.items() if k!="per_table"}}
 if all(d["immutable_matched"] and d["ui_verified"] and d["table"]["matched"] for d in out["device"].values()) and len(out["device"])==2:
  if all(d["reason_version_proof"]["complete"] for d in out["device"].values()):
   out["state"]="SAME_KEYS_EXACT_REASONS_VALIDADO_RUNTIME"
  elif any(d["reason_version_proof"]["exact_mismatch"] for d in out["device"].values()):
   out["state"]="EXACT_REASON_MISMATCH"
  else:
   out["state"]="IMMUTABLE_FIELDS_VALIDADO_RUNTIME_REASON_VERSION_GAPS"
except Exception as exc:
 out.update(error=type(exc).__name__,line=traceback.extract_tb(exc.__traceback__)[-1].lineno)
out["finished"]=utc()
Path(sys.argv[2]).write_text(json.dumps(out,sort_keys=True)+"\n")
print("SAME_KEYS",out["state"]);sys.exit(out["state"]!="SAME_KEYS_EXACT_REASONS_VALIDADO_RUNTIME")

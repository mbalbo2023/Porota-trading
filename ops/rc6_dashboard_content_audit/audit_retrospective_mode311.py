"""Actions-only READ_ONLY wrapper for exact #311 historical mode witness.

CLI: python audit_retrospective_mode311.py BASELINE_311.zip CURRENT_RUNTIME.json OUTPUT.json
The verified host receives private historical identifiers only through stdin.
No IDs, receipt payloads, gateway credentials, raw exception text or command
stdin are emitted to stdout/artifacts. No host filesystem or DB write.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from datetime import datetime,timezone
import zipfile

from retrospective_mode_witness import load_targets,ZIP_SHA,RELEASE,REPORT_PATH

WITNESS_SHA="9a70747fbb074602fc6b1a3e7649cbd3f5a97609c75f0b96d4d1a83355da9f22"
BASELINE_ARTIFACT=17467808693
MAX_RECEIPT=2*1024*1024
EXPECTED_FIELDS=("deployment_sha","source_sha","source_tree","image_id","attempt","roles")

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
 before=database_snapshot(root/DB_RELATIVE)
 assert before==s["database"] and before["dataset_sha256"]==BASELINE_DATASET_SHA
 cmd=("/usr/bin/docker","--host",f"unix://{i.socket}","container","exec","-i",s["roles"]["observer"],"python","-B","-")
 p=subprocess.run(cmd,input=OBSERVER.encode("utf-8"),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=False,timeout=12,env=i.environment(),cwd="/")
 assert p.returncode==0 and 0<len(p.stdout)<16384
 # Revalidate safety and physical dataset identity after the bounded read.
 assert database_snapshot(root/DB_RELATIVE)==before
 print(p.stdout.decode("utf-8"))
'''
OBSERVER_TAIL=r'''
import sqlite3,os,json,time,hashlib
from cg_paper_workspace import database_path
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==(SOURCE,TREE)
assert hashlib.sha256(WITNESS_SOURCE.encode("utf-8")).hexdigest()==WITNESS_SHA
namespace={"__name__":"retrospective_mode_witness"}
exec(compile(WITNESS_SOURCE,"<retrospective_mode_witness>","exec"),namespace)
os.nice(8)
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
 db.execute("PRAGMA query_only=ON");db.execute("BEGIN")
 deadline=time.monotonic()+3
 db.set_progress_handler(lambda:int(time.monotonic()>deadline),3000)
 identity=db.execute("SELECT dataset_id FROM paper_workspace WHERE id=1").fetchall()
 assert len(identity)==1 and isinstance(identity[0][0],str)
 assert hashlib.sha256(identity[0][0].encode("utf-8")).hexdigest()==BASELINE_DATASET_SHA
 result=namespace["read_modes"](db,TARGETS)
 assert time.monotonic()<=deadline and db.total_changes==0
 print(json.dumps(result,sort_keys=True,separators=(",",":")))
'''
MODES={"SHADOW","BINDING","NO_VERIFICADO"}
CLASSES={"POSITION_NOT_MATCHED","RECEIPT_CONFLICT","SHADOW_FAILURE_OBSERVATIONAL",
         "BINDING_FAILURE_ADMITTED_REVIEW","SHADOW_FAILURE_GATE_ONLY","BINDING_FAILURE_GATE_ONLY_REVIEW",
         "MODE_NO_VERIFICADO"}
SOURCES={"ATOMIC_AND_EXACT_GATE","ATOMIC_ONLY","EXACT_RETAINED_GATE_ONLY"}
GATES={"GATE_MISSING_OR_LINK_CHANGED","GATE_VERSION_DRIFT","GATE_IDENTITY_CONFLICT",
       "GATE_OUTCOME_NOT_MATCHED","GATE_MODE_MATCHED","GATE_MODE_MISSING"}
ATOMIC={"ATOMIC_RECEIPT_UNAVAILABLE","ATOMIC_DIGEST_MISMATCH","ATOMIC_IDENTITY_CONFLICT",
        "ATOMIC_MODE_MISSING","ATOMIC_OUTCOME_CONFLICT","ATOMIC_MODE_MATCHED"}
FAMILIES={f"{f}:{m}" for f in ("ACCIONES","CEDEARS") for m in MODES}

def _require(ok):
    if not ok:
        raise ValueError("AGGREGATE_CONTRACT")

def _counts(value,allowed):
    _require(type(value) is dict and set(value)<=allowed
             and all(type(n) is int and 1<=n<=9 for n in value.values()))
    return sum(value.values())

def validate_aggregate(data):
    """Reject all unadvertised output, ensuring no raw ID can enter a report."""
    fields={"scope_count","mode_counts","classifications","mode_evidence_counts","gate_version_counts",
            "atomic_receipt_counts","family_mode_counts","real_orders_sent","query_only"}
    _require(type(data) is dict and set(data)==fields)
    _require(type(data["scope_count"]) is int and data["scope_count"]==9
             and type(data["real_orders_sent"]) is int and data["real_orders_sent"]==0
             and data["query_only"] is True)
    _require(_counts(data["mode_counts"],MODES)==9)
    _require(_counts(data["classifications"],CLASSES)==9)
    _require(_counts(data["family_mode_counts"],FAMILIES)==9)
    modes=data["mode_counts"]; classes=data["classifications"]; fam=data["family_mode_counts"]
    known=9-modes.get("NO_VERIFICADO",0)
    _require(_counts(data["mode_evidence_counts"],SOURCES)==known)
    checked=9-classes.get("POSITION_NOT_MATCHED",0)
    _require(_counts(data["gate_version_counts"],GATES)==checked
             and _counts(data["atomic_receipt_counts"],ATOMIC)==checked)
    for family,n in (("ACCIONES",5),("CEDEARS",4)):
        _require(sum(fam.get(f"{family}:{m}",0) for m in MODES)==n)
    for mode in MODES:
        _require(sum(fam.get(f"{f}:{mode}",0) for f in ("ACCIONES","CEDEARS"))==modes.get(mode,0))
    _require(modes.get("SHADOW",0)==classes.get("SHADOW_FAILURE_OBSERVATIONAL",0)+classes.get("SHADOW_FAILURE_GATE_ONLY",0))
    _require(modes.get("BINDING",0)==classes.get("BINDING_FAILURE_ADMITTED_REVIEW",0)+classes.get("BINDING_FAILURE_GATE_ONLY_REVIEW",0))
    return data

def outcome(data):
    if data["classifications"].get("RECEIPT_CONFLICT",0):
        return "RECEIPT_CONFLICT_REQUIERE_REVISION",2
    if data["mode_counts"].get("BINDING",0):
        return "BINDING_FAILURE_REQUIERE_REVISION",2
    if data["mode_counts"].get("NO_VERIFICADO",0):
        return "PARCIAL_NO_VERIFICADO",1
    return "MODE_VALIDADO_RUNTIME_SHADOW",0

def _runtime_helpers():
    from scripts import rc6_dashboard_playwright_postdeploy as release
    return release

def baseline_context(zip_path,current_runtime,release=None):
    """Verify exact archived report and compare native dataset identity to current receipt."""
    release=release or _runtime_helpers()
    targets=load_targets(zip_path)
    with zipfile.ZipFile(zip_path) as z:
        for name in ("runtime.json",REPORT_PATH):
            _require(z.getinfo(name).file_size<=MAX_RECEIPT)
        baseline=release.decode_receipt(z.read("runtime.json"))
        report=json.loads(z.read(REPORT_PATH))
    _require(hashlib.sha256(Path(zip_path).read_bytes()).hexdigest()==ZIP_SHA)
    release.validate_runtime_receipt(baseline,release.coordinates(baseline),0)
    release.validate_runtime_receipt(current_runtime,release.coordinates(current_runtime),0)
    _require(baseline["source_sha"]==RELEASE)
    private_id=report["dataset_id"]
    _require(isinstance(private_id,str) and bool(private_id))
    dataset_sha=hashlib.sha256(private_id.encode("utf-8")).hexdigest()
    _require(dataset_sha==baseline["database"]["dataset_sha256"]==current_runtime["database"]["dataset_sha256"])
    return targets,dataset_sha

def build_host_script(runtime,targets,dataset_sha,witness_source):
    _require(len(targets)==9 and re.fullmatch(r"[0-9a-f]{64}",dataset_sha))
    _require(hashlib.sha256(witness_source.encode("utf-8")).hexdigest()==WITNESS_SHA)
    expected={k:runtime[k] for k in EXPECTED_FIELDS}
    observer="\n".join(f"{name}={value!r}" for name,value in (
        ("WITNESS_SOURCE",witness_source),("WITNESS_SHA",WITNESS_SHA),("TARGETS",targets),
        ("SOURCE",runtime["source_sha"]),("TREE",runtime["source_tree"]),("BASELINE_DATASET_SHA",dataset_sha)
    ))+"\n"+OBSERVER_TAIL
    script="EXPECTED="+repr(expected)+"\nBASELINE_DATASET_SHA="+repr(dataset_sha)+"\nOBSERVER="+repr(observer)+"\n"+HOST
    # All sensitive source rows remain in process memory and stdin only.
    compile(observer,"<observer>","exec");compile(script,"<host>","exec")
    return script

def remote_read(runtime,targets,dataset_sha):
    from scripts.porota_actions_host import connection,ssh_run
    source=Path(__file__).with_name("retrospective_mode_witness.py").read_text(encoding="utf-8")
    script=build_host_script(runtime,targets,dataset_sha,source)
    with connection(os.environ) as (ssh,_,_):
        p=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=script.encode("utf-8"),timeout=30)
    _require(p.returncode==0 and 0<len(p.stdout)<16384)
    # Never include stderr or even a fragment of invalid stdout in output.
    return validate_aggregate(json.loads(p.stdout))

def utc():
    return datetime.now(timezone.utc).isoformat()

def main(argv):
    if len(argv)!=4:
        print("Usage: audit_retrospective_mode311.py BASELINE_311.zip CURRENT_RUNTIME.json OUTPUT.json")
        return 2
    out={"state":"NO_VERIFICADO","baseline_artifact":BASELINE_ARTIFACT,
         "baseline_artifact_sha256":ZIP_SHA,"baseline_source_sha":RELEASE,
         "started":utc(),"real_orders_sent":None}
    phase="RECEIPT_VALIDATION";rc=1
    try:
        path=Path(argv[2]);_require(path.stat().st_size<=MAX_RECEIPT)
        raw=path.read_bytes(); release=_runtime_helpers(); runtime=release.decode_receipt(raw)
        targets,dataset_sha=baseline_context(argv[1],runtime,release)
        out.update(runtime_receipt_sha256=hashlib.sha256(raw).hexdigest(),
                   current_source_sha=runtime["source_sha"],current_source_tree=runtime["source_tree"],
                   current_deployment_sha=runtime["deployment_sha"],same_native_dataset_receipt=True)
        phase="READONLY_HOST_EVIDENCE"
        data=remote_read(runtime,targets,dataset_sha)
        out["aggregate"]=data
        out["real_orders_sent"]=data["real_orders_sent"]
        out["same_native_dataset"]=True
        out["state"],rc=outcome(data)
    except Exception:
        # Exception strings, traceback, input payload or stderr may contain
        # private identities. Only fixed allowed stage enum escapes.
        out["blocked_stage"]=phase
    out["finished"]=utc()
    Path(argv[3]).write_text(json.dumps(out,sort_keys=True,separators=(",",":"))+"\n",encoding="utf-8")
    print("RETROSPECTIVE_MODE311",out["state"])
    return rc
if __name__=="__main__":
    sys.exit(main(sys.argv))

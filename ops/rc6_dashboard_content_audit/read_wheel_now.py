"""Resume the incomplete postflight on the unchanged, physically verified #299.
Never edit the original receipt or replay deployment. Use only the installed
producers, scheduler, authenticated browser and integral gate of this release.
"""
import hashlib
import json
import os
from pathlib import Path
import sys

from scripts.porota_actions_host import (connection, ssh_run, decode_receipt,
    validate_runtime_receipt, release_evidence_postflight, scheduler_postflight,
    require, _complete_sqlite_inventory)
from scripts.porota_rootless_host import download_evidence
from scripts.porota_rootless_jobs import release_evidence_valid

ATTEMPT="49637744749-1"
SOURCE="e70120139b224f3ce7bbadbd5c252f5414645e50"
TREE="f0ef02737a2aa5f11f2fce6b668cb25d7df2f421"
PRODUCT="31e95cad656c3be87bf43e7d467a70a84284e20b"
IMAGE="sha256:cf4b6fb557acede4a5e2f17585913515071b06481dce76989063359022776749"
RCPT="92d4eecb75793abd6d45701e4aadfbd5b4baff0a10c06e3531c6354cb5120887"
MANIFEST="6107b583c96ecc8cb912b8bf55d1da705f03e399591fba7f52e53f590c98e14f"
DIGEST="sha256:ae161b0d762f032d7957cccd757cfa28984a13bdb4d7275f2ae5cf37042ae2cb"
PREFIX="a0c209a5be3c42312c6463b7f09087605aa9bb0c5102707456a8587bba0a9ce4"
COORD=(ATTEMPT,SOURCE,TREE,PRODUCT,IMAGE)
KEYS=("attempt","source_sha","source_tree","deployment_sha","image_id")

CENSUS=r'''import json,sqlite3,os
from contextlib import closing
from rc6_scalping_retrospective import DB_NAME,artifact_root,checked_path,database_path
path=checked_path(artifact_root(database_path())/"reports"/DB_NAME)
assert path.is_file() and os.getenv("POROTA_BUILD_SHA")=="e70120139b224f3ce7bbadbd5c252f5414645e50"
with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.3)) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    db.row_factory=sqlite3.Row
    rows=db.execute("""SELECT r.id,r.cutoff,r.stage,r.candidate_scanned,r.candidate_expected,
        r.cycle_scanned,r.cycle_expected,p.working_state,p.prepared_at,p.published_at,
        p.published_sha256 IS NOT NULL AS published,p.prepared_sha256=p.published_sha256 AS confirmed
        FROM scalping_audit_runs r LEFT JOIN scalping_audit_publications p ON r.id=p.run_id
        ORDER BY r.id DESC LIMIT 3""").fetchall()
    print(json.dumps([dict(r) for r in rows]))
'''
HOST=r'''import sys,pwd,os,hashlib,json
from pathlib import Path
identity=pwd.getpwuid(os.getuid())
assert identity.pw_name=="porotaadmin" and os.geteuid()==os.getuid()
src=Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
assert src.is_dir() and not any(x.is_symlink() for x in [src,*src.parents])
sys.path.insert(0,str(src))
from scripts.porota_rootless_host import Identity,DB_RELATIVE,database_snapshot
from scripts.porota_rootless_jobs import verified_host,scheduler_lock
root=Path("/opt/porota-trading")
user=Identity.current()
with scheduler_lock(user):
    m,cur,rel=verified_host(root,user)
    assert [cur[k] for k in KEYS]==COORD
    assert cur["release_manifest_sha256"]==MANIFEST and database_snapshot(root/DB_RELATIVE)==cur["database"]
    assert cur["real_orders_sent"]==0 and cur["health"]["orders_guard"]=="BLOCKED"
    assert cur["operating_mode"]=="PRODUCTION_PAPER" and cur["execution_mode"]=="SIMULATION"
    assert cur["shadow_isolated"] and cur["market_provider"]=="IOL_REST"
    for role in ("observer","shadow","dashboard"):
        c=m.check_role(cur,role)
        assert c["State"]["Running"] and c["Image"]==cur["image_id"]
proc=m.docker.command_result("container","exec",cur["roles"]["observer"],"python","-B","-c",CENSUS,timeout=30)
assert proc.returncode==0
print(json.dumps(dict(current=cur,release=rel,census=json.loads(proc.stdout)),allow_nan=False))
'''

def original(location):
    blob=(location/'runtime.json').read_bytes()
    require(hashlib.sha256(blob).hexdigest()==RCPT,"ORIGINAL_RECEIPT_CHANGED")
    r=decode_receipt(blob)
    require(tuple(r[k] for k in KEYS)==COORD and r["state"]=="BLOQUEADO"
          and r["transport_failure"]=="RELEASE_EVIDENCE_REFRESH_INCOMPLETE"
          and r["release_evidence"]["learning_failure"]["components"]["scalping"]["reason"]=="SCALPING_RETROSPECTIVE_TIME_BUDGET"
          and r["transfer_cleanup"]=="COMPLETE","UNEXPECTED_FAILURE")
    require(r["deployment_phases"]["initial_health"]["state"]=="VALIDADO_RUNTIME"
            and r["deployment_phases"]["physical_installation"]["state"]=="DESPLEGADO"
            and r["deployment_phases"]["integral_audit"]["state"]=="BLOQUEADO","UNEXPECTED_PHASES")
    require(r["paper_exit_continuity"]["native_ledger_sha256"]==PREFIX
           and r["paper_exit_continuity"]["native_prefixes_verified_after_start"] is True,"FUND_PREFIX_MISMATCH")
    require(_complete_sqlite_inventory(r["installed_inventory"])
            and r["synthetic_replay"]["status"]=="PASS" and r["iol_rest"]["state"]=="EFFECTIVE","PREVIOUS_PROOF_INCOMPLETE")
    data=(location/"download.json").read_bytes()
    info=json.loads(data)
    require(info["artifact_id"]==16924198889 and info["artifact_digest"]==DIGEST
        and info["run_id"]==49633660892 and info["run_attempt"]==1,"ARTIFACT_MISMATCH")
    return r,data

def read_current(ssh,failed,dl):
    data="".join(k+"="+repr(v)+"\n" for k,v in dict(SOURCE=SOURCE,KEYS=KEYS,COORD=list(COORD),
                                                         MANIFEST=MANIFEST,CENSUS=CENSUS).items())+HOST
    proc=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=data.encode(),timeout=100)
    require(proc.returncode==0,"INSTALLED_STATE_UNAVAILABLE")
    observation=decode_receipt(proc.stdout)
    current=observation["current"]
    release=observation["release"]
    validate_runtime_receipt(current,release,proc.returncode,download=download_evidence(dl,release))
    for k in (*KEYS,"roles","database","daemon_id","cleanup","release_manifest_sha256","paper_exit_continuity",
              "real_orders_sent","health","market_provider","shadow_isolated","operating_mode","execution_mode"):
        require(current[k]==failed[k],"DIFFERENT_INSTALLATION")
    for key in ("physical_installation","initial_health"):
        require(current["deployment_phases"][key]==failed["deployment_phases"][key],"DIFFERENT_PHYSICAL_RECEIPT")
    return current,release,observation["census"]

def resume(location,output):
    original_receipt,download=original(location)
    with connection(os.environ) as (ssh,_,_target):
        first,release,before=read_current(ssh,original_receipt,download)
        (output/"before.json").write_text(json.dumps(before))
        evidence=release_evidence_postflight(ssh,release)
        (output/"refresh.json").write_text(json.dumps(evidence,allow_nan=False))
        final,release,after=read_current(ssh,original_receipt,download)
        (output/"after.json").write_text(json.dumps(after))
        require(first==final,"INSTALLED_STATE_CHANGED")
        require(evidence.get("state")=="OBSERVED" and evidence.get("result")=="REFRESHED"
            and evidence["attempt"]==ATTEMPT and release_evidence_valid(evidence,SOURCE),"REFRESH_UNVERIFIED")
        health=scheduler_postflight(ssh,release,"health","IOL_REST")
        (output/"health.json").write_text(json.dumps(health))
        require(health.get("state")=="OBSERVED","HEALTH_PROBE_UNVERIFIED")
    # A distinct recovery receipt. The initial failed Actions result remains immutable.
    result=dict(final)
    for key in ("installed_inventory","synthetic_replay","paper_opening","iol_rest","transfer_cleanup"):
        result[key]=original_receipt[key]
    result["iol_rest"]["health"]=health
    result["release_evidence"]=evidence
    result["recovery"]={"scope":"POSTFLIGHT_ONLY","original_attempt":ATTEMPT,"original_receipt_sha256":RCPT,
        "original_failure":original_receipt["transport_failure"],"current_receipt_unchanged":True,
        "reused_proofs":["installed_inventory","synthetic_replay","paper_opening","iol_rest_units"],
        "actions_run":os.environ["GITHUB_RUN_ID"]}
    (output/"download.json").write_bytes(download)
    (output/"runtime.json").write_text(json.dumps(result,sort_keys=True,allow_nan=False))
    print("Bound installed PAPER runtime, refreshed evidence and checked unchanged installation.")

if __name__=="__main__":
    resume(Path(sys.argv[1]),Path(sys.argv[2]))

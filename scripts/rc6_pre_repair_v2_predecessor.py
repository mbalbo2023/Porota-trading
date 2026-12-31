"""Pure consumed-HOLD validation. Never authorizes host access.
Requires authenticated full listing, exact original archive, and independent
authority in the future actor; this module only validates exact evidence.
"""
import hashlib
import io
import zipfile
from scripts import rc6_pre_repair_pause_zero_host as old
from scripts import rc6_pre_repair_pause_zero_host_v2 as host
from scripts import rc6_pre_repair_pause_zero_transport as prior

from scripts.rc6_ancestor_pre_repair_contract_v2 import (
    BASE_SOURCE as SOURCE, BASE_TREE as TREE, SPENT_RUN as RUN, SPENT_WORKFLOW_ID as WORKFLOW)
REPO=1338680554
NAME="RC6 #323 exact ancestor pre-repair PAUSE zero proof"
PATH=".github/workflows/rc6-ancestor-pre-repair-proof.yml"
ACTOR={"id":151845499,"login":"mbalbo2023"}
TIMES={"created_at":"2026-12-31T00:36:30Z","run_started_at":"2026-12-31T00:36:30Z",
       "updated_at":"2026-12-31T00:40:03Z"}
EXPECTED_JOBS=[{'completed_at': '2026-12-31T00:38:23Z',
  'conclusion': 'success',
  'head_branch': 'main',
  'head_sha': '5594a77609b3726b39d32860015e1c6079045927',
  'id': 163678794387,
  'name': 'Authenticate exact consumed ancestor metadata and original terminal bytes',
  'run_attempt': 1,
  'run_id': 52871788852,
  'started_at': '2026-12-31T00:36:34Z',
  'status': 'completed',
  'steps': [{'completed_at': '2026-12-31T00:38:20Z',
             'conclusion': 'success',
             'name': 'Authenticate original and one-shot lease',
             'number': 5,
             'started_at': '2026-12-31T00:37:57Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T00:38:20Z',
             'conclusion': 'skipped',
             'name': 'Preserve sanitized admission HOLD only',
             'number': 6,
             'started_at': '2026-12-31T00:38:20Z',
             'status': 'completed'}],
  'workflow_name': 'RC6 #323 exact ancestor pre-repair PAUSE zero proof'},
 {'completed_at': '2026-12-31T00:40:02Z',
  'conclusion': 'failure',
  'head_branch': 'main',
  'head_sha': '5594a77609b3726b39d32860015e1c6079045927',
  'id': 163679679994,
  'name': 'Fixed PAUSE and ledger zero proof, two cuts not lock bound',
  'run_attempt': 1,
  'run_id': 52871788852,
  'started_at': '2026-12-31T00:38:27Z',
  'status': 'completed',
  'steps': [{'completed_at': '2026-12-31T00:39:55Z',
             'conclusion': 'success',
             'name': 'Refresh original and lease',
             'number': 5,
             'started_at': '2026-12-31T00:39:34Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T00:39:58Z',
             'conclusion': 'failure',
             'name': 'Observe fixed PAUSE and ledger evidence without mutation',
             'number': 6,
             'started_at': '2026-12-31T00:39:55Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T00:40:00Z',
             'conclusion': 'success',
             'name': 'Preserve sanitized proof receipt only',
             'number': 7,
             'started_at': '2026-12-31T00:39:58Z',
             'status': 'completed'}],
  'workflow_name': 'RC6 #323 exact ancestor pre-repair PAUSE zero proof'}]
class Hold(ValueError):pass
def need(ok,reason):
    if not ok:raise Hold(reason)
def fields(row,wanted):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k]==v for k,v in wanted.items())
def run(r):
    need(fields(r,{"id":RUN,"workflow_id":WORKFLOW,"run_number":1,"run_attempt":1,"event":"workflow_dispatch",
         "status":"completed","conclusion":"failure","name":NAME,"path":PATH,"head_sha":SOURCE,"head_branch":"main",**TIMES}),"RUN")
    need(all(fields(r.get(k),ACTOR) for k in ("actor","triggering_actor")) and
         all(fields(r.get(k),{"id":REPO}) for k in ("repository","head_repository")),"ACTOR")
def listing(x):
    need(fields(x,{"total_count":1}) and type(x.get("workflow_runs")) is list and len(x["workflow_runs"])==1,"FULL_WORKFLOW_LIST_REQUIRED")
    run(x["workflow_runs"][0])
def jobs(x):
    need(fields(x,{"total_count":len(EXPECTED_JOBS)}) and type(x.get("jobs")) is list and
         len(x["jobs"])==len(EXPECTED_JOBS),"JOBS")
    rows=x["jobs"]
    need(all(type(r) is dict and type(r.get("id")) is int for r in rows) and
         {r["id"] for r in rows}=={r["id"] for r in EXPECTED_JOBS},"JOB_SET")
    by={r["id"]:r for r in rows}
    for expected in EXPECTED_JOBS:
        row=by[expected["id"]]
        need(fields(row,{k:v for k,v in expected.items() if k!="steps"}),"JOB")
        ss=row.get("steps")
        need(type(ss) is list and 0<len(ss)<=150 and all(type(t) is dict and type(t.get("number")) is int and
             t["number"]>0 for t in ss) and len({t["number"] for t in ss})==len(ss),"STEP_SET")
        for step in expected["steps"]:
            matches=[t for t in ss if t.get("number")==step["number"] or t.get("name")==step["name"]]
            need(len(matches)==1 and fields(matches[0],step),"STEP")
def artifact(x):
    need(fields(x,{"total_count":1}) and type(x.get("artifacts")) is list and len(x["artifacts"])==1,"ARTIFACT_COUNT")
    r=x["artifacts"][0]
    need(fields(r,{"id":host.FAILED_ARTIFACT,"name":f"rc6-ancestor-pre-repair-proof-{RUN}-1","size_in_bytes":636,
      "expired":False,"digest":"sha256:"+host.FAILED_ZIP_SHA,"created_at":"2026-12-31T00:40:00Z",
      "updated_at":"2026-12-31T00:40:00Z","expires_at":"2027-01-07T00:39:58Z"}),"ARTIFACT")
    need(fields(r.get("workflow_run"),{"id":RUN,"repository_id":REPO,"head_repository_id":REPO,"head_branch":"main","head_sha":SOURCE}),"ARTIFACT_LINK")
def archive(raw):
    # Exact prior ZIP bytes, whose envelope was already independently checked.
    need(type(raw) is bytes and len(raw)==636 and hashlib.sha256(raw).hexdigest()==host.FAILED_ZIP_SHA,"ARCHIVE")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            info=z.infolist()
            need(len(info)==1 and info[0].filename=="rc6-ancestor-pre-repair-proof.json" and
               info[0].file_size==726 and info[0].compress_type==zipfile.ZIP_DEFLATED and not info[0].flag_bits&1,"MEMBER")
            receipt=z.read(info[0])
        need(hashlib.sha256(receipt).hexdigest()==host.FAILED_RECEIPT_SHA,"RECEIPT")
        need(prior.decode_wire(receipt,2)==old.wire(stage="OBSERVATION"),"OLD_HOLD")
        return receipt
    except (ValueError,RuntimeError,OSError,zipfile.BadZipFile) as e:
        if isinstance(e,Hold):raise
        raise Hold("ZIP_UNVERIFIED") from None
def verify(*,commit,run_record,attempt,jobs_record,artifacts,raw,workflow_listing):
    need(fields(commit,{"sha":SOURCE}) and fields(commit.get("tree"),{"sha":TREE}),"TREE")
    run(run_record);run(attempt);jobs(jobs_record);artifact(artifacts);listing(workflow_listing)
    archive(raw)
    return {"state":"OFFLINE_EXACT_HOLD_NOT_AUTHORITY","repair_authority":False,"mutation_authority":False,
            "automatic_go":False,"real_orders_sent":None}

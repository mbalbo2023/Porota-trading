"""Exact consumed V2 HOLD evidence validator; never a run admission.

Available REST metadata may match, but missing authenticated complete workflow
listing is HOLD. Only source-pinned constant archive and actual first-run/
attempt/jobs/artifact provenance; this pure function cannot authenticate REST
origin or grant authority. New actor must fetch/reobserve its exact API routes.
"""
import hashlib
import io
import zipfile
from scripts import rc6_pre_repair_pause_zero_host_v2 as v2
from scripts import rc6_ancestor_pre_repair_contract_v2 as contract
REPO=1338680554
ACTOR={"id":151845499,"login":"mbalbo2023"}
RUN=52889646511
WORKFLOW=475147142
SOURCE="22937d5d15ad3b5c02784cc2e286f34785234cf1"
TREE="6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
ARTIFACT=18298078588
ZIP_SHA="3cceb6d94785a5defb6bb08297d1edf679715641ee3d9990fba3cbb1a407e2d5"
RECEIPT_SHA="0cb081e59e3a0df5a407b21410bee83adfc984bf0f00543e9f55e665574fabed"
MEMBER="rc6-ancestor-pre-repair-v2-proof.json"
SIZE=757
RECEIPT_SIZE=978
TIMES={"created_at":"2026-12-31T02:53:15Z","run_started_at":"2026-12-31T02:53:15Z","updated_at":"2026-12-31T02:56:34Z"}
EXPECTED_JOBS=[{'completed_at': '2026-12-31T02:54:39Z',
  'conclusion': 'success',
  'head_branch': 'main',
  'head_sha': '22937d5d15ad3b5c02784cc2e286f34785234cf1',
  'id': 163738270343,
  'name': 'Authenticate exact consumed V1 HOLD, ancestor metadata and original terminal bytes',
  'run_attempt': 1,
  'run_id': 52889646511,
  'started_at': '2026-12-31T02:53:18Z',
  'status': 'completed',
  'steps': [{'completed_at': '2026-12-31T02:53:20Z',
             'conclusion': 'success',
             'name': 'Set up job',
             'number': 1,
             'started_at': '2026-12-31T02:53:19Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:02Z',
             'conclusion': 'success',
             'name': 'Checkout exact protected diagnostic source',
             'number': 2,
             'started_at': '2026-12-31T02:53:20Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:02Z',
             'conclusion': 'success',
             'name': 'Select reviewed Python',
             'number': 3,
             'started_at': '2026-12-31T02:54:02Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:04Z',
             'conclusion': 'success',
             'name': 'Install exact control lock',
             'number': 4,
             'started_at': '2026-12-31T02:54:02Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:37Z',
             'conclusion': 'success',
             'name': 'Authenticate consumed V1 and original plus one-shot lease',
             'number': 5,
             'started_at': '2026-12-31T02:54:04Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:37Z',
             'conclusion': 'skipped',
             'name': 'Preserve sanitized admission HOLD only',
             'number': 6,
             'started_at': '2026-12-31T02:54:37Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:37Z',
             'conclusion': 'success',
             'name': 'Post Select reviewed Python',
             'number': 11,
             'started_at': '2026-12-31T02:54:37Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:37Z',
             'conclusion': 'success',
             'name': 'Post Checkout exact protected diagnostic source',
             'number': 12,
             'started_at': '2026-12-31T02:54:37Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:54:37Z',
             'conclusion': 'success',
             'name': 'Complete job',
             'number': 13,
             'started_at': '2026-12-31T02:54:37Z',
             'status': 'completed'}],
  'workflow_name': 'RC6 #323 exact ancestor pre-repair PAUSE zero proof V2'},
 {'completed_at': '2026-12-31T02:56:33Z',
  'conclusion': 'failure',
  'head_branch': 'main',
  'head_sha': '22937d5d15ad3b5c02784cc2e286f34785234cf1',
  'id': 163738821799,
  'name': 'Fixed PAUSE and ledger zero proof, two cuts not lock bound',
  'run_attempt': 1,
  'run_id': 52889646511,
  'started_at': '2026-12-31T02:54:43Z',
  'status': 'completed',
  'steps': [{'completed_at': '2026-12-31T02:54:46Z',
             'conclusion': 'success',
             'name': 'Set up job',
             'number': 1,
             'started_at': '2026-12-31T02:54:44Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:55:45Z',
             'conclusion': 'success',
             'name': 'Checkout exact protected diagnostic source',
             'number': 2,
             'started_at': '2026-12-31T02:54:46Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:55:45Z',
             'conclusion': 'success',
             'name': 'Select reviewed Python',
             'number': 3,
             'started_at': '2026-12-31T02:55:45Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:55:52Z',
             'conclusion': 'success',
             'name': 'Install exact control lock',
             'number': 4,
             'started_at': '2026-12-31T02:55:45Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:25Z',
             'conclusion': 'success',
             'name': 'Refresh consumed V1, original and lease',
             'number': 5,
             'started_at': '2026-12-31T02:55:52Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:29Z',
             'conclusion': 'failure',
             'name': 'Observe fixed PAUSE and ledger evidence without mutation',
             'number': 6,
             'started_at': '2026-12-31T02:56:25Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:30Z',
             'conclusion': 'success',
             'name': 'Preserve sanitized proof receipt only',
             'number': 7,
             'started_at': '2026-12-31T02:56:29Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:30Z',
             'conclusion': 'skipped',
             'name': 'Post Select reviewed Python',
             'number': 13,
             'started_at': '2026-12-31T02:56:30Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:30Z',
             'conclusion': 'success',
             'name': 'Post Checkout exact protected diagnostic source',
             'number': 14,
             'started_at': '2026-12-31T02:56:30Z',
             'status': 'completed'},
            {'completed_at': '2026-12-31T02:56:30Z',
             'conclusion': 'success',
             'name': 'Complete job',
             'number': 15,
             'started_at': '2026-12-31T02:56:30Z',
             'status': 'completed'}],
  'workflow_name': 'RC6 #323 exact ancestor pre-repair PAUSE zero proof V2'}]
class Hold(ValueError):pass
def need(ok,reason):
    if not ok:raise Hold("V3_PREDECESSOR_"+reason)
def fields(row,wanted):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k]==v for k,v in wanted.items())
def run(row):
    need(fields(row,{"id":RUN,"workflow_id":WORKFLOW,"run_number":1,"run_attempt":1,
         "event":"workflow_dispatch","status":"completed","conclusion":"failure","name":contract.NAME,
         "path":contract.WORKFLOW,"head_sha":SOURCE,"head_branch":"main",**TIMES}),"RUN")
    need(all(fields(row.get(k),ACTOR) for k in ("actor","triggering_actor")) and
         all(fields(row.get(k),{"id":REPO,"full_name":"mbalbo2023/Porota-trading"})
             for k in ("repository","head_repository")),"ACTOR_REPO")
def workflow(row):
    need(fields(row,{"id":WORKFLOW,"name":contract.NAME,"path":contract.WORKFLOW,"state":"active"}),"WORKFLOW")
def listing(value):
    need(fields(value,{"total_count":1}) and type(value.get("workflow_runs")) is list and
         len(value["workflow_runs"])==1,"FULL_WORKFLOW_LIST_REQUIRED")
    run(value["workflow_runs"][0])
def jobs(row):
    need(fields(row,{"total_count":2}) and type(row.get("jobs")) is list and len(row["jobs"])==2,"JOBS")
    need(all(type(j) is dict and type(j.get("id")) is int for j in row["jobs"]) and
         {j["id"] for j in row["jobs"]}=={e["id"] for e in EXPECTED_JOBS},"JOB_SET")
    actual={j["id"]:j for j in row["jobs"]}
    for expected in EXPECTED_JOBS:
        j=actual[expected["id"]]
        need(fields(j,{k:v for k,v in expected.items() if k!="steps"}),"JOB")
        steps=j.get("steps")
        need(type(steps) is list and len(steps)==len(expected["steps"]) and
             all(type(t) is dict and type(t.get("number")) is int for t in steps) and
             len({t["number"] for t in steps})==len(steps),"STEP_SET")
        by={t["number"]:t for t in steps}
        need({t["number"] for t in expected["steps"]}==set(by),"STEP_SET")
        need(all(fields(by[t["number"]],t) for t in expected["steps"]),"STEP")
def artifact(row):
    need(fields(row,{"total_count":1}) and type(row.get("artifacts")) is list and len(row["artifacts"])==1,"ARTIFACT_COUNT")
    a=row["artifacts"][0]
    need(fields(a,{"id":ARTIFACT,"name":f"rc6-ancestor-pre-repair-v2-proof-{RUN}-1","size_in_bytes":SIZE,
        "expired":False,"digest":"sha256:"+ZIP_SHA,"created_at":"2026-12-31T02:56:30Z",
        "updated_at":"2026-12-31T02:56:30Z","expires_at":"2027-01-07T02:56:29Z"}),"ARTIFACT")
    need(fields(a.get("workflow_run"),{"id":RUN,"repository_id":REPO,"head_repository_id":REPO,
        "head_branch":"main","head_sha":SOURCE}),"ARTIFACT_LINK")
def archive(raw):
    need(type(raw) is bytes and len(raw)==SIZE and hashlib.sha256(raw).hexdigest()==ZIP_SHA,"ARCHIVE")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            members=z.infolist()
            need(len(members)==1 and members[0].filename==MEMBER and members[0].file_size==RECEIPT_SIZE and
                 members[0].compress_type==zipfile.ZIP_DEFLATED and not members[0].flag_bits&1,"MEMBER")
            data=z.read(members[0])
        need(hashlib.sha256(data).hexdigest()==RECEIPT_SHA and data==v2.canonical(v2.wire(stage="BOUNDARY")),"RECEIPT")
        return data
    except (ValueError,OSError,RuntimeError,zipfile.BadZipFile) as e:
        if isinstance(e,Hold):raise
        raise Hold("V3_PREDECESSOR_ZIP_UNVERIFIED") from None
def available(*,commit,run_record,attempt,jobs_record,artifacts,workflow_record,raw):
    # GitHub /commits/{sha} shape was observed (not /git/commits).
    need(fields(commit,{"sha":SOURCE}) and type(commit.get("commit")) is dict and
         fields(commit["commit"].get("tree"),{"sha":TREE}),"TREE")
    run(run_record);run(attempt);jobs(jobs_record);artifact(artifacts);workflow(workflow_record);archive(raw)
    return {"state":"OFFLINE_AVAILABLE_V2_HOLD_MATCH_LISTING_REQUIRED","full_listing_verified":False,
           "actual_rest_origin":"NO_VERIFICADO","physical_runtime":"NO_VERIFICADO","real_orders_sent":None,
           "automatic_go":False,"repair_authority":False,"mutation_authority":False,"release_authority":False,
           "observation_authority":False}
def verify(*,workflow_listing,**records):
    result=available(**records)
    listing(workflow_listing)
    return {**result,"state":"OFFLINE_EXACT_V2_HOLD_MATCH_NOT_AUTHORITY","full_listing_verified":True}

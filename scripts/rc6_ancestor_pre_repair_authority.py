"""Fresh one-shot predecessor and lease authority for observation only.

Pure evidence validation never authenticates origin; live authenticated REST
full listing, current protected checkout and fresh first run are mandatory.
No repair, release, runtime binding or mutation authority.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
import io
import json
import stat
import zipfile

from scripts import rc6_ancestor_metadata_authority as old
from scripts import rc6_ancestor_metadata_receiver as receiver
from scripts import rc6_managed_release as managed
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

BASE_SOURCE = "91a6e8751444b93c8e32b1e6978f235f70fded65"
BASE_TREE = "c76750236972576a37765251296f84a92c78ca57"
ANCESTOR_ROW_SHA = "11301e4d8374d406e5bf7f153f843e9ad19d4c1e131c8171f15236ed70d3b24e"
CATALOG_ROW_SHA = "cdaac9cd79cbdbd56eaf6c29b06a3172945a4442e35ecbc06b34d03f36a679f3"
BASE_MANIFEST_CANONICAL_SHA = "5f973dab87f3bd024509482cbc2b9b60a1d0940e83feebf2884ba8dbcc9c3498"
BASE_COUNT = 46
STAGED_ROW = "github_managed_private_provisioner_source_custody_20261230"
STAGED_ROW_SHA = "beb881ab79bf992a00d3333db10a7afe496416d9c066082c92d42ef60c8856c3"
CATALOG_REV = "github_managed_ancestor_catalog_fixture_custody_20261230"
RUN = 52863396957
WORKFLOW_ID = 475007436
ARTIFACT = 18287770986
ZIP_SIZE = 1198
ZIP_DIGEST = "4e7430bc4bb38dfdac9e9ee6ad5028eea2752581d005ad92c9d504a3d5a287ff"
MEMBER = "rc6-ancestor-metadata.json"
MEMBER_SIZE = 3525
MEMBER_DIGEST = "39f6c143c15d329a76a99d031a20713c6adc4d6ee292a2feaba714c2e5c3adcb"
RUN_TIME = {"created_at":"2026-12-30T23:37:02Z", "run_started_at":"2026-12-30T23:37:02Z",
            "updated_at":"2026-12-30T23:40:29Z"}
ARTIFACT_TIME = {"created_at":"2026-12-30T23:40:26Z", "updated_at":"2026-12-30T23:40:26Z",
                 "expires_at":"2027-01-06T23:40:25Z"}
OBSERVED_FROM = "2026-12-30T23:40:25.046501Z"
OBSERVED_TO = "2026-12-30T23:40:25.047604Z"
JOBS = (
    (163650376154,"Authenticate exact consumed Promote6 FCI diagnostic HOLD",
     "2026-12-30T23:37:06Z","2026-12-30T23:38:38Z",
     ((5,"Authenticate original and one-shot lease","success","2026-12-30T23:38:16Z","2026-12-30T23:38:34Z"),
      (6,"Preserve sanitized admission HOLD only","skipped","2026-12-30T23:38:34Z","2026-12-30T23:38:34Z"))),
    (163651133992,"Fixed ancestor category and bounded disk metadata only",
     "2026-12-30T23:38:41Z","2026-12-30T23:40:28Z",
     ((5,"Refresh original and lease","success","2026-12-30T23:40:02Z","2026-12-30T23:40:22Z"),
      (6,"Observe fixed physical metadata without mutation","success","2026-12-30T23:40:22Z","2026-12-30T23:40:25Z"),
      (7,"Preserve sanitized metadata receipt only","success","2026-12-30T23:40:25Z","2026-12-30T23:40:26Z"))))
SPENT_RUNS = old.SPENT_RUNS | {RUN}
SPENT_WORKFLOW_IDS = old.SPENT_WORKFLOW_IDS | {WORKFLOW_ID}

class Hold(ValueError): pass

def need(ok, code):
    if not ok:
        raise Hold(code)

def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=True, allow_nan=False).encode()

def digest_row(value):
    return digest_bytes(canonical(value))

def exact_fields(row, expected):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v for k,v in expected.items())

def read_json(raw):
    def pairs(items):
        result={}
        for k,v in items:
            need(k not in result,"DUPLICATE_KEY")
            result[k]=v
        return result
    def constant(_): raise Hold("NONFINITE")
    need(type(raw) is bytes and 0<len(raw)<=1024*1024,"JSON_BOUND")
    row=json.loads(raw,object_pairs_hook=pairs,parse_constant=constant)
    need(type(row) is dict,"JSON_SHAPE")
    return row

def verify_base_manifest(manifest,*,staged_provisioner=False):
    """Verify all exact 46 rows, plus exact staged source-only row iff requested.
    Future authorized actor/custody rows are NOT accepted by this prototype.
    """
    need(type(manifest) is dict and type(staged_provisioner) is bool,"MANIFEST")
    rows=dict(manifest)
    if staged_provisioner:
        need(STAGED_ROW in rows and digest_row(rows[STAGED_ROW])==STAGED_ROW_SHA,"STAGED_ROW")
        value=rows.pop(STAGED_ROW)
        need(value["role"]=="CURRENT_SOURCE_CUSTODY_ONLY" and value["workflow_authority"] is False
             and value["mutation_authority"] is False and value["repair_authority"] is False,"STAGED_ROLE")
    need(len(rows)==BASE_COUNT and digest_row(rows)==BASE_MANIFEST_CANONICAL_SHA,"ALL_46_ROWS")
    need(digest_row(rows[old.REVISION])==ANCESTOR_ROW_SHA and digest_row(rows[CATALOG_REV])==CATALOG_ROW_SHA,"ANCESTOR_ROWS")
    return {k:digest_row(v) for k,v in rows.items()}

def verify_run(row):
    try:
        old._run_identity(row,source=BASE_SOURCE,workflow_id=WORKFLOW_ID,run_id=RUN,name=old.NAME,
            workflow=old.WORKFLOW,status="completed",conclusion="success")
    except (ValueError,KeyError,TypeError,AttributeError):
        raise Hold("PRIOR_RUN_IDENTITY") from None
    need(exact_fields(row,RUN_TIME),"PRIOR_RUN_WINDOW")

def verify_jobs(doc):
    need(type(doc) is dict and type(doc.get("total_count")) is int and doc["total_count"]==len(JOBS)
         and type(doc.get("jobs")) is list and len(doc["jobs"])==len(JOBS),"PRIOR_JOBS")
    rows=doc["jobs"]
    need(all(type(r) is dict and type(r.get("id")) is int for r in rows)
         and {r["id"] for r in rows}=={x[0] for x in JOBS},"PRIOR_JOBS")
    by={r["id"]:r for r in rows}
    for jid,name,start,end,steps in JOBS:
        r=by[jid]
        need(exact_fields(r,{"id":jid,"name":name,"status":"completed","conclusion":"success",
            "head_sha":BASE_SOURCE,"workflow_name":old.NAME,"run_id":RUN,"run_attempt":1,
            "started_at":start,"completed_at":end}),"PRIOR_JOB")
        ss=r.get("steps")
        need(type(ss) is list and 0<len(ss)<=150 and all(type(v) is dict and managed._id(v.get("number")) for v in ss)
             and len({v["number"] for v in ss})==len(ss),"PRIOR_STEP_SET")
        for number,name,conclusion,s,e in steps:
            matches=[x for x in ss if x.get("number")==number or x.get("name")==name]
            need(len(matches)==1 and exact_fields(matches[0],{"number":number,"name":name,"status":"completed",
                "conclusion":conclusion,"started_at":s,"completed_at":e}),"PRIOR_STEP")

def verify_artifact(doc):
    need(type(doc) is dict and type(doc.get("total_count")) is int and doc["total_count"]==1
         and type(doc.get("artifacts")) is list and len(doc["artifacts"])==1,"PRIOR_ARTIFACT_COUNT")
    r=doc["artifacts"][0]
    need(exact_fields(r,{"id":ARTIFACT,"name":f"rc6-ancestor-metadata-{RUN}-1","expired":False,
         "size_in_bytes":ZIP_SIZE,"digest":"sha256:"+ZIP_DIGEST,**ARTIFACT_TIME}),"PRIOR_ARTIFACT")
    need(exact_fields(r.get("workflow_run"),{"id":RUN,"repository_id":managed.REPO_ID,
        "head_repository_id":managed.REPO_ID,"head_branch":"main","head_sha":BASE_SOURCE}),"PRIOR_ARTIFACT_LINK")

def verify_zip(raw):
    need(type(raw) is bytes and len(raw)==ZIP_SIZE and digest_bytes(raw)==ZIP_DIGEST,"PRIOR_ZIP")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        items=z.infolist()
        need(len(items)==1 and items[0].filename==MEMBER,"PRIOR_MEMBER")
        i=items[0]
        need(not i.is_dir() and not i.flag_bits&1 and stat.S_IFMT(i.external_attr>>16) in (0,stat.S_IFREG)
             and i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED) and i.file_size==MEMBER_SIZE
             and 0<i.compress_size<=len(raw) and i.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*i.compress_size,"PRIOR_MEMBER")
        spans=rest._strict_zip32_envelope(raw,z,items)
        if i.compress_type==zipfile.ZIP_DEFLATED:
            rest._deflate_consumes_exact_zip_bytes(raw,*spans[i.filename],i.file_size)
        wire=z.read(i.filename)
    need(digest_bytes(wire)==MEMBER_DIGEST,"PRIOR_WIRE")
    x=receiver.decode_wire(wire,0)  # exact predecessor parser, canonical wire validation
    m,d=x["ancestor_mode"],x["disk_metadata"]
    need(x["state"]=="OBSERVED_METADATA_ONLY" and x["current_binding"]=="NO_VERIFICADO"
         and x["real_orders_sent"] is None and x["repair_authority"] is False
         and m["state"]=="UNSAFE_ANCESTOR_OBSERVED" and m["ancestor_category"]=="LOCAL_STATE"
         and m["write_class"]=="GROUP_WRITE","PRIOR_CATEGORY")
    fs=d["filesystems"]
    need(all(fs[k]["state"]=="OBSERVED" and fs[k]["headroom"] in {"GREEN","EARLY_WARNING"} for k in ("root","data","project"))
         and fs["release_state"]==d["release_sources"]=={"state":"HOLD","reason":"DIRECTORY_OWNER_MODE"},"PRIOR_DISK_CORROBORATION")
    need(d["observed_from"]==OBSERVED_FROM and d["observed_to"]==OBSERVED_TO,"PRIOR_OBSERVATION_TIME")
    t=managed._timestamp
    obs=JOBS[1][4][1]
    # GitHub job/step receipt is whole-second; exact observed cut within
    # that endpoint's final second. Never infer a generic clock tolerance.
    need(t(obs[3])<=t(OBSERVED_FROM)<=t(OBSERVED_TO)<t(obs[4])+timedelta(seconds=1),"PRIOR_CLOCK_CUT")
    return x

def review_offline(*,commit,run,attempt,jobs,artifacts,archive,workflow_listing=None):
    """Verify preserved literal evidence; absence of authenticated listing HOLD.

    Runtime caller must separately authenticate REST transport, full checkout,
    one-shot lease and capture/reobserve. Pure function cannot prove origin.
    A synthetically constructed listing is only a test input, never evidence.
    """
    need(type(commit) is dict and commit.get("sha")==BASE_SOURCE
         and type(commit.get("tree")) is dict and commit["tree"].get("sha")==BASE_TREE,"PRIOR_COMMIT")
    verify_run(run);verify_run(attempt)
    old._lease_window(run,attempt)
    verify_jobs(jobs);verify_artifact(artifacts);verify_zip(archive)
    need(type(workflow_listing) is dict and type(workflow_listing.get("total_count")) is int
         and workflow_listing["total_count"]==1 and type(workflow_listing.get("workflow_runs")) is list
         and len(workflow_listing["workflow_runs"])==1,"AUTHENTICATED_PRIOR_WORKFLOW_LIST_REQUIRED")
    verify_run(workflow_listing["workflow_runs"][0])
    return {"state":"OFFLINE_PREDECESSOR_SHAPE_VERIFIED_NOT_AUTHORITY","previous_run":RUN,
            "previous_artifact":ARTIFACT,"previous_member_sha256":MEMBER_DIGEST,
            "candidate":"LOCAL_STATE_GROUP_WRITE_ONLY_NOT_AUTHORIZED","repair_authority":False,
            "mutation_authority":False,"automatic_go":False}

# Distinct actor; old modules are used only as pure exact validators.
import os
from pathlib import Path
import tempfile
from scripts import rc6_fci_promote6_namespace_admission as original
from scripts import rc6_fci_namespace_authority as source_contract
from scripts import rc6_pre_repair_pause_zero_core as core

REVISION = "github_managed_exact_ancestor_pre_repair_pause_zero_20261230"
SCHEMA = "rc6.github-managed-ancestor-pre-repair-pause-zero.v1"
NAME = "RC6 #323 exact ancestor pre-repair PAUSE zero proof"
ROLE = "EXACT_ANCESTOR_PRE_REPAIR_PAUSE_ZERO_PROOF_ONLY_V1"
FILENAME = "rc6-ancestor-pre-repair-proof.yml"
WORKFLOW = ".github/workflows/" + FILENAME
WORKFLOW_SHA256 = "7877aa251b73f97ab15a37e09edf27c021dd86f74398d294e2e193b66d48917b"
SOURCE_CUSTODY = "github_managed_ancestor_pre_repair_source_custody_20261230"
SCOPE = ["FIXED_DROPLET_AND_LOGIN_IDENTITY","EXACT_ANCESTOR_PREDECESSOR_CUSTODY",
         "CURRENT_PAUSE_AND_LEDGER_ZERO_TWO_CUTS_ONLY_NOT_LOCK_BOUND"]
FALSE_FIELDS = frozenset(("automatic_go","mutation_authority","runtime_authority",
                         "release_authority","repair_authority","rearm_authority"))
NEW_PATHS = frozenset((WORKFLOW,"scripts/rc6_ancestor_pre_repair_authority.py",
    "scripts/rc6_ancestor_pre_repair_workflow.py","scripts/rc6_pre_repair_pause_zero_core.py",
    "scripts/rc6_pre_repair_pause_zero_adapter.py","scripts/rc6_pre_repair_pause_zero_host.py",
    "scripts/rc6_pre_repair_pause_zero_transport.py","tests/test_rc6_pre_repair_pause_zero_host_wire.py",
    "tests/test_rc6_ancestor_pre_repair_authority.py"))
ORIGINAL_BINDING_SHA = "38edee2f798bb266fd76478ad053483e595b1ec75226bbe94ca792b458c9a9ee"
PRIOR = {"run_id":RUN,"workflow_id":WORKFLOW_ID,"run_attempt":1,"run_number":1,
         "artifact_id":ARTIFACT,"artifact_sha256":ZIP_DIGEST,"receipt_sha256":MEMBER_DIGEST,
         "category":"LOCAL_STATE","write_class":"GROUP_WRITE",
         "original_run":original.RUN,"original_artifact":original.ARTIFACT,
         "original_zip_sha256":original.ZIP_DIGEST[7:],"original_runtime_sha256":original.RUNTIME_DIGEST,
         "pause_sha256":core.PAUSE_SHA,"original_binding_sha256":ORIGINAL_BINDING_SHA}
ENV = {**source_contract.ENV,"GITHUB_WORKFLOW_REF":managed.REPO+"/"+WORKFLOW+"@refs/heads/main"}

def validate_row(manifest,*,expected_revision_sha256,expected_previous_revision_sha256,managed_stage):
    need(managed_stage is True and expected_previous_revision_sha256==ANCESTOR_ROW_SHA,"ACTOR_STAGE")
    need(type(manifest) is dict,"MANIFEST")
    base={k:v for k,v in manifest.items() if k not in (REVISION,SOURCE_CUSTODY)}
    verify_base_manifest(base,staged_provisioner=True)
    row=manifest.get(REVISION)
    fields={"schema","role","source_stage","provenance_mode","workflow","scope","base_source_sha","base_source_tree",
            "previous_revision_sha256","prior_diagnostic","new_files_sha256","first_attempt_only","one_shot",*FALSE_FIELDS}
    need(old._hex(expected_revision_sha256) and type(row) is dict and set(row)==fields and
         digest_row(row)==expected_revision_sha256,"ACTOR_ROW")
    need(exact_fields(row,{"schema":SCHEMA,"role":ROLE,"source_stage":"CONFIGURED_MAIN",
          "provenance_mode":"GITHUB_MANAGED_V1","workflow":WORKFLOW,"scope":SCOPE,
          "base_source_sha":BASE_SOURCE,"base_source_tree":BASE_TREE,"previous_revision_sha256":ANCESTOR_ROW_SHA,
          "one_shot":True,"first_attempt_only":True,**{k:False for k in FALSE_FIELDS}}) and
          digest_row(row["prior_diagnostic"])==digest_row(PRIOR),"ACTOR_SCOPE")
    need(type(row["new_files_sha256"]) is dict and set(row["new_files_sha256"])==NEW_PATHS
         and all(old._hex(v) for v in row["new_files_sha256"].values()),"ACTOR_PINS")
    return row

def verify_sources(root,manifest,row,*,yaml_load):
    source_contract.verify_source(root,{"files_sha256":row["new_files_sha256"]})
    need(digest_row(yaml_load(Path(root)/WORKFLOW))==WORKFLOW_SHA256 and
         FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],"ACTOR_WORKFLOW")

def catalog_extension(root,manifest,*,expected_revision_sha256,expected_previous_revision_sha256,managed_stage,yaml_load):
    path=Path(root)/WORKFLOW
    if REVISION not in manifest:
        # Guard gives None only for an explicitly authenticated historical stage.
        need(not path.exists() and not path.is_symlink() and
             (not managed_stage or expected_revision_sha256 is None),"ACTOR_ROW_MISSING")
        return set()
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
                     expected_previous_revision_sha256=expected_previous_revision_sha256,managed_stage=managed_stage)
    verify_sources(root,manifest,row,yaml_load=yaml_load)
    return {FILENAME}

def context(repo,phase):
    env=os.environ
    need(phase in ("admit","observe") and all(env.get(k)==v for k,v in ENV.items()) and env.get("GITHUB_JOB")==phase,"CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and source!=BASE_SOURCE and env.get("GITHUB_WORKFLOW_SHA")==source,"CONTROL")
    run=source_contract._ids(env.get("GITHUB_RUN_ID"));need(run not in SPENT_RUNS,"SPENT_RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",BASE_SOURCE+"^{tree}").decode().strip()==BASE_TREE and
         managed._git(repository,"merge-base",BASE_SOURCE,source).decode().strip()==BASE_SOURCE,"ANCESTRY")
    return repository,source,tree,run

def observe_lease(client,repo,source,tree,run_id):
    cap=old._LeaseCapture(client);managed._main(cap,repo,source,tree)
    wid=managed._workflow(cap,repo,source,WORKFLOW,NAME)
    need(wid not in SPENT_WORKFLOW_IDS and run_id not in SPENT_RUNS,"SPENT")
    prefix=f"/actions/runs/{run_id}"
    listing=managed.PREFIX+f"/actions/workflows/{wid}/runs?per_page=100"
    def identity(x):
        return old._run_identity(x,source=source,workflow_id=wid,run_id=run_id,name=NAME,
            workflow=WORKFLOW,status="in_progress",conclusion=None)
    def listed():
        x=client.get_json(listing)
        need(type(x) is dict and type(x.get("total_count")) is int and x["total_count"]==1
             and type(x.get("workflow_runs")) is list and len(x["workflow_runs"])==1,"LEASE_SET")
        return identity(x["workflow_runs"][0])
    ri=identity(cap.get(prefix,volatile=True));ai=identity(cap.get(prefix+"/attempts/1",volatile=True))
    need(listed()==ri,"LEASE_IDENTITY");old._lease_window(ri,ai)
    for path,value in ((prefix,ri),(prefix+"/attempts/1",ai)):
        need(identity(client.get_json(managed.PREFIX+path))==value,"LEASE_DRIFT")
    need(listed()==ri,"LEASE_DRIFT");cap.reobserve()
    return {"workflow_id":wid,"run_id":run_id,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
            **ri,"attempt_created_at":ai["created_at"],"attempt_run_started_at":ai["run_started_at"]}

def authenticate_predecessor(client,repo):
    cap=managed._Capture(client)
    need(managed._workflow(cap,repo,BASE_SOURCE,old.WORKFLOW,old.NAME)==WORKFLOW_ID,"PRIOR_WORKFLOW")
    prefix=f"/actions/runs/{RUN}"
    raw=client.get_zip(ARTIFACT)
    prior=review_offline(commit=cap.get("/git/commits/"+BASE_SOURCE),run=cap.get(prefix),
        attempt=cap.get(prefix+"/attempts/1"),jobs=cap.get(prefix+"/attempts/1/jobs?per_page=100"),
        artifacts=cap.get(prefix+"/artifacts?per_page=100"),archive=raw,
        workflow_listing=cap.get(f"/actions/workflows/{WORKFLOW_ID}/runs?per_page=100"))
    cap.reobserve()
    return prior,raw

class _OriginalClient:
    def __init__(self,client):self.client=client;self.raw=None
    def get_json(self,path):return self.client.get_json(path)
    def get_zip(self,artifact):
        need(artifact==original.ARTIFACT and self.raw is None,"ORIGINAL_ARTIFACT")
        self.raw=self.client.get_zip(artifact)
        return self.raw

def authenticate_original(client,repo):
    # Exact clean detached runner-only worktree; never change protected checkout.
    proxy=_OriginalClient(client)
    with tempfile.TemporaryDirectory(prefix="rc6-historical-runner-") as directory:
        path=Path(directory)/"source"
        managed._git(repo,"merge-base","--is-ancestor",original.SOURCE,BASE_SOURCE)
        managed._git(repo,"worktree","add","--detach",str(path),original.SOURCE)
        try:
            binding=original.authenticate(client=proxy,repository=path,expected_pause_sha256=core.PAUSE_SHA)
        finally:
            managed._git(repo,"worktree","remove",str(path))
    need(type(proxy.raw) is bytes and digest_bytes(proxy.raw)==original.ZIP_DIGEST[7:] and
         digest_row(binding)==ORIGINAL_BINDING_SHA,"ORIGINAL_ZIP")
    return binding,proxy.raw

def authenticate(*,client,control_repository,manifest,expected_revision_sha256,expected_previous_revision_sha256,phase,yaml_load):
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
        expected_previous_revision_sha256=expected_previous_revision_sha256,managed_stage=True)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in source_contract.HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run)
    prior,ancestor_archive=authenticate_predecessor(client,repo)
    binding,original_archive=authenticate_original(client,repo)
    need(observe_lease(client,repo,source,tree,run)==lease and
         authenticate_predecessor(client,repo)==(prior,ancestor_archive),"LEASE_DRIFT")
    proof={"schema":"rc6.ancestor-pre-repair-exact-one-shot-proof.v1","lease":lease,
           "prior_sha256":digest_row(PRIOR),"authority_revision_sha256":digest_row(row),
           "original_binding_sha256":digest_row(binding),
           **{k:False for k in FALSE_FIELDS}}
    return proof,ancestor_archive,original_archive

def verify_host_context(repository,row,proof):
    _,source,tree,run=context(repository,"observe")
    fields={"schema","lease","prior_sha256","authority_revision_sha256","original_binding_sha256",*FALSE_FIELDS}
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and set(proof)==fields and
         exact_fields(proof,{"schema":"rc6.ancestor-pre-repair-exact-one-shot-proof.v1",
          "prior_sha256":digest_row(PRIOR),"authority_revision_sha256":digest_row(row),**{k:False for k in FALSE_FIELDS}})
         and proof["original_binding_sha256"]==ORIGINAL_BINDING_SHA,"PROOF")
    l=proof["lease"]
    need(type(l) is dict and set(l)=={"workflow_id","run_id","run_attempt","run_number","source_sha","source_tree","created_at",
        "run_started_at","attempt_created_at","attempt_run_started_at"} and
         exact_fields(l,{"source_sha":source,"source_tree":tree,"run_id":run,"run_attempt":1,"run_number":1}) and
         managed._id(l["workflow_id"]) and l["workflow_id"] not in SPENT_WORKFLOW_IDS,"LEASE")
    old._lease_window(l,{"created_at":l["attempt_created_at"],"run_started_at":l["attempt_run_started_at"]})

def extract_raw(ancestor_archive,original_archive):
    verify_zip(ancestor_archive)
    with zipfile.ZipFile(io.BytesIO(ancestor_archive)) as z:ancestor_raw=z.read(MEMBER)
    runtime_raw,download=original.archive(original_archive)
    binding=original.verified_failure(runtime_raw,download,expected_pause_sha256=core.PAUSE_SHA)
    need(digest_row(binding)==ORIGINAL_BINDING_SHA,"ORIGINAL_BINDING")
    return ancestor_raw,runtime_raw,binding

def canonical_sources(repo):
    result={}
    for module,pin in core.PINNED.items():
        raw=managed._git(repo,"show",BASE_SOURCE+":"+module.replace(".","/")+".py")
        need(digest_bytes(raw)==pin,"CANONICAL_SOURCE")
        result[module]=raw
    return result

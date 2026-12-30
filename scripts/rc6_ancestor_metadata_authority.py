"""Protected fresh one-shot metadata-only authority. Never reuses spent actors."""
from copy import deepcopy
from datetime import timedelta
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import zipfile

from scripts import rc6_fci_namespace_authority as source_contract
from scripts import rc6_managed_release as managed
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REVISION = "github_managed_exact_current_ancestor_metadata_diagnostic_20261230"
SCHEMA = "rc6.github-managed-current-ancestor-metadata-diagnostic.v1"
NAME = "RC6 #323 ancestor mode and disk metadata diagnostic"
ROLE = "EXACT_CURRENT_ANCESTOR_MODE_AND_BOUNDED_DISK_METADATA_ONLY_V1"
FILENAME = "rc6-ancestor-metadata-diagnostic.yml"
WORKFLOW = ".github/workflows/" + FILENAME
WORKFLOW_SHA256 = "5b60672a92dd2620bd2e3ebcd02379c0c6943193dbb17f8472ee548477665f38"
WORKFLOW_REF = managed.REPO + "/" + WORKFLOW + "@refs/heads/main"
ENV = {**source_contract.ENV, "GITHUB_WORKFLOW_REF": WORKFLOW_REF}
BASE_SOURCE = "7477de917cd85de8b58c748e29a4e1c89c882c56"
BASE_TREE = "b8f4e296d1dfa42ec6ed7b3e89d078e0db6e08b5"
PREVIOUS_REVISION = "github_managed_exact_fci_promote6_namespace_diagnostic_20261230"
PREVIOUS_REVISION_SHA256 = "edd1155149226b11d5fd142c6125a25087b95f72d4af6e51ded704be7d71773b"
PREVIOUS_WORKFLOW = ".github/workflows/rc6-fci-promote6-namespace-diagnostic.yml"
PREVIOUS_NAME = "RC6 #323 Promote6 FCI namespace diagnostic"
PREVIOUS_WORKFLOW_ID = 474945523
PREVIOUS_RUN = 52851583920
PREVIOUS_ARTIFACT = 18281978020
PREVIOUS_DIGEST = "sha256:4df14a6198e50921bc04c96d323acfebf1fafa4bb950dea9038ce8d89c796b70"
PREVIOUS_MEMBER_SHA = "2addb9d71c6735a291468365b167ffb7e35c19e1c58df2ce7dc369d068966588"
SPENT_WORKFLOW_IDS = frozenset((470947641, 474470330, 474625614, 474625616, PREVIOUS_WORKFLOW_ID))
SPENT_RUNS = frozenset((52764168258, 52774632948, 52818079971, 52823588537, PREVIOUS_RUN))
SCOPE = ["FIXED_DROPLET_AND_LOGIN_IDENTITY", "CURRENT_STATE_ANCESTOR_CATEGORICAL_MODE_ONLY",
         "FIXED_ROOT_PROJECT_DATA_MARKET_DOCKER_STORE_RELEASE_STATE_STATVFS",
         "FIXED_OBSERVER_HISTORY_DB_MAIN_WAL_SHM_JOURNAL_LSTAT_ONLY",
         "BOUNDED_PRIVATE_RELEASE_SOURCE_METADATA_ONLY", "OWN_FDINFO_MOUNT_ID_KERNEL_METADATA_ONLY"]
FALSE_FIELDS = frozenset(("automatic_go", "mutation_authority", "runtime_authority", "release_authority",
    "artifact_admission", "rearm_authority", "repair_authority", "deletion_authority", "disk_cleanup_authority",
    "historical_ingest_authority", "archive_authority", "refresh_authority", "provider_authority",
    "integral_audit_authority", "server_enforced_read_only", "installed_source_custody_authority",
    "fcimetadata_content_authority", "timer_mutation_authority", "continuous_liveness_authority"))
NEW_PATHS = frozenset((WORKFLOW, "scripts/rc6_ancestor_mode_metadata.py", "scripts/rc6_ancestor_disk_metadata.py",
    "scripts/rc6_ancestor_metadata_authority.py", "scripts/rc6_ancestor_metadata_host.py",
    "scripts/rc6_ancestor_metadata_receiver.py", "scripts/rc6_ancestor_metadata_transport.py",
    "scripts/rc6_ancestor_metadata_workflow.py", "tests/test_rc6_ancestor_mode_metadata.py",
    "tests/test_rc6_ancestor_disk_metadata.py", "tests/test_rc6_ancestor_metadata_authority.py",
    "tests/fixtures/rc6_ancestor_metadata_predecessor.json"))
RUN_TIME = {"created_at":"2026-12-30T22:18:33Z", "run_started_at":"2026-12-30T22:18:33Z",
            "updated_at":"2026-12-30T22:24:08Z"}
JOBS = (
    (163610293383, "Authenticate exact Promote6 physical failure and spent broad receipt", "success",
     "2026-12-30T22:18:36Z", "2026-12-30T22:21:28Z",
     ((6,"Authenticate original and one-shot lease","success","2026-12-30T22:21:08Z","2026-12-30T22:21:26Z"),)),
    (163611858499, "Fixed exact Promote6 FCI namespace metadata only", "failure",
     "2026-12-30T22:21:31Z", "2026-12-30T22:24:07Z",
     ((6,"Refresh original and lease","success","2026-12-30T22:23:37Z","2026-12-30T22:23:59Z"),
      (7,"Observe exact Promote6 FCI namespace without mutation","failure","2026-12-30T22:23:59Z","2026-12-30T22:24:02Z"),
      (8,"Preserve sanitized metadata receipt only","success","2026-12-30T22:24:02Z","2026-12-30T22:24:04Z"))))
ARTIFACT_TIME = {"created_at":"2026-12-30T22:24:04Z", "updated_at":"2026-12-30T22:24:04Z",
                 "expires_at":"2027-01-06T22:24:02Z"}
PREVIOUS_HOLD = {"archive_authority":False,"automatic_go":False,"current_binding":"NO_VERIFICADO",
    "historical_host_procedure":"BLOQUEADO","historical_integral_audit":"BLOQUEADO",
    "installed_substage":"CURRENT_READ_ANCESTOR_MODE","mutation_authority":False,
    "original_promotion_run_id":52823588537,"physical_sidecar_changes":"NO_VERIFICADO","real_orders_sent":None,
    "reason":"INSTALLED_SOURCE_UNVERIFIED","refresh_authority":False,"role":"EXACT_FCI_PROMOTE6_NAMESPACE_METADATA_ONLY_V1",
    "runtime_receipt_sha256":"6b3bcf3a8871079ad417f440c432e78623c07c7af65a63e3ea24eea5d836f825",
    "schema":"rc6.fci-promote6-namespace-host-hold.v1","server_enforced_read_only":False,
    "source_sha":"59b30ab6082572754882f93b1752a8ae1652e94d","source_tree":"ee302790f9a8d2f3efff3c3c4949fa6a0fa3fbfc",
    "stage":"INSTALLED_SOURCE","state":"HOLD"}
PREVIOUS_FAILURE = {"run_id":PREVIOUS_RUN,"workflow_id":PREVIOUS_WORKFLOW_ID,"run_attempt":1,"run_number":1,
    "source_sha":BASE_SOURCE,"source_tree":BASE_TREE,"conclusion":"failure","run_time":RUN_TIME,
    "jobs":JOBS,"artifact_id":PREVIOUS_ARTIFACT,"artifact_count":1,"artifact_bytes":662,"artifact_digest":PREVIOUS_DIGEST,
    "artifact_time":ARTIFACT_TIME,"receipt_name":"rc6-fci-promote6.json","receipt_bytes":798,
    "receipt_sha256":PREVIOUS_MEMBER_SHA,"receipt":PREVIOUS_HOLD}


class Hold(ValueError): pass


def need(condition, reason):
    if not condition: raise Hold("ANCESTOR_METADATA_AUTHORITY_" + reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",",":"), ensure_ascii=True, allow_nan=False).encode()


def digest_row(value): return hashlib.sha256(canonical(value)).hexdigest()


def _hex(value): return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None and value != "0"*64


def validate_row(manifest, *, expected_revision_sha256, expected_previous_revision_sha256, managed_stage):
    need(managed_stage is True and expected_previous_revision_sha256 == PREVIOUS_REVISION_SHA256, "STAGE")
    prev = manifest.get(PREVIOUS_REVISION)
    need(type(prev) is dict and digest_row(prev) == PREVIOUS_REVISION_SHA256, "PREDECESSOR")
    row = manifest.get(REVISION)
    fields = {"schema","role","source_stage","provenance_mode","workflow","scope","base_source_sha","base_source_tree",
              "previous_revision_sha256","prior_failed_diagnostic","new_files_sha256","first_attempt_only","one_shot",*FALSE_FIELDS}
    need(_hex(expected_revision_sha256) and type(row) is dict and set(row)==fields
         and digest_row(row)==expected_revision_sha256,"ROW")
    need(row["schema"]==SCHEMA and row["role"]==ROLE and row["source_stage"]=="CONFIGURED_MAIN"
         and row["provenance_mode"]=="GITHUB_MANAGED_V1" and row["workflow"]==WORKFLOW and row["scope"]==SCOPE
         and row["base_source_sha"]==BASE_SOURCE and row["base_source_tree"]==BASE_TREE
         and row["previous_revision_sha256"]==PREVIOUS_REVISION_SHA256
         and digest_row(row["prior_failed_diagnostic"])==digest_row(PREVIOUS_FAILURE)
         and row["one_shot"] is True and row["first_attempt_only"] is True
         and all(row[k] is False for k in FALSE_FIELDS), "SCOPE")
    need(type(row["new_files_sha256"]) is dict and set(row["new_files_sha256"])==NEW_PATHS
         and all(_hex(x) for x in row["new_files_sha256"].values()) and not NEW_PATHS & set(prev["new_files_sha256"]), "PINS")
    return row


def verify_sources(root, manifest, row, *, yaml_load):
    source_contract.verify_source(root, {"files_sha256": row["new_files_sha256"]})
    need(digest_row(yaml_load(Path(root)/WORKFLOW)) == WORKFLOW_SHA256, "WORKFLOW")
    need(FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"], "LEGACY")


def catalog_extension(root, manifest, *, expected_revision_sha256, expected_previous_revision_sha256, managed_stage, yaml_load):
    path=Path(root)/WORKFLOW
    if REVISION not in manifest:
        need(not path.exists() and not path.is_symlink() and (not managed_stage or expected_revision_sha256 is None), "ROW_MISSING")
        return set()
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
        expected_previous_revision_sha256=expected_previous_revision_sha256,managed_stage=managed_stage)
    verify_sources(root,manifest,row,yaml_load=yaml_load)
    return {FILENAME}


def context(repo, phase):
    env=os.environ
    need(phase in ("admit","observe") and all(env.get(k)==v for k,v in ENV.items()) and env.get("GITHUB_JOB")==phase, "CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and source!=BASE_SOURCE and env.get("GITHUB_WORKFLOW_SHA")==source,"CONTROL")
    run=source_contract._ids(env.get("GITHUB_RUN_ID"));need(run not in SPENT_RUNS,"RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",BASE_SOURCE+"^{tree}").decode().strip()==BASE_TREE
         and managed._git(repository,"merge-base",BASE_SOURCE,source).decode().strip()==BASE_SOURCE,"ANCESTRY")
    return repository,source,tree,run


def _lease_window(run, attempt):
    c,s=managed._timestamp(run["created_at"]),managed._timestamp(run["run_started_at"])
    ac,ast=managed._timestamp(attempt["created_at"]),managed._timestamp(attempt["run_started_at"])
    need(c<=s and c<=ac<=s+timedelta(seconds=5) and ast==s and attempt["run_started_at"]==run["run_started_at"],"LEASE_WINDOW")


def _run_identity(row,*,source,workflow_id,run_id,name,workflow,status,conclusion):
    need(type(row) is dict and type(row.get("id")) is int and row["id"]==run_id
         and type(row.get("run_number")) is int and row["run_number"]==1
         and type(row.get("run_attempt")) is int and row["run_attempt"]==1
         and type(row.get("workflow_id")) is int and row["workflow_id"]==workflow_id
         and row.get("head_sha")==source and row.get("head_branch")=="main" and row.get("event")=="workflow_dispatch"
         and row.get("name")==name and rest._workflow_path_exact(row.get("path"),workflow,branch="main",sha=source)
         and managed._repo(row.get("repository")) and managed._repo(row.get("head_repository"))
         and managed._owner(row.get("actor")) and managed._owner(row.get("triggering_actor"))
         and row.get("status")==status and "conclusion" in row and type(row["conclusion"]) is type(conclusion)
         and row["conclusion"]==conclusion,"LEASE")
    managed._timestamp(row["created_at"]);managed._timestamp(row["run_started_at"])
    return {"created_at":row["created_at"],"run_started_at":row["run_started_at"]}


class _LeaseCapture(managed._Capture):
    @staticmethod
    def _pin(row, volatile):
        value=managed._Capture._pin(row,volatile)
        return digest_row({"identity_sha256":value,"run_number":row.get("run_number")}) if volatile else value


def observe_lease(client,repo,source,tree,run_id):
    cap=_LeaseCapture(client);managed._main(cap,repo,source,tree)
    workflow_id=managed._workflow(cap,repo,source,WORKFLOW,NAME)
    need(workflow_id not in SPENT_WORKFLOW_IDS and run_id not in SPENT_RUNS,"SPENT")
    prefix=f"/actions/runs/{run_id}"
    list_path=managed.PREFIX+f"/actions/workflows/{workflow_id}/runs?per_page=100"
    def listed():
        x=client.get_json(list_path)
        need(type(x) is dict and type(x.get("total_count")) is int and x["total_count"]==1
             and type(x.get("workflow_runs")) is list and len(x["workflow_runs"])==1,"LEASE_SET")
        return x["workflow_runs"][0]
    def ident(x):return _run_identity(x,source=source,workflow_id=workflow_id,run_id=run_id,name=NAME,
        workflow=WORKFLOW,status="in_progress",conclusion=None)
    ri=ident(cap.get(prefix,volatile=True));ai=ident(cap.get(prefix+"/attempts/1",volatile=True))
    need(ident(listed())==ri,"LEASE_IDENTITY");_lease_window(ri,ai)
    for path,identity in ((prefix,ri),(prefix+"/attempts/1",ai)):
        need(ident(client.get_json(managed.PREFIX+path))==identity,"LEASE_DRIFT")
    need(ident(listed())==ri,"LEASE_DRIFT");cap.reobserve()
    return {"workflow_id":workflow_id,"run_id":run_id,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
        **ri,"attempt_created_at":ai["created_at"],"attempt_run_started_at":ai["run_started_at"]}


def prior_archive(raw):
    need(type(raw) is bytes and len(raw)==662 and "sha256:"+hashlib.sha256(raw).hexdigest()==PREVIOUS_DIGEST,"PRIOR_ZIP")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        rows=z.infolist();need(len(rows)==1 and rows[0].filename=="rc6-fci-promote6.json","PRIOR_MEMBER")
        i=rows[0]
        need(not i.is_dir() and not i.flag_bits&1 and stat.S_IFMT(i.external_attr>>16) in (0,stat.S_IFREG)
             and i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED) and i.file_size==798
             and 0<i.compress_size<=len(raw) and i.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*i.compress_size,"PRIOR_MEMBER")
        spans=rest._strict_zip32_envelope(raw,z,rows)
        if i.compress_type==zipfile.ZIP_DEFLATED:rest._deflate_consumes_exact_zip_bytes(raw,*spans[i.filename],i.file_size)
        decoded=z.read(i.filename)
    need(hashlib.sha256(decoded).hexdigest()==PREVIOUS_MEMBER_SHA and decoded==canonical(PREVIOUS_HOLD),"PRIOR_FAILURE_WIRE")
    return deepcopy(PREVIOUS_HOLD)


def authenticate_previous_failure(client,repo):
    cap=managed._Capture(client)
    wid=managed._workflow(cap,repo,BASE_SOURCE,PREVIOUS_WORKFLOW,PREVIOUS_NAME)
    need(wid==PREVIOUS_WORKFLOW_ID,"PRIOR_WORKFLOW")
    prefix=f"/actions/runs/{PREVIOUS_RUN}"
    run=cap.get(prefix);attempt=cap.get(prefix+"/attempts/1")
    listing=cap.get(f"/actions/workflows/{wid}/runs?per_page=100")
    need(type(listing.get("total_count")) is int and listing["total_count"]==1 and type(listing.get("workflow_runs")) is list
         and len(listing["workflow_runs"])==1,"PRIOR_COUNT")
    for r in (run,attempt,listing["workflow_runs"][0]):
        _run_identity(r,source=BASE_SOURCE,workflow_id=wid,run_id=PREVIOUS_RUN,name=PREVIOUS_NAME,
            workflow=PREVIOUS_WORKFLOW,status="completed",conclusion="failure")
        need(all(r.get(k)==v for k,v in RUN_TIME.items()),"PRIOR_RUN_WINDOW")
    j=cap.get(prefix+"/attempts/1/jobs?per_page=100");rows=j["jobs"]
    need(type(j.get("total_count")) is int and j["total_count"]==2 and type(rows) is list and len(rows)==2
         and {r.get("id") for r in rows}=={x[0] for x in JOBS},"PRIOR_JOBS")
    jobs={r["id"]:r for r in rows}
    for jid,name,conclusion,start,end,steps in JOBS:
        r=jobs[jid]
        need(type(r.get("id")) is int and r["name"]==name and r.get("conclusion")==conclusion and r.get("status")=="completed"
             and type(r.get("run_id")) is int and r["run_id"]==PREVIOUS_RUN and type(r.get("run_attempt")) is int
             and r["run_attempt"]==1 and r.get("head_sha")==BASE_SOURCE and r.get("workflow_name")==PREVIOUS_NAME
             and r.get("started_at")==start and r.get("completed_at")==end,"PRIOR_JOB")
        ss=r.get("steps");need(type(ss) is list and 0<len(ss)<=150 and all(type(v) is dict and managed._id(v.get("number")) for v in ss)
             and len({v["number"] for v in ss})==len(ss),"PRIOR_STEPS")
        for num,n,c,s,e in steps:
            matches=[x for x in ss if x.get("number")==num or x.get("name")==n]
            need(len(matches)==1 and all(matches[0].get(k)==v for k,v in {"number":num,"name":n,"status":"completed",
                "conclusion":c,"started_at":s,"completed_at":e}.items()),"PRIOR_STEP")
    listing=cap.get(prefix+"/artifacts?per_page=100")
    need(type(listing.get("total_count")) is int and listing["total_count"]==1 and type(listing.get("artifacts")) is list
         and len(listing["artifacts"])==1,"PRIOR_ARTIFACT_COUNT")
    r=listing["artifacts"][0];link=r.get("workflow_run")
    need(type(r.get("id")) is int and r["id"]==PREVIOUS_ARTIFACT and r.get("name")==f"rc6-fci-promote6-{PREVIOUS_RUN}-1"
         and r.get("expired") is False and type(r.get("size_in_bytes")) is int and r["size_in_bytes"]==662
         and r.get("digest")==PREVIOUS_DIGEST and all(r.get(k)==v for k,v in ARTIFACT_TIME.items())
         and type(link) is dict and all(type(link.get(k)) is type(v) and link[k]==v for k,v in {"id":PREVIOUS_RUN,
             "repository_id":managed.REPO_ID,"head_repository_id":managed.REPO_ID,"head_branch":"main","head_sha":BASE_SOURCE}.items()),"PRIOR_ARTIFACT")
    prior_archive(client.get_zip(PREVIOUS_ARTIFACT));cap.reobserve()
    return json.loads(canonical(PREVIOUS_FAILURE))


def authenticate(*,client,control_repository,manifest,expected_revision_sha256,expected_previous_revision_sha256,phase,yaml_load):
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
        expected_previous_revision_sha256=expected_previous_revision_sha256,managed_stage=True)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in source_contract.HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run);previous=authenticate_previous_failure(client,repo)
    need(observe_lease(client,repo,source,tree,run)==lease and authenticate_previous_failure(client,repo)==previous,"LEASE_DRIFT")
    return {"schema":"rc6.ancestor-metadata-exact-one-shot-proof.v1","lease":lease,"previous_failure_sha256":digest_row(previous),
        "authority_revision_sha256":expected_revision_sha256,"mutation_authority":False,"automatic_go":False}


def verify_host_context(repository,row,proof):
    _,source,tree,run=context(repository,"observe")
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and set(proof)=={"schema","lease","previous_failure_sha256",
        "authority_revision_sha256","mutation_authority","automatic_go"} and proof["schema"]=="rc6.ancestor-metadata-exact-one-shot-proof.v1"
        and proof["previous_failure_sha256"]==digest_row(PREVIOUS_FAILURE) and proof["authority_revision_sha256"]==digest_row(row)
        and proof["mutation_authority"] is False and proof["automatic_go"] is False,"PROOF")
    l=proof["lease"]
    need(type(l) is dict and set(l)=={"workflow_id","run_id","run_attempt","run_number","source_sha","source_tree","created_at",
        "run_started_at","attempt_created_at","attempt_run_started_at"} and l["source_sha"]==source and l["source_tree"]==tree
        and type(l["run_id"]) is int and l["run_id"]==run and managed._id(l["workflow_id"]) and l["workflow_id"] not in SPENT_WORKFLOW_IDS
        and type(l["run_attempt"]) is int and l["run_attempt"]==1 and type(l["run_number"]) is int and l["run_number"]==1,"LEASE")
    _lease_window(l,{"created_at":l["attempt_created_at"],"run_started_at":l["attempt_run_started_at"]})

"""Protected one-shot FCI Promote6 metadata authority. No deploy/GO."""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import zipfile
from copy import deepcopy
from datetime import timedelta

from scripts import rc6_current_metadata_broad_authority as broad
from scripts import rc6_current_metadata_broad_host as prior_host
from scripts import rc6_fci_namespace_authority as first
from scripts import rc6_fci_namespace_authority_v2 as v2
from scripts import rc6_fci_promote6_namespace_admission as admission
from scripts import rc6_fci_promote6_namespace_host as host
from scripts import rc6_managed_release as managed
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REVISION="github_managed_exact_fci_promote6_namespace_diagnostic_20261230"
SCHEMA="rc6.github-managed-exact-fci-promote6-namespace-diagnostic.v1"
ROLE=host.ROLE
NAME="RC6 #323 Promote6 FCI namespace diagnostic"
FILENAME="rc6-fci-promote6-namespace-diagnostic.yml"
WORKFLOW=".github/workflows/"+FILENAME
WORKFLOW_REF=managed.REPO+"/"+WORKFLOW+"@refs/heads/main"
ENV={**first.ENV,"GITHUB_WORKFLOW_REF":WORKFLOW_REF}
BASE_SOURCE=admission.SOURCE
BASE_TREE=admission.TREE
SCOPE=["EXACT_PHYSICAL_BINDING","FCI_NAMESPACE_METADATA_ONLY","FCI_NAMESPACE_EXACT_EIGHT_FILE_SIZE_AND_DEVICE_METADATA","FIXED_APPLICATION_WRITER_FILESYSTEM_STATVFS_ONLY"]
FALSE_FIELDS=broad.FALSE_FIELDS|{"disk_cleanup_authority","historical_ingest_authority","fcimetadata_content_authority"}
NEW_PATHS=frozenset({WORKFLOW,
    "scripts/rc6_fci_promote6_namespace_authority.py","scripts/rc6_fci_promote6_namespace_workflow.py",
    "scripts/rc6_fci_promote6_namespace_admission.py","scripts/rc6_fci_promote6_namespace_host.py",
    "scripts/rc6_fci_promote6_installed_source_stage.py","scripts/rc6_fci_promote6_namespace_transport.py",
    "scripts/rc6_fci_promote6_namespace_receiver.py","tests/test_rc6_fci_promote6_namespace.py",
    "tests/test_rc6_fci_promote6_installed_source_stage.py","tests/fixtures/rc6_fci_promote6_exact_predecessor.json"})
PAUSE_SHA="3a362807bf1d88f4b752e1aa0b9daa7116055af7273fb82cc9a6b445bb83c9cc"
ORIGINAL={"source_sha":BASE_SOURCE,"source_tree":BASE_TREE,"promotion_run_id":admission.RUN,
          "promotion_run_attempt":1,"runtime_artifact_id":admission.ARTIFACT,
          "runtime_artifact_digest":admission.ZIP_DIGEST,"runtime_receipt_sha256":admission.RUNTIME_DIGEST,
          "release_manifest_sha256":"89b0ee84cdb8588265ff35126190a294db24e28381a0a55c5d8ee18254b985dc",
          "expected_binding_sha256":host.EXPECTED_BINDING_SHA256,
          "host_procedure":"BLOQUEADO","phase":"COMPLETE","physical_installation":"DESPLEGADO",
          "initial_health":"VALIDADO_RUNTIME"}
PREVIOUS_RUN=52818079971
PREVIOUS_WORKFLOW_ID=474625614
PREVIOUS_ADMIT_JOB=163496543476
PREVIOUS_OBSERVE_JOB=163498000737
PREVIOUS_ARTIFACT=18268288314
PREVIOUS_ZIP_DIGEST="sha256:667b0a0c8dec9c6a0112c8a37a056d04af72f407807a36a86a81a62a7285f1b0"
PREVIOUS_MEMBER_SHA="35418ed5235b456f1857a553482ef645bc57c0f72fc844bde76816723e662a12"
PREVIOUS_FAILURE={"run_id":PREVIOUS_RUN,"workflow_id":PREVIOUS_WORKFLOW_ID,"run_attempt":1,"run_number":1,
 "source_sha":BASE_SOURCE,"source_tree":BASE_TREE,"conclusion":"failure",
 "admit_job_id":PREVIOUS_ADMIT_JOB,"admit_conclusion":"success","observe_job_id":PREVIOUS_OBSERVE_JOB,"observe_conclusion":"failure",
 "refresh_step":6,"refresh_conclusion":"success","observe_step":7,"observe_step_conclusion":"failure",
 "upload_step":8,"upload_conclusion":"success","artifact_id":PREVIOUS_ARTIFACT,"artifact_digest":PREVIOUS_ZIP_DIGEST,
 "artifact_bytes":635,"artifact_count":1,"member_sha256":PREVIOUS_MEMBER_SHA,
 "stage":"INSTALLED_SOURCE","run_created_at":"2026-12-30T18:56:35Z","run_started_at":"2026-12-30T18:56:35Z",
 "run_updated_at":"2026-12-30T19:01:17Z","observe_started_at":"2026-12-30T19:01:11Z","observe_completed_at":"2026-12-30T19:01:13Z",
 "upload_started_at":"2026-12-30T19:01:13Z","upload_completed_at":"2026-12-30T19:01:14Z"}

Hold=first.Hold
digest_row=first.digest_row

def need(ok,reason):
    if not ok:raise Hold("FCI_PROMOTE6_NAMESPACE_AUTHORITY_"+reason)

def expected_workflow():
    w=deepcopy(broad.expected_workflow());w["name"]=NAME
    for job in w["jobs"].values():
        for step in job["steps"]:
            if step.get("uses","").startswith("actions/checkout@"):
                old=step["with"]["path"];need(old in (".rc6-current-control",".rc6-current-historical"),"CHECKOUT")
                step["with"]["path"]={".rc6-current-control":".rc6-fci-promote6-control",
                                      ".rc6-current-historical":".rc6-fci-promote6-historical"}[old]
                if old==".rc6-current-historical":step["with"]["ref"]=BASE_SOURCE
            if "working-directory" in step:
                need(step["working-directory"]==".rc6-current-control","WORKDIR")
                step["working-directory"]=".rc6-fci-promote6-control"
            if step.get("run","").startswith("set -Eeuo pipefail\npython3 -B -m scripts.rc6_current_metadata_broad_workflow "):
                mode=step["run"].split()[-1];need(mode in ("admit","refresh","observe"),"MODE")
                step["run"]="set -Eeuo pipefail\npython3 -B -m scripts.rc6_fci_promote6_namespace_workflow "+mode+"\n"
                if mode=="refresh":
                    step["env"]={"GITHUB_TOKEN":"${{ github.token }}","RC6_FCI_PROMOTE6_ADMIT_PROOF":"${{ needs.admit.outputs.proof }}"}
    ad,ob=w["jobs"]["admit"],w["jobs"]["observe"]
    ad["name"]="Authenticate exact Promote6 physical failure and spent broad receipt"
    ad["steps"][-1]["with"].update({"name":"rc6-fci-promote6-admit-hold-${{ github.run_id }}-${{ github.run_attempt }}",
                           "path":"${{ runner.temp }}/rc6-fci-promote6-admit-hold.json"})
    ob["name"]="Fixed exact Promote6 FCI namespace metadata only"
    ob["steps"][-2]["name"]="Observe exact Promote6 FCI namespace without mutation"
    ob["steps"][-1]["with"].update({"name":"rc6-fci-promote6-${{ github.run_id }}-${{ github.run_attempt }}",
                           "path":"${{ runner.temp }}/rc6-fci-promote6.json"})
    return w

def validate_row(manifest,*,expected_revision_sha256,expected_broad_revision_sha256,
                 expected_v2_revision_sha256,managed_stage):
    need(managed_stage is True,"STAGE")
    prev=broad.validate_row(manifest,expected_revision_sha256=expected_broad_revision_sha256,
                            expected_v2_revision_sha256=expected_v2_revision_sha256,managed_stage=True)
    r=manifest.get(REVISION)
    required={"schema","role","source_stage","provenance_mode","workflow","scope","base_source_sha","base_source_tree",
              "previous_broad_revision_sha256","original","prior_failed_diagnostic","expected_pause_sha256","new_files_sha256",
              "first_attempt_only","one_shot",*FALSE_FIELDS}
    need(first._hex(expected_revision_sha256) and type(r) is dict and set(r)==required and
         digest_row(r)==expected_revision_sha256,"ROW")
    need(r["schema"]==SCHEMA and r["role"]==ROLE and r["source_stage"]=="CONFIGURED_MAIN"
         and r["provenance_mode"]=="GITHUB_MANAGED_V1" and r["workflow"]==WORKFLOW and r["scope"]==SCOPE
         and r["base_source_sha"]==BASE_SOURCE and r["base_source_tree"]==BASE_TREE
         and r["previous_broad_revision_sha256"]==expected_broad_revision_sha256
         and digest_row(r["original"])==digest_row(ORIGINAL)
         and digest_row(r["prior_failed_diagnostic"])==digest_row(PREVIOUS_FAILURE)
         and r["expected_pause_sha256"]==PAUSE_SHA==prev["expected_pause_sha256"]
         and r["first_attempt_only"] is True and r["one_shot"] is True
         and all(r[k] is False for k in FALSE_FIELDS),"SCOPE")
    need(type(r["new_files_sha256"]) is dict and set(r["new_files_sha256"])==NEW_PATHS
         and all(first._hex(x) for x in r["new_files_sha256"].values())
         and not NEW_PATHS&(set(prev["new_files_sha256"])|set(manifest[v2.REVISION]["new_files_sha256"])|
                            set(manifest[first.REVISION]["files_sha256"])),"PINS")
    return r

def verify_sources(root,manifest,row,*,yaml_load):
    # Global guard verifies all predecessor pins, including exact additive fixture transitions.
    # This narrow catalogue only declares new sources; it cannot replace predecessor policy.
    first.verify_source(root,{"files_sha256":row["new_files_sha256"]})
    need(digest_row(yaml_load(Path(root)/WORKFLOW))==digest_row(expected_workflow()),"WORKFLOW")
    need(FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],"LEGACY")

def catalog_extension(root,manifest,*,expected_revision_sha256,expected_broad_revision_sha256,
                      expected_v2_revision_sha256,managed_stage,yaml_load):
    path=Path(root)/WORKFLOW
    if REVISION not in manifest:
        need(not path.exists() and not path.is_symlink() and (not managed_stage or expected_revision_sha256 is None),"ROW_MISSING")
        return set()
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
                     expected_broad_revision_sha256=expected_broad_revision_sha256,
                     expected_v2_revision_sha256=expected_v2_revision_sha256,managed_stage=managed_stage)
    verify_sources(root,manifest,row,yaml_load=yaml_load)
    return {FILENAME}

def context(repo,phase):
    env=os.environ
    need(phase in ("admit","observe") and all(env.get(k)==v for k,v in ENV.items()) and env.get("GITHUB_JOB")==phase,"CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and source!=BASE_SOURCE and env.get("GITHUB_WORKFLOW_SHA")==source,"CONTROL")
    run=first._ids(env.get("GITHUB_RUN_ID"));need(run not in (admission.RUN,first.admission.RUN,v2.PREVIOUS_RUN,PREVIOUS_RUN),"RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",BASE_SOURCE+"^{tree}").decode().strip()==BASE_TREE
         and managed._git(repository,"merge-base",BASE_SOURCE,source).decode().strip()==BASE_SOURCE,"ANCESTRY")
    return repository,source,tree,run

# First-attempt GitHub API materialization can lag run start (observed +1s in
# Promote6). Preserve distinct endpoint timestamps; allow only this small,
# bounded first-attempt creation lag, not a different run's start or any drift.
FIRST_ATTEMPT_CREATION_LAG = timedelta(seconds=5)


def _lease_window(run,attempt):
    c,s=managed._timestamp(run["created_at"]),managed._timestamp(run["run_started_at"])
    ac,ast=managed._timestamp(attempt["created_at"]),managed._timestamp(attempt["run_started_at"])
    need(c<=s and c<=ac<=s+FIRST_ATTEMPT_CREATION_LAG
         and ast==s and attempt["run_started_at"]==run["run_started_at"],"LEASE_WINDOW")


def _identity(row,*,source,workflow_id,run_id):
    need(type(row) is dict and type(row.get("id")) is int and row["id"]==run_id
         and type(row.get("run_number")) is int and row["run_number"]==1
         and type(row.get("run_attempt")) is int and row["run_attempt"]==1
         and type(row.get("workflow_id")) is int and row["workflow_id"]==workflow_id
         and workflow_id not in (PREVIOUS_WORKFLOW_ID,v2.PREVIOUS_WORKFLOW_ID,474625616)
         and row.get("head_sha")==source and row.get("head_branch")=="main" and row.get("event")=="workflow_dispatch"
         and row.get("name")==NAME and rest._workflow_path_exact(row.get("path"),WORKFLOW,branch="main",sha=source)
         and managed._repo(row.get("repository")) and managed._repo(row.get("head_repository"))
         and managed._owner(row.get("actor")) and managed._owner(row.get("triggering_actor"))
         and row.get("status")=="in_progress" and "conclusion" in row and row["conclusion"] is None,"LEASE")
    managed._timestamp(row["created_at"]);managed._timestamp(row["run_started_at"])
    # Exact wire values, including precision, are part of the immutable lease.
    return {"created_at":row["created_at"],"run_started_at":row["run_started_at"]}

class _LeaseCapture(managed._Capture):
    @staticmethod
    def _pin(row,volatile):
        pin=managed._Capture._pin(row,volatile)
        # The predecessor capture excludes run_number; the final independent
        # reobservation must pin it too for this strict one-shot role.
        return digest_row({"identity_sha256":pin,"run_number":row.get("run_number")}) if volatile else pin


def observe_lease(client,repo,source,tree,run_id):
    cap=_LeaseCapture(client);managed._main(cap,repo,source,tree)
    workflow_id=managed._workflow(cap,repo,source,WORKFLOW,NAME)
    prefix=f"/actions/runs/{run_id}"
    list_path=managed.PREFIX+f"/actions/workflows/{workflow_id}/runs?per_page=100"
    def listed():
        x=client.get_json(list_path)
        need(type(x) is dict and type(x.get("total_count")) is int and x["total_count"]==1
             and type(x.get("workflow_runs")) is list and len(x["workflow_runs"])==1,"LEASE_SET")
        return x["workflow_runs"][0]
    def ident(x):return _identity(x,source=source,workflow_id=workflow_id,run_id=run_id)
    run_identity=ident(cap.get(prefix,volatile=True))
    attempt_identity=ident(cap.get(prefix+"/attempts/1",volatile=True))
    need(ident(listed())==run_identity,"LEASE_IDENTITY")
    _lease_window(run_identity,attempt_identity)
    for path,identity in ((prefix,run_identity),(prefix+"/attempts/1",attempt_identity)):
        need(ident(client.get_json(managed.PREFIX+path))==identity,"LEASE_DRIFT")
    need(ident(listed())==run_identity,"LEASE_DRIFT");cap.reobserve()
    return {"workflow_id":workflow_id,"run_id":run_id,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
            **run_identity,"attempt_created_at":attempt_identity["created_at"],"attempt_run_started_at":attempt_identity["run_started_at"]}

def prior_archive(raw):
    need(type(raw) is bytes and len(raw)==635 and "sha256:"+hashlib.sha256(raw).hexdigest()==PREVIOUS_ZIP_DIGEST,"PRIOR_ZIP")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        rows=z.infolist()
        need(len(rows)==1 and rows[0].filename=="rc6-current-broad.json","PRIOR_MEMBER")
        i=rows[0]
        need(not i.is_dir() and not i.flag_bits&1 and stat.S_IFMT(i.external_attr>>16) in (0,stat.S_IFREG)
             and i.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED) and i.file_size==754
             and 0<i.compress_size<=len(raw) and i.file_size<=rest.MAX_ZIP_EXPANSION_RATIO*i.compress_size,"PRIOR_MEMBER")
        spans=rest._strict_zip32_envelope(raw,z,rows)
        if i.compress_type==zipfile.ZIP_DEFLATED:rest._deflate_consumes_exact_zip_bytes(raw,*spans[i.filename],i.file_size)
        decoded=z.read(i.filename)
    need(hashlib.sha256(decoded).hexdigest()==PREVIOUS_MEMBER_SHA
         and decoded==prior_host.normalized(prior_host.host_hold("INSTALLED_SOURCE")),"PRIOR_FAILURE_WIRE")

def authenticate_previous_failure(client,repo):
    """Read exact terminal broad run, prior actor HOLD bytes; no reuse or relaunch."""
    cap=managed._Capture(client)
    workflow_id=managed._workflow(cap,repo,BASE_SOURCE,broad.WORKFLOW,broad.NAME)
    need(workflow_id==PREVIOUS_WORKFLOW_ID,"PRIOR_WORKFLOW")
    prefix=f"/actions/runs/{PREVIOUS_RUN}"
    run=cap.get(prefix);attempt=cap.get(prefix+"/attempts/1")
    listing=cap.get(f"/actions/workflows/{workflow_id}/runs?per_page=100")
    need(type(listing.get("total_count")) is int and listing["total_count"]==1
         and type(listing.get("workflow_runs")) is list and len(listing["workflow_runs"])==1,"PRIOR_COUNT")
    for r in (run,attempt,listing["workflow_runs"][0]):
        need(type(r) is dict and type(r.get("id")) is int and r["id"]==PREVIOUS_RUN
             and type(r.get("workflow_id")) is int and r["workflow_id"]==workflow_id
             and type(r.get("run_attempt")) is int and r["run_attempt"]==1
             and type(r.get("run_number")) is int and r["run_number"]==1
             and r.get("head_sha")==BASE_SOURCE and r.get("head_branch")=="main" and r.get("event")=="workflow_dispatch"
             and r.get("name")==broad.NAME and rest._workflow_path_exact(r.get("path"),broad.WORKFLOW,branch="main",sha=BASE_SOURCE)
             and managed._repo(r.get("repository")) and managed._repo(r.get("head_repository"))
             and managed._owner(r.get("actor")) and managed._owner(r.get("triggering_actor"))
             and r.get("status")=="completed" and r.get("conclusion")=="failure"
             and r.get("created_at")==PREVIOUS_FAILURE["run_created_at"]
             and r.get("run_started_at")==PREVIOUS_FAILURE["run_started_at"]
             and r.get("updated_at")==PREVIOUS_FAILURE["run_updated_at"],"PRIOR_RUN")
    start,end=managed._timestamp(run["run_started_at"]),managed._timestamp(run["updated_at"])
    j=cap.get(prefix+"/attempts/1/jobs?per_page=100")
    rows=j["jobs"]
    need(type(j.get("total_count")) is int and j["total_count"]==2 and type(rows) is list and len(rows)==2
         and {r.get("id") for r in rows}=={PREVIOUS_ADMIT_JOB,PREVIOUS_OBSERVE_JOB},"PRIOR_JOBS")
    jobs={r["id"]:r for r in rows};windows={}
    for id,name,conclusion in ((PREVIOUS_ADMIT_JOB,"Authenticate exact failed physical and preserved history receipt","success"),
            (PREVIOUS_OBSERVE_JOB,"Fixed current FCI BYMA T10 resources and retired metadata only","failure")):
        r=jobs[id];s,e=managed._timestamp(r["started_at"]),managed._timestamp(r["completed_at"])
        need(type(r.get("id")) is int and r["name"]==name and r.get("conclusion")==conclusion and r.get("status")=="completed"
             and type(r.get("run_id")) is int and r["run_id"]==PREVIOUS_RUN
             and type(r.get("run_attempt")) is int and r["run_attempt"]==1 and r.get("head_sha")==BASE_SOURCE
             and r.get("workflow_name")==broad.NAME and start<=s<=e<=end,"PRIOR_JOB")
        windows[id]=(s,e)
    need(windows[PREVIOUS_ADMIT_JOB][1]<=windows[PREVIOUS_OBSERVE_JOB][0],"PRIOR_JOB_ORDER")
    names=(("Refresh original and lease","success"),("Observe exact bound current metadata without mutation","failure"),
           ("Preserve sanitized metadata receipt only","success"))
    ad=admission._steps(jobs[PREVIOUS_ADMIT_JOB],(("Authenticate original and one-shot lease","success"),),windows[PREVIOUS_ADMIT_JOB])
    ob=admission._steps(jobs[PREVIOUS_OBSERVE_JOB],names,windows[PREVIOUS_OBSERVE_JOB])
    for num,(name,_) in zip((6,7,8),names):
        need(any(s["name"]==name and s["number"]==num for s in jobs[PREVIOUS_OBSERVE_JOB]["steps"]),"PRIOR_STEP")
    need(ob[names[1][0]]==(managed._timestamp(PREVIOUS_FAILURE["observe_started_at"]),managed._timestamp(PREVIOUS_FAILURE["observe_completed_at"]))
         and ob[names[2][0]]==(managed._timestamp(PREVIOUS_FAILURE["upload_started_at"]),managed._timestamp(PREVIOUS_FAILURE["upload_completed_at"])),"PRIOR_WINDOW")
    listing=cap.get(prefix+"/artifacts?per_page=100");detail=cap.get(f"/actions/artifacts/{PREVIOUS_ARTIFACT}")
    need(type(listing.get("total_count")) is int and listing["total_count"]==1 and len(listing["artifacts"])==1,"PRIOR_ARTIFACT_COUNT")
    aid,digest,size=rest._artifact_identity(listing,detail,name=f"rc6-current-broad-{PREVIOUS_RUN}-1",
                   sha=BASE_SOURCE,run_id=PREVIOUS_RUN,attempt_window=(start,end))
    link=detail["workflow_run"]
    need(aid==PREVIOUS_ARTIFACT and "sha256:"+digest==PREVIOUS_ZIP_DIGEST and size==635
         and ob[names[2][0]][0]<=managed._timestamp(detail["created_at"])<=managed._timestamp(detail["updated_at"])<=ob[names[2][0]][1]
         and type(link.get("repository_id")) is int and link["repository_id"]==managed.REPO_ID
         and type(link.get("head_repository_id")) is int and link["head_repository_id"]==managed.REPO_ID and link["head_branch"]=="main","PRIOR_ARTIFACT")
    prior_archive(client.get_zip(PREVIOUS_ARTIFACT));cap.reobserve()
    return deepcopy(PREVIOUS_FAILURE)

def authenticate(*,client,control_repository,historical_repository,manifest,expected_revision_sha256,
                 expected_broad_revision_sha256,expected_v2_revision_sha256,phase,yaml_load):
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,expected_broad_revision_sha256=expected_broad_revision_sha256,
                     expected_v2_revision_sha256=expected_v2_revision_sha256,managed_stage=True)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in first.HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run)
    failed=authenticate_previous_failure(client,repo)
    expected=admission.authenticate(client=client,repository=historical_repository,expected_pause_sha256=row["expected_pause_sha256"])
    need(digest_row(expected)==host.EXPECTED_BINDING_SHA256,"BINDING_DIGEST")
    need(observe_lease(client,repo,source,tree,run)==lease and authenticate_previous_failure(client,repo)==failed,"LEASE_DRIFT")
    proof={"schema":"rc6.fci-promote6-exact-one-shot-proof.v1","lease":lease,
           "prior_failed_diagnostic_sha256":digest_row(failed),"authority_revision_sha256":expected_revision_sha256,
           "expected_sha256":digest_row(expected),"mutation_authority":False,"automatic_go":False,"integral_audit_authority":False}
    return proof,expected

def verify_host_context(repository,row,expected,proof):
    _,source,tree,run=context(repository,"observe")
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and
         set(proof)=={"schema","lease","prior_failed_diagnostic_sha256","authority_revision_sha256","expected_sha256",
                      "mutation_authority","automatic_go","integral_audit_authority"}
         and proof["schema"]=="rc6.fci-promote6-exact-one-shot-proof.v1"
         and proof["prior_failed_diagnostic_sha256"]==digest_row(PREVIOUS_FAILURE)
         and proof["authority_revision_sha256"]==digest_row(row) and proof["expected_sha256"]==digest_row(expected)==host.EXPECTED_BINDING_SHA256
         and all(proof[k] is False for k in ("mutation_authority","automatic_go","integral_audit_authority")),"PROOF")
    lease=proof["lease"]
    need(type(lease) is dict and set(lease)=={"workflow_id","run_id","run_attempt","run_number","source_sha","source_tree","created_at","run_started_at",
                      "attempt_created_at","attempt_run_started_at"}
         and lease["source_sha"]==source and lease["source_tree"]==tree
         and type(lease["run_id"]) is int and lease["run_id"]==run and managed._id(lease["workflow_id"])
         and lease["workflow_id"] not in (PREVIOUS_WORKFLOW_ID,v2.PREVIOUS_WORKFLOW_ID,474625616)
         and type(lease["run_attempt"]) is int and lease["run_attempt"]==1 and type(lease["run_number"]) is int and lease["run_number"]==1,"LEASE")
    _lease_window(lease,{"created_at":lease["attempt_created_at"],"run_started_at":lease["attempt_run_started_at"]})

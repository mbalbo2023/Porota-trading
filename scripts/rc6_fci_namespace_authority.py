"""Exact one-shot authority for #323 FCI namespace metadata only."""
import hashlib
import json
import os
from pathlib import Path
import re
from scripts import rc6_managed_release as managed
from scripts import rc6_r163_trusted_postrun_byte_audit as rest
from scripts import rc6_fci_namespace_admission as admission

REVISION="github_managed_exact_fci_namespace_diagnostic_20261230"
ROLE=admission.ROLE
SCHEMA="rc6.github-managed-exact-fci-namespace-diagnostic.v1"
NAME="RC6 #323 FCI namespace diagnostic"
FILENAME="rc6-fci-namespace-diagnostic.yml"
WORKFLOW=".github/workflows/"+FILENAME
WORKFLOW_REF=managed.REPO+"/"+WORKFLOW+"@refs/heads/main"
MUTEX="rc6-unified-paper-deploy"
PREVIOUS="2ef355a6356f7e891aa195a6d735444e77e8170d369ce3f279046c6b4e221a85"
PREVIOUS_SCHEDULE="b1aa77e2ff47e30a73d64ca5daf89f2dd412867ddd9c0a5d348e709c86ad9545"
PRIOR_FILES={
 "tests/test_rc6_workflow_authority_guard.py":"3935e3c2b6e70e88893305bb0cc778eafefd2ccab9d5eb6c49970c7c10690d1c",
 "tests/test_rc6_control_provenance_canary.py":"e81588cfbb25d4a5c8b71fdcbcada621802bb937ef6b5720248ec15f1524d9c1",
}
SOURCE_FILES=frozenset({
 WORKFLOW,"scripts/rc6_fci_namespace_authority.py","scripts/rc6_fci_namespace_workflow.py",
 "scripts/rc6_fci_namespace_admission.py","scripts/rc6_fci_namespace_transport.py","scripts/rc6_fci_namespace_host.py",
 "scripts/rc6_fci_namespace_probe.py","scripts/rc6_droplet_identity_guard.py","scripts/porota_actions_host.py",
 "scripts/rc6_managed_release.py","scripts/rc6_r163_trusted_postrun_byte_audit.py","scripts/rc6_main_ci_scope.py",
 ".github/requirements-control-ci.txt","tests/test_rc6_fci_namespace_diagnostic.py",*PRIOR_FILES})
ORIGINAL={"source_sha":admission.SOURCE,"source_tree":admission.TREE,"promotion_run_id":admission.RUN,
          "promotion_run_attempt":1,"runtime_artifact_id":admission.ARTIFACT,"runtime_artifact_digest":admission.ZIP_DIGEST,
          "runtime_receipt_sha256":admission.RUNTIME_DIGEST,"host_procedure":"BLOQUEADO",
          "phase":"COMPLETE","physical_installation":"DESPLEGADO","initial_health":"VALIDADO_RUNTIME"}
FALSE_FIELDS={"automatic_go","release_authority","mutation_authority","runtime_authority","deletion_authority",
              "refresh_authority","archive_authority","artifact_admission","server_enforced_read_only"}
HOST_ALIASES={"DO_HOST":"RC6_PRODUCTION_HOST","DO_USER":"RC6_PRODUCTION_USER","DO_SSH_KEY":"RC6_PRODUCTION_SSH_KEY",
 "DO_KNOWN_HOSTS":"RC6_PRODUCTION_KNOWN_HOSTS","RC6_EXPECTED_DO_ID":"RC6_PRODUCTION_EXPECTED_DO_ID","RC6_EXPECTED_DO_REGION":"RC6_PRODUCTION_EXPECTED_DO_REGION"}
ENV={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","GITHUB_REPOSITORY":managed.REPO,
 "GITHUB_REPOSITORY_ID":str(managed.REPO_ID),"GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true",
 "GITHUB_EVENT_NAME":"workflow_dispatch","GITHUB_ACTOR":managed.OWNER,"GITHUB_TRIGGERING_ACTOR":managed.OWNER,
 "GITHUB_ACTOR_ID":str(managed.OWNER_ID),"GITHUB_RUN_ATTEMPT":"1","GITHUB_RUN_NUMBER":"1","GITHUB_WORKFLOW_REF":WORKFLOW_REF}

class Hold(ValueError):pass

def need(ok,reason):
    if not ok:raise Hold("FCI_NAMESPACE_AUTHORITY_"+reason)

def sha(raw):return hashlib.sha256(raw).hexdigest()

def digest_row(value):return sha(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode())

def _hex(v):return type(v) is str and re.fullmatch(r"[0-9a-f]{64}",v) is not None and v!="0"*64

def _ids(raw):
    need(type(raw) is str and re.fullmatch(r"[1-9][0-9]{0,18}",raw) and managed._id(int(raw)),"RUN")
    return int(raw)

def validate_row(row,*,expected_revision_sha256):
    keys={"schema","role","source_stage","provenance_mode","previous_revision_sha256","previous_schedule_revision_sha256","workflow",
          "original","expected_pause_sha256","files_sha256","prior_files_sha256","first_attempt_only","one_shot",*FALSE_FIELDS}
    need(_hex(expected_revision_sha256) and type(row) is dict and set(row)==keys and digest_row(row)==expected_revision_sha256
         and row["schema"]==SCHEMA and row["role"]==ROLE and row["source_stage"]=="CONFIGURED_MAIN"
         and row["provenance_mode"]=="GITHUB_MANAGED_V1" and row["previous_revision_sha256"]==PREVIOUS
         and row["previous_schedule_revision_sha256"]==PREVIOUS_SCHEDULE
         and row["workflow"]==WORKFLOW and row["original"]==ORIGINAL
         and all(type(row["original"][k]) is type(v) for k,v in ORIGINAL.items()) and _hex(row["expected_pause_sha256"])
         and row["one_shot"] is True and row["first_attempt_only"] is True and all(row[k] is False for k in FALSE_FIELDS)
         and row["prior_files_sha256"]==PRIOR_FILES and type(row["files_sha256"]) is dict
         and set(row["files_sha256"])==SOURCE_FILES and all(_hex(v) for v in row["files_sha256"].values())
         and all(row["files_sha256"][p]!=v for p,v in PRIOR_FILES.items()),"REVISION")
    return row

def effective_fixture_pins(manifest,old,*,expected_revision_sha256,managed_stage):
    if REVISION not in manifest:
        need(not managed_stage or expected_revision_sha256 is None,"ROW_MISSING");return old
    need(managed_stage,"SOURCE_STAGE")
    row=validate_row(manifest[REVISION],expected_revision_sha256=expected_revision_sha256)
    paths=set(old)&set(PRIOR_FILES)
    need(bool(paths) and all(old[p]==PRIOR_FILES[p] for p in paths),"PREVIOUS_FIXTURE")
    return {**old,**{p:row["files_sha256"][p] for p in paths}}

def verify_source(root,row):
    for name,pin in row["files_sha256"].items():
        path=Path(root)
        for part in Path(name).parts:path=path/part;need(not path.is_symlink(),"SOURCE")
        need(path.is_file() and 0<path.stat().st_size<=2*1024**2 and sha(path.read_bytes())==pin,"SOURCE")

def expected_workflow():
    e=lambda s:"${{ "+s+" }}"
    gate="github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && github.run_attempt == 1 && github.run_number == 1"
    read={"contents":"read","actions":"read"}
    checkout={"name":"Checkout exact protected diagnostic source","uses":"actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683","timeout-minutes":5,
              "with":{"ref":e("github.sha"),"path":".rc6-fci-control","fetch-depth":0,"persist-credentials":False}}
    history={"name":"Checkout exact historical physical source","uses":checkout["uses"],"timeout-minutes":5,
             "with":{"ref":admission.SOURCE,"path":".rc6-fci-historical","fetch-depth":0,"persist-credentials":False}}
    setup={"name":"Select reviewed Python","uses":"actions/setup-python@a26af69be951a213d495a4c3e4e4022e16d87065","timeout-minutes":3,"with":{"python-version":"3.12.16"}}
    deps={"name":"Install exact control lock","shell":"bash","working-directory":".rc6-fci-control","timeout-minutes":3,
          "run":"set -Eeuo pipefail\npython3 -B -c 'from pathlib import Path; from scripts.rc6_main_ci_scope import validate_control_deps; validate_control_deps(Path(\".\"))'\npython3 -m pip install --disable-pip-version-check -r .github/requirements-control-ci.txt\n"}
    def step(name,mode,env,timeout,**kw):
        return {"name":name,"shell":"bash","working-directory":".rc6-fci-control","timeout-minutes":timeout,"env":env,
                "run":"set -Eeuo pipefail\npython3 -B -m scripts.rc6_fci_namespace_workflow "+mode+"\n",**kw}
    common=[checkout,history,setup,deps]; token={"GITHUB_TOKEN":e("github.token")}
    return {"name":NAME,"on":{"workflow_dispatch":{}},"permissions":read,
            "concurrency":{"group":MUTEX,"cancel-in-progress":False},"jobs":{
              "admit":{"name":"Authenticate exact failed FCI physical receipt without host secrets","if":e(gate),"runs-on":"ubuntu-24.04","timeout-minutes":28,"permissions":read,
                       "outputs":{"proof":e("steps.admit.outputs.proof")},"steps":[*common,step("Authenticate original and one-shot lease","admit",token,8,id="admit")]},
              "observe":{"name":"Fixed namespace metadata only","needs":"admit","if":e(gate+" && needs.admit.result == 'success'"),"runs-on":"ubuntu-24.04","timeout-minutes":30,
                         "permissions":read,"environment":"production","steps":[*common,step("Refresh original and lease","refresh",{**token,"RC6_FCI_ADMIT_PROOF":e("needs.admit.outputs.proof")},8),
                         step("Observe exact FCI namespace without mutation","observe",{k:e("secrets."+v) for k,v in HOST_ALIASES.items()},4),
                         {"name":"Preserve sanitized metadata receipt only","if":"always()","uses":"actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02","timeout-minutes":3,
                          "with":{"name":"rc6-fci-namespace-${{ github.run_id }}-${{ github.run_attempt }}","path":"${{ runner.temp }}/rc6-fci-namespace.json","if-no-files-found":"error","retention-days":7}}]}}}

def catalog_extension(root,manifest,*,expected_revision_sha256,managed_stage,yaml_load):
    workflow=Path(root)/WORKFLOW
    if REVISION not in manifest:
        need((not managed_stage or expected_revision_sha256 is None) and not workflow.exists() and not workflow.is_symlink(),"UNREVIEWED_WORKFLOW")
        return set()
    need(managed_stage,"SOURCE_STAGE")
    row=validate_row(manifest[REVISION],expected_revision_sha256=expected_revision_sha256)
    need(digest_row(manifest["github_managed_predeploy_schedule_diagnostic_successor_20261230"])==PREVIOUS_SCHEDULE,"SCHEDULE_PREDECESSOR")
    need(FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],"LEGACY_CATALOG")
    verify_source(root,row)
    need(digest_row(yaml_load(workflow))==digest_row(expected_workflow()),"WORKFLOW")
    return {FILENAME}

def context(repo,phase):
    env=os.environ
    need(all(env.get(k)==v for k,v in ENV.items()) and env.get("GITHUB_JOB")==phase,"CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and env.get("GITHUB_WORKFLOW_SHA")==source and source!=admission.SOURCE,"CONTROL")
    run=_ids(env.get("GITHUB_RUN_ID"));need(run!=admission.RUN,"RUN")
    repository,tree=managed._checkout(repo,source)
    return repository,source,tree,run
def _run_identity(record, *, source, workflow_id, run_id):
    need(type(record) is dict and type(record.get("id")) is int and record["id"]==run_id
         and type(record.get("run_number")) is int and record["run_number"]==1
         and type(record.get("run_attempt")) is int and record["run_attempt"]==1
         and type(record.get("workflow_id")) is int and record["workflow_id"]==workflow_id
         and record.get("head_sha")==source and record.get("head_branch")=="main"
         and record.get("event")=="workflow_dispatch" and record.get("name")==NAME
         and rest._workflow_path_exact(record.get("path"),WORKFLOW,branch="main",sha=source)
         and managed._repo(record.get("repository")) and managed._repo(record.get("head_repository"))
         and managed._owner(record.get("actor")) and managed._owner(record.get("triggering_actor"))
         and record.get("status")=="in_progress" and record.get("conclusion") is None,
         "ONE_SHOT_RUN_IDENTITY")
    created, started=managed._timestamp(record["created_at"]),managed._timestamp(record["run_started_at"])
    need(created<=started,"ONE_SHOT_RUN_WINDOW")
    return {"created_at":created.isoformat(),"run_started_at":started.isoformat()}


def _observe_lease(client, repository, source, tree, run_id):
    # Read exact workflow runs, not an unchecked caller-selected query. A
    # bounded one-shot must never be inferred from a truncated/paginated list.
    capture=managed._Capture(client)
    managed._main(capture,repository,source,tree)
    workflow_id=managed._workflow(capture,repository,source,WORKFLOW,NAME)
    prefix=f"/actions/runs/{run_id}"
    run=capture.get(prefix,volatile=True)
    attempt=capture.get(prefix+"/attempts/1",volatile=True)
    list_path=managed.PREFIX+f"/actions/workflows/{workflow_id}/runs?per_page=100"
    def listed():
        listing=client.get_json(list_path)
        need(type(listing) is dict,"ONE_SHOT_RUN_SET")
        rows=listing.get("workflow_runs")
        need(type(listing.get("total_count")) is int and listing["total_count"]==1
             and type(rows) is list and len(rows)==1, "ONE_SHOT_RUN_SET")
        return rows[0]
    identities=[_run_identity(x,source=source,workflow_id=workflow_id,run_id=run_id) for x in (run,attempt,listed())]
    need(identities[0]==identities[1]==identities[2], "ONE_SHOT_RUN_WINDOW")
    # Re-query exact lease, including run_number (the existing managed
    # volatile projection does not include that field).
    for endpoint in (prefix,prefix+"/attempts/1"):
        row=client.get_json(managed.PREFIX+endpoint)
        need(_run_identity(row,source=source,workflow_id=workflow_id,run_id=run_id)==identities[0],
             "ONE_SHOT_REOBSERVE")
    need(_run_identity(listed(),source=source,workflow_id=workflow_id,run_id=run_id)==identities[0],
         "ONE_SHOT_REOBSERVE")
    capture.reobserve()
    return {"workflow_id":workflow_id,"run_id":run_id,"run_attempt":1,"run_number":1,
            "source_sha":source,"source_tree":tree,**identities[0]}



def authenticate(*,client,control_repository,historical_repository,row,expected_revision_sha256,phase):
    validate_row(row,expected_revision_sha256=expected_revision_sha256)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase);verify_source(repo,row)
    lease=_observe_lease(client,repo,source,tree,run)
    expected=admission.authenticate(client=client,repository=historical_repository,expected_pause_sha256=row["expected_pause_sha256"])
    need(_observe_lease(client,repo,source,tree,run)==lease,"LEASE_DRIFT")
    proof={"schema":"rc6.fci-exact-one-shot-proof.v1","lease":lease,
           "authority_revision_sha256":expected_revision_sha256,"expected_sha256":digest_row(expected),
           "mutation_authority":False,"automatic_go":False}
    return proof,expected

def verify_host_context(repository,row,expected,proof):
    _,source,tree,run=context(repository,"observe")
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and set(proof)=={"schema","lease","authority_revision_sha256","expected_sha256","mutation_authority","automatic_go"}
         and proof["schema"]=="rc6.fci-exact-one-shot-proof.v1" and proof["authority_revision_sha256"]==digest_row(row)
         and proof["expected_sha256"]==digest_row(expected) and proof["mutation_authority"] is False and proof["automatic_go"] is False,"PROOF")
    lease=proof["lease"]
    need(type(lease) is dict and lease["source_sha"]==source and lease["source_tree"]==tree and lease["run_id"]==run
         and type(lease["run_attempt"]) is int and lease["run_attempt"]==1 and type(lease["run_number"]) is int and lease["run_number"]==1,"LEASE")

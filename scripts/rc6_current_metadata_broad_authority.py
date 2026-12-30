"""Distinct one-shot current metadata source authority, never deploy/audit GO."""
import json
import os
from pathlib import Path
from copy import deepcopy
from scripts import rc6_fci_namespace_authority as first
from scripts import rc6_fci_namespace_authority_v2 as v2
from scripts import rc6_fci_namespace_admission as admission
from scripts import rc6_managed_release as managed
from scripts import rc6_failed_physical_current_metadata_producer as producer
from scripts import rc6_current_metadata_broad_host as host

REVISION="github_managed_exact_broad_current_metadata_diagnostic_20261230"
SCHEMA="rc6.github-managed-exact-broad-current-metadata-diagnostic.v1"
ROLE=host.ROLE
NAME="RC6 #323 broad current metadata diagnostic"
FILENAME="rc6-current-metadata-broad-diagnostic.yml"
WORKFLOW=".github/workflows/"+FILENAME
WORKFLOW_REF=managed.REPO+"/"+WORKFLOW+"@refs/heads/main"
ENV={**v2.ENV,"GITHUB_WORKFLOW_REF":WORKFLOW_REF}
SCOPE=["EXACT_PHYSICAL_BINDING","FCI_NAMESPACE_METADATA_ONLY","BYMA_HOURS_CALENDAR_PERSISTED_METADATA","SCHEDULED_T10_PERSISTED_METADATA",
       "BYMA_REFERENCE_STAGING_METADATA","CONFIGURED_AND_EFFECTIVE_ROLE_CGROUP_METADATA","RETIRED_NON_COLD2_V3_METADATA_CENSUS_MAXIMA"]
FALSE_FIELDS=v2.FALSE_FIELDS|{"historical_hash_custody","retired_reclaim_authority","timer_mutation_authority",
                             "host_utilization_authority","worker_liveness_authority"}
NEW_PATHS=frozenset({WORKFLOW,
    "scripts/rc6_current_metadata_broad_authority.py","scripts/rc6_current_metadata_broad_workflow.py",
    "scripts/rc6_current_metadata_broad_host.py","scripts/rc6_current_metadata_broad_receiver.py",
    "scripts/rc6_current_metadata_broad_transport.py","scripts/rc6_failed_physical_current_metadata.py",
    "scripts/rc6_failed_physical_current_metadata_producer.py","scripts/rc6_retired_v3_metadata_census_max.py",
    "tests/test_rc6_current_metadata_broad.py","tests/test_rc6_current_metadata_broad_authority.py"})
HISTORY={**producer.RETIREMENT,"inventory":dict(producer.INVENTORY)}
Hold=first.Hold
digest_row=first.digest_row

def need(ok,reason):
    if not ok:raise Hold("CURRENT_METADATA_BROAD_AUTHORITY_"+reason)

def expected_workflow():
    w=json.loads(json.dumps(v2.expected_workflow()));w["name"]=NAME
    for job in w["jobs"].values():
        for step in job["steps"]:
            if step.get("uses","").startswith("actions/checkout@"):
                step["with"]["path"]={".rc6-fci-v2-control":".rc6-current-control",
                                      ".rc6-fci-v2-historical":".rc6-current-historical"}[step["with"]["path"]]
            if "working-directory" in step:
                need(step["working-directory"]==".rc6-fci-v2-control","WORKDIR")
                step["working-directory"]=".rc6-current-control"
            if step.get("run","").startswith("set -Eeuo pipefail\npython3 -B -m scripts.rc6_fci_namespace_workflow_v2 "):
                mode=step["run"].split()[-1];need(mode in ("admit","refresh","observe"),"MODE")
                step["run"]="set -Eeuo pipefail\npython3 -B -m scripts.rc6_current_metadata_broad_workflow "+mode+"\n"
                if mode=="refresh":
                    step["env"]={"GITHUB_TOKEN":"${{ github.token }}","RC6_CURRENT_BROAD_ADMIT_PROOF":"${{ needs.admit.outputs.proof }}"}
    ad,ob=w["jobs"]["admit"],w["jobs"]["observe"]
    ad["name"]="Authenticate exact failed physical and preserved history receipt"
    ad["steps"][-1]["with"].update({"name":"rc6-current-broad-admit-hold-${{ github.run_id }}-${{ github.run_attempt }}",
                                    "path":"${{ runner.temp }}/rc6-current-broad-admit-hold.json"})
    ob["name"]="Fixed current FCI BYMA T10 resources and retired metadata only"
    ob["steps"][-2]["name"]="Observe exact bound current metadata without mutation"
    ob["steps"][-1]["with"].update({"name":"rc6-current-broad-${{ github.run_id }}-${{ github.run_attempt }}",
                                    "path":"${{ runner.temp }}/rc6-current-broad.json"})
    return w

def validate_row(manifest,*,expected_revision_sha256,expected_v2_revision_sha256,managed_stage):
    need(managed_stage is True,"STAGE")
    v=v2.validate_row(manifest,expected_revision_sha256=expected_v2_revision_sha256,managed_stage=True)
    r=manifest.get(REVISION)
    required={"schema","role","source_stage","provenance_mode","workflow","scope","base_source_sha","base_source_tree",
              "previous_fci_revision_sha256","previous_fci_v2_revision_sha256","previous_schedule_revision_sha256","original",
              "prior_failed_diagnostic","historical_retired_declaration","expected_pause_sha256","new_files_sha256",
              "first_attempt_only","one_shot",*FALSE_FIELDS}
    need(first._hex(expected_revision_sha256) and type(r) is dict and set(r)==required and
         digest_row(r)==expected_revision_sha256,"ROW")
    need(r["schema"]==SCHEMA and r["role"]==ROLE and r["source_stage"]=="CONFIGURED_MAIN"
         and r["provenance_mode"]=="GITHUB_MANAGED_V1" and r["workflow"]==WORKFLOW and r["scope"]==SCOPE
         and r["base_source_sha"]==v2.BASE_SOURCE and r["base_source_tree"]==v2.BASE_TREE
         and r["previous_fci_revision_sha256"]==v2.FCI_PIN and r["previous_fci_v2_revision_sha256"]==expected_v2_revision_sha256
         and r["previous_schedule_revision_sha256"]==v2.SCHEDULE_PIN and r["original"]==v2.ORIGINAL
         and all(type(r["original"][k]) is type(x) for k,x in v2.ORIGINAL.items())
         and r["prior_failed_diagnostic"]==v2.PREVIOUS_FAILURE
         and all(type(r["prior_failed_diagnostic"][k]) is type(x) for k,x in v2.PREVIOUS_FAILURE.items())
         and r["historical_retired_declaration"]==HISTORY and
         digest_row(r["historical_retired_declaration"])==digest_row(HISTORY)
         and r["expected_pause_sha256"]==v["expected_pause_sha256"]
         and r["first_attempt_only"] is True and r["one_shot"] is True
         and all(r[k] is False for k in FALSE_FIELDS),"NARROW_SCOPE")
    need(type(r["new_files_sha256"]) is dict and set(r["new_files_sha256"])==NEW_PATHS
         and all(first._hex(x) for x in r["new_files_sha256"].values())
         and not NEW_PATHS&set(v["new_files_sha256"]),"SOURCE_PINS")
    return r

def verify_sources(root,manifest,row,*,expected_v2_revision_sha256,yaml_load):
    v=v2.validate_row(manifest,expected_revision_sha256=expected_v2_revision_sha256,managed_stage=True)
    v2.verify_sources(root,manifest,v,yaml_load=yaml_load)
    first.verify_source(root,{"files_sha256":row["new_files_sha256"]})
    need(digest_row(yaml_load(Path(root)/WORKFLOW))==digest_row(expected_workflow()),"WORKFLOW")
    need(FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],"LEGACY_CATALOG")

def catalog_extension(root,manifest,*,expected_revision_sha256,expected_v2_revision_sha256,managed_stage,yaml_load):
    path=Path(root)/WORKFLOW
    if REVISION not in manifest:
        need(not path.exists() and not path.is_symlink() and (not managed_stage or expected_revision_sha256 is None),"ROW_MISSING")
        return set()
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
                     expected_v2_revision_sha256=expected_v2_revision_sha256,managed_stage=managed_stage)
    verify_sources(root,manifest,row,expected_v2_revision_sha256=expected_v2_revision_sha256,yaml_load=yaml_load)
    return {FILENAME}

def context(repo,phase):
    env=os.environ
    need(phase in ("admit","observe") and all(env.get(k)==v for k,v in ENV.items()) and env.get("GITHUB_JOB")==phase,"CONTEXT")
    source=env.get("GITHUB_SHA")
    need(managed._sha(source) and source not in (v2.BASE_SOURCE,admission.SOURCE) and env.get("GITHUB_WORKFLOW_SHA")==source,"CONTROL")
    run=first._ids(env.get("GITHUB_RUN_ID"));need(run not in (admission.RUN,v2.PREVIOUS_RUN),"RUN")
    repository,tree=managed._checkout(repo,source)
    need(managed._git(repository,"rev-parse",v2.BASE_SOURCE+"^{tree}").decode().strip()==v2.BASE_TREE
         and managed._git(repository,"merge-base",v2.BASE_SOURCE,source).decode().strip()==v2.BASE_SOURCE,"ANCESTRY")
    return repository,source,tree,run

def _identity(row,*,source,workflow_id,run_id):
    need(type(row) is dict and type(row.get("id")) is int and row["id"]==run_id
         and type(row.get("run_number")) is int and row["run_number"]==1
         and type(row.get("run_attempt")) is int and row["run_attempt"]==1
         and type(row.get("workflow_id")) is int and row["workflow_id"]==workflow_id
         and row.get("head_sha")==source and row.get("head_branch")=="main" and row.get("event")=="workflow_dispatch"
         and row.get("name")==NAME and first.rest._workflow_path_exact(row.get("path"),WORKFLOW,branch="main",sha=source)
         and managed._repo(row.get("repository")) and managed._repo(row.get("head_repository"))
         and managed._owner(row.get("actor")) and managed._owner(row.get("triggering_actor"))
         and row.get("status")=="in_progress" and row.get("conclusion") is None,"LEASE")
    c,s=managed._timestamp(row["created_at"]),managed._timestamp(row["run_started_at"])
    need(c<=s,"LEASE_WINDOW")
    # Both timestamps came from the strict GitHub UTC parser. Keep that same
    # Z-only wire contract for the downstream host verifier, not +00:00.
    return {"created_at":c.isoformat().replace("+00:00","Z"),
            "run_started_at":s.isoformat().replace("+00:00","Z")}

def observe_lease(client,repository,source,tree,run_id):
    cap=managed._Capture(client);managed._main(cap,repository,source,tree)
    workflow_id=managed._workflow(cap,repository,source,WORKFLOW,NAME)
    need(workflow_id!=v2.PREVIOUS_WORKFLOW_ID,"LEASE_SCOPE")
    prefix=f"/actions/runs/{run_id}"
    list_path=managed.PREFIX+f"/actions/workflows/{workflow_id}/runs?per_page=100"
    def listed():
        x=client.get_json(list_path)
        need(type(x) is dict and type(x.get("total_count")) is int and x["total_count"]==1
             and type(x.get("workflow_runs")) is list and len(x["workflow_runs"])==1,"LEASE_SET")
        return x["workflow_runs"][0]
    def ident(x):return _identity(x,source=source,workflow_id=workflow_id,run_id=run_id)
    a,b,c=ident(cap.get(prefix,volatile=True)),ident(cap.get(prefix+"/attempts/1",volatile=True)),ident(listed())
    need(a==b==c,"LEASE_IDENTITY")
    for path in (prefix,prefix+"/attempts/1"):need(ident(client.get_json(managed.PREFIX+path))==a,"LEASE_DRIFT")
    need(ident(listed())==a,"LEASE_DRIFT");cap.reobserve()
    return {"workflow_id":workflow_id,"run_id":run_id,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,**a}

class _OriginalOnly:
    """Capture exactly the raw ZIP already requested by the existing binder.
    No second download, no logging or caller-selected artifact.
    """
    def __init__(self,client):self.client=client;self.raw=None
    def get_json(self,path):return self.client.get_json(path)
    def get_zip(self,artifact_id):
        need(type(artifact_id) is int and artifact_id==admission.ARTIFACT and self.raw is None,"ORIGINAL_ARTIFACT")
        self.raw=self.client.get_zip(artifact_id);return self.raw

def authenticate_original_and_retired(client,repository,expected_pause_sha256):
    proxy=_OriginalOnly(client)
    expected=admission.authenticate(client=proxy,repository=repository,expected_pause_sha256=expected_pause_sha256)
    raw,_=admission.archive(proxy.raw)
    need(first.sha(raw)==admission.RUNTIME_DIGEST,"ORIGINAL_HASH")
    from scripts import porota_actions_host as receipt
    actual=producer.historical_declaration(receipt.decode_receipt(raw))
    need(digest_row(actual)==digest_row(HISTORY),"HISTORICAL_DECLARATION")
    return expected,actual

def authenticate(*,client,control_repository,historical_repository,manifest,expected_revision_sha256,
                 expected_v2_revision_sha256,phase,yaml_load):
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,
                     expected_v2_revision_sha256=expected_v2_revision_sha256,managed_stage=True)
    need(not any(os.environ.get(k) or os.environ.get(v) for k,v in first.HOST_ALIASES.items()),"EARLY_CREDENTIAL")
    repo,source,tree,run=context(control_repository,phase)
    verify_sources(repo,manifest,row,expected_v2_revision_sha256=expected_v2_revision_sha256,yaml_load=yaml_load)
    lease=observe_lease(client,repo,source,tree,run)
    failed=v2.authenticate_previous_failure(client,repo)
    expected,historical=authenticate_original_and_retired(client,historical_repository,row["expected_pause_sha256"])
    need(observe_lease(client,repo,source,tree,run)==lease and v2.authenticate_previous_failure(client,repo)==failed,"LEASE_DRIFT")
    proof={"schema":"rc6.broad-current-exact-one-shot-proof.v1","lease":lease,
           "prior_failed_diagnostic_sha256":digest_row(failed),"historical_retired_declaration_sha256":digest_row(historical),
           "authority_revision_sha256":expected_revision_sha256,"expected_sha256":digest_row(expected),
           "mutation_authority":False,"automatic_go":False,"integral_audit_authority":False}
    return proof,expected

def verify_host_context(repository,row,expected,proof):
    _,source,tree,run=context(repository,"observe")
    need(not os.environ.get("GITHUB_TOKEN") and type(proof) is dict and
         set(proof)=={"schema","lease","prior_failed_diagnostic_sha256","historical_retired_declaration_sha256",
                      "authority_revision_sha256","expected_sha256","mutation_authority","automatic_go","integral_audit_authority"}
         and proof["schema"]=="rc6.broad-current-exact-one-shot-proof.v1"
         and proof["prior_failed_diagnostic_sha256"]==digest_row(v2.PREVIOUS_FAILURE)
         and proof["historical_retired_declaration_sha256"]==digest_row(HISTORY)
         and proof["authority_revision_sha256"]==digest_row(row) and proof["expected_sha256"]==digest_row(expected)
         and all(proof[k] is False for k in ("mutation_authority","automatic_go","integral_audit_authority")),"PROOF")
    lease=proof["lease"];need(type(lease) is dict and set(lease)=={"workflow_id","run_id","run_attempt","run_number",
         "source_sha","source_tree","created_at","run_started_at"} and lease["source_sha"]==source and lease["source_tree"]==tree
         and type(lease["run_id"]) is int and lease["run_id"]==run and managed._id(lease["workflow_id"])
         and lease["workflow_id"]!=v2.PREVIOUS_WORKFLOW_ID and type(lease["run_attempt"]) is int and lease["run_attempt"]==1
         and type(lease["run_number"]) is int and lease["run_number"]==1
         and managed._timestamp(lease["created_at"])<=managed._timestamp(lease["run_started_at"]),"LEASE")

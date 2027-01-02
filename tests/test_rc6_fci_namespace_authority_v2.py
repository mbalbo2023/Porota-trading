"""Distinct one-shot successor authority; synthetic REST only, no host/dispatch."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from scripts import rc6_fci_namespace_authority_v2 as a
from scripts import rc6_workflow_authority_guard as guard

ROOT=Path(__file__).resolve().parents[1]
def manifest():return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())

def test_exact_current_and_two_immutable_predecessor_rows():
    m=manifest();r=a.validate_row(m,expected_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
    f,s=a.predecessor_rows(m)
    assert a.digest_row(f)==a.FCI_PIN and a.digest_row(s)==a.SCHEDULE_PIN
    assert r["prior_fixture_sha256"]==a.PRIOR_FIXTURES
    assert r["prior_failed_diagnostic"]==a.PREVIOUS_FAILURE
    # The old row remains authoritative for spent-source bytes only; the new
    # source carries an explicit transition, verified independently below.
    with pytest.raises(a.Hold):a.verify_sources(ROOT,m,r,yaml_load=guard._yaml)
    # A386's immutable older source pins must reject the new current fixture bytes.
    with pytest.raises(a.Hold):
        guard.a386_custody.catalog_extensions(ROOT,m,expected_revision_sha256=guard.A386_CUSTODY_REVISION_SHA256,
            expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
            expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
            managed_stage=True,yaml_load=guard._yaml)
    with pytest.raises(a.Hold):
        guard.ancestor_catalog_custody.catalog_extensions(ROOT,m,yaml_load=guard._yaml,
            **guard._ancestor_custody_validation(managed=True))
    names,_=guard._root_storage_pre_repair_catalog_extensions(ROOT,m,managed=True,
        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))
    assert names=={a.previous.FILENAME,a.FILENAME}
    assert guard.verify(ROOT)["catalog_size"]==22

@pytest.mark.parametrize("key,value",[
    ("role","RELEASE"),("source_stage","SOURCE_BRIDGE_HOLD"),("workflow",a.previous.WORKFLOW),
    ("one_shot",False),("first_attempt_only",1),("scope",a.SCOPE+["RETIRED_DELETE"]),
    ("base_source_sha","2"*40),("expected_pause_sha256","2"*64),
    ("previous_fci_revision_sha256","2"*64),("previous_schedule_revision_sha256","2"*64),
    *((k,True) for k in a.FALSE_FIELDS),
])
def test_re_pinned_invalid_role_rejected(key,value):
    m=manifest();r=m[a.REVISION];r[key]=value
    with pytest.raises(a.Hold):a.validate_row(m,expected_revision_sha256=a.digest_row(r),managed_stage=True)

def test_deny_drift_in_prior_failure_pins_stage_and_source_set():
    for mutate in (
        lambda m:m[a.previous.REVISION].update(one_shot=False),
        lambda m:m[a.SCHEDULE_REV].update(automatic_go=True),
        lambda m:m[a.REVISION]["prior_failed_diagnostic"].update(run_attempt=2),
        lambda m:m[a.REVISION]["prior_failed_diagnostic"].update(artifact_count=1),
        lambda m:m[a.REVISION]["prior_fixture_sha256"].update({"tests/x.py":"a"*64}),
        lambda m:m[a.REVISION]["new_files_sha256"].pop(a.WORKFLOW),
        lambda m:m[a.REVISION]["new_files_sha256"].update({"arbitrary.py":"a"*64}),
    ):
        m=manifest();mutate(m)
        with pytest.raises(a.Hold):a.validate_row(m,expected_revision_sha256=a.digest_row(m[a.REVISION]),managed_stage=True)
    m=manifest();r=m[a.REVISION]
    with pytest.raises(a.Hold):a.validate_row(m,expected_revision_sha256=a.digest_row(r),managed_stage=False)
    with pytest.raises(a.Hold):a.validate_row(m,expected_revision_sha256=None,managed_stage=True)
    p=next(iter(a.PRIOR_FIXTURES))
    old={p:a.PRIOR_FIXTURES[p],"untouched":"b"*64};snapshot=old.copy()
    assert a.effective_fixture_pins(old,r)=={p:r["current_fixture_sha256"][p],"untouched":"b"*64}
    assert old==snapshot
    with pytest.raises(a.Hold):a.effective_fixture_pins({p:"0"*64},r)

def test_exact_workflow_no_early_secret_no_token_on_observe_only_new_scope():
    w=a.expected_workflow()
    assert w["on"]=={"workflow_dispatch":{}} and w["concurrency"]==a.previous.expected_workflow()["concurrency"]
    assert w["name"]!=a.previous.NAME
    ad,ob=w["jobs"]["admit"],w["jobs"]["observe"]
    assert "github.run_number == 1" in ad["if"] and "github.run_attempt == 1" in ob["if"]
    assert ad["steps"][-2]["env"]=={"GITHUB_TOKEN":"${{ github.token }}"}
    assert set(ob["steps"][-2]["env"])==set(a.previous.HOST_ALIASES)
    assert ad["steps"][-1]["if"]=="failure()"
    assert ob["steps"][-1]["if"]=="always()"
    assert "rc6_fci_namespace_workflow_v2 observe" in ob["steps"][-2]["run"]

def _prior_rest():
    x=a.PREVIOUS_FAILURE
    base="/actions/runs/"+str(a.PREVIOUS_RUN)
    repo={"full_name":a.managed.REPO,"id":a.managed.REPO_ID}
    owner={"login":a.managed.OWNER,"id":a.managed.OWNER_ID}
    run={"id":a.PREVIOUS_RUN,"workflow_id":a.PREVIOUS_WORKFLOW_ID,"run_number":1,"run_attempt":1,
         "head_sha":a.BASE_SOURCE,"head_branch":"main","event":"workflow_dispatch","name":a.previous.NAME,
         "path":a.previous.WORKFLOW,"repository":repo,"head_repository":repo,"actor":owner,"triggering_actor":owner,
         "status":"completed","conclusion":"failure","created_at":x["run_created_at"],
         "run_started_at":x["run_started_at"],"updated_at":x["run_updated_at"]}
    def step(num,name,status,**kw):
        return {"number":num,"name":name,"status":"completed","conclusion":status,**kw}
    def job(id,name,conclusion,steps):
        return {"id":id,"name":name,"run_id":a.PREVIOUS_RUN,"run_attempt":1,"head_sha":a.BASE_SOURCE,
                "workflow_name":a.previous.NAME,"status":"completed","conclusion":conclusion,"steps":steps}
    ad=job(a.PREVIOUS_ADMIT_JOB,"Authenticate exact failed FCI physical receipt without host secrets","success",
           [step(6,"Authenticate original and one-shot lease","success")])
    ob=job(a.PREVIOUS_OBSERVE_JOB,"Fixed namespace metadata only","failure",[
           step(6,"Refresh original and lease","success"),step(7,"Observe exact FCI namespace without mutation","failure",
                started_at=x["observe_started_at"],completed_at=x["observe_completed_at"]),
           step(8,"Preserve sanitized metadata receipt only","failure")])
    return {base:run,base+"/attempts/1":deepcopy(run),
            f"/actions/workflows/{a.PREVIOUS_WORKFLOW_ID}/runs?per_page=100":{"total_count":1,"workflow_runs":[deepcopy(run)]},
            base+"/attempts/1/jobs?per_page=20":{"total_count":2,"jobs":[ad,ob]},
            base+"/artifacts?per_page=20":{"total_count":0,"artifacts":[]}}

class REST:
    def __init__(self,r):self.r=r
    def get_json(self,p):return deepcopy(self.r[p.removeprefix(a.managed.PREFIX)])

def test_prior_failed_run_exact_and_no_artifact_or_replay():
    with patch.object(a.managed,"_workflow",return_value=a.PREVIOUS_WORKFLOW_ID):
        assert a.authenticate_previous_failure(REST(_prior_rest()),ROOT)==a.PREVIOUS_FAILURE
        for defect in ("attempt","artifact","step","duplicate"):
            r=_prior_rest();pr="/actions/runs/"+str(a.PREVIOUS_RUN)
            if defect=="attempt":r[pr+"/attempts/1"]["run_attempt"]=2
            if defect=="artifact":r[pr+"/artifacts?per_page=20"]["total_count"]=1
            if defect=="step":r[pr+"/attempts/1/jobs?per_page=20"]["jobs"][1]["steps"][1]["conclusion"]="success"
            if defect=="duplicate":r[f"/actions/workflows/{a.PREVIOUS_WORKFLOW_ID}/runs?per_page=100"]["total_count"]=2
            with pytest.raises(a.Hold):a.authenticate_previous_failure(REST(r),ROOT)

def test_new_lease_distinct_workflow_no_prior_run_or_attempt():
    old=_prior_rest()[f"/actions/runs/{a.PREVIOUS_RUN}"]
    src="d"*40;wid=1234;rid=99999
    x={**old,"id":rid,"workflow_id":wid,"name":a.NAME,"path":a.WORKFLOW,
       "head_sha":src,"status":"in_progress","conclusion":None}
    assert "created_at" in a._identity(x,source=src,workflow_id=wid,run_id=rid)
    for k,v in (("name",a.previous.NAME),("path",a.previous.WORKFLOW),
                ("run_attempt",2),("run_number",2),("run_number",True),("status","completed")):
        with pytest.raises(a.Hold):a._identity({**x,k:v},source=src,workflow_id=wid,run_id=rid)

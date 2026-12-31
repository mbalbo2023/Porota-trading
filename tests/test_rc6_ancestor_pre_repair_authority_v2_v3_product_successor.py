"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import current_prior

from copy import deepcopy


import json


from pathlib import Path


from unittest.mock import Mock


import pytest


from scripts import rc6_ancestor_pre_repair_authority_v2 as a


from scripts import rc6_workflow_authority_guard as guard


ROOT=Path(__file__).resolve().parents[1]


def doc_and_row():
    doc=guard.pre_repair_v2_actor_manifest(current_prior())
    row=doc[a.REVISION]
    assert a.digest_row(row)==guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256
    return doc,row


def validated(doc,row):
    return a.validate_row(doc,expected_revision_sha256=a.digest_row(row),managed_stage=True)


def test_exact_base_and_new_actor_row():
    doc,row=doc_and_row()
    assert validated(doc,row)==row
    assert len(doc)==50 and len(row["new_files_sha256"])==15
    assert row["previous_revision_sha256"]==a.PREVIOUS_REVISION_SHA256
    assert row["prior_diagnostic"]["run_id"]==a.failed.RUN
    assert all(row[k] is False for k in a.FALSE_FIELDS)


@pytest.mark.parametrize("name,value",[("one_shot",False),("repair_authority",True),
    ("mutation_authority",0),("prior_diagnostic",{}),("source_stage","PR"),("new_files_sha256",{})])
def test_row_scope_rejected_even_if_rehashed(name,value):
    doc,row=doc_and_row()
    bad={**row,name:value}
    doc[a.REVISION]=bad
    with pytest.raises(a.Hold):
        validated(doc,bad)


def test_prior_rows_and_scope_exact():
    doc,row=doc_and_row()
    for key in set(doc)-{a.REVISION}:
        bad={**doc,key:None}
        with pytest.raises(a.Hold):
            validated(bad,row)
    with pytest.raises(a.Hold):
        validated({**doc,"unauthenticated":{}},row)
    with pytest.raises(a.Hold):
        a.validate_row(doc,expected_revision_sha256=a.digest_row(row),managed_stage=False)


def lease_fixture():
    _,_,_,managed=a._dependencies()
    source,tree,run,wid="c"*40,"d"*40,9876543210,987654321
    now="2026-12-31T00:50:00Z"
    owner={"id":managed.OWNER_ID,"login":managed.OWNER}
    repo={"id":managed.REPO_ID,"full_name":managed.REPO}
    identity={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
        "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
        "repository":repo,"head_repository":repo,"actor":owner,"triggering_actor":owner,
        "status":"in_progress","conclusion":None,"created_at":now,"run_started_at":now}
    listing=managed.PREFIX+f"/actions/workflows/{wid}/runs?per_page=100"
    prefix=managed.PREFIX+f"/actions/runs/{run}"
    records={prefix:identity,prefix+"/attempts/1":identity,listing:{"total_count":1,"workflow_runs":[identity]}}
    lease={"workflow_id":wid,"run_id":run,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
        "created_at":now,"run_started_at":now,"attempt_created_at":now,"attempt_run_started_at":now}
    return managed,identity,listing,records,lease


def test_host_proof_is_bound_to_current_exact_lease_and_no_token(monkeypatch):
    _,_,_,_,lease=lease_fixture()
    _,row=doc_and_row()
    proof={"schema":a.PROOF_SCHEMA,"lease":lease,"prior_sha256":a.digest_row(a.PRIOR),
           "authority_revision_sha256":a.digest_row(row),"original_binding_sha256":a.ORIGINAL_BINDING_SHA,
           **{k:False for k in a.FALSE_FIELDS}}
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    monkeypatch.setattr(a,"context",lambda *args:(ROOT,lease["source_sha"],lease["source_tree"],lease["run_id"]))
    a.verify_host_context(ROOT,row,proof)
    for bad in ({**proof,"original_binding_sha256":"a"*64},{**proof,"repair_authority":True},
                {**proof,"lease":{**lease,"workflow_id":a.failed.WORKFLOW}},
                {**proof,"lease":{**lease,"run_number":2}},{**proof,"lease":{**lease,"run_attempt":True}}):
        with pytest.raises(a.Hold):
            a.verify_host_context(ROOT,row,bad)
    monkeypatch.setenv("GITHUB_TOKEN","synthetic-not-credential")
    with pytest.raises(a.Hold,match="PROOF"):
        a.verify_host_context(ROOT,row,proof)


def test_proof_rejects_early_credentials_and_lease_drift(monkeypatch):
    from scripts import rc6_ancestor_boundary_admission_v3 as admission
    from scripts import rc6_ancestor_boundary_authority_v3 as actor
    from scripts import rc6_ancestor_boundary_contract_v3 as contract
    doc,row=doc_and_row()
    _,_,_,_,lease=lease_fixture()
    never=Mock(side_effect=AssertionError("spent V2 must not reach REST/context"))
    monkeypatch.setattr(a,"context",never)
    monkeypatch.setattr(a,"observe_lease",never)
    # Spent V2's old launcher must not be made live on V3 merely by projecting
    # an input fixture. The complete historical positive/negative contract
    # still runs under exact immutable V2.
    with pytest.raises(a.Hold,match="PRE_REPAIR_V2_BASE_MANIFEST"):
        a.authenticate(client=never,control_repository=ROOT,manifest=doc,
            expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
            phase="admit",yaml_load=guard._yaml)
    never.assert_not_called()
    # V3 current counterpart: context refuses early host credentials before
    # dependencies, then a pure private composition seam exercises repeated
    # lease/lineage checks. No official client, credential or actor admission.
    env={**admission.ENV,"GITHUB_JOB":"admit","GITHUB_WORKFLOW":actor.NAME,
         "GITHUB_SHA":lease["source_sha"],"GITHUB_WORKFLOW_SHA":lease["source_sha"],
         "GITHUB_RUN_ID":str(lease["run_id"]),next(iter(admission.HOST_ALIASES)):"SYNTHETIC_NOT_CREDENTIAL"}
    with pytest.raises(admission.Hold,match="EARLY_HOST_CREDENTIAL"):
        admission.require_runner_context(env,phase="admit")
    current=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    v3row=guard.ancestor_boundary_v3_actor_manifest(current)[contract.REVISION]
    assert contract.digest_row(v3row)==guard.ANCESTOR_BOUNDARY_V3_REVISION_SHA256
    current_record={"full_listing_sha256":"d"*64,"state":"V2_CUSTODY_MATCH_ONLY"}
    lineage={k:"b"*64 for k in actor.LINEAGE_FIELDS-{"v2_custody_sha256"}}
    prior=Mock(return_value=current_record)
    legacy=Mock(return_value=lineage)
    observe=Mock(side_effect=[lease,lease])
    monkeypatch.setattr(admission,"authenticate_exact_predecessor",prior)
    monkeypatch.setattr(actor,"_legacy_custody",legacy)
    monkeypatch.setattr(actor,"observe_lease",observe)
    args=dict(repository=ROOT,source=lease["source_sha"],tree=lease["source_tree"],
              run=lease["run_id"],row=v3row,client=never)
    proof=actor._authenticate_official(**args)
    assert proof["lease"]==lease
    assert proof["lineage"]=={**lineage,"v2_custody_sha256":admission.receipt_digest(current_record)}
    assert all(proof[k] is False for k in actor.FALSE_FIELDS)
    assert proof["physical_runtime"]=="NO_VERIFICADO" and proof["real_orders_sent"] is None
    assert prior.call_count==1 and legacy.call_count==observe.call_count==2
    monkeypatch.setattr(actor,"observe_lease",Mock(side_effect=[lease,{**lease,"run_id":1}]))
    with pytest.raises(actor.Hold,match="LEASE_DRIFT"):
        actor._authenticate_official(**args)
    monkeypatch.setattr(actor,"observe_lease",Mock(side_effect=[lease,lease]))
    monkeypatch.setattr(actor,"_legacy_custody",Mock(side_effect=[lineage,{**lineage,"v1_record_sha256":"c"*64}]))
    with pytest.raises(actor.Hold,match="LEASE_DRIFT"):
        actor._authenticate_official(**args)
    never.assert_not_called()


def test_authenticate_and_acquire_reject_spoofed_caller_before_rest_or_transport(monkeypatch):
    from scripts import rc6_ancestor_boundary_authority_v3 as actor
    from scripts import rc6_ancestor_boundary_contract_v3 as contract
    doc,row=doc_and_row()
    never=Mock(side_effect=AssertionError("never reach REST or SSH"))
    monkeypatch.setattr(a,"context",never)
    monkeypatch.setattr(a,"observe_lease",never)
    monkeypatch.setattr(a,"verify_host_context",never)
    monkeypatch.setattr(a.transport,"build_payload",never)
    fake=deepcopy(row)
    fake["new_files_sha256"][a.WORKFLOW]="1"*64
    fake_doc={**doc,a.REVISION:fake}
    assert a.validate_row(fake_doc,expected_revision_sha256=a.digest_row(fake),managed_stage=True)==fake
    for presented,pin in ((fake_doc,a.digest_row(fake)),(doc,a.digest_row(fake)),(doc,guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256)):
        with pytest.raises(a.Hold,match="PRE_REPAIR_V2_BASE_MANIFEST"):
            a.authenticate(client=never,control_repository=ROOT,manifest=presented,
                expected_revision_sha256=pin,phase="admit",yaml_load=guard._yaml)
    with pytest.raises(a.Hold,match="PRE_REPAIR_V2_BASE_MANIFEST"):
        a.acquire(control_repository=ROOT,manifest=doc,row=fake,env={},proof={},
            ancestor_raw=b"",runtime_raw=b"",failed_raw=b"",canonical_sources={})
    # Actual, unpatched current guard is mandatory before token/REST. The V3
    # input row has an independent seal, but current selector remains HOLD.
    current=json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())
    v3row=guard.ancestor_boundary_v3_actor_manifest(current)[contract.REVISION]
    assert contract.digest_row(v3row)==guard.ANCESTOR_BOUNDARY_V3_REVISION_SHA256
    monkeypatch.setattr(actor,"_dependencies",never)
    monkeypatch.setattr(actor,"_authenticate_official",never)
    monkeypatch.setattr(actor,"_bounded_exchange",never)
    with pytest.raises(actor.Hold,match="SELECTOR_ADMISSION_HOLD"):
        actor.sealed_row(ROOT)
    monkeypatch.setattr(actor,"context",lambda *args:(ROOT,"c"*40,"d"*40,9876543210))
    with pytest.raises(actor.Hold,match="SELECTOR_ADMISSION_HOLD"):
        actor.authenticate_official(control_repository=ROOT,phase="admit")
    monkeypatch.setattr(actor,"context",never)
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    monkeypatch.delenv("RC6_ANCESTOR_BOUNDARY_V3_ADMIT_PROOF",raising=False)
    with pytest.raises(actor.Hold,match="HOST_PROOF"):
        actor.acquire(control_repository=ROOT,row=v3row,proof={},expected_admit_digest="a"*64)
    never.assert_not_called()

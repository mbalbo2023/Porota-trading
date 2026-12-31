"""Bounded actor-source adversarial tests; no credential, network or host access."""
import copy
import os
from pathlib import Path
import json
import pytest
from scripts import rc6_ancestor_pre_repair_authority as a
from scripts import rc6_ancestor_pre_repair_workflow as launcher
from scripts import rc6_workflow_authority_guard as guard

ROOT=Path(__file__).resolve().parents[1]

def full_manifest():
    return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())

def manifest():
    return guard.pre_repair_v2_previous_manifest(full_manifest())

def validated(doc):
    return a.validate_row(doc,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
                          expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,managed_stage=True)

def test_exact_actor_manifest_and_workflow():
    doc=manifest();row=validated(doc)
    # The V1 actor is immutable and will reject the reviewed successor fixture
    # bytes. V2 custody separately validates every remaining V1 source pin.
    with pytest.raises(a.source_contract.Hold):
        a.verify_sources(ROOT,doc,row,yaml_load=guard._yaml)
    assert guard.verify(ROOT)["catalog_size"] == 22
    assert (ROOT / a.WORKFLOW).is_file()

@pytest.mark.parametrize("name,value",[("one_shot",False),("repair_authority",True),("mutation_authority",0),
                                      ("prior_diagnostic",{}),("new_files_sha256",{})])
def test_changed_actor_row_rejected(name,value):
    doc=manifest();doc[a.REVISION][name]=value
    with pytest.raises(a.Hold):validated(doc)

def test_any_changed_or_missing_prior_row_rejected():
    doc=manifest()
    for name in tuple(set(doc)-{a.REVISION,a.SOURCE_CUSTODY}):
        candidate=copy.deepcopy(doc);del candidate[name]
        with pytest.raises(a.Hold):validated(candidate)

def test_actor_row_missing_but_workflow_exists():
    doc=manifest();del doc[a.REVISION]
    with pytest.raises(a.Hold):
        a.catalog_extension(ROOT,doc,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
            expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,managed_stage=True,yaml_load=guard._yaml)

def test_absent_authenticated_full_listing_never_synthesized(monkeypatch):
    # Exercise the explicit listing requirement after separately unit-tested byte validators.
    monkeypatch.setattr(a,"verify_run",lambda x:None)
    monkeypatch.setattr(a.old,"_lease_window",lambda *x:None)
    monkeypatch.setattr(a,"verify_jobs",lambda x:None)
    monkeypatch.setattr(a,"verify_artifact",lambda x:None)
    monkeypatch.setattr(a,"verify_zip",lambda x:None)
    args=dict(commit={"sha":a.BASE_SOURCE,"tree":{"sha":a.BASE_TREE}},
              run={},attempt={},jobs={},artifacts={},archive=b"")
    for invalid in (None,{},{"total_count":True,"workflow_runs":[{}]},
                    {"total_count":2,"workflow_runs":[{},{}]}):
        with pytest.raises(a.Hold,match="AUTHENTICATED_PRIOR_WORKFLOW_LIST_REQUIRED"):
            a.review_offline(**args,workflow_listing=invalid)
    result=a.review_offline(**args,workflow_listing={"total_count":1,"workflow_runs":[{}]})
    assert result["repair_authority"] is result["mutation_authority"] is result["automatic_go"] is False
    assert result["state"]=="OFFLINE_PREDECESSOR_SHAPE_VERIFIED_NOT_AUTHORITY"

@pytest.mark.parametrize("run",sorted(a.SPENT_RUNS))
def test_context_rejects_spent_run_before_checkout(monkeypatch,run):
    env={**a.ENV,"GITHUB_JOB":"observe","GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":str(run)}
    for k,v in env.items():monkeypatch.setenv(k,v)
    with pytest.raises(a.Hold,match="SPENT_RUN"):a.context(ROOT,"observe")

def test_packet_unknown_fields_and_digest_drift_rejected(monkeypatch):
    packet=launcher._packet({"original_binding_sha256":"a"*64},b"x",b"y")
    monkeypatch.setattr(a,"extract_raw",lambda *x:(b"x",b"y",{"proof":False}))
    with pytest.raises(ValueError):launcher.unpack(packet)
    with pytest.raises(ValueError):launcher.unpack({**packet,"authority":True})

def test_workflow_has_no_inputs_and_token_not_in_observe():
    cfg=guard._yaml(ROOT/a.WORKFLOW)
    assert cfg["on"]=={"workflow_dispatch":{}}
    assert cfg["permissions"]=={"contents":"read","actions":"read"}
    assert cfg["concurrency"]=={"group":"rc6-unified-paper-deploy","cancel-in-progress":False}
    assert set(cfg["jobs"])=={"admit","observe"}
    for name,job in cfg["jobs"].items():
        assert "github.run_attempt == 1" in job["if"] and "github.run_number == 1" in job["if"]
        for step in job["steps"]:
            env=step.get("env",{})
            assert not ("GITHUB_TOKEN" in env and "DO_SSH_KEY" in env)
            if "DO_SSH_KEY" in env:assert name=="observe" and " observe" in step["run"]

def test_transport_context_exact_binding_and_fresh_lease(monkeypatch):
    row=validated(manifest());now="2026-12-30T23:58:00Z"
    source,tree,run="a"*40,"b"*40,9876543210
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    monkeypatch.setattr(a,"context",lambda *args:(ROOT,source,tree,run))
    lease={"workflow_id":987654321,"run_id":run,"run_attempt":1,"run_number":1,"source_sha":source,"source_tree":tree,
           "created_at":now,"run_started_at":now,"attempt_created_at":now,"attempt_run_started_at":now}
    proof={"schema":"rc6.ancestor-pre-repair-exact-one-shot-proof.v1","lease":lease,
           "prior_sha256":a.digest_row(a.PRIOR),"authority_revision_sha256":a.digest_row(row),
           "original_binding_sha256":a.ORIGINAL_BINDING_SHA,**{k:False for k in a.FALSE_FIELDS}}
    a.verify_host_context(ROOT,row,proof)
    for bad in ({**proof,"original_binding_sha256":"a"*64},{**proof,"repair_authority":True},
                {**proof,"lease":{**lease,"workflow_id":a.WORKFLOW_ID}},
                {**proof,"lease":{**lease,"run_number":2}},{**proof,"lease":{**lease,"run_attempt":True}}):
        with pytest.raises(a.Hold):a.verify_host_context(ROOT,row,bad)
    monkeypatch.setenv("GITHUB_TOKEN","synthetic-not-a-secret")
    with pytest.raises(a.Hold,match="PROOF"):a.verify_host_context(ROOT,row,proof)

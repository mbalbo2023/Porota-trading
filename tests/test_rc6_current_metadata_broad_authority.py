"""Exact distinct broader metadata authority with immutable original evidence."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import Mock
import pytest
from scripts import rc6_current_metadata_broad_authority as a
from scripts import rc6_workflow_authority_guard as guard
ROOT=Path(__file__).resolve().parents[1]

def manifest():return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())

def validate(m,pin=None):
    return a.validate_row(m,expected_revision_sha256=pin or a.digest_row(m[a.REVISION]),
        expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)

def test_exact_broad_scope_both_unmerged_successors_preserve_prior_rows_and_18_catalog():
    m=manifest();r=validate(m,guard.CURRENT_METADATA_BROAD_REVISION_SHA256)
    assert r["historical_retired_declaration"]==a.HISTORY
    assert a.v2.digest_row(m[a.v2.REVISION])==guard.FCI_NAMESPACE_V2_REVISION_SHA256
    old,schedule=a.v2.predecessor_rows(m)
    assert a.digest_row(old)==a.v2.FCI_PIN and a.digest_row(schedule)==a.v2.SCHEDULE_PIN
    a.verify_sources(ROOT,m,r,expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,yaml_load=guard._yaml)
    result=guard.verify(ROOT)
    assert result["catalog_size"]==18 and result["release_admission"] is False and result["runtime"]=="NO_VERIFICADO"

def test_re_pinned_broad_row_cannot_widen_or_rewrite_predecessors():
    for mutate in (
        lambda m:m[a.REVISION].update(scope=a.SCOPE+["DELETE_RETIRED"]),
        lambda m:m[a.REVISION].update(role="AUDIT_GO"),
        lambda m:m[a.REVISION].update(workflow=a.v2.WORKFLOW),
        lambda m:m[a.REVISION].update(one_shot=False),
        lambda m:m[a.REVISION].update(first_attempt_only=1),
        lambda m:m[a.REVISION]["historical_retired_declaration"]["inventory"].update(bytes=0),
        lambda m:m[a.REVISION]["historical_retired_declaration"].update(historical_files_modified=True),
        lambda m:m[a.REVISION]["new_files_sha256"].pop(a.WORKFLOW),
        lambda m:m[a.REVISION]["new_files_sha256"].update({"arbitrary.py":"a"*64}),
        lambda m:m[a.v2.REVISION].update(one_shot=False),
        lambda m:m[a.first.REVISION].update(one_shot=False),
    ):
        m=manifest();mutate(m)
        with pytest.raises(a.Hold):validate(m)
    for k in a.FALSE_FIELDS:
        m=manifest();m[a.REVISION][k]=True
        with pytest.raises(a.Hold):validate(m)
    m=manifest()
    with pytest.raises(a.Hold):a.validate_row(m,expected_revision_sha256=a.digest_row(m[a.REVISION]),
          expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=False)

def test_distinct_workflow_first_lease_fixed_no_early_credentials_or_token_on_host():
    w=a.expected_workflow()
    assert w["name"] not in (a.first.NAME,a.v2.NAME)
    assert w["on"]=={"workflow_dispatch":{}} and w["concurrency"]==a.first.expected_workflow()["concurrency"]
    ad,ob=w["jobs"]["admit"],w["jobs"]["observe"]
    assert "github.run_number == 1" in ad["if"] and "github.run_attempt == 1" in ob["if"]
    assert ad["steps"][-2]["env"]=={"GITHUB_TOKEN":"${{ github.token }}"}
    assert set(ob["steps"][-2]["env"])==set(a.first.HOST_ALIASES)
    assert ob["steps"][-1]["if"]=="always()" and ad["steps"][-1]["if"]=="failure()"
    assert "rc6_current_metadata_broad_workflow observe" in ob["steps"][-2]["run"]

def test_original_zip_capture_exactly_once_no_other_artifact():
    client=Mock();client.get_zip.return_value=b"synthetic"
    proxy=a._OriginalOnly(client)
    with pytest.raises(a.Hold):proxy.get_zip(a.admission.ARTIFACT+1)
    assert proxy.get_zip(a.admission.ARTIFACT)==b"synthetic"
    with pytest.raises(a.Hold):proxy.get_zip(a.admission.ARTIFACT)
    client.get_zip.assert_called_once_with(a.admission.ARTIFACT)

def test_distinct_new_workflow_identity_does_not_accept_fci_or_replay():
    row={"id":123,"workflow_id":456,"run_number":1,"run_attempt":1,"head_sha":"a"*40,
         "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
         "repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "head_repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "triggering_actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "status":"in_progress","conclusion":None,"created_at":"2026-12-30T15:00:00Z","run_started_at":"2026-12-30T15:01:00Z"}
    assert a._identity(row,source="a"*40,workflow_id=456,run_id=123)
    for key,val in (("name",a.v2.NAME),("path",a.first.WORKFLOW),("run_attempt",2),("run_number",2),("run_number",True),("status","completed")):
        with pytest.raises(a.Hold):a._identity(dict(row,**{key:val}),source="a"*40,workflow_id=456,run_id=123)

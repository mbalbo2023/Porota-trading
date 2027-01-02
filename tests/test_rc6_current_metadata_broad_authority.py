"""Exact distinct broader metadata authority with immutable original evidence."""
from copy import deepcopy
import base64
import hashlib
import zlib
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

def restore_exact_spent_source(root,directory,manifest):
    """Recover the original reviewed source bytes; keep spent-role tests real."""
    pins=guard.a386_custody.predecessor_pins(manifest,expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
        expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,managed_stage=True)
    path=root/"tests/fixtures/rc6_fci_promote6_exact_predecessor.json"
    packed=path.read_bytes();assert len(packed)<=128*1024
    fixture=json.loads(packed)
    assert set(fixture)=={"schema","source_sha","files"} and fixture["schema"]=="rc6.fci-promote6-exact-predecessor.v1"
    assert fixture["source_sha"]=="59b30ab6082572754882f93b1752a8ae1652e94d"
    assert set(fixture["files"])==guard.a386_custody.TRANSITION
    for name,digest in pins.items():
        if name in fixture["files"]:
            row=fixture["files"][name]
            assert set(row)=={"bytes","sha256","zlib_base64"} and row["sha256"]==digest
            assert type(row["bytes"]) is int and 0<row["bytes"]<=256*1024
            inflater=zlib.decompressobj()
            raw=inflater.decompress(base64.b64decode(row["zlib_base64"],validate=True),row["bytes"]+1)
            assert inflater.eof and not inflater.unused_data and not inflater.unconsumed_tail and len(raw)==row["bytes"]
        else:
            raw=(root/name).read_bytes()
        assert hashlib.sha256(raw).hexdigest()==digest
        dest=directory/name;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_bytes(raw)
    return directory


def test_exact_broad_scope_both_unmerged_successors_preserve_prior_rows_and_18_catalog():
    m=manifest();r=validate(m,guard.CURRENT_METADATA_BROAD_REVISION_SHA256)
    assert r["historical_retired_declaration"]==a.HISTORY
    assert a.SCOPE.count("FCI_NAMESPACE_METADATA_ONLY")==1
    assert a.v2.digest_row(m[a.v2.REVISION])==guard.FCI_NAMESPACE_V2_REVISION_SHA256
    old,schedule=a.v2.predecessor_rows(m)
    assert a.digest_row(old)==a.v2.FCI_PIN and a.digest_row(schedule)==a.v2.SCHEDULE_PIN
    with pytest.raises(a.Hold):a.verify_sources(ROOT,m,r,expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,yaml_load=guard._yaml)
    # A386's immutable older source pins must reject the new current fixture bytes.
    with pytest.raises(a.Hold):
        guard.a386_custody.catalog_extensions(ROOT,m,expected_revision_sha256=guard.A386_CUSTODY_REVISION_SHA256,
            expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
            expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
            managed_stage=True,yaml_load=guard._yaml)
    with pytest.raises(a.Hold):
        guard.ancestor_catalog_custody.catalog_extensions(ROOT,m,yaml_load=guard._yaml,
            **guard._ancestor_custody_validation(managed=True))
    _,names=guard._root_storage_pre_repair_catalog_extensions(ROOT,m,managed=True,
        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True))
    assert names=={a.FILENAME}
    result=guard.verify(ROOT)
    assert result["catalog_size"]==22 and result["release_admission"] is False and result["runtime"]=="NO_VERIFICADO"

def test_re_pinned_broad_row_cannot_widen_or_rewrite_predecessors():
    for mutate in (
        lambda m:m[a.REVISION].update(scope=a.SCOPE+["DELETE_RETIRED"]),
        lambda m:m[a.REVISION].update(scope=[x for x in a.SCOPE if x!="FCI_NAMESPACE_METADATA_ONLY"]),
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


@pytest.mark.parametrize("created,started,canonical_created,canonical_started",[
    ("2026-12-30T15:00:00Z","2026-12-30T15:01:00Z",
     "2026-12-30T15:00:00Z","2026-12-30T15:01:00Z"),
    ("2026-12-30T15:00:00.1Z","2026-12-30T15:00:00.123456Z",
     "2026-12-30T15:00:00.100000Z","2026-12-30T15:00:00.123456Z"),
])
def test_broad_rest_lease_proof_roundtrip_to_real_host_context(monkeypatch,tmp_path,created,started,canonical_created,canonical_started):
    source,tree,run,wid="a"*40,"b"*40,123,456
    row={"id":run,"workflow_id":wid,"run_number":1,"run_attempt":1,"head_sha":source,
         "head_branch":"main","event":"workflow_dispatch","name":a.NAME,"path":a.WORKFLOW,
         "repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "head_repository":{"full_name":a.managed.REPO,"id":a.managed.REPO_ID},
         "actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "triggering_actor":{"login":a.managed.OWNER,"id":a.managed.OWNER_ID},
         "status":"in_progress","conclusion":None,"created_at":created,"run_started_at":started}
    prefix=a.managed.PREFIX
    rows={prefix+f"/actions/runs/{run}":row, prefix+f"/actions/runs/{run}/attempts/1":row,
          prefix+f"/actions/workflows/{wid}/runs?per_page=100":{"total_count":1,"workflow_runs":[row]}}
    client=Mock();client.get_json.side_effect=lambda path:deepcopy(rows[path])
    # Synthetic REST and historical binding only. Lease producer, proof builder,
    # source verification, strict timestamp parser and host-context consumer are real.
    # The spent authority may validate only the immutable predecessor source, never current successor bytes.
    monkeypatch.setattr(a,"context",lambda repo,phase:(repo,source,tree,run))
    monkeypatch.setattr(a.managed,"_main",lambda *args:None)
    monkeypatch.setattr(a.managed,"_workflow",lambda *args:wid)
    monkeypatch.setattr(a.v2,"authenticate_previous_failure",lambda *args:deepcopy(a.v2.PREVIOUS_FAILURE))
    expected={"synthetic_binding":True}
    monkeypatch.setattr(a,"authenticate_original_and_retired",lambda *args:(expected,deepcopy(a.HISTORY)))
    for name,pair in a.first.HOST_ALIASES.items():
        monkeypatch.delenv(name,raising=False);monkeypatch.delenv(pair,raising=False)
    monkeypatch.delenv("GITHUB_TOKEN",raising=False)
    m=manifest();authority_row=validate(m,guard.CURRENT_METADATA_BROAD_REVISION_SHA256)
    spent=restore_exact_spent_source(ROOT,tmp_path,m)
    kwargs=dict(client=client,control_repository=spent,historical_repository=spent,manifest=m,
                expected_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
                expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,yaml_load=guard._yaml)
    admitted,got=a.authenticate(phase="admit",**kwargs)
    refreshed,refreshed_expected=a.authenticate(phase="observe",**kwargs)
    assert got==refreshed_expected==expected
    assert a.digest_row(admitted)==a.digest_row(refreshed)
    proof=json.loads(json.dumps(refreshed,sort_keys=True,separators=(",",":")))
    # The pre-fix producer fails here before actual SSH/credentials are acquired.
    a.verify_host_context(spent,authority_row,expected,proof)
    assert proof["lease"]["created_at"]==canonical_created
    assert proof["lease"]["run_started_at"]==canonical_started
    for mutate in (
        lambda p:p["lease"].update(created_at="2026-12-30T15:00:00+00:00"),
        lambda p:p["lease"].update(run_started_at="2026-12-30T15:00:00-03:00"),
        lambda p:p["lease"].update(created_at="2026-12-31T15:00:00Z"),
        lambda p:p["lease"].update(run_attempt=2),
        lambda p:p["lease"].update(run_number=True),
        lambda p:p.update(expected_sha256="0"*64),
        lambda p:p.update(authority_revision_sha256="0"*64),
        lambda p:p.update(mutation_authority=True),
    ):
        bad=deepcopy(proof);mutate(bad)
        with pytest.raises(ValueError):a.verify_host_context(spent,authority_row,expected,bad)
    # Producer still rejects malformed and reversed source timestamps.
    for key,val in (("created_at","2026-12-30T15:00:00+00:00"),
                    ("run_started_at","2026-12-29T15:00:00Z")):
        with pytest.raises(ValueError):a._identity(dict(row,**{key:val}),source=source,workflow_id=wid,run_id=run)

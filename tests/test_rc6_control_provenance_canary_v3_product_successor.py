"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""


import hashlib


import json


import pytest


from scripts import rc6_control_provenance_canary as c


from test_rc6_current_v3_product_successor import current_catalog

@pytest.fixture
def catalog(current_catalog):
    return current_catalog


def test_hosted_synthetic_canary_separate_ninth_pin(catalog):
    from scripts import rc6_workflow_authority_guard as guard
    evidence = guard.verify(catalog)
    assert evidence["catalog_size"] == 23 and evidence["stage"] == "CONFIGURED_MAIN"
    from scripts import rc6_fci_promote6_namespace_authority as promote6_authority
    assert promote6_authority.FILENAME == "rc6-fci-promote6-namespace-diagnostic.yml"
    assert (catalog/guard.WORKFLOWS/promote6_authority.FILENAME).is_file()
    assert (catalog/guard.ancestor_metadata_authority.WORKFLOW).is_file()
    assert (catalog/guard.ancestor_pre_repair_authority.WORKFLOW).is_file()
    assert (catalog/guard.ancestor_pre_repair_authority_v2.WORKFLOW).is_file()
    assert not (catalog/guard.PRECLAIM_WORKFLOW_PATH).exists()
    assert not (catalog/guard.WORKFLOWS/guard.ACCESS_NAME).exists()
    assert (catalog/guard.ACCESS_ARCHIVE).is_file()
    assert evidence["configured_ref"] == "main" and evidence["provenance_mode"] == "GITHUB_MANAGED_V1"
    assert evidence["automatic_go"] is False and evidence["release_admission"] is False
    manifest = json.loads((catalog/"ops/policy/retired-workflows.json").read_text())
    assert manifest["post_bridge_compaction"]["retained_workflow_count"] == 7
    assert guard.CONTROL_CANARY_NAME not in manifest["workflow_catalog"]
    assert guard.CONTROL_CANARY_NAME not in manifest["operating_workflows"]


@pytest.mark.parametrize("change", [
    lambda d: d["jobs"]["synthetic-issuer"].update({"if": True}),
    lambda d: d["jobs"]["synthetic-consumer"].update({"if": "false"}),
    lambda d: d["jobs"]["synthetic-historical"].update(environment="production"),
    lambda d: d["permissions"].update(contents="read"),
    lambda d: d["on"].update(push={"branches":["main"]}),
    lambda d: d["jobs"]["synthetic-current"]["steps"][0].update(run="exit 0"),
    lambda d: d["jobs"]["synthetic-current"]["steps"][0].update(uses="actions/upload-artifact@v4"),
    lambda d: d["jobs"]["synthetic-issuer"].update(needs="synthetic-current"),
])
def test_canary_guard_cannot_weaken_manual_synthetic_scope(catalog,change):
    from scripts import rc6_workflow_authority_guard as guard
    import yaml
    path = catalog/c.WORKFLOW_PATH
    doc = guard._yaml(path)
    change(doc)
    path.write_text(yaml.safe_dump(doc,sort_keys=False))
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY"):
        guard.verify(catalog)


def test_canary_pin_missing_or_resealed_drift_red(catalog):
    from scripts import rc6_workflow_authority_guard as guard
    path = catalog/guard.CONTROL_CANARY_SCRIPT
    path.write_text(path.read_text()+"\n# drift\n")
    with pytest.raises(guard.WorkflowAuthorityRed,match="CONTROL_CANARY_HOSTED_BYTES_DRIFT"):
        guard.verify(catalog)
    p=catalog/"ops/policy/retired-workflows.json"
    m=json.loads(p.read_text())
    m[guard.CONTROL_CANARY_EXTENSION]["script_sha256"]=hashlib.sha256(path.read_bytes()).hexdigest()
    p.write_text(json.dumps(m))
    with pytest.raises(guard.WorkflowAuthorityRed,match="WORKFLOW_AUTHORITY_V3_CUSTODY_DENIED"):
        guard.verify(catalog)
    m.pop(guard.CONTROL_CANARY_EXTENSION)
    p.write_text(json.dumps(m))
    with pytest.raises(guard.WorkflowAuthorityRed,match="WORKFLOW_AUTHORITY_V3_CUSTODY_DENIED"):
        guard.verify(catalog)


@pytest.mark.parametrize("change", [
    lambda d: d["jobs"]["synthetic-current"].update({"if": "github.actor == 'mbalbo2023'"}),
    lambda d: d["jobs"]["synthetic-issuer"]["permissions"].update(actions="write"),
    lambda d: d["jobs"]["synthetic-issuer"]["steps"][2]["with"].update(name="rc6-control-ci-partition"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][-1].update(run="exit 0"),
    lambda d: d["jobs"]["synthetic-consumer"]["steps"][0].update({"if": "false"}),
    lambda d: d["env"].update(RC6_REQUIRE_NAMESPACE_CANARY="0"),
    lambda d: d["jobs"]["synthetic-historical"]["steps"][0]["with"].update({"persist-credentials": True}),
])
def test_hosted_canary_cannot_become_release_or_skip_mandatory_kernel(catalog, change):
    from scripts import rc6_workflow_authority_guard as guard
    import yaml
    path = catalog / c.WORKFLOW_PATH
    doc = guard._yaml(path)
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    with pytest.raises(guard.WorkflowAuthorityRed, match="CONTROL_CANARY"):
        guard.verify(catalog)

"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import (current_prior, current_plan_transition,
    copy_current_host_fixture, current_host_transition, current_a14_transition)


from pathlib import Path


import pytest


from scripts import rc6_workflow_authority_guard as guard


ROOT = Path(__file__).resolve().parents[1]


def test_reviewed_catalog_has_exact_protected_readonly_extension():
    manifest=current_prior()
    assert guard._preclaim_catalog_contract(ROOT,manifest,managed=True,v3_plan_transition=current_plan_transition(),
        host_transition=current_host_transition(ROOT),a14_transition=current_a14_transition())==set()
    assert not (ROOT/guard.WORKFLOWS/guard.PRECLAIM_NAME).exists()
    assert not (ROOT/guard.WORKFLOWS/guard.ACCESS_NAME).exists()
    assert (ROOT/guard.ACCESS_ARCHIVE).is_file()
    assert guard.PRECLAIM_NAME not in manifest["workflow_catalog"]
    assert guard.ACCESS_NAME not in manifest["workflow_catalog"]
    assert guard.ACCESS_NAME not in manifest["operating_workflows"]
    with pytest.raises(guard.WorkflowAuthorityRed,match="PRECLAIM_STAGE_DENIED"):
        guard._preclaim_catalog_contract(ROOT,manifest,managed=False,v3_plan_transition=current_plan_transition())


@pytest.mark.parametrize("defect",["missing","authority","previous_pin","workflow_bytes","source_bytes","old_reintroduced","archive","access_archive","access_reintroduced","access_symlink","retirement_missing","retirement_lineage","retirement_admission",
    "budget_missing","budget_lineage","budget_authority","budget_limit","budget_source_bytes"])
def test_preclaim_manifest_successor_and_source_pins_fail_closed(tmp_path,defect):
    manifest=current_prior()
    import shutil
    for rel in guard.ACCESS_RETIREMENT_FILES:
        destination=tmp_path/rel
        destination.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(ROOT/rel,destination)
    (tmp_path/guard.WORKFLOWS).mkdir(parents=True,exist_ok=True)
    copy_current_host_fixture(tmp_path)
    assert guard._preclaim_catalog_contract(tmp_path,manifest,managed=True,v3_plan_transition=current_plan_transition(),
            host_transition=current_host_transition(tmp_path),a14_transition=current_a14_transition())==set()
    if defect=="missing":
        del manifest[guard.ACCESS_REVISION]
    elif defect=="authority":
        manifest[guard.ACCESS_REVISION]["release_authority"]=True
    elif defect=="previous_pin":
        manifest[guard.PRECLAIM_REVISION]["previous_canary_test_sha256"]="0"*64
    elif defect=="old_reintroduced":
        path=tmp_path/guard.WORKFLOWS/guard.PRECLAIM_NAME
        path.write_text("name: unauthorized\n")
    elif defect in ("archive","access_archive"):
        path=tmp_path/(guard.PRECLAIM_ARCHIVE if defect=="archive" else guard.ACCESS_ARCHIVE)
        path.write_bytes(path.read_bytes()+b"\n# drift\n")
    elif defect=="access_reintroduced":
        (tmp_path/guard.ACCESS_WORKFLOW_PATH).write_text("name: unauthorized\n")
    elif defect=="access_symlink":
        (tmp_path/guard.ACCESS_WORKFLOW_PATH).symlink_to(tmp_path/"absent")
    elif defect=="retirement_missing":
        del manifest[guard.ACCESS_RETIREMENT]
    elif defect=="retirement_lineage":
        manifest[guard.ACCESS_RETIREMENT]["previous_access_revision_sha256"]="0"*64
    elif defect=="retirement_admission":
        manifest[guard.ACCESS_RETIREMENT]["runtime_authority"]=True
    elif defect=="budget_missing":
        del manifest[guard.RETIRED_BUDGET_REVISION]
    elif defect=="budget_lineage":
        manifest[guard.RETIRED_BUDGET_REVISION]["previous_access_retirement_revision_sha256"]="0"*64
    elif defect=="budget_authority":
        manifest[guard.RETIRED_BUDGET_REVISION]["runtime_authority"]=True
    elif defect=="budget_limit":
        manifest[guard.RETIRED_BUDGET_REVISION]["current_max_bytes"]=4*1024**3
    elif defect=="budget_source_bytes":
        path=tmp_path/"scripts/rc6_retired_runtime_custody.py"
        path.write_bytes(path.read_bytes()+b"\n# drift\n")
    else:
        path=tmp_path/(guard.ACCESS_NEW_FILES[0] if defect=="workflow_bytes" else guard.ACCESS_NEW_FILES[1])
        path.write_bytes((path.read_bytes() if path.exists() else b"")+b"\n# drift\n")
    with pytest.raises(guard.WorkflowAuthorityRed,match="(PRECLAIM|ACCESS|RETIRED_BUDGET)_(REVISION_INVALID|RETIREMENT_REVISION_INVALID|SOURCE_BYTES_DRIFT|WORKFLOW_REINTRODUCED|ARCHIVE_INVALID)"):
        guard._preclaim_catalog_contract(tmp_path,manifest,managed=True,v3_plan_transition=current_plan_transition(),
            host_transition=current_host_transition(tmp_path),a14_transition=current_a14_transition())

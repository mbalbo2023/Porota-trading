"""Exact additive pre-repair catalogue source transition; no host authority."""
from copy import deepcopy
import json
from pathlib import Path
import shutil

import pytest
from scripts import rc6_pre_repair_catalog_custody as c
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]


def full_manifest():
    return json.loads((ROOT/"ops/policy/retired-workflows.json").read_bytes())


def manifest():
    return guard.pre_repair_v2_previous_manifest(full_manifest())


def validation(*, managed=True):
    return guard._pre_repair_custody_validation(managed=managed)


def test_exact_source_and_historical_predecessors():
    m = manifest()
    row, old = c.validate_row(m, **validation())
    current = c.effective_pins(old, row)
    assert {p for p in old if old[p] != current[p]} == c.TRANSITION
    assert all(row[k] is False for k in c.FALSE_FIELDS)
    prior_opts = guard._provisioner_custody_validation(managed=True)
    with pytest.raises(c.Hold):
        c.provisioner.catalog_extensions(ROOT,m,yaml_load=guard._yaml,**prior_opts)
    assert guard._root_storage_pre_repair_catalog_extensions(ROOT,full_manifest(),managed=True,
        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True)) == (
        {c.a386.first.FILENAME,c.a386.v2.FILENAME},{c.a386.broad.FILENAME})
    evidence = guard.verify(ROOT)
    assert evidence["catalog_size"] == 22 and not evidence["release_admission"]
    assert evidence["runtime"] == "NO_VERIFICADO" and evidence["automatic_go"] is False


@pytest.mark.parametrize("defect",["old", "actor", "missing", "wrong_predecessor", "runtime",
                                  "arbitrary_path", "same_digest", "wrong_prior", "new_missing"])
def test_invalid_row_fails_even_if_rehashed(defect):
    m=manifest()
    row=m[c.REVISION]
    if defect=="old": m[c.provisioner.REVISION]["automatic_go"]=True
    elif defect=="actor": m[c.actor.REVISION]["runtime_authority"]=True
    elif defect=="missing": del m[c.REVISION]
    elif defect=="wrong_predecessor": row["previous_provisioner_revision_sha256"]="1"*64
    elif defect=="runtime": row["runtime_authority"]=True
    elif defect=="arbitrary_path": row["current_source_sha256"]["scripts/other.py"]="1"*64
    elif defect=="same_digest":
        p=next(iter(c.TRANSITION)); row["current_source_sha256"][p]=row["prior_source_sha256"][p]
    elif defect=="wrong_prior": row["prior_source_sha256"][next(iter(c.TRANSITION))]="1"*64
    elif defect=="new_missing": del row["new_files_sha256"][c.MODULE]
    opts=validation()
    opts["expected_revision_sha256"]=c.a386.first.digest_row(row)
    with pytest.raises(c.Hold): c.validate_row(m,**opts)


def test_current_source_mutation_rejected(tmp_path):
    m=manifest()
    row,old=c.validate_row(m,**validation())
    paths=c.effective_pins(old,row)
    paths.update(row["new_files_sha256"])
    live = full_manifest()
    new_row, new_old, _, _ = guard.pre_repair_v2_custody.validate_row(
        live, **guard._pre_repair_v2_custody_validation(managed=True))
    paths = guard.pre_repair_v2_custody.source_pins(new_row, new_old)
    helper = guard._root_storage_bootstrap_module(ROOT)
    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)
    for name in paths:
        dst=tmp_path/name;dst.parent.mkdir(parents=True,exist_ok=True)
        raw=(ROOT/name).read_bytes()
        dst.write_bytes(helper.project_source(name,raw) if name in helper.PIN_PAIRS else raw)
    check=lambda:guard.pre_repair_v2_custody.catalog_extensions(tmp_path,live,yaml_load=guard._yaml,**guard._pre_repair_v2_custody_validation(managed=True))
    check()
    for name in sorted(c.TRANSITION|c.NEW_PINS|{c.a386.first.WORKFLOW,c.a386.v2.WORKFLOW,c.a386.broad.WORKFLOW}):
        p=tmp_path/name;orig=p.read_bytes();p.write_bytes(orig+b"\n# unauthorized drift\n")
        with pytest.raises(c.Hold):check()
        p.write_bytes(orig)
    p=tmp_path/c.a386.PLAN;p.rename(p.with_suffix(".alias"));p.symlink_to(p.with_suffix(".alias"))
    with pytest.raises(c.Hold):check()


def test_no_generic_repin_or_managed_hold():
    m=manifest();row,pins=c.validate_row(m,**validation())
    p=next(iter(c.TRANSITION))
    assert c.effective_pins({p:pins[p],"unrelated":"unchanged"},row)=={p:row["current_source_sha256"][p],"unrelated":"unchanged"}
    with pytest.raises(c.Hold,match="PIN_FROM"):c.effective_pins({p:"1"*64},row)
    with pytest.raises(c.Hold,match="STAGE"):c.validate_row(m,**validation(managed=False))

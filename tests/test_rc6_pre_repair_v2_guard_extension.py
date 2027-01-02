"""V2 source-only catalogue admission and exact predecessor custody."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]
C = guard.pre_repair_v2_custody
A = guard.ancestor_pre_repair_authority_v2


def manifest():
    return json.loads((ROOT / "ops/policy/retired-workflows.json").read_bytes())


def validation():
    return guard._pre_repair_v2_custody_validation(managed=True)


def test_exact_current_actor_and_predecessor():
    m = manifest()
    row, pins, actor_m, old = C.validate_row(m, **validation())
    assert len(m) == 51 and len(actor_m) == 50 and len(old) == 49
    assert A.digest_row(old) == A.BASE_MANIFEST_CANONICAL_SHA
    assert guard.pre_repair_v2_actor_manifest(m) == actor_m
    assert set(p for p in pins if C.effective_pins(pins, row)[p] != pins[p]) == C.TRANSITION
    result = guard.verify(ROOT)
    assert result["catalog_size"] == 22 and result["release_admission"] is False
    assert result["automatic_go"] is False and result["runtime"] == "NO_VERIFICADO"


@pytest.mark.parametrize("defect", ["old", "actor", "custody", "missing_actor", "missing_custody",
                                  "extra", "prior_pin", "current_equal", "unsafe_path", "stage"])
def test_rejected_even_if_current_custody_row_rehashed(defect):
    m = manifest()
    row = m[C.REVISION]
    opts = validation()
    if defect == "old":
        m[A.PREVIOUS_REVISION]["automatic_go"] = True
    elif defect == "actor":
        m[A.REVISION]["one_shot"] = False
    elif defect == "custody":
        row["runtime_authority"] = True
    elif defect == "missing_actor":
        del m[A.REVISION]
    elif defect == "missing_custody":
        del m[C.REVISION]
    elif defect == "extra":
        m["unreviewed"] = {}
    elif defect == "prior_pin":
        row["prior_source_sha256"][next(iter(C.TRANSITION))] = "1"*64
    elif defect == "current_equal":
        p = next(iter(C.TRANSITION))
        row["current_source_sha256"][p] = row["prior_source_sha256"][p]
    elif defect == "unsafe_path":
        row["current_source_sha256"]["scripts/arbitrary.py"] = "1"*64
    elif defect == "stage":
        opts["managed_stage"] = False
    opts["expected_revision_sha256"] = C.digest(row)
    with pytest.raises(ValueError):
        C.validate_row(m, **opts)


def test_old_authority_never_accepts_new_manifest():
    m = manifest()
    with pytest.raises(ValueError):
        guard.ancestor_pre_repair_authority.validate_row(m,
            expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
            expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
            managed_stage=True)


def test_exact_source_drift_denied(tmp_path):
    m = manifest()
    row, old, actor_m, _ = C.validate_row(m, **validation())
    actor_row = actor_m[A.REVISION]
    pins = {**C.source_pins(row, old), **actor_row["new_files_sha256"]}
    helper = guard._root_storage_bootstrap_module(ROOT)
    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)
    for path in pins:
        p = tmp_path / path
        p.parent.mkdir(parents=True, exist_ok=True)
        raw=(ROOT/path).read_bytes()
        p.write_bytes(helper.project_source(path,raw) if path in helper.PIN_PAIRS else raw)
    def check():
        C.catalog_extensions(tmp_path, m, yaml_load=guard._yaml, **validation())
        A.catalog_extension(tmp_path, actor_m,
            expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
            managed_stage=True, yaml_load=guard._yaml,
            source_verify=guard.fci_namespace_authority.verify_source)
    check()
    for path in sorted(C.TRANSITION | C.NEW_PINS | A.NEW_PATHS):
        p = tmp_path / path
        raw = p.read_bytes()
        p.write_bytes(raw+b"\n# drift\n")
        with pytest.raises(ValueError):
            check()
        p.write_bytes(raw)
    p = tmp_path / A.WORKFLOW
    other = p.with_suffix(".alias")
    p.rename(other)
    p.symlink_to(other)
    with pytest.raises(ValueError):
        check()

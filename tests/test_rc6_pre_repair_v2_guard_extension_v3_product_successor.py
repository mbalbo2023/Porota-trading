"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import current_prior, current_v2_catalog, copy_current_host_fixture


from pathlib import Path


import pytest


from scripts import rc6_workflow_authority_guard as guard


ROOT = Path(__file__).resolve().parents[1]


C = guard.pre_repair_v2_custody


A = guard.ancestor_pre_repair_authority_v2


def manifest():
    return current_prior()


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
    assert result["catalog_size"] == 23 and result["release_admission"] is False
    assert result["automatic_go"] is False and result["runtime"] == "NO_VERIFICADO"


def test_exact_source_drift_denied(tmp_path):
    m = manifest()
    row, old, actor_m, _ = C.validate_row(m, **validation())
    actor_row = actor_m[A.REVISION]
    pins = {**C.source_pins(row, old), **actor_row["new_files_sha256"]}
    for path in pins:
        p = tmp_path / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes((ROOT / path).read_bytes())
    copy_current_host_fixture(tmp_path)
    def check():
        current_v2_catalog(tmp_path, m, yaml_load=guard._yaml, **validation())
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

"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import current_prior, current_v2_catalog


from pathlib import Path


import pytest


from scripts import rc6_current_metadata_broad_authority as a


from scripts import rc6_workflow_authority_guard as guard


ROOT=Path(__file__).resolve().parents[1]


def manifest():return current_prior()


def validate(m,pin=None):
    return a.validate_row(m,expected_revision_sha256=pin or a.digest_row(m[a.REVISION]),
        expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)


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
    _,names=current_v2_catalog(ROOT,m,yaml_load=guard._yaml,
        **guard._pre_repair_v2_custody_validation(managed=True))
    assert names=={a.FILENAME}
    result=guard.verify(ROOT)
    assert result["catalog_size"]==23 and result["release_admission"] is False and result["runtime"]=="NO_VERIFICADO"

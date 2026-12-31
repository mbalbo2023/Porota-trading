"""Additive current V3 successor tests. Historical original remains sealed.
Derived reviewed assertions; V3 source authenticates all historical projections.
"""
from rc6_v3_current_product_fixture import current_prior, current_v2_catalog


from pathlib import Path


import pytest


from scripts import rc6_fci_namespace_authority_v2 as a


from scripts import rc6_workflow_authority_guard as guard


ROOT=Path(__file__).resolve().parents[1]


def manifest():return current_prior()


def test_exact_current_and_two_immutable_predecessor_rows():
    m=manifest();r=a.validate_row(m,expected_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
    f,s=a.predecessor_rows(m)
    assert a.digest_row(f)==a.FCI_PIN and a.digest_row(s)==a.SCHEDULE_PIN
    assert r["prior_fixture_sha256"]==a.PRIOR_FIXTURES
    assert r["prior_failed_diagnostic"]==a.PREVIOUS_FAILURE
    # The old row remains authoritative for spent-source bytes only; the new
    # source carries an explicit transition, verified independently below.
    with pytest.raises(a.Hold):a.verify_sources(ROOT,m,r,yaml_load=guard._yaml)
    # A386's immutable older source pins must reject the new current fixture bytes.
    with pytest.raises(a.Hold):
        guard.a386_custody.catalog_extensions(ROOT,m,expected_revision_sha256=guard.A386_CUSTODY_REVISION_SHA256,
            expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,
            expected_broad_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
            managed_stage=True,yaml_load=guard._yaml)
    with pytest.raises(a.Hold):
        guard.ancestor_catalog_custody.catalog_extensions(ROOT,m,yaml_load=guard._yaml,
            **guard._ancestor_custody_validation(managed=True))
    names,_=current_v2_catalog(ROOT,m,yaml_load=guard._yaml,
        **guard._pre_repair_v2_custody_validation(managed=True))
    assert names=={a.previous.FILENAME,a.FILENAME}
    assert guard.verify(ROOT)["catalog_size"]==23

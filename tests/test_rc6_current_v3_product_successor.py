"""Current full-source successor for immutable V2 workflow/canary fixture coverage.

No fixture rewrite, selector exclusion, transport, host, or release authority.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from scripts import rc6_ancestor_boundary_contract_v3 as A
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as C
from scripts import rc6_workflow_authority_guard as G
from rc6_v3_current_product_fixture import copy_current_host_fixture

ROOT = Path(__file__).resolve().parents[1]


def manifest():
    return json.loads((ROOT / "ops/policy/retired-workflows.json").read_bytes())


def test_current_exact_custody_preserves_legacy_and_remains_source_only():
    m = manifest()
    prior = G.ancestor_boundary_v3_previous_manifest(m)
    assert (len(m), len(prior)) == (53, 51)
    assert A.digest_row(prior) == A.BASE_MANIFEST_CANONICAL_SHA
    pins = C.legacy_fixture_pins(prior)
    assert set(pins) == C.LEGACY_V2_TEST_PATHS
    assert len(pins) == 13
    assert not set(pins) & C.CURRENT_V3_TEST_PATHS
    from scripts import rc6_a14_guard_transition as a14
    for p,h in pins.items():
        data=(ROOT/p).read_bytes()
        if hashlib.sha256(data).hexdigest()!=h:data=a14.historical_adapter_bytes(ROOT,p)
        assert hashlib.sha256(data).hexdigest()==h
    result = G.verify(ROOT)
    assert result["scope"] == "SOURCE_ONLY" and result["catalog_size"] == 23
    assert result["ancestor_boundary_v3_source_custody"] is True
    assert result["ancestor_boundary_v3_selector_admitted"] is False
    assert result["ancestor_boundary_v3_selector_state"] == C.SELECTOR_STATE
    assert result["release_admission"] is False and result["automatic_go"] is False
    assert result["runtime"] == "NO_VERIFICADO"


def test_predecessor_only_projection_does_not_accept_current_manifest():
    m = manifest()
    with pytest.raises(ValueError, match="PRE_REPAIR_V2_BASE_MANIFEST"):
        G.pre_repair_v2_previous_manifest(m)
    prior = G.ancestor_boundary_v3_previous_manifest(m)
    assert len(G.pre_repair_v2_previous_manifest(prior)) == 49


@pytest.mark.parametrize("row", [A.REVISION, C.REVISION, A.PREVIOUS_REVISION])
def test_current_projection_rejects_unsealed_authority_change(row):
    m = deepcopy(manifest())
    m[row]["automatic_go"] = True
    with pytest.raises(ValueError):
        G.ancestor_boundary_v3_previous_manifest(m)


@pytest.fixture
def current_catalog(tmp_path):
    """Materialize the complete exact guard fixture (including successor pins)."""
    m = manifest()
    row, actor_row, _, prior = C.validate_row(m, **G._ancestor_boundary_v3_validation(managed=True))
    pins = {**C.legacy_fixture_pins(prior), **prior[A.PREVIOUS_REVISION]["new_files_sha256"],
            **A.HISTORICAL_SOURCE_PINS, **actor_row["new_files_sha256"], **row["new_files_sha256"],
            **row["current_source_sha256"], **row["selector_scope"]["selector_identity_source_sha256"]}
    from scripts import rc6_a14_guard_transition as a14
    paths = set(pins) | set(a14.NEW_PINS) | set(a14.PIN_PAIRS) | set(a14.PROFILE_POST) | {a14.MODULE} | set(G.SOURCE_HOLD_FIXTURE_FILES) | {".github/dependabot.yml",
        "ops/policy/retired-workflows.json", "ops/policy/porota-policy.yaml"}
    paths |= {str(p.relative_to(ROOT)) for p in (ROOT / ".github/workflows").iterdir() if p.is_file()}
    for p in sorted(paths):
        source = ROOT / p
        target = tmp_path / p
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    copy_current_host_fixture(tmp_path)
    assert G.verify(tmp_path)["ancestor_boundary_v3_source_custody"] is True
    return tmp_path


@pytest.mark.parametrize("path,reason", [
    (G.CONTROL_CANARY_SCRIPT, "CONTROL_CANARY_HOSTED_BYTES_DRIFT"),
    (A.CONTRACT_PATH, "WORKFLOW_AUTHORITY_V3_CUSTODY_DENIED"),
    (f"{G.WORKFLOWS}/{G.MANAGED_PREDEPLOY}", "RETAINED_BYTES_DRIFT"),
])
def test_current_full_catalog_detects_bytes_drift(current_catalog, path, reason):
    target = current_catalog / path
    target.write_bytes(target.read_bytes() + b"\n# test-only drift\n")
    with pytest.raises(G.WorkflowAuthorityRed, match=reason):
        G.verify(current_catalog)


def test_stage_zd_fixture_requires_complete_exact_transition_and_never_repairs_drift(tmp_path):
    from rc6_v3_current_product_fixture import current_host_transition
    module = G.p1_b4_source_transition
    with pytest.raises(module.Hold, match="CURRENT_TEST_TRANSITION_MISSING"):
        current_host_transition(tmp_path)
    transition = copy_current_host_fixture(tmp_path)
    assert set(transition) == module.INHERITED
    name = sorted(module.PATHS)[0]
    path = tmp_path / name
    original = path.read_bytes()
    modified = original + b"\n# fixture drift\n"
    path.write_bytes(modified)
    with pytest.raises(module.Hold, match="CURRENT_TEST_FIXTURE_DRIFT"):
        copy_current_host_fixture(tmp_path)
    assert path.read_bytes() == modified
    path.write_bytes(original)
    assert current_host_transition(tmp_path) == transition
    path.unlink()
    path.symlink_to(ROOT / name)
    with pytest.raises(module.Hold, match="CURRENT_TEST_FIXTURE_ALIAS"):
        copy_current_host_fixture(tmp_path)
    assert path.is_symlink()

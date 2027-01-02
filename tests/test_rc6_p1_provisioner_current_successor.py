"""Current exact P1 provisioner custody, no host changes or legacy test retirement."""
import hashlib
import json
from pathlib import Path
import pytest
from scripts import rc6_workflow_authority_guard as guard
from scripts import rc6_provisioner_source_custody as old_custody
from scripts import rc6_p1_b4_source_transition as p1

ROOT = Path(__file__).resolve().parents[1]


def test_current_exact_p1_provisioner_fixture_and_host_projection():
    manifest = json.loads((ROOT / "ops/policy/retired-workflows.json").read_bytes())
    opts = guard._provisioner_custody_validation(managed=True)
    row, old = old_custody.validate_row(manifest, **opts)
    current = old_custody.effective_pins(old, row)
    assert {p for p in old if old[p] != current[p]} == old_custody.TRANSITION
    assert all(row[k] is False for k in old_custody.FALSE_FIELDS)
    prior = manifest[old_custody.PREVIOUS_ACCESS]["current_bounded_files_sha256"]
    assert prior[old_custody.HOST] == row["prior_host_sha256"]

    fixtures = {**row["current_product_fixture_sha256"], **row["new_files_sha256"]}
    unchanged_history = "tests/test_rc6_provisioner_private_dir.py"
    changed_fixture = "tests/test_porota_rootless_host.py"
    assert hashlib.sha256((ROOT / unchanged_history).read_bytes()).hexdigest() == fixtures[unchanged_history]
    assert hashlib.sha256((ROOT / changed_fixture).read_bytes()).hexdigest() != fixtures[changed_fixture]
    with pytest.raises(old_custody.Hold, match="FCI_NAMESPACE_AUTHORITY_SOURCE"):
        old_custody.bounded_effective_pins(ROOT, manifest, prior, **opts)

    # Exact current observer and effective projection from the existing guard.
    # Global protected V3 stage authentication still belongs to guard.verify.
    assert guard.ANCESTOR_BOUNDARY_V3_REVISION in manifest
    assert guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION in manifest
    transition = p1.observe(ROOT, managed=True, has_v3=True,
                            expected_digest=guard.P1_B4_SOURCE_TRANSITION_SHA256)
    assert set(transition) == p1.INHERITED
    current_fixtures = p1.effective(fixtures, transition)
    assert {n for n in fixtures if current_fixtures[n] != fixtures[n]} == {changed_fixture}
    assert current_fixtures[unchanged_history] == fixtures[unchanged_history]
    old_custody.ancestor.a386.first.verify_source(ROOT, {"files_sha256": current_fixtures})

    provisioner_stage = {**prior, old_custody.HOST: row["current_host_sha256"]}
    projected = p1.effective(provisioner_stage, transition)
    expected_bounded_delta = {old_custody.HOST, "scripts/porota_actions_host.py",
                              "tests/test_porota_actions_host.py"}
    assert {p for p in prior if projected[p] != prior[p]} == expected_bounded_delta
    for name in expected_bounded_delta:
        assert projected[name] == hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
    assert old_custody.ancestor.a386.first.digest_row(row) == guard.PROVISIONER_CUSTODY_REVISION_SHA256

    # Reject altered stage, digest, predecessor and scope. A forged after-pin
    # also cannot pass the actual byte-verification step used by the guard.
    for kwargs in ({"managed":False, "has_v3":True, "expected_digest":guard.P1_B4_SOURCE_TRANSITION_SHA256},
                   {"managed":True, "has_v3":False, "expected_digest":guard.P1_B4_SOURCE_TRANSITION_SHA256},
                   {"managed":True, "has_v3":True, "expected_digest":"1"*64}):
        with pytest.raises(p1.Hold):
            p1.observe(ROOT, **kwargs)
    with pytest.raises(p1.Hold, match="PIN_SCOPE"):
        p1.effective(fixtures, {**transition, "tests/arbitrary.py":("1"*64,"2"*64)})
    with pytest.raises(p1.Hold, match="PIN_FROM"):
        p1.effective({**fixtures, changed_fixture:"1"*64}, transition)
    forged = {**transition, changed_fixture:(transition[changed_fixture][0],"2"*64)}
    with pytest.raises(old_custody.Hold, match="FCI_NAMESPACE_AUTHORITY_SOURCE"):
        old_custody.ancestor.a386.first.verify_source(ROOT, {"files_sha256":p1.effective(fixtures,forged)})

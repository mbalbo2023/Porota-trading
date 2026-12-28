"""Miniature local Git inputs only; no collection/execution or authority."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess

import pytest

from scripts import rc6_control_partition_runner as runner
from scripts import rc6_dual_suite_plan as dual


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def git(root, *args):
    return subprocess.check_output(["/usr/bin/git", "-C", str(root), *args],
                                   text=True, stderr=subprocess.DEVNULL).strip()


def mini_bundle(base, name, files):
    root = base / name
    root.mkdir()
    git(root, "init", "-q", "--template=")
    git(root, "config", "user.name", "Synthetic")
    git(root, "config", "user.email", "synthetic@example.invalid")
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    git(root, "add", "-A")
    git(root, "commit", "-qm", name)
    bundle = base / (name + ".bundle")
    git(root, "bundle", "create", str(bundle), "HEAD")
    return bundle, git(root, "rev-parse", "HEAD"), git(root, "rev-parse", "HEAD^{tree}")


@pytest.fixture
def inputs(tmp_path, monkeypatch):
    forbidden = "raise AssertionError('PREPARATION MUST NEVER EXECUTE')\n"
    historical, hsha, htree = mini_bundle(tmp_path, "old", {
        "tests/test_old.py": forbidden, "tests/test_current.py": forbidden})
    # Fixture uses two real local Git commits, not the production historical pin.
    monkeypatch.setattr(dual, "HISTORY", hsha)
    monkeypatch.setattr(dual, "HISTORY_TREE", htree)
    plan = {"schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
            "historical_commit": hsha, "historical_tree": htree,
            "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
            "application_partition_activated": False, "automatic_go": False,
            "future_control": {"current_modules": ["tests/test_current.py"],
                               "historical_modules": ["tests/test_old.py"],
                               "historical_exact_nodes": ["tests/test_current.py::test_moved"],
                               "historical_whole_module_nodes": ["tests/test_old.py::test_whole"]}}
    current, csha, ctree = mini_bundle(tmp_path, "new", {
        "tests/test_current.py": forbidden, dual.POLICY: json.dumps(plan),
        ".github/control-ci-pytest.ini": "[pytest]\n"})
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    pins = {"schema": "rc6.control-local-ingress-pins.v1", "purpose": "OFFHOST_PREPARATION_ONLY",
            "identity": {"repository": dual.REPO, "workflow_path": dual.CONTROL_WORKFLOW,
                         "candidate_sha": csha, "candidate_tree_sha": ctree, "run_id": 17, "run_attempt": 1},
            "plan_sha256": dual.canonical_digest(plan),
            "bundle_sha256": {"HISTORICAL": digest(historical.read_bytes()), "CURRENT": digest(current.read_bytes())},
            "plugin_sha256": {name: digest((Path(runner.__file__).parent / name).read_bytes())
                              for name in runner.TRUSTED_PLUGIN_FILES},
            "namespace_tool_sha256": {"unshare": "a"*64, "bwrap": "b"*64, "setpriv": "c"*64}}
    monkeypatch.setattr(runner, "_run_pytest", lambda *a, **k: pytest.fail("no candidate execution"))
    monkeypatch.setattr(runner.namespace, "verify_tools", lambda *a, **k: pytest.fail("not a tool attestation"))
    return pins, {"HISTORICAL": historical, "CURRENT": current}, private


def prepare(inputs, **delta):
    from scripts import rc6_control_local_ingress as ingress
    pins, bundles, parent = inputs
    raw = canonical(pins)
    return ingress.prepare_local_control_ingress(**{
        "pins_json": raw, "expected_pins_sha256": digest(raw),
        "bundles": bundles, "private_parent": parent, **delta})


def test_real_two_phase_bundle_preparation_is_private_nonexecuting(inputs):
    pins, bundles, parent = inputs
    result = prepare(inputs)
    assert result["status"] == "LOCAL_CONTROL_INGRESS_PREPARED_MATCH_ONLY"
    assert result["trusted_provenance"] == "NO_VERIFICADO"
    assert result["plan_sha256"] == pins["plan_sha256"]
    assert result["expected_pins_sha256"] == digest(canonical(pins))
    for flag in ("collector_executed", "namespace_tools_verified", "runtime_dependencies_verified",
                 "hosted_identity_verified", "network_isolation_certified", "independent_collection_certified",
                 "physical_custody_certified", "artifact_admission", "release_authority",
                 "runtime_authority", "automatic_go"):
        assert result[flag] is False
    assert set(result["phases"]) == set(bundles)
    roots = []
    for phase, row in result["phases"].items():
        root, evidence = Path(row["local_source_root"]), Path(row["local_evidence_parent"])
        roots.extend([root, evidence])
        assert root.is_relative_to(parent) and evidence.is_relative_to(parent)
        assert stat.S_IMODE(root.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(evidence.stat().st_mode) == 0o700
        assert not list(evidence.iterdir())
        assert git(root, "rev-parse", "HEAD") == row["source_sha"]
        assert git(root, "rev-parse", "HEAD^{tree}") == row["source_tree_sha"]
        assert git(root, "remote") == git(root, "for-each-ref") == ""
        assert (root / ".git" / "HEAD").read_text().strip() == row["source_sha"]
        assert row["bundle_sha256"] == pins["bundle_sha256"][phase]
    assert all(a != b and a not in b.parents and b not in a.parents
               for i, a in enumerate(roots) for b in roots[i+1:])
    assert "test_moved" not in json.dumps(result)
    assert len(list(parent.iterdir())) == 1


@pytest.mark.parametrize("mutation", ["digest", "oversize", "duplicate", "attempt", "plan",
                                      "plugin", "historical_bundle", "current_bundle", "alias",
                                      "historical_commit", "symlink", "private_mode", "extra", "namespace"])
def test_reject_bad_external_pins_or_phase_bytes_without_partial_workspace(inputs, mutation):
    from scripts import rc6_control_local_ingress as ingress
    pins, bundles, parent = inputs
    delta = {}
    if mutation == "digest":
        delta["expected_pins_sha256"] = "f"*64
    elif mutation == "oversize":
        raw = b" " * (ingress.MAX_PINS_BYTES + 1)
        delta.update(pins_json=raw, expected_pins_sha256=digest(raw))
    elif mutation == "duplicate":
        raw = canonical(pins).replace(b'"purpose":', b'"purpose":"wrong","purpose":')
        delta.update(pins_json=raw, expected_pins_sha256=digest(raw))
    elif mutation == "attempt":
        pins["identity"]["run_attempt"] = 2
    elif mutation == "plan":
        pins["plan_sha256"] = "f"*64
    elif mutation == "plugin":
        pins["plugin_sha256"]["rc6_ci_pytest_identity.py"] = "f"*64
    elif mutation == "historical_bundle":
        pins["bundle_sha256"]["HISTORICAL"] = "f"*64
    elif mutation == "current_bundle":
        pins["bundle_sha256"]["CURRENT"] = "f"*64
    elif mutation == "alias":
        bundles["HISTORICAL"] = bundles["CURRENT"]
        pins["bundle_sha256"]["HISTORICAL"] = pins["bundle_sha256"]["CURRENT"]
    elif mutation == "historical_commit":
        other, _, _ = mini_bundle(parent.parent, "other", {"tests/test_old.py": "raise AssertionError()"})
        bundles["HISTORICAL"] = other
        pins["bundle_sha256"]["HISTORICAL"] = digest(other.read_bytes())
    elif mutation == "symlink":
        link = parent.parent / "link.bundle"
        link.symlink_to(bundles["HISTORICAL"])
        bundles["HISTORICAL"] = link
    elif mutation == "private_mode":
        parent.chmod(0o755)
    elif mutation == "extra":
        pins["autoapprove"] = False
    elif mutation == "namespace":
        pins["namespace_tool_sha256"]["unshare"] = "0"*64
    with pytest.raises(ingress.IngressHold):
        prepare(inputs, **delta)
    assert list(parent.iterdir()) == []

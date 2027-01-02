"""Exact historical fixture exception: every drift is fail-closed."""
import json
from pathlib import Path

import pytest

from scripts import porota_secret_scan as scan


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def legacy_root(tmp_path):
    policy = ROOT / scan.LEGACY_FIXTURE_POLICY
    data = json.loads(policy.read_bytes())
    destination = tmp_path / scan.LEGACY_FIXTURE_POLICY
    destination.parent.mkdir(parents=True)
    destination.write_bytes(policy.read_bytes())
    paths = [row["path"] for row in data["fixtures"]]
    for rel in paths:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((ROOT / rel).read_bytes())
    return tmp_path, paths


def test_only_exact_reviewed_findings_are_exempt(legacy_root):
    root, paths = legacy_root
    result = scan.scan_repository(root, paths)
    assert result["status"] == "GREEN"
    assert result["reviewed_legacy_fixture_findings"] == 13
    # The generic detector remains unchanged, and deleting the policy cannot
    # yield GREEN even for previously reviewed fixture files.
    (root / scan.LEGACY_FIXTURE_POLICY).unlink()
    result = scan.scan_repository(root, paths)
    assert result["status"] == "FAILED"
    assert result["reviewed_legacy_fixture_findings"] == 0
    assert len(result["findings"]) == 13


def test_source_byte_drift_revokes_whole_file_exception(legacy_root):
    root, paths = legacy_root
    path = root / paths[0]
    path.write_bytes(path.read_bytes() + b"\n")
    result = scan.scan_repository(root, paths)
    assert result["status"] == "FAILED"
    assert {"path": paths[0], "line": 1, "kind": "LEGACY_FIXTURE_CONTENT_DRIFT"} in result["findings"]
    assert any(f["path"] == paths[0] and f["kind"] == "SENSITIVE_ASSIGNMENT"
               for f in result["findings"])
    assert result["reviewed_legacy_fixture_findings"] == 12


@pytest.mark.parametrize("inside", [True, False])
def test_new_credential_shape_is_never_hidden(legacy_root, inside):
    root, paths = legacy_root
    target = paths[0] if inside else "tests/test_new_unreviewed.py"
    path = root / target
    raw = path.read_bytes() if inside else b""
    token = "AK" + "IA" + ("A" * 16)
    path.write_bytes(raw + ("\n# " + token + "\n").encode())
    result = scan.scan_repository(root, paths if inside else paths + [target])
    assert result["status"] == "FAILED"
    assert any(f["path"] == target and f["kind"] == "AWS_ACCESS_KEY"
               for f in result["findings"])
    assert token not in repr(result)


def test_allowlist_metadata_tamper_cannot_expand_exceptions(legacy_root):
    root, paths = legacy_root
    policy = root / scan.LEGACY_FIXTURE_POLICY
    data = json.loads(policy.read_bytes())
    data["fixtures"][0]["findings"][0]["line"] += 1
    policy.write_text(json.dumps(data), encoding="utf-8")
    result = scan.scan_repository(root, paths)
    assert result["status"] == "FAILED"
    assert result["reviewed_legacy_fixture_findings"] == 0
    assert {"path": scan.LEGACY_FIXTURE_POLICY, "line": 1,
            "kind": "LEGACY_FIXTURE_POLICY_INVALID"} in result["findings"]


def test_new_detector_match_on_exact_blob_is_not_exempt(legacy_root, monkeypatch):
    root, paths = legacy_root
    original = scan.scan_text
    def detect(path, text):
        rows = original(path, text)
        if path == paths[0]:
            rows.append({"path": path, "line": 1, "kind": "AWS_ACCESS_KEY"})
        return rows
    monkeypatch.setattr(scan, "scan_text", detect)
    result = scan.scan_repository(root, paths)
    assert result["status"] == "FAILED"
    assert result["reviewed_legacy_fixture_findings"] == 13
    assert result["findings"] == [{"path": paths[0], "line": 1, "kind": "AWS_ACCESS_KEY"}]


def test_detector_loss_cannot_turn_fixture_into_silent_green(legacy_root, monkeypatch):
    root, paths = legacy_root
    original = scan.scan_text
    def detect(path, text):
        return [] if path == paths[0] else original(path, text)
    monkeypatch.setattr(scan, "scan_text", detect)
    result = scan.scan_repository(root, paths)
    assert result["status"] == "FAILED"
    assert result["findings"] == [{"path": paths[0], "line": 1, "kind": "LEGACY_FIXTURE_FINDINGS_DRIFT"}]


def test_full_scan_rejects_missing_fixture_and_untracked_policy(legacy_root, monkeypatch):
    root, paths = legacy_root
    (root / paths[0]).unlink()
    monkeypatch.setattr(scan, "tracked_files", lambda root: paths[1:] + [scan.LEGACY_FIXTURE_POLICY])
    result = scan.scan_repository(root)
    assert result["status"] == "FAILED"
    assert {"path": paths[0], "line": 1, "kind": "LEGACY_FIXTURE_CONTENT_DRIFT"} in result["findings"]
    monkeypatch.setattr(scan, "tracked_files", lambda root: paths[1:])
    result = scan.scan_repository(root)
    assert result["status"] == "FAILED"
    assert result["reviewed_legacy_fixture_findings"] == 0
    assert {"path": scan.LEGACY_FIXTURE_POLICY, "line": 1,
            "kind": "LEGACY_FIXTURE_POLICY_INVALID"} in result["findings"]


def test_r334_exact_param_id_migration_never_allows_new_credential_bytes(legacy_root):
    import hashlib
    from collections import Counter
    root, paths = legacy_root
    rel = scan._R334_FIXTURE_PATH
    path = root / rel
    current = path.read_bytes()
    assert hashlib.sha256(current).hexdigest() == scan._R334_FIXTURE_POST
    assert current.count(scan._R334_PARAM_POST) == 1
    original = current.replace(scan._R334_PARAM_POST, scan._R334_PARAM_PRE, 1)
    assert hashlib.sha256(original).hexdigest() == scan._R334_FIXTURE_PRE
    # Findings (including exact lines and detector types) stay identical;
    # the old raw fixture and exact one-line successor both remain admissible.
    assert Counter(scan._finding_key(f) for f in scan.scan_text(rel, current.decode())) == Counter(
        scan._finding_key(f) for f in scan.scan_text(rel, original.decode()))
    for data in (original, current):
        path.write_bytes(data)
        result = scan.scan_repository(root, paths)
        assert result["status"] == "GREEN"
        assert result["reviewed_legacy_fixture_findings"] == 13
    # Preserve path and old findings but mutate an actual pre-existing
    # credential-shaped value without logging or adding it to source text.
    text = current.decode()
    matches = list(scan.SENSITIVE_ASSIGNMENT.finditer(text))
    assert matches
    target = matches[0]
    synthetic = "unreviewed-fixture-value"
    tampered = (text[:target.start(2)] + synthetic + text[target.end(2):]).encode()
    for data in (tampered, current + b"\n", current.replace(scan._R334_PARAM_POST, scan._R334_PARAM_POST + b" ", 1)):
        path.write_bytes(data)
        result = scan.scan_repository(root, paths)
        assert result["status"] == "FAILED"
        assert {"path": rel, "line": 1, "kind": "LEGACY_FIXTURE_CONTENT_DRIFT"} in result["findings"]
        assert result["reviewed_legacy_fixture_findings"] == 10
        assert synthetic not in repr(result)

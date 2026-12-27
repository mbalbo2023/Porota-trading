"""The hourly runtime publisher must preserve evidence while bounding live inventories."""
import gc
import json
from pathlib import Path
import shlex
import weakref

import pytest

import ops_runtime_evidence_rc6 as evidence
from tests import test_ws_infra_12_runtime_evidence as fixtures


def test_hourly_commit_skips_full_report_diffstat():
    publisher = Path(evidence.__file__).parent / "scripts/porota_publish_runtime_evidence_github_rc6.sh"
    commands = [shlex.split(line) for line in publisher.read_text().replace("\\\n", " ").splitlines()
                if line.lstrip().startswith("git ")]
    commit, = [command for command in commands if "commit" in command]
    assert "--quiet" in commit


def test_previous_bundle_released_before_opening_inventory(tmp_path, monkeypatch):
    db, mode, deploy, frozen, manifest = fixtures.inputs(tmp_path)

    def build(previous):
        return evidence.build_bundle(
            db_path=db, operation_mode_path=mode, deploy_state_path=deploy,
            frozen_path=frozen, manifest_path=manifest, previous_path=previous,
            freshness_seconds=3600, include_ppi_watch=False, current=fixtures.NOW,
        )

    expected = build(None)
    key = expected["instruments"][0]["identity"]["identity_key"]
    prior = tmp_path / "previous.json"
    prior.write_text(json.dumps({"schema": evidence.SCHEMA, "instruments": [
        {"identity": {"identity_key": key}, "readiness": {"status": "READY_PAPER"}},
        {"identity": {"identity_key": key}, "readiness": {"status": "NO_READY"},
         "market_observation": {"detail": "x" * 100_000}},
    ]}))

    class PriorBundle(dict):
        pass

    prior_refs = []
    read, connect = evidence._json_object, evidence.connect_readonly

    def tracked_read(path):
        value = read(path)
        if path == prior:
            value = PriorBundle(value)
            prior_refs.append(weakref.ref(value))
        return value

    def tracked_connect(path):
        gc.collect()
        assert len(prior_refs) == 1 and prior_refs[0]() is None
        return connect(path)

    monkeypatch.setattr(evidence, "_json_object", tracked_read)
    monkeypatch.setattr(evidence, "connect_readonly", tracked_connect)
    current = build(prior)
    evidence.validate_bundle(current)
    change = {"identity_key": key, "before": "NO_READY", "after": "READY_PAPER"}
    expected["delta"] = {"state": "VERIFIED", "promotions": [change], "demotions": [], "changed": [change]}
    assert current == expected


def test_empty_prior_ledger_differs_from_missing_or_malformed():
    current = [{"identity": {"identity_key": "A"}, "readiness": {"status": "NO_READY"}}]
    for previous in ({}, {"schema": evidence.SCHEMA, "instruments": None},
                     {"schema": "wrong", "instruments": []}):
        assert evidence._delta(previous, current)["state"] == "NO_VERIFICADO"
    valid = evidence._delta({"schema": evidence.SCHEMA, "instruments": []}, current)
    assert valid["state"] == "VERIFIED"
    assert valid["changed"] == [{"identity_key": "A", "before": "ABSENT", "after": "NO_READY"}]


def test_repeated_fields_do_not_skip_sanitizer_for_nested_values_or_keys():
    prefix = [{f"field_{i}": f"value_{i}"} for i in range(600)]
    with pytest.raises(evidence.EvidenceError, match="SANITIZER_FORBIDDEN_KEY"):
        evidence.assert_sanitized(prefix + [{"rows": [{"access_token": "redacted"}]}])
    with pytest.raises(evidence.EvidenceError, match="SANITIZER_FORBIDDEN_VALUE"):
        evidence.assert_sanitized(prefix + [{"rows": [{"field_0": "bearer"}]}])
    # A string allowed as a key still requires the separate value/path check.
    with pytest.raises(evidence.EvidenceError, match="SANITIZER_FORBIDDEN_VALUE"):
        evidence.assert_sanitized([{"/opt/data/report": 1}, {"detail": "/opt/data/report"}])

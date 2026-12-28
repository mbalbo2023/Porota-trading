"""The managed Actions controller must not reuse a release tree across runs."""
import json
import os

import pytest

from scripts import porota_rootless_host as host


@pytest.fixture
def claim_args(tmp_path):
    release = {"source_sha": "a" * 40, "source_tree": "b" * 40,
               "image_id": "sha256:" + "c" * 64,
               "build_run_id": 21, "build_run_attempt": 1}
    managed_ci = {
        "schema": "rc6.managed-ci.v1", "repository": "mbalbo2023/Porota-trading",
        "source_sha": release["source_sha"], "source_tree": release["source_tree"],
        "ci_run_id": 11, "ci_run_attempt": 1, "control_job_id": 12,
        "product_job_id": 13, "predeploy_run_id": 21, "predeploy_run_attempt": 1,
    }
    receipt = {"schema": "porota.release.download.v1",
               **{key: release[key] for key in ("source_sha", "source_tree", "image_id")},
               "run_id": 21, "run_attempt": 1, "artifact_id": 22,
               "artifact_digest": "sha256:" + "d" * 64, "deployment_sha": release["source_sha"],
               "managed_ci": managed_ci, "promotion_run_id": 31, "promotion_run_attempt": 1}
    return {"state": tmp_path, "release": release,
            "raw_download": json.dumps(receipt).encode(), "managed_ci": managed_ci,
            "attempt": "31-1", "current": {"source_tree": "e" * 40}}


def test_exact_claim_durable_and_rejects_different_run_same_tree(claim_args):
    record = host.reserve_managed_promotion(**claim_args)
    path = claim_args["state"] / "consumed-promotions" / ("b" * 40 + ".json")
    assert json.loads(path.read_text()) == record
    assert record["state"] == "RESERVED_NO_REUSE"
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    receipt = json.loads(claim_args["raw_download"])
    receipt["promotion_run_id"] = 32
    claim_args.update(attempt="32-1", raw_download=json.dumps(receipt).encode())
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_ALREADY_RESERVED"):
        host.reserve_managed_promotion(**claim_args)
    assert json.loads(path.read_text()) == record


@pytest.mark.parametrize("field,value", [
    ("promotion_run_id", 32),
    ("promotion_run_attempt", 2),
    ("deployment_sha", "e" * 40),
    ("managed_ci", {"schema": "mismatch"}),
])
def test_receipt_mismatch_rejected_before_claim(claim_args, field, value):
    receipt = json.loads(claim_args["raw_download"])
    receipt[field] = value
    claim_args["raw_download"] = json.dumps(receipt).encode()
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_IDENTITY_MISMATCH"):
        host.reserve_managed_promotion(**claim_args)
    assert not (claim_args["state"] / "consumed-promotions").exists()


def test_already_current_rejected(claim_args):
    claim_args["current"]["source_tree"] = claim_args["release"]["source_tree"]
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_ALREADY_CURRENT"):
        host.reserve_managed_promotion(**claim_args)


def test_interrupted_empty_claim_is_not_reusable(claim_args):
    parent = claim_args["state"] / "consumed-promotions"
    parent.mkdir(mode=0o700)
    (parent / ("b" * 40 + ".json")).touch(mode=0o600)
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_ALREADY_RESERVED"):
        host.reserve_managed_promotion(**claim_args)


def test_symlink_parent_rejected(claim_args, tmp_path):
    original = tmp_path / "unrelated"
    original.mkdir(mode=0o700)
    (tmp_path / "consumed-promotions").symlink_to(original)
    with pytest.raises(host.Hold, match="PATH_ALIAS"):
        host.reserve_managed_promotion(**claim_args)
    assert not list(original.iterdir())


def test_failed_persistence_burns_claim(claim_args, monkeypatch):
    real_fsync = os.fsync
    def fail(_fd):
        raise OSError("simulated persistence error")
    monkeypatch.setattr(os, "fsync", fail)
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_RESERVATION_FAILED"):
        host.reserve_managed_promotion(**claim_args)
    monkeypatch.setattr(os, "fsync", real_fsync)
    with pytest.raises(host.Hold, match="MANAGED_PROMOTION_ALREADY_RESERVED"):
        host.reserve_managed_promotion(**claim_args)

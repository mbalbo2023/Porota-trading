"""A historical HOLD fixture must not leak successor workflow bytes."""
import base64
import hashlib
import json
from pathlib import Path
import zlib

import pytest

from test_rc6_workflow_authority_v3_successor import repo, ROOT, guard
import test_rc6_workflow_authority_v3_successor as fixture_module


def test_exact_pre_v3_hold_reaches_real_guard_and_denies_actor_reentry(repo):
    before = guard.verify(repo)
    assert before["stage"] == "SOURCE_BRIDGE_HOLD"
    assert before["catalog_size"] == 15
    assert before["automatic_go"] is False
    assert before["runtime"] == "NO_VERIFICADO"
    assert not (repo / guard.ancestor_boundary_v3.WORKFLOW).exists()
    for path, (size, expected) in fixture_module._PRE_V3_FILES.items():
        data = (repo / path).read_bytes()
        assert (len(data), hashlib.sha256(data).hexdigest()) == (size, expected)
    assert not (repo / guard.fci_namespace_authority_v2.PLAN).exists()
    target = repo / guard.ancestor_boundary_v3.WORKFLOW
    target.write_bytes((ROOT / guard.ancestor_boundary_v3.WORKFLOW).read_bytes())
    with pytest.raises(guard.WorkflowAuthorityRed, match="WORKFLOW_AUTHORITY_V3_CUSTODY_PAIR"):
        guard.verify(repo)


def test_exact_pre_v3_archive_validates_every_member_before_writing(tmp_path, monkeypatch):
    # This is a synthetically forged archive. Rehashing changed bytes must not
    # change the pre-existing immutable source digest accepted by the fixture.
    archive = json.loads(fixture_module._PRE_V3_FIXTURE.read_bytes())
    last = "tests/test_rc6_main_ci_scope.py"
    row = archive["files"][last]
    data = zlib.decompress(base64.b64decode(row["zlib_base64"]))
    changed = bytes((data[0] ^ 1,)) + data[1:]
    row.update(sha256=hashlib.sha256(changed).hexdigest(),
               zlib_base64=base64.b64encode(zlib.compress(changed)).decode("ascii"))
    forged = tmp_path / "forged.json"
    forged.write_text(json.dumps(archive))
    monkeypatch.setattr(fixture_module, "_PRE_V3_FIXTURE", forged)
    dest = tmp_path / "isolated"
    dest.mkdir()
    marker = dest / ".sentinel"
    marker.write_bytes(b"unchanged")
    with pytest.raises(ValueError, match="PRE_V3_FIXTURE_PIN"):
        fixture_module.restore_exact_pre_v3_fixture(dest)
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")) == [".sentinel"]
    assert marker.read_bytes() == b"unchanged"


def test_exact_pre_v3_archive_rejects_payload_mismatch_and_trailing_stream(tmp_path, monkeypatch):
    archive = json.loads(fixture_module._PRE_V3_FIXTURE.read_bytes())
    row = archive["files"][".github/workflows/ci.yml"]
    packed = base64.b64decode(row["zlib_base64"])
    row["zlib_base64"] = base64.b64encode(packed + b"trailing").decode("ascii")
    forged = tmp_path / "trailing.json"
    forged.write_text(json.dumps(archive))
    monkeypatch.setattr(fixture_module, "_PRE_V3_FIXTURE", forged)
    dest = tmp_path / "isolated"
    dest.mkdir()
    with pytest.raises(ValueError, match="PRE_V3_FIXTURE_BYTES"):
        fixture_module.restore_exact_pre_v3_fixture(dest)
    assert not list(dest.iterdir())

"""The lock audit reads only fixed-name lstat metadata, never file contents."""
from contextlib import nullcontext
from datetime import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scripts import rc6_supervision_readonly as probe


AT = datetime.fromisoformat("2026-12-08T21:00:00+00:00")
REQUEST = {"schema": probe.REQUEST, "slot": "2026-12-08T18-00", "detail": probe.LOCK_CUSTODY_DETAIL,
           "product_sha": "1" * 40, "source_sha": "2" * 40, "source_tree": "3" * 40,
           "image_id": "sha256:" + "4" * 64}


@pytest.fixture
def state(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir(mode=0o700)
    return directory


def test_legacy_0644_is_observed_without_opening_contents_or_repair(state, monkeypatch):
    lock = state / probe.SOURCE_CYCLE_LOCK
    lock.write_bytes(b"PRIVATE_CONTENT_MUST_NEVER_BE_EXPORTED")
    lock.chmod(0o644)
    before = lock.lstat()
    calls, original_open = [], os.open
    def open_directory_only(path, flags, *args, **kwargs):
        calls.append((path, flags))
        assert Path(path) == state
        assert flags & os.O_DIRECTORY and flags & os.O_NOFOLLOW
        assert not flags & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR)
        return original_open(path, flags, *args, **kwargs)
    monkeypatch.setattr(probe.os, "open", open_directory_only)
    monkeypatch.setattr(Path, "read_bytes", lambda *a: pytest.fail("content read"))
    monkeypatch.setattr(Path, "read_text", lambda *a, **k: pytest.fail("content read"))
    monkeypatch.setattr(probe.os, "chmod", lambda *a, **k: pytest.fail("chmod"))
    result = probe.lock_custody_values(state, os.getuid())
    row = result["lock_lstat"]
    assert row["exists"] and row["type"] == "REGULAR" and row["mode"] == "0o644"
    assert row["uid"] == before.st_uid and row["gid"] == before.st_gid
    assert row["device"] == before.st_dev and row["inode"] == before.st_ino
    assert row["nlink"] == 1 and row["matches_user_lock_custody"] is False
    assert result["state_directory"]["matches_private_state_custody"]
    assert all(result[key] is False for key in ("child_file_opened", "file_contents_read", "permissions_changed", "flock_performed", "lock_created"))
    assert "PRIVATE_CONTENT" not in json.dumps(result) and len(calls) == 1
    assert lock.lstat() == before


@pytest.mark.parametrize("kind", ["private", "symlink", "fifo", "hardlink", "foreign_owner", "missing"])
def test_metadata_diagnoses_unsafe_type_link_or_owner_without_following(state, kind):
    lock = state / probe.SOURCE_CYCLE_LOCK
    uid = os.getuid()
    if kind == "symlink":
        lock.symlink_to(state / "absent-private-target")
    elif kind == "fifo":
        os.mkfifo(lock, 0o600)
    elif kind != "missing":
        lock.touch(mode=0o600)
        if kind == "hardlink":
            os.link(lock, state / "another-name")
        if kind == "foreign_owner":
            uid += 1
    result = probe.lock_custody_values(state, uid)
    row = result["lock_lstat"]
    assert row["matches_user_lock_custody"] is (kind == "private")
    if kind == "missing":
        assert row == {"exists": False, "matches_user_lock_custody": False}
        assert not lock.exists()
    elif kind == "symlink":
        assert row["type"] == "SYMLINK" and lock.is_symlink()
        assert not (state / "absent-private-target").exists()
    elif kind == "fifo":
        assert row["type"] == "FIFO"
    elif kind == "hardlink":
        assert row["nlink"] == 2
    assert len(json.dumps(result).encode()) < probe.LOCK_CUSTODY_BYTES


def test_symlink_state_parent_is_rejected_without_traversal(state):
    alias = state.parent / "alias"
    alias.symlink_to(state, target_is_directory=True)
    with pytest.raises(ValueError, match="LOCK_CUSTODY_STATE_PATH_UNSAFE"):
        probe.lock_custody_values(alias, os.getuid())


def test_changed_leaf_metadata_cannot_be_accepted_as_stable(state, monkeypatch):
    lock = state / probe.SOURCE_CYCLE_LOCK
    lock.touch(mode=0o600)
    original_stat = os.stat
    reads = []
    def changed_leaf(path, *args, **kwargs):
        if path == probe.SOURCE_CYCLE_LOCK:
            reads.append(1)
            if len(reads) == 2:
                lock.chmod(0o644)
        return original_stat(path, *args, **kwargs)
    monkeypatch.setattr(probe.os, "stat", changed_leaf)
    with pytest.raises(ValueError, match="LOCK_CUSTODY_CHANGED_DURING_SAMPLE"):
        probe.lock_custody_values(state, os.getuid())


@pytest.mark.parametrize("bad", [{"path": "/private/file"}, {"detail": "HOST_DEPLOY_LOCK_20261201"},
    {"image_id": "bad"}, {"source_sha": "bad"}, {"product_sha": "bad"}])
def test_request_has_no_arbitrary_path_or_coordinate_override(bad):
    with pytest.raises(ValueError, match="LOCK_CUSTODY_REQUEST_INVALID"):
        probe.lock_custody_request(REQUEST | bad, {"schema": probe.REQUEST, "slot": REQUEST["slot"]})


def test_explicit_profile_and_browser_exclusion(monkeypatch, tmp_path):
    path = tmp_path / "ops/supervision/requests/2026-12-08T18-00.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(REQUEST))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(probe.subprocess, "check_output", lambda *a, **k: "A\tops/supervision/requests/2026-12-08T18-00.json\n")
    assert probe.request_slot(AT)[1:] == ("21", REQUEST)
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/rc6-supervision-readonly.yml"
    parsed = yaml.load(workflow.read_text(), Loader=yaml.BaseLoader)
    assert parsed["on"] == {"push": {"branches": ["audit/rc6-session-census-20261203"], "paths": ["ops/supervision/requests/*.json"]}}
    assert parsed["permissions"] == {"contents": "read", "actions": "read"}
    assert parsed["concurrency"] == {"group": "rc6-unified-paper-deploy", "cancel-in-progress": "false"}
    steps = [step for step in parsed["jobs"]["sample"]["steps"] if step.get("name") in {
        "Check out the product renderer at the audited SHA", "Compare the authenticated dashboard with the SQL receipt",
        "Preserve the authenticated browser receipt"}]
    assert len(steps) == 3 and all(probe.LOCK_CUSTODY_DETAIL in step["if"] for step in steps)


@pytest.mark.parametrize("drift", [None, "deployment_sha", "source_sha", "source_tree", "image_id", "database"])
def test_host_requires_installed_coordinates_and_unchanged_int_zero_guard(monkeypatch, tmp_path, drift):
    from scripts import porota_rootless_host as host
    from scripts import porota_rootless_jobs as jobs
    database = {"device": 1, "inode": 2, "dataset_sha256": "5" * 64,
                "mode": "PRODUCTION_PAPER", "real_orders_sent": 0}
    current = {"deployment_sha": REQUEST["product_sha"], "source_sha": REQUEST["source_sha"],
        "source_tree": REQUEST["source_tree"], "image_id": REQUEST["image_id"], "attempt": "test",
        "database": database, "health": {"orders_guard": "BLOCKED"}}
    if drift: current[drift] = "bad"
    calls = []
    monkeypatch.setattr(probe, "ROOT", tmp_path)
    monkeypatch.setattr(probe, "locate_installed_source", lambda: (REQUEST["source_sha"], tmp_path))
    monkeypatch.setattr(host.Identity, "current", lambda: SimpleNamespace(state=tmp_path, uid=os.getuid()))
    monkeypatch.setattr(host, "database_snapshot", lambda path: dict(database))
    monkeypatch.setattr(jobs, "scheduler_lock", lambda identity: nullcontext())
    monkeypatch.setattr(jobs, "verified_host", lambda *a: (None, current, None))
    monkeypatch.setattr(probe, "lock_custody_values", lambda *a: calls.append(a) or {"scope": probe.LOCK_CUSTODY_DETAIL})
    if drift:
        with pytest.raises(ValueError, match="LOCK_CUSTODY_INSTALLED_RELEASE_MISMATCH|PAPER_DATABASE_SAFETY"):
            probe.lock_custody_diagnostic("a" * 40, "b" * 40, REQUEST["slot"], REQUEST)
        assert not calls
    else:
        receipt = probe.lock_custody_diagnostic("a" * 40, "b" * 40, REQUEST["slot"], REQUEST)
        assert receipt["database_identity"] == database
        assert receipt["real_orders_sent"] == receipt["real_orders_sent_after"] == 0
        assert receipt["host_db_writes"] == receipt["provider_requests_generated"] == 0
        assert receipt["read_only"] and receipt["browser_used"] is False and len(calls) == 1


def test_runner_checks_receipt_and_uses_bounded_transport(monkeypatch, tmp_path):
    from scripts import porota_actions_host as host
    product, tree = "a" * 40, "b" * 40
    out = tmp_path / "out.json"
    receipt = {"schema": probe.SCHEMA, "slot": REQUEST["slot"], "state": "OBSERVED",
        **{key: REQUEST[key] for key in ("product_sha", "source_sha", "source_tree", "image_id")},
        "requested_product_sha": product, "requested_source_tree": tree, "read_only": True,
        "ppi_watch_queried": False, "orders_guard": "BLOCKED", "real_orders_sent": 0,
        "provider_requests_generated": 0, "real_orders_sent_after": 0, "host_db_writes": 0,
        "browser_used": False, "lock_custody": {"scope": probe.LOCK_CUSTODY_DETAIL}}
    calls = []
    def transport(ssh, args, **options):
        calls.append((args, options))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt).encode())
    monkeypatch.setattr(host, "connection", lambda env: nullcontext(([], [], "unused")))
    monkeypatch.setattr(host, "ssh_run", transport)
    monkeypatch.setattr(probe, "request_slot", lambda at: (REQUEST["slot"], "21", REQUEST))
    monkeypatch.setattr(probe.sys, "argv", ["probe", product, tree, str(out)])
    monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    assert probe.main() == 0
    result = json.loads(out.read_text())
    assert result["product_sha"] == REQUEST["product_sha"] != result["requested_product_sha"]
    assert result["audit_commit_sha"] == "c" * 40 and result["audit_script_sha256"]
    assert calls[0][0][:3] == ("/usr/bin/timeout", "--kill-after=1s", "15s")
    assert calls[0][1]["timeout"] == 20

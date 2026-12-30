"""COLD2 is outside operational custody; remaining history stays fail-closed."""
import errno
import hashlib
import os
from pathlib import Path
import shutil

import pytest

from scripts.rc6_retired_runtime_custody import inventory


@pytest.fixture
def historical(tmp_path):
    database = tmp_path / "data" / "paper_v17" / "observer_v17.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"opaque-ledger-never-opened")
    archive = database.parent.parent / "deploy" / "rc6-failed-cold-fixture"
    archive.mkdir(parents=True)
    (archive / "failed-pack").write_bytes(b"out-of-scope COLD2")
    history = database.parent / "artifacts" / database.name / "dynamic-shadow-deferred-archive"
    history.mkdir(parents=True)
    manifest = history / "manifest.json"
    pack = history / "pack.json.gz"
    manifest.write_bytes(b'{"historical_only":true}')
    pack.write_bytes(b"opaque historical pack, not a live queue")
    return database, archive, manifest, pack


def test_remaining_history_inventory_never_opens_or_mutates_paper_ledger(historical, monkeypatch):
    database, archive, manifest, pack = historical
    import sqlite3
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("custody opened ledger"))
    before = {path.name: (path.stat().st_ino, path.stat().st_mtime_ns,
                          hashlib.sha256(path.read_bytes()).hexdigest())
              for path in (database, manifest, pack)}
    first = inventory(database)
    second = inventory(database)
    assert first == second
    assert first["schema"] == "rc6.retired-history.v3"
    assert first["cold2_archive_policy"] == "DECOMMISSIONED_OUT_OF_SCOPE"
    assert first["files"] == 2 and first["entries"] == 3
    assert first["bytes"] == manifest.stat().st_size + pack.stat().st_size
    assert before == {path.name: (path.stat().st_ino, path.stat().st_mtime_ns,
                                  hashlib.sha256(path.read_bytes()).hexdigest())
                      for path in (database, manifest, pack)}
    assert "pack" not in str(first) and "fixture" not in str(first)
    pack.write_bytes(b"changed historical receipt")
    assert inventory(database)["inventory_sha256"] != first["inventory_sha256"]


def test_cold2_and_deploy_tree_not_statted_scanned_or_opened(historical, monkeypatch):
    database, archive, _, _ = historical
    expected = inventory(database)
    root = archive.parent
    real_stat, real_scan, real_open = os.stat, os.scandir, os.open

    def checked(path):
        if not isinstance(path, int) and Path(os.fsdecode(path)).absolute().is_relative_to(root):
            pytest.fail("the decommissioned COLD2/deploy tree must never be inspected")

    def stat_guard(path, *args, **kwargs):
        checked(path)
        return real_stat(path, *args, **kwargs)

    def scan_guard(path):
        checked(path)
        return real_scan(path)

    def open_guard(path, *args, **kwargs):
        checked(path)
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "stat", stat_guard)
        scoped.setattr(os, "scandir", scan_guard)
        scoped.setattr(os, "open", open_guard)
        assert inventory(database) == expected
        assert inventory(database, hash_bytes=False) == {
            key: value for key, value in expected.items() if key != "inventory_sha256"}


def test_inaccessible_cold2_and_deploy_cannot_block_remaining_history(historical):
    database, archive, _, _ = historical
    expected = inventory(database)
    archive.chmod(0)
    try:
        assert inventory(database) == expected
        archive.parent.chmod(0)
        assert inventory(database) == expected
    finally:
        archive.parent.chmod(0o700)
        archive.chmod(0o700)


def test_missing_or_malformed_deploy_directory_has_no_custody_dependency(historical):
    database, archive, _, _ = historical
    expected = inventory(database)
    deploy = archive.parent
    shutil.rmtree(deploy)
    assert inventory(database) == expected
    deploy.write_bytes(b"not a directory")
    assert inventory(database) == expected
    deploy.unlink()
    deploy.symlink_to("missing")
    assert inventory(database) == expected


def test_cold2_content_changes_corruption_and_budget_do_not_affect_live_inventory(historical):
    database, archive, _, _ = historical
    expected = inventory(database, max_entries=3)
    (archive / "failed-pack").write_bytes(b"corrupt data, not a retired-data receipt")
    (archive / "broken-link").symlink_to("missing")
    os.link(archive / "failed-pack", archive / "hardlink")
    (archive / "changed-namespace").mkdir()
    with (archive / "oversize").open("wb") as stream:
        stream.truncate(2 * 1024**3 + 1)
    assert inventory(database, max_entries=3) == expected
    assert inventory(database, max_bytes=expected["bytes"]) == expected


def test_name_or_new_file_changes_inventory_and_no_unrelated_tree_inclusion(historical):
    database, archive, manifest, pack = historical
    first = inventory(database)
    other = archive.parent / "unrelated"
    other.mkdir()
    (other / "ignore").write_bytes(b"not a retired archive")
    assert inventory(database) == first
    target = pack.with_name("renamed-pack.json.gz")
    pack.rename(target)
    second = inventory(database)
    assert second["files"] == first["files"] and second["bytes"] == first["bytes"]
    assert second["inventory_sha256"] != first["inventory_sha256"]
    target.rename(pack)
    (pack.parent / "extra").write_bytes(b"new")
    assert inventory(database)["inventory_sha256"] != first["inventory_sha256"]


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_non_cold2_alias_fails_closed_without_mutation(historical, link_kind):
    database, archive, manifest, pack = historical
    link = manifest.parent / "ambiguous"
    if link_kind == "symlink":
        link.symlink_to(manifest)
    else:
        os.link(manifest, link)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_PATH_INVALID"):
        inventory(database)
    assert link.exists() and manifest.read_bytes() == b'{"historical_only":true}'


def test_remaining_history_resource_budget_fails_closed(historical):
    database, archive, manifest, pack = historical
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_bytes=1)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_entries=1)
    assert manifest.read_bytes() == b'{"historical_only":true}' and pack.exists()


def test_non_cold2_drift_during_hash_still_fails_closed(historical, monkeypatch):
    database, _, manifest, _ = historical
    real_open = os.open

    def mutate(path, *args, **kwargs):
        if Path(path) == manifest:
            manifest.write_bytes(b"changed during observation")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", mutate)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_CHANGED"):
        inventory(database)


def test_inventory_failure_detail_types_bounds_without_exposing_raw_errors(historical):
    from scripts.rc6_retired_runtime_custody import inventory_failure_detail
    database, _, _, _ = historical
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET") as caught:
        inventory(database, max_entries=1)
    detail = inventory_failure_detail(caught.value)
    assert detail["reason"] == "RETIRED_HISTORY_BUDGET"
    assert detail["dimension"] in {"DIRECTORY_ENTRIES", "TOTAL_ENTRIES"}
    assert detail["observed"] > detail["limit"] == 1
    ticks = iter((0, 90))
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET") as caught:
        inventory(database, clock=lambda: next(ticks))
    detail = inventory_failure_detail(caught.value)
    assert detail["reason"] == "RETIRED_HISTORY_BUDGET"
    assert detail["dimension"] == "DEADLINE_SECONDS" and detail["limit"] == 90
    for exc, reason in (
        (ValueError("RETIRED_HISTORY_PATH_INVALID"), "RETIRED_HISTORY_PATH_INVALID"),
        (ValueError("private-marker /private/path"), "RETIRED_HISTORY_VALUE_ERROR"),
        (PermissionError(errno.EACCES, "private-marker", "/private/path"), "RETIRED_HISTORY_ACCESS_DENIED"),
        (OSError(errno.EIO, "private-marker", "/private/path"), "RETIRED_HISTORY_IO_ERROR"),
    ):
        assert inventory_failure_detail(exc) == {
            "schema": "rc6.retired-history-inventory-failure.v1", "reason": reason}

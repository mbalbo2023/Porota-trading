"""The one-way native retirement retains failed cold archives, never resumes them."""
import hashlib
import os

import pytest

from scripts.rc6_retired_runtime_custody import inventory


@pytest.fixture
def historical(tmp_path):
    database = tmp_path / "data" / "paper_v17" / "observer_v17.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"opaque-ledger-never-opened")
    archive = database.parent.parent / "deploy" / "rc6-failed-cold-fixture"
    archive.mkdir(parents=True)
    manifest = archive / "manifest.json"
    pack = archive / "pack.json.gz"
    manifest.write_bytes(b'{"historical_only":true}')
    pack.write_bytes(b"opaque historical pack, not a live queue")
    return database, archive, manifest, pack


def test_exact_failed_cold_inventory_never_opens_or_mutates_paper_ledger(historical, monkeypatch):
    database, archive, manifest, pack = historical
    import sqlite3
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("custody opened ledger"))
    before = {path.name: (path.stat().st_ino, path.stat().st_mtime_ns,
                          hashlib.sha256(path.read_bytes()).hexdigest())
              for path in (database, manifest, pack)}
    first = inventory(database)
    second = inventory(database)
    assert first == second
    assert first["files"] == 2 and first["entries"] == 3
    assert first["bytes"] == manifest.stat().st_size + pack.stat().st_size
    assert before == {path.name: (path.stat().st_ino, path.stat().st_mtime_ns,
                                  hashlib.sha256(path.read_bytes()).hexdigest())
                      for path in (database, manifest, pack)}
    assert "pack" not in str(first) and "fixture" not in str(first)
    pack.write_bytes(b"changed historical receipt")
    assert inventory(database)["inventory_sha256"] != first["inventory_sha256"]


def test_name_or_new_file_changes_inventory_and_no_unrelated_tree_inclusion(historical):
    database, archive, manifest, pack = historical
    first = inventory(database)
    other = archive.parent / "unrelated"
    other.mkdir()
    (other / "ignore").write_bytes(b"not a retired archive")
    assert inventory(database) == first
    target = archive / "renamed-pack.json.gz"
    pack.rename(target)
    second = inventory(database)
    assert second["files"] == first["files"] and second["bytes"] == first["bytes"]
    assert second["inventory_sha256"] != first["inventory_sha256"]
    target.rename(pack)
    (archive / "extra").write_bytes(b"new")
    assert inventory(database)["inventory_sha256"] != first["inventory_sha256"]


@pytest.mark.parametrize("link_kind", ["symlink", "hardlink"])
def test_archive_alias_fails_closed_without_mutation(historical, link_kind):
    database, archive, manifest, pack = historical
    link = archive / "ambiguous"
    if link_kind == "symlink":
        link.symlink_to(manifest)
    else:
        os.link(manifest, link)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_PATH_INVALID"):
        inventory(database)
    assert link.exists() and manifest.read_bytes() == b'{"historical_only":true}'


def test_archival_resource_budget_fails_closed(historical):
    database, archive, manifest, pack = historical
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_bytes=1)
    with pytest.raises(ValueError, match="RETIRED_HISTORY_BUDGET"):
        inventory(database, max_entries=1)
    assert manifest.read_bytes() == b'{"historical_only":true}' and pack.exists()


def test_inventory_failure_detail_types_bounds_without_exposing_raw_errors(historical):
    import errno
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

"""Measured SQLite index handoff. No CLI or startup mutation."""
from contextlib import closing
from pathlib import Path
import os
import shutil
import sqlite3
import stat

from rc6_sqlite_index_contract import inspect_index_transition, execute_exact_index_transition

FLOOR = 2 * 1024**3
CHANGE = frozenset({"LEGACY_EXACT", "BOTH_EXACT", "MISSING_POPULATED"})


class IndexDeployHold(ValueError):
    """Only this module's finite public failure codes cross host boundary."""


def require(ok, code):
    if not ok:
        raise IndexDeployHold("RC6_INDEX_DEPLOY_" + code)


def identity(path, expected):
    path = Path(path).absolute()
    require(not any(p.is_symlink() for p in (path, *path.parents)), "PATH_ALIAS")
    meta = path.stat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and
            (meta.st_dev, meta.st_ino) == (expected["device"], expected["inode"]),
            "DATABASE_IDENTITY_CHANGED")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            meta = sidecar.lstat()
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1, "SIDECAR_ALIAS")
    return path


def schema_contract(plan):
    return [{key: row[key] for key in ("legacy", "native", "table", "state", "table_sql",
                                     "legacy_sql", "native_sql")} for row in plan["indexes"]]


def budget(connection, path, plan):
    # Actual dbstat footprint. Conservative reserve covers sorter, overlap,
    # old-page writes, journal and WAL; not a claim of measured peak.
    measured = []
    for row in plan["indexes"]:
        if row["state"] not in CHANGE:
            continue
        size = row["legacy_bytes"]
        if row["state"] == "MISSING_POPULATED":
            try:
                size = connection.execute("SELECT sum(pgsize) FROM dbstat WHERE name=?",
                                          (row["table"],)).fetchone()[0]
            except sqlite3.DatabaseError:
                size = None
        require(type(size) is int and size > 0, "FOOTPRINT_UNVERIFIED")
        measured.append(size)
    sidecars = sum(p.stat().st_size for p in (Path(str(path)+s) for s in ("-wal", "-journal"))
                   if p.exists())
    reserve = FLOOR + 8 * sum(measured) + 2 * sidecars
    locations = [path.parent, Path("/tmp"), Path("/var/tmp")]
    locations += [Path(os.environ[k]) for k in ("SQLITE_TMPDIR", "TMPDIR") if os.environ.get(k)]
    devices = {}
    for location in locations:
        location = location.resolve(strict=True)
        require(location.is_dir(), "TEMP_DIRECTORY_UNVERIFIED")
        device = location.stat().st_dev
        if device not in devices:
            devices[device] = shutil.disk_usage(location).free
    require(all(free >= reserve for free in devices.values()), "DISK_RESERVE")
    return {"measured_rebuild_bytes": sum(measured), "sidecar_bytes": sidecars,
            "required_free_bytes_per_device": reserve,
            "free_bytes_by_device": {str(d): v for d, v in sorted(devices.items())}}


def preflight(path, expected):
    path = identity(path, expected)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=5)) as c:
        c.execute("PRAGMA query_only=ON")
        plan = inspect_index_transition(c, measure=True)
        result = {"schema_contract": schema_contract(plan), "plan_sha256": plan["plan_sha256"]}
        if not any(row["state"] in CHANGE for row in plan["indexes"]):
            return {"state": "NOT_REQUIRED", **result}
        require(c.execute("PRAGMA journal_mode").fetchone()[0] in
                ("wal", "delete", "truncate", "persist"), "JOURNAL_MODE_UNVERIFIED")
        reserve = budget(c, path, plan)
    identity(path, expected)
    return {"state": "DRAIN_REQUIRED", **result, "reserve": reserve}


def exclusive(connection):
    require(connection.execute("PRAGMA locking_mode=EXCLUSIVE").fetchone() == ("exclusive",),
            "SQLITE_EXCLUSIVE_UNVERIFIED")
    # In WAL, exclusive *locking mode*, not just transaction mode, is
    # necessary to fence readers. Acquire before reading schema/data.
    connection.execute("BEGIN EXCLUSIVE")
    connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    connection.commit()


def prove_no_other_reader(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=0)) as probe:
        try:
            probe.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        except sqlite3.OperationalError as exc:
            require(getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED),
                    "SQLITE_PROBE_UNVERIFIED")
            return
        raise IndexDeployHold("RC6_INDEX_DEPLOY_SQLITE_READER_NOT_FENCED")


def perform(path, expected, prepared, *, verify_deploy_fence):
    """After real retirement under existing mutex; bind new exact drain plan."""
    path = identity(path, expected)
    require(callable(verify_deploy_fence), "FENCE_REQUIRED")
    verify_deploy_fence()
    require(prepared["state"] == "DRAIN_REQUIRED", "PREFLIGHT_REQUIRED")
    with closing(sqlite3.connect(path.as_uri()+"?mode=rw", uri=True, timeout=5)) as c:
        try:
            exclusive(c)
        except sqlite3.Error as exc:
            raise IndexDeployHold("RC6_INDEX_DEPLOY_SQLITE_DRAIN_UNVERIFIED") from exc
        prove_no_other_reader(path)
        identity(path, expected)
        plan = inspect_index_transition(c, measure=True)
        require(schema_contract(plan) == prepared["schema_contract"], "SCHEMA_CHANGED")
        c.execute("PRAGMA temp_store=FILE")
        reserve = budget(c, path, plan)

        def authorized(actual):
            verify_deploy_fence()
            identity(path, expected)
            prove_no_other_reader(path)
            budget(c, path, actual)
            return actual == plan and c.execute("PRAGMA locking_mode").fetchone() == ("exclusive",)

        after = execute_exact_index_transition(c, expected_plan_sha256=plan["plan_sha256"],
                                               verify_external_authorization=authorized)
        require(all(row["state"] in ("NATIVE_EXACT", "TABLE_ABSENT", "MISSING_EMPTY")
                    and row["legacy_sql"] is None for row in after["indexes"]), "NATIVE_INDEX_UNVERIFIED")
        prove_no_other_reader(path)
        identity(path, expected)
        verify_deploy_fence()
        return {"state": "SCHEMA_TRANSITION_COMMITTED", "plan_sha256": plan["plan_sha256"],
                "after_sha256": after["plan_sha256"], "reserve": reserve,
                "sqlite_exclusive_reader_probe": "BLOCKED", "native_search_plans": [
                    {"index": row["native"], "state": row["state"], "plan": row["native_plan"]}
                    for row in after["indexes"]]}

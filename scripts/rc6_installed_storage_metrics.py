"""Bounded READ_ONLY storage metadata for the verified installed IOL runtime.

No CLI, payload open, SQLite SQL, Docker command, provider access, deletion,
compaction or housekeeping authority. Only the already verified installed
inventory caller may supply its exact root, owner, DB identity and daemon.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import os
import stat
import time

SCHEMA = "rc6.installed-storage-metadata.v1"
GIB = 1024 ** 3
# Existing rc6-disk-housekeeping-v1 policy: early alert 7GiB, reserve 2GiB,
# critical 1GiB and at least 10% free inodes. Never initiate cleanup here.
GREEN_FREE = 7 * GIB
RESERVE = 2 * GIB
CRITICAL = GIB
MIN_INODE_PERCENT = 10
MAX_ENTRIES = 8192
MAX_DEPTH = 16
MAX_SECONDS = 2.0
UINT_MAX = 2**63-1
_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class StorageHold(ValueError):
    pass


def _need(condition, reason):
    if not condition:
        raise StorageHold(reason)


def _uint(value):
    return type(value) is int and 0 <= value <= UINT_MAX


def _utc():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _result():
    return {"schema": SCHEMA, "read_only": True, "host_mutations": 0,
            "payload_bytes_read": 0, "global_snapshot": False,
            "allocated_bytes_scope": "ST_BLOCKS_TIMES_512_NOT_RECLAIMABLE",
            "deletion_authority": False, "admission_authority": False,
            "thresholds": {"green_free_bytes": GREEN_FREE, "reserve_bytes": RESERVE,
                           "critical_free_bytes": CRITICAL,
                           "min_inode_free_percent": MIN_INODE_PERCENT}}


def _dir_meta(fd, owner=None, device=None):
    m = os.fstat(fd)
    _need(stat.S_ISDIR(m.st_mode) and (owner is None or m.st_uid == owner)
          and (device is None or m.st_dev == device), "DIRECTORY_IDENTITY_UNVERIFIED")
    return m


@contextmanager
def _open_path(path, owner):
    """Open fixed absolute coordinates by dirfd, never a pathname symlink."""
    path = Path(path)
    _need(path.is_absolute() and ".." not in path.parts and len(path.parts) <= 32,
          "DIRECTORY_PATH_UNVERIFIED")
    fd = os.open("/", _FLAGS)
    try:
        for part in path.parts[1:]:
            child = os.open(part, _FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        _dir_meta(fd, owner)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _open_child(parent, name, owner, device):
    fd = os.open(name, _FLAGS, dir_fd=parent)
    try:
        _dir_meta(fd, owner, device)
        yield fd
    finally:
        os.close(fd)


def _filesystem(fd):
    meta = _dir_meta(fd)
    vfs = os.fstatvfs(fd)
    block = vfs.f_frsize
    total, free = vfs.f_blocks * block, vfs.f_bavail * block
    files, available = vfs.f_files, vfs.f_favail
    _need(all(_uint(x) for x in (meta.st_dev, block, total, free, files, available))
          and block > 0 and total > 0 and free <= total and files > 0
          and available <= files, "FILESYSTEM_METADATA_UNVERIFIED")
    inode_ok = available * 100 >= files * MIN_INODE_PERCENT
    if free < CRITICAL:
        status = "CRITICAL"
    elif free < RESERVE or not inode_ok:
        status = "BELOW_RESERVE_OR_INODES"
    elif free < GREEN_FREE:
        status = "EARLY_WARNING"
    else:
        status = "GREEN"
    return {"device": meta.st_dev, "total_bytes": total, "free_bytes": free,
            "total_inodes": files, "free_inodes": available,
            "inode_reserve_ok": inode_ok, "headroom": status}


def _file(parent, name, owner, device, *, optional=False, expected=None):
    try:
        m = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        if optional:
            return {"present": False, "logical_bytes": 0, "allocated_bytes": 0}
        raise StorageHold("DATABASE_FILE_MISSING") from None
    _need(stat.S_ISREG(m.st_mode) and m.st_uid == owner and m.st_dev == device
          and m.st_nlink == 1 and _uint(m.st_size) and _uint(m.st_blocks * 512),
          "DATABASE_FILE_IDENTITY_UNVERIFIED")
    if expected is not None:
        _need((m.st_dev, m.st_ino) == expected, "OBSERVER_DATABASE_IDENTITY_CHANGED")
    return {"present": True, "logical_bytes": m.st_size,
            "allocated_bytes": m.st_blocks * 512}


def _database(parent, name, owner, device, *, expected=None):
    return {suffix or "main": _file(parent, name + suffix, owner, device,
                               optional=bool(suffix), expected=expected if not suffix else None)
            for suffix in ("", "-wal", "-shm", "-journal")}


def _release_bytes(state_fd, owner, device, deadline):
    """Fixed private releases directory only; no attempt/env/credential reads."""
    result = {"files": 0, "directories": 0, "logical_bytes": 0,
              "allocated_bytes": 0, "entries": 0}
    seen = set()
    def walk(fd, depth):
        _need(depth <= MAX_DEPTH and time.monotonic() <= deadline, "RELEASE_METADATA_BUDGET")
        with os.scandir(fd) as entries:
            for entry in entries:
                _need(time.monotonic() <= deadline and result["entries"] < MAX_ENTRIES,
                      "RELEASE_METADATA_BUDGET")
                result["entries"] += 1
                meta = entry.stat(follow_symlinks=False)
                ident = (meta.st_dev, meta.st_ino)
                _need(meta.st_uid == owner and meta.st_dev == device and ident not in seen,
                      "RELEASE_METADATA_IDENTITY_UNVERIFIED")
                seen.add(ident)
                if stat.S_ISDIR(meta.st_mode):
                    with _open_child(fd, entry.name, owner, device) as child:
                        _need(os.fstat(child).st_ino == meta.st_ino, "RELEASE_METADATA_DRIFT")
                        result["directories"] += 1
                        walk(child, depth + 1)
                else:
                    _need(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
                          and _uint(meta.st_size) and _uint(meta.st_blocks * 512),
                          "RELEASE_METADATA_IDENTITY_UNVERIFIED")
                    result["files"] += 1
                    result["logical_bytes"] += meta.st_size
                    result["allocated_bytes"] += meta.st_blocks * 512
                    _need(all(_uint(x) for x in result.values()), "RELEASE_METADATA_BUDGET")
    with _open_child(state_fd, "releases", owner, device) as fd:
        walk(fd, 0)
    return result


def _scope(operation):
    try:
        return {"state": "OBSERVED", **operation()}
    except StorageHold as exc:
        return {"state": "BLOQUEADO", "reason": str(exc)}
    except OSError:
        return {"state": "BLOQUEADO", "reason": "STORAGE_METADATA_UNAVAILABLE"}


def observe_bound_storage(root, store, state, *, owner, expected_database):
    """Internal helper, invoked only after exact installed runtime admission."""
    started = _utc()
    receipt = _result()
    receipt["observed_from"] = started
    # No trust escalation based on caller-supplied receipt; installed host
    # predicate must precede this function under its existing scheduler lock.
    _need(type(owner) is int and owner > 0 and owner == os.geteuid(), "STORAGE_OWNER_UNVERIFIED")
    _need(type(expected_database) is dict
          and expected_database.get("paper_mode") == "PRODUCTION_PAPER"
          and type(expected_database.get("real_orders_sent")) is int
          and expected_database["real_orders_sent"] == 0
          and _uint(expected_database.get("device")) and _uint(expected_database.get("inode")),
          "STORAGE_DATABASE_BINDING_UNVERIFIED")
    root, store, state = Path(root), Path(store), Path(state)
    with ExitStack() as stack:
        def directory(path):
            try:
                return stack.enter_context(_open_path(path, owner))
            except (StorageHold, OSError):
                return None
        data = directory(root / "data")
        docker = directory(store)
        private = directory(state)
        def filesystem(fd):
            return _scope(lambda: _filesystem(fd)) if fd is not None else {
                "state": "BLOQUEADO", "reason": "STORAGE_DIRECTORY_UNAVAILABLE"}
        receipt["filesystems"] = {"data": filesystem(data), "docker": filesystem(docker),
                                  "state": filesystem(private)}
        def databases():
            _need(data is not None, "STORAGE_DIRECTORY_UNAVAILABLE")
            device = os.fstat(data).st_dev
            with _open_child(data, "paper_v17", owner, device) as paper:
                return _database(paper, "observer_v17.db", owner, device,
                    expected=(expected_database["device"], expected_database["inode"]))
        def history():
            _need(data is not None, "STORAGE_DIRECTORY_UNAVAILABLE")
            return _database(data, "market_history.db", owner, os.fstat(data).st_dev)
        def releases():
            _need(private is not None, "STORAGE_DIRECTORY_UNAVAILABLE")
            return _release_bytes(private, owner, os.fstat(private).st_dev, time.monotonic()+MAX_SECONDS)
        receipt["observer_db"] = _scope(databases)
        receipt["history_db"] = _scope(history)
        receipt["release_sources"] = _scope(releases)
    scopes = [*receipt["filesystems"].values(), receipt["observer_db"],
              receipt["history_db"], receipt["release_sources"]]
    receipt["state"] = "OBSERVED" if all(s["state"] == "OBSERVED" for s in scopes) else "PARTIAL"
    receipt["observed_to"] = _utc()
    return receipt


def observe_installed_storage(manager, current):
    """Exact installed-inventory adapter; no new authority or timer."""
    try:
        return observe_bound_storage(manager.root, manager.identity.store, manager.identity.state,
            owner=manager.identity.uid, expected_database=current["database"])
    except (StorageHold, OSError, KeyError, TypeError):
        return {**_result(), "state": "BLOQUEADO", "reason": "STORAGE_BINDING_UNVERIFIED",
                "observed_from": _utc(), "observed_to": _utc()}


def compare_filesystems(prior, current, *, elapsed_seconds):
    """Pure diagnostic rate from separately authenticated same-host receipts.

    It is NEVER an exponential-growth claim, authority, or verified forecast.
    """
    _need(type(elapsed_seconds) is int and elapsed_seconds > 0, "STORAGE_CLOCK_UNVERIFIED")
    _need(type(prior) is dict and type(current) is dict
          and all(_uint(row.get(k)) for row in (prior,current)
                  for k in ("device","total_bytes","free_bytes"))
          and all(0 <= row["free_bytes"] <= row["total_bytes"] for row in (prior,current))
          and prior["device"] == current["device"] and prior["total_bytes"] == current["total_bytes"],
          "STORAGE_COMPARISON_UNVERIFIED")
    loss = prior["free_bytes"] - current["free_bytes"]
    result = {"net_loss_bytes": loss, "elapsed_seconds": elapsed_seconds,
              "basis": "NET_FILESYSTEM_CHANGE_LINEAR_SCENARIO_ONLY",
              "seconds_to_green_threshold": None, "seconds_to_reserve": None}
    if loss > 0:
        for key, floor in (("seconds_to_green_threshold", GREEN_FREE),
                           ("seconds_to_reserve", RESERVE)):
            result[key] = max(0,current["free_bytes"]-floor)*elapsed_seconds//loss
    return result

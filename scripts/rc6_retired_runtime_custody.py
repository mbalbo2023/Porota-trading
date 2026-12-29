"""Read-only custody of retired analytical bytes; no engine or evidence replay.

An operator-authorized permanent retirement does not assert the old analysis
completed. Hash the fenced historical byte inventory without changing it.
"""
from hashlib import sha256
import errno
import json
import os
from pathlib import Path
import stat
import time

MAX_BYTES = 2 * 1024**3
MAX_ENTRIES = 8192
MAX_SECONDS = 90
_ARTIFACT_NAMES = ("dynamic-shadow", "dynamic-shadow-deferred",
                   "dynamic-shadow-deferred-archive", "dynamic-shadow-deferred-incomplete")
_FIXED_INVENTORY_REASONS = frozenset({
    "RETIRED_HISTORY_DIRECTORY_INVALID", "RETIRED_HISTORY_PARENT_MISSING",
    "RETIRED_HISTORY_DEPTH", "RETIRED_HISTORY_CHANGED", "RETIRED_HISTORY_PATH_INVALID",
    "RETIRED_HISTORY_BUDGET",
})
_BUDGET_DIMENSIONS = frozenset({"DIRECTORY_ENTRIES", "TOTAL_ENTRIES", "TOTAL_BYTES", "DEADLINE_SECONDS"})
_IO_REASONS = {
    errno.EACCES: "RETIRED_HISTORY_ACCESS_DENIED",
    errno.EPERM: "RETIRED_HISTORY_ACCESS_DENIED",
    errno.ENOENT: "RETIRED_HISTORY_ENTRY_MISSING",
    errno.ENOTDIR: "RETIRED_HISTORY_DIRECTORY_INVALID",
    errno.ELOOP: "RETIRED_HISTORY_PATH_INVALID",
    errno.ESTALE: "RETIRED_HISTORY_STALE_FILE_HANDLE",
}


class InventoryBudgetError(ValueError):
    """Keep the historical fixed exception code; retain a typed bound separately."""

    def __init__(self, dimension, observed, limit):
        super().__init__("RETIRED_HISTORY_BUDGET")
        self.dimension = dimension
        self.observed = observed
        self.limit = limit


def inventory_failure_detail(exc):
    """Return allowlisted public diagnostics only; never exception text or paths."""
    result = {"schema": "rc6.retired-history-inventory-failure.v1"}
    if type(exc) is InventoryBudgetError:
        result["reason"] = "RETIRED_HISTORY_BUDGET"
        if (type(exc.dimension) is str and exc.dimension in _BUDGET_DIMENSIONS
                and type(exc.limit) is int and exc.limit >= 0
                and (exc.dimension == "DEADLINE_SECONDS" and exc.observed is None
                     or exc.dimension != "DEADLINE_SECONDS" and type(exc.observed) is int
                     and exc.observed > exc.limit)):
            result.update(dimension=exc.dimension, observed=exc.observed, limit=exc.limit)
    elif isinstance(exc, OSError):
        result["reason"] = (_IO_REASONS.get(exc.errno, "RETIRED_HISTORY_IO_ERROR")
                            if type(exc.errno) is int else "RETIRED_HISTORY_IO_ERROR")
    elif (type(exc) is ValueError and len(exc.args) == 1 and type(exc.args[0]) is str
          and exc.args[0] in _FIXED_INVENTORY_REASONS):
        result["reason"] = exc.args[0]
    else:
        result["reason"] = "RETIRED_HISTORY_VALUE_ERROR"
    return result


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _safe_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("RETIRED_HISTORY_DIRECTORY_INVALID")
    return info


def inventory(database, *, hash_bytes=True, clock=time.monotonic,
              max_bytes=MAX_BYTES, max_entries=MAX_ENTRIES):
    """No SQLite connections: WAL, reports, packs and directories stay opaque.

    No paths, source values or raw bytes enter the public receipt. File/directory
    names participate in the aggregate, so rename/delete/inject cannot appear
    to be preservation. Bounds fail closed; no silent omissions.
    """
    database = Path(database).absolute()
    for parent in reversed(database.parents):
        if _safe_directory(parent) is None:
            raise ValueError("RETIRED_HISTORY_PARENT_MISSING")
    artifact = database.parent / "artifacts" / database.name
    deploy = database.parent.parent / "deploy"
    def bounded_children(directory):
        with os.scandir(directory) as found:
            result = []
            for item in found:
                result.append(Path(item.path))
                if len(result) > max_entries:
                    raise InventoryBudgetError("DIRECTORY_ENTRIES", len(result), max_entries)
            return sorted(result)

    roots = []
    if _safe_directory(artifact.parent) is not None and _safe_directory(artifact) is not None:
        for name in _ARTIFACT_NAMES:
            roots.append(artifact / name)
    roots.extend(path for path in bounded_children(database.parent)
                 if path.name.startswith(database.name + ".performance.sqlite"))
    if _safe_directory(deploy) is not None:
        roots.extend(path for path in bounded_children(deploy)
                     if path.name.startswith("rc6-failed-cold-"))
    base = database.parent.parent
    aggregate = sha256()
    files = entries = total = 0
    deadline = clock() + MAX_SECONDS

    def check_budget():
        if clock() >= deadline:
            raise InventoryBudgetError("DEADLINE_SECONDS", None, MAX_SECONDS)
        if entries > max_entries:
            raise InventoryBudgetError("TOTAL_ENTRIES", entries, max_entries)
        if total > max_bytes:
            raise InventoryBudgetError("TOTAL_BYTES", total, max_bytes)

    def visit(path, *, depth=0, optional=False):
        nonlocal files, entries, total
        if depth > 16:
            raise ValueError("RETIRED_HISTORY_DEPTH")
        try:
            before = path.lstat()
        except FileNotFoundError:
            if optional:
                return
            raise ValueError("RETIRED_HISTORY_CHANGED")
        entries += 1
        check_budget()
        name = path.relative_to(base).as_posix()
        if stat.S_ISDIR(before.st_mode):
            if hash_bytes:
                aggregate.update(json.dumps(["DIR", name], separators=(",", ":")).encode("ascii") + b"\n")
            children = bounded_children(path)
            for child in children:
                visit(child, depth=depth + 1)
            if hash_bytes and _identity(path.lstat()) != _identity(before):
                raise ValueError("RETIRED_HISTORY_CHANGED")
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
            files += 1
            total += before.st_size
            check_budget()
            if hash_bytes:
                digest = sha256()
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as stream:
                    if _identity(os.fstat(stream.fileno())) != _identity(before):
                        raise ValueError("RETIRED_HISTORY_CHANGED")
                    while chunk := stream.read(1024**2):
                        check_budget()
                        digest.update(chunk)
                    if _identity(os.fstat(stream.fileno())) != _identity(before):
                        raise ValueError("RETIRED_HISTORY_CHANGED")
                if _identity(path.lstat()) != _identity(before):
                    raise ValueError("RETIRED_HISTORY_CHANGED")
                aggregate.update(json.dumps(["FILE", name, before.st_size, digest.hexdigest()],
                                            separators=(",", ":")).encode("ascii") + b"\n")
        else:
            raise ValueError("RETIRED_HISTORY_PATH_INVALID")

    for path in sorted(roots):
        visit(path, optional=path.name in _ARTIFACT_NAMES)
    check_budget()
    result = {"schema": "rc6.retired-history.v1", "files": files, "entries": entries, "bytes": total}
    if hash_bytes:
        result["inventory_sha256"] = aggregate.hexdigest()
    return result

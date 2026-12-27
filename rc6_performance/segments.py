"""Read-only manifest and size validation for retained performance evidence.

The retired capture writer and rollover implementation are not runtime APIs.
Historical segment order, names and WAL bytes remain reader-compatible.
"""
import json
import os
import re
import stat
from pathlib import Path


SCHEMA = "rc6.performance-segments.v1"
MAX_MANIFEST_BYTES = 16384
MAX_SEGMENTS = 128
MAX_SEGMENT_NAME_CHARS = 128


def manifest_path(base):
    base = Path(base).resolve()
    return Path(str(base) + ".segments.json")


def evidence_paths(base):
    """Return bounded segments using the established Market Watch manifest custody."""
    base = Path(base).resolve()
    manifest = manifest_path(base)
    try:
        before = manifest.lstat()
    except FileNotFoundError:
        return (base,)
    except OSError as exc:
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID") from exc
    if stat.S_ISLNK(before.st_mode):
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_SYMLINK")
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_MANIFEST_BYTES):
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID")
    identity = lambda item: (item.st_dev, item.st_ino, item.st_mode, item.st_nlink,
                             item.st_size, item.st_mtime_ns, item.st_ctime_ns)
    expected = identity(before)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
        with os.fdopen(os.open(manifest, flags), "rb") as source:
            if identity(os.fstat(source.fileno())) != expected:
                raise ValueError("EVIDENCE_SEGMENT_MANIFEST_CHANGED")
            raw = source.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID")
        metadata = json.loads(raw)
        if identity(manifest.lstat()) != expected:
            raise ValueError("EVIDENCE_SEGMENT_MANIFEST_CHANGED")
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID") from exc
    if not isinstance(metadata, dict):
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID")
    names = metadata.get("segments")
    if (metadata.get("schema") != SCHEMA or not isinstance(names, list) or
            not 1 <= len(names) <= MAX_SEGMENTS or
            not all(isinstance(name, str) and len(name) <= MAX_SEGMENT_NAME_CHARS
                    for name in names) or
            names[0] != base.name or
            metadata.get("active") != names[-1] or len(names) != len(set(names))):
        raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID")
    result = []
    for index, name in enumerate(names):
        if not isinstance(name, str) or (
                name != base.name and
                not (index > 0 and re.fullmatch(
                    re.escape(base.name) + r"\.segment\.[0-9]{6,}\.sqlite", name))):
            raise ValueError("EVIDENCE_SEGMENT_MANIFEST_INVALID")
        file_path = base.parent / name
        if file_path.is_symlink() or not file_path.is_file():
            raise ValueError("EVIDENCE_SEGMENT_MISSING_OR_SYMLINK")
        result.append(file_path)
    return tuple(result)


def evidence_bytes(path):
    """Physical SQLite + WAL + SHM bytes, without changing journal state."""
    return sum(p.stat().st_size for p in
               (path, Path(str(path) + "-wal"), Path(str(path) + "-shm"))
               if p.exists())

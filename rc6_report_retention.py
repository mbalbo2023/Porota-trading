"""RC6 idempotent report retention planner.

Daily reports are never deleted unless a verified weekly/monthly consolidated
artifact exists and REPORT_RETENTION_APPLY is explicitly enabled.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import stat
import tempfile
from datetime import date, datetime
from pathlib import Path


def _sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inventory(root):
    root = Path(root).resolve()
    rows = []
    paths = sorted(path for pattern in ("*.json", "*.json.gz", "*.html", "*.log")
                   for path in root.glob(pattern))
    for path in paths:
        if path.is_file() and not path.is_symlink():
            stat = path.stat()
            rows.append({"path": str(path), "name": path.name,
                         "bytes": stat.st_size, "sha256": _sha(path)})
    return rows


def plan(root, *, today=None):
    root = Path(root).resolve()
    today = today or date.today()
    items = inventory(root)
    return {
        "schema": 1,
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "root": str(root),
        "policy": "daily_weekdays_to_weekly; four_weeks_to_monthly",
        "apply": str(os.getenv("REPORT_RETENTION_APPLY", "false")).lower() in {"1", "true", "yes"},
        "today": today.isoformat(),
        "items": items,
        "deletion": "DISABLED_UNTIL_CONSOLIDATED_ARTIFACT_VERIFIED",
    }


def _compression_path(path):
    path = Path(os.path.abspath(path))
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("REPORT_COMPRESSION_SYMLINK")
    return path


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _open_compression_input(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, "rb")
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        stream.close()
        raise ValueError("REPORT_COMPRESSION_INPUT_NOT_PRIVATE_REGULAR")
    return stream, info


def _check_compression_input(path, stream, info):
    if (_identity(os.fstat(stream.fileno())) != _identity(info)
            or _identity(path.lstat()) != _identity(info)):
        raise ValueError("REPORT_COMPRESSION_INPUT_CHANGED")


def _stream_digest(stream, expected_size):
    digest = hashlib.sha256()
    count = 0
    while chunk := stream.read(min(1024 * 1024, expected_size - count + 1)):
        count += len(chunk)
        if count > expected_size:
            raise ValueError("REPORT_COMPRESSION_LENGTH_CHANGED")
        digest.update(chunk)
    if count != expected_size:
        raise ValueError("REPORT_COMPRESSION_LENGTH_CHANGED")
    return digest.hexdigest()


def _verified_archive(path, expected_size, expected_digest):
    stream, info = _open_compression_input(path)
    with stream:
        try:
            with gzip.GzipFile(fileobj=stream, mode="rb") as restored:
                digest = _stream_digest(restored, expected_size)
        except (gzip.BadGzipFile, EOFError) as exc:
            raise ValueError("REPORT_EXISTING_ARCHIVE_UNVERIFIED") from exc
        _check_compression_input(path, stream, info)
        if digest != expected_digest:
            raise ValueError("REPORT_COMPRESSION_VERIFY_FAILED")
        return info.st_size


def compress_verified(source, destination):
    """Publish only a verified copy, never truncate or replace existing data."""
    source = _compression_path(source)
    destination = _compression_path(destination)
    if source == destination:
        raise ValueError("REPORT_COMPRESSION_SAME_PATH")
    src, info = _open_compression_input(source)
    with src:
        destination.parent.mkdir(parents=True, exist_ok=True)
        _compression_path(destination)
        if destination.exists():
            source_sha256 = _stream_digest(src, info.st_size)
            compressed_bytes = _verified_archive(
                destination, info.st_size, source_sha256)
            _check_compression_input(source, src, info)
        else:
            fd, name = tempfile.mkstemp(prefix=".report-compression-",
                                        suffix=".tmp", dir=destination.parent)
            staged = Path(name)
            try:
                digest = hashlib.sha256()
                count = 0
                with os.fdopen(fd, "wb") as output:
                    with gzip.GzipFile(filename="", mode="wb", fileobj=output,
                                       compresslevel=6, mtime=0) as zipped:
                        while chunk := src.read(min(1024 * 1024, info.st_size - count + 1)):
                            count += len(chunk)
                            if count > info.st_size:
                                raise ValueError("REPORT_COMPRESSION_LENGTH_CHANGED")
                            digest.update(chunk)
                            zipped.write(chunk)
                    if count != info.st_size:
                        raise ValueError("REPORT_COMPRESSION_LENGTH_CHANGED")
                    output.flush()
                    os.fsync(output.fileno())
                source_sha256 = digest.hexdigest()
                compressed_bytes = _verified_archive(
                    staged, info.st_size, source_sha256)
                _check_compression_input(source, src, info)
                # Atomic create, not replace: a concurrent destination wins
                # without being overwritten. Only our temporary file is removed.
                os.link(staged, destination, follow_symlinks=False)
                parent = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(parent)
                finally:
                    os.close(parent)
            finally:
                staged.unlink(missing_ok=True)
    return {"source": str(source), "destination": str(destination),
            "source_sha256": source_sha256,
            "restored_sha256": source_sha256,
            "verified": True,
            "compressed_bytes": compressed_bytes}


def report_json_path(path):
    """Resolve a registered AI report, including an archived byte-exact copy."""
    path = Path(path)
    if path.suffix == ".json" and not path.exists():
        archived = path.with_suffix(".json.gz")
        if archived.is_file() and not archived.is_symlink():
            return archived
    return path


def write_report_json(path, story):
    """Publish one complete AI report, preserving the serialized JSON bytes."""
    path = Path(path)
    payload = json.dumps(story, ensure_ascii=False, indent=2, default=str).encode("utf-8")
    fd, staged_name = tempfile.mkstemp(prefix=".report-json-", suffix=".tmp", dir=path.parent)
    staged = Path(staged_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            if path.name.endswith(".json.gz"):
                with gzip.GzipFile(filename="", mode="wb", fileobj=stream, compresslevel=1, mtime=0) as zipped:
                    zipped.write(payload)
            else:
                stream.write(payload)
            stream.flush()
            os.fchmod(stream.fileno(), 0o640)
            os.fsync(stream.fileno())
        staged.replace(path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        staged.unlink(missing_ok=True)


def apply_plan(plan_data):
    if not plan_data.get("apply"):
        return {"state": "DRY_RUN", "deleted": [], "compressed": []}
    # Consolidation is intentionally delegated to the report generator. This
    # function only permits compression after that generator creates artifacts.
    return {"state": "NO_DELETE_WITHOUT_VERIFIED_CONSOLIDATED_ARTIFACT",
            "deleted": [], "compressed": []}

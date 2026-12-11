"""Read dates and sizes from the verified quarantine, without extracting files."""
from collections import defaultdict
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import tarfile
import time
from zoneinfo import ZoneInfo


ART = ZoneInfo("America/Argentina/Buenos_Aires")
HEX = re.compile(r"[a-f0-9]{40}\Z")
NAME = re.compile(r"\.(iol-shadow|rc6-evidence)-[a-z0-9_]{8}\.tmp\Z")
ROOT = Path("/opt/porota-trading")


def daily_header_totals(directory, uid, packs, expected_members, cutoff):
    inventory = defaultdict(lambda: defaultdict(lambda: {"members": 0, "apparent_bytes": 0}))
    seen = set()
    size = archive_bytes = 0
    deadline = time.monotonic() + 195
    expected = {f"market-temporaries-{i:03}.tgz" for i in range(1, packs + 1)}
    if {p.name for p in directory.iterdir()} != expected:
        raise ValueError("ARCHIVE_SET_CHANGED")
    for name in sorted(expected):
        path = directory / name
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as stream:
            before = os.fstat(stream.fileno())
            if (before.st_uid != uid or not stat.S_ISREG(before.st_mode)
                    or before.st_nlink != 1 or before.st_mode & 0o077):
                raise ValueError("ARCHIVE_FILE_CUSTODY")
            archive_bytes += before.st_blocks * 512
            with gzip.GzipFile(fileobj=stream, mode="rb") as compressed:
                with tarfile.open(fileobj=compressed, mode="r|", bufsize=1024 * 1024) as archive:
                    for member in archive:
                        match = NAME.fullmatch(member.name)
                        if (not member.isfile() or not match or member.name in seen
                                or member.mtime < 0 or member.mtime >= cutoff or member.size <= 0
                                or time.monotonic() > deadline or len(seen) >= expected_members):
                            raise ValueError("ARCHIVE_HEADER_UNVERIFIED")
                        seen.add(member.name)
                        size += member.size
                        if size > 13 * 1024**3:
                            raise ValueError("ARCHIVE_HEADER_SIZE_LIMIT")
                        day = datetime.fromtimestamp(member.mtime, ART).date().isoformat()
                        rollup = inventory[day][match[1]]
                        rollup["members"] += 1
                        rollup["apparent_bytes"] += member.size
            after = os.fstat(stream.fileno())
            if (before.st_dev, before.st_ino, before.st_mtime_ns, before.st_size) != (
                    after.st_dev, after.st_ino, after.st_mtime_ns, after.st_size):
                raise ValueError("ARCHIVE_CHANGED")
    if len(seen) != expected_members:
        raise ValueError("ARCHIVE_MEMBER_COUNT_CHANGED")
    return {"days": dict(sorted(inventory.items())), "members": len(seen),
            "apparent_bytes": size, "archive_allocated_bytes": archive_bytes}


def measure(source, tree, image, product, attempt):
    uid = os.getuid()
    if (uid <= 0 or uid != os.geteuid() or not all(HEX.fullmatch(x) for x in (source, tree, product))
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", image) or not re.fullmatch(r"[0-9]+-[0-9]+", attempt)):
        raise ValueError("ARCHIVE_AUDIT_IDENTITY_INVALID")
    state = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/porota-rc6"
    installed = state / "releases" / source / "source"
    quarantine = state / ("market-temporaries-" + attempt)
    for path in (installed, quarantine):
        if any(candidate.is_symlink() for candidate in (path, *path.parents)):
            raise ValueError("ARCHIVE_SOURCE_ALIAS")
    for path in (installed, installed.parent, quarantine):
        info = path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError("ARCHIVE_DIRECTORY_CUSTODY")
    if quarantine.stat().st_mode & 0o077:
        raise ValueError("ARCHIVE_DIRECTORY_PRIVATE_REQUIRED")
    sys.path.insert(0, str(installed))
    from scripts.porota_rootless_host import Host, Identity, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    pin = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    os.nice(10)
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        if any(current.get(k) != v for k, v in pin.items()) or host.boundary() != current["daemon_id"]:
            raise ValueError("ARCHIVE_AUDIT_RUNTIME_CHANGED")
        if not all(host.check_role(current, role)["State"]["Running"] for role in runtime_roles(current)):
            raise ValueError("ARCHIVE_AUDIT_RUNTIME_UNVERIFIED")
        # Parameters come from the exact compaction receipt for this release.
        cutoff = datetime.fromisoformat("2026-12-10T21:51:00.717055+00:00").timestamp()
        summary = daily_header_totals(quarantine, uid, 16, 366, cutoff)
        if summary["archive_allocated_bytes"] != 729317376:
            raise ValueError("ARCHIVE_COMPACTION_RECEIPT_MISMATCH")
        latest, _ = read_release_state(identity)
        if any(latest.get(k) != v for k, v in pin.items()):
            raise ValueError("ARCHIVE_AUDIT_RUNTIME_CHANGED")
        return {**pin, **summary, "state": "OBSERVED", "read_only": True,
                "paper_release_orders": latest["real_orders_sent"],
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "original_allocated_bytes": 12051316736, "packs": 16}


if __name__ == "__main__":
    try:
        print(json.dumps(measure(*sys.argv[1:]), sort_keys=True))
    except (OSError, TypeError, ValueError, RuntimeError, tarfile.TarError) as e:
        message = str(e)
        print(json.dumps({"state": "NO_VERIFICADO", "reason": message if
                          re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", message) else type(e).__name__}))
        raise SystemExit(1)

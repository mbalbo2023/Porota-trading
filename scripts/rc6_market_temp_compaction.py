"""One-time reversible compaction of interrupted market JSON publications."""
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import sys
import tarfile
from datetime import datetime, timezone


ROOT = Path("/opt/porota-trading")
TEMP = re.compile(r"\.(?:iol-shadow|rc6-evidence)-[a-z0-9_]{8}\.tmp\Z")
PUBLISHED = ("iol_shadow_latest.json", "iol_family_reference_latest.json",
             "rc6_consolidated_ppi_iol_latest.json", "rc6_instrument_evidence_latest.json")
PACK_LIMIT = 768 * 1024**2
MIN_RESERVE = 2 * 1024**3


def key(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_uid, info.st_nlink, info.st_mode)


def sync_directory(path):
    fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def candidates(directory, uid, cutoff):
    rows = []
    for path in directory.iterdir():
        if not TEMP.fullmatch(path.name):
            continue
        info = path.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and info.st_size > 0 and info.st_mtime < cutoff):
            rows.append((path, info))
    return sorted(rows, key=lambda item: (item[1].st_mtime_ns, item[0].name))


class HashedReader:
    def __init__(self, file):
        self.file = file
        self.digest = hashlib.sha256()

    def read(self, size):
        data = self.file.read(size)
        self.digest.update(data)
        return data


def pack(source, private, number, rows):
    target = private / f"market-temporaries-{number:03}.tgz"
    partial = target.with_suffix(".partial")
    written = {}
    with partial.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        with tarfile.open(fileobj=stream, mode="w:gz", compresslevel=1) as archive:
            for path, original in rows:
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC), "rb") as file:
                    if key(os.fstat(file.fileno())) != key(original):
                        raise ValueError("TEMPORARY_CHANGED")
                    reader = HashedReader(file)
                    entry = tarfile.TarInfo(path.name)
                    entry.size, entry.mtime, entry.mode = original.st_size, int(original.st_mtime), stat.S_IMODE(original.st_mode)
                    entry.uid, entry.gid = original.st_uid, original.st_gid
                    archive.addfile(entry, reader)
                    if key(os.fstat(file.fileno())) != key(original):
                        raise ValueError("TEMPORARY_CHANGED")
                    written[path.name] = reader.digest.hexdigest()
        stream.flush()
        os.fsync(stream.fileno())
    confirmed = {}
    with tarfile.open(partial, mode="r|gz") as archive:
        for entry in archive:
            if not entry.isfile() or entry.name not in written or entry.name in confirmed:
                raise ValueError("QUARANTINE_ARCHIVE_MEMBER_INVALID")
            with archive.extractfile(entry) as stream:
                confirmed[entry.name] = hashlib.file_digest(stream, "sha256").hexdigest()
    if confirmed != written:
        raise ValueError("QUARANTINE_ARCHIVE_DIGEST_MISMATCH")
    for path, info in rows:
        if path.parent != source or key(path.lstat()) != key(info):
            raise ValueError("TEMPORARY_CHANGED")
    os.replace(partial, target)
    sync_directory(private)
    return target


def chunks(rows):
    batch, used = [], 0
    for path, info in rows:
        if batch and used + info.st_size > PACK_LIMIT:
            yield batch
            batch, used = [], 0
        batch.append((path, info))
        used += info.st_size
    if batch:
        yield batch


def compact(source, tree, image, product, attempt, cutoff):
    uid = os.getuid()
    if not uid or uid != os.geteuid() or not re.fullmatch(r"[a-f0-9]{40}", source):
        raise ValueError("COMPACTION_IDENTITY_INVALID")
    state = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/porota-rc6"
    installed = state / "releases" / source / "source"
    if any(path.is_symlink() for path in (installed, *installed.parents)):
        raise ValueError("COMPACTION_SOURCE_ALIAS")
    for path in (state, installed, installed.parent):
        meta = path.stat()
        if meta.st_uid != uid or not stat.S_ISDIR(meta.st_mode) or meta.st_mode & 0o022:
            raise ValueError("COMPACTION_SOURCE_CUSTODY")
    sys.path.insert(0, str(installed))
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import Host, Identity, no_alias, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock
    from scripts.rc6_source_cycle_dispatch import source_cycle_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    market = no_alias(ROOT / "data/market")
    boundary = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    stop = datetime.fromisoformat(cutoff)
    if stop.tzinfo is None or stop >= datetime.now(timezone.utc):
        raise ValueError("COMPACTION_CUTOFF_INVALID")
    source_lock = no_alias(state / "iol-source-cycle.lock")
    if not source_lock.is_file() or market.stat().st_uid != uid:
        raise ValueError("COMPACTION_MARKET_CUSTODY")

    def active():
        current, _ = read_release_state(identity)
        if (any(current.get(k) != v for k, v in boundary.items()) or host.boundary() != current.get("daemon_id")
                or not all(host.check_role(current, role)["State"]["Running"] for role in runtime_roles(current))):
            raise ValueError("COMPACTION_RELEASE_CHANGED")
        return current

    os.nice(8)
    with scheduler_lock(identity), source_cycle_lock(source_lock):
        active()
        if byma_paper_spot_phase(datetime.now(timezone.utc)) != "CLOSED":
            raise ValueError("COMPACTION_REQUIRES_CLOSED_MARKET")
        before = shutil.disk_usage(market).free
        original = {name: key((market / name).lstat()) for name in PUBLISHED}
        rows = candidates(market, uid, stop.timestamp())
        if not rows:
            raise ValueError("NO_PREDEPLOY_TEMPORARY_FILES")
        quarantine = state / ("market-temporaries-" + attempt)
        quarantine.mkdir(mode=0o700)
        if quarantine.stat().st_dev != market.stat().st_dev:
            raise ValueError("QUARANTINE_FILESYSTEM_MISMATCH")
        sync_directory(state)
        allocated = compressed = removed = packs = kept = 0
        for number, batch in enumerate(chunks(rows), 1):
            allowance = sum(row.st_size for _, row in batch)
            if shutil.disk_usage(market).free < MIN_RESERVE + allowance + 16 * 1024**2:
                raise ValueError("COMPACTION_DISK_RESERVE_UNVERIFIED")
            archive = pack(market, quarantine, number, batch)
            archive_bytes = archive.stat().st_blocks * 512
            if archive_bytes >= sum(info.st_blocks * 512 for _, info in batch):
                archive.unlink()
                kept += len(batch)
                continue
            compressed += archive_bytes
            packs += 1
            for path, info in batch:
                if key(path.lstat()) != key(info):
                    raise ValueError("TEMPORARY_CHANGED")
                path.unlink()
                allocated += info.st_blocks * 512
                removed += 1
            sync_directory(market)
        if any(key((market / name).lstat()) != stamp for name, stamp in original.items()):
            raise ValueError("PUBLISHED_MARKET_ARTIFACT_CHANGED")
        current = active()
        after = shutil.disk_usage(market).free
        return {**boundary, "state": "COMPACTED_AND_VERIFIED", "cutoff": cutoff, "observed_at": datetime.now(timezone.utc).isoformat(),
                "temporaries_compacted": removed, "temporaries_kept_without_net_gain": kept,
                "verified_archives": packs, "allocated_bytes_before": allocated,
                "archive_allocated_bytes": compressed, "net_reclaimed_bytes": allocated - compressed,
                "filesystem_free_before": before, "filesystem_free_after": after,
                "published_market_artifacts_verified": len(PUBLISHED), "real_orders_sent": current["real_orders_sent"]}


if __name__ == "__main__":
    try:
        print(json.dumps(compact(*sys.argv[1:]), sort_keys=True))
    except (OSError, TypeError, ValueError, RuntimeError) as error:
        message = str(error)
        reason = message if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", message) else type(error).__name__
        print(json.dumps({"state": "NO_VERIFICADO", "reason": reason}))
        raise SystemExit(1)

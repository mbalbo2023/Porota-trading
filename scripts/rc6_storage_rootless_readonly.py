"""One bounded storage receipt for the dedicated Porota rootless release."""
import json
import fcntl
from hashlib import sha256
import os
import pwd
import re
import stat
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic


SCHEMA = "porota.rc6.storage.cleanup.apply.v1"
SHA = re.compile(r"[0-9a-f]{40}")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
ROOT = Path("/opt/porota-trading")
DATA_GROUPS = frozenset(("paper_v17", "market", "history", "evidence", "logs",
                         "backups", "deploy", "reports", "snapshots", "artifacts"))
DOCKER_GROUPS = frozenset(("overlay2", "image", "containers", "volumes", "buildkit",
                           "containerd", "plugins", "network", "tmp"))
STATE_GROUPS = frozenset(("releases", "attempts", "archive", "backups", "staging"))
MAX_ENTRIES = 100_000
MIN_COPY_CANDIDATE = 8 * 1024 * 1024


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def identity_key(meta):
    return meta.st_dev, meta.st_ino


def blocks(meta):
    return meta.st_blocks * 512


def mount_paths():
    def decode(name):
        return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), name)
    with Path("/proc/self/mountinfo").open(encoding="utf-8") as contents:
        return {Path(decode(line.split()[4])) for line in contents}


def file_class(name):
    if name.endswith((".db", ".sqlite", ".sqlite3", ".db.gz", ".sqlite.gz", ".db.zst", ".sqlite.zst")):
        return "sqlite"
    if name.endswith((".tar", ".tar.gz", ".tar.zst", ".tgz", ".zip")):
        return "package"
    return None


def scan(root, labels, mounts, hardlinks, candidates, seconds):
    """Count allocated blocks from metadata only, excluding nested mounts and symlinks."""
    own = root.lstat()
    require(stat.S_ISDIR(own.st_mode), "AUDIT_ROOT_NOT_DIRECTORY")
    deadline = monotonic() + seconds
    totals, upper, counts = Counter(), Counter(), Counter()
    totals["root_directory"] = blocks(own)
    stack = [(os.scandir(root), (), "other")]
    budget_hit = False
    try:
        while stack:
            if counts["entries"] >= MAX_ENTRIES or monotonic() >= deadline:
                budget_hit = True
                break
            entries, parent, group = stack[-1]
            try:
                entry = next(entries, None)
            except OSError:
                counts["unreadable"] += 1
                entry = None
            if entry is None:
                entries.close()
                stack.pop()
                continue
            counts["entries"] += 1
            parts = (*parent, entry.name)
            path = Path(entry.path)
            if path in mounts or (len(parts) == 3 and parts[0] == "overlay2" and parts[2] == "merged"):
                counts["mounts_skipped"] += 1
                continue
            try:
                meta = entry.stat(follow_symlinks=False)
                if meta.st_dev != own.st_dev:
                    counts["mounts_skipped"] += 1
                    continue
                if stat.S_ISLNK(meta.st_mode):
                    counts["symlinks_skipped"] += 1
                    continue
                reg, directory = stat.S_ISREG(meta.st_mode), stat.S_ISDIR(meta.st_mode)
                if not (reg or directory):
                    continue
                if not parent:
                    group = entry.name if entry.name in labels else "other"
                    if entry.name.startswith("market_history.db"):
                        group = "market_history_sqlite"
                if reg and meta.st_nlink > 1:
                    key = identity_key(meta)
                    if key in hardlinks:
                        counts["hardlinks_counted_once"] += 1
                        counts["hardlink_double_count_avoided_bytes"] += blocks(meta)
                        continue
                    hardlinks.add(key)
                totals[group] += blocks(meta)
                if parts[0] == "overlay2" and len(parts) >= 3 and parts[2] == "diff":
                    upper[parts[1]] += blocks(meta)
                if reg and candidates is not None and meta.st_size >= MIN_COPY_CANDIDATE:
                    category = file_class(entry.name)
                    if category:
                        candidates[(category, meta.st_size)].append(blocks(meta))
                if directory:
                    stack.append((os.scandir(entry.path), parts, group))
            except OSError:
                counts["unreadable"] += 1
    finally:
        for entries, _, _ in stack:
            entries.close()
    return {
        "scan_state": "PARTIAL" if budget_hit or counts["unreadable"] else "COMPLETE",
        "budget_reached": budget_hit,
        "allocated_bytes": sum(totals.values()),
        "by_category_allocated_bytes": dict(totals.most_common()),
        "counts": dict(counts),
    }, upper


def load_installed_source_and_uid():
    uid = os.getuid()
    require(uid == os.geteuid() > 0, "NONROOT_USER_REQUIRED")
    user = pwd.getpwuid(uid)
    state = Path(user.pw_dir) / ".local/state/porota-rc6"
    require(all(not path.is_symlink() for path in (state, *state.parents)), "STATE_PATH_ALIAS")
    fd = os.open(state / "current.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o077 and info.st_size <= 131072, "CURRENT_STATE_CUSTODY")
        marker = json.loads(stream.read(131073))
    candidate = marker.get("source_sha", "")
    require(isinstance(candidate, str) and SHA.fullmatch(candidate), "INSTALLED_SOURCE_FORMAT")
    source = state / "releases" / candidate / "source"
    for path in (source, source.parent, source.parent.parent):
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid
                and not info.st_mode & 0o022, "INSTALLED_SOURCE_CUSTODY")
    sys.path.insert(0, str(source))
    return uid, candidate


# The reviewed census measured these exact private writer-owned stage files.
STAGING = re.compile(r"\.computed-report\.[A-Za-z0-9_-]{5,24}\.tmp\Z")
EXPECTED = (4, 10940416, int("1792234243934671645"))


def pin(meta):
    return (meta.st_dev, meta.st_ino, meta.st_uid, meta.st_nlink, meta.st_mode,
            meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def lookup(fd, name):
    return os.stat(name, dir_fd=fd, follow_symlinks=False)


def candidates(fd, uid):
    names = os.listdir(fd)
    require(len(names) <= 512, "SHADOW_ARTIFACT_NAMESPACE_BOUND")
    found = {}
    for name in names:
        if STAGING.fullmatch(name):
            meta = lookup(fd, name)
            require(stat.S_ISREG(meta.st_mode) and meta.st_uid == uid and meta.st_nlink == 1
                    and not meta.st_mode & 0o077, "SHADOW_STAGING_FILE_CUSTODY")
            found[name] = meta
    return found


def staging_cleanup(root, uid, committed):
    rootfd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        info = os.fstat(rootfd)
        require(info.st_uid == uid and not info.st_mode & 0o077, "SHADOW_STAGING_DIRECTORY_CUSTODY")
        lock = os.open("writer.lock", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=rootfd)
        try:
            lock_meta = os.fstat(lock)
            require(stat.S_ISREG(lock_meta.st_mode) and lock_meta.st_uid == uid and lock_meta.st_nlink == 1
                    and not lock_meta.st_mode & 0o077, "SHADOW_STAGING_LOCK_CUSTODY")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(identity_key(root.lstat()) == identity_key(info)
                    and pin(lookup(rootfd, "writer.lock")) == pin(lock_meta), "SHADOW_STAGING_SCOPE_MOVED")
            previous = committed(root, require_current_status=False)["pointer"]["generation_id"]
            targets = candidates(rootfd, uid)
            measured = (len(targets), sum(blocks(meta) for meta in targets.values()),
                        max((meta.st_mtime_ns for meta in targets.values()), default=0))
            require(not targets or measured == EXPECTED, "SHADOW_STAGING_DIFFERS_FROM_REVIEWED_CENSUS")
            candidate_mtime_ns = str(measured[2])

            def preserved():
                return {name: pin(lookup(rootfd, name)) for name in os.listdir(rootfd)
                        if name not in targets}

            protected = preserved()
            before = os.fstatvfs(rootfd)
            removed_bytes, removed_count, failure = 0, 0, None
            for name, meta in sorted(targets.items()):
                try:
                    require(pin(lookup(rootfd, name)) == pin(meta), "SHADOW_STAGING_TARGET_CHANGED")
                    os.unlink(name, dir_fd=rootfd)
                    removed_bytes += blocks(meta)
                    removed_count += 1
                except (OSError, ValueError):
                    failure = "SHADOW_STAGING_APPLY_PARTIAL"
                    break
            try:
                os.fsync(rootfd)
            except OSError:
                failure = "SHADOW_STAGING_FSYNC_FAILED"
            after = os.fstatvfs(rootfd)
            try:
                same = protected == preserved()
                same_cut = committed(root, require_current_status=False)["pointer"]["generation_id"] == previous
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                same, same_cut = False, False
            return {"action": "APPLIED" if targets else "ALREADY_CLEAN", "failure": failure,
                    "files_before": len(targets), "files_removed": removed_count,
                    "last_candidate_mtime_ns": candidate_mtime_ns,
                    "allocated_bytes_removed": removed_bytes,
                    "files_after": len(candidates(rootfd, uid)), "free_before": before.f_bavail * before.f_frsize,
                    "free_after": after.f_bavail * after.f_frsize,
                    "protected_names_and_inodes_preserved": same, "committed_cut_preserved": same_cut}
        finally:
            os.close(lock)
    finally:
        os.close(rootfd)


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_release_state, user_lock
    from rc6_shadow_runtime.persistence import read_committed_generation

    at = datetime.now(timezone.utc)
    require(byma_paper_spot_phase(at) == "CLOSED", "AUDIT_OUTSIDE_CLOSED_MARKET")
    os.nice(12)
    identity = Identity.current()
    lock_path = no_alias(identity.state / 'deploy.lock')
    require(lock_path.is_file(), 'DEPLOY_OWNER_LOCK_ABSENT')
    with user_lock(lock_path):
        current, _ = read_release_state(identity)
        require(current["source_sha"] == source and current["source_tree"] == tree
                and current.get("state") == "VALIDADO_RUNTIME", "INSTALLED_RELEASE_MISMATCH")
        require(current["health"]["orders_guard"] == "BLOCKED"
                and current["database"]["real_orders_sent"] == 0, "LAST_RELEASE_PAPER_SAFETY_UNVERIFIED")
        require(product == '122929e73d4a10690caa9a4ca1af88c08783a09c'
                and source == '02814b7a7c51c8e584020a746664443f5830865f'
                and current['attempt'] == '46321013458-1', 'CLEANUP_RELEASE_NOT_REVIEWED')
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        data = no_alias(ROOT / "data")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        shadow_root = no_alias(hot.parent / "artifacts" / hot.name / "dynamic-shadow")
        receipt = staging_cleanup(shadow_root, uid, read_committed_generation)
        stable_roles = False
        try:
            stable_roles = all(manager.check_role(current, role)["State"].get("Running") is True
                               for role in ("observer", "dashboard"))
        except (OSError, ValueError, RuntimeError):
            pass
        return {
            "schema": SCHEMA, "state": "OBSERVED", "observed_at": at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(), "uid": uid, "rootless": True,
            "product_sha": product, "source_sha": source, "source_tree": tree,
            "image_id": current["image_id"], "release_attempt": current["attempt"],
            "approved_temporary_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "cleanup": receipt, "same_release_roles_running": stable_roles,
            "result": ("COMPLETE" if not receipt["failure"] and not receipt["files_after"]
                       and receipt["protected_names_and_inodes_preserved"] and receipt["committed_cut_preserved"]
                       and stable_roles else "PARTIAL"),
            "ppi_watch_queried": False, "foreign_containers_inspected": 0,
        }


def failure(exc):
    reason = str(exc)
    return {"schema": SCHEMA, "state": "NO_VERIFICADO",
            "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason) else "STORAGE_SAMPLE_UNAVAILABLE",
            "error_class": type(exc).__name__, "errno": getattr(exc, "errno", None)}


def main():
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    product, tree, output = sys.argv[1:]
    try:
        require(SHA.fullmatch(product) and SHA.fullmatch(tree), "GITHUB_RELEASE_FORMAT")
        require(os.environ.get("DO_USER") != "root", "ROOT_LOGIN_FORBIDDEN")
        with connection(os.environ) as (ssh, _, __):
            proc = ssh_run(ssh, ("/usr/bin/timeout", "--kill-after=1s", "23s",
                                 "/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree),
                           data=Path(__file__).read_bytes(), timeout=39)
        require(proc.returncode == 0, "ROOTLESS_STORAGE_HOST_UNAVAILABLE")
        result = decode_receipt(proc.stdout)
        require(result.get("schema") == SCHEMA, "STORAGE_RECEIPT_SCHEMA")
        if result.get("state") == "OBSERVED":
            require(type(result.get("uid")) is int and result["uid"] > 0 and result.get("rootless") is True
                    and result.get("approved_temporary_only") is True and result.get("live_sqlite_opened") is False
                    and result.get("provider_requests_generated") == 0
                    and result.get("foreign_containers_inspected") == 0 and result.get("ppi_watch_queried") is False
                    and result.get("product_sha") == product and result.get("source_tree") == tree,
                    "STORAGE_RECEIPT_BOUNDARY")
        else:
            require(result.get("state") == "NO_VERIFICADO" and
                    result.get("reason", "") == failure(ValueError(result.get("reason", "")))["reason"],
                    "STORAGE_RECEIPT_INVALID")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result = failure(exc)
    raw = json.dumps(result, sort_keys=True)
    Path(output).write_text(raw + "\n", encoding="utf-8")
    print("RC6_STORAGE_RECEIPT " + raw, flush=True)
    return 0 if result["state"] == "OBSERVED" and result["result"] == "COMPLETE" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            receipt = sample(*sys.argv[2:])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            receipt = failure(exc)
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

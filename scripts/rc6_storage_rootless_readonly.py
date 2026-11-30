"""One bounded storage receipt for the dedicated Porota rootless release."""
import json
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


SCHEMA = "porota.rc6.storage.cleanup.census.v1"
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


KNOWN_DIR = frozenset(("observer_v17.db", "dynamic-shadow", "cold-audit", "snapshots", "reports",
                       "runtime", "evidence", "archive", "backups", "releases", "attempts",
                       "staging", "bundles", "inventory", "operator", "checkpoint-parts", "publications",
                       "market", "logs", "cache", "dashboard", "scalping", "observer", "maintenance"))
HASH_LIMIT = 48 * 1024**2
SAMPLE_TIMEOUT = 2.6


def kind(name):
    if re.fullmatch(r"computed-[a-f0-9]{64}\.json\.gz", name):
        return "computed_audit"
    if re.fullmatch(r"cut-[a-f0-9]{64}\.json\.gz", name):
        return "committed_cut"
    if re.fullmatch(r"\.computed-report\.[A-Za-z0-9_-]{5,24}\.tmp", name):
        return "computed_report_temporary"
    if re.fullmatch(r"\.capture-[a-f0-9]{32}\.tmp", name):
        return "cold_capture_temporary"
    if re.fullmatch(r"[a-f0-9]{32}\.pack", name):
        return "cold_pack"
    if re.fullmatch(r"(manifest|receipt)-[a-f0-9]{32}\.json", name):
        return "cold_" + name.split("-",1)[0]
    if re.fullmatch(r"preopen-\d{4}-\d{2}-\d{2}\.json\.gz", name):
        return "dated_preopen"
    if name.endswith(".tmp"):
        return "other_temporary"
    if name.endswith((".tar", ".tar.gz", ".tgz", ".zip", ".tar.zst")):
        return "package"
    if name.endswith((".db", ".sqlite", ".sqlite3", ".db.gz", ".db.zst")):
        return "sqlite"
    if name.endswith(".gz"):
        return "compressed_other"
    if name.endswith(".json"):
        return "json_other"
    return "other"


def dir_label(parent):
    return "/".join(part if part in KNOWN_DIR else ("sha" if SHA.fullmatch(part) else "other")
                    for part in parent.parts[:5]) or "."


def pin(meta):
    return (meta.st_dev, meta.st_ino, meta.st_uid, meta.st_nlink,
            meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def confirmed_hash(path, expected, deadline):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NOATIME | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        require(pin(os.fstat(stream.fileno())) == expected, "ARTIFACT_IDENTITY_CHANGED")
        h = sha256()
        while True:
            require(monotonic() < deadline, "ARTIFACT_READ_BUDGET")
            chunk = stream.read(262144)
            if not chunk:
                break
            h.update(chunk)
        require(pin(os.fstat(stream.fileno())) == expected, "ARTIFACT_IDENTITY_CHANGED")
    require(pin(path.lstat()) == expected, "ARTIFACT_IDENTITY_CHANGED")
    return h.hexdigest()


def census(root, mounts, uid, *, with_hash=False):
    root_stat = root.lstat()
    require(stat.S_ISDIR(root_stat.st_mode), "CENSUS_SCOPE_DIRECTORY_REQUIRED")
    started = monotonic()
    budget = started + SAMPLE_TIMEOUT
    seen, bins, equal_size = set(), defaultdict(Counter), defaultdict(list)
    skipped = Counter()
    count = 0
    for parent, dirs, names in os.walk(root, followlinks=False,
                                      onerror=lambda exc: skipped.update(("unreadable_directory",))):
        if monotonic() >= budget or count >= 16000:
            skipped["budget"] += 1
            break
        directory = Path(parent)
        safe_dirs = []
        for name in dirs:
            child = directory / name
            try:
                info = child.lstat()
                if stat.S_ISDIR(info.st_mode) and info.st_dev == root_stat.st_dev and child not in mounts:
                    safe_dirs.append(name)
                else:
                    skipped["mount_or_alias"] += 1
            except OSError:
                skipped["unreadable_directory"] += 1
        dirs[:] = sorted(safe_dirs)
        for name in names:
            if monotonic() >= budget or count >= 16000:
                skipped["budget"] += 1
                break
            count += 1
            path = directory / name
            try:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_dev != root_stat.st_dev or path in mounts:
                    skipped["mount_or_alias"] += 1
                    continue
                key = identity_key(info)
                if key in seen:
                    skipped["hardlink_already_counted"] += 1
                    continue
                seen.add(key)
                leaf, group = kind(name), dir_label(directory.relative_to(root))
                stat_row = bins[(group, leaf)]
                stat_row["files"] += 1
                stat_row["blocks_bytes"] += blocks(info)
                stat_row["oldest_mtime_ns"] = min(stat_row.get("oldest_mtime_ns", info.st_mtime_ns), info.st_mtime_ns)
                stat_row["newest_mtime_ns"] = max(stat_row["newest_mtime_ns"], info.st_mtime_ns)
                if info.st_size >= 1024**2 and info.st_uid == uid and info.st_nlink == 1:
                    equal_size[info.st_size].append((path, pin(info), group, leaf, blocks(info)))
            except OSError:
                skipped["unreadable_file"] += 1
    result = {
        "files_examined": count, "scope_bytes": sum(row["blocks_bytes"] for row in bins.values()),
        "coverage": "PARTIAL" if skipped["budget"] or skipped["unreadable_file"] or skipped["unreadable_directory"] else "COMPLETE",
        "skipped": dict(skipped),
        "groups": [{"directory": group, "kind": leaf, **stats} for (group,leaf),stats in
                   sorted(bins.items(), key=lambda row: -row[1]["blocks_bytes"])[:30]],
    }
    if with_hash:
        verified, unhashed = defaultdict(list), 0
        remaining = HASH_LIMIT
        deadline = monotonic() + 2.0
        for size, members in sorted(equal_size.items(), reverse=True):
            if len(members) < 2:
                continue
            if size * len(members) > remaining or monotonic() >= deadline:
                unhashed += len(members)
                continue
            for path, check, group, leaf, bytes_used in members:
                remaining -= size
                try:
                    digest = confirmed_hash(path, check, deadline)
                    verified[(size, digest)].append({"directory": group, "kind": leaf, "bytes": bytes_used})
                except (OSError, ValueError):
                    unhashed += 1
        result["compared_bytes_upper_bound"] = HASH_LIMIT - remaining
        result["equal_size_files_not_fully_hashed"] = unhashed
        result["identical_content_sets"] = [
            {"each_logical_bytes": size, "members": members}
            for (size, _), members in verified.items() if len(members) > 1][:16]
    return result


def number_of_references(data, uid):
    # Names are kept private. The receipt exposes counts and bytes only.
    root = data / "paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    try:
        if not root.is_dir() or any(path.is_symlink() for path in (root, *root.parents)):
            return {"state": "NO_VERIFICADO", "reason": "SHADOW_ARTIFACT_DIRECTORY_ABSENT"}
        from rc6_shadow_runtime.persistence import EvidenceFiles
        from rc6_shadow_runtime.cold_audit import Directory
        files = EvidenceFiles(root, payload_limit=4 * 1024**2)
        pointer1 = files.read("CURRENT.json")
        queue, active_ids, keep_reports = None, set(), set()
        receipt_states = Counter()
        active_cuts = list(root.glob("cut-*.json.gz"))
        require(len(active_cuts) <= 6, "SHADOW_CUT_COUNT_UNSAFE")
        with Directory(files) as cold:
            queue = cold.read("queue.json")
            for path in active_cuts:
                report = files.read(path.name)["report"].get("computed_report", {})
                if report.get("snapshot_id"):
                    active_ids.add(report["snapshot_id"])
                if report.get("file"):
                    keep_reports.add(report["file"])
            if queue:
                active_ids.add(queue["snapshot_id"])
            receipt_files = {}
            for name, info in cold.entries():
                if name.startswith("receipt-"):
                    r = cold.read(name)
                    state = r["state"]
                    require(state in ("COMPLETE","FAILED","ABORTED_UNPUBLISHED"), "COLD_RECEIPT_STATE_UNEXPECTED")
                    receipt_states[state] += 1
                    rec = r.get("computed_report") or (r.get("previous_receipt") or {}).get("computed_report") or {}
                    if rec.get("file"):
                        receipt_files[rec["file"]] = state
                        if r["snapshot_id"] in active_ids or state != "COMPLETE":
                            keep_reports.add(rec["file"])
        pointer2 = files.read("CURRENT.json")
        require(pointer1 == pointer2, "SHADOW_POINTER_MOVED_DURING_CENSUS")
        registered = Counter()
        for path in root.glob("computed-*.json.gz"):
            if kind(path.name) != "computed_audit":
                continue
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1,
                    "SHADOW_ARTIFACT_FILE_CUSTODY")
            label = ("protected" if path.name in keep_reports else
                     "superseded_receipt_reference" if path.name in receipt_files else "no_cold_receipt_reference")
            registered[label + "_files"] += 1
            registered[label + "_bytes"] += blocks(info)
        return {"state": "OBSERVED", "cut_count": len(active_cuts),
                "queue_state": queue.get("state") if queue else None,
                "receipt_states": dict(receipt_states), "computed_files": dict(registered)}
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, ImportError) as exc:
        reason = str(exc)
        return {"state": "NO_VERIFICADO", "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason)
                else "SHADOW_REFERENCE_INVENTORY_UNAVAILABLE"}


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_regular, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock

    at = datetime.now(timezone.utc)
    require(byma_paper_spot_phase(at) == "CLOSED", "AUDIT_OUTSIDE_CLOSED_MARKET")
    os.nice(12)
    identity = Identity.current()
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        require(current["source_sha"] == source and current["source_tree"] == tree
                and current.get("state") == "VALIDADO_RUNTIME", "INSTALLED_RELEASE_MISMATCH")
        require(current["health"]["orders_guard"] == "BLOCKED"
                and current["database"]["real_orders_sent"] == 0, "LAST_RELEASE_PAPER_SAFETY_UNVERIFIED")
        manager = Host(ROOT, identity)
        require(manager.boundary() == current["daemon_id"], "PRIVATE_DAEMON_MISMATCH")
        require(set(current["roles"]) == {"observer", "dashboard"}, "POROTA_PAIR_REQUIRED")
        roles = {role: manager.check_role(current, role) for role in ("observer", "dashboard")}
        require(all(item["State"].get("Running") is True for item in roles.values()), "POROTA_PAIR_NOT_RUNNING")
        data = no_alias(ROOT / "data")
        hot = no_alias(ROOT / DB_RELATIVE)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        mounts = mount_paths()
        summaries = {
            "artifacts": census(no_alias(hot.parent / "artifacts"), mounts, uid, with_hash=True),
            "deploy": census(no_alias(data / "deploy"), mounts, uid),
            "release_state": census(no_alias(identity.state / "releases"), mounts, uid),
        }
        shadow_references = number_of_references(data, uid)
        return {
            "schema": SCHEMA, "state": "OBSERVED", "observed_at": at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(), "uid": uid, "rootless": True,
            "product_sha": product, "source_sha": source, "source_tree": tree,
            "image_id": current["image_id"], "release_attempt": current["attempt"],
            "read_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "storage_groups": summaries, "shadow_references": shadow_references,
            "ppi_watch_queried": False, "foreign_containers_inspected": 0,
        }


def failure(exc):
    reason = str(exc)
    return {"schema": SCHEMA, "state": "NO_VERIFICADO",
            "reason": reason if re.fullmatch(r"[A-Z][A-Z0-9_]{2,65}", reason) else "STORAGE_SAMPLE_UNAVAILABLE"}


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
                    and result.get("read_only") is True and result.get("live_sqlite_opened") is False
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
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            receipt = sample(*sys.argv[2:])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            receipt = failure(exc)
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

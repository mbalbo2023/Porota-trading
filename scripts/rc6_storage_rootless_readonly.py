"""One bounded storage receipt for the dedicated Porota rootless release."""
import json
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


SCHEMA = "porota.rc6.storage.readonly.v1"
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


def file_metadata(path):
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return None
    require(stat.S_ISREG(meta.st_mode), "UNEXPECTED_LIVE_FILE_TYPE")
    return {"allocated_bytes": blocks(meta), "apparent_bytes": meta.st_size}


def capacity(path):
    fs = os.statvfs(path)
    return {
        "device": path.stat().st_dev,
        "total_bytes": fs.f_blocks * fs.f_frsize,
        "used_bytes": (fs.f_blocks - fs.f_bfree) * fs.f_frsize,
        "available_bytes": fs.f_bavail * fs.f_frsize,
        "reserved_free_bytes": (fs.f_bfree - fs.f_bavail) * fs.f_frsize,
        "available_inodes": fs.f_favail,
        "total_inodes": fs.f_files,
    }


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


def same_size_candidates(candidates):
    groups = [
        {"kind": kind, "equal_apparent_bytes": size, "files": len(entries),
         "combined_allocated_bytes": sum(entries)}
        for (kind, size), entries in candidates.items() if len(entries) > 1
    ]
    groups.sort(key=lambda entry: entry["combined_allocated_bytes"], reverse=True)
    return {"candidate_group_count": len(groups), "groups": groups[:10],
            "method": "EQUAL_SIZE_ONLY_CONTENT_NOT_COMPARED"}


def disk_images(docker, active_id):
    lines = docker.call("image", "ls", "-aq", "--no-trunc", timeout=2).splitlines()
    require(all(IMAGE.fullmatch(line) for line in lines), "PRIVATE_IMAGE_LIST_INVALID")
    ids = set(lines)
    require(active_id in ids, "ACTIVE_IMAGE_MISSING")
    selected = sorted(ids) if len(ids) <= 12 else [active_id]
    details = json.loads(docker.call("image", "inspect", *selected, timeout=3))
    require(isinstance(details, list) and {row["Id"] for row in details} == set(selected),
            "PRIVATE_IMAGE_DETAILS_MISMATCH")
    layers = Counter()
    summary = []
    for item in details:
        chain = item.get("RootFS", {}).get("Layers") or []
        require(all(IMAGE.fullmatch(layer) for layer in chain), "LAYER_DIGEST_INVALID")
        layers.update(set(chain))
        summary.append({"image_id": item["Id"], "active_porota_pair": item["Id"] == active_id,
                        "docker_reported_image_bytes": item.get("Size"), "layers": len(chain)})
    return {"images_in_private_store": len(ids), "images_measured": summary,
            "unique_layer_content_digests": len(layers),
            "layer_content_digests_shared_by_images": sum(count > 1 for count in layers.values())}


def writable_and_logs(known_roles, store, upper):
    records = {}
    for role, item in known_roles.items():
        path = Path(item.get("GraphDriver", {}).get("Data", {}).get("UpperDir") or "/")
        layer = None
        if path.is_relative_to(store / "overlay2") and path.name == "diff":
            layer = upper.get(path.parent.name)
        log_bytes = None
        log = Path(item.get("LogPath") or "/")
        if log.parent == store / "containers" / item["Id"]:
            value = file_metadata(log)
            if value is not None:
                log_bytes = value["allocated_bytes"]
        records[role] = {"writable_layer_observed_bytes": layer,
                         "current_log_observed_bytes": log_bytes}
    return records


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


def sample(product, tree):
    uid, source = load_installed_source_and_uid()
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, no_alias, read_release_state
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
        store = no_alias(identity.store)
        hot = no_alias(ROOT / DB_RELATIVE)
        cold = no_alias(data / "market_history.db")
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_MISMATCH")
        sqlite_files = {}
        for label, path in (("operational", hot), ("historical", cold)):
            sqlite_files[label] = {"database": file_metadata(path)}
            for suffix in ("wal", "shm", "journal"):
                sqlite_files[label][suffix] = file_metadata(path.with_name(path.name + "-" + suffix))
        same_data_mount = all(any(m.get("Source") == str(data) and m.get("Destination") == "/app/data"
                                  for m in item.get("Mounts", ())) for item in roles.values())
        images = disk_images(manager.docker, current["image_id"])
        mounts, hardlinks, candidates = mount_paths(), set(), defaultdict(list)
        data_usage, _ = scan(data, DATA_GROUPS, mounts, hardlinks, candidates, 3)
        store_usage, upper = scan(store, DOCKER_GROUPS, mounts, hardlinks, None, 4)
        state_usage, _ = scan(identity.state, STATE_GROUPS, mounts, hardlinks, candidates, 2)
        require(identity_key(hot.stat()) == (current["database"]["device"], current["database"]["inode"]),
                "PAPER_SQLITE_INODE_CHANGED")
        return {
            "schema": SCHEMA, "state": "OBSERVED", "observed_at": at.isoformat(),
            "finished_at": datetime.now(timezone.utc).isoformat(), "uid": uid, "rootless": True,
            "product_sha": product, "source_sha": source, "source_tree": tree,
            "image_id": current["image_id"], "release_attempt": current["attempt"],
            "read_only": True, "live_sqlite_opened": False, "provider_requests_generated": 0,
            "orders_guard_from_release_receipt": "BLOCKED", "real_orders_sent_from_release_receipt": 0,
            "filesystem": {"data": capacity(data), "private_docker": capacity(store)},
            "porota_data": data_usage, "private_docker": store_usage, "private_state": state_usage,
            "sqlite_files": sqlite_files, "roles_share_host_data_mount": same_data_mount,
            "active_role_sizes_are_subtotals_not_additive": writable_and_logs(roles, store, upper),
            "private_images": images, "possible_file_duplicates": same_size_candidates(candidates),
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

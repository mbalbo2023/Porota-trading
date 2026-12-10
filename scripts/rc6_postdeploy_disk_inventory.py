"""Bounded, read-only inventory of the installed Porota release and its storage."""
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import time
from datetime import datetime, timezone


ROOT = Path("/opt/porota-trading")
HEX = re.compile(r"[a-f0-9]{40}\Z")
LABEL = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}\Z")


def filesystem(path):
    status = path.stat()
    info = os.statvfs(path)
    return {"device": status.st_dev, "capacity_bytes": info.f_blocks * info.f_frsize,
            "available_bytes": info.f_bavail * info.f_frsize,
            "total_inodes": info.f_files, "free_inodes": info.f_favail}


def allocated(path, deadline):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        return {"state": "ALIAS"}
    if not path.exists():
        return {"state": "ABSENT"}
    seconds = min(8, deadline - time.monotonic())
    if seconds <= 0:
        return {"state": "TIME_BUDGET"}
    try:
        result = subprocess.run(("/usr/bin/du", "-s", "-x", "-B1", "--", str(path)),
                                capture_output=True, text=True, timeout=seconds, check=False)
        size = result.stdout.partition("\t")[0]
    except (OSError, subprocess.TimeoutExpired):
        return {"state": "UNAVAILABLE"}
    if result.returncode or not size.isascii() or not size.isdecimal():
        return {"state": "UNAVAILABLE"}
    return {"state": "OBSERVED", "allocated_bytes": int(size)}


def entries(path, deadline, prefixes=("",), *, owned_by=None, minimum_age_days=0, pinned=()):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents) or not path.is_dir():
        return {"state": "UNAVAILABLE", "entries": []}
    now = time.time()
    inventory = []
    for item in path.iterdir():
        if not LABEL.fullmatch(item.name) or not item.name.startswith(prefixes):
            continue
        try:
            meta = item.lstat()
        except FileNotFoundError:
            continue
        age_days = max(0, int((now - meta.st_mtime) / 86400))
        if (owned_by is not None and meta.st_uid != owned_by) or age_days < minimum_age_days:
            continue
        inventory.append((item, age_days))
    oldest_first = sorted(inventory, key=lambda entry: (-entry[1], entry[0].name))
    return {"state": "OBSERVED", "total_entries": len(inventory), "limit": 24,
            "entries": [{"name": item.name, "age_days": age,
                         "current_release": item.name in pinned, **allocated(item, deadline)}
                        for item, age in oldest_first[:24]]}


def mount_groups(containers, root):
    groups = {}
    for role, container in containers.items():
        for mount in container.get("Mounts", []):
            source = Path(mount.get("Source", ""))
            if source.is_relative_to(root / "data"):
                name = str(source.relative_to(root / "data")).split("/")[0]
                groups.setdefault(name, set()).add(role)
    return {name: sorted(roles) for name, roles in sorted(groups.items())}


def docker_inventory(host, current):
    try:
        raw = host.docker.call("system", "df", "--format", "{{json .}}", timeout=16)
        fields = ("Type", "TotalCount", "Active", "Size", "Reclaimable")
        summary = [{key: row[key] for key in fields} for row in map(json.loads, raw.splitlines())]
    except (OSError, KeyError, ValueError, RuntimeError):
        summary = None
    try:
        raw = host.docker.call("image", "ls", "--no-trunc", "--format", "{{json .}}", timeout=12)
        deadline = time.monotonic() + 15
        images = {}
        for row in map(json.loads, raw.splitlines()):
            image_id = row["ID"]
            if image_id not in images and re.fullmatch(r"sha256:[a-f0-9]{64}", image_id):
                seconds = min(5, deadline - time.monotonic())
                containers = None
                if seconds > 0:
                    containers = host.docker.call("container", "ls", "-a", "-q", "--no-trunc",
                                                 "--filter", "ancestor=" + image_id, timeout=seconds)
                images[image_id] = {"image_id": image_id, "current_release": image_id == current["image_id"],
                                    "container_reference_count": (len(containers.splitlines())
                                                                  if containers is not None else None),
                                    "size": row["Size"], "created_since": row["CreatedSince"]}
                if len(images) >= 12:
                    break
    except (OSError, KeyError, ValueError, RuntimeError):
        images = None
    return {"summary": summary, "images": list(images.values()) if images is not None else None,
            "image_limit": 12}


def inventory(source, tree, image, product, attempt):
    if not all(HEX.fullmatch(value) for value in (source, tree, product)):
        raise ValueError("AUDIT_REVISION_INVALID")
    uid = os.getuid()
    if uid <= 0 or os.geteuid() != uid:
        raise ValueError("AUDIT_NONROOT_REQUIRED")
    home = Path(pwd.getpwuid(uid).pw_dir)
    release = home / ".local/state/porota-rc6/releases" / source / "source"
    for directory in (*release.parents, release):
        if directory.is_symlink():
            raise ValueError("AUDIT_RELEASE_ALIAS")
    for directory in (release, release.parent):
        info = directory.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError("AUDIT_RELEASE_CUSTODY")

    sys.path.insert(0, str(release))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    expected = {"source_sha": source, "source_tree": tree, "image_id": image,
                "deployment_sha": product, "attempt": attempt}
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        if any(current.get(key) != value for key, value in expected.items()):
            raise ValueError("AUDIT_RELEASE_CHANGED")
        if host.boundary() != current.get("daemon_id"):
            raise ValueError("AUDIT_DAEMON_CHANGED")
        containers = {role: host.check_role(current, role) for role in runtime_roles(current)}
        roles = {role: item["State"]["Running"] for role, item in containers.items()}
        if not roles.get("observer") or not roles.get("dashboard"):
            raise ValueError("AUDIT_RUNTIME_NOT_RUNNING")

        deadline = time.monotonic() + 52
        database = ROOT / DB_RELATIVE
        protected = {item.name: allocated(item, deadline) for item in
                     (database, database.with_name(database.name + "-wal"), database.with_name(database.name + "-shm"))}
        data = entries(ROOT / "data", min(deadline, time.monotonic() + 14))
        paper = entries(ROOT / "data/paper_v17", min(deadline, time.monotonic() + 8))
        layers = {name: allocated(identity.store / name, min(deadline, time.monotonic() + 5))
                  for name in ("overlay2", "buildkit", "containerd", "containers", "volumes")}
        local = {"current_release": allocated(release.parent, deadline),
                 "all_releases": allocated(identity.state / "releases", deadline),
                 "release_entries": entries(identity.state / "releases", deadline, pinned=(source,)),
                 "staging": entries(identity.state, deadline, ("stage.",), owned_by=uid),
                 "old_porota_temporaries": entries(Path("/tmp"), deadline, ("porota", "rc6"),
                                                 owned_by=uid, minimum_age_days=7),
                 "general_backups": allocated(Path("/opt/porota-backups"), deadline)}
        docker = docker_inventory(host, current)
        after, _ = read_release_state(identity)
        if any(after.get(key) != value for key, value in expected.items()):
            raise ValueError("AUDIT_RELEASE_CHANGED")
        return {"schema": "porota.rc6.disk-inventory.v1", "state": "OBSERVED", **expected,
                "observed_at": datetime.now(timezone.utc).isoformat(), "paper_release_orders": current["real_orders_sent"],
                "roles_running": roles, "read_only": True, "root_filesystem": filesystem(Path("/")),
                "docker_filesystem": filesystem(identity.store), "data": data, "paper_data": paper,
                "protected_active_database": protected,
                "mounted_data_groups": mount_groups(containers, ROOT), "rootless_layers": layers,
                "local_release_storage": local, "docker": docker}


if __name__ == "__main__":
    try:
        print(json.dumps(inventory(*sys.argv[1:]), sort_keys=True))
    except (OSError, TypeError, ValueError, KeyError, RuntimeError) as error:
        label = str(error)
        reason = label if re.fullmatch(r"[A-Z][A-Z0-9_]{1,80}", label) else type(error).__name__
        print(json.dumps({"state": "NO_VERIFICADO", "reason": reason}))
        raise SystemExit(1)

"""Measure disk usage of the verified Porota deployment and its dedicated Docker."""
from collections import Counter
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import time


ROOT = Path("/opt/porota-trading")
HEX = re.compile(r"[a-f0-9]{40}\Z")
IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")
CID = re.compile(r"[a-f0-9]{64}\Z")
MARKET_TMP = re.compile(r"\.(?:iol-shadow|rc6-evidence)-[a-z0-9_]{8}\.tmp\Z")
MAX_ENGINE_BYTES = 2 * 1024**2


def now():
    return datetime.now(timezone.utc)


def filesystem(path):
    info = path.stat()
    fs = os.statvfs(path)
    unit = fs.f_frsize
    return {"device": info.st_dev, "capacity": fs.f_blocks * unit,
            "used": (fs.f_blocks - fs.f_bfree) * unit,
            "available": fs.f_bavail * unit, "reserved": (fs.f_bfree - fs.f_bavail) * unit,
            "inodes_total": fs.f_files, "inodes_available": fs.f_favail}


def disk_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return {"state": "ABSENT"}
    except OSError:
        return {"state": "UNAVAILABLE"}
    if not stat.S_ISREG(info.st_mode):
        return {"state": "NOT_REGULAR"}
    return {"state": "OBSERVED", "apparent_bytes": info.st_size, "bytes": info.st_blocks * 512}


def tree_usage(path, timeout=4):
    try:
        meta = path.lstat()
        if stat.S_ISLNK(meta.st_mode):
            return {"state": "ALIAS"}
        if stat.S_ISREG(meta.st_mode):
            return {"state": "OBSERVED", "bytes": meta.st_blocks * 512}
        if not stat.S_ISDIR(meta.st_mode):
            return {"state": "NOT_DIRECTORY"}
        result = subprocess.run(("/usr/bin/du", "-s", "-x", "-B1", "--", path),
                                capture_output=True, text=True, timeout=timeout)
        amount = result.stdout.partition("\t")[0]
        if not amount.isascii() or not amount.isdecimal():
            return {"state": "UNAVAILABLE"}
        return {"state": "OBSERVED" if result.returncode == 0 else "LOWER_BOUND",
                "bytes": int(amount), "device": meta.st_dev}
    except FileNotFoundError:
        return {"state": "ABSENT"}
    except PermissionError:
        return {"state": "ACCESS_DENIED"}
    except subprocess.TimeoutExpired:
        return {"state": "TIME_BUDGET"}
    except OSError:
        return {"state": "UNAVAILABLE"}


class DaemonConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=16)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.fspath(self.path))


def native_usage(host, socket_path):
    version = host.docker.call("version", "--format", "{{.Server.APIVersion}}", timeout=7)
    if not re.fullmatch(r"[1-9][0-9]*\.[0-9]+", version):
        raise ValueError("ENGINE_API_VERSION_INVALID")
    connection = DaemonConnection(socket_path)
    try:
        connection.request("GET", f"/v{version}/system/df")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("ENGINE_STORAGE_RECEIPT_UNAVAILABLE")
        payload = response.read(MAX_ENGINE_BYTES + 1)
        if len(payload) > MAX_ENGINE_BYTES:
            raise ValueError("ENGINE_STORAGE_RECEIPT_TOO_LARGE")
        value = json.loads(payload)
        for field in ("Images", "Containers", "Volumes", "BuildCache"):
            if value.get(field) is None:
                value[field] = []
            if not isinstance(value[field], list) or len(value[field]) > 256:
                raise ValueError("ENGINE_STORAGE_INVENTORY_UNVERIFIED")
        return value
    finally:
        connection.close()


def count_bytes(rows, field):
    values = [row.get(field) for row in rows]
    return {"bytes": sum(x for x in values if type(x) is int and x >= 0),
            "unmeasured": sum(type(x) is not int or x < 0 for x in values)}


def available_images(identity):
    """Recognize archived Porota image IDs without publishing manifest contents."""
    known = set()
    base = identity.state / "releases"
    if base.is_symlink():
        return known
    for path in base.iterdir():
        try:
            if not HEX.fullmatch(path.name) or path.is_symlink():
                continue
            manifest = path / "release.json"
            meta = manifest.lstat()
            if (meta.st_uid != identity.uid or not stat.S_ISREG(meta.st_mode)
                    or meta.st_size > 32768 or meta.st_nlink != 1):
                continue
            result = json.loads(manifest.read_bytes())
            if (result.get("schema") == "porota.release.v1" and result.get("source_sha") == path.name
                    and IMAGE.fullmatch(str(result.get("image_id")))):
                known.add(result["image_id"])
        except (OSError, ValueError, AttributeError):
            continue
    return known


def summarize_engine(raw, current, identity, independent_ids):
    current_ids = set(current["roles"].values())
    engine_ids = {row.get("Id") for row in raw["Containers"]}
    references = Counter(row.get("ImageID") for row in raw["Containers"])
    complete = (engine_ids == independent_ids and len(engine_ids) == len(raw["Containers"])
                and all(CID.fullmatch(str(x)) for x in engine_ids)
                and all(IMAGE.fullmatch(str(x)) for x in references)
                and current_ids.issubset(engine_ids))
    manifest_images = available_images(identity)
    protected = {current["image_id"]}
    pending = current.get("cleanup_pending") or {}
    if pending.get("image_id"):
        protected.add(pending["image_id"])
    images = []
    for item in raw["Images"]:
        image = item.get("Id")
        if not IMAGE.fullmatch(str(image)):
            complete = False
            continue
        owner = image in manifest_images or image in protected or (item.get("Labels") or {}).get("io.porota.project") == "rc6"
        size, shared = item.get("Size"), item.get("SharedSize")
        unique = size - shared if type(size) is int and type(shared) is int and 0 <= shared <= size else None
        images.append({"ownership": "POROTA" if owner else "UNVERIFIED",
                       "image_id": image if owner else None, "links": references[image],
                       "protected": image in protected, "size": size, "shared": shared, "unique": unique})
    cache = raw["BuildCache"]
    unused_cache = [row for row in cache if row.get("InUse") is False and row.get("Shared") is False]
    sizes = {row.get("Id"): row for row in raw["Containers"]}
    role_bytes = {}
    for role, cid in current["roles"].items():
        size = sizes.get(cid, {}).get("SizeRw")
        role_bytes[role] = size if type(size) is int and size >= 0 else None
    volumes = raw["Volumes"]
    return {"layers_bytes": raw.get("LayersSize"), "image_count": len(raw["Images"]),
            "images": images, "references_complete": complete,
            "container_count": len(engine_ids), "unidentified_containers": len(engine_ids - current_ids),
            "container_writable_bytes": role_bytes, "all_container_writable": count_bytes(raw["Containers"], "SizeRw"),
            "volumes": {"count": len(volumes),
                        "measured": count_bytes([x.get("UsageData") or {} for x in volumes], "Size")},
            "build_cache": {"entries": len(cache), "bytes": count_bytes(cache, "Size"),
                            "inactive_unshared": count_bytes(unused_cache, "Size"),
                            "inactive_unshared_entries": len(unused_cache)}}


def log_usage(item, store):
    current = Path(item.get("LogPath", ""))
    cfg = (item.get("HostConfig") or {}).get("LogConfig") or {}
    result = {"driver": cfg.get("Type"), "max_size": (cfg.get("Config") or {}).get("max-size"),
              "max_files": (cfg.get("Config") or {}).get("max-file")}
    if not current.is_absolute() or not current.is_relative_to(store / "containers"):
        return {**result, "state": "PATH_UNVERIFIED"}
    if any(part.is_symlink() for part in (current, *current.parents)):
        return {**result, "state": "ALIAS"}
    try:
        members = [child for child in current.parent.iterdir() if
                   child == current or re.fullmatch(re.escape(current.name) + r"\.[0-9]+(?:\.gz)?", child.name)]
        classified = [disk_file(path) for path in members]
        return {**result, "state": "OBSERVED", "files": len(members),
                "bytes": sum(x.get("bytes", 0) for x in classified),
                "unverified": sum(x["state"] != "OBSERVED" for x in classified)}
    except OSError:
        return {**result, "state": "UNAVAILABLE"}


def temporary_usage(path):
    try:
        files = [x for x in path.iterdir() if MARKET_TMP.fullmatch(x.name)]
        measured = [disk_file(x) for x in files]
    except OSError:
        return {"state": "UNAVAILABLE"}
    return {"state": "OBSERVED", "files": len(files), "bytes": sum(x.get("bytes", 0) for x in measured),
            "unverified": sum(x["state"] != "OBSERVED" for x in measured)}


def deleted_open(identity, device):
    """Account only for observable open unlinked regular files of the Porota UID."""
    bytes_by_scope = Counter()
    seen = set()
    inspected = inaccessible = 0
    deadline = time.monotonic() + 3
    for entry in Path("/proc").iterdir():
        if time.monotonic() > deadline:
            return {"state": "TIME_BUDGET", "bytes": dict(bytes_by_scope),
                    "processes": inspected, "inaccessible": inaccessible, "files": len(seen)}
        if not entry.name.isdecimal():
            continue
        try:
            if entry.stat().st_uid != identity.uid:
                continue
            inspected += 1
            for fd in (entry / "fd").iterdir():
                try:
                    name = os.readlink(fd)
                    if not name.endswith(" (deleted)"):
                        continue
                    location = Path(name.removesuffix(" (deleted)"))
                    meta = fd.stat()
                    inode = (meta.st_dev, meta.st_ino)
                    if (meta.st_nlink or meta.st_dev != device or not stat.S_ISREG(meta.st_mode)
                            or inode in seen):
                        continue
                    seen.add(inode)
                    scope = ("POROTA_DOCKER" if location.is_relative_to(identity.store)
                             else "POROTA_DATA" if location.is_relative_to(ROOT / "data")
                             else "OTHER_WITH_SAME_UID")
                    bytes_by_scope[scope] += meta.st_blocks * 512
                except (FileNotFoundError, ProcessLookupError):
                    continue
        except PermissionError:
            inaccessible += 1
        except (FileNotFoundError, ProcessLookupError):
            continue
    return {"state": "PARTIAL" if inaccessible else "OBSERVED", "bytes": dict(bytes_by_scope),
            "processes": inspected, "inaccessible": inaccessible, "files": len(seen)}


def sample(source, tree, image, product, attempt):
    uid = os.getuid()
    if (uid == 0 or uid != os.geteuid() or not all(HEX.fullmatch(x) for x in (source, tree, product))
            or not IMAGE.fullmatch(image) or not re.fullmatch(r"[0-9]+-[0-9]+", attempt)):
        raise ValueError("AUDIT_COORDINATES_INVALID")
    installed = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/porota-rc6/releases" / source / "source"
    if any(x.is_symlink() for x in (installed, *installed.parents)):
        raise ValueError("AUDIT_SOURCE_ALIAS")
    for path in (installed, installed.parent):
        info = path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError("AUDIT_SOURCE_CUSTODY")
    sys.path.insert(0, str(installed))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, database_snapshot, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    pinned = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    os.nice(7)
    with scheduler_lock(identity):
        current, _ = read_release_state(identity)
        if any(current.get(k) != v for k, v in pinned.items()) or host.boundary() != current["daemon_id"]:
            raise ValueError("AUDIT_ACTIVE_RELEASE_CHANGED")
        roles = {role: host.check_role(current, role) for role in runtime_roles(current)}
        if not all(item["State"]["Running"] for item in roles.values()):
            raise ValueError("AUDIT_RUNTIME_UNVERIFIED")
        database = database_snapshot(ROOT / DB_RELATIVE)
        if database != current["database"]:
            raise ValueError("AUDIT_DATABASE_CHANGED")
        start = now()
        started = time.monotonic()
        before = filesystem(Path("/"))
        daemon_df = host.docker.call("system", "df", "--format", "{{json .}}", timeout=16)
        categories = [json.loads(line) for line in daemon_df.splitlines()]
        fields = ("Type", "TotalCount", "Active", "Size", "Reclaimable")
        categories = [{k: row[k] for k in fields} for row in categories]
        reference_ids = set(host.docker.call("container", "ls", "-aq", "--no-trunc", timeout=7).splitlines())
        try:
            native = summarize_engine(native_usage(host, identity.socket), current, identity, reference_ids)
        except (OSError, ValueError, RuntimeError, AttributeError, KeyError) as exc:
            native = {"state": "NO_VERIFICADO", "reason": type(exc).__name__}
        role_logs = {role: log_usage(item, identity.store) for role, item in roles.items()}
        layers = {name: tree_usage(identity.store / name, timeout=4) for name in
                  ("overlay2", "containers", "containerd", "buildkit", "image", "volumes")}
        shared = {label: tree_usage(path, timeout=5) for label, path in (
            ("rootful_docker", Path("/var/lib/docker")),
            ("system_containerd", Path("/var/lib/containerd")),
            ("system_journals", Path("/var/log/journal")))}
        data = ROOT / "data"
        porota = {label: tree_usage(path) for label, path in (
            ("market", data / "market"), ("paper", data / "paper_v17"),
            ("history_db", data / "market_history.db"), ("paper_db", ROOT / DB_RELATIVE),
            ("paper_wal", Path(str(ROOT / DB_RELATIVE) + "-wal")),
            ("runtime_artifacts", data / "paper_v17/artifacts"),
            ("private_releases", identity.state / "releases"),
            ("market_temporary_archive", identity.state / ("market-temporaries-" + attempt)))}
        held = deleted_open(identity, before["device"])
        temps = temporary_usage(data / "market")
        time.sleep(max(0, 20 - (time.monotonic() - started)))
        after, final = filesystem(Path("/")), now()
        last, _ = read_release_state(identity)
        final_roles = {role: host.check_role(last, role)["State"] for role in roles}
        if (any(last.get(k) != v for k, v in pinned.items()) or not all(x["Running"] for x in final_roles.values())
                or database_snapshot(ROOT / DB_RELATIVE) != database):
            raise ValueError("AUDIT_FINAL_RUNTIME_UNVERIFIED")
        return {**pinned, "schema": "porota.rc6.docker-custody.v1", "state": "OBSERVED", "read_only": True,
                "paper_release_orders": 0, "operating_mode": current["operating_mode"],
                "execution_mode": current["execution_mode"], "real_order_routes": "BLOCKED",
                "started_at": start.isoformat(), "observed_at": final.isoformat(),
                "before": before, "after": after, "private_filesystem": filesystem(identity.store),
                "roles": {role: "RUNNING" for role in roles}, "docker_categories": categories,
                "engine": native, "logs": role_logs, "private_storage": layers,
                "shared_read_only_sizes": shared, "app_storage": porota, "market_temporaries": temps,
                "deleted_open": held}


if __name__ == "__main__":
    try:
        receipt = sample(*sys.argv[1:])
        print(json.dumps(receipt, sort_keys=True))
    except (OSError, TypeError, ValueError, RuntimeError, KeyError) as error:
        reason = str(error)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", reason):
            reason = type(error).__name__
        print(json.dumps({"state": "NO_VERIFICADO", "reason": reason}))
        raise SystemExit(1)

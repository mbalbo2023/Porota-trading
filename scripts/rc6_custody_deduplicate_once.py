"""Remove only the redundant source snapshot of each attested RC6 custody pair."""

from contextlib import ExitStack
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time


RUNS = {
    "history_44917242971": 942837760,
    "observer_44918906718": 2814484480,
    "history_44981207707": 942837760,
}
ROOT = Path("/opt/porota-trading")
SCHEMA = "rc6.custody-deduplicate-once.v1"
RETAIN = "restore-check.sqlite"
REMOVE = "snapshot.sqlite"
DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
SHA = re.compile(r"[a-f0-9]{40}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def private_dir(info):
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o700, "CUSTODY_DIRECTORY_UNVERIFIED")
    return info.st_dev, info.st_ino


def private_file(info, size):
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid() and
            stat.S_IMODE(info.st_mode) == 0o600 and info.st_size == size, "CUSTODY_FILE_UNVERIFIED")
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def name_stat(directory, name):
    return os.stat(name, dir_fd=directory, follow_symlinks=False)


def file_digest(directory, name, size, expected, deadline):
    with os.fdopen(os.open(name, FILE, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        initial = private_file(info, size)
        digest = sha256()
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            require(time.monotonic() < deadline, "CUSTODY_DIGEST_TIME_BUDGET")
            digest.update(block)
        require(digest.hexdigest() == expected, "CUSTODY_DIGEST_MISMATCH")
        require(private_file(os.fstat(stream.fileno()), size) == initial
                == private_file(name_stat(directory, name), size), "CUSTODY_FILE_CHANGED")
    return initial, info.st_blocks * 512


def custody_manifest(directory, role, run_id, size):
    with os.fdopen(os.open("manifest.json", FILE, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        require(0 < info.st_size <= 16384, "CUSTODY_MANIFEST_SIZE")
        initial = private_file(info, info.st_size)
        manifest = json.loads(stream.read(16385))
        require(private_file(name_stat(directory, "manifest.json"), info.st_size) == initial,
                "CUSTODY_MANIFEST_CHANGED")
    require(isinstance(manifest, dict), "CUSTODY_MANIFEST_INVALID")
    expected = manifest.get("restore_sha256")
    require(manifest.get("schema") == "rc6.observer-online-custody-once.v1"
            and manifest.get("state") == "PRIVATE_SNAPSHOT_RESTORE_OK"
            and manifest.get("run_id") == run_id and manifest.get("database_role", "OBSERVER") == role
            and manifest.get("restore_quick_check") == "ok" and manifest.get("source_sql_writes") == 0
            and type(manifest.get("snapshot_bytes")) is int and manifest["snapshot_bytes"] == size
            and type(manifest.get("restore_bytes")) is int and manifest["restore_bytes"] == size
            and isinstance(expected, str) and DIGEST.fullmatch(expected)
            and manifest.get("snapshot_sha256") == expected, "CUSTODY_MANIFEST_UNVERIFIED")
    return expected


def confirm_files(parent_fd, name, directory, identity, size, retained, duplicate):
    require(private_dir(name_stat(parent_fd, name)) == identity, "CUSTODY_DIRECTORY_CHANGED")
    require(private_file(name_stat(directory, RETAIN), size) == retained, "CUSTODY_RETAINED_FILE_CHANGED")
    if duplicate:
        require(private_file(name_stat(directory, REMOVE), size) == duplicate, "CUSTODY_DUPLICATE_CHANGED")
    else:
        try:
            name_stat(directory, REMOVE)
        except FileNotFoundError:
            return
        raise ValueError("CUSTODY_DUPLICATE_REAPPEARED")


def deduplicate(custody, runs, release_check, result):
    deadline = time.monotonic() + 560
    require(not any(path.is_symlink() for path in (custody, *custody.parents)), "CUSTODY_PATH_ALIAS")
    with ExitStack() as stack:
        parent_fd = os.open(custody, DIR)
        stack.callback(os.close, parent_fd)
        parent_device, _ = private_dir(os.fstat(parent_fd))
        lock = os.open("custody.lock", FILE, dir_fd=parent_fd)
        stack.callback(os.close, lock)
        lock_info = private_file(os.fstat(lock), 0)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(private_file(name_stat(parent_fd, "custody.lock"), 0) == lock_info, "CUSTODY_LOCK_CHANGED")

        before = os.fstatvfs(parent_fd)
        result["free_before_bytes"] = before.f_bavail * before.f_frsize
        plans = []
        for name, size in runs.items():
            role, run_id = name.split("_", 1)
            directory = os.open(name, DIR, dir_fd=parent_fd)
            stack.callback(os.close, directory)
            identity = private_dir(os.fstat(directory))
            require(identity[0] == parent_device, "CUSTODY_FILESYSTEM_CHANGED")
            expected = custody_manifest(directory, role.upper(), run_id, size)
            retained, _ = file_digest(directory, RETAIN, size, expected, deadline)
            try:
                name_stat(directory, REMOVE)
            except FileNotFoundError:
                duplicate, allocated = None, 0
            else:
                duplicate, allocated = file_digest(directory, REMOVE, size, expected, deadline)
                require(retained[:2] != duplicate[:2], "CUSTODY_FILES_ALIAS")
            plans.append((name, directory, identity, size, retained, duplicate, allocated))
            result["checks"][run_id] = {"role": role.upper(), "bytes_verified": size,
                                        "historical_restore_attested": True,
                                        "retained_sha256_verified": True,
                                        "duplicate": "IDENTICAL" if duplicate else "ALREADY_ABSENT"}

        # All custody pairs have been checked before the first unlink.
        release_check()
        for name, directory, identity, size, retained, duplicate, _ in plans:
            confirm_files(parent_fd, name, directory, identity, size, retained, duplicate)
        for name, directory, identity, size, retained, duplicate, allocated in plans:
            if duplicate:
                confirm_files(parent_fd, name, directory, identity, size, retained, duplicate)
                os.unlink(REMOVE, dir_fd=directory)
                result["removed"][name.split("_", 1)[1]] = allocated
                os.fsync(directory)
            confirm_files(parent_fd, name, directory, identity, size, retained, None)
        release_check()
        after = os.fstatvfs(parent_fd)
        result["free_after_bytes"] = after.f_bavail * after.f_frsize
        result["reclaimed_allocated_bytes"] = sum(result["removed"].values())


def run(source, tree, image, product, attempt, result):
    uid = os.getuid()
    require(uid == os.geteuid() == 1000 and all(SHA.fullmatch(x) for x in (source, tree, product))
            and re.fullmatch(r"sha256:[a-f0-9]{64}", image) and re.fullmatch(r"[0-9]+-[0-9]+", attempt),
            "CUSTODY_RUNTIME_PARAMETERS_INVALID")
    account = pwd.getpwuid(uid)
    require(account.pw_name == "porotaadmin", "CUSTODY_ACCOUNT_UNVERIFIED")
    home = Path(account.pw_dir)
    installed = home / ".local/state/porota-rc6/releases" / source / "source"
    require(not any(path.is_symlink() for path in (installed, *installed.parents))
            and installed.is_dir() and installed.stat().st_uid == uid and not installed.stat().st_mode & 0o022,
            "CUSTODY_INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0, str(installed))
    from scripts.porota_rootless_host import DB_RELATIVE, Host, Identity, database_snapshot, read_release_state, runtime_roles
    from scripts.porota_rootless_jobs import scheduler_lock

    identity = Identity.current()
    host = Host(ROOT, identity)
    pin = dict(source_sha=source, source_tree=tree, image_id=image, deployment_sha=product, attempt=attempt)
    result.update(pin)

    def release_check():
        current, _ = read_release_state(identity)
        require(all(current.get(key) == value for key, value in pin.items())
                and host.boundary() == current["daemon_id"] and current["market_provider"] == "IOL_REST"
                and current.get("database") == database_snapshot(ROOT / DB_RELATIVE)
                and type(current["real_orders_sent"]) is int and current["real_orders_sent"] == 0
                and all(host.check_role(current, role)["State"]["Running"] for role in runtime_roles(current)),
                "CUSTODY_RUNTIME_CHANGED")
        result["real_orders_sent"] = current["real_orders_sent"]

    os.nice(10)
    with scheduler_lock(identity):
        release_check()
        deduplicate(home / ".local/share/rc6-observer-custody", RUNS, release_check, result)
    result["state"] = "VALIDADO_RUNTIME"


if __name__ == "__main__":
    observation = {"schema": SCHEMA, "state": "BLOQUEADO", "checks": {}, "removed": {}}
    try:
        run(*sys.argv[1:], observation)
    except Exception as error:
        reason = str(error)
        observation["reason"] = reason if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", reason) else type(error).__name__
    observation["observed_at_utc"] = datetime.now(timezone.utc).isoformat()
    print(json.dumps(observation, sort_keys=True))
    raise SystemExit(0 if observation["state"] == "VALIDADO_RUNTIME" else 1)

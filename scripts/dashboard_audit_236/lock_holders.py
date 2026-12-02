"""Observe the rootless Deploy V2 flock from the host PID namespace. Reads only."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time


SCHEMA = "porota.rc6.deploy-lock-observation.v1"
SAMPLES, INTERVAL = 11, 5
DIRECTORY = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
COMM = {"bash", "sh", "dash", "flock", "python", "python3", "docker", "dockerd", "systemd", "runc", "containerd"}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def state_directory():
    uid = os.getuid()
    if not uid or uid != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    home = Path(pwd.getpwuid(uid).pw_dir)
    if not home.is_absolute() or ".." in home.parts:
        raise ValueError("STATE_CUSTODY_UNVERIFIED")
    with ExitStack() as opened:
        fd = os.open("/", DIRECTORY)
        opened.callback(os.close, fd)
        for index, component in enumerate((*home.parts[1:], ".local", "state", "porota-rc6"), 1):
            fd = os.open(component, DIRECTORY, dir_fd=fd)
            opened.callback(os.close, fd)
            meta = os.fstat(fd)
            if index >= len(home.parts) - 1 and (meta.st_uid != uid or meta.st_mode & 0o022):
                raise ValueError("STATE_CUSTODY_UNVERIFIED")
        yield fd


def lock_identity():
    with state_directory() as directory:
        meta = os.stat("deploy.lock", dir_fd=directory, follow_symlinks=False)
    if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or
            meta.st_nlink != 1 or meta.st_mode & 0o077):
        raise ValueError("LOCK_CUSTODY_UNVERIFIED")
    return os.major(meta.st_dev), os.minor(meta.st_dev), meta.st_ino


def bounded(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("OBSERVATION_LIMIT")
    return data


def installed_marker():
    try:
        with state_directory() as directory, os.fdopen(os.open("current.json", READ, dir_fd=directory), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or
                    meta.st_nlink != 1 or meta.st_mode & 0o077):
                raise ValueError("MARKER_CUSTODY")
            obj = json.loads(bounded(stream, 131072))
        if (isinstance(obj, dict) and obj.get("schema") == "porota.rootless.deploy.v1" and
                obj.get("state") == "VALIDADO_RUNTIME" and
                all(re.fullmatch(r"[0-9a-f]{40}", str(obj.get(k))) for k in ("source_sha", "source_tree"))):
            return {"state": "RECORDED", "source_sha": obj["source_sha"], "source_tree": obj["source_tree"]}
    except (KeyError, OSError, ValueError):
        pass
    return {"state": "NO_VERIFICADO"}


def parse_locks(table, identity):
    # Same major/minor/inode test as host_lock_holders in 398cff9. Waiters are not owners.
    holders, waiters = [], 0
    for line in table.splitlines():
        fields = line.split()
        if not fields:
            continue
        blocked = fields[1:2] == ["->"]
        if blocked:
            fields = [fields[0], *fields[2:]]
        if len(fields) != 8:
            raise ValueError("LOCK_TABLE_FORMAT_UNVERIFIED")
        device = re.fullmatch(r"([0-9a-fA-F]+):([0-9a-fA-F]+):([0-9]+)", fields[5])
        if not device:
            raise ValueError("LOCK_TABLE_FORMAT_UNVERIFIED")
        major, minor, inode = device.groups()
        if (int(major, 16), int(minor, 16), int(inode)) != identity or fields[1] in {"POSIX", "OFDLCK", "LEASE"}:
            continue
        mode, owner = fields[3:5]
        if fields[1:3] != ["FLOCK", "ADVISORY"] or mode not in ("READ", "WRITE") or not re.fullmatch(r"-?[0-9]+", owner):
            raise ValueError("TARGET_LOCK_FORMAT_UNVERIFIED")
        if blocked:
            waiters += 1
        else:
            # Multiple file descriptions held by the same PID are separate kernel locks.
            holders.append(("SH" if mode == "READ" else "EX", int(owner)))
        if len(holders) > 32:
            raise ValueError("OBSERVATION_LIMIT")
    return sorted(holders), waiters


def table_snapshot(identity):
    with open("/proc/locks", "rb") as stream:
        return parse_locks(bounded(stream, 1024 * 1024).decode("ascii"), identity)


def porota_unit(cgroups):
    units = set()
    for entry in cgroups.splitlines():
        hierarchy, controllers, location = entry.split(":", 2)
        if (hierarchy, controllers) == ("0", "") or "name=systemd" in controllers.split(","):
            units.update(part for part in location.split("/")
                         if re.fullmatch(r"porota-[a-z0-9-]{1,95}\.service", part))
    return next(iter(units)) if len(units) == 1 else None


def owner_details(mode, pid):
    row = {"mode": mode, "pid": pid if pid > 0 else None, "comm": None, "unit": None}
    if pid <= 0:
        return row
    try:
        with ExitStack() as opened:
            fd = os.open(f"/proc/{pid}", DIRECTORY)
            opened.callback(os.close, fd)
            def read(name, size):
                with os.fdopen(os.open(name, READ, dir_fd=fd), "rb") as stream:
                    return bounded(stream, size).decode("utf-8")
            comm = read("comm", 64).strip()
            row["comm"] = comm if comm in COMM or re.fullmatch(r"python3\.\d{1,2}", comm) else "OTHER"
            row["unit"] = porota_unit(read("cgroup", 8192))
    except (OSError, UnicodeError, ValueError):
        pass
    return row


def sample():
    output = {"at": timestamp(), "state": "NO_VERIFICADO", "holder_count": None, "holders": None,
              "shared": None, "exclusive": None, "waiting_requests": None}
    try:
        identity = lock_identity()
        output["device_inode"] = dict(zip(("major", "minor", "inode"), identity))
        holders, waiting = table_snapshot(identity)
        rows = [owner_details(mode, pid) for mode, pid in holders]
        if table_snapshot(identity) != (holders, waiting) or lock_identity() != identity:
            raise ValueError("LOCK_CHANGED_DURING_SAMPLE")
        output.update(state="OBSERVED", holders=rows, holder_count=len(rows), waiting_requests=waiting,
                      shared=sum(mode == "SH" for mode, _ in holders), exclusive=sum(mode == "EX" for mode, _ in holders))
    except (KeyError, OSError, ValueError) as exc:
        safe = {"ROOTLESS_IDENTITY_UNVERIFIED", "STATE_CUSTODY_UNVERIFIED", "LOCK_CUSTODY_UNVERIFIED",
                "LOCK_TABLE_FORMAT_UNVERIFIED", "TARGET_LOCK_FORMAT_UNVERIFIED", "OBSERVATION_LIMIT",
                "LOCK_CHANGED_DURING_SAMPLE"}
        output["reason"] = str(exc) if str(exc) in safe else "LOCK_OBSERVATION_UNAVAILABLE"
    return output


def observe():
    start = time.monotonic()
    receipt = {"schema": SCHEMA, "scope": "READ_ONLY", "count_basis": "HELD_FLOCK_RECORDS",
               "started_at": timestamp(), "interval_seconds": INTERVAL,
               "requested_samples": SAMPLES, "marker_before": installed_marker(), "samples": []}
    for number in range(SAMPLES):
        time.sleep(max(0, start + number * INTERVAL - time.monotonic()))
        receipt["samples"].append(sample())
    observed = sum(item["state"] == "OBSERVED" for item in receipt["samples"])
    receipt.update(state="OBSERVED" if observed == SAMPLES else "PARTIAL" if observed else "NO_VERIFICADO",
                   verified_samples=observed, marker_after=installed_marker(), completed_at=timestamp())
    return receipt


def runner(output):
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    result = {"schema": SCHEMA, "scope": "READ_ONLY", "state": "NO_VERIFICADO", "reason": "TRANSPORT_OR_RECEIPT_UNVERIFIED"}
    try:
        with connection(os.environ) as (ssh, _, _target):
            proc = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-", "--remote"],
                           data=Path(__file__).read_bytes(), timeout=80)
        document = decode_receipt(proc.stdout)
        if proc.returncode == 0 and document.get("schema") == SCHEMA and len(document.get("samples", ())) == SAMPLES:
            result = document
    except (OSError, TypeError, ValueError):
        pass
    output.write_text(json.dumps(result, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    return 0 if result["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--remote"]:
        print(json.dumps(observe(), separators=(",", ":"), allow_nan=False))
    elif len(sys.argv) == 3 and sys.argv[1] == "--output":
        sys.exit(runner(Path(sys.argv[2])))
    else:
        raise SystemExit("usage: lock_holders.py --output RECEIPT")

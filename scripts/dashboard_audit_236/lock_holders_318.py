"""Observe the rootless Deploy V2 flock from the host PID namespace. Reads only."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import errno
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import time


SCHEMA = "porota.rc6.deploy-lock-observation.v1"
SAMPLES, INTERVAL = 11, 5
DIRECTORY = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
COMM = {"bash", "sh", "dash", "flock", "python", "python3", "docker", "dockerd", "systemd", "runc", "containerd"}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class ObservationError(ValueError):
    def __init__(self, stage, reason):
        super().__init__(reason)
        self.stage = stage
        self.reason = reason


@contextmanager
def stage(name):
    try:
        yield
    except ObservationError:
        raise
    except OSError as exc:
        code = errno.errorcode.get(exc.errno, "OS_ERROR")
        raise ObservationError(name, code) from None
    except KeyError:
        raise ObservationError(name, "ENTRY_NOT_FOUND") from None
    except ValueError as exc:
        public = {"LOCK_TABLE_FORMAT_UNVERIFIED", "TARGET_LOCK_FORMAT_UNVERIFIED", "OBSERVATION_LIMIT",
                  "LOCK_CHANGED_DURING_SAMPLE"}
        raise ObservationError(name, str(exc) if str(exc) in public else "INVALID_DATA") from None


@contextmanager
def state_directory():
    with stage("ACCOUNT_IDENTITY"):
        uid = os.getuid()
        account = pwd.getpwuid(uid)
        if not uid or uid != os.geteuid() or os.getgid() != os.getegid() or account.pw_uid != uid:
            raise ObservationError("ACCOUNT_IDENTITY", "NONROOT_SSH_IDENTITY_REQUIRED")
        if account.pw_name.startswith("boca"):
            raise ObservationError("ACCOUNT_IDENTITY", "FOREIGN_ACCOUNT_FORBIDDEN")
        home = Path(account.pw_dir)
        if not home.is_absolute() or ".." in home.parts:
            raise ObservationError("ACCOUNT_HOME", "INVALID_ACCOUNT_HOME")
    with ExitStack() as opened:
        with stage("ROOT_DIRECTORY_OPEN"):
            fd = os.open("/", DIRECTORY)
            opened.callback(os.close, fd)
        # Deploy V2 private_dir checks the final state directory; no_alias checks
        # every ancestor for symlinks without imposing private_dir's mode on it.
        components = [(part, "ACCOUNT_HOME_TRAVERSAL") for part in home.parts[1:]]
        components.extend(((".local", "LOCAL_DIRECTORY_OPEN"), ("state", "STATE_PARENT_OPEN"),
                           ("porota-rc6", "PRIVATE_STATE_OPEN")))
        for component, operation in components:
            with stage(operation):
                fd = os.open(component, DIRECTORY, dir_fd=fd)
                opened.callback(os.close, fd)
        with stage("PRIVATE_STATE_METADATA"):
            meta = os.fstat(fd)
            if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != uid:
                raise ObservationError("PRIVATE_STATE_METADATA", "DIRECTORY_TYPE_OR_OWNER_UNVERIFIED")
            if meta.st_mode & 0o077:
                raise ObservationError("PRIVATE_STATE_METADATA", "DIRECTORY_NOT_PRIVATE")
        yield fd


def private_file_metadata(meta, operation):
    if not stat.S_ISREG(meta.st_mode):
        raise ObservationError(operation, "NOT_A_REGULAR_FILE")
    if meta.st_uid != os.getuid():
        raise ObservationError(operation, "FOREIGN_FILE_OWNER")
    if meta.st_nlink != 1:
        raise ObservationError(operation, "MULTIPLE_OR_MISSING_LINKS")
    if meta.st_mode & 0o077:
        raise ObservationError(operation, "FILE_NOT_PRIVATE")


def lock_identity():
    with state_directory() as directory, ExitStack() as opened:
        # Open without acquiring a lock; pin the descriptor while checking its name.
        with stage("DEPLOY_LOCK_OPEN"):
            descriptor = os.open("deploy.lock", READ, dir_fd=directory)
            opened.callback(os.close, descriptor)
        with stage("DEPLOY_LOCK_DESCRIPTOR"):
            meta = os.fstat(descriptor)
            private_file_metadata(meta, "DEPLOY_LOCK_DESCRIPTOR")
        with stage("DEPLOY_LOCK_NAME"):
            named = os.stat("deploy.lock", dir_fd=directory, follow_symlinks=False)
            private_file_metadata(named, "DEPLOY_LOCK_NAME")
            if (meta.st_dev, meta.st_ino) != (named.st_dev, named.st_ino):
                raise ObservationError("DEPLOY_LOCK_NAME", "DESCRIPTOR_NAME_MISMATCH")
        return os.major(meta.st_dev), os.minor(meta.st_dev), meta.st_ino


def bounded(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("OBSERVATION_LIMIT")
    return data


def installed_marker():
    try:
        with state_directory() as directory, stage("RELEASE_MARKER_READ"):
            with os.fdopen(os.open("current.json", READ, dir_fd=directory), "rb") as stream:
                private_file_metadata(os.fstat(stream.fileno()), "RELEASE_MARKER_METADATA")
                obj = json.loads(bounded(stream, 131072))
        if (isinstance(obj, dict) and obj.get("schema") == "porota.rootless.deploy.v1" and
                obj.get("state") == "VALIDADO_RUNTIME" and
                all(re.fullmatch(r"[0-9a-f]{40}", str(obj.get(k))) for k in ("source_sha", "source_tree"))):
            return {"state": "RECORDED", "source_sha": obj["source_sha"], "source_tree": obj["source_tree"],
                    "real_orders_sent_recorded": obj.get("real_orders_sent") if obj.get("real_orders_sent") == 0 else None}
    except ObservationError as exc:
        return {"state": "NO_VERIFICADO", "stage": exc.stage, "reason": exc.reason}
    return {"state": "NO_VERIFICADO", "stage": "RELEASE_MARKER_FIELDS", "reason": "MARKER_NOT_VALIDATED"}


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
            # /proc/<pid>/stat starts with PID and parenthesized comm; tail starts field 3.
            fields = read("stat", 8192).rsplit(")", 1)[1].split()
            row["process_state"] = fields[0] if fields[0] in {"R","S","D","Z","T","t","I","X"} else None
            row["age_seconds"] = round(max(0, time.clock_gettime(time.CLOCK_BOOTTIME) -
                                               int(fields[19]) / os.sysconf("SC_CLK_TCK")), 2)
    except (OSError, UnicodeError, ValueError, IndexError):
        pass
    return row


def sample():
    output = {"at": timestamp(), "state": "NO_VERIFICADO", "holder_count": None, "holders": None,
              "shared": None, "exclusive": None, "waiting_requests": None}
    try:
        with stage("LOCK_IDENTITY_BEFORE"):
            identity = lock_identity()
        output["device_inode"] = dict(zip(("major", "minor", "inode"), identity))
        with stage("KERNEL_LOCK_TABLE_BEFORE"):
            holders, waiting = table_snapshot(identity)
        rows = [owner_details(mode, pid) for mode, pid in holders]
        with stage("KERNEL_LOCK_TABLE_AFTER"):
            if table_snapshot(identity) != (holders, waiting):
                raise ValueError("LOCK_CHANGED_DURING_SAMPLE")
        with stage("LOCK_IDENTITY_AFTER"):
            if lock_identity() != identity:
                raise ValueError("LOCK_CHANGED_DURING_SAMPLE")
        output.update(state="OBSERVED", holders=rows, holder_count=len(rows), waiting_requests=waiting,
                      shared=sum(mode == "SH" for mode, _ in holders), exclusive=sum(mode == "EX" for mode, _ in holders))
    except ObservationError as exc:
        output.update(stage=exc.stage, reason=exc.reason)
    return output



def holder_units(samples):
    units = sorted({row["unit"] for s in samples for row in (s.get("holders") or [])
                    if row.get("unit")})[:8]
    result = {}
    for unit in units:
        try:
            proc = subprocess.run(["/usr/bin/systemctl","show","--no-pager",unit,
                                   "-p","ActiveState","-p","SubState","-p","MainPID","-p","TriggeredBy"],
                                  capture_output=True, text=True, timeout=2, check=False)
            data = {}
            for entry in proc.stdout.splitlines():
                key, sep, value = entry.partition("=")
                if not sep:
                    continue
                if key in {"ActiveState","SubState"} and re.fullmatch(r"[a-z-]{1,40}",value):
                    data[key] = value
                if key == "MainPID" and value.isdecimal():
                    data[key] = int(value)
                if key == "TriggeredBy":
                    data[key] = [v for v in value.split() if re.fullmatch(r"porota-[a-z0-9-]{1,95}\.timer",v)]
            result[unit] = data if proc.returncode == 0 else {"state":"NO_VERIFICADO"}
        except (OSError, subprocess.SubprocessError):
            result[unit] = {"state":"NO_VERIFICADO"}
    return result


def continuity_snapshot():
    # Target only baseline #317, never import source selected from an unknown marker.
    report = {"state":"NO_VERIFICADO", "pause":None, "deferred":None}
    try:
        with state_directory() as directory:
            with os.fdopen(os.open("current.json", READ, dir_fd=directory), "rb") as stream:
                private_file_metadata(os.fstat(stream.fileno()), "RELEASE_MARKER_METADATA")
                current = json.loads(bounded(stream, 131072))
        if (current.get("state"),current.get("source_sha"),current.get("source_tree")) != (
                "VALIDADO_RUNTIME","a4a4c23706f306fa7850bd9105ff0913f4e552bd","93404f89ce82dc656edc63f6ce150eae21aa9089"):
            return report
        home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        source = home / ".local/state/porota-rc6/releases" / current["source_sha"] / "source"
        for part in (source,source.parent,source.parent.parent):
            metadata=part.lstat()
            if part.is_symlink() or not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode&0o022:
                return report
        sys.path.insert(0,str(source))
        from scripts.rc6_operator_paper_rearm import trusted_operator_pause
        from scripts.porota_rootless_host import Host, parse_env, DB_RELATIVE
        from scripts.rc6_deferred_deploy_continuity import observe
        os.environ["POROTA_RUNTIME_BACKEND"] = "ROOTLESS"
        at=datetime.now(timezone.utc)
        p=trusted_operator_pause(now=at,context="host")
        report["pause"]={k:p[k] for k in ("status","receipt_sha256","rearm_run_id","issued_at_ar")} if p else None
        manager=Host(Path("/opt/porota-trading"))
        role="shadow" if "shadow" in current["roles"] else "observer"
        item=manager.check_role(current,role)
        env=parse_env("\n".join(item.get("Config",{}).get("Env",[])))
        enabled={"true":True,"false":False}.get(env.get("POROTA_SHADOW_DEFERRED_LEARNING","false").lower())
        report["deferred"]=observe(manager.root/DB_RELATIVE,enabled=enabled,source_sha=current["source_sha"],source_tree=current["source_tree"],now=at)
        report["state"]="OBSERVED"
    except Exception:
        report["reason"]="READ_ONLY_CONTINUITY_UNVERIFIED"
    return report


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
                   verified_samples=observed, marker_after=installed_marker(), holder_units=holder_units(receipt["samples"]),
                   continuity=continuity_snapshot(), completed_at=timestamp())
    return receipt


def runner(output):
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    result = {"schema": SCHEMA, "scope": "READ_ONLY", "state": "NO_VERIFICADO", "reason": "TRANSPORT_OR_RECEIPT_UNVERIFIED"}
    try:
        with connection(os.environ) as (ssh, _, _target):
            proc = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-", "--remote"],
                           data=Path(__file__).read_bytes(), timeout=180)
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
        raise SystemExit("usage: lock_holders_318.py --output RECEIPT")

"""Observe only installed scheduler launcher private metadata and SHA-256. Reads only."""
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import hashlib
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


SCHEMA = "rc6.scheduler-launcher-custody.v1"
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



EXPECTED="b7d04b707d5ee583e82e7f000fc375734953a39a61cb64ba9b8da704a54e0f0a"
EXPECTED_SOURCE="a4a4c23706f306fa7850bd9105ff0913f4e552bd"
EXPECTED_TREE="93404f89ce82dc656edc63f6ce150eae21aa9089"


def file_coordinates(meta):
    return (meta.st_dev,meta.st_ino,meta.st_uid,meta.st_mode,meta.st_nlink,meta.st_size,
            meta.st_mtime_ns,meta.st_ctime_ns)


def observe():
    result={"schema":SCHEMA,"scope":"READ_ONLY","at":timestamp(),"state":"NO_VERIFICADO"}
    try:
        before=installed_marker()
        result["marker_before"]=before
        if (before.get("source_sha"),before.get("source_tree"),before.get("state")) != (EXPECTED_SOURCE,EXPECTED_TREE,"RECORDED"):
            result["reason"]="MARKER_MISMATCH"
            return result
        with state_directory() as directory:
            with stage("LAUNCHER_OPEN"):
                with os.fdopen(os.open("scheduler-dispatch.py",READ,dir_fd=directory),"rb") as stream:
                    metadata=os.fstat(stream.fileno())
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_nlink!=1 or metadata.st_mode&0o022 or not 0<metadata.st_size<=65536:
                        raise ObservationError("LAUNCHER_CUSTODY","UNSAFE")
                    digest=hashlib.sha256(bounded(stream,65536)).hexdigest()
                    named=os.stat("scheduler-dispatch.py",dir_fd=directory,follow_symlinks=False)
                    if file_coordinates(metadata)!=file_coordinates(named) or file_coordinates(metadata)!=file_coordinates(os.fstat(stream.fileno())):
                        raise ObservationError("LAUNCHER_CUSTODY","CHANGED_DURING_READ")
                    launcher={"uid":metadata.st_uid,"mode":format(stat.S_IMODE(metadata.st_mode),"04o"),
                              "nlink":metadata.st_nlink,"size":metadata.st_size,"sha256":digest,
                              "matches_reviewed_v1":digest==EXPECTED}
        after=installed_marker()
        result["marker_after"]=after
        if before!=after:
            result["reason"]="MARKER_CHANGED_DURING_READ"
            return result
        result.update(state="OBSERVED",launcher=launcher)
    except ObservationError as exc:
        result.update(stage=exc.stage,reason=exc.reason)
    return result


def runner(output):
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run
    result={"schema":SCHEMA,"scope":"READ_ONLY","state":"NO_VERIFICADO","reason":"TRANSPORT_OR_RECEIPT_UNVERIFIED"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            proc=ssh_run(ssh,["/usr/bin/python3","-I","-B","-","--remote"],
                         data=Path(__file__).read_bytes(),timeout=35)
        document=decode_receipt(proc.stdout)
        if proc.returncode==0 and document.get("schema")==SCHEMA:
            result=document
    except (OSError,TypeError,ValueError):
        pass
    output.write_text(json.dumps(result,separators=(",",":"),allow_nan=False)+"\n",encoding="utf-8")
    return 0 if result["state"]=="OBSERVED" else 1


if __name__=="__main__":
    if sys.argv[1:]==["--remote"]:
        print(json.dumps(observe(),separators=(",",":"),allow_nan=False))
    elif len(sys.argv)==3 and sys.argv[1]=="--output":
        sys.exit(runner(Path(sys.argv[2])))
    else:
        raise SystemExit("usage: launcher_custody_318.py --output RECEIPT")

#!/usr/bin/env python3
"""Promote one verified RC6 image in the SSH user's private rootless daemon.

No sudo, rootful Docker, package installation or database initialization is
available here.  Initial legacy quiescence belongs to porota_rootless_setup.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

SHA = re.compile(r"[0-9a-f]{40}\Z")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
CID = re.compile(r"[0-9a-f]{64}\Z")
ATTEMPT = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
ROLES = ("dashboard", "observer")
SHADOW_COMMAND = ("python", "bv_paper_runtime.py", "--dynamic-shadow-worker")
SHADOW_ISOLATED_ENV = "POROTA_RC6_SHADOW_ISOLATED"
CPU_SHARES = {"observer": 1024, "dashboard": 512, "shadow": 256}
PROJECT = "io.porota.project"
DB_RELATIVE = Path("data/paper_v17/observer_v17.db")
# The in-market IOL collector may hold the shared lock for up to 210 s.
DEPLOY_LOCK_WAIT_SECONDS = 240
DEPLOY_ADMISSION_LOCK = "deploy-admission.lock"
# A deploy spends a bounded read budget on already preserved archives. This
# is not a storage quota and never authorizes pruning. Exhaustion holds the
# deploy pending a separately verified historical custody plan.
COLD2_HISTORY_VERIFY_MAX_BYTES = 2 * 1024**3
COLD2_HISTORY_VERIFY_MAX_SECONDS = 90
SCHEDULER_LAUNCHER = "scheduler-dispatch.py"
# Reviewed stable bootstrap v1 bytes; no acceptance of arbitrary host source.
# A future launcher revision must explicitly pin the reviewed predecessor
# digest(s) before its own promotion; unknown host bytes fail closed.
LEGACY_LAUNCHER_SHA256 = "b7d04b707d5ee583e82e7f000fc375734953a39a61cb64ba9b8da704a54e0f0a"
# Successful initial rootless Promote #183, product merge #1144 (642654b7).
BOOTSTRAP_LAUNCHER_SHA256 = "98a0f7fcbe197743e1d5ab0542b95d14862a7b6a30fdb6b2296beb1bfd9fdca5"
# Exact #322 writer-intent launcher (reader used O_RDWR in hardened units).
WRITER_INTENT_V2_LAUNCHER_SHA256 = "05fe298d9b5a9c1a06760ab2328ba1fc69cf589158664c66ab97802db8f116c4"
# These existing non-privileged units run checkout files rather than the
# versioned scheduler dispatcher. Install their narrowly scoped sources too.
PRESERVED_SOURCE_UNITS = {
    "porota-scheduler-export-rc6.service": "scripts/porota_export_scheduler_state_rc6.sh",
    "porota-runtime-evidence-rc6.service": "scripts/porota_publish_runtime_evidence_github_rc6.sh",
}
PRESERVED_RELEASE_SOURCES = (
    "rc6_scheduler_snapshot.py",
    PRESERVED_SOURCE_UNITS["porota-scheduler-export-rc6.service"],
    "ops_runtime_evidence_rc6.py",
    PRESERVED_SOURCE_UNITS["porota-runtime-evidence-rc6.service"],
)
# The managed IOL release has one read-only-source Performance capture child.
CONTROLLER_CHILDREN = ("ppi_gateway", "scanner", "dynamic_shadow", "exit_reader", "notifications",
                       "candles", "intraday_scalping", "caucion_cash_sweep")
IOL_CONTROLLER_CHILDREN = ("iol_gateway", "scanner", "dynamic_shadow", "paper_operational_selector", "exit_reader", "notifications",
                           "candles", "intraday_scalping", "caucion_cash_sweep", "performance")
IOL_CREDENTIAL_MOUNT = "/run/secrets/rc6_iol_rest.env"
IOL_CREDENTIALS_FILE = "iol-rest.env"
MARKET_PROVIDER_ENV = "POROTA_RC6_MARKET_PROVIDER"
# Immutable historical evidence location; never a live market-data selector.
ARCHIVE_LOCAL_HISTORY = {
    "POROTA_ARCHIVE_HISTORY_EVIDENCE_ROOT": "/app/data/evidence/ppi_history_exact_v1",
    "POROTA_ARCHIVE_HISTORY_STORAGE_MODE": "EXTERNAL_EXACT_V1",
}
RETIRED_PROVIDER_ENV_PREFIXES = ("PPI_", "POROTA_PPI_", "PAPER_PPI_")
# Sole deployed predecessor #322, receipt artifact 17910712129.  These old
# non-secret names are recognized ONLY to identify and retire its exact CIDs.
# They must not be generated or accepted on any new release.
_PREDECESSOR_ARCHIVE_IDENTITY = (
    "1cd1b943057b2f35f17ebff7d7fb11c3e6615582",
    "b71443d3fcf45095ad6e2bd3df20f7f98e80b732",
    "sha256:fd93135a37a5b7928654ca5d1b83f8524e42d98c31edc9538ee10b2e9070bfb3",
    "51943299218-1",
)
_PREDECESSOR_ARCHIVE_ENV = {
    "PPI_HISTORY_EVIDENCE_ROOT": ARCHIVE_LOCAL_HISTORY["POROTA_ARCHIVE_HISTORY_EVIDENCE_ROOT"],
    "PPI_HISTORY_RAW_STORAGE_MODE": ARCHIVE_LOCAL_HISTORY["POROTA_ARCHIVE_HISTORY_STORAGE_MODE"],
}


def _validate_archive_environment(env, *, source_sha, source_tree, image_id, attempt):
    retired = {key: value for key, value in env.items()
               if key.startswith(RETIRED_PROVIDER_ENV_PREFIXES)}
    archive = {key: value for key, value in env.items()
               if key.startswith("POROTA_ARCHIVE_HISTORY_")}
    if (source_sha, source_tree, image_id, attempt) == _PREDECESSOR_ARCHIVE_IDENTITY:
        return retired == _PREDECESSOR_ARCHIVE_ENV and not archive
    return not retired and archive == ARCHIVE_LOCAL_HISTORY
DOCKER_OPERATIONS = {
    ("image", "load"): "IMAGE_LOAD", ("image", "inspect"): "IMAGE_INSPECT",
    ("image", "ls"): "IMAGE_LS", ("image", "rm"): "IMAGE_RM",
    ("container", "create"): "CONTAINER_CREATE", ("container", "start"): "CONTAINER_START",
    ("container", "inspect"): "CONTAINER_INSPECT", ("container", "exec"): "CONTAINER_EXEC",
    ("container", "stop"): "CONTAINER_STOP", ("container", "rm"): "CONTAINER_RM",
    ("container", "update"): "CONTAINER_UPDATE", ("container", "ls"): "CONTAINER_LS",
    ("network", "ls"): "NETWORK_LS", ("network", "inspect"): "NETWORK_INSPECT",
    ("network", "rm"): "NETWORK_RM",
}


class Hold(RuntimeError):
    """Only fixed public reason codes cross the host command boundary."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def runtime_roles(document):
    # Releases predating CPU isolation carry the pair and no topology field.
    isolated = document.get("shadow_isolated", False)
    require(type(isolated) is bool, "RUNTIME_TOPOLOGY_INVALID")
    return (*ROLES, "shadow") if isolated else ROLES


def docker_failure(args, result, returncode=None):
    """Export only fixed operation names and exit status, never command data."""
    operation = {"info": "INFO", "compose": "COMPOSE"}.get(args[0] if args else "")
    operation = operation or DOCKER_OPERATIONS.get(tuple(args[:2]), "OTHER")
    error = Hold("DOCKER_COMMAND_FAILED" if result == "EXIT_NONZERO" else "DOCKER_COMMAND_UNAVAILABLE")
    error.public_details = {"docker_failure": {"operation": operation, "result": result,
        "returncode": returncode if type(returncode) is int else None}}
    return error


PAPER_EXIT_SQLITE_STAGES = frozenset((
    "CONNECT", "BEGIN_READ", "BEGIN_WRITE", "DATABASE_IDENTITY",
    "SET_PROGRESS_HANDLER", "STOPPED_OWNER", "NON_FCI_EXPOSURE",
    "FUND_DISCOVERY", "FUND_NATIVE_HANDOFF", "FUND_STATE_COUNTS", "FI_ADMIN_PLAN", "FI_ADMIN_COMMIT",
))
# Public diagnostics use fixed primary result codes, NOT sqlite_errorname or
# error text supplied by an exception (which can contain database details).
PAPER_EXIT_SQLITE_CODES = {
    1: "SQLITE_ERROR", 2: "SQLITE_INTERNAL", 3: "SQLITE_PERM",
    4: "SQLITE_ABORT", 5: "SQLITE_BUSY", 6: "SQLITE_LOCKED", 7: "SQLITE_NOMEM",
    8: "SQLITE_READONLY", 9: "SQLITE_INTERRUPT", 10: "SQLITE_IOERR",
    11: "SQLITE_CORRUPT", 12: "SQLITE_NOTFOUND", 13: "SQLITE_FULL",
    14: "SQLITE_CANTOPEN", 15: "SQLITE_PROTOCOL", 17: "SQLITE_SCHEMA",
    18: "SQLITE_TOOBIG", 19: "SQLITE_CONSTRAINT", 20: "SQLITE_MISMATCH",
    21: "SQLITE_MISUSE", 22: "SQLITE_NOLFS", 23: "SQLITE_AUTH",
    24: "SQLITE_FORMAT", 25: "SQLITE_RANGE", 26: "SQLITE_NOTADB",
}


def paper_exit_sqlite_hold(exc, stage):
    raw_code = getattr(exc, "sqlite_errorcode", None)
    code = raw_code & 0xFF if type(raw_code) is int and 0 <= raw_code <= 0xFFFF else None
    code = code if code in PAPER_EXIT_SQLITE_CODES else None
    error = Hold("PAPER_EXIT_CONTINUITY_LEDGER_UNVERIFIED")
    error.public_details = {"paper_exit_sqlite_failure": {
        "stage": stage if stage in PAPER_EXIT_SQLITE_STAGES else "UNKNOWN",
        "sqlite_errorcode": code,
        "sqlite_errorname": PAPER_EXIT_SQLITE_CODES.get(code, "SQLITE_UNCLASSIFIED"),
    }}
    return error


def failure_evidence(exc):
    evidence = {"failure_signature": str(exc) if isinstance(exc, Hold) else "UNCLASSIFIED_HOST_FAILURE"}
    details = getattr(exc, "public_details", {})
    if isinstance(details, dict) and "docker_failure" in details:
        evidence["docker_failure"] = details["docker_failure"]
    if isinstance(exc, Hold) and isinstance(details, dict):
        item = details.get("paper_exit_sqlite_failure")
        if isinstance(item, dict):
            stage, code = item.get("stage"), item.get("sqlite_errorcode")
            if ((type(stage) is str and stage in PAPER_EXIT_SQLITE_STAGES | {"UNKNOWN"})
                    and (code is None or (type(code) is int and code in PAPER_EXIT_SQLITE_CODES))):
                evidence["paper_exit_sqlite_failure"] = {
                    "stage": stage, "sqlite_errorcode": code,
                    "sqlite_errorname": PAPER_EXIT_SQLITE_CODES.get(code, "SQLITE_UNCLASSIFIED"),
                }
    return evidence


@dataclass(frozen=True)
class Identity:
    uid: int
    gid: int
    name: str
    home: Path

    @classmethod
    def current(cls):
        account = pwd.getpwuid(os.getuid())
        require(os.geteuid() == os.getuid() > 0 and os.getegid() == os.getgid(),
                "NONROOT_SSH_IDENTITY_REQUIRED")
        require(not account.pw_name.startswith("boca"), "FOREIGN_ACCOUNT_FORBIDDEN")
        return cls(os.getuid(), os.getgid(), account.pw_name, Path(account.pw_dir))

    @property
    def socket(self):
        return Path(f"/run/user/{self.uid}/porota-rc6-docker.sock")

    @property
    def store(self):
        return self.home / ".local/share/porota-rc6/docker"

    @property
    def state(self):
        return self.home / ".local/state/porota-rc6"

    @property
    def operator(self):
        return self.home / ".config/porota-rc6/operator"

    def environment(self):
        return {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C",
                "HOME": str(self.home), "USER": self.name, "LOGNAME": self.name,
                "XDG_RUNTIME_DIR": f"/run/user/{self.uid}",
                "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{self.uid}/bus",
                "DOCKER_CONFIG": str(self.home / ".config/porota-rc6/client"),
                "DOCKER_CLI_HINTS": "false", "COMPOSE_DISABLE_ENV_FILE": "1"}


def no_alias(path):
    path = Path(path).absolute()
    require(not any(part.is_symlink() for part in (path, *path.parents)), "PATH_ALIAS")
    return path


def read_regular(path, limit=131072):
    path = no_alias(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise Hold("REQUIRED_FILE_UNREADABLE") from exc
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= limit,
                "REQUIRED_FILE_UNSAFE")
        raw = os.read(fd, limit + 1)
        require(len(raw) <= limit, "REQUIRED_FILE_OVERSIZE")
        return raw
    finally:
        os.close(fd)


def private_dir(path):
    path = no_alias(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    meta = path.stat()
    require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077,
            "PRIVATE_DIRECTORY_REQUIRED")
    return path


def private_attempts_dir(identity):
    """Converge only the journal parent inside the already private state."""
    state = no_alias(identity.state)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        parent = os.open(state, flags)
        try:
            meta = os.fstat(parent)
            require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == identity.uid == os.getuid() and
                    not meta.st_mode & 0o077, "ATTEMPTS_STATE_CUSTODY")
            try:
                os.mkdir("attempts", mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            directory = os.open("attempts", flags, dir_fd=parent)
            try:
                meta = os.fstat(directory)
                require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == identity.uid,
                        "ATTEMPTS_DIRECTORY_CUSTODY")
                if stat.S_IMODE(meta.st_mode) != 0o700:
                    os.fchmod(directory, 0o700)
                final = os.fstat(directory)
                require(stat.S_ISDIR(final.st_mode) and final.st_uid == identity.uid and
                        stat.S_IMODE(final.st_mode) == 0o700, "ATTEMPTS_DIRECTORY_CUSTODY")
            finally:
                os.close(directory)
        finally:
            os.close(parent)
    except OSError as exc:
        raise Hold("ATTEMPTS_DIRECTORY_CUSTODY") from exc
    return state / "attempts"


def atomic_write(path, raw, *, private=True, mode=0o600):
    path = no_alias(path)
    if private:
        private_dir(path.parent)
    else:
        meta = path.parent.stat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == os.getuid() and
                not meta.st_mode & 0o022, "RELEASE_DIRECTORY_CUSTODY")
    temporary = path.with_name(path.name + "." + os.urandom(8).hex() + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if temporary.exists():
            temporary.unlink()


def write_json(path, value):
    atomic_write(path, (json.dumps(value, sort_keys=True) + "\n").encode())


def preserved_source_plan(root, identity, release, manifest):
    rows = {row["path"]: row for row in decode(manifest)["files"]}
    if PRESERVED_RELEASE_SOURCES[0] not in rows:
        return []
    source = identity.state / "releases" / release["source_sha"] / "source"
    plan = []
    for rel in PRESERVED_RELEASE_SOURCES:
        row = rows.get(rel)
        content = read_regular(source / rel, 2 * 1024**2)
        expected = hashlib.sha256(content).hexdigest()
        require(row is not None and expected == row["sha256"] and len(content) == row["bytes"],
                "HOST_SOURCE_RELEASE_MISMATCH")
        destination = no_alias(root / rel)
        parent = destination.parent.stat()
        require(parent.st_uid == identity.uid and not parent.st_mode & 0o022
                and os.access(destination.parent, os.W_OK | os.X_OK), "HOST_SOURCE_DIRECTORY_CUSTODY")
        previous = None
        if destination.exists():
            meta = destination.stat()
            require(meta.st_uid in (0, identity.uid) and not meta.st_mode & 0o022, "HOST_SOURCE_FILE_CUSTODY")
            previous = hashlib.sha256(read_regular(destination, 2 * 1024**2)).hexdigest()
        plan.append((rel, destination, previous, expected, content))
    if any(previous != expected for _, _, previous, expected, _ in plan):
        for unit, entry in PRESERVED_SOURCE_UNITS.items():
            try:
                result = subprocess.run(
                    ["/usr/bin/systemctl", "show", "--no-pager", "-p", "User", "-p", "ExecStart", unit],
                    capture_output=True, text=True, timeout=8, check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise Hold("HOST_SOURCE_UNIT_UNVERIFIED") from exc
            properties = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            path = re.escape(str(root / entry))
            require(result.returncode == 0 and
                    properties.get("User") in (identity.name, str(identity.uid)) and identity.uid > 0 and
                    re.search(path + r"(?=[ ;}]|$)", properties.get("ExecStart", "")),
                    "HOST_SOURCE_UNIT_UNVERIFIED")
    return plan


def install_preserved_sources(plan):
    observed = {}
    for rel, destination, previous, expected, _ in plan:
        current = (hashlib.sha256(read_regular(destination, 2 * 1024**2)).hexdigest()
                   if destination.exists() else None)
        require(current in (previous, expected), "HOST_SOURCE_CHANGED_DURING_DEPLOY")
        observed[rel] = current
    receipt = {}
    for rel, destination, _, expected, content in plan:
        current = observed[rel]
        if current != expected:
            atomic_write(destination, content, private=False, mode=0o644)
            require(hashlib.sha256(read_regular(destination, 2 * 1024**2)).hexdigest() == expected,
                    "HOST_SOURCE_INSTALL_MISMATCH")
        receipt[rel] = {"sha256": expected, "updated": current != expected}
    return receipt


def read_release_state(identity):
    """Read the current private release without loading an archive per timer."""
    return _read_bound_release(identity)


def _read_bound_release(identity, *, stopped_transfer=None):
    """Only a stopped fix-forward owner can use its previous private manifest."""
    current_path = identity.state / "current.json"
    current = decode(read_regular(current_path))
    meta = current_path.stat()
    valid_state = current.get("state") == "VALIDADO_RUNTIME"
    if not valid_state and stopped_transfer is not None:
        valid_state = (current.get("state") == "NO_VERIFICADO" and current.get("fix_forward_ready") is True
                       and isinstance(stopped_transfer, NativeFundTransfer)
                       and stopped_transfer.identity == identity and stopped_transfer.current == current
                       and stopped_transfer.confirm_stopped())
    require(meta.st_uid == identity.uid and not meta.st_mode & 0o077 and
            current.get("schema") == "porota.rootless.deploy.v1" and valid_state and
            SHA.fullmatch(str(current.get("source_sha", ""))) and SHA.fullmatch(str(current.get("source_tree", ""))) and
            IMAGE_ID.fullmatch(str(current.get("image_id", ""))) and
            current.get("operating_mode") == "PRODUCTION_PAPER" and current.get("execution_mode") == "SIMULATION" and
            type(current.get("real_orders_sent")) is int and current["real_orders_sent"] == 0,
            "CURRENT_RELEASE_UNVERIFIED")
    for directory in (identity.home, identity.state, identity.state / "releases",
                      identity.state / "releases" / current["source_sha"]):
        meta = no_alias(directory).stat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == identity.uid and not meta.st_mode & 0o022,
                "PRIVATE_RELEASE_DIRECTORY_UNSAFE")
    release_path = identity.state / "releases" / current["source_sha"] / "release.json"
    raw = read_regular(release_path, 2 * 1024**2)
    meta = release_path.stat()
    require(meta.st_uid == identity.uid and not meta.st_mode & 0o077 and
            hashlib.sha256(raw).hexdigest() == current.get("release_manifest_sha256"), "PRIVATE_RELEASE_MANIFEST_CHANGED")
    release = decode(raw)
    require(release.get("schema") == "porota.release.v1" and
            all(release.get(key) == current[key] for key in ("source_sha", "source_tree", "image_id")) and
            release.get("operating_mode") == "PRODUCTION_PAPER" and release.get("execution_mode") == "SIMULATION" and
            release.get("real_order_capability") == "BLOCKED" and
            type(release.get("real_orders_sent_required")) is int and release["real_orders_sent_required"] == 0,
            "PRIVATE_RELEASE_IDENTITY_MISMATCH")
    return current, release


def persist_release(identity, release_dir, release, manifest):
    """Materialize only verified regular source files, keeping DATA in place."""
    raw = read_regular(release_dir / "release.json", 2 * 1024**2)
    require(decode(raw) == release, "RELEASE_METADATA_CHANGED")
    private_dir(identity.state)
    private_dir(identity.state / "releases")
    directory = private_dir(identity.state / "releases" / release["source_sha"])
    path = directory / "release.json"
    if path.exists():
        require(read_regular(path, 2 * 1024**2) == raw, "PERSISTED_RELEASE_DRIFT")
    manifest_rows = decode(manifest).get("files", [])
    rows = {row["path"]: row for row in manifest_rows}
    require(rows and len(rows) == len(manifest_rows), "SOURCE_MANIFEST_INVALID")
    source = private_dir(directory / "source")
    seen = set()
    with tarfile.open(release_dir / "porota-deploy-bundle-v2.tgz", "r:gz") as archive:
        for member in archive:
            if member.name == "POROTA_DEPLOY_BUNDLE_MANIFEST.json":
                continue
            require(member.isfile() and member.name in rows and member.name not in seen and
                    not Path(member.name).is_absolute() and ".." not in Path(member.name).parts and
                    member.name.split("/")[0] not in {"data", ".env", ".secrets"}, "SOURCE_MEMBER_UNSAFE")
            seen.add(member.name)
            stream = archive.extractfile(member)
            require(stream is not None and member.size <= 32 * 1024**2, "SOURCE_MEMBER_UNSAFE")
            content = stream.read(32 * 1024**2 + 1)
            row = rows[member.name]
            require(len(content) == member.size == row["bytes"] and
                    hashlib.sha256(content).hexdigest() == row["sha256"], "SOURCE_MEMBER_CHANGED")
            parent = source
            for part in Path(member.name).parts[:-1]:
                parent = private_dir(parent / part)
            destination = source / member.name
            if destination.exists():
                require(read_regular(destination, 32 * 1024**2) == content, "PERSISTED_SOURCE_DRIFT")
            else:
                atomic_write(destination, content)
    require(seen == set(rows), "SOURCE_MEMBERS_MISSING")
    atomic_write(path, raw)
    return hashlib.sha256(raw).hexdigest()


def download_evidence(raw, release):
    """Bind the Actions download receipt to the same immutable release."""
    from scripts.porota_release import _json

    try:
        receipt = _json(raw)
    except ValueError as exc:
        raise Hold("DOWNLOAD_RECEIPT_INVALID") from exc
    require(isinstance(receipt, dict) and receipt.get("schema") == "porota.release.download.v1"
            and all(receipt.get(key) == release[key] for key in ("source_sha", "source_tree", "image_id"))
            and type(receipt.get("run_id")) is int and receipt["run_id"] == release["build_run_id"]
            and type(receipt.get("run_attempt")) is int and receipt["run_attempt"] == release["build_run_attempt"]
            and type(receipt.get("artifact_id")) is int and receipt["artifact_id"] > 0
            and isinstance(receipt.get("artifact_digest"), str) and IMAGE_ID.fullmatch(receipt["artifact_digest"])
            and isinstance(receipt.get("deployment_sha"), str) and SHA.fullmatch(receipt["deployment_sha"]),
            "DOWNLOAD_RECEIPT_MISMATCH")
    return {"deployment_sha": receipt["deployment_sha"], "download_receipt_sha256": hashlib.sha256(raw).hexdigest()}


def publish_release_marker(root, release, *, validated, manifest=None, download=None, provider="IOL_REST",
                           physical_evidence=None):
    """Write an IOL-only active release marker; keep signed archive readers compatible."""
    require(provider == "IOL_REST", "RELEASE_MARKET_PROVIDER_INVALID")
    directory = no_alias(root / "data/deploy")
    directory.mkdir(mode=0o755, exist_ok=True)
    frozen = {"candidate_sha": release["source_sha"], "candidate_tree_sha": release["source_tree"],
              "image_id": release["image_id"], "real_order_capability_required": "BLOCKED",
              "paper_mode_required": "PRODUCTION_PAPER", "real_orders_sent_required": 0,
              "image_tar_sha256": release["members"]["porota-predeploy-image.tar.gz"]["sha256"],
              "build_once": True}
    marker = {"candidate_sha": release["source_sha"], "candidate_tree_sha": release["source_tree"],
              "image_id": release["image_id"], "validation_status": "VALIDATED_RUNTIME" if validated else "NO_VERIFICADO",
              "mode": "PRODUCTION_PAPER", "real_orders_sent": 0 if validated else None,
              "real_order_routes": "NOT_CALLED", "ppi_watch_untouched": True,
              "real_order_capability": "BLOCKED", "deployment_backend": "ROOTLESS_SPLIT",
              "recorded_at": datetime.now(timezone.utc).isoformat()}
    if validated and download:
        marker.update(deployment_sha=download["deployment_sha"],
                      download_receipt_sha256=download["download_receipt_sha256"])
    if validated and physical_evidence is not None:
        marker["physical_evidence"] = physical_evidence
    marker["market_provider"] = provider
    if manifest is not None:
        require(hashlib.sha256(manifest).hexdigest() ==
                release["members"]["porota-deploy-bundle-v2-manifest.json"]["sha256"], "MANIFEST_CHANGED")
        atomic_write(directory / "porota-deploy-bundle-v2-manifest.json", manifest, private=False)
    for name, value in (("porota-frozen-candidate.json", frozen), ("CURRENT_STATE_V2.json", marker)):
        atomic_write(directory / name, (json.dumps(value, sort_keys=True) + "\n").encode(), private=False)
    mode = {"schema_version": 1, "mode": "PRODUCTION_PAPER" if validated else "PENDING_RUNTIME_VALIDATION",
            "engine": "PYTHON", "execution": "SIMULATED",
            "apis": {"IOL_REST": "MARKET_DATA_READ_ONLY", "ORDER_ROUTES": "BLOCKED"},
            "changed_at": marker["recorded_at"], "telegram_notification": "NOT_SENT"}
    atomic_write(root / "data/operation_mode.json", (json.dumps(mode, sort_keys=True) + "\n").encode(), private=False)


@contextmanager
def user_lock(path, *, wait_seconds=0):
    path = no_alias(path)
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        raise Hold("LOCK_UNSAFE") from exc
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and
                meta.st_nlink == 1 and not meta.st_mode & 0o077, "LOCK_UNSAFE")
        deadline = time.monotonic() + wait_seconds if wait_seconds else None
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError as exc:
                remaining = deadline - time.monotonic() if deadline is not None else 0
                if remaining <= 0:
                    raise Hold("OWNER_BUSY") from exc
                time.sleep(min(0.25, remaining))
        try:
            named = path.lstat()
        except OSError as exc:
            raise Hold("LOCK_UNSAFE") from exc
        require((meta.st_dev, meta.st_ino) == (named.st_dev, named.st_ino)
                and named.st_nlink == 1 and named.st_uid == os.getuid()
                and not named.st_mode & 0o077, "LOCK_UNSAFE")
        yield fd
    finally:
        os.close(fd)


def private_lock_fd(path, uid, *, create=False, existing_fd=None):
    """Open or validate the exact named regular private lock; never replace it."""
    path = no_alias(path)
    fd = existing_fd
    try:
        if fd is None:
            flags = os.O_RDWR | os.O_CREAT if create else os.O_RDONLY
            fd = os.open(path, flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        meta, named = os.fstat(fd), path.lstat()
        require(stat.S_ISREG(meta.st_mode) and meta.st_uid == uid and
                meta.st_nlink == 1 and not meta.st_mode & 0o077 and
                (meta.st_dev, meta.st_ino) == (named.st_dev, named.st_ino), "SCHEDULER_LOCK_UNSAFE")
        return fd
    except (Hold, OSError) as exc:
        if fd is not None and existing_fd is None:
            os.close(fd)
        raise Hold("SCHEDULER_LOCK_UNSAFE") from exc


def scheduler_launcher_plan(identity):
    """Read-only review of installed legacy/current launcher; exact owner and bytes."""
    from scripts.porota_rootless_jobs import LAUNCHER
    path = no_alias(identity.state / SCHEDULER_LAUNCHER)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            meta, named = os.fstat(fd), path.lstat()
            require(stat.S_ISREG(meta.st_mode) and meta.st_uid == identity.uid and
                    meta.st_nlink == 1 and stat.S_IMODE(meta.st_mode) == 0o600 and
                    (meta.st_dev, meta.st_ino) == (named.st_dev, named.st_ino) and
                    meta.st_size <= 16384, "SCHEDULER_LAUNCHER_UNSAFE")
            raw = os.read(fd, 16385)
            require(len(raw) == meta.st_size, "SCHEDULER_LAUNCHER_UNSAFE")
        finally:
            os.close(fd)
    except OSError as exc:
        raise Hold("SCHEDULER_LAUNCHER_UNSAFE") from exc
    target = LAUNCHER.encode()
    observed = hashlib.sha256(raw).hexdigest()
    expected = hashlib.sha256(target).hexdigest()
    require(observed in (BOOTSTRAP_LAUNCHER_SHA256, LEGACY_LAUNCHER_SHA256, WRITER_INTENT_V2_LAUNCHER_SHA256, expected), "SCHEDULER_LAUNCHER_UNKNOWN")
    return {"dev": meta.st_dev, "ino": meta.st_ino, "sha256": observed,
            "expected_sha256": expected}, target


def install_scheduler_launcher(identity, plan):
    """Only called under deploy.lock EX after native safety gates/health."""
    observed, target = scheduler_launcher_plan(identity)
    require(observed == plan, "SCHEDULER_LAUNCHER_CHANGED")
    # Provision the admission inode under the exclusive deployment lock.
    # Readers must not create it in a systemd read-only mount namespace.
    admission_fd = private_lock_fd(identity.state / DEPLOY_ADMISSION_LOCK, identity.uid, create=True)
    os.close(admission_fd)
    updated = plan["sha256"] != plan["expected_sha256"]
    if updated:
        atomic_write(identity.state / SCHEDULER_LAUNCHER, target)
    confirmed, _ = scheduler_launcher_plan(identity)
    require(confirmed["sha256"] == plan["expected_sha256"], "SCHEDULER_LAUNCHER_INSTALL_MISMATCH")
    return {"sha256": confirmed["sha256"], "previous_sha256": plan["sha256"],
            "updated": updated, "protocol": "WRITER_INTENT_V2"}


@contextmanager
def deploy_owner_lock(identity, *, wait_seconds, admission):
    """Do not admit new readers while a closed-window v2 deploy drains.

    The initial v1 upgrade still needs a natural EX acquisition. The advisory
    admission gate never replaces the real main lock or deferred/EXIT guards.
    """
    deadline = time.monotonic() + wait_seconds
    scope = (user_lock(identity.state / DEPLOY_ADMISSION_LOCK, wait_seconds=wait_seconds)
             if admission else nullcontext())
    with scope:
        remaining = max(0., deadline - time.monotonic()) if admission else wait_seconds
        with user_lock(identity.state / "deploy.lock", wait_seconds=remaining) as fd:
            yield fd


class Docker:
    def __init__(self, identity, *, run=subprocess.run):
        self.identity = identity
        self.run = run

    def command_result(self, *args, timeout=60):
        command = ("/usr/bin/docker", "--host", f"unix://{self.identity.socket}", *map(str, args))
        try:
            result = self.run(command, check=False, text=True, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout,
                              env=self.identity.environment(), cwd="/")
        except subprocess.TimeoutExpired as exc:
            raise docker_failure(args, "TIMEOUT") from exc
        except (OSError, subprocess.SubprocessError) as exc:
            raise docker_failure(args, "UNAVAILABLE") from exc
        # subprocess already materialized the response. A character limit here
        # neither bounds memory nor validates a multi-byte evidence stream.
        # The producer owns pagination, the reader validates the entire payload.
        require(isinstance(result.stdout, str), "DOCKER_RESPONSE_INVALID")
        return result

    def call(self, *args, timeout=60):
        result = self.command_result(*args, timeout=timeout)
        if result.returncode != 0:
            raise docker_failure(args, "EXIT_NONZERO", result.returncode)
        return result.stdout.strip()

    def json(self, *args, timeout=60):
        return decode(self.call(*args, timeout=timeout))


def decode(raw):
    try:
        return json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise Hold("JSON_EVIDENCE_INVALID") from exc


def validate_daemon(info, identity, *, classic_store=True):
    require(identity.uid > 0 and isinstance(info, dict) and
            "name=rootless" in info.get("SecurityOptions", []), "ROOTLESS_DAEMON_REQUIRED")
    require(str(info.get("CgroupVersion")) == "2" and info.get("CgroupDriver") == "systemd",
            "ROOTLESS_CGROUP_REQUIRED")
    require(info.get("DockerRootDir") == str(identity.store), "DEDICATED_DOCKER_STORE_REQUIRED")
    require(isinstance(info.get("ID"), str) and bool(info["ID"]), "DAEMON_ID_REQUIRED")
    if classic_store:
        require(info.get("Driver") == "overlay2" and isinstance(info.get("DriverStatus"), list) and
                ["driver-type", "io.containerd.snapshotter.v1"] not in info["DriverStatus"],
                "ROOTLESS_CLASSIC_IMAGE_STORE_REQUIRED")
    return info["ID"]


def validate_zero_mapping(raw, expected, *, forbidden_ids=()):
    require(expected > 0 and isinstance(raw, str) and 0 < len(raw) <= 2048, "UID_MAPPING_INVALID")
    rows = []
    try:
        for line in raw.splitlines():
            start, outside, count = map(int, line.split())
            require(min(start, outside) >= 0 and count > 0 and
                    max(start, outside) + count <= 2**32, "UID_MAPPING_INVALID")
            rows.append((start, outside, count))
    except (ValueError, TypeError) as exc:
        raise Hold("UID_MAPPING_INVALID") from exc
    require((0, expected, 1) in rows and len(rows) >= 2, "UID_MAPPING_INVALID")
    require(all(row == (0, expected, 1) or
                row[0] >= 1 and row[1] >= 65536 and all(
                    not row[1] <= identity < row[1] + row[2] for identity in forbidden_ids)
                for row in rows), "UID_MAPPING_HOST_IDENTITY_COLLISION")
    for index, row in enumerate(rows):
        for other in rows[index + 1:]:
            for offset in (0, 1):
                require(row[offset] + row[2] <= other[offset] or
                        other[offset] + other[2] <= row[offset], "UID_MAPPING_INVALID")


def validate_effective_limits(value, *, memory, pids, nanocpus):
    try:
        quota, period = map(int, value["cpu"].split())
        valid = (int(value["memory"]) == memory and int(value["pids"]) == pids and
                 quota > 0 and period > 0 and quota * 1_000_000_000 == nanocpus * period)
    except (KeyError, ValueError, TypeError, AttributeError):
        valid = False
    require(valid, "EFFECTIVE_CGROUP_LIMITS_REQUIRED")


def parse_env(raw):
    require(isinstance(raw, str) and not any(ord(c) < 32 and c not in "\n\r\t" for c in raw),
            "ENV_INVALID")
    result = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        require(separator and re.fullmatch(r"[A-Z][A-Z0-9_]*", key) and key not in result,
                "ENV_INVALID")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        result[key] = value
    return result


def runtime_environments(config, dashboard, sha, tree, *, provider="IOL_REST"):
    from porota_mode_manager import paper_settings
    from rc6_performance.capture import CAPTURE_ENV
    require(provider == "IOL_REST", "RELEASE_MARKET_PROVIDER_INVALID")
    for values in (config, dashboard):
        require(str(values.get("ALLOW_REAL_ORDERS", "false")).lower() in ("false", "0", ""),
                "REAL_ORDERS_CONFIG")
        require(values.get("REAL_ORDER_CAPABILITY", "BLOCKED") == "BLOCKED" and
                values.get("EXECUTION_MODE", "SIMULATION") in ("SIMULATION", "SIMULATED"),
                "REAL_ORDERS_CONFIG")
    common = paper_settings(config)
    common.update({"PAPER_V17_DB_PATH": "/app/data/paper_v17/observer_v17.db",
                   "POROTA_BUILD_SHA": sha, "POROTA_CANDIDATE_TREE_SHA": tree,
                   "SERVER_TIMEZONE": "America/Argentina/Buenos_Aires",
                   "PAPER_T1_FULL_DATE_RELEASE": "true",
                   "DASHBOARD_OPERATION_MODE": "PRODUCTION_PAPER",
                   "EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED"})
    from cf_intraday_scalping import DEFAULT_INTRADAY_BATCH_LIMIT

    common = {key: value for key, value in common.items()
              if not key.startswith(RETIRED_PROVIDER_ENV_PREFIXES)}
    common.update(ARCHIVE_LOCAL_HISTORY)
    common["PAPER_INTRADAY_BATCH_LIMIT"] = str(DEFAULT_INTRADAY_BATCH_LIMIT)
    # The intraday lane still requires FORCE_CLOSE. Only supervised
    # Equity Spot can earn one bounded continuation on its own evidence.
    common["PAPER_EOD_POLICY"] = "FORCE_CLOSE"
    common["PAPER_SPOT_CARRY_POLICY"] = "RISK_CHECKED_NEXT_SESSION"
    # Both processes consume the same release-owned PAPER allocation.
    # Hard stop and per-trade caps stay pinned by paper_settings.
    common["PAPER_DAILY_SOFT_STOP_PCT"] = "2.0"
    common["PAPER_FCI_MAX_BUDGET_SHARE"] = "0.50"
    common["PAPER_FCI_TREASURY_POLICY"] = "ARS_CLASSIC_T0_REVIEW_V1"
    common["PAPER_FI_PROPOSAL_POLICY"] = "PRE_REVIEW_FULL_PRINCIPAL_V1"
    observer = dict(common)
    observer.update({key: config.get(key, "") for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")})
    observer["POROTA_CONTRACT_EVIDENCE_MODE"] = config.get("POROTA_CONTRACT_EVIDENCE_MODE", "ENABLED")
    observer.update({MARKET_PROVIDER_ENV: provider, "POROTA_IOL_REST_CONFIG": IOL_CREDENTIAL_MOUNT,
                     CAPTURE_ENV: "1"})
    reads_per_minute = config.get("POROTA_IOL_READS_PER_MINUTE", "AUTO")
    require(isinstance(reads_per_minute, str) and (reads_per_minute == "AUTO" or
            re.fullmatch(r"[1-9][0-9]*", reads_per_minute)),
            "IOL_MARKET_READ_BUDGET_INVALID")
    observer["POROTA_IOL_READS_PER_MINUTE"] = reads_per_minute
    for name in ("POROTA_FI_EVIDENCE_MANIFEST_SHA256", "POROTA_FI_IOL_MARKET_POLICY_SHA256"):
        pin = config.get(name, "")
        if isinstance(pin, str) and re.fullmatch(r"[0-9a-f]{64}", pin):
            observer[name] = pin
    common[MARKET_PROVIDER_ENV] = provider
    safe = {key: value for key, value in dashboard.items()
            if key.startswith(("DASHBOARD_", "COOKIE_", "SESSION_")) and
            not key.startswith(("DASHBOARD_OPERATION_MODE", "DASHBOARD_PORT", "DASHBOARD_HOST"))}
    safe.update(common)
    safe.update({"DASHBOARD_HOST": "0.0.0.0", "DASHBOARD_PORT": "8000", "DASHBOARD_REFRESH_SECONDS": "30"})
    require(bool(safe.get("DASHBOARD_ACCESS_TOKEN")), "DASHBOARD_AUTH_REQUIRED")
    return observer, safe


def write_iol_credentials(path, config):
    require(config.get("IOL_ENABLED", "").lower() == "true", "IOL_REST_CREDENTIALS_UNCONFIGURED")
    values = {key: config.get(key, "") for key in ("IOL_USERNAME", "IOL_PASSWORD")}
    require(all(values.values()) and all("\n" not in value and "\r" not in value for value in values.values()),
            "IOL_REST_CREDENTIALS_UNCONFIGURED")
    raw = "IOL_ENABLED=true\n" + "".join(f"{key}={value}\n" for key, value in values.items())
    require(parse_env(raw) == dict(values, IOL_ENABLED="true"), "IOL_REST_CREDENTIALS_UNCONFIGURED")
    atomic_write(path, raw.encode("utf-8"))


def require_iol_cutover_flat(path):
    """Hold the first cutover while its predecessor has open PAPER contracts."""
    with closing(sqlite3.connect(no_alias(path).as_uri() + "?mode=ro", uri=True, timeout=3)) as connection:
        for table, status in (("paper_positions", "OPEN"), ("paper_cauciones", "OPEN"),
                              ("paper_future_positions", "ACTIVE")):
            require(connection.execute(f"SELECT 1 FROM {table} WHERE status = ? LIMIT 1", (status,)).fetchone()
                    is None, "IOL_CUTOVER_OPEN_PAPER_CONTRACTS")


def database_snapshot(path):
    path = no_alias(path)
    try:
        before = path.stat()
    except FileNotFoundError as exc:
        raise Hold("DATABASE_REQUIRED") from exc
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1, "DATABASE_ALIAS")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            meta = sidecar.lstat()
            require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1, "DATABASE_ALIAS")
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3)
        try:
            connection.execute("PRAGMA query_only=ON")
            rows = connection.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchall()
            identity = connection.execute("SELECT dataset_id FROM paper_workspace WHERE id=1").fetchall()
            require(len(rows) == len(identity) == 1 and rows[0][0] == "PRODUCTION_PAPER" and
                    type(rows[0][1]) is int and rows[0][1] == 0 and bool(identity[0][0]),
                    "PAPER_DATABASE_SAFETY")
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise Hold("PAPER_DATABASE_UNREADABLE") from exc
    after = path.stat()
    require((before.st_dev, before.st_ino) == (after.st_dev, after.st_ino), "DATABASE_REPLACED")
    return {"device": before.st_dev, "inode": before.st_ino,
            "dataset_sha256": hashlib.sha256(str(identity[0][0]).encode()).hexdigest(),
            "paper_mode": "PRODUCTION_PAPER", "real_orders_sent": 0}


_FUND_LEDGER = "PAPER_EXIT_CONTINUITY_FUND_LEDGER_UNVERIFIED"
_FUND_OWNER = "PAPER_EXIT_CONTINUITY_FUND_OWNER_UNVERIFIED"


def _fund_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def _fund_chain(connection, fund, at):
    """Verify the entire journal, including rows outside the as-of validator's view."""
    from bs_instrument_contracts import aware_datetime
    from co_market_sessions_hf6 import TZ
    from rc6_fund_nav_history import business_date
    from rc6_fund_paper_runtime import PREFIX, validate_native_lifecycle
    from scripts.rc6_paper_deploy_preflight import MAX_SUPPORT_ROWS

    try:
        key = fund["lifecycle_id"]
        events = [dict(row) for row in connection.execute("""SELECT * FROM paper_family_lifecycle_events
            WHERE lifecycle_id=? ORDER BY rowid LIMIT ?""", (key, MAX_SUPPORT_ROWS + 1))]
        require(0 < len(events) <= MAX_SUPPORT_ROWS and events[0]["family"] == "FCI"
                and events[0]["from_state"] is None and events[0]["event_id"] == key + ":subscribe"
                and events[-1]["detail_json"] == fund["metadata_json"]
                and events[-1]["to_state"] == fund["state"]
                and aware_datetime(events[-1]["occurred_at"]) == aware_datetime(fund["updated_at"]) <= at
                and all(aware_datetime(row["occurred_at"]) <= at for row in events), _FUND_LEDGER)
        verified = validate_native_lifecycle(connection, key, at)
        entry = verified["entry"]
        opened_at = aware_datetime(events[0]["occurred_at"]).astimezone(TZ)
        day = opened_at.date().isoformat()
        require(key == PREFIX + day + ":" + entry["symbol"] and entry["calendar_date"] == day
                and verified["state"] == fund["state"], _FUND_LEDGER)
        if len(events) > 1:
            require([row["to_state"] for row in events[:4]] ==
                    ["SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED", "SETTLED"], _FUND_LEDGER)
            mark = json.loads(events[2]["detail_json"])["mark"]
            require(mark["valuation_date"] == day and json.loads(events[3]["detail_json"])["mark"] == mark
                    and opened_at < aware_datetime(events[3]["occurred_at"])
                    and opened_at <= aware_datetime(mark["known_at"])
                    <= aware_datetime(events[3]["occurred_at"]), _FUND_LEDGER)
        for row in events[1:]:
            detail = json.loads(row["detail_json"])
            suffix = detail.get("mark", {}).get("valuation_date", "")
            require(row["event_id"] == key + ":" + row["to_state"] + ":" + suffix, _FUND_LEDGER)
            if row["to_state"] == "REDEEM_REQUESTED":
                request = aware_datetime(row["occurred_at"]).astimezone(TZ)
                due = business_date(request.date(), entry["redemption_terms"]["business_days"])
                require(detail["due_date"] == due.isoformat(), _FUND_LEDGER)
        return entry, opened_at, events
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError) as error:
        raise Hold(_FUND_LEDGER) from error


@dataclass
class NativeFundTransfer:
    """Bound to the inspected owner under deploy.lock. No operator-supplied exception."""
    identity: Identity
    current: dict
    successor: dict
    prefixes: tuple = ()
    stopped_host: object = field(default=None, init=False, repr=False)

    def confirm_stopped(self):
        """Repeat the actual labelled-container check under the DB reservation."""
        if self.stopped_host is None:
            return False
        require(isinstance(self.stopped_host, Host) and self.stopped_host.identity == self.identity
                and self.current.get("market_provider") == self.successor.get("market_provider") == "IOL_REST"
                and "observer" in self.current["roles"], _FUND_OWNER)
        state = self.stopped_host.check_role(self.current, "observer")["State"]
        require(state.get("Running") is False and state.get("Restarting") is False,
                "PAPER_EXIT_CONTINUITY_OBSERVER_UNVERIFIED")
        return True

    def verify_owner(self, connection):
        # Re-read both the private deployment receipt and its hash-bound manifest.
        # check_inventory/observer_owns_exit verify the actual container labels.
        owner, _ = _read_bound_release(self.identity, stopped_transfer=self)
        roles = owner.get("roles")
        db_path = next((item[2] for item in connection.execute("PRAGMA database_list") if item[1] == "main"), "")
        require(owner == self.current and owner.get("market_provider") == self.successor.get("market_provider")
                == "IOL_REST" and isinstance(roles, dict) and set(roles) == set(runtime_roles(owner))
                and all(isinstance(cid, str) and CID.fullmatch(cid) for cid in roles.values())
                and len(set(roles.values())) == len(roles)
                and isinstance(owner.get("attempt"), str) and ATTEMPT.fullmatch(owner["attempt"])
                and all(isinstance(self.successor.get(key), str) and pattern.fullmatch(self.successor[key])
                        and self.successor[key] != owner[key] for key, pattern in (
                            ("attempt", ATTEMPT), ("source_sha", SHA), ("source_tree", SHA), ("image_id", IMAGE_ID)))
                and db_path and owner.get("database") == database_snapshot(db_path), _FUND_OWNER)

    def confirm(self, path):
        """After startup the successor may append valid events, never rewrite a debit or mark."""
        require(self.prefixes and self.current.get("database") == database_snapshot(path), _FUND_OWNER)
        observed = []
        try:
            with closing(sqlite3.connect(no_alias(path).as_uri() + "?mode=ro", uri=True, timeout=3)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute("BEGIN")
                deadline = time.monotonic() + 3
                connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                for key, count, digest in self.prefixes:
                    fund = connection.execute("SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?",
                                              (key,)).fetchone()
                    require(fund is not None, _FUND_LEDGER)
                    _, _, events = _fund_chain(connection, fund, datetime.now(timezone.utc))
                    prefix = events[:count]
                    actual = _fund_digest(prefix)
                    require(len(prefix) == count and actual == digest, _FUND_LEDGER)
                    observed.append((key, len(prefix), actual))
        except sqlite3.Error as error:
            raise Hold(_FUND_LEDGER) from error
        return _fund_digest(observed)


def pending_native_fund_handoff(connection, at, *, predecessor=None, transfer_receipt=None):
    """Carry only native obligations the successor can resume from the same PAPER book."""
    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
    from bs_instrument_contracts import aware_datetime
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ
    from rc6_fund_nav_history import business_date
    from rc6_fund_paper_runtime import NATIVE_PAPER_POLICY
    from scripts.porota_release import ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS
    from scripts.rc6_paper_deploy_preflight import MAX_OPEN_PER_FAMILY

    local = aware_datetime(at).astimezone(TZ)
    session = local.date()
    command_deadline = local + timedelta(seconds=ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS)
    window_error = "PAPER_EXIT_CONTINUITY_OPEN_FUND_WINDOW"

    def working_day(day, offset):
        try:
            return business_date(day, offset)
        except ValueError as error:
            raise Hold(window_error) from error

    require(session.year in ANIOS_AUDITADOS and command_deadline.year in ANIOS_AUDITADOS, window_error)
    fund_open = datetime.strptime(NATIVE_PAPER_POLICY["open_hhmm"], "%H:%M").time()
    business_today = es_dia_habil_operativo(session)
    transfer = predecessor is not None
    if transfer:
        require(isinstance(predecessor, NativeFundTransfer), _FUND_OWNER)
        predecessor.verify_owner(connection)
    else:
        # Without a verified successor retain the original quiet-window policy.
        before_open = local.time() < BYMA_PAPER_SPOT.regular_open
        if not business_today or before_open:
            session = working_day(local.date(), -1)
        if not business_today or before_open or command_deadline.date() != local.date():
            next_work = working_day(session, 1)
            first_work = min(datetime.combine(next_work, BYMA_PAPER_SPOT.regular_open, TZ)
                             - timedelta(minutes=45), datetime.combine(next_work, fund_open, TZ))
            require(command_deadline < first_work, window_error)
    connection.row_factory = sqlite3.Row
    liabilities = connection.execute("""SELECT * FROM paper_family_lifecycle
        WHERE family='FCI' AND state<>'REDEEMED' ORDER BY lifecycle_id LIMIT ?""",
        (MAX_OPEN_PER_FAMILY + 1,)).fetchall()
    require(0 < len(liabilities) <= MAX_OPEN_PER_FAMILY, "PAPER_EXIT_CONTINUITY_OPEN_FUND")
    require(len({fund["instrument"] for fund in liabilities}) == len(liabilities), _FUND_LEDGER)
    prefixes = []
    due_redemptions = prior_subscriptions = 0
    for fund in liabilities:
        state = fund["state"]
        # A marked holding has already crossed at least one valuation date.
        # It needs a verified IOL successor and the same cutoff guard as SETTLED.
        require(state in {"SUBSCRIBE_REQUESTED", "SETTLED", "REDEEM_REQUESTED"}
                or (state == "NAV_MARKED" and transfer), "PAPER_EXIT_CONTINUITY_OPEN_FUND")
        require(transfer or business_today or state == "SETTLED", window_error)
        entry, opened_at, events = _fund_chain(connection, fund, at)
        prefixes.append((fund["lifecycle_id"], len(events), _fund_digest(events)))
        policy = entry["paper_policy"]
        if state == "REDEEM_REQUESTED":
            request_day = aware_datetime(fund["updated_at"]).astimezone(TZ).date()
            days = entry["redemption_terms"]["business_days"]
            due = working_day(request_day, max(1, days))
            clock = datetime.strptime(policy["settlement_hhmm"], "%H:%M").time()
            if command_deadline >= datetime.combine(due, clock, TZ):
                # A due redemption is still an outstanding liability. Only the
                # worker may settle it after validating the exact dated NAV.
                require(transfer, window_error)
                due_redemptions += int(days == 1)
            continue
        require(transfer or opened_at.date() == session, "PAPER_EXIT_CONTINUITY_OPEN_FUND")
        if state == "SUBSCRIBE_REQUESTED":
            prior_subscriptions += int(opened_at.date() < local.date())
            continue
        earliest = working_day(opened_at.date(), policy["holding_horizon_business_days"])
        if transfer:
            # A settled holding must retain its opportunity to request redemption.
            # After cutoff, the next opening is the earliest possible request.
            cutoff = datetime.strptime(policy["cutoff_hhmm"], "%H:%M").time()
            if business_today and earliest <= local.date():
                require(not local < datetime.combine(local.date(), cutoff, TZ) <= command_deadline, window_error)
        else:
            require(command_deadline < datetime.combine(earliest, fund_open, TZ), window_error)
    if transfer and transfer_receipt is not None:
        predecessor.prefixes = tuple(prefixes)
        transfer_receipt.update(fund_handoff_policy="RC6_NATIVE_PAPER_JOURNAL_V1",
                                predecessor_attempt=predecessor.current["attempt"],
                                predecessor_source_sha=predecessor.current["source_sha"],
                                prior_date_subscriptions=prior_subscriptions,
                                native_events=sum(item[1] for item in prefixes),
                                native_ledger_sha256=_fund_digest(predecessor.prefixes),
                                due_within_handoff_t1=due_redemptions)
    return len(liabilities)


def _fund_handoff_counts(total, states):
    """NAV_MARKED is a revalued holding, never another subscription."""
    marked = states.get("NAV_MARKED", 0)
    settled = states.get("SETTLED", 0) + marked
    redeeming = states.get("REDEEM_REQUESTED", 0)
    pending = total - settled - redeeming
    require(pending >= 0 and (not states or pending == states.get("SUBSCRIBE_REQUESTED", 0)), _FUND_LEDGER)
    return {"pending_native_fund_subscriptions": pending,
            "pending_native_fund_redemptions": redeeming,
            "settled_native_fund_holdings": settled,
            "nav_marked_holdings_subset": marked}


def fi_admin_request(target=None, approval=None, plan=None):
    """An explicit, exact authorization; absence always uses ordinary deploy."""
    values = (target, approval, plan)
    if all(value in (None, "") for value in values):
        return None
    require(all(type(value) is str for value in values)
            and re.fullmatch(r"[0-9a-f]{64}", target)
            and re.fullmatch(r"[1-9][0-9]{0,19}", approval)
            and re.fullmatch(r"[0-9a-f]{64}", plan), "FI_ADMIN_REQUEST_INVALID")
    return {"target_sha256": target, "approval_comment_id": approval, "plan_sha256": plan}


def fi_admin_window(at):
    # CLOSED can also mean an unknown calendar or premarket. Neither is proof
    # of a completed session. Preserve a full command's time before preopen.
    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ, byma_paper_spot_phase
    from rc6_fund_nav_history import business_date
    from scripts.porota_release import ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS

    local = at.astimezone(TZ)
    day = local.date()
    require(day.year in ANIOS_AUDITADOS and es_dia_habil_operativo(day)
            and local.time() >= BYMA_PAPER_SPOT.regular_close
            and byma_paper_spot_phase(at) == "CLOSED", "FI_ADMIN_CLOSED_WINDOW_REQUIRED")
    try:
        next_day = business_date(day, 1)
    except ValueError as error:
        raise Hold("FI_ADMIN_CLOSED_WINDOW_REQUIRED") from error
    deadline = datetime.combine(next_day, BYMA_PAPER_SPOT.regular_open, TZ) - timedelta(minutes=45)
    require(next_day.year in ANIOS_AUDITADOS and
            local + timedelta(seconds=ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS) < deadline,
            "FI_ADMIN_CLOSED_WINDOW_REQUIRED")


@dataclass
class FiAdminCancellation:
    """Private exact-target plan, then commit only after actual retirement."""
    host: object
    predecessor: NativeFundTransfer
    request: dict
    paper_id: str = field(default=None, init=False, repr=False)
    authority: dict = field(default=None, init=False, repr=False)
    receipt: dict = field(default_factory=dict, init=False)

    def preflight(self, connection, *, pause_sql):
        from rc6_fixed_income_admin_cancel import plan_open_fi_admin_cancel

        now = datetime.now(timezone.utc)
        fi_admin_window(now)
        require(self.predecessor.stopped_host is None, "FI_ADMIN_ACTIVE_OWNER_REQUIRED")
        # Role inspections are individually bounded host commands, not SQL.
        # Keep the writer reservation, but don't spend the SQL deadline on
        # Docker daemon latency. No SQLite access is allowed in this block.
        with pause_sql():
            for role in runtime_roles(self.predecessor.current):
                state = self.host.check_role(self.predecessor.current, role)["State"]
                require(state.get("Running") is True and state.get("Restarting") is False,
                        "FI_ADMIN_ACTIVE_OWNER_REQUIRED")
        now = datetime.now(timezone.utc)
        fi_admin_window(now)
        self.predecessor.verify_owner(connection)
        connection.row_factory = sqlite3.Row
        rows = connection.execute("SELECT paper_id FROM paper_positions WHERE status='OPEN' LIMIT 2").fetchall()
        require(len(rows) == 1 and type(rows[0][0]) is str, "FI_ADMIN_EXACT_TARGET_REQUIRED")
        paper_id = rows[0][0]
        require(hashlib.sha256(paper_id.encode()).hexdigest() == self.request["target_sha256"]
                and (self.paper_id is None or self.paper_id == paper_id), "FI_ADMIN_EXACT_TARGET_REQUIRED")
        try:
            plan = plan_open_fi_admin_cancel(connection, paper_id, now.isoformat())
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            raise Hold("FI_ADMIN_PLAN_REJECTED") from error
        require(plan.get("plan_sha256") == self.request["plan_sha256"], "FI_ADMIN_PLAN_CHANGED")
        self.paper_id = paper_id
        self.authority = {"candidate_sha": self.predecessor.successor["source_sha"],
            "candidate_tree": self.predecessor.successor["source_tree"],
            "predecessor_sha": self.predecessor.current["source_sha"],
            "predecessor_tree": self.predecessor.current["source_tree"],
            "predecessor_attempt": self.predecessor.current["attempt"],
            "approval_comment_id": self.request["approval_comment_id"], "paper_id": paper_id,
            "plan_sha256": self.request["plan_sha256"]}
        self.receipt.update(self.request, state="PLAN_VALIDATED", real_orders_sent=0,
            policy="POROTA_FI_ADMIN_CANCEL_V1", count=1, market_sale_created=False, real_routes_used=[],
            predecessor_attempt=self.predecessor.current["attempt"],
            predecessor_source_sha=self.predecessor.current["source_sha"],
            predecessor_source_tree=self.predecessor.current["source_tree"])

    def apply(self, connection, *, fund_prefixes, pause_sql):
        from scripts.rc6_paper_deploy_preflight import EXPOSURES
        from rc6_fixed_income_admin_cancel import cancel_open_fi_position, validate_cancellation

        now = datetime.now(timezone.utc)
        fi_admin_window(now)
        require(connection.in_transaction and self.authority is not None, "FI_ADMIN_WRITER_REQUIRED")
        with pause_sql():
            for role in runtime_roles(self.predecessor.current):
                state = self.host.check_role(self.predecessor.current, role)["State"]
                require(state.get("Running") is False and state.get("Restarting") is False,
                        "FI_ADMIN_RETIREMENT_UNVERIFIED")
        now = datetime.now(timezone.utc)
        fi_admin_window(now)
        try:
            result = cancel_open_fi_position(connection, self.paper_id, now.isoformat(), self.authority,
                expected_plan_sha256=self.request["plan_sha256"])
            verified = validate_cancellation(connection, self.paper_id)
        except (ValueError, TypeError, KeyError, ArithmeticError) as error:
            raise Hold("FI_ADMIN_COMMIT_REJECTED") from error
        require(connection.in_transaction and result == verified and
                result.get("state") == "CANCELLED_ADMIN" and result.get("sell_simulated_created") is False and
                type(result.get("real_orders_sent")) is int and result["real_orders_sent"] == 0 and
                result.get("authority") == self.authority and result.get("plan_sha256") == self.request["plan_sha256"] and
                re.fullmatch(r"[0-9a-f]{64}", result.get("receipt_sha256", "")), "FI_ADMIN_RECEIPT_UNVERIFIED")
        for family, table, active in EXPOSURES:
            require(connection.execute(f"SELECT 1 FROM {table} WHERE status=? LIMIT 1", (active,)).fetchone() is None,
                    f"PAPER_EXIT_CONTINUITY_OPEN_{family.upper()}")
        # The ON cancellation is not a fund reversal. The FCI owner checks
        # above provide complete prefixes; matching them here proves no
        # mutation before commit (successor startup can append its own events).
        observed = []
        for key, count, digest in fund_prefixes:
            fund = connection.execute("SELECT * FROM paper_family_lifecycle WHERE lifecycle_id=?", (key,)).fetchone()
            require(fund is not None, _FUND_LEDGER)
            _, _, events = _fund_chain(connection, fund, now)
            require(len(events) == count and _fund_digest(events) == digest, _FUND_LEDGER)
            observed.append(key)
        active_funds = connection.execute("SELECT COUNT(*) FROM paper_family_lifecycle "
                                          "WHERE family='FCI' AND state<>'REDEEMED'").fetchone()[0]
        require(active_funds == len(observed), _FUND_LEDGER)
        connection.commit()
        self.receipt.update(state="CANCELLED_ADMIN", receipt_sha256=result["receipt_sha256"],
            writer_reserved_through_retire=True, fund_prefixes_unchanged_at_commit=True,
            cancelled_at=now.isoformat(), market_sale_created=False, real_orders_sent=0)

    def confirm(self, path):
        from rc6_fixed_income_admin_cancel import validate_cancellation

        with closing(sqlite3.connect(no_alias(path).as_uri() + "?mode=ro", uri=True, timeout=3)) as connection:
            connection.row_factory = sqlite3.Row
            deadline = time.monotonic() + 3
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            connection.execute("BEGIN")
            try:
                verified = validate_cancellation(connection, self.paper_id)
            except (ValueError, TypeError, KeyError, ArithmeticError) as error:
                raise Hold("FI_ADMIN_RECEIPT_UNVERIFIED") from error
            require(verified.get("receipt_sha256") == self.receipt.get("receipt_sha256"), "FI_ADMIN_RECEIPT_UNVERIFIED")
        self.receipt["verified_after_start"] = True


def verify_committed_fi_admin(path, receipt):
    """Reconcile a historical admin receipt without reapplying cancellation."""
    from rc6_fixed_income_admin_cancel import validate_cancellation

    require(isinstance(receipt, dict) and receipt.get("state") == "CANCELLED_ADMIN" and
            receipt.get("writer_reserved_through_retire") is True and
            receipt.get("market_sale_created") is False and
            type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0 and
            CID.fullmatch(str(receipt.get("receipt_sha256", ""))), "FI_ADMIN_RECEIPT_UNVERIFIED")
    try:
        with closing(sqlite3.connect(no_alias(path).as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            deadline = time.monotonic() + 3
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            rows = db.execute("SELECT paper_id FROM paper_fi_admin_cancellations WHERE receipt_sha256=? LIMIT 2",
                              (receipt["receipt_sha256"],)).fetchall()
            require(len(rows) == 1 and hashlib.sha256(rows[0][0].encode()).hexdigest() == receipt.get("target_sha256"),
                    "FI_ADMIN_RECEIPT_UNVERIFIED")
            verified = validate_cancellation(db, rows[0][0])
            authority = verified.get("authority", {})
            require(verified.get("receipt_sha256") == receipt["receipt_sha256"] and
                    verified.get("plan_sha256") == receipt.get("plan_sha256") and
                    authority.get("approval_comment_id") == receipt.get("approval_comment_id") and
                    authority.get("predecessor_attempt") == receipt.get("predecessor_attempt") and
                    authority.get("predecessor_sha") == receipt.get("predecessor_source_sha") and
                    authority.get("predecessor_tree") == receipt.get("predecessor_source_tree"),
                    "FI_ADMIN_RECEIPT_UNVERIFIED")
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError, ArithmeticError) as exc:
        raise Hold("FI_ADMIN_RECEIPT_UNVERIFIED") from exc
    return dict(receipt)


def guard_fi_admin_recovery(failed, admin):
    """Do not turn our own incomplete administrative stop into a recovery bypass."""
    if admin is not None and admin.receipt.get("state") != "CANCELLED_ADMIN":
        failed["fix_forward_ready"] = False
        failed["fi_admin_recovery"] = {**admin.request, "state": "ADMIN_COMMIT_UNVERIFIED",
            "requires": "READ_ONLY_RCA_AND_EXACT_FIX_FORWARD"}


@contextmanager
def paper_exit_handoff(path, database, *, allow_native_fund_handoff=False, carried_by_state=None,
                       read_only=False, predecessor=None, transfer_receipt=None, fi_admin=None):
    """Check exit liabilities, reserving the writer for the actual handoff."""
    from scripts.rc6_paper_deploy_preflight import EXPOSURES

    path = no_alias(path)
    try:
        mode = "ro" if read_only else "rw"
        connection = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=3)
    except sqlite3.Error as exc:
        raise paper_exit_sqlite_hold(exc, "CONNECT") from exc
    with closing(connection):
        pending_funds = 0
        try:
            # At cutover, reserve the writer so a late entry cannot commit
            # between the exposure check and retiring its owner.
            stage = "BEGIN_READ" if read_only else "BEGIN_WRITE"
            if fi_admin is not None:
                connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("BEGIN" if read_only else "BEGIN IMMEDIATE")
            stage = "DATABASE_IDENTITY"
            require(database_snapshot(path) == database, "DATABASE_CHANGED_IDENTITY")
            stage = "SET_PROGRESS_HANDLER"
            deadline = time.monotonic() + 3
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            @contextmanager
            def pause_sql():
                # Only bounded, strictly non-SQL Docker role inspections use
                # this. Advance by elapsed host work, not a fresh 3s per query.
                # The outer host-command timeout remains unchanged.
                nonlocal deadline
                started = time.monotonic()
                try:
                    yield
                finally:
                    deadline += time.monotonic() - started
            # A stopped observer already had a separate fix-forward path for
            # spot, repos and futures. Keep that path, but never skip verification
            # of outstanding native debits or release the writer before retire.
            stage = "STOPPED_OWNER"
            recovering = isinstance(predecessor, NativeFundTransfer) and predecessor.confirm_stopped()
            if fi_admin is not None:
                stage = "FI_ADMIN_PLAN"
                require(not recovering and isinstance(fi_admin, FiAdminCancellation)
                        and fi_admin.predecessor is predecessor and allow_native_fund_handoff,
                        "FI_ADMIN_ACTIVE_OWNER_REQUIRED")
                fi_admin.preflight(connection, pause_sql=pause_sql)
            if not recovering:
                stage = "NON_FCI_EXPOSURE"
                for family, table, active in EXPOSURES:
                    # The exact one verified target is not ignored: it is
                    # committed atomically only after the predecessor retires.
                    if fi_admin is not None and family == "spot":
                        continue
                    row = connection.execute(f"SELECT 1 FROM {table} WHERE status=? LIMIT 1", (active,)).fetchone()
                    require(row is None, f"PAPER_EXIT_CONTINUITY_OPEN_{family.upper()}")
            stage = "FUND_DISCOVERY"
            fund = connection.execute("SELECT 1 FROM paper_family_lifecycle "
                                      "WHERE family='FCI' AND state<>'REDEEMED' LIMIT 1").fetchone()
            if fund is not None:
                require(allow_native_fund_handoff, "PAPER_EXIT_CONTINUITY_OPEN_FUND")
                stage = "FUND_NATIVE_HANDOFF"
                pending_funds = pending_native_fund_handoff(connection, datetime.now(timezone.utc),
                                                           predecessor=predecessor, transfer_receipt=transfer_receipt)
                if recovering and transfer_receipt is not None:
                    transfer_receipt["stopped_observer_rechecked"] = True
                if carried_by_state is not None:
                    stage = "FUND_STATE_COUNTS"
                    carried_by_state.update(connection.execute(
                        "SELECT state,COUNT(*) FROM paper_family_lifecycle "
                        "WHERE family='FCI' AND state<>'REDEEMED' GROUP BY state"))
            elif recovering:
                pending_funds = None  # No transfer. Never assert a flat non-FCI book here.
        except sqlite3.Error as exc:
            raise paper_exit_sqlite_hold(exc, stage) from exc
        yield pending_funds
        if fi_admin is not None and not read_only:
            try:
                deadline = time.monotonic() + 3
                fi_admin.apply(connection, fund_prefixes=predecessor.prefixes, pause_sql=pause_sql)
            except sqlite3.Error as exc:
                raise paper_exit_sqlite_hold(exc, "FI_ADMIN_COMMIT") from exc


def required_free_bytes(release):
    members = release["members"]
    return (members["porota-predeploy-image.tar.gz"]["bytes"] + 2 * release["image_size_bytes"] +
            2 * members["porota-deploy-bundle-v2.tgz"]["bytes"] + 2147483648)


def image_present(docker, image_id):
    ids = docker.call("image", "ls", "--all", "--quiet", "--no-trunc").splitlines()
    require(all(IMAGE_ID.fullmatch(value) for value in ids), "IMAGE_INVENTORY_UNVERIFIED")
    return image_id in ids


def remove_unreferenced_image(docker, image_id):
    require(IMAGE_ID.fullmatch(image_id), "IMAGE_ID_INVALID")
    for cid in docker.call("container", "ls", "--all", "--quiet", "--no-trunc").splitlines():
        require(CID.fullmatch(cid), "CONTAINER_ID_INVALID")
        rows = decode(docker.call("container", "inspect", cid))
        require(isinstance(rows, list) and len(rows) == 1 and isinstance(rows[0], dict) and
                IMAGE_ID.fullmatch(str(rows[0].get("Image", ""))), "IMAGE_REFERENCE_UNVERIFIED")
        if rows[0]["Image"] == image_id:
            return "RETAINED_REFERENCED"
    # Docker rechecks references and aliases atomically; never force or prune.
    docker.call("image", "rm", image_id)
    return "REMOVED_UNREFERENCED"


def classify_runtime(row, *, now, started, provider="PPI"):
    require(isinstance(row, dict) and row.get("mode") == "PRODUCTION_PAPER" and
            type(row.get("real_orders_sent")) is int and row["real_orders_sent"] == 0,
            "PAPER_RUNTIME_SAFETY")
    def fresh(value, seconds):
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return stamp.tzinfo is not None and 0 <= (now - stamp).total_seconds() <= seconds
        except (ValueError, TypeError):
            return False
    try:
        heartbeat = datetime.fromisoformat(str(row.get("heartbeat_at")).replace("Z", "+00:00"))
        new_heartbeat = heartbeat.tzinfo is not None and heartbeat >= started
    except (ValueError, TypeError):
        new_heartbeat = False
    if not fresh(row.get("heartbeat_at"), 120) or not new_heartbeat:
        return {"status": "PENDING", "source_alert": "NO_VERIFICADO"}
    auth, process = row.get("ppi_auth"), row.get("process_state")
    if provider == "IOL_REST":
        require(auth == "NOT_ATTEMPTED", "IOL_RELEASE_PPI_ACCESS_DETECTED")
        phase = row.get("session_state")
        if ((process, phase) in {("WAITING_MARKET", "MARKET_CLOSED"), ("READY_PREOPEN", "PREOPEN"),
                                  ("RUNNING", "MARKET_OPEN")}):
            stale = phase == "MARKET_OPEN" and not fresh(row.get("last_market_data_at"), 300)
            return {"status": "READY", "source_alert": "AMBER_IOL_MARKET_DATA_STALE" if stale else "NONE"}
        if process == "DEGRADED" and phase == "MARKET_OPEN":
            detail = str(row.get("detail", ""))
            cycle = r" instrumentos actualizados de \d+ elegibles; rotación activa; operaciones solo simuladas\."
            if re.fullmatch(r"0/\d+" + cycle, detail):
                return {"status": "READY", "source_alert": "AMBER_IOL_NO_QUALIFIED_MARKET_DATA"}
            # The scanner deliberately stops entry evaluation when its read budget
            # is exhausted. Postflight still verifies the live Gateway and roles.
            deferred = re.fullmatch(
                r"(?:IOL_GATEWAY_RATE_HOLD|IOL_HTTP_429): observación sin nuevas aperturas PAPER\. "
                r"(\d+)/(\d+)" + cycle, detail)
            if deferred and int(deferred[1]) < int(deferred[2]):
                return {"status": "READY", "source_alert": "AMBER_IOL_READ_LIMIT"}
        if process == "STARTING" or (process == "DEGRADED" and phase in {
                "BOOT_COMMAND", "BOOT_CALENDAR", "BOOT_IOL_GATEWAY", "BOOT_IOL_GATEWAY_IDENTITY"}):
            return {"status": "PENDING", "source_alert": "NO_VERIFICADO"}
        if process == "DEGRADED" and str(row.get("detail", "")).startswith("Gateway IOL REST"):
            return {"status": "PENDING", "source_alert": "NO_VERIFICADO"}
        raise Hold("IOL_RUNTIME_UNCLASSIFIED_DEGRADED")
    if process in {"RUNNING", "WAITING_MARKET", "READY_PREOPEN"} and auth == "OK":
        stale = row.get("session_state") == "MARKET_OPEN" and not fresh(row.get("last_market_data_at"), 300)
        return {"status": "READY", "source_alert": "AMBER_PPI_MARKET_DATA_STALE" if stale else "NONE"}
    if process == "DEGRADED" and auth in {"ERROR", "COOLDOWN"} and str(row.get("detail", "")).startswith((
            "Login fallo:", "PPI en espera de reintento;", "Login local bloqueado por interlock")):
        return {"status": "READY", "source_alert": "AMBER_PPI_LOGIN_UNAVAILABLE"}
    # With zero PIT/READY identities the scanner intentionally makes no
    # tradable Current/Book round. Its precise 0/0 observation is DEGRADED
    # as a *data* source, despite the live clock and successful PPI login.
    # Permit the container lifecycle to validate with an explicit amber
    # source alert. This is never PAPER instrument READY or order admission.
    # No other DEGRADED/OK signature (failed GET, caucion ledger, route block)
    # may evade the blocking postflight gate.
    if (process == "DEGRADED" and auth == "OK" and row.get("session_state") == "MARKET_OPEN"
            and row.get("detail") ==
            "0/0 instrumentos actualizados de 0 elegibles; rotación activa; operaciones solo simuladas."):
        return {"status": "READY", "source_alert": "AMBER_PPI_NO_READY_INSTRUMENTS"}
    boot = row.get("session_state") in {
        "BOOT_COMMAND", "BOOT_CALENDAR", "BOOT_PPI_SECRET", "BOOT_PPI_CLIENT", "BOOT_PPI_LOGIN"}
    if (process == "STARTING" and auth in {"OK", "NOT_ATTEMPTED", "COOLDOWN"}) or (
            boot and process == "DEGRADED" and auth == "NOT_ATTEMPTED"):
        return {"status": "PENDING", "source_alert": "NO_VERIFICADO"}
    raise Hold("RUNTIME_UNCLASSIFIED_DEGRADED")


def controller_roles(provider, *, shadow_isolated=False):
    roles = IOL_CONTROLLER_CHILDREN if provider == "IOL_REST" else CONTROLLER_CHILDREN
    return tuple(role for role in roles if role != "dynamic_shadow") if shadow_isolated else roles


def fixed_income_sale_evidence(value):
    """Typed public signer coordinates; never export key material or errors."""
    if not isinstance(value, dict):
        return None
    if (not isinstance(value.get("state"), str) or not isinstance(value.get("model"), str)
            or value.get("state") not in {"ACTIVE_PAPER", "SIGNER_PENDING"}
            or value.get("model") not in {"NORMALIZED_HISTORICAL_PPI_VN",
                "VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS", "RELEASE_REVIEWED_IOL_REST_VN"}):
        return None
    variants, pid, key = (value.get(name) for name in ("variants", "signer_pid", "signer_key_sha256"))
    if ((variants is not None and (type(variants) is not int or variants < 0))
            or (pid is not None and (type(pid) is not int or pid <= 0))
            or (key is not None and (not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key)))
            or any(not isinstance(value.get(name), str) or not re.fullmatch(r"[0-9a-f]{64}", value[name])
                   for name in ("release_sha256", "policy_sha256"))):
        return None
    return {name: value.get(name) for name in ("state", "model", "variants", "release_sha256",
                "policy_sha256", "signer_key_sha256", "signer_pid")}


def read_controller_health(path, *, provider="PPI", shadow_isolated=False):
    """Observe bounded controller evidence and live child PIDs inside its container."""
    try:
        health = decode(read_regular(path))
    except (OSError, Hold):
        return None
    if not isinstance(health, dict) or not isinstance(health.get("children"), dict):
        return None
    result = {key: health.get(key) for key in (
        "schema", "source_sha", "candidate_tree_sha", "recorded_at", "market_provider")}
    sale = fixed_income_sale_evidence(health.get("fixed_income_sale"))
    if sale is not None:
        result["fixed_income_sale"] = sale
    roles = controller_roles(provider, shadow_isolated=shadow_isolated)
    result["roles_match"] = set(health["children"]) == set(roles)
    result["children"] = {}
    for name in roles:
        child = health["children"].get(name)
        if not isinstance(child, dict):
            continue
        pid = child.get("pid")
        alive = False
        if type(pid) is int and pid > 0:
            try:
                with open(f"/proc/{pid}/stat", encoding="ascii") as process:
                    state = process.read(4096).rsplit(") ", 1)[1].split()[0]
                alive = state in {"R", "S", "D", "I"}
            except (OSError, UnicodeError, IndexError):
                pass
        result["children"][name] = {key: child.get(key) for key in ("state", "pid", "started_at")}
        result["children"][name]["alive"] = alive
    return result


def classify_controller(health, *, source_sha, source_tree, now, started, expected_sale=None, provider="PPI",
                        shadow_isolated=False):
    """Startup may retain an older file; only fresh current live children pass."""
    def pending(reason, **details):
        return {"status": "PENDING", "reason": reason, **details}
    def current_stamp(value):
        try:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return stamp if stamp.tzinfo is not None and started <= stamp <= now else None
        except (ValueError, TypeError):
            return None
    if not isinstance(health, dict) or health.get("schema") != "rc6.runtime-child-health.v1":
        return pending("CONTROLLER_HEALTH_UNAVAILABLE")
    if health.get("source_sha") != source_sha or health.get("candidate_tree_sha") != source_tree:
        return pending("CONTROLLER_SOURCE_MISMATCH")
    if health.get("market_provider", "PPI") != provider:
        return pending("CONTROLLER_PROVIDER_MISMATCH")
    stamp = current_stamp(health.get("recorded_at"))
    if stamp is None or (now - stamp).total_seconds() > 120:
        return pending("CONTROLLER_HEALTH_STALE")
    children = health.get("children")
    roles = controller_roles(provider, shadow_isolated=shadow_isolated)
    if health.get("roles_match") is not True or not isinstance(children, dict) or set(children) != set(roles):
        return pending("CONTROLLER_CHILD_ROLES_MISMATCH")
    waiting = []
    pids = set()
    for name in roles:
        child = children[name]
        if not isinstance(child, dict):
            waiting.append(name)
            continue
        pid = child.get("pid")
        child_started = current_stamp(child.get("started_at"))
        if (child.get("state") != "RUNNING" or type(pid) is not int or pid <= 0 or pid in pids or
                child.get("alive") is not True or child_started is None or child_started > stamp):
            waiting.append(name)
        if type(pid) is int:
            pids.add(pid)
    if waiting:
        return pending("CONTROLLER_CHILDREN_NOT_RUNNING", children=sorted(waiting))
    result = {"status": "READY", "entrypoint": "bv_paper_runtime.py", "recorded_at": stamp.isoformat(),
              "source_sha": source_sha, "source_tree": source_tree, "children": sorted(children)}
    sale = fixed_income_sale_evidence(health.get("fixed_income_sale"))
    if sale is not None:
        result["fixed_income_sale"] = sale
        result["fixed_income_sale_scope"] = "SIGNER_ONLY_INSTRUMENT_SOURCE_NOT_ATTESTED"
    if expected_sale is not None:
        expected_model = expected_sale.get("model", "NORMALIZED_HISTORICAL_PPI_VN") if isinstance(expected_sale, dict) else None
        models = ({"VERSIONED_IOL_INTRADAY_PAPER_ASSUMPTIONS", "RELEASE_REVIEWED_IOL_REST_VN"}
                  if provider == "IOL_REST" else {"NORMALIZED_HISTORICAL_PPI_VN"})
        if (sale is None or not expected_sale or not isinstance(expected_model, str) or expected_model not in models
                or sale.get("state") != "ACTIVE_PAPER"
                or sale.get("model") != expected_model
                or sale.get("signer_pid") != children["exit_reader"]["pid"]
                or not re.fullmatch(r"[0-9a-f]{64}", str(sale.get("signer_key_sha256") or ""))
                or any(sale.get(key) != expected_sale.get(key) for key in (
                    "release_sha256", "policy_sha256", "variants"))):
            return pending("FI_PAPER_SALE_ACTIVATION_PENDING", fixed_income_sale=sale)
    return result


def validate_container(item, *, role, image_id, source_sha, source_tree, attempt, root, operator=None,
                       market_provider="PPI", attempts=None, shadow_isolated=False):
    require(role in (CPU_SHARES if shadow_isolated else ROLES) and isinstance(item, dict), "CONTAINER_SCOPE")
    config = item.get("Config") or {}
    labels = config.get("Labels") or {}
    require(labels.get(PROJECT) == "rc6" and labels.get("io.porota.role") == role and
            labels.get("io.porota.attempt") == attempt and
            item.get("Name") == f"/porota-rc6-{role}-{attempt}" and
            CID.fullmatch(str(item.get("Id", ""))), "CONTAINER_SCOPE")
    require(item.get("Image") == image_id and config.get("Image") == image_id,
            "RUNTIME_IMAGE_MISMATCH")
    command = list(SHADOW_COMMAND) if role == "shadow" else (
        ["python", "o_dashboard.py"] if role == "dashboard" else ["python", "bv_paper_runtime.py"])
    require(config.get("User") == "0:0" and not config.get("Entrypoint") and
            config.get("WorkingDir") == "/app" and
            config.get("Cmd") == command,
            "RUNTIME_COMMAND_MISMATCH")
    env = parse_env("\n".join(config.get("Env", [])))
    require(env.get("POROTA_BUILD_SHA") == source_sha and env.get("POROTA_CANDIDATE_TREE_SHA") == source_tree,
            "RUNTIME_SOURCE_MISMATCH")
    require(env.get("PAPER_V17_DB_PATH") == "/app/data/paper_v17/observer_v17.db" and
            env.get("DASHBOARD_OPERATION_MODE") == "PRODUCTION_PAPER" and
            env.get("EXECUTION_MODE") == "SIMULATION" and env.get("REAL_ORDER_CAPABILITY") == "BLOCKED",
            "RUNTIME_PAPER_CONFIG")
    require(role == "observer" or "POROTA_FI_HISTORICAL_PAPER_SALE" not in env,
            "RUNTIME_FI_SALE_ROLE_BOUNDARY")
    require(env.get(SHADOW_ISOLATED_ENV) == ("1" if shadow_isolated and role == "observer" else None),
            "RUNTIME_SHADOW_OWNER_MISMATCH")
    require(market_provider in {"PPI", "IOL_REST"} and env.get(MARKET_PROVIDER_ENV, "PPI") == market_provider,
            "RUNTIME_MARKET_PROVIDER_MISMATCH")
    if market_provider == "IOL_REST":
        require(_validate_archive_environment(env, source_sha=source_sha, source_tree=source_tree,
                                              image_id=image_id, attempt=attempt) and
                {"IOL_USERNAME", "IOL_PASSWORD"}.isdisjoint(env) and
                env.get("POROTA_IOL_REST_CONFIG") == (IOL_CREDENTIAL_MOUNT if role == "observer" else None),
                "RUNTIME_PROVIDER_CREDENTIALS_BOUNDARY")
    if role == "shadow":
        require(not any(key.startswith(("IOL_", "TELEGRAM_", "DASHBOARD_ACCESS_", "SESSION_", "COOKIE_"))
                        for key in env) and "POROTA_IOL_REST_CONFIG" not in env,
                "SHADOW_CREDENTIAL_BOUNDARY")
    settings = item.get("HostConfig") or {}
    network_mode = settings.get("NetworkMode", "")
    require(settings.get("ReadonlyRootfs") is True and settings.get("Privileged") is False and
            settings.get("CapDrop") == ["ALL"] and not settings.get("CapAdd") and
            any(value in {"no-new-privileges", "no-new-privileges:true"}
                for value in settings.get("SecurityOpt", [])) and
            (network_mode == "none" if role == "shadow" else
             network_mode not in {"host", "none"} and not str(network_mode).startswith("container:")) and
            settings.get("PidMode", "") != "host" and
            0 < settings.get("PidsLimit", 0) <= 512,
            "RUNTIME_ISOLATION")
    if shadow_isolated:
        require(settings.get("Init") is True and settings.get("CpuShares") == CPU_SHARES[role] and
                all(settings.get(key, 0) == 0 for key in ("Memory", "NanoCpus", "CpuQuota")) and
                not settings.get("CpusetCpus"), "RUNTIME_RESOURCE_POLICY")
    else:
        require(0 < settings.get("Memory", 0) <= 2 * 1024**3 and
                0 < settings.get("NanoCpus", 0) <= 2_000_000_000, "RUNTIME_ISOLATION")
    expected = {"/app/data": (str(root / "data"), True), "/app/operator": (str(operator), False)}
    if role == "observer" and market_provider == "IOL_REST":
        expected[IOL_CREDENTIAL_MOUNT] = (str(attempts / attempt / IOL_CREDENTIALS_FILE), False)
    elif role == "observer":
        expected["/run/secrets/ppi_production.json"] = (str(root / ".secrets/ppi_production.json"), False)
    mounts = item.get("Mounts", [])
    binds = [m for m in mounts if m.get("Type") == "bind"]
    tmpfs_sizes = {"/tmp": 128 * 1024**2, "/home/botuser/.cache": 64 * 1024**2,
                   "/home/botuser/.config": 16 * 1024**2}
    require(len(binds) == len(expected) and {m.get("Destination") for m in binds} == set(expected) and all(
        m.get("Type") == "bind" and m.get("Destination") in expected and
        (m.get("Source"), m.get("RW")) == expected[m["Destination"]] for m in binds) and
        all(m.get("Type") == "bind" or m.get("Type") == "tmpfs" and
            m.get("Destination") in tmpfs_sizes for m in mounts),
        "RUNTIME_STORAGE_MISMATCH")
    tmpfs = settings.get("Tmpfs") or {}
    require(set(tmpfs) == set(tmpfs_sizes), "RUNTIME_TMPFS_BOUNDARY")
    for destination, options in tmpfs.items():
        flags = set(str(options).split(","))
        sizes = [re.fullmatch(r"size=(\d+)([kKmMgG]?)(?:[bB])?", flag) for flag in flags if flag.startswith("size=")]
        require({"rw", "noexec", "nosuid"} <= flags and not {"exec", "suid"} & flags and
                len(sizes) == 1 and sizes[0] is not None, "RUNTIME_TMPFS_BOUNDARY")
        size = sizes[0]
        require(int(size.group(1)) * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[size.group(2).lower()] ==
                tmpfs_sizes[destination], "RUNTIME_TMPFS_BOUNDARY")
    ports = settings.get("PortBindings") or {}
    require(ports == ({"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8000"}]}
                      if role == "dashboard" else {}), "RUNTIME_PORT_BOUNDARY")
    require(role == "shadow" or not (item.get("State") or {}).get("OOMKilled"), "RUNTIME_OOM")
    return item["Id"]


def observe_iol_owner(database):
    from rc6_iol_market_gateway import IOLGatewayClient, iol_gateway_socket_path
    from rc6_readonly_unix_transport import ReadOnlyUnixFeedServer, SharedFeedUnavailable

    try:
        owner = IOLGatewayClient(socket_path=iol_gateway_socket_path(database), timeout_seconds=1).owner_status()
    except SharedFeedUnavailable:
        return None
    registered = {}
    for role in ("scanner", "exit_reader"):
        child = owner.get("registered_clients", {}).get(role, {})
        pid = child.get("pid")
        tick = child.get("proc_starttime")
        if (type(pid) is not int or pid <= 0 or not isinstance(tick, str) or
                ReadOnlyUnixFeedServer.process_starttime(pid) != tick):
            return None
        registered[role] = pid
    configured = owner.get("trade_stream_configured")
    if "trade_stream_configured" not in owner:
        configured = owner.get("trade_stream_state") in {
            "WAITING_FOR_SCANNER", "CONNECTING", "SUBSCRIBED", "WAITING_FOR_RECONNECT"}
    budget = owner.get("wire_budget", {})
    return {"owner_pid": owner["owner_pid"], "registered": registered,
            "authenticated": owner.get("authenticated") is True, "wire_attempts": owner.get("wire_attempts"),
            "trade_stream_configured": configured is True,
            "reads_per_minute": budget.get("capacity_per_minute"), "rate_mode": budget.get("rate_mode"),
            "initial_reads_per_minute": budget.get("initial_calls_per_minute"),
            "rate_reason": budget.get("rate_reason"), "rate_changes_total": budget.get("rate_changes_total"),
            "collector_slots_per_minute": budget.get("collector_slots_per_minute", 0)}


def validate_iol_rate_receipt(document, owner):
    effective = owner.get("reads_per_minute")
    initial = owner.get("initial_reads_per_minute")
    mode, configured = document.get("iol_read_rate_mode"), document.get("iol_reads_per_minute")
    valid = type(effective) is int and effective > 0
    if mode == "AUTO":
        valid = (valid and owner.get("rate_mode") == mode and configured is None
                 and type(initial) is int and initial > 0)
    elif mode == "FIXED":
        valid = (valid and owner.get("rate_mode") == mode and type(configured) is int
                 and type(initial) is int and initial == configured == effective)
    else:
        # Pre-AUTO physical manifests used the numerical field as a fixed rate.
        valid = valid and mode is None and type(configured) is int and effective == configured
    require(valid, "IOL_RUNTIME_READ_BUDGET_MISMATCH")


def observe_shadow_process():
    """Identify the exact reader in its own PID namespace, below Docker's init."""
    proc = Path("/proc")
    try:
        children = (proc / "1/task/1/children").read_text(encoding="ascii").split()
    except OSError:
        children = []
    command = tuple(arg.encode() for arg in SHADOW_COMMAND)
    for pid in ("1", *children):
        try:
            with (proc / pid / "cmdline").open("rb") as stream:
                argv = tuple(stream.read(256).rstrip(b"\0").split(b"\0"))
            if argv != command:
                continue
            fields = (proc / pid / "stat").read_text(encoding="ascii").rsplit(") ", 1)[1].split()
            if fields[0] not in {"R", "S", "D", "I"}:
                continue
            age = time.clock_gettime(time.CLOCK_BOOTTIME) - int(fields[19]) / os.sysconf("SC_CLK_TCK")
            started = datetime.now(timezone.utc) - timedelta(seconds=max(age, 0))
            return {"pid": int(pid), "pid_alive": True, "state": "RUNNING",
                    "started_at": started.isoformat(), "start_ticks": int(fields[19])}
        except (OSError, ValueError, IndexError):
            continue
    return {}


def observe_shadow_parked(root, worker, source_sha, source_tree, *, at=None):
    """Bound live no-session proof to the current SHADOW process, never CURRENT."""
    from rc6_shadow_runtime.daily_work import read_parked
    at = at or datetime.now(timezone.utc)
    try:
        started = datetime.fromisoformat(worker["started_at"])
        pid = worker["pid"]
        if (worker.get("pid_alive") is not True or worker.get("state") != "RUNNING"
                or type(pid) is not int or pid <= 0 or started.tzinfo is None):
            raise ValueError("SHADOW_WORKER_UNVERIFIED")
        receipt = read_parked(root, source_sha, source_tree, at)
        heartbeat = datetime.fromisoformat(receipt["observed_at"])
        if (not started <= heartbeat <= at or receipt.get("worker_pid") != pid
                or type(receipt.get("worker_start_ticks")) is not int
                or (worker.get("start_ticks") is not None
                    and receipt["worker_start_ticks"] != worker["start_ticks"])):
            raise ValueError("SHADOW_PARKED_RECEIPT_NOT_FROM_CURRENT_WORKER")
        return {**receipt, "worker_started_at": started.isoformat(), "learning_validated": False}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return {"state": "NO_VERIFICADO", "reason": "SHADOW_PARKED_RECEIPT_UNVERIFIED"}


def current_shadow_parked(root, source_sha, source_tree):
    """Probe within the installed container's PID namespace; fence restart races."""
    before = observe_shadow_process()
    receipt = observe_shadow_parked(root, before, source_sha, source_tree)
    after = observe_shadow_process()
    if (receipt.get("state") != "PARKED_NOT_DUE"
            or type(before.get("start_ticks")) is not int
            or before.get("pid") != after.get("pid")
            or before.get("start_ticks") != after.get("start_ticks")):
        return {"state": "NO_VERIFICADO", "reason": "SHADOW_PARKED_RECEIPT_UNVERIFIED"}
    return receipt


def classify_shadow_parked(receipt, previous, *, root, source_sha, source_tree, now, started):
    """Two advancing calendar/custody-verified heartbeats from the exact worker."""
    from rc6_shadow_runtime.daily_work import parked_expected, read_parked, read_prior_safety
    from co_market_sessions_hf6 import TZ
    pending = {"status": "PENDING", "reason": "SHADOW_PARKED_RECEIPT_UNVERIFIED"}
    try:
        observed = datetime.fromisoformat(receipt["observed_at"])
        worker_started = datetime.fromisoformat(receipt["worker_started_at"])
        expected_reason = parked_expected(root, now)
        # Independently re-read the canonical bounded receipt on the host.
        # A concurrent next heartbeat can race this comparison; retry, never
        # accept a stale/mismatched or already expired observation.
        canonical = read_parked(root, source_sha, source_tree, now)
        if (expected_reason not in {"NO_TRADING_SESSION", "POSTCLOSE_NOT_DUE", "DAILY_BATCH_COMPLETE"}
                or parked_expected(root, observed) != expected_reason
                or any(receipt.get(key) != value for key, value in canonical.items())
                or receipt.get("schema") != "rc6.shadow-parked.v1"
                or receipt.get("state") != "PARKED_NOT_DUE" or receipt.get("reason") != expected_reason
                or receipt.get("source_sha") != source_sha or receipt.get("candidate_tree_sha") != source_tree
                or receipt.get("session_date_ar") != now.astimezone(TZ).date().isoformat()
                or receipt.get("source_freshness_renewed") is not False
                or receipt.get("learning_validated") is not False
                or type(receipt.get("provider_requests")) is not int or receipt["provider_requests"] != 0
                or type(receipt.get("real_orders_sent")) is not int or receipt["real_orders_sent"] != 0
                or receipt.get("real_routes") != "NOT_CALLED"
                or type(receipt.get("worker_pid")) is not int or receipt["worker_pid"] <= 0
                or type(receipt.get("worker_start_ticks")) is not int or receipt["worker_start_ticks"] <= 0
                or not started <= observed <= now or not worker_started <= observed
                or not 0 <= (now - observed).total_seconds() <= 90):
            return pending
        if (previous is not None and all(receipt[key] == previous.get(key) for key in
                ("session_date_ar", "reason", "worker_pid", "worker_start_ticks", "source_sha", "candidate_tree_sha"))):
            previous_at = datetime.fromisoformat(previous["observed_at"])
            if observed > previous_at:
                prior = read_prior_safety(root, now)
                safety_gate = {"PRIOR_UNSAFE_OBSERVATION": "BLOCKED",
                               "PRIOR_SAFE_OBSERVATION": "PRIOR_ZERO_OBSERVED",
                               "PRIOR_SAFETY_UNKNOWN": "NO_VERIFICADO",
                               "NO_PRIOR_RECEIPT": "NOT_APPLICABLE"}[prior["state"]]
                return {"status": "READY", "acceptance_mode": "PARKED_NOT_DUE",
                        "heartbeat_count": 2, "first_heartbeat": previous["observed_at"],
                        "receipt": receipt, "source_freshness_renewed": False,
                        "learning_validated": False, "prior_safety": prior,
                        "prior_safety_gate": safety_gate}
            if observed < previous_at:
                return pending
        return {"status": "PENDING", "reason": "SHADOW_PARKED_SECOND_HEARTBEAT_REQUIRED",
                "receipt": receipt}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        return pending


def observe_paper_selector(database, controller):
    """Bounded operational receipt from the distinct current PAPER child."""
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_paper_selection_contract import ledger_source_identity, root
    from rc6_paper_selection_reader import read_paper_operational_selection
    now = datetime.now(timezone.utc)
    phase = byma_paper_spot_phase(now)
    unavailable = {"state": "NO_VERIFICADO", "phase": phase}
    source, tree = os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
    try:
        child = controller["children"]["paper_operational_selector"]
        started = datetime.fromisoformat(child["started_at"])
        pid = child["pid"]
        if (not SHA.fullmatch(source) or not SHA.fullmatch(tree)
                or controller.get("source_sha") != source or controller.get("candidate_tree_sha") != tree
                or child.get("state") != "RUNNING" or child.get("alive") is not True
                or type(pid) is not int or pid <= 0 or started.tzinfo is None or started > now):
            return unavailable
        def current_process():
            proc = Path("/proc")/str(pid)
            with (proc/"cmdline").open("rb") as stream:
                command = stream.read(1024).rstrip(b"\0").split(b"\0")
            fields = (proc/"stat").read_text(encoding="ascii").rsplit(") ",1)[1].split()
            if (len(command)!=3 or Path(os.fsdecode(command[1])).name!="bv_paper_runtime.py"
                    or command[2]!=b"--paper-operational-selector" or fields[0] not in {"R","S","D","I"}):
                return None
            return int(fields[19])
        identity = current_process()
        if identity is None:
            return unavailable
        base = {"phase": phase, "source_sha": source, "source_tree": tree,
                "observed_at": now.isoformat(), "worker_started_at": child["started_at"],
                "current_worker_bound": True}
        if phase != "OPEN":
            if current_process()!=identity:
                return unavailable
            return {**base, "state": "PAPER_SELECTION_NOT_DUE",
                    "source_observation_required": False, "at": None, "age_s": None}
        source_id = ledger_source_identity(database)
        cut = read_paper_operational_selection(root(database), as_of=now,
                                               expected_source_identity=source_id)
        if cut.get("state") != "PAPER_OPERATIONAL_SELECTION":
            return unavailable
        report = cut["report"]
        recorded = datetime.fromisoformat(report["as_of"])
        age = (now-recorded).total_seconds()
        if not started <= recorded <= now or age > 120 or current_process()!=identity:
            return unavailable
        return {**base, "state": "PAPER_OPERATIONAL_SELECTION",
                "at": recorded.isoformat(), "age_s": round(age,3),
                "source_observation_required": True, "after_worker_start": True,
                "dataset_identity_verified": True, "real_orders_sent": 0,
                "selection_authority": "OBSERVATION_PRIORITY_ONLY", "entry_authority": False}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, sqlite3.Error):
        return unavailable


def classify_paper_selector(receipt, *, controller, session_state, source_sha, source_tree, now, started):
    """Gate current child plus receipt in OPEN; explicit non-observation elsewhere."""
    pending = {"status": "PENDING", "reason": "PAPER_SELECTOR_RECEIPT_UNVERIFIED"}
    phase = {"MARKET_OPEN": "OPEN", "PREOPEN": "PREOPEN", "MARKET_CLOSED": "CLOSED"}.get(session_state)
    try:
        child = controller["children"]["paper_operational_selector"]
        child_started = datetime.fromisoformat(child["started_at"])
        observed = datetime.fromisoformat(receipt["observed_at"])
        if (phase is None or receipt.get("phase") != phase
                or receipt.get("source_sha") != source_sha or receipt.get("source_tree") != source_tree
                or receipt.get("current_worker_bound") is not True or child.get("alive") is not True
                or child.get("state") != "RUNNING" or receipt.get("worker_started_at") != child["started_at"]
                or any(t.tzinfo is None for t in (child_started, observed))
                or not started <= child_started <= observed <= now or (now-observed).total_seconds()>120):
            return pending
        if phase != "OPEN":
            if (receipt.get("state") == "PAPER_SELECTION_NOT_DUE"
                    and receipt.get("source_observation_required") is False
                    and "at" in receipt and receipt["at"] is None
                    and "age_s" in receipt and receipt["age_s"] is None):
                return {"status": "READY", "receipt": receipt}
            return pending
        cut = datetime.fromisoformat(receipt["at"])
        age = receipt.get("age_s")
        if (receipt.get("state") != "PAPER_OPERATIONAL_SELECTION"
                or receipt.get("source_observation_required") is not True
                or receipt.get("after_worker_start") is not True
                or receipt.get("dataset_identity_verified") is not True
                or receipt.get("selection_authority") != "OBSERVATION_PRIORITY_ONLY"
                or receipt.get("entry_authority") is not False
                or type(receipt.get("real_orders_sent")) is not int or receipt["real_orders_sent"] != 0
                or cut.tzinfo is None or not child_started <= cut <= observed
                or (now-cut).total_seconds()>120 or type(age) not in (int,float)
                or not 0 <= age <= 120 or abs(age-(observed-cut).total_seconds())>.001):
            return pending
        return {"status": "READY", "receipt": receipt}
    except (ValueError, TypeError, AttributeError, KeyError):
        return pending


def validate_resource_evidence(resources):
    require(isinstance(resources, dict) and set(resources) == set(CPU_SHARES), "RUNTIME_RESOURCE_EVIDENCE")
    for row in resources.values():
        require(isinstance(row, dict) and isinstance(row.get("cpu_max"), str) and
                re.fullmatch(r"max [1-9][0-9]*", row["cpu_max"]) and row.get("memory_max") == "max" and
                type(row.get("cpu_weight")) is int and 1 <= row["cpu_weight"] <= 10000,
                "RUNTIME_EFFECTIVE_RESOURCE_POLICY")
    require(resources["observer"]["cpu_weight"] > resources["dashboard"]["cpu_weight"] >
            resources["shadow"]["cpu_weight"], "RUNTIME_EFFECTIVE_CPU_WEIGHTS")
    shadow = resources["shadow"].get("worker")
    require(isinstance(shadow, dict) and shadow.get("pid_alive") is True and shadow.get("state") == "RUNNING" and
            type(shadow.get("pid")) is int and shadow["pid"] > 0, "SHADOW_WORKER_UNVERIFIED")


RESOURCE_PROBE = '''import json, sys
from pathlib import Path
from scripts.porota_rootless_host import observe_shadow_process
group = Path("/sys/fs/cgroup")
receipt = {
    "cpu_max": (group / "cpu.max").read_text().strip(),
    "cpu_weight": int((group / "cpu.weight").read_text()),
    "memory_max": (group / "memory.max").read_text().strip(),
}
if sys.argv[1] == "shadow":
    receipt["worker"] = observe_shadow_process()
print(json.dumps(receipt))
'''


SHADOW_PARKED_PROBE = """import json, os
from cg_paper_workspace import artifact_root
from scripts.porota_rootless_host import current_shadow_parked
root = artifact_root() / "dynamic-shadow"
print(json.dumps(current_shadow_parked(root, os.getenv("POROTA_BUILD_SHA"),
                                     os.getenv("POROTA_CANDIDATE_TREE_SHA"))))
"""


def read_performance_capture(path):
    """Observe the installed writer's bounded file without exporting raw evidence."""
    from rc6_performance.report import REPORT_FILE_LIMIT_BYTES
    from rc6_performance.segments import MAX_SEGMENTS, SEGMENT_LIMIT_BYTES, SHADOW_DISK_RESERVE_BYTES

    try:
        raw = read_regular(path, REPORT_FILE_LIMIT_BYTES)
        report = decode(raw)
    except (OSError, Hold, ValueError):
        return None
    if (not isinstance(report, dict) or report.get("schema") != "rc6.performance-report.v1"
            or report.get("mode") != "SHADOW" or report.get("decision_effect") != "NONE"
            or report.get("real_order_routes") != []):
        return None
    publication, capture, storage = (report.get(key) for key in ("publication", "capture", "storage"))
    if not all(isinstance(value, dict) for value in (publication, capture, storage)):
        return None
    if (publication.get("scope") != "ACTIVE_SEGMENT_SUMMARY" or publication.get("status") != "AVAILABLE"
            or capture.get("status") not in ("CAPTURED", "EVIDENCE_DISK_RESERVE_REQUIRED",
                                             "EVIDENCE_CAPACITY_REACHED")):
        return None
    fields = ("segments", "active_bytes", "retained_bytes", "segment_limit_bytes", "disk_reserve_bytes")
    if (any(type(storage.get(key)) is not int for key in fields)
            or not 1 <= storage["segments"] <= MAX_SEGMENTS
            or not 0 < storage["active_bytes"] <= storage["retained_bytes"]
            or storage["segment_limit_bytes"] != SEGMENT_LIMIT_BYTES
            or storage["disk_reserve_bytes"] != SHADOW_DISK_RESERVE_BYTES):
        return None
    rows = capture.get("rows")
    if type(rows) is not int or rows < 0:
        return None
    return {"status": capture["status"], "rows": rows, "report_bytes": len(raw),
            "source_sha": publication.get("source_sha"), "source_tree": publication.get("source_tree"),
            "observed_at": publication.get("observed_at"), **{key: storage[key] for key in fields}}


RUNTIME_PROBE = '''import json,os,sqlite3
from scripts.porota_rootless_host import observe_iol_owner,read_controller_health,read_performance_capture,observe_paper_selector
provider=os.getenv('POROTA_RC6_MARKET_PROVIDER','PPI')
controller_options={'shadow_isolated':True} if os.getenv('POROTA_RC6_SHADOW_ISOLATED')=='1' else {}
if provider!='IOL_REST':
    # Only an immutable predecessor's historical probe uses its old guard.
    from bd_ppi_readonly_guard import ReadOnlyTransportGuard,ReadOnlyPolicyViolation
    guard=ReadOnlyTransportGuard()
    for path in ('/api/1.0/orders/confirm','/api/1.0/orders/create','/api/1.0/orders/cancel'):
        try: guard.check('POST','https://clientapi.portfoliopersonal.com'+path)
        except ReadOnlyPolicyViolation: pass
        else: raise SystemExit(21)
c=sqlite3.connect('file:/app/data/paper_v17/observer_v17.db?mode=ro',uri=True,timeout=3)
c.row_factory=sqlite3.Row
c.execute('PRAGMA query_only=ON')
rows=c.execute('SELECT mode,real_orders_sent,ppi_auth,process_state,session_state,last_market_data_at,heartbeat_at,detail FROM observer_state WHERE id=1').fetchall()
assert len(rows)==1
result=dict(rows[0])
health_path='/app/data/paper_v17/artifacts/observer_v17.db/runtime-health.json'
if provider=='IOL_REST':
    from iol_rest_readonly_rc6 import IOLRestError,IOLRestReadOnly
    from rc6_fixed_income_sale_authority import deployed_exit_signing_model
    result['controller']=read_controller_health(health_path,provider=provider,**controller_options)
    for operation in ('create_order','confirm_order','cancel_order'):
        try: IOLRestReadOnly('/tmp').call(operation,{})
        except IOLRestError as exc: assert str(exc)=='IOL_REST_CAPABILITY_UNVERIFIED'
        else: raise SystemExit(21)
    result['iol_gateway']=observe_iol_owner('/app/data/paper_v17/observer_v17.db')
    result['performance_capture']=read_performance_capture('/app/data/paper_v17/observer_v17.db.performance.sqlite.latest.json')
    result['paper_operational_selection']=observe_paper_selector('/app/data/paper_v17/observer_v17.db',result['controller'])
    sale=deployed_exit_signing_model()
    result['expected_fixed_income_sale']=({'release_sha256':sale['release'],
        'policy_sha256':sale['policy'],'variants':len(sale['rows']) if 'rows' in sale else None,
        'model':sale['quantity_model']} if sale is not None else {})
else:
    result['controller']=read_controller_health(health_path,**controller_options)
if os.getenv('POROTA_FI_HISTORICAL_PAPER_SALE')=='1':
    from rc6_fixed_income_sale_authority import deployed_sale_model
    sale=deployed_sale_model()
    result['expected_fixed_income_sale']={'release_sha256':sale['release'],
        'policy_sha256':sale['policy'],'variants':len(sale['rows'])}
print(json.dumps(result))
c.close()
'''


class Host:
    def __init__(self, root, identity=None, docker=None):
        self.root = no_alias(root)
        self.identity = identity or Identity.current()
        self.docker = docker or Docker(self.identity)
        self.receipt = {"schema": "porota.rootless.deploy.v1", "state": "NO_VERIFICADO",
                        "phase": "PREFLIGHT", "real_orders_sent": None, "roles": {},
                        "cleanup": {"state": "NOT_REQUIRED", "reclaimed_bytes": 0},
                        "ppi_watch_touched": False, "boca_touched": False}

    def boundary(self, *, classic_store=True):
        for path in (self.identity.home, self.identity.socket.parent):
            meta = no_alias(path).stat()
            require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == self.identity.uid and
                    not meta.st_mode & 0o022, "ROOTLESS_RUNTIME_DIRECTORY")
        meta = self.identity.socket.lstat()
        require(stat.S_ISSOCK(meta.st_mode) and meta.st_uid == self.identity.uid,
                "ROOTLESS_SOCKET_REQUIRED")
        return validate_daemon(self.docker.json("info", "--format", "{{json .}}"), self.identity,
                               classic_store=classic_store)

    def inspect(self, cid):
        require(CID.fullmatch(cid), "CONTAINER_ID_INVALID")
        rows = self.docker.json("container", "inspect", cid)
        require(isinstance(rows, list) and len(rows) == 1 and rows[0].get("Id") == cid,
                "EXACT_CONTAINER_REQUIRED")
        return rows[0]

    def check_role(self, document, role):
        cid = document["roles"][role]
        item = self.inspect(cid)
        validate_container(item, role=role, image_id=document["image_id"],
                           source_sha=document["source_sha"], source_tree=document["source_tree"],
                           attempt=document["attempt"], root=self.root, operator=self.identity.operator,
                           market_provider=document.get("market_provider", "PPI"),
                           attempts=self.identity.state / "attempts",
                           shadow_isolated=document.get("shadow_isolated", False))
        return item

    def check_inventory(self, current, *, allow_empty_migration=False):
        known = set(current.get("roles", {}).values()) if current else set()
        observed = set(self.docker.call("container", "ls", "--all", "--quiet", "--no-trunc").splitlines())
        pending = current.get("cleanup_pending") if current else None
        if pending:
            pending["roles"] = {role: cid for role, cid in pending["roles"].items() if cid in observed}
            known.update(pending["roles"].values())
        require(observed == known, "UNOWNED_ROOTLESS_CONTAINERS")
        if current:
            require(set(current["roles"]) == set(runtime_roles(current)) or
                    not current["roles"] and (current.get("legacy_quiescence", {}).get("state") == "QUIESCENT" or
                    allow_empty_migration and current.get("migration_pending") is True),
                    "CURRENT_PAIR_INCOMPLETE")
            for role in current["roles"]:
                self.check_role(current, role)
        if pending:
            for role in pending["roles"]:
                require(self.check_role(pending, role)["State"].get("Running") is False,
                        "RETIRED_RUNTIME_RESTARTED")

    def observer_owns_exit(self, current):
        if not current or "observer" not in current["roles"]:
            return False
        predecessor = self.check_role(current, "observer")["State"]
        running = predecessor.get("Running")
        require(type(running) is bool, "PAPER_EXIT_CONTINUITY_OBSERVER_UNVERIFIED")
        return running or predecessor.get("Restarting") is True

    @staticmethod
    def cold2_identity(plan):
        # Stable across resumable same-device moves; never trust source/archive
        # filenames or a queue state alone as the identity of a failed cut.
        keys = ("snapshot_id", "manifest_sha256", "manifest_file_sha256", "receipt_sha256", "queue_sha256", "pack_sha256", "pack_bytes", "cut",
                "failure_code", "failure_phase")
        require(isinstance(plan, dict) and re.fullmatch(r"[a-f0-9]{32}", str(plan.get("snapshot_id", "")))
                and all(CID.fullmatch(str(plan.get(k, ""))) for k in
                        ("manifest_sha256", "manifest_file_sha256", "receipt_sha256", "queue_sha256", "pack_sha256", "cut"))
                and type(plan.get("pack_bytes")) is int and 0 < plan["pack_bytes"] <= 512*1024**2
                and (plan.get("failure_code"), plan.get("failure_phase")) ==
                    ("SHADOW_EVIDENCE_CAPACITY_REACHED", "REPORT_WRITE"),
                "COLD2_ROOTLESS_PLAN_UNVERIFIED")
        return {k: plan[k] for k in keys}

    @staticmethod
    def cold2_pause():
        # An explicit PAUSE is durable across releases. Its original SHA/date
        # is provenance, not permission to rearm the current release.
        from scripts.rc6_operator_paper_rearm import PAUSE_STATUS, trusted_operator_pause
        pause = trusted_operator_pause(now=datetime.now(timezone.utc), context="rootless_host")
        require(isinstance(pause, dict) and pause.get("status") == PAUSE_STATUS and
                CID.fullmatch(str(pause.get("receipt_sha256", ""))) and
                all(type(pause.get(k)) is int and pause[k] > 0 for k in ("operator_comment_id", "rearm_run_id")),
                "COLD2_ROOTLESS_OPERATOR_PAUSE_UNVERIFIED")
        return dict(pause)

    def cold2_lock_held(self, fd):
        # The very same file descriptor yielded by deploy_owner_lock is
        # required, and a separately opened descriptor must see its EX lock.
        lock = self.identity.state / "deploy.lock"
        require(type(fd) is int, "COLD2_ROOTLESS_DEPLOY_LOCK_UNVERIFIED")
        private_lock_fd(lock, self.identity.uid, existing_fd=fd)
        probe = private_lock_fd(lock, self.identity.uid)
        try:
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            raise Hold("COLD2_ROOTLESS_DEPLOY_LOCK_UNVERIFIED")
        finally:
            os.close(probe)

    @staticmethod
    def cold2_error(exc):
        code = str(exc)
        return Hold(code if re.fullmatch(r"(?:COLD2|SHADOW)_[A-Z0-9_]{1,96}", code)
                    else "COLD2_ROOTLESS_CUSTODY_UNVERIFIED")

    def cold2_plan(self, current, lock_fd, *, hash_pack=True):
        from scripts.rc6_cold2_successor import rootless_plan
        from co_market_sessions_hf6 import byma_paper_spot_phase
        try:
            observed = rootless_plan(self.root, hash_pack=False)
        except (ValueError, OSError) as exc:
            raise self.cold2_error(exc) from exc
        pending = current.get("cold2_pending")
        if observed is None:
            require(pending is None, "COLD2_ROOTLESS_PENDING_EVIDENCE_MISSING")
            return None
        ident = self.cold2_identity(observed)
        history = current.get("cold2_custody", [])
        require(type(history) is list and len(history) <= 64 and all(isinstance(x, dict) for x in history),
                "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
        previous = [x for x in history if isinstance(x.get("identity"), dict) and
                    x["identity"].get("snapshot_id") == ident["snapshot_id"]]
        if previous:
            require(len(previous) == 1 and previous[0].get("identity") == ident and pending is None and
                    observed.get("archive_complete") is True and observed.get("queue_failed") is False,
                    "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
            return None  # already archived, revalidated; never archive it again
        require(sum(self.cold2_identity(entry.get("identity"))["pack_bytes"] for entry in history) +
                ident["pack_bytes"] <= COLD2_HISTORY_VERIFY_MAX_BYTES, "COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET")
        if hash_pack:
            try:
                require(self.cold2_identity(rootless_plan(self.root)) == ident, "COLD2_ROOTLESS_PLAN_CHANGED")
            except (ValueError, OSError) as exc:
                raise self.cold2_error(exc) from exc
        self.cold2_lock_held(lock_fd)
        require(byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED" and
                current.get("shadow_isolated") is True and
                current.get("market_provider") == self.receipt.get("market_provider") == "IOL_REST" and
                set(current.get("roles", {})) == set(runtime_roles(current)) and
                all(CID.fullmatch(str(cid)) for cid in current["roles"].values()) and
                len(set(current["roles"].values())) == 3 and
                current["source_sha"] != self.receipt["source_sha"] and
                current["source_tree"] != self.receipt["source_tree"] and
                current["image_id"] != self.receipt["image_id"] and
                current.get("deferred_incomplete_pending") is None,
                "COLD2_ROOTLESS_PREDECESSOR_UNVERIFIED")
        roles = [self.check_role(current, role) for role in runtime_roles(current)]
        states = [role["State"] for role in roles]
        recovering = (current.get("state") == "NO_VERIFICADO" and current.get("fix_forward_ready") is True and
                      all(role.get("HostConfig", {}).get("RestartPolicy", {}).get("Name") == "no" for role in roles))
        require(all(type(x.get("Running")) is bool and x.get("Restarting") is False for x in states) and
                (all(x["Running"] for x in states) or recovering and all(not x["Running"] for x in states)),
                "COLD2_ROOTLESS_RETIREMENT_UNVERIFIED")
        plan = {"state": "PREPARED", "identity": ident, "operator_pause": self.cold2_pause(),
                "predecessor": {k: current[k] for k in ("source_sha", "source_tree", "image_id", "attempt", "roles")}}
        require(pending is None or pending == plan, "COLD2_ROOTLESS_PENDING_PLAN_CHANGED")
        return plan

    def verify_cold2_history(self, current, lock_fd):
        from scripts.rc6_cold2_successor import verify_rootless_custody
        history = current.get("cold2_custody", [])
        require(type(history) is list and len(history) <= 64, "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
        if not history:
            return
        self.receipt["phase"] = "COLD2_ROOTLESS_HISTORY_PREFLIGHT"
        require(all(isinstance(entry, dict) and entry.get("state") == "QUARANTINED_FAILED" for entry in history),
                "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
        identities = [self.cold2_identity(entry.get("identity")) for entry in history]
        size = sum(ident["pack_bytes"] for ident in identities)
        require(size <= COLD2_HISTORY_VERIFY_MAX_BYTES, "COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET")
        started = time.monotonic()
        seen = set()
        for ident in identities:
            require(time.monotonic() - started < COLD2_HISTORY_VERIFY_MAX_SECONDS,
                    "COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET")
            self.cold2_lock_held(lock_fd)
            require(ident["snapshot_id"] not in seen, "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
            seen.add(ident["snapshot_id"])
            try:
                require(verify_rootless_custody(self.root, ident).get("state") == "PRESERVED",
                        "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
            except (ValueError, OSError) as exc:
                raise self.cold2_error(exc) from exc
            require(time.monotonic() - started < COLD2_HISTORY_VERIFY_MAX_SECONDS,
                    "COLD2_ROOTLESS_HISTORY_VERIFY_BUDGET")
        self.receipt["cold2_history_verification"] = {"state":"PRESERVED", "archive_count":len(seen),
             "pack_bytes_verified":size, "elapsed_ms":round((time.monotonic()-started)*1000, 3),
             "max_pack_bytes":COLD2_HISTORY_VERIFY_MAX_BYTES, "max_seconds":COLD2_HISTORY_VERIFY_MAX_SECONDS}

    def confirm_no_new_cold2(self, current):
        from scripts.rc6_cold2_successor import rootless_plan
        try:
            late = rootless_plan(self.root, hash_pack=False)
        except (ValueError, OSError) as exc:
            raise self.cold2_error(exc) from exc
        if late is not None:
            ident = self.cold2_identity(late)
            require(late.get("archive_complete") is True and late.get("queue_failed") is False and
                    any(entry.get("identity") == ident for entry in current.get("cold2_custody", [])),
                    "COLD2_ROOTLESS_LATE_FAILED_CUT")

    def cold2_book(self, before, predecessor, transfer_receipt):
        # The EXIT reservation proved the actual book before retirement. After
        # all roles stop, re-read the full native active FCI journal, not only
        # its prefix: no new event, position or liability is permitted during
        # custody. No false flat-book claim for native FCI obligations.
        from scripts.rc6_paper_deploy_preflight import EXPOSURES, MAX_OPEN_PER_FAMILY
        path = self.root / DB_RELATIVE
        require(database_snapshot(path) == before and
                self.receipt.get("paper_exit_continuity", {}).get("writer_reserved_through_retire") is True,
                "COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED")
        try:
            with closing(sqlite3.connect(no_alias(path).as_uri() + "?mode=ro", uri=True, timeout=3)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA query_only=ON")
                conn.execute("BEGIN")
                deadline = time.monotonic() + 3
                conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
                rows = conn.execute("SELECT mode,real_orders_sent,session_state FROM observer_state WHERE id=1").fetchall()
                require(len(rows) == 1 and rows[0][0] == "PRODUCTION_PAPER" and
                        type(rows[0][1]) is int and rows[0][1] == 0 and rows[0][2] in ("CLOSED", "MARKET_CLOSED"),
                        "COLD2_ROOTLESS_PAPER_SESSION_UNVERIFIED")
                identity = conn.execute("SELECT dataset_id FROM paper_workspace WHERE id=1").fetchall()
                require(len(identity) == 1 and hashlib.sha256(str(identity[0][0]).encode()).hexdigest()
                        == before["dataset_sha256"], "COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED")
                for family, table, active in EXPOSURES:
                    require(conn.execute(f"SELECT 1 FROM {table} WHERE status=? LIMIT 1", (active,)).fetchone() is None,
                            f"PAPER_EXIT_CONTINUITY_OPEN_{family.upper()}")
                funds = conn.execute("""SELECT * FROM paper_family_lifecycle
                    WHERE family='FCI' AND state<>'REDEEMED' ORDER BY lifecycle_id LIMIT ?""",
                    (MAX_OPEN_PER_FAMILY + 1,)).fetchall()
                require(len(funds) <= MAX_OPEN_PER_FAMILY, "COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED")
                if funds:
                    require(isinstance(predecessor, NativeFundTransfer) and predecessor.prefixes and
                            transfer_receipt.get("fund_handoff_policy") == "RC6_NATIVE_PAPER_JOURNAL_V1",
                            "COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED")
                    observed = []
                    for fund in funds:
                        _, _, events = _fund_chain(conn, fund, datetime.now(timezone.utc))
                        observed.append((fund["lifecycle_id"], len(events), _fund_digest(events)))
                    require(tuple(observed) == predecessor.prefixes and
                            _fund_digest(observed) == transfer_receipt.get("native_ledger_sha256"),
                            "COLD2_ROOTLESS_PAPER_HANDOFF_CHANGED")
                    return {"active_native_funds": len(funds), "native_ledger_sha256": _fund_digest(observed)}
                require(not transfer_receipt and not getattr(predecessor, "prefixes", ()),
                        "COLD2_ROOTLESS_PAPER_HANDOFF_CHANGED")
                return {"active_native_funds": 0, "native_ledger_sha256": None}
        except sqlite3.Error as exc:
            raise Hold("COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED") from exc

    def commit_cold2_handoff(self, current, plan, lock_fd, before, predecessor, transfer_receipt, *, guard=None):
        from co_market_sessions_hf6 import byma_paper_spot_phase
        from scripts.rc6_cold2_successor import quarantine, rootless_plan, verify_rootless_custody
        require(current.get("cold2_pending") == plan, "COLD2_ROOTLESS_PENDING_PLAN_CHANGED")
        expected_ids = plan["predecessor"]["roles"]
        candidate_ids = self.receipt["roles"]
        seen = {}

        def should_abort():
            self.cold2_lock_held(lock_fd)
            require(self.cold2_pause() == plan["operator_pause"] and
                    byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED",
                    "COLD2_ROOTLESS_ADMISSION_CHANGED")
            return False

        def admission():
            should_abort()
            if guard:
                guard()
            named = decode(read_regular(self.identity.state / "current.json"))
            require(named.get("cold2_pending") == plan and named.get("state") == "NO_VERIFICADO" and
                    all(named.get(k) == v for k, v in plan["predecessor"].items()),
                    "COLD2_ROOTLESS_PENDING_PLAN_CHANGED")
            require(set(candidate_ids) == set(expected_ids) == {"observer", "dashboard", "shadow"} and
                    len(set(expected_ids.values()) | set(candidate_ids.values())) == 6 and
                    set(self.docker.call("container", "ls", "--all", "--quiet", "--no-trunc").splitlines()) ==
                    set(expected_ids.values()) | set(candidate_ids.values()), "COLD2_ROOTLESS_INVENTORY_UNVERIFIED")
            for document, ids, retired in ((current, expected_ids, True), (self.receipt, candidate_ids, False)):
                require(document["roles"] == ids, "COLD2_ROOTLESS_INVENTORY_UNVERIFIED")
                for role in sorted(ids):
                    item = self.check_role(document, role)  # labels, image, mounts, PAPER order block
                    state = item["State"]
                    require(state.get("Running") is False and state.get("Restarting") is False and
                            type(state.get("Pid")) is int and state["Pid"] == 0 and
                            (item.get("HostConfig", {}).get("RestartPolicy", {}).get("Name") == "no" if retired
                             else state.get("Status") == "created"), "COLD2_ROOTLESS_RETIREMENT_UNVERIFIED")
            book = self.cold2_book(before, predecessor, transfer_receipt)
            if seen:
                require(seen == book, "COLD2_ROOTLESS_PAPER_HANDOFF_CHANGED")
            else:
                seen.update(book)
            return {"status": "DRAINED", "owned_ids": dict(expected_ids), "owned_stopped": True,
                    "market_closed": True, "lock_held": True, "mode": "PRODUCTION_PAPER",
                    "real_routes": "NOT_CALLED", "order_routing_blocked": True, "inflight_absent": True,
                    "critical_safety_verified": True, "rootless_native_fund_handoff_verified": True,
                    "ppi_watch_accessed": False, "real_orders_sent": 0}

        try:
            admission()
            observed = rootless_plan(self.root, hash_pack=False)
            require(self.cold2_identity(observed) == plan["identity"], "COLD2_ROOTLESS_PLAN_CHANGED")
            result = quarantine(self.root, admission=admission, expected_owned_ids=expected_ids, rootless_admission=True,
                                should_abort=should_abort)
            admission()
            final = rootless_plan(self.root, hash_pack=False)
            require(self.cold2_identity(final) == plan["identity"] and final.get("archive_complete") is True and
                    final.get("queue_failed") is False and result.get("state") in {"QUARANTINED_FAILED", "ALREADY_QUARANTINED"}
                    and result.get("snapshot_id") == plan["identity"]["snapshot_id"] and result.get("old_cut_revoked") is True,
                    "COLD2_ROOTLESS_CUSTODY_UNVERIFIED")
            preserved = verify_rootless_custody(self.root, plan["identity"])
            require(preserved.get("state") == "PRESERVED", "COLD2_ROOTLESS_CUSTODY_UNVERIFIED")
            admission()
        except (ValueError, OSError) as exc:
            raise self.cold2_error(exc) from exc
        history = list(current.get("cold2_custody", []))
        history.append({"state": "QUARANTINED_FAILED", "identity": plan["identity"], "predecessor": plan["predecessor"],
                        "operator_pause": plan["operator_pause"], "archive_receipt": result, "archive_verification": preserved,
                        "paper_book": seen,
                        "rootless_lock_verified": True, "retired_roles": sorted(expected_ids),
                        "verified_at": datetime.now(timezone.utc).isoformat()})
        require(len(history) <= 64, "COLD2_ROOTLESS_CUSTODY_HISTORY_UNVERIFIED")
        self.receipt["cold2_custody"] = history
        return history

    def exit_handoff(self, current, before, *, same_iol, predecessor, **options):
        active = self.observer_owns_exit(current)
        if predecessor is not None:
            # Both phases take a fresh observation. Stopping during image
            # load must not make an open native ledger invisible at cutover.
            predecessor.stopped_host = None if active else self
        elif not active:
            return nullcontext()
        return paper_exit_handoff(self.root / DB_RELATIVE, before, allow_native_fund_handoff=same_iol,
                                  predecessor=predecessor, **options)

    def deferred_image_custody(self, current):
        # Preserve the exact private predecessor image/manifest. This never
        # authorizes execution of that image against live trading mounts.
        manifest_path = self.identity.state / "releases" / current["source_sha"] / "release.json"
        raw = read_regular(manifest_path, 2*1024**2)
        manifest_stat = manifest_path.stat()
        release = decode(raw)
        require(manifest_stat.st_uid == self.identity.uid and not manifest_stat.st_mode & 0o077 and
                hashlib.sha256(raw).hexdigest() == current.get("release_manifest_sha256") and
                release.get("schema") == "porota.release.v1" and
                release.get("operating_mode") == "PRODUCTION_PAPER" and
                release.get("execution_mode") == "SIMULATION" and
                release.get("real_order_capability") == "BLOCKED" and
                type(release.get("real_orders_sent_required")) is int and
                release["real_orders_sent_required"] == 0 and
                all(release.get(k) == current[k] for k in ("source_sha", "source_tree", "image_id")),
                "DEFERRED_RECOVERY_MANIFEST_UNVERIFIED")
        images = self.docker.json("image", "inspect", current["image_id"])
        require(len(images) == 1 and images[0].get("Id") == current["image_id"],
                "DEFERRED_RECOVERY_IMAGE_UNVERIFIED")
        image_env = parse_env("\n".join(images[0].get("Config", {}).get("Env", [])))
        require(image_env.get("POROTA_BUILD_SHA") == current["source_sha"] and
                image_env.get("POROTA_CANDIDATE_TREE_SHA") == current["source_tree"],
                "DEFERRED_RECOVERY_IMAGE_UNVERIFIED")
        return {**{k: current[k] for k in ("source_sha", "source_tree", "image_id", "release_manifest_sha256")},
                "scope": "EXACT_PREDECESSOR_IMAGE_OFFLINE_ONLY"}

    def retain_deferred_image(self, current):
        custody = Host.deferred_image_custody(self, current)
        carried = list(current.get("deferred_recovery_custody", []))
        if custody not in carried:
            carried.append(custody)
        require(len(carried) <= 64, "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        self.receipt["deferred_recovery_custody"] = carried
        self.receipt["deferred_deploy_continuity"]["predecessor_image_custody_verified"] = True
        return custody

    def incomplete_entry(self, current, plan):
        require(isinstance(plan, dict) and plan.get("state") == "INCOMPLETE_CUSTODY_READY" and
                all(plan.get(k) == current[k] for k in ("source_sha", "source_tree")) and
                CID.fullmatch(str(plan.get("plan_sha256", ""))) and
                CID.fullmatch(str(plan.get("producer_epoch", ""))),
                "DEFERRED_INCOMPLETE_PLAN_UNVERIFIED")
        return {"state": "INCOMPLETE_CUSTODY_PREPARED", "candidate_sha": self.receipt["source_sha"],
                "candidate_tree": self.receipt["source_tree"], "predecessor_attempt": current["attempt"],
                "predecessor_sha": current["source_sha"], "predecessor_tree": current["source_tree"],
                "predecessor_image_id": current["image_id"], "plan": plan}

    def shadow_maintenance_pause(self, current, digest, *, now=None):
        """A deploy exception is bound to the actual explicit operator PAUSE.

        PAPER PAUSE alone does not stop the independent SHADOW producer. This
        method proves authorization/scope only, never absence of live evidence.
        """
        from zoneinfo import ZoneInfo
        from scripts.rc6_operator_paper_rearm import PAUSE_STATUS, trusted_operator_pause
        reason = "SHADOW_MAINTENANCE_PAUSE_UNVERIFIED"
        require(type(digest) is str and CID.fullmatch(digest) and
                current.get("shadow_isolated") is True and
                set(current.get("roles", {})) == set(runtime_roles(current)) and
                all(type(cid) is str and CID.fullmatch(cid) for cid in current["roles"].values()) and
                len(set(current["roles"].values())) == len(current["roles"]) and
                SHA.fullmatch(str(current.get("source_sha", ""))) and
                SHA.fullmatch(str(current.get("source_tree", ""))) and
                ATTEMPT.fullmatch(str(current.get("attempt", ""))) and
                current.get("deferred_incomplete_pending") is None,
                reason)
        at = now or datetime.now(timezone.utc)
        pause = trusted_operator_pause(now=at, context="rootless_host")
        zone = ZoneInfo("America/Argentina/Buenos_Aires")
        try:
            issued = datetime.fromisoformat(pause["issued_at_ar"])
            require(pause.get("status") == PAUSE_STATUS and pause.get("receipt_sha256") == digest and
                    issued.tzinfo is not None and issued <= at and
                    issued.astimezone(zone).date() == at.astimezone(zone).date() and
                    type(pause.get("operator_comment_id")) is int and pause["operator_comment_id"] > 0 and
                    type(pause.get("rearm_run_id")) is int and pause["rearm_run_id"] > 0, reason)
        except (TypeError, KeyError, ValueError, AttributeError) as exc:
            raise Hold(reason) from exc
        return {"state": "PREPARED", "receipt_sha256": digest,
                "issued_at_ar": pause["issued_at_ar"],
                "operator_comment_id": pause["operator_comment_id"], "rearm_run_id": pause["rearm_run_id"],
                "predecessor_sha": current["source_sha"], "predecessor_tree": current["source_tree"],
                "predecessor_attempt": current["attempt"]}

    @staticmethod
    def require_shadow_maintenance_zero(current, proof):
        # This lane deliberately excludes even bridged/foreign epochs. Do not
        # misrepresent OPEN as CLOSED or an unknown inventory as empty.
        reason = "SHADOW_MAINTENANCE_EVIDENCE_PRESENT_OR_UNVERIFIED"
        try:
            checked_at = datetime.fromisoformat(proof["checked_at"])
            require(checked_at.tzinfo is not None and checked_at <= datetime.now(timezone.utc), reason)
        except (ValueError, TypeError, KeyError) as exc:
            raise Hold(reason) from exc
        require(proof.get("schema") == "rc6.deferred-deploy-continuity.v1" and proof.get("enabled") is True and
                proof.get("source_sha") == current["source_sha"] and
                proof.get("source_tree") == current["source_tree"] and
                ((proof.get("phase") in {"PREOPEN", "OPEN"} and proof.get("state") == "ACTIVE_WINDOW") or
                 (proof.get("phase") == "CLOSED" and proof.get("state") == "NO_ACTIVE_EPOCH")) and
                all(type(proof.get(key)) is int and proof[key] == 0 for key in
                    ("epoch_count", "bridged_count", "bytes_total")) and proof.get("unbridged") == [],
                reason)

    def confirm_shadow_maintenance_retired(self, current, digest, prepared):
        """Outside the EXIT SQLite reservation, prove the fenced inventory."""
        from scripts.rc6_deferred_deploy_continuity import observe
        require(self.shadow_maintenance_pause(current, digest) == prepared,
                "SHADOW_MAINTENANCE_PAUSE_CHANGED")
        items = {role: self.check_role(current, role) for role in runtime_roles(current)}
        require(all(item.get("State", {}).get("Running") is False and
                    item.get("State", {}).get("Restarting") is False and
                    item.get("HostConfig", {}).get("RestartPolicy", {}).get("Name") == "no"
                    for item in items.values()), "SHADOW_MAINTENANCE_RETIREMENT_UNVERIFIED")
        env = parse_env("\n".join(items["shadow"].get("Config", {}).get("Env", [])))
        enabled = {"true": True, "false": False}.get(env.get("POROTA_SHADOW_DEFERRED_LEARNING", "false").lower())
        proof = observe(self.root / DB_RELATIVE, enabled=enabled,
                        source_sha=current["source_sha"], source_tree=current["source_tree"])
        self.receipt["deferred_deploy_continuity"] = proof
        proof["maintenance_pause"] = dict(prepared)  # not certified if observation fails
        self.require_shadow_maintenance_zero(current, proof)
        require(self.shadow_maintenance_pause(current, digest) == prepared,
                "SHADOW_MAINTENANCE_PAUSE_CHANGED")
        proof["maintenance_pause"].update(state="RETIRED_ZERO_EPOCHS",
                retired_roles=sorted(items), verified_at=datetime.now(timezone.utc).isoformat())

    def deferred_preflight(self, current, *, shadow_maintenance_pause_sha256=None):
        """No normal replacement strands causal SHADOW evidence.

        Only a verified terminally incomplete epoch of the exact predecessor
        can enter the explicit incomplete-custody lane. Recoverable backlog,
        unknown seals and mixed/foreign owners retain the original hold.
        """
        from scripts.rc6_deferred_deploy_continuity import observe
        from scripts.rc6_deferred_incomplete_custody import plan_incomplete_custody, verify_incomplete_custody
        role = "shadow" if "shadow" in current["roles"] else "observer"
        item = self.check_role(current, role)
        env = parse_env("\n".join(item.get("Config", {}).get("Env", [])))
        enabled = {"true": True, "false": False}.get(env.get("POROTA_SHADOW_DEFERRED_LEARNING", "false").lower())
        database = self.root / DB_RELATIVE
        proof = observe(database, enabled=enabled, source_sha=current["source_sha"], source_tree=current["source_tree"])
        self.receipt["deferred_deploy_continuity"] = proof
        if shadow_maintenance_pause_sha256 is not None:
            prepared = self.shadow_maintenance_pause(current, shadow_maintenance_pause_sha256)
            self.require_shadow_maintenance_zero(current, proof)
            # Provisional only while any predecessor role can still write. The
            # deploy must repeat this proof and check the fenced inventory
            # after normal EXIT-reserved retirement, before starting anything.
            proof["maintenance_pause"] = prepared
            return None
        pending = current.get("deferred_incomplete_pending")
        plan = None
        if pending is not None:
            # A durable exact plan survives interruption between retirement,
            # custody rename and current.json publication. Never replan a
            # moved epoch or substitute a different candidate on blind retry.
            require(isinstance(pending, dict) and pending == self.incomplete_entry(current, pending.get("plan")),
                    "DEFERRED_INCOMPLETE_RECOVERY_UNVERIFIED")
            states = [self.check_role(current, r)["State"] for r in runtime_roles(current)]
            require(all(type(x.get("Running")) is bool and x.get("Restarting") is False for x in states),
                    "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED")
            require(all(x["Running"] for x in states) or all(not x["Running"] for x in states),
                    "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED")
            require(enabled is True and proof.get("phase") == "CLOSED", "DEFERRED_LEARNING_CONTINUITY_BLOCKED")
            try:
                if proof["state"] == "UNBRIDGED_EVIDENCE":
                    observed = plan_incomplete_custody(database, enabled=True, source_sha=current["source_sha"],
                                                       source_tree=current["source_tree"])
                    require(observed == pending["plan"], "DEFERRED_INCOMPLETE_PLAN_CHANGED")
                else:
                    require(all(not x["Running"] for x in states) and proof["state"] == "NO_ACTIVE_EPOCH",
                            "DEFERRED_INCOMPLETE_RECOVERY_UNVERIFIED")
                    # An earlier attempt may have moved the directory but
                    # failed before writing current.json. Read-only verify it
                    # now, before paying for another candidate load.
                    verify_incomplete_custody(database, plan=pending["plan"])
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise Hold("DEFERRED_INCOMPLETE_PLAN_UNVERIFIED") from exc
            plan = pending["plan"]
        elif proof["state"] in {"LEGACY_LANE_ABSENT", "NO_ACTIVE_EPOCH"}:
            return None
        elif (proof["state"] == "UNBRIDGED_EVIDENCE" and enabled is True and proof.get("phase") == "CLOSED" and
              current.get("state") == "VALIDADO_RUNTIME" and current.get("shadow_isolated") is True and
              len(proof.get("unbridged", [])) == 1 and
              all(proof["unbridged"][0].get(k) == current[k] for k in ("source_sha", "source_tree"))):
            # Planner verifies a real noncommitted producer attempt, an
            # immutable incomplete seal, and a durable native capture gap.
            # No fallback on a recoverable or otherwise unverified prefix.
            try:
                plan = plan_incomplete_custody(database, enabled=True, source_sha=current["source_sha"],
                                               source_tree=current["source_tree"])
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise Hold("DEFERRED_LEARNING_CONTINUITY_BLOCKED") from exc
            require(all(plan.get(k) == proof["unbridged"][0].get(k) for k in ("session", "producer_epoch")),
                    "DEFERRED_INCOMPLETE_PLAN_UNVERIFIED")
            require(all((state := self.check_role(current, r)["State"]).get("Running") is True and
                        state.get("Restarting") is False for r in runtime_roles(current)),
                    "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED")
        if plan is not None:
            entry = self.incomplete_entry(current, plan)
            Host.retain_deferred_image(self, current)
            proof["recovery_state"] = "INCOMPLETE_CUSTODY_PREPARED"
            proof["incomplete_plan_sha256"] = plan["plan_sha256"]
            return entry
        require(current.get("state") == "NO_VERIFICADO" and current.get("fix_forward_ready") is True and
                all(self.check_role(current, r)["State"].get("Running") is False and
                    self.check_role(current, r)["State"].get("Restarting") is not True for r in current["roles"]),
                "DEFERRED_LEARNING_CONTINUITY_BLOCKED")
        # Original stopped fix-forward lane, unchanged. It does not create a
        # synthetic bridge and it cannot admit an active owner.
        Host.retain_deferred_image(self, current)
        proof["recovery_state"] = "OFFLINE_RECOVERY_REQUIRED"
        return None

    def confirm_incomplete_preflight(self, current, entry):
        from scripts.rc6_deferred_incomplete_custody import plan_incomplete_custody
        from co_market_sessions_hf6 import byma_paper_spot_phase
        require(entry == self.incomplete_entry(current, entry.get("plan")) and
                byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED",
                "DEFERRED_INCOMPLETE_PLAN_UNVERIFIED")
        # Recheck immediately before the EXIT reservation; no file scan or
        # hashing while the trading DB writer reservation is held.
        states = [self.check_role(current, r)["State"] for r in runtime_roles(current)]
        if all(x.get("Running") is False and x.get("Restarting") is False for x in states):
            require(current.get("deferred_incomplete_pending") == entry, "DEFERRED_INCOMPLETE_RECOVERY_UNVERIFIED")
        else:
            require(all(x.get("Running") is True and x.get("Restarting") is False for x in states),
                    "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED")
            try:
                observed = plan_incomplete_custody(self.root / DB_RELATIVE, enabled=True,
                    source_sha=current["source_sha"], source_tree=current["source_tree"])
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise Hold("DEFERRED_INCOMPLETE_PLAN_UNVERIFIED") from exc
            require(observed == entry["plan"], "DEFERRED_INCOMPLETE_PLAN_CHANGED")

    def commit_incomplete_handoff(self, current, entry):
        from scripts.rc6_deferred_incomplete_custody import commit_incomplete_custody
        from co_market_sessions_hf6 import byma_paper_spot_phase
        require(entry == self.incomplete_entry(current, entry.get("plan")) and
                byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED" and
                all((state := self.check_role(current,r)["State"]).get("Running") is False and
                    state.get("Restarting") is False for r in runtime_roles(current)),
                "DEFERRED_INCOMPLETE_RETIREMENT_UNVERIFIED")
        # Canonical retirement has already completed. Never hash the large
        # journal while holding the separate PAPER EXIT/FCI/FI writer lock.
        try:
            verified = commit_incomplete_custody(self.root / DB_RELATIVE, plan=entry["plan"])
        except (ValueError, OSError, sqlite3.Error) as exc:
            raise Hold("DEFERRED_INCOMPLETE_CUSTODY_UNVERIFIED") from exc
        require(isinstance(verified, dict) and verified.get("state") == "INCOMPLETE_CUSTODY_VERIFIED" and
                CID.fullmatch(str(verified.get("receipt_sha256", ""))) and
                all(verified.get(k) == entry["plan"].get(k) for k in
                    ("source_sha", "source_tree", "producer_epoch", "session", "plan_sha256")),
                "DEFERRED_INCOMPLETE_CUSTODY_UNVERIFIED")
        require(self.deferred_image_custody(current) in self.receipt.get("deferred_recovery_custody", []),
                "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        completed = {**entry, "state": "INCOMPLETE_CUSTODY_VERIFIED", "receipt": verified}
        history = list(current.get("deferred_incomplete_custody", []))
        if completed not in history:
            history.append(completed)
        require(len(history) <= 64, "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        self.receipt["deferred_incomplete_custody"] = history
        proof = self.receipt["deferred_deploy_continuity"]
        proof["recovery_state"] = "INCOMPLETE_CUSTODY_VERIFIED"
        return completed

    def verify_incomplete_history(self, current):
        from scripts.rc6_deferred_incomplete_custody import verify_incomplete_custody
        history = current.get("deferred_incomplete_custody", [])
        require(isinstance(history, list) and len(history) <= 64, "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        seen = set()
        for entry in history:
            require(isinstance(entry, dict) and entry.get("state") == "INCOMPLETE_CUSTODY_VERIFIED" and
                    all(SHA.fullmatch(str(entry.get(k, ""))) for k in
                        ("candidate_sha", "candidate_tree", "predecessor_sha", "predecessor_tree")) and
                    ATTEMPT.fullmatch(str(entry.get("predecessor_attempt", ""))) and
                    IMAGE_ID.fullmatch(str(entry.get("predecessor_image_id", ""))),
                    "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
            plan, receipt = entry.get("plan"), entry.get("receipt")
            require(isinstance(plan, dict) and isinstance(receipt, dict) and
                    plan.get("source_sha") == entry["predecessor_sha"] and
                    plan.get("source_tree") == entry["predecessor_tree"] and
                    CID.fullmatch(str(plan.get("producer_epoch", ""))) and
                    plan["producer_epoch"] not in seen, "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
            seen.add(plan["producer_epoch"])
            images = [c for c in current.get("deferred_recovery_custody", []) if
                      c.get("source_sha") == entry["predecessor_sha"] and
                      c.get("source_tree") == entry["predecessor_tree"] and
                      c.get("image_id") == entry["predecessor_image_id"]]
            require(len(images) == 1 and self.deferred_image_custody(images[0]) == images[0],
                    "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
            try:
                observed = verify_incomplete_custody(self.root / DB_RELATIVE, plan=plan, receipt=receipt)
            except (ValueError, OSError, sqlite3.Error) as exc:
                raise Hold("DEFERRED_RECOVERY_CUSTODY_UNVERIFIED") from exc
            require(observed == receipt, "DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        if history:
            self.receipt["deferred_incomplete_custody"] = list(history)

    def resume_cleanup(self, current, current_path):
        pending = current.get("cleanup_pending")
        if not pending:
            return
        self.cleanup_runtime(pending)
        preserve = pending.get("preserve_image_for_deferred_recovery",False)
        require(type(preserve) is bool,"DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
        if preserve:
            require(any(c.get("image_id")==pending["image_id"] and c.get("source_sha")==pending["source_sha"] and
                        c.get("source_tree")==pending["source_tree"] for c in current.get("deferred_recovery_custody",[])) and
                    image_present(self.docker,pending["image_id"]),"DEFERRED_RECOVERY_CUSTODY_UNVERIFIED")
            current.setdefault("deferred_deploy_continuity",{})["predecessor_image_retained"]=True
        elif pending["image_id"] != current["image_id"] and image_present(self.docker, pending["image_id"]):
            remove_unreferenced_image(self.docker, pending["image_id"])
        current.pop("cleanup_pending")
        current["cleanup"] = {"state": "COMPLETE", "recovered_previous_cleanup": True}
        write_json(current_path, current)

    def effective_mapping_probe(self, image_id, attempt):
        cid = self.docker.call("container", "create", "--name", f"porota-rc6-probe-{attempt}",
            "--label", f"{PROJECT}=rc6", "--label", f"io.porota.attempt={attempt}",
            "--user", "0:0", "--read-only", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--pids-limit", "16", "--memory", "128m",
            "--cpus", "0.25", "--cpu-shares", str(CPU_SHARES["shadow"]),
            "--no-healthcheck", "--entrypoint", "python", image_id,
            "-c", "import time;time.sleep(60)")
        require(CID.fullmatch(cid), "PROBE_BIRTH_UNVERIFIED")
        primary_failed = False
        try:
            self.docker.call("container", "start", cid)
            before = self.inspect(cid)
            require(before.get("Image") == image_id and before.get("State", {}).get("Running") is True,
                    "PROBE_NOT_RUNNING")
            pid = before["State"].get("Pid")
            require(type(pid) is int and pid > 0, "PROBE_PID_UNVERIFIED")
            import select
            descriptor = os.pidfd_open(pid)
            try:
                poll = select.poll()
                poll.register(descriptor, select.POLLIN)
                for kind, expected, protected in (
                        ("uid_map", self.identity.uid, [item.pw_uid for item in pwd.getpwall()]),
                        ("gid_map", self.identity.gid, [item.gr_gid for item in grp.getgrall()])):
                    validate_zero_mapping(read_regular(Path(f"/proc/{pid}/{kind}"), 2048).decode(), expected,
                                          forbidden_ids=protected)
                require(os.stat(f"/proc/{pid}/ns/user").st_ino != os.stat("/proc/self/ns/user").st_ino,
                        "USER_NAMESPACE_REQUIRED")
                proof = self.docker.json("container", "exec", cid, "python", "-c",
                    "import os,json,pathlib; p=pathlib.Path('/sys/fs/cgroup'); print(json.dumps({'uid':os.getuid(),'gid':os.getgid(),'cpu':(p/'cpu.max').read_text().strip(),'memory':(p/'memory.max').read_text().strip(),'pids':(p/'pids.max').read_text().strip(),'cpu_weight':int((p/'cpu.weight').read_text())}))")
                validate_effective_limits(proof, memory=128 * 1024**2, pids=16, nanocpus=250_000_000)
                weight = proof.get("cpu_weight")
                require(type(weight) is int and 1 <= weight < 100, "EFFECTIVE_CPU_WEIGHT_UNVERIFIED")
                require(proof.get("uid") == 0 and proof.get("gid") == 0 and not poll.poll(0) and
                        self.inspect(cid)["State"]["Pid"] == pid, "EFFECTIVE_UID_MAPPING_CHANGED")
            finally:
                os.close(descriptor)
            return {"container_uid": 0, "host_uid": self.identity.uid, "host_gid": self.identity.gid,
                    "effective_cgroup_limits": "VERIFIED", "probe_cpu_weight": weight}
        except BaseException:
            primary_failed = True
            raise
        finally:
            # Only the CID returned by this create, never a name or a broad rm.
            try:
                current = self.inspect(cid)
                require(current.get("Image") == image_id and
                        (current.get("Config", {}).get("Labels") or {}).get("io.porota.attempt") == attempt,
                        "PROBE_CLEANUP_IDENTITY")
                if current.get("State", {}).get("Running"):
                    self.docker.call("container", "stop", "--time", "5", cid)
                self.docker.call("container", "rm", cid)
            except Exception as cleanup_exc:
                self.receipt["probe_cleanup_failure"] = failure_evidence(cleanup_exc)
                if not primary_failed:
                    raise

    def universe_preflight(self, image_id, attempt):
        """Probe the loaded immutable image before changing the installed roles.

        The rootless UID mapping has already been verified. Mount only the
        PAPER directory, including any SQLite WAL sidecars, read-only. No
        credential, network, provider, scheduler, or entry point is inherited.
        """
        database = no_alias(self.root / DB_RELATIVE)
        raw = self.docker.call(
            "container", "run", "--rm", "--pull", "never", "--name", f"porota-w10-{attempt}",
            "--user", "0:0", "--network", "none", "--read-only", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges:true", "--pids-limit", "32",
            "--memory", "512m", "--cpus", "1", "--no-healthcheck",
            "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
            "--env", f"{MARKET_PROVIDER_ENV}=IOL_REST", "--env", "EXECUTION_MODE=SIMULATION",
            "--env", "REAL_ORDER_CAPABILITY=BLOCKED", "--env", "ALLOW_REAL_ORDERS=false",
            "--mount", f"type=bind,src={database.parent},dst=/audit,readonly",
            "--entrypoint", "python", image_id, "-B", "-m", "scripts.rc6_w10_sector_map_preflight",
            "--database", f"/audit/{database.name}", timeout=60)
        records = [line.partition("=")[2] for line in raw.splitlines() if line.startswith("W10_UNIVERSE=")]
        require(len(records) == 1 and len(records[0]) <= 32768 and "W10_PREFLIGHT=GREEN" in raw.splitlines(),
                "W10_UNIVERSE_RECEIPT_MISSING")
        value = decode(records[0])
        require(isinstance(value, dict) and value.get("schema") == "porota.w10.universe.v1"
                and value.get("policy") == "BINDING" and value.get("paper_entry_authority") is False
                and value.get("source_sha") == self.receipt["source_sha"]
                and value.get("source_tree") == self.receipt["source_tree"]
                and re.fullmatch("[0-9a-f]{64}", str(value.get("scanner_sha256")))
                and "rows" not in value, "W10_UNIVERSE_RECEIPT_INVALID")
        totals, families = value.get("totals"), value.get("by_family")
        require(isinstance(totals, dict) and isinstance(families, dict) and families
                and {"physical", "scanner", "mapped", "unmapped", "scanner_hold", "requires_live"} <= totals.keys(),
                "W10_UNIVERSE_COUNTS_MISSING")
        for group in (totals, *families.values()):
            require(isinstance(group, dict) and group.keys() == totals.keys()
                    and all(type(count) is int and count >= 0 for count in group.values())
                    and group["scanner"] == group["scanner_hold"] + group["requires_live"]
                    and group["scanner"] == group["mapped"] + group["unmapped"],
                    "W10_UNIVERSE_GROUP_INVALID")
        require(totals["physical"] > 0 and totals["mapped"] > 0
                and all(total == sum(row[key] for row in families.values()) for key, total in totals.items()),
                "W10_UNIVERSE_TOTAL_INVALID")
        return value

    def prepare_environment(self, directory, release):
        config = parse_env(read_regular(self.root / ".env").decode())
        dashboard = parse_env(read_regular(self.root / "data/diagnosticos/dashboard_preview_v1633.env").decode())
        self.receipt["market_provider"] = "IOL_REST"
        observer, dashboard = runtime_environments(config, dashboard, release["source_sha"], release["source_tree"],
                                                   provider=self.receipt["market_provider"])
        configured = observer["POROTA_IOL_READS_PER_MINUTE"]
        self.receipt["iol_read_rate_mode"] = "AUTO" if configured == "AUTO" else "FIXED"
        self.receipt["iol_reads_per_minute"] = None if configured == "AUTO" else int(configured)
        self.receipt["fixed_income_sale_requested"] = (self.receipt["market_provider"] == "IOL_REST"
            or observer.get("POROTA_FI_HISTORICAL_PAPER_SALE") == "1")
        environments = {"observer": observer, "dashboard": dashboard}
        if self.receipt.get("shadow_isolated"):
            shadow_keys = {"POROTA_BUILD_SHA", "POROTA_CANDIDATE_TREE_SHA", MARKET_PROVIDER_ENV,
                           "SERVER_TIMEZONE", "DASHBOARD_OPERATION_MODE", "EXECUTION_MODE",
                           "REAL_ORDER_CAPABILITY", "MAX_DAILY_LOSS_PCT", "POROTA_CONTRACT_EVIDENCE_MODE"}
            environments["shadow"] = {key: value for key, value in observer.items()
                                      if key.startswith("PAPER_") or key in shadow_keys or key in ARCHIVE_LOCAL_HISTORY}
            observer[SHADOW_ISOLATED_ENV] = "1"
        for role, values in environments.items():
            require(all("\n" not in v and "\r" not in v for v in values.values()), "ENV_INVALID")
            atomic_write(directory / (role + ".env"),
                         ("\n".join(f"{key}={value}" for key, value in values.items()) + "\n").encode())
        write_iol_credentials(directory / IOL_CREDENTIALS_FILE, config)
        operator = no_alias(self.identity.operator)
        meta = operator.stat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == self.identity.uid and not meta.st_mode & 0o077,
                "OPERATOR_CUSTODY_REQUIRED")
        require(os.access(self.root / "data", os.W_OK) and os.access(self.root / DB_RELATIVE, os.W_OK),
                "EXISTING_DATA_WRITE_ACCESS_REQUIRED")
        values = {"POROTA_ROOT": str(self.root), "POROTA_ENV_DIR": str(directory),
                  "POROTA_OPERATOR_DIR": str(operator), "POROTA_IMAGE_ID": release["image_id"],
                  "POROTA_ATTEMPT": self.receipt["attempt"]}
        require(not any("\n" in value or "\r" in value or "$" in value for value in values.values()), "COMPOSE_PATH_INVALID")
        atomic_write(directory / "compose.env", ("\n".join(f"{k}={v}" for k, v in values.items()) + "\n").encode())

    def compose(self, release_dir, directory, *args):
        source = release_dir.parent / "source/compose.rootless.yml"
        require(source.is_file() and not source.is_symlink(), "COMPOSE_SOURCE_REQUIRED")
        return self.docker.call("compose", "--project-name", "porota-rc6-" + self.receipt["attempt"].lower(),
            "--file", source, "--env-file", directory / "compose.env", *args, timeout=180)

    def retire(self, document):
        for role in reversed(runtime_roles(document)):
            if role not in document["roles"]:
                continue
            item = self.check_role(document, role)
            # A quiesced predecessor must not return after a daemon/host boot.
            self.docker.call("container", "update", "--restart=no", item["Id"])
            if item["State"].get("Running"):
                self.docker.call("container", "stop", "--time", "30", item["Id"], timeout=45)
            retired = self.check_role(document, role)
            require(retired["State"].get("Running") is False and retired["State"].get("Restarting") is False and
                    retired.get("HostConfig", {}).get("RestartPolicy", {}).get("Name") == "no", "RUNTIME_STOP_UNVERIFIED")

    def cleanup_runtime(self, document):
        for role in reversed(runtime_roles(document)):
            if role not in document["roles"]:
                continue
            item = self.check_role(document, role)
            require(item["State"].get("Running") is False, "ACTIVE_CONTAINER_CLEANUP_FORBIDDEN")
            self.docker.call("container", "rm", item["Id"])
        project = "porota-rc6-" + document["attempt"].lower()
        for network in self.docker.call("network", "ls", "--quiet", "--no-trunc", "--filter",
                                        "label=com.docker.compose.project=" + project).splitlines():
            require(CID.fullmatch(network), "NETWORK_ID_INVALID")
            rows = self.docker.json("network", "inspect", network)
            require(len(rows) == 1 and rows[0].get("Labels", {}).get("com.docker.compose.project") == project and
                    not rows[0].get("Containers"), "NETWORK_CLEANUP_UNVERIFIED")
            self.docker.call("network", "rm", network)

    def discover_attempt(self, document):
        """Recover partial compose creation by immutable attempt labels."""
        roles = {}
        for cid in self.docker.call("container", "ls", "--all", "--quiet", "--no-trunc",
                "--filter", f"label={PROJECT}=rc6", "--filter",
                "label=io.porota.attempt=" + document["attempt"]).splitlines():
            item = self.inspect(cid)
            role = (item.get("Config", {}).get("Labels") or {}).get("io.porota.role")
            require(role in runtime_roles(document) and role not in roles, "ATTEMPT_CLEANUP_AMBIGUOUS")
            validate_container(item, role=role, image_id=document["image_id"],
                source_sha=document["source_sha"], source_tree=document["source_tree"],
                attempt=document["attempt"], root=self.root, operator=self.identity.operator,
                market_provider=document.get("market_provider", "PPI"), attempts=self.identity.state / "attempts",
                shadow_isolated=document.get("shadow_isolated", False))
            roles[role] = cid
        return dict(document, roles=roles)

    def postflight(self, document, started, *, budget=1200, sleep=time.sleep, clock=time.monotonic, guard=None):
        provider = document.get("market_provider", "PPI")
        isolated = document.get("shadow_isolated", False)
        deadline = clock() + budget
        parked_first = None
        from rc6_shadow_runtime.learning_clock import workload_reason
        from rc6_shadow_runtime.daily_work import parked_expected
        db = self.root / DB_RELATIVE
        parked_root = db.parent / "artifacts" / db.name / "dynamic-shadow"
        while clock() < deadline:
            if guard:
                guard()
            dashboard = self.check_role(document, "dashboard")
            observer = self.check_role(document, "observer")
            require(all(item["State"].get("Running") is True for item in (dashboard, observer)), "RUNTIME_PROCESS_STOPPED")
            row = self.docker.json("container", "exec", document["roles"]["observer"],
                                   "python", "-c", RUNTIME_PROBE)
            now = datetime.now(timezone.utc)
            status = classify_runtime(row, now=now, started=started, provider=provider)
            expected_sale = (row.get("expected_fixed_income_sale") or {}
                             if provider == "IOL_REST" or document.get("fixed_income_sale_requested") else None)
            controller = classify_controller(row.get("controller"), source_sha=document["source_sha"],
                source_tree=document["source_tree"], now=now, started=started, expected_sale=expected_sale,
                provider=provider, shadow_isolated=isolated)
            self.receipt["controller"] = controller
            health = dashboard["State"].get("Health", {}).get("Status")
            if health == "healthy" and status["status"] == "READY" and controller["status"] == "READY":
                evidence = {"dashboard": "healthy", "observer": "running", "orders_guard": "BLOCKED",
                            "source_alert": status["source_alert"], "paper_readiness": "FAIL_CLOSED_PER_INSTRUMENT"}
                if provider == "IOL_REST":
                    owner = row.get("iol_gateway") or {}
                    children = row["controller"]["children"]
                    if (owner.get("owner_pid") != children["iol_gateway"]["pid"] or
                            owner.get("registered") != {role: children[role]["pid"] for role in ("scanner", "exit_reader")}):
                        sleep(5)
                        continue
                    validate_iol_rate_receipt(document, owner)
                    selector = classify_paper_selector(row.get("paper_operational_selection"), controller=row["controller"],
                        session_state=row.get("session_state"), source_sha=document["source_sha"],
                        source_tree=document["source_tree"], now=now, started=started)
                    self.receipt["paper_operational_selection"] = selector
                    if selector["status"] != "READY":
                        sleep(5)
                        continue
                    evidence["paper_operational_selection"] = selector["receipt"]
                    capture = row.get("performance_capture") or {}
                    try:
                        capture_at = datetime.fromisoformat(capture.get("observed_at", ""))
                    except (TypeError, ValueError):
                        capture_at = None
                    if (capture.get("source_sha") != document["source_sha"]
                            or capture.get("source_tree") != document["source_tree"]
                            or capture_at is None or capture_at.tzinfo is None
                            or not started <= capture_at <= now):
                        self.receipt["performance_capture"] = {
                            "status": "PENDING", "reason": "PERFORMANCE_CAPTURE_RECEIPT_MISSING_OR_STALE"}
                        sleep(5)
                        continue
                    self.receipt["performance_capture"] = capture
                    evidence.update({"iol_gateway": owner, "ppi_auth": row["ppi_auth"],
                                     "market_session": row["session_state"]})
                if isolated:
                    shadow = self.check_role(document, "shadow")
                    require(shadow["State"].get("Running") is True and not shadow["State"].get("OOMKilled"),
                            "SHADOW_PROCESS_STOPPED")
                    # Audited non-trading days must prove the actual deployed
                    # SHADOW has parked twice, without requiring an invented
                    # fresh analytical cut. Do this before the existing
                    # resource probes so their work is not repeated per poll.
                    if provider == "IOL_REST":
                        phase = workload_reason(now)
                        try:
                            expected_parked = parked_expected(parked_root, now)
                        except (OSError, ValueError, KeyError, TypeError, AttributeError):
                            self.receipt["shadow_parked"] = {"status": "PENDING",
                                "reason": "SHADOW_PARKED_CUSTODY_UNVERIFIED"}
                            parked_first = None
                            sleep(10)
                            continue
                        if expected_parked is not None:
                            parked = self.docker.json("container", "exec", document["roles"]["shadow"],
                                "python", "-B", "-c", SHADOW_PARKED_PROBE, timeout=10)
                            parked_gate = classify_shadow_parked(parked, parked_first, root=parked_root,
                                source_sha=document["source_sha"], source_tree=document["source_tree"],
                                now=datetime.now(timezone.utc), started=started)
                            self.receipt["shadow_parked"] = parked_gate
                            if parked_gate["status"] != "READY":
                                parked_first = parked_gate.get("receipt")
                                sleep(10)
                                continue
                            require(parked_gate["prior_safety_gate"] != "BLOCKED",
                                    "SHADOW_PRIOR_SAFETY_INCIDENT")
                            evidence["shadow_parked"] = parked_gate
                        elif phase not in {"OPEN_CAPTURE_ONLY", "POSTCLOSE_ELIGIBLE"}:
                            # Missing completion, missed window or unaudited
                            # calendar can never receive a false PARKED green.
                            self.receipt["shadow_parked"] = {"status": "PENDING", "reason": phase,
                                "source_freshness_renewed": False, "learning_validated": False}
                            parked_first = None
                            sleep(10)
                            continue
                        else:
                            parked_first = None
                            evidence["shadow_parked"] = {"status": "NOT_APPLICABLE", "reason": phase,
                                "source_freshness_renewed": False, "learning_validated": False}
                    profiles = {role: self.docker.json("container", "exec", document["roles"][role],
                                                      "python", "-B", "-c", RESOURCE_PROBE, role, timeout=10)
                                for role in runtime_roles(document)}
                    validate_resource_evidence(profiles)
                    parked_gate = evidence.get("shadow_parked") or {}
                    if parked_gate.get("status") == "READY":
                        worker = profiles["shadow"]["worker"]
                        parked = parked_gate["receipt"]
                        if (worker.get("pid") != parked["worker_pid"]
                                or worker.get("start_ticks") != parked["worker_start_ticks"]):
                            self.receipt["shadow_parked"] = {"status": "PENDING",
                                "reason": "SHADOW_WORKER_CHANGED_AFTER_PARKED_RECEIPT"}
                            parked_first = None
                            sleep(10)
                            continue
                    evidence["resources"] = profiles
                return evidence
            sleep(5)
        raise Hold("RUNTIME_STARTUP_TIMEOUT")

    def deploy(self, release_dir, source_sha, source_tree, attempt, *, transition=None, guard=None,
               fi_admin=None, shadow_maintenance_pause_sha256=None):
        from scripts.porota_release import verify_release
        require(SHA.fullmatch(source_sha) and SHA.fullmatch(source_tree) and ATTEMPT.fullmatch(attempt),
                "RELEASE_COORDINATES_INVALID")
        if fi_admin is not None:
            require(transition is None and type(fi_admin) is dict and
                    set(fi_admin) == {"target_sha256", "approval_comment_id", "plan_sha256"} and
                    fi_admin_request(fi_admin["target_sha256"], fi_admin["approval_comment_id"],
                                     fi_admin["plan_sha256"]) == fi_admin, "FI_ADMIN_REQUEST_INVALID")
        maintenance_options = {}
        if shadow_maintenance_pause_sha256 is not None:
            require(transition is None and fi_admin is None and
                    type(shadow_maintenance_pause_sha256) is str and
                    CID.fullmatch(shadow_maintenance_pause_sha256),
                    "SHADOW_MAINTENANCE_REQUEST_INVALID")
            maintenance_options["shadow_maintenance_pause_sha256"] = shadow_maintenance_pause_sha256
        release_dir = no_alias(release_dir)
        release = verify_release(release_dir, expected_sha=source_sha, expected_tree=source_tree)
        download_path = release_dir.parent / "download.json"
        download = (download_evidence(read_regular(download_path, 4096), release)
                    if download_path.exists() or download_path.is_symlink() else {})
        manifest = read_regular(release_dir / "porota-deploy-bundle-v2-manifest.json", 2 * 1024**2)
        require(hashlib.sha256(manifest).hexdigest() ==
                release["members"]["porota-deploy-bundle-v2-manifest.json"]["sha256"], "MANIFEST_CHANGED")
        require(IMAGE_ID.fullmatch(release["image_id"]), "IMAGE_ID_INVALID")
        self.receipt.update({key: release[key] for key in ("source_sha", "source_tree", "image_id")})
        self.receipt.update(download)
        self.receipt["attempt"] = attempt
        self.receipt["shadow_isolated"] = True
        phases = self.receipt["deployment_phases"] = {
            "physical_installation": {"state": "NO_VERIFICADO"},
            "initial_health": {"state": "NO_VERIFICADO"},
            "integral_audit": {"state": "NO_VERIFICADO", "reason": "ACTIONS_POSTFLIGHT_PENDING"},
        }
        private_dir(self.identity.state)
        wait_seconds = DEPLOY_LOCK_WAIT_SECONDS if transition is None else 0
        # Advisory only: a known v2 launcher can honor writer intent, and
        # PREOPEN/OPEN must not suppress new source jobs for this drain. The
        # authoritative deferred and EXIT checks remain under the main EX lock.
        admission = False
        if transition is None and (self.identity.state / "current.json").exists():
            from co_market_sessions_hf6 import byma_paper_spot_phase
            try:
                seen_launcher, _ = scheduler_launcher_plan(self.identity)
                admission = (seen_launcher["sha256"] == seen_launcher["expected_sha256"]
                             and byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED")
            except Hold:
                pass  # No writer intent without verified launcher custody.
        with deploy_owner_lock(self.identity, wait_seconds=wait_seconds, admission=admission) as deploy_lock_fd:
            if guard:
                guard()
            daemon_id = self.boundary()
            self.receipt["daemon_id"] = daemon_id
            current_path = self.identity.state / "current.json"
            current = decode(read_regular(current_path)) if current_path.exists() else None
            require(current is not None or transition is not None, "INITIAL_MIGRATION_REQUIRED")
            if maintenance_options:
                # No same-release retirement through an emergency capability.
                # The candidate must have a new exact source AND tree, before
                # any cleanup, image load, or predecessor mutation.
                require(current["source_sha"] != source_sha and current["source_tree"] != source_tree,
                        "SHADOW_MAINTENANCE_REPLACEMENT_REQUIRED")
            if current:
                require(current.get("fi_admin_recovery") is None and
                        current.get("fi_admin_pending_custody") is None, "FI_ADMIN_RECOVERY_REQUIRED")
                if current.get("state") == "NO_VERIFICADO" and current.get("fi_admin_committed") is not None:
                    require(fi_admin is None, "FI_ADMIN_ALREADY_COMMITTED_RECONCILE")
                require(transition is not None or current.get("migration_pending") is not True,
                        "INITIAL_MIGRATION_INCOMPLETE_USE_MIGRATE")
                require(current.get("daemon_id") == daemon_id and
                        (current.get("state") == "VALIDADO_RUNTIME" or
                         current.get("state") == "NO_VERIFICADO" and (current.get("fix_forward_ready") is True or
                         transition is not None and current.get("migration_pending") is True and
                         current.get("cleanup", {}).get("state") == "COMPLETE" and not current.get("roles"))),
                        "CURRENT_STATE_UNVERIFIED")
            self.check_inventory(current, allow_empty_migration=transition is not None)
            launcher_plan = scheduler_launcher_plan(self.identity)[0] if transition is None else None
            if launcher_plan is not None:
                self.receipt["scheduler_admission"] = {"state": "PREFLIGHT_OK", "writer_intent": admission,
                    "launcher_sha256": launcher_plan["sha256"]}
            if transition is not None:
                self.receipt["migration_pending"] = True
            if current:
                self.resume_cleanup(current, current_path)
                if current.get("deferred_recovery_custody"):
                    self.receipt["deferred_recovery_custody"]=list(current["deferred_recovery_custody"])
                if current.get("cold2_custody"):
                    self.receipt["cold2_custody"] = list(current["cold2_custody"])
                self.verify_cold2_history(current, deploy_lock_fd)
                self.verify_incomplete_history(current)
                if current.get("fi_admin_committed"):
                    self.receipt["fi_admin_committed"] = verify_committed_fi_admin(
                        self.root / DB_RELATIVE, current["fi_admin_committed"])
            directory = private_attempts_dir(self.identity) / attempt
            require(not directory.exists(), "ATTEMPT_EXISTS_READ_ONLY_RCA_REQUIRED")
            private_dir(directory)
            before = database_snapshot(self.root / DB_RELATIVE)
            self.receipt["database"] = before
            self.prepare_environment(directory, release)
            first_iol = (self.receipt.get("market_provider") == "IOL_REST" and
                         (current or {}).get("market_provider", "PPI") == "PPI")
            if first_iol:
                require_iol_cutover_flat(self.root / DB_RELATIVE)
            disk_before = shutil.disk_usage(self.identity.store).free
            data_free = shutil.disk_usage(self.root / "data").free
            required = required_free_bytes(release)
            self.receipt["storage"] = {"free_before": disk_before, "required_before_load": required,
                "data_free_before": data_free, "data_required_reserve": 2147483648,
                "docker_device": self.identity.store.stat().st_dev,
                "data_device": (self.root / "data").stat().st_dev}
            require(disk_before >= required, "ROOTLESS_DISK_CAPACITY")
            require(data_free >= 2147483648, "DATA_DISK_CAPACITY")
            self.receipt["release_manifest_sha256"] = persist_release(self.identity, release_dir, release, manifest)
            host_sources = preserved_source_plan(self.root, self.identity, release, manifest) if transition is None else []
            journal = directory / "receipt.json"
            write_json(journal, self.receipt)
            image_was_present = image_present(self.docker, release["image_id"])
            transitioned = False
            retire_started = False
            committed = False
            incomplete = initial_incomplete = None
            initial_maintenance = prepared_maintenance = None
            initial_cold2 = cold2 = None
            same_iol = bool(current and current.get("market_provider") == self.receipt.get("market_provider")
                            == "IOL_REST")
            predecessor = (NativeFundTransfer(self.identity, current, self.receipt)
                           if transition is None and same_iol and current.get("source_sha") != source_sha
                           and current.get("source_tree") != source_tree and current.get("attempt") != attempt else None)
            admin = None
            try:
                if transition is None:
                    self.receipt["phase"] = "COLD2_ROOTLESS_PREFLIGHT"
                    initial_cold2 = self.cold2_plan(current, deploy_lock_fd)
                    if initial_cold2 is not None:
                        require(predecessor is not None and not maintenance_options and fi_admin is None,
                                "COLD2_ROOTLESS_COMBINED_TRANSITION_UNSUPPORTED")
                    self.receipt["phase"] = "DEFERRED_LEARNING_CONTINUITY_PREFLIGHT"
                    initial_incomplete = self.deferred_preflight(current, **maintenance_options)
                    require(initial_cold2 is None or initial_incomplete is None,
                            "COLD2_ROOTLESS_COMBINED_TRANSITION_UNSUPPORTED")
                    if maintenance_options:
                        initial_maintenance = self.receipt["deferred_deploy_continuity"]["maintenance_pause"]
                    self.receipt["phase"] = "PAPER_EXIT_CONTINUITY_PREFLIGHT"
                    if fi_admin is not None:
                        require(predecessor is not None and self.observer_owns_exit(current),
                                "FI_ADMIN_ACTIVE_OWNER_REQUIRED")
                        admin = FiAdminCancellation(self, predecessor, fi_admin)
                        self.receipt["fi_admin_cancellation"] = admin.receipt
                    with self.exit_handoff(current, before, same_iol=same_iol, read_only=True,
                                           predecessor=predecessor, **({"fi_admin": admin} if admin else {})):
                        pass
                self.receipt["phase"] = "LOAD"
                self.docker.call("image", "load", "--input", release_dir / "porota-predeploy-image.tar.gz", timeout=600)
                self.receipt["phase"] = "IMAGE_INSPECT"
                images = self.docker.json("image", "inspect", release["image_id"])
                require(len(images) == 1 and images[0].get("Id") == release["image_id"], "LOADED_IMAGE_ID_MISMATCH")
                env = parse_env("\n".join(images[0].get("Config", {}).get("Env", [])))
                require(env.get("POROTA_BUILD_SHA") == source_sha and env.get("POROTA_CANDIDATE_TREE_SHA") == source_tree,
                        "LOADED_IMAGE_SOURCE_MISMATCH")
                require(shutil.disk_usage(self.identity.store).free >= 2147483648, "ROOTLESS_POSTLOAD_RESERVE")
                require(shutil.disk_usage(self.root / "data").free >= 2147483648, "DATA_POSTLOAD_RESERVE")
                self.receipt["phase"] = "MAPPING_PROBE"
                self.receipt["uid_mapping"] = self.effective_mapping_probe(release["image_id"], attempt)
                if self.receipt.get("market_provider") == "IOL_REST":
                    self.receipt["phase"] = "UNIVERSE_PREFLIGHT"
                    self.receipt["sector_universe"] = self.universe_preflight(release["image_id"], attempt)
                self.receipt["phase"] = "CREATE"
                self.compose(release_dir, directory, "create", "--no-build", "--pull", "never")
                for role in runtime_roles(self.receipt):
                    cid = self.compose(release_dir, directory, "ps", "--all", "--quiet", role)
                    require(CID.fullmatch(cid), "CANDIDATE_BIRTH_UNVERIFIED")
                    self.receipt["roles"][role] = cid
                    self.check_role(self.receipt, role)
                    write_json(journal, self.receipt)
                require(database_snapshot(self.root / DB_RELATIVE) == before, "DATABASE_CHANGED_IDENTITY")
                if guard:
                    guard()
                if first_iol:
                    require_iol_cutover_flat(self.root / DB_RELATIVE)
                handoff = nullcontext()
                carried_by_state = {}
                transfer_receipt = {}
                if transition is None:
                    self.receipt["phase"] = "COLD2_ROOTLESS_PREFLIGHT"
                    cold2 = self.cold2_plan(current, deploy_lock_fd, hash_pack=False)
                    require(cold2 == initial_cold2, "COLD2_ROOTLESS_PLAN_CHANGED")
                    self.receipt["phase"] = "DEFERRED_LEARNING_CONTINUITY_PREFLIGHT"
                    incomplete = self.deferred_preflight(current, **maintenance_options)
                    require(incomplete == initial_incomplete, "DEFERRED_INCOMPLETE_PLAN_CHANGED")
                    if maintenance_options:
                        prepared_maintenance = self.receipt["deferred_deploy_continuity"]["maintenance_pause"]
                        require(prepared_maintenance == initial_maintenance and incomplete is None,
                                "SHADOW_MAINTENANCE_PAUSE_CHANGED")
                    if incomplete is not None:
                        self.confirm_incomplete_preflight(current, incomplete)
                        self.receipt["deferred_incomplete_pending"] = incomplete
                    self.receipt["phase"] = "PAPER_EXIT_CONTINUITY"
                    handoff = self.exit_handoff(current, before, same_iol=same_iol,
                                                carried_by_state=carried_by_state, predecessor=predecessor,
                                                transfer_receipt=transfer_receipt,
                                                **({"fi_admin": admin} if admin else {}))
                with handoff as carried_funds:
                    if carried_funds is not None:
                        self.receipt["paper_exit_continuity"] = {
                            **transfer_receipt,
                            **_fund_handoff_counts(carried_funds, carried_by_state),
                            "paper_book_flat": carried_funds == 0 and admin is None,
                            "checked_at": datetime.now(timezone.utc).isoformat(),
                        }
                    # Never hold the EXIT reservation while scanning deferred
                    # files. Recheck only the source clock at the final boundary.
                    deferred=self.receipt.get("deferred_deploy_continuity",{})
                    if maintenance_options:
                        # No journal scans while the EXIT writer reservation
                        # is held. Recheck the exact PAUSE capability instead;
                        # absence of evidence is checked after normal retirement.
                        require(self.shadow_maintenance_pause(current, shadow_maintenance_pause_sha256)
                                == prepared_maintenance, "SHADOW_MAINTENANCE_PAUSE_CHANGED")
                    elif deferred.get("enabled") is True and deferred.get("recovery_state")!="OFFLINE_RECOVERY_REQUIRED":
                        from co_market_sessions_hf6 import byma_paper_spot_phase
                        require(byma_paper_spot_phase(datetime.now(timezone.utc)) not in {"PREOPEN","OPEN"},
                                "DEFERRED_LEARNING_CONTINUITY_BLOCKED")
                    if cold2 is not None:
                        from co_market_sessions_hf6 import byma_paper_spot_phase
                        require(self.cold2_pause() == cold2["operator_pause"] and
                                byma_paper_spot_phase(datetime.now(timezone.utc)) == "CLOSED",
                                "COLD2_ROOTLESS_ADMISSION_CHANGED")
                        self.cold2_lock_held(deploy_lock_fd)
                    self.receipt["phase"] = "QUIESCE"
                    transitioned = True  # A partially failed transition is still a mutation attempt.
                    if incomplete is not None:
                        # Durable before any retirement. Even a crash before
                        # the custody move preserves the exact recovery plan.
                        current["deferred_incomplete_pending"] = incomplete
                        if admin is not None:
                            # On hard interruption before the durable admin
                            # receipt, require exact accounting RCA; never
                            # silently repeat or skip an unverified commit.
                            current["fi_admin_pending_custody"] = dict(admin.request)
                        write_json(current_path, current)
                    write_json(journal, self.receipt)
                    provider = self.receipt.get("market_provider", "PPI")
                    publish_release_marker(self.root, release, validated=False, manifest=manifest, provider=provider)
                    if transition:
                        # Producer and consumer share this process, user lock and
                        # the bootstrap's root-owned global lock. No supplied flag.
                        self.receipt["legacy_quiescence"] = transition()
                    if current:
                        if cold2 is not None:
                            self.receipt["cold2_pending"] = cold2
                            current.update(state="NO_VERIFICADO", fix_forward_ready=False, cold2_pending=cold2)
                            # Fence private state before the first real stop;
                            # persist the exact immutable recovery coordinates.
                            write_json(current_path, current)
                            write_json(journal, self.receipt)
                        if maintenance_options:
                            # Durable before the first container stop. A hard
                            # interruption cannot leave a falsely validated
                            # private marker for a partially retired runtime.
                            retiring = dict(current, state="NO_VERIFICADO", fix_forward_ready=False,
                                            shadow_maintenance_transition=dict(prepared_maintenance))
                            write_json(current_path, retiring)
                        retire_started = True
                        self.retire(current)
                    if carried_funds is not None:
                        self.receipt["paper_exit_continuity"]["writer_reserved_through_retire"] = True
                    elif cold2 is not None:
                        # A stopped retry with no native FCI obligations takes
                        # the same writer reservation but returns no flat-book
                        # claim. The custody guard proves the complete book.
                        require(predecessor is not None and predecessor.confirm_stopped(),
                                "COLD2_ROOTLESS_PAPER_HANDOFF_UNVERIFIED")
                        self.receipt["paper_exit_continuity"] = {"writer_reserved_through_retire": True,
                            "paper_book_flat": None, "stopped_observer_rechecked": True,
                            "checked_at": datetime.now(timezone.utc).isoformat()}
                if admin is not None:
                    require(admin.receipt.get("state") == "CANCELLED_ADMIN", "FI_ADMIN_RECEIPT_UNVERIFIED")
                    self.receipt["paper_exit_continuity"]["paper_book_flat"] = carried_funds == 0
                    if incomplete is not None:
                        # FI transaction already committed under its writer
                        # reservation. Persist proof before an independent
                        # filesystem transfer can fail; no repeated admin sale.
                        current["fi_admin_committed"] = dict(admin.receipt)
                        current.pop("fi_admin_pending_custody", None)
                        self.receipt["fi_admin_committed"] = dict(admin.receipt)
                        write_json(current_path, current)
                if incomplete is not None:
                    self.receipt["phase"] = "DEFERRED_INCOMPLETE_CUSTODY"
                    write_json(journal, self.receipt)
                    self.commit_incomplete_handoff(current, incomplete)
                    self.receipt.pop("deferred_incomplete_pending", None)
                    current.pop("deferred_incomplete_pending", None)
                    current["deferred_incomplete_custody"] = list(self.receipt["deferred_incomplete_custody"])
                    current["deferred_recovery_custody"] = list(self.receipt["deferred_recovery_custody"])
                    write_json(current_path, current)
                if maintenance_options:
                    self.receipt["phase"] = "DEFERRED_SHADOW_MAINTENANCE_VERIFY"
                    write_json(journal, self.receipt)
                    # A producer may have created a journal between the last
                    # provisional observation and actual retirement. Inspect
                    # the now-stopped exact predecessor, outside the EXIT
                    # reservation. On error the ordinary fix-forward failure
                    # path retains its image/data and never starts the candidate.
                    self.confirm_shadow_maintenance_retired(current, shadow_maintenance_pause_sha256,
                                                            prepared_maintenance)
                if cold2 is not None:
                    self.receipt["phase"] = "COLD2_ROOTLESS_CUSTODY"
                    write_json(journal, self.receipt)
                    history = self.commit_cold2_handoff(current, cold2, deploy_lock_fd, before,
                                                       predecessor, transfer_receipt, guard=guard)
                    current.pop("cold2_pending", None)
                    self.receipt.pop("cold2_pending", None)
                    current["cold2_custody"] = history
                    write_json(current_path, current)
                    write_json(journal, self.receipt)
                    require(self.cold2_pause() == cold2["operator_pause"], "COLD2_ROOTLESS_ADMISSION_CHANGED")
                elif transition is None:
                    # A new failed queue can appear after provisional
                    # preflight, while the predecessor is still alive.
                    self.confirm_no_new_cold2(current)
                self.receipt["phase"] = "START"
                write_json(journal, self.receipt)
                started = datetime.now(timezone.utc)
                for role in runtime_roles(self.receipt):
                    if guard:
                        guard()
                    self.check_role(self.receipt, role)
                    self.docker.call("container", "start", self.receipt["roles"][role])
                phases["physical_installation"]["containers_started_at"] = datetime.now(timezone.utc).isoformat()
                self.receipt["phase"] = "POSTFLIGHT"
                write_json(journal, self.receipt)
                self.receipt["health"] = self.postflight(self.receipt, started, guard=guard)
                if guard:
                    guard()
                require(database_snapshot(self.root / DB_RELATIVE) == before, "DATABASE_CHANGED_IDENTITY")
                if transfer_receipt:
                    preserved = predecessor.confirm(self.root / DB_RELATIVE)
                    require(preserved == transfer_receipt["native_ledger_sha256"], _FUND_LEDGER)
                    self.receipt["paper_exit_continuity"]["native_prefixes_verified_after_start"] = True
                if admin is not None:
                    admin.confirm(self.root / DB_RELATIVE)
                phases["initial_health"].update(state="VALIDADO_RUNTIME", observed_at=datetime.now(timezone.utc).isoformat())
                if host_sources:
                    self.receipt["phase"] = "PRESERVED_HOST_SOURCES"
                    self.receipt["preserved_host_sources"] = install_preserved_sources(host_sources)
                if launcher_plan is not None:
                    self.receipt["phase"] = "SCHEDULER_LAUNCHER"
                    self.receipt["scheduler_launcher"] = install_scheduler_launcher(self.identity, launcher_plan)
                self.receipt.update({"state": "VALIDADO_RUNTIME", "real_orders_sent": 0,
                                     "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION"})
                if current:
                    self.receipt["cleanup_pending"] = {key: current[key] for key in
                        ("source_sha", "source_tree", "image_id", "attempt", "roles")}
                    if any(c.get("image_id")==current["image_id"] and c.get("source_sha")==current["source_sha"] and
                           c.get("source_tree")==current["source_tree"] for c in self.receipt.get("deferred_recovery_custody",[])):
                        self.receipt["cleanup_pending"]["preserve_image_for_deferred_recovery"]=True
                    for field in ("market_provider", "shadow_isolated"):
                        if field in current:
                            self.receipt["cleanup_pending"][field] = current[field]
                physical_evidence = {"startup_verified": True,
                                     "data_free_bytes": shutil.disk_usage(self.root / "data").free,
                                     "docker_free_bytes": shutil.disk_usage(self.identity.store).free}
                publish_release_marker(self.root, release, validated=True, manifest=manifest, download=download,
                                       provider=provider, physical_evidence=physical_evidence)
                phases["physical_installation"].update(state="DESPLEGADO", observed_at=datetime.now(timezone.utc).isoformat())
                write_json(current_path, self.receipt)
                committed = True
                self.receipt["phase"] = "CLEANUP"
                cleanup_before = shutil.disk_usage(self.identity.store).free
                if current:
                    self.resume_cleanup(self.receipt, current_path)
                cleanup_after = shutil.disk_usage(self.identity.store).free
                self.receipt["cleanup"] = {"state": "COMPLETE",
                    "free_bytes_before": cleanup_before, "free_bytes_after": cleanup_after,
                    "reclaimed_bytes": max(0, cleanup_after - cleanup_before)}
                self.receipt["storage"]["data_free_after"] = shutil.disk_usage(self.root / "data").free
                self.receipt["phase"] = "COMPLETE"
                write_json(current_path, self.receipt)
                write_json(journal, self.receipt)
                return self.receipt
            except Exception as exc:
                self.receipt.update({"state": "VALIDADO_RUNTIME" if committed else "NO_VERIFICADO", **failure_evidence(exc),
                                     "transition_started": transitioned, "action": "FIX_FORWARD_ONLY"})
                ended = datetime.now(timezone.utc).isoformat()
                if not committed:
                    phases["physical_installation"].update(state="BLOQUEADO", observed_at=ended,
                                                          reason=self.receipt["failure_signature"])
                if self.receipt["phase"] == "POSTFLIGHT" and phases["initial_health"]["state"] != "VALIDADO_RUNTIME":
                    phases["initial_health"].update(state="BLOQUEADO", observed_at=ended,
                                                    reason=self.receipt["failure_signature"])
                self.receipt["cleanup"] = {"state": "INCOMPLETE", "reclaimed_bytes": 0}
                if committed:
                    # Housekeeping failure cannot tear down the validated replacement.
                    write_json(current_path, self.receipt)
                else:
                    try:
                        cleanup_before = shutil.disk_usage(self.identity.store).free
                        born = self.discover_attempt(self.receipt)
                        self.retire(born)
                        self.cleanup_runtime(born)
                        require(not self.discover_attempt(self.receipt)["roles"], "ATTEMPT_CLEANUP_INCOMPLETE")
                        if not image_was_present and image_present(self.docker, release["image_id"]):
                            removal = remove_unreferenced_image(self.docker, release["image_id"])
                            require(removal != "RETAINED_REFERENCED", "ATTEMPT_IMAGE_STILL_REFERENCED")
                        cleanup_after = shutil.disk_usage(self.identity.store).free
                        self.receipt["cleanup"] = {"state": "COMPLETE", "free_bytes_before": cleanup_before,
                            "free_bytes_after": cleanup_after, "reclaimed_bytes": max(0, cleanup_after - cleanup_before)}
                    except Exception as cleanup_exc:
                        self.receipt["cleanup"].update(failure_evidence(cleanup_exc))
                    if transitioned:
                        publish_release_marker(self.root, release, validated=False, manifest=manifest,
                                               provider=self.receipt.get("market_provider", "PPI"))
                        failed = dict(current or self.receipt)
                        if not current:
                            failed["roles"] = {}
                        failed.update({"state": "NO_VERIFICADO", "failure_signature": self.receipt["failure_signature"],
                            "fix_forward_ready": self.receipt["cleanup"]["state"] == "COMPLETE" and
                                bool(current or self.receipt.get("legacy_quiescence", {}).get("state") == "QUIESCENT")})
                        if retire_started:
                            guard_fi_admin_recovery(failed, admin)
                            if maintenance_options:
                                failed["shadow_maintenance_transition"] = dict(prepared_maintenance)
                        write_json(current_path, failed)
                write_json(journal, self.receipt)
                if isinstance(exc, Hold):
                    raise
                raise Hold(self.receipt["failure_signature"]) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inspect", "deploy", "inventory", "replay"))
    parser.add_argument("--root", type=Path, default=Path("/opt/porota-trading"))
    parser.add_argument("--release-dir", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--source-tree")
    parser.add_argument("--attempt")
    parser.add_argument("--admin-fi-target-sha256")
    parser.add_argument("--admin-fi-approval-comment")
    parser.add_argument("--admin-fi-plan-sha256")
    parser.add_argument("--shadow-maintenance-pause-sha256")
    args = parser.parse_args(argv)
    manager = None
    try:
        fi_admin = fi_admin_request(args.admin_fi_target_sha256, args.admin_fi_approval_comment,
                                    args.admin_fi_plan_sha256)
        require(fi_admin is None or args.operation == "deploy", "FI_ADMIN_REQUEST_INVALID")
        require(args.shadow_maintenance_pause_sha256 is None or
                args.operation == "deploy" and fi_admin is None and
                CID.fullmatch(args.shadow_maintenance_pause_sha256), "SHADOW_MAINTENANCE_REQUEST_INVALID")
        manager = Host(args.root)
        if args.operation == "inspect":
            result = {"schema": "porota.rootless.runtime-inspect.v1", "state": "NO_VERIFICADO",
                      "daemon_id": manager.boundary(), "host_mutations": 0}
        elif args.operation == "replay":
            from scripts.rc6_iol_installed_replay import run_host

            result = run_host(manager, args.source_sha, args.source_tree, args.attempt)
        elif args.operation == "inventory":
            from scripts.porota_rootless_jobs import scheduler_lock, verified_host
            from scripts.rc6_iol_installed_inventory import run_host_inventory
            from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics

            with scheduler_lock(manager.identity):
                manager, current, release = verified_host(manager.root, manager.identity)
                require((release["source_sha"], release["source_tree"], current["attempt"],
                         current.get("market_provider")) == (args.source_sha, args.source_tree, args.attempt, "IOL_REST"),
                        "INVENTORY_INSTALLED_RELEASE_MISMATCH")
                result = run_host_inventory(manager, current)
                result["runtime_metrics"] = observe_runtime_metrics(manager, current)
        else:
            require(all((args.release_dir, args.source_sha, args.source_tree, args.attempt)), "RELEASE_ARGUMENTS_REQUIRED")
            result = manager.deploy(args.release_dir, args.source_sha, args.source_tree, args.attempt,
                                    **({"fi_admin": fi_admin} if fi_admin else {}),
                                    **({"shadow_maintenance_pause_sha256": args.shadow_maintenance_pause_sha256}
                                       if args.shadow_maintenance_pause_sha256 is not None else {}))
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as exc:
        result = manager.receipt if manager else {"state": "BLOQUEADO", "phase": "IDENTITY"}
        result.update(failure_evidence(exc))
        print(json.dumps(result, sort_keys=True))
        return 1


if __name__ == "__main__":
    # Actions invokes this file directly. Replay/jobs import this module by
    # its package name, and their Hold must be the same class recognized by
    # failure_evidence. Running main in __main__ (even via python -m) silently
    # misclassifies otherwise typed failures across that import boundary.
    from scripts.porota_rootless_host import main as canonical_main
    raise SystemExit(canonical_main())

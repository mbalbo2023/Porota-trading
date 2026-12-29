"""Fixed #322 metadata-only probe; supplied over reviewed SSH stdin.

No operator command, no path inputs, no SQLite/database reads, no claim, no
writes (including lock creation), and no runtime or deletion authority. A
bounded advisory shared lock stabilizes the deploy owner receipt; the live
writer can still append, so metadata is not a fenced byte inventory.
"""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys
import time

from scripts.rc6_operator_intent_read_contract import trusted_rootless_pause
from scripts.rc6_retired_runtime_custody import inventory, inventory_failure_detail

SCHEMA = "rc6.retired-history-preclaim-observation.v1"
PREDECESSOR = {
    "source_sha": "1cd1b943057b2f35f17ebff7d7fb11c3e6615582",
    "source_tree": "b71443d3fcf45095ad6e2bd3df20f7f98e80b732",
    "image_id": "sha256:fd93135a37a5b7928654ca5d1b83f8524e42d98c31edc9538ee10b2e9070bfb3",
    "attempt": "51943299218-1",
    "release_manifest_sha256": "fb8bff5e2f64727c247d62836e4a119264b2fe96af86a66c7bf43909228df1c0",
}
PREDECESSOR_ROLES_SHA256 = "50d4f1cbe23189af6e560f8f9f5d02d9279abba70550750dda6ed6366f5b0a0a"
FAILURE_RUN_ID = "52596782086"
FAILURE_SOURCE_TREE = "308656493f15b0f2d25ca0771f5f534ba9bf0fc4"
ROOT = Path("/opt/porota-trading")
DB_RELATIVE = Path("data/paper_v17/observer_v17.db")
MAX_CENSUS_ENTRIES = 8192
MAX_CENSUS_SECONDS = 10
FAMILIES = ("performance", "shadow", "cold2")
BLOCK_REASONS = frozenset({"ACCOUNT_UNVERIFIED", "PRIVATE_PATH_UNVERIFIED", "LOCK_BUSY",
    "PRIVATE_FILE_UNVERIFIED", "PREDECESSOR_UNVERIFIED", "MANIFEST_UNVERIFIED",
    "PAUSE_UNVERIFIED", "PREDECESSOR_CHANGED", "PROBE_UNVERIFIED",
    "FAILED_PROMOTION_CLAIM_PRESENT", "FAILED_PROMOTION_CLAIM_UNVERIFIED",
    "RETIRED_HISTORY_INVENTORY_UNVERIFIED"})


class Block(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Block(reason)


def identity(meta):
    return (meta.st_dev, meta.st_ino, meta.st_mode, meta.st_uid, meta.st_nlink,
            meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def private_path(path, uid, *, directory=False):
    path = Path(path).absolute()
    require(not any(p.is_symlink() for p in (path, *path.parents)), "PRIVATE_PATH_UNVERIFIED")
    meta = path.lstat()
    require(meta.st_uid == uid and not meta.st_mode & 0o077 and
            (stat.S_ISDIR(meta.st_mode) if directory else
             stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1), "PRIVATE_PATH_UNVERIFIED")
    return path, meta


def read_private(path, uid, limit):
    path, before = private_path(path, uid)
    require(0 < before.st_size <= limit, "PRIVATE_FILE_UNVERIFIED")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK), "rb") as stream:
        require(identity(os.fstat(stream.fileno())) == identity(before), "PRIVATE_FILE_UNVERIFIED")
        raw = stream.read(limit + 1)
        require(len(raw) == before.st_size and identity(os.fstat(stream.fileno())) == identity(before)
                and identity(path.lstat()) == identity(before), "PRIVATE_FILE_UNVERIFIED")
    return raw


def strict_object(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise Block("PRIVATE_FILE_UNVERIFIED")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs,
                       parse_constant=lambda _: (_ for _ in ()).throw(Block("PRIVATE_FILE_UNVERIFIED")))
    require(type(value) is dict, "PRIVATE_FILE_UNVERIFIED")
    return value


def _locked(path, uid):
    path, before = private_path(path, uid)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        require(identity(os.fstat(fd)) == identity(before), "PRIVATE_PATH_UNVERIFIED")
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Block("LOCK_BUSY") from None
        require(identity(path.lstat()) == identity(before), "PRIVATE_PATH_UNVERIFIED")
        return fd
    except BaseException:
        os.close(fd)
        raise


@contextmanager
def shared_existing_locks(state, uid):
    # Same order as the rootless reader protocol. Never create either inode.
    admission = _locked(state / "deploy-admission.lock", uid)
    lock = None
    try:
        lock = _locked(state / "deploy.lock", uid)
        os.close(admission)
        admission = None
        yield
        lock_meta = os.fstat(lock)
        named = (state / "deploy.lock").lstat()
        require(identity(named) == identity(lock_meta), "PREDECESSOR_CHANGED")
    finally:
        if admission is not None:
            os.close(admission)
        if lock is not None:
            os.close(lock)


def bound_predecessor(state, uid):
    private_path(state, uid, directory=True)
    raw = read_private(state / "current.json", uid, 2 * 1024**2)
    current = strict_object(raw)
    require(all(current.get(k) == v for k, v in PREDECESSOR.items())
        and current.get("schema") == "porota.rootless.deploy.v1"
        and current.get("state") == "VALIDADO_RUNTIME"
        and current.get("runtime_topology") is None and current.get("shadow_isolated") is True
        and type(current.get("roles")) is dict and set(current["roles"]) == {"dashboard", "observer", "shadow"}
        and hashlib.sha256(json.dumps(current["roles"], sort_keys=True, separators=(",", ":")).encode()).hexdigest() == PREDECESSOR_ROLES_SHA256
        and current.get("operating_mode") == "PRODUCTION_PAPER"
        and current.get("execution_mode") == "SIMULATION"
        and type(current.get("real_orders_sent")) is int and current["real_orders_sent"] == 0
        and all(current.get(k) is None for k in ("cold2_pending", "deferred_incomplete_pending",
          "shadow_maintenance_transition", "fi_admin_recovery", "fi_admin_pending_custody")),
        "PREDECESSOR_UNVERIFIED")
    directory = state / "releases" / PREDECESSOR["source_sha"]
    # These directories use private release read contract, not mode-0700 only.
    for item in (directory.parent, directory):
        meta = item.lstat()
        require(stat.S_ISDIR(meta.st_mode) and meta.st_uid == uid and not meta.st_mode & 0o022
                and not any(p.is_symlink() for p in (item, *item.parents)), "MANIFEST_UNVERIFIED")
    manifest = read_private(directory / "release.json", uid, 2 * 1024**2)
    require(hashlib.sha256(manifest).hexdigest() == PREDECESSOR["release_manifest_sha256"],
            "MANIFEST_UNVERIFIED")
    release = strict_object(manifest)
    require(release.get("schema") == "porota.release.v1"
        and all(release.get(k) == PREDECESSOR[k] for k in ("source_sha","source_tree","image_id"))
        and release.get("operating_mode") == "PRODUCTION_PAPER"
        and release.get("execution_mode") == "SIMULATION"
        and release.get("real_order_capability") == "BLOCKED"
        and type(release.get("real_orders_sent_required")) is int and release["real_orders_sent_required"] == 0,
        "MANIFEST_UNVERIFIED")
    return hashlib.sha256(raw).hexdigest()



def absent_failed_claim(state, uid):
    """Observe the exact failed source-tree journal entry, never open/create it.

    A missing journal directory is permissible for the legacy predecessor; an
    existing directory must have canonical private custody.  A symlink or any
    existing target inode is *not* absence. The caller holds deploy.lock SH.
    """
    private_path(state, uid, directory=True)
    parent = state / "consumed-promotions"
    try:
        parent.lstat()
    except FileNotFoundError:
        return None
    parent, before = private_path(parent, uid, directory=True)
    claim = parent / (FAILURE_SOURCE_TREE + ".json")
    try:
        claim.lstat()
    except FileNotFoundError:
        require(identity(parent.lstat()) == identity(before), "FAILED_PROMOTION_CLAIM_UNVERIFIED")
        return identity(before)
    raise Block("FAILED_PROMOTION_CLAIM_PRESENT")


def family_census(database):
    """Separate observational metadata census, not an admissible inventory.

    No cap increase in inventory(), no hashing/opening payload or SQLite; if
    bounded walk cannot verify a consistent shape, no partial census emitted.
    """
    result = {k: {"files": 0, "entries": 0, "logical_bytes": 0} for k in FAMILIES}
    deadline = time.monotonic() + MAX_CENSUS_SECONDS
    visited = 0
    scanned = 0

    def children(path, optional=False):
        nonlocal scanned
        try:
            before = path.lstat()
        except FileNotFoundError:
            if optional:
                return []
            raise
        if not stat.S_ISDIR(before.st_mode):
            raise ValueError
        found = []
        with os.scandir(path) as iterator:
            for item in iterator:
                scanned += 1
                if scanned > MAX_CENSUS_ENTRIES or time.monotonic() >= deadline:
                    raise ValueError
                found.append(Path(item.path))
        if identity(path.lstat()) != identity(before):
            raise ValueError
        return sorted(found)

    def visit(path, group, depth=0, optional=False):
        nonlocal visited
        if depth > 16 or time.monotonic() >= deadline:
            raise ValueError
        try:
            before = path.lstat()
        except FileNotFoundError:
            if optional:
                return
            raise
        visited += 1
        if visited > MAX_CENSUS_ENTRIES:
            raise ValueError
        result[group]["entries"] += 1
        if stat.S_ISDIR(before.st_mode):
            for child in children(path):
                visit(child, group, depth + 1)
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1:
            result[group]["files"] += 1
            result[group]["logical_bytes"] += before.st_size
        else:
            raise ValueError
        if identity(path.lstat()) != identity(before):
            raise ValueError

    try:
        for parent in reversed(database.parents):
            if not stat.S_ISDIR(parent.lstat().st_mode):
                raise ValueError
        for path in children(database.parent):
            if path.name.startswith(database.name + ".performance.sqlite"):
                visit(path, "performance")
        artifact = database.parent / "artifacts" / database.name
        try:
            artifact_parent = artifact.parent.lstat()
        except FileNotFoundError:
            artifact_parent = None
        if artifact_parent is not None:
            if not stat.S_ISDIR(artifact_parent.st_mode):
                raise ValueError
            try:
                artifact_meta = artifact.lstat()
            except FileNotFoundError:
                artifact_meta = None
            if artifact_meta is not None:
                if not stat.S_ISDIR(artifact_meta.st_mode):
                    raise ValueError
                for name in ("dynamic-shadow", "dynamic-shadow-deferred",
                             "dynamic-shadow-deferred-archive", "dynamic-shadow-deferred-incomplete"):
                    visit(artifact / name, "shadow", optional=True)
        for path in children(database.parent.parent / "deploy", optional=True):
            if path.name.startswith("rc6-failed-cold-"):
                visit(path, "cold2")
        if time.monotonic() >= deadline:
            raise ValueError
        return {"state": "OBSERVED_METADATA_ONLY", "families": result}
    except (OSError, ValueError):
        return {"state": "NO_VERIFICADO"}


def observation(home, uid, root, source_sha, run_id):
    receipt = {"schema": SCHEMA, "state": "BLOCKED", "source_sha": source_sha,
        "run_id": run_id, "run_attempt": 1, "failed_promote_run_id": FAILURE_RUN_ID,
        "predecessor_attempt": PREDECESSOR["attempt"], "read_only": True,
        "inventory_hash_bytes": False, "runtime_validation": "NO_VERIFICADO",
        "claim_absence_verified": False, "deletion_authority": False,
        "live_database_safety": "NO_VERIFICADO", "live_roles": "NO_VERIFICADO",
        "effective_pause_gate": "NO_VERIFICADO",
        "predecessor_receipt_verified": False, "persistent_pause_verified": False}
    state = home / ".local/state/porota-rc6"
    operator = home / ".config/porota-rc6/operator"
    try:
        with shared_existing_locks(state, uid):
            prior = bound_predecessor(state, uid)
            claim_before = absent_failed_claim(state, uid)
            pause = trusted_rootless_pause(home=home, directory=operator, now=datetime.now(timezone.utc))
            require(pause is not None, "PAUSE_UNVERIFIED")
            receipt["predecessor_receipt_verified"] = True
            receipt["persistent_pause_verified"] = True
            try:
                receipt["inventory"] = inventory(root / DB_RELATIVE, hash_bytes=False)
                receipt["state"] = "OBSERVED_METADATA_ONLY"
            except (OSError, ValueError) as exc:
                receipt["reason"] = "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
                receipt["inventory_failure"] = inventory_failure_detail(exc)
            receipt["family_census"] = family_census(root / DB_RELATIVE)
            require(bound_predecessor(state, uid) == prior and
                    trusted_rootless_pause(home=home, directory=operator,
                        now=datetime.now(timezone.utc)) == pause and
                    absent_failed_claim(state, uid) == claim_before, "PREDECESSOR_CHANGED")
            receipt["claim_absence_verified"] = True
    except (Block, OSError, ValueError) as exc:
        receipt.pop("inventory", None)
        receipt.pop("inventory_failure", None)
        receipt.pop("family_census", None)
        receipt["predecessor_receipt_verified"] = receipt["persistent_pause_verified"] = False
        receipt["claim_absence_verified"] = False
        receipt["state"] = "BLOCKED"
        receipt["reason"] = str(exc) if type(exc) is Block and str(exc) in BLOCK_REASONS else "PROBE_UNVERIFIED"
    return receipt


# The consumed v1 receipt remains readable for historic validation, but this
# successor is a distinct metadata-only diagnostic, not an inventory gate.
ACCESS_SCHEMA = "rc6.retired-history-access-inspection.v1"
PRIOR_DIAGNOSTIC_RUN_ID = "52614869777"
ACCESS_FAMILIES = ("shared", "shadow", "performance", "cold2")
ACCESS_OPERATIONS = ("OPEN_DIRECTORY", "LSTAT", "SCANDIR", "RECHECK", "FSTAT")
ACCESS_LOCATIONS = ("DATABASE_ANCESTOR", "SHADOW_ARTIFACT_PARENT", "SHADOW_ARTIFACT_ROOT",
    "DATABASE_PARENT", "COLD2_DEPLOY_ROOT", "SHADOW_ROOT", "PERFORMANCE_ROOT",
    "COLD2_ROOT", "DESCENDANT")
ACCESS_FAILURE_REASONS = ("ACCESS_DENIED", "IO_ERROR", "SHAPE_INVALID", "CHANGED",
    "BUDGET", "ENTRY_MISSING")


class AccessFailure(ValueError):
    def __init__(self, detail):
        super().__init__(detail["reason"])
        self.detail = detail


def access_inspection(database):
    """Bound the same fixed namespaces, without reading their file payloads.

    Follow the old discovery order, then sort roots lexically, but use nofollow
    directory descriptors so ancestor replacement cannot redirect enumeration.
    A denial is a *new* observation, not proof of the old failing pathname.
    No partial census, names, path hashes, raw exceptions, or authorization.
    """
    database = Path(database).absolute()
    deadline = time.monotonic() + MAX_CENSUS_SECONDS
    result = {k: {"files": 0, "entries": 0, "logical_bytes": 0} for k in FAMILIES}
    uid, groups = os.geteuid(), {os.getegid(), *os.getgroups()}
    visited = scanned = 0
    path_flags = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    read_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK

    def fail(reason, scope, operation, observed=None, relation="NONE", errno_name=None):
        family, location, depth = scope
        metadata = None if observed is None else {"uid": observed.st_uid, "gid": observed.st_gid,
            "mode": stat.S_IMODE(observed.st_mode), "owner_matches": observed.st_uid == uid,
            "group_matches": observed.st_gid in groups}
        raise AccessFailure({"reason": reason, "family": family, "operation": operation,
            "location": location, "depth": depth, "metadata_relation": relation,
            "metadata": metadata, "errno": errno_name, "ancestor_metadata_drift": False}) from None

    def check(scope, operation, observed=None, relation="NONE"):
        if time.monotonic() >= deadline:
            fail("BUDGET", scope, operation, observed, relation)

    def io_reason(exc):
        if exc.errno in (errno.EACCES, errno.EPERM):
            return "ACCESS_DENIED"
        if exc.errno == errno.ENOENT:
            return "ENTRY_MISSING"
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            return "SHAPE_INVALID"
        if exc.errno == errno.ESTALE:
            return "CHANGED"
        return "IO_ERROR"

    def errno_name(exc):
        return {errno.EACCES: "EACCES", errno.EPERM: "EPERM", errno.ENOENT: "ENOENT",
            errno.ENOTDIR: "ENOTDIR", errno.ELOOP: "ELOOP", errno.ESTALE: "ESTALE"}.get(exc.errno, "OTHER")

    def measured(call, scope, operation, observed=None, relation="NONE", *, optional=False):
        check(scope, operation, observed, relation)
        try:
            value = call()
        except OSError as exc:
            if optional and exc.errno == errno.ENOENT:
                check(scope, operation, observed, relation)
                return None
            fail(io_reason(exc), scope, operation, observed, relation, errno_name(exc))
        check(scope, operation, observed, relation)
        return value

    def inode(meta):
        return (*identity(meta), meta.st_gid)

    def lstat(name, parent, scope, meta=None, *, operation="LSTAT", relation="PARENT", optional=False):
        return measured(lambda: os.stat(name, dir_fd=parent, follow_symlinks=False),
            scope, operation, meta, relation if meta is not None else "NONE", optional=optional)

    @contextmanager
    def directory(name, parent, scope, before):
        if not stat.S_ISDIR(before.st_mode):
            fail("SHAPE_INVALID", scope, "LSTAT", before, "TARGET")
        fd = None
        try:
            # Assign the descriptor before the post-open deadline check, so it
            # is still closed if the deadline expires during the syscall.
            check(scope, "OPEN_DIRECTORY", before, "TARGET")
            try:
                fd = os.open(name, path_flags, dir_fd=parent)
            except OSError as exc:
                fail(io_reason(exc), scope, "OPEN_DIRECTORY", before, "TARGET", errno_name(exc))
            check(scope, "OPEN_DIRECTORY", before, "TARGET")
            opened = measured(lambda: os.fstat(fd), scope, "FSTAT", before, "TARGET")
            if inode(opened) != inode(before):
                fail("CHANGED", scope, "FSTAT", before, "TARGET")
            def verify_after(denial=None):
                # Full identity is required for a successful census. For a
                # blocked access syscall, unrelated directory entry churn must
                # not erase the observed errno/location, but is explicitly
                # flagged. Replacement, owner or mode drift still invalidates
                # the original attribution. This never upgrades blocked to GO.
                after = measured(lambda: os.fstat(fd), scope, "FSTAT", before, "TARGET")
                named = lstat(name, parent, scope, before, operation="RECHECK", relation="TARGET")
                if inode(after) != inode(before) or inode(named) != inode(before):
                    def custody(meta):
                        return (meta.st_dev, meta.st_ino, meta.st_mode, meta.st_uid, meta.st_gid)
                    if (denial is not None and denial.detail["reason"] == "ACCESS_DENIED"
                            and custody(before) == custody(after) == custody(named)):
                        denial.detail["ancestor_metadata_drift"] = True
                        return
                    fail("CHANGED", scope, "RECHECK", before, "TARGET")
            try:
                yield fd
            except AccessFailure as exc:
                # The first exhausted bound ends the census; do not let
                # unwinding rechecks overwrite its location or exceed the cap.
                if exc.detail["reason"] != "BUDGET":
                    verify_after(exc)
                raise
            else:
                verify_after()
        finally:
            if fd is not None:
                os.close(fd)

    def children(fd, scope, before):
        nonlocal scanned
        read_fd = None
        try:
            check(scope, "OPEN_DIRECTORY", before, "TARGET")
            try:
                read_fd = os.open(".", read_flags, dir_fd=fd)
            except OSError as exc:
                fail(io_reason(exc), scope, "OPEN_DIRECTORY", before, "TARGET", errno_name(exc))
            check(scope, "OPEN_DIRECTORY", before, "TARGET")
            opened = measured(lambda: os.fstat(read_fd), scope, "FSTAT", before, "TARGET")
            if inode(opened) != inode(before):
                fail("CHANGED", scope, "FSTAT", before, "TARGET")
            found = []
            try:
                with os.scandir(read_fd) as iterator:
                    for item in iterator:
                        scanned += 1
                        if scanned > MAX_CENSUS_ENTRIES:
                            fail("BUDGET", scope, "SCANDIR", before, "TARGET")
                        check(scope, "SCANDIR", before, "TARGET")
                        found.append(item.name)
            except OSError as exc:
                fail(io_reason(exc), scope, "SCANDIR", before, "TARGET", errno_name(exc))
            check(scope, "SCANDIR", before, "TARGET")
            return sorted(found)
        finally:
            if read_fd is not None:
                os.close(read_fd)

    def visit(name, fd, parent_meta, family, location, depth=0, *, optional=False):
        nonlocal visited
        scope = (family, location, depth)
        if depth > 16:
            fail("BUDGET", scope, "LSTAT", parent_meta, "PARENT")
        before = lstat(name, fd, scope, parent_meta, optional=optional)
        if before is None:
            return
        visited += 1
        if visited > MAX_CENSUS_ENTRIES:
            fail("BUDGET", scope, "LSTAT", before, "TARGET")
        count = result[family]
        count["entries"] += 1
        if stat.S_ISDIR(before.st_mode):
            with directory(name, fd, scope, before) as child_fd:
                for child in children(child_fd, scope, before):
                    visit(child, child_fd, before, family, "DESCENDANT", depth + 1)
        elif stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size >= 0:
            count["files"] += 1
            count["logical_bytes"] += before.st_size
            if inode(lstat(name, fd, scope, before, operation="RECHECK", relation="TARGET")) != inode(before):
                fail("CHANGED", scope, "RECHECK", before, "TARGET")
        else:
            fail("SHAPE_INVALID", scope, "LSTAT", before, "TARGET")

    try:
        # Retain each proven ancestor while walking; no symlink traversal even
        # if an ancestor name is concurrently replaced. The live writer is not
        # fenced by the shared deploy lock, so a changed census is discarded.
        with ExitStack() as stack:
            ancestors = {}
            for depth, path in enumerate(reversed(database.parents)):
                location = "DATABASE_PARENT" if path == database.parent else "DATABASE_ANCESTOR"
                scope = ("shared", location, depth)
                parent_fd, parent_meta = ancestors.get(path.parent, (None, None))
                name = str(path) if parent_fd is None else path.name
                before = lstat(name, parent_fd, scope, parent_meta)
                fd = stack.enter_context(directory(name, parent_fd, scope, before))
                ancestors[path] = fd, before
            db_fd, db_meta = ancestors[database.parent]
            data_fd, data_meta = ancestors[database.parent.parent]
            roots = []
            # Match old inventory's fixed root discovery order; nested entries
            # are visited only after sorting the discovered root names.
            scope = ("shadow", "SHADOW_ARTIFACT_PARENT", 0)
            artifact_parent = lstat("artifacts", db_fd, scope, db_meta, optional=True)
            if artifact_parent is not None:
                artifact_fd = stack.enter_context(directory("artifacts", db_fd, scope, artifact_parent))
                scope = ("shadow", "SHADOW_ARTIFACT_ROOT", 0)
                artifact = lstat(database.name, artifact_fd, scope, artifact_parent, optional=True)
                if artifact is not None:
                    root_fd = stack.enter_context(directory(database.name, artifact_fd, scope, artifact))
                    for name in ("dynamic-shadow", "dynamic-shadow-deferred",
                                 "dynamic-shadow-deferred-archive", "dynamic-shadow-deferred-incomplete"):
                        roots.append((database.parent / "artifacts" / database.name / name,
                                      name, root_fd, artifact, "shadow", "SHADOW_ROOT", True))
            for name in children(db_fd, ("performance", "DATABASE_PARENT", 0), db_meta):
                if name.startswith(database.name + ".performance.sqlite"):
                    roots.append((database.parent / name, name, db_fd, db_meta,
                                  "performance", "PERFORMANCE_ROOT", False))
            scope = ("cold2", "COLD2_DEPLOY_ROOT", 0)
            deploy = lstat("deploy", data_fd, scope, data_meta, optional=True)
            if deploy is not None:
                deploy_fd = stack.enter_context(directory("deploy", data_fd, scope, deploy))
                for name in children(deploy_fd, scope, deploy):
                    if name.startswith("rc6-failed-cold-"):
                        roots.append((database.parent.parent / "deploy" / name, name, deploy_fd,
                                      deploy, "cold2", "COLD2_ROOT", False))
            for _, name, parent, meta, family, location, optional in sorted(roots):
                visit(name, parent, meta, family, location, optional=optional)
        return {"state": "OBSERVED_METADATA_ONLY", "families": result}
    except AccessFailure as exc:
        return {"state": "BLOCKED", "failure": exc.detail}


def access_observation(home, uid, root, source_sha, run_id):
    receipt = {"schema": ACCESS_SCHEMA, "state": "BLOCKED", "source_sha": source_sha,
        "run_id": run_id, "run_attempt": 1, "failed_promote_run_id": FAILURE_RUN_ID,
        "prior_diagnostic_run_id": PRIOR_DIAGNOSTIC_RUN_ID,
        "predecessor_attempt": PREDECESSOR["attempt"], "read_only": True,
        "inventory_hash_bytes": False, "runtime_validation": "NO_VERIFICADO",
        "claim_absence_verified": False, "deletion_authority": False,
        "live_database_safety": "NO_VERIFICADO", "live_roles": "NO_VERIFICADO",
        "effective_pause_gate": "NO_VERIFICADO", "predecessor_receipt_verified": False,
        "persistent_pause_verified": False}
    state = home / ".local/state/porota-rc6"
    operator = home / ".config/porota-rc6/operator"
    try:
        with shared_existing_locks(state, uid):
            prior = bound_predecessor(state, uid)
            claim_before = absent_failed_claim(state, uid)
            pause = trusted_rootless_pause(home=home, directory=operator, now=datetime.now(timezone.utc))
            require(pause is not None, "PAUSE_UNVERIFIED")
            receipt["predecessor_receipt_verified"] = receipt["persistent_pause_verified"] = True
            result = access_inspection(root / DB_RELATIVE)
            receipt["access_inspection"] = result
            receipt["state"] = result["state"]
            if receipt["state"] == "BLOCKED":
                receipt["reason"] = "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
            require(bound_predecessor(state, uid) == prior and
                    trusted_rootless_pause(home=home, directory=operator,
                        now=datetime.now(timezone.utc)) == pause and
                    absent_failed_claim(state, uid) == claim_before, "PREDECESSOR_CHANGED")
            receipt["claim_absence_verified"] = True
    except (Block, OSError, ValueError) as exc:
        receipt.pop("access_inspection", None)
        receipt["predecessor_receipt_verified"] = receipt["persistent_pause_verified"] = False
        receipt["claim_absence_verified"] = False
        receipt["state"] = "BLOCKED"
        receipt["reason"] = str(exc) if type(exc) is Block and str(exc) in BLOCK_REASONS else "PROBE_UNVERIFIED"
    return receipt


def main():
    args = sys.argv[1:]
    if (len(args) != 3 or args[0] != "--access-inspection" or
            not re.fullmatch(r"[a-f0-9]{40}", args[1]) or
            not re.fullmatch(r"[1-9][0-9]{0,19}", args[2]) or
            args[2] in (FAILURE_RUN_ID, PRIOR_DIAGNOSTIC_RUN_ID)):
        return 2
    try:
        uid = os.getuid()
        account = pwd.getpwuid(uid)
        require(uid == os.geteuid() > 0 and os.getgid() == os.getegid()
                and account.pw_name == "porotaadmin", "ACCOUNT_UNVERIFIED")
        receipt = access_observation(Path(account.pw_dir), uid, ROOT, *args[1:])
    except (OSError, ValueError, KeyError):
        return 2
    print(json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

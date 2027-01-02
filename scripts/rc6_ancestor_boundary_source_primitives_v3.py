"""Pure shared V3 source-reader and immutable predecessor plan constants.

No control-plane import, authority or policy change; exact existing descriptor
reader and plan identities factored to avoid a cyclic verifier dependency.
"""
from contextlib import ExitStack
import os
from pathlib import Path
import stat
from scripts import rc6_ancestor_boundary_contract_v3 as actor

Hold = actor.Hold
digest = actor.digest_row
hex_digest = actor.hex_digest
MAX_SOURCE_BYTES = 2 * 1024 * 1024

def need(ok, reason):
    if not ok:
        raise Hold("ANCESTOR_BOUNDARY_V3_CATALOG_" + reason)

CURRENT_SCOPE_TEST="tests/test_rc6_main_ci_scope.py"
CURRENT_SCOPE_TEST_PRIOR_SHA="62b3a9ab64280b800859631169fe79acb6994343a68199594e7458bb670b7517"
CURRENT_SCOPE_TEST_PRIOR_ROW="source_hold_hosted_toolchain_measurement_revision_20261227"
DUAL_PLAN="ops/policy/rc6-dual-suite-plan-v1.json"
DUAL_PLAN_PRIOR_SHA="5360ac47bfb8a94771e752a117053cee0a8c812ec1589c0160bab976e796cecf"
DUAL_PLAN_CURRENT_SHA="8a8d02d938ef5f7a386a59ea9cdf2748c4f2ef945e0f3fc515f1ea28a3deaa51"
_DUAL_PLAN_PRIOR_SCOPE_ROW={
    "classification":"CONTROL_ONLY_SOURCE_BOUND","declared_selector_count":60,
    "declared_selector_sha256":"420220d7288f6be95f07c36137a177b34aa062da5827280501fa7ee8647e97f0",
    "historical_exact_nodes":[],"path":CURRENT_SCOPE_TEST,
    "source_blob":"15bf8bf6180930f13ef3b6d5474dab98d11bc0f8",
    "source_sha256":CURRENT_SCOPE_TEST_PRIOR_SHA,"whole_historical":False,
}


def _stamp(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _source_bytes(root, path, allowed):
    # Descriptor-relative, exact caller-owned source paths only. O_NONBLOCK
    # before fstat avoids FIFO blocking. All FDs closed independently on fault.
    need(type(path) is str and path in allowed and all(p not in ("", ".", "..") for p in path.split("/")), "PATH")
    root = Path(root).absolute()
    need(not any(p.is_symlink() for p in (root, *root.parents)), "ROOT")
    dirs = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
    try:
        with ExitStack() as stack:
            current = os.open(root, dirs)
            stack.callback(os.close, current)
            root_fd = current
            root_pin = _stamp(os.fstat(root_fd))
            need(root_pin == _stamp(root.lstat()), "ROOT_ALIAS")
            ancestry = []
            parts = path.split("/")
            for part in parts[:-1]:
                parent = current
                current = os.open(part, dirs, dir_fd=parent)
                stack.callback(os.close, current)
                before = _stamp(os.fstat(current))
                need(before == _stamp(os.stat(part, dir_fd=parent, follow_symlinks=False)), "PATH_ALIAS")
                ancestry.append((parent, part, current, before))
            leaf = os.open(parts[-1], flags, dir_fd=current)
            stack.callback(os.close, leaf)
            st = os.fstat(leaf)
            before = _stamp(st)
            need(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and 0 < st.st_size <= MAX_SOURCE_BYTES and
                 before == _stamp(os.stat(parts[-1], dir_fd=current, follow_symlinks=False)), "SOURCE")
            raw = bytearray()
            while len(raw) <= MAX_SOURCE_BYTES:
                chunk = os.read(leaf, min(8192, MAX_SOURCE_BYTES+1-len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            need(len(raw) == st.st_size and before == _stamp(os.fstat(leaf)) ==
                 _stamp(os.stat(parts[-1], dir_fd=current, follow_symlinks=False)), "SOURCE_DRIFT")
            for parent, part, fd, pin in ancestry:
                need(pin == _stamp(os.fstat(fd)) == _stamp(os.stat(part, dir_fd=parent, follow_symlinks=False)), "PATH_ALIAS")
            need(root_pin == _stamp(os.fstat(root_fd)) == _stamp(root.lstat()), "ROOT_DRIFT")
            return bytes(raw)
    except OSError:
        raise Hold("ANCESTOR_BOUNDARY_V3_CATALOG_SOURCE_IO") from None

"""Bounded, categorical ancestor-mode witness. Never reads file payloads.

Local candidate only; no transport, credentials, workflow or operational lease.
The public entry point has no caller-supplied account, path, flags or command.
An unsafe or unstable ancestor is still a HOLD for installed-source custody.
"""
import os
import pwd
import stat


SCHEMA = "rc6.fixed-current-ancestor-mode-observation.v1"
ROLE = "EXACT_CURRENT_ANCESTOR_MODE_CATEGORICAL_METADATA_ONLY_V1"
ACCOUNT = "porotaadmin"
UID = 1000
HOME = "/home/porotaadmin"
CHAIN = (("home", "HOME_PARENT"), ("porotaadmin", "HOME"),
         (".local", "LOCAL"), ("state", "LOCAL_STATE"),
         ("porota-rc6", "STATE"))
CATEGORIES = frozenset(("ROOT", *(category for _, category in CHAIN)))
WRITE_CLASSES = frozenset(("GROUP_WRITE", "OTHER_WRITE", "GROUP_AND_OTHER_WRITE"))
HOLD_REASONS = frozenset(("ACCOUNT_UNVERIFIED", "PLATFORM_UNVERIFIED", "ANCESTOR_ALIAS",
                          "ANCESTOR_KIND", "ANCESTOR_METADATA_UNAVAILABLE", "ANCESTOR_DRIFT",
                          "INTERNAL_UNVERIFIED"))


class _Hold(ValueError):
    def __init__(self, reason, category=None):
        self.reason = reason if reason in HOLD_REASONS else "INTERNAL_UNVERIFIED"
        self.category = category if category in CATEGORIES else None
        super().__init__(self.reason)


def _need(condition, reason, category=None):
    if not condition:
        raise _Hold(reason, category)


def _flags():
    # No fallback to ordinary open or symlink-following flag combinations.
    _need(all(hasattr(os, name) for name in ("O_PATH", "O_DIRECTORY", "O_NOFOLLOW", "O_CLOEXEC")),
          "PLATFORM_UNVERIFIED")
    _need(os.stat in os.supports_dir_fd and os.stat in os.supports_follow_symlinks
          and os.open in os.supports_dir_fd, "PLATFORM_UNVERIFIED")
    return os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _identity(meta):
    # Internal only: do not serialize raw mode, UID/GID, timestamps or inode.
    return (meta.st_dev, meta.st_ino, meta.st_mode, meta.st_uid, meta.st_gid,
            meta.st_nlink, meta.st_ctime_ns, meta.st_mtime_ns)


def _kind(meta, category):
    _need(not stat.S_ISLNK(meta.st_mode), "ANCESTOR_ALIAS", category)
    _need(stat.S_ISDIR(meta.st_mode), "ANCESTOR_KIND", category)


def _meta(name, parent, category):
    try:
        return os.stat(name, dir_fd=parent, follow_symlinks=False)
    except OSError:
        raise _Hold("ANCESTOR_METADATA_UNAVAILABLE", category) from None


def _descriptor(fd, category):
    try:
        return os.fstat(fd)
    except OSError:
        raise _Hold("ANCESTOR_METADATA_UNAVAILABLE", category) from None


def _write_class(meta):
    return {0o020: "GROUP_WRITE", 0o002: "OTHER_WRITE",
            0o022: "GROUP_AND_OTHER_WRITE"}.get(meta.st_mode & 0o022)


def _wire(state, *, category=None, write_class=None, reason=None):
    # Explicit fixed schema. No raw path, metadata or exception can reach it.
    _need(state in ("UNSAFE_ANCESTOR_OBSERVED", "NO_UNSAFE_ANCESTOR_OBSERVED", "HOLD"),
          "INTERNAL_UNVERIFIED")
    _need(category is None or category in CATEGORIES, "INTERNAL_UNVERIFIED")
    _need(write_class is None or write_class in WRITE_CLASSES, "INTERNAL_UNVERIFIED")
    _need(reason is None or reason in HOLD_REASONS, "INTERNAL_UNVERIFIED")
    _need((state == "UNSAFE_ANCESTOR_OBSERVED" and category is not None and write_class is not None and reason is None)
          or (state == "NO_UNSAFE_ANCESTOR_OBSERVED" and category is None and write_class is None and reason is None)
          or (state == "HOLD" and write_class is None and reason is not None), "INTERNAL_UNVERIFIED")
    return {"schema": SCHEMA, "role": ROLE, "state": state, "ancestor_category": category,
            "write_class": write_class, "reason": reason, "current_binding": "NO_VERIFICADO",
            "installed_source_custody": "NOT_AUTHENTICATED", "real_orders_sent": None,
            "server_enforced_read_only": False, "mutation_authority": False,
            "repair_authority": False, "release_authority": False, "automatic_go": False}


def _walk_fixed_chain(root):
    """Private fixture seam; production supplies literally '/'. Never a CLI.

    Read no payload. Walk exactly six dirs root-first, keeping descriptors and
    reobserving both fd and parent entry before every descent and final output.
    An unsafe directory itself is observed; no descendant of it is opened.
    The first root-first unsafe category is intentionally not a claim of which
    ancestor the previous reverse-order diagnostic saw if several were unsafe.
    """
    flags = _flags()
    chain = []

    def open_one(name, parent, category):
        expected = _meta(name, parent, category)
        _kind(expected, category)
        try:
            fd = os.open(name, flags, dir_fd=parent)
        except OSError:
            raise _Hold("ANCESTOR_METADATA_UNAVAILABLE", category) from None
        chain.append((fd, name, parent, category, _identity(expected)))
        seen = _descriptor(fd, category)
        _kind(seen, category)
        _need(_identity(seen) == _identity(expected), "ANCESTOR_DRIFT", category)
        return fd, seen

    def reobserve():
        for fd, name, parent, category, expected in chain:
            _need(_identity(_descriptor(fd, category)) == expected, "ANCESTOR_DRIFT", category)
            again = _meta(name, parent, category)
            _kind(again, category)
            _need(_identity(again) == expected, "ANCESTOR_DRIFT", category)

    try:
        parent = None
        for name, category in ((root, "ROOT"), *CHAIN):
            reobserve()
            fd, seen = open_one(name, parent, category)
            reobserve()
            unsafe = _write_class(seen)
            if unsafe is not None:
                return _wire("UNSAFE_ANCESTOR_OBSERVED", category=category, write_class=unsafe)
            parent = fd
        return _wire("NO_UNSAFE_ANCESTOR_OBSERVED")
    finally:
        for fd, *_ in reversed(chain):
            os.close(fd)


def observe_current_ancestor_mode():
    """Observe only the fixed production account/path; never accepts input."""
    try:
        try:
            _need(os.getuid() == os.geteuid() == UID, "ACCOUNT_UNVERIFIED")
            account = pwd.getpwuid(UID)
            _need(account.pw_uid == UID and account.pw_name == ACCOUNT and account.pw_dir == HOME,
                  "ACCOUNT_UNVERIFIED")
        except (OSError, KeyError):
            raise _Hold("ACCOUNT_UNVERIFIED") from None
        return _walk_fixed_chain("/")
    except _Hold as exc:
        return _wire("HOLD", category=exc.category, reason=exc.reason)
    except Exception:
        return _wire("HOLD", reason="INTERNAL_UNVERIFIED")

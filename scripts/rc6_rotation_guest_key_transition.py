"""Narrow file-transition primitive, validated only with synthetic fixtures.

No CLI, SSH, GitHub, secret generation or authority issuance. A separate
trusted caller must authenticate approval, host/UID, plan and exclusivity
before using this primitive. A digest matching input is not authentication.
The advisory lock coordinates only cooperating writers; it does not prove
exclusive guest access. Never rolls back an already-visible replacement.
"""
from __future__ import annotations

import fcntl
import hashlib
import os
import re
import secrets
import stat

from scripts import rc6_rotation_guest_inventory as inventory
from scripts.rc6_host_credential_rotation import canonical_digest, hex_digest

SCHEMA = 'rc6.rotation.guest-key-transition.v1'
FIELDS = frozenset({'schema', 'phase', 'before_sha256', 'after_sha256',
                    'legacy_record', 'new_record', 'migration_id_sha256',
                    'prior_independent_probe_sha256',
                    'external_operation_authorization_sha256'})
RECORD_FIELDS = frozenset({'fingerprint_sha256', 'authorization_record_sha256'})
NAME = 'authorized_keys'


class KeyTransitionHold(ValueError):
    """Fixed/sanitized result: a caller must reobserve after any I/O error."""


def require(ok):
    if not ok:
        raise KeyTransitionHold('LOCAL_KEY_TRANSITION_UNVERIFIED')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def record_ok(row):
    return type(row) is dict and set(row) == RECORD_FIELDS and all(
        hex_digest(k) for k in row.values())


def propose_bytes(plan, trusted_plan_sha256, before, new_public_line=None):
    """Compute the only allowed byte-preserving change, without any I/O."""
    try:
        require(type(plan) is dict and set(plan) == FIELDS
                and type(plan['schema']) is str and plan['schema'] == SCHEMA
                and type(plan['phase']) is str and plan['phase'] in ('ENROLL', 'REVOKE'))
        # Validate the complete, bounded scalar/record shape before invoking
        # JSON canonicalization on caller-supplied objects.
        require(hex_digest(trusted_plan_sha256))
        require(all(hex_digest(plan[k]) for k in
                    ('before_sha256', 'after_sha256', 'migration_id_sha256',
                     'external_operation_authorization_sha256')))
        require(record_ok(plan['legacy_record']) and record_ok(plan['new_record']))
        probe = plan['prior_independent_probe_sha256']
        require(probe is None if plan['phase'] == 'ENROLL' else
                hex_digest(probe) and probe != plan['external_operation_authorization_sha256'])
        require(canonical_digest(plan) == trusted_plan_sha256)
        old, new = plan['legacy_record'], plan['new_record']
        require(old['fingerprint_sha256'] != new['fingerprint_sha256'] and
                old['authorization_record_sha256'] != new['authorization_record_sha256'])
        require(type(before) is bytes and len(before) <= inventory.MAX_FILE
                and digest(before) == plan['before_sha256'])
        rows = inventory.parse_authorized_keys(before)
        require(old in rows)
        if plan['phase'] == 'ENROLL':
            require(all(r['fingerprint_sha256'] != new['fingerprint_sha256'] for r in rows))
            require(type(new_public_line) is bytes and len(new_public_line) <= 8192
                    and re.fullmatch(rb'ssh-ed25519 [A-Za-z0-9+/=]+ rc6-production-rotation\n', new_public_line))
            require(inventory.parse_authorized_keys(new_public_line) == [new])
            after = before + new_public_line
            expected = rows + [new]
        else:
            require(new_public_line is None and new in rows)
            lines = before.splitlines(keepends=True)
            keep = [line for line in lines if digest(line) != old['authorization_record_sha256']]
            require(len(lines) - len(keep) == 1)
            after = b''.join(keep)
            expected = [r for r in rows if r != old]
        require(digest(after) == plan['after_sha256'] and
                inventory.parse_authorized_keys(after) ==
                sorted(expected, key=lambda r:r['fingerprint_sha256']))
        return after
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError,
            AttributeError, NotImplementedError):
        raise KeyTransitionHold('LOCAL_KEY_TRANSITION_UNVERIFIED') from None


def _file_ok(st, uid):
    require(stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
            and stat.S_IMODE(st.st_mode) == 0o600 and 0 < st.st_size <= inventory.MAX_FILE)


def _attributes_clear(fd):
    # Authorization files with ACLs, SELinux labels, or any other xattrs
    # require independent review. Never read/copy opaque values or silently
    # drop them during inode replacement; unavailable observation is HOLD.
    listing = getattr(os, 'listxattr', None)
    require(callable(listing))
    names = listing(fd)
    require(type(names) is list and not names)


def _read(directory, uid):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK | os.O_NOATIME
    with os.fdopen(os.open(NAME, flags, dir_fd=directory), 'rb') as stream:
        st = os.fstat(stream.fileno())
        _file_ok(st, uid)
        _attributes_clear(stream.fileno())
        raw = stream.read(inventory.MAX_FILE + 1)
        _attributes_clear(stream.fileno())
        sig = inventory._file_signature(st)
        require(len(raw) == st.st_size and sig == inventory._file_signature(os.fstat(stream.fileno()))
                == inventory._file_signature(os.stat(NAME, dir_fd=directory, follow_symlinks=False)))
    return raw, st


def _directory_identity(st):
    return (st.st_dev, st.st_ino, st.st_uid, st.st_gid, st.st_mode)


def _inode(st):
    return (st.st_dev, st.st_ino)


def _same_home(home, uid, homefd, home_identity, dotfd, directory):
    # The directory flock names an inode, not a lexical path. Reopen the
    # absolute home through the existing no-symlink resolver so a displaced
    # home cannot look current merely through the old directory descriptor.
    reopened = inventory._open_home(home, uid)
    try:
        require(home_identity == _directory_identity(os.fstat(homefd))
                == _directory_identity(os.fstat(reopened)))
        require(directory == _directory_identity(os.fstat(dotfd))
                == _directory_identity(os.stat('.ssh', dir_fd=homefd, follow_symlinks=False))
                == _directory_identity(os.stat('.ssh', dir_fd=reopened, follow_symlinks=False)))
    finally:
        os.close(reopened)


def _verify_staged(tmpfd, dotfd, tmp, uid, old_gid, after, sealed):
    # Validate actual staged bytes, not merely a post-write stat snapshot.
    # The same fd stays open through the last pre-rename check.
    staged = os.fstat(tmpfd)
    _file_ok(staged, uid)
    require(staged.st_gid == old_gid and staged.st_size == len(after))
    _attributes_clear(tmpfd)
    raw = os.pread(tmpfd, inventory.MAX_FILE + 1, 0)
    _attributes_clear(tmpfd)
    require(raw == after and inventory._file_signature(sealed)
            == inventory._file_signature(staged)
            == inventory._file_signature(os.fstat(tmpfd))
            == inventory._file_signature(os.stat(tmp, dir_fd=dotfd, follow_symlinks=False)))
    return staged


def _cleanup(tmp, created, tmpfd, dotfd, homefd, locked):
    # Attempt every cleanup independently. Never leak raw I/O exceptions,
    # hide an ambiguous post-rename state, or skip lock/fd release because a
    # different cleanup failed. Never unlink a known substituted dentry.
    failed = False
    def attempt(operation, *args):
        nonlocal failed
        try:
            operation(*args)
        except Exception:
            failed = True

    def unlink_own():
        require(tmpfd is not None and dotfd is not None and created is not None)
        opened = os.fstat(tmpfd)
        named = os.stat(tmp, dir_fd=dotfd, follow_symlinks=False)
        require(_inode(opened) == created == _inode(named)
                and stat.S_ISREG(named.st_mode) and opened.st_nlink == named.st_nlink == 1)
        os.unlink(tmp, dir_fd=dotfd)

    if tmp is not None:
        attempt(unlink_own)
    if tmpfd is not None:
        attempt(os.close, tmpfd)
    if locked:
        attempt(fcntl.flock, dotfd, fcntl.LOCK_UN)
    if dotfd is not None:
        attempt(os.close, dotfd)
    if homefd is not None:
        attempt(os.close, homefd)
    require(not failed)


def apply_local_file(plan, trusted_plan_sha256, home, uid, new_public_line=None):
    """Atomic local replacement under a cooperating lock.

    Any error, including after rename, requires independent reobservation;
    the caller must never presume a failed receipt means bytes were unchanged.
    """
    homefd = dotfd = tmpfd = None
    tmp = created = None
    locked = False
    try:
        require(type(uid) is int and uid >= 0 and os.getuid() == os.geteuid() == uid)
        home = os.fspath(home)
        homefd = inventory._open_home(home, uid)
        home_identity = _directory_identity(os.fstat(homefd))
        dotfd = os.open('.ssh', inventory._dir_flags(), dir_fd=homefd)
        inventory._dir_ok(dotfd, uid, private=True)
        fcntl.flock(dotfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        locked = True
        directory = _directory_identity(os.fstat(dotfd))
        _same_home(home, uid, homefd, home_identity, dotfd, directory)
        raw, old = _read(dotfd, uid)
        after = propose_bytes(plan, trusted_plan_sha256, raw, new_public_line)
        tmpname = '.rc6-transition-' + secrets.token_hex(16)
        tmpfd = os.open(tmpname, os.O_RDWR | os.O_CREAT | os.O_EXCL |
                        os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dotfd)
        tmp = tmpname
        created = _inode(os.fstat(tmpfd))
        if os.fstat(tmpfd).st_gid != old.st_gid:
            os.fchown(tmpfd, -1, old.st_gid)
        os.fchmod(tmpfd, 0o600)
        with os.fdopen(tmpfd, 'wb', closefd=False) as stream:
            require(stream.write(after) == len(after))
            stream.flush()
            os.fsync(tmpfd)
        sealed = os.fstat(tmpfd)
        _file_ok(sealed, uid)
        require(_inode(sealed) == created)
        current, current_st = _read(dotfd, uid)
        require(current == raw and inventory._file_signature(current_st) == inventory._file_signature(old))
        _same_home(home, uid, homefd, home_identity, dotfd, directory)
        staged = _verify_staged(tmpfd, dotfd, tmp, uid, old.st_gid, after, sealed)
        # Both current and staged signatures were observed; the external
        # cooperating-writer/exclusivity contract is still required for the
        # unavoidable non-transactional interval before rename.
        require(inventory._file_signature(current_st) ==
                inventory._file_signature(os.stat(NAME, dir_fd=dotfd, follow_symlinks=False)))
        os.replace(tmp, NAME, src_dir_fd=dotfd, dst_dir_fd=dotfd)
        tmp = None
        os.fsync(dotfd)
        actual, actual_st = _read(dotfd, uid)
        require(actual == after and actual_st.st_ino == staged.st_ino
                and actual_st.st_dev == staged.st_dev and actual_st.st_gid == old.st_gid)
        _same_home(home, uid, homefd, home_identity, dotfd, directory)
        return {'state':'LOCAL_KEY_FILE_TRANSITION_MATCHED', 'authority_verified':False,
                'before_sha256':digest(raw), 'after_sha256':digest(actual)}
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError,
            AttributeError, NotImplementedError):
        raise KeyTransitionHold('LOCAL_KEY_TRANSITION_UNVERIFIED') from None
    finally:
        _cleanup(tmp, created, tmpfd, dotfd, homefd, locked)

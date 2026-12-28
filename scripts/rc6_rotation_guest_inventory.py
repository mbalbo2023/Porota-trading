"""Read-only, stdlib-only guest observation; NOT the effective sshd policy.

The reviewed runner sends these exact bytes with the existing identity guard
via stdin to isolated Python over strict SSH. No sudo, uploads, locks, session
termination or credential change. Only digests of plain authorized records
are emitted. Options/unsupported layouts fail closed rather than inferring
whether sshd would accept a key. An external security authority must still
prove effective authorization sources and exclusivity across accounts.
"""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import PurePosixPath
import re
import stat

SCHEMA = 'rc6.rotation.guest-inventory.v1'
MAX_FILE = 64 * 1024


class GuestHold(ValueError):
    pass


def require(condition):
    if not condition:
        raise GuestHold('GUEST_AUTHORIZATION_INVENTORY_UNVERIFIED')


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _fingerprint(algorithm, text):
    try:
        blob = base64.b64decode(text, validate=True)
        require(base64.b64encode(blob) == text)
    except (ValueError, TypeError):
        raise GuestHold('GUEST_AUTHORIZATION_INVENTORY_UNVERIFIED') from None
    fields, offset = [], 0
    while offset < len(blob):
        require(len(fields) < 3 and offset + 4 <= len(blob))
        size = int.from_bytes(blob[offset:offset+4], 'big'); offset += 4
        require(0 < size <= 2048 and offset + size <= len(blob))
        fields.append(blob[offset:offset+size]); offset += size
    require(fields and fields[0] == algorithm)
    curves = {b'nistp256':65,b'nistp384':97,b'nistp521':133}
    if algorithm == b'ssh-ed25519':
        require(len(fields) == 2 and len(fields[1]) == 32 and any(fields[1]))
    elif algorithm == b'ssh-rsa':
        require(len(fields) == 3)
        exponent, modulus = (int.from_bytes(x, 'big', signed=True) for x in fields[1:])
        require(3 <= exponent <= 2**31-1 and exponent % 2 and modulus.bit_length() >= 2048 and modulus > 0 and modulus % 2)
    elif algorithm.startswith(b'ecdsa-sha2-'):
        curve = algorithm.removeprefix(b'ecdsa-sha2-')
        require(curve in curves and len(fields) == 3 and fields[1] == curve and len(fields[2]) == curves[curve]
                and fields[2][0] == 4 and any(fields[2][1:]))
    else:
        require(False)
    return _digest(blob)


def parse_authorized_keys(raw):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_FILE and raw.endswith(b'\n')
            and all(ch in (9,10) or 32 <= ch <= 126 for ch in raw))
    rows = []
    for line in raw.splitlines(keepends=True):
        if not line.strip() or line.lstrip().startswith(b'#'):
            continue
        require(len(line) <= 8192 and len(rows) < 64)
        fields = line.split(maxsplit=2)
        require(len(fields) >= 2 and re.fullmatch(rb'[a-zA-Z0-9-]+', fields[0]))
        # Only plain public keys: no options, certificates or key-command
        # ambiguity. Hash exact record bytes including whitespace/comments/LF.
        rows.append({'fingerprint_sha256': _fingerprint(fields[0], fields[1]),
                     'authorization_record_sha256': _digest(line)})
    require(rows and len({r['fingerprint_sha256'] for r in rows}) == len(rows))
    return sorted(rows,key=lambda r:r['fingerprint_sha256'])


def _dir_ok(fd, uid, *, private=False):
    st = os.fstat(fd)
    require(stat.S_ISDIR(st.st_mode) and st.st_uid in ({uid} if private else {0,uid})
            and (stat.S_IMODE(st.st_mode) == 0o700 if private else not st.st_mode & 0o022))


def _dir_flags():
    return os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_home(home, uid):
    p = PurePosixPath(home)
    require(p.is_absolute() and len(p.parts) > 1 and '..' not in p.parts and str(p) == home)
    fd = os.open('/', _dir_flags())
    try:
        _dir_ok(fd,0)
        for part in p.parts[1:]:
            child = os.open(part,_dir_flags(),dir_fd=fd)
            os.close(fd); fd = child
            _dir_ok(fd,uid)
        require(os.fstat(fd).st_uid == uid)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _file_signature(st):
    return (st.st_dev,st.st_ino,st.st_uid,st.st_gid,st.st_mode,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


def read_authorized_keys(home, uid):
    """Read only one conventional path, no symlink/hardlink, no atime write."""
    try:
        homefd = _open_home(home, uid)
        try:
            dotfd = os.open('.ssh', _dir_flags(), dir_fd=homefd)
            try:
                _dir_ok(dotfd,uid,private=True)
                fd = os.open('authorized_keys', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC |
                             os.O_NONBLOCK | os.O_NOATIME, dir_fd=dotfd)
                with os.fdopen(fd,'rb') as stream:
                    st = os.fstat(stream.fileno())
                    require(stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_nlink == 1
                            and stat.S_IMODE(st.st_mode) == 0o600 and 0 < st.st_size <= MAX_FILE)
                    raw = stream.read(MAX_FILE+1)
                    require(len(raw) == st.st_size and _file_signature(st) == _file_signature(os.fstat(stream.fileno()))
                            == _file_signature(os.stat('authorized_keys',dir_fd=dotfd,follow_symlinks=False)))
                require(_file_signature(os.fstat(dotfd)) == _file_signature(os.stat('.ssh',dir_fd=homefd,follow_symlinks=False)))
                return raw
            finally:
                os.close(dotfd)
        finally:
            os.close(homefd)
    except (OSError, ValueError, TypeError):
        raise GuestHold('GUEST_AUTHORIZATION_INVENTORY_UNVERIFIED') from None


def observe(identity, expected_id, expected_region):
    import pwd
    identity.verify_fixed_account()
    identity.verify(expected_id, expected_region)
    account = pwd.getpwuid(os.getuid())
    raw = read_authorized_keys(account.pw_dir,account.pw_uid)
    return {'schema':SCHEMA,'host_account':'porotaadmin','host_account_uid':1000,
            'authorized_keys_file_sha256':_digest(raw),'authorizations':parse_authorized_keys(raw)}

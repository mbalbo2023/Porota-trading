"""Bounded read-only diagnostics of a stock runner; no namespace execution or GO.

A listed policy name and file digest do not authenticate the package, prove
that those bytes are loaded, or establish the cause of a prior syscall denial.
No arbitrary paths, raw policy/label data, privileged access or settings writes.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

ENABLED = Path('/sys/module/apparmor/parameters/enabled')
RESTRICTED = Path('/proc/sys/kernel/apparmor_restrict_unprivileged_userns')
PROCESS_LABEL = Path('/proc/self/attr/current')
LOADED = Path('/sys/kernel/security/apparmor/profiles')
PROFILE_FILES = (
    Path('/etc/apparmor.d/bwrap'),
    Path('/etc/apparmor.d/bwrap-userns-restrict'),
    Path('/usr/share/apparmor/extra-profiles/bwrap-userns-restrict'),
)
PROFILE_NAMES = (b'bwrap', b'bwrap-userns-restrict', b'/usr/bin/bwrap', b'unpriv_bwrap')
KERNEL_FILES = {ENABLED, RESTRICTED, PROCESS_LABEL, LOADED}
MAX_PROFILE = 64 * 1024
MAX_LOADED = 256 * 1024
SAFE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
MODES = {b'enforce': 'ENFORCE', b'complain': 'COMPLAIN', b'kill': 'KILL',
         b'unconfined': 'UNCONFINED', b'default_allow': 'DEFAULT_ALLOW'}
LABEL = re.compile(rb'([^\x00-\x1f\x7f]+) \(([a-z_]+)\)')
PRIOR_LABELS = frozenset(('PROBE_UNSHARE_PERMISSION_EXIT_1',
                          'PROBE_BWRAP_NAMESPACE_PERMISSION_EXIT_1'))


def _read_limited(path, limit):
    try:
        with os.fdopen(os.open(path, SAFE_FLAGS), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            raw = stream.read(limit + 1)
        return raw if len(raw) <= limit else None
    except OSError:
        return None


def _read_kernel(path, limit):
    if path not in KERNEL_FILES:
        return None
    return _read_limited(path, limit)


def _scalar(raw, accepted):
    if raw is None:
        return 'UNAVAILABLE'
    if type(raw) is not bytes:
        return 'INVALID'
    return accepted.get(raw.removesuffix(b'\n'), 'INVALID')


def _label(raw):
    if raw is None:
        return 'UNAVAILABLE'
    if type(raw) is not bytes:
        return 'INVALID'
    raw = raw.removesuffix(b'\n')
    if raw == b'unconfined':
        return 'UNCONFINED'
    match = LABEL.fullmatch(raw)
    if match is None:
        return 'INVALID'
    return 'BWRAP_NAME' if match[1] in PROFILE_NAMES else 'OTHER'


def _loaded_profiles(raw):
    def uniform(value):
        return {name.decode('ascii'): value for name in PROFILE_NAMES}
    if raw is None:
        return uniform('UNAVAILABLE')
    if type(raw) is not bytes or not raw:
        return uniform('INVALID')
    result = uniform('NOT_LISTED')
    seen = set()
    for line in raw.splitlines():
        match = LABEL.fullmatch(line)
        if match is None:
            return uniform('INVALID')
        name, mode = match.groups()
        if name in PROFILE_NAMES:
            if name in seen:
                return uniform('INVALID')
            seen.add(name)
            result[name.decode('ascii')] = MODES.get(mode, 'OTHER_MODE')
    return result


def _profile_file(path):
    def result(state, info=None, digest=None):
        return {'state': state, 'sha256': digest,
                'owner_uid': info.st_uid if info is not None else None,
                'mode': format(stat.S_IMODE(info.st_mode), '04o') if info is not None else None}
    if path not in PROFILE_FILES:
        return result('UNAVAILABLE')
    info = None
    try:
        # A profile must not be selected via symlink or a writable path. Read
        # metadata from the same descriptor as bytes, with a bounded size.
        parent_fd = os.open('/', SAFE_FLAGS | os.O_DIRECTORY)
        try:
            for part in path.parts[1:-1]:
                fd = os.open(part, SAFE_FLAGS | os.O_DIRECTORY, dir_fd=parent_fd)
                os.close(parent_fd)
                parent_fd = fd
                parent = os.fstat(parent_fd)
                if parent.st_uid != 0 or parent.st_mode & 0o022:
                    return result('UNSAFE')
            with os.fdopen(os.open(path.name, SAFE_FLAGS, dir_fd=parent_fd), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o6022:
                    return result('UNSAFE', info)
                if not 0 < info.st_size <= MAX_PROFILE:
                    return result('INVALID', info)
                raw = stream.read(MAX_PROFILE + 1)
                after = os.fstat(stream.fileno())
                fields = ('st_dev', 'st_ino', 'st_size', 'st_uid', 'st_mode', 'st_mtime_ns', 'st_ctime_ns')
                if (len(raw) != info.st_size or any(getattr(info, key) != getattr(after, key)
                                                   for key in fields)):
                    return result('INVALID', info)
                return result('FILESYSTEM_OBSERVED_ONLY', info, hashlib.sha256(raw).hexdigest())
        finally:
            os.close(parent_fd)
    except FileNotFoundError:
        return result('ABSENT')
    except OSError:
        return result('UNAVAILABLE', info)


def observe(prior_canary_label=None):
    prior = ('NOT_SUPPLIED' if prior_canary_label is None else
             prior_canary_label if type(prior_canary_label) is str and prior_canary_label in PRIOR_LABELS
             else 'INVALID')
    return {
        'schema': 'rc6.runner.apparmor-observation.v1',
        'state': 'RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD',
        'apparmor_enabled': _scalar(_read_kernel(ENABLED, 16), {b'Y': 'YES', b'N': 'NO'}),
        'restrict_unprivileged_userns': _scalar(_read_kernel(RESTRICTED, 16), {b'1': 'YES', b'0': 'NO'}),
        'process_profile_category': _label(_read_kernel(PROCESS_LABEL, 4096)),
        'profile_files': {str(path): _profile_file(path) for path in PROFILE_FILES},
        'loaded_profile_names': _loaded_profiles(_read_kernel(LOADED, MAX_LOADED)),
        'loaded_policy_byte_identity': 'NO_VERIFICADO',
        'package_provenance': 'NO_VERIFICADO',
        'prior_canary_label': prior,
        'prior_canary_source': 'CALLER_SUPPLIED_UNAUTHENTICATED' if prior_canary_label is not None else 'NOT_SUPPLIED',
        'syscall_root_cause': 'NO_VERIFICADO',
        'namespace_capability': 'NO_VERIFICADO',
        'runtime': 'NO_VERIFICADO',
        'release_authority': False,
        'automatic_go': False,
    }


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        prior = None
    elif len(args) == 2 and args[0] == '--prior-canary-label':
        prior = args[1]
    else:
        print('RC6_RUNNER_APPARMOR=HOLD|reason=INVALID_ARGUMENTS')
        return 79
    print('RC6_RUNNER_APPARMOR=HOLD|' + json.dumps(observe(prior), sort_keys=True, separators=(',', ':')))
    return 79


if __name__ == '__main__':
    raise SystemExit(main())

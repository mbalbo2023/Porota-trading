"""Strict optional Linux collector boundary, used by the held partition runner.

No fallback. The trusted outer process supplies independently reviewed tool
pins and clean runtime/checkout. The sandbox is not a credential domain or a
host security certification; never launch it from a token-bearing job.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import dataclass

from scripts import rc6_control_cp311_launch as cp311_launch


TOOLS = tuple(Path('/usr/bin') / name for name in ('unshare', 'bwrap', 'setpriv'))
NS = ('pid', 'net', 'ipc', 'mnt', 'user')
# Before importing pytest or the candidate, require the kernel namespace and
# capability state. Python must be PID 1: its exit kills EVERY descendant in
# this PID namespace, including setsid/double-fork and nested pid namespaces.
CHECK = r'''
import json, os, sys
parent = json.loads(sys.argv[1]); del sys.argv[1]
status = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
if os.getpid() != 1:
    raise SystemExit(82)
if (os.getuid() != os.geteuid() or os.getuid() == 0
        or os.getgid() != os.getegid() or os.getgid() == 0 or 0 in os.getgroups()):
    raise SystemExit(83)
if any(os.readlink('/proc/self/ns/' + n) == v for n, v in parent.items()):
    raise SystemExit(84)
if any(int(status[name], 16) != 0 for name in ('CapEff', 'CapPrm','CapAmb','CapInh')):
    raise SystemExit(85)
if status['NoNewPrivs'].strip() != '1':
    raise SystemExit(86)
'''


@dataclass(frozen=True)
class ProfileDrain:
    """Local explicit-profile wait result, not authenticated custody."""
    exit_code: int
    contract_sha256: str
    runtime_binding_sha256: str


class NamespaceHold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise NamespaceHold(reason)


def verify_tools(pins):
    require(type(pins) is dict and set(pins) == {p.name for p in TOOLS},
            'CONTROL_NAMESPACE_TOOL_PINS_REQUIRED')
    for parent in (Path("/usr"), Path("/usr/bin")):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid != os.getuid()
                and not info.st_mode & 0o022, "CONTROL_NAMESPACE_TOOL_PARENT_UNVERIFIED")
    for path in TOOLS:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid != os.getuid()
                and not info.st_mode & (stat.S_ISUID | stat.S_ISGID | 0o022)
                and 0 < info.st_size <= 8 * 1024 * 1024,
                'CONTROL_NAMESPACE_TOOL_UNVERIFIED')
        raw = path.read_bytes()
        require(len(raw) == info.st_size and hashlib.sha256(raw).hexdigest() == pins[path.name],
                'CONTROL_NAMESPACE_TOOL_PIN_MISMATCH')


def _overlap(a, b):
    return a == b or a in b.parents or b in a.parents


def _runtime_mounts(launch_profile=None):
    system = [Path('/usr')]
    options = ['--ro-bind', '/usr', '/usr']
    for name in ('/bin', '/sbin', '/lib', '/lib64'):
        path = Path(name)
        if path.is_symlink():
            target = path.resolve(strict=True)
            require(target == Path('/usr') or Path('/usr') in target.parents,
                    'CONTROL_NAMESPACE_SYSTEM_LINK_UNVERIFIED')
            options += ['--symlink', str(target), name]
        elif path.is_dir():
            system.append(path)
            options += ['--ro-bind', name, name]
    if launch_profile is not None:
        require(type(launch_profile) is cp311_launch.CP311LaunchProfile,
                'CONTROL_NAMESPACE_CP311_PROFILE_REQUIRED')
        path = launch_profile.readonly_root
        # The held verifier has already compared the complete private root.
        # Never add the outer interpreter's prefixes in explicit mode.
        require(path.is_absolute() and path.resolve(strict=True) == path and path.is_dir()
                and path.stat().st_uid == os.getuid() and stat.S_IMODE(path.stat().st_mode) == 0o700
                and {entry.name for entry in path.iterdir()} == {'python','site'},
                'CONTROL_NAMESPACE_CP311_ROOT_UNVERIFIED')
        compiled_prefix = launch_profile.python_prefix
        require(compiled_prefix == cp311_launch.COMPILED_PREFIX
                and not any(_overlap(candidate,mounted)
                            for candidate in (path,compiled_prefix) for mounted in system)
                and not _overlap(path,compiled_prefix),
                'CONTROL_NAMESPACE_RUNTIME_OVERLAPS_SYSTEM')
        # The ELF objects' RUNPATH uses this build prefix. Bind only exact
        # private, previously checked Python bytes, never the host /opt tree.
        # Treat source AND alias target as occupied for all later mounts.
        return system + [path,compiled_prefix], options + [
            '--ro-bind',str(path),str(path),
            '--ro-bind',str(launch_profile.python_source),str(compiled_prefix)]
    runtime = []
    for prefix in (sys.base_prefix, sys.prefix):
        path = Path(prefix)
        require(path.is_absolute() and path not in {Path(p) for p in (
                    "/", "/home", "/root", "/workspace", "/opt", "/tmp", "/var", "/run", "/etc")}
                and path.resolve(strict=True) == path
                and path.is_dir(), 'CONTROL_NAMESPACE_RUNTIME_UNVERIFIED')
        if not any(path == mounted or mounted in path.parents for mounted in system + runtime):
            require(not any(_overlap(path, mounted) for mounted in system + runtime),
                    'CONTROL_NAMESPACE_RUNTIME_OVERLAPS_SYSTEM')
            runtime.append(path)
            options += ['--ro-bind', str(path), str(path)]
    executable = Path(sys.executable)
    real = executable.resolve(strict=True)
    require(all(any(path == mounted or mounted in path.parents for mounted in system + runtime)
                for path in (executable, real)), 'CONTROL_NAMESPACE_PYTHON_NOT_MOUNTED')
    return system + runtime, options


def command(*, pins, root, plugin_files, writable, python_code, args, env, launch_profile=None):
    verify_tools(pins)
    system, mounts = (_runtime_mounts() if launch_profile is None else _runtime_mounts(launch_profile))
    if launch_profile is not None:
        # Dynamic loader env must be denied before launching native code.
        require(type(env) is dict and all(type(key) is str
                    and not key.startswith(("LD_","DYLD_","PYTHON","PIP_","CONDA_"))
                    and key not in ("VIRTUAL_ENV","__PYVENV_LAUNCHER__") for key in env),
                'CONTROL_NAMESPACE_CP311_AMBIENT_ENV')
    paths = [root, *plugin_files, *writable]
    for i, path in enumerate(paths):
        require(path.is_absolute() and path.resolve(strict=True) == path
                and not any(_overlap(path, p) for p in system + paths[:i]),
                'CONTROL_NAMESPACE_MOUNT_OVERLAP')
    require(root.is_dir() and all(p.is_file() for p in plugin_files)
            and all(p.is_dir() and stat.S_IMODE(p.stat().st_mode) == 0o700
                    and p.stat().st_uid == os.getuid() for p in writable),
            'CONTROL_NAMESPACE_MOUNT_UNVERIFIED')
    # No host /, /home, /run, /sys, agent socket, or whole work/evidence parent.
    # Each invocation gets separate writable output/home/tmp; the final sealed
    # evidence directory and prior stage outputs are never mounted.
    parent = {n: os.readlink('/proc/self/ns/' + n) for n in NS}
    sandbox = [str(TOOLS[0]), '--user', '--map-current-user', '--net', '--ipc',
               '--fork', '--kill-child', str(TOOLS[1]), '--unshare-user',
               '--disable-userns', '--assert-userns-disabled', '--unshare-pid',
               '--die-with-parent', '--as-pid-1', '--new-session', '--cap-drop', 'ALL',
               '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp', '--clearenv', *mounts,
               '--ro-bind', str(root), str(root)]
    for path in plugin_files:
        sandbox += ['--ro-bind', str(path), str(path)]
    for path in writable:
        sandbox += ['--bind', str(path), str(path)]
    for key, value in env.items():
        sandbox += ['--setenv', key, value]
    sandbox += ['--chdir', str(root), str(TOOLS[2]), '--no-new-privs']
    if launch_profile is not None:
        try:
            sandbox += launch_profile.python_argv(namespace_check=CHECK,runner_bootstrap=python_code,
                                                  parent_namespace_json=json.dumps(parent),runner_args=args)
        except cp311_launch.LaunchHold:
            raise NamespaceHold('CONTROL_NAMESPACE_CP311_PROFILE_UNVERIFIED') from None
    else:
        sandbox += [sys.executable, '-I', '-B', '-c', CHECK + python_code, json.dumps(parent), *args]
    return sandbox


# Diagnostics are limited to an explicitly selected inert probe. Never inspect
# candidate stderr (including errors deliberately written by candidate code).
PROBE_STDERR_BOUND = 4096
_PROBE_CHECK_CODES = {82: 'PYTHON_CHECK_PID', 83: 'PYTHON_CHECK_IDENTITY',
                      84: 'PYTHON_CHECK_NAMESPACE', 85: 'PYTHON_CHECK_CAPABILITIES',
                      86: 'PYTHON_CHECK_NO_NEW_PRIVS'}
_PROBE_CATEGORIES = frozenset((*_PROBE_CHECK_CODES.values(), 'UNSHARE_PERMISSION',
                              'UNSHARE_SETUP', 'BWRAP_NAMESPACE_PERMISSION', 'BWRAP_SETUP',
                              'SETPRIV_SETUP', 'STDERR_BOUND_EXCEEDED', 'UNKNOWN'))


def _probe_category(code, stderr):
    # Fixed diagnostic observations, not independent proof of the root cause.
    if stderr is None:
        return 'STDERR_BOUND_EXCEEDED'
    if not stderr and code in _PROBE_CHECK_CODES:
        return _PROBE_CHECK_CODES[code]
    first_line = stderr.split(b'\n', 1)[0]
    if first_line.startswith(b'unshare:'):
        return ('UNSHARE_PERMISSION' if b'Operation not permitted' in first_line
                or b'Permission denied' in first_line else 'UNSHARE_SETUP')
    if first_line.startswith(b'bwrap:'):
        return ('BWRAP_NAMESPACE_PERMISSION' if b'namespace' in first_line.lower()
                and any(x in first_line.lower() for x in
                        (b'not permitted', b'permission', b'not allowed')) else 'BWRAP_SETUP')
    if first_line.startswith(b'setpriv:'):
        return 'SETPRIV_SETUP'
    return 'UNKNOWN'


def probe_failure_label(error):
    # OSError, arbitrary exception strings, paths and subprocess output are
    # never incorporated into a public diagnostic or evidence receipt.
    detail = getattr(error, 'probe_status', None) if isinstance(error, NamespaceHold) else None
    if (type(detail) is tuple and len(detail) == 2 and type(detail[0]) is str
            and detail[0] in _PROBE_CATEGORIES and type(detail[1]) is int
            and -128 <= detail[1] <= 255):
        return f'PROBE_{detail[0]}_EXIT_{detail[1]}'
    return 'PROBE_UNCLASSIFIED'


def _wait_probe(proc, timeout):
    # Drain promptly (including after saturation); retain at most 4096 bytes
    # in memory and use the same wall timeout as the non-diagnostic path.
    # Neither a full pipe nor noisy stderr can extend the deadline.
    deadline = time.monotonic() + timeout
    raw = bytearray()
    truncated = False
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        ready, _, _ = select.select([proc.stderr], [], [], min(remaining, 0.05))
        if ready:
            chunk = os.read(proc.stderr.fileno(), PROBE_STDERR_BOUND)
            if not chunk:
                code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                return code, None if truncated else bytes(raw)
            capacity = PROBE_STDERR_BOUND - len(raw)
            if len(chunk) > capacity:
                truncated = True
            raw.extend(chunk[:capacity])
        elif proc.poll() is not None:
            return proc.returncode, None if truncated else bytes(raw)


def run(*, timeout, env, diagnostic_probe=False, **options):
    require(type(diagnostic_probe) is bool and (not diagnostic_probe or
            (options.get('python_code') == 'pass' and not options.get('args')
             and not options.get('plugin_files') and options.get('launch_profile') is None)), 'CONTROL_NAMESPACE_DIAGNOSTIC_NOT_INERT')
    argv = command(env=env, **options)
    proc = subprocess.Popen(argv, cwd='/', env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE if diagnostic_probe else subprocess.DEVNULL,
                            close_fds=True, start_new_session=True)
    try:
        if diagnostic_probe:
            code, stderr = _wait_probe(proc, timeout)
        else:
            code = proc.wait(timeout=timeout)
    except BaseException:
        # No result/seal on timeout or interruption. Outer unshare's
        # --kill-child and bwrap --die-with-parent terminate the namespace
        # init even though it has its own session; SIGKILL uses the kernel
        # parent-death cascade, not an attacker-controlled PID file.
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)
        raise
    finally:
        if diagnostic_probe:
            proc.stderr.close()
    if code != 0 and diagnostic_probe:
        error = NamespaceHold('CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED')
        error.probe_status = (_probe_category(code, stderr), code)
        raise error
    require(code == 0, 'CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED')
    # unshare waited for bwrap, bwrap waited for the PID namespace init.
    # Only after successful exit may outer collector read the sandbox output.
    profile = options.get('launch_profile')
    if profile is not None:
        return ProfileDrain(code,profile.contract_sha256,profile.runtime_binding_sha256)
    return code

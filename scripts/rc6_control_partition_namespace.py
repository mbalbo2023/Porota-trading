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
import signal
import stat
import subprocess
import sys
from contextlib import suppress


TOOLS = tuple(Path('/usr/bin') / name for name in ('unshare', 'bwrap', 'setpriv'))
NS = ('pid', 'net', 'ipc', 'mnt', 'user')
# Before importing pytest or the candidate, require the kernel namespace and
# capability state. Python must be PID 1: its exit kills EVERY descendant in
# this PID namespace, including setsid/double-fork and nested pid namespaces.
CHECK = r'''
import json, os, sys
parent = json.loads(sys.argv[1]); del sys.argv[1]
status = dict(line.split(':', 1) for line in open('/proc/self/status') if ':' in line)
if (os.getpid() != 1 or os.getuid() != os.geteuid() or os.getuid() == 0
        or os.getgid() != os.getegid() or os.getgid() == 0 or 0 in os.getgroups()
        or any(os.readlink('/proc/self/ns/' + n) == v for n, v in parent.items())
        or any(int(status[name], 16) != 0 for name in ('CapEff', 'CapPrm','CapAmb','CapInh'))
        or status['NoNewPrivs'].strip() != '1'):
    raise SystemExit(82)
'''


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


def _runtime_mounts():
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


def command(*, pins, root, plugin_files, writable, python_code, args, env):
    verify_tools(pins)
    system, mounts = _runtime_mounts()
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
    sandbox += ['--chdir', str(root), str(TOOLS[2]), '--no-new-privs',
                sys.executable, '-I', '-B', '-c', CHECK + python_code,
                json.dumps(parent), *args]
    return sandbox


def run(*, timeout, env, **options):
    argv = command(env=env, **options)
    proc = subprocess.Popen(argv, cwd='/', env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, start_new_session=True)
    try:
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
    require(code == 0, 'CONTROL_NAMESPACE_SETUP_OR_EXECUTION_RED')
    # unshare waited for bwrap, bwrap waited for the PID namespace init.
    # Only after successful exit may outer collector read the sandbox output.
    return code

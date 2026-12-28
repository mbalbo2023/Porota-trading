"""Inert, provider-pinned hosted-runner diagnostic only. Always HOLD.

No credentials, network acquisition, sudo, policy loading, host settings writes,
or mount of candidate/checkout data. The direct bwrap transition is a separate
experiment, NOT the currently held production namespace launcher. Its optional
strict phases use bwrap's existing --disable-userns option, which restricts
user.max_user_namespaces in its own new user namespace, never the host sysctl.
A child kernel label is an effective stack observation, not proof of the loaded
policy bytes, provider runner custody, release isolation or authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import select
import signal
import subprocess
import sys
import time
from contextlib import suppress

from scripts import rc6_control_partition_namespace as namespace
from scripts import rc6_runner_apparmor_observation as apparmor
from scripts import rc6_runner_resolute_observation as capability

ROOT = Path(__file__).resolve().parents[1]
REPO = "mbalbo2023/Porota-trading"
WORKFLOW_PATH = ".github/workflows/rc6-provider-direct-namespace-observation-readonly.yml"
WORKFLOW_REF = f"{REPO}/{WORKFLOW_PATH}@refs/heads/main"
JOB = "probe"
SCHEMA = "rc6.runner.resolute-direct-bwrap-probe.v2"
HOLD = 79
# Independently published actions/runner-images release ubuntu26/20261214.36,
# commit 8faf3b715938201a1f0c4dbacac8f4d5a848b875, release 483113529, asset
# 900969066. Exact ZIP and selected SPDX member rows were actually compared
# offhost in rc6.resolute-provider-sbom-comparison.v1. These hashes are from
# provider file rows, NOT read from this runner and treated as approvals.
# The mode/size restrictions are the previously observed safe filesystem shape;
# SPDX file rows independently attest the SHA256, not the installed mode/size.
PROVIDER_IMAGE_VERSION = "20261214.36.1"
PROVIDER_SBOM_ZIP_SHA256 = "c43cc5031dc9d5f5e3e69f3755e50eb41808a0f3a56819c18d5855039c23235c"
PROVIDER_SBOM_JSON_SHA256 = "265762b7c8727c45fc94c7257f3e0502a5d47991e7085835af7ab725b71ff38b"
PROVIDER_RELEASE = {"repo": "actions/runner-images", "tag": "ubuntu26/20261214.36",
    "commit": "8faf3b715938201a1f0c4dbacac8f4d5a848b875", "release_id": 483113529,
    "asset_id": 900969066, "asset_name": "sbom.ubuntu-26.04.json.zip",
    "image_version": PROVIDER_IMAGE_VERSION, "zip_size": 30052810,
    "zip_sha256": PROVIDER_SBOM_ZIP_SHA256, "json_sha256": PROVIDER_SBOM_JSON_SHA256}
PROVIDER_PACKAGES = {"apparmor":"5.0.2-0ubuntu1~26.04.1", "bubblewrap":"0.11.1-1ubuntu0.3",
    "python3.14-minimal":"3.14.4-1ubuntu0.2", "util-linux":"2.41.3-3ubuntu2.4"}
PROVIDER_FILES = {
    "/etc/apparmor.d/bwrap-userns-restrict": {"package":"apparmor", "mode":"0644", "size":3028,
        "sha256":"d61facde27707b9c47ffe47921b7273e788784484cb5530eb819e6daac1f1990",
        "spdx_id":"SPDXRef-File-etc-apparmor.d-bwrap-userns-restrict-0b124042991a6f95"},
    "/usr/bin/bwrap": {"package":"bubblewrap", "mode":"0755", "size":80424,
        "sha256":"a85b0ff8664c52ab923e0daf7e20cbc394272cd3831cc492ab144105d8091361",
        "spdx_id":"SPDXRef-File-usr-bin-bwrap-53239e3d1d194775"},
    "/usr/bin/python3.14": {"package":"python3.14-minimal", "mode":"0755", "size":7468968,
        "sha256":"be9a2a5eada8c89c1c399fdfb8397179e877c20d8db0739c802f726d4d0e69fd",
        "spdx_id":"SPDXRef-File-usr-bin-python3.14-b22a8935aab61e85"},
    "/usr/bin/setpriv": {"package":"util-linux", "mode":"0755", "size":47576,
        "sha256":"7c38c9cb41cb70e03347c8eba5ed61e5faf827bded38ca6cd8bf9c2236949d5d",
        "spdx_id":"SPDXRef-File-usr-bin-setpriv-bfc394e1df07c101"},
    "/usr/bin/unshare": {"package":"util-linux", "mode":"0755", "size":47800,
        "sha256":"194f09dea4d231f6a30b9b50ec486f3e7ad50cc64525cac22f01050ed7255061",
        "spdx_id":"SPDXRef-File-usr-bin-unshare-99cf9f7946362abc"},
}
CONTEXT = {
    "GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT":"github-hosted",
    "RUNNER_OS":"Linux", "RUNNER_ARCH":"X64", "GITHUB_REPOSITORY":REPO,
    "GITHUB_REPOSITORY_ID":"1338680554", "GITHUB_REF":"refs/heads/main",
    "GITHUB_REF_PROTECTED":"true", "GITHUB_EVENT_NAME":"workflow_dispatch",
    "GITHUB_ACTOR":"mbalbo2023", "GITHUB_ACTOR_ID":"151845499", "GITHUB_TRIGGERING_ACTOR":"mbalbo2023",
    "GITHUB_RUN_ATTEMPT":"1", "GITHUB_WORKFLOW_REF":WORKFLOW_REF, "GITHUB_JOB":JOB,
    "ImageOS":"ubuntu26", "ImageVersion":PROVIDER_IMAGE_VERSION,
}
ENV_KEYS = frozenset(CONTEXT) | {"GITHUB_RUN_ID","GITHUB_SHA","GITHUB_WORKFLOW_SHA","LC_ALL","LC_CTYPE","LANG"}
CLEAN_ENV = {"PATH":"/usr/bin:/bin","LC_ALL":"C.UTF-8"}
BOARD = {"namespace_execution_attempted":False, "namespace_launch_requested":False,
         "loaded_enforcing_transition":"NO_VERIFICADO", "loaded_policy_byte_identity":"NO_VERIFICADO",
         "namespace_capability":"NO_VERIFICADO", "runner_custody":"NO_VERIFICADO",
         "provider_distribution_custody":"NO_VERIFICADO", "runtime":"NO_VERIFICADO",
         "receipt_authentication":"NO_VERIFICADO", "physical_custody_certified":False,
         "descendant_drain_observed":False, "timeout_drain_observed":False,
         "provider_pre_post_match":False, "host_settings_unchanged_observed":False,
         "network_isolation_certified":False, "runtime_authority":False,
         "artifact_admission":False, "release_authority":False, "automatic_go":False}
REASONS = frozenset({"CONTEXT","CHECKOUT","PROVIDER_IDENTITY","APPARMOR_STATE","PARENT_NAMESPACE",
    "SYSTEM_MOUNTS","STAGE","PROCESS","DRAIN_PRECONDITION","PROBE_FAILED","ARGUMENTS",
    "INERT_PROBES_OBSERVED","OBSERVATION_UNAVAILABLE","RECEIPT_BOUND"})
USERNS_LIMIT = Path("/proc/sys/user/max_user_namespaces")
MAX_OUTPUT = 4096
MAX_RECEIPT = 16384
PROBE_TIMEOUT = 8
CLEANUP_TIMEOUT = 5
TRANSITION_MARKER = b"INERT_TRANSITION_OK\n"
STRICT_MARKER = b"INERT_STRICT_OK\n"
DAEMON_MARKER = b"INERT_DAEMON_STARTED\n"
# Kernel-derived checks only, no arbitrary input beyond the five parent
# namespace identifiers and caller UID/GID. The existing CHECK performs
# PID1, non-root identity, five distinct namespaces, dropped caps and NNP.
LABEL_NET_CHECK = r'''
if os.getuid() != int(sys.argv[1]) or os.getgid() != int(sys.argv[2]):
    raise SystemExit(87)
with open('/proc/self/attr/current','rb') as label:
    if label.read(4097) not in (b'bwrap//&unpriv_bwrap (enforce)', b'bwrap//&unpriv_bwrap (enforce)\n'):
        raise SystemExit(88)
with open('/proc/net/dev','rb') as stream:
    devices = stream.read(8193)
with open('/proc/net/route','rb') as stream:
    routes = stream.read(8193)
if (len(devices)>8192 or len(routes)>8192
        or [line.split(b':',1)[0].strip() for line in devices.splitlines()[2:]] != [b'lo']
        or len(routes.splitlines()) != 1):
    raise SystemExit(89)
'''
TRANSITION_CODE = namespace.CHECK + LABEL_NET_CHECK + "\nos.write(1,b'INERT_TRANSITION_OK\\n')\n"
# Fail unless creating another userns actually fails, even with bwrap's
# assert-userns-disabled. A fork keeps the PID1 process's state untouched.
# No capability escalation or settings change is attempted by this child.
STRICT_CODE = namespace.CHECK + LABEL_NET_CHECK + r'''
import errno, time
p = os.fork()
if p == 0:
    try:
        os.unshare(os.CLONE_NEWUSER)
    except OSError as e:
        os._exit(0 if e.errno in (errno.EPERM,errno.ENOSPC,errno.EUSERS) else 90)
    except Exception:
        os._exit(90)
    os._exit(90)
if os.waitpid(p,0)[1] != 0:
    raise SystemExit(90)
os.write(1,b'INERT_STRICT_OK\n')
readfd, writefd = os.pipe()
p = os.fork()
if p == 0:
    os.close(readfd)
    os.setsid()
    if os.fork() != 0:
        os._exit(0)
    # The daemon retains this inherited stdout pipe. EOF without a late
    # marker after PID1 exits is observable without any writable host mount.
    os.write(1,b'INERT_DAEMON_STARTED\n')
    os.write(writefd,b'R')
    os.close(writefd)
    time.sleep(15)
    os.write(1,b'INERT_DESCENDANT_LATE\n')
    os._exit(0)
os.close(writefd)
if os.read(readfd,1) != b'R' or os.waitpid(p,0)[1] != 0:
    raise SystemExit(91)
os.close(readfd)
'''
DRAIN_CODE = STRICT_CODE + "\nos._exit(0)\n"
TIMEOUT_CODE = STRICT_CODE + "\ntime.sleep(60)\nos._exit(92)\n"
STAGES = {"transition":TRANSITION_CODE, "drain":DRAIN_CODE, "timeout":TIMEOUT_CODE}
CHECK_CODES = {87:"PYTHON_CHECK_UID_GID",88:"PYTHON_CHECK_APPARMOR_STACK",
               89:"PYTHON_CHECK_NETWORK_VIEW",90:"PYTHON_CHECK_USERNS_DISABLED",
               91:"PYTHON_CHECK_DAEMON_SYNC",92:"PYTHON_CHECK_TIMEOUT_NOT_DRAINED"}


class Hold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Hold(reason)


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


def context(env):
    require(type(env) is dict and not set(env)-ENV_KEYS and
            all(env.get(k)==v for k,v in CONTEXT.items()),"CONTEXT")
    sha, run = env.get("GITHUB_SHA"), env.get("GITHUB_RUN_ID")
    require(type(sha) is str and re.fullmatch("[a-f0-9]{40}",sha) and sha!="0"*40
            and env.get("GITHUB_WORKFLOW_SHA")==sha and type(run) is str
            and re.fullmatch("[1-9][0-9]{0,18}",run), "CONTEXT")
    return {"source_sha":sha,"run_id":int(run),"run_attempt":1,"job":JOB}


def verify_outer_identity():
    uid,gid=os.getuid(),os.getgid()
    require(uid==os.geteuid() and uid>0 and gid==os.getegid() and gid>0
            and 0 not in os.getgroups()
            and sys.base_prefix==sys.prefix=="/usr","CONTEXT")
    return uid,gid


def checkout(sha):
    def git(*args):
        env={**CLEAN_ENV,"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":"/dev/null","GIT_OPTIONAL_LOCKS":"0"}
        result=subprocess.run(["/usr/bin/git",*args],cwd=ROOT,env=env,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=10,check=False)
        require(result.returncode==0 and len(result.stdout)<=65536,"CHECKOUT")
        return result.stdout
    require(git("rev-parse","HEAD")==sha.encode()+b"\n" and
            git("status","--porcelain","--untracked-files=all","--ignored=matching")==b"","CHECKOUT")
    names=git("config","--local","--no-includes","--name-only","--list").decode("ascii").lower().splitlines()
    require(not any(name.startswith(("http.","credential.","url.","include.","includeif.","core.sshcommand"))
                    for name in names),"CHECKOUT")
    tree=git("rev-parse","HEAD^{tree}").decode("ascii").strip()
    require(re.fullmatch("[a-f0-9]{40}",tree) and tree!="0"*40,"CHECKOUT")
    path=ROOT/WORKFLOW_PATH
    require(path.is_file() and not path.is_symlink() and 0<path.stat().st_size<=65536,"CHECKOUT")
    raw=git("show","HEAD:"+WORKFLOW_PATH)
    require(path.read_bytes()==raw,"CHECKOUT")
    return tree,hashlib.sha256(raw).hexdigest()


def host_userns_limit():
    raw=apparmor._read_limited(USERNS_LIMIT,32)
    if type(raw) is bytes and re.fullmatch(rb"[1-9][0-9]{0,18}\n?",raw):
        return int(raw)
    return None


def host_snapshot(env):
    release_info,release=capability._fixed_file(capability.OS_RELEASE)
    status_info,status=capability._fixed_file(capability.PACKAGE_STATUS)
    image=capability._image(release,env)
    require(release_info["state"]==status_info["state"]=="FILESYSTEM_OBSERVED_ONLY" and
            image=={"os_release":"UBUNTU_26_04_RESOLUTE","image_os":"UBUNTU26",
                    "image_version":PROVIDER_IMAGE_VERSION},"PROVIDER_IDENTITY")
    system_python=capability._system_python()
    require(system_python=={"state":"SYSTEM_PYTHON_OBSERVED_ONLY","version":"3.14.4"},"PROVIDER_IDENTITY")
    packages=capability._packages(status)
    membership=capability._membership(packages)
    require(all(packages.get(name)=={"state":"INSTALLED_DB_OBSERVED_ONLY","architecture":"amd64","version":version}
                for name,version in PROVIDER_PACKAGES.items()),"PROVIDER_IDENTITY")
    files={}
    for path,pin in PROVIDER_FILES.items():
        row,_=capability._fixed_file(path,content=False)
        require(row=={"state":"FILESYSTEM_OBSERVED_ONLY","owner_uid":0,"mode":pin["mode"],
                      "size":pin["size"],"sha256":pin["sha256"]} and membership.get(path)=="LISTED",
                "PROVIDER_IDENTITY")
        files[path]=row
    # Do not accept a newly appeared competing conventional policy file.
    require(capability._fixed_file("/etc/apparmor.d/bwrap",content=False)[0]=={"state":"ABSENT"},"PROVIDER_IDENTITY")
    enabled=apparmor._scalar(apparmor._read_kernel(apparmor.ENABLED,16),{b"Y":"YES",b"N":"NO"})
    restricted=apparmor._scalar(apparmor._read_kernel(apparmor.RESTRICTED,16),{b"1":"YES",b"0":"NO"})
    label=apparmor._label(apparmor._read_kernel(apparmor.PROCESS_LABEL,4096))
    loaded=apparmor._loaded_profiles(apparmor._read_kernel(apparmor.LOADED,apparmor.MAX_LOADED))
    require(enabled==restricted=="YES" and label=="UNCONFINED" and
            (all(v=="UNAVAILABLE" for v in loaded.values()) or
             loaded.get("bwrap")==loaded.get("unpriv_bwrap")=="ENFORCE"),"APPARMOR_STATE")
    return {"image":image,"system_python":system_python,"files":files,
            "apparmor_enabled":enabled,"restrict_unprivileged_userns":restricted,
            "parent_profile_category":label,"loaded_profile_names":loaded,
            "host_userns_limit":host_userns_limit()}


def parent_namespaces():
    return {n:os.readlink("/proc/self/ns/"+n) for n in namespace.NS}


def command(stage,parent,ids):
    require(stage in STAGES,"STAGE")
    require(type(parent) is dict and set(parent)==set(namespace.NS) and
            all(type(value) is str and re.fullmatch(re.escape(n)+r":\[[1-9][0-9]{0,19}\]",value)
                for n,value in parent.items()) and type(ids) is tuple and len(ids)==2
            and all(type(value) is int and 0<value<2**32-1 for value in ids),"PARENT_NAMESPACE")
    system,mounts=namespace._runtime_mounts()
    # The only permitted bind sources are fixed system trees, read-only;
    # never include checkout, home, network, sockets, temporary outputs, /etc
    # or runtime overlays, even if an imported helper changes in the future.
    names={"/usr","/bin","/sbin","/lib","/lib64"}
    require(type(mounts) is list and len(mounts)%3==0 and len(mounts)<=15 and
            all(str(path) in names for path in system),"SYSTEM_MOUNTS")
    seen=set()
    for flag,source,target in zip(mounts[::3],mounts[1::3],mounts[2::3]):
        require(target in names and target not in seen and
                ((flag=="--ro-bind" and source==target) or
                 (flag=="--symlink" and target!="/usr" and
                  source.startswith("/usr/") and ".." not in Path(source).parts)),
                "SYSTEM_MOUNTS")
        seen.add(target)
    require(mounts[:3]==["--ro-bind","/usr","/usr"],"SYSTEM_MOUNTS")
    args=["/usr/bin/bwrap","--unshare-user","--uid",str(ids[0]),"--gid",str(ids[1]),
          "--unshare-net","--unshare-ipc","--unshare-pid"]
    if stage!="transition":
        # Internal namespaced restriction only (documented bwrap behavior).
        args+=["--disable-userns","--assert-userns-disabled"]
    return args+["--die-with-parent","--as-pid-1","--new-session","--cap-drop","ALL",
        "--proc","/proc","--dev","/dev","--tmpfs","/tmp","--clearenv",*mounts,
        "--setenv","PATH","/usr/bin:/bin","--chdir","/tmp",
        "/usr/bin/setpriv","--no-new-privs","/usr/bin/python3.14","-I","-B","-S","-c",
        STAGES[stage],json.dumps(parent,sort_keys=True,separators=(",",":")),str(ids[0]),str(ids[1])]


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    ppid: int
    start_ticks: int
    uid: tuple[int, ...]
    nspid: tuple[int, ...]
    pid_namespace: str


@dataclass(frozen=True)
class NamespaceTarget:
    fd: int
    child: ProcessIdentity
    monitor: ProcessIdentity


def _proc_identity(pid):
    """Read only the exact owned process; no enumeration or exported PID."""
    require(type(pid) is int and 0 < pid < 2**31, "PROCESS")
    base = Path("/proc") / str(pid)
    with (base / "stat").open("rb") as stream:
        raw = stream.read(4097)
    # comm can contain spaces and parentheses; use the final delimiter.
    _, sep, rest = raw.rpartition(b") ")
    require(sep == b") " and raw.startswith(str(pid).encode()+b" (")
            and len(raw) <= 4096, "PROCESS")
    parts = rest.split()
    require(len(parts) >= 20, "PROCESS")
    ppid, start_ticks = int(parts[1]), int(parts[19])
    with (base / "status").open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "PROCESS")
    def field(name):
        rows = [line.split()[1:] for line in raw.splitlines() if line.startswith(name+b":")]
        require(len(rows) == 1 and rows[0], "PROCESS")
        return tuple(int(value) for value in rows[0])
    uid, nspid = field(b"Uid"), field(b"NSpid")
    require(field(b"PPid") == (ppid,) and len(uid) == 4 and nspid[0] == pid
            and 0 < start_ticks and all(0 < value < 2**31 for value in nspid), "PROCESS")
    label = os.readlink(str(base / "ns" / "pid"))
    require(re.fullmatch(r"pid:\[[1-9][0-9]{0,19}\]", label) is not None, "PROCESS")
    return ProcessIdentity(pid, ppid, start_ticks, uid, nspid, label)


def _pidfd_ready(fd):
    poller = select.poll()
    poller.register(fd, select.POLLIN | select.POLLHUP)
    events = poller.poll(0)
    return bool(events and all(event & (select.POLLIN | select.POLLHUP)
                               and not event & (select.POLLERR | select.POLLNVAL)
                               for _, event in events))


def _info_document(raw):
    # Ubuntu Resolute bwrap 0.11.1-1ubuntu0.3 manpage documents --info-fd:
    # JSON child-pid in caller's PID namespace and optional namespace IDs.
    # Require its pid-namespace ID in addition to corroborating procfs.
    # https://manpages.ubuntu.com/manpages/resolute/man1/bwrap.1.html
    def pairs(rows):
        result = {}
        for key, value in rows:
            require(key not in result, "PROCESS")
            result[key] = value
        return result
    require(type(raw) is bytes and 0 < len(raw) <= MAX_OUTPUT, "PROCESS")
    def nonfinite(_):
        raise Hold("PROCESS")
    row = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=nonfinite)
    require(type(row) is dict and type(row.get("child-pid")) is int
            and 0 < row["child-pid"] < 2**31
            and type(row.get("pid-namespace")) is int and 0 < row["pid-namespace"] < 2**64,
            "PROCESS")
    return row["child-pid"], "pid:[%d]" % row["pid-namespace"]


def _owned_monitor(proc, monitor, parent):
    require(proc.poll() is None and monitor == _proc_identity(proc.pid)
            and monitor.pid == proc.pid and monitor.ppid == os.getpid()
            and monitor.nspid == (proc.pid,) and monitor.pid_namespace == parent["pid"]
            and monitor.uid == (os.getuid(),)*4, "PROCESS")


def _owned_child(child, monitor, expected_namespace):
    require(child.pid != monitor.pid and child.ppid == monitor.pid
            and child.start_ticks >= monitor.start_ticks and child.uid == monitor.uid
            and child.nspid == (child.pid, 1)
            and child.pid_namespace == expected_namespace
            and child.pid_namespace != monitor.pid_namespace, "PROCESS")


def _bind_namespace_target(raw, proc, monitor, parent):
    """Acquire a stable pidfd only for the proven direct namespace init."""
    pid, expected_namespace = _info_document(raw)
    _owned_monitor(proc, monitor, parent)
    child = _proc_identity(pid)
    _owned_child(child, monitor, expected_namespace)
    fd = os.pidfd_open(pid, 0)
    try:
        # Repeat after opening: handle cannot signal a recycled PID, and
        # pre/post live identities must be the original child and monitor.
        require(not _pidfd_ready(fd) and child == _proc_identity(pid), "PROCESS")
        _owned_monitor(proc, monitor, parent)
        _owned_child(child, monitor, expected_namespace)
        return NamespaceTarget(fd, child, monitor)
    except BaseException:
        os.close(fd)
        raise


def _signal_namespace_target(target, proc, parent):
    # No numeric PID kill. Reconfirm the exact start identity and parent
    # just before signalling through the already-bound kernel handle.
    _owned_monitor(proc, target.monitor, parent)
    require(not _pidfd_ready(target.fd) and target.child == _proc_identity(target.child.pid), "PROCESS")
    _owned_child(target.child, target.monitor, target.child.pid_namespace)
    signal.pidfd_send_signal(target.fd, signal.SIGKILL, None, 0)


@dataclass(frozen=True)
class Execution:
    code: int
    stdout: bytes | None
    stderr: bytes | None
    timed_out: bool
    eof: bool
    timeout_identity_verified: bool = False
    timeout_signal_sent: bool = False
    timeout_pidfd_exit_observed: bool = False


def run_bounded(argv,*,timeout,namespace_parent=None):
    """Bounded fixed child runner with optional owned namespace-init pidfd.

    The direct bwrap monitor's group is not the detached namespace session.
    On timeout signal only an independently corroborated, live owned PID1
    through its pidfd. Otherwise kill only the original launcher group and
    HOLD; EOF alone or launcher -SIGKILL does not prove namespace drain.
    """
    info_r = info_w = None
    target = None
    monitor = None
    info_raw = bytearray()
    if namespace_parent is not None:
        require(argv[0] == "/usr/bin/bwrap" and "--info-fd" not in argv, "PROCESS")
        info_r, info_w = os.pipe2(os.O_CLOEXEC)
        argv = [argv[0], "--info-fd", str(info_w), *argv[1:]]
    try:
        proc = subprocess.Popen(argv,cwd="/",env=dict(CLEAN_ENV),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,close_fds=True,start_new_session=True,
            pass_fds=() if info_w is None else (info_w,))
    except BaseException:
        if info_r is not None: os.close(info_r)
        raise
    finally:
        if info_w is not None: os.close(info_w)
    data={"stdout":bytearray(),"stderr":bytearray()}
    over=set()
    timed=False
    eof=False
    verified=False
    signalled=False
    pidfd_exit=False
    deadline=time.monotonic()+timeout
    def kill_group():
        # Never signal a recycled group after Popen has reaped its leader.
        if proc.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid,signal.SIGKILL)
    def signal_target():
        nonlocal verified, signalled
        if target is None or signalled:
            return
        try:
            _signal_namespace_target(target,proc,namespace_parent)
            verified=signalled=True
        except (Hold, OSError, ValueError, AttributeError):
            pass
    try:
        if info_r is not None:
            with suppress(Hold,OSError,ValueError,AttributeError):
                monitor=_proc_identity(proc.pid)
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout,selectors.EVENT_READ,"stdout")
            sel.register(proc.stderr,selectors.EVENT_READ,"stderr")
            if info_r is not None:
                sel.register(info_r,selectors.EVENT_READ,"info")
            while sel.get_map() or proc.poll() is None or (signalled and not pidfd_exit):
                if signalled:
                    pidfd_exit=_pidfd_ready(target.fd)
                remaining=deadline-time.monotonic()
                if remaining<=0:
                    if timed:
                        break
                    timed=True
                    signal_target()
                    if not signalled:
                        kill_group()
                    deadline=time.monotonic()+CLEANUP_TIMEOUT
                    continue
                for key,_ in sel.select(min(0.05,remaining)):
                    fd=key.fd
                    chunk=os.read(fd,MAX_OUTPUT)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        if key.data=="info" and monitor is not None and "info" not in over:
                            with suppress(Hold,OSError,ValueError,AttributeError):
                                target=_bind_namespace_target(bytes(info_raw),proc,monitor,namespace_parent)
                        continue
                    dest=info_raw if key.data=="info" else data[key.data]
                    available=MAX_OUTPUT-len(dest)
                    if len(chunk)>available:
                        over.add(key.data)
                    dest.extend(chunk[:available])
            # Require EOF on all registered pipes, not just the info fd.
            eof=not sel.get_map()
        if proc.poll() is None:
            kill_group()
        code=proc.wait(timeout=CLEANUP_TIMEOUT)
        if signalled:
            pidfd_exit=_pidfd_ready(target.fd)
        return Execution(code, None if "stdout" in over else bytes(data["stdout"]),
                         None if "stderr" in over else bytes(data["stderr"]),timed,eof,
                         verified,signalled,pidfd_exit)
    except BaseException:
        signal_target()
        kill_group()
        with suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=CLEANUP_TIMEOUT)
        raise
    finally:
        if target is not None: os.close(target.fd)
        if info_r is not None: os.close(info_r)
        proc.stdout.close()
        proc.stderr.close()


def execute_fixed(stage,parent,ids):
    return run_bounded(command(stage,parent,ids),timeout=PROBE_TIMEOUT,namespace_parent=parent)


def result_category(stage,result):
    require(type(result) is Execution and type(result.code) is int and
            type(result.timed_out) is type(result.eof) is bool and
            all(type(value) is bool for value in (result.timeout_identity_verified,
                result.timeout_signal_sent,result.timeout_pidfd_exit_observed)),"PROCESS")
    if not result.eof:
        return "PIPE_DRAIN_UNVERIFIED"
    if result.stdout is None or result.stderr is None:
        return "OUTPUT_BOUND_EXCEEDED"
    if stage=="timeout":
        return ("TIMEOUT_KERNEL_DRAIN_OBSERVED" if result.code==128+signal.SIGKILL and result.timed_out
                and result.timeout_identity_verified and result.timeout_signal_sent
                and result.timeout_pidfd_exit_observed and result.stdout==STRICT_MARKER+DAEMON_MARKER and result.stderr==b""
                else "TIMEOUT_DRAIN_UNVERIFIED")
    if result.timed_out:
        return "UNEXPECTED_TIMEOUT"
    if result.code!=0:
        category=CHECK_CODES.get(result.code) if result.stderr==b"" else None
        category=category or namespace._probe_category(result.code,result.stderr)
        return category if -128<=result.code<=255 else "UNKNOWN"
    expected=TRANSITION_MARKER if stage=="transition" else STRICT_MARKER+DAEMON_MARKER
    if result.stdout!=expected or result.stderr!=b"":
        return "FIXED_MARKER_UNVERIFIED"
    return "TRANSITION_STACK_OBSERVED" if stage=="transition" else "PID1_DRAIN_OBSERVED"


def base_report():
    return {"schema":SCHEMA,"state":"DIRECT_NAMESPACE_OBSERVATION_ONLY_HOLD",
        "reason":"OBSERVATION_UNAVAILABLE","provider_release":dict(PROVIDER_RELEASE),
        "provider_pinset_sha256":digest({"release":PROVIDER_RELEASE,"files":PROVIDER_FILES,
                                          "packages":PROVIDER_PACKAGES}),
        "stage_results":{},"stage_observations":{},
        "host_settings_observation_scope":["apparmor_enabled","apparmor_restrict_unprivileged_userns","user.max_user_namespaces"],
        **BOARD}


def observe(env):
    report=base_report()
    try:
        info=context(env)
        ids=verify_outer_identity()
        tree,workflow=checkout(info["source_sha"])
        report.update({**info,"source_tree":tree,"workflow_sha256":workflow})
        original=host_snapshot(env)
        report.update({k:original[k] for k in ("image","system_python","apparmor_enabled",
                                               "restrict_unprivileged_userns","parent_profile_category",
                                               "loaded_profile_names")})
        report["provider_file_snapshot_sha256"]=digest(original["files"])
        parent=parent_namespaces()
        for stage,green in (("transition","TRANSITION_STACK_OBSERVED"),
                            ("drain","PID1_DRAIN_OBSERVED"),
                            ("timeout","TIMEOUT_KERNEL_DRAIN_OBSERVED")):
            if stage!="transition":
                require(original["host_userns_limit"] is not None,"DRAIN_PRECONDITION")
            report["provider_pre_post_match"]=report["host_settings_unchanged_observed"]=False
            require(host_snapshot(env)==original,"PROVIDER_IDENTITY")
            require(parent_namespaces()==parent,"PARENT_NAMESPACE")
            report["namespace_launch_requested"]=True
            result=execute_fixed(stage,parent,ids)
            report["namespace_execution_attempted"]=True
            category=result_category(stage,result)
            report["stage_results"][stage]=category
            report["stage_observations"][stage]={"exit_code":result.code if -128<=result.code<=255 else None,
                "timed_out":result.timed_out,"pipe_eof_observed":result.eof,
                "timeout_identity_verified":result.timeout_identity_verified,
                "timeout_signal_sent":result.timeout_signal_sent,
                "timeout_pidfd_exit_observed":result.timeout_pidfd_exit_observed}
            # Independently reobserve fixed bytes/host state after every
            # subprocess, even a red one, before accepting any observation.
            require(host_snapshot(env)==original,"PROVIDER_IDENTITY")
            require(parent_namespaces()==parent,"PARENT_NAMESPACE")
            report["provider_pre_post_match"]=True
            report["host_settings_unchanged_observed"]=original["host_userns_limit"] is not None
            require(category==green,"PROBE_FAILED")
            if stage=="transition":
                report["loaded_enforcing_transition"]="OBSERVED"
                report["child_profile_category"]="BWRAP_UNPRIV_BWRAP_ENFORCE"
                report["five_namespaces_distinct_observed"]=True
                report["pid1_nonroot_caps_nnp_observed"]=True
                report["four_capability_sets_zero_observed"]=True
                report["loopback_only_ipv4_routes_absent_observed"]=True
            elif stage=="drain":
                report["descendant_drain_observed"]=True
                report["nested_userns_denied_observed"]=True
            else:
                report["timeout_drain_observed"]=True
        report["namespace_capability"]="INERT_KERNEL_OBSERVED_ONLY"
        report["reason"]="INERT_PROBES_OBSERVED"
    except Exception as error:
        code=str(error) if isinstance(error,Hold) else ""
        report["reason"]=code if code in REASONS else "OBSERVATION_UNAVAILABLE"
    return report


def main(argv=None,env=None):
    args=sys.argv[1:] if argv is None else argv
    result=observe(dict(os.environ) if env is None else env) if not args else {**base_report(),"reason":"ARGUMENTS"}
    encoded=json.dumps(result,sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(encoded)>MAX_RECEIPT:
        encoded=json.dumps({**base_report(),"reason":"RECEIPT_BOUND"},sort_keys=True,separators=(",",":"))
    print(encoded)
    return HOLD


if __name__=="__main__":
    raise SystemExit(main())

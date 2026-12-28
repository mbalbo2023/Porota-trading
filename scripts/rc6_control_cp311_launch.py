"""Explicit CP311 namespace launch contract; no launcher execution here.

The held orchestrator verifies the independent private root inventory, wheel
bytes/closure, and binding before/after the role. This module supplies the
only proposed CP311 interpreter/tail and startup guards. It does not discover
or run an ambient interpreter, build bubblewrap flags, authenticate a runtime
adapter, certify dynamic linkage/custody, or authorize release.

Integration hook (not activated): runner strict _run_pytest receives a
CP311LaunchProfile; namespace.command keeps its exact system mounts, tool
pins, overlap checks, kernel CHECK, PID drain and output sealing. In explicit
profile mode omit the ambient sys.prefix/sys.executable mounts, include
profile.readonly_root as a readonly and overlap-checked mount plus its
python subtree bound at the exact compiled prefix.  No ambient /opt bind. Use
profile.python_argv(CHECK, _BOOTSTRAP, parent JSON, existing runner args) after
setpriv --no-new-privs. No fallback in explicit mode. The future per-phase
hook passes the profile through every collect/execute launch, and returns its
actual runner receipt with role_job_id, runtime_binding_sha256 and
cp311_launch_contract_sha256. This module does not manufacture those fields.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import stat

# Exact source constants from 12a57e176fe8c3b68d11016a528058840838e2ba.
# No duplicated namespace flags, CHECK or runner bootstrap. If either source
# changes the contract must be separately reviewed, not silently rebaselined.
NAMESPACE_CHECK_SHA256 = "648a8961306a818f59a2a0773d1d696f2e8cb4cefa4b8047542d01d2492a6cfd"
RUNNER_BOOTSTRAP_SHA256 = "2edca7a622b30a555dd72c3f6892693e64ed9f99f4cf2054d29a40a0fdae57b1"
FLAGS = ("-I", "-S", "-B")
# Observed exact Ubuntu 24.04 asset and reviewed upstream builder contract.
# These are held launch coordinates, NOT independently approved provenance.
COMPILED_PREFIX = Path("/opt/hostedtoolcache/Python/3.11.18/x64")
LIBPYTHON = Path("lib/libpython3.11.so.1.0")
MAX_LIBRARY_BYTES = 128*1024*1024
MAX_MAP_BYTES = 2*1024*1024
SHA = re.compile(r"[a-f0-9]{64}")
NAMESPACE_NAMES = {"pid", "net", "ipc", "mnt", "user"}
NON_AUTHORITY = ("release_authority", "automatic_go", "artifact_admission",
                 "runtime_authority", "physical_custody_certified")


class LaunchHold(ValueError):
    """Fixed local reason only."""


def require(ok, reason):
    if not ok:
        raise LaunchHold("CONTROL_CP311_LAUNCH_" + reason)


def _sha(value):
    return type(value) is str and SHA.fullmatch(value) is not None and value != "0"*64


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _own(info):
    return info.st_uid == os.geteuid() and info.st_gid == os.getegid()


def _safe_node(path, directory):
    info = path.lstat()
    require(path.resolve(strict=True) == path and _own(info) and not info.st_mode & 0o7022,
            "RUNTIME_PATH")
    if directory:
        require(stat.S_ISDIR(info.st_mode) and info.st_mode & 0o500 == 0o500, "RUNTIME_DIRECTORY")
    else:
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_mode & 0o500 == 0o500
                and 0 < info.st_size <= 128*1024*1024, "RUNTIME_EXECUTABLE")


def _verify_root(root):
    require(root.is_absolute() and root.resolve(strict=True) == root and root != Path("/"), "RUNTIME_ROOT")
    _safe_node(root, True)
    require(stat.S_IMODE(root.lstat().st_mode) == 0o700, "RUNTIME_PRIVATE")
    for name in ("python", "python/bin", "python/lib", "python/lib/python3.11",
                 "python/lib/python3.11/lib-dynload", "site"):
        _safe_node(root/name, True)
    _safe_node(root/"python/bin/python3.11", False)
    require(root != COMPILED_PREFIX and root not in COMPILED_PREFIX.parents
            and COMPILED_PREFIX not in root.parents, "COMPILED_PREFIX_OVERLAP")


def _library_digest(root):
    # The orchestration has already verified the full independent inventory
    # before providing the runtime binding; this local comparison binds the
    # expected loaded library to that private source, not external approval.
    path = root/"python"/LIBPYTHON
    before = path.lstat()
    require(path.resolve(strict=True) == path and _own(before)
            and stat.S_ISREG(before.st_mode) and before.st_nlink == 1
            and not before.st_mode & 0o7022 and before.st_mode & 0o400
            and 0 < before.st_size <= MAX_LIBRARY_BYTES, "LIBPYTHON_SOURCE")
    def identity(info):
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        require(identity(os.fstat(stream.fileno())) == identity(before), "LIBPYTHON_SOURCE_DRIFT")
        digest = hashlib.sha256()
        count = 0
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            count += len(chunk)
            require(count <= before.st_size, "LIBPYTHON_SOURCE_DRIFT")
            digest.update(chunk)
        require(count == before.st_size and identity(os.fstat(stream.fileno())) == identity(before)
                and identity(path.lstat()) == identity(before), "LIBPYTHON_SOURCE_DRIFT")
    return digest.hexdigest()


def _unique(items):
    value = {}
    for key, item in items:
        require(key not in value, "NAMESPACE_PARENT")
        value[key] = item
    return value


@dataclass(frozen=True)
class CP311LaunchProfile:
    runtime_root: Path
    runtime_binding_sha256: str
    libpython_sha256: str = field(init=False)

    def __post_init__(self):
        try:
            require(_sha(self.runtime_binding_sha256), "RUNTIME_BINDING")
            root = Path(self.runtime_root).absolute()
            _verify_root(root)
            object.__setattr__(self, "runtime_root", root)
            object.__setattr__(self, "libpython_sha256", _library_digest(root))
        except LaunchHold:
            raise
        except (OSError, ValueError, TypeError):
            raise LaunchHold("CONTROL_CP311_LAUNCH_RUNTIME_UNAVAILABLE") from None

    @property
    def readonly_root(self):
        return self.runtime_root

    @property
    def python_source(self):
        return self.runtime_root/"python"

    @property
    def python_prefix(self):
        return COMPILED_PREFIX

    @property
    def private_libpython(self):
        return self.python_source/LIBPYTHON

    @property
    def mapped_libpython(self):
        return self.python_prefix/LIBPYTHON

    @property
    def executable(self):
        return self.python_prefix/"bin/python3.11"

    @property
    def site_overlay(self):
        return self.runtime_root/"site"

    @property
    def stdlib_paths(self):
        return tuple(str(self.python_prefix/name) for name in
                     ("lib/python311.zip", "lib/python3.11", "lib/python3.11/lib-dynload"))

    @property
    def startup_guard(self):
        # Builtin sys only, BEFORE the namespace CHECK imports json/os.
        # All literals use repr; no input is interpolated as executable code.
        return f"""
import sys as _rc6_sys
_rc6_prefix = {str(self.python_prefix)!r}
_rc6_executable = {str(self.executable)!r}
_rc6_stdlib = {list(self.stdlib_paths)!r}
if (tuple(_rc6_sys.version_info[:3]) != (3, 11, 18)
        or _rc6_sys.version_info.releaselevel != 'final' or _rc6_sys.version_info.serial != 0
        or _rc6_sys.implementation.name != 'cpython' or _rc6_sys.implementation.cache_tag != 'cpython-311'
        or _rc6_sys.implementation._multiarch != 'x86_64-linux-gnu'
        or _rc6_sys.platform != 'linux' or _rc6_sys.maxsize != 2**63-1 or _rc6_sys.byteorder != 'little'
        or any(getattr(_rc6_sys.flags, name) != 1 for name in
               ('isolated','no_site','dont_write_bytecode','ignore_environment','no_user_site'))
        or _rc6_sys.flags.safe_path is not True
        or _rc6_sys.executable != _rc6_executable or _rc6_sys._base_executable != _rc6_executable
        or any(getattr(_rc6_sys,name) != _rc6_prefix for name in
               ('prefix','base_prefix','exec_prefix','base_exec_prefix'))
        or _rc6_sys.path != _rc6_stdlib
        or any(name in _rc6_sys.modules for name in ('site','sitecustomize','usercustomize','pytest','_pytest','pip','packaging'))):
    raise SystemExit(87)
for _rc6_module in tuple(_rc6_sys.modules.values()):
    _rc6_file = getattr(_rc6_module,'__file__',None)
    if _rc6_file is not None and (not isinstance(_rc6_file,str)
            or not _rc6_file.startswith(_rc6_prefix+'/') or '..' in _rc6_file.split('/')):
        raise SystemExit(87)
"""

    @property
    def overlay_guard(self):
        # Only after the exact existing namespace CHECK. Readonly is an
        # in-namespace observation, not a host/kernel or custody certification.
        return f"""
import os as _rc6_os
import sysconfig as _rc6_sysconfig
import hashlib as _rc6_hashlib
_rc6_root = {str(self.runtime_root)!r}
_rc6_overlay = {str(self.site_overlay)!r}
_rc6_library = {str(self.mapped_libpython)!r}
_rc6_private_library = {str(self.private_libpython)!r}
if (_rc6_sys.path != _rc6_stdlib or _rc6_os.path.realpath(_rc6_executable) != _rc6_executable
        or _rc6_os.path.realpath(_rc6_root) != _rc6_root or _rc6_os.path.realpath(_rc6_overlay) != _rc6_overlay
        or not all(_rc6_os.statvfs(path).f_flag & _rc6_os.ST_RDONLY
                   for path in (_rc6_root,_rc6_prefix,_rc6_overlay))
        or _rc6_os.environ.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD') != '1'
        or any(name.startswith(('PYTHON','LD_','DYLD_','PIP_','CONDA_'))
               or name in ('VIRTUAL_ENV','__PYVENV_LAUNCHER__') for name in _rc6_os.environ)
        or _rc6_sysconfig.get_platform() != 'linux-x86_64'
        or _rc6_sysconfig.get_config_var('SOABI') != 'cpython-311-x86_64-linux-gnu'
        or _rc6_sysconfig.get_config_var('EXT_SUFFIX') != '.cpython-311-x86_64-linux-gnu.so'
        or _rc6_sysconfig.get_config_var('MULTIARCH') != 'x86_64-linux-gnu'):
    raise SystemExit(88)
# Read the kernel mappings before overlay/candidate code. Require the exact
# libpython SONAME path, private source inode, and measured file content.
# A successful local check does not authenticate system library provenance.
def _rc6_file_identity(_rc6_st):
    return (_rc6_st.st_dev,_rc6_st.st_ino,_rc6_st.st_size,_rc6_st.st_mtime_ns,_rc6_st.st_ctime_ns)
_rc6_lib_stat = _rc6_os.stat(_rc6_library,follow_symlinks=False)
if (_rc6_os.path.realpath(_rc6_library) != _rc6_library
        or _rc6_file_identity(_rc6_lib_stat) != _rc6_file_identity(_rc6_os.stat(_rc6_private_library,follow_symlinks=False))
        or not 0 < _rc6_lib_stat.st_size <= {MAX_LIBRARY_BYTES}):
    raise SystemExit(90)
_rc6_lib_hash = _rc6_hashlib.sha256()
_rc6_lib_count = 0
with open(_rc6_library,'rb') as _rc6_handle:
    if _rc6_file_identity(_rc6_os.fstat(_rc6_handle.fileno())) != _rc6_file_identity(_rc6_lib_stat):
        raise SystemExit(90)
    while True:
        _rc6_chunk = _rc6_handle.read(65536)
        if not _rc6_chunk:
            break
        _rc6_lib_count += len(_rc6_chunk)
        if _rc6_lib_count > _rc6_lib_stat.st_size:
            raise SystemExit(90)
        _rc6_lib_hash.update(_rc6_chunk)
    if _rc6_file_identity(_rc6_os.fstat(_rc6_handle.fileno())) != _rc6_file_identity(_rc6_lib_stat):
        raise SystemExit(90)
if (_rc6_lib_count != _rc6_lib_stat.st_size or _rc6_lib_hash.hexdigest() != {self.libpython_sha256!r}):
    raise SystemExit(90)
with open('/proc/self/maps','rb') as _rc6_handle:
    _rc6_maps = _rc6_handle.read({MAX_MAP_BYTES}+1)
if not _rc6_maps or len(_rc6_maps) > {MAX_MAP_BYTES}:
    raise SystemExit(90)
_rc6_mapping_found = False
for _rc6_line in _rc6_maps.splitlines():
    _rc6_parts = _rc6_line.split(None,5)
    if len(_rc6_parts) != 6 or not _rc6_parts[5].rsplit(b'/',1)[-1].startswith(b'libpython'):
        continue
    if (_rc6_parts[5] != _rc6_library.encode('ascii')
            or int(_rc6_parts[4]) != _rc6_lib_stat.st_ino
            or tuple(int(_rc6_dev,16) for _rc6_dev in _rc6_parts[3].split(b':'))
                != (_rc6_os.major(_rc6_lib_stat.st_dev),_rc6_os.minor(_rc6_lib_stat.st_dev))):
        raise SystemExit(90)
    _rc6_mapping_found = True
if not _rc6_mapping_found:
    raise SystemExit(90)
# stdlib stays first. Direct append, not site.addsitedir: no .pth processing.
_rc6_sys.path.append(_rc6_overlay)
import pytest as _rc6_pytest
import _pytest as _rc6_pytest_internal
for _rc6_module,_rc6_name in ((_rc6_pytest,'pytest'),(_rc6_pytest_internal,'_pytest')):
    _rc6_file = _rc6_overlay+'/'+_rc6_name+'/__init__.py'
    if (getattr(_rc6_module,'__file__',None) != _rc6_file
            or _rc6_os.path.realpath(_rc6_file) != _rc6_file or not _rc6_os.path.isfile(_rc6_file)):
        raise SystemExit(89)
if _rc6_sys.path != _rc6_stdlib+[_rc6_overlay]:
    raise SystemExit(89)
for _rc6_module in tuple(_rc6_sys.modules.values()):
    _rc6_file = getattr(_rc6_module,'__file__',None)
    if _rc6_file is not None and (not isinstance(_rc6_file,str)
            or not _rc6_file.startswith((_rc6_prefix+'/',_rc6_overlay+'/')) or '..' in _rc6_file.split('/')):
        raise SystemExit(89)
"""

    @property
    def contract_sha256(self):
        value = {"schema":"rc6.cp311-launch-contract.v2","runtime_binding_sha256":self.runtime_binding_sha256,
                 "readonly_root":str(self.readonly_root),"executable":str(self.executable),"flags":FLAGS,
                 "python_source":str(self.python_source),"compiled_prefix":str(self.python_prefix),
                 "local_libpython_sha256":self.libpython_sha256,
                 "namespace_check_sha256":NAMESPACE_CHECK_SHA256,"runner_bootstrap_sha256":RUNNER_BOOTSTRAP_SHA256,
                 "startup_guard_sha256":_digest(self.startup_guard.encode()),
                 "overlay_guard_sha256":_digest(self.overlay_guard.encode())}
        return _digest(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode())

    def python_argv(self, *, namespace_check, runner_bootstrap, parent_namespace_json, runner_args):
        """Only the interpreter tail; use the existing namespace command."""
        try:
            _verify_root(self.runtime_root)
            require(_library_digest(self.runtime_root)==self.libpython_sha256, "LIBPYTHON_SOURCE_DRIFT")
            require(type(namespace_check) is str and _digest(namespace_check.encode()) == NAMESPACE_CHECK_SHA256
                    and type(runner_bootstrap) is str and _digest(runner_bootstrap.encode()) == RUNNER_BOOTSTRAP_SHA256,
                    "EXACT_BOOTSTRAP")
            require(type(parent_namespace_json) is str and 0 < len(parent_namespace_json) <= 4096, "NAMESPACE_PARENT")
            parent = json.loads(parent_namespace_json,object_pairs_hook=_unique)
            require(type(parent) is dict and set(parent) == NAMESPACE_NAMES
                    and all(type(value) is str and re.fullmatch(name+r":\[[1-9][0-9]{0,19}\]",value)
                            is not None for name,value in parent.items()), "NAMESPACE_PARENT")
            require(type(runner_args) in (list,tuple) and len(runner_args)==5
                    and all(type(arg) is str and "\0" not in arg and len(arg.encode())<120000 for arg in runner_args)
                    and sum(len(arg.encode()) for arg in runner_args)<150000
                    and runner_args[2] in {"HISTORICAL","CURRENT"}, "RUNNER_ARGUMENTS")
            code = self.startup_guard + namespace_check + self.overlay_guard + runner_bootstrap
            return [str(self.executable),*FLAGS,"-c",code,parent_namespace_json,*runner_args]
        except LaunchHold:
            raise
        except (OSError,ValueError,TypeError,UnicodeError):
            raise LaunchHold("CONTROL_CP311_LAUNCH_ARGUMENTS_UNAVAILABLE") from None


def make_runtime_adapter(phase_launcher):
    """Adapt the future explicit runner hook to held phase orchestration.

    The hook must intentionally accept launch_profile and both role fields.
    A matching synthetic hook result does not establish that a runtime was
    launched or drained. No hook or no actual receipt fields => HOLD.
    """
    import inspect
    try:
        require(callable(phase_launcher), "EXPLICIT_HOOK_REQUIRED")
        parameters = inspect.signature(phase_launcher).parameters
        require(all(name in parameters and parameters[name].kind in
                    (inspect.Parameter.POSITIONAL_OR_KEYWORD,inspect.Parameter.KEYWORD_ONLY)
                    for name in ("role","role_job_id","launch_profile")), "EXPLICIT_HOOK_REQUIRED")
    except LaunchHold:
        raise
    except (TypeError,ValueError):
        raise LaunchHold("CONTROL_CP311_LAUNCH_EXPLICIT_HOOK_REQUIRED") from None

    def adapter(*,role,role_job_id,runtime_root,runtime_binding_sha256,**runner_args):
        try:
            require(role in {"COLLECT","EXECUTE"} and type(role_job_id) is int
                    and 0<role_job_id<10**19, "ROLE")
            pins = runner_args.get("namespace_tool_pins")
            require(type(pins) is dict and set(pins)=={"unshare","bwrap","setpriv"}
                    and all(_sha(pin) for pin in pins.values()), "NAMESPACE_PINS")
            profile = CP311LaunchProfile(runtime_root,runtime_binding_sha256)
            result = phase_launcher(role=role,role_job_id=role_job_id,launch_profile=profile,**runner_args)
            require(type(result) is dict and result.get("status") ==
                    ("LOCAL_CONTROL_COLLECTION_SEAL_ONLY" if role=="COLLECT" else "LOCAL_PARTITION_EVIDENCE_MATCH_ONLY")
                    and type(result.get("role_job_id")) is int and result["role_job_id"]==role_job_id
                    and result.get("runtime_binding_sha256")==profile.runtime_binding_sha256
                    and result.get("cp311_launch_contract_sha256")==profile.contract_sha256
                    and result.get("namespace_drain_observed") is True and result.get("isolated_output_sealed") is True
                    and result.get("trusted_provenance")=="NO_VERIFICADO"
                    and all(result.get(key) is False for key in NON_AUTHORITY), "HOOK_RECEIPT")
            # Never attach self-asserted runtime/role/contract fields here.
            return result
        except LaunchHold:
            raise
        except Exception:
            raise LaunchHold("CONTROL_CP311_LAUNCH_HOOK_UNAVAILABLE") from None
    return adapter

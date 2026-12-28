"""Read-only Ubuntu 26.04 hosted stock capability observation; never authorize.

No subprocess, namespace tool invocation, network acquisition, policy loading
or settings changes. Package database membership and on-disk digests do not
authenticate a package, policy bytes loaded in the kernel, or a transition.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from scripts import rc6_runner_apparmor_observation as apparmor
from scripts.rc6_hosted_toolchain_measurement import MeasurementHold, context

PACKAGES = ("apparmor", "apparmor-profiles", "bubblewrap", "util-linux", "python3.14-minimal")
PROFILE_PACKAGES = {
    "/etc/apparmor.d/bwrap": "apparmor",
    "/etc/apparmor.d/bwrap-userns-restrict": "apparmor",
    "/usr/share/apparmor/extra-profiles/bwrap-userns-restrict": "apparmor-profiles",
}
TOOL_PACKAGES = {
    "/usr/bin/bwrap": "bubblewrap", "/usr/bin/unshare": "util-linux",
    "/usr/bin/setpriv": "util-linux", "/usr/bin/python3.14": "python3.14-minimal",
}
MEMBERS = {**PROFILE_PACKAGES, **TOOL_PACKAGES}
OS_RELEASE = "/usr/lib/os-release"
PACKAGE_STATUS = "/var/lib/dpkg/status"
PACKAGE_LISTS = {name: (f"/var/lib/dpkg/info/{name}.list",
                        f"/var/lib/dpkg/info/{name}:amd64.list") for name in PACKAGES}
FILE_BOUNDS = {
    OS_RELEASE: 8192, PACKAGE_STATUS: 32*1024*1024,
    **{path: 64*1024 for path in PROFILE_PACKAGES},
    **{path: 16*1024*1024 for path in TOOL_PACKAGES},
    **{path: 4*1024*1024 for names in PACKAGE_LISTS.values() for path in names},
}
FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
FINGERPRINT = ("st_dev", "st_ino", "st_size", "st_uid", "st_gid", "st_mode", "st_nlink",
               "st_mtime_ns", "st_ctime_ns")
ENV_KEYS = frozenset({
    "GITHUB_ACTIONS", "RUNNER_ENVIRONMENT", "RUNNER_OS", "RUNNER_ARCH",
    "GITHUB_REPOSITORY", "GITHUB_REPOSITORY_ID", "GITHUB_REF", "GITHUB_REF_PROTECTED",
    "GITHUB_EVENT_NAME", "GITHUB_RUN_ATTEMPT", "GITHUB_SHA", "GITHUB_WORKFLOW_SHA",
    "GITHUB_RUN_ID", "ImageOS", "ImageVersion", "LC_ALL", "LC_CTYPE", "LANG",
})
SCHEMA = "rc6.runner.resolute-capability-observation.v1"


def _fingerprint(info):
    return tuple(getattr(info, key) for key in FINGERPRINT)


def _safe_directory(fd):
    info = os.fstat(fd)
    return stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def _fixed_file(path, *, content=True):
    """Only exact fixed filesystem coordinates; no symlink/trust inference."""
    def failed(state):
        return {"state": state}, None
    if type(path) is not str or path not in FILE_BOUNDS:
        return failed("UNAVAILABLE")
    limit = FILE_BOUNDS[path]
    target = Path(path)
    parent = None
    try:
        parent = os.open("/", FLAGS | os.O_DIRECTORY)
        if not _safe_directory(parent):
            return failed("UNSAFE")
        for part in target.parts[1:-1]:
            next_fd = os.open(part, FLAGS | os.O_DIRECTORY, dir_fd=parent)
            os.close(parent)
            parent = next_fd
            if not _safe_directory(parent):
                return failed("UNSAFE")
        with os.fdopen(os.open(target.name, FLAGS, dir_fd=parent), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or info.st_mode & 0o6022 or (path in TOOL_PACKAGES and not info.st_mode & 0o100)):
                return failed("UNSAFE")
            if not 0 < info.st_size <= limit:
                return failed("INVALID")
            raw = stream.read(limit+1)
            if (len(raw) != info.st_size or _fingerprint(info) != _fingerprint(os.fstat(stream.fileno()))
                    or _fingerprint(info) != _fingerprint(os.stat(target.name, dir_fd=parent, follow_symlinks=False))):
                return failed("INVALID")
            observed = {"state": "FILESYSTEM_OBSERVED_ONLY", "owner_uid": 0, "size": len(raw),
                        "mode": format(stat.S_IMODE(info.st_mode),"04o"), "sha256": hashlib.sha256(raw).hexdigest()}
            return observed, raw if content else None
    except FileNotFoundError:
        return failed("ABSENT")
    except OSError as error:
        return failed("UNSAFE" if error.errno in {errno.ELOOP, errno.ENOTDIR} else "UNAVAILABLE")
    finally:
        if parent is not None:
            os.close(parent)


def _image(raw, env):
    os_release = "UNAVAILABLE" if raw is None else "UNVERIFIED"
    if raw is not None:
        fields = {}
        for line in raw.splitlines():
            key, sep, value = line.partition(b"=")
            if sep and key in {b"ID", b"VERSION_ID", b"VERSION_CODENAME"}:
                if key in fields:
                    break
                fields[key] = value[1:-1] if value.startswith(b'"') and value.endswith(b'"') else value
        else:
            if fields == {b"ID": b"ubuntu", b"VERSION_ID": b"26.04", b"VERSION_CODENAME": b"resolute"}:
                os_release = "UBUNTU_26_04_RESOLUTE"
    version = env.get("ImageVersion","")
    return {"os_release": os_release, "image_os": "UBUNTU26" if env.get("ImageOS") == "ubuntu26" else "UNVERIFIED",
            "image_version": version if type(version) is str and re.fullmatch(r"[0-9]{8}\.[0-9]{1,5}\.[0-9]{1,5}", version)
            else "UNVERIFIED"}


def _system_python():
    version = sys.version_info
    if (sys.executable == "/usr/bin/python3.14" and sys.implementation.name == "cpython"
            and version[:2] == (3,14) and 0 <= version.micro <= 999
            and version.releaselevel == "final" and os.uname().machine == "x86_64"):
        return {"state": "SYSTEM_PYTHON_OBSERVED_ONLY", "version": f"3.14.{version.micro}"}
    return {"state": "UNVERIFIED", "version": None}


def _packages(raw):
    results = {name: {"state": "UNAVAILABLE" if raw is None else "NOT_LISTED"} for name in PACKAGES}
    if raw is None:
        return results
    names = {name.encode("ascii"): name for name in PACKAGES}
    selected = {b"Package", b"Status", b"Version", b"Architecture"}
    paragraphs = raw.split(b"\n\n",50001)
    if len(paragraphs) > 50001:
        return {name: {"state":"INVALID"} for name in PACKAGES}
    for paragraph in paragraphs:
        fields = {}
        duplicate = False
        targets = set()
        for line in paragraph.splitlines():
            key, sep, value = line.partition(b": ")
            if not sep or key not in selected:
                continue
            if key in fields:
                duplicate = True
            fields[key] = value
            if key == b"Package" and value in names:
                targets.add(names[value])
        if not targets:
            continue
        if len(targets) != 1:
            for target in targets:
                results[target] = {"state":"INVALID"}
            continue
        target = next(iter(targets))
        if results[target]["state"] != "NOT_LISTED":
            results[target] = {"state": "AMBIGUOUS"}
        elif duplicate or fields.keys() != selected or fields.get(b"Package") != target.encode("ascii"):
            results[target] = {"state": "INVALID"}
        elif fields[b"Status"] != b"install ok installed":
            results[target] = {"state": "NOT_INSTALLED"}
        elif (fields[b"Architecture"] not in {b"amd64", b"all"}
              or re.fullmatch(rb"[0-9][A-Za-z0-9.+:~_-]{0,127}",fields[b"Version"]) is None):
            results[target] = {"state": "INVALID"}
        else:
            results[target] = {"state": "INSTALLED_DB_OBSERVED_ONLY", "architecture": fields[b"Architecture"].decode("ascii"),
                               "version": fields[b"Version"].decode("ascii")}
    return results


def _membership(package_states):
    listing = {}
    for name in PACKAGES:
        if package_states[name]["state"] != "INSTALLED_DB_OBSERVED_ONLY":
            listing[name] = (package_states[name]["state"], None)
            continue
        candidates = [_fixed_file(path) for path in PACKAGE_LISTS[name]]
        present = [raw for info,raw in candidates if info["state"] == "FILESYSTEM_OBSERVED_ONLY"]
        absent = sum(info["state"] == "ABSENT" for info,_ in candidates)
        if len(present) == 1 and absent == 1:
            listing[name] = ("OBSERVED", set(present[0].splitlines()))
        elif len(present) > 1:
            listing[name] = ("AMBIGUOUS", None)
        else:
            listing[name] = ("UNAVAILABLE", None)
    result = {}
    for path, package in MEMBERS.items():
        state, paths = listing[package]
        result[path] = ("LISTED" if path.encode("ascii") in paths else "NOT_LISTED") if state == "OBSERVED" else state
    return result


def observe(env):
    report = {"schema": SCHEMA, "state": "RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD",
              "loaded_policy_byte_identity":"NO_VERIFICADO", "loaded_enforcing_transition":"NO_VERIFICADO",
              "package_provenance":"NO_VERIFICADO", "namespace_capability":"NO_VERIFICADO",
              "runtime":"NO_VERIFICADO", "syscall_root_cause":"NO_VERIFICADO",
              "namespace_execution_attempted":False, "automatic_go":False, "release_authority":False}
    try:
        if set(env) - ENV_KEYS or os.geteuid() == 0:
            raise MeasurementHold("CONTEXT")
        report.update(context(env))
    except (MeasurementHold, TypeError, AttributeError):
        return {**report, "reason":"CONTEXT"}
    try:
        _, release = _fixed_file(OS_RELEASE)
        _, status = _fixed_file(PACKAGE_STATUS)
        packages = _packages(status)
        report.update({
            "image":_image(release,env), "system_python":_system_python(), "packages":packages,
            "files":{path:_fixed_file(path,content=False)[0] for path in MEMBERS},
            "expected_package_map":dict(MEMBERS), "package_membership":_membership(packages),
            "apparmor_enabled":apparmor._scalar(apparmor._read_kernel(apparmor.ENABLED,16), {b"Y":"YES",b"N":"NO"}),
            "restrict_unprivileged_userns":apparmor._scalar(apparmor._read_kernel(apparmor.RESTRICTED,16), {b"1":"YES",b"0":"NO"}),
            "process_profile_category":apparmor._label(apparmor._read_kernel(apparmor.PROCESS_LABEL,4096)),
            "loaded_profile_names":apparmor._loaded_profiles(apparmor._read_kernel(apparmor.LOADED,apparmor.MAX_LOADED)),
        })
        return {**report,"reason":"OBSERVATION_ONLY"}
    except Exception:
        return {**report,"reason":"OBSERVATION_UNAVAILABLE"}


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    # The program only receives the workflow's explicit sterile environment
    # and writes a fixed bounded JSON receipt to stdout, not to a supplied path.
    if args:
        print(json.dumps({"schema":SCHEMA,"state":"RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD",
                          "reason":"INVALID_ARGUMENTS","automatic_go":False,"release_authority":False}))
    else:
        print(json.dumps(observe(dict(os.environ)),sort_keys=True,separators=(",",":")))
    return 79


if __name__ == "__main__":
    raise SystemExit(main())

"""Static private CP311 root/overlay byte comparison; no install or execution.

The expected inventory and asset digests must originate independently of the
tree being checked. No production pin is embedded or inferred from a measured
tree. The verified profile is deliberately a separate Python baseline and
an exact, unpacked nine-wheel site overlay, not arbitrary pip installations.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import stat
import struct
import zipfile

from scripts import rc6_control_ci_wheelhouse as wheelhouse

ABI = "cpython-311-x86_64-linux-gnu"
SCHEMA = "rc6.cp311-private-runtime-inventory.v1"
MAX_INVENTORY = 16 * 1024 * 1024
MAX_ENTRIES = 60000
MAX_RUNTIME_FILE = 128 * 1024 * 1024
MAX_RUNTIME_BYTES = 2 * 1024 * 1024 * 1024
MAX_REQUIREMENTS = 256
MAX_REQUIREMENT_BYTES = 2048
CHUNK = 64 * 1024
SHA = re.compile(r"[a-f0-9]{64}")
REQUIRED_RUNTIME = {
    "bin/python3.11", "include/python3.11/patchlevel.h", "lib/python3.11/os.py",
    "lib/python3.11/encodings/__init__.py", "lib/python3.11/importlib/__init__.py",
    "lib/python3.11/sysconfig.py",
    f"lib/python3.11/lib-dynload/_ssl.{ABI}.so",
    f"lib/python3.11/lib-dynload/_ctypes.{ABI}.so",
}
MARKER_ENV = {
    "implementation_name": "cpython", "implementation_version": wheelhouse.TARGET_PYTHON,
    "os_name": "posix", "platform_machine": "x86_64", "platform_python_implementation": "CPython",
    # Never use the verifier's host kernel as the target. Requirements using
    # these two unknown fields are refused before evaluating any marker.
    "platform_release": "", "platform_version": "", "platform_system": "Linux",
    "python_full_version": wheelhouse.TARGET_PYTHON, "python_version": "3.11",
    "sys_platform": "linux", "extra": "",
}


class RootHold(ValueError):
    """Fixed reason; no untrusted path, metadata or exception details."""


def require(ok, reason):
    if not ok:
        raise RootHold("CONTROL_PYTHON_ROOT_" + reason)


def _sha(value):
    return type(value) is str and SHA.fullmatch(value) is not None and value != "0" * 64


def _json_object(items):
    result = {}
    for key, value in items:
        require(key not in result, "INVENTORY_DUPLICATE")
        result[key] = value
    return result


def _json_constant(_value):
    raise RootHold("CONTROL_PYTHON_ROOT_INVENTORY_JSON")


def _path(name):
    return (wheelhouse._safe_member(name, False) and name.isascii()
            and len(name.split("/")) <= 32)


def _mode(value, directory=False):
    return (type(value) is int and 0 <= value <= 0o755 and not value & 0o022
            and value & (0o500 if directory else 0o400) == (0o500 if directory else 0o400))


def _parents(name):
    parts = name.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _link_path(name, target):
    require(type(target) is str and 0 < len(target) <= 512 and target.isascii()
            and not any(ord(c) < 32 or ord(c) == 127 for c in target)
            and not any(c in target for c in "\\:") and not target.startswith("/"), "LINK_TARGET")
    # Permit leading ../ only: never normalize an intermediate symlink plus
    # '..' and thereby misrepresent the kernel's path walk.
    parts = target.split("/")
    while parts and parts[0] == "..":
        parts.pop(0)
    require(parts and all(part not in {"", ".", ".."} for part in parts), "LINK_TARGET")
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
    require(_path(resolved), "LINK_TARGET")
    return resolved


def _inventory(raw, expected_inventory_sha256, expected_asset_sha256):
    require(_sha(expected_inventory_sha256) and _sha(expected_asset_sha256)
            and type(raw) is bytes and 0 < len(raw) <= MAX_INVENTORY
            and hashlib.sha256(raw).hexdigest() == expected_inventory_sha256, "INVENTORY_PIN")
    value = json.loads(raw, object_pairs_hook=_json_object, parse_constant=_json_constant)
    require(type(value) is dict and set(value) == {"schema", "python", "platform", "abi", "asset_sha256", "entries"}
            and value["schema"] == SCHEMA and value["python"] == wheelhouse.TARGET_PYTHON
            and value["platform"] == "linux-x86_64" and value["abi"] == ABI
            and value["asset_sha256"] == expected_asset_sha256, "INVENTORY_SCOPE")
    entries = value["entries"]
    require(type(entries) is dict and 0 < len(entries) <= MAX_ENTRIES and REQUIRED_RUNTIME <= entries.keys(),
            "INVENTORY_ENTRIES")
    total = 0
    for name, row in entries.items():
        require(_path(name) and type(row) is dict, "INVENTORY_ENTRY")
        kind = row.get("type")
        if kind == "dir":
            require(set(row) == {"type", "mode"} and _mode(row["mode"], True), "INVENTORY_DIR")
        elif kind == "file":
            require(set(row) == {"type", "mode", "size", "sha256"} and _mode(row["mode"])
                    and type(row["size"]) is int and 0 <= row["size"] <= MAX_RUNTIME_FILE
                    and _sha(row["sha256"]), "INVENTORY_FILE")
            total += row["size"]
            require(total <= MAX_RUNTIME_BYTES, "INVENTORY_TOTAL")
        elif kind == "link":
            require(set(row) == {"type", "target"}, "INVENTORY_LINK")
            _link_path(name, row["target"])
        else:
            require(False, "INVENTORY_KIND")
    for name, row in entries.items():
        require(all(parent in entries and entries[parent]["type"] == "dir" for parent in _parents(name)),
                "INVENTORY_ANCESTOR")
        if row["type"] == "link":
            seen = {name}
            target = _link_path(name, row["target"])
            while True:
                require(target not in seen and target in entries and len(seen) <= 32, "LINK_RESOLUTION")
                seen.add(target)
                item = entries[target]
                if item["type"] != "link":
                    break
                target = _link_path(target, item["target"])
    require(all(entries[name]["type"] == "file" for name in REQUIRED_RUNTIME)
            and entries["bin/python3.11"]["mode"] & 0o100, "RUNTIME_REQUIRED")
    return entries


def _elf_header(raw, size, executable=False):
    if len(raw) < 64 or raw[:7] != b"\x7fELF\x02\x01\x01":
        return False
    kind, machine, version = struct.unpack_from("<HHI", raw, 16)
    phoff = struct.unpack_from("<Q", raw, 32)[0]
    ehsize, phsize, phnum = struct.unpack_from("<HHH", raw, 52)
    return (kind in ({2, 3} if executable else {3}) and machine == 62 and version == 1
            and ehsize == 64 and phsize == 56 and 0 < phnum < 65535
            and phoff >= 64 and phoff + phsize * phnum <= size)


def _read_stream(file, size, limit, prefix_max=0):
    require(type(size) is int and 0 <= size <= limit, "STREAM_SIZE")
    actual = 0
    digest = hashlib.sha256()
    prefix = bytearray()
    while True:
        raw = file.read(min(CHUNK, size - actual + 1))
        if not raw:
            break
        actual += len(raw)
        require(actual <= size, "STREAM_BOUND")
        digest.update(raw)
        if len(prefix) < prefix_max:
            prefix.extend(raw[:prefix_max-len(prefix)])
    require(actual == size, "STREAM_LENGTH")
    return digest.hexdigest(), bytes(prefix)


def _own(info):
    return info.st_uid == os.geteuid() and info.st_gid == os.getegid()


def _read_file(fd, name, row, prefix_max):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as file:
        before = os.fstat(file.fileno())
        mode = stat.S_IMODE(before.st_mode)
        require(stat.S_ISREG(before.st_mode) and _own(before) and before.st_nlink == 1
                and _mode(mode) and (row.get("mode") is None or row["mode"] == mode)
                and before.st_size == row["size"], "FILE_PROPERTIES")
        digest, prefix = _read_stream(file, before.st_size, MAX_RUNTIME_FILE, prefix_max)
        end = os.fstat(file.fileno())
    require(digest == row["sha256"] and wheelhouse._fingerprint(before) == wheelhouse._fingerprint(end)
            == wheelhouse._fingerprint(os.stat(name, dir_fd=fd, follow_symlinks=False)), "FILE_DIGEST")
    return prefix


def _children(entries):
    result = {"": set()}
    for name, row in entries.items():
        parent, _, child = name.rpartition("/")
        result.setdefault(parent, set()).add(child)
        if row["type"] == "dir":
            result.setdefault(name, set())
    require(all(not parent or parent in entries and entries[parent]["type"] == "dir" for parent in result),
            "TREE_ANCESTOR")
    return result


def _measure_tree(fd, entries, *, runtime=False):
    children = _children(entries)
    fingerprints = {}
    prefixes = {}

    def visit(current, path, check_only=False):
        before = os.fstat(current)
        require(_own(before) and _mode(stat.S_IMODE(before.st_mode), True), "TREE_DIRECTORY")
        wheelhouse._exact_entries(current, children[path])
        for child in sorted(children[path]):
            name = path + "/" + child if path else child
            row = entries[name]
            info = os.stat(child, dir_fd=current, follow_symlinks=False)
            fingerprint = wheelhouse._fingerprint(info)
            if check_only:
                require(fingerprints[name] == fingerprint, "TREE_DRIFT")
            else:
                fingerprints[name] = fingerprint
            kind = row["type"]
            if kind == "dir":
                require(stat.S_ISDIR(info.st_mode) and _own(info) and _mode(stat.S_IMODE(info.st_mode), True)
                        and (row.get("mode") is None or stat.S_IMODE(info.st_mode) == row["mode"]),
                        "TREE_DIR_TYPE")
                with wheelhouse._directory(child, dir_fd=current) as sub:
                    require(wheelhouse._fingerprint(os.fstat(sub)) == fingerprint, "TREE_DRIFT")
                    visit(sub, name, check_only)
            elif kind == "link":
                require(stat.S_ISLNK(info.st_mode) and _own(info)
                        and os.readlink(child, dir_fd=current) == row["target"], "TREE_LINK")
            else:
                require(kind == "file", "TREE_ENTRY")
                if not check_only:
                    prefix = _read_file(current, child, row, CHUNK if runtime and name in REQUIRED_RUNTIME else 0)
                    if runtime and name in REQUIRED_RUNTIME:
                        prefixes[name] = prefix
            require(wheelhouse._fingerprint(os.stat(child, dir_fd=current, follow_symlinks=False)) == fingerprint,
                    "TREE_DRIFT")
        wheelhouse._exact_entries(current, children[path])
        require(wheelhouse._fingerprint(os.fstat(current)) == wheelhouse._fingerprint(before), "TREE_DRIFT")

    visit(fd, "")
    if runtime:
        header = prefixes["include/python3.11/patchlevel.h"]
        versions = re.findall(rb'^\s*#\s*define\s+PY_VERSION\s+"([^"\r\n]+)"\s*$', header, re.M)
        require(versions == [wheelhouse.TARGET_PYTHON.encode()], "RUNTIME_VERSION")
        require(_elf_header(prefixes["bin/python3.11"], entries["bin/python3.11"]["size"], executable=True), "RUNTIME_ELF")
        require(all(_elf_header(prefixes[name], entries[name]["size"]) for name in REQUIRED_RUNTIME if name.endswith(".so")), "RUNTIME_ELF")

    def recheck():
        visit(fd, "", True)
    return recheck


def _dependency_names(meta, pinned_versions):
    try:
        # Use only verifier-side parser. Never import the staged packaging wheel.
        from pip._vendor.packaging.requirements import Requirement
        from pip._vendor.packaging.utils import canonicalize_name
    except ImportError:
        raise RootHold("CONTROL_PYTHON_ROOT_REQUIREMENT_PARSER") from None
    requirements = meta.get_all("Requires-Dist", [])
    require(len(requirements) <= MAX_REQUIREMENTS, "DEPENDENCY_BOUND")
    active = set()
    for text in requirements:
        text = str(text)
        require(0 < len(text) <= MAX_REQUIREMENT_BYTES and text.isascii()
                and all(32 <= ord(c) < 127 for c in text), "DEPENDENCY_FORMAT")
        try:
            req = Requirement(text)
            if req.marker is not None:
                # Unknown target kernel facts and optional group contexts.
                require(not re.search(r"\b(platform_release|platform_version|dependency_groups|extras)\b",
                                      str(req.marker)), "DEPENDENCY_MARKER")
                if not req.marker.evaluate(environment=MARKER_ENV):
                    continue
            require(req.url is None and not req.extras, "DEPENDENCY_UNSUPPORTED")
            name = str(canonicalize_name(req.name))
            require(name in pinned_versions and req.specifier.contains(pinned_versions[name], prereleases=True),
                    "DEPENDENCY_UNSATISFIED")
            active.add(name)
        except RootHold:
            raise
        except (ValueError, TypeError, KeyError):
            raise RootHold("CONTROL_PYTHON_ROOT_DEPENDENCY_FORMAT") from None
    return sorted(active)


def _overlay_name(name):
    parts = name.split("/")
    require(_path(name) and not parts[0].endswith(".data")
            and "__pycache__" not in parts and not name.endswith((".pyc", ".pyo", ".pth"))
            and parts[0] not in {"sitecustomize.py", "usercustomize.py"}, "OVERLAY_LAYOUT")


def _overlay_dir(entries, path):
    if path in entries:
        require(entries[path]["type"] == "dir", "OVERLAY_COLLISION")
    else:
        entries[path] = {"type": "dir"}


def _overlay_file(entries, name, row):
    for parent in _parents(name):
        _overlay_dir(entries, parent)
    require(name not in entries, "OVERLAY_COLLISION")
    entries[name] = row


def _wheel_payload(raw, pin, entries, pinned_versions):
    # Reuse existing ZIP identity/path/size/tag/metadata checks before
    # streaming the remaining payload. No extraction or execution.
    wheelhouse._verify_zip(raw, pin)
    native = 0
    pure = all(tag == "py3-none-any" for tag in pin["tags"])
    digests = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files = {item.filename: item for item in archive.infolist() if not item.is_dir()}
        metadata_name = next(name for name in files if name.count("/") == 1 and name.endswith(".dist-info/METADATA"))
        root = metadata_name.rsplit("/", 1)[0]
        record = root + "/RECORD"
        meta, _ = wheelhouse._metadata(archive, files[metadata_name], wheelhouse.MAX_METADATA)
        active = _dependency_names(meta, pinned_versions)
        for item in archive.infolist():
            name = item.filename.rstrip("/")
            _overlay_name(name)
            if item.is_dir():
                for path in [*_parents(name), name]:
                    _overlay_dir(entries, path)
                continue
            with archive.open(item) as stream:
                digest, prefix = _read_stream(stream, item.file_size, wheelhouse.MAX_MEMBER, 64)
            digests[name] = digest
            is_elf = prefix.startswith(b"\x7fELF")
            shared = re.search(r"\.so(?:\.[0-9]+)*$", name) is not None
            require(not name.lower().endswith((".dylib", ".dll", ".pyd")), "WHEEL_NATIVE_PLATFORM")
            if is_elf or shared:
                require(not pure and shared and _elf_header(prefix, item.file_size), "WHEEL_NATIVE_ELF")
                native += 1
                require(name.endswith((f".{ABI}.so", ".abi3.so"))
                        or (".libs/" in name and re.search(r"\.so(?:\.[0-9]+)*$", name) is not None),
                        "WHEEL_NATIVE_ABI")
                require(not name.endswith(".abi3.so") or any("-abi3-" in tag for tag in pin["tags"]),
                        "WHEEL_NATIVE_ABI")
                require(not name.endswith(f".{ABI}.so") or any("-cp311-" in tag for tag in pin["tags"]),
                        "WHEEL_NATIVE_ABI")
            _overlay_file(entries, name, {"type": "file", "size": item.file_size, "sha256": digest})
            require(len(entries) <= MAX_ENTRIES, "OVERLAY_ENTRIES")
        require(pure or native > 0, "WHEEL_NATIVE_MISSING")
        # Full payload RECORD hashes, not just METADATA and WHEEL.
        wheelhouse._record_metadata(archive, files[record], files, digests)
    return active, native


def _expected_overlay(staging_root, policy_root):
    rows = wheelhouse.load_proposed_lock(policy_root)
    pinned_versions = {pin["name"]: pin["version"] for pin in rows.values()}
    require(len(pinned_versions) == len(rows) == 9, "WHEEL_SET")
    entries = {}
    graph = {}
    native = 0
    total = 0
    fingerprints = {}
    with wheelhouse._directory(staging_root) as stage, wheelhouse._directory("wheels", dir_fd=stage) as wheels:
        wheelhouse._exact_entries(wheels, rows)
        for filename, pin in sorted(rows.items()):
            raw, fingerprint = wheelhouse._read_regular(wheels, filename, wheelhouse.MAX_WHEEL)
            total += len(raw)
            require(total <= wheelhouse.MAX_WHEELS_BYTES and hashlib.sha256(raw).hexdigest() == pin["sha256"],
                    "WHEEL_PIN")
            active, count = _wheel_payload(raw, pin, entries, pinned_versions)
            graph[pin["name"]] = active
            native += count
            fingerprints[filename] = fingerprint
        wheelhouse._exact_entries(wheels, rows)
        require(all(wheelhouse._fingerprint(os.stat(name, dir_fd=wheels, follow_symlinks=False)) == fingerprints[name]
                    for name in rows), "WHEEL_DRIFT")
    require(sum(row.get("size", 0) for row in entries.values()) <= MAX_RUNTIME_BYTES, "OVERLAY_TOTAL")
    return entries, graph, native


def verify_private_python_root(private_root, staging_root, inventory_bytes, *,
                               expected_inventory_sha256, expected_asset_sha256, policy_root=wheelhouse.ROOT):
    """Compare a caller-supplied inventory and exact nine-wheel overlay.

    Cannot authenticate the producer of either supplied pin or prove import
    behavior, dynamic linkage, independent custody, or release authority.
    """
    try:
        expected = _inventory(inventory_bytes, expected_inventory_sha256, expected_asset_sha256)
        overlay, graph, native = _expected_overlay(staging_root, policy_root)
        root = Path(private_root).absolute()
        require(root.resolve(strict=True) == root, "ROOT_ALIAS")
        with wheelhouse._directory(root) as private:
            before = os.fstat(private)
            require(_own(before) and stat.S_IMODE(before.st_mode) == 0o700, "ROOT_PRIVATE")
            wheelhouse._exact_entries(private, {"python", "site"})
            with wheelhouse._directory("python", dir_fd=private) as runtime, \
                    wheelhouse._directory("site", dir_fd=private) as site:
                runtime_before = wheelhouse._fingerprint(os.fstat(runtime))
                site_before = wheelhouse._fingerprint(os.fstat(site))
                verify_runtime = _measure_tree(runtime, expected, runtime=True)
                verify_site = _measure_tree(site, overlay)
                verify_runtime()
                verify_site()
                require(wheelhouse._fingerprint(os.stat("python", dir_fd=private, follow_symlinks=False)) == runtime_before
                        and wheelhouse._fingerprint(os.stat("site", dir_fd=private, follow_symlinks=False)) == site_before,
                        "ROOT_DRIFT")
            wheelhouse._exact_entries(private, {"python", "site"})
            require(wheelhouse._fingerprint(os.fstat(private)) == wheelhouse._fingerprint(before)
                    == wheelhouse._fingerprint(os.stat(root, follow_symlinks=False)), "ROOT_DRIFT")
        return {"schema": "rc6.cp311-private-root-comparison.v1", "status": "PRIVATE_ROOT_BYTE_MATCH_ONLY",
                "python": wheelhouse.TARGET_PYTHON, "platform": "linux-x86_64", "abi": ABI,
                "expected_asset_sha256": expected_asset_sha256,
                "inventory_sha256": expected_inventory_sha256, "wheel_lock_sha256": wheelhouse.LOCK_SHA256,
                "runtime_entries": len(expected), "overlay_entries": len(overlay), "wheels_verified": len(graph),
                "native_wheel_elf_headers": native, "runtime_inventory_content_match": True,
                "runtime_version_header_match": True, "static_elf_headers_match": True,
                "wheel_record_payloads_match": True, "overlay_content_match": True,
                "dependency_closure": "DECLARED_BASE_REQUIREMENTS_CLOSED", "active_dependencies": graph,
                "asset_bytes_verified": False, "trusted_inventory_provenance": "NO_VERIFICADO",
                "dynamic_linkage": "NO_VERIFICADO", "import_isolation": "NO_VERIFICADO",
                "runtime_verified": False, "installation_verified": False, "physical_custody_certified": False,
                "automatic_go": False, "release_authority": False}
    except RootHold:
        raise
    except Exception:
        # Untrusted parsing errors become HOLD; never emit payload.
        raise RootHold("CONTROL_PYTHON_ROOT_UNAVAILABLE") from None

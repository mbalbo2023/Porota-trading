"""Static private CP311 root/overlay byte comparison; no install or execution.

The expected inventory and asset digests must originate independently of the
tree being checked. No production pin is embedded or inferred from a measured
tree. The verified profile is deliberately a separate Python baseline and
an exact, unpacked nine-wheel site overlay, not arbitrary pip installations.
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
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


# An observer for the pinned main executable only, not a general ELF loader.
MAX_ELF_PHDRS = 128
MAX_ELF_DYNAMIC_ENTRIES = 4096
MAX_ELF_DYNSTR_BYTES = 4 * 1024 * 1024
MAX_ELF_DYN_STRING = 4096
MAX_ELF_NEEDED = 128
MAX_ELF_SEARCH_PARTS = 8
KNOWN_SYSTEM_SONAMES = frozenset({
    b"libc.so.6", b"libm.so.6", b"libdl.so.2", b"libpthread.so.0",
    b"librt.so.1", b"libutil.so.1", b"libgcc_s.so.1", b"ld-linux-x86-64.so.2",
})
APPROVED_ORIGIN_FORMS = frozenset({b"$ORIGIN/../lib", b"${ORIGIN}/../lib"})


def _dynamic_approved_lib(prefix):
    if prefix is None:
        return None
    require(type(prefix) is str and 1 < len(prefix) <= 512 and prefix.startswith("/")
            and prefix.isascii(), "DYNAMIC_APPROVED_PREFIX")
    require(all(re.fullmatch(r"[A-Za-z0-9._+-]+", part) and part not in {".", ".."}
                for part in prefix[1:].split("/")), "DYNAMIC_APPROVED_PREFIX")
    return prefix.encode("ascii") + b"/lib"


def _mapped_elf_offset(loads, address, size):
    require(0 < size and 0 <= address < 1 << 64 and address + size <= 1 << 64,
            "DYNAMIC_ADDRESS")
    # Reject even partially overlapping memory ranges (including BSS)
    # instead of accepting one complete file mapping beside an ambiguous
    # second mapping. The entire table must be uniquely file-backed.
    touching = [(start, offset, length) for start, offset, length, memsize in loads
                if memsize and start < address + size and address < start + memsize]
    require(len(touching) == 1, "DYNAMIC_LOAD_MAPPING")
    start, offset, length = touching[0]
    require(start <= address and address - start < length
            and size <= length - (address - start), "DYNAMIC_LOAD_MAPPING")
    return offset + address - start


def _dynamic_tables(raw):
    require(_elf_header(raw, len(raw), executable=True), "DYNAMIC_ELF_HEADER")
    phoff = struct.unpack_from("<Q", raw, 32)[0]
    phnum = struct.unpack_from("<H", raw, 56)[0]
    require(phnum <= MAX_ELF_PHDRS, "DYNAMIC_PHDR_BOUND")
    loads, dynamics = [], []
    for index in range(phnum):
        kind, _flags, offset, vaddr, _paddr, filesz, memsz, align = struct.unpack_from(
            "<IIQQQQQQ", raw, phoff + index * 56)
        if kind not in {1, 2}:  # PT_LOAD or PT_DYNAMIC
            continue
        require(offset <= len(raw) and filesz <= len(raw) - offset
                and filesz <= memsz and vaddr + memsz <= 1 << 64, "DYNAMIC_SEGMENT_BOUND")
        if kind == 1:
            require(align in {0, 1} or (align & (align-1) == 0
                    and offset % align == vaddr % align), "DYNAMIC_LOAD_ALIGNMENT")
            loads.append((vaddr, offset, filesz, memsz))
        else:
            dynamics.append((vaddr, offset, filesz))
    require(loads and len(dynamics) == 1, "DYNAMIC_SEGMENT_SET")
    address, offset, size = dynamics[0]
    require(16 <= size <= MAX_ELF_DYNAMIC_ENTRIES * 16 and size % 16 == 0, "DYNAMIC_TABLE_BOUND")
    require(_mapped_elf_offset(loads, address, size) == offset, "DYNAMIC_TABLE_MAPPING")
    singleton, needed = {}, []
    null = False
    for pos in range(offset, offset + size, 16):
        tag, value = struct.unpack_from("<qQ", raw, pos)
        if null or tag == 0:  # DT_NULL, including padding; no post-null records.
            require(tag == 0 and value == 0, "DYNAMIC_NULL_PADDING")
            null = True
        elif tag == 1:  # DT_NEEDED
            needed.append(value)
            require(len(needed) <= MAX_ELF_NEEDED, "DYNAMIC_NEEDED_BOUND")
        elif tag in {5, 10, 15, 29}:  # DT_STRTAB, DT_STRSZ, DT_RPATH, DT_RUNPATH
            require(tag not in singleton, "DYNAMIC_TAG_DUPLICATE")
            singleton[tag] = value
    require(null and {5, 10} <= singleton.keys(), "DYNAMIC_TAG_SET")
    strsize = singleton[10]
    require(0 < strsize <= MAX_ELF_DYNSTR_BYTES, "DYNAMIC_STRTAB_BOUND")
    start = _mapped_elf_offset(loads, singleton[5], strsize)
    require(start + strsize <= offset or offset + size <= start, "DYNAMIC_STRTAB_OVERLAP")
    strings = raw[start:start+strsize]
    require(strings[0] == strings[-1] == 0, "DYNAMIC_STRTAB_TERMINATION")
    return strings, needed, singleton


def _dynamic_string(strings, offset):
    require(0 <= offset < len(strings), "DYNAMIC_STRING_OFFSET")
    end = strings.find(b"\0", offset, min(len(strings), offset + MAX_ELF_DYN_STRING + 1))
    require(end != -1, "DYNAMIC_STRING_BOUND")
    return strings[offset:end]


def _dynamic_needed_classes(strings, offsets):
    classes, seen = {}, set()
    for offset in offsets:
        name = _dynamic_string(strings, offset)
        # Never expose the actual arbitrary SONAME, nor accept a DT_NEEDED
        # pathname or token expansion as a plain library identifier.
        require(re.fullmatch(rb"[A-Za-z0-9][A-Za-z0-9._+-]{0,254}", name) is not None
                and name not in seen, "DYNAMIC_NEEDED_NAME")
        seen.add(name)
        if name == b"libpython3.11.so.1.0":
            label = "CP311_VERSIONED_SHARED_SONAME"
        elif name == b"libpython3.11.so":
            label = "CP311_UNVERSIONED_SHARED_SONAME"
        elif name in KNOWN_SYSTEM_SONAMES:
            label = "KNOWN_SYSTEM_SONAME"
        else:
            label = "OTHER_SONAME"
        classes[label] = classes.get(label, 0) + 1
    return classes


def _dynamic_search_classes(strings, offset, approved_lib):
    if offset is None:
        return []
    parts = _dynamic_string(strings, offset).split(b":")
    require(len(parts) <= MAX_ELF_SEARCH_PARTS, "DYNAMIC_SEARCH_BOUND")
    require(all(parts), "DYNAMIC_SEARCH_EMPTY")
    require(len(parts) == len(set(parts)), "DYNAMIC_SEARCH_DUPLICATE")
    classes = []
    for part in parts:
        if part in APPROVED_ORIGIN_FORMS:
            classes.append("EXPLICIT_ORIGIN_PARENT_LIB")
        elif part.startswith(b"/"):
            require(approved_lib is not None and part == approved_lib,
                    "DYNAMIC_SEARCH_ABSOLUTE_UNAPPROVED")
            classes.append("CALLER_APPROVED_ABSOLUTE_PREFIX_LIB")
        else:
            require(False, "DYNAMIC_SEARCH_FORM_UNAPPROVED")
    return classes


def observe_pinned_python_elf_dynamic_profile(binary_bytes, inventory_bytes, *,
                                               expected_inventory_sha256, expected_asset_sha256,
                                               approved_absolute_prefix=None):
    """Observe selected dynamic tags from exact independently pinned bytes.

    Caller supplies the full pinned runtime inventory and, if known from an
    independent approval, one absolute prefix. This routine neither infers
    a prefix from the ELF nor authenticates caller-supplied pins. Only the
    main executable's static DT_NEEDED/RPATH/RUNPATH tags are examined; no
    loader, dynamic dependency graph, library resolution or execution.
    """
    try:
        entries = _inventory(inventory_bytes, expected_inventory_sha256, expected_asset_sha256)
        row = entries["bin/python3.11"]
        require(type(binary_bytes) is bytes and len(binary_bytes) == row["size"]
                and hashlib.sha256(binary_bytes).hexdigest() == row["sha256"], "DYNAMIC_BINARY_PIN")
        lib = _dynamic_approved_lib(approved_absolute_prefix)
        strings, offsets, tags = _dynamic_tables(binary_bytes)
        needed = _dynamic_needed_classes(strings, offsets)
        rpath = _dynamic_search_classes(strings, tags.get(15), lib)
        runpath = _dynamic_search_classes(strings, tags.get(29), lib)
        search = ("RPATH_AND_RUNPATH" if 15 in tags and 29 in tags else
                  "RPATH_ONLY" if 15 in tags else "RUNPATH_ONLY" if 29 in tags else "NONE")
        return {"schema": "rc6.cp311-pinned-elf-dynamic-profile.v1",
                "status": "PINNED_ELF_DYNAMIC_PROFILE_ONLY", "scope": "MAIN_PYTHON_EXECUTABLE_ONLY",
                "python": wheelhouse.TARGET_PYTHON, "binary_sha256": row["sha256"],
                "inventory_sha256": expected_inventory_sha256, "expected_asset_sha256": expected_asset_sha256,
                "binary_inventory_content_match": True, "needed_count": len(offsets),
                "needed_classes": needed, "search_tags": search, "rpath_classes": rpath,
                "runpath_classes": runpath, "asset_bytes_verified": False,
                "trusted_inventory_provenance": "NO_VERIFICADO", "trusted_prefix_provenance": "NO_VERIFICADO",
                "dynamic_linkage": "NO_VERIFICADO", "import_isolation": "NO_VERIFICADO",
                "runtime_verified": False, "installation_verified": False, "physical_custody_certified": False,
                "automatic_go": False, "release_authority": False}
    except RootHold:
        raise
    except Exception:
        raise RootHold("CONTROL_PYTHON_ROOT_DYNAMIC_PROFILE_UNAVAILABLE") from None


def _read_stream(file, size, limit, prefix_max=0, *, sink=None):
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
        if sink is not None:
            require(sink.write(raw) == len(raw), "STREAM_WRITE")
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


def _is_private_directory(info):
    return stat.S_ISDIR(info.st_mode) and _own(info) and stat.S_IMODE(info.st_mode) == 0o700


def _is_private_wheel(info):
    return (stat.S_ISREG(info.st_mode) and _own(info) and info.st_nlink == 1
            and stat.S_IMODE(info.st_mode) in {0o400, 0o600})


def _expected_overlay(staging_root, policy_root, *, retained=None):
    """Full static verification, optionally retaining exact bounded ZIP bytes.

    Only the materializer requests retention, from an exclusive private
    staged wheel set. The read-only verifier's existing path is unchanged.
    """
    strict = retained is not None
    require(not strict or type(retained) is list and not retained, "WHEEL_RETENTION")
    rows = wheelhouse.load_proposed_lock(policy_root)
    pinned_versions = {pin["name"]: pin["version"] for pin in rows.values()}
    require(len(pinned_versions) == len(rows) == 9, "WHEEL_SET")
    entries = {}
    graph = {}
    native = 0
    total = 0
    fingerprints = {}
    with wheelhouse._directory(staging_root) as stage, wheelhouse._directory("wheels", dir_fd=stage) as wheels:
        if strict:
            stage_before, wheels_before = os.fstat(stage), os.fstat(wheels)
            require(_is_private_directory(stage_before) and _is_private_directory(wheels_before), "WHEEL_STAGE_PRIVATE")
            wheelhouse._exact_entries(stage, {"wheels"})
        wheelhouse._exact_entries(wheels, rows)
        for filename, pin in sorted(rows.items()):
            if strict:
                info = os.stat(filename, dir_fd=wheels, follow_symlinks=False)
                require(_is_private_wheel(info), "WHEEL_FILE_PRIVATE")
            raw, fingerprint = wheelhouse._read_regular(wheels, filename, wheelhouse.MAX_WHEEL)
            if strict:
                require(wheelhouse._fingerprint(info) == fingerprint, "WHEEL_DRIFT")
            total += len(raw)
            require(total <= wheelhouse.MAX_WHEELS_BYTES and hashlib.sha256(raw).hexdigest() == pin["sha256"],
                    "WHEEL_PIN")
            active, count = _wheel_payload(raw, pin, entries, pinned_versions)
            if strict:
                retained.append(raw)  # total capped by MAX_WHEELS_BYTES above
            graph[pin["name"]] = active
            native += count
            fingerprints[filename] = fingerprint
        wheelhouse._exact_entries(wheels, rows)
        require(all(wheelhouse._fingerprint(os.stat(name, dir_fd=wheels, follow_symlinks=False)) == fingerprints[name]
                    for name in rows), "WHEEL_DRIFT")
        if strict:
            require(all(_is_private_wheel(os.stat(name, dir_fd=wheels, follow_symlinks=False))
                        for name in rows), "WHEEL_FILE_PRIVATE")
            wheelhouse._exact_entries(stage, {"wheels"})
            require(wheelhouse._fingerprint(os.fstat(stage)) == wheelhouse._fingerprint(stage_before)
                    == wheelhouse._fingerprint(os.stat(staging_root, follow_symlinks=False))
                    and wheelhouse._fingerprint(os.fstat(wheels)) == wheelhouse._fingerprint(wheels_before)
                    == wheelhouse._fingerprint(os.stat("wheels", dir_fd=stage, follow_symlinks=False)),
                    "WHEEL_STAGE_DRIFT")
    require(sum(row.get("size", 0) for row in entries.values()) <= MAX_RUNTIME_BYTES, "OVERLAY_TOTAL")
    return entries, graph, native


def _identity(info):
    return info.st_dev, info.st_ino


def _created_matches(info, expected):
    kind, identity = expected
    return (_own(info) and _identity(info) == identity
            and (stat.S_ISDIR(info.st_mode) if kind == "dir" else
                 stat.S_ISREG(info.st_mode) and info.st_nlink == 1))


@contextmanager
def _site_dir(fd, name, created):
    # Walk each component through a nofollow dirfd and check the exclusive
    # inode we made, not a path resolved through an untrusted ancestor.
    with ExitStack() as stack:
        current, rel = fd, ""
        require(_created_matches(os.fstat(current), created[rel]), "SITE_DRIFT")
        for part in name.split("/") if name else ():
            rel = rel + "/" + part if rel else part
            current = stack.enter_context(wheelhouse._directory(part, dir_fd=current))
            require(_created_matches(os.fstat(current), created[rel]), "SITE_DRIFT")
        yield current


def _new_site_directory(site, name, created):
    parent, _, leaf = name.rpartition("/")
    with _site_dir(site, parent, created) as fd:
        os.mkdir(leaf, 0o700, dir_fd=fd)
        info = os.stat(leaf, dir_fd=fd, follow_symlinks=False)
        created[name] = ("dir", _identity(info))
        require(_is_private_directory(info), "SITE_DIRECTORY")


def _new_site_file(site, archive, member, row, created):
    name = member.filename
    parent, _, leaf = name.rpartition("/")
    with _site_dir(site, parent, created) as fd:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        with os.fdopen(os.open(leaf, flags, 0o600, dir_fd=fd), "wb") as file:
            info = os.fstat(file.fileno())
            created[name] = ("file", _identity(info))
            require(_created_matches(info, created[name])
                    and stat.S_IMODE(info.st_mode) == 0o600, "SITE_FILE")
            with archive.open(member) as source:
                digest, _ = _read_stream(source, row["size"], wheelhouse.MAX_MEMBER, sink=file)
            file.flush()
            after = os.fstat(file.fileno())
            require(digest == row["sha256"] and after.st_size == row["size"]
                    and _created_matches(after, created[name]), "SITE_FILE_DIGEST")
            os.fchmod(file.fileno(), 0o400)


def _discard_owned_site(private, created):
    # Restore owner-write only on our recorded directories, then remove the
    # recorded exclusive members bottom up. Unexpected/moved entries cause
    # HOLD; never recursively remove an arbitrary tree or follow a symlink.
    with wheelhouse._directory("site", dir_fd=private) as site:
        require("" in created and _created_matches(os.fstat(site), created[""]), "SITE_CLEANUP")
        for name in sorted((n for n, row in created.items() if row[0] == "dir"),
                           key=lambda n: (n.count("/"), n)):
            with _site_dir(site, name, created) as fd:
                os.fchmod(fd, 0o700)
        for name in sorted((n for n in created if n), key=lambda n: (n.count("/"), n), reverse=True):
            parent, _, leaf = name.rpartition("/")
            with _site_dir(site, parent, created) as fd:
                require(_created_matches(os.stat(leaf, dir_fd=fd, follow_symlinks=False),
                                         created[name]), "SITE_CLEANUP")
                if created[name][0] == "dir":
                    os.rmdir(leaf, dir_fd=fd)
                else:
                    os.unlink(leaf, dir_fd=fd)
    require(_created_matches(os.stat("site", dir_fd=private, follow_symlinks=False),
                             created[""]), "SITE_CLEANUP")
    os.rmdir("site", dir_fd=private)


def _existing_runtime(private):
    try:
        info = os.stat("python", dir_fd=private, follow_symlinks=False)
    except FileNotFoundError:
        return None
    require(stat.S_ISDIR(info.st_mode) and _own(info), "SITE_RUNTIME_LAYOUT")
    return wheelhouse._fingerprint(info)


def materialize_private_wheel_overlay(private_root, staging_root, *, policy_root=wheelhouse.ROOT):
    """Source-only helper: unpack just the exactly verified nine-wheel site.

    The private 0700 root may contain only a caller-owned python directory
    (not authenticated here) or be empty; site must be absent. Never invoke
    pip, import/unpack code into the verifier, execute or certify the runtime.
    """
    try:
        root, stage = Path(private_root).absolute(), Path(staging_root).absolute()
        require(root.resolve(strict=True) == root and stage.resolve(strict=True) == stage
                and root != stage and root not in stage.parents and stage not in root.parents, "SITE_PATH")
        with wheelhouse._directory(root) as private:
            root_before = os.fstat(private)
            require(_is_private_directory(root_before), "ROOT_PRIVATE")
            runtime_before = _existing_runtime(private)
            existing = {"python"} if runtime_before is not None else set()
            wheelhouse._exact_entries(private, existing)

            retained = []
            entries, graph, native = _expected_overlay(stage, policy_root, retained=retained)
            # All wheels, dependent payloads, layout and RECORD hashes have
            # been checked before creating any output. Copy only those exact
            # immutable bytes; no acquisition or later source-path re-open.
            wheelhouse._exact_entries(private, existing)
            require(_existing_runtime(private) == runtime_before, "SITE_RUNTIME_DRIFT")
            require(_is_private_directory(os.fstat(private))
                    and wheelhouse._fingerprint(os.fstat(private)) == wheelhouse._fingerprint(root_before)
                    == wheelhouse._fingerprint(os.stat(root, follow_symlinks=False)), "SITE_ROOT_DRIFT")
            created = {}
            made_site = False
            try:
                os.mkdir("site", 0o700, dir_fd=private)
                made_site = True
                info = os.stat("site", dir_fd=private, follow_symlinks=False)
                created[""] = ("dir", _identity(info))
                require(_is_private_directory(info), "SITE_DIRECTORY")
                with wheelhouse._directory("site", dir_fd=private) as site:
                    for name in sorted((n for n in entries if entries[n]["type"] == "dir"),
                                       key=lambda n: (n.count("/"), n)):
                        _new_site_directory(site, name, created)
                    for raw in retained:
                        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                            for member in archive.infolist():
                                if not member.is_dir():
                                    row = entries[member.filename]
                                    require(row["type"] == "file", "SITE_MEMBER")
                                    _new_site_file(site, archive, member, row, created)
                    require(set(created) == set(entries) | {""}, "SITE_MEMBER_SET")
                    for name in sorted((n for n, row in created.items() if row[0] == "dir"),
                                       key=lambda n: (n.count("/"), n), reverse=True):
                        with _site_dir(site, name, created) as fd:
                            os.fchmod(fd, 0o500)
                    sealed = {name: {**row, "mode": 0o500 if row["type"] == "dir" else 0o400}
                              for name, row in entries.items()}
                    site_sealed = os.fstat(site)
                    verify_site = _measure_tree(site, sealed)
                    verify_site()
                    require(stat.S_IMODE(site_sealed.st_mode) == 0o500
                            and _created_matches(site_sealed, created[""])
                            and wheelhouse._fingerprint(site_sealed) == wheelhouse._fingerprint(os.fstat(site))
                            == wheelhouse._fingerprint(os.stat("site", dir_fd=private, follow_symlinks=False)), "SITE_DRIFT")
                wheelhouse._exact_entries(private, existing | {"site"})
                require(_existing_runtime(private) == runtime_before
                        and _is_private_directory(os.fstat(private))
                        and _identity(root_before) == _identity(os.fstat(private))
                        == _identity(os.stat(root, follow_symlinks=False)), "SITE_ROOT_DRIFT")
            except BaseException:
                if made_site:
                    try:
                        _discard_owned_site(private, created)
                    except Exception:
                        raise RootHold("CONTROL_PYTHON_ROOT_SITE_CLEANUP_UNVERIFIED") from None
                raise
        return {"schema": "rc6.cp311-private-wheel-overlay.v1", "status": "PRIVATE_WHEEL_OVERLAY_BYTE_MATCH_ONLY",
                "python": wheelhouse.TARGET_PYTHON, "wheel_lock_sha256": wheelhouse.LOCK_SHA256,
                "wheels_verified": len(graph), "overlay_entries": len(entries),
                "overlay_bytes": sum(row.get("size", 0) for row in entries.values()),
                "native_wheel_elf_headers": native, "wheel_record_payloads_match": True,
                "overlay_content_match": True, "dependency_closure": "DECLARED_BASE_REQUIREMENTS_CLOSED",
                "active_dependencies": graph, "runtime_verified": False, "installation_verified": False,
                "physical_custody_certified": False, "automatic_go": False, "release_authority": False}
    except RootHold:
        raise
    except Exception:
        raise RootHold("CONTROL_PYTHON_ROOT_SITE_MATERIALIZATION_UNAVAILABLE") from None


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

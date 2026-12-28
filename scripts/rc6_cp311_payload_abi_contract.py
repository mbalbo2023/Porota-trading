"""Verify a reviewed declarative ELF closure, without reading/loading ELF bytes.

This is a non-authorizing *comparison* contract. A separate bounded observer
must measure complete private ELF inventory (including ET_REL), recursively
measure provider ELF, canonical SONAME resolution/loader aliases and GNU
version requirements/definitions. It must identify unsupported loader features
(including dynamic audit/filter/auxiliary tags and non-default search flags). An independently reviewed allowlist must
name the expected rows and their digests. No discovery, parser, dynamic
loader simulation, provider authentication, execution or approval issuance
occurs here. Matching documents do not prove those upstream obligations.
"""
from __future__ import annotations

import hashlib
import json
import posixpath
import re

from scripts.rc6_control_cp311_launch import COMPILED_PREFIX

APPROVAL_SCHEMA = "rc6.cp311-payload-abi-approval.v1"
OBSERVATION_SCHEMA = "rc6.cp311-payload-abi-observation.v1"
RESULT_SCHEMA = "rc6.cp311-payload-abi-contract-comparison.v1"
MAX_DOCUMENT = 4 * 1024 * 1024
MAX_PROVIDER_RECEIPT = 64 * 1024 * 1024
MAX_OBJECTS = 1024
MAX_FILE = 128 * 1024 * 1024
MAX_EDGES = 128
MAX_VERSIONS = 1024
MAX_SEARCH = 8
MAIN = "python/bin/python3.11"
LIBPYTHON = "python/lib/libpython3.11.so.1.0"
PROVIDER_DIR = "/usr/lib/x86_64-linux-gnu"
INTERPRETER = "/lib64/ld-linux-x86-64.so.2"
LOADER_PATH = PROVIDER_DIR + "/ld-linux-x86-64.so.2"
PREFIX_LIB = str(COMPILED_PREFIX / "lib")
LABELS = {"ubuntu-24.04": "ubuntu24", "ubuntu-26.04": "ubuntu26"}
SHA = re.compile(r"[0-9a-f]{64}")
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+\-]{0,254}")
VERSION = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+\-]{0,254}")
IMAGE_VERSION = re.compile(r"[0-9]+(?:\.[0-9]+){1,4}")
DOC_KEYS = {"schema", "pins", "runner", "loader_path", "objects"}
ROW_KEYS = {"kind", "format", "unsupported_loader_features", "sha256", "size", "soname", "needed",
            "defined_versions", "interpreter", "rpath", "runpath"}


class ABIHold(ValueError):
    """Fixed non-sensitive failure label; never echo received paths/values."""


def require(ok, reason):
    if not ok:
        raise ABIHold("CONTROL_CP311_PAYLOAD_ABI_" + reason)


def _match(pattern, value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _sha(value):
    return _match(SHA, value) and value != "0" * 64


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _keys(value, keys):
    return type(value) is dict and set(value) == keys


def _json_object(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, "DUPLICATE_KEY")
        out[key] = value
    return out


def _invalid_constant(_value):
    raise ABIHold("CONTROL_CP311_PAYLOAD_ABI_JSON_CONSTANT")


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def _document(raw, schema):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_DOCUMENT, "DOCUMENT_BOUND")
    try:
        value = json.loads(raw, object_pairs_hook=_json_object, parse_constant=_invalid_constant)
        canonical = _canonical(value)
    except (ValueError, TypeError, RecursionError):
        raise ABIHold("CONTROL_CP311_PAYLOAD_ABI_DOCUMENT_JSON") from None
    require(_keys(value, DOC_KEYS) and value["schema"] == schema and raw == canonical,
            "DOCUMENT_SHAPE")
    return value


def _path_kind(path):
    require(type(path) is str and 1 <= len(path) <= 512, "OBJECT_PATH")
    if path.startswith(PROVIDER_DIR + "/"):
        relative, kind = path[len(PROVIDER_DIR) + 1:], "provider"
    elif path.startswith("python/"):
        relative, kind = path[len("python/"):], "python"
    elif path.startswith("site/"):
        relative, kind = path[len("site/"):], "site"
    else:
        raise ABIHold("CONTROL_CP311_PAYLOAD_ABI_OBJECT_PATH")
    require(all(_match(NAME, part) for part in relative.split("/")), "OBJECT_PATH")
    return kind


def _versions(values):
    require(type(values) is list and len(values) <= MAX_VERSIONS
            and all(_match(VERSION, value) for value in values)
            and len(values) == len(set(values)), "VERSION_SHAPE")
    return set(values)


def _search(parts, path, origin):
    require(type(parts) is list and len(parts) <= MAX_SEARCH
            and all(type(part) is str and 1 <= len(part) <= 512 for part in parts)
            and len(parts) == len(set(parts)), "SEARCH_SHAPE")
    targets = set()
    for part in parts:
        if part == PREFIX_LIB and origin != "provider":
            target = "python/lib"
        elif origin == "provider" and part == PROVIDER_DIR:
            target = PROVIDER_DIR
        else:
            # Do not expand arbitrary loader variables or use the process cwd.
            # Permit only explicit ORIGIN-relative paths contained in the
            # corresponding private subtree / provider library directory.
            match = re.fullmatch(r"\$ORIGIN(?:/(.+))?|\$\{ORIGIN\}(?:/(.+))?", part)
            require(match is not None, "SEARCH_FORM")
            suffix = match.group(1) or match.group(2) or ""
            require(not suffix or all(p == ".." or _match(NAME, p) for p in suffix.split("/")),
                    "SEARCH_FORM")
            target = posixpath.normpath(posixpath.join(posixpath.dirname(path), suffix))
            boundary = PROVIDER_DIR if origin == "provider" else origin
            require(target == boundary or target.startswith(boundary + "/"), "SEARCH_ESCAPE")
        require(target not in targets, "SEARCH_ALIAS")
        targets.add(target)
    return targets


def _verify_runner(value):
    require(_keys(value, {"label", "image_os", "image_version", "arch"})
            and type(value["label"]) is str and value["label"] in LABELS
            and value["image_os"] == LABELS[value["label"]]
            and _match(IMAGE_VERSION, value["image_version"])
            and len(value["image_version"]) <= 32
            and value["arch"] == "x86_64", "RUNNER")


def _graph(objects, loader_path):
    require(type(objects) is dict and 0 < len(objects) <= MAX_OBJECTS
            and {MAIN, LIBPYTHON, LOADER_PATH} <= set(objects)
            and loader_path == LOADER_PATH, "OBJECT_INVENTORY")
    origins, versions, sonames, searches = {}, {}, {}, {}
    private_dynamic, private_rel, provider_dynamic = set(), set(), set()
    edge_count = version_count = 0
    for path, row in objects.items():
        origin = origins[path] = _path_kind(path)
        require(_keys(row, ROW_KEYS) and type(row["kind"]) is str
                and row["kind"] in {"ET_DYN", "ET_EXEC", "ET_REL"}
                and row["format"] == "ELF64_LE_X86_64"
                and row["unsupported_loader_features"] == []
                and _sha(row["sha256"]) and type(row["size"]) is int
                and 0 < row["size"] <= MAX_FILE, "OBJECT_ROW")
        require(row["soname"] is None or _match(NAME, row["soname"]), "SONAME_SHAPE")
        require(row["interpreter"] is None or row["interpreter"] == INTERPRETER,
                "INTERPRETER")
        require(type(row["needed"]) is dict and len(row["needed"]) <= MAX_EDGES, "EDGE_BOUND")
        versions[path] = _versions(row["defined_versions"])
        searches[path] = (_search(row["rpath"], path, origin)
                          | _search(row["runpath"], path, origin))
        require(not (row["rpath"] and row["runpath"]), "SEARCH_BOTH")
        if row["kind"] == "ET_REL":
            require(origin != "provider" and row["soname"] is None
                    and row["interpreter"] is None and not row["needed"]
                    and not versions[path] and not searches[path], "RELOCATABLE_METADATA")
            private_rel.add(path)
            continue
        if origin == "provider":
            require(row["kind"] == "ET_DYN" and row["soname"] is not None,
                    "PROVIDER_DYNAMIC")
            provider_dynamic.add(path)
        else:
            private_dynamic.add(path)
        if row["soname"] is not None:
            require(row["soname"] not in sonames, "SONAME_AMBIGUOUS")
            sonames[row["soname"]] = path
    require(MAIN in private_dynamic and objects[MAIN]["interpreter"] == INTERPRETER
            and objects[MAIN]["soname"] is None
            and LIBPYTHON in private_dynamic and sonames.get("libpython3.11.so.1.0") == LIBPYTHON
            and LOADER_PATH in provider_dynamic and sonames.get("ld-linux-x86-64.so.2") == LOADER_PATH
            and objects[LOADER_PATH]["interpreter"] is None, "PYTHON_LOADER")
    graph = {}
    for path in private_dynamic | provider_dynamic:
        row = objects[path]
        dependencies = set()
        if row["interpreter"] is not None:
            dependencies.add(LOADER_PATH)
        for name, dependency in row["needed"].items():
            require(_match(NAME, name) and _keys(dependency, {"path", "versions"})
                    and type(dependency["path"]) is str, "EDGE_SHAPE")
            target = dependency["path"]
            require(sonames.get(name) == target and target != path, "EDGE_UNRESOLVED")
            required = _versions(dependency["versions"])
            require(required <= versions[target], "VERSION_MISSING")
            # This conservative directory constraint does not prove actual
            # loader resolution (aliases/cache/hwcaps/symbol binding are unmeasured).
            # A private path cannot be supplied as a provider's ambient library.
            require(not (origins[path] == "provider" and origins[target] != "provider"),
                    "EDGE_PROVIDER_PRIVATE")
            parent = posixpath.dirname(target)
            require(parent in searches[path] or
                    (origins[target] == "provider" and parent == PROVIDER_DIR),
                    "EDGE_SEARCH_UNPROVEN")
            edge_count += 1
            version_count += len(required)
            dependencies.add(target)
        graph[path] = dependencies
    require(LIBPYTHON in graph[MAIN], "MAIN_PYTHON_UNLINKED")
    # Every approved private dynamic ELF is a root; every provider object must
    # be a reachable dependency from at least one root or the PT_INTERP loader.
    # Cycles among ELF dependencies are legitimate; bounded set traversal.
    reachable, pending = set(), list(private_dynamic)
    while pending:
        path = pending.pop()
        if path not in reachable:
            reachable.add(path)
            pending.extend(graph[path] - reachable)
    require(provider_dynamic <= reachable, "PROVIDER_UNREACHABLE")
    return {
        "object_count": len(objects), "private_dynamic_count": len(private_dynamic),
        "private_relocatable_count": len(private_rel), "provider_dynamic_count": len(provider_dynamic),
        "needed_edge_count": edge_count, "version_requirement_count": version_count,
    }


def verify_payload_abi_contract(approval_bytes, observation_bytes, provider_receipt_bytes, *,
                                expected_approval_sha256, expected_provider_sha256,
                                expected_asset_sha256, expected_inventory_sha256,
                                expected_wheel_lock_sha256):
    """Compare caller-independent pins and exact declared static closure.

    Raw provider receipt bytes are hashed here, but their authenticity and
    semantics must be adjudicated externally. Other input digests bind the
    declaration, not actual archive/runtime/wheel bytes. This function cannot
    authenticate the observation's measurement or prove actual ELF loading,
    inventory completeness, symbol binding, installation or runtime.
    """
    pins = {"provider": expected_provider_sha256, "asset": expected_asset_sha256,
            "inventory": expected_inventory_sha256, "wheel_lock": expected_wheel_lock_sha256}
    require(all(_sha(value) for value in (expected_approval_sha256, *pins.values())),
            "INDEPENDENT_PIN")
    require(type(approval_bytes) is bytes and 0 < len(approval_bytes) <= MAX_DOCUMENT
            and _digest(approval_bytes) == expected_approval_sha256, "APPROVAL_PIN")
    require(type(provider_receipt_bytes) is bytes
            and 0 < len(provider_receipt_bytes) <= MAX_PROVIDER_RECEIPT
            and _digest(provider_receipt_bytes) == expected_provider_sha256, "PROVIDER_PIN")
    approval = _document(approval_bytes, APPROVAL_SCHEMA)
    observation = _document(observation_bytes, OBSERVATION_SCHEMA)
    require(approval["pins"] == observation["pins"] == pins, "INPUT_BINDING")
    _verify_runner(approval["runner"])
    # Python object equality would treat 1, 1.0 and True as equivalent.
    # Require the exact canonical approved graph (only schema differs).
    require(_canonical({**approval, "schema": OBSERVATION_SCHEMA}) == observation_bytes,
            "APPROVED_GRAPH_MISMATCH")
    counts = _graph(approval["objects"], approval["loader_path"])
    return {
        "schema": RESULT_SCHEMA, "state": "PINNED_STATIC_CONTRACT_MATCH_ONLY",
        "decision": "HOLD", "approval_sha256": expected_approval_sha256,
        "observation_sha256": _digest(observation_bytes),
        "provider_receipt_sha256": expected_provider_sha256, **counts,
        "dynamic_linkage": "NO_VERIFICADO", "inventory_completeness": "NO_VERIFICADO",
        "approval_authenticity": "NO_VERIFICADO", "provider_authenticity": "NO_VERIFICADO",
        "runner_identity": "NO_VERIFICADO", "provider_receipt_digest_match": True,
        "artifact_bytes_verified": False,
        "runtime_verified": False, "physical_custody_certified": False,
        "release_authority": False, "automatic_go": False,
        "artifact_admission": False, "runtime_authority": False,
    }

"""Exact offline SDK scope, separate from productive SDK-free dependencies."""
from __future__ import annotations

import hashlib
import importlib.abc
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from xml.etree import ElementTree as ET

from scripts import rc6_ci_shard_quorum as shards
from scripts.rc6_ci_junit_quorum import verify_junit

OVERLAY = Path("/run/rc6-archive-sdk")
POLICY = Path("ops/policy/sdk-archive-tests.json")
SDK = {"ppi-client": ("ppi_client", "1.3.0"), "signalrcoreppi": ("signalrcore", "0.9.2"),
       "requests-toolbelt": ("requests_toolbelt", "1.0.0")}
ROOTS = frozenset({*(module for module, _ in SDK.values()), "signalrcoreppi"})
_SCOPE_ENV = "RC6_CI_SDK_SCOPE"
_SCOPE_RECEIPT = "RC6_CI_SDK_SCOPE_RECEIPT"


class SDKPartitionError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise SDKPartitionError(reason)


def policy_partition(repo, nodeids, selected, *, require_all_rules=True):
    """All rules exactly reviewed; default active. No wildcard, retry or exclusion."""
    repo = Path(repo).resolve(strict=True)
    path = repo / POLICY
    require(path.is_file() and not path.is_symlink(), "SDK_ARCHIVE_POLICY_REQUIRED")
    policy = json.loads(path.read_text(encoding="utf-8"))
    require(type(policy) is dict and set(policy) == {"schema", "modules", "nodeids"}
            and policy["schema"] == 1, "SDK_ARCHIVE_POLICY_SCHEMA")
    modules, bases = policy["modules"], policy["nodeids"]
    for mapping in (modules, bases):
        require(type(mapping) is dict and all(type(k) is str and type(v) is str and
                0 < len(v) <= 500 for k, v in mapping.items()), "SDK_ARCHIVE_POLICY_RULE")
    module_re = r"tests/[A-Za-z0-9_./-]{1,220}\.py"
    base_re = module_re + r"(?:::[A-Za-z_][A-Za-z_0-9]{0,127})+"
    all_bases = {n.split("[", 1)[0] for n in nodeids}
    collected_modules = {n.split("::", 1)[0] for n in all_bases}
    if require_all_rules:
        require(set(modules) <= collected_modules and set(bases) <= all_bases,
                "SDK_ARCHIVE_POLICY_RULE_NOT_COLLECTED")
    for key in (*modules, *bases):
        require(re.fullmatch(base_re if "::" in key else module_re, key) is not None,
                "SDK_ARCHIVE_POLICY_RULE_ID")
        file = Path(key.split("::", 1)[0])
        candidate = repo / file
        require(".." not in file.parts and candidate.is_file() and
                candidate.resolve(strict=True) == candidate, "SDK_ARCHIVE_POLICY_RULE_SOURCE")
    require(all(b.split("::", 1)[0] not in modules for b in bases), "SDK_ARCHIVE_POLICY_RULE_OVERLAP")
    archived = {n for n in selected if n.split("::", 1)[0] in modules or
                n.split("[", 1)[0] in bases}
    active = set(selected) - archived
    require(bool(active) and bool(archived) and active.isdisjoint(archived)
            and active | archived == set(selected), "SDK_ARCHIVE_PARTITION_EMPTY")
    return active, archived, hashlib.sha256(path.read_bytes()).hexdigest()


def nodeid_set_digest(nodeids):
    return hashlib.sha256(json.dumps(sorted(nodeids), separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def selector_matches(nodeid, selector):
    return (nodeid == selector or nodeid.startswith(selector + "::") or
            nodeid.startswith(selector + "["))


def _overlay():
    path = OVERLAY
    require(path.is_dir() and path.resolve(strict=True) == path,
            "SDK_ARCHIVE_OVERLAY_REQUIRED")
    return path


def scope_environment(env, repo, scope, receipt):
    """Only archive/discovery processes see the externally verified path on sys.path."""
    require(scope in {"ACTIVE", "ARCHIVE_DISCOVERY", "ARCHIVE_FIXTURES"}, "SDK_SCOPE_INVALID")
    overlay = OVERLAY if scope == "ACTIVE" else _overlay()
    out = dict(env)
    # Explicit paths, no inherited site, pytest plugins, credential or provider
    # side effect; the owning container is separately network-none.
    out["PYTHONPATH"] = str(repo) if scope == "ACTIVE" else str(overlay) + os.pathsep + str(repo)
    out["PYTHONNOUSERSITE"] = "1"
    out[_SCOPE_ENV] = scope
    out[_SCOPE_RECEIPT] = str(receipt)
    for key in ("PPI_API_KEY", "PPI_API_SECRET", "PPI_SECRET_KEY", "IOL_PASSWORD",
                "TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY"):
        require(not out.get(key), "SDK_SCOPE_PROVIDER_CREDENTIAL")
    return out


class SDKDenyFinder(importlib.abc.MetaPathFinder):
    """Protect active tests even if a tested helper mutates sys.path."""
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in ROOTS:
            from importlib.machinery import PathFinder
            if PathFinder.find_spec(fullname, path) is not None:
                raise ModuleNotFoundError("RC6_ACTIVE_ARCHIVAL_SDK_IMPORT_FORBIDDEN", name=fullname)
        return None


def _sdk_scope_check(scope):
    if scope == "ACTIVE":
        require(not any(Path(p).is_absolute() and OVERLAY in (Path(p), *Path(p).parents) for p in sys.path),
                "SDK_ACTIVE_OVERLAY_PATH")
        # Temporarily remove this guard's finder to verify actual visibility,
        # not a self-fulfilling finder rejection.
        removed = [(i, finder) for i, finder in enumerate(sys.meta_path) if isinstance(finder, SDKDenyFinder)]
        sys.meta_path[:] = [finder for finder in sys.meta_path if not isinstance(finder, SDKDenyFinder)]
        try:
            for dist, (module, _) in SDK.items():
                try:
                    importlib.metadata.distribution(dist)
                except importlib.metadata.PackageNotFoundError:
                    pass
                else:
                    raise SDKPartitionError("SDK_ACTIVE_DISTRIBUTION_PRESENT")
            for module in ROOTS:
                require(not any(n.partition(".")[0] == module for n in sys.modules)
                        and importlib.util.find_spec(module) is None, "SDK_ACTIVE_MODULE_PRESENT")
        finally:
            for i, finder in removed:
                sys.meta_path.insert(i, finder)
        return {"schema": "rc6.ci.sdk-scope.v1", "scope": scope,
                "sdk": {dist: "ABSENT" for dist in SDK}}
    require(scope in {"ARCHIVE_DISCOVERY", "ARCHIVE_FIXTURES"}, "SDK_SCOPE_INVALID")
    overlay = _overlay()
    for dist, (module, version) in SDK.items():
        package = importlib.metadata.distribution(dist)
        require(package.version == version and Path(package.locate_file("")).resolve(strict=True) == overlay,
                "SDK_ARCHIVE_DISTRIBUTION_SCOPE")
        spec = importlib.util.find_spec(module)
        require(spec is not None and isinstance(spec.origin, str) and
                overlay in Path(spec.origin).resolve(strict=True).parents,
                "SDK_ARCHIVE_MODULE_SCOPE")
    return {"schema": "rc6.ci.sdk-scope.v1", "scope": scope,
            "sdk": {dist: version for dist, (_, version) in SDK.items()}}


def begin_scope():
    scope = os.environ.get(_SCOPE_ENV)
    if scope:
        _sdk_scope_check(scope)
        if scope == "ACTIVE":
            sys.meta_path.insert(0, SDKDenyFinder())


def finish_scope():
    scope = os.environ.get(_SCOPE_ENV)
    if not scope:
        return
    record = _sdk_scope_check(scope)
    target = Path(os.environ[_SCOPE_RECEIPT])
    require(target.parent.is_dir() and not target.is_symlink() and not target.exists(),
            "SDK_SCOPE_RECEIPT_TARGET")
    with target.open("x", encoding="utf-8") as handle:
        json.dump(record, handle, sort_keys=True, separators=(",", ":"))
        handle.write("\n")
    target.chmod(0o600)


def verify_scope_receipt(path, scope):
    require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= 1024
            and path.stat().st_uid == os.geteuid() and not path.stat().st_mode & 0o077,
            "SDK_SCOPE_RECEIPT_MISSING")
    expected = {"schema": "rc6.ci.sdk-scope.v1", "scope": scope,
                "sdk": {dist: "ABSENT" if scope == "ACTIVE" else version
                        for dist, (_, version) in SDK.items()}}
    require(json.loads(path.read_text()) == expected, "SDK_SCOPE_RECEIPT_INVALID")


def combine_verified_shard(global_manifest, required, pieces, output):
    """Only already proved JUnit subsets; final original 16-way quorum still runs."""
    seen = set()
    elements = []
    for piece in pieces:
        nodeids = piece["manifest"]["nodeids"]
        require(not seen.intersection(nodeids), "SDK_SHARD_SUBSET_OVERLAP")
        verify_junit(global_manifest, piece["manifest"], piece["junit_file"], piece["pytest_exit_code"],
                     required_nodeids=nodeids)
        seen.update(nodeids)
        elements.extend(ET.parse(piece["junit_file"]).getroot().iter("testcase"))
    require(seen == set(required) and len(elements) == len(required), "SDK_SHARD_SUBSET_INCOMPLETE")
    suites = ET.Element("testsuites")
    suite = ET.SubElement(suites, "testsuite", tests=str(len(required)),
                          failures="0", errors="0", skipped="0")
    suite.extend(elements)
    with Path(output).open("xb") as handle:
        handle.write(ET.tostring(suites, encoding="utf-8", xml_declaration=True))
    Path(output).chmod(0o600)
    combined = shards.manifest(global_manifest["source_sha"], global_manifest["source_tree_sha"], required)
    verify_junit(global_manifest, combined, output, 0, required_nodeids=required)
    return combined

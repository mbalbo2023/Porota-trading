"""Fail-closed, opt-in offline proof runner for future lossless pytest shards.

Enabled only as a non-authoritative Predeploy V2 pilot for the exact selected
candidate or explicit repository opt-in. It never contacts GitHub, Docker, a
host, market or deploy plane; it runs only local pytest tests. The existing
single-suite job remains authoritative, even if pilot quorum is GREEN.
No time-of-day, weekday or market calendar restriction applies.
"""

from __future__ import annotations

import argparse
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import stat
import sys
import tempfile
import threading
import time
from xml.etree import ElementTree as ET

import yaml

from rc6_audit_evidence import sqlite_scratch as scratch
from scripts import rc6_ci_shard_quorum as shards
from scripts import rc6_ci_sdk_partition as sdk
from scripts.rc6_ci_junit_quorum import JunitQuorumRed, verify_junit, verify_parallel
from scripts.rc6_ci_pytest_identity import PROPERTY, nodeid_digest


FAILED_TEST_BASE_LIMIT = 32
SOURCE_ENGINEERING_WORKERS = 2  # conservative fallback
SOURCE_ENGINEERING_WORKER_OPTIONS = (2, 4)


def _safe_test_base(value):
    return (value if type(value) is str
            and re.fullmatch(r"tests/[A-Za-z0-9_./-]{1,220}\.py::test_[A-Za-z0-9_]{1,120}", value)
            and ".." not in Path(value.split("::", 1)[0]).parts else None)


def _public_test_details(rows, bases):
    """Keep only typed static selected identities and allowlisted coordinates."""
    result = []
    if type(rows) not in (list, tuple):
        return result
    seen = set()
    for row in rows[:FAILED_TEST_BASE_LIMIT]:
        if type(row) is not dict:
            continue
        base = _safe_test_base(row.get("test_base"))
        kind, phase = row.get("exception_type"), row.get("phase")
        if (base not in bases or base in seen or type(kind) is not str
                or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", kind)
                or phase not in ("setup", "call", "teardown", "collect")):
            continue
        detail = {"test_base": base, "exception_type": kind, "phase": phase}
        cause = row.get("cause_exception_type")
        if type(cause) is str and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", cause):
            detail["cause_exception_type"] = cause
        for prefix in ("source", "origin", "cause_origin"):
            path, line = row.get(prefix + "_file"), row.get(prefix + "_line")
            if (type(path) is not str or not re.fullmatch(r"[A-Za-z0-9_./-]{1,220}\.py", path)
                    or Path(path).is_absolute() or ".." in Path(path).parts
                    or type(line) is not int or not 1 <= line <= 10000000
                    or (prefix == "source" and not path.startswith("tests/"))
                    or (prefix == "origin" and path.startswith("tests/"))
                    or (prefix == "cause_origin" and "cause_exception_type" not in detail)):
                continue
            detail[prefix + "_file"], detail[prefix + "_line"] = path, line
        result.append(detail)
        seen.add(base)
    return result


class ParallelRunnerRed(ValueError):
    """Missing, inconsistent or unsuccessful offline pytest evidence."""

    REASONS = frozenset({
        "UNVERIFIED", "SOURCE_CHECKOUT_DIRTY", "SOURCE_REVISION_MISMATCH",
        "TEST_POLICY_INVALID", "SUBPROCESS_INVALID", "COLLECTION_INVALID",
        "COLLECTION_PYTEST_NONZERO", "COLLECTION_PLUGIN_IDENTITY_RED",
        "COLLECTION_NODEID_COLLECTION_INVALID", "COLLECTION_NODEID_EMPTY_OR_UNBOUNDED",
        "COLLECTION_NODEID_NOT_STRING", "COLLECTION_NODEID_EMPTY",
        "COLLECTION_NODEID_CHAR_LENGTH", "COLLECTION_NODEID_UTF8_ENCODING",
        "COLLECTION_NODEID_UTF8_BYTES", "COLLECTION_NODEID_NONPRINTABLE",
        "COLLECTION_NODEID_CONTROL_OR_BIDI", "COLLECTION_NODEID_DUPLICATE",
        "COLLECTION_NODEID_TOTAL_BYTES_UNBOUNDED",
        "COLLECTION_IMPORT_ERROR", "COLLECTION_PYTEST_COLLECT_ERROR",
        "COLLECTION_MANIFEST_MISSING", "COLLECTION_MANIFEST_ALIAS",
        "COLLECTION_MANIFEST_INVALID", "COLLECTION_SOURCE_MISMATCH",
        "COLLECTION_PARTITION_INVALID",
        "RETIRED_TEST_NOT_COLLECTED", "SHARD_REPORT_INVALID",
        "SHARD_PYTEST_NONZERO", "SHARD_PYTEST_NODEID_NOT_FOUND",
        "SHARD_PYTEST_INTERNAL_ERROR",
        "SHARD_PROCESS_SIGNAL",
        "JUNIT_QUORUM_INVALID",
        "SCRATCH_ROOT_INVALID", "SDK_SCOPE_INVALID", "SOURCE_WORKER_COPY_INVALID",
    })

    def __init__(self, reason="UNVERIFIED", *, failure_module=None,
                 last_active_module=None, process_exit_code=None,
                 internal_error=None, failed_test_base=None,
                 failed_test_bases=(), failed_test_bases_truncated=False,
                 test_failure=None, test_failure_details=(),
                 completed_failed_subset=False):
        self.reason = reason if reason in self.REASONS else "UNVERIFIED"
        # No pytest nodeids/parameters, output, paths outside tracked tests.
        def safe(module):
            return (module if type(module) is str
                    and re.fullmatch(r"tests/[A-Za-z0-9_./-]{1,220}\.py",
                                     module)
                    and ".." not in Path(module).parts else None)
        self.failure_module = safe(failure_module)
        self.last_active_module = safe(last_active_module)
        self.process_exit_code = (
            process_exit_code if type(process_exit_code) is int
            and -255 <= process_exit_code <= 255 else None)
        self.internal_error = internal_error if isinstance(internal_error, dict) else None
        self.test_failure = test_failure if isinstance(test_failure, dict) else None
        # Keep the first static identity for existing consumers; add a
        # bounded, ordered and deduplicated list. Never accept a generator or
        # parameter-bearing string at this public diagnostic boundary.
        first = _safe_test_base(failed_test_base)
        raw = failed_test_bases if type(failed_test_bases) in (tuple, list) else ()
        clean = []
        if first is not None:
            clean.append(first)
        truncated = failed_test_bases_truncated is True or len(raw) > FAILED_TEST_BASE_LIMIT
        for value in raw[:FAILED_TEST_BASE_LIMIT]:
            safe = _safe_test_base(value)
            if safe is not None and safe not in clean:
                if len(clean) == FAILED_TEST_BASE_LIMIT:
                    truncated = True
                    break
                clean.append(safe)
        self.failed_test_base = clean[0] if clean else None
        self.failed_test_bases = clean
        self.failed_test_bases_truncated = truncated
        # Details are optional diagnostic evidence; never change quorum/RED.
        # The shard reader already validates each coordinate and binds it to
        # an exact selected failed JUnit base. Preserve only known bases.
        self.test_failure_details = _public_test_details(test_failure_details, clean)
        # True only after the actual selected identities, XML and SDK custody
        # of an entire ordinary failed subset have been checked. Not a PASS.
        self.completed_failed_subset = completed_failed_subset is True
        self.diagnostic_scan = None
        super().__init__("RC6_PARALLEL_RUNNER_RED")



SOURCE_RED_PREFIX = "RC6_SOURCE_PRODUCT_DIAGNOSTIC="
SOURCE_RED_MAX_BYTES = 256 * 1024
SOURCE_RED_TRUNCATION_REASONS = frozenset({
    "MODULE_UNVERIFIED", "PROCESS_EXIT_CODE_INVALID", "TEST_BASE_UNVERIFIED",
    "TEST_BASE_LIMIT", "DETAIL_INVALID", "COORDINATE_UNVERIFIED",
    "SCAN_INVALID", "PAYLOAD_LIMIT",
})


def _source_diagnostic(repo, tree, value, *, salvage=False):
    """Producer salvages independently verified fields; consumer requires canonical input."""
    import ast

    def deny():
        raise ValueError("SOURCE_RED_DIAGNOSTIC_INVALID")

    base_keys = {"schema", "status", "source_sha", "source_tree_sha", "reason",
                 "artifact_admission", "automatic_go"}
    optional = {"failure_module", "last_active_module", "process_exit_code",
                "failed_test_bases", "failed_test_bases_truncated", "test_failure_details",
                "diagnostic_scan", "diagnostic_truncated", "diagnostic_truncation_reasons"}
    if (type(value) is not dict or not base_keys <= set(value) <= base_keys | optional
            or value["schema"] != "rc6.source-product-red.v1" or value["status"] != "RED"
            or type(value["source_sha"]) is not str
            or not re.fullmatch(r"[0-9a-f]{40}", value["source_sha"])
            or type(tree) is not str or value["source_tree_sha"] != tree
            or not re.fullmatch(r"[0-9a-f]{40}", tree)
            or type(value["reason"]) is not str or value["reason"] not in ParallelRunnerRed.REASONS
            or value["artifact_admission"] is not False or value["automatic_go"] is not False):
        deny()
    reasons = value.get("diagnostic_truncation_reasons", [])
    if (type(reasons) is not list or not all(type(r) is str and r in SOURCE_RED_TRUNCATION_REASONS for r in reasons)
            or reasons != sorted(set(reasons))
            or ("diagnostic_truncated" in value and value["diagnostic_truncated"] is not True)
            or bool(reasons) != ("diagnostic_truncated" in value)):
        deny()
    dropped = set(reasons)
    clean = {key: value[key] for key in base_keys}
    cache = {}
    declared = {}

    def source(path):
        if (type(path) is not str or not re.fullmatch(r"[A-Za-z0-9_./-]{1,220}\.py", path)
                or Path(path).is_absolute() or ".." in Path(path).parts):
            return None
        if path not in cache:
            try:
                result = subprocess.run(["git", "show", f"{tree}:{path}"], cwd=repo,
                                        capture_output=True, timeout=10, check=False)
                cache[path] = (result.stdout.decode("utf-8") if not result.returncode
                               and len(result.stdout) <= 4 * 1024**2 else None)
            except (OSError, UnicodeError, subprocess.SubprocessError):
                cache[path] = None
        return cache[path]

    def declaration_names(nodes):
        # JUnit producer flattens class qualification from selected node IDs.
        # Include class methods (including nested classes), not function locals.
        for node in nodes:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield node.name
            elif isinstance(node, ast.ClassDef):
                yield from declaration_names(node.body)

    def identity(base):
        if _safe_test_base(base) is None:
            return False
        path, name = base.split("::", 1)
        if path not in declared:
            content = source(path)
            try:
                declared[path] = set(declaration_names(ast.parse(content).body)) if content is not None else set()
            except (SyntaxError, ValueError, RecursionError):
                declared[path] = set()
        return name in declared[path]

    def identities(values):
        result = []
        truncated = False
        if type(values) is not list:
            dropped.add("TEST_BASE_UNVERIFIED")
            return result, True
        if len(values) > FAILED_TEST_BASE_LIMIT:
            dropped.add("TEST_BASE_LIMIT")
            truncated = True
        for base in values[:FAILED_TEST_BASE_LIMIT]:
            if not identity(base) or base in result:
                dropped.add("TEST_BASE_UNVERIFIED")
                truncated = True
                continue
            result.append(base)
        return result, truncated

    def details(rows, bases):
        if type(rows) is not list:
            dropped.add("DETAIL_INVALID")
            return []
        result = _public_test_details(rows, bases)
        if result != rows:
            dropped.add("DETAIL_INVALID")
        for row in result:
            for prefix in ("source", "origin", "cause_origin"):
                key, line = prefix + "_file", prefix + "_line"
                if key in row:
                    content = source(row[key])
                    if content is None or row[line] > len(content.splitlines()):
                        dropped.add("COORDINATE_UNVERIFIED")
                        del row[key], row[line]
        return result

    def copy_failure(row, target, *, required=False):
        bases, truncated = identities(row.get("failed_test_bases", []))
        if required or "failed_test_bases" in row:
            target["failed_test_bases"] = bases
        flag = row.get("failed_test_bases_truncated", False)
        if type(flag) is not bool:
            dropped.add("TEST_BASE_UNVERIFIED")
            truncated = True
            flag = False
        if required or "failed_test_bases_truncated" in row or truncated:
            target["failed_test_bases_truncated"] = flag or truncated
        if required or "test_failure_details" in row:
            target["test_failure_details"] = details(row.get("test_failure_details", []), bases)

    for field in ("failure_module", "last_active_module"):
        if field in value:
            path = value[field]
            if type(path) is str and path.startswith("tests/") and source(path) is not None:
                clean[field] = path
            else:
                dropped.add("MODULE_UNVERIFIED")
    if "process_exit_code" in value:
        code = value["process_exit_code"]
        if type(code) is int and -255 <= code <= 255:
            clean["process_exit_code"] = code
        else:
            dropped.add("PROCESS_EXIT_CODE_INVALID")
    copy_failure(value, clean)

    def scan_geometry(scan):
        # Invalid scan geometry cannot be repaired into a complete scan. Keep
        # top-level verified identities instead, and emit a typed truncation.
        if (type(scan) is not dict or set(scan) != {"schema", "status", "complete",
                "shard_count", "attempted_shards", "subsets"}
                or scan["schema"] != "rc6.ci.red-diagnostic-scan.v1" or scan["status"] != "RED"
                or type(scan["complete"]) is not bool or type(scan["shard_count"]) is not int
                or not 1 <= scan["shard_count"] <= 16 or type(scan["attempted_shards"]) is not int
                or not 1 <= scan["attempted_shards"] <= scan["shard_count"]
                or type(scan["subsets"]) is not list or not 1 <= len(scan["subsets"]) <= 32):
            return False
        seen = set()
        for row in scan["subsets"]:
            base = {"index", "scope", "status"}
            red = {"reason", "completed_failed_subset", "failed_test_bases",
                   "failed_test_bases_truncated", "test_failure_details"}
            if (type(row) is not dict or row.get("status") not in ("PASS", "RED")
                    or set(row) != (base | red if row["status"] == "RED" else base)
                    or type(row["index"]) is not int or not 0 <= row["index"] < scan["shard_count"]
                    or row["scope"] not in ("ALL", "ACTIVE", "ARCHIVE_FIXTURES")
                    or (row["index"], row["scope"]) in seen):
                return False
            seen.add((row["index"], row["scope"]))
            if row["status"] == "RED" and (
                    type(row["reason"]) is not str or row["reason"] not in ParallelRunnerRed.REASONS
                    or type(row["completed_failed_subset"]) is not bool
                    or (scan["complete"] and not row["completed_failed_subset"])):
                return False
        return (len({i for i, _ in seen}) == scan["attempted_shards"]
                and (not scan["complete"] or scan["attempted_shards"] == scan["shard_count"])
                and any(row["status"] == "RED" for row in scan["subsets"]))

    if "diagnostic_scan" in value:
        scan = value["diagnostic_scan"]
        if not scan_geometry(scan):
            dropped.add("SCAN_INVALID")
        else:
            result = {key: item for key, item in scan.items() if key != "subsets"}
            result["subsets"] = []
            for row in scan["subsets"]:
                if row["status"] == "PASS":
                    result["subsets"].append(dict(row))
                    continue
                current = {key: row[key] for key in ("index", "scope", "status", "reason", "completed_failed_subset")}
                copy_failure(row, current, required=True)
                result["subsets"].append(current)
            clean["diagnostic_scan"] = result

    def mark_dropped():
        if dropped:
            clean["diagnostic_truncated"] = True
            clean["diagnostic_truncation_reasons"] = sorted(dropped)

    def encoded_size():
        return len(json.dumps(clean, separators=(",", ":"), sort_keys=True).encode())

    mark_dropped()
    if encoded_size() > SOURCE_RED_MAX_BYTES:
        # Keep scan geometry and static failure bases first. If needed, cap
        # each list deterministically without changing execution completeness.
        dropped.add("PAYLOAD_LIMIT")
        failure_rows = [clean] + [r for r in clean.get("diagnostic_scan", {}).get("subsets", [])
                                  if r["status"] == "RED"]
        for row in failure_rows:
            if "test_failure_details" in row:
                row["test_failure_details"] = []
        mark_dropped()
        if encoded_size() > SOURCE_RED_MAX_BYTES:
            for row in failure_rows:
                bases = row.get("failed_test_bases", [])
                if len(bases) > 8:
                    row["failed_test_bases"] = bases[:8]
                    row["failed_test_bases_truncated"] = True
        if encoded_size() > SOURCE_RED_MAX_BYTES:
            deny()
    # Never repair untrusted child output at the consumer boundary.
    if not salvage and json.dumps(clean, sort_keys=True, separators=(",", ":")) != json.dumps(
            value, sort_keys=True, separators=(",", ":")):
        deny()
    return clean


def source_red_diagnostic(error, repo, sha, tree):
    """Emit independently checked static RED fields, never exception text."""
    reason = error.reason if isinstance(error, ParallelRunnerRed) else "UNVERIFIED"
    value = {"schema": "rc6.source-product-red.v1", "status": "RED",
             "source_sha": sha, "source_tree_sha": tree, "reason": reason,
             "artifact_admission": False, "automatic_go": False}
    if isinstance(error, ParallelRunnerRed):
        for name in ("failure_module", "last_active_module", "process_exit_code",
                     "failed_test_bases", "failed_test_bases_truncated", "test_failure_details",
                     "diagnostic_scan"):
            data = getattr(error, name)
            if data is not None and data != []:
                value[name] = data
    return _source_diagnostic(repo, tree, value, salvage=True)


def parse_source_red_diagnostic(stderr, repo, sha, tree):
    if type(stderr) is not str or len(stderr.encode()) > SOURCE_RED_MAX_BYTES + len(SOURCE_RED_PREFIX) + 1:
        raise ValueError("SOURCE_RED_DIAGNOSTIC_INVALID")
    lines = stderr.splitlines()
    if len(lines) != 1 or not lines[0].startswith(SOURCE_RED_PREFIX):
        raise ValueError("SOURCE_RED_DIAGNOSTIC_INVALID")
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("SOURCE_RED_DIAGNOSTIC_INVALID")
        return result
    value = json.loads(lines[0][len(SOURCE_RED_PREFIX):], object_pairs_hook=unique)
    if type(value) is not dict or value.get("source_sha") != sha:
        raise ValueError("SOURCE_RED_DIAGNOSTIC_INVALID")
    return _source_diagnostic(repo, tree, value)

def _red(reason="UNVERIFIED", *, failure_module=None,
         last_active_module=None, process_exit_code=None,
         internal_error=None, failed_test_base=None,
         failed_test_bases=(), failed_test_bases_truncated=False,
         test_failure=None, test_failure_details=(),
         completed_failed_subset=False) -> None:
    raise ParallelRunnerRed(
        reason, failure_module=failure_module,
        last_active_module=last_active_module,
        process_exit_code=process_exit_code,
        internal_error=internal_error,
        failed_test_base=failed_test_base,
        failed_test_bases=failed_test_bases,
        failed_test_bases_truncated=failed_test_bases_truncated,
        test_failure=test_failure, test_failure_details=test_failure_details,
        completed_failed_subset=completed_failed_subset)


def _safe_pytest_module(repo: Path, source: str) -> str | None:
    """Only a real tests/*.py file from the pinned checkout can be disclosed."""
    if (type(source) is not str
            or not re.fullmatch(r"tests/[A-Za-z0-9_./-]{1,220}\.py", source)):
        return None
    parts = Path(source).parts
    if (".." in parts or any(
            (repo / Path(*parts[:i])).is_symlink()
            for i in range(1, len(parts) + 1))):
        return None
    return source if (repo / source).is_file() else None



def _verified_internalerror_sidecar(path: Path, repo: Path) -> dict | None:
    """Only typed, bounded exception evidence from a private 0600 file."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or not 1 <= info.st_size <= 1024):
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        if (type(record) is not dict or
                record.get("schema") != "rc6.pytest.internalerror.v1" or
                set(record) - {"schema", "exception_type", "quorum_reason",
                               "source_file", "source_line", "phase", "sdk_scope_reason"}):
            return None
        kind = record.get("exception_type")
        if (type(kind) is not str or
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", kind)):
            return None
        result = {"exception_type": kind}
        if "phase" in record:
            if record["phase"] != "sessionfinish":
                return None
            result["phase"] = record["phase"]
        if "sdk_scope_reason" in record:
            from scripts.rc6_ci_pytest_identity import SDK_SCOPE_FINISH_REASONS
            subtype = record["sdk_scope_reason"]
            if (record.get("phase") != "sessionfinish" or kind != "SDKPartitionError"
                    or type(subtype) is not str or subtype not in SDK_SCOPE_FINISH_REASONS):
                return None
            result["sdk_scope_reason"] = subtype
        subtype = record.get("quorum_reason")
        if subtype is not None:
            if (kind != "ShardQuorumRed" or
                    type(subtype) is not str or
                    subtype not in shards._NODEID_REASON_CODES):
                return None
            result["quorum_reason"] = subtype
        source = record.get("source_file")
        line = record.get("source_line")
        if source is None and line is None:
            return result
        if (type(source) is not str or
                not re.fullmatch(r"[A-Za-z0-9_./-]{1,220}\.py", source) or
                ".." in Path(source).parts or
                type(line) is not int or not 1 <= line <= 10000000):
            return result
        parts = Path(source).parts
        if (repo / source).is_file() and not any(
                (repo / Path(*parts[:i])).is_symlink()
                for i in range(1, len(parts) + 1)):
            result["source_file"] = source
            result["source_line"] = line
        return result
    except (OSError, ValueError, TypeError, UnicodeError):
        return None


def _failed_test_bases_from_junit(junit_path: Path, repo: Path, *,
                                 selected_nodeids=None) -> tuple[list[str], bool]:
    """Only ordered static test bases, never parameters or failure content.

    When the failed shard's selected identities are available, every reported
    base must originate there. A partial XML prefix or capped list is
    diagnostic only; it can never certify a failed test run.
    """
    bases = []
    allowed = None
    if selected_nodeids is not None:
        allowed = set()
        for nodeid in selected_nodeids:
            if type(nodeid) is not str:
                continue
            parts = nodeid.split("[", 1)[0].split("::")
            if len(parts) >= 2:
                safe = _safe_test_base(parts[0] + "::" + parts[-1])
                if safe is not None:
                    allowed.add(safe)
    try:
        info = junit_path.lstat()
        if (not stat.S_ISREG(info.st_mode)
                or not 0 < info.st_size <= 64 * 1024 * 1024):
            return [], False
        for _, case in ET.iterparse(junit_path, events=("end",)):
            if case.tag != "testcase":
                continue
            if case.find("failure") is None and case.find("error") is None:
                case.clear()
                continue
            test_name = str(case.attrib.get("name", "")).split("[", 1)[0]
            if not re.fullmatch(r"test_[A-Za-z0-9_]{1,120}", test_name):
                case.clear()
                continue
            sources = [case.attrib.get("file", "")]
            classname = case.attrib.get("classname", "")
            if (type(classname) is str and len(classname) <= 260
                    and re.fullmatch(r"tests(?:\.[A-Za-z0-9_]+){1,24}",
                                     classname)):
                parts = classname.split(".")
                for count in range(len(parts), 1, -1):
                    sources.append("/".join(parts[:count]) + ".py")
            for source in sources:
                safe = _safe_pytest_module(repo, source)
                if safe is None:
                    continue
                test_base = safe + "::" + test_name
                if allowed is not None and test_base not in allowed:
                    continue
                if test_base not in bases:
                    if len(bases) == FAILED_TEST_BASE_LIMIT:
                        return bases, True
                    bases.append(test_base)
                break
            case.clear()
    except (OSError, ValueError, TypeError, ET.ParseError):
        return bases, bool(bases)
    return bases, False


def _verified_completed_failed_subset(executed, xml_path, expected, scope, scope_receipt):
    """Verify exact ordinary RED subset for diagnostic continuation, not quorum.

    No partial/missing collection, unsafe XML, duplicate/missing identities,
    unexplained nonzero or unavailable SDK scope can authorize continuation.
    Raw JUnit, parameter values and byte paths never leave private scratch.
    """
    try:
        info = executed.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 128 * 1024 * 1024:
            return False
        actual = shards._validate_manifest(json.loads(executed.read_text(encoding="utf-8")))
        if actual != expected:
            return False
        info = xml_path.lstat()
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 128 * 1024 * 1024:
            return False
        root = ET.parse(xml_path).getroot()
        if root.tag not in ("testsuite", "testsuites"):
            return False
        cases = list(root.iter("testcase"))
        observed = []
        actual_red = False
        for case in cases:
            if case.find("skipped") is not None:
                return False
            values = [p.get("value") for p in case.findall("./properties/property")
                      if p.get("name") == PROPERTY]
            if len(values) != 1 or type(values[0]) is not str:
                return False
            observed.append(values[0])
            actual_red |= (case.find("failure") is not None or case.find("error") is not None)
        expected_hashes = sorted(nodeid_digest(n) for n in expected["nodeids"])
        if not actual_red or sorted(observed) != expected_hashes:
            return False
        if scope is not None:
            sdk.verify_scope_receipt(scope_receipt, scope)
        return True
    except (OSError, ValueError, TypeError, UnicodeError, ET.ParseError,
            shards.ShardQuorumRed):
        return False


def _failed_test_base_from_junit(junit_path: Path, repo: Path) -> str | None:
    """Compatibility view of the first safe static identity."""
    bases, _ = _failed_test_bases_from_junit(junit_path, repo)
    return bases[0] if bases else None


def _verified_test_failure_sidecar(path: Path, repo: Path, *,
                                   expected_test_base=None) -> dict | None:
    """Validate typed failed-test metadata, never its traceback."""
    try:
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077 or not 1 <= info.st_size <= (
                    1536 if expected_test_base is not None else 1024)):
            return None
        record = json.loads(path.read_text(encoding="utf-8"))
        permitted = {"schema", "exception_type", "phase", "source_file", "source_line",
                     "origin_file", "origin_line", "cause_exception_type",
                     "cause_origin_file", "cause_origin_line"}
        if expected_test_base is not None:
            permitted.add("test_base")
        if (type(record) is not dict
                or record.get("schema") != "rc6.pytest.failure.v1"
                or set(record) - permitted
                or (expected_test_base is not None and
                    record.get("test_base") != expected_test_base)):
            return None
        kind = record.get("exception_type")
        phase = record.get("phase")
        if (type(kind) is not str or
                not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", kind)
                or phase not in ("setup", "call", "teardown", "collect")):
            return None
        result = {"exception_type": kind, "phase": phase}
        cause_type = record.get("cause_exception_type")
        if cause_type is not None:
            if (type(cause_type) is not str or
                    not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", cause_type)):
                return None
            result["cause_exception_type"] = cause_type
        for prefix in ("source", "origin", "cause_origin"):
            source = record.get(prefix + "_file")
            line = record.get(prefix + "_line")
            if source is None and line is None:
                continue
            if (type(source) is not str or
                    not re.fullmatch(r"[A-Za-z0-9_./-]{1,220}\.py", source)
                    or Path(source).is_absolute() or ".." in Path(source).parts
                    or type(line) is not int
                    or not 1 <= line <= 10000000):
                continue
            if (prefix == "source" and not source.startswith("tests/")) or (
                    prefix == "origin" and source.startswith("tests/")) or (
                    prefix == "cause_origin" and cause_type is None):
                continue
            parts = Path(source).parts
            if (repo / source).is_file() and not any(
                    (repo / Path(*parts[:i])).is_symlink()
                    for i in range(1, len(parts) + 1)):
                result[prefix + "_file"] = source
                result[prefix + "_line"] = line
        return result
    except (OSError, ValueError, TypeError, UnicodeError):
        return None

def _verified_test_failure_details(directory: Path, repo: Path, bases) -> list[dict]:
    """Bind private per-test coordinates to the selected failed JUnit bases."""
    try:
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or info.st_mode & 0o077):
            return []
    except OSError:
        return []
    details = []
    seen = set()
    for value in bases[:FAILED_TEST_BASE_LIMIT]:
        base = _safe_test_base(value)
        if base is None or base in seen:
            continue
        seen.add(base)
        path = directory / (hashlib.sha256(base.encode("utf-8")).hexdigest() + ".json")
        detail = _verified_test_failure_sidecar(path, repo, expected_test_base=base)
        if detail is not None:
            details.append({"test_base": base, **detail})
    return details


def _failed_module_from_junit(junit_path: Path, repo: Path) -> str | None:
    """Read bounded JUnit locally, emit only safe source path, no test names."""
    try:
        metadata = junit_path.lstat()
        if not stat.S_ISREG(metadata.st_mode) or not 0 < metadata.st_size <= 64 * 1024 * 1024:
            return None
        for _, case in ET.iterparse(junit_path, events=("end",)):
            if case.tag != "testcase":
                continue
            if case.find("failure") is None and case.find("error") is None:
                case.clear()
                continue
            sources = [case.attrib.get("file", "")]
            classname = case.attrib.get("classname", "")
            if (len(classname) <= 260 and re.fullmatch(
                    r"tests(?:\.[A-Za-z0-9_]+){1,24}", classname)):
                parts = classname.split(".")
                for count in range(len(parts), 1, -1):
                    sources.append("/".join(parts[:count]) + ".py")
            for source in sources:
                safe = _safe_pytest_module(repo, source)
                if safe is not None:
                    return safe
            case.clear()
    except (OSError, ValueError, TypeError, ET.ParseError):
        return None
    return None



def _missing_selected_nodeid_module(result, repo: Path) -> str | None:
    """Parse pytest's real 'not found' usage error without revealing nodeids.

    A single unmatched explicit selector aborts the ENTIRE shard before
    execution. Export only an allowlisted tracked module, never parameter IDs.
    """
    tail = str(result.stderr or "")[-262144:]
    for line in tail.splitlines():
        match = re.fullmatch(r"ERROR: not found: ([^\x00-\x1f]{1,65535})", line)
        if match is None:
            continue
        raw_path = match.group(1).split("::", 1)[0]
        try:
            selected = Path(raw_path)
            relative = (selected.relative_to(repo).as_posix()
                        if selected.is_absolute() else selected.as_posix())
        except ValueError:
            continue
        safe = _safe_pytest_module(repo, relative)
        if safe is not None:
            return safe
    return None

def _failed_module_from_pytest_summary(result, repo: Path) -> str | None:
    """Parse only pytest's short failure summary, never stdout/parameters."""
    tail = str(result.stdout or "")[-262144:]
    cut = tail.rfind("short test summary info")
    if cut < 0:
        return None
    for line in tail[cut:].splitlines():
        match = re.match(
            r"^(?:FAILED|ERROR)\s+(tests/[A-Za-z0-9_./-]{1,220}\.py)(?:::|\s|$)",
            line)
        if match:
            safe = _safe_pytest_module(repo, match.group(1))
            if safe is not None:
                return safe
    return None


def _last_active_module_from_output(result, repo: Path) -> str | None:
    """Recover the final opt-in source-only heartbeat after a SIGKILL."""
    tail = str(result.stdout or "")[-262144:]
    prefix = "RC6_CI_ACTIVE_MODULE:"
    for line in reversed(tail.splitlines()):
        # pytest -q may write a progress glyph immediately before the hook's
        # module marker, e.g. '.RC6_CI_ACTIVE_MODULE:tests/test_a.py'.
        offset = line.rfind(prefix)
        if offset < 0:
            continue
        preceding = line[:offset]
        if preceding and (len(preceding) > 64
                          or not re.fullmatch(r"[.FsxXE]{1,64}", preceding)):
            continue
        safe = _safe_pytest_module(repo, line[offset + len(prefix):])
        if safe is not None:
            return safe
    return None


def _invoke(argv: list[str], *, cwd: Path, env: dict,
            timeout: int = 3600) -> subprocess.CompletedProcess:
    # Captured stdout/stderr are never printed or returned: private test
    # failures may accidentally contain identifiers or host-sensitive values.
    try:
        return subprocess.run(argv, cwd=cwd, env=env, capture_output=True,
                              text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        _red("SUBPROCESS_INVALID")


def _collection_failure_reason(result) -> str:
    """Classify only fixed error categories, never export raw pytest output."""
    if result.returncode == 0:
        return "UNVERIFIED"
    # Captured by existing runner; no log content is copied to public receipt.
    detail = (str(result.stderr or "") + str(result.stdout or ""))[:131072]
    for code in (
            "NODEID_COLLECTION_INVALID", "NODEID_EMPTY_OR_UNBOUNDED",
            "NODEID_NOT_STRING", "NODEID_EMPTY", "NODEID_CHAR_LENGTH",
            "NODEID_UTF8_ENCODING", "NODEID_UTF8_BYTES", "NODEID_NONPRINTABLE",
            "NODEID_CONTROL_OR_BIDI", "NODEID_DUPLICATE",
            "NODEID_TOTAL_BYTES_UNBOUNDED"):
        if "RC6_SHARD_QUORUM_RED:" + code in detail:
            return "COLLECTION_" + code
    if "RC6_SHARD_QUORUM_RED" in detail:
        return "COLLECTION_PLUGIN_IDENTITY_RED"
    if "ModuleNotFoundError" in detail or "ImportError" in detail:
        return "COLLECTION_IMPORT_ERROR"
    if "ERROR collecting" in detail:
        return "COLLECTION_PYTEST_COLLECT_ERROR"
    return "COLLECTION_PYTEST_NONZERO"


def _allow_image_generated_native_status(repo: Path, status: str) -> bool:
    """Permit ONLY the locally built native ELF absent from the source tree.

    Git-committed application, tests and policy must remain byte-clean.
    The Dockerfile builds this one extension from a tracked C source and
    copies it to the running image. No other untracked path is allowed.
    """
    if status == "":
        return True
    if status.strip() != "?? _rc6_json_bound.so":
        return False
    native = repo / "_rc6_json_bound.so"
    try:
        parent = native.parent
        if parent.is_symlink() or native.is_symlink():
            return False
        metadata = native.lstat()
        if (not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1
                or metadata.st_uid != os.geteuid()
                or metadata.st_mode & 0o022
                or not 16 <= metadata.st_size <= 5 * 1024 * 1024):
            return False
        fd = os.open(native, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            pinned = os.fstat(fd)
            if ((pinned.st_dev, pinned.st_ino, pinned.st_size, pinned.st_mode)
                    != (metadata.st_dev, metadata.st_ino, metadata.st_size, metadata.st_mode)):
                return False
            return os.read(fd, 4) == b"\x7fELF"
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        return False


def _verify_checkout(repo: Path, candidate_sha: str, source_tree_sha: str) -> None:
    try:
        shards._sha(candidate_sha)
        shards._sha(source_tree_sha)
        for command, expected in ((["git", "rev-parse", "HEAD"], candidate_sha),
                                  (["git", "rev-parse", "HEAD^{tree}"], source_tree_sha)):
            response = _invoke(command, cwd=repo, env=os.environ.copy(), timeout=30)
            if response.returncode != 0 or response.stdout.strip() != expected:
                _red("SOURCE_REVISION_MISMATCH")
        response = _invoke(["git", "diff", "--quiet", "HEAD", "--"],
                           cwd=repo, env=os.environ.copy(), timeout=30)
        if response.returncode != 0:
            _red("SOURCE_CHECKOUT_DIRTY")
        response = _invoke(["git", "status", "--porcelain=v1",
                            "--untracked-files=normal"],
                           cwd=repo, env=os.environ.copy(), timeout=30)
        if response.returncode != 0 or not _allow_image_generated_native_status(
                repo, response.stdout):
            _red("SOURCE_CHECKOUT_DIRTY")  # All other untracked/modified files deny.
    except shards.ShardQuorumRed:
        _red("SOURCE_REVISION_MISMATCH")


def _test_args(repo: Path) -> list[str]:
    try:
        policy = yaml.safe_load((repo / "ops/policy/test-policy.yaml").read_text(encoding="utf-8"))
        governance = policy["test_governance"]
        scope = policy["productive_scope"]
        if (governance["automatic_discovery_required"] is not True or
                governance["manual_test_file_allowlist_as_primary_ci"] is not False or
                scope["roots"] != ["."] or scope["runner"] != "pytest"):
            _red("TEST_POLICY_INVALID")
        args = ["."]
        for entry in scope["exclusions"]:
            path, successor = Path(entry["path"]), Path(entry["successor"])
            for candidate in (path, successor):
                if (candidate.is_absolute() or any(part in ("", ".", "..")
                        for part in candidate.parts) or
                        not (repo / candidate).is_file() or
                        any((repo / Path(*candidate.parts[:i])).is_symlink()
                            for i in range(1, len(candidate.parts) + 1))):
                    _red("TEST_POLICY_INVALID")
            if not all(entry.get(key) for key in ("classification", "reason", "owner")):
                _red("TEST_POLICY_INVALID")
            args.append(f"--ignore={path.as_posix()}")
        from scripts import rc6_dual_suite_plan as dual
        args.extend(dual.collection_args(repo, scope))
        return args
    except (OSError, KeyError, TypeError, AttributeError, ValueError, yaml.YAMLError):
        _red("TEST_POLICY_INVALID")


def _disk_backed_temp_parent(repo: Path) -> Path:
    """Put pytest basetemp outside the checkout, never on an unverified tmpfs."""
    runner_temp = os.environ.get("RUNNER_TEMP", "")
    if not runner_temp and os.environ.get("GITHUB_ACTIONS", "").lower() == "true":
        _red("SCRATCH_ROOT_INVALID")
    parent = Path(runner_temp) if runner_temp else repo.parent
    if (not parent.is_absolute() or parent == Path("/") or parent == repo
            or repo in parent.parents):
        _red("SCRATCH_ROOT_INVALID")
    try:
        if (parent.resolve(strict=True) != parent or not parent.is_dir()
                or not os.access(parent, os.W_OK | os.X_OK)):
            _red("SCRATCH_ROOT_INVALID")
        # Reuse the SQLite capture's mount policy; do not weaken its guard.
        scratch._storage_type(parent)
    except (OSError, ValueError, RuntimeError):
        _red("SCRATCH_ROOT_INVALID")
    return parent


def _private_worker_checkout(repo, target, candidate_sha, tree):
    """Copy the already-admitted offhost Git workspace without hardlinks.

    Source-engineering preflight has verified detached HEAD, no credential
    config/remotes/alternates and the compiled native codec. Do not invoke
    git fetch or share a mutable worktree. Both copies have their own source,
    Git index, native codec and per-worker home. No host or deployment access.
    """
    try:
        if (target.exists() or target.is_symlink()
                or (repo / ".git").is_symlink() or not (repo / ".git").is_dir()):
            _red("SOURCE_WORKER_COPY_INVALID")
        for alias in ("alternates", "http-alternates"):
            path = repo / ".git/objects/info" / alias
            if path.exists() or path.is_symlink():
                _red("SOURCE_WORKER_COPY_INVALID")
        _verify_checkout(repo, candidate_sha, tree)
        shutil.copytree(repo, target, symlinks=True)
        target.chmod(0o700)
        _verify_checkout(target, candidate_sha, tree)
        native = repo / "_rc6_json_bound.so"
        if native.exists():
            with native.open("rb") as source, (target / native.name).open("rb") as copied:
                if hashlib.file_digest(source, "sha256").digest() != hashlib.file_digest(copied, "sha256").digest():
                    _red("SOURCE_WORKER_COPY_INVALID")
        _verify_checkout(repo, candidate_sha, tree)
        return target
    except (OSError, shutil.Error):
        _red("SOURCE_WORKER_COPY_INVALID")


def run(candidate_sha: str, source_tree_sha: str, *, repo: Path,
        shard_count: int, output_junit: Path,
        max_workers: int | None = None,
        retired_nodeids: list[str] | tuple[str, ...] = (),
        progress=None, sdk_profiles=False, diagnostic_progress=None, governed_concurrent=False,
        schedule_diagnostic=None, a14_history=None, a14_archive=None) -> dict:
    """Discover globally, execute exact IDs concurrently, attest actual XML."""
    repo = Path(repo).resolve(strict=True)
    output_junit = Path(output_junit)
    if max_workers is None:
        max_workers = shard_count
    if (type(max_workers) is not int or type(shard_count) is not int
            or not 1 <= max_workers <= shard_count <= 16):
        _red()
    if type(governed_concurrent) is not bool or (governed_concurrent and not 2 <= max_workers <= 4):
        _red("SOURCE_WORKER_COPY_INVALID")
    if not isinstance(retired_nodeids, (tuple, list)):
        _red()
    retired = list(retired_nodeids)
    if len(set(retired)) != len(retired) or any(
            not isinstance(item, str) or "[" in item
            for item in retired):
        _red()
    if (progress is not None and not callable(progress)
            or diagnostic_progress is not None and not callable(diagnostic_progress)):
        _red("SUBPROCESS_INVALID")

    def notify(stage: str, index: int = -1, completed: int = 0) -> None:
        # Fixed public phase + bounded counters only; never test IDs or logs.
        if progress is not None:
            progress(stage, index, completed)

    notify("SOURCE_CHECKOUT")
    _verify_checkout(repo, candidate_sha, source_tree_sha)
    args = _test_args(repo)
    env_base = os.environ.copy()
    env_base.pop("PYTEST_ADDOPTS", None)
    env_base.pop("PYTEST_PLUGINS", None)
    env_base.pop("RC6_CI_MODULE_TRACE", None)
    # Nested runner tests may inherit their parent's active scope. Only
    # this invocation's explicit profiles own a new process receipt.
    env_base.pop("RC6_CI_SDK_SCOPE", None)
    env_base.pop("RC6_CI_SDK_SCOPE_RECEIPT", None)
    env_base["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    env_base["RC6_CI_IDENTITY_PROOF"] = "1"
    env_base["RC6_CI_SOURCE_SHA"] = candidate_sha
    env_base["RC6_CI_SOURCE_TREE_SHA"] = source_tree_sha
    python = sys.executable
    plugin = ["-p", "scripts.rc6_ci_pytest_identity",
              "-p", "no:cacheprovider"]
    start = time.monotonic()
    disk_parent = _disk_backed_temp_parent(repo)
    with tempfile.TemporaryDirectory(prefix="rc6-ci-parallel-", dir=disk_parent) as temp:
        temp_dir = Path(temp)
        notify("COLLECTION")
        collected = temp_dir / "collected.json"
        collect_env = {**env_base, "RC6_CI_MANIFEST_PATH": str(collected)}
        if sdk_profiles:
            try:
                collect_env = sdk.scope_environment(collect_env, repo, "ARCHIVE_DISCOVERY", temp_dir / "discovery-scope.json")
            except (ValueError, OSError):
                _red("SDK_SCOPE_INVALID")
        collect = _invoke([python, "-m", "pytest", *plugin,
                           "--collect-only", "-q", *args],
                          cwd=repo, env=collect_env)
        if collect.returncode != 0:
            _red(_collection_failure_reason(collect))
        if sdk_profiles:
            try:
                sdk.verify_scope_receipt(temp_dir / "discovery-scope.json", "ARCHIVE_DISCOVERY")
            except (ValueError, OSError):
                _red("SDK_SCOPE_INVALID")
        if collected.is_symlink():
            _red("COLLECTION_MANIFEST_ALIAS")
        if not collected.is_file():
            _red("COLLECTION_MANIFEST_MISSING")
        try:
            manifest = json.loads(collected.read_text(encoding="utf-8"))
            parsed = shards._validate_manifest(manifest)
        except (ValueError, OSError, TypeError, shards.ShardQuorumRed):
            _red("COLLECTION_MANIFEST_INVALID")
        if (parsed["source_sha"] != candidate_sha or
                parsed["source_tree_sha"] != source_tree_sha):
            _red("COLLECTION_SOURCE_MISMATCH")
        try:
            discovered_total = parsed["discovered"]
            # Verify every explicitly retired test exists in global
            # automatic discovery before excluding it from execution.
            # The retirement registry stores base nodeids, whereas pytest
            # expands parametrized cases into base[case]. Preserve the
            # historical exact-base retirement semantics without dropping
            # neighboring tests or accepting a missing retired test.
            bases = {item.split("[", 1)[0] for item in parsed["nodeids"]}
            retired_bases = set(retired)
            if retired_bases - bases:
                _red("RETIRED_TEST_NOT_COLLECTED")
            selected = [item for item in parsed["nodeids"]
                        if item.split("[", 1)[0] not in retired_bases]
            retired_testcases = discovered_total - len(selected)
            a14_proof = None
            if a14_history is not None or a14_archive is not None:
                # No retired-base widening. All 351 exact old nodes must have
                # passed on immutable main before they move from this selection.
                from scripts import rc6_a14_canonical_route as a14
                if not sdk_profiles or not governed_concurrent:
                    _red("COLLECTION_PARTITION_INVALID")
                try:
                    selected, a14_proof = a14.replay_and_project(
                        "product", current_nodes=selected, historical=a14_history, prior_archive=a14_archive,
                        scratch=disk_parent, reviewed_root=repo, env=env_base)
                except (ValueError, OSError):
                    _red("COLLECTION_PARTITION_INVALID")
            if not selected or retired_testcases < len(retired):
                _red("COLLECTION_INVALID")
            if sdk_profiles:
                try:
                    active_ids, archive_ids, sdk_policy_sha = sdk.policy_partition(repo, parsed["nodeids"], selected)
                except (ValueError, OSError):
                    _red("SDK_SCOPE_INVALID")
            if retired or a14_proof is not None:
                parsed = shards.manifest(candidate_sha, source_tree_sha, selected)
            groups = shards.partition(parsed, shard_count)
        except ParallelRunnerRed:
            raise
        except (ValueError, OSError, TypeError, shards.ShardQuorumRed):
            _red("COLLECTION_PARTITION_INVALID")
        collection_ms = round((time.monotonic() - start) * 1000)
        notify("COLLECTION_COMPLETE")
        progress_lock = threading.Lock()
        finished_shards = 0

        def run_subset(i: int, runner_dir: Path, ids: list[str], scope=None,
                       worker_repo=repo, worker_env=None) -> dict:
            runner_dir.mkdir(mode=0o700)
            executed = runner_dir / "executed.json"
            xml_path = runner_dir / "junit.xml"
            # Keep tmp_path below the same private, disk-backed run root,
            # but do not spend Linux's 107-byte pathname AF_UNIX budget on
            # the nested shard/SDK evidence directories. Every shard/scope
            # owns a distinct basetemp and the outer TemporaryDirectory
            # cleans it together with the evidence.
            scope_code = {None: "n", "ACTIVE": "a", "ARCHIVE_FIXTURES": "h"}[scope]
            isolated_base = temp_dir / f"t{i:02d}{scope_code}"
            internal_error_file = runner_dir / "internalerror.json"
            test_failure_file = runner_dir / "first-failure.json"
            test_failures_dir = runner_dir / "failure-details"
            test_failures_dir.mkdir(mode=0o700)
            env = {**env_base, **(worker_env or {}), "RC6_CI_MANIFEST_PATH": str(executed),
                   "RC6_CI_MODULE_TRACE": "1",
                   "RC6_CI_INTERNAL_ERROR_PATH": str(internal_error_file),
                   "RC6_CI_FAILURE_PATH": str(test_failure_file),
                   "RC6_CI_FAILURES_DIR": str(test_failures_dir)}
            scope_receipt = runner_dir / "sdk-scope.json"
            if scope is not None:
                try:
                    env = sdk.scope_environment(env, worker_repo, scope, scope_receipt)
                except (ValueError, OSError):
                    _red("SDK_SCOPE_INVALID")
            result = _invoke([python, "-m", "pytest", *plugin, "-q",
                              "-o", "xfail_strict=true",
                              f"--junitxml={xml_path}", f"--basetemp={isolated_base}",
                              "--", *ids], cwd=worker_repo, env=env)
            # Inspect the actual process outcome FIRST. A missing collection
            # receipt after SIGKILL or pytest failure must not hide the signal
            # or nonzero exit behind SHARD_REPORT_INVALID.
            if result.returncode != 0:
                missing_module = (_missing_selected_nodeid_module(result, worker_repo)
                                  if result.returncode == 4 else None)
                failure_module = (missing_module or
                    _failed_module_from_junit(xml_path, worker_repo)
                    or _failed_module_from_pytest_summary(result, worker_repo))
                detail = (_verified_internalerror_sidecar(internal_error_file, worker_repo)
                          if result.returncode in (1, 3) else None)
                # A sessionfinish failure may unwind pytest with code 1
                # after every test passed; accept only its typed private
                # receipt, never infer it from stdout or change the RED exit.
                if result.returncode == 1 and (not detail or detail.get("phase") != "sessionfinish"):
                    detail = None
                reason = ("SHARD_PROCESS_SIGNAL" if type(result.returncode) is int
                          and result.returncode < 0 else
                          "SHARD_PYTEST_NODEID_NOT_FOUND" if missing_module
                          else "SHARD_PYTEST_INTERNAL_ERROR" if result.returncode == 3 or detail
                          else "SHARD_PYTEST_NONZERO")
                test_failure = (_verified_test_failure_sidecar(
                    test_failure_file, worker_repo) if result.returncode > 0 else None)
                failure_bases, failure_bases_truncated = _failed_test_bases_from_junit(
                    xml_path, worker_repo, selected_nodeids=ids)
                failure_details = (_verified_test_failure_details(
                    test_failures_dir, worker_repo, failure_bases)
                    if result.returncode > 0 else [])
                completed_red = (
                    (max_workers == 1 or governed_concurrent) and result.returncode == 1
                    and reason == "SHARD_PYTEST_NONZERO"
                    and _verified_completed_failed_subset(
                        executed, xml_path,
                        shards.manifest(candidate_sha, source_tree_sha, ids),
                        scope, scope_receipt))
                _red(reason, failure_module=failure_module,
                     last_active_module=_last_active_module_from_output(result, worker_repo),
                     process_exit_code=result.returncode, internal_error=detail,
                     failed_test_bases=failure_bases,
                     failed_test_bases_truncated=failure_bases_truncated,
                     test_failure=test_failure, test_failure_details=failure_details,
                     completed_failed_subset=completed_red)
            if not executed.is_file() or executed.is_symlink():
                _red("SHARD_REPORT_INVALID",
                     last_active_module=_last_active_module_from_output(result, worker_repo),
                     process_exit_code=result.returncode)
            try:
                actual = json.loads(executed.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                _red("SHARD_REPORT_INVALID",
                     last_active_module=_last_active_module_from_output(result, worker_repo),
                     process_exit_code=result.returncode)
            if scope is not None:
                try:
                    sdk.verify_scope_receipt(scope_receipt, scope)
                    # The part must match its declared subset, not merely
                    # any valid subset of globally discovered nodeids.
                    if actual["nodeids"] != sorted(ids):
                        _red("SDK_SCOPE_INVALID")
                except (ValueError, OSError, KeyError):
                    _red("SDK_SCOPE_INVALID")
            return {"shard_index": i, "manifest": actual, "junit_file": xml_path,
                    "pytest_exit_code": result.returncode}

        diagnostic_rows = []
        ordinary_failures = []
        diagnostic_lock = threading.RLock()

        def diagnostic_scan(complete):
            return {"schema": "rc6.ci.red-diagnostic-scan.v1",
                    "status": "RED", "complete": complete,
                    "shard_count": shard_count,
                    "attempted_shards": len({row["index"] for row in diagnostic_rows}),
                    "subsets": sorted(diagnostic_rows, key=lambda r: (r["index"], r["scope"]))}

        def publish_red_progress():
            if ordinary_failures and diagnostic_progress is not None:
                diagnostic_progress(diagnostic_scan(False))

        def serial_subset(i, runner_dir, ids, scope=None, worker_repo=repo, worker_env=None):
            try:
                result = run_subset(i, runner_dir, ids, scope, worker_repo, worker_env)
                # Check a successful subset before starting the next one.
                # A RED elsewhere must not conceal corrupt SUCCESS evidence.
                try:
                    verify_junit(parsed, result["manifest"], result["junit_file"],
                                 result["pytest_exit_code"], required_nodeids=ids)
                except (OSError, ValueError, JunitQuorumRed):
                    _red("JUNIT_QUORUM_INVALID")
            except ParallelRunnerRed as error:
                row = {"index": i, "scope": scope or "ALL", "status": "RED",
                       "reason": error.reason,
                       "completed_failed_subset": error.completed_failed_subset,
                       "failed_test_bases": error.failed_test_bases,
                       "failed_test_bases_truncated": error.failed_test_bases_truncated,
                       "test_failure_details": error.test_failure_details}
                with diagnostic_lock:
                    diagnostic_rows.append(row)
                    if not error.completed_failed_subset:
                        publish_red_progress()
                        raise
                    # Retain bounded diagnostics, not traceback frames holding
                    # subprocess output or private execution buffers.
                    ordinary_failures.append(error.with_traceback(None))
                    publish_red_progress()
                # Never continue from a mutated checkout even if test XML
                # looked complete. New subset always runs a fresh pytest.
                _verify_checkout(worker_repo, candidate_sha, source_tree_sha)
                return None
            if governed_concurrent:
                _verify_checkout(worker_repo, candidate_sha, source_tree_sha)
            with diagnostic_lock:
                diagnostic_rows.append({"index": i, "scope": scope or "ALL", "status": "PASS"})
                publish_red_progress()
            return result

        def run_one(i: int, worker_repo=repo, worker_env=None) -> dict | None:
            nonlocal finished_shards
            with progress_lock:
                notify("SHARD_RUNNING", i, finished_shards)
            runner_dir = temp_dir / f"shard-{i}"
            execute = serial_subset if max_workers == 1 or governed_concurrent else run_subset
            if sdk_profiles:
                runner_dir.mkdir(mode=0o700)
                pieces = []
                for scope, allowed in (("ACTIVE", active_ids), ("ARCHIVE_FIXTURES", archive_ids)):
                    ids = [n for n in groups[i] if n in allowed]
                    if ids:
                        pieces.append(execute(i, runner_dir / scope.lower(), ids, scope, worker_repo, worker_env))
                if any(piece is None for piece in pieces):
                    return None  # RED shard: no combined XML or success receipt.
                xml_path = runner_dir / "junit-combined.xml"
                try:
                    actual = sdk.combine_verified_shard(parsed, groups[i], pieces, xml_path)
                except (OSError, ValueError, JunitQuorumRed, shards.ShardQuorumRed):
                    _red("JUNIT_QUORUM_INVALID")
                out = {"shard_index": i, "manifest": actual, "junit_file": xml_path, "pytest_exit_code": 0}
            else:
                out = execute(i, runner_dir, groups[i], None, worker_repo, worker_env)
                if out is None:
                    return None
            with progress_lock:
                finished_shards += 1
                notify("SHARD_COMPLETE", i, finished_shards)
            return out

        started_parallel = time.monotonic()
        # Separate, opt-in, in-memory observation; never included in a receipt.
        schedule = None
        if governed_concurrent and callable(schedule_diagnostic):
            try:
                from scripts.rc6_ci_shard_schedule_diagnostic import ShardScheduleDiagnostic
                schedule = ShardScheduleDiagnostic(shard_count, max_workers, scheduler="DYNAMIC_FIFO")
            except Exception:
                pass

        def observe_schedule(operation, *args):
            if schedule is not None:
                try:
                    getattr(schedule, operation)(*args)
                except Exception:
                    pass

        receipts = []
        if max_workers == 1:
            # Execute one fresh pytest child at a time. Continue only after
            # fully accounted ordinary test REDs; integrity/infra errors
            # still stop immediately. No failed scan can reach quorum/export.
            try:
                for i in range(shard_count):
                    item = run_one(i)
                    if item is not None:
                        receipts.append(item)
            except ParallelRunnerRed as error:
                if ordinary_failures:
                    error.diagnostic_scan = diagnostic_scan(False)
                raise
            if ordinary_failures:
                error = ordinary_failures[0]
                error.diagnostic_scan = diagnostic_scan(True)
                raise error
        elif governed_concurrent:
            # Private worker lanes use non-aliased Git copies and private
            # home/caches. A lane never runs two pytest processes concurrently.
            # Assign the next available whole shard, not a fixed lane stride.
            # Ordinary fully-accounted REDs continue diagnostic coverage;
            # infrastructure/identity errors stop scheduling new work.
            stop = threading.Event()
            dispatch_lock = threading.Lock()
            next_shard = 0

            def claim_next_shard(lane):
                # Assign only an existing, exact partition index. The worker
                # stays private and serial; no shard is split, re-run or lost.
                nonlocal next_shard
                with dispatch_lock:
                    if stop.is_set() or next_shard >= shard_count:
                        return None
                    index = next_shard
                    next_shard += 1
                    observe_schedule("claimed", index, lane)
                    return index

            def stop_dispatch():
                # Atomic with claiming; a started shard is joined normally.
                with dispatch_lock:
                    stop.set()

            contexts = []
            for lane in range(max_workers):
                worker = temp_dir / f"w{lane}"
                worker.mkdir(mode=0o700)
                worker_repo = _private_worker_checkout(repo, worker / "repo", candidate_sha, source_tree_sha)
                private = {}
                for key, name in (("HOME", "home"), ("TMPDIR", "tmp"),
                                  ("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"),
                                  ("XDG_RUNTIME_DIR", "runtime"), ("MPLCONFIGDIR", "mpl")):
                    folder = worker / name
                    folder.mkdir(mode=0o700)
                    private[key] = str(folder)
                contexts.append((worker_repo, private))
            def lane_work(lane):
                obtained = []
                worker_repo, private = contexts[lane]
                try:
                    while True:
                        i = claim_next_shard(lane)
                        if i is None:
                            break
                        try:
                            _verify_checkout(worker_repo, candidate_sha, source_tree_sha)
                            item = run_one(i, worker_repo, private)
                            if item is not None:
                                obtained.append(item)
                        finally:
                            observe_schedule("returned", i)
                    _verify_checkout(worker_repo, candidate_sha, source_tree_sha)
                    return obtained
                except BaseException:
                    # Stop future assignments on any unexpected worker exit;
                    # the original exception is still propagated unchanged.
                    stop_dispatch()
                    raise
            hard_error = None
            observe_schedule("dispatch")
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(lane_work, lane) for lane in range(max_workers)]
                for future in as_completed(futures):
                    try:
                        receipts.extend(future.result())
                    except (ParallelRunnerRed, OSError, ValueError) as error:
                        stop_dispatch()
                        if hard_error is None:
                            hard_error = error if isinstance(error, ParallelRunnerRed) else ParallelRunnerRed("SUBPROCESS_INVALID")
            _verify_checkout(repo, candidate_sha, source_tree_sha)
            observe_schedule("join")
            if hard_error is not None:
                if any(row["status"] == "RED" for row in diagnostic_rows):
                    hard_error.diagnostic_scan = diagnostic_scan(False)
                raise hard_error
            if ordinary_failures:
                error = ordinary_failures[0]
                error.diagnostic_scan = diagnostic_scan(True)
                raise error
        else:
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(run_one, i) for i in range(shard_count)]
                # All concurrent results must enter the exact JUnit quorum.
                for future in as_completed(futures):
                    receipts.append(future.result())
        test_ms = round((time.monotonic() - started_parallel) * 1000)
        started_quorum = time.monotonic()
        notify("JUNIT_QUORUM", -1, finished_shards)
        try:
            receipt = verify_parallel(parsed, receipts, shard_count, output_junit)
        except (ValueError, OSError, JunitQuorumRed, shards.ShardQuorumRed):
            _red("JUNIT_QUORUM_INVALID")
        receipt["phase_elapsed_ms"] = {"collect": collection_ms,
                                       "parallel_test": test_ms,
                                       "quorum": round((time.monotonic() - started_quorum) * 1000)}
        receipt["ci_activated"] = False  # The pilot alone cannot certify release.
        receipt["globally_discovered"] = discovered_total
        receipt["retired"] = sorted(retired)
        receipt["retired_testcases"] = retired_testcases
        if a14_proof is not None:
            from scripts import rc6_a14_canonical_route as a14
            receipt["a14_route"] = a14.complete_current(a14_proof, role="product", executed=receipt["executed"])
        receipt["execution_workers"] = max_workers
        if governed_concurrent:
            receipt["worker_isolation"] = "PRIVATE_CHECKOUT_PER_WORKER"
        if sdk_profiles:
            from scripts.rc6_iol_offhost import _fixture_selection
            focused_archive = {n for n in archive_ids if any(sdk.selector_matches(n, selector)
                               for selector in _fixture_selection())}
            if not focused_archive:
                _red("SDK_SCOPE_INVALID")
            receipt["sdk_partition"] = {
                "schema": "rc6.ci.sdk-partition.v1",
                "policy_sha256": sdk_policy_sha,
                "active_collected_executed": len(active_ids),
                "archive_collected_executed": len(archive_ids),
                "active_collection_sha256": shards.manifest(candidate_sha, source_tree_sha, sorted(active_ids))["collection_sha256"],
                "archive_collection_sha256": shards.manifest(candidate_sha, source_tree_sha, sorted(archive_ids))["collection_sha256"],
                "focused_archive_collected_executed": len(focused_archive),
                "focused_archive_sha256": sdk.nodeid_set_digest(focused_archive),
                "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                "active_scope_verified": "SDK_ABSENT",
                "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY",
            }
        if schedule is not None:
            try:
                from scripts.rc6_ci_shard_schedule_diagnostic import publish
                publish(schedule, schedule_diagnostic)
            except Exception:
                pass
        return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-tree-sha", required=True)
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--shards", required=True, type=int)
    parser.add_argument("--output-junit", required=True, type=Path)
    parser.add_argument("--source-engineering", action="store_true",
                        help="source-only exact product regression; never a release receipt")
    parser.add_argument("--source-workers", type=int, choices=SOURCE_ENGINEERING_WORKER_OPTIONS,
                        default=None, help="bounded source-only worker count")
    parser.add_argument("--a14-history", type=Path, default=None)
    parser.add_argument("--a14-prior-evidence", type=Path, default=None)
    parser.add_argument("--schedule-diagnostic", action="store_true",
                        help="opt-in offhost terminal timing on successful exact source quorum")
    args = parser.parse_args(argv)
    if (args.a14_history is not None or args.a14_prior_evidence is not None) and not args.source_engineering:
        parser.error("--a14-history requires --source-engineering")
    if args.source_workers is not None and not args.source_engineering:
        parser.error("--source-workers requires --source-engineering")
    if args.schedule_diagnostic and not args.source_engineering:
        parser.error("--schedule-diagnostic requires --source-engineering")
    observations = []
    try:
        if args.source_engineering:
            from scripts import rc6_dual_suite_plan as dual
            try:
                retired = dual.source_engineering_retired(args.repo)
            except (ValueError, OSError):
                raise _red("TEST_POLICY_INVALID") from None
            from scripts import rc6_a14_canonical_route as a14
            archive=a14.reviewed_archive(args.repo,"product",acquired=args.a14_prior_evidence,replay_root=args.a14_history)
            proof = run(args.source_sha, args.source_tree_sha, repo=args.repo,
                        shard_count=args.shards, max_workers=args.source_workers or SOURCE_ENGINEERING_WORKERS,
                        output_junit=args.output_junit,
                        retired_nodeids=retired, sdk_profiles=True, governed_concurrent=True,
                        **({"a14_history": args.a14_history} if args.a14_history is not None else {}),
                        **({"a14_archive": archive} if archive is not None else {}),
                        **({"schedule_diagnostic": observations.append} if args.schedule_diagnostic else {}))
            proof["status"] = "SOURCE_ENGINEERING_PRODUCT_QUORUM_GREEN"
            proof["artifact_admission"] = False
            proof["automatic_go"] = False
        else:
            proof = run(args.source_sha, args.source_tree_sha, repo=args.repo,
                        shard_count=args.shards, output_junit=args.output_junit)
    except (ParallelRunnerRed, OSError, ValueError) as error:
        if args.source_engineering:
            try:
                receipt = source_red_diagnostic(error, args.repo, args.source_sha, args.source_tree_sha)
                print(SOURCE_RED_PREFIX + json.dumps(receipt, separators=(",", ":"), sort_keys=True),
                      file=sys.stderr)
            except (ValueError, TypeError, OSError, subprocess.SubprocessError):
                print("RC6_PARALLEL_PILOT=RED|automatic_go=NO", file=sys.stderr)
        else:
            print("RC6_PARALLEL_PILOT=RED|automatic_go=NO", file=sys.stderr)
        return 2
    print("RC6_PARALLEL_PILOT=" + json.dumps(proof, separators=(",", ":"), sort_keys=True))
    if len(observations) == 1:
        try:
            print("RC6_SHARD_SCHEDULE_DIAGNOSTIC=" +
                  json.dumps(observations[0], separators=(",", ":"), sort_keys=True), file=sys.stderr)
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

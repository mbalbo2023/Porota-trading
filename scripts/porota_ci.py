#!/usr/bin/env python3
"""Run automatic code discovery once and emit a compact, truthful CI receipt.

Retired workflow assertions are selected by exact test identity in the reviewed
policy. Neighboring application tests remain automatically collected. Raw test
output and JUnit are not release artifacts.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time


def _policy(root):
    import yaml
    policy = yaml.safe_load((root / "ops/policy/test-policy.yaml").read_text())
    governance, scope = policy["test_governance"], policy["productive_scope"]
    if governance["automatic_discovery_required"] is not True or governance["manual_test_file_allowlist_as_primary_ci"] is not False or scope["roots"] != ["."]:
        raise ValueError("AUTOMATIC_DISCOVERY_REQUIRED")
    arguments = []
    for item in scope.get("exclusions", []):
        if not all(item.get(key) for key in ("path", "classification", "reason", "successor", "owner")):
            raise ValueError("EXCLUSION_METADATA_REQUIRED")
        if not (root / item["path"]).is_file() or not (root / item["successor"]).is_file():
            raise ValueError("EXCLUSION_SOURCE_REQUIRED")
        arguments.append("--ignore=" + item["path"])
    from scripts import rc6_dual_suite_plan as dual
    arguments.extend(dual.collection_args(root, scope))
    entries = dual.product_retirement_entries(root, scope)
    return arguments, entries


def _python_path(root, path):
    try:
        path = Path(path)
        path = (path if path.is_absolute() else root / path).resolve(strict=True)
        relative = path.relative_to(root.resolve()).as_posix()
        if path.is_file() and re.fullmatch(r'[A-Za-z0-9_./-]{1,500}\.py', relative):
            return relative
    except (OSError, RuntimeError, TypeError, ValueError):
        pass
    return None


def _failure_location(root, nodeid, phase, path, lineno, exception_type=None):
    """Only source coordinates cross the receipt boundary, never error text."""
    relative = _python_path(root, path)
    if (relative is None or phase not in {'collect', 'setup', 'call', 'teardown'}
            or type(lineno) is not int or not 1 <= lineno <= 10_000_000):
        return None
    parts = nodeid.split('[', 1)[0].split('::') if isinstance(nodeid, str) else []
    source = _python_path(root, parts[0]) if parts else None
    identity = (source + ''.join('::' + part for part in parts[1:])
                if source and all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', part)
                                  for part in parts[1:]) else relative)
    result = {'nodeid': identity, 'phase': phase, 'path': relative, 'lineno': lineno}
    if isinstance(exception_type, str) and re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}', exception_type):
        result['exception_type'] = exception_type
    return result


class _Receipt:
    def __init__(self, root, output, identity):
        self.root, self.output, self.identity = root, output, identity
        _, self.retirement = _policy(root)
        self.collected = 0
        self.executed = set()
        self.retired = []
        self.failure_ids = set()
        self.failure_locations = {}
        self.failed = self.errors = self.skipped = 0
        self._last_progress_module = None
        self._last_progress_at = 0.0

    def _report_location(self, report, phase):
        location = getattr(report, 'location', None)
        if isinstance(location, (tuple, list)) and len(location) >= 2 and type(location[1]) is int:
            value = _failure_location(self.root, report.nodeid, phase, location[0], location[1] + 1)
            if value:
                self.failure_locations.setdefault((report.nodeid, phase), value)

    def pytest_exception_interact(self, node, call, report):
        if not report.failed or call.excinfo is None:
            return
        # Follow structured causes for wrapped import/collection errors. Never
        # stringify exceptions, locals, assertion values or pytest longrepr.
        error, seen = call.excinfo.value, set()
        while error is not None and id(error) not in seen and len(seen) < 8:
            seen.add(id(error))
            trace = error.__traceback__
            while trace is not None:
                value = _failure_location(self.root, report.nodeid, call.when,
                                          trace.tb_frame.f_code.co_filename, trace.tb_lineno,
                                          type(error).__name__)
                if value:
                    self.failure_locations[(report.nodeid, call.when)] = value
                trace = trace.tb_next
            if isinstance(error, SyntaxError):
                value = _failure_location(self.root, report.nodeid, call.when,
                                          error.filename, error.lineno, type(error).__name__)
                if value:
                    self.failure_locations[(report.nodeid, call.when)] = value
            cause = error.__cause__
            error = cause if cause is not None else (None if error.__suppress_context__ else error.__context__)

    def pytest_collection_modifyitems(self, session, config, items):
        import pytest
        kept, retired = [], []
        matched = set()
        for item in items:
            identity = item.nodeid.split("[", 1)[0]
            if identity in self.retirement:
                retired.append(item)
                matched.add(identity)
            else:
                kept.append(item)
        missing = set(self.retirement) - matched
        if missing:
            raise pytest.UsageError("RETIRED_TEST_NOT_FOUND:" + ",".join(sorted(missing)))
        self.collected = len(kept)
        self.retired = sorted(matched)
        if retired:
            config.hook.pytest_deselected(items=retired)
        items[:] = kept
        # Fail-closed progress snapshot survives SIGKILL before sessionfinish.
        self._checkpoint_progress(None)

    def _checkpoint_progress(self, module):
        receipt = _failclosed_start_receipt(
            self.output, self.identity, "PYTEST_IN_PROGRESS")
        receipt["collected"] = self.collected
        receipt["executed"] = len(self.executed)
        if module is not None:
            receipt["active_test_module"] = module
        self.output.write_text(json.dumps(receipt, sort_keys=True) + "\n")
        self._last_progress_at = time.monotonic()
        self._last_progress_module = module

    def pytest_runtest_logstart(self, nodeid, location):
        # File-only allowlisted identity, never parameter values/assertions.
        module = _python_path(self.root, nodeid.split("::", 1)[0])
        now = time.monotonic()
        if module is not None and (
                module != self._last_progress_module or
                now - self._last_progress_at >= 20):
            self._checkpoint_progress(module)

    def pytest_runtest_logreport(self, report):
        if report.when == "call":
            self.executed.add(report.nodeid)
        if report.failed:
            self.failure_ids.add(report.nodeid.split("[", 1)[0])
            self._report_location(report, report.when)
            if report.when == "call":
                self.failed += 1
            else:
                self.errors += 1
        if report.skipped:
            self.skipped += 1

    def pytest_collectreport(self, report):
        if report.failed:
            self.errors += 1
            self.failure_ids.add(report.nodeid.split("[", 1)[0])
            self._report_location(report, 'collect')

    def pytest_sessionfinish(self, session, exitstatus):
        passed = (exitstatus == 0 and self.collected > 0 and len(self.executed) == self.collected
                  and self.failed == self.errors == self.skipped == 0)
        locations = {json.dumps(value, sort_keys=True): value for value in self.failure_locations.values()}
        receipt = {"schema": "porota.code-tests.v1", **self.identity,
                   "status": "PASS" if passed else "FAIL", "collected": self.collected,
                   "executed": len(self.executed), "failed": self.failed, "errors": self.errors,
                   "skipped": self.skipped, "retired": self.retired,
                   "failure_ids": sorted(self.failure_ids),
                   "failure_locations": [locations[key] for key in sorted(locations)]}
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.output.write_text(json.dumps(receipt, sort_keys=True) + "\n")


def pytest_configure(config):
    """Loaded explicitly with -p; normal repository test runs do not enable it."""
    if os.getenv("POROTA_CI_RECEIPT_PATH"):
        config.pluginmanager.register(_Receipt(
            Path.cwd(), Path(os.environ["POROTA_CI_RECEIPT_PATH"]),
            json.loads(os.environ["POROTA_CI_IDENTITY"])), "porota-receipt")


def _failclosed_start_receipt(output, identity, phase, *, process_exit=None, progress=None,
                              diagnostic_scan=None):
    """Leave a small public FAIL receipt if source preflight or pytest dies early.

    Never interpret absence of pytest_sessionfinish as success, never leak the
    suppressed pytest output, environment, assertion values or private paths.
    Completed pytest still atomically supplies its normal authoritative report.
    """
    if phase not in {"SOURCE_PRECHECK_PENDING", "PYTEST_PRECHECK_PENDING",
                     "PYTEST_FINAL_RECEIPT_ABSENT", "PYTEST_IN_PROGRESS",
                     "GOVERNED_SHARD_QUORUM_REJECTED",
                     "GOVERNED_SHARD_IN_PROGRESS",
                     "MANAGED_CI_RECEIPT_UNVERIFIED",
                     "A14_IMAGE_PRIOR_ARCHIVE_UNVERIFIED", "A14_IMAGE_PRIVATE_LANES_REQUIRED",
                     "A14_IMAGE_PRODUCT_QUORUM_UNVERIFIED", "A14_IMAGE_CONTEXT_REQUIRED",
                     "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED"}:
        raise ValueError("CI_RECEIPT_PHASE_INVALID")
    safe = {}
    for key, pattern in (("source_sha", r"[0-9a-f]{40}"),
                         ("source_tree", r"[0-9a-f]{40}"),
                         ("image_id", r"sha256:[0-9a-f]{64}")):
        value = identity.get(key)
        safe[key] = value if isinstance(value, str) and re.fullmatch(pattern, value) else "NO_VERIFICADO"
    receipt = {
        "schema": "porota.code-tests.v1", **safe, "status": "FAIL",
        "collected": 0, "executed": 0, "failed": 0, "errors": 1,
        "skipped": 0, "retired": [],
        "failure_ids": ["CI_RUNNER_NO_COMPLETION_RECEIPT"],
        "failure_locations": [], "runner_phase": phase,
    }
    if type(process_exit) is int:
        receipt["process_exit_class"] = (
            "SIGNAL" if process_exit < 0
            else "NO_REPORT_ZERO_EXIT" if process_exit == 0
            else "NO_REPORT_NONZERO_EXIT")
        if -128 <= process_exit <= 255:
            receipt["process_exit_code"] = process_exit
    if progress is not None:
        if (type(progress) is not dict or set(progress) != {"stage", "index", "completed"}
                or progress["stage"] not in {
                    "SOURCE_CHECKOUT", "COLLECTION", "COLLECTION_COMPLETE",
                    "SHARD_RUNNING", "SHARD_COMPLETE", "JUNIT_QUORUM"}
                or type(progress["index"]) is not int
                or type(progress["completed"]) is not int
                or not -1 <= progress["index"] < 16
                or not 0 <= progress["completed"] <= 16
                or (progress["stage"] in {"SHARD_RUNNING", "SHARD_COMPLETE"}
                    and progress["index"] < 0)
                or (progress["stage"] not in {"SHARD_RUNNING", "SHARD_COMPLETE"}
                    and progress["index"] != -1)):
            raise ValueError("CI_PROGRESS_METADATA_INVALID")
        receipt["progress_stage"] = progress["stage"]
        receipt["progress_shard_index"] = progress["index"]
        receipt["progress_completed_shards"] = progress["completed"]
    if diagnostic_scan is not None:
        # Produced only by the serial runner's bounded, source-only diagnostic
        # scan. This is progress, never a complete governed PASS receipt.
        receipt["diagnostic_scan"] = diagnostic_scan
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replacement retains the previous valid FAIL envelope if the
    # outer Docker/Actions deadline kills a writer mid-checkpoint.
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=str(output.parent),
                prefix=".porota-ci-receipt-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json.dumps(receipt, sort_keys=True) + "\n")
        os.replace(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return receipt


def _cgroup_oom_kills():
    """Read only the cgroup-v2 oom_kill counter; no paths or raw logs exported."""
    try:
        with open("/sys/fs/cgroup/memory.events", encoding="ascii") as handle:
            raw = handle.read(4097)
        if len(raw) > 4096:
            return None
        fields = [line.split() for line in raw.splitlines()]
        matches = [value for field, value in fields if field == "oom_kill"]
        if len(matches) != 1 or not matches[0].isdigit():
            return None
        count = int(matches[0])
        return count if 0 <= count <= 2**50 else None
    except (OSError, UnicodeError, ValueError, TypeError):
        return None


def _image_worker_count(root, oom_count):
    """Only the constrained exact image can select two private test lanes.

    Unknown capacity, unknown OOM counter or insufficient effective 6-GiB
    container headroom preserves the already-qualified serial gate. No host
    access, stress probe or change to Docker limits.
    """
    if root != Path("/app") or type(oom_count) is not int or oom_count < 0:
        return 1
    try:
        limit = (Path("/sys/fs/cgroup") / "memory.max").read_text(encoding="ascii").strip()
        if not limit.isdigit() or not 5*1024**3 <= int(limit) <= 6*1024**3:
            return 1
        from scripts.rc6_ci_source_product import observed_source_capacity
        cpus, memory = observed_source_capacity()
        if type(cpus) is int and cpus >= 2 and type(memory) is int and memory >= 5*1024**3:
            return 2
    except (OSError, ValueError, RuntimeError):
        pass
    return 1


def _governed_serial_shard_tests(root, output, identity, retirement, *, managed_ci=None, a14_archive=None):
    """Elevate an EXACT image JUnit quorum, never a pilot label by itself.

    Existing runner auto-collects all nodeids, verifies each retirement against
    global collection, then runs disjoint shards in one child or two private, bounded lanes.
    No second production test suite, no missing/xfail/skip exemption.
    """
    from scripts import rc6_ci_parallel_runner as shard_runner

    from scripts import porota_release as release
    from scripts import rc6_a14_canonical_route as route
    from scripts import rc6_a14_prior_archive as prior
    from scripts import rc6_a14_provisioner_supplement as provisioner

    # The protected caller acquired a sanitized, exact historical certificate.
    # Revalidate it against current source inside the immutable tested image.
    try:
        a14_archive = route.reviewed_archive(root, "product", acquired=a14_archive)
        plan_sha = certificate_sha = None
        expected_history = None
        expected_supplement = None
        if a14_archive is not None:
            if managed_ci is None:
                raise ValueError("A14_IMAGE_MANAGED_CI_REQUIRED")
            plan_raw = (root / route.PLAN).read_bytes()
            mapping = route.parse_plan(plan_raw)["product"]
            raw = route._read_private(a14_archive, 2*1024*1024)
            expected_history = prior.verify_projection("product", raw, mapping, route.CENSUSES["product"])
            expected_supplement = provisioner.verify_acquired_member(
                Path(a14_archive).with_name(provisioner.ACQUIRED_MEMBER_NAME))
            plan_sha, certificate_sha = route.sha(plan_raw), route.sha(raw)
    except (ValueError, OSError, TypeError):
        return _failclosed_start_receipt(output, identity, "A14_IMAGE_PRIOR_ARCHIVE_UNVERIFIED")

    previous_temp = os.environ.get("RUNNER_TEMP")
    # /var/tmp is disk-backed only if the existing scratch guard verifies it;
    # fail closed otherwise. Docker image checkout /app must remain untouched.
    os.environ["RUNNER_TEMP"] = "/var/tmp"
    before = _cgroup_oom_kills()
    workers = _image_worker_count(Path(root), before) if managed_ci is not None else 1
    if a14_archive is not None and workers != 2:
        if previous_temp is None:
            os.environ.pop("RUNNER_TEMP", None)
        else:
            os.environ["RUNNER_TEMP"] = previous_temp
        return _failclosed_start_receipt(output, identity, "A14_IMAGE_PRIVATE_LANES_REQUIRED")
    receipt_lock = threading.RLock()
    latest_progress = None
    latest_diagnostic = None
    schedule_observations = []

    def on_progress(stage, index, completed):
        nonlocal latest_progress
        with receipt_lock:
            latest_progress = {"stage": stage, "index": index, "completed": completed}
            _failclosed_start_receipt(
                output, identity, "GOVERNED_SHARD_IN_PROGRESS",
                progress=latest_progress, diagnostic_scan=latest_diagnostic)

    def on_diagnostic(scan):
        nonlocal latest_diagnostic
        with receipt_lock:
            latest_diagnostic = scan
            _failclosed_start_receipt(
                output, identity, "GOVERNED_SHARD_IN_PROGRESS",
                progress=latest_progress, diagnostic_scan=latest_diagnostic)

    try:
        with tempfile.TemporaryDirectory(prefix="porota-ci-quorum-", dir="/var/tmp") as temp:
            try:
                proof = shard_runner.run(
                    identity["source_sha"], identity["source_tree"], repo=root,
                    shard_count=16, max_workers=workers,
                    retired_nodeids=sorted(retirement),
                    output_junit=Path(temp) / "governed-tests.xml",
                    progress=on_progress, sdk_profiles=True,
                    diagnostic_progress=on_diagnostic,
                    **({"a14_archive": a14_archive} if a14_archive is not None else {}),
                    **({"governed_concurrent": True, "schedule_diagnostic": schedule_observations.append}
                       if workers == 2 else {}))
            except (shard_runner.ParallelRunnerRed, OSError, ValueError,
                    subprocess.TimeoutExpired):
                receipt = _failclosed_start_receipt(
                    output, identity, "GOVERNED_SHARD_QUORUM_REJECTED",
                    progress=latest_progress, diagnostic_scan=latest_diagnostic)
                failure = sys.exc_info()[1]
                receipt["validation_failure_phase"] = (
                    failure.reason if isinstance(
                        failure, shard_runner.ParallelRunnerRed)
                    else "UNVERIFIED")
                if isinstance(failure, shard_runner.ParallelRunnerRed):
                    if failure.diagnostic_scan is not None:
                        receipt["diagnostic_scan"] = failure.diagnostic_scan
                    if failure.failure_module is not None:
                        receipt["failed_test_module"] = failure.failure_module
                    if failure.failed_test_base is not None:
                        receipt["failed_test_base"] = failure.failed_test_base
                    if failure.failed_test_bases or failure.failed_test_bases_truncated:
                        receipt["failed_test_bases"] = failure.failed_test_bases
                        receipt["failed_test_bases_truncated"] = failure.failed_test_bases_truncated
                    if failure.test_failure_details:
                        receipt["pytest_failure_details"] = failure.test_failure_details
                        for item in failure.test_failure_details:
                            # Match the existing non-sharded failure_locations
                            # contract; preserve typed origin/cause separately.
                            prefix = "source" if "source_file" in item else "origin"
                            if prefix + "_file" in item and prefix + "_line" in item:
                                receipt["failure_locations"].append({
                                    "nodeid": item["test_base"], "phase": item["phase"],
                                    "path": item[prefix + "_file"],
                                    "lineno": item[prefix + "_line"],
                                    "exception_type": item["exception_type"]})
                    if failure.test_failure is not None:
                        detail = failure.test_failure
                        receipt["pytest_failure_phase"] = detail["phase"]
                        receipt["pytest_failure_exception_type"] = (
                            detail["exception_type"])
                        if "source_file" in detail:
                            receipt["pytest_failure_source_file"] = detail["source_file"]
                            receipt["pytest_failure_source_line"] = detail["source_line"]
                        if "origin_file" in detail:
                            receipt["pytest_failure_origin_file"] = detail["origin_file"]
                            receipt["pytest_failure_origin_line"] = detail["origin_line"]
                        if "cause_exception_type" in detail:
                            receipt["pytest_failure_cause_exception_type"] = (
                                detail["cause_exception_type"])
                        if "cause_origin_file" in detail:
                            receipt["pytest_failure_cause_origin_file"] = (
                                detail["cause_origin_file"])
                            receipt["pytest_failure_cause_origin_line"] = (
                                detail["cause_origin_line"])
                    if failure.last_active_module is not None:
                        receipt["last_active_test_module"] = failure.last_active_module
                    if failure.process_exit_code is not None:
                        receipt["shard_process_exit_code"] = failure.process_exit_code
                    if (failure.reason == "SHARD_PYTEST_INTERNAL_ERROR" and
                            failure.internal_error):
                        receipt["pytest_internal_exception_type"] = (
                            failure.internal_error["exception_type"])
                        if "phase" in failure.internal_error:
                            receipt["pytest_internal_phase"] = failure.internal_error["phase"]
                        if "sdk_scope_reason" in failure.internal_error:
                            receipt["pytest_internal_sdk_scope_reason"] = (
                                failure.internal_error["sdk_scope_reason"])
                        if "quorum_reason" in failure.internal_error:
                            receipt["pytest_internal_quorum_reason"] = (
                                failure.internal_error["quorum_reason"])
                        if "source_file" in failure.internal_error:
                            receipt["pytest_internal_source_file"] = (
                                failure.internal_error["source_file"])
                            receipt["pytest_internal_source_line"] = (
                                failure.internal_error["source_line"])
                after = _cgroup_oom_kills()
                if type(before) is int and type(after) is int and after >= before:
                    receipt["cgroup_oom_kill_delta"] = min(after - before, 100_000)
                    receipt["cgroup_oom_status"] = (
                        "OOM_KILL_EVENT_OBSERVED" if after > before
                        else "NO_OOM_KILL_EVENT_OBSERVED")
                else:
                    receipt["cgroup_oom_status"] = "NO_VERIFICADO"
                output.write_text(json.dumps(receipt, sort_keys=True) + "\n")
                return receipt
    finally:
        if previous_temp is None:
            os.environ.pop("RUNNER_TEMP", None)
        else:
            os.environ["RUNNER_TEMP"] = previous_temp

    sdk_proof = proof.get("sdk_partition")
    sdk_valid = (
        type(sdk_proof) is dict
        and sdk_proof.get("schema") == "rc6.ci.sdk-partition.v1"
        and sdk_proof.get("discovery_scope_verified") == "ARCHIVE_DISCOVERY_ONLY"
        and sdk_proof.get("active_scope_verified") == "SDK_ABSENT"
        and sdk_proof.get("archive_scope_verified") == "PINNED_OFFHOST_OVERLAY_ONLY"
        and all(type(sdk_proof.get(key)) is int and sdk_proof[key] > 0
                for key in ("active_collected_executed", "archive_collected_executed", "focused_archive_collected_executed"))
        and sdk_proof["focused_archive_collected_executed"] <= sdk_proof["archive_collected_executed"]
        and sdk_proof["active_collected_executed"] + sdk_proof["archive_collected_executed"] == proof.get("discovered")
        and all(type(sdk_proof.get(key)) is str and re.fullmatch(r"[0-9a-f]{64}", sdk_proof[key])
                for key in ("policy_sha256", "active_collection_sha256", "archive_collection_sha256", "focused_archive_sha256"))
    )
    after = _cgroup_oom_kills() if workers == 2 else None
    phases = proof.get("phase_elapsed_ms")
    parallel_valid = (workers == 1 or (
        workers == 2 and type(before) is int and type(after) is int and after == before
        and proof.get("worker_isolation") == "PRIVATE_CHECKOUT_PER_WORKER"
        and type(phases) is dict and set(phases) == {"collect", "parallel_test", "quorum"}
        and all(type(value) is int and 0 <= value <= 3600000 for value in phases.values())))
    try:
        a14_proof = release.a14_product_receipt(
            proof.get("a14_route"), plan_sha=plan_sha, certificate_sha=certificate_sha,
            executed=proof.get("discovered"), retired=proof.get("retired_testcases"),
            globally_discovered=proof.get("globally_discovered"))
        if (("a14_route" in proof) != (a14_archive is not None)
                or (expected_history is not None and any(a14_proof.get(k) != v
                        for k, v in expected_history.items()))
                or (expected_supplement is not None and a14_proof.get("supplemental_provisioner") != expected_supplement)):
            raise ValueError("A14_IMAGE_ROUTE_MISMATCH")
    except (ValueError, TypeError, AttributeError, KeyError):
        return _failclosed_start_receipt(output, identity, "A14_IMAGE_PRODUCT_QUORUM_UNVERIFIED")
    valid = (
        sdk_valid and parallel_valid
        and proof.get("status") == "GREEN_QUORUM_OFFLINE_ONLY"
        and proof.get("source_sha") == identity["source_sha"]
        and proof.get("source_tree_sha") == identity["source_tree"]
        and proof.get("shards") == 16 and type(proof.get("execution_workers")) is int
        and proof["execution_workers"] == workers
        and proof.get("ci_activated") is False
        and proof.get("automatic_go") is False
        and proof.get("runtime_authority") is False
        and type(proof.get("discovered")) is int
        and proof["discovered"] >= 16
        and proof.get("executed") == proof["discovered"]
        and type(proof.get("retired_testcases")) is int
        and proof["retired_testcases"] >= len(retirement)
        and proof.get("retired") == sorted(retirement)
        and (managed_ci is None or
             type(proof.get("collection_sha256")) is str
             and re.fullmatch(r"[0-9a-f]{64}", proof["collection_sha256"]) is not None
             and proof["collection_sha256"] != "0"*64)
    )
    if not valid:
        return _failclosed_start_receipt(
            output, identity, "GOVERNED_SHARD_QUORUM_REJECTED",
            progress=latest_progress)
    # This receipt is issued by the governing Predeploy runner only AFTER
    # exact JUnit/nodeid/exit quorum. It is not deploy or PAPER entry authority.
    receipt = {
        "schema": "porota.code-tests.v1", **identity,
        "status": "PASS", "collected": proof["discovered"],
        "executed": proof["executed"], "failed": 0, "errors": 0,
        "skipped": 0, "retired": sorted(retirement),
        "failure_ids": [], "failure_locations": [],
        "runner_mode": ("GOVERNED_EXACT_PRIVATE_SHARDS" if workers == 2
                        else "GOVERNED_EXACT_SERIAL_SHARDS"),
        "collection_sha256": proof["collection_sha256"],
        "shards": 16, "execution_workers": workers,
        "globally_discovered": proof["globally_discovered"],
        "retired_testcases": proof["retired_testcases"],
        "automatic_deploy": False,
        "sdk_partition": sdk_proof,
    }
    if a14_proof is not None:
        receipt["a14_route"] = a14_proof
    if workers == 2:
        receipt.update(worker_isolation=proof["worker_isolation"], phase_elapsed_ms=phases,
                       cgroup_oom_kill_delta=0, cgroup_oom_status="NO_OOM_KILL_EVENT_OBSERVED")
    if managed_ci is not None:
        # Only the completed exact product quorum may carry the upstream
        # managed coordinates, never an in-progress/RED or generic harness.
        # Authentication remains an outer GitHub Actions responsibility.
        from scripts.porota_release import verify_managed_ci_receipt
        receipt["managed_ci"] = verify_managed_ci_receipt(
            managed_ci, expected_sha=identity["source_sha"], expected_tree=identity["source_tree"])
    output.write_text(json.dumps(receipt, sort_keys=True) + "\n")
    # Local terminal timing is separate from code-tests.json; the current
    # protected workflow still captures this stderr line in its private log.
    if workers == 2:
        try:
            from scripts.rc6_ci_shard_schedule_diagnostic import emit_report
            timing = schedule_observations[0] if len(schedule_observations) == 1 else None
            emit_report(timing, expected_lanes=workers)
        except Exception:
            pass
    return receipt


def run_code_tests(root, output, identity, *, managed_ci_receipt=None, a14_prior_evidence=None):
    root, output = Path(root).resolve(), Path(output).resolve()
    _failclosed_start_receipt(output, identity, "PYTEST_PRECHECK_PENDING")
    from scripts import rc6_dual_suite_plan as dual
    from scripts import porota_release as release
    image_branch = (root == Path(__file__).resolve().parents[1]
                    and os.environ.get("POROTA_BUILD_SHA") == identity.get("source_sha")
                    and os.environ.get("POROTA_CANDIDATE_TREE_SHA") == identity.get("source_tree"))
    managed_ci = None
    try:
        policy_path = root / release.MANAGED_POLICY_PATH
        policy_raw = None
        if policy_path.exists() or policy_path.is_symlink():
            if not 0 < release._regular(policy_path) <= release.MANAGED_POLICY_MAX_BYTES:
                raise ValueError("MANAGED_CI_POLICY_UNVERIFIED")
            with policy_path.open("rb") as stream:
                policy_raw = stream.read(release.MANAGED_POLICY_MAX_BYTES + 1)
        selected = release.managed_ci_policy(policy_raw)
        if selected:
            import yaml
            try:
                deployment = yaml.safe_load(policy_raw)["deployment"]
            except yaml.YAMLError:
                raise ValueError("MANAGED_CI_POLICY_UNVERIFIED") from None
            if (deployment["release_authority_state"] != "CONFIGURED_MAIN"
                    or deployment["release_provenance_mode"] != "GITHUB_MANAGED_V1"
                    or not image_branch or managed_ci_receipt is None):
                raise ValueError("MANAGED_CI_RECEIPT_UNVERIFIED")
            managed_ci = release.read_managed_ci_receipt(
                managed_ci_receipt, expected_sha=identity["source_sha"], expected_tree=identity["source_tree"])
        elif managed_ci_receipt is not None:
            raise ValueError("MANAGED_CI_RECEIPT_UNVERIFIED")
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        return _failclosed_start_receipt(output, identity, "MANAGED_CI_RECEIPT_UNVERIFIED")
    if not image_branch and (a14_prior_evidence is not None or
                             (root / release.A14_PLAN_PATH).exists() or
                             (root / release.A14_PLAN_PATH).is_symlink()):
        return _failclosed_start_receipt(output, identity, "A14_IMAGE_CONTEXT_REQUIRED")
    arguments, retirement = _policy(root)
    if managed_ci is None and dual.release_receipt_blocked(root):
        # Source engineering can run the exact pilot partition separately,
        # but this governing code-test receipt cannot claim success until
        # same-run control proof has a trusted issuer and is enforced.
        return _failclosed_start_receipt(output, identity,
                                         "DUAL_SUITE_RELEASE_CONTROL_RECEIPT_REQUIRED")
    # The source identity was already verified by main(). Miniature fixture
    # roots still use the historical single-process test harness unchanged.
    if image_branch:
        if managed_ci is not None:
            return _governed_serial_shard_tests(root, output, identity, retirement, managed_ci=managed_ci,
                                                **({"a14_archive": a14_prior_evidence} if a14_prior_evidence is not None else {}))
        return _governed_serial_shard_tests(root, output, identity, retirement,
                                            **({"a14_archive": a14_prior_evidence} if a14_prior_evidence is not None else {}))
    environment = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                       POROTA_CI_RECEIPT_PATH=str(output), POROTA_CI_IDENTITY=json.dumps(identity),
                       PYTHONDONTWRITEBYTECODE="1")
    # Explicit plugin source is the tested image; .git/docs mounts are metadata.
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
    oom_kills_before = _cgroup_oom_kills()
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                             "-p", "scripts.porota_ci", "-o", "xfail_strict=true", ".", *arguments],
                            cwd=root, env=environment, timeout=2400, check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not output.is_file():
        raise ValueError("CODE_TEST_RECEIPT_MISSING")
    receipt = json.loads(output.read_text())
    if receipt.get("runner_phase") in {"PYTEST_PRECHECK_PENDING", "PYTEST_IN_PROGRESS"}:
        prior = receipt
        receipt = _failclosed_start_receipt(
            output, identity, "PYTEST_FINAL_RECEIPT_ABSENT",
            process_exit=result.returncode)
        # These are progress counters only, not a proof of completed tests.
        for field in ("collected", "executed"):
            value = prior.get(field)
            if type(value) is int and 0 <= value <= 100_000:
                receipt[field] = value
        module = prior.get("active_test_module")
        if isinstance(module, str) and _python_path(root, module) == module:
            receipt["active_test_module_before_interrupt"] = module
        after = _cgroup_oom_kills()
        if type(oom_kills_before) is int and type(after) is int and after >= oom_kills_before:
            delta = after - oom_kills_before
            receipt["cgroup_oom_kill_delta"] = min(delta, 100_000)
            receipt["cgroup_oom_status"] = (
                "OOM_KILL_EVENT_OBSERVED" if delta > 0 else "NO_OOM_KILL_EVENT_OBSERVED")
        else:
            receipt["cgroup_oom_status"] = "NO_VERIFICADO"
        output.write_text(json.dumps(receipt, sort_keys=True) + "\n")
    if result.returncode and receipt.get("status") == "PASS":
        raise ValueError("CODE_TEST_EXIT_MISMATCH")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--source-tree", required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--managed-ci-receipt", type=Path,
                        help="Read-only outer GitHub managed-CI coordinate receipt; never authenticates GitHub locally")
    parser.add_argument("--a14-prior-evidence", type=Path,
                        help="Read-only outer authenticated exact historical product certificate")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    identity = {"source_sha": args.source_sha, "source_tree": args.source_tree,
                "image_id": args.image_id}
    _failclosed_start_receipt(args.output, identity, "SOURCE_PRECHECK_PENDING")
    from scripts.porota_image_source_identity import verify_source_identity
    verify_source_identity(args.source_sha, args.source_tree)
    receipt = run_code_tests(root, args.output, identity, managed_ci_receipt=args.managed_ci_receipt,
                             a14_prior_evidence=args.a14_prior_evidence)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Fail-closed source-only wrapper tests; no remote, host, or Docker operations."""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import rc6_ci_source_product as guard


ENV = dict(HOME="/private", PATH="/usr/bin", GITHUB_ACTIONS="true",
           RUNNER_ENVIRONMENT="github-hosted", GITHUB_REPOSITORY="mbalbo2023/Porota-trading",
           POROTA_MODE="PRODUCTION_PAPER", POROTA_EXECUTION_MODE="SIMULATION",
           PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
           LC_ALL="C.UTF-8", LANG="C.UTF-8")
STATUS = "NoNewPrivs:\t1\n" + "".join(f"{field}:\t00000000\n" for field in
                                       ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
SHA, TREE = "a"*40, "b"*40


@pytest.mark.parametrize("changes", [
    {"GH_TOKEN": "secret"}, {"IOL_PASSWORD": "secret"}, {"PYTHONPATH": "/outside"},
    {"GITHUB_ACTIONS": "false"}, {"RUNNER_ENVIRONMENT": "self-hosted"},
    {"GITHUB_REPOSITORY": "other/repo"}, {"POROTA_MODE": "PRODUCTION_LIVE"},
    {"POROTA_EXECUTION_MODE": "REAL"}, {"PYTHONNOUSERSITE": "0"},
    {"LC_CTYPE": "C.UTF-8"}, {"LC_TIME": "C.UTF-8"},
    {"LC_ALL": ""}, {"LANG": "C"}, {"LC_ALL": "en_US.UTF-8"},
])
def test_environment_denies_extra_credentials_and_context(changes):
    guard.check_env(ENV)
    with pytest.raises(guard.SourceProductRed):
        guard.check_env({**ENV, **changes})


@pytest.mark.parametrize("status,uid,gid,groups", [
    (STATUS, 0, 1000, []), (STATUS, 1000, 0, []), (STATUS, 1000, 1000, [999]),
    (STATUS, 1001, 1001, []), (STATUS, 1000, 1001, []), (STATUS, 1001, 1000, []),
    (STATUS.replace("NoNewPrivs:\t1", "NoNewPrivs:\t0"), 1000, 1000, []),
    (STATUS.replace("CapBnd:\t00000000", "CapBnd:\t00000001"), 1000, 1000, []),
    (STATUS.replace("CapEff:\t00000000\n", ""), 1000, 1000, []),
])
def test_real_nonroot_no_caps_no_new_privileges(status, uid, gid, groups):
    guard.check_privileges(STATUS, 1000, 1000, [])
    with pytest.raises(guard.SourceProductRed):
        guard.check_privileges(status, uid, gid, groups)


@pytest.mark.parametrize("interfaces,ipv4,ipv6", [
    ([(1, "lo"), (2, "eth0")], "Iface Destination\n", ""),
    ([(1, "lo")], "Iface Destination\neth0 00000000\n", ""),
    ([(1, "lo")], "Iface Destination\n", "0000 eth0\n"),
    ([(1, "lo")], "", ""),
    ([], "Iface Destination\n", ""),
])
def test_namespace_must_have_only_loopback_and_no_external_route(interfaces, ipv4, ipv6):
    guard.check_network([(1, "lo")], "Iface Destination\n", "0000 lo\n")
    with pytest.raises(guard.SourceProductRed):
        guard.check_network(interfaces, ipv4, ipv6)


def test_socket_environment_failure_is_red_not_skip(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        raise PermissionError("private environment error")
    monkeypatch.setattr(guard.socket, "socket", forbidden)
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_NATIVE_SOCKET_UNAVAILABLE"):
        guard.probe_sockets(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_docker_socket_writable_is_denied(monkeypatch, tmp_path):
    monkeypatch.setattr(guard.os, "access", lambda p, mode: str(p) == "/run/docker.sock")
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_DOCKER_ACCESS_DENIED"):
        guard.check_docker_access(1000, tmp_path)


def test_short_scratch_rule_rejects_user_or_tmpfs_paths(tmp_path):
    for path in (tmp_path, Path("/tmp/r6.abcdef"), Path("/var/tmp/rc6.abcdef")):
        with pytest.raises(guard.SourceProductRed, match="SHORT_SCRATCH"):
            guard.check_scratch(tmp_path, {"RUNNER_TEMP": str(path), "TMPDIR": str(path)})


def proof(tmp_path):
    junit = tmp_path / "product.junit.xml"
    junit.write_bytes(b'<testsuites><testsuite tests="2" failures="0" errors="0" skipped="0">'
                      b'<testcase name="active"/><testcase name="archive"/></testsuite></testsuites>')
    junit.chmod(0o600)
    value = dict(schema_version=1, status="SOURCE_ENGINEERING_PRODUCT_QUORUM_GREEN",
                 source_sha=SHA, source_tree_sha=TREE, artifact_admission=False,
                 automatic_go=False, runtime_authority=False, ci_activated=False, shards=16,
                 execution_workers=2, worker_isolation="PRIVATE_CHECKOUT_PER_WORKER",
                 phase_elapsed_ms={"collect": 1, "parallel_test": 2, "quorum": 3},
                 discovered=2, executed=2, retired_testcases=3,
                 globally_discovered=5, combined_junit_sha256=hashlib.sha256(junit.read_bytes()).hexdigest(),
                 collection_sha256="c"*64, sdk_partition={
                     "schema": "rc6.ci.sdk-partition.v1", "active_scope_verified": "SDK_ABSENT",
                     "archive_scope_verified": "PINNED_OFFHOST_OVERLAY_ONLY",
                     "discovery_scope_verified": "ARCHIVE_DISCOVERY_ONLY",
                     "active_collected_executed": 1, "archive_collected_executed": 1})
    return value, junit


def test_source_receipt_never_claims_image_artifact_or_runtime(tmp_path):
    value, junit = proof(tmp_path)
    result = guard.verify_receipt(value, SHA, TREE, junit)
    assert result["status"] == "SOURCE_ONLY_GREEN"
    assert result["execution_workers"] == 2
    assert result["worker_isolation"] == "PRIVATE_CHECKOUT_PER_WORKER"
    assert result["phase_elapsed_ms"]["parallel_test"] == 2
    assert result["image"] == "NOT_BUILT" and result["artifact"] == "NOT_CREATED"
    assert result["native_fund_paper"] == "NOT_EXECUTED_ISOLATED_IMAGE_REQUIRED"
    assert result["runtime"] == "NO_VERIFICADO" and result["artifact_admission"] is False


@pytest.mark.parametrize("field,wrong", [
    ("status", "GREEN_QUORUM_OFFLINE_ONLY"), ("source_sha", "d"*40), ("source_tree_sha", "e"*40),
    ("artifact_admission", True), ("automatic_go", True), ("runtime_authority", True),
    ("ci_activated", True), ("executed", 1), ("shards", 15), ("globally_discovered", 4),
    ("execution_workers", 1), ("worker_isolation", "SHARED"),
    ("phase_elapsed_ms", {"collect": -1, "parallel_test": 2, "quorum": 3}),
])
def test_receipt_wrong_source_authority_or_quorum_denied(tmp_path, field, wrong):
    value, junit = proof(tmp_path)
    value[field] = wrong
    with pytest.raises(guard.SourceProductRed):
        guard.verify_receipt(value, SHA, TREE, junit)


def test_receipt_sdk_and_xml_failure_deny_even_if_digest_updated(tmp_path):
    value, junit = proof(tmp_path)
    changed = deepcopy(value)
    changed["sdk_partition"]["active_collected_executed"] = 2
    with pytest.raises(guard.SourceProductRed, match="SDK_QUORUM"):
        guard.verify_receipt(changed, SHA, TREE, junit)
    junit.write_bytes(junit.read_bytes().replace(b'<testcase name="active"/>', b'<testcase name="active"><skipped/></testcase>'))
    value["combined_junit_sha256"] = hashlib.sha256(junit.read_bytes()).hexdigest()
    with pytest.raises(guard.SourceProductRed, match="JUNIT_QUORUM"):
        guard.verify_receipt(value, SHA, TREE, junit)


def test_runner_red_no_receipt_and_private_directory_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "preflight", lambda *args: tmp_path)
    monkeypatch.setattr(guard, "quiet", lambda *args, **kwargs: SimpleNamespace(
        returncode=2, stdout="private", stderr="secret"))
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_RUNNER_RED"):
        guard.run(tmp_path, SHA, TREE)
    assert list(tmp_path.iterdir()) == []


def test_actual_ci_env_i_cpython_locale_does_not_inject_an_unlisted_key():
    """Exercise the exact launch envargs array through a fresh Python process."""
    import json
    import subprocess
    import sys
    import yaml

    repo = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((repo / ".github/workflows/ci.yml").read_text())
    step = next(row for row in workflow["jobs"]["product-source"]["steps"]
                if row["name"] == "Execute exact source product quorum in isolated hosted runner")
    source = step["run"]
    start = source.index("envargs=(")
    end = source.index("POROTA_EXECUTION_MODE=SIMULATION)", start) + len("POROTA_EXECUTION_MODE=SIMULATION)")
    envargs = source[start:end]
    probe = (
        'import json, os; from scripts.rc6_ci_source_product import ALLOWED_ENV, check_env; '
        'check_env(os.environ); print(json.dumps({'
        '"extra": sorted(set(os.environ)-ALLOWED_ENV), "locale": [os.environ["LC_ALL"], os.environ["LANG"]]}))'
    )

    def launch(array):
        script = ("scratch=$1; pybin=$2; " + array +
                  '\nexec /usr/bin/env -i "${envargs[@]}" "$3" -B -c "$4"')
        return subprocess.run(["bash", "-ceu", script, "bash", "/var/tmp/r6.abcdef",
                               str(Path(sys.executable).parent), sys.executable, probe],
                              cwd=repo, capture_output=True, text=True, timeout=15)

    good = launch(envargs)
    assert good.returncode == 0, good.stderr
    assert json.loads(good.stdout) == {"extra": [], "locale": ["C.UTF-8", "C.UTF-8"]}
    # Removal must remain red even on platforms that do not auto-coerce LC_CTYPE.
    assert launch(envargs.replace("LC_ALL=C.UTF-8 LANG=C.UTF-8", "")).returncode != 0
    assert launch(envargs.replace("LANG=C.UTF-8", "LANG=C")).returncode != 0
    assert launch(envargs.replace("LANG=C.UTF-8", "LANG=C.UTF-8 LC_CTYPE=C.UTF-8")).returncode != 0


def _actual_source_workflow():
    from scripts import rc6_workflow_authority_guard as workflow_guard
    repo = Path(__file__).resolve().parents[1]
    source = repo / ".github/workflows/ci.yml"
    doc = workflow_guard._yaml(source)
    # Canonical product job is byte/semantic-preserved beneath the exact
    # additive V3 workflow contract. Authenticate both views before testing
    # the predecessor-specific compact-role guard; no arbitrary job removal.
    from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as contract
    if workflow_guard.ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256 is not None:
        previous=contract.project_previous_ci_bytes(source.read_bytes())
        prior=workflow_guard._ancestor_boundary_v3_yaml_bytes(previous)
        contract.verify_ci_extension(prior,doc)
        doc=prior
    return doc, doc["jobs"]["product-source"]["steps"][3]["run"]


def test_exact_source_checkout_copy_does_not_inherit_runner_files_or_config(tmp_path):
    import subprocess

    original = tmp_path / "runner"
    original.mkdir()

    def git(repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args],
                                       text=True, stderr=subprocess.PIPE).strip()

    git(original, "init", "-q")
    (original / ".gitignore").write_text("local-only\n")
    (original / "tracked").write_text("approved candidate")
    git(original, "add", ".gitignore", "tracked")
    git(original, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "first")
    historical = git(original, "rev-parse", "HEAD")
    (original / "tracked").write_text("exact second candidate")
    git(original, "add", "tracked")
    git(original, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "-qm", "second")
    git(original, "checkout", "--detach", "HEAD")
    sha = git(original, "rev-parse", "HEAD")
    tree = git(original, "rev-parse", "HEAD^{tree}")
    git(original, "config", "fixture.local-marker", "not-in-copy")
    (original / "local-only").write_text("ignored original-only data")
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    (scratch / "home").mkdir(mode=0o700)
    target = scratch / "repo"
    _, source = _actual_source_workflow()
    start = source.index("copy_candidate() {")
    end = source.index("\n}\n", start) + len("\n}\n")
    helper = source[start:end]

    def copy(dest, expected_tree):
        return subprocess.run(["bash", "-ceu", "umask 077; scratch=$1; "
                               + helper + '\ncopy_candidate "$2" "$3" "$4" "$5"',
                               "bash", str(scratch), str(original), str(dest), sha, expected_tree],
                              capture_output=True, text=True, timeout=20)

    result = copy(target, tree)
    assert result.returncode == 0, result.stderr
    assert git(target, "rev-parse", "HEAD") == sha
    assert git(target, "rev-parse", "HEAD^{tree}") == tree
    assert git(target, "cat-file", "-t", historical) == "commit"
    assert git(target, "status", "--porcelain", "--untracked-files=all") == ""
    assert git(target, "remote") == ""
    assert git(original, "config", "fixture.local-marker") == "not-in-copy"
    assert "fixture.local-marker" not in git(target, "config", "--local", "--list")
    assert not (target / "local-only").exists()
    assert (original / "local-only").is_file()
    assert (target / "tracked").stat().st_ino != (original / "tracked").stat().st_ino
    assert all(f.stat().st_nlink == 1 for f in target.rglob("*") if f.is_file())
    # Actual copy custody and negative cases, with no fake UID.
    guard.check_source_copy(target, scratch)
    with pytest.raises(guard.SourceProductRed, match="COPY_CUSTODY"):
        guard.check_source_copy(original, scratch)
    target.chmod(0o755)
    with pytest.raises(guard.SourceProductRed, match="COPY_CUSTODY"):
        guard.check_source_copy(target, scratch)
    target.chmod(0o700)
    git(target, "remote", "add", "unexpected", str(original))
    with pytest.raises(guard.SourceProductRed, match="COPY_CUSTODY"):
        guard.check_source_copy(target, scratch)
    git(target, "remote", "remove", "unexpected")
    git(target, "config", "http.fixture.example.invalid.extraheader", "synthetic")
    with pytest.raises(guard.SourceProductRed, match="COPY_CUSTODY"):
        guard.check_source_copy(target, scratch)
    git(target, "config", "--unset", "http.fixture.example.invalid.extraheader")
    (target / ".git/objects/info/alternates").symlink_to(tmp_path / "nonexistent")
    with pytest.raises(guard.SourceProductRed, match="COPY_CUSTODY"):
        guard.check_source_copy(target, scratch)
    (target / ".git/objects/info/alternates").unlink()
    guard.check_source_copy(target, scratch)
    assert copy(target, tree).returncode != 0
    assert copy(scratch / "wrong", "0"*40).returncode != 0


@pytest.mark.parametrize("fragment", [
    "uid=1000; gid=1000",
    "--no-hardlinks",
    'sudo chown -hR -P "$uid:$gid" -- "$scratch"',
    '--chdir="$repo"',
    "--clear-groups --no-new-privs",
    "--bounding-set=-all",
    "sudo unshare --net --fork",
    'test "$actual_uid" = 1000',
    'test "$actual_gid" = 1000',
    'sudo rm -rf --one-file-system -- "$scratch"',
])
def test_workflow_authority_rejects_source_identity_or_custody_drift(fragment):
    from scripts import rc6_workflow_authority_guard as workflow_guard
    doc, source = _actual_source_workflow()
    assert fragment in source
    doc["jobs"]["product-source"]["steps"][3]["run"] = source.replace(fragment, "")
    with pytest.raises(workflow_guard.WorkflowAuthorityRed, match="CI_SOURCE_PRODUCT_REQUIRED"):
        workflow_guard._compact_role("CI_OFFHOST", doc)


def _native_source_diagnostic():
    import subprocess
    repo = Path(__file__).resolve().parents[1]
    tree = subprocess.check_output(["git", "rev-parse", "HEAD^{tree}"], cwd=repo, text=True).strip()
    base = "tests/test_rc6_ci_source_product.py::test_socket_environment_failure_is_red_not_skip"
    detail = {"test_base": base, "exception_type": "AssertionError", "phase": "call",
              "source_file": "tests/test_rc6_ci_source_product.py", "source_line": 1}
    error = guard.parallel.ParallelRunnerRed("SHARD_PYTEST_NONZERO", failed_test_base=base,
                                            completed_failed_subset=True,
                                            test_failure_details=[detail])
    error.diagnostic_scan = {"schema": "rc6.ci.red-diagnostic-scan.v1", "status": "RED",
                             "complete": True, "shard_count": 1, "attempted_shards": 1,
                             "subsets": [{"index": 0, "scope": "ACTIVE", "status": "RED",
                                          "reason": error.reason, "completed_failed_subset": True,
                                          "failed_test_bases": [base], "failed_test_bases_truncated": False,
                                          "test_failure_details": [detail]}]}
    return repo, tree, error, base


def _unit_a14_certificate(repo, directory):
    # Private copies of exact sanitized official observations for a mocked
    # child only. Neither committed test fixture substitutes for the hosted
    # authenticating acquisition; production reads only its private output.
    from scripts import rc6_a14_prior_acquisition as acquisition
    from scripts import rc6_a14_provisioner_supplement as provisioner
    path = directory/"unit-a14-prior.json"
    path.write_bytes((repo/acquisition.CERT).read_bytes())
    raw=(repo/"tests/fixtures/rc6_a14_provisioner_official_member_18441744004.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest()==provisioner.OFFICIAL["member_sha256"]
    member=directory/provisioner.ACQUIRED_MEMBER_NAME
    member.write_bytes(raw)
    member.chmod(0o600)
    return path


def test_source_cli_and_wrapper_preserve_static_typed_red_without_raw_output(tmp_path, monkeypatch, capsys):
    import json
    repo, tree, error, base = _native_source_diagnostic()
    certificate = _unit_a14_certificate(repo,tmp_path.parent)
    monkeypatch.setattr(guard.dual, "source_engineering_retired", lambda _: [])
    def red(*args, **kwargs):
        raise error
    monkeypatch.setattr(guard.parallel, "run", red)
    argv = ["--source-engineering", "--source-sha", SHA, "--source-tree-sha", tree,
            "--repo", str(repo), "--shards", "16", "--output-junit", str(tmp_path / "unused.xml")]
    # Missing history remains fail-closed, even in the absence of real child.
    assert guard.parallel.main(argv) == 2
    missing = capsys.readouterr()
    assert "SHARD_PYTEST_NONZERO" not in missing.err
    argv += ["--a14-prior-evidence",str(certificate)]
    assert guard.parallel.main(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    value = guard.parallel.parse_source_red_diagnostic(captured.err, repo, SHA, tree)
    assert value["reason"] == "SHARD_PYTEST_NONZERO"
    assert value["failed_test_bases"] == [base]
    assert value["diagnostic_scan"]["complete"] is True
    assert value["test_failure_details"][0]["exception_type"] == "AssertionError"
    assert value["artifact_admission"] is False

    monkeypatch.setattr(guard, "preflight", lambda *args: tmp_path)
    monkeypatch.setattr(guard, "quiet", lambda *args, **kwargs: SimpleNamespace(
        returncode=2, stdout="", stderr=captured.err))
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_RUNNER_RED"):
        guard.run(repo, SHA, tree,a14_archive=certificate)
    wrapper = capsys.readouterr()
    assert wrapper.out == ""
    assert guard.parallel.parse_source_red_diagnostic(wrapper.err, repo, SHA, tree) == value
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("mutation", [
    lambda d: d.update(reason="PRIVATE_UNVALIDATED_REASON"),
    lambda d: d.update(source_sha="f"*40),
    lambda d: d.update(failed_test_bases=["tests/test_rc6_ci_source_product.py::test_secret_not_a_real_function"]),
    lambda d: d.update(failed_test_bases=["tests/test_rc6_ci_source_product.py::test_socket_environment_failure_is_red_not_skip[SECRET]"]),
    lambda d: d.update(raw_trace="PRIVATE_NOT_PUBLIC"),
    lambda d: d["test_failure_details"][0].update(source_line=999999),
    lambda d: d["diagnostic_scan"]["subsets"].append(d["diagnostic_scan"]["subsets"][0]),
    lambda d: d["diagnostic_scan"]["subsets"][0].update(completed_failed_subset=False),
    lambda d: d["diagnostic_scan"]["subsets"][0].update(raw_stdout="SECRET"),
    lambda d: d["diagnostic_scan"].update(attempted_shards=2),
    lambda d: d["diagnostic_scan"]["subsets"][0].update(scope="SECRET"),
])
def test_malformed_child_diagnostics_rejected_not_echoed(tmp_path, monkeypatch, capsys, mutation):
    import json
    repo, tree, error, _ = _native_source_diagnostic()
    certificate = _unit_a14_certificate(repo,tmp_path.parent)
    value = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    mutation(value)
    stderr = guard.parallel.SOURCE_RED_PREFIX + json.dumps(value)
    monkeypatch.setattr(guard, "preflight", lambda *args: tmp_path)
    monkeypatch.setattr(guard, "quiet", lambda *args, **kwargs: SimpleNamespace(
        returncode=2, stdout="", stderr=stderr))
    with pytest.raises(guard.SourceProductRed, match="SOURCE_PRODUCT_RUNNER_RED"):
        guard.run(repo, SHA, tree,a14_archive=certificate)
    assert capsys.readouterr().err == ""
    assert list(tmp_path.iterdir()) == []


def test_diagnostic_extra_raw_line_and_duplicate_json_are_rejected():
    import json
    repo, tree, error, _ = _native_source_diagnostic()
    value = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    raw = json.dumps(value)
    for payload in (raw + "\nSECRET_RAW_LINE",
                    raw[:-1] + ',"reason":"UNVERIFIED"}',
                    "x" * (guard.parallel.SOURCE_RED_MAX_BYTES + 1)):
        with pytest.raises(ValueError):
            guard.parallel.parse_source_red_diagnostic(
                guard.parallel.SOURCE_RED_PREFIX + payload, repo, SHA, tree)


def test_invalid_producer_detail_degrades_to_typed_red_not_success():
    repo, tree, error, base = _native_source_diagnostic()
    error.test_failure_details[0]["source_line"] = 999999
    result = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    assert result["status"] == "RED" and result["artifact_admission"] is False
    assert result["failed_test_bases"] == [base]
    assert result["test_failure_details"] == [{"test_base": base, "exception_type": "AssertionError", "phase": "call"}]
    assert result["diagnostic_truncated"] is True
    assert result["diagnostic_truncation_reasons"] == ["COORDINATE_UNVERIFIED"]
    assert result["diagnostic_scan"]["complete"] is True
    assert result["diagnostic_scan"]["subsets"][0]["test_failure_details"][0]["source_line"] == 1
    _assert_roundtrip(result, repo, tree)


def _assert_roundtrip(value, repo, tree, sha=SHA):
    import json
    raw = guard.parallel.SOURCE_RED_PREFIX + json.dumps(value, sort_keys=True, separators=(",", ":"))
    assert guard.parallel.parse_source_red_diagnostic(raw, repo, sha, tree) == value


def test_actual_junit_class_method_base_and_archival_scope_are_retained(tmp_path):
    repo, tree, _, _ = _native_source_diagnostic()
    active_path = "tests/test_rc6_ci_parallel_runner.py"
    class_name = "TestParallelProofRunner"
    method = "test_automatic_global_discovery_then_exact_parallel_shards"
    archive_path = "tests/test_rc6_ppi_capacity_benchmark.py"
    archive_name = "test_ambiguous_full_identity_excluded_before_sdk_read"
    ids = [f"{active_path}::{class_name}::{method}", f"{archive_path}::{archive_name}"]
    # This is the actual JUnit producer path and selected identities, not a
    # manually flattened synthetic identity unavailable to the real runner.
    source = tmp_path / "junit.xml"
    source.write_text(
        f'<testsuite><testcase classname="tests.test_rc6_ci_parallel_runner.{class_name}" name="{method}">'
        f'<failure message="PRIVATE_VALUE_DO_NOT_RELAY"/></testcase>'
        f'<testcase classname="tests.test_rc6_ppi_capacity_benchmark" name="{archive_name}">'
        f'<failure message="PRIVATE_ARCHIVE_VALUE"/></testcase></testsuite>')
    bases, truncated = guard.parallel._failed_test_bases_from_junit(source, repo, selected_nodeids=ids)
    assert bases == [f"{active_path}::{method}", f"{archive_path}::{archive_name}"] and not truncated
    error = guard.parallel.ParallelRunnerRed("SHARD_PYTEST_NONZERO", failed_test_bases=bases,
                                             process_exit_code=1, completed_failed_subset=True)
    rows = []
    for scope, base in zip(("ACTIVE", "ARCHIVE_FIXTURES"), bases):
        rows.append({"index": 0, "scope": scope, "status": "RED", "reason": error.reason,
                     "completed_failed_subset": True, "failed_test_bases": [base],
                     "failed_test_bases_truncated": False, "test_failure_details": []})
    error.diagnostic_scan = {"schema": "rc6.ci.red-diagnostic-scan.v1", "status": "RED",
                             "complete": True, "shard_count": 1, "attempted_shards": 1, "subsets": rows}
    receipt = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    assert receipt["failed_test_bases"] == bases
    assert receipt["diagnostic_scan"]["subsets"] == rows
    assert "diagnostic_truncated" not in receipt
    assert "PRIVATE" not in str(receipt)
    _assert_roundtrip(receipt, repo, tree)


def test_producer_drops_only_unverified_identity_and_generated_coordinate(tmp_path):
    repo, tree, error, good = _native_source_diagnostic()
    absent = "tests/test_rc6_ci_source_product.py::test_missing_private_identity"
    error.failed_test_bases.insert(0, absent)
    error.failure_module = "tests/test_private_generated_module.py"
    error.test_failure_details[0]["origin_file"] = "scripts/private_generated_runtime.py"
    error.test_failure_details[0]["origin_line"] = 1
    result = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    assert result["failed_test_bases"] == [good] and result["failed_test_bases_truncated"]
    assert result["test_failure_details"][0]["source_line"] == 1
    assert "origin_file" not in result["test_failure_details"][0]
    assert result["diagnostic_scan"]["complete"] is True
    assert result["diagnostic_truncation_reasons"] == [
        "COORDINATE_UNVERIFIED", "MODULE_UNVERIFIED", "TEST_BASE_UNVERIFIED"]
    assert "private" not in str(result)
    _assert_roundtrip(result, repo, tree)


def test_bad_scan_geometry_never_fabricates_complete_scan():
    repo, tree, error, base = _native_source_diagnostic()
    error.diagnostic_scan["attempted_shards"] = 2
    result = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    assert result["failed_test_bases"] == [base]
    assert "diagnostic_scan" not in result
    assert result["diagnostic_truncation_reasons"] == ["SCAN_INVALID"]
    _assert_roundtrip(result, repo, tree)


def _fixture_git_tree(tmp_path, path, content):
    import subprocess
    repo = tmp_path / "repo"
    repo.mkdir()
    tracked = repo / path
    tracked.parent.mkdir(parents=True)
    tracked.write_text(content)
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True,
                                       stderr=subprocess.DEVNULL).strip()
    git("init", "-q")
    git("add", "--", path)
    git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    return repo, git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")


def test_nested_class_methods_and_pinned_source_coordinate_not_worktree(tmp_path):
    path = "tests/test_nested.py"
    repo, sha, tree = _fixture_git_tree(
        tmp_path, path,
        "class TestOuter:\n    class TestInner:\n        def test_nested(self):\n            pass\n"
        "def helper():\n    def test_local():\n        pass\n")
    # A generated file and post-pin line exist in worktree, not the frozen tree.
    (repo / path).write_text((repo / path).read_text() + "\n" * 30)
    (repo / "tests/generated.py").write_text("def helper(): pass\n")
    good, local = path + "::test_nested", path + "::test_local"
    error = guard.parallel.ParallelRunnerRed(
        "SHARD_PYTEST_NONZERO", failed_test_bases=[good, local],
        test_failure_details=[{"test_base": good, "exception_type": "AssertionError", "phase": "call",
                               "source_file": path, "source_line": 30,
                               "cause_exception_type": "ValueError",
                               "cause_origin_file": "tests/generated.py", "cause_origin_line": 1}])
    receipt = guard.parallel.source_red_diagnostic(error, repo, sha, tree)
    assert receipt["failed_test_bases"] == [good]
    assert receipt["test_failure_details"] == [
        {"test_base": good, "exception_type": "AssertionError", "phase": "call",
         "cause_exception_type": "ValueError"}]
    assert receipt["diagnostic_truncation_reasons"] == ["COORDINATE_UNVERIFIED", "TEST_BASE_UNVERIFIED"]
    _assert_roundtrip(receipt, repo, tree, sha)


def test_oversized_complete_scan_retains_geometry_and_bounded_static_cases(tmp_path):
    import json
    path = "tests/test_" + "a" * 160 + ".py"
    names = ["test_" + "b"*105 + f"{i:02d}" for i in range(32)]
    repo, sha, tree = _fixture_git_tree(tmp_path, path, "\n".join(f"def {name}(): pass" for name in names))
    bases = [path + "::" + name for name in names]
    details = [{"test_base": base, "exception_type": "AssertionError", "phase": "call",
                "source_file": path, "source_line": i+1} for i, base in enumerate(bases)]
    error = guard.parallel.ParallelRunnerRed("SHARD_PYTEST_NONZERO", failed_test_bases=bases,
                                             test_failure_details=details, completed_failed_subset=True)
    rows = [{"index": i, "scope": scope, "status": "RED", "reason": error.reason,
             "completed_failed_subset": True, "failed_test_bases": bases,
             "failed_test_bases_truncated": False, "test_failure_details": details}
            for i in range(16) for scope in ("ACTIVE", "ARCHIVE_FIXTURES")]
    error.diagnostic_scan = {"schema": "rc6.ci.red-diagnostic-scan.v1", "status": "RED",
                             "complete": True, "shard_count": 16, "attempted_shards": 16, "subsets": rows}
    receipt = guard.parallel.source_red_diagnostic(error, repo, sha, tree)
    assert receipt["diagnostic_truncation_reasons"] == ["PAYLOAD_LIMIT"]
    assert receipt["diagnostic_scan"]["complete"] is True
    assert receipt["diagnostic_scan"]["attempted_shards"] == 16
    assert len(receipt["diagnostic_scan"]["subsets"]) == 32
    for row in receipt["diagnostic_scan"]["subsets"]:
        assert row["failed_test_bases"] == bases[:8] and row["failed_test_bases_truncated"] is True
        assert row["test_failure_details"] == []
    assert len(json.dumps(receipt, separators=(",", ":")).encode()) <= guard.parallel.SOURCE_RED_MAX_BYTES
    assert receipt["artifact_admission"] is False and receipt["automatic_go"] is False
    _assert_roundtrip(receipt, repo, tree, sha)


@pytest.mark.parametrize("mutation", [
    lambda r: r.update(diagnostic_truncated=True, diagnostic_truncation_reasons=["PRIVATE_REASON"]),
    lambda r: r.update(diagnostic_truncated=False, diagnostic_truncation_reasons=["PAYLOAD_LIMIT"]),
    lambda r: r.update(diagnostic_truncated=True, diagnostic_truncation_reasons=["PAYLOAD_LIMIT", "PAYLOAD_LIMIT"]),
    lambda r: r.update(diagnostic_truncated=True, diagnostic_truncation_reasons=["TEST_BASE_UNVERIFIED"],
                       failed_test_bases_truncated=1),
])
def test_consumer_rejects_forged_truncation_or_noncanonical_boolean(mutation):
    import json
    repo, tree, error, _ = _native_source_diagnostic()
    result = guard.parallel.source_red_diagnostic(error, repo, SHA, tree)
    mutation(result)
    with pytest.raises(ValueError):
        guard.parallel.parse_source_red_diagnostic(
            guard.parallel.SOURCE_RED_PREFIX + json.dumps(result), repo, SHA, tree)


def test_shallow_copy_retains_disconnected_historical_object(tmp_path):
    import subprocess

    def git(repo, *args):
        return subprocess.check_output(['git', '-C', str(repo), *args],
                                       text=True, stderr=subprocess.PIPE).strip()
    def commit(repo, text):
        (repo / 'tracked').write_text(text)
        git(repo, 'add', 'tracked')
        git(repo, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            'commit', '-qm', text)
        return git(repo, 'rev-parse', 'HEAD')

    origin = tmp_path / 'origin'
    origin.mkdir()
    git(origin, 'init', '-q', '-b', 'main')
    candidate = commit(origin, 'candidate')
    tree = git(origin, 'rev-parse', 'HEAD^{tree}')
    git(origin, 'checkout', '--orphan', 'history')
    pin = commit(origin, 'historic')
    git(origin, 'checkout', 'main')
    original = tmp_path / 'runner'
    git(tmp_path, 'clone', '-q', '--depth=1', '--no-tags', '--branch', 'main',
        origin.as_uri(), str(original))
    git(original, 'checkout', '--detach', candidate)
    git(original, 'fetch', '--depth=1', '--no-tags', 'origin', pin)
    assert git(original, 'rev-parse', '--is-shallow-repository') == 'true'
    assert git(original, 'cat-file', '-t', pin) == 'commit'
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    (scratch / 'home').mkdir(mode=0o700)
    _, source = _actual_source_workflow()
    start = source.index('copy_candidate() {')
    helper = source[start:source.index('\n}\n', start)+3]
    def copy(dest, ref):
        return subprocess.run(['bash', '-ceu', 'umask 077; scratch=$1; ' + helper +
            '\ncopy_candidate "$2" "$3" "$4" "$5" "$6"', 'bash', str(scratch),
            str(original), str(dest), candidate, tree, ref], capture_output=True,
            text=True, timeout=20)
    target = scratch / 'repo'
    result = copy(target, pin)
    assert result.returncode == 0, result.stderr
    assert git(target, 'cat-file', '-t', pin) == 'commit'
    assert git(target, 'rev-parse', f'refs/rc6-custody/{pin}') == pin
    assert git(target, 'show', f'{pin}:tracked') == 'historic'
    assert git(target, 'rev-parse', 'HEAD^{tree}') == tree
    assert git(target, 'remote') == ''
    assert git(target, 'status', '--porcelain') == ''
    assert copy(scratch / 'missing', 'f'*40).returncode != 0
    assert copy(scratch / 'invalid', 'main').returncode != 0


def test_source_checkout_custody_is_exact_not_all_branches():
    from scripts import rc6_dual_suite_plan as dual
    from scripts import rc6_workflow_authority_guard as workflow_guard
    # Historical incident custody is a bytes-only pin, not an import of
    # the withdrawn COLD implementation or its old test module.
    A138 = "dd22a1b0761cc4f231813edb6b502d1dd21bb8de"
    doc, source = _actual_source_workflow()
    assert doc['jobs']['product-source']['steps'][0]['with']['fetch-depth'] == 1
    assert doc['jobs']['product-source']['steps'][0]['timeout-minutes'] == 5
    assert 'timeout --kill-after=15s 180s git fetch' in source
    assert 'timeout --kill-after=5s 45s' in source
    assert f'custody_pins=({A138} {dual.HISTORY})' in source
    assert 'fetch --no-tags --depth=1 -- origin "${custody_pins[@]}"' in source
    assert 'copy_candidate "$repo" "$scratch/repo" "$sha" "$tree" "${custody_pins[@]}"' in source
    for altered in (source.replace(A138, 'f'*40), source.replace('"${custody_pins[@]}"', '')):
        doc['jobs']['product-source']['steps'][3]['run'] = altered
        with pytest.raises(workflow_guard.WorkflowAuthorityRed, match='CI_SOURCE_PRODUCT_REQUIRED'):
            workflow_guard._compact_role('CI_OFFHOST', doc)

def test_source_checkout_step_timeout_cannot_be_removed():
    from scripts import rc6_workflow_authority_guard as workflow_guard
    doc, _ = _actual_source_workflow()
    del doc['jobs']['product-source']['steps'][0]['timeout-minutes']
    with pytest.raises(workflow_guard.WorkflowAuthorityRed, match='CI_SOURCE_PRODUCT_REQUIRED'):
        workflow_guard._compact_role('CI_OFFHOST', doc)


def test_dual_suite_catalog_prune_never_introduces_or_hides_active_tests(tmp_path):
    import json
    from scripts import rc6_dual_suite_plan as dual

    folder = tmp_path / "tests"
    folder.mkdir()
    successor = folder / "test_current_contract.py"
    successor.write_text("def test_kept(): pass\n")
    withdrawn = folder / "test_withdrawn_contract.py"
    withdrawn.write_text("def test_old(): pass\n")
    removed = {"nodeid": "tests/test_withdrawn_contract.py::test_old",
               "reason": "previously retired", "owner": "historical",
               "successor": "tests/test_current_contract.py"}
    kept = {**removed, "nodeid": "tests/test_current_contract.py::test_kept"}
    raw = json.dumps([removed, kept]).encode()
    reduced = json.dumps([kept]).encode()

    with pytest.raises(dual.PartitionHold, match="PRUNE_NODE_PRESENT"):
        dual.verify_catalog_prune(tmp_path, raw, dual.digest(raw), reduced)
    withdrawn.unlink()
    assert dual.verify_catalog_prune(tmp_path, raw, dual.digest(raw), reduced) == 1
    for invalid in ([{**kept, "reason": "drift"}], [kept, removed],
                    [kept, {**removed, "nodeid": "tests/test_other.py::test_other"}]):
        with pytest.raises(dual.PartitionHold, match="PRUNE_NOT_SUBSET"):
            dual.verify_catalog_prune(tmp_path, raw, dual.digest(raw), json.dumps(invalid).encode())
    with pytest.raises(dual.PartitionHold, match="PREVIOUS_RETIREMENT_UNVERIFIED"):
        dual.verify_catalog_prune(tmp_path, raw, "0" * 64, reduced)
    successor.unlink()
    with pytest.raises(dual.PartitionHold, match="PRUNE_INVALID"):
        dual.verify_catalog_prune(tmp_path, raw, dual.digest(raw), reduced)


@pytest.mark.parametrize("cpu,memory,expected", [
    (4, 16*1024**3, 4), (8, 10*1024**3, 4),
    (4, 10*1024**3-1, 2), (3, 16*1024**3, 2),
    (None, None, 2), (True, 16*1024**3, 2), (4, True, 2),
])
def test_source_worker_capacity_selection(cpu, memory, expected):
    assert guard.select_source_workers(cpu, memory) == expected


def test_four_worker_receipt_requires_exact_outer_selection(tmp_path):
    value, junit = proof(tmp_path)
    value["execution_workers"] = 4
    assert guard.verify_receipt(value, SHA, TREE, junit, expected_workers=4)["execution_workers"] == 4
    with pytest.raises(guard.SourceProductRed):
        guard.verify_receipt(value, SHA, TREE, junit, expected_workers=2)
    value["execution_workers"] = 2
    with pytest.raises(guard.SourceProductRed):
        guard.verify_receipt(value, SHA, TREE, junit, expected_workers=4)


def test_capacity_respects_inherited_cgroup_limits(tmp_path, monkeypatch):
    proc, root = tmp_path / "proc", tmp_path / "cgroup"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 16000000 kB\n")
    (proc / "self/cgroup").write_text("0::/parent/child\n")
    child = root / "parent/child"
    child.mkdir(parents=True)
    (child / "cpu.max").write_text("max 100000")
    (child / "memory.max").write_text("max")
    parent = child.parent
    (parent / "cpu.max").write_text("300000 100000")
    (parent / "memory.max").write_text(str(12*1024**3))
    (parent / "memory.current").write_text(str(3*1024**3))
    monkeypatch.setattr(guard.os, "sched_getaffinity", lambda _: {0, 1, 2, 3})
    assert guard.observed_source_capacity(proc, root) == (3, 9*1024**3)
    assert guard.select_source_workers(*guard.observed_source_capacity(proc, root)) == 2
    (parent / "memory.current").unlink()
    assert guard.observed_source_capacity(proc, root) == (None, None)

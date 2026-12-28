"""Typed private fixture progress does not promote partial or timed-out replay."""
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from scripts import rc6_iol_offhost as focus
from scripts import rc6_iol_installed_replay as replay
from scripts import porota_rootless_jobs as jobs
from scripts import porota_rootless_host as host


def test_unchanged_fixture_selection():
    selected = focus._fixture_selection()
    baseline = sorted({test for patterns in focus.DOMAINS.values() for test in patterns})
    baseline = [test for test in baseline if "::" not in test or test.split("::", 1)[0] not in baseline]
    assert selected == baseline and len(selected) > 0
    assert len(selected) == len(set(selected))



def test_focus_selectors_are_real_current_nodes_and_cover_every_paper_family():
    import ast
    selectors = set(focus._fixture_selection())
    for domains in (focus.PAPER_CYCLES, focus.ACTIVE_PAPER_CYCLES):
        assert set(domains) == set(focus.FAMILIES)
        for cycle, patterns in domains.values():
            assert cycle and patterns
            # The deliberate partial parametrization matches a family only;
            # the independent multi-instrument receipt checks exact IDs.
            selectors.update(patterns)
    assert "cold_fixture_storage" not in focus.DOMAINS
    assert "connected_family_models" not in focus.DOMAINS
    assert not any("rc6_shadow_runtime" in x for x in selectors)
    for selector in sorted(selectors):
        path, _, nested = selector.partition("::")
        source = focus.ROOT / path
        assert source.is_file(), selector
        node = ast.parse(source.read_text())
        for part in nested.split("::") if nested else ():
            name = part.split("[", 1)[0]
            found = [item for item in node.body if isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name]
            assert len(found) == 1, selector
            node = found[0]
    assert "tests/test_rc6_paper_selector_retirement.py" in selectors
    assert "tests/test_rc6_selection_trace.py::test_incomplete_write_does_not_evict_the_last_valid_file" in selectors



def test_focus_case_matching_is_exact_except_native_family_param_scope():
    selector="tests/example.py::TestClass::test_exact"
    assert focus._selected("tests.example.TestClass.test_exact", selector)
    assert focus._selected("tests.example.TestClass.test_exact[valid]", selector)
    assert not focus._selected("tests.example.TestClass.test_exact_other", selector)
    assert not focus._selected("tests.example.TestClass.test_exact[x]other", selector)
    assert not focus._selected("tests.example.TestClass.test_exact[other]", selector + "[valid]")
    partial=focus.SPOT_MULTI_CASE+"[ACCIONES-"
    assert focus._selected("tests.test_rc6_multi_replay_spot.test_iol_spot_gateway_paper_cycle[ACCIONES-GGAL]", partial)
    assert not focus._selected("tests.test_rc6_multi_replay_spot.test_iol_spot_gateway_paper_cycle[ACCIONES-ggal]", partial)
    assert not focus._selected("tests.test_rc6_multi_replay_spot.test_iol_spot_gateway_paper_cycle[CEDEARS-GGAL]", partial)


@pytest.mark.parametrize("error, reason", [(subprocess.TimeoutExpired("private-secret", 360), "TIMEOUT"),
                                          (OSError("private-secret"), "PROCESS_UNAVAILABLE")])
def test_fixture_failure_always_publishes_typed_failed_result(monkeypatch, error, reason):
    def failed(cmd, **kwargs):
        assert kwargs["timeout"] == 360
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert all(item in cmd for item in focus._fixture_selection())
        raise error
    monkeypatch.setattr(focus.subprocess, "run", failed)
    rec = focus.run_fixture_suite()
    assert rec["status"] == "FAIL" and rec["count"] == 0
    assert rec["fixture_execution"]["state"] == reason
    assert rec["fixture_execution"]["pytest_exit_code"] is None
    assert "private-secret" not in json.dumps(rec)


def test_private_progress_never_exports_case_name_params_or_raw_path(monkeypatch, tmp_path):
    marker = tmp_path / "progress.json"
    monkeypatch.setenv(focus._PROGRESS_ENV, str(marker))
    monkeypatch.setattr(focus, "DOMAINS", {"proof": ("tests/sample.py",)})
    monkeypatch.setattr(focus, "_progress", None)
    # Unknown module cannot be silently certified.
    case = SimpleNamespace(nodeid="tests/sample.py::test_hidden[password123]")
    focus.pytest_collection_finish(SimpleNamespace(items=[case]))
    first = focus._read_fixture_progress(marker)
    assert first["collected"] == 1 and first["completed"] == 0
    focus.pytest_runtest_logreport(SimpleNamespace(nodeid=case.nodeid, when="call", duration=0.4))
    focus.pytest_runtest_logreport(SimpleNamespace(nodeid=case.nodeid, when="teardown", duration=0.1))
    focus.pytest_sessionfinish(None, 0)
    report = focus._read_fixture_progress(marker)
    assert report["completed"] == 1 and report["last_module"] == "tests/sample.py"
    assert report["modules"]["tests/sample.py"]["seconds"] == 0.5
    assert "password123" not in marker.read_text() and str(tmp_path) not in marker.read_text()


def test_timeout_preserves_valid_partial_collection_not_pass(monkeypatch):
    module = focus._fixture_selection()[0].split("::")[0]
    def failed(cmd, **kwargs):
        modules = {item.split("::")[0]: {"collected": 0, "completed": 0, "seconds": 0.0}
                   for item in focus._fixture_selection()}
        modules[module] = {"collected": 42, "completed": 16, "seconds": 10.0}
        Path(kwargs["env"][focus._PROGRESS_ENV]).write_text(json.dumps(
            {"schema": focus._PROGRESS_SCHEMA, "collected": 42, "completed": 16,
             "modules": modules, "last_module": module}))
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
    monkeypatch.setattr(focus.subprocess, "run", failed)
    rec = focus.run_fixture_suite()
    assert rec["status"] == "FAIL"
    assert rec["fixture_execution"]["state"] == "TIMEOUT"
    assert rec["fixture_execution"]["progress"]["completed"] == 16
    assert rec["native_fund_paper"]["status"] == "FAIL"


def test_real_pytest_progress_pipeline(monkeypatch, tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    # An actual subprocess under the same plug-in, using a synthetic case and
    # the existing repository scripts on PYTHONPATH. Its intentionally tiny
    # selection does not meet the production domain and native proof checks.
    (root / "sample.py").write_text("def test_synthetic_one():\n    assert 1 == 1\n")
    monkeypatch.setattr(focus, "ROOT", root)
    monkeypatch.setattr(focus, "DOMAINS", {"only": ("sample.py",)})
    monkeypatch.setenv("PYTHONPATH", str(Path(focus.__file__).resolve().parents[1]))
    # Child imports production DOMAINS by design. An out-of-contract test
    # selection cannot obtain an authenticated production progress report.
    rec = focus.run_fixture_suite()
    assert rec["status"] == "FAIL"
    assert rec["fixture_execution"]["state"] == "COLLECTION_PROGRESS_UNVERIFIED"
    assert rec["count"] == 1


@pytest.mark.parametrize("exit_code,oom,stdout,reason", [
    (1, False, "", "REPLAY_FIXTURE_PROCESS_EXIT_NONZERO"),
    (137, True, "", "REPLAY_FIXTURE_OOM_OR_UNVERIFIED"),
    (0, False, "", "REPLAY_FIXTURE_RECEIPT_EMPTY"),
])
def test_container_exit_is_classified_before_decode_and_cleaned(monkeypatch, tmp_path,
                                                                 exit_code, oom, stdout, reason):
    from contextlib import nullcontext
    image = "sha256:" + "b" * 64
    cid, attempt, vol = "a" * 64, "fixture-attempt", "c" * 64
    calls = []
    current = {"image_id": image, "attempt": attempt, "market_provider": "IOL_REST", "database": {"synthetic": True}}
    release = {"source_sha": "a" * 40, "source_tree": "b" * 40}
    def docker_call(*args, **kwargs):
        calls.append(args)
        if args[:2] == ("container", "create"):
            return cid
        return ""
    manager = SimpleNamespace(root=tmp_path, identity=SimpleNamespace(store=tmp_path),
        docker=SimpleNamespace(call=docker_call, command_result=lambda *a, **k:
                               SimpleNamespace(returncode=exit_code, stdout=stdout)),
        inspect=lambda _: {"Name": "/porota-rc6-iol-replay-" + attempt, "Image": image,
                           "Config": {"Labels": {"io.porota.scope": "rc6-iol-replay"}},
                           "State": {"OOMKilled": oom, "ExitCode": exit_code, "Running": False}})
    monkeypatch.setattr(jobs, "scheduler_lock", lambda _: nullcontext())
    monkeypatch.setattr(jobs, "verified_host", lambda *a: (manager, current, release))
    monkeypatch.setattr(replay, "database_snapshot", lambda _: current["database"])
    monkeypatch.setattr(replay, "workspace_volume", lambda _: vol)
    with pytest.raises(host.Hold, match=reason):
        replay.run_host(manager, release["source_sha"], release["source_tree"], attempt)
    assert ("container", "rm", "--volumes", cid) in calls


def test_exact_module_counts_and_typed_execution_rechecked(monkeypatch):
    monkeypatch.setattr(focus, "DOMAINS", {"first": ("tests/a.py", "tests/b.py::test_b1"),
                                         "second": ("tests/a.py::test_a1", "tests/b.py::test_b2")})
    assert focus._fixture_selection() == ["tests/a.py", "tests/b.py::test_b1", "tests/b.py::test_b2"]
    execution = {"state": "COMPLETED", "timeout_seconds": 360, "elapsed_seconds": 15.0,
                 "pytest_exit_code": 0, "progress": {
                     "schema": focus._PROGRESS_SCHEMA, "collected": 4, "completed": 4,
                     "last_module": "tests/b.py",
                     "modules": {"tests/a.py": {"collected": 2, "completed": 2, "seconds": 5.0},
                                 "tests/b.py": {"collected": 2, "completed": 2, "seconds": 10.0}}}}
    report = {"status": "PASS", "count": 4}
    assert focus.fixture_execution_valid(execution, report)
    execution["progress"]["modules"]["tests/b.py"].update(collected=0, completed=0)
    execution["progress"].update(collected=2, completed=2)
    report["count"] = 2
    assert not focus.fixture_execution_valid(execution, report)
    execution.update(state="TIMEOUT", pytest_exit_code=None, elapsed_seconds=360.0)
    assert not focus.fixture_execution_valid(execution, report)
    report["status"] = "FAIL"
    assert focus.fixture_execution_valid(execution, report)
    execution["progress"]["modules"]["tests/b.py"]["secret"] = "private data"
    assert not focus.fixture_execution_valid(execution, report)
    execution["progress"] = None
    assert focus.fixture_execution_valid(execution, report)
    execution["elapsed_seconds"] = float("inf")
    assert not focus.fixture_execution_valid(execution, report)

"""A failed native learning child keeps a bounded typed diagnosis in Actions.

Only fake Docker/SSH replies are used; no runtime, broker or native DB is read.
"""
from hashlib import sha256
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts import porota_actions_host as actions
from scripts import porota_rootless_host as host
from scripts import porota_rootless_jobs as jobs
from tests.test_porota_rootless_jobs import FUND_MARKER, eod_details, release_details


PRIVATE = "PRIVATE_PROVIDER_TOKEN_123"


@pytest.fixture
def relay(tmp_path, monkeypatch):
    identity = host.Identity(os.getuid(), os.getgid(), "porotaadmin", tmp_path / "home")
    host.private_dir(identity.state)
    with host.user_lock(identity.state / "deploy.lock"):
        pass
    current = {"source_sha": "a"*40, "source_tree": "b"*40, "image_id": "sha256:"+"c"*64,
               "attempt": "257-1", "market_provider": "IOL_REST", "database": {"real_orders_sent": 0},
               "roles": {"observer": "d"*64, "dashboard": "e"*64}}
    calls = []
    child = SimpleNamespace(returncode=2, stdout="", stderr=PRIVATE)

    def command_result(*args, **kwargs):
        calls.append(args)
        if "--funds-only" in args:
            return subprocess.CompletedProcess(args, 0, FUND_MARKER, PRIVATE)
        if "/app/rc6_iol_daily_eod.py" in args:
            return subprocess.CompletedProcess(args, 0, json.dumps(eod_details(current["source_sha"])), PRIVATE)
        return child

    manager = SimpleNamespace(docker=SimpleNamespace(command_result=command_result),
                              check_role=lambda *_: {"State": {"Running": True}})
    monkeypatch.setattr(jobs.Identity, "current", lambda: identity)
    monkeypatch.setattr(jobs, "verified_host", lambda *_: (manager, current, {}))
    monkeypatch.setattr(jobs, "database_snapshot", lambda *_: current["database"])
    monkeypatch.setattr(jobs, "execute_commands",
                        lambda *a, **k: pytest.fail("Retired parallel publication reached scheduler"))
    return current, child, calls


def assert_native_owner_calls(current, calls):
    """Only the three factual native owner commands may execute."""
    observer = current["roles"]["observer"]
    assert len(calls) == 3
    assert calls[0][:2] == ("container", "exec")
    assert calls[0][-8:] == (observer, "python", "-B", "-m", "scripts.rc6_iol_observation_collect",
                              "--funds-only", "--max-fund-steps", "64")
    assert calls[1] == ("container", "exec", observer, "python", "-B", "/app/rc6_iol_daily_eod.py")
    assert calls[2] == ("container", "exec", observer, "python", "-B", "-m", "scripts.rc6_learning_release_refresh")
    assert all("validation_projection" not in call and current["roles"]["dashboard"] not in call for call in calls)


def failed_details(sha, component="scalping"):
    details = release_details(sha)
    details.update(state="PARTIAL", result="REFRESH_PARTIAL", exit_code=2)
    codes = {"counterfactual": "LEARNING_WRITER_BUSY", "monthly": "MONTHLY_PAPER_SOURCE_REPLACED",
             "paper_retrospective": "RETROSPECTIVE_QUERY_TIME_BUDGET", "scalping": "SCALPING_RETROSPECTIVE_TIME_BUDGET"}
    details[component] = {"state": "BLOCKED", "reason": codes[component]}
    return details


def wire_failure(child, details, capsys):
    child.stdout = json.dumps(details, sort_keys=True)
    assert jobs.main(["--refresh-release-evidence"]) == 1
    output = capsys.readouterr().out
    wire = json.loads(output)
    assert wire["state"] == "BLOQUEADO"
    assert wire["failure_signature"] == "LEARNING_RELEASE_REFRESH_INCOMPLETE"
    assert PRIVATE not in output
    return wire


@pytest.mark.parametrize("component", ["counterfactual", "monthly", "paper_retrospective", "scalping"])
def test_writer_to_host_reader_and_physical_receipt_preserves_exact_failed_component(
        relay, capsys, monkeypatch, tmp_path, component):
    current, child, calls = relay
    details = failed_details(current["source_sha"], component)
    details["private"] = PRIVATE
    wire = wire_failure(child, details, capsys)
    diagnostic = wire["learning_failure"]
    assert diagnostic["child_exit_code"] == diagnostic["receipt_exit_code"] == 2
    assert diagnostic["child_stdout_sha256"] == sha256(child.stdout.encode()).hexdigest()
    assert diagnostic["child_stdout_bytes"] == len(child.stdout.encode())
    assert diagnostic["known_at"] == details["known_at"]
    assert diagnostic["receipt_real_orders_sent"] == 0
    assert diagnostic["components"][component]["reason"] == details[component]["reason"]
    assert component in diagnostic["failed_checks"]
    assert jobs.learning_failure_receipt_valid(diagnostic, current)
    assert len(json.dumps(wire).encode()) <= jobs.LEARNING_FAILURE_MAX_BYTES
    monkeypatch.setattr(actions, "ssh_run", lambda *_a, **_k: subprocess.CompletedProcess(
        [], 1, json.dumps(wire, sort_keys=True).encode(), PRIVATE.encode()))
    observed = actions.scheduler_postflight([], current, "release_evidence", "RC6_RELEASE_EVIDENCE")
    assert observed["state"] == "NO_VERIFICADO" and observed["exit_code"] == 1
    assert observed["learning_failure"] == diagnostic
    physical = {"state": "VALIDADO_RUNTIME", "source_sha": current["source_sha"], "real_orders_sent": 0,
                "release_evidence": observed}
    def failed_host(*_a, **_k):
        raise actions.HostFailure("RELEASE_EVIDENCE_REFRESH_INCOMPLETE", physical)
    monkeypatch.setattr(actions, "execute", failed_host)
    target = tmp_path / "runtime.json"
    monkeypatch.setattr(sys, "argv", ["host", "deploy", "--receipt", str(target)])
    with pytest.raises(SystemExit) as stopped:
        actions.main()
    assert stopped.value.code == 1
    capsys.readouterr()
    stored = actions.read_local_receipt(target)
    assert stored["state"] == "BLOQUEADO"
    assert stored["release_evidence"]["learning_failure"] == diagnostic
    assert not actions.audit_promotion(stored, {}, operation="deploy", host_succeeded=False, dashboard_succeeded=False)
    assert stored["deployment_phases"]["integral_audit"]["state"] == "BLOQUEADO"
    assert stored["release_evidence"]["learning_failure"] == diagnostic
    assert PRIVATE not in target.read_text()
    assert_native_owner_calls(current, calls)


@pytest.mark.parametrize("damage,check", [
    ("counter_bool", "scalping"), ("wrong_sha", "release_sha"),
    ("fci_counts", "fci"), ("partial", "state"), ("zero_bool", "real_orders_sent"),
    ("bad_component_state", "scalping"),
])
def test_exit_zero_still_rejects_each_invalid_acceptance_predicate(relay, capsys, damage, check):
    current, child, _ = relay
    details = release_details(current["source_sha"])
    child.returncode = 0
    if damage == "counter_bool":
        details["scalping"]["counts"] = {"candidate_rows": True}
    elif damage == "wrong_sha":
        details["release_sha"] = "f"*40
    elif damage == "fci_counts":
        details["fci"]["required_nav_ready"] = 1
    elif damage == "partial":
        details["state"] = "PARTIAL"
    elif damage == "zero_bool":
        details["real_orders_sent"] = False
    else:
        details["scalping"]["state"] = [PRIVATE]
    assert not jobs.learning_release_receipt_valid(details, current["source_sha"])
    wire = wire_failure(child, details, capsys)
    diagnostic = wire["learning_failure"]
    assert diagnostic["checks"]["child_exit"] is True
    assert check in diagnostic["failed_checks"]
    if damage == "counter_bool":
        assert diagnostic["components"]["scalping"]["invalid_counters"] == ["candidate_rows"]


def test_child_nonzero_cannot_be_overridden_by_a_valid_green_body(relay, capsys):
    current, child, _ = relay
    details = release_details(current["source_sha"])
    assert jobs.learning_release_receipt_valid(details, current["source_sha"])
    diagnostic = wire_failure(child, details, capsys)["learning_failure"]
    assert diagnostic["failed_checks"] == ["child_exit"]


def test_provider_strings_unknown_keys_and_untyped_counters_never_cross_boundary(relay, capsys):
    current, child, _ = relay
    details = failed_details(current["source_sha"])
    details["scalping"].update(reason=PRIVATE, path="/private/"+PRIVATE, coverage={
        "all_retained_rows_scanned": False, "candidate_source_rows": 174000,
        "candidate_rows_scanned": 50000, "untrusted": PRIVATE,
        "continuation": {"run_id": 2, "candidate_cursor": 50000, "cycle_cursor": 1024, "stage": "CANDIDATES"}},
        counts={"candidate_rows": 50000, "cycle_rows": False, "future_candidate_rows_excluded": "SECRET", PRIVATE: 9})
    diagnostic = wire_failure(child, details, capsys)["learning_failure"]
    row = diagnostic["components"]["scalping"]
    assert row["reason"] == "UNCLASSIFIED_COMPONENT_REASON"
    assert row["counts"] == {"candidate_rows": 50000}
    assert set(row["invalid_counters"]) == {"cycle_rows", "future_candidate_rows_excluded"}
    assert row["coverage"]["continuation_candidate_cursor"] == 50000
    assert row["coverage"]["continuation_stage"] == "CANDIDATES"
    assert "path" not in row and PRIVATE not in json.dumps(diagnostic)


@pytest.mark.parametrize("raw,status", [
    pytest.param('{"state": "PARTIAL", "st\\u0061te": "COMPLETE"}', "DUPLICATE_KEY", id="duplicate-key"),
    pytest.param('{"x": NaN}', "NONFINITE", id="nan"),
    pytest.param('{"x": Infinity}', "NONFINITE", id="infinity"),
    pytest.param('{"x": 1e999}', "NONFINITE", id="exponent-overflow"),
    pytest.param('[1,2]', "NOT_OBJECT", id="array"),
    pytest.param('{"secret":"'+PRIVATE+'"', "INVALID_JSON", id="unfinished-object"),
    pytest.param("x"*(jobs.LEARNING_CHILD_MAX_BYTES+1), "OVERSIZE", id="ascii-overflow"),
    pytest.param("é"*(jobs.LEARNING_CHILD_MAX_BYTES//2+1), "OVERSIZE", id="utf8-overflow"),
])
def test_bad_or_oversized_json_keeps_parser_status_and_stays_blocked(relay, capsys, raw, status):
    current, child, _ = relay
    child.stdout = raw
    assert jobs.main(["--refresh-release-evidence"]) == 1
    wire = json.loads(capsys.readouterr().out)
    diagnostic = wire["learning_failure"]
    assert diagnostic["decode_state"] == status
    assert diagnostic["checks"]["receipt_decode"] is False
    assert wire["failure_signature"] == ("LEARNING_RELEASE_RECEIPT_OVERSIZE" if status == "OVERSIZE" else
                                         "LEARNING_RELEASE_RECEIPT_INVALID")
    assert jobs.learning_failure_receipt_valid(diagnostic, current)
    assert len(json.dumps(wire).encode()) < jobs.LEARNING_FAILURE_MAX_BYTES
    assert PRIVATE not in json.dumps(wire)


@pytest.mark.parametrize("damage", ["coordinate", "attempt", "new_key", "reason", "failure_phase", "counter_bool", "checksum", "oversize",
                                   "failed_checks", "nested_type", "state_type"])
def test_host_reader_rejects_untyped_forged_or_oversized_diagnostics(relay, capsys, monkeypatch, damage):
    current, child, _ = relay
    wire = wire_failure(child, failed_details(current["source_sha"]), capsys)
    diagnostic = wire["learning_failure"]
    if damage == "coordinate":
        diagnostic["source_tree"] = "f"*40
    elif damage == "attempt":
        diagnostic["attempt"] = "258-1"
    elif damage == "new_key":
        diagnostic["provider_payload"] = PRIVATE
    elif damage == "reason":
        diagnostic["components"]["scalping"]["reason"] = PRIVATE
    elif damage == "failure_phase":
        diagnostic["components"]["paper_retrospective"]["failure_phase"] = PRIVATE
    elif damage == "counter_bool":
        diagnostic["components"]["scalping"]["counts"]["candidate_rows"] = True
    elif damage == "checksum":
        diagnostic["child_stdout_sha256"] = PRIVATE
    elif damage == "oversize":
        diagnostic["reason"] = "X"*(jobs.LEARNING_FAILURE_MAX_BYTES+1)
    elif damage == "failed_checks":
        diagnostic["failed_checks"] = []
    elif damage == "nested_type":
        diagnostic["components"]["scalping"]["invalid_counters"] = [[PRIVATE]]
    else:
        diagnostic["receipt_state"] = [PRIVATE]
    assert not jobs.learning_failure_receipt_valid(diagnostic, current)
    monkeypatch.setattr(actions, "ssh_run", lambda *_a, **_k: subprocess.CompletedProcess(
        [], 1, json.dumps(wire).encode(), PRIVATE.encode()))
    observed = actions.scheduler_postflight([], current, "release_evidence", "RC6_RELEASE_EVIDENCE")
    assert observed["state"] == "NO_VERIFICADO" and observed["reason"] == "LEARNING_RELEASE_REFRESH_INCOMPLETE"
    assert observed["diagnostic_error"] == "LEARNING_FAILURE_RECEIPT_INVALID"
    assert "learning_failure" not in observed and PRIVATE not in json.dumps(observed)


def test_maximum_typed_component_summary_is_bounded(relay):
    current, child, _ = relay
    details = failed_details(current["source_sha"])
    for key in jobs.LEARNING_COMPONENTS:
        details[key] = {"state": "BLOCKED", "reason": "SCALPING_RETROSPECTIVE_TIME_BUDGET",
                        "counts": {name: 2**63-1 for name in jobs.LEARNING_COUNTERS[key]},
                        "coverage": {**{name: True for name in jobs.LEARNING_COVERAGE_BOOLS},
                                     **{name: 2**63-1 for name in jobs.LEARNING_COVERAGE_INTS}}}
    raw = json.dumps(details)
    diagnostic = jobs.learning_failure_diagnostic(current, child, details, "DECODED", raw.encode())
    assert jobs.learning_failure_receipt_valid(diagnostic, current)
    assert len(json.dumps(diagnostic).encode()) < jobs.LEARNING_FAILURE_MAX_BYTES


def test_extended_sqlite_driver_code_is_preserved_without_accepting_provider_strings(relay, capsys):
    current, child, _ = relay
    details = failed_details(current["source_sha"])
    details["scalping"]["reason"] = "SQLITE_IOERR_FSYNC"
    diagnostic = wire_failure(child, details, capsys)["learning_failure"]
    assert diagnostic["components"]["scalping"]["reason"] == "SQLITE_IOERR_FSYNC"


def test_p7_failure_phase_and_native_fci_counter_survive_failed_release(relay, capsys):
    current, child, calls = relay
    details = failed_details(current["source_sha"], "paper_retrospective")
    details["paper_retrospective"].update(state="NO_VERIFICADO", failure_phase="PAPER_DECISIONS",
        reason="RETROSPECTIVE_QUERY_TIME_BUDGET", counts={"positions": 160, "fills": 365})
    details["fci"].update(state="OBSERVED", native_assets=21, nav_histories=21, dated_terms_ready=18,
                          required_nav_ready=17, native_ars_inputs_verified=17, availability="AVAILABLE")
    diagnostic = wire_failure(child, details, capsys)["learning_failure"]
    p7 = diagnostic["components"]["paper_retrospective"]
    assert p7["failure_phase"] == "PAPER_DECISIONS"
    assert p7["counts"] == {"positions": 160, "fills": 365}
    assert diagnostic["components"]["fci"]["counts"]["native_ars_inputs_verified"] == 17
    assert diagnostic["checks"]["fci"] is True
    assert_native_owner_calls(current, calls)
    assert "paper_retrospective" in diagnostic["failed_checks"]


def test_changed_native_identity_blocks_daily_publication_and_learning(relay, capsys, monkeypatch):
    current, child, calls = relay
    reads = iter([current["database"], {"real_orders_sent": 1}])
    monkeypatch.setattr(jobs, "database_snapshot", lambda *_: next(reads))
    child.stdout = json.dumps(release_details(current["source_sha"]))
    child.returncode = 0
    assert jobs.main(["--refresh-release-evidence"]) == 1
    wire = json.loads(capsys.readouterr().out)
    assert wire["failure_signature"] == "PAPER_RELEASE_DATABASE_IDENTITY_CHANGED"
    assert len(calls) == 2
    assert not any("validation_projection" in call or "scripts.rc6_learning_release_refresh" in call for call in calls)

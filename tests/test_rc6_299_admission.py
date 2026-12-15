"""Simulate a missed T-10 and a slow observer at the opening of PAPER."""
import json
import os
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import rc6_paper_admission_gate as gate
from scripts import porota_rootless_host as host
from scripts import porota_rootless_jobs as jobs


@pytest.fixture
def opening(tmp_path, monkeypatch):
    identity = host.Identity(os.getuid(), os.getgid(), "paper-fixture", tmp_path / "home")
    current = {"source_sha": "a" * 40, "source_tree": "b" * 40, "image_id": "sha256:" + "c" * 64,
               "database": {"real_orders_sent": 0}, "market_provider": "IOL_REST"}
    host.private_dir(identity.state / "releases" / current["source_sha"] / "source")
    host.private_dir(identity.operator)
    with host.user_lock(identity.state / "deploy.lock"):
        pass
    intent = {"candidate_sha": current["source_sha"], "candidate_tree_sha": current["source_tree"],
              "image_id": current["image_id"], "rearm_run_id": 299}
    tick = SimpleNamespace(now=datetime(2026, 12, 15, 10, 30, 19, tzinfo=gate.TZ),
                           ready=False, paused=False, age=0, calls=[], identity=identity,
                           status="COMPLETE", elapsed=0, timed_out=False)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return tick.now.astimezone(tz)

    def capture(unit, *args, **kwargs):
        tick.elapsed += tick.duration
        if unit == jobs.IOL_HEALTH:
            return {"source": "IOL_REST", "result": "AUTHENTICATED", "exit_code": 0}
        return {"source": "IOL_REST", "source_cycle": {"status": tick.status, "real_orders_sent": 0},
                "exit_code": 2 if tick.status == "DEGRADED" else 0}

    def probe(command, *, stdout, env, timeout, **kwargs):
        assert command[-2:] == ("--revalidate-release", current["source_sha"])
        assert env["POROTA_RC6_MARKET_PROVIDER"] == "IOL_REST"
        assert 0 < timeout <= 45
        tick.calls.append(timeout)
        if tick.timed_out:
            raise subprocess.TimeoutExpired(command, timeout)
        observer = {"state": "GREEN", "market_provider": "IOL_REST", "iol_owner_authenticated": True,
                    "observer_state": {"mode": "PRODUCTION_PAPER", "session_state": "MARKET_OPEN",
                                       "process_state": "RUNNING", "real_orders_sent": 0}}
        if not tick.ready:
            observer.update(state="RED", reason="IOL_OBSERVER_PROCESS_NOT_READY")
            observer["observer_state"]["process_state"] = "STARTING"
        report = {"schema": "POROTA_RC6_PREOPEN_V3", "status": observer["state"],
                  "phase": gate.REVALIDATION_PHASE, "dry_equivalent": False, "read_only": False,
                  "generated_at_ar": (tick.now - timedelta(seconds=tick.age)).isoformat(),
                  "red_checks": [] if tick.ready else ["observer_db"], "checks": {"observer_db": observer}}
        report["paper_admission_receipt"] = gate.publish_release_revalidation(
            report, now=tick.now, expected_source_sha=current["source_sha"])
        stdout.write(json.dumps(report).encode())
        return subprocess.CompletedProcess(command, 0 if tick.ready else 2)

    def run(unit=jobs.IOL_COLLECTOR, duration=4):
        tick.duration = duration
        return jobs.run_job(unit, root=tmp_path, identity=identity, run=probe)

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr(gate, "rootless_host_operator_directory", lambda: identity.operator)
    monkeypatch.setattr(gate, "evaluate_rearm", lambda **kw: (not tick.paused, "OPERATOR_PAUSED", intent))
    monkeypatch.setattr(jobs, "verified_host", lambda *args: (None, current, {}))
    monkeypatch.setattr(jobs, "database_snapshot", lambda path: current["database"])
    monkeypatch.setattr(jobs, "refresh_pending_fund_nav", lambda *args, **kw: None)
    monkeypatch.setattr(jobs, "datetime", Clock)
    monkeypatch.setattr(jobs, "monotonic", lambda: tick.elapsed)
    monkeypatch.setattr(jobs, "run_iol_job", capture)
    tick.run = run
    tick.daily = identity.operator / gate.HOST_V2_RECEIPT.name
    tick.proof = identity.operator / gate.REVALIDATION_NAME
    gate._write_gate(tick.daily, {
        "schema": "RC6_PAPER_PREOPEN_GATE_V2", "status": "GO_PAPER_SCALPING",
        "reason": "PREOPEN_GREEN_RELEASE_PAPER_ZERO", "candidate_sha": "f" * 40,
        "market_provider": "IOL_REST", "phase": "T_MINUS_10", "trade_day_ar": "2026-12-14",
        "issued_at_ar": "2026-12-14T10:20:17-03:00"}, private=True)
    return tick


def test_health_red_then_next_completed_capture_recovers_once_and_preserves_daily(opening):
    daily = opening.daily.read_bytes()
    first = opening.run(jobs.IOL_HEALTH)
    assert first["commands"][0]["result"] == "AUTHENTICATED"
    assert first["paper_recovery"]["preopen_red_reasons"] == {"observer_db": "IOL_OBSERVER_PROCESS_NOT_READY"}
    assert json.loads(opening.proof.read_bytes())["status"] == "NO_GO_PAPER_SCALPING"
    opening.now += timedelta(minutes=2)
    opening.ready = True
    second = opening.run(duration=108)
    assert second["paper_recovery"]["result"] == "GO_PAPER_SCALPING"
    assert second["paper_recovery"]["t10_state"] == "T10_PRIOR_SESSION"
    proof = opening.proof.read_bytes()
    assert json.loads(proof)["issued_at_ar"] == opening.now.isoformat()
    assert "paper_recovery" not in opening.run()
    assert "paper_recovery" not in opening.run(jobs.IOL_HEALTH)
    assert opening.proof.read_bytes() == proof
    assert opening.daily.read_bytes() == daily
    assert len(opening.calls) == 2


def test_automatic_due_check_cannot_race_another_revalidation(opening, monkeypatch):
    def check_under_lock(*args, **kwargs):
        with pytest.raises(host.Hold, match="OWNER_BUSY"):
            with host.user_lock(opening.identity.state / "paper-preopen-revalidation.lock"):
                pytest.fail("unlocked admission check")
        return gate.iol_recovery_due(*args, **kwargs)

    monkeypatch.setattr(jobs, "iol_recovery_due", check_under_lock)
    with host.user_lock(opening.identity.state / "deploy.lock"), pytest.raises(host.Hold, match="DEPLOY_IN_PROGRESS"):
        opening.run()
    with host.user_lock(opening.identity.state / "paper-preopen-revalidation.lock"):
        assert opening.run()["paper_recovery"]["reason"] == "PAPER_RELEASE_REVALIDATION_IN_PROGRESS"
    assert not opening.calls
    opening.ready = True
    assert opening.run()["paper_recovery"]["result"] == "GO_PAPER_SCALPING"


def test_coincident_pause_closed_session_or_missing_capture_cannot_recover(opening):
    opening.ready = True
    opening.paused = True
    assert "paper_recovery" not in opening.run()
    opening.paused = False
    opening.status = "DEGRADED"
    assert opening.run()["exit_code"] == 2
    opening.status = "NOT_DUE"
    assert "paper_recovery" not in opening.run()
    opening.status = "COMPLETE"
    opening.now = opening.now.replace(hour=17)
    assert "paper_recovery" not in opening.run()
    assert not opening.calls and not opening.proof.exists()


def test_overbudget_or_timed_out_capture_does_not_replace_the_probe(opening):
    opening.ready = True
    opening.timed_out = True
    for result in (opening.run(duration=209), opening.run(jobs.IOL_HEALTH, duration=59)):
        assert result["exit_code"] == 0
        assert result["paper_recovery"]["reason"] == "PAPER_INTRADAY_REVALIDATION_TIMEOUT"
    assert not opening.calls
    assert opening.run(duration=198)["paper_recovery"]["reason"] == "PAPER_INTRADAY_REVALIDATION_TIMEOUT"
    assert len(opening.calls) == 1 and opening.calls[0] < 12
    assert not opening.proof.exists()
    opening.timed_out = False
    opening.age = gate.RECOVERY_PROBE_MAX_AGE_SECONDS + 1
    assert opening.run()["paper_recovery"]["result"] == "NO_GO_PAPER_SCALPING"
    opening.age = 0
    assert opening.run()["paper_recovery"]["result"] == "GO_PAPER_SCALPING"

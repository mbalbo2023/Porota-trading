from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import rc6_validation_projection as projection


def test_old_preopen_receipt_cannot_promote_history_green(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    receipt = {
        "source": "rc6-preopen-freshness-audit/read-only", "state": "READY",
        "generated_at": (now - timedelta(days=3)).isoformat(),
        "expected_session_date": "2026-10-20",
        "metrics": {"available": True, "expected_session_date": "2026-10-20",
                    "target_total": 2, "fresh_total": 2},
    }
    (tmp_path / "preopen_freshness_rc6.json").write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setenv("POROTA_VALIDATION_ROOT", str(tmp_path))
    monkeypatch.setenv("POROTA_PAPER_DB", str(tmp_path / "missing.db"))
    # A stale receipt requires a fresh DB read; when unavailable it fails closed.
    assert projection._freshness_pulse()["available"] is False


def test_old_operational_day_remains_historical_and_future_day_is_excluded():
    now = datetime(2026, 9, 11, 18, tzinfo=timezone.utc)
    result = projection._activity_check({"days": [
        {"date_ar": "2026-09-12", "decisions": 2},
        {"date_ar": "2026-09-10", "decisions": 1, "fills": 1, "closed": 1},
    ]}, now)
    assert result["status"] == "HISTORICAL"
    assert result["session_date"] == "2026-09-10"
    assert result["sessions_observed"] == 1


def test_daily_projection_latches_only_fully_verified_snapshot(tmp_path):
    path = projection.snapshot_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 3,
        "ledger_status": "FULLY_VERIFIED",
        "milestones": {"M2": {
            "state": "GREEN",
            "compliance_pct": 100,
            "observed_evidence": "evidence",
            "deviation": "none",
            "blocker": "none",
            "next_action": "retain",
        }},
    }), encoding='utf-8')

    payload = projection.refresh(tmp_path, full_verify=False)

    assert payload["ledger_status"] == "DAILY_COMPACT"
    assert payload["milestones"]["M2"]["state"] == "GRAY"
    assert payload["milestones"]["M2"]["last_check"] is None
    assert projection._read_raw(tmp_path)["milestones"]["M2"]["observed_evidence"] == "evidence"


def test_daily_projection_does_not_trust_unverified_snapshot(tmp_path):
    path = projection.snapshot_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema_version": 2,
        "ledger_status": "DAILY_COMPACT",
        "milestones": {"M2": {"state": "GREEN", "compliance_pct": 100}},
    }), encoding='utf-8')

    payload = projection.refresh(tmp_path, full_verify=False)

    assert payload["milestones"]["M2"]["state"] == "GRAY"

def test_explicit_full_verify_is_the_only_path_that_requests_deep_db_check(tmp_path, monkeypatch):
    captured = {}
    monkeypatch.setattr(projection.dynamic, "evaluate",
                        lambda records, *, deep_db_check: captured.setdefault("deep", deep_db_check) or {})
    monkeypatch.setattr(projection.dynamic, "summary", lambda rows: {"milestones_green": 0, "milestones_total": 0, "critical_red": [], "dynamic": True})

    projection.refresh(tmp_path, full_verify=False)

    assert captured["deep"] is False

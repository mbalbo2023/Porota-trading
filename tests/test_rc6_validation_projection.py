from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import rc6_validation_projection as projection
import pytest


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
    captured = []
    evaluate = projection.dynamic.evaluate

    def record_depth(records, *, deep_db_check, **observations):
        captured.append(deep_db_check)
        return evaluate(records, deep_db_check=deep_db_check, **observations)

    monkeypatch.setattr(projection.dynamic, "evaluate", record_depth)
    monkeypatch.setattr(projection.dynamic, "summary", lambda rows: {"milestones_green": 0, "milestones_total": 0, "critical_red": [], "dynamic": True})

    projection.refresh(tmp_path, full_verify=False)

    assert captured == [False]
    projection.refresh(tmp_path, full_verify=True)
    assert captured == [False, True]


@pytest.mark.parametrize("observed,status", [(0, "PENDIENTE"), (2, "OBSERVADO"), (4, "VERIFICADO")])
def test_native_iol_daily_publication_uses_its_own_series_denominator(monkeypatch, tmp_path, observed, status):
    from rc6_postclose_source_contract import IOL_PROVENANCE
    from rc6_iol_daily_eod import SCOPE

    now = datetime(2026, 12, 9, 21, 20, tzinfo=timezone.utc)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    receipt = {"schema": "rc6.postclose-eod-source.v2", "source": "IOL_REST", "scope": SCOPE,
               "session": "2026-12-09", "source_native_provenance": IOL_PROVENANCE,
               "verified_native_series": observed, "required_native_series": 4,
               "verified_exact_keys": 0, "required_exact_keys": 0, "settlement": "UNREPORTED",
               "density_authority": False, "all_families_approved": False, "paper_entry_authority": False,
               "obligatory_scope": "OPERATED_OR_MANAGED_COMPLETED_SESSION",
               "source_sha": "a" * 40, "source_success_at": (now - timedelta(seconds=10)).isoformat() if observed else None,
               "paper_dataset_id": "4a49f24d-d45c-4b3a-a39e-270f5bec5399",
               "source_detail_sha256": "d" * 64, "source_cohort_sha256": "e" * 64,
               "coverage_state": "COMPLETE" if observed == 4 else "PARTIAL",
               "state": "VERIFIED_SOURCE_SESSION" if observed == 4 else "PARTIAL_SOURCE_SESSION",
               "reason": "IOL_NATIVE_DAILY_COHORT_OBSERVED" if observed == 4 else "IOL_NATIVE_DAILY_COHORT_PARTIAL"}
    monkeypatch.setattr(projection, "postclose_eod_receipt", lambda *args, **kwargs: receipt)
    pulse = projection._postclose_pulse(now, tmp_path / "paper.db",
                                       {"candidate_sha": "a" * 40, "deployment_sha": "c" * 40})
    assert pulse["status"] == status
    assert pulse["observed"] == observed and pulse["target"] == 4
    assert pulse["measurement_basis"] == "NATIVE_SERIES"
    assert pulse["source_sha"] == "a" * 40
    if observed:
        assert pulse["observed_at"] == receipt["source_success_at"]
        late = projection._postclose_pulse(now + timedelta(hours=2), tmp_path / "paper.db",
                                          {"candidate_sha": "a" * 40, "deployment_sha": "c" * 40})
        assert late["status"] == status and late["observed_at"] == pulse["observed_at"]

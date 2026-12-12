"""The current review, campaign and daily cut must remain independently auditable."""
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import patch

import pytest

from em_validation_campaign_rc6 import MILESTONE_BY_CODE, ledger_path
import rc6_validation_dynamic as dynamic
import rc6_validation_projection as projection
from rc6_validation_runtime import criterion
from tests import test_rc6_postclose_validation_publish as fixtures


@pytest.fixture
def runtime():
    case = fixtures.Campaign()
    case.setUp()
    try:
        yield case
    finally:
        case.doCleanups()


def _read(case, at):
    return projection.read(case.root, now=at)


def test_closed_market_has_a_current_safety_cut_without_inventing_a_campaign(runtime):
    runtime.publish(runtime.now)
    campaign = projection.snapshot_path(runtime.root)
    ledger = ledger_path(runtime.root)
    before = campaign.read_bytes(), ledger.read_bytes()
    saturday = runtime.now + timedelta(days=1)
    runtime.mark_session(saturday)
    snap = _read(runtime, saturday)
    assert snap["snapshot_status"] == "STALE" and snap["summary"]["milestones_green"] == 0
    assert snap["milestones"]["M1"]["claim_status"] == "STALE"
    review = snap["current_review"]
    assert not review["campaign_modified"] and not review["entry_authority"]
    assert review["summary"]["milestones_green"] == 1
    assert review["summary"]["paper_milestones_total"] == 10
    assert review["milestones"].keys() == MILESTONE_BY_CODE.keys()
    for code, row in review["milestones"].items():
        assert row["deviation"] and row["implementation_detail"]
        if code in {"M10", "M11"}:
            assert row["claim_status"] == "BLOCKED_BY_POLICY" and not row["criteria_evidence"]
            continue
        assert set(row["criteria_evidence"]) == set(MILESTONE_BY_CODE[code].exit_criteria)
        assert all(item["review_source"] for item in row["criteria_evidence"].values())
    safety = review["milestones"]["M1"]
    assert safety["work_status"] == "COMPLETED" and safety["verified_count"] == safety["required_count"] == 4
    assert all(c["review_source"] == "RUNTIME" for c in safety["criteria_evidence"].values())
    assert safety["criteria_evidence"]["real_orders_sent=0"]["observed_at"] == saturday.isoformat()
    assert safety["criteria_evidence"]["SIMULATED"]["observed_at"] == (runtime.now - timedelta(hours=2)).isoformat()
    assert review["milestones"]["M7"]["verified_count"] == 1
    assert review["milestones"]["M3"]["criteria_status"]["freshness"] == "NOT_DUE"
    assert review["milestones"]["M8"]["verified_count"] == 0
    assert (campaign.read_bytes(), ledger.read_bytes()) == before


def test_same_day_daily_green_cannot_override_an_expired_or_failed_live_heartbeat(runtime):
    day = runtime.now + timedelta(days=1)
    runtime.mark_session(day)
    with patch.object(projection, "datetime") as clock:
        clock.now.return_value = day
        projection.refresh(runtime.root, full_verify=False, daily_audit=True)
    now = day + timedelta(seconds=121)
    snap = _read(runtime, now)
    assert snap["snapshot_status"] == "UNAVAILABLE"
    assert snap["daily_evidence"]["milestones"]["M1"]["state"] == "GREEN"
    cut = snap["current_review"]["milestones"]["M1"]
    assert cut["verified_count"] == 2 and cut["state"] == "YELLOW"
    assert cut["criteria_evidence"]["real_orders_sent=0"]["review_source"] == "UNAVAILABLE"
    runtime.mark_session(now, real_orders=1)
    failed = _read(runtime, now)["current_review"]
    assert failed["milestones"]["M1"]["state"] == "RED"
    assert failed["summary"]["critical_red"] == ["M1"]
    runtime.mark_session(now, heartbeat=now + timedelta(microseconds=1))
    assert _read(runtime, now)["current_review"]["milestones"]["M1"]["state"] != "GREEN"
    assert not projection.snapshot_path(runtime.root).exists()
    assert not ledger_path(runtime.root).exists()


@pytest.mark.parametrize("change", ["missing", "missing_source", "early", "future_evaluation"])
def test_truncated_or_misdated_green_is_regraded_in_the_original_denominator(runtime, change):
    runtime.publish(runtime.now)
    path = projection.snapshot_path(runtime.root)
    raw = json.loads(path.read_bytes())
    row = raw["milestones"]["M1"]
    checks = row["criteria_evidence"]
    if change == "missing":
        checks["invented"] = checks.pop("real_orders_sent=0")
    elif change == "missing_source":
        checks["real_orders_sent=0"]["source"] = ""
    elif change == "early":
        checks["real_orders_sent=0"]["observed_at"] = (runtime.now - timedelta(hours=4)).isoformat()
    else:
        row["evaluated_at"] = (runtime.now + timedelta(minutes=1)).isoformat()
    runtime.write_json(path, raw)
    result = _read(runtime, runtime.now)["milestones"]["M1"]
    assert result["state"] != "GREEN" and result["compliance_pct"] != 100
    assert result["claim_status"] != "VERIFIED_CURRENT"
    if change != "future_evaluation":
        assert result["compliance_pct"] == 75
        assert set(result["criteria_evidence"]) == set(MILESTONE_BY_CODE["M1"].exit_criteria)


def test_dynamic_grade_does_not_shrink_the_denominator_or_substitute_an_unknown_criterion():
    row = dynamic.grade({"milestone": "M5"}, {"exits": criterion("VERIFICADO"),
                                              "unrelated": criterion("VERIFICADO")})
    assert row["state"] == "YELLOW" and row["compliance_pct"] == 20
    assert row["required_count"] == 5 and row["verified_count"] == 1


def test_multiple_sessions_requires_a_separate_earlier_archived_postclose_on_this_install(runtime):
    runtime.publish(runtime.now)
    assert _read(runtime, runtime.now)["current_review"]["milestones"]["M4"]["verified_count"] == 0
    next_day = runtime.now + timedelta(days=4)
    runtime.mark_session(next_day)
    runtime.publish(next_day)
    row = _read(runtime, next_day)["current_review"]["milestones"]["M4"]
    assert row["verified_count"] == 1 and row["state"] == "YELLOW"
    proof = row["criteria_evidence"]["multiple sessions"]
    assert proof["review_source"] == "CAMPAIGN"
    assert proof["previous_observed_at"] == runtime.now.isoformat()
    assert proof["observed_at"] == next_day.isoformat()
    assert row["criteria_status"]["daily reconciliation"] == "NO_VERIFICADO"


def test_another_release_or_foreign_report_cannot_supply_a_second_session(runtime):
    runtime.publish(runtime.now)
    from cg_paper_workspace import artifact_root
    report = next((artifact_root(runtime.db) / "reports" / "validation-action4").glob("*/*.json"))
    data = json.loads(report.read_bytes())
    data["origin"]["deployment_sha"] = "0" * 40
    runtime.write_json(report, data)
    next_day = runtime.now + timedelta(days=4)
    runtime.mark_session(next_day)
    runtime.publish(next_day)
    assert _read(runtime, next_day)["current_review"]["milestones"]["M4"]["verified_count"] == 0
    with patch.dict("os.environ", {"POROTA_BUILD_SHA": "1" * 40}):
        review = _read(runtime, next_day)["current_review"]
    assert review["summary"]["milestones_green"] == 0
    assert review["milestones"]["M1"]["implementation_status"] == "UNKNOWN"


def test_aggregate_contract_observation_has_a_clock_but_cannot_approve_m2(runtime):
    from rc6_iol_reference_inventory import SUMMARY, SUMMARY_SCHEMA
    from rc6_ppi_shared_feed import _sha
    marker_path = runtime.data / "deploy" / "CURRENT_STATE_V2.json"
    marker = json.loads(marker_path.read_bytes())
    runtime.write_json(marker_path, {**marker, "market_provider": "IOL_REST"})
    stamp = (runtime.now - timedelta(minutes=1)).isoformat()
    receipt = (runtime.now - timedelta(days=1)).isoformat()
    row = {"checked": 5, "contract_verified": 3, "corroborated": 4,
           "assessment_at": stamp, "source_as_of": receipt}
    summary = {"schema": SUMMARY_SCHEMA, "assessment_at": stamp, "entry_authority": False,
               "source_sha": marker["candidate_sha"], "source_tree": marker["candidate_tree_sha"],
               "families": {"BONOS": row}}
    path = runtime.data / "market" / SUMMARY
    runtime.write_json(path, {**summary, "sha256": _sha(summary)})
    current = _read(runtime, runtime.now)["current_review"]["milestones"]["M2"]
    assert current["verified_count"] == 0 and current["state"] != "GREEN"
    check = current["criteria_evidence"]["Contract Evidence"]
    assert check["status"] == "OBSERVADO" and check["review_source"] == "CATALOG"
    assert "3 de 5" in check["detail"] and receipt in check["detail"]
    assert check["observed_at"] == stamp and not check["deployment_sha"]
    runtime.write_json(path, {**summary, "sha256": "0" * 64})
    result = _read(runtime, runtime.now)["current_review"]["milestones"]["M2"]
    assert result["criteria_status"]["Contract Evidence"] == "NO_VERIFICADO"


def test_missing_chain_head_keeps_campaign_unverified_but_does_not_erase_live_safety(runtime):
    runtime.publish(runtime.now)
    path = projection.snapshot_path(runtime.root)
    doc = json.loads(path.read_bytes())
    doc.pop("ledger_head_sha256")
    runtime.write_json(path, doc)
    result = _read(runtime, runtime.now)
    assert result["snapshot_status"] == "STALE"
    assert result["summary"]["milestones_green"] == 0
    assert result["current_review"]["milestones"]["M1"]["state"] == "GREEN"

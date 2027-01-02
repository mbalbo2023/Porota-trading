"""SHADOW capacity evidence cannot activate an unverified live PPI/Watch budget."""
from copy import deepcopy
from datetime import timedelta
import json
from pathlib import Path
import subprocess
import sys

import pytest
import rc6_dynamic_universe.promotion as promotion

from rc6_dynamic_universe.common import digest, identity
from rc6_dynamic_universe.promotion import (APPROVAL_SCHEMA, DEFAULT_POLICY, POLICY_PATH,
    RuntimeCapacityController, build_recommendation, resolve_capacity_policy, runtime_policy_fingerprint)
from rc6_dynamic_universe.orchestrator import EnginePolicy, UniverseOrchestrator, reconcile_endpoint_slots
from tests.test_rc6_ppi_capacity_benchmark import wire, measure
from tests.test_rc6_dynamic_orchestrator import catalog, frozen, obs, OPEN


def approved(wire):
    report = measure(wire, cadence_seconds=30)
    at = wire[0].now()
    policy = deepcopy(DEFAULT_POLICY)
    rec = build_recommendation(report, policy=policy, as_of=at)
    assert rec["status"] == "SHADOW_RECOMMENDATION"
    approval = {"schema": APPROVAL_SCHEMA, "approved": True, "reviewer": "explicit-test-review",
        "reviewed_at": at.isoformat(), "recommendation_digest": rec["recommendation_digest"],
        "runtime_policy_fingerprint": rec["runtime_policy_fingerprint"]}
    approval["approval_digest"] = digest(approval)
    policy.update(mode="APPROVED", approved_recommendation_digest=rec["recommendation_digest"])
    return policy, rec, report, approval, at


def controller(values, **kwargs):
    policy, rec, report, approval, _ = values
    return RuntimeCapacityController(environ={}, policy=policy, recommendation=rec, report=report, approval=approval, **kwargs)


def shadow_selection(values, *, family_mix=False):
    policy, rec, _, _, at = values
    assets = catalog(30)
    if family_mix:
        assets[0]["instrument_type"] = "CEDEARS"
        assets[1]["instrument_type"] = "ETFS"
    plans = {}
    for engine, profile in rec["engines"].items():
        spec = profile["profile"]
        engine_policy = EnginePolicy(engine=engine, **{k: v for k, v in spec.items() if k != "endpoints"})
        previous = None
        for tick in [*range(16), 135]:
            cut = at + timedelta(seconds=tick)
            observations = [obs(a, cut, source="PPI_MARKETDATA_INTRADAY" if engine == "SCALPING" else "PPI_MARKETDATA_CURRENT",
                endpoint="intraday" if engine == "SCALPING" else "current") for a in assets]
            previous = UniverseOrchestrator(assets, policy=engine_policy).plan(at=cut, session_open=OPEN,
                frozen=frozen(assets), capacity=profile["capacity"], observations=observations, previous=previous)
        plans[engine] = previous
    end = at + timedelta(seconds=135)
    state = controller(values).state(end)
    return {"as_of": end.isoformat(), "phase": "OPEN", "mode": "SHADOW", "engines": plans,
        "capacity_policy": state, "real_orders_sent": 0, "real_routes": "NOT_CALLED"}, assets, end


def test_shipped_policy_off_has_stable_fingerprint_and_no_activation(tmp_path):
    assert json.loads(POLICY_PATH.read_text()) == DEFAULT_POLICY
    ctl = RuntimeCapacityController(tmp_path / "missing.db", environ={}, policy=DEFAULT_POLICY)
    state = ctl.state(OPEN)
    baseline = [("GGAL", "ACCIONES", "A-24HS")]
    assert state["status"] == "OFF_BASELINE" and state["baseline_limits"] == {"EQUITY_SPOT": 20, "SCALPING": 40}
    assert ctl.selection("EQUITY_SPOT", baseline, as_of=OPEN)["selected"] == baseline
    assert ctl.state(OPEN + timedelta(seconds=60))["fingerprint"] == state["fingerprint"]
    assert not list(tmp_path.iterdir())


def test_runtime_controller_does_not_load_historical_ppi_capacity():
    # A fresh interpreter prevents a prior offline fixture import from hiding
    # a runtime import. Inspect all supported and rejected policy coordinates.
    program = """
import sys
from rc6_dynamic_universe.promotion import DEFAULT_POLICY, RuntimeCapacityController
from rc6_dynamic_universe.live import plan_observations
for mode in ("OFF", "SHADOW", "APPROVED"):
    ctl = RuntimeCapacityController(environ={}, policy={**DEFAULT_POLICY, "mode": mode})
    if not (ctl.state()["status"] in {"OFF_BASELINE", "BASELINE_FAIL_CLOSED"}):
        raise AssertionError('RC6_CHILD_CHECK_FAILED: ctl.state()["status"] in {"OFF_BASELINE", "BASELINE_FAIL_CLOSED"}')
    if not (not ctl.selection("SCALPING", [])["dynamic"]):
        raise AssertionError('RC6_CHILD_CHECK_FAILED: not ctl.selection("SCALPING", [])["dynamic"]')
ctl = RuntimeCapacityController(environ={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"},
                               policy=DEFAULT_POLICY)
if not (ctl.state()["status"] == "BASELINE_FAIL_CLOSED"):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: ctl.state()["status"] == "BASELINE_FAIL_CLOSED"')
if not ("rc6_dynamic_universe.capacity" not in sys.modules):
    raise AssertionError('RC6_CHILD_CHECK_FAILED: "rc6_dynamic_universe.capacity" not in sys.modules')
"""
    subprocess.run([sys.executable, "-c", program], check=True,
                   cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True)


def test_iol_profile_cannot_use_the_ppi_capacity_policy(wire):
    policy, recommendation, report, approval, at = approved(wire)
    ctl = RuntimeCapacityController(environ={"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"},
                                   policy=policy, recommendation=recommendation, report=report, approval=approval)
    state = ctl.state(at)
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["reason_codes"] == ["IOL_DYNAMIC_CAPACITY_UNVERIFIED"]
    assert not state["production_limits_modified"]


def test_synthetic_self_consistent_review_cannot_grant_external_ppi_capacity(monkeypatch):
    """A valid local hash chain is not independent OPEN/provider-owner proof."""
    policy = deepcopy(DEFAULT_POLICY)
    policy["mode"] = "APPROVED"
    recommendation = {
        "schema": promotion.SCHEMA,
        "status": "SHADOW_RECOMMENDATION",
        "created_at": OPEN.isoformat(),
        "expires_at": (OPEN + timedelta(hours=1)).isoformat(),
        "runtime_policy_fingerprint": runtime_policy_fingerprint(policy),
        "engines": {"SCALPING": {"capacity": {"safe_limit": 15}}},
        "global_budget": {"global_limit": 45},
    }
    recommendation["recommendation_digest"] = digest(recommendation)
    policy["approved_recommendation_digest"] = recommendation["recommendation_digest"]
    approval = {
        "schema": APPROVAL_SCHEMA, "approved": True,
        "reviewer": "synthetic-self-review", "reviewed_at": OPEN.isoformat(),
        "recommendation_digest": recommendation["recommendation_digest"],
        "runtime_policy_fingerprint": runtime_policy_fingerprint(policy),
    }
    approval["approval_digest"] = digest(approval)
    report = {"source": "SYNTHETIC_NO_EXTERNAL_PROVENANCE"}
    monkeypatch.setattr(promotion, "build_recommendation",
                        lambda *_args, **_kwargs: recommendation)
    state = resolve_capacity_policy(policy, recommendation, report, approval, as_of=OPEN)
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["reason_codes"] == ["CAPACITY_PROVENANCE_UNVERIFIED"]
    assert state["baseline_limits"] == {"EQUITY_SPOT": 20, "SCALPING": 40}
    assert not state["production_limits_modified"] and "global_budget" not in state
    assert state["real_orders_sent"] == 0 and state["real_routes"] == "NOT_CALLED"
    # Even an explicitly overridden APPROVED mode is no substitute for the
    # missing external transport and shared-owner authority.
    ctl = RuntimeCapacityController(environ={"POROTA_DYNAMIC_CAPACITY_MODE": "APPROVED"},
                                    policy=policy, report=report,
                                    recommendation=recommendation, approval=approval)
    selected = ctl.selection("SCALPING", ["legacy"], as_of=OPEN)
    assert selected["status"] == "BASELINE_FAIL_CLOSED"
    assert selected["reason_codes"] == ["CAPACITY_PROVENANCE_UNVERIFIED"]
    assert selected["selected"] == ["legacy"] and not selected["dynamic"]
    assert selected["limit"] == 40 and selected["entry_identities"] == []
    shadow = resolve_capacity_policy(dict(policy, mode="SHADOW"), as_of=OPEN)
    assert shadow["status"] == "BASELINE_FAIL_CLOSED" and shadow["mode"] == "OFF"
    assert not shadow["production_limits_modified"] and "global_budget" not in shadow


def test_self_hashed_open_review_remains_descriptive_without_external_provenance(wire):
    values = approved(wire)
    policy, rec, report, approval, at = values
    original = deepcopy((report, rec, approval))
    state = resolve_capacity_policy(policy, rec, report, approval, as_of=at)
    assert rec["global_budget"]["endpoint_limits"] == {"current": 15, "book": 15, "intraday": 15}
    assert rec["global_budget"]["global_limit"] == 45
    assert all(e["capacity"]["safe_limit"] == 15 for e in rec["engines"].values())
    assert rec["automatic_activation"] is False and rec["production_limit_modified"] is False
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["reason_codes"] == ["CAPACITY_PROVENANCE_UNVERIFIED"]
    assert state["production_limits_modified"] is False
    assert state["real_orders_sent"] == 0 and state["real_routes"] == "NOT_CALLED"
    assert state["baseline_limits"] == {"EQUITY_SPOT": 20, "SCALPING": 40}
    assert "global_budget" not in state and state["engine_profiles"] == {}
    assert (report, rec, approval) == original
    assert not hasattr(controller(values), "validated_report")
    assert not hasattr(controller(values), "shadow_report")
    assert controller(values).state(at + timedelta(seconds=1))["fingerprint"] == controller(values).state(at)["fingerprint"]
    assert runtime_policy_fingerprint(policy) == runtime_policy_fingerprint(DEFAULT_POLICY)


@pytest.mark.parametrize("change", ["approval_missing", "approval_false", "reviewer_missing", "approval_hash",
    "configured_hash", "recommendation_hash", "evidence_hash", "fingerprint", "unmeasured_concurrency",
    "faster_cadence", "future_approval", "stale", "market_closed"])
def test_invalid_capacity_or_approval_falls_to_safe_baseline(wire, change):
    policy, rec, report, approval, at = approved(wire)
    if change == "approval_missing": approval = None
    elif change == "approval_false": approval["approved"] = False
    elif change == "reviewer_missing": approval["reviewer"] = ""
    elif change == "approval_hash": approval["approval_digest"] = "0" * 64
    elif change == "configured_hash": policy["approved_recommendation_digest"] = "0" * 64
    elif change == "recommendation_hash": rec["recommendation_digest"] = "0" * 64
    elif change == "evidence_hash": report["evidence_digest"] = "0" * 64
    elif change == "fingerprint": policy["budget"]["breaker_seconds"] += 1
    elif change == "unmeasured_concurrency": policy["max_parallel_requests"] = 2
    elif change == "faster_cadence": policy["engines"]["SCALPING"]["hot_seconds"] = 15
    elif change == "future_approval": approval["reviewed_at"] = (at + timedelta(seconds=1)).isoformat(); approval["approval_digest"] = digest({k:v for k,v in approval.items() if k != "approval_digest"})
    elif change == "stale": at += timedelta(hours=1)
    elif change == "market_closed": at += timedelta(days=1)
    state = resolve_capacity_policy(policy, rec, report, approval, as_of=at)
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["baseline_limits"] == {"EQUITY_SPOT": 20, "SCALPING": 40}
    assert state["production_limits_modified"] is False and state["real_orders_sent"] == 0
    assert state["reason_codes"]


def test_retired_observation_mode_retains_baseline_even_with_approved_evidence(wire):
    values = approved(wire)
    values[0]["mode"] = "SHADOW"
    state = controller(values).state(values[-1])
    assert state["status"] == "BASELINE_FAIL_CLOSED" and state["mode"] == "OFF" and not state["production_limits_modified"]
    assert controller(values).selection("SCALPING", [1, 2], as_of=values[-1])["selected"] == [1, 2]


def test_synthetic_planner_cannot_activate_retired_capacity_selector(wire):
    values = approved(wire)
    shadow, assets, at = shadow_selection(values)
    ctl = controller(values, shadow=shadow)
    selected = ctl.selection("SCALPING", ["legacy"], as_of=at)
    assert selected["status"] == "BASELINE_FAIL_CLOSED"
    assert selected["reason_codes"] == ["CAPACITY_PROVENANCE_UNVERIFIED"]
    assert not selected["dynamic"] and selected["limit"] == 40
    assert selected["selected"] == ["legacy"] and selected["entry_identities"] == []
    assert all(p["capacity"]["safe_limit"] == 15 for p in shadow["engines"].values())
    assert all(p["selected"] for p in shadow["engines"].values())
    assert all(not r["entry_authority"] for r in shadow["engines"]["SCALPING"]["telemetry"])
    assert shadow["engines"]["SCALPING"]["catalog_ready_count"] == len(assets)
    stale = ctl.selection("SCALPING", ["legacy"], as_of=at + timedelta(seconds=31))
    assert stale["selected"] == ["legacy"] and not stale["dynamic"]
    shadow["capacity_policy"]["configuration_fingerprint"] = "wrong"
    assert not ctl.selection("SCALPING", ["legacy"], as_of=at)["dynamic"]


def test_family_fairness_cannot_force_illiquid_series_into_deep_basket(wire):
    values = approved(wire)
    _, rec, _, _, at = values
    assets = catalog(30)
    assets[-2]["instrument_type"] = "CEDEARS"
    assets[-1]["instrument_type"] = "ETFS"
    freeze = frozen(assets)
    for row in freeze["payload"]["rows"][-2:]:
        row.update(tradeable=False, tradeability_score=0)
    freeze["digest"] = digest(freeze["payload"])
    cap = rec["engines"]["SCALPING"]["capacity"]
    previous = None
    for tick in range(16):
        cut = at + timedelta(seconds=tick)
        previous = UniverseOrchestrator(assets).plan(at=cut, session_open=OPEN, frozen=freeze,
            capacity=cap, previous=previous, observations=[obs(a, cut) for a in assets])
    assert all(r["family"] == "ACCIONES" for r in previous["telemetry"] if r["state"] in {"HOT", "WARM"})
    assert all(r["state"] == "DISCOVERY" for r in previous["telemetry"][-2:])
    assert previous["catalog_ready_count"] == 30


def test_scalping_hot_precedes_equity_hot_while_opened_remains_first():
    assets = catalog(3)
    def plan(engine, selected, opened=()):
        return {"selected": list(map(identity, selected)), "opened_priority": list(map(identity, opened)),
            "telemetry": [{"identity": identity(a), "state": "HOT", "tradeability_score": .9} for a in assets]}
    scalp, equity = EnginePolicy(), EnginePolicy(engine="EQUITY_SPOT")
    schedule = reconcile_endpoint_slots([(plan("equity", [assets[0]]), equity),
        (plan("scalp", [assets[1], assets[2]], [assets[2]]), scalp)],
        {"current": 1, "book": 2, "intraday": 2}, global_slots=2)
    assert [t["priority"] for t in schedule["tasks"]] == ["OPENED_CRITICAL", "SCALPING_HOT"]
    assert schedule["family_quota"] is False and schedule["rejected"]


def test_benchmark_workflow_emits_review_artifact_without_activation():
    root = Path(__file__).resolve().parents[1]
    script = (root / "scripts/rc6_ppi_capacity_benchmark.py").read_text()
    # The manual diagnostic workflow is retired; retain the executable CLI's
    # review-only contract and the behavioral capacity tests in this module.
    assert "--recommendation-output" in script and "--validate-report" in script
    assert "automatic_activation" in script


def test_runtime_retired_approval_never_loads_reports(monkeypatch, tmp_path):
    policy = deepcopy(DEFAULT_POLICY)
    policy["mode"] = "APPROVED"
    ctl = RuntimeCapacityController(tmp_path / "paper.sqlite", policy=policy,
        environ={"POROTA_CAPACITY_REPORT_PATH": str(tmp_path / "report.json"),
                 "POROTA_CAPACITY_RECOMMENDATION_PATH": str(tmp_path / "recommendation.json"),
                 "POROTA_CAPACITY_APPROVAL_PATH": str(tmp_path / "approval.json")})
    monkeypatch.setattr(promotion, "read_json",
                        lambda *_a, **_kw: pytest.fail("retired report opened"))
    state = ctl.state(OPEN)
    assert state["status"] == "BASELINE_FAIL_CLOSED"
    assert state["mode"] == "APPROVED"
    assert state["reason_codes"] == ["CAPACITY_PROVENANCE_UNVERIFIED"]
    assert state["production_limits_modified"] is False
    assert ctl.selection("SCALPING", [1, 2], as_of=OPEN)["selected"] == [1, 2]
    assert not list(tmp_path.iterdir())

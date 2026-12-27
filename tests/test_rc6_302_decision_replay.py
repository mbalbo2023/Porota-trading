"""Checks on the baseline, incident matrix and differential gate for #1093."""
from decimal import Decimal
import os
from pathlib import Path

import pytest
import yaml

from scripts import rc6_decision_replay as replay


BASE = "a" * 40
TXAR = "catalog/ACCIONES/TXAR/A-24HS"


def test_frozen_sample_has_two_terms_per_symbol_and_no_price_or_clock_drift(monkeypatch):
    matrix = replay.sample()
    assert len(matrix) == 186
    for label, (at, catalog) in replay.SCENARIOS.items():
        cases = [case for k, case in matrix.items() if k.startswith(label + "/")]
        assert len(cases) == 62
        assert all(case["at"] == at and case["catalog"] is catalog for case in cases)
        for family, symbols in replay.UNIVERSE.items():
            for symbol in symbols:
                assert {c["settlement"] for c in cases if (c["family"], c["symbol"]) == (family, symbol)} == {
                    "INMEDIATA", "A-24HS"}
    monkeypatch.setitem(replay.BROKER, "target_gain_pct", "0.06")
    with pytest.raises(ValueError, match="REPLAY_INPUT_CHANGED"):
        replay.sample()


@pytest.mark.parametrize("key,bought", [
    (TXAR, True), ("missing/ACCIONES/TXAR/A-24HS", False),
    ("before_review/ACCIONES/TXAR/A-24HS", False),
    ("catalog/CEDEARS/AMZN/INMEDIATA", True),
])
def test_temporal_catalog_and_locked_paper_fill(tmp_path, monkeypatch, key, bought):
    for name in tuple(os.environ):
        if name.startswith(("PAPER_", "POROTA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", replay.CARRY)
    row = replay.execute(replay.sample()[key], tmp_path)
    assert row["economics"]["passed"] is False
    assert str(row["economics"]["net_reward_risk"]).startswith("0.94132")
    if bought:
        assert row["verdict"] == "BUY_SIMULATED"
        assert row["capacity"]["admitted"] is True
        assert row["exit"]["eod_disposition"] == "REASSESS_AT_EOD"
        assert "max_hold_review" not in row["exit"]  # max hold ends after the EOD review here.
        assert Decimal(row["fill"]["quantity"]) > 0 and Decimal(row["fill"]["costs"]) > 0
    else:
        assert row["verdict"] == "SECTOR_UNMAPPED_BINDING"
        assert row["cash"] == replay.BROKER["initial_cash"] and "fill" not in row


@pytest.mark.parametrize("mutation", [
    "UPDATE observer_state SET real_orders_sent = 1",
    "UPDATE observer_state SET mode = 'INVALID'",
])
def test_cannot_waive_a_broken_order_counter_or_mode(tmp_path, monkeypatch, mutation):
    from be_paper_engine import PaperBroker

    original = PaperBroker._open

    def altered(self, *args):
        outcome = original(self, *args)
        with self.store.connect() as db:
            db.execute(mutation)
        return outcome

    monkeypatch.setattr(PaperBroker, "_open", altered)
    with pytest.raises(ValueError, match="REPLAY_REAL_ORDER_GUARD"):
        replay.execute(replay.sample()[TXAR], tmp_path)


def test_diff_is_fail_closed_for_unexplained_changed_stale_or_missing_cases(monkeypatch):
    before = {key: {"verdict": "BUY_SIMULATED", "quantity": "1"} for key in replay.sample()}
    assert replay.compare(BASE, before, before)["status"] == "PASS"
    after = {**before, TXAR: {**before[TXAR], "quantity": "2"}}
    unexpected = replay.compare(BASE, before, after)
    assert unexpected["status"] == "BLOCKED"
    assert unexpected["changes"][TXAR]["fields"] == ["quantity"]
    explanation = (replay.sha(before[TXAR]), replay.sha(after[TXAR]), "#1093 synthetic sizing change")
    monkeypatch.setitem(replay.JUSTIFICATIONS, BASE, {TXAR: explanation})
    assert replay.compare(BASE, before, after)["status"] == "PASS"
    assert replay.compare(BASE, before, before)["status"] == "BLOCKED"
    assert replay.compare("b" * 40, before, after)["status"] == "BLOCKED"
    after[TXAR]["quantity"] = "3"
    assert replay.compare(BASE, before, after)["status"] == "BLOCKED"
    del after[TXAR]
    with pytest.raises(ValueError, match="REPLAY_INCOMPLETE"):
        replay.compare(BASE, before, after)


def test_predeploy_runs_inside_exact_isolated_image_before_export():
    workflow = Path(__file__).resolve().parents[1] / ".github/workflows/porota-predeploy-v2.yml"
    steps = yaml.safe_load(workflow.read_text())["jobs"]["artifact-gate"]["steps"]
    gate, = (s for s in steps if "/app/scripts/rc6_decision_replay.py" in s.get("run", ""))
    assert gate["if"] == "steps.impact.outputs.classification == 'APPLICATION_RELEASE'"
    assert not gate.get("continue-on-error")
    assert steps.index(gate) < next(i for i, s in enumerate(steps) if "docker save" in s.get("run", ""))
    body = gate["run"]
    for part in ('git archive "$BASE_SHA"', '--network none', 'docker create "${common[@]}" --read-only',
                 'dst=/baseline,readonly', '--entrypoint python "$IMAGE_ID"', 'owned "$decisions"',
                 '--base-sha "$BASE_SHA" --candidate-sha "$CANDIDATE_SHA"', '.cases == 186',
                 '.real_orders_sent == 0', 'docker start -a "$decisions"', 'set -Eeuo pipefail'):
        assert part in body


def test_optional_cost_diagnostic_failure_does_not_change_paper_admission(tmp_path, monkeypatch):
    import rc6_published_cost_diagnostics as diagnostic

    for name in tuple(os.environ):
        if name.startswith(("PAPER_", "POROTA_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PAPER_SPOT_CARRY_POLICY", replay.CARRY)
    case = replay.sample()[TXAR]
    control = tmp_path / "control"
    fault = tmp_path / "diagnostic_fault"
    control.mkdir()
    fault.mkdir()
    expected = replay.execute(case, control)
    attempted = []

    def fail_diagnostic(*args, **kwargs):
        attempted.append(True)
        raise RuntimeError("optional diagnostic failed")

    monkeypatch.setattr(diagnostic, "published_cost_diagnostic", fail_diagnostic)
    actual = replay.execute(case, fault)
    assert attempted
    assert expected["verdict"] == actual["verdict"] == "BUY_SIMULATED"
    assert actual == expected  # economics, admission gates, exact fill and cash


def test_offline_replay_negotiates_exact_revision_token_without_changing_sample_sha():
    class Archived:
        def __init__(self, economics_mode="SHADOW"): pass

    class Current:
        def __init__(self, economics_mode="REPORT_ONLY"): pass

    class Other:
        def __init__(self, economics_mode="BINDING"): pass

    assert replay.replay_economics_mode(Archived) == "SHADOW"
    assert replay.replay_economics_mode(Current) == "REPORT_ONLY"
    with pytest.raises(ValueError, match="REPLAY_ECONOMIC_AUTHORITY"):
        replay.replay_economics_mode(Other)
    assert len(replay.sample()) == 186

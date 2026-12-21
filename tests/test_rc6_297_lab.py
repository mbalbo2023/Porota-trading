"""The retained examples cannot stand in for all retired experiments."""
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import entry_signals as lab
from rc6_shadow_runtime.worker import durable_report_view, durable_checkpoint_view
from rc6_trader_dashboard.experiments import render_experiments
from tests.test_rc6_shadow_entry_signals import (
    FREEZE, boot, insert_book, insert_decision, native_book, native_decision,
)

CONFIG = {"horizons": [300, 900]}


def tick(store, state, at):
    return lab.evaluate_runtime_entry_signals(
        store.path, as_of=at, previous=state, registry_config=CONFIG)


def dashboard(report):
    at = lab.stamp(report["as_of"])
    cut = durable_report_view({"engines": {}, "as_of": at.isoformat(),
                               "entry_signal_lab": report}, catalog_ready_count=0)
    page = SimpleNamespace(shadow={}, shadow_fresh=False, offset=0, now=at,
                           shadow_history={"state": "HISTORICAL_COHERENT_SHADOW", "report": cut})
    return cut["entry_signal_lab"], page


def test_earlier_measurements_survive_closing_burst_and_worker_restart(tmp_path):
    store, cp = boot(tmp_path, config=CONFIG)
    morning = FREEZE + timedelta(minutes=2)
    insert_decision(store, native_decision(morning, key="first"))
    _, cp = tick(store, cp, morning + timedelta(seconds=5))
    insert_book(store, native_book(morning + timedelta(seconds=307)))
    insert_book(store, native_book(morning + timedelta(seconds=907)))
    _, cp = tick(store, cp, morning + timedelta(minutes=18))
    late = FREEZE.replace(hour=19, minute=48)
    for i in range(140):
        insert_decision(store, native_decision(late, key=f"near_close_{i}"))
    _, cp = tick(store, cp, late + timedelta(seconds=5))
    end = late + timedelta(minutes=18)
    report, cp = tick(store, cp, end)
    assert len(cp["archive"]) == lab.MAX_ARCHIVED
    assert "first" in {case["decision_key"] for case in cp["archive"]}
    assert report["cohorts"] and not report["entry_authority"] and not report["provider_requests"]
    assert len(lab.canonical(cp).encode()) <= lab.MAX_CHECKPOINT_BYTES
    summary = report["session_history"]["sessions"]["2026-10-05"]
    assert summary["cases"] == 141 and summary["evaluations"] == 705
    assert summary["horizons"]["300"] == dict(measured=1, outside=0, missing=140)
    assert summary["horizons"]["900"] == dict(measured=1, outside=140, missing=0)
    persisted = durable_checkpoint_view({"entry_signals": cp})
    restored = json.loads(json.dumps(persisted))["entry_signals"]
    again, restart = tick(store, restored, end)
    assert again["session_history"] == report["session_history"]
    assert restart == cp
    view, page = dashboard(again)
    assert "near_close_" not in str(view)
    html = render_experiments(page)
    assert "141 casos finalizados" in html and "140 fuera de horario" in html
    assert "128 casos" in html and "5 min · 1 con medición" in html
    view["session_history"]["sessions"]["2026-10-05"]["horizons"]["300"]["measured"] += 1
    assert "no concilia" in render_experiments(page)


def test_existing_checkpoint_keeps_cursors_and_discloses_pre_upgrade_gap(tmp_path):
    store, cp = boot(tmp_path, config=CONFIG)
    at = FREEZE + timedelta(minutes=2)
    insert_decision(store, native_decision(at))
    _, cp = tick(store, cp, at + timedelta(minutes=18))
    cp.pop("session_history", None)
    cp["checkpoint_sha256"] = lab._fingerprint(cp)
    old_report, upgraded = tick(store, cp, at + timedelta(minutes=19))
    assert upgraded["cursors"] == cp["cursors"] and upgraded["registries"] == cp["registries"]
    assert old_report["checkpoint_invalidation"] is None
    assert old_report["session_history"]["prior_retired"] == 1
    assert not old_report["session_history"]["sessions"]
    for day in range(1, lab.MAX_HISTORY_SESSIONS + 2):
        due = at + timedelta(days=day)
        insert_decision(store, native_decision(due, key=f"day{day}"))
        report, upgraded = tick(store, upgraded, due + timedelta(minutes=18))
        assert [r["decision_key"] for r in report["experiments"]] == [f"day{day}"]
    history = report["session_history"]
    assert len(history["sessions"]) == lab.MAX_HISTORY_SESSIONS
    assert history["expired"] == 1 and history["prior_retired"] == 1
    assert min(history["sessions"]) == "2026-10-07"
    assert report["registered"] == report["retired"] == lab.MAX_HISTORY_SESSIONS + 2


def test_archive_selection_never_uses_outcome_or_input_order():
    def case(hour, i):
        return {"input": {"decision_at": FREEZE.replace(hour=hour).isoformat()},
                "decision_key": f"{hour}_{i}", "labels": []}

    rows = [case(hour, i) for hour in (14, 15, 19) for i in range(150)]
    take = lab._hourly_sample(rows, 12)
    assert all(sum(r["decision_key"].startswith(f"{h}_") for r in take) == 4 for h in (14, 15, 19))
    keys = {r["decision_key"] for r in take}
    for row in rows:
        row["labels"] = [{"status": "MEDIDO" if row["decision_key"] not in keys else "NO_VERIFICADO"}]
    assert keys == {r["decision_key"] for r in lab._hourly_sample(rows[::-1], 12)}


def test_budget_reduces_examples_without_dropping_session_counts(tmp_path, monkeypatch):
    store, cp = boot(tmp_path, config=CONFIG)
    at = FREEZE + timedelta(minutes=2)
    for i in range(9):
        insert_decision(store, native_decision(at, key=f"day_{i}"))
    monkeypatch.setattr(lab, "MAX_CHECKPOINT_BYTES", 12000)
    report, cp = tick(store, cp, at + timedelta(minutes=18))
    assert len(lab.canonical(cp).encode()) <= lab.MAX_CHECKPOINT_BYTES
    assert len(cp["archive"]) < 9 and report["cohort_scope"]["archive_truncated"]
    assert report["session_history"]["sessions"]["2026-10-05"]["cases"] == 9
    monkeypatch.setattr(lab, "MAX_CHECKPOINT_BYTES", 100)
    with pytest.raises(ValueError, match="ENTRY_CHECKPOINT_CAPACITY_EXCEEDED"):
        lab.evaluate_runtime_entry_signals(store.path, as_of=at)


def test_after_hours_book_cannot_turn_unavailable_horizon_into_a_measurement(tmp_path):
    store, cp = boot(tmp_path, config=CONFIG)
    near_close = FREEZE.replace(hour=19, minute=55)
    insert_decision(store, native_decision(near_close))
    _, cp = tick(store, cp, near_close + timedelta(seconds=5))
    insert_book(store, native_book(near_close + timedelta(seconds=303)))
    report, cp = tick(store, cp, near_close + timedelta(minutes=18))
    assert not report["cohorts"]
    assert {x["status"] for x in cp["archive"][0]["labels"]} == {"NO_VERIFICADO"}
    assert report["session_history"]["sessions"]["2026-10-05"]["horizons"]["300"]["outside"] == 1


def test_inconsistent_or_unbounded_history_rejected_without_affecting_other_projections(tmp_path):
    store, cp = boot(tmp_path, config=CONFIG)
    at = FREEZE + timedelta(minutes=2)
    insert_decision(store, native_decision(at))
    report, _ = tick(store, cp, at + timedelta(minutes=18))
    report["session_history"]["sessions"]["2026-10-05"]["payload"] = "private" * 1000
    view, page = dashboard(report)
    assert view["session_history"] is None and view["experiment_coverage"]["retained"] == 1
    assert "private" not in str(view)
    assert "no concilia" in render_experiments(page)


def test_signal_cohorts_publish_gross_and_modeled_net_with_separate_denominators():
    from rc6_trader_dashboard.datasets import _signal_lab_rows
    from rc6_trader_dashboard.views_analytics import render
    from rc6_trader_dashboard.navigation import BY_KEY

    at = FREEZE.replace(hour=22)
    inp = {"strategy_id": "SPOT_MOMENTUM_BASELINE", "identity": ["A", "ACCIONES", "A-24HS", "ARS", "BYMA"],
           "decision_at": at.isoformat(), "features": {"regime": "test"}, "strategy_version": "v1",
           "native_configuration_fingerprint": "fixture", "registry_sha256": "fixture"}

    def record(gross, modeled_net, accepted):
        label = {"status": "MEDIDO", "horizon_seconds": 300, "gross_forward_return": gross,
                 "native_market_input_sha256": "same-book", "mfe_observed": gross, "mae_observed": gross}
        if modeled_net is not None:
            label["economic_sensitivity"] = {"status": "MODELED_PAPER_SENSITIVITY", "net_return": modeled_net}
        return {"input": inp, "labels": [label], "variants": {
            "native-baseline:v1": {"decision": {"status": "EVALUATED", "score": ".5", "accepted": accepted}}}}

    records = [record(".02", ".01", True), record(".01", "-.01", True),
               record("-.01", None, False), record(".03", None, False)]
    records[0]["labels"][0]["economic_sensitivity"]["cost_basis"] = "FROZEN_VERSIONED_PAPER_COST_CONTRACT"
    records[1]["labels"][0]["economic_sensitivity"]["cost_basis"] = "LEGACY_GENERIC_FAMILY_SENSITIVITY"
    cohorts = lab._cohorts(records)
    assert len(cohorts) == 1
    row = cohorts[0]
    assert (row["observations"], row["net_economic_observations"], row["net_candidate_labels"]) == (4, 2, 2)
    assert row["distinct_native_market_inputs"] == 1
    assert row["net_cost_status"] == {"MODELED_PAPER_SENSITIVITY": 2, "NO_VERIFICADO": 2}
    assert row["hit_rate_gross"] == .75 and row["hit_rate_modeled_net"] == .5
    assert row["net_cost_basis_counts"] == {"FROZEN_VERSIONED_PAPER_COST_CONTRACT": 1, "LEGACY_GENERIC_FAMILY_SENSITIVITY": 1}

    stored, page = dashboard({"as_of": at.isoformat(), "cohorts": cohorts, "experiments": records})
    assert stored["cohorts"][0]["hit_rate_gross"] == .75
    assert stored["cohorts"][0]["hit_rate_modeled_net"] == .5
    page.filters = {}
    measures = _signal_lab_rows(page).rows[0]
    assert measures["sample_size"] == 4 and measures["net_economic_observations"] == 2
    assert float(measures["hit_rate_gross_pct"]) == 75
    assert float(measures["hit_rate_modeled_net_pct"]) == 50
    assert float(measures["candidate_hit_rate_gross_pct"]) == 100
    assert float(measures["candidate_hit_rate_modeled_net_pct"]) == 50
    assert measures["cohort_identity"] == "A · ACCIONES · A-24HS · ARS · BYMA"
    assert measures["state"] == "NO_VERIFICADO" and measures["entry_authority"] is False
    html = render(page, BY_KEY["analitica"], "senales")
    assert "75,00 %" in html and "50,00 %" in html
    assert "No comparar con el win rate de cierres PAPER" in html
    assert "Contrato PAPER congelado: 1 (candidatas: 1)" in html
    assert "Sensibilidad genérica: 1 (candidatas: 1)" in html
    from rc6_trader_dashboard.datasets import _signal_cohort_measurements
    malformed = dict(row, net_candidate_cost_basis_counts={"LEGACY_GENERIC_FAMILY_SENSITIVITY": 2})
    assert _signal_cohort_measurements(malformed)["net_cost_basis"] == "NO_VERIFICADO"
    records[0]["labels"][0]["economic_sensitivity"]["cost_basis"] = []
    assert lab._cohorts(records)[0]["net_cost_basis_counts"]["LEGACY_BASIS_NO_VERIFICADO"] == 1


@pytest.mark.parametrize("row", [
    {"observations": 0, "hit_rate_gross": 1},
    {"observations": False, "hit_rate_gross": 1},
    {"observations": 2, "hit_rate_gross": None},
    {"observations": 2, "hit_rate_gross": 101},
    {"observations": 2, "hit_rate_gross": "NaN"},
    {"observations": 2, "hit_rate_gross": True},
])
def test_invalid_or_empty_signal_rates_are_not_displayed_as_numeric(row):
    from rc6_trader_dashboard.datasets import _signal_cohort_measurements

    result = _signal_cohort_measurements(row)
    assert result["hit_rate_gross_pct"] is None
    assert result["hit_rate_gross_pct_reason"]


def test_zero_rate_is_not_missing_and_inconsistent_net_denominator_is_not_used():
    from rc6_trader_dashboard.datasets import _signal_cohort_measurements

    row = {"observations": 2, "hit_rate_gross": 0, "candidate_labels": 1,
           "net_economic_observations": 3, "hit_rate_modeled_net": 1,
           "net_candidate_labels": 1, "candidate_hit_rate_modeled_net": 1}
    result = _signal_cohort_measurements(row)
    assert result["hit_rate_gross_pct"] == "0"
    assert result["net_economic_observations"] is None
    assert result["hit_rate_modeled_net_pct"] is None
    assert result["candidate_hit_rate_modeled_net_pct"] is None
    # Existing immutable receipts do not publish this candidate denominator.
    row.update(net_economic_observations=1, hit_rate_modeled_net=0)
    del row["net_candidate_labels"]
    result = _signal_cohort_measurements(row)
    assert result["hit_rate_modeled_net_pct"] == "0"
    assert result["candidate_hit_rate_modeled_net_pct"] is None


def test_historical_cost_basis_is_unaccredited_method_not_absent_receipt():
    from rc6_trader_dashboard.datasets import _signal_cohort_measurements
    from rc6_trader_dashboard.components import Field, value_html
    row = {"observations": 3, "candidate_labels": 1, "net_economic_observations": 3,
           "net_candidate_labels": 1, "distinct_native_market_inputs": 3, "path_censored_observations": 0,
           "hit_rate_gross": 1, "candidate_hit_rate_gross": 1,
           "hit_rate_modeled_net": 0, "candidate_hit_rate_modeled_net": 0,
           "net_cost_basis_counts": {"FROZEN_VERSIONED_PAPER_COST_CONTRACT": 1, "LEGACY_BASIS_NO_VERIFICADO": 2},
           "net_candidate_cost_basis_counts": {"LEGACY_BASIS_NO_VERIFICADO": 1}}
    values = _signal_cohort_measurements(row)
    field = Field("net_cost_basis", "Bases de costo y denominadores")
    shown = value_html(values, field)
    assert shown == ("Contrato PAPER congelado: 1 (candidatas: 0); "
                     "Base de costos histórica sin método acreditado: 2 (candidatas: 1)")
    assert "SIN_RECIBO_PUBLICADO" not in shown
    assert values["net_economic_observations"] == 3 and values["net_candidate_labels"] == 1
    assert values["hit_rate_modeled_net_pct"] == "0"
    malformed = dict(row, net_cost_basis_counts=None)
    # Missing the entire cost-basis receipt is intentionally a distinct state.
    assert _signal_cohort_measurements(malformed)["net_cost_basis"] == "NO_VERIFICADO"

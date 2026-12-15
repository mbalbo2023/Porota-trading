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

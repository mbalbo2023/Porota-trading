"""Regression for the live browser's scheduler status and clock contract."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sqlite3

from rc6_trader_dashboard.datasets import artifact, selection_rows
from rc6_trader_dashboard.components import badge, value_html
from rc6_trader_dashboard.view_common import CAPACITY
from rc6_trader_dashboard.navigation import DESTINATIONS
from rc6_trader_dashboard.shell import render as render_shell
from rc6_trader_dashboard.views_home import attention
from rc6_trader_dashboard.projection import Projection, Store


NOW = datetime(2026, 10, 21, 20, 30, tzinfo=timezone.utc)


def page(recorded_at, result="success", *, payload_state="OK", **row):
    payload = {"state": payload_state, "recorded_at": recorded_at,
               "timers": [{"unit": "porota-scheduler-export-rc6.timer",
                           "enabled_state": "enabled", "active_state": "active",
                           "last_result": result, "exec_main_status": "203" if result != "success" else "0",
                           "last_trigger": "Wed 2026-10-21 20:25:49 UTC",
                           "next_elapse": "Wed 2026-10-21 20:50:08 UTC", **row}]}
    projection = SimpleNamespace(now=NOW, offset=0,
                                 bounded_file=lambda name, root=None: (payload, "AVAILABLE"))
    return artifact(projection, "scheduler")


def test_fresh_export_proves_timer_only_and_renders_systemd_utc_clocks():
    result = page((NOW - timedelta(minutes=2)).isoformat())
    assert result.state == "FRESH"
    assert result.rows[0]["state"] == "TIMER_ACTIVE"
    assert result.rows[0]["freshness"] == "FRESH"
    assert result.rows[0]["last_run"] == "2026-10-21T20:25:49+00:00"
    assert result.rows[0]["next_run"] == "2026-10-21T20:50:08+00:00"


def test_active_timer_does_not_hide_failed_service_or_stale_snapshot():
    recent = (NOW - timedelta(minutes=2)).isoformat()
    failed = page(recent, "exit-code")
    assert failed.rows[0]["state"] == "SERVICE_FAILED"
    assert failed.rows[0]["reason"] == "Service result: exit-code"
    assert "badge-blocked" in badge(failed.rows[0]["state"])
    within_cadence = page((NOW - timedelta(minutes=4)).isoformat())
    assert within_cadence.state == "FRESH"
    assert within_cadence.rows[0]["state"] == "TIMER_ACTIVE"
    # The deployed timer runs every five minutes with 15 seconds of accuracy.
    stale = page((NOW - timedelta(minutes=5, seconds=16)).isoformat(), "success")
    assert stale.state == "STALE"
    assert stale.rows[0]["state"] == "NO_VERIFICADO"
    assert stale.rows[0]["freshness"] == "STALE"
    assert page(recent, payload_state="ERROR").state == "NO_VERIFICADO"
    assert page(recent, payload_state="ERROR").rows[0]["state"] == "NO_VERIFICADO"
    assert page(None).state == "NO_VERIFICADO"
    assert page(None).rows[0]["state"] == "NO_VERIFICADO"


def test_scheduler_service_uses_explicit_interpreter_for_readable_nonexecutables():
    unit = Path("systemd/porota-scheduler-export-rc6.service").read_text()
    assert "ExecStart=/usr/bin/bash /opt/porota-trading/scripts/porota_export_scheduler_state_rc6.sh" in unit
    assert "ExecStart=/opt/porota-trading/scripts/porota_export_scheduler_state_rc6.sh" not in unit


def test_scheduler_explains_absent_run_and_identifies_own_live_publication():
    recent = (NOW - timedelta(minutes=2)).isoformat()
    no_run = page(recent, "unknown", execution_state="NO_EXECUTION_OBSERVED")
    assert no_run.rows[0]["execution_label"] == "Sin ejecución observada"
    assert no_run.rows[0]["state"] == "NO_VERIFICADO"

    published = page(recent, "unknown", execution_state="RUNNING",
                     service_sub_state="start", service_started_at="Wed 2026-10-21 20:25:49 UTC",
                     service="porota-scheduler-export-rc6.service")
    assert published.rows[0]["state"] == "Instantánea publicada"
    assert published.rows[0]["last_result"] == "unknown"


def capacity_projection(now, *, phase="OPEN", capacity_changes=None, capacity_policy=None, fresh=True,
                        iol=False, both_engines=False):
    capacity = {"status": "PAPER_OPERATIONAL_CAPACITY", "mode": "PRODUCTION_PAPER", "safe_limit": 7,
                "evidence_digest": "a" * 64, "configuration_fingerprint": "b" * 64,
                "validated_as_of": "2026-10-21T14:00:00+00:00",
                "expires_at": "2026-10-21T14:02:00+00:00",
                "slots_by_endpoint": {"current": 7}, "real_orders_sent": 0,
                "real_routes": "NOT_CALLED", "production_limit_modified": False}
    if iol:
        capacity.update(source="IOL_REST", generated_at=capacity["validated_as_of"])
    capacity.update(capacity_changes or {})
    report = {"as_of": "2026-10-21T14:00:00+00:00", "capacity_open_status": "OPEN_OBSERVATIONS_RECORDED",
              "capacity_policy": {"baseline": "OFF_BASELINE", "status": "OFF"} if capacity_policy is None else capacity_policy,
              "engines": {"SCALPING": {"phase": phase, "capacity": capacity, "discovery": {}}}}
    if both_engines:
        report["engines"]["EQUITY_SPOT"] = dict(report["engines"]["SCALPING"])
    return SimpleNamespace(now=now, offset=0, market_provider="IOL_REST" if iol else "PPI",
                           paper_selection={"report": report if fresh else {},
                                            "state": "PAPER_OPERATIONAL_SELECTION" if fresh else "NO_VERIFICADO",
                                            "reason": None},
                           # A legacy SHADOW report can't substitute for missing PAPER evidence.
                           shadow_fresh=True, shadow={"report": report, "state": "COMMITTED_COHERENT_SHADOW"})


def capacity_page(now, **kwargs):
    return selection_rows(capacity_projection(now, **kwargs), "capacity")


def test_open_capacity_uses_validated_engine_recommendation_not_worker_status():
    result = capacity_page(datetime(2026, 10, 21, 14, 0, 30, tzinfo=timezone.utc))
    row = result.rows[0]
    assert row["state"] == "PAPER_OPERATIONAL_CAPACITY"
    assert row["safe_capacity"] == 7
    assert row["endpoint_budgets"] == {"current": 7}
    assert "política de admisión es independiente" in row["reason"]
    assert row["baseline"] == "OFF_BASELINE"  # recommendation != admission approval
    assert row["baseline_mode"] == "OFF_BASELINE" and row["baseline_limit"] is None
    columns = {field.key: field for field in CAPACITY}
    assert "baseline" not in columns
    assert columns["baseline_mode"].kind == "text" and columns["baseline_limit"].kind == "count"
    assert value_html(row, columns["baseline_mode"]) == "OFF_BASELINE"
    assert "OFF_BASELINE" not in value_html(row, columns["baseline_limit"])


def test_capacity_baseline_uses_only_the_selected_engines_typed_limit():
    at = datetime(2026, 10, 21, 14, 0, 30, tzinfo=timezone.utc)
    mode = {"mode": "SHADOW", "status": "SHADOW_BASELINE"}
    for value, expected in ((0, 0), (40, 40), (True, None), ("40", None), (-1, None)):
        row = capacity_page(at, capacity_policy={**mode, "baseline_limits": {"SCALPING": value}}).rows[0]
        assert row["baseline_limit"] == row["baseline"] == expected
        assert row["baseline_mode"] == "SHADOW"
        if expected is not None:
            limit_field = next(field for field in CAPACITY if field.key == "baseline_limit")
            assert value_html(row, limit_field) == str(expected)
    row = capacity_page(at, capacity_policy={"baseline_limits": {"EQUITY_SPOT": 20}}).rows[0]
    assert row["baseline_limit"] is None and row["baseline_mode"] is None and row["baseline"] is None
    row = capacity_page(at, capacity_policy={"baseline": "OFF_BASELINE", "baseline_limits": {"SCALPING": 40}}).rows[0]
    assert row["baseline_mode"] == "OFF_BASELINE" and row["baseline_limit"] == row["baseline"] == 40


def test_capacity_remains_unverified_outside_open_or_without_current_evidence():
    open_at = datetime(2026, 10, 21, 14, 0, 30, tzinfo=timezone.utc)
    cases = (
        capacity_page(datetime(2026, 10, 21, 21, 0, tzinfo=timezone.utc)),
        capacity_page(open_at, phase="CLOSED"),
        capacity_page(open_at, capacity_changes={"expires_at": "2026-10-21T14:00:00+00:00"}),
        capacity_page(open_at, capacity_changes={"evidence_digest": "bad"}),
        capacity_page(open_at, capacity_changes={"validated_as_of": "2026-10-21T13:00:00+00:00"}),
        capacity_page(open_at, capacity_changes={"safe_limit": 0}),
        capacity_page(open_at, capacity_changes={"real_orders_sent": 1}),
    )
    for result in cases:
        row = result.rows[0]
        assert row["state"] == "NO_VERIFICADO"
        assert row["safe_capacity"] is None and row["endpoint_budgets"] is None
        assert "safe_limit" not in row["capacity"]
        assert "slots_by_endpoint" not in row["capacity"]
    assert capacity_page(open_at, fresh=False).rows == []


def test_header_uses_verified_paper_capacity_not_shadow_or_baseline_status():
    destination = next(item for item in DESTINATIONS if item.key == "en-vivo")
    at = datetime(2026, 10, 21, 14, 0, 30, tzinfo=timezone.utc)
    p = capacity_projection(at, iol=True, both_engines=True)
    p.runtime = {"mode": "PRODUCTION_PAPER", "session_state": "MARKET_OPEN",
                 "real_orders_sent": 0, "heartbeat_freshness": "FRESH", "market_freshness": "FRESH"}
    p.filters = {}
    p.store = SimpleNamespace(one=lambda *_: {})
    p.iol_authentication = {"state": "VERDE"}
    p.release_evidence = ({}, "El fixture no publicó un marcador de Deploy.")
    tab = destination.tabs[0][0]
    fresh = render_shell(destination, tab, p, "")
    assert "Selector / capacidad" in fresh
    assert "data-status='PAPER_OPERATIONAL_CAPACITY'" in fresh
    valid = p.paper_selection
    p.paper_selection = {"state": "NO_VERIFICADO"}
    stale = render_shell(destination, tab, p, "")
    assert "Falta una selección operativa PAPER vigente." in stale
    assert "data-status='PAPER_OPERATIONAL_CAPACITY'" not in stale
    # A current selector's expired measurement cannot be rescued by a base policy.
    p.paper_selection = valid
    valid["report"]["engines"]["SCALPING"]["capacity"]["expires_at"] = at.isoformat()
    blocked = render_shell(destination, tab, p, "")
    assert "Venció el plazo de la recomendación OPEN." in blocked
    assert "data-status='PAPER_OPERATIONAL_CAPACITY'" not in blocked
    p.market_provider = "PPI"
    p.runtime["ppi_auth"] = "OK"
    unrelated = render_shell(destination, tab, p, "")
    assert "No existe selección operativa PAPER acreditada para este perfil." in unrelated


def test_home_attention_highlights_blocking_ars_daily_risk():
    requested_offsets = []
    def risk(*, offset=None):
        requested_offsets.append(offset)
        return SimpleNamespace(rows=[
            {"currency": "ARS", "state": "BASELINE_UNAVAILABLE", "freshness": "FRESH"},
            {"currency": "USD", "state": "READY", "freshness": "FRESH"}])
    p = SimpleNamespace(now=NOW, shadow_fresh=True,
                        store=SimpleNamespace(query=lambda *_args: [{"state": "VERDE", "checked_at": NOW.isoformat()}]),
                        runtime={"ppi_auth": "OK", "heartbeat_freshness": "FRESH"},
                        offset=10, risk=risk)
    html, count = attention(p, SimpleNamespace(rows=[]))
    assert requested_offsets == [0]
    assert count == 1
    assert "Riesgo diario ARS: BASELINE_UNAVAILABLE" in html
    assert "Riesgo diario USD" not in html


def test_home_risk_override_reads_ars_even_with_user_offset(tmp_path):
    path = tmp_path / "paper.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE paper_daily_risk(day TEXT,currency TEXT,state TEXT,evaluated_at TEXT)")
        day = NOW.date().isoformat()
        db.executemany("INSERT INTO paper_daily_risk VALUES(?,?,?,?)", [
            (day, "ARS", "BASELINE_UNAVAILABLE", NOW.isoformat()),
            (day, "USD", "READY", NOW.isoformat())])
    with Store(path, now=NOW) as store:
        p = Projection(store, filters={"offset": "1"})
        assert [r["currency"] for r in p.risk().rows] == ["USD"]
        assert [r["currency"] for r in p.risk(offset=0).rows] == ["ARS", "USD"]

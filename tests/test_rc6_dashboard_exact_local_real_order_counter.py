"""Read-only projection and HTTP tests; no production filesystem/network."""
import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import bg_paper_dashboard as bg
import ep_dashboard_truth_layer_rc6 as truth
import er_dashboard_truth_projection_rc6 as projection
from scripts import rc6_dashboard_http_consistency_check as audit

NOW = datetime(2026, 12, 31, 18, tzinfo=timezone.utc)


def fixtures(value, *, missing=False):
    def table(name):
        return name in {"observer_state", "intraday_scalping_worker_state"}
    def rows(sql, params=()):
        if "FROM observer_state" in sql:
            return [] if missing else [{"mode": "PRODUCTION_PAPER", "process_state": "RUNNING",
                    "session_state": "CLOSED", "real_orders_sent": value}]
        if "FROM intraday_scalping_worker_state" in sql:
            return [] if missing else [{"real_orders_sent": value}]
        raise AssertionError(sql)
    return rows, table


def local_result(value, missing=False):
    rows, table = fixtures(value, missing=missing)
    kwargs = {"quote_payload": {}, "family_payload": {}, "now": NOW}
    return projection.build(rows, table, **kwargs)


@pytest.mark.parametrize("value", (None, "0", False, 0.0, -1, "invalid", 0, 3))
def test_projection_never_coerces_missing_invalid_or_nonzero_orders(value):
    data = local_result(value)
    expected = value if type(value) is int and value >= 0 else None
    for actual in (data["runtime"]["real_orders_sent"], data["scalping"]["real_orders_sent"],
                   data["scalping"]["worker_real_orders_sent"]):
        assert actual == expected
        assert actual is None or type(actual) is int


def test_missing_observer_and_worker_never_publish_synthetic_zero():
    data = local_result(None, missing=True)
    assert data["runtime"]["real_orders_sent"] is None
    assert data["scalping"]["real_orders_sent"] is None
    assert data["scalping"]["worker_real_orders_sent"] is None


def test_legacy_snapshot_fallback_is_unverified_not_zero(monkeypatch):
    monkeypatch.setattr(bg, "_rows", lambda *args, **kwargs: [])
    monkeypatch.setattr(bg, "_table", lambda *args: False)
    monkeypatch.setattr(bg, "_effective_mode", lambda: "PRODUCTION_PAPER")
    monkeypatch.setattr(bg, "_spot_snapshot", lambda: {"open": [], "closed": [], "realized": None, "state": "UNKNOWN"})
    monkeypatch.setattr(bg, "_caucion_snapshot", lambda: {"positions": [], "state": "UNKNOWN"})
    assert bg._observer_state_snapshot()["real_orders_sent"] is None
    assert bg.snapshot(include_quotes=False)["state"]["real_orders_sent"] is None


@pytest.mark.parametrize("value", (None, "0", False, 0.0, -1, 0, 2))
def test_truth_api_and_banner_show_local_counter_or_unverified(monkeypatch, value):
    current = local_result(value)
    monkeypatch.setattr(truth.projection, "build", lambda *a, **k: current)
    monkeypatch.setattr(bg, "_table", lambda *a: False)
    # Build the real route in a standalone app, restoring the compatibility
    # hooks afterwards; auth is isolated only for this data-path regression.
    monkeypatch.setattr(truth, "_installed", False)
    for name in ("_original_mode_banner", "_original_exit_panel", "_original_economic_panel", "_original_card"):
        monkeypatch.setattr(truth, name, getattr(truth, name))
    for name in ("mode_banner", "_exit_supervision_panel", "_economic_report_panel", "_card"):
        monkeypatch.setattr(bg, name, getattr(bg, name))
    monkeypatch.setattr(bg, "_authorize", lambda *a: None)
    app = FastAPI()
    truth.install(app, lambda *a: True)
    response = TestClient(app).get("/api/dashboard/truth")
    assert response.status_code == 200
    payload = response.json()
    expected = value if type(value) is int and value >= 0 else None
    assert payload["real_orders_sent"] == expected
    assert payload["invariants"]["real_orders_zero"] is (expected == 0)
    banner = truth._truth_banner()
    if expected is None:
        assert "NO_VERIFICADO" in banner and "órdenes reales observadas <b>0</b>" not in banner
    else:
        assert str(expected) in banner and "SQLite" in banner and "NO_VERIFICADO" in banner


@pytest.mark.parametrize("value", (None, "0", False, 0.0, -1, "bad", 2, 0))
def test_http_audit_strictly_requires_local_integer_zero(monkeypatch, capsys, value):
    def fake(path):
        if path == "/api/dashboard/truth":
            return 200, json.dumps({"real_orders_sent": value})
        return 200, "fixture"
    monkeypatch.setattr(audit, "fetch", fake)
    monkeypatch.setattr(audit, "page_errors", lambda *a: [])
    code = audit.main()
    output = capsys.readouterr().out
    if type(value) is int and value == 0:
        assert code == 0 and "RESULT=GREEN" in output
        assert "RUNTIME_ATTESTATION=NO_VERIFICADO" in output
    else:
        assert code != 0 and "RESULT=RED" in output

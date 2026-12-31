"""Provider authority is a release policy, not editable dashboard settings."""
import asyncio
from pathlib import Path

import pytest


def test_template_and_config_metadata_keep_provider_authority_out_of_editor():
    from v_config_metadata import CONFIG_METADATA

    root = Path(__file__).resolve().parents[1]
    lines = (root / ".env.example").read_text().splitlines()
    config = dict(line.split("=", 1) for line in lines
                  if line and not line.startswith("#") and "=" in line)
    assert not any(key.startswith(("PPI_", "POROTA_PPI_", "PAPER_PPI_")) for key in config)
    assert config["POROTA_RC6_MARKET_PROVIDER"] == "IOL_REST"
    assert config["POROTA_MODE"] == config["DASHBOARD_OPERATION_MODE"] == "PRODUCTION_PAPER"
    assert config["EXECUTION_MODE"] == "SIMULATION"
    assert config["REAL_ORDER_CAPABILITY"] == "BLOCKED"
    assert config["ALLOW_REAL_ORDERS"] == "false"
    assert config["IOL_ENABLED"] == "true"
    assert config["IOL_USERNAME"] == config["IOL_PASSWORD"] == ""
    keys = {key for key, *_ in CONFIG_METADATA}
    assert not any(key.startswith(("PPI_", "POROTA_PPI_", "PAPER_PPI_")) for key in keys)
    assert {"ENVIRONMENT", "ORDER_EXECUTION_MODE", "PRODUCTION_AUTO_EXECUTE_CONFIRMED",
            "IOL_ENABLED", "IOL_USERNAME", "IOL_PASSWORD", "POROTA_RC6_MARKET_PROVIDER",
            "REAL_ORDER_CAPABILITY", "ALLOW_REAL_ORDERS", "EXECUTION_MODE"}.isdisjoint(keys)
    assert "SERVER_TIMEZONE" in keys


def test_paper_editor_and_restart_fail_closed_before_accessing_config(monkeypatch):
    import o_dashboard as dashboard
    from fastapi import HTTPException

    monkeypatch.setenv("DASHBOARD_OPERATION_MODE", "PRODUCTION_PAPER")
    monkeypatch.setattr(dashboard, "_check_auth", lambda *_: None)
    monkeypatch.setattr(dashboard, "_verify_csrf_token", lambda *_: True)

    def no_access(*args, **kwargs):
        raise AssertionError("read/write/restart state must not be accessed")
    monkeypatch.setattr(dashboard, "_read_env_raw", no_access)
    monkeypatch.setattr(dashboard.env_guard, "get_recent_saved_change", no_access)

    html = dashboard.config_editor()
    assert "IOL REST" in html and "SIMULATION" in html and "sólo lectura" in html
    assert "Guardar cambios" not in html and "/restart-request" not in html

    class Request:
        async def form(self):
            return {"csrf_token": "fixture", "PPI_API_KEY": "no", "request_id": "old"}
    for endpoint in (dashboard.config_save, dashboard.restart_request):
        with pytest.raises(HTTPException) as blocked:
            asyncio.run(endpoint(Request()))
        assert blocked.value.status_code == 403

    monkeypatch.delenv("DASHBOARD_OPERATION_MODE")
    monkeypatch.delenv("POROTA_RC6_MARKET_PROVIDER", raising=False)
    assert dashboard._is_frozen_provider_setting("POROTA_PPI_DIRECT_REST_RECOVERY")
    assert dashboard._is_frozen_provider_setting("EXECUTION_MODE")
    assert not dashboard._is_frozen_provider_setting("SERVER_TIMEZONE")
    with pytest.raises(HTTPException) as blocked:
        asyncio.run(dashboard.config_save(Request()))
    assert blocked.value.status_code == 403

@pytest.mark.parametrize("dashboard_mode,provider", [
    (None, None),
    ("", ""),
    ("PRODUCTION", "PPI"),
    ("UNRECOGNIZED", "UNRECOGNIZED"),
    ("PRODUCTION_PAPER", None),
    (None, "IOL_REST"),
])
def test_legacy_configuration_never_reactivates_under_profile_drift(
    monkeypatch, dashboard_mode, provider,
):
    import o_dashboard as dashboard
    from fastapi import HTTPException

    for key, value in (("DASHBOARD_OPERATION_MODE", dashboard_mode),
                       ("POROTA_RC6_MARKET_PROVIDER", provider)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(dashboard, "_check_auth", lambda *_: None)
    monkeypatch.setattr(dashboard, "_verify_csrf_token", lambda *_: True)

    def no_access(*args, **kwargs):
        raise AssertionError("legacy configuration or restart state must not be accessed")

    monkeypatch.setattr(dashboard, "_read_env_raw", no_access)
    monkeypatch.setattr(dashboard, "_csrf_token", no_access)
    monkeypatch.setattr(dashboard.env_guard, "get_recent_saved_change", no_access)

    assert "sólo lectura" in dashboard.config_editor()
    class Request:
        async def form(self):
            # A benign editable key, NOT a frozen provider key; otherwise a
            # separate guard would conceal the legacy fallback.
            return {"csrf_token": "fixture", "SERVER_TIMEZONE": "UTC",
                    "request_id": "old"}
    for endpoint in (dashboard.config_save, dashboard.restart_request):
        with pytest.raises(HTTPException) as blocked:
            asyncio.run(endpoint(Request()))
        assert blocked.value.status_code == 403

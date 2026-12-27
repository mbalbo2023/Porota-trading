"""Invariantes críticas incorporadas por HF5 y preservadas por releases posteriores."""
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _dashboard_probe(code, **fixture_env):
    """Import-time settings must never leak into the governing pytest process."""
    name = "bg_paper_dashboard"
    parent = sys.modules.get(name)
    fields = ("DB_PATH", "CONFIGURED_MODE", "MODE", "REFRESH_SECONDS", "_installed")
    before = tuple(getattr(parent, key, None) for key in fields)
    result = subprocess.run(
        [sys.executable, "-B", "-c", code], cwd=ROOT,
        env=dict(os.environ, PYTHONOPTIMIZE="0", **fixture_env),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        check=False, timeout=30,
    )
    assert result.returncode == 0, "HF5_DASHBOARD_ISOLATED_CHECK_FAILED"
    # The two genuine fixture paths/settings must not persist in the parent,
    # even if another test already imported the dashboard before this probe.
    assert sys.modules.get(name) is parent
    assert tuple(getattr(parent, key, None) for key in fields) == before


def test_dashboard_resuelve_modo_desde_manifiesto(tmp_path):
    data=tmp_path/"data"; db=data/"paper_v17"/"observer_v17.db"
    db.parent.mkdir(parents=True)
    (data/"operation_mode.json").write_text(json.dumps({"mode":"PRODUCTION_PAPER"}),encoding="utf-8")
    _dashboard_probe('''
import os
import be_paper_engine
be_paper_engine.PaperStore(os.environ["PAPER_V17_DB_PATH"])
import bg_paper_dashboard as dashboard
assert dashboard._effective_mode()=="PRODUCTION_PAPER"
assert "MODO SIMULACIÓN PRODUCTIVA" in dashboard.mode_banner()
assert "Configuración del contenedor=DETENIDO" in dashboard.mode_banner()
''', PAPER_V17_DB_PATH=str(db), DASHBOARD_OPERATION_MODE="DETENIDO")


def test_refresh_es_parcial_y_no_meta_refresh(tmp_path):
    _dashboard_probe('''
import bg_paper_dashboard as dashboard
page=dashboard._document("Prueba","<h1>Prueba</h1>")
assert "http-equiv='refresh'" not in page
assert "window.setInterval" in page
assert "details.paper-trade[open]" in page
''', PAPER_V17_DB_PATH=str(tmp_path/"paper.db"), DASHBOARD_OPERATION_MODE="PRODUCTION_PAPER",
         DASHBOARD_REFRESH_SECONDS="30")


def test_configuracion_rc6_bloquea_real_y_activa_scalping_solo_paper():
    import porota_mode_manager as mode
    settings=mode.paper_settings({})
    assert settings["PAPER_SCALPING_MODE"]=="ACTIVE_PAPER"
    assert settings["PAPER_CAUCION_SWEEP_MODE"]=="ACTIVE_PAPER"
    assert settings["PAPER_SCALPING_RISK_PER_TRADE"]=="0.001"
    assert settings["PAPER_SCALPING_MAX_OPEN_POSITIONS"]=="1"
    assert not any(key.startswith(("PPI_", "POROTA_PPI_", "PAPER_PPI_")) for key in settings)
    assert settings["PAPER_NEWS_INGEST_ENABLED"]=="false"
    for currency in ("USD","USD_MEP","USD_CCL"):
        assert settings[f"PAPER_INITIAL_CAPITAL_{currency}"]=="1000"


def test_guard_clasifica_json_vacio():
    from json import JSONDecodeError
    from bd_ppi_readonly_guard import classify_read_error
    error=JSONDecodeError("Expecting value","",0)
    assert classify_read_error(error)=="PPI_EMPTY_OR_NON_JSON_AFTER_RETRY"


def test_release_identity_and_safety_invariants():
    """HF5's old version string is history; test the invariant, not a stale tag."""
    import _version as version
    assert version.VERSION.startswith("17.0.0-")
    assert version.IMAGE == f"porota-trading-bot:{version.VERSION}"
    assert version.MODE == "PRODUCTION_PAPER"
    assert version.EXECUTION == "SIMULATED"
    assert version.REAL_ORDER_CAPABILITY == "BLOCKED"


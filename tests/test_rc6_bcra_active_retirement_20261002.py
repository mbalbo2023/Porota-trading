from pathlib import Path
import inspect
import as_greeks_engine as greeks
import bi_operational_services as ops
from importlib.util import find_spec

def test_active_financial_refresh_has_no_bcra_network_loop():
    source=inspect.getsource(ops.refresh_financial)
    assert "OFFICIAL_BCRA" not in source
    assert "BCRA_VARIABLES" not in source
    assert ops.BCRA_VARIABLES == {}
    assert "INDEC/datos.gob.ar" in source

def test_bcra_shadow_is_absent_and_greeks_do_not_read_macro_cache():
    assert find_spec("rc6_macro_risk_shadow") is None
    assert greeks._tasa_desde_macro() is None

def test_paper_engine_has_no_retired_macro_dependency():
    source=Path("be_paper_engine.py").read_text(encoding="utf-8")
    assert "rc6_macro_risk_shadow" not in source
    assert "macro_risk_shadow" not in source

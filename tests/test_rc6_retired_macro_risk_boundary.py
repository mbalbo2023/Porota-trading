from importlib.util import find_spec

def test_bcra_macro_shadow_module_is_absent(tmp_path):
    assert find_spec("rc6_macro_risk_shadow") is None
    assert not (tmp_path/"missing.db").exists()

def test_trading_dashboard_does_not_expose_retired_bcra_shadow_as_active_surface():
    source = open("bg_paper_dashboard.py", encoding="utf-8").read()

    assert "Riesgo macro BCRA — SHADOW" not in source
    assert "import rc6_macro_risk_shadow" not in source

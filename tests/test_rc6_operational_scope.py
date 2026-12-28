import da_dashboard_ux_hf6 as ux


def test_trading_navigation_exposes_ten_paper_families_without_claiming_readiness():
    labels = [item.label for item in ux.TRADING_NAV]
    assert labels == [
        "Resumen y motor", "Estrategias", "Acciones y CEDEAR", "Bonos",
        "ON", "Cauciones", "Letras", "ETF", "Índices", "Futuros", "Opciones",
    ]
    assert ux.families_for_group("acciones-cedears") == ("ACCIONES", "CEDEARS")
    assert ux.families_for_group("bonos") == ("BONOS",)
    assert ux.families_for_group("futuros") == ("FUTUROS",)
    assert ux.OPERATIONAL_FAMILIES == frozenset((
        "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS",
        "OBLIGACIONES", "OPCIONES", "FUTUROS", "CAUCIONES", "FCI",
    ))
    assert "ETFS" in ux.families_for_group("etf")
    assert "OBLIGACIONES" in ux.families_for_group("on")


def test_bond_historical_scope_never_implies_operational_readiness(tmp_path):
    import sqlite3
    from cu_history_store_v2_hf6 import coverage, init_schema
    from tests.test_rc6_history_convergence import Store
    store = Store(tmp_path / "history.sqlite")
    init_schema(store)
    with store.connect() as conn:
        row = coverage(conn, symbol="AL30", instrument_type="BONOS", market="BYMA",
                       currency="ARS", settlement="CI", as_of="2026-09-16T13:00:00+00:00")
    assert row["identity"] == ["AL30", "BONOS", "BYMA", "ARS", "CI"]
    assert row["rows"] == 0 and row["readiness_implication"] == "NONE"

"""A trader must distinguish measured scanner eligibility from physical inventory."""
from rc6_trader_dashboard.views_trading import PAPER_FAMILY, PAPER_FAMILY_DETAIL
from rc6_trader_dashboard.views_universe import FAMILY_COVERAGE


def test_trading_and_universe_label_same_eligible_denominator():
    trading = {field.key: field.label for field in (*PAPER_FAMILY, *PAPER_FAMILY_DETAIL)}
    universe = {field.key: field.label for field in FAMILY_COVERAGE}
    assert trading["eligible"] == universe["eligible"] == "Variantes elegibles IOL"
    assert trading["eligible"] != trading["catalog_variants"] == "Variantes en catálogo"
    assert trading["eligible"] != trading["selected"] == "Seleccionadas en el ciclo"

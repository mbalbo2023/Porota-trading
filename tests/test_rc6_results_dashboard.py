"""Exercise the last complete cut through a Saturday and through all drill-downs."""
from datetime import timedelta

import pytest
from rc6_trader_dashboard.projection import Store, Projection
from rc6_trader_dashboard import views_analytics
import rc6_counterfactual_close as close
import rc6_counterfactual_results as results
from test_rc6_counterfactual_close import NOW, FIRST, source, add
from test_rc6_counterfactual_results import legacy
from test_rc6_signal_comparison_278 import paired_ledger


def test_visible_summary_is_from_verified_snapshot_and_fills(source, monkeypatch):
    path,db=source
    paired_ledger(db,scalp=False)
    add(db,"hold",at=FIRST+timedelta(hours=1),change=legacy)
    db.commit()
    close.materialize(at=NOW)
    monkeypatch.setattr(results,"_signal",lambda *a:pytest.fail("a GET cannot reprice"))
    with Store(path, now=NOW+timedelta(days=3)) as store:
        def page(**filters):
            return views_analytics.render(Projection(store,filters),None,"contrafactuales")
        html=page()
        assert "data-comparable='2'" in html and "2026-12-02" in html
        assert html.count("data-comparison-profile=") == 3
        assert "PAPER-123" in html and "-12,0000 ARS" in html
        assert "Reconstrucción posterior" in html and "Captura nativa" in html
        assert "0,0000 ARS" in html and "omitiría" in html
        assert "Ver resultados de los perfiles" in page(channel="momento")
        assert "data-comparable='0'" in page(engine="SCALPING")
        assert "PAPER-123" not in page(currency="USD_CCL")
        assert "data-comparable='2'" not in page(rueda="2026-12-03")
        assert "data-comparable='2'" not in page(channel="profiles")


def test_results_pager_is_a_reader_not_an_evaluator(source):
    path,db=source
    for i in range(12):
        add(db,"historical-"+str(i),at=FIRST+timedelta(minutes=i),change=legacy)
    db.commit()
    close.materialize(at=NOW)
    with Store(path,now=NOW) as store:
        for offset,label in (("0","Mostrar 10 más"),("10","Mostrar menos")):
            p=Projection(store,dict(channel="resultados",offset=offset,engine="SPOT"))
            html=views_analytics.render(p,None,"contrafactuales")
            assert "data-comparable='12'" in html and label in html
            assert "rueda=2026-12-02" in html and "engine=SPOT" in html
            assert "sin cierre comparable" not in html
            assert "Sin cierres conciliados" in html

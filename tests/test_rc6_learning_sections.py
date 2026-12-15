from datetime import datetime
from types import SimpleNamespace

from bs4 import BeautifulSoup

from rc6_shadow_runtime.worker import experiment_coverage
from rc6_trader_dashboard import views_analytics
from rc6_trader_dashboard.experiments import render_experiments
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store


def test_archived_trials_without_labels_are_visible_but_not_measured():
    at = "2026-12-14T23:00:00+00:00"
    raw = dict(input={"strategy_id": "SPOT", "identity": ["HIDDEN", "CEDEARS"]},
               variants={"x":{"decision":{"status":"EVALUATED", "score":0}}},
               labels=[dict(horizon_seconds=300,status="NO_VERIFICADO", reason="horizon_or_book_unavailable")])
    stats = experiment_coverage({"experiments": [raw, raw]})
    assert "HIDDEN" not in str(stats)
    entry = dict(as_of=at, registered=20, native_decisions_observed=30, cohort_total=0, cohorts=[],
                 experiment_coverage=stats)
    cut = {"state":"HISTORICAL_COHERENT_SHADOW", "report":{"as_of":at, "entry_signal_lab":entry}}
    p = SimpleNamespace(shadow={}, shadow_fresh=False, shadow_history=cut, now=datetime.fromisoformat(at), offset=0)
    html = render_experiments(p)
    assert "2 casos" in html and "CEDEARS" in html and "2 de 2" in html
    assert "5 min · 0 con medición · 2 sin horizonte" in html
    assert "20 casos registrados" in html and "no acredita rentabilidad" in html
    stats["retained"] = 18
    assert "no concilia" in render_experiments(p)
    cut["state"] = "NO_VERIFICADO"
    assert "2 casos" not in render_experiments(p)
    assert experiment_coverage({"experiments": [{"invalid":True}]}) is None


def test_learning_has_one_active_route_and_one_link_per_destination(tmp_path):
    from sqlite3 import connect
    path = tmp_path / "case.db"
    connect(path).close()
    with Store(path, now=datetime.fromisoformat("2026-12-14T23:00:00+00:00")) as store:
        for channel in ("profiles", "momento", "gates", "exits", "resultados", "comparaciones"):
            p = Projection(store, dict(channel=channel, rueda="2026-12-14", family="CEDEARS"))
            html = views_analytics.render(p, BY_KEY["analitica"], "contrafactuales")
            soup = BeautifulSoup(html, "html.parser")
            nav, = soup.select("nav[aria-label=Aprendizaje]")
            urls = [a["href"] for a in nav.find_all("a")]
            assert len(urls)==len(set(urls))==7 and len(nav.select("[aria-current=page]"))==1
            assert len([url for url in urls if "rueda=2026-12-14" in url and "family=CEDEARS" in url])==2
            assert "Clases contrafácticas" not in html
            if channel != "resultados":
                assert not soup.select("#profile-outcomes")

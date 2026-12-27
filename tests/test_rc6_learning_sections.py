from datetime import datetime
from types import SimpleNamespace

from bs4 import BeautifulSoup

from rc6_trader_dashboard import views_analytics
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store




def test_learning_has_one_active_route_and_one_link_per_destination(tmp_path):
    from sqlite3 import connect
    path = tmp_path / "case.db"
    connect(path).close()
    with Store(path, now=datetime.fromisoformat("2026-12-14T23:00:00+00:00")) as store:
        for channel in ("profiles", "gates", "exits", "resultados", "comparaciones"):
            p = Projection(store, dict(channel=channel, rueda="2026-12-14", family="CEDEARS"))
            html = views_analytics.render(p, BY_KEY["analitica"], "contrafactuales")
            soup = BeautifulSoup(html, "html.parser")
            nav, = soup.select("nav[aria-label=Aprendizaje]")
            urls = [a["href"] for a in nav.find_all("a")]
            assert len(urls)==len(set(urls))==5 and len(nav.select("[aria-current=page]"))==1
            assert len([url for url in urls if "rueda=2026-12-14" in url and "family=CEDEARS" in url])==2
            assert all("channel=receipts" not in url and "channel=receipt-history" not in url for url in urls)
            assert [a.get_text(strip=True) for a in nav.find_all("a")] == [
                "Contrafácticos", "Decisiones del cierre", "Controles de entrada",
                "Alternativas de salida", "Rendimiento real"]
            assert "Clases contrafácticas" not in html
            if channel != "resultados":
                assert not soup.select("#profile-outcomes")

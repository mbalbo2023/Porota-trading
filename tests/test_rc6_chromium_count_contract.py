"""Source CI guard for the synthetic Chromium daily-volume oracle (#1722)."""
from functools import partial
import sqlite3

from lxml.html import fromstring

from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.routes import build_page
from tests.ci_trader_terminal_browser import DAILY_VOLUME_EXPECTED_CELLS, daily_volume_fixture
from tests.test_ws_dash_trader_terminal_08 import NOW


def test_daily_volume_browser_oracle_matches_independent_sql_and_rendered_counts(tmp_path, monkeypatch):
    """Same fixture/cut and exact assertions as Chromium, without browser cost."""
    path = tmp_path / "paper.db"
    assert daily_volume_fixture(path, NOW) == {
        "paper_positions": 174, "paper_fills": 398, "paper_decisions": 40318, "trade_gate_evaluations": 40318}
    with sqlite3.connect(path) as db:
        closed = db.execute("""SELECT COUNT(*), COUNT(DISTINCT paper_id),
            SUM(CAST(net_pnl AS NUMERIC)),
            SUM(CAST(entry_cost AS NUMERIC) + CAST(exit_cost AS NUMERIC))
            FROM paper_positions WHERE status='CLOSED'""").fetchone()
    assert closed == (174, 174, 348, 696)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setattr("rc6_trader_dashboard.routes.Store", partial(Store, now=NOW))
    html, _ = build_page("/analitica/cierre-diario", {}, path)
    document = fromstring(html)
    rows = document.xpath("//table[@id='main-table']//tr[@data-row]")
    assert len(rows) == 1
    for label, expected in DAILY_VOLUME_EXPECTED_CELLS:
        cells = rows[0].xpath(".//td[@data-label=$label]", label=label)
        assert len(cells) == 1
        assert cells[0].text_content().strip() == expected, label
    assert dict(DAILY_VOLUME_EXPECTED_CELLS)["Muestra (trades)"] == str(closed[1])
    assert "174/174 cierres con causa registrada" in rows[0].text_content()

"""Regression of the read-only portfolio, net ledger and eligibility bounds."""
from datetime import datetime, timezone
from decimal import Decimal
from functools import partial
import sqlite3
from unittest.mock import patch

import pytest

from rc6_portfolio import REVIEW, review_horizon, attribution
from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.routes import build_page
from rc6_trader_dashboard.family_execution import _row
from bs_instrument_contracts import FAMILIES


GOOD = dict(symbol="ABC", instrument_type="CEDEARS", currency="USD_MEP", market="BYMA", settlement="A-24HS",
            price_basis="SPLIT", adjustment_basis="ADJ", source="PPI", as_of="2026-12-11",
            from_3m="2026-09-11", return_3m_pct=10, drawdown_3m_pct=-10, state="COBERTURA_PARCIAL")


def test_stress_is_compounded_in_the_same_window():
    assert set(REVIEW) == FAMILIES
    assert review_horizon(GOOD, 3)["stress_pct"] == Decimal("-1")
    assert review_horizon(GOOD, 12)["stress_pct"] is None
    assert review_horizon(dict(GOOD, drawdown_3m_pct=-5), 3)["stress_pct"] == Decimal("4.5")
    assert not review_horizon(GOOD, 3)["entry_authority"]


@pytest.mark.parametrize("change", [
    {"state": "HISTORICO_DESACTUALIZADO"}, {"source": None}, {"currency": "PESOS"},
    {"return_3m_pct": "NaN"}, {"drawdown_3m_pct": 2}, {"instrument_type": "BONOS"},
    {"market": ""}, {"settlement": ""}, {"instrument_type": "OPCIONES"},
])
def test_entry_cannot_be_inferred_from_a_price_change(change):
    r = review_horizon(dict(GOOD, **change), 3)
    assert r["stress_pct"] is None and not r["entry_authority"]


def test_attribution_keeps_terminal_net_cost_and_currency(tmp_path):
    path = tmp_path / "cost.db"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY, status TEXT, source TEXT DEFAULT
      'PRODUCTION_PAPER', strategy_version TEXT DEFAULT 'v1', asset_class TEXT DEFAULT 'ACCIONES',
      currency TEXT, gross_pnl TEXT, entry_cost TEXT, exit_cost TEXT, net_pnl TEXT, close_reason TEXT,
      closed_at TEXT DEFAULT '2026-12-11T19:50:01Z')""")
    db.executemany("""INSERT INTO paper_positions
        (paper_id,status,currency,gross_pnl,entry_cost,exit_cost,net_pnl,close_reason) VALUES(?,?,?,?,?,?,?,?)""",
        [("1","CLOSED","ARS","1","1","2","-2","EOD_PAPER"),
         ("2","CLOSED","ARS","5","0.50","0.5","4","MAX_HOLD_PAPER"),
         ("3","CLOSED","ARS","-1","0.5","0.50","-2","STOP_PAPER"),
         ("4","CLOSED","USD_MEP","5","1","0","4","EOD_PAPER"),
         ("5","CLOSED","USD_CCL","5",None,"0","4","EOD_PAPER"),
         ("6","CANCELLED_ADMIN","ARS","4","1","0","3","EOD_PAPER"),
         ("7","OPEN","ARS",None,None,None,None,None)])
    db.execute("UPDATE paper_positions SET asset_class='CEDEARS' WHERE currency!='ARS'")
    db.commit()
    db.close()
    before = path.read_bytes()
    with Store(path) as store:
        data, problem = attribution(store)
    assert not problem and before == path.read_bytes()
    ars, ccl, mep = sorted(data, key=lambda d: d["currency"])
    assert ars["n"] == 3 and ars["wins"] == 1 and ars["gross_wins"] == 2
    assert ars["expectancy"] == 0 and ars["profit_factor"] == 1
    assert ars["break_even_pct"].quantize(Decimal(".01")) == Decimal("33.33")
    assert ars["cost_flips"] == 1 and Decimal(ars["temporal_net"]) == 2
    assert ccl["problem"] and "expectancy" not in ccl
    assert mep["n"] == 1 and mep["expectancy"] == 4 and mep["profit_factor"] is None


def test_authenticated_portfolio_selection_and_stale_cursor(tmp_path):
    now = datetime(2026, 12, 12, 15, tzinfo=timezone.utc)
    with patch("rc6_trader_dashboard.routes.Store", partial(Store, now=now)):
        path = tmp_path / "none.db"
        head, _ = build_page("/trading", {}, path)
        assert "inversion=cartera" in head and "investment-goal" not in head
        page, _ = build_page("/trading", {"inversion":"cartera","family":"FCI"}, path)
        assert page.count("data-investment-series=") == 10 and "RESCATE T+" in page
        assert "Series siguientes" in page and "investment-families" in page
        assert "goal-calculate" in page and "id='invest-FCI'" in page
        assert "name='goal-cash'" not in page
        invalid, _ = build_page("/trading", {"inversion":"cartera","history_cursor":"A"*2050,
                                             "q":"'><script>alert(1)</script>"}, path)
        assert "HISTORY_CURSOR_INVALID" in invalid and "<SCRIPT>" not in invalid
        assert not path.exists()


def test_rejected_issuer_schedule_never_claims_an_amount():
    case = dict(family="OBLIGACIONES", instrument="YM42O", state="HOLD", reason="FI_SHADOW_ISSUER_MATURITY_CONFLICT",
                detail={"investment_review": {"status":"CONTRADICTION","payment_currency":"USD",
                   "quote_currency":"ARS","next_payment_date":"2030-01-01","next_payment_per_vn":"999",
                   "sources":["https://example.org/prospectus","data:,x"]},
                   "projected_payment":{"amount":"999","currency":"USD","payment_date":"2030-01-01"}})
    r = _row(case, datetime.now(timezone.utc))
    assert "proyectado" not in r["reason_label"] and "projected_flow" not in r
    assert all("999" not in s for s in r["investment_lines"])
    assert r["investment_sources"] == ["https://example.org/prospectus"]


def test_family_cards_label_shared_desks_without_claiming_a_family_only_filter(tmp_path):
    from bs4 import BeautifulSoup
    from urllib.parse import parse_qs, urlsplit

    now = datetime(2026, 12, 12, 15, tzinfo=timezone.utc)
    with patch("rc6_trader_dashboard.routes.Store", partial(Store, now=now)):
        html, _ = build_page("/trading", {"inversion": "cartera"}, tmp_path / "none.db")
    view = BeautifulSoup(html, "html.parser")
    for names, path, label in (
        (("ACCIONES", "CEDEARS", "ETFS"), "/trading/equity-spot", "Mesa Equity Spot · acciones, CEDEARs y ETF"),
        (("FUTUROS", "OPCIONES"), "/trading/derivados", "Mesa de derivados · futuros y opciones"),
    ):
        for family in names:
            link = view.select_one(f"#invest-{family} a[href='{path}']")
            assert link and link.get_text(strip=True) == label
    for family in ("FCI", "LETRAS", "BONOS", "OBLIGACIONES", "CAUCIONES"):
        link = view.select_one(f"#invest-{family} a[href^='/trading?family_view=motores']")
        assert link and link.get_text(strip=True).startswith("Motor de ")
        assert parse_qs(urlsplit(link["href"]).query)["family"] == [family]

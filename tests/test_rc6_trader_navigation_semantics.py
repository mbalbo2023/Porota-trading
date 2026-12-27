"""A trader's navigation must match the data and purpose of each view, not just render."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import partial
import json
import sqlite3

from bs4 import BeautifulSoup

from be_paper_engine import PaperBroker, PaperStore
from bm_exit_supervisor import PositionExitSupervisor
from bq_exit_policy import PaperSessionPolicy
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Store, Projection
from test_production_paper_v1634 import quote
from bs_instrument_contracts import FAMILIES

NOW = datetime(2026, 12, 2, 15, 13, tzinfo=timezone.utc)
SHA, TREE = "a" * 40, "b" * 40


def at(seconds=0):
    return NOW + timedelta(seconds=seconds)


def render(path, database, monkeypatch, *, stamp=NOW, **params):
    monkeypatch.setattr(routes, "Store", partial(Store, now=stamp))
    return BeautifulSoup(routes.build_page(path, params, database)[0], "html.parser")


def table(doc, title):
    return doc.find("caption", string=title).find_parent("table")


def columns(table):
    return {cell.get_text(strip=True) for cell in table.select("thead th")}


def test_liquidity_has_exact_residual_and_fresh_exit_book_instead_of_duplicate_position_table(tmp_path, monkeypatch):
    path = str(tmp_path / "paper.db")
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setenv("POROTA_IOL_OBSERVATION_CACHE_PATH", str(tmp_path / "cache.json"))
    ledger = PaperStore(path)
    broker = PaperBroker(ledger, session_policy=PaperSessionPolicy())

    def event(price="100", seconds=0, bid_size="1000"):
        return replace(quote(price=price, at=at(seconds).isoformat(), bid_size=bid_size), metadata_source="IOL_REST")

    opened, _, _ = broker._open(quote(at=at().isoformat()), Decimal(".8"), {})
    assert opened
    initial, = ledger.open_positions()
    ledger.add_quote(event())
    for q, expected in ((event("96", 60, "0"), "EXIT_PENDING_NO_LIQUIDITY"), (event("101", 80, "20"), "EXIT_PARTIAL")):
        ledger.add_quote(q)
        active, = ledger.open_positions()
        assert PositionExitSupervisor(broker, clock_fn=lambda:q.observed_at).supervise(active, q, q.observed_at).state == expected
    stamp = at(85)
    with Store(path, now=stamp) as store:
        projection, = Projection(store).positions().rows
    assert Decimal(projection["remaining_quantity"]) < Decimal(initial["quantity"])
    assert Decimal(projection["bid_depth"]) == 20
    assert Decimal(projection["exit_quote_price"]) > 0

    positions = render("/riesgo/posiciones", path, monkeypatch, stamp=stamp)
    liquidity = render("/riesgo/liquidez", path, monkeypatch, stamp=stamp)
    pos = table(positions, "Posiciones · libro spot")
    liq = table(liquidity, "Liquidez de salida de posiciones PAPER · libro spot")
    assert "Cantidad original" in columns(pos) and "Cantidad original" not in columns(liq)
    assert {"Cantidad remanente verificada", "Profundidad del lado de salida", "Precio de salida observado", "Liquidez de salida observada"} <= columns(liq)
    assert len(liq.select("tr[data-row]")) == len(pos.select("tr[data-row]")) == 1
    for label, key in (("Cantidad remanente verificada", "remaining_quantity"),
                       ("Profundidad del lado de salida", "bid_depth"),
                       ("Precio de salida observado", "exit_quote_price")):
        value = liq.select_one(f"td[data-label='{label}'] > data")["value"]
        assert Decimal(value) == Decimal(projection[key])
    assert liq.select_one("td[data-label='Reloj del libro de salida'] time")["datetime"] == projection["exit_quote_at"]
    detail = {dt.text: dt.find_next_sibling("dd") for dt in liq.select("dialog dt")}
    assert detail["Unidad contractual"].text == "acciones"
    assert "Ventas parciales" in detail and "Última evaluación EXIT" in detail
    assert "no acredita capacidad de cerrar todo el remanente" in liquidity.main.text
    assert liquidity.select_one("a[href='/en-vivo/capacidad']").text == "Consultar reserva y prioridad de lecturas de salida"
    assert not liquidity.find("h2", string="Composición de la exposición y conciliación PAPER")
    assert positions.find("h2", string="Composición de la exposición y conciliación PAPER") or positions.main.find(string="Sin un asiento de patrimonio verificable para desglosar la exposición.")

    # A valuation or an old positive book cannot fill a gap in the current EXIT receipt.
    stale = table(render("/riesgo/liquidez", path, monkeypatch, stamp=at(230)), "Liquidez de salida de posiciones PAPER · libro spot")
    for label in ("Profundidad del lado de salida", "Precio de salida observado"):
        cell = stale.select_one(f"td[data-label='{label}']")
        assert cell.find("data") is None
        assert "El último libro exacto no acredita" in cell.text
    assert stale.select_one("td[data-label='Cantidad remanente verificada'] data")


def family_fixture(tmp_path, monkeypatch):
    path = str(tmp_path / "coverage.db")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE financial_instrument_catalog(ticker, instrument_type, market, currency, settlement, last_seen_at);
            CREATE TABLE candidate_identity_v2(ticker, instrument_type, market, currency, settlement, can_simulate, status, checked_at);
            CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at, finished_at, detail);
        """)
        for ticker, ready in (("GGAL", 1), ("YPFD", 0)):
            db.execute("INSERT INTO financial_instrument_catalog VALUES(?, 'ACCIONES', 'BYMA', 'ARS', 'INMEDIATA', ?)", (ticker, at(-120).isoformat()))
            db.execute("INSERT INTO candidate_identity_v2 VALUES(?, 'ACCIONES', 'BYMA', 'ARS', 'INMEDIATA', ?, 'AVAILABLE', ?)", (ticker, ready, at(-90).isoformat()))
        db.execute("INSERT INTO universe_cycle_metrics VALUES(1,?,?,?)", (at(-30).isoformat(), at(-5).isoformat(), json.dumps({"paper_family_scan": {
            "source_sha": SHA, "source_tree": TREE, "complete": False, "eligible": {"ACCIONES": 2},
            "selected": {"ACCIONES": 1}, "fresh_pairs": {"ACCIONES": 1}}})))
    return path


def test_universe_family_coverage_has_distinct_semantics_and_canonical_activity_links(tmp_path, monkeypatch):
    path = family_fixture(tmp_path, monkeypatch)
    activity_view = render("/trading", path, monkeypatch)
    coverage_view = render("/universo/familias", path, monkeypatch)
    activity = table(activity_view, "Seguimiento PAPER por familia")
    coverage = table(coverage_view, "Cobertura PAPER por familia · catálogo y escáner")
    assert "Motivo observado del corte" in columns(activity) and "Motivo observado del corte" not in columns(coverage)
    assert "Estado PAPER" not in columns(coverage)
    assert {"Variantes en catálogo", "Variantes en el registro de aptitud", "Aptas en el registro de catálogo", "Variantes elegibles IOL", "Seleccionadas en el ciclo", "Pares frescos"} <= columns(coverage)
    assert set(cell.text for cell in coverage.select("td[data-label='Familia']")) == FAMILIES
    stock, = [r for r in coverage.select("tr[data-row]") if r.select_one("td[data-label='Familia']").text == "ACCIONES"]
    assert {cell["data-label"]: cell.text for cell in stock.select("td") if cell["data-label"] in columns(coverage) - {"Detalle"}} == {
        "Familia": "ACCIONES", "Variantes en catálogo": "2", "Variantes en el registro de aptitud": "2", "Aptas en el registro de catálogo": "1", "Variantes elegibles IOL": "2", "Seleccionadas en el ciclo": "1", "Pares frescos": "1"}
    labels = {dt.text: dt.find_next_sibling("dd") for dt in stock.select("dialog dt")}
    assert labels["Corte del escáner"].time["datetime"] == at(-5).isoformat()
    assert "Corte parcial" in coverage_view.main.text and "no admisión ni ejecución PAPER" in coverage_view.main.text
    assert "Motivo observado del corte" not in stock.text
    for href in ("/trading", "/trading?family_view=fuentes"):
        assert coverage_view.main.select_one(f"a[href='{href}']")
    for removed in ("shadow", "motores"):
        assert not coverage_view.main.select_one(f"a[href*='family_view={removed}']")
    assert not coverage_view.find("caption", string="Seguimiento PAPER por familia")
    assert not activity_view.find("caption", string="Cobertura PAPER por familia · catálogo y escáner")
    # Absent/expired scanner data do not become measured zero; existing inventory remains visible.
    closed = table(render("/universo/familias", path, monkeypatch, stamp=at(36000)), "Cobertura PAPER por familia · catálogo y escáner")
    stock, = [r for r in closed.select("tr[data-row]") if r.select_one("td[data-label='Familia']").text == "ACCIONES"]
    assert stock.select_one("td[data-label='Variantes en catálogo']").text == "2"
    assert "Falta un corte del escáner IOL" in stock.select_one("td[data-label='Pares frescos']").text
    # A broken producer count may be positive but contradictory. It must not
    # be shown as measured coverage; an unmeasured count stays explicitly unknown.
    with sqlite3.connect(path) as db:
        payload, = db.execute("SELECT detail FROM universe_cycle_metrics").fetchone()
        payload = json.loads(payload)
        scan = payload["paper_family_scan"]
        scan["fresh_pairs"]["ACCIONES"] = 3
        db.execute("UPDATE universe_cycle_metrics SET detail=?", (json.dumps(payload),))
    contradictory = table(render("/universo/familias", path, monkeypatch), "Cobertura PAPER por familia · catálogo y escáner")
    stock, = [r for r in contradictory.select("tr[data-row]") if r.select_one("td[data-label='Familia']").text == "ACCIONES"]
    for label in ("Seleccionadas en el ciclo", "Pares frescos"):
        assert "los contadores no concilian" in stock.select_one(f"td[data-label='{label}']").text
    assert stock.select_one("td[data-label='Variantes elegibles IOL']").text == "2"
    with sqlite3.connect(path) as db:
        del scan["fresh_pairs"]
        db.execute("UPDATE universe_cycle_metrics SET detail=?", (json.dumps(payload),))
    incomplete = table(render("/universo/familias", path, monkeypatch), "Cobertura PAPER por familia · catálogo y escáner")
    stock, = [r for r in incomplete.select("tr[data-row]") if r.select_one("td[data-label='Familia']").text == "ACCIONES"]
    assert stock.select_one("td[data-label='Seleccionadas en el ciclo']").text == "1"
    assert "Falta un corte del escáner IOL" in stock.select_one("td[data-label='Pares frescos']").text
    prior = render("/universo/familias", path, monkeypatch, family_view="fuentes")
    assert prior.main.select_one("a[href='/trading']").text == "Volver a seguimiento PAPER"
    assert prior.main.select_one("a[href='/universo/familias']").text == "Volver a cobertura PAPER"


def test_risk_pnl_menu_truthfully_links_existing_patrimonial_drawdown(tmp_path, monkeypatch):
    path = family_fixture(tmp_path, monkeypatch)
    doc = render("/riesgo/pnl", path, monkeypatch)
    assert doc.select_one(".subnav a[href='/riesgo/pnl']").text.strip() == "P&L realizado"
    assert "P&L / Drawdown" not in doc.text
    table(doc, "PnL por moneda · cierres PAPER · ledger de posiciones")
    assert "No suma las cauciones liquidadas de su ledger nativo ni mide el patrimonio completo." in doc.text
    assert "El resultado de cierres no es drawdown patrimonial." in doc.text
    link = doc.select_one("main a[href='/analitica/contrafactuales?channel=rendimiento']")
    assert link.text == "Consultar drawdown de cartera PAPER ARS · Rendimiento real"
    target = render("/analitica/contrafactuales", path, monkeypatch, channel="rendimiento")
    assert target.find("h2", string="Rendimiento real")

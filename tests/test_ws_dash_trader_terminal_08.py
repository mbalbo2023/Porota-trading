"""Issue #467: independent regression guards; no edits to PR #344 tests."""
import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from time import perf_counter
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from rc6_trader_dashboard import generation
from rc6_trader_dashboard.components import badge, fields, table, metric
from rc6_trader_dashboard.datasets import shadow_rows, logs, contracts, instrument_market, family_summary
from rc6_trader_dashboard.navigation import CANONICAL_PATHS, DESTINATIONS, LEGACY, BY_KEY, resolve
from rc6_trader_dashboard.projection import Page, Projection, Store, freshness
from rc6_trader_dashboard.routes import build_page, install
from rc6_trader_dashboard.view_common import committed_funnel

NOW = datetime(2026, 10, 5, 16, 0, tzinfo=timezone.utc)
STAMP = NOW.isoformat()


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "observer.db"
    with sqlite3.connect(path) as c:
        c.executescript("""
        CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,process_state TEXT,session_state TEXT,
          ppi_auth TEXT,heartbeat_at TEXT,last_market_data_at TEXT,real_orders_sent INTEGER,detail TEXT);
        CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,
          settlement TEXT,description TEXT,last_seen_at TEXT,status TEXT,capability TEXT,metadata_json TEXT,
          PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE candidate_identity_v2(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,
          settlement TEXT,can_simulate INTEGER,status TEXT,detail TEXT,checked_at TEXT,
          PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,
          settlement TEXT,source TEXT,strategy_version TEXT,status TEXT,quantity TEXT,entry_price TEXT,entry_cost TEXT,
          stop_price TEXT,target_price TEXT,opened_at TEXT,closed_at TEXT,exit_price TEXT,exit_cost TEXT,gross_pnl TEXT,
          net_pnl TEXT,close_reason TEXT,features_json TEXT,max_favorable TEXT,max_adverse TEXT);
        CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source TEXT,strategy_version TEXT,decision_key TEXT,
          decided_at TEXT,symbol TEXT,action TEXT,score TEXT,reason TEXT,features_json TEXT);
        CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,source TEXT,observed_at TEXT,symbol TEXT,
          asset_class TEXT,market TEXT,currency TEXT,settlement TEXT,last TEXT,bid TEXT,ask TEXT,
          bid_size TEXT,ask_size TEXT,book_at TEXT,trade_at TEXT,received_at TEXT);
        CREATE INDEX exact_book ON market_snapshots(symbol,asset_class,market,currency,settlement,id);
        CREATE TABLE paper_equity_by_currency(id INTEGER PRIMARY KEY,measured_at TEXT,currency TEXT,cash TEXT,
          exposure TEXT,pending_proceeds TEXT,caucion_principal TEXT,caucion_accrued TEXT,unrealized_pnl TEXT,
          realized_pnl TEXT,equity TEXT);
        CREATE TABLE paper_position_marks(paper_id TEXT PRIMARY KEY,mark_price TEXT,book_at TEXT,marked_at TEXT);
        CREATE TABLE paper_exit_intents(paper_id TEXT PRIMARY KEY,state TEXT,cause TEXT,due_at TEXT,
          blocked_reason TEXT,supervised_at TEXT,attempts INTEGER);
        CREATE TABLE api_health(component TEXT PRIMARY KEY,state TEXT,detail TEXT,checked_at TEXT,last_success_at TEXT,source TEXT);
        CREATE TABLE source_sync(source TEXT,status TEXT,last_attempt_at TEXT,last_success_at TEXT,items INTEGER,detail TEXT);
        CREATE TABLE paper_cauciones(paper_id TEXT PRIMARY KEY,request_id TEXT,source TEXT,instrument_id TEXT,
          currency TEXT,principal TEXT,annual_rate_fraction TEXT,interest_days INTEGER,day_count_basis INTEGER,
          opened_at TEXT,maturity_at TEXT,settled_at TEXT,status TEXT,total_fees TEXT,gross_interest TEXT,
          fee_payment TEXT,terms_json TEXT);
        CREATE TABLE paper_caucion_allocations(request_id TEXT PRIMARY KEY,evaluated_at TEXT,
          decision_json TEXT,paper_id TEXT);
        CREATE TABLE paper_caucion_cash_sweep_state(id INTEGER PRIMARY KEY,heartbeat_at TEXT,state TEXT,
          last_attempt_at TEXT,code TEXT,paper_id TEXT,real_orders_sent INTEGER,detail TEXT);
        CREATE TABLE contract_evidence_v2_current(family TEXT,ticker TEXT,market TEXT,currency TEXT,settlement TEXT,
          source_class TEXT,snapshot_id INTEGER,evidence_hash TEXT,observed_at TEXT);
        CREATE TABLE contract_evidence_v2_snapshots(snapshot_id INTEGER PRIMARY KEY,family TEXT,ticker TEXT,
          market TEXT,currency TEXT,settlement TEXT,source_class TEXT,observed_at TEXT,evidence_hash TEXT,evidence_json TEXT);
        """)
        c.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN','OK',?,?,0,'fixture')", (STAMP, STAMP))
        for i in range(25):
            key = (f"T{i:03d}", "ACCIONES", "BYMA", "ARS", "INMEDIATA")
            c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,'AVAILABLE','EQUITY','{}')", (*key, "Fixture instrument", STAMP))
            c.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','fixture',?)", (*key, STAMP))
        for i, (currency, net) in enumerate((("ARS", "0.1"), ("ARS", "0.2"), ("USD", "5"), ("USD_MEP", "7"), ("USD_CCL", "9"))):
            c.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                "closed-" + str(i), "T000", "ACCIONES", "BYMA", currency, "INMEDIATA", "PRODUCTION_PAPER",
                "S1", "CLOSED", "1", "100", "1", "90", "110", (NOW - timedelta(minutes=10)).isoformat(),
                STAMP, "102", "1", str(float(net) + 2), net, "EOD", "{}", "0", "0"))
        c.execute("INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            "open-1", "T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA", "PRODUCTION_PAPER", "S1", "OPEN", "10", "100", "1", "90", "110", STAMP,
            None, None, None, None, None, None, "{}", "0", "0"))
        c.execute("INSERT INTO paper_position_marks VALUES('open-1','103',?,?)", ((NOW - timedelta(hours=1)).isoformat(), STAMP))
        for i in range(22):
            c.execute("INSERT INTO paper_decisions VALUES(?,'PAPER','S1',?,?,'T000','HOLD','78',?,'{}')", (i, "key-" + str(i), STAMP, "LIQUIDITY_BLOCKED"))
        c.execute("INSERT INTO api_health VALUES('IOL:caucion:ARS','SOURCE_UNAVAILABLE','section missing',?,NULL,'IOL')", (STAMP,))
        c.execute("INSERT INTO source_sync VALUES('IOL_SHADOW','LIVE_FRESH',?,?,1,'capture only')", (STAMP, STAMP))
        c.execute("INSERT INTO paper_cauciones VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            "CAU-PAPER-1", "req-1", "PPI", "CAU:ARS:1D", "ARS", "100000", "0.125", 1, 365,
            STAMP, (NOW + timedelta(days=1)).isoformat(), None, "OPEN", "1.25", "7.5", "AT_MATURITY",
            '{"api_token":"sensitive-value","side":"COLOCADORA"}'))
        c.execute("INSERT INTO paper_caucion_allocations VALUES(?,?,?,?)", (
            "req-1", STAMP, json.dumps({"status": "PLACED_SIMULATED", "code": "CANDIDATE_SELECTED",
                                     "selected": {"principal": "100000", "currency": "ARS"}}), "CAU-PAPER-1"))
        c.execute("INSERT INTO paper_caucion_allocations VALUES(?,?,?,NULL)", (
            "req-hold", STAMP, json.dumps({"status": "HOLD", "code": "NO_ELIGIBLE_OFFER", "candidates": []})))
        c.execute("INSERT INTO paper_caucion_cash_sweep_state VALUES(1,?,'WAITING_WINDOW',NULL,'WINDOW_NOT_OPEN',NULL,0,'fixture')", (STAMP,))
    return path


@pytest.fixture
def client(database, tmp_path, monkeypatch):
    import ay_dashboard_auth as auth
    monkeypatch.setattr(auth, "TOKEN_BEARER", "terminal-fixture-auth-" + "t" * 40)
    monkeypatch.setattr(auth, "ENTORNO", "SANDBOX")
    monkeypatch.setattr(auth, "SESSION_STORE_PATH", str(tmp_path / "sessions.json"))
    monkeypatch.setattr(auth, "_sesiones", {})
    def authorize(token, header, cookie):
        if not auth.autorizado(cookie=cookie, encabezado=header, parametro=token):
            raise HTTPException(401, "authentication required")
    app = FastAPI()
    install(app, authorize, lambda: str(database))
    with TestClient(app) as result:
        result.headers["Authorization"] = "Bearer " + auth.TOKEN_BEARER
        yield result


@pytest.mark.parametrize("path", sorted(CANONICAL_PATHS))
def test_every_canonical_subview_is_authenticated_and_dark(client, path):
    response = client.get(path)
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    assert len(soup.select(".primary-nav > a")) == 8
    assert len(soup.select("#porota-canonical-nav")) == 1
    assert len(soup.select("#porota-paper-mode")) == 1
    # A responsive drawer must offer a named close control within the drawer;
    # its covered opening toggle and an external keyboard are insufficient.
    close = soup.select_one("#terminal-sidebar button[aria-label='Cerrar menú']")
    assert close is not None and close.get('type') == 'button'
    assert close.get_text(strip=True) == 'Cerrar menú'
    assert soup.select_one("#trader-terminal-tokens")
    destination, tab = resolve(path)
    strip = soup.select("#terminal-header #operational-strip")
    assert len(strip) == int(path == "/en-vivo")
    if strip:
        assert "ART" in strip[0].get_text()
    active = soup.select_one("nav.subnav [aria-current=page]")
    if tab in destination.hidden_tabs:
        assert active is None and not soup.select_one("nav.subnav a[href='/analitica/anual']")
    else:
        assert active is not None
    assert len(soup.select(".terminal-table")) <= 1
    assert len(soup.select(".terminal-table tr[data-row]")) <= 10
    assert response.headers["Cache-Control"].startswith("no-store")
    assert "Server-Timing" in response.headers


@pytest.mark.parametrize("path", sorted(LEGACY))
def test_legacy_urls_keep_shell_and_corresponding_subview(client, path):
    response = client.get(path)
    assert response.status_code == 200
    soup = BeautifulSoup(response.text, "html.parser")
    assert soup.select_one("#terminal-content")["data-view"] == "/".join(LEGACY[path])
    assert len(soup.select(".primary-nav > a")) == 8
    assert bool(soup.select_one("#operational-strip")) == (LEGACY[path] == ("en-vivo", "resumen"))


def test_validation_milestones_are_native_and_keep_bookmarks(client, database):
    assert LEGACY["/validacion"] == ("sistema", "validacion")
    evidence = BeautifulSoup(client.get("/sistema/evidencia").text, "html.parser")
    assert evidence.select_one("a.text-link[href='/sistema/validacion']").get_text(strip=True) == "Ver hitos M0–M11"
    for path in ("/validacion", "/sistema/validacion"):
        result = client.get(path)
        assert result.status_code == 200
        soup = BeautifulSoup(result.text, "html.parser")
        assert soup.select_one("#terminal-content")["data-view"] == "sistema/validacion"
        assert len(soup.select("dialog[id^='validation-M']")) == 12
        assert soup.select_one("button[data-detail-dialog='validation-M1-dialog']").get_text(strip=True).startswith("Detalle M1")
        assert "Bloqueado por política" in soup.get_text()


def test_learning_shows_release_bound_receipts_and_historical_progress(client, monkeypatch):
    import rc6_validation_projection as projection

    snapshot = {
        "generated_at": STAMP, "session_date": "2026-10-05", "snapshot_status": "STALE",
        "freshness_reasons": ["Difiere del release instalado"],
        "release": {"deployment_sha": "a" * 40}, "installed_deployment_sha": "b" * 40,
        "summary": {"milestones_green": 0},
        "milestones": {"M1": {"claim_status": "STALE", "state": "YELLOW", "evidence_ref": "receipt-M1"}},
        "campaign_days": [{"session_date": "2026-10-05", "records": 12,
                           "milestones_current": 2, "recorded_at": STAMP}],
    }
    monkeypatch.setattr(projection, "read", lambda *, now: snapshot)
    landing = BeautifulSoup(client.get("/aprendizaje").text, "html.parser")
    assert landing.select_one("nav.subnav [aria-current='page']").get_text(strip=True) == "Aprendizaje"
    link = landing.select_one("nav[aria-label='Aprendizaje'] a[href$='?channel=receipts']")
    assert link.get_text(strip=True) == "Recibos M0 a M11"

    page = BeautifulSoup(client.get(link["href"]).text, "html.parser")
    assert len(page.select("dialog[id^='validation-M']")) == 12
    assert "receipt-M1" in page.select_one("#validation-M1-dialog").get_text()
    assert "Evidencia vencida" in page.select_one("#validation-M1-dialog").parent.get_text()
    assert "Difiere del release instalado" in page.get_text()
    assert "Bloqueado por política" in page.select_one("#validation-M11-dialog").parent.get_text()

    progress_link = page.find("a", string="Avance por rueda")
    assert progress_link["href"].startswith("/analitica/contrafactuales?")
    history = BeautifulSoup(client.get(progress_link["href"]).text, "html.parser")
    assert history.find("h2", string="Historial de avances por rueda y versión")
    row = history.select_one(".terminal-table tr[data-row]")
    assert row.select_one("td[data-label='Hitos registrados']").get_text(strip=True) == "12"
    assert row.select_one("td[data-label='Hitos acreditados al corte']").get_text(strip=True) == "2"


def test_no_auth_no_mutation_and_token_clean_redirect(client):
    import ay_dashboard_auth as auth
    client.headers.pop("Authorization")
    assert client.get("/analitica/performance").status_code == 401
    assert client.get("/api/trader/logs/download").status_code == 401
    entry = client.get("/instrumentos/contrato?token=" + auth.TOKEN_BEARER + "&q=T000", follow_redirects=False)
    assert entry.status_code == 303
    assert entry.headers["location"] == "/instrumentos/contrato?q=T000"
    assert "HttpOnly" in entry.headers["set-cookie"]
    result = client.get(entry.headers["location"])
    assert result.status_code == 200
    assert auth.TOKEN_BEARER not in result.text
    assert client.post("/universo/discovery").status_code == 405
    assert client.get("/trading/nonexistent").status_code == 404


def test_pagination_is_server_side_and_filters_survive(client):
    response = client.get("/instrumentos?currency=ARS&market=BYMA")
    soup = BeautifulSoup(response.text, "html.parser")
    assert soup.select_one("form.filters") is None
    assert len(soup.select("tr[data-row]")) == 10
    more = soup.find("a", string="Mostrar 10 más")
    assert "offset=10" in more["href"] and "currency=ARS" in more["href"]
    second = BeautifulSoup(client.get(more["href"]).text, "html.parser")
    assert len(second.select("tr[data-row]")) == 10
    assert second.find("a", string="Mostrar menos")
    last = BeautifulSoup(client.get("/instrumentos?offset=20").text, "html.parser")
    assert len(last.select("tr[data-row]")) == 5
    assert not last.find("a", string="Mostrar 10 más")
    assert "1–10 de 25" in response.text



def test_retired_desk_filters_do_not_survive_deep_links_or_pagination(client):
    obsolete = {"q": "NO_SUCH_INSTRUMENT", "family": "NONE", "currency": "NONE", "state": "CATALOG_BLOCKED",
                "settlement": "NONE", "market": "NONE", "strategy": "NONE"}
    desks = ("/trading/equity-spot", "/trading/scalping", "/trading/renta-fija", "/trading/derivados",
             "/trading/tesoreria", "/riesgo/exposicion", "/riesgo/posiciones", "/riesgo/liquidez", "/scalping")
    for path in desks:
        old = BeautifulSoup(client.get(path, params=obsolete).text, "html.parser")
        full = BeautifulSoup(client.get(path).text, "html.parser")
        assert not old.select("form.filters, #filter-q, [role=search]")
        assert [r["id"] for r in old.select("tr[data-row]")] == [r["id"] for r in full.select("tr[data-row]")]
        assert [n.get_text(strip=True) for n in old.select("nav.pager span")] == [n.get_text(strip=True) for n in full.select("nav.pager span")]
        for link in old.select("nav.pager a, nav.subnav a"):
            assert not set(parse_qs(urlsplit(link["href"]).query)) & obsolete.keys()
    risk = BeautifulSoup(client.get("/riesgo", params={"currency": "USD"}).text, "html.parser")
    assert risk.select_one(".subnav a[href='/riesgo/exposicion']")
    live = BeautifulSoup(client.get("/en-vivo").text, "html.parser")
    assert live.select_one("main a[href='/trading/scalping']")
    cauciones = BeautifulSoup(client.get("/trading/cauciones").text, "html.parser")
    for family in ("CAUCIONES", "CAUCION"):
        assert cauciones.select_one(f"main a[href='/instrumentos?family={family}']")


def test_instrument_search_and_cta_keep_distinct_settlement_variants(client, database):
    with sqlite3.connect(database) as conn:
        conn.execute("INSERT INTO financial_instrument_catalog SELECT ticker,instrument_type,market,currency,'A-24HS',"
                     "description,last_seen_at,status,capability,metadata_json FROM financial_instrument_catalog WHERE ticker='T000'")
        conn.execute("INSERT INTO financial_instrument_catalog SELECT ticker,instrument_type,market,currency,'',"
                     "description,last_seen_at,status,capability,metadata_json FROM financial_instrument_catalog WHERE ticker='T001'")
    for tab in ("ficha", "contrato", "mercado", "evidencia"):
        unselected = BeautifulSoup(client.get("/instrumentos/" + tab).text, "html.parser")
        assert any(a.get_text(strip=True) == "Elegir instrumento" for a in unselected.select("main a[href='/instrumentos']"))
    selection = BeautifulSoup(client.get("/instrumentos", params={"q": "T000"}).text, "html.parser")
    assert selection.select_one("form[role='search'][action='/instrumentos'] input[type=search][name=q]")
    hrefs = [a["href"] for a in selection.select("tr[data-row] dialog a[href^='/instrumentos/ficha?identity=']")]
    keys = [json.loads(parse_qs(urlsplit(href).query)["identity"][0]) for href in hrefs]
    assert {tuple(k) for k in keys} == {("T000", "ACCIONES", "BYMA", "ARS", term) for term in ("A-24HS", "INMEDIATA")}
    for href, key in zip(hrefs, keys):
        ficha = BeautifulSoup(client.get(href).text, "html.parser")
        for tab in ficha.select("nav.subnav a"):
            assert json.loads(parse_qs(urlsplit(tab["href"]).query)["identity"][0]) == key
    incomplete = BeautifulSoup(client.get("/instrumentos?q=T001").text, "html.parser")
    assert len(incomplete.select("tr[data-row]")) == 2
    assert len(incomplete.select("tr[data-row] dialog a[href^='/instrumentos/ficha?identity=']")) == 1

def test_operator_lists_show_recorded_operation_dates(database):
    def page(path):
        rendered, _ = build_page(path, {}, database)
        return BeautifulSoup(rendered, "html.parser")

    for path in ("/en-vivo/oportunidades", "/en-vivo/posiciones", "/en-vivo/cierres",
                 "/instrumentos", "/instrumentos/ficha", "/universo/discovery",
                 "/universo/tradeability", "/universo/excluidos"):
        assert page(path).select_one("form.filters") is None, path
    for path, label, timestamp in (
            ("/en-vivo/decisiones", "Decisión", "05/10/2026 13:00:00 ART"),
            ("/en-vivo/posiciones", "Apertura", "05/10/2026 13:00:00 ART"),
            ("/analitica", "Último cierre ART", "05/10/2026 13:00:00 ART"),
            ("/analitica/salidas", "Cierre ART", "05/10/2026 13:00:00 ART")):
        by_column = f"td[data-label='{label}']:not(.secondary) time"
        assert page(path).select_one(by_column).get_text(strip=True) == timestamp
    assert page("/en-vivo").select_one(".preview-list time").get_text(strip=True) == "05/10/2026 13:00:00 ART"
    strip = page("/en-vivo").select_one("#operational-strip")
    assert strip.select_one(".order-status .badge").get_text(strip=True) == "0"
    assert "Deploy V2 acreditó" not in strip.get_text(" ", strip=True)
    assert page("/sistema/evidencia").select_one("#evidencia-ordenes-reales") is not None


def test_performance_to_salidas_reconciles_same_art_period_filters_and_all_costs(client, database, monkeypatch):
    from decimal import Decimal
    from rc6_trader_dashboard import routes

    cut = datetime.fromisoformat("2026-12-08T16:00:00+00:00")
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=cut))
    # Regression for the 4 December relationship: four winners from seven yet negative net.
    cases = [("2026-12-04T03:00:00Z", "1000", "400"), ("2026-12-04T12:04:57-03:00", "-1500", "400"),
             ("2026-12-04T12:11:00-03:00", "-1400", "400"), ("2026-12-04T13:45:29-03:00", "2000", "400"),
             ("2026-12-04T16:00:04-03:00", "-993", "400"), ("2026-12-04T16:50:19-03:00", "700", "400"),
             ("2026-12-04T16:52:05-03:00", "100", "292.78")]
    with sqlite3.connect(database) as connection:
        for idx, (closed, net, costs) in enumerate(cases):
            connection.execute("""INSERT INTO paper_positions
                (paper_id,symbol,asset_class,market,currency,settlement,source,strategy_version,
                 status,opened_at,closed_at,gross_pnl,entry_cost,exit_cost,net_pnl,close_reason)
                VALUES (?,'T000','ACCIONES','BYMA','ARS','A-24HS','PRODUCTION_PAPER','S-DEC','CLOSED',
                '2026-08-31T15:00:00Z',?,?,?,?,?,'EOD')""",
                (str(idx), closed, str(Decimal(net) + Decimal(costs)), "0", costs, net))
        for idx, (closed, currency, strategy, source) in enumerate((
                ("2026-12-04T02:59:59.999999Z", "ARS", "S-DEC", "PRODUCTION_PAPER"),
                ("2026-12-05T03:00:00Z", "ARS", "S-DEC", "PRODUCTION_PAPER"),
                ("2026-12-04T18:00:00Z", "USD", "S-DEC", "PRODUCTION_PAPER"),
                ("2026-12-04T18:00:00Z", "ARS", "S-AUG", "PRODUCTION_PAPER"),
                ("2026-12-04T18:00:00Z", "ARS", "S-DEC", "TEST"),
                ("2026-12-04T18:00:00", "ARS", "S-DEC", "PRODUCTION_PAPER"),
                ("2026-12-29T18:00:00Z", "ARS", "S-DEC", "PRODUCTION_PAPER"))):
            connection.execute("""INSERT INTO paper_positions
                (paper_id,symbol,asset_class,market,currency,settlement,source,strategy_version,status,opened_at,
                 closed_at,gross_pnl,entry_cost,exit_cost,net_pnl)
                VALUES (?,'T000','ACCIONES','BYMA',?,'A-24HS',?,?,'CLOSED','2026-08-31T15:00:00Z',
                ?,'500','0','0','500')""",
                ("outside-" + str(idx), currency, source, strategy, closed))
    filters = {"desde": "2026-12-04", "hasta": "2026-12-04", "q": "T000", "family": "ACCIONES",
               "market": "BYMA", "currency": "ARS", "settlement": "A-24HS", "strategy": "S-DEC"}
    html = client.get("/analitica", params=filters)
    performance = BeautifulSoup(html.text, "html.parser")
    button = performance.find("a", string="Ver salidas de este período")
    path = urlsplit(button["href"])
    assert path.path == "/analitica/salidas"
    assert parse_qs(path.query) == {key: [value] for key, value in filters.items()}
    scope = performance.select_one("tr[data-row]")
    cell = lambda key: scope.select_one(f"td[data-label='{key}']").get_text(" ", strip=True)
    assert cell("Último cierre ART") == "04/12/2026 16:52:05 ART"
    assert cell("Cierres") == "7" and cell("Win rate") == "57,14 %"
    assert cell("PnL neto").endswith("-93,00 ARS") and cell("Costos") == "2.692,78 ARS"
    assert "4 ganadoras de 7 cierres PAPER" in performance.get_text()
    exits = BeautifulSoup(client.get(button["href"]).text, "html.parser")
    assert len(exits.select("tr[data-row]")) == 7
    assert exits.select_one("td[data-label='Cierre ART']").get_text(strip=True) == "04/12/2026 16:52:05 ART"
    for value in ("Cierres", "PnL neto", "Costos", "Win rate"):
        assert "secondary" not in scope.select_one(f"td[data-label='{value}']")["class"]
    with Store(database, now=cut) as store:
        p = Projection(store, filters)
        period, _ = p.analytics_period()
        before = p.performance(period=period, by_currency=True).rows[0]
        selected = p.positions(closed=True, period=period)
        assert Decimal(before["net_pnl"]) == sum(Decimal(row["net_pnl"]) for row in selected.rows)
        assert Decimal(before["costs"]) == sum(Decimal(row["exit_cost"]) + Decimal(row["entry_cost"]) for row in selected.rows)
        assert p.performance(today=True, session=period[0]).total == 3
    month = BeautifulSoup(client.get("/analitica", params={**filters, "desde": "2026-12-01", "hasta": "2026-12-08",
                                                          "strategy": ""}).text, "html.parser")
    # The ledger groups by strategy_version (motor release), not by an
    # independently validated strategy or economic objective. Keep the same
    # groups and amounts while requiring the truthful label and disclosure.
    assert [x.get_text(strip=True) for x in month.select("td[data-label='Versión del motor']")] == ["S-DEC", "S-AUG"]
    assert not month.select("td[data-label='Estrategia']")
    assert "también los de pruebas de liquidez" in month.get_text(" ", strip=True)
    assert month.select_one("tr[data-row] time")["datetime"].startswith("2026-12-05T03:00")


def test_historico_keeps_history_variants_and_canonical_annual_drilldown(client, database):
    with sqlite3.connect(database) as connection:
        connection.execute("""CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,
            settlement TEXT,price_basis TEXT,adjustment_basis TEXT,date TEXT,observed_at TEXT,source TEXT,quality_state TEXT)""")
        connection.executemany("""INSERT INTO history_canonical_v2 VALUES('T000','ACCIONES','BYMA',?,
             'A-24HS','RAW','RAW_NO_ADJUSTMENT',?,?,'FIXTURE',?)""",
                               [("ARS", "2026-09-28", STAMP, "FULL_OHLC"), ("USD", "2026-09-29", STAMP, "CLOSE_ONLY")])
    page = BeautifulSoup(client.get("/analitica/historico").text, "html.parser")
    assert page.find("a", string="Abrir análisis anual por instrumento")["href"] == "/analitica/anual"
    assert page.find("a", string="Consultar historial de cierres PAPER")["href"] == "/analitica/salidas"
    assert not page.select_one("nav.subnav a[href='/analitica/anual']")
    assert [cell.get_text(strip=True) for cell in page.select("td[data-label='Moneda']")] == ["ARS", "USD"]
    assert [cell.get_text(strip=True) for cell in page.select("td[data-label='Última sesión ART']")] == ["2026-09-28", "2026-09-29"]
    assert "1 de 1 filas con OHLC completo" in page.get_text()
    assert "0 de 1 filas con OHLC completo" in page.get_text()
    link = page.find("a", string="Abrir serie anual de T000 · ACCIONES · BYMA · USD · A-24HS · RAW · RAW_NO_ADJUSTMENT")
    parts = parse_qs(urlsplit(link["href"]).query)
    assert json.loads(parts["identity"][0]) == ["T000", "ACCIONES", "BYMA", "USD", "A-24HS"]
    assert client.get(link["href"]).status_code == 200 and len(CANONICAL_PATHS) == 53


def test_learning_monthly_cards_preserve_benchmarks_when_portfolio_publication_is_missing(client, monkeypatch):
    from rc6_trader_dashboard import routes

    now = datetime.fromisoformat("2026-12-08T16:00:00+00:00")
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=now))
    landing = BeautifulSoup(client.get("/aprendizaje").text, "html.parser")
    link = landing.select_one("nav[aria-label='Aprendizaje']").find("a", string="Rendimiento real")
    page = BeautifulSoup(client.get(link["href"]).text, "html.parser")
    assert page.select_one("nav[aria-label='Aprendizaje'] a[aria-current='page']").get_text(strip=True) == "Rendimiento real"
    main = page.select_one("main")
    cards = main.select("article.panel")
    assert [card.h3.get_text(strip=True) for card in cards] == ["Diciembre 2026", "Noviembre 2026"]
    assert "Mes en curso" in cards[0].get_text() and "1,90 %" in cards[0].get_text()
    assert "1,80 %" in cards[1].get_text() and "15/12/2026 16:00:00 ART" in cards[1].get_text()
    for card in cards:
        assert "No disponible" in card.get_text()
        assert "Falta la publicación del cierre PAPER ARS" in card.get_text()
    assert main.find("h3", string="Acumulado desde noviembre de 2026")
    selector = main.select_one("input[type='month']")
    assert selector["min"] == "2026-11" and selector["max"] == "2026-12"
    november = BeautifulSoup(client.get(link["href"] + "&mes=2026-11").text, "html.parser")
    assert [card.h3.get_text(strip=True) for card in november.select("main article.panel")] == ["Noviembre 2026"]
    october = client.get(link["href"] + "&mes=2026-10")
    assert october.status_code == 200 and "El mes debe estar entre noviembre de 2026 y el mes en curso." in october.text


def test_exact_identity_ignores_same_ticker_currency_and_history(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE candidate_identity_v2 SET can_simulate=0,status='BLOCKED' WHERE ticker='T000'")
        c.execute("INSERT INTO candidate_identity_v2 VALUES('T000','ACCIONES','BYMA','USD','INMEDIATA',1,'AVAILABLE','other currency',?)", (STAMP,))
        c.execute("CREATE TABLE production_history(symbol TEXT, instrument_type TEXT,settlement TEXT,row_count INTEGER)")
        c.execute("INSERT INTO production_history VALUES('T000','ACCIONES','INMEDIATA',99999)")
    with Store(database, now=NOW) as s:
        rows = Projection(s, {"q": "T000"}).catalog().rows
    assert len(rows) == 1 and rows[0]["currency"] == "ARS"
    assert rows[0]["readiness"] == "CATALOG_BLOCKED"
    assert rows[0]["catalog_reason"] != "other currency"


def test_missing_candidate_contract_and_database_fail_closed(database, tmp_path):
    with sqlite3.connect(database) as c:
        c.execute("DROP TABLE candidate_identity_v2")
    with Store(database, now=NOW) as s:
        p = Projection(s)
        assert p.catalog().rows[0]["readiness"] == "CATALOG_PENDING"
        assert p.catalog().rows[0]["catalog_reason"] == "Falta publicar la evaluación de catálogo de esta variante."
        assert "READY" not in p.counts()
        assert p.shadow["state"] == generation.AWAITING
    missing = tmp_path / "never-create.db"
    html, _ = build_page("/en-vivo", {}, missing)
    assert not missing.exists()
    visible = BeautifulSoup(html, "html.parser").get_text(" ", strip=True)
    assert "NO_VERIFICADO" not in visible
    assert "SQLite observer_state no publicó real_orders_sent" in visible


def test_currencies_are_separate_and_money_is_decimal(database):
    with Store(database, now=NOW) as s:
        rows = Projection(s).performance().rows
    assert {r["currency"] for r in rows} == {"ARS", "USD", "USD_MEP", "USD_CCL"}
    assert next(r["net_pnl"] for r in rows if r["currency"] == "ARS") == "0.3"
    assert all(r["edge"].startswith("NO_VERIFICADO") for r in rows)


def test_live_closes_show_factual_win_rate_with_full_filtered_denominator(database):
    from rc6_trader_dashboard.views_live import render
    with Store(database, now=NOW) as s:
        p = Projection(s)
        assert p.close_win_rate_today() == {"state": "AVAILABLE", "sample": 5,
                                            "wins": 5, "win_rate": 100.0}
        html = render(p, BY_KEY["en-vivo"], "cierres")
        assert "Win rate de cierres hoy" in html and "100,00 %" in html
        assert "5/5 cierres con PnL neto positivo" in html
        filtered = Projection(s, {"currency": "ARS"}).close_win_rate_today()
        assert filtered["sample"] == 2 and filtered["wins"] == 2


def test_invalid_financial_numbers_never_become_zero(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_positions SET net_pnl='bad' WHERE paper_id='closed-0'")
    with Store(database, now=NOW) as s:
        row = next(r for r in Projection(s).performance().rows if r["currency"] == "ARS")
        close_stats = Projection(s).close_win_rate_today()
    assert row["net_pnl"] is None and row["win_rate"] is None
    assert row["expectancy"] is None
    assert close_stats["state"] == "INVALID_NET_PNL" and close_stats["win_rate"] is None


def test_open_position_shows_signed_paper_pnl_only_with_current_book(database):
    from rc6_trader_dashboard.views_live import render
    with sqlite3.connect(database) as c:
        c.executescript("""CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,source TEXT,
            side TEXT,filled_at TEXT,quantity TEXT,price TEXT,costs TEXT,slippage TEXT);
            CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,entry_cost TEXT,
            gross_pnl TEXT,net_pnl TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT,reason TEXT);""")
        c.execute("UPDATE paper_position_marks SET book_at=?,marked_at=? WHERE paper_id='open-1'", (STAMP, STAMP))
    with Store(database, now=NOW) as s:
        p = Projection(s)
        row = p.positions().rows[0]
        html = render(p, BY_KEY["en-vivo"], "posiciones")
    assert row["unrealized_pnl"] == "29" and row["remaining_quantity"] == "10"
    assert "Ganancia/pérdida PAPER" in html
    assert "29,00" in html and "result-positive" in html

    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_position_marks SET mark_price='98' WHERE paper_id='open-1'")
    with Store(database, now=NOW) as s:
        row = Projection(s).positions().rows[0]
        html = render(Projection(s), BY_KEY["en-vivo"], "posiciones")
    assert row["unrealized_pnl"] == "-21" and "result-negative" in html

    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_position_marks SET book_at=? WHERE paper_id='open-1'",
                  ((NOW - timedelta(hours=1)).isoformat(),))
    with Store(database, now=NOW) as s:
        row = Projection(s).positions().rows[0]
    assert row["unrealized_pnl"] is None and row["freshness"] == "STALE"


def test_open_position_pnl_uses_validated_residual_lot_after_partial_sale(database):
    with sqlite3.connect(database) as c:
        c.executescript("""CREATE TABLE paper_fills(id INTEGER PRIMARY KEY,paper_id TEXT,source TEXT,
            side TEXT,filled_at TEXT,quantity TEXT,price TEXT,costs TEXT,slippage TEXT);
            CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY,paper_id TEXT,entry_cost TEXT,
            gross_pnl TEXT,net_pnl TEXT,net_proceeds TEXT,available_at TEXT,basis TEXT,reason TEXT);""")
        opened = (NOW - timedelta(minutes=10)).isoformat()
        sold = (NOW - timedelta(minutes=5)).isoformat()
        c.execute("UPDATE paper_positions SET opened_at=?,features_json=? WHERE paper_id='open-1'",
                  (opened, '{"contract_cash_multiplier":"2"}'))
        c.execute("UPDATE paper_position_marks SET book_at=?,marked_at=? WHERE paper_id='open-1'", (STAMP, STAMP))
        c.execute("INSERT INTO paper_fills VALUES(1,'open-1','PRODUCTION_PAPER','SELL_SIMULATED',?,'4','102','0.5','0')", (sold,))
        c.execute("INSERT INTO paper_spot_sales VALUES(1,'open-1','0.40','16','15.10','815.50',NULL,'PAPER_CONSERVATIVE_CALENDAR','PARTIAL')")
    with Store(database, now=NOW) as s:
        row = Projection(s).positions().rows[0]
    assert row["quantity"] == "10" and row["remaining_quantity"] == "6"
    assert row["unrealized_pnl"] == "35.40"  # (103 - 100) * 6 * 2 - 0.60

    # A sale whose money does not reconcile cannot silently become a result.
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_spot_sales SET net_pnl='99' WHERE fill_id=1")
    with Store(database, now=NOW) as s:
        assert Projection(s).positions().rows[0]["unrealized_pnl"] is None


def test_canonical_reports_exposes_only_published_paper_action4(database):
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.views_analytics import _action4_card
    target = artifact_root(database) / "reports" / "rc6_action4_auditoria_latest.json"
    target.parent.mkdir(parents=True)
    payload = {"status": "PAPER_READ_ONLY", "generated_at_utc": STAMP,
               "window": {"from_local": STAMP, "to_local": STAMP},
               "origin": {"run_id": "LOCAL_DAILY", "commit": "NOT_AVAILABLE"},
               "separation": {"executed_closed": 2, "opened_simulated": 1, "hold": 5},
               "safety": {"observer_mode": "PRODUCTION_PAPER", "sqlite": "READ_ONLY",
                          "real_orders_sent": 0, "broker_routes_called": False}}
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        html = _action4_card(Projection(s))
    assert "Action 4 · auditoría publicada" in html and "Cierres PAPER" in html
    assert "/api/reports/action4" in html and "LOCAL_DAILY" in html
    payload["safety"]["real_orders_sent"] = 1
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        rejected = _action4_card(Projection(s))
    assert "no cumple el contrato de seguridad PAPER" in rejected and "/api/reports/action4" not in rejected
    payload["safety"]["real_orders_sent"] = False
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        rejected_boolean = _action4_card(Projection(s))
    assert "no cumple el contrato de seguridad PAPER" in rejected_boolean and "/api/reports/action4" not in rejected_boolean


def test_counterfactual_profiles_render_one_decision_table_and_hide_unverified_actions(database):
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.counterfactuals import profile_decisions
    from rc6_trader_dashboard.views_analytics import _profile_decisions_panel
    target = artifact_root(database) / "reports" / "decision_evidence_counterfactual_latest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"compact_projection": True, "read_only": True, "real_orders_authorized": False,
               "generated_at": STAMP, "decisions": [{"decision_key": "fact-1", "symbol": "YPFD",
               "state": "VERIFIED", "factual_decision": "HOLD", "evidence_at": STAMP,
               "profiles": [{"name": "BASELINE_CONSERVATIVE_V1", "state": "VERIFIED", "action": "HOLD", "reason": "factual"},
                            {"name": "SHADOW_BALANCED_V1", "state": "VERIFIED", "action": "CANDIDATE_OPEN", "reason": "score"},
                            {"name": "SHADOW_AGGRESSIVE_V1", "state": "INSUFFICIENT_EVIDENCE", "action": "BUY", "reason": "api_token=private"}]}]}
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        page = profile_decisions(Projection(s))
        html = _profile_decisions_panel(page)
    assert page.total == 1 and page.rows[0]["aggressive"] is None
    soup = BeautifulSoup(html, "html.parser")
    assert [th.get_text(strip=True) for th in soup.select("thead th")] == [
        "Variante", "Decisión ART", "Motor actual", "Agresivo", "Conservador", "Detalle"]
    assert soup.select_one("td[data-label='Motor actual']").get_text(strip=True) == "HOLD"
    assert soup.select_one("td[data-label='Conservador']").get_text(strip=True) == "Sin evaluación independiente"
    assert soup.select_one("td[data-label='Agresivo']").get_text(strip=True) == "Sin evaluación acreditada"
    assert soup.select_one("button.detail-trigger").get_text(strip=True) == "Ver evidencia YPFD · 1"
    assert "Balanceado" in html and "Consideraría abrir" in html and "private" not in html
    assert len(soup.select("table")) == 1 and "Autoridad de entrada" in html
    payload["generated_at"] = (NOW + timedelta(seconds=1)).isoformat()
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        assert profile_decisions(Projection(s)).rows == []


def test_cierre_displays_only_same_day_paper_lessons(database):
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.views_analytics import _action4_card
    target = artifact_root(database) / "reports" / "rc6_action4_auditoria_latest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"status": "PAPER_READ_ONLY", "generated_at_utc": STAMP,
               "window": {"from_local": "2026-10-05T00:00:00-03:00", "to_local": STAMP},
               "safety": {"observer_mode": "PRODUCTION_PAPER", "observer_session_state": "MARKET_CLOSED", "sqlite": "READ_ONLY",
                          "real_orders_sent": 0, "broker_routes_called": False},
               "dashboard_daily_report": {"scope": "ALL_CONTRACT_FAMILIES_PAPER",
                                          "closure_state": "POSTCLOSE_VERIFIED", "periodo": "2026-10-05",
                                          "lessons": ["Cierres simulados: 2", "api_token=private"]}}
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        html = _action4_card(Projection(s))
    assert "Lecciones del cierre · 2026-10-05" in html and "Cierres simulados: 2" in html
    assert "private" not in html
    payload["dashboard_daily_report"]["periodo"] = "2026-10-04"
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        assert "Lecciones del cierre" not in _action4_card(Projection(s))
    payload["dashboard_daily_report"]["periodo"] = "2026-10-05"
    payload["safety"]["observer_session_state"] = "MARKET_OPEN"
    target.write_text(json.dumps(payload))
    with Store(database, now=NOW) as s:
        assert "Lecciones del cierre ·" not in _action4_card(Projection(s))


def test_report_registry_dialog_does_not_invent_instrument_fields(client, database):
    with sqlite3.connect(database) as c:
        c.execute("""CREATE TABLE report_registry(id INTEGER PRIMARY KEY,period_type TEXT,
            period_start TEXT,period_end TEXT,created_at TEXT,state TEXT,pdf_path TEXT)""")
        c.execute("INSERT INTO report_registry VALUES(210,'DIARIO',?,?,?,'VERDE',NULL)",
                  (STAMP, STAMP, STAMP))
    html = client.get("/analitica/reportes?channel=exits").text
    dialog = BeautifulSoup(html, "html.parser").select_one(".terminal-table .row-dialog")
    assert dialog and "Detalle fila 1 · 210" in dialog.get_text()
    for field in ("Ticker", "Familia", "Settlement", "Autoridad de entrada", "Reloj de la fuente"):
        assert field not in dialog.get_text()


def test_counterfactual_channel_does_not_hide_daily_funnel_on_other_tab(client, monkeypatch):
    from rc6_trader_dashboard import views_analytics
    seen = []
    monkeypatch.setattr(views_analytics, "committed_funnel",
                        lambda p: seen.append(dict(p.filters)) or "<div>funnel checked</div>")
    response = client.get("/analitica/cierre-diario?channel=exits")
    assert response.status_code == 200 and "funnel checked" in response.text
    assert seen and "channel" not in seen[-1]
    client.get("/analitica/cierre-diario?channel=UNIVERSE_SHADOW")
    assert seen[-1].get("channel") == "UNIVERSE_SHADOW"


def test_source_scope_score_and_trajectory_semantics(database, monkeypatch):
    # HOLD skipping BUY-only gates is known only when the native gate table
    # is readable and no matching evaluation exists. An absent schema is
    # not evidence of non-evaluation (covered separately below).
    with sqlite3.connect(database) as c:
        c.execute("""CREATE TABLE trade_gate_evaluations(
            id INTEGER PRIMARY KEY AUTOINCREMENT, evaluated_at TEXT NOT NULL,
            decision_key TEXT NOT NULL UNIQUE, symbol TEXT NOT NULL,
            technical_gate TEXT NOT NULL, ai_gate TEXT NOT NULL,
            patrimonial_gate TEXT NOT NULL, final_result TEXT NOT NULL,
            reason TEXT NOT NULL, paper_id TEXT, detail_json TEXT NOT NULL)""")
    root = Path(database).parent
    (root / "iol_shadow_latest.json").write_text(json.dumps({"refreshed_at": STAMP, "cache_state": "LIVE",
        "symbols": [{"state": "LIVE", "source_state": "LIVE_FRESH"},
                    {"state": "CACHE_STALE", "source_state": "EMPTY_UNEXPECTED"}]}))
    (root / "iol_family_reference_latest.json").write_text(json.dumps({"refreshed_at": STAMP,
        "cache_state": "LIVE", "last_known_good_at": STAMP,
        "section_states": {"fci": "LIVE", "fixed_income": "SOURCE_UNAVAILABLE"}}))
    monkeypatch.setenv("POROTA_IOL_SHADOW_CACHE_PATH", str(root / "iol_shadow_latest.json"))
    monkeypatch.setenv("POROTA_IOL_SHADOW_ROOT", str(root))
    with Store(database, now=NOW) as s:
        p = Projection(s)
        assert p.positions().rows[0]["mfe"] == "NO_MEDIDO"
        assert p.positions().rows[0]["mae"] == "NO_MEDIDO"
        assert p.positions().rows[0]["freshness"] == "STALE"
        assert p.positions().rows[0]["executable_mark"] == "NO_VERIFICADO"
        source = p.sources().rows[0]
        assert source["scope"] == "IOL quotes + families (por sección)" and source["state"] == "PARTIAL_LIVE"
        assert source["observed_state"] == "LIVE" and source["freshness"] == "FRESH"
        assert "LIVE=1" in source["data_quality"] and "CACHE_STALE=1" in source["data_quality"]
        assert "fixed_income" in source["detail"] and "source_sync IOL: LIVE_FRESH" in source["detail"]
        decision = p.decisions().rows[0]
        assert decision["reason"] == "LIQUIDITY_BLOCKED"
        assert decision["economics"] == "NOT_EVALUATED" and decision["risk"] == "NOT_EVALUATED"
        assert decision["final"] == "HOLD"  # The recorded PAPER action, not an invented gate result.
        assert decision["score_is_probability"] is False
    assert "badge-hot" in badge("HOT") and "badge-pass" not in badge("HOT")
    assert "badge-pass" not in badge("WARM") and "badge-pass" not in badge("DISCOVERY")
    assert "NO PROBABILIDAD" in metric("Score", "78", kind="score")
    assert freshness(STAMP, NOW) == "FRESH"
    assert freshness("2026-10-05 16:00:00", NOW) == "NO_VERIFICADO"
    assert freshness((NOW + timedelta(seconds=1)).isoformat(), NOW) == "NO_VERIFICADO"


@pytest.mark.parametrize("incomplete_schema", [False, True])
def test_hold_with_unverified_gate_schema_remains_unverified(database, incomplete_schema):
    if incomplete_schema:
        with sqlite3.connect(database) as c:
            c.execute("CREATE TABLE trade_gate_evaluations(decision_key TEXT PRIMARY KEY)")
    with Store(database, now=NOW) as s:
        decision = Projection(s).decisions().rows[0]
    assert decision["reason"] == "LIQUIDITY_BLOCKED"
    assert decision["economics"] == decision["risk"] == "NO_VERIFICADO"
    assert decision["gate_version_state"] == "ESQUEMA_DE_EVALUACION_SIN_ACREDITAR"
    assert decision["final"] == "HOLD"
    assert decision["score_is_probability"] is False


def test_buy_without_gate_remains_unverified(database):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_decisions SET action='BUY' WHERE id=(SELECT MAX(id) FROM paper_decisions)")
    with Store(database, now=NOW) as s:
        decision = Projection(s).decisions().rows[0]
    assert decision["final"] == "BUY"
    assert decision["economics"] == "NO_VERIFICADO"
    assert decision["risk"] == "NO_VERIFICADO"


def test_iol_cache_without_current_receipt_never_becomes_live(database, monkeypatch):
    root = Path(database).parent
    old = (NOW - timedelta(minutes=10)).isoformat()
    (root / "iol_shadow_latest.json").write_text(json.dumps({"refreshed_at": old,
        "cache_state": "LIVE", "symbols": [{"state": "LIVE", "source_state": "LIVE_FRESH"}]}))
    (root / "iol_family_reference_latest.json").write_text(json.dumps({"refreshed_at": old,
        "cache_state": "LIVE", "section_states": {"fci": "LIVE"}}))
    monkeypatch.setenv("POROTA_IOL_SHADOW_CACHE_PATH", str(root / "iol_shadow_latest.json"))
    monkeypatch.setenv("POROTA_IOL_SHADOW_ROOT", str(root))
    with Store(database, now=NOW) as s:
        row = Projection(s).sources().rows[0]
    assert row["observed_state"] == "LIVE" and row["state"] == "STALE"


def coherent_cut():
    ident = "a" * 32
    metadata = {"generation_id": ident, "source_watermark": {"as_of": STAMP}, "configuration_fingerprint": "fixture-config", "as_of": STAMP}
    report = {**metadata, "real_orders_sent": 0, "real_routes": "NOT_CALLED", "engines": {
        "EQUITY_SPOT": {"telemetry": [{"identity": ["T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"],
            "state": "HOT", "rank": 1, "tradeability_score": "80", "strategy": "S1",
            "entry_authority": True, "strategy_source_at": STAMP, "rejection_reason": []}]}}}
    manifest = {**metadata, "sequence": 1}
    pointer = {"generation_id": ident, "sequence": 1, "manifest_sha256": hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()}
    return seal_cut({"pointer": pointer, "manifest": manifest, "report": report, "checkpoint": dict(metadata), "status": dict(metadata)})


def seal_cut(cut):
    cut["manifest"]["files"] = {role: {"payload_digest": hashlib.sha256(json.dumps(cut[role], sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()} for role in ("report", "checkpoint", "status")}
    cut["pointer"]["manifest_sha256"] = hashlib.sha256(json.dumps(cut["manifest"], sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()
    return cut


def paper_cut(*, by_currency=None, blockers=()):
    """Synthetic output of the verified PAPER reader, independent of the SHADOW cut."""
    from rc6_shadow_runtime.selection_measurements import FIELDS

    groups = {currency: {**dict.fromkeys(FIELDS, 0), **values}
              for currency, values in (by_currency or {
                  "ARS": {"evaluated": 1, "eligible": 1, "hot": 1}
              }).items()}
    row = {"identity": ["PAPER01", "ACCIONES", "BYMA", "ARS", "INMEDIATA"],
           "state": "HOT", "rank": 1, "tradeability_score": "80", "strategy": "S1",
           "entry_authority": False, "prospective_hot": True, "strategy_source_at": STAMP,
           "rejection_reason": list(blockers)}
    return {"state": "PAPER_OPERATIONAL_SELECTION", "reason": "PAPER_OPERATIONAL_SELECTION_VERIFIED",
            "pointer": {"generation_id": "b" * 32},
            "manifest": {"configuration_fingerprint": "fixture-paper-config"},
            "report": {"as_of": STAMP, "mode": "PRODUCTION_PAPER", "entry_authority": False,
                       "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                       "engines": {"EQUITY_SPOT": {"telemetry": [row]}, "SCALPING": {"telemetry": []}},
                       "selection_measurements": {"as_of": STAMP, "missing_plans": [], "by_currency": groups}}}


def set_paper_cut(p, cut):
    # Exercise the consumer of a verified reader result, not artifact verification.
    p.__dict__["market_provider"] = "IOL_REST"
    p.__dict__["paper_selection"] = cut


def test_adapter_uses_only_canonical_reader_and_never_promotes_shadow(database):
    calls = []
    cut = coherent_cut()
    def reader(root, **kwargs):
        calls.append((root, kwargs))
        return cut
    with Store(database, now=NOW) as s:
        p = Projection(s, generation_reader=reader)
        set_paper_cut(p, {"state": "NO_VERIFICADO", "reason": "PAPER_SELECTION_NOT_PUBLISHED", "report": {}})
        assert shadow_rows(p, "opportunities").rows == []
        assert shadow_rows(p, "discovery").rows == []
        assert calls == []  # The operational reader must not consult SHADOW.
        assert p.shadow["state"] == "COMMITTED_COHERENT_SHADOW"
        assert shadow_rows(p, "opportunities").rows == []
        set_paper_cut(p, paper_cut())
        page = shadow_rows(p, "opportunities")
        assert [row["symbol"] for row in page.rows] == ["PAPER01"]  # Not T000 from SHADOW.
        assert page.rows[0]["entry_authority"] is False
        assert page.rows[0]["currency"] == "ARS"
        assert shadow_rows(p, "discovery").rows == page.rows
    assert len(calls) == 1 and calls[0][1]["payload_limit"] == generation.PAYLOAD_LIMIT


def test_hot_reason_summary_keeps_all_original_blockers_in_detail(database):
    blockers = ["SCANNER_CAPACITY", "DEPTH_NO_VERIFICADO", "SOURCE_UNAVAILABLE", "SPREAD_NO_VERIFICADO"]
    with Store(database, now=NOW) as s:
        p = Projection(s)
        set_paper_cut(p, paper_cut(blockers=blockers))
        row = shadow_rows(p, "opportunities").rows[0]
    assert row["state"] == "HOT" and row["entry_authority"] is False
    assert row["reason_summary"] == "SCANNER_CAPACITY · DEPTH_NO_VERIFICADO · +2 motivos (ver detalle)"
    assert all(reason in row["reason"] for reason in blockers)


@pytest.mark.parametrize("mutation", ["digest", "manifest_id", "member_id", "watermark", "config", "safety", "sequence", "payload"])
def test_mixed_or_corrupt_generation_fails_closed(mutation, tmp_path):
    cut = coherent_cut()
    if mutation == "digest":
        cut["pointer"]["manifest_sha256"] = "bad"
    elif mutation == "manifest_id":
        cut["manifest"]["generation_id"] = "b" * 32
    elif mutation == "member_id":
        cut["checkpoint"]["generation_id"] = "b" * 32
    elif mutation == "watermark":
        cut["status"]["source_watermark"] = {"as_of": "old"}
    elif mutation == "config":
        cut["status"]["configuration_fingerprint"] = "other"
    elif mutation == "safety":
        cut["report"]["real_orders_sent"] = 1
    elif mutation == "sequence":
        cut["pointer"]["sequence"] = 2
    else:
        cut["report"]["engines"] = {}
    result = generation.read_shadow(tmp_path, lambda root, **kw: cut)
    assert result["state"] == "NO_VERIFICADO"
    assert result["report"] == {}


def test_canonical_reader_rejection_has_no_legacy_fallback(tmp_path):
    (tmp_path / "latest.json").write_text(json.dumps({"HOT": 999}))
    def rejected(*args, **kwargs):
        raise ValueError("SHA_MISMATCH private-token")
    result = generation.read_shadow(tmp_path, rejected)
    assert result["report"] == {} and result["state"] == "NO_VERIFICADO"
    assert "private-token" not in json.dumps(result)


@pytest.mark.parametrize("tab,kind", [("senales", "signals"), ("experimentos", "experiments")])
def test_analytics_reuses_verified_archive_only_for_historical_signal_receipts(database, tab, kind):
    from rc6_trader_dashboard import views_analytics

    cut = coherent_cut()
    cut["report"]["phase"] = "OPEN"
    cut["report"]["entry_signal_lab"] = {
        "as_of": STAMP, "cohort_total": 11, "cohorts": [{"family": "ACCIONES", "currency": "ARS",
            "strategy_id": "S1", "variant": "observada", "observations": 9, "registry_sha256": "b" * 64,
            "auc_modeled_net": "0.99", "depth": "999", "entry_authority": True}],
    }
    seal_cut(cut)
    open_now = NOW
    closed_now = datetime.fromisoformat("2026-10-05T22:00:00+00:00")

    def archived_only(root, *, require_current_status=True, **kwargs):
        if require_current_status:
            raise ValueError("GENERATION_IDLE_MARKET_CLOSED")
        return cut

    with Store(database, now=open_now) as store:
        fresh = Projection(store, generation_reader=lambda *_, **__: cut)
        page = shadow_rows(fresh, kind)
        assert page.rows[0]["cut_state"] == "COMMITTED_COHERENT_SHADOW" and "corte vigente" in page.source
    with Store(database, now=closed_now) as store:
        projection = Projection(store, generation_reader=archived_only)
        page = shadow_rows(projection, kind)
        assert len(page.rows) == 1 and "Mercado cerrado" in page.source
        assert "Cohortes del corte: 1/11" in page.reason
        assert page.as_of == STAMP and page.rows[0]["entry_authority"] is False
        assert page.rows[0]["cut_state"] == "HISTORICAL_COHERENT_SHADOW"
        assert page.rows[0]["state"] == "NO_VERIFICADO" and page.rows[0].get("depth") is None
        assert shadow_rows(projection, "opportunities").rows == []
        assert shadow_rows(projection, "capacity").rows == []
        rendered = views_analytics.render(projection, BY_KEY["analitica"], tab)
        assert "Mercado cerrado · corte histórico" in rendered and "05/10 13:00:00 ART" in rendered
        assert "0.99" not in rendered and "999" not in rendered
    cut["report"]["entry_signal_lab"]["cohorts"][0]["observations"] = 1000
    with Store(database, now=closed_now) as store:
        rejected = shadow_rows(Projection(store, generation_reader=archived_only), kind)
        assert not rejected.rows and rejected.state == "NO_VERIFICADO"
        assert "rechazó la generación SHADOW" in rejected.reason
        unavailable = shadow_rows(Projection(store, generation_reader=lambda *_a, **_k: {}), kind)
        assert not unavailable.rows and "Sin publicación verificable" in unavailable.reason


@pytest.mark.parametrize("declared, published, valid", [
    (0, [], True),
    (1, [], False),
    (1, None, False),
    (1, [None], False),
    (0, [{"strategy_id": "S1"}], False),
    (False, [], False),
])
def test_signal_lab_distinguishes_zero_measured_cohorts_from_unpublished_rows(database, declared, published, valid):
    from rc6_trader_dashboard import views_analytics

    # Reproduce the #128 denominator at the exact archived lab clock.
    stamp = "2026-12-09T04:05:40.021972+00:00"
    now = datetime.fromisoformat("2026-12-09T04:09:12.706720+00:00")
    cut = coherent_cut()
    for role in ("report", "manifest", "checkpoint", "status"):
        cut[role].update(as_of=stamp, source_watermark={"as_of": stamp})
    lab = {"as_of": stamp, "cohort_total": declared, "native_decisions_observed": 12880}
    if published is not None:
        lab["cohorts"] = published
    cut["report"]["entry_signal_lab"] = lab
    seal_cut(cut)

    def archived_only(root, *, require_current_status=True, **kwargs):
        if require_current_status:
            raise ValueError("GENERATION_IDLE_MARKET_CLOSED")
        return cut

    with Store(database, now=now) as store:
        projection = Projection(store, generation_reader=archived_only)
        for tab, kind in (("senales", "signals"), ("experimentos", "experiments")):
            page = shadow_rows(projection, kind)
            assert page.as_of == stamp and "corte histórico" in page.source
            if valid:
                assert (page.state, page.total, page.rows) == ("AVAILABLE", 0, [])
                html = views_analytics.render(projection, BY_KEY["analitica"], tab)
                assert "cero cohortes con medición" in html and "12880 decisiones nativas" in html
                assert "libro posterior válido" in html and "Faltan las filas" not in html
            else:
                assert (page.state, page.total, page.rows) == ("NO_VERIFICADO", None, [])
                assert "cero cohortes con medición" not in page.empty_message


def test_funnel_uses_one_paper_cohort_not_current_ready_or_other_currency(database):
    shadow = coherent_cut()
    shadow["report"]["operational_funnel"] = {"as_of": STAMP, "by_currency_channel": [
        {"currency": "ARS", "channel": "NATIVE_FACTUAL", "stages": {"HOT": 99, "PAPER_OPENED": 99}}]}
    seal_cut(shadow)
    paper = paper_cut(by_currency={
        "ARS": {"evaluated": 3, "eligible": 2, "tradeable": 1, "hot": 1},
        "USD": {"evaluated": 99, "eligible": 99, "tradeable": 99, "hot": 99}})
    with Store(database, now=NOW) as s:
        p = Projection(s, generation_reader=lambda *args, **kwargs: shadow)
        set_paper_cut(p, paper)
        html = committed_funnel(p)
        assert {key: p.counts()[key] for key in ("ELIGIBLE", "TRADEABLE", "HOT")} == {
            "ELIGIBLE": 2, "TRADEABLE": 1, "HOT": 1}
        assert p.counts()["READY"] == 25 and "PAPER" not in p.counts()
        selected = Projection(s, {"currency": "USD", "channel": "PAPER_OPERATIONAL_SELECTION"},
                              generation_reader=lambda *args, **kwargs: shadow)
        set_paper_cut(selected, paper)
        assert selected.counts()["ELIGIBLE"] == 99
        rejected = Projection(s, {"currency": "USD", "channel": "SHADOW"},
                              generation_reader=lambda *args, **kwargs: shadow)
        set_paper_cut(rejected, paper)
        assert "ELIGIBLE" not in rejected.counts()
        assert "sin cohorte PAPER para el canal solicitado" in committed_funnel(rejected)
    assert "ARS · selección operativa PAPER en rueda" in html
    assert "3 variantes distintas evaluadas" in html
    assert "99 variantes distintas evaluadas" not in html and "25 variantes distintas evaluadas" not in html
    cards = {card.h2.get_text(): card.select_one(".metric-value").get_text()
             for card in BeautifulSoup(html, "html.parser").select(".metric-card")}
    assert cards["Elegibles por estrategia"] == "2" and cards["HOT prospectivos"] == "1"
    assert "99" not in cards.values() and "25" not in cards.values()


def test_universe_cards_read_the_actual_paper_cohort_schema(database):
    from rc6_trader_dashboard.views_universe import render
    shadow = coherent_cut()
    shadow["report"]["operational_funnel"] = {"as_of": STAMP, "by_currency_channel": [
        {"currency": "ARS", "channel": "NATIVE_FACTUAL", "stages": {"SIGNAL_EVALUATED": 999}},
        {"currency": "ARS", "channel": "SHADOW_ENTRY_EXPERIMENT", "stages": {"SIGNAL_CANDIDATE": 999}},
        {"currency": "ARS", "channel": "UNIVERSE_SHADOW", "stages": {
            "CATALOG_READY": 999, "STRATEGY_ELIGIBLE": 999, "DISCOVERY_TOUCHED": 999}}]}
    seal_cut(shadow)
    paper = paper_cut(by_currency={
        "ARS": {"evaluated": 11530, "eligible": 1070, "signal_evaluated": 584, "signals": 374},
        "USD": {"evaluated": 30, "eligible": 30}})
    with Store(database, now=NOW) as store:
        p = Projection(store, generation_reader=lambda *args, **kwargs: shadow)
        set_paper_cut(p, paper)
        assert p.counts()["SIGNAL"] == 374 and p.counts()["SIGNAL_EVALUATED"] == 584
        html = render(p, BY_KEY["universo"], "resumen")
        assert p.filters["channel"] == "PAPER_OPERATIONAL_SELECTION"
        assert p.counts()["ELIGIBLE"] == 1070 and p.counts()["TRADEABLE"] == 0
        assert "1.070" in html and "ARS · selección operativa PAPER en rueda" in html
        cards = {card.h2.get_text(): card.select_one(".metric-value").get_text()
                 for card in BeautifulSoup(html, "html.parser").select(".metric-card")}
        assert cards["Con filtros de mercado cumplidos"] == "0"
        assert cards["Elegibles por estrategia"] == "1.070"
        assert cards["Aptas según el registro original de catálogo"] == "25"
        assert "999" not in cards.values()
        assert "Inventario y aptitud de catálogo por familia" in html
        assert "<dt>Ticker</dt>" not in html and "<dt>Settlement</dt>" not in html
        unknown = Projection(store, {"currency": "USD", "channel": "NATIVE_FACTUAL"},
                             generation_reader=lambda *args, **kwargs: shadow)
        set_paper_cut(unknown, paper)
        assert "ELIGIBLE" not in unknown.counts()
        missing = Projection(store, {"currency": "USD_CCL"})
        set_paper_cut(missing, paper)
        assert missing.counts()["ELIGIBLE"] is None


def test_read_only_snapshot_parameterization_and_large_catalog(database):
    with sqlite3.connect(database) as c:
        c.executemany("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,'AVAILABLE','EQUITY','{}')", (
            (f"L{i:05d}", "ACCIONES", "BYMA", "ARS", "INMEDIATA", "synthetic", STAMP) for i in range(12000)))
        c.executemany("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            (i, "PPI", STAMP, "L00000", "ACCIONES", "BYMA", "ARS", "INMEDIATA", "10", "9", "11", "100", "100", STAMP, STAMP, STAMP) for i in range(60000)))
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    statements = []
    start = perf_counter()
    with Store(database, now=NOW, trace=statements.append) as s:
        p = Projection(s)
        result = p.catalog()
        assert len(result.rows) == 10 and result.total == 12025
        assert len(Projection(s, {"q": "' OR 1=1 --"}).catalog().rows) == 0
        with pytest.raises(sqlite3.OperationalError):
            s.connection.execute("DELETE FROM financial_instrument_catalog")
        assert s.query_count < 20
    assert perf_counter() - start < 3
    rendered, headers = build_page("/instrumentos", {}, database)
    assert len(BeautifulSoup(rendered, "html.parser").select("tr[data-row]")) == 10
    assert int(headers["X-Porota-Read-Queries"]) < 20
    assert len(rendered) < 180000
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert not any("quick_check" in query.lower() for query in statements)
    assert any("LIMIT 10 OFFSET 0" in query for query in statements)
    assert not any("SELECT *" in query.upper() for query in statements)


def test_exact_quote_and_contract_do_not_cross_currencies(database):
    with sqlite3.connect(database) as c:
        for i, currency, bid in ((1, "ARS", "10"), (2, "USD", "999")):
            c.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (i,"PPI",STAMP,"T000","ACCIONES","BYMA",currency,"INMEDIATA","10",bid,"11","1","1",STAMP,STAMP,STAMP))
            c.execute("INSERT INTO contract_evidence_v2_current VALUES('ACCIONES','T000','BYMA',?,'INMEDIATA','PPI',?,?,?)", (currency,i,str(i),STAMP))
            c.execute("INSERT INTO contract_evidence_v2_snapshots VALUES(?,'ACCIONES','T000','BYMA',?,'INMEDIATA','PPI',?,?,'{}')", (i,currency,STAMP,str(i)))
        c.execute("ALTER TABLE market_snapshots ADD COLUMN opening_block_reason TEXT")
        c.execute("UPDATE market_snapshots SET opening_block_reason='IOL_EXIT_OBSERVATION_ONLY' WHERE currency='ARS'")
    key = json.dumps(["T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"])
    with Store(database, now=NOW) as s:
        p = Projection(s, {"identity": key})
        assert instrument_market(p).rows[0]["bid"] == "10"
        assert instrument_market(p).rows[0]["observation_purpose"] == "Libro para EXIT"
        assert len(contracts(p).rows) == 1 and contracts(p).rows[0]["currency"] == "ARS"


def test_evidence_size_limit_xss_safe_logs_and_identity_deep_links(database, client, monkeypatch):
    with sqlite3.connect(database) as c:
        c.execute("UPDATE financial_instrument_catalog SET description='<script>bad()</script>',metadata_json=? WHERE ticker='T000'", ("x" * 40000,))
    result = client.get("/instrumentos?q=T000")
    assert "<script>bad()" not in result.text and "&lt;script&gt;bad()" in result.text
    key = json.dumps(["T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"])
    page = client.get("/instrumentos/ficha", params={"identity": key})
    soup = BeautifulSoup(page.text, "html.parser")
    assert all("identity=" in link["href"] for link in soup.select("nav.subnav a"))
    root = database.parent
    (root / "oversize.json").write_bytes(b"x" * (1024 * 1024 + 1))
    (root / "logs").mkdir()
    monkeypatch.setenv("POROTA_SHARED_LOG_DIR", str(root / "logs"))
    (root / "logs" / "observer.log").write_text("token=never-render authorization=private cookie=opaque account_id=12345\n")
    with Store(database, now=NOW) as s:
        p = Projection(s)
        assert p.bounded_file("oversize.json")[1] == "EVIDENCE_SIZE_LIMIT"
        body = logs(p).rows[0]["line"]
        assert "never-render" not in body and "12345" not in body and "[REDACTED]" in body
    assert "never-render" not in client.get("/api/trader/logs/download").text


def test_package_contains_no_order_provider_network_or_mutation_code():
    forbidden = {"requests", "httpx", "aiohttp", "subprocess", "ppi_client", "be_paper_engine", "bd_ppi_readonly_guard"}
    root = Path(__file__).parents[1] / "rc6_trader_dashboard"
    assert root.is_dir(), "Dashboard package root not found; safety scan cannot be skipped"
    paths = tuple(root.glob("*.py"))
    assert paths, "Dashboard Python safety scan must inspect at least one module"
    for path in paths:
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] in forbidden for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] not in forbidden
    from rc6_trader_dashboard.design_system import SCRIPT, CSS
    assert "document.activeElement" in SCRIPT and "details[open]" in SCRIPT and "interacting()" in SCRIPT
    assert "let auto = false" in SCRIPT
    assert "focus({preventScroll:true})" in SCRIPT and "window.scrollTo(x,y)" in SCRIPT
    assert "prefers-reduced-motion" in CSS
    assert "@media(max-width:1024px)" in CSS and "@media(max-width:600px)" in CSS


def test_derived_metrics_require_fresh_validated_provenance(database):
    metadata = {"iv": "99", "yield": "88", "greeks": {"delta": "9"},
                "metric_provenance": {"yield": {"validated": True, "source": "PPI", "as_of": STAMP}}}
    with sqlite3.connect(database) as c:
        c.execute("UPDATE financial_instrument_catalog SET metadata_json=? WHERE ticker='T000'", (json.dumps(metadata),))
    with Store(database, now=NOW) as s:
        row = Projection(s, {"q": "T000"}).catalog().rows[0]
    assert row["metadata"]["yield"] == "88"
    assert "iv" not in row["metadata"] and "greeks" not in row["metadata"]


@pytest.mark.parametrize("provenance,allowed", [
    ({}, False),
    ({"validated": True, "source": "PPI", "as_of": "2026-09-01T12:00:00+00:00"}, False),
    ({"validated": True, "source": "PPI", "as_of": "2099-01-01T12:00:00+00:00"}, False),
    ({"validated": True, "as_of": STAMP}, False),
    ({"validated": True, "source": "PPI", "as_of": STAMP}, True),
])
def test_digest_valid_contract_does_not_validate_derived_metrics(database, provenance, allowed):
    payload = {"state": "AVAILABLE", "strike": "100", "iv": "99", "greeks": {"delta": "9"},
               "metric_provenance": {"iv": provenance, "greeks": provenance}}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    with sqlite3.connect(database) as c:
        c.execute("INSERT INTO contract_evidence_v2_current VALUES('ACCIONES','T000','BYMA','ARS','INMEDIATA','PPI',1,?,?)", (digest, STAMP))
        c.execute("INSERT INTO contract_evidence_v2_snapshots VALUES(1,'ACCIONES','T000','BYMA','ARS','INMEDIATA','PPI',?,?,?)", (STAMP, digest, encoded.decode()))
    key = json.dumps(["T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"])
    with Store(database, now=NOW) as s:
        row = contracts(Projection(s, {"identity": key})).rows[0]
    assert row["reason"] == "DIGEST_VERIFIED_SOURCE_EVIDENCE"
    assert row["contract"]["strike"] == "100"
    for name in ("iv", "greeks"):
        assert (name in row["contract"]) is allowed
        assert (name in row["metadata"]) is allowed


def test_external_canonical_history_is_read_only_and_cannot_change_ready(database, tmp_path, monkeypatch):
    history = tmp_path / "market_history.db"
    with sqlite3.connect(history) as c:
        c.execute("CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,settlement TEXT,currency TEXT,price_basis TEXT,adjustment_basis TEXT,date TEXT,observed_at TEXT,source TEXT,quality_state TEXT)")
        c.executemany("INSERT INTO history_canonical_v2 VALUES('T000','ACCIONES','BYMA','INMEDIATA','ARS','RAW','RAW_NO_ADJUSTMENT',?,?, 'PPI','FULL_OHLC')", ((f"2026-09-{i:02d}", STAMP) for i in range(1, 10)))
    monkeypatch.setenv("HIST_DB_PATH", str(history))
    before = hashlib.sha256(history.read_bytes()).hexdigest()
    with Store(database, now=NOW) as s:
        p = Projection(s)
        assert p.history().rows[0]["row_count"] == 9
        assert p.counts()["READY"] == 25
    assert hashlib.sha256(history.read_bytes()).hexdigest() == before


def test_detail_names_unique_and_keys_survive_metric_change():
    data = Page("fixture", [{"currency": "ARS", "strategy": "S1", "net_pnl": "1"}, {"currency": "ARS", "strategy": "S2", "net_pnl": "2"}], 2, "AVAILABLE")
    columns = fields("currency|Moneda;strategy|Estrategia;net_pnl|Neto|money")
    first = BeautifulSoup(table(data, "Result", columns), "html.parser")
    data.rows[0]["net_pnl"] = "12"
    second = BeautifulSoup(table(data, "Result", columns), "html.parser")
    names = [x.get_text() for x in first.select(".detail-trigger")]
    assert len(names) == len(set(names))
    assert first.select_one(".row-dialog")["id"] == second.select_one(".row-dialog")["id"]
    assert first.select("details") == []
    assert len(first.select("dialog.row-dialog")) == 3  # two rows and reading status
    assert first.select(".detail-trigger")[-1].get_text() == "Estado de lectura"
    for trigger in first.select(".detail-trigger"):
        dialog = first.find(id=trigger["aria-controls"])
        assert dialog and dialog.name == "dialog" and dialog["aria-labelledby"]


def test_scalar_diagnostic_secrets_and_invalid_amounts_do_not_leak():
    sample = Page("fixture", [{"component": "IOL", "detail": "authorization=example-private-value",
                               "amount": "not-a-number"}], 1, "AVAILABLE")
    html = table(sample, "Reader", fields("component|Fuente;amount|Monto|money"), fields("detail|Diagnóstico"))
    assert "example-private-value" not in html
    assert "[REDACTED] sensitive detail" in html
    assert "not-a-number" not in html and "no es un número finito válido" in html


def test_cauciones_have_visible_navigation_and_separate_paper_decisions(client, database):
    placements = client.get("/trading/cauciones")
    assert placements.status_code == 200
    page = BeautifulSoup(placements.text, "html.parser")
    assert page.select_one("#terminal-content")["data-view"] == "trading/cauciones"
    assert page.select_one(".subnav a[aria-current=page]").get_text() == "Cauciones"
    assert len(page.select(".terminal-table")) == 1
    assert "CAU-PAPER-1" in placements.text
    assert "Cash sweep cauciones" in placements.text and "WAITING_WINDOW" in placements.text
    # The fixture deliberately has no request fingerprint or verified cost
    # authority. Show the ledger identity/status but suppress every economic
    # amount until its all-or-none proof is valid.
    assert "CAUCION_COST_PROVENANCE_NOT_VERIFIED" in placements.text
    assert "12,50 %" not in placements.text and "6,25" not in placements.text
    with Store(database, now=NOW) as store:
        unverified = Projection(store).cauciones()
    assert unverified.state == "NO_VERIFICADO"
    assert unverified.rows[0]["paper_id"] == "CAU-PAPER-1"
    assert unverified.rows[0]["status"] == "OPEN"
    assert not any(key in unverified.rows[0] for key in (
        "principal", "annual_rate_fraction", "gross_interest", "total_fees",
        "net_interest", "terms_json"))
    assert "sensitive-value" not in placements.text
    decisions = client.get("/trading/cauciones?caucion_view=decisiones")
    assert decisions.status_code == 200
    assert "NO_ELIGIBLE_OFFER" in decisions.text
    assert "HOLD" in decisions.text and "PLACED_SIMULATED" in decisions.text
    assert len(BeautifulSoup(decisions.text, "html.parser").select(".terminal-table")) == 1
    assert "Fuente operativa no acreditada; el registro de origen no autoriza entradas PAPER." in decisions.text


def test_caucion_decisions_show_hold_attempts_and_preserve_legacy_history(client, database):
    with sqlite3.connect(database) as connection:
        connection.execute("""CREATE TABLE paper_caucion_cash_sweep_attempts(
            attempt_id TEXT PRIMARY KEY,request_id TEXT,evaluated_at TEXT,evidence_hash TEXT,
            status TEXT,code TEXT,result_json TEXT)""")
        hold = "IOL_REPO_NO_BOOK_FOR_VERIFIED_TERMS"
        placed = {"allocation": {"paper_id": "CAU-PAPER-1", "selected": {"principal": "100000"}}}
        connection.executemany("INSERT INTO paper_caucion_cash_sweep_attempts VALUES(?,?,?,?,?,?,?)", [
            ("a-hold", "today", STAMP, "", "HOLD", hold, json.dumps({"offer_rejections": [hold]})),
            ("a-placement", "req-1", STAMP, "", "PLACED_SIMULATED", "CANDIDATE_SELECTED", json.dumps(placed)),
        ])
    with Store(database, now=NOW) as store:
        page = Projection(store).cauciones(decisions=True)
    assert page.state == "AVAILABLE" and page.total == 3
    assert {item["request_id"] for item in page.rows} == {"req-1", "req-hold", "today"}
    decisions = client.get("/trading/cauciones?caucion_view=decisiones")
    assert decisions.status_code == 200
    assert "IOL confirmó los plazos" in decisions.text and hold in decisions.text
    assert "NO_ELIGIBLE_OFFER" in decisions.text


def test_home_close_card_uses_the_audited_paper_clock():
    from rc6_trader_dashboard.views_home import paper_close_card

    before = paper_close_card(datetime.fromisoformat("2026-12-09T16:35:00-03:00"))
    assert "0 h 25 min" in before and "17:00" in before
    assert "Cierre de rueda spot BYMA (PAPER)" in before and "otras familias" in before
    closed = paper_close_card(datetime.fromisoformat("2026-12-09T17:00:00-03:00"))
    assert "Rueda spot PAPER cerrada" in closed and "17:00" in closed
    assert "Cierre de rueda spot BYMA (PAPER)" in closed and "otras familias" in closed
    holiday = paper_close_card(datetime.fromisoformat("2026-12-08T16:35:00-03:00"))
    assert "Sin rueda" in holiday and "17:00" not in holiday
    assert "spot BYMA" in holiday and "otras familias" in holiday


def test_caucion_fingerprint_is_in_approved_ro_projection_and_valid_costs_render(client, database):
    # A valid modern PAPER position exercises the projection's named-column
    # allowlist. Without request_fingerprint, validate_position rejects it
    # despite a correct ledger row and the dashboard falsely hides the cut.
    terms = json.dumps({
        "instrument_id": "CAU:ARS:1D", "currency": "ARS",
        "annual_rate_fraction": "0.125", "start_date": "2026-10-05",
        "maturity_at": (NOW + timedelta(days=1)).isoformat(),
        "quoted_at": (NOW - timedelta(minutes=1)).isoformat(),
        "available_principal": "100000", "minimum_principal": "1000",
        "principal_step": "1000", "day_count_basis": 365,
        "fee_payment": "MATURITY", "metadata_source": "PPI_PRIMARY_TEST_CONTRACT",
    }, sort_keys=True)
    digest = hashlib.sha256((terms + "|100000").encode()).hexdigest()
    with sqlite3.connect(database) as db:
        db.execute("ALTER TABLE paper_cauciones ADD COLUMN request_fingerprint TEXT")
        db.execute("""UPDATE paper_cauciones SET request_fingerprint=?,source='PRODUCTION_PAPER',
                   gross_interest='34.25',fee_payment='MATURITY',terms_json=?
                   WHERE paper_id='CAU-PAPER-1'""", (digest, terms))
    with Store(database, now=NOW) as store:
        page = Projection(store).cauciones()
    assert page.state == "AVAILABLE" and page.rows[0]["paper_id"] == "CAU-PAPER-1"
    assert page.rows[0]["request_fingerprint"] == digest
    assert page.rows[0]["net_interest"] == "33.00"
    assert page.rows[0]["broker_account_fees_verified"] is not True
    response = client.get("/trading/cauciones")
    assert response.status_code == 200
    assert "CAU-PAPER-1" in response.text and "12,50 %" in response.text
    assert "sensitive-value" not in response.text


def test_equity_read_interruption_is_not_reported_as_empty_ledger(database):
    with Store(database, now=NOW) as store:
        store.columns("paper_equity_by_currency")
        store.columns("paper_valuation_quality")
        store.connection.set_progress_handler(lambda: 1, 1)
        page = Projection(store).balances()
    assert page.state == "NO_VERIFICADO"
    assert page.rows == [] and page.reason == "CURRENCY_LEDGER_READ_ERROR"


def test_other_aggregates_fail_closed_on_interrupted_reads(database):
    with Store(database, now=NOW) as store:
        for table in ("paper_positions", "candidate_identity_v2", "paper_decisions"):
            store.columns(table)
        store.connection.set_progress_handler(lambda: 1, 1)
        projection = Projection(store)
        assert projection.performance().reason == "PERFORMANCE_READ_ERROR"
        assert family_summary(projection).reason == "FAMILY_SUMMARY_READ_ERROR"
        assert projection.decisions().state == "NO_VERIFICADO"


@pytest.mark.parametrize("allowed", [True, False])
def test_home_reports_the_authoritative_paper_admission_clock_and_reason(client, monkeypatch, allowed):
    import rc6_paper_admission_gate as gate

    receipt = NOW.replace(hour=13, minute=20, second=24)

    def check_admission(*, now):
        if allowed:
            return gate.PaperAdmissionCheck(True, "PREOPEN_GREEN_RELEASE_PAPER_ZERO", "T_MINUS_10", receipt)
        return gate.PaperAdmissionCheck(False, "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID", t10_state="T10_ABSENT")

    monkeypatch.setattr(gate, "paper_admission_check", check_admission)
    response = client.get("/")
    assert response.status_code == 200
    cards = BeautifulSoup(response.text, "html.parser").select(".metric-card")
    card = next(card for card in cards if card.h2.get_text() == "Admisión PAPER de rueda")
    text = card.get_text(" ", strip=True)
    assert card.select_one(".badge")["data-status"] == ("GO" if allowed else "HOLD")
    if allowed:
        assert "Recibo T−10 · 05/10 10:20:24 ART" in text
        assert "Preapertura vigente para el release instalado" in text
    else:
        assert "Evaluado" in text and "ART" in text
        assert "Falta el recibo T−10 de hoy" in text
        assert "PAPER_PREOPEN_RELEASE_REVALIDATION_INVALID" in text


def test_home_does_not_call_failed_performance_read_an_empty_day(client, monkeypatch):
    from rc6_trader_dashboard.views_home import preview
    from rc6_trader_dashboard.components import timeline
    assert "Sin registros en este scope (0)" in preview(Page("paper_positions", [], 0, "AVAILABLE"), "Posiciones", "/en-vivo/posiciones")
    assert "NO_VERIFICADO" not in timeline([], verified_empty=True)
    assert "Falta una generación SHADOW comprometida" in timeline([])
    failed = Page("paper_positions", reason="PERFORMANCE_READ_ERROR")
    assert "PERFORMANCE_READ_ERROR" in preview(failed, "Posiciones", "/en-vivo/posiciones")
    monkeypatch.setattr(Projection, "performance", lambda self, today=False: failed)
    response = client.get("/")
    assert response.status_code == 200
    assert "PERFORMANCE_READ_ERROR" in response.text
    assert "Sin cierres medidos en este scope" not in response.text


def test_system_health_and_integrations_keep_distinct_authorities(client, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    health = client.get("/sistema/salud")
    sources = client.get("/sistema/integraciones")
    assert "Salud de runtime y workers" in health.text
    assert "Contador factual; desconocido no equivale a cero" in health.text
    assert "Salud de integración" in sources.text
    assert "Salud de integración" not in health.text
    workers = client.get("/sistema/workers")
    assert "Cauciones · cash sweep" in workers.text and "WINDOW_NOT_OPEN" in workers.text
    source_rows = BeautifulSoup(sources.text, "html.parser").select(".terminal-table tr[data-row]")
    assert len(source_rows) <= 10
    assert "IOL · caché de referencia" in source_rows[0].get_text()
    assert "REFERENCE / OBSERVE_ONLY" in source_rows[0].get_text()
    assert "SOURCE_UNAVAILABLE" in source_rows[0].get_text()
    assert "source_sync IOL: LIVE_FRESH" in sources.text  # Scoped diagnostic, not live authority.


def test_json_detail_redacts_secrets_and_reader_root_matches_canonical_default(database):
    calls = []
    def reader(root, **kwargs):
        calls.append(str(root))
        return coherent_cut()
    with Store(database, now=NOW) as s:
        Projection(s, generation_reader=reader).shadow
    from cg_paper_workspace import artifact_root
    assert calls == [str(artifact_root(database) / "dynamic-shadow")]
    page = Page("fixture", [{"features": {"api_key": "do-not-display", "account_id": "private-account", "spread": "0.1"}}], 1, "AVAILABLE")
    html = table(page, "Detail", fields("features|Evidencia"))
    assert "do-not-display" not in html and "private-account" not in html
    assert "[REDACTED]" in html and "spread" in html


def test_fresh_or_stale_shadow_cannot_populate_live_cards_or_tables(database):
    from rc6_trader_dashboard.views_home import attention
    shadow = coherent_cut()
    shadow["report"]["operational_funnel"] = {"counts": {"HOT": 99, "SIGNAL": 99}}
    seal_cut(shadow)
    paper = paper_cut(by_currency={"ARS": {"evaluated": 3, "hot": 3, "signal_evaluated": 1, "signals": 1}})
    with Store(database, now=NOW) as store:
        fresh = Projection(store, generation_reader=lambda root, **kwargs: shadow)
        set_paper_cut(fresh, {"state": "NO_VERIFICADO", "reason": "PAPER_SELECTION_NOT_PUBLISHED", "report": {}})
        assert fresh.shadow_fresh
        assert fresh.counts()["HOT"] is None and fresh.counts()["SIGNAL"] is None
        assert shadow_rows(fresh, "opportunities").rows == []
        set_paper_cut(fresh, paper)
        assert fresh.counts()["HOT"] == 3 and fresh.counts()["SIGNAL"] == 1
        assert [row["symbol"] for row in shadow_rows(fresh, "opportunities").rows] == ["PAPER01"]
    with Store(database, now=NOW + timedelta(minutes=1)) as store:
        stale = Projection(store, generation_reader=lambda root, **kwargs: shadow)
        set_paper_cut(stale, {"state": "NO_VERIFICADO", "reason": "PAPER_SELECTION_STALE", "report": {}})
        assert stale.shadow["state"] == "COMMITTED_COHERENT_SHADOW"
        assert not stale.shadow_fresh
        assert stale.counts()["HOT"] is None and stale.counts()["SIGNAL"] is None
        page = shadow_rows(stale, "opportunities")
        assert page.rows == [] and page.reason == "PAPER_SELECTION_STALE"
        assert stale.selection_due
        alert_html, count = attention(stale, Page("paper_positions"))
        assert count > 0 and "Selección operativa PAPER sin corte vigente" in alert_html
        assert "SHADOW sin corte" not in alert_html


def test_equity_latest_index_migrates_existing_history_without_changing_currency_cut(tmp_path):
    from bt_caucion_paper import init_schema
    path = tmp_path / "existing-paper.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT);
            CREATE TABLE paper_equity_by_currency(
              id INTEGER PRIMARY KEY AUTOINCREMENT,measured_at TEXT NOT NULL,
              currency TEXT NOT NULL,cash TEXT NOT NULL,exposure TEXT NOT NULL,
              pending_proceeds TEXT NOT NULL,caucion_principal TEXT NOT NULL,
              caucion_accrued TEXT NOT NULL,unrealized_pnl TEXT NOT NULL,
              realized_pnl TEXT NOT NULL,equity TEXT NOT NULL);
        """)
        conn.executemany(
            "INSERT INTO paper_equity_by_currency VALUES(NULL,?,?,?,?,?,?,?,?,?,?)",
            ((STAMP, ("ARS", "USD", "USD_MEP", "USD_CCL")[i % 4],
              *(str(i) for _ in range(8))) for i in range(4000)))
    class ExistingStore:
        def connect(self):
            conn = sqlite3.connect(path)
            conn.row_factory = sqlite3.Row
            return conn
    init_schema(ExistingStore())
    query = """SELECT e.id,e.currency,e.equity FROM paper_equity_by_currency e
        JOIN (SELECT currency,MAX(id) id FROM paper_equity_by_currency
        GROUP BY currency) latest ON latest.id=e.id ORDER BY e.currency LIMIT 10"""
    with sqlite3.connect(path) as conn:
        rows = conn.execute(query).fetchall()
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + query)]
        assert rows == [(3997, "ARS", "3996"), (3998, "USD", "3997"),
                        (4000, "USD_CCL", "3999"), (3999, "USD_MEP", "3998")]
        assert any("USING COVERING INDEX idx_paper_equity_currency_latest" in line for line in plan)
        assert not any("USE TEMP B-TREE FOR GROUP BY" in line for line in plan)
    init_schema(ExistingStore())  # Idempotent on an existing PAPER history.


def test_connector_states_distinguish_observed_record_from_expected_cadence(database):
    with sqlite3.connect(database) as conn:
        checks = (
            ("BYMA_WEB", "VERDE", NOW - timedelta(hours=4)),
            ("BYMA_INSTRUMENTS_API", "GRIS", NOW - timedelta(hours=4)),
            ("PPI_PRODUCTION_CATALOG", "AMARILLO", NOW - timedelta(hours=25)),
            ("PPI_PRODUCTION_AUTH", "VERDE", NOW - timedelta(hours=6)),
            ("GEMINI_DECISION", "VERDE", NOW - timedelta(days=47)),
        )
        conn.executemany("INSERT INTO api_health VALUES(?,?,'',?,?,?)",
                         ((name, state, stamp.isoformat(), stamp.isoformat(), name)
                          for name, state, stamp in checks))
    with Store(database, now=NOW) as store:
        rows = {row["component"]: row for row in Projection(store).sources().rows}
    assert rows["BYMA_WEB"]["state"] == "VERDE"
    assert rows["BYMA_WEB"]["freshness"] == "FRESH"
    assert rows["BYMA_INSTRUMENTS_API"]["state"] == "GRIS"
    assert rows["PPI_PRODUCTION_CATALOG"]["state"] == "AMARILLO"
    assert rows["PPI_PRODUCTION_AUTH"]["state"] == "VERDE"
    assert rows["PPI_PRODUCTION_AUTH"]["cadence"] == "OBSERVER_SESSION"
    assert rows["GEMINI_DECISION"]["state"] == "NO_VERIFICADO"
    assert rows["GEMINI_DECISION"]["observed_state"] == "VERDE"
    with sqlite3.connect(database) as conn:
        conn.execute("UPDATE api_health SET checked_at=? WHERE component='PPI_PRODUCTION_CATALOG'",
                     ((NOW - timedelta(hours=40)).isoformat(),))
        conn.execute("UPDATE observer_state SET heartbeat_at=? WHERE id=1",
                     ((NOW - timedelta(minutes=4)).isoformat(),))
    with Store(database, now=NOW) as store:
        rows = {row["component"]: row for row in Projection(store).sources().rows}
    assert rows["PPI_PRODUCTION_CATALOG"]["state"] == "NO_VERIFICADO"
    assert rows["PPI_PRODUCTION_CATALOG"]["observed_state"] == "AMARILLO"
    assert rows["PPI_PRODUCTION_AUTH"]["state"] == "NO_VERIFICADO"


def test_home_attention_keeps_paper_and_primary_source_in_five_item_preview():
    from types import SimpleNamespace
    from rc6_trader_dashboard.views_home import attention
    projection = SimpleNamespace(
        shadow_fresh=False, now=NOW, market_provider="IOL_REST", selection_due=True,
        paper_selection={"state": "NO_VERIFICADO"}, iol_scanner_sample={},
        iol_authentication={"state": "NO_VERIFICADO"},
        store=SimpleNamespace(query=lambda *_args, **_kwargs: []),
        runtime={"ppi_auth": "ERROR", "heartbeat_freshness": "STALE"},
        risk=lambda *, offset=None: SimpleNamespace(rows=[]),
    )
    positions = SimpleNamespace(rows=[{"symbol": f"T{i}", "freshness": "STALE", "exit_state": "BLOCKED"}
                                      for i in range(10)])
    html, count = attention(projection, positions)
    assert count == 15
    assert html.index("Selección operativa PAPER sin corte vigente") < html.index("IOL REST")
    assert "Autenticación IOL REST sin vigencia acreditada" in html
    assert "SHADOW sin corte" not in html and "PPI market data" not in html
    assert "Heartbeat runtime sin verificación fresca" in html
    assert "T9" not in html  # Detailed position alerts are below the first five.


def test_home_groups_exit_reasons_by_position_when_two_positions_share_ticker():
    from types import SimpleNamespace
    from rc6_trader_dashboard.views_home import attention

    projection = SimpleNamespace(
        shadow_fresh=True, now=NOW,
        store=SimpleNamespace(query=lambda *_args, **_kwargs: [{"state": "VERDE", "checked_at": NOW.isoformat()}]),
        runtime={"ppi_auth": "OK", "heartbeat_freshness": "FRESH"},
        risk=lambda *, offset=None: SimpleNamespace(rows=[{"state": "READY", "freshness": "FRESH"}]),
    )
    first = {"paper_id": "p1", "symbol": "CEPU", "freshness": "STALE", "exit_state": "BLOCKED",
             "opened_at": "2026-12-03T14:27:00Z", "mark_as_of": "2026-12-03T14:29:00Z", "exit_reason": "BOOK_STALE"}
    second = first | {"paper_id": "p2", "opened_at": "2026-12-03T15:11:00Z", "exit_reason": "READER_HOLD"}
    html, count = attention(projection, SimpleNamespace(rows=[first, dict(first), second]))
    assert count == 2
    assert html.count("<b>CEPU</b>") == 2
    assert "11:27" in html and "12:11" in html and "11:29" in html
    assert html.count("BOOK_STALE") == html.count("READER_HOLD") == 1


def test_counterfactual_first_veto_has_a_readable_prefix():
    from rc6_trader_dashboard.components import operator_text

    assert operator_text("ENTRY_PROFILE_NOT_EVALUATED:EXIT_READER_UNAVAILABLE") == (
        "Perfil sin evaluar · Lector de salidas no disponible")


def test_unverified_cells_and_modal_keep_reason_visible_and_strip_credentials():
    row = {"symbol": "GGAL", "state": "NO_VERIFICADO", "state_reason": "Falta la publicación de entrada PAPER.",
           "as_of": "2026-10-05 16:00:00", "score": "garbage", "score_reason": "api_token=private",
           "workers": [{"worker": "Lector", "state": "NO_VERIFICADO"}]}
    html = table(Page("fixture", [row], 1, "AVAILABLE"), "Estado",
                 fields("state|Estado|status;as_of|Reloj del proveedor|time;score|Puntaje|number"),
                 fields("workers|Salud de los lectores"), identity=False)
    doc = BeautifulSoup(html, "html.parser")
    reasons = [item.get_text(" ", strip=True) for item in doc.select(".unverified-reason")]
    assert any("publicación de entrada PAPER" in reason for reason in reasons)
    assert any("fecha con zona horaria" in reason for reason in reasons)
    assert any("motivo sensible" in reason for reason in reasons)
    assert any("lectores o supervisores" in reason for reason in reasons)
    assert "api_token=private" not in html
    assert all(item.select_one(".unverified-reason") for item in doc.select(".unverified-value"))
    assert "NO_VERIFICADO" not in doc.get_text(" ", strip=True)


@pytest.mark.parametrize("recorded_at,count,sha,expected", [
    (STAMP, 0, "a" * 40, "Deploy V2 acreditó PAPER/0 al instalar"),
    (STAMP, False, "a" * 40, "no cumple la atestación PAPER/0"),
    (STAMP, 1, "a" * 40, "no cumple la atestación PAPER/0"),
    (STAMP, 0, "b" * 40, "corresponde a otro SHA o árbol"),
    ((NOW + timedelta(seconds=1)).isoformat(), 0, "a" * 40, "posterior al corte"),
])
def test_shell_binds_deploy_cut_without_claiming_a_live_attestation(tmp_path, monkeypatch, recorded_at, count, sha, expected):
    from rc6_trader_dashboard.shell import _real_order_receipt

    db = tmp_path / "data" / "paper_v17" / "observer.db"
    folder = db.parent.parent / "deploy"
    folder.mkdir(parents=True)
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "f" * 40)
    (folder / "CURRENT_STATE_V2.json").write_text(json.dumps({
        "candidate_sha": sha, "candidate_tree_sha": "f" * 40, "image_id": "sha256:" + "a" * 64,
        "deployment_sha": "e" * 40, "download_receipt_sha256": "0" * 64, "recorded_at": recorded_at,
        "validation_status": "VALIDATED_RUNTIME", "mode": "PRODUCTION_PAPER",
        "real_order_capability": "BLOCKED", "real_order_routes": "NOT_CALLED", "real_orders_sent": count,
    }))
    state = {"real_orders_sent": 0, "heartbeat_at": STAMP}
    message, alert = _real_order_receipt(state, Projection(Store(db, now=NOW)).release_evidence)
    assert expected in message and "Falta un recibo independiente para el corte actual." in message and not alert
    assert _real_order_receipt({**state, "real_orders_sent": 1}, ({}, ""))[1]
    assert "estado local de SQLite" in _real_order_receipt(state)[0]


def test_iol_profile_displays_live_authority_and_ppi_historical_provenance(database, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    with sqlite3.connect(database) as connection:
        connection.executemany("INSERT OR REPLACE INTO api_health VALUES(?,?,?,?,?,?)", [
            ("PPI_PRODUCTION_MARKETDATA", "VERDE", "captura previa", STAMP, STAMP, "PPI"),
            ("IOL_REST_MARKETDATA", "AMARILLO", "falta reloj", STAMP, None, "IOL REST"),
            ("IOL_REST_AUTH", "AMARILLO", "sesión no observada", STAMP, None, "IOL REST"),
        ])
    with Store(database, now=NOW) as store:
        projection = Projection(store)
        sources = {row["component"]: row for row in projection.sources().rows}
        assert sources["IOL_REST_MARKETDATA"]["role"] == "PRIMARY"
        assert sources["IOL_REST_MARKETDATA"]["provider_clock"] is None
        assert "PPI_PRODUCTION_MARKETDATA" not in sources
        historical = {row["component"]: row for row in Projection(store, {"source_archive": "1"}).sources().rows}
        assert historical["PPI_PRODUCTION_MARKETDATA"]["role"] == "HISTORICAL_CONTEXT"
        assert historical["PPI_PRODUCTION_MARKETDATA"]["state"] == "OPERATIONAL_ACCESS_DISABLED"
        assert historical["PPI_PRODUCTION_MARKETDATA"]["observed_state"] == "VERDE"
        assert historical["PPI_PRODUCTION_MARKETDATA"]["detail"] == "captura previa"
        assert historical["PPI_PRODUCTION_MARKETDATA"]["check_freshness"] == "NO_VERIFICADO"
        assert projection.iol_authentication["state"] == "NO_VERIFICADO"
    html, _ = build_page("/en-vivo", {}, database)
    doc = BeautifulSoup(html, "html.parser")
    strip = doc.select_one("#operational-strip")
    assert "Autenticación IOL REST" in strip.get_text(" ", strip=True)
    assert "Autenticación PPI" not in strip.get_text(" ", strip=True)
    assert any("IOL REST" in reason.get_text(" ", strip=True) and "mercado" in reason.get_text(" ", strip=True)
               for reason in strip.select(".unverified-reason"))
    active, _ = build_page("/sistema/integraciones", {}, database)
    archived, _ = build_page("/sistema/integraciones", {"source_archive": "1"}, database)
    assert "PPI_PRODUCTION_MARKETDATA" not in active
    assert "Consultar archivo histórico de integraciones" in active
    assert "Recibos de integración · archivo histórico" in archived
    assert "PPI_PRODUCTION_MARKETDATA" in archived
    assert "captura previa" in archived


def test_historical_net_per_close_is_not_a_prediction_on_dashboard_surfaces(client, database, monkeypatch):
    from rc6_trader_dashboard import routes
    from rc6_trader_dashboard.views_analytics import _return_card_values
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=NOW))
    label = "Promedio neto por cierre PAPER (histórico)"
    for path in ("/analitica", "/analitica/cierre-diario?rueda=2026-10-05", "/riesgo/pnl"):
        response = client.get(path)
        assert response.status_code == 200
        soup = BeautifulSoup(response.text, "html.parser")
        # This is the actual popup detail, not merely the table heading.
        dialogs = soup.select("dialog.row-dialog")
        facts = [{field.get_text(" ", strip=True): field.find_next_sibling("dd").get_text(" ", strip=True)
                  for field in dialog.select("dl.facts > div > dt")}
                 for dialog in dialogs]
        ars = [row for row in facts if row.get("Moneda") == "ARS"]
        assert ars and all(row[label].endswith("0,15 ARS") for row in ars)
        assert all("Expectativa" not in row and "Expectancy" not in row for row in facts)
    monthly = BeautifulSoup(_return_card_values({"net_pnl": "0.30", "expectancy": "0.15", "sample_size": 2}),
                            "html.parser")
    assert monthly.find("dt", string=label).find_next_sibling("dd").get_text(" ",strip=True).endswith("0,15 ARS")
    assert monthly.find("dt", string="Expectativa por cierre") is None
    # The link's established name is stable; explain real/inflation within it.
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=datetime(2026,12,20,tzinfo=timezone.utc)))
    returns = BeautifulSoup(client.get("/analitica/contrafactuales?channel=rendimiento").text, "html.parser")
    assert returns.find("h2", string="Rendimiento real")
    assert "real significa ajustado por inflación, no operaciones con dinero real" in returns.get_text(" ",strip=True)
    risk = BeautifulSoup(client.get("/riesgo/pnl").text, "html.parser")
    assert "PnL por moneda · cierres PAPER" in risk.get_text(" ",strip=True)



def test_version_of_motor_not_independent_strategy_in_risk_and_journal(client, monkeypatch):
    from rc6_trader_dashboard import routes
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=NOW))
    for path in ("/riesgo/pnl", "/analitica/cierre-diario?rueda=2026-10-05"):
        page = BeautifulSoup(client.get(path).text, "html.parser")
        assert [cell.get_text(strip=True) for cell in page.select("td[data-label='Versión del motor']")] == ["S1"] * 4
        assert not page.select("td[data-label='Estrategia']")
        for dialog in page.select("tr[data-row] dialog"):
            label = dialog.find("dt", string="Versión del motor")
            assert label and label.find_next_sibling("dd").get_text(strip=True) == "S1"
            assert dialog.find("dt", string="Estrategia") is None


def test_investment_cash_exposes_all_same_cut_equity_components(database, client):
    from rc6_trader_dashboard.investment import _cash

    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS paper_equity_reconciliation(
              currency TEXT PRIMARY KEY, equity_id INTEGER, futures_unrealized_pnl TEXT);
            CREATE TABLE IF NOT EXISTS paper_valuation_quality(
              currency TEXT PRIMARY KEY, measured_at TEXT, state TEXT, stale_positions INTEGER);
        """)
        db.execute("INSERT INTO paper_equity_by_currency VALUES(1000,?,?,?,?,?,?,?,?,?,?)",
                   (STAMP, "ARS", "100", "200", "10", "30", "2.5", "0", "0", "337.5"))
        db.execute("INSERT OR REPLACE INTO paper_equity_reconciliation VALUES('ARS',1000,'-5')")
        db.execute("INSERT INTO paper_equity_by_currency VALUES(1001,?,?,?,?,?,?,?,?,?,?)",
                   (STAMP, "USD", "90", "40", "0", "0", "0", "0", "0", "130"))
        db.execute("INSERT OR REPLACE INTO paper_equity_reconciliation VALUES('USD',999,'12345')")
    with Store(database, now=NOW) as store:
        html = BeautifulSoup(_cash(Projection(store)), "html.parser")
    ars = html.find("h3", string="ARS · caja disponible PAPER").parent.get_text(" ", strip=True)
    assert all(label in ars for label in (
        "100,00", "Cobros pendientes · 10,00", "Exposición · 200,00",
        "Principal en cauciones · 30,00", "Devengado de cauciones · 2,50",
        "PnL no realizado de futuros · -5,00", "Patrimonio · 337,50", "Conciliado"))
    usd = html.find("h3", string="USD · caja disponible PAPER").parent.get_text(" ", strip=True)
    assert "PnL no realizado de futuros · sin cálculo" in usd
    assert "Falta el PnL de futuros del mismo asiento de valuación." in usd
    assert "12345" not in usd
    pnl = BeautifulSoup(client.get("/riesgo/pnl").text, "html.parser").get_text(" ", strip=True)
    assert "PnL por moneda · cierres PAPER · ledger de posiciones" in pnl
    assert "No suma las cauciones liquidadas de su ledger nativo ni mide el patrimonio completo." in pnl


def test_profit_factor_denominator_is_not_a_corrupt_ledger_and_samples_are_counts(database, client):
    from rc6_trader_dashboard.components import value_html
    factor, sample = fields("profit_factor|Profit factor|number;sample_size|Muestra (trades)|count")
    with Store(database, now=NOW) as store:
        ars = next(r for r in Projection(store).performance().rows if r["currency"] == "ARS")
    assert ars["profit_factor"] == "NO_DEFINIDO"
    assert ars["profit_factor_reason"] == "No definido: 0 cierres con pérdida en 2; el denominador es cero."
    assert "no es un número finito válido" not in value_html(ars, factor)
    assert value_html(ars, sample) == "2"
    page = BeautifulSoup(client.get("/riesgo/pnl").text, "html.parser")
    assert page.select_one("td[data-label='Muestra (trades)']").get_text(strip=True) == "2"
    assert "el denominador es cero" in page.select_one("td[data-label='Profit factor']").get_text(strip=True)

    with sqlite3.connect(database) as db:
        db.execute("UPDATE paper_positions SET net_pnl='-0.1' WHERE paper_id='closed-0'")
    with Store(database, now=NOW) as store:
        ars = next(r for r in Projection(store).performance().rows if r["currency"] == "ARS")
    assert ars["profit_factor"] == "2"
    assert "profit_factor_reason" not in ars
    assert value_html(ars, factor) == "2,00"

    with sqlite3.connect(database) as db:
        db.execute("UPDATE paper_positions SET net_pnl='bad' WHERE paper_id='closed-0'")
    with Store(database, now=NOW) as store:
        ars = next(r for r in Projection(store).performance().rows if r["currency"] == "ARS")
    assert ars["profit_factor"] == "NO_DEFINIDO"
    assert ars["profit_factor_reason"] == "No se calcula: hay cierres sin PnL neto válido."


def test_system_runtime_status_and_order_counter_never_confuse_a_stale_receipt_for_current_pid(database, client, monkeypatch):
    import rc6_trader_dashboard.routes as routes

    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=NOW))
    stale = (NOW - timedelta(minutes=5)).isoformat()
    with sqlite3.connect(database) as db:
        db.execute("UPDATE observer_state SET process_state='RUNNING',heartbeat_at=?,real_orders_sent=0", (stale,))
    page = BeautifulSoup(client.get("/sistema").text, "html.parser")
    card = page.find("h2", string="Último estado publicado del runtime").parent
    assert card.select_one(".metric-value [data-status='STALE']")
    assert not card.select_one(".metric-value [data-status='RUNNING']")
    assert "RUNNING" in card.get_text(" ", strip=True)
    assert "latido vencido" in card.get_text(" ", strip=True)
    assert "No acredita PID físico" in card.get_text(" ", strip=True)

    health = BeautifulSoup(client.get("/sistema/salud").text, "html.parser")
    count = health.find("h2", string="Último contador de órdenes reales · SQLite").parent
    assert count.select_one(".metric-value").get_text(strip=True) == "0"
    assert "05/10/2026 12:55:00 ART" in count.get_text(" ", strip=True)
    assert "latido vencido" in count.get_text(" ", strip=True)
    assert "No sustituye el recibo independiente" in count.get_text(" ", strip=True)

    with sqlite3.connect(database) as db:
        db.execute("UPDATE observer_state SET heartbeat_at=?,real_orders_sent=1", (STAMP,))
    page = BeautifulSoup(client.get("/sistema").text, "html.parser")
    card = page.find("h2", string="Último estado publicado del runtime").parent
    assert card.select_one(".metric-value [data-status='RUNNING']")
    assert "No acredita PID físico" in card.get_text(" ", strip=True)
    health = BeautifulSoup(client.get("/sistema/salud").text, "html.parser")
    count = health.find("h2", string="Último contador de órdenes reales · SQLite").parent
    assert count.select_one(".metric-value").get_text(strip=True) == "1"
    assert "El último contador no es cero; requiere revisión." in count.get_text(" ", strip=True)

    # An invalid/future clock or non-integer record must never be shown as zero.
    for raw, stamp in ((None, STAMP), ("0.5", STAMP), (0, "invalid"),
                       (0, (NOW + timedelta(seconds=1)).isoformat())):
        with sqlite3.connect(database) as db:
            db.execute("UPDATE observer_state SET heartbeat_at=?,real_orders_sent=?", (stamp, raw))
        health = BeautifulSoup(client.get("/sistema/salud").text, "html.parser")
        count = health.find("h2", string="Último contador de órdenes reales · SQLite").parent
        assert "No hay un contador entero de órdenes reales con un corte verificable." in count.get_text(" ", strip=True)
        assert count.select_one(".metric-value").get_text(strip=True) != "0"


def test_system_trader_labels_distinguish_missing_state_clock_age_and_freshness(database, client, monkeypatch):
    import rc6_trader_dashboard.routes as routes

    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=NOW))
    with Store(database, now=NOW) as store:
        row = Projection(store).worker_status("paper_supervisor_state", "Supervisor de salidas")
    assert row["source"] == "paper_supervisor_state"
    assert row["age_seconds"] is None and row["as_of"] is None
    assert len({row[k] for k in ("state_reason", "as_of_reason", "age_seconds_reason", "freshness_reason")}) == 4
    page = BeautifulSoup(client.get("/sistema").text, "html.parser")
    for title, short, technical in (("Lectura SQLite", "Disponible", "AVAILABLE"),
                                     ("Dashboard", "Vista servida", "REQUEST_RENDERED")):
        card = page.find("h2", string=title).parent
        assert card.select_one(".metric-value").get_text(strip=True) == short
        assert technical in card.get_text(" ", strip=True)
    assert "Estado sin acreditar:" in page.get_text(" ", strip=True)
    assert "Edad no calculable:" in page.get_text(" ", strip=True)
    assert "Vigencia sin acreditar:" in page.get_text(" ", strip=True)
    assert "paper_supervisor_state" in page.get_text(" ", strip=True)

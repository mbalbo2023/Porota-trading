"""PAPER incident regressions for the six risk and system dashboard views."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
import json
import sqlite3

import pytest
from bs4 import BeautifulSoup

import cf_intraday_scalping as scalping
from be_paper_engine import PaperStore
from bl_candle_engine import archive_raw, init_schema as init_candles
from er_dashboard_truth_projection_rc6 import iol_truth
from rc6_shadow_runtime.persistence import EvidenceFiles, digest
from rc6_shadow_runtime.worker import durable_report_view
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Page, Projection, Store


AT = datetime(2026, 12, 2, 16, 11, 57, tzinfo=timezone.utc)
STAMP = AT.isoformat()
KEY = ("DEMO", "ACCIONES", "BYMA", "ARS", "A-24HS")


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE paper_daily_risk(day,currency,baseline_equity,limit_pct,loss_budget,
                last_equity,daily_pnl,state,latched_at,evaluated_at,detail);
            CREATE TABLE paper_positions(paper_id,symbol,status,currency,market,asset_class,
                settlement,opened_at,closed_at,entry_price,entry_cost,quantity,features_json,close_reason,source);
            CREATE TABLE paper_fills(id,paper_id,side);
            CREATE TABLE paper_position_marks(paper_id,mark_price,book_at,marked_at);
            CREATE TABLE paper_equity_by_currency(id,currency,equity,measured_at);
            CREATE TABLE paper_valuation_quality(currency,measured_at,state,stale_positions);
            CREATE TABLE observer_state(id,mode,process_state,session_state,heartbeat_at,real_orders_sent);
        """)
        db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','RUNNING','MARKET_OPEN',?,0)", (STAMP,))
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=AT))
    monkeypatch.setenv("POROTA_SHADOW_RUNTIME_ROOT", str(tmp_path / "shadow"))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    return path


def page(db, route, **params):
    html, _ = routes.build_page(route, params, db)
    return BeautifulSoup(html, "html.parser").select_one("#terminal-content").get_text(" ", strip=True)


def test_cash_uses_one_currency_cut_and_pages_partial_t1_receipts(dashboard, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    cut = datetime.fromisoformat("2026-12-09T23:59:59.999999-03:00")
    traces = []
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=cut, trace=traces.append))
    monkeypatch.setenv("PAPER_T1_FULL_DATE_RELEASE", "true")
    with sqlite3.connect(dashboard) as db:
        for column in ("cash", "pending_proceeds", "exposure", "caucion_principal", "caucion_accrued",
                       "realized_pnl", "unrealized_pnl"):
            db.execute(f"ALTER TABLE paper_equity_by_currency ADD COLUMN {column} TEXT")
        db.execute("ALTER TABLE paper_fills ADD COLUMN filled_at TEXT")
        db.executescript("""
            CREATE TABLE paper_sale_receivables(paper_id,currency,net_proceeds,available_at,basis);
            CREATE TABLE paper_spot_sales(paper_id,fill_id,net_proceeds,available_at,basis);
        """)
        db.execute("INSERT INTO paper_equity_by_currency VALUES(1,'ARS','318680.7885',?,'1000',"
                   "'315363.2885','2000','300','15','70','12')", (cut.isoformat(),))
        db.execute("INSERT INTO paper_valuation_quality VALUES('ARS',?,'OTHER_CUT',11)", (STAMP,))
        sale_at = "2026-12-04T16:35:00-03:00"
        for index in range(13):
            currency = "USD" if index == 12 else "ARS"
            status = "OPEN" if index == 11 else "CLOSED"
            db.execute("INSERT INTO paper_positions VALUES(?,?,?,?, 'BYMA','ACCIONES','A-24HS',?,?,'1','0','2','{}',NULL,"
                       "'PRODUCTION_PAPER')", (str(index), f"VENTA{index}", status, currency, STAMP,
                                                sale_at if status == "CLOSED" else None))
            db.execute("INSERT INTO paper_fills VALUES(?,?,'SELL_SIMULATED',?)", (index, str(index), sale_at))
            if status == "OPEN":
                db.execute("INSERT INTO paper_spot_sales VALUES(?,?,'29363.2885',NULL,'PENDING_CONFIRMATION')",
                           (str(index), index))
            else:
                db.execute("INSERT INTO paper_sale_receivables VALUES(?,?,'26000',NULL,'PENDING_CONFIRMATION')",
                           (str(index), currency))
    summary = page(dashboard, "/riesgo")
    assert "Cobros a liquidar" in summary and "315.363,2885 ARS" in summary
    assert "Corte del ledger" in summary and "Diferencia antes de cotejar futuros 2,5000 ARS" in summary
    assert "Falta el PnL de futuros del mismo asiento de valuación" in summary
    assert "Ajuste implícito del corte" not in summary
    assert "otro corte de valuación" in summary and "OTHER_CUT" not in summary
    assert not any("paper_sale_receivables" in query or "paper_spot_sales" in query for query in traces)

    filters = {"caja": "cobros", "currency": "ARS", "sale_day": "2026-12-04"}
    markup, _ = routes.build_page("/riesgo", filters, dashboard)
    desk = BeautifulSoup(markup, "html.parser")
    assert len(desk.select("tr[data-row]")) == 10
    assert "09/12 23:59:59 ART" in desk.select_one("#terminal-content .source-line").get_text()
    assert "2026-12-09" in desk.get_text() and "10/12/2026 00:00:00 ART" in desk.get_text()
    assert "Pendiente hasta la frontera PAPER" in desk.get_text()
    next_url = desk.find("a", string="Mostrar 10 más")["href"]
    assert parse_qs(urlsplit(next_url).query) == {k: [v] for k, v in {**filters, "offset": "10"}.items()}
    later_rows = page(dashboard, "/riesgo", **filters, offset="10")
    assert "VENTA12" not in later_rows
    assert "Venta parcial" in desk.get_text() and "29.363,2885 ARS" in desk.get_text()
    assert "Sin ventas registradas" in page(dashboard, "/riesgo", **{**filters, "sale_day": "2026-12-03"})
    assert "Elegí una fecha ART" in page(dashboard, "/riesgo", **{**filters, "sale_day": "2026-12-10"})

    cut = datetime.fromisoformat("2026-12-10T00:00:00-03:00")
    with sqlite3.connect(dashboard) as db:
        db.execute("UPDATE paper_equity_by_currency SET measured_at=?,pending_proceeds='0',cash='316363.2885'",
                   (cut.isoformat(),))
    assert "Disponible tras completar la fecha de liquidación" in page(dashboard, "/riesgo", **filters)
    monkeypatch.delenv("PAPER_T1_FULL_DATE_RELEASE", raising=False)
    modeled_only = page(dashboard, "/riesgo", **filters)
    assert "Frontera cumplida · liberación de caja sin verificar" in modeled_only
    assert "Disponible tras completar" not in modeled_only


def test_equity_reconciliation_uses_the_receipt_for_the_exact_valuation(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    store = PaperStore(str(path))
    monkeypatch.setattr(routes, "Store", lambda path: Store(path, now=AT))
    with store.connect() as db:
        for currency, future_pnl in (("ARS", "0.020"), ("USD", "0.021"), ("USD_MEP", "0.020"), ("USD_CCL", "NaN")):
            values = (STAMP, currency)
            insert = """INSERT INTO paper_equity_by_currency (measured_at,currency,cash,exposure,
              pending_proceeds,caucion_principal,caucion_accrued,unrealized_pnl,realized_pnl,equity)
              VALUES (?,?,'1000','100','20','30','0.005','2','4','1150.025')"""
            mark = db.execute(insert, values)
            db.execute("INSERT INTO paper_equity_reconciliation (currency,equity_id,futures_unrealized_pnl) VALUES (?,?,?)",
                       (currency, mark.lastrowid, future_pnl))
            if currency == "USD_MEP":
                db.execute(insert, values)  # Same clock, newer valuation without its own receipt.

    with Store(path, now=AT) as reader:
        balances = {row["currency"]: row for row in Projection(reader).balances().rows}
    assert balances["ARS"]["reconciliation_state"] == "Conciliado"
    assert balances["ARS"]["reconciliation_delta"] == "0.000"
    assert balances["USD"]["reconciliation_state"] == "Con diferencia"
    assert balances["USD"]["reconciliation_delta"] == "-0.001"
    for currency in ("USD_MEP", "USD_CCL"):
        assert balances[currency]["reconciliation_state"] == "NO_VERIFICADO"
        assert balances[currency]["component_gap"] == "0.020"
        assert balances[currency].get("reconciliation_delta") is None
    summary = page(path, "/riesgo")
    assert "Diferencia de conciliación -0,001 USD" in summary
    assert "PnL no realizado de futuros 0,021 USD" in summary
    home, _ = routes.build_page("/", {}, path)
    cards = BeautifulSoup(home, "html.parser").select(".metric-card")
    usd = next(card for card in cards if card.h2.get_text(strip=True) == "Patrimonio PAPER · USD")
    assert "Con diferencia" in usd.get_text(" ", strip=True)


def test_exposure_currency_bookmark_is_visible_paginated_and_local(dashboard):
    from urllib.parse import parse_qs, urlsplit

    with sqlite3.connect(dashboard) as db:
        for i, currency in enumerate(["USD"] * 12 + ["ARS"]):
            db.execute("INSERT INTO paper_positions VALUES(?,?,'OPEN',?,'BYMA','ACCIONES','A-24HS',"
                       "?,NULL,'5','0','2','{}',NULL,'PRODUCTION_PAPER')", (str(i), f"P{i}", currency, STAMP))
    markup, _ = routes.build_page("/riesgo/exposicion", {"currency":"usd", "q":"obsolete"}, dashboard)
    scoped = BeautifulSoup(markup, "html.parser")
    assert scoped.select_one("main p.source-line strong").get_text(strip=True) == "USD"
    assert scoped.select_one("form.filters") is None
    assert {c.get_text(strip=True) for c in scoped.select('tr[data-row] td[data-label="Moneda"]')} == {"USD"}
    pager = scoped.find("a", string="Mostrar 10 más")
    assert parse_qs(urlsplit(pager['href']).query) == {"currency": ["USD"], "offset": ["10"]}
    assert all("currency=" not in link['href'] for link in scoped.select("nav.subnav a:not([aria-current])"))
    clear = scoped.select_one("main p.source-line a")
    assert clear['href'] == "/riesgo/exposicion" and clear.get_text(strip=True) == "Ver todas las monedas"
    full = page(dashboard, clear['href'])
    assert "Exposición de todas las monedas" in full and "de 13" in full
    assert "Exposición de todas las monedas" in page(dashboard, clear['href'], currency="INVALID", q="obsolete")
    with sqlite3.connect(dashboard) as db:
        db.execute("ALTER TABLE paper_positions RENAME COLUMN currency TO absent_currency")
    broken = page(dashboard, clear['href'], currency="USD")
    assert "El ledger no publica la moneda" in broken and "0 posiciones PAPER abiertas" not in broken

def test_open_exposure_clock_scoped_currency_read_failure(dashboard):
    assert "0 posiciones PAPER abiertas" in page(dashboard, "/riesgo/exposicion")
    with sqlite3.connect(dashboard) as db:
        db.execute("INSERT INTO paper_positions VALUES('demo','DEMO','OPEN','ARS','BYMA','ACCIONES',"
                   "'A-24HS',?,NULL,'5','0','2',?,NULL,'PRODUCTION_PAPER')",
                   ((AT-timedelta(minutes=1)).isoformat(), '{"contract_cash_multiplier":"2"}'))
        db.execute("INSERT INTO paper_position_marks VALUES('demo','10',?,?)", (STAMP, STAMP))
    result = page(dashboard, "/riesgo/exposicion")
    assert "40,00 ARS" in result
    assert "0 posiciones PAPER abiertas" in page(dashboard, "/riesgo/exposicion", currency="USD")
    with sqlite3.connect(dashboard) as db:
        db.execute("DROP TABLE paper_positions")
    result = page(dashboard, "/riesgo/exposicion")
    assert "0 posiciones PAPER abiertas" not in result
    assert "Total de filas sin acreditar" in result


def test_concentration_requires_same_currency_valuation_clock(dashboard, monkeypatch):
    with Store(dashboard, now=AT) as store:
        projection = Projection(store)
        position = {"paper_id": "demo", "family": "ACCIONES", "currency": "ARS",
                    "unrealized_pnl": "0", "mark": "5", "remaining_quantity": "2",
                    "features": {"contract_cash_multiplier": "2"}, "mark_recorded_at": STAMP}
        balance = {"currency": "ARS", "equity": "200", "measured_at": STAMP,
                   "qualification_as_of": STAMP, "freshness": "FRESH", "valuation_state": "CURRENT"}
        monkeypatch.setattr(projection, "positions", lambda: Page("paper_positions", [dict(position)], 1, "AVAILABLE"))
        monkeypatch.setattr(projection, "balances", lambda: Page("balances", [balance], 1, "AVAILABLE"))
        assert projection.exposure().rows[0]["equity_share"] == "10"
        balance["qualification_as_of"] = (AT - timedelta(minutes=1)).isoformat()
        assert "equity_share" not in projection.exposure().rows[0]
        balance.update(qualification_as_of=STAMP, currency="USD")
        assert "equity_share" not in projection.exposure().rows[0]


def test_daily_risk_grain_latched_and_ready(dashboard):
    with sqlite3.connect(dashboard) as db:
        for currency, state, latch, pnl in (("ARS","READY",None,"5"),("USD","LATCHED",STAMP,"-7")):
            db.execute("INSERT INTO paper_daily_risk VALUES('2026-12-02',?,'100','2.5','2.5','99',?,?,?,?,?)",
                       (currency,pnl,state,latch,STAMP,"Base del ledger"))
    result = page(dashboard, "/riesgo/limites")
    assert "Corte diario sin activar" in result and "Corte diario activado" in result
    assert "0,00 ARS" in result and "7,00 USD" in result
    assert all(v not in result for v in ("no publicó Ticker", "Falta el reloj de Latched", "Riesgo por operación"))


@pytest.mark.parametrize("route", ("/sistema", "/sistema/salud", "/sistema/workers", "/en-vivo/workers"))
def test_daily_risk_detail_uses_its_own_currency_evaluations(dashboard, route):
    with sqlite3.connect(dashboard) as db:
        db.executemany("INSERT INTO paper_daily_risk VALUES('2026-12-02',?,'100','2.5','2.5','99',?,?,?,?,?)", (
            ("ARS", "0", "READY", None, STAMP, "Base del ledger"),
            ("USD", "-7", "LATCHED", STAMP, (AT - timedelta(seconds=181)).isoformat(), "Límite diario"),
            ("USD_MEP", "0", "READY", None, (AT + timedelta(seconds=60)).isoformat(), "Reloj futuro"),
        ))
    html, _ = routes.build_page(route, {}, dashboard)
    soup = BeautifulSoup(html, "html.parser")
    button = soup.find("button", string=lambda value: value and value.endswith("· Riesgo diario"))
    dialog = soup.find(id=button["aria-controls"])
    text = dialog.get_text(" ", strip=True)
    assert "ARS:READY" in text and "USD: corte vencido" in text and "USD_MEP: reloj sin acreditar" in text
    assert "02/12/2026 13:11:57 ART" in text and "181,00" in text
    assert "02/12/2026 13:12:57 ART" not in text
    assert "Diario por moneda" in text and "paper_daily_risk" in text
    assert all(value not in text for value in ("Heartbeat", "Órdenes reales", "Posiciones supervisadas",
                                               "Último intento", "El productor de esta fila"))


def test_daily_risk_detail_explains_an_empty_cut_and_runtime_keeps_factual_zero(dashboard):
    html, _ = routes.build_page("/sistema/workers", {}, dashboard)
    soup = BeautifulSoup(html, "html.parser")
    buttons = {button.get_text(strip=True).split(" · ", 1)[-1]: button
               for button in soup.select("button[data-detail-dialog]")}
    risk = soup.find(id=buttons["Riesgo diario"]["aria-controls"]).get_text(" ", strip=True)
    runtime = soup.find(id=buttons["Runtime PAPER factual"]["aria-controls"])
    assert "Sin evaluaciones de riesgo diario para la fecha ART." in risk
    assert "Órdenes reales" not in risk
    assert runtime.find("dt", string="Órdenes reales").find_next_sibling("dd").get_text(strip=True) == "0"
    supervisor = soup.find(id=buttons["Supervisor de salidas"]["aria-controls"]).get_text(" ", strip=True)
    assert "paper_supervisor_state" in supervisor and "Estado sin acreditar: Sin reloj de latido" in supervisor
    assert all(key not in supervisor for key in ("Órdenes reales", "Posiciones supervisadas", "Último éxito"))


def publish(root, section=None):
    safety = {"real_orders_sent": 0, "real_routes": "NOT_CALLED"}
    raw = {"engines": {}, "phase": "OPEN", "input_quality": {"observation_read_truncated": False},
           "as_of": STAMP, "status": "SHADOW_OBSERVING", **safety}
    if section is not None:
        raw["event_risk"] = section
    report = durable_report_view(raw, catalog_ready_count=0)
    status = {"phase": "OPEN", "as_of": STAMP, "status": "SHADOW_OBSERVING",
              "report_digest": digest(report), "configuration_fingerprint": "a"*64,
              "preopen_digests": {"SCALPING": "b"*64}, **safety}
    with EvidenceFiles(root) as files:
        result = files.publish_generation(report, status)
        files.write("status.json", status)
    return result


@pytest.mark.parametrize("section,expected", [
    ({"source":"fixture", "rows":[{"symbol":"DEMO","state":"OBSERVED","known_at":STAMP}]}, "DEMO"),
    ({"source":"fixture", "rows":[]}, "0 eventos observados"),
    (None, "no publicó un productor autorizado"),
])
def test_event_risk_publication_and_absence(dashboard, tmp_path, section, expected):
    publish(tmp_path / "shadow", section)
    rendered = page(dashboard, "/riesgo/event-risk")
    assert expected in rendered
    assert "Corte histórico" not in rendered


def test_historical_current_pointer_keeps_verified_metadata_but_corrupt_hash_fails_closed(dashboard, tmp_path):
    root = tmp_path / "shadow"
    receipt = publish(root, {"source":"fixture","rows":[{"symbol":"DEMO","state":"OBSERVED","known_at":STAMP}]})
    with EvidenceFiles(root) as files:
        files.write("idle.json", {"last_generation_id": receipt["generation_id"]})
    html = page(dashboard, "/sistema/evidencia")
    assert receipt["generation_id"] in html and "HISTORICAL_COHERENT_SHADOW" in html
    assert "2 generaciones" in html and "b"*64 in html
    assert "histórico" in page(dashboard, "/riesgo/event-risk")
    with EvidenceFiles(root) as files:
        curr = files.read("CURRENT.json")
        files.write("CURRENT.json", dict(curr, manifest_sha256="0"*64))
    html = page(dashboard, "/sistema/evidencia")
    assert "No hay un manifiesto íntegro" in html and receipt["generation_id"] not in html


def test_reference_cache_transport_attempt_observation_and_replacement(dashboard, tmp_path, monkeypatch):
    import er_dashboard_truth_projection_rc6 as module
    quote_file, family_file = tmp_path/"quotes.json", tmp_path/"iol_family_reference_latest.json"
    monkeypatch.setenv("POROTA_IOL_SHADOW_CACHE_PATH", str(quote_file))
    monkeypatch.setenv("POROTA_IOL_SHADOW_ROOT", str(tmp_path))
    previous = (AT-timedelta(days=4)).isoformat()
    quote_file.write_text(json.dumps({"refreshed_at":STAMP,"symbols":[{"state":"LIVE"}]}))
    raw = {"source":"IOL_REST","refreshed_at":STAMP,"last_known_good_at":previous, "cache_state":"CACHE_STALE",
           "section_states":{"options:DEMO":"REST_CHAIN_REFERENCE_ONLY","caucion:ARS":"REST_BOOK_REFERENCE_ONLY",
                             "caucion:USD":"LKG_FRESH_SOURCE_UNAVAILABLE","fci":"REST_CATALOGUE_UNVERIFIED"},
           "section_observed_at":{"options:DEMO":STAMP,"caucion:ARS":STAMP,"caucion:USD":previous}}
    family_file.write_text(json.dumps(raw))
    info = module._mounted_summary.cache_info()
    first = iol_truth()
    assert iol_truth() == first
    assert module._mounted_summary.cache_info().misses - info.misses == 2
    sections = first["families"]["sections"]
    assert [sections[k]["state"] for k in ("options:DEMO","caucion:ARS","caucion:USD","fci")] == [
        "REFERENCE_ONLY","REFERENCE_ONLY","CACHE_FRESH","SCOPE_UNVERIFIED"]
    assert sections["caucion:USD"]["as_of"] == previous and sections["fci"]["as_of"] is None
    assert sections["caucion:ARS"]["last_attempt_at"] == STAMP
    html = page(dashboard, "/sistema/integraciones")
    assert "REST_CHAIN_REFERENCE_ONLY" in html and "LKG_FRESH_SOURCE_UNAVAILABLE" in html and "sólo referencia" in html
    new = tmp_path/"replacement"
    new.write_text(json.dumps({**raw,"section_states":{}}))
    new.replace(family_file)
    assert iol_truth()["families"]["sections"] == {}
    assert module._mounted_summary.cache_info().misses - info.misses == 3


@pytest.mark.parametrize("kind,age,expected", [
    ("missing", None, "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY"),
    ("different", 1, "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY"),
    ("same", 121, "LOCAL_TRADE_OUTSIDE_120S"),
    ("same", 120, "IOL_INTERVAL_VOLUME_UNVERIFIED"),
    ("same", 3, "IOL_INTERVAL_VOLUME_UNVERIFIED"),
])
def test_scalping_persists_first_discard_by_exact_identity(tmp_path, monkeypatch, kind, age, expected):
    from rc6_iol_market_gateway import __name__ as gateway_name
    path = tmp_path/"paper.db"
    store = PaperStore(path)
    scalping.init_schema(store)
    init_candles(store)
    if age is not None:
        key = KEY if kind == "same" else (KEY[0],KEY[1],KEY[2],"USD",KEY[4])
        event = AT - timedelta(seconds=age)
        receipt = "a"*64
        with store.connect() as conn:
            archive_raw(conn, origin="IOL_REST_TRADE_SAMPLE", row_key=receipt, quality="SAMPLED", recorded_at=event,
                        payload={"identity":key, "trade_at":event.isoformat(), "wire_sha256":receipt, "price":"10"})
    class Gateway:
        def recent_trades(self):
            return [{"identity":KEY,"state":"TRADE_OBSERVED","received_at":STAMP,"trade_at":STAMP,"quote_at":STAMP,"spread_bps":10}]
        def close(self):
            pass
    monkeypatch.setattr(gateway_name + ".connect_iol_gateway_reader", lambda *args, **kwargs: Gateway())
    stop = Event()
    monkeypatch.setattr(stop,"wait",lambda _:stop.set())
    scalping._run_iol_scalping(store, stop, clock_fn=lambda: AT, interval=60, batch_limit=8)
    with store.connect() as conn:
        saved = conn.execute("SELECT attempted_at,completed_at,detail FROM intraday_scalping_iol_cycles").fetchone()
        result = json.loads(saved["detail"])
        assert result["prioritized_count"] == 1 and result["evaluated_count"] == 0
        assert result["variant_results"][0]["result"] == expected
        assert result["variant_results"][0]["identity"] == list(KEY)
        assert conn.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    with Store(path, now=AT) as view:
        row = next(r for r in Projection(view).workers(critical=False).rows if r["worker"] == "Scalping")
        assert row["last_attempt_at"] == saved["attempted_at"] and row["last_success_at"] is None
        assert row["persisted_results"][0]["result"] == expected


def test_scalping_receipt_retention_and_success_clock(tmp_path):
    store = PaperStore(tmp_path/"paper.db")
    scalping.init_schema(store)
    with store.connect() as db:
        db.executemany(
            "INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,0,'{}')",
            [(scalping._stamp(AT-timedelta(minutes=i)), scalping._stamp(AT-timedelta(minutes=i)))
             for i in range(1, 1025)])
    started = scalping._stamp(AT-timedelta(seconds=1))
    cycle = {"attempted_at": started, "evaluated_count": 1, "variant_results": []}
    assert scalping._heartbeat(store, at=AT, state="RUNNING", cursor=0,
                               detail=json.dumps(cycle), iol_cycle=cycle)
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM intraday_scalping_iol_cycles").fetchone()[0] == 1024
    with Store(store.path, now=AT) as view:
        row = next(r for r in Projection(view).workers(critical=False).rows if r["worker"] == "Scalping")
        assert row["last_attempt_at"] == started
        assert row["last_success_at"] == scalping._stamp(AT)


@pytest.mark.parametrize("url", ["/sistema/validacion", "/validacion", "/sistema/validacion?channel=campaign"])
def test_shadow_card_distinguishes_market_feed_from_legacy_comparison(dashboard, monkeypatch, url):
    from ez_iol_shadow_validation_view_rc6 import observation
    monkeypatch.setattr(observation, "collect", lambda: {"state": "UNAVAILABLE", "symbols": []})
    path, _, channel = url.partition("?channel=")
    html = page(dashboard, path, **({"channel": channel} if channel else {}))
    assert "IOL REST es la fuente operativa de mercado" in html
    assert "PPI conserva la autoridad primaria" not in html
    assert "Contraste histórico archivado" in html
    assert "El contraste archivado no acredita una fuente operativa vigente ni M2." in html
    assert "no puede cambiar READY/HOLD" in html
    assert "La ausencia de IOL no bloquea" not in html


@pytest.mark.parametrize("url", ["/sistema/integraciones", "/en-vivo/fuentes"])
def test_reference_diagnostic_never_duplicates_long_section_list(dashboard, monkeypatch, url):
    import er_dashboard_truth_projection_rc6 as truth
    keys = [f"options:DEMO_{i:04}_REFERENCE" for i in range(1500)]
    assert len(", ".join(keys)) > 32768
    sections = {k: {"state": "SOURCE_UNAVAILABLE", "raw_source_state": "CACHE_MISS",
                    "as_of": None, "last_attempt_at": STAMP, "transport": "IOL_REST"} for k in keys}
    sections["<demo>"] = {"state": "CACHE_STALE", "raw_source_state": "LKG_STALE"}
    monkeypatch.setattr(truth, "iol_truth", lambda: {
        "source": "IOL", "quotes": {"total": 0, "as_of": STAMP},
        "families": {"state": "CACHE_STALE", "as_of": STAMP, "sections": sections}})
    html, _ = routes.build_page(url, {}, dashboard)
    reading_limits = html.count("Excede el límite de lectura")
    assert reading_limits == 0
    assert "1500/1501 secciones no disponibles" in html
    assert "Diagnóstico de la fuente" in html and "source_sync IOL" in html
    soup = BeautifulSoup(html, "html.parser")
    labels = [tag.get_text() for tag in soup.select("dialog li b")]
    assert [x for x in labels if x in sections] == list(sections)
    assert not soup.select("demo")
    assert "SOURCE_UNAVAILABLE" in html and "LKG_STALE" in html
    for key in (keys[0], keys[-1]):
        assert html.count(key) == 1

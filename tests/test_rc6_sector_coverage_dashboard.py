"""Real authenticated dashboard renderer, synthetic PAPER database, no external reads."""
from datetime import timedelta
from functools import partial
from threading import Event
from urllib.parse import parse_qsl, urlsplit

from bs4 import BeautifulSoup
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

import rc6_iol_daily_eod as eod
import rc6_sector_coverage as census
from be_paper_engine import PaperStore
from bf_production_paper_observer import _support_schema
from rc6_trader_dashboard import routes, sector_coverage as panel
from rc6_trader_dashboard.projection import Store
from tests.test_rc6_iol_daily_eod import AT, Client, GGAL, database


def seed(tmp_path, monkeypatch):
    path = database(tmp_path, monkeypatch, operated=(GGAL,))
    store = PaperStore(str(path))
    _support_schema(store)
    keys = [(f"X{n:03}", "ACCIONES", "BYMA", "ARS", "A-24HS") for n in range(12)]
    keys.extend([("X000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"),
                 ("FONDO", "FCI", "BYMA", "ARS", "A-24HS"),
                 ("DER", "FUTUROS", "A3", "USD", "INMEDIATA")])
    with store.connect() as c:
        c.executemany("""INSERT INTO financial_instrument_catalog VALUES (
            ?,?,?,?,?,'REQUEST_CANDIDATE','',?,'snapshot','AVAILABLE','READY_PAPER_SPOT',
            json_object('_discovery_source','PPI_PRIMARY','ticker',?,'type',?,'market','BYMA','currency','ARS'))""",
            [(*k, AT.isoformat(), k[0], k[1]) for k in keys])
        c.executemany("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,1,'AVAILABLE','',?)",
                      [(*k, AT.isoformat()) for k in keys])
    return path


@pytest.fixture
def desk(tmp_path, monkeypatch):
    path = seed(tmp_path, monkeypatch)
    monkeypatch.setattr(panel, "_job", None)

    def show(now=AT, **params):
        monkeypatch.setattr(routes, "Store", partial(Store, now=now))
        content = routes.build_page(panel.PATH, params, path)[0]
        return BeautifulSoup(content, "html.parser").select_one("main")
    return path, show


def test_all_keys_are_searchable_with_distinct_terms_and_one_table(desk, monkeypatch):
    path, show = desk
    calls = []
    original = census.snapshot

    def count(*args):
        calls.append(args)
        return original(*args)
    monkeypatch.setattr(census, "snapshot", count)
    with PaperStore(str(path)).connect() as reader:
        before = reader.execute("PRAGMA data_version").fetchone()[0]
        main = show()
        assert main.select_one("#sector-coverage") and "Coverage causal" in main.text
        assert len(main.select("table")) == 1
        assert "recibo diario IOL verificable" in main.text
        assert {link["href"] for link in main.select("nav[aria-label='Alcance de cobertura'] a")} == {
            panel.PATH, *(panel.PATH + "?channel=" + name for name in ("claves", "sectores", "diarias"))}
        sector = show(channel="sectores")
        assert "FCI" in sector.text and "FUTUROS" in sector.text and "ACCIONES" in sector.text
        first = show(channel="claves", family="ACCIONES")
        assert len(first.select("tr[data-row]")) == 10 and "SECTOR_UNMAPPED_BINDING" in first.text
        assert "código de Caja" in first.text and "[REDACTED]" not in first.text
        assert "Evidencia faltante" in first.text and "Primer motivo excluyente" in first.text
        link = first.select_one(".pager a")["href"]
        params = dict(parse_qsl(urlsplit(link).query))
        assert params == {"offset": "10", "channel": "claves", "family": "ACCIONES"}
        last = show(**params)
        assert len(last.select("tr[data-row]")) == 3 and "Mostrar menos" in last.text
        ticker = show(channel="claves", q="x000")
        assert len(ticker.select("tr[data-row]")) == 2
        assert "A-24HS" in ticker.text and "INMEDIATA" in ticker.text
        assert "Valor de cuotaparte" in show(channel="claves", q="FONDO").text
        assert "Cierre de contrato A3" in show(channel="claves", q="DER").text
        assert not show(channel="claves", q="x000", family="FCI").select("tr[data-row]")
        assert not show(channel="claves", q="'><script>bad()</script>").select("script")
        assert len(calls) == 1 and reader.execute("PRAGMA data_version").fetchone()[0] == before
    show(channel="claves", now=AT + timedelta(seconds=panel._TTL + 1))
    assert len(calls) == 2
    monkeypatch.setenv("POROTA_BUILD_SHA", "b" * 40)
    show(channel="sectores", now=AT + timedelta(seconds=panel._TTL + 1))
    assert len(calls) == 3


def test_native_eod_progress_is_independent_from_the_structural_inventory(desk, monkeypatch):
    path, show = desk
    eod.collect(db_path=path, now=AT, client=Client(), max_steps=1)
    info = eod.read_receipt(path, AT)
    assert info["catalog_extension"]["unqueried"] > 0
    monkeypatch.setattr(census, "snapshot", lambda *_: pytest.fail("EOD scanned the physical inventory"))
    view = show(channel="diarias")
    assert "Obligatorias" in view.text and "Referencias del lote" in view.text
    assert "Universo diario adicional" in view.text and "Sin consultar" in view.text
    assert view.select_one("#daily-coverage")
    assert {cell.text for cell in view.select("td[data-label='Familia']")} == {
        key.split("|")[1] for key in info["catalog_extension"]["by_family"]}
    assert "Rueda del mercado" in view.text and "Causas" in view.text
    assert "PRIVATE_UNUSED_TEXT" not in view.text
    receipt = eod._read(eod.receipt_path(path))
    receipt["required_native_series"] = 999
    eod._write(eod.receipt_path(path), receipt)
    assert "recibo diario IOL verificable" in show(channel="diarias").text


def test_daily_ambiguity_is_visible_even_with_a_unique_scanner_term(desk):
    from tests.test_rc6_etf_native_paper_model import _store_merv_stock_reference

    path, show = desk
    now = AT + timedelta(days=11)
    _store_merv_stock_reference(PaperStore(path), now, attested=True)
    view = show(now=now, channel="claves", q="MERV", family="ETFS")
    rows = view.select("tr[data-row]")
    assert len(rows) == 2 and all("Escáner · serie diaria ambigua" in row.text for row in rows)
    t0 = next(row for row in rows if "INMEDIATA" in row.text)
    t1 = next(row for row in rows if "A-24HS" in row.text)
    assert "Requiere controles en rueda" in t0.text
    assert "Bloqueada" in t1.text and "Suscripción intradiaria ambigua" in t1.text
    assert "Identidad única por símbolo, mercado y plazo" in view.text


def test_unverified_extension_does_not_borrow_previous_observations(desk, monkeypatch):
    _, show = desk
    receipt = dict(session="2026-12-04", known_at=AT.isoformat(), verified_native_series=0,
                   required_native_series=0, reference_verified_native_series=0, reference_required_native_series=1,
                   catalog_extension={"state": "UNVERIFIED", "series": 999, "observed": 999})
    monkeypatch.setattr(eod, "read_receipt", lambda *_: receipt)
    view = show(channel="diarias")
    assert "Sin series" in view.text and "0 / 1" in view.text
    assert "999" not in view.text and "no acredita la extensión" in view.text
    assert not view.select("tr[data-row]")


def test_authenticated_http_navigation_to_sector_keys_and_daily_scope(desk, monkeypatch):
    path, _ = desk
    monkeypatch.setattr(routes, "Store", partial(Store, now=AT))

    def authorize(token, header, cookie):
        if header != "fixture":
            raise HTTPException(401)

    app = FastAPI()
    routes.install(app, authorize, lambda: str(path))
    with TestClient(app) as client:
        assert client.get(panel.PATH + "?channel=claves").status_code == 401
        client.headers["Authorization"] = "fixture"
        page = BeautifulSoup(client.get(panel.PATH).text, "html.parser")
        links = page.select("main nav[aria-label='Alcance de cobertura'] a")
        assert len(links) == 4
        for link in links:
            r = client.get(link["href"])
            assert r.status_code == 200 and r.headers["Cache-Control"].startswith("no-store")
            view = BeautifulSoup(r.text, "html.parser")
            assert len(view.select("table")) <= 1 and len(view.select("tr[data-row]")) <= 10
            assert view.select_one("main nav [aria-current=page]")["href"] == link["href"]
            assert not view.select(".subnav a[href*='channel=claves']")
            if "claves" in link["href"]:
                next_page = client.get(view.select_one(".pager a")["href"])
                assert next_page.status_code == 200 and "Mostrar menos" in next_page.text
                for button in view.select("tr[data-row] button[data-detail-dialog]"):
                    dialog = view.select_one("dialog#" + button["aria-controls"])
                    assert dialog and "Evidencia faltante" in dialog.text


def test_slow_refresh_does_not_queue_another_scan_or_expose_stale_data(desk, monkeypatch):
    _, show = desk
    started, finish = Event(), Event()
    calls = []

    def slow(*args):
        calls.append(args)
        started.set()
        finish.wait(timeout=5)
        raise ValueError("private database error")
    monkeypatch.setattr(census, "snapshot", slow)
    monkeypatch.setattr(panel, "_RESPONSE_BUDGET", .01)
    try:
        assert "segundo plano" in show(channel="sectores").text
        assert started.wait(timeout=1)
        assert "segundo plano" in show(channel="claves").text
        assert len(calls) == 1
    finally:
        finish.set()
    with pytest.raises(ValueError):
        panel._job[-1].result(timeout=2)
    view = show(channel="claves")
    assert "No se pudo verificar" in view.text and "private" not in view.text
    assert not view.select("tr[data-row]")

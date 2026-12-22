"""Exact-key pagination and reference-only coverage on the installed SQLite schema."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

from bs4 import BeautifulSoup
import pytest

from cu_history_store_v2_hf6 import DDL
from rc6_trader_dashboard import annual, history
from rc6_trader_dashboard.navigation import BY_KEY
from rc6_trader_dashboard.projection import Projection, Store, TZ
from rc6_trader_dashboard.routes import build_page


@pytest.fixture(scope="module")
def canonical(tmp_path_factory):
    path = tmp_path_factory.mktemp("annual") / "history.db"
    now = datetime.now(timezone.utc)
    today = now.astimezone(TZ).date()
    stamp = (now - timedelta(hours=1)).isoformat()
    with sqlite3.connect(path) as db:
        db.executescript(DDL)
        db.execute("""WITH RECURSIVE symbols(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM symbols WHERE n<799),
            days(d) AS (VALUES(0) UNION ALL SELECT d+1 FROM days WHERE d<359)
            INSERT INTO history_canonical_v2
            SELECT printf('T%04d',n),'ACCIONES','BYMA','ARS','A-24HS',date(?,printf('-%d days',d)),
            'RAW','RAW_NO_ADJUSTMENT',100,102,99,101+d/1000.0,10,'QUANTITY','FIXTURE',0,1,?,NULL,?,?,?,1,'{}'
            FROM symbols CROSS JOIN days""", (today.isoformat(), stamp, stamp, stamp, stamp))
        def add(symbol, market, currency, settlement, basis, adjustment, days, observed=stamp, adjusted=0):
            db.executemany("INSERT INTO history_canonical_v2 VALUES(" + ",".join("?" * 24) + ")",
                           ((symbol, "ACCIONES", market, currency, settlement, (today - timedelta(days=i)).isoformat(),
                             basis, adjustment, 110, 112, 109, 111, 1, "QUANTITY", "IOL_MCP", adjusted,
                             1, stamp, None, observed, stamp, stamp, i, "{}") for i in range(days)))
        add("GGAL", "BCBA", "UNKNOWN", "UNKNOWN", "SOURCE_REPORTED", "UNKNOWN:IOL_MCP", 218)
        add("T0008", "BYMA", "ARS", "A-24HS", "DIVIDEND", "ADJUSTMENT_A", 1, adjusted=1)
        add("T0008", "BYMA", "ARS", "A-24HS", "SPLIT", "ADJUSTMENT_B", 1, adjusted=1)
        add("T0008", "BYMA", "USD", "A-24HS", "RAW", "RAW_NO_ADJUSTMENT", 1)
        add("ZCLOCK", "BYMA", "ARS", "A-24HS", "RAW", "RAW_NO_ADJUSTMENT", 1,
            observed=(now + timedelta(days=2)).isoformat())
        add("ZCONFLICT", "BYMA", "ARS", "A-24HS", "RAW", "RAW_NO_ADJUSTMENT", 1, adjusted=1)
    return path


def query(href):
    return dict(parse_qsl(urlsplit(href).query))


def series_links(html):
    doc = BeautifulSoup(html, "html.parser")
    return [(a.get_text(), query(a["href"])) for a in doc.select("a[href^='/analitica/anual?identity=']")]


def paging(html, label):
    doc = BeautifulSoup(html, "html.parser")
    return query(doc.find("a", string=label)["href"])


def render(reader, filters):
    return annual.render(Projection(reader, filters), BY_KEY["analitica"], "anual")


def direct(symbol, market="BYMA", currency="ARS", settlement="A-24HS",
           basis="RAW", adjustment="RAW_NO_ADJUSTMENT"):
    return {"identity": json.dumps([symbol, "ACCIONES", market, currency, settlement]),
            "price_basis": basis, "adjustment_basis": adjustment}


def test_route_opens_exact_contract_and_218_bar_reference_from_selector(canonical, tmp_path, monkeypatch):
    observer = tmp_path / "observer.db"
    sqlite3.connect(observer).close()
    monkeypatch.setenv("HIST_DB_PATH", str(canonical))
    first, _ = build_page("/analitica/anual", {}, observer)
    links = series_links(first)
    assert len(links) == 10 and "HISTORY_READ_ERROR" not in first
    label, ref = links[0]
    assert "Referencia del proveedor" in label and json.loads(ref["identity"])[0] == "GGAL"
    assert "UNKNOWN" not in label and "moneda sin acreditar" in label
    assert "plazo sin acreditar" in label and "ajuste sin acreditar" in label
    assert ref["adjustment_basis"] == "UNKNOWN:IOL_MCP"
    detail, _ = build_page("/analitica/anual", ref, observer)
    assert all(value in detail for value in ("ANNUAL_REFERENCE_ONLY", "218 barras", "moneda", "plazo",
                                             "ajuste", "UNKNOWN:IOL_MCP", "IOL_MCP"))
    assert all(value not in detail for value in ("Sugerencia compra/venta", "Máxima caída del año", "Volatilidad realizada"))
    label, contract = links[1]
    assert "identidad y bases acreditadas" in label
    detail, _ = build_page("/analitica/anual", contract, observer)
    assert "Moneda ARS" in detail and "Último cierre" in detail and "FIXTURE" in detail
    assert "111,0000" not in detail and "ANNUAL_REFERENCE_ONLY" not in detail


def test_route_paginates_both_ways_across_multiple_bases_of_one_identity(canonical):
    first, _ = build_page("/analitica/anual", {}, canonical)
    next_query = paging(first, "Mostrar 10 más")
    assert next_query["offset"] == "10" and history.parse_cursor(next_query["history_cursor"])[0] == "after"
    second, _ = build_page("/analitica/anual", next_query, canonical)
    first_links, second_links = series_links(first), series_links(second)
    assert len(second_links) == 10 and not any(link in first_links for link in second_links)
    assert first_links[-1][1]["identity"] == second_links[0][1]["identity"]
    assert first_links[-1][1]["price_basis"] == "DIVIDEND" and second_links[0][1]["price_basis"] == "RAW"
    previous = paging(second, "Mostrar menos")
    assert previous["offset"] == "0" and history.parse_cursor(previous["history_cursor"])[0] == "before"
    back, _ = build_page("/analitica/anual", previous, canonical)
    assert series_links(back) == first_links and paging(back, "Mostrar 10 más") == next_query
    numbered, _ = build_page("/analitica/anual", {"offset": "10"}, canonical)
    assert series_links(numbered) == second_links
    historical, _ = build_page("/analitica/historico", next_query, canonical)
    assert paging(historical, "Mostrar menos") == previous
    assert "Lectura del selector" not in historical


def test_negative_clocks_exact_key_and_sql_reason(canonical, monkeypatch):
    with Store(canonical) as reader:
        assert "ANNUAL_NO_CANONICAL_BARS" in render(reader, direct("T0000", currency="USD"))
        wrong_clock = render(reader, direct("ZCLOCK"))
        assert "ANNUAL_PUBLICATION_CLOCK_UNVERIFIED" in wrong_clock and "Sugerencia compra/venta" not in wrong_clock
        conflict = render(reader, direct("ZCONFLICT"))
        assert "ANNUAL_REFERENCE_ONLY" in conflict and "consistencia" in conflict and "Último cierre" not in conflict
        bad = render(reader, {"history_cursor": "invalido"})
        assert "HISTORY_CURSOR_INVALID" in bad and "faltan la identidad" not in bad
        # Two wall-clock reads set the deadline and enter the loop. SQLite's actual
        # VM interrupts the first range of daily bars on the next progress callback.
        clock = iter((0., 0.))
        monkeypatch.setattr(history, "time", SimpleNamespace(monotonic=lambda: next(clock, 1.)))
        interrupted = render(reader, {})
        assert "SQLITE_INTERRUPT" in interrupted and "faltan la identidad" not in interrupted
        reader.connection.set_authorizer(
            lambda action, table, col, _database, _trigger: sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_READ and table == history.TABLE and col == "close" else sqlite3.SQLITE_OK)
        assert "SQLITE_AUTH" in render(reader, direct("T0000"))


def test_partial_schema_and_empty_catalog_have_distinct_reasons(tmp_path, monkeypatch):
    missing = tmp_path / "missing.db"
    monkeypatch.setenv("HIST_DB_PATH", str(tmp_path / "unmounted.db"))
    sqlite3.connect(missing).close()
    with Store(missing) as reader:
        absent = render(reader, {})
        assert "HISTORY_SOURCE_UNAVAILABLE" in absent and "HISTORY_SCHEMA_INCOMPLETE" not in absent

    partial = tmp_path / "partial.db"
    with sqlite3.connect(partial) as db:
        db.execute("CREATE TABLE history_canonical_v2(symbol TEXT)")
    with Store(partial) as reader:
        html = render(reader, {})
        assert "HISTORY_SCHEMA_INCOMPLETE" in html and "price_basis" in html
        assert "ANNUAL_NO_SELECTABLE_CANONICAL_SERIES" not in html
    empty = tmp_path / "empty.db"
    with sqlite3.connect(empty) as db:
        db.executescript(DDL)
    with Store(empty) as reader:
        html = render(reader, {})
        assert "ANNUAL_NO_CANONICAL_SERIES" in html and "HISTORY_SCHEMA_INCOMPLETE" not in html


@pytest.mark.parametrize(("index", "value"), [(0, "N/A"), (1, "FAMILIA_IGNORADA"), (2, "N/D"),
                                               (3, "NULL"), (4, "NONE"), (6, "UNVERIFIED")])
def test_legacy_placeholders_cannot_authorize_a_contractual_comparison(index, value):
    key = ["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS", "RAW", "RAW_NO_ADJUSTMENT"]
    assert not annual._limits(key)
    key[index] = value
    assert annual._limits(key)


def test_full_source_reported_adjustment_survives_http_and_pager(tmp_path):
    from cu_history_store_v2_hf6 import PPI_REPORTED, source_reported_adjustment
    file = tmp_path / "reported.db"
    key = source_reported_adjustment(PPI_REPORTED, "F" * 80)
    assert len(key) > 80
    stamp = datetime.now(timezone.utc) - timedelta(minutes=2)
    with sqlite3.connect(file) as db:
        db.executescript(DDL)
        db.execute("""INSERT INTO history_canonical_v2 VALUES(
            'TEST','ACCIONES','PPI','UNKNOWN','A-24HS',?,'SOURCE_REPORTED',?,
            1,1,1,1,1,'QUANTITY',?,0,1,?,NULL,?,?,?,1,'{}')""",
            (stamp.astimezone(TZ).date().isoformat(), key, PPI_REPORTED, *(stamp.isoformat(),) * 4))
    html, _ = build_page("/analitica/anual", {}, file)
    _, filters = series_links(html)[0]
    assert filters["adjustment_basis"] == key
    detail, _ = build_page("/analitica/anual", filters, file)
    assert "ANNUAL_REFERENCE_ONLY" in detail and key in detail and "1 barra consultada" in detail


def test_historical_table_and_dialog_distinguish_same_symbol_market_and_settlement(tmp_path):
    path = tmp_path / "history.db"
    stamp = "2026-12-18T20:01:00+00:00"
    identities = {("BYMA", "A-24HS"), ("BYMA", "INMEDIATA"), ("BCBA", "A-24HS")}
    with sqlite3.connect(path) as db:
        db.executescript(DDL)
        db.executemany("INSERT INTO history_canonical_v2 VALUES(" + ",".join("?" * 24) + ")",
                       (("GGAL", "ACCIONES", market, "ARS", settlement, "2026-12-18",
                         "RAW", "RAW_NO_ADJUSTMENT", 100, 102, 99, 101, 10, "QUANTITY", "FIXTURE",
                         0, 1, stamp, None, stamp, stamp, stamp, 1, "{}")
                        for market, settlement in identities))
    html, _ = build_page("/analitica/historico", {}, path)
    view = BeautifulSoup(html, "html.parser")
    seen = set()
    for row in view.select("tr[data-row]"):
        identity = tuple(row.select_one(f"td[data-label='{label}']").get_text(strip=True)
                         for label in ("Mercado", "Plazo de liquidación"))
        assert identity in identities
        detail = {part.dt.get_text(strip=True): part.dd.get_text(strip=True)
                  for part in row.select("dialog dl > div")}
        assert (detail["Mercado"], detail["Plazo de liquidación"]) == identity
        seen.add(identity)
    assert seen == identities
    assert {(ident[2], ident[4]) for _, params in series_links(html)
            for ident in [json.loads(params["identity"])]} == identities

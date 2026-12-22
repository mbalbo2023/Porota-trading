"""Published family references are navigable and retain their original authority."""
from html import unescape
import re
import sqlite3
from urllib.parse import parse_qsl, urlsplit

import pytest

from rc6_trader_dashboard import family_sources
from rc6_trader_dashboard.routes import build_page
from scripts.porota_validate_deploy_artifact import is_runtime_relevant


@pytest.fixture
def rendered(tmp_path, monkeypatch):
    db = tmp_path / "paper.sqlite"
    sqlite3.connect(db).close()
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")

    def render(path="/trading", **params):
        return build_page(path, params, db)[0]

    return render


def test_family_sources_reachable_on_both_paper_menus(rendered):
    for path in ("/trading", "/universo/familias"):
        assert "Fuentes por familia</a>" in rendered(path)
        page = rendered(path, family_view="fuentes")
        for family, label in family_sources.FAMILIES.items():
            assert f"family={family}'>{label}</a>" in page
        assert "2026-12-04" in page and "Volver a seguimiento PAPER" in page
    assert is_runtime_relevant("docs/audit/RC6_FAMILY_SOURCES_2026-12-04.json")
    assert not is_runtime_relevant("docs/audit/ws13_metadata_values.json")


@pytest.mark.parametrize("family,term,fact,pending", [
    ("ACCIONES", "GGAL", "4 compras y 3 ventas PAPER", "puntaje mínimo"),
    ("CEDEARS", "XLU", "15:1 CEDEARs por subyacente", "mercado del subyacente"),
    ("BONOS", "AL30", "2030-07-09", "precio y profundidad"),
    ("LETRAS", "D29E7", "El simulador de IOL no devolvió", "evidencia del pago"),
    ("OBLIGACIONES", "YMCJO", "2033-09-30", "identidad exacta"),
    ("ETFS", "MERV", "MERV · INMEDIATA", "comisión específica"),
    ("OPCIONES", "GFGC2400DI", "Aviso BYMA 19046", "cotización contemporánea"),
    ("FUTUROS", "DLR", "nominal USD 1.000", "margen vigente"),
    ("CAUCIONES", "USD", "Tasa sin publicar", "tasa y monto vigentes"),
    ("FCI", "3697", "12.769453 ARS al 2026-12-03", "liquidación de suscripción"),
])
def test_dated_references_and_relevant_gate(rendered, family, term, fact, pending):
    page = rendered(family_view="fuentes", family=family, q=term)
    assert fact in page and pending in page and "04/12 15:02:33 ART" in page
    assert "Seguimiento PAPER por familia</h2>" not in page


@pytest.mark.parametrize("family,total", [("CEDEARS", 199), ("OPCIONES", 346)])
def test_all_symbols_have_a_bounded_page_and_search(rendered, family, total):
    params = dict(family_view="fuentes", family=family)
    symbols = set()
    while True:
        page = rendered(**params)
        names = re.findall("<th scope='row'>([^<]+)</th>", page)
        assert 0 < len(names) <= 10 and not symbols.intersection(names)
        symbols.update(names)
        next_page = re.search(r"href='([^']+)'[^>]*>Mostrar 10 más</a>", page)
        if not next_page:
            break
        params = dict(parse_qsl(urlsplit(unescape(next_page[1])).query))
        assert params["family"] == family and params["family_view"] == "fuentes"
    assert len(symbols) == total
    if family == "CEDEARS":
        assert {"CORN", "EMBJ", "XLU"} <= symbols
    empty = rendered(family_view="fuentes", family=family, q="<sin resultados>")
    assert "Sin coincidencias" in empty and "<sin resultados>" not in empty


def test_missing_or_modified_record_does_not_replace_live_paper(rendered, tmp_path, monkeypatch):
    candidate = tmp_path / "record.json"
    monkeypatch.setattr(family_sources, "RECORD", candidate)
    family_sources._record.cache_clear()
    try:
        for attempt in range(2):
            if attempt:
                candidate.write_text('{"families": {}}')
            assert "registro legible" in rendered(family_view="fuentes", family="FCI")
            assert "Fuentes por familia</a>" in rendered()
    finally:
        family_sources._record.cache_clear()


def test_fci_reference_detail_shows_two_observed_closes_and_missing_quotes(rendered):
    page = rendered(family_view="fuentes", family="FCI", q="IOLCAMA")
    assert "Dos cierres coinciden con IOL Cash Management - Clase A" in page
    assert "CAFCI 3697" in page and "12.815083 el 2026-12-04" in page
    assert "05/12 11:04:48 ART" in page
    assert "dos cierres del 2026-12-03 y 2026-12-04" in rendered(family_view="fuentes", family="FCI", q="BAVPESA")
    assert is_runtime_relevant("docs/audit/RC6_FCI_IOL_CAFCI_2026-12-05.json")


def test_fixed_income_desk_links_all_three_family_shadow_models(tmp_path, monkeypatch):
    from bs4 import BeautifulSoup
    from rc6_trader_dashboard.family_execution import FAMILY_NAMES
    from rc6_trader_dashboard.routes import build_page

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    html, _ = build_page("/trading/renta-fija", {}, tmp_path / "missing.db")
    view = BeautifulSoup(html, "html.parser")
    nav = view.select_one("nav[aria-label='Motores SHADOW']")
    assert nav
    expected = {"BONOS", "LETRAS", "OBLIGACIONES"}
    links = {dict(parse_qsl(urlsplit(a["href"]).query))["family"]: a.get_text(strip=True) for a in nav.select("a")}
    assert links == {family: "Resultados SHADOW de " + FAMILY_NAMES[family] for family in expected}

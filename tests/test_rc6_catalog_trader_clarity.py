"""Trader presentation is distinct from source evidence and entry authority."""
from copy import deepcopy

from xml.etree import ElementTree

from rc6_trader_dashboard.components import definition_list
from rc6_trader_dashboard.views_instruments import CATALOG, catalog_detail


def _facts(row):
    html = definition_list(row, catalog_detail(row))
    dom = ElementTree.fromstring(html)
    return {"".join(block.find("dt").itertext()): "".join(block.find("dd").itertext())
            for block in dom.findall("div")}, html


def test_catalog_metadata_readable_preserves_original_and_explicit_missing():
    row = {"metadata": {"expiry": None, "minimum": 0, "rate": "0.05", "right": "",
                        "has_margin": False, "other": {"strike": 123, "currency": "ARS"},
                        "values": [None, 4], "api_token": "PRIVATE_SECRET_MARKER",
                        "ticker": "<script>alert(1)</script>"},
           "status": "AVAILABLE", "capability": "EQUITY", "identity": "EXACT_SOURCE_IDENTITY"}
    origin = deepcopy(row["metadata"])
    facts, html = _facts(row)
    assert row["metadata"] == origin
    assert row["status"] == "AVAILABLE" and row["capability"] == "EQUITY"
    assert row["identity"] == "EXACT_SOURCE_IDENTITY"
    assert facts["Ficha · Mínimo"] == "0"
    assert facts["Ficha · Tasa publicada"] == "0.05"
    assert facts["Ficha · has_margin"] == "No"
    assert facts["Ficha · other · Precio de ejercicio"] == "123"
    assert facts["Ficha · other · Moneda"] == "ARS"
    assert facts["Ficha · values · 2"] == "4"
    unavailable = facts["Campos sin dato publicado en la ficha"]
    assert "Vencimiento del contrato" in unavailable and "Derecho de opción" in unavailable and "values · 1" in unavailable
    assert facts["Estado del inventario de origen"] == "Disponible (AVAILABLE)"
    assert facts["Capacidad contractual publicada por la regla · sujeta a identidad y plazo"] == "Renta variable (EQUITY)"
    assert "PRIVATE_SECRET_MARKER" not in html and "<script>" not in html
    assert "Datos publicados en la ficha" not in facts
    assert all(field.label == "Plazo de liquidación" for field in CATALOG if field.key == "settlement")


def test_catalog_display_bound_does_not_change_source_metadata():
    row = {"metadata": {"oversize": "x" * 9000, "nested": list(range(100))}}
    origin = deepcopy(row["metadata"])
    facts, _ = _facts(row)
    assert row["metadata"] == origin
    assert "Ficha · nested · 64" in facts and "Ficha · nested · 65" not in facts
    assert "64" in facts["Límite de presentación"]
    assert "8.192" in facts["Límite de presentación"]
    assert "Ficha · oversize" not in facts


def test_missing_or_unsupported_provider_never_claims_operational_authority():
    from types import SimpleNamespace
    from unittest.mock import patch
    from rc6_trader_dashboard import views_instruments as instruments

    page = SimpleNamespace(rows=[], reason="", state="AVAILABLE")
    for provider in ({}, {"market_provider": "PPI"}, {"market_provider": "unknown"}):
        p = SimpleNamespace(filters={"identity": "EXACT_SOURCE_IDENTITY"}, catalog=lambda: page, **provider)
        with patch.object(instruments, "prepare_catalog", lambda value: value), \
             patch.object(instruments, "contracts", lambda projection: page), \
             patch.object(instruments, "render_table", lambda *args, **kwargs: kwargs["note"]):
            for tab in ("buscador", "contrato", "evidencia"):
                content = instruments.render(p, None, tab)
                assert "Fuente operativa no acreditada" in content
                assert "PPI es la fuente primaria" not in content
                assert "no acredita" in content or "no acreditan" in content

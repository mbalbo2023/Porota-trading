"""Inventory scope must follow the execution-family contract, not alias shortcuts."""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from rc6_trader_dashboard.datasets import family_catalog_counts
from rc6_trader_dashboard.projection import Projection, Store, Page
from rc6_trader_dashboard.views_trading import prepare_catalog, reference_catalog_panel


def test_exploratory_inventory_never_credits_paper_family_counts():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "mixed.db"
        with sqlite3.connect(path) as db:
            db.executescript("""
            CREATE TABLE financial_instrument_catalog(instrument_type,last_seen_at);
            CREATE TABLE candidate_identity_v2(instrument_type,can_simulate,status,checked_at);
            """)
            for family in ("ACCIONES", "ACCIONES_USA", "ACCIONESUSA", "FCI", "FCI_EXTERIOR",
                           "FCIEXTERIOR", "FCI_LOCAL", "INDICES", "LEBAC", "LICITACIONES"):
                at = "2026-12-20T15:00:00Z"
                db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?)", (family,at))
                db.execute("INSERT INTO candidate_identity_v2 VALUES(?,1,'AVAILABLE',?)",(family,at))
        with Store(path, now=datetime(2026,12,20,16,tzinfo=timezone.utc)) as store:
            p = Projection(store)
            p.market_provider = "PPI"
            paper = family_catalog_counts(p)
            shadow = family_catalog_counts(p, reference_only=True)
            assert len(paper) == 10
            assert (paper["ACCIONES"]["catalog_variants"],paper["ACCIONES"]["ready"]) == (1,1)
            assert paper["FCI"]["catalog_variants"] == 2
            assert paper["LETRAS"]["catalog_variants"] == 1
            assert sum(r["catalog_variants"] for r in paper.values()) == 4
            assert shadow["ACCIONES_USA"]["catalog_variants"] == 2
            assert shadow["FCI_EXTERIOR"]["ready"] == 2
            assert shadow["INDICES"]["catalog_variants"] == 1
            markup = reference_catalog_panel(p)
            assert "fuera de las 10 familias PAPER" in markup
            assert "no otorgan admisión" in markup
            assert "/instrumentos?family=ACCIONESUSA" in markup
            assert "/instrumentos?family=ACCIONES_USA" in markup


def test_reference_status_never_implies_paper_authority():
    rows = [
        {"family": family, "readiness": "CATALOG_ELIGIBLE", "identity_check": "Ficha corroborada por IOL"}
        for family in ("ACCIONES_USA", "INDICES", "FCIEXTERIOR")
    ]
    rows.append({"family": "ACCIONES_USA", "readiness": "CATALOG_AMBIGUOUS"})
    page = prepare_catalog(Page("fixture", rows, len(rows), "AVAILABLE"))
    for row in page.rows[:3]:
        assert row["contract_readiness"] == "Referencia de mercado · sin admisión PAPER · Ficha corroborada por IOL"
        assert "no permiso PAPER" in row["candidate_evaluation"]
        assert "sin admisión PAPER" in row["catalog_scope_reason"]
    assert page.rows[-1]["contract_readiness"] == "Identidad de catálogo ambigua"


def test_absent_reference_table_never_shows_zero():
    with TemporaryDirectory() as directory:
        path = Path(directory) / "absent.db"
        with sqlite3.connect(path):
            pass
        with Store(path, now=datetime(2026,12,20,16,tzinfo=timezone.utc)) as store:
            p = Projection(store)
            p.market_provider = "PPI"
            markup = reference_catalog_panel(p)
            assert markup.count("Inventario sin lectura acreditada") == 3
            assert "0 variantes" not in markup

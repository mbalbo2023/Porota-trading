from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rc6_trader_dashboard.components import Field, value_html
from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.routes import build_page


NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
STAMP = (NOW - timedelta(seconds=8)).isoformat()
REJECTED = {"state": "NO_VERIFICADO", "reason": "COMMITTED_GENERATION_REJECTED", "report": {}}


class WheelDashboardTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "observer.db"
        self.enterContext(patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}))
        self.enterContext(patch("rc6_trader_dashboard.routes.Store", side_effect=lambda path: Store(path, now=NOW)))
        self.shadow = self.enterContext(patch("rc6_trader_dashboard.projection.read_shadow", return_value=REJECTED))
        with sqlite3.connect(self.database) as db:
            db.executescript("""
                CREATE TABLE observer_state(id, mode, session_state, heartbeat_at, last_market_data_at, real_orders_sent);
                CREATE TABLE api_health(component, state, checked_at);
                CREATE TABLE candidate_identity_v2(ticker, instrument_type, market, currency, settlement,
                    can_simulate, status, checked_at, detail);
                CREATE TABLE financial_instrument_catalog(ticker, instrument_type, market, currency,
                    settlement, settlement_source, description, last_seen_at, metadata_json);
                CREATE TABLE intraday_scalping_worker_state(id, heartbeat_at, state, confirmed_identities,
                    candidates, detail);
                CREATE TABLE report_registry(id, created_at, report_type, state, pdf_path, detail);
            """)
            db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER','MARKET_OPEN',?,?,0)", (STAMP, STAMP))
            db.executemany("INSERT INTO api_health VALUES(?,?,?)", [
                ("IOL_REST_AUTH", "VERDE", STAMP), ("IOL_REST_MARKETDATA", "AMARILLO", STAMP),
            ])
            variants = [("AAL", "CEDEARS", "BYMA", "ARS", "A-24HS"),
                        ("AAL", "CEDEARS", "BYMA", "UNKNOWN", "A-24HS"),
                        ("42986", "BONOS", "BYMA", "ARS", "A-24HS")]
            for variant in variants:
                complement = variant[3] == "UNKNOWN"
                source = "BYMA_PUBLIC_COMPLEMENTARY" if complement else "PPI_PRIMARY"
                db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?)",
                           (*variant, source if complement else "REQUEST_CANDIDATE", "", STAMP,
                            json.dumps({"_discovery_source": source})))
                db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,0,'AVAILABLE',?,'BLOCKED')",
                           (*variant, STAMP))
            sample = {"evaluated": [variants[0]], "reason": "IOL_SCALPING_WINDOW_WARMING",
                      "priority_source": "BASELINE", "priority_reason": "COMMITTED_GENERATION_REJECTED"}
            db.execute("INSERT INTO intraday_scalping_worker_state VALUES(1,?,'OBSERVING_IOL',0,0,?)",
                       (STAMP, json.dumps(sample)))
            db.executemany("INSERT INTO report_registry VALUES(?,?,'WEEKLY','AMARILLO','/private/report.pdf',?)", [
                (1, STAMP, "A877; CONTENIDO_NO_VERIFICADO: cobertura parcial"),
                (2, STAMP, "legacy"),
            ])

    def page(self, route, **filters):
        return build_page(route, filters, self.database)[0]

    def test_rejected_shadow_keeps_catalog_and_market_clock_visible(self):
        trading = self.page("/trading")
        self.assertIn("Seguimiento PAPER por familia", trading)
        self.assertIn("Ver observación SHADOW", trading)
        self.assertNotIn("Estado de estrategia", trading)
        self.assertNotIn("Autoridad de entrada", trading)
        shadow = self.page("/trading", family_view="shadow")
        self.assertIn("Aptitud del catálogo por familia", shadow)
        self.assertIn("Volver a seguimiento PAPER", shadow)
        universe = self.page("/universo")
        self.assertIn("Embudo sin un corte verificable", universe)
        self.assertIn("11:59:52 ART", universe)
        self.assertIn("aún no acredita la vigencia del dato de mercado", universe)
        self.assertIn("Autenticación IOL REST", universe)
        self.assertIn("Hora del corte", universe)
        signals = self.page("/analitica/senales")
        self.assertIn("Total de filas sin acreditar", signals)
        self.assertNotIn("0 de", signals)

    def test_scalping_and_fixed_income_keep_variant_evidence_exact(self):
        scalping = self.page("/trading/scalping")
        self.assertIn("AAL · CEDEARS · BYMA · ARS · A-24HS", scalping)
        self.assertIn("Ventanas confirmadas", scalping)
        self.assertIn("Selección base", scalping)
        self.assertIn("Moneda sin acreditar para esta variante", scalping)
        self.assertIn("BYMA_PUBLIC_COMPLEMENTARY", scalping)
        self.assertNotIn("AAL · CEDEARS · BYMA · UNKNOWN", scalping)
        fixed = self.page("/trading/renta-fija")
        self.assertIn("Símbolo del catálogo", fixed)
        self.assertIn("42986", fixed)
        self.assertIn("Plazo solicitado, pendiente de acreditar", fixed)
        self.assertIn("PPI_PRIMARY", fixed)

    def test_stale_worker_does_not_show_a_current_variant_list(self):
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE intraday_scalping_worker_state SET heartbeat_at=?",
                       ((NOW - timedelta(hours=1)).isoformat(),))
        scalping = self.page("/trading/scalping")
        self.assertIn("Venció el último corte del worker SCALPING", scalping)
        self.assertNotIn("Ver variantes evaluadas", scalping)

    def test_published_empty_signals_are_distinct_from_a_missing_dataset(self):
        published = {"state": "COMMITTED_COHERENT_SHADOW", "reason": "", "status": {},
                     "report": {"as_of": STAMP, "entry_signal_lab": {"rows": []}}}
        self.shadow.return_value = published
        self.assertIn("0 de 0", self.page("/analitica/senales"))
        self.shadow.return_value = {**published, "report": {"as_of": STAMP}}
        self.assertIn("Total de filas sin acreditar", self.page("/analitica/senales"))

    def test_report_links_depend_on_the_registry_provenance_marker(self):
        page = self.page("/analitica/reportes")
        self.assertIn("href='/api/reports/1/pdf'", page)
        self.assertNotIn("href='/api/reports/2/pdf'", page)
        self.assertNotIn("/private/report.pdf", page)
        self.assertNotIn("href", value_html({"download": "//example.org/report.pdf"},
                                           Field("download", "PDF", "report_download")))

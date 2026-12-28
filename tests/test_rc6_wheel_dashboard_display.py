from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rc6_trader_dashboard.components import Field, value_html
from rc6_trader_dashboard.projection import Projection, Store
from rc6_trader_dashboard.routes import build_page


NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
STAMP = (NOW - timedelta(seconds=8)).isoformat()


class WheelDashboardTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.database = Path(folder) / "observer.db"
        self.enterContext(patch.dict(os.environ, {"POROTA_RC6_MARKET_PROVIDER": "IOL_REST"}))
        self.enterContext(patch("rc6_trader_dashboard.routes.Store", side_effect=lambda path: Store(path, now=NOW)))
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
                      "priority_source": "BASELINE", "priority_reason": "PAPER_SELECTION_NOT_PUBLISHED"}
            db.execute("INSERT INTO intraday_scalping_worker_state VALUES(1,?,'OBSERVING_IOL',0,0,?)",
                       (STAMP, json.dumps(sample)))
            db.executemany("INSERT INTO report_registry VALUES(?,?,'WEEKLY','AMARILLO','/private/report.pdf',?)", [
                (1, STAMP, "A877; CONTENIDO_NO_VERIFICADO: cobertura parcial"),
                (2, STAMP, "legacy"),
            ])

    def page(self, route, **filters):
        return build_page(route, filters, self.database)[0]

    def test_missing_native_selection_keeps_catalog_and_market_clock_visible(self):
        trading = self.page("/trading")
        self.assertIn("Seguimiento PAPER por familia", trading)
        self.assertIn("Fuentes por familia", trading)
        self.assertNotIn("Estado de estrategia", trading)
        self.assertNotIn("Autoridad de entrada", trading)
        sources = self.page("/trading", family_view="fuentes")
        self.assertIn("Fuentes por familia", sources)
        self.assertIn("Volver a seguimiento PAPER", sources)
        universe = self.page("/universo")
        self.assertIn("Embudo de observación sin corte verificable", universe)
        self.assertIn("No se acredita la identidad de la base PAPER consultada.", universe)
        self.assertNotIn("id='operational-strip'", universe)
        # A valid local dataset without a current native selector publication
        # must still fail closed, and may not create any artifact on read.
        from cg_paper_workspace import mark_new_database
        with sqlite3.connect(self.database) as db:
            mark_new_database(db)
        with Store(self.database, now=NOW) as store:
            p = Projection(store)
            self.assertIsNotNone(p.paper_selection_source_identity)
            self.assertEqual(p.paper_selection["reason"], "PAPER_SELECTION_NOT_PUBLISHED")
            self.assertIsNone(p.counts()["HOT"])
            self.assertFalse(p.paper_selection_root.exists())
        missing = self.page("/universo")
        self.assertIn("Embudo de observación sin corte verificable", missing)
        self.assertNotIn("HOT prospectivos", missing)
        live = self.page("/en-vivo")
        self.assertIn("11:59:52 ART", live)
        self.assertRegex(live, r"Última recepción de mercado del scanner</b><span>[^<]*11:59:52 ART.*?"
                               r"data-status='FRESH'.*?Control IOL .*?data-status='AMARILLO'")
        self.assertIn("Autenticación IOL REST", live)
        self.assertIn("Hora del corte", live)
        signals = self.page("/analitica/senales")
        self.assertIn("Total de filas sin acreditar", signals)
        self.assertNotIn("0 de", signals)

    def test_yellow_check_preserves_only_the_scanners_exact_iol_trade_and_book(self):
        key = ["GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS"]
        captured = (NOW - timedelta(minutes=18)).isoformat()
        trade = (NOW - timedelta(minutes=18, seconds=3)).isoformat()
        book = (NOW - timedelta(minutes=18, seconds=1)).isoformat()
        evidence = {"identity": key, "trade_at": trade, "received_at": book, "gateway_generation": "a" * 64}
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE observer_state SET last_market_data_at=?", (captured,))
            db.execute("""CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol,asset_class,market,currency,
                settlement,trade_at,book_at,observed_at,source,metadata_source,last_kind,iol_trade_evidence)""")
            db.execute("CREATE INDEX idx_rc6_market_snapshot_observed_jd ON market_snapshots(julianday(observed_at),id)")
            db.execute("INSERT INTO market_snapshots VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (*key, trade, book, captured, "PRODUCTION_PAPER", "IOL_REST", "TRADE", json.dumps(evidence)))
            # A later book from the exit reader and the current health check
            # provide no fresh scanner trade for this receipt.
            db.executemany("INSERT INTO market_snapshots(observed_at,last_kind) VALUES(?,'EXIT')",
                           [(STAMP,)] * 503)
        with Store(self.database, now=NOW) as store:
            row = next(row for row in Projection(store).sources().rows if row["component"] == "IOL_REST_MARKETDATA")
        self.assertEqual((row["state"], row["check_freshness"], row["data_freshness"]), ("AMARILLO", "FRESH", "STALE"))
        self.assertEqual((row["provider_clock"], row["book_clock"], row["receipt_clock"]), (trade, book, captured))
        self.assertIn("GGAL / ACCIONES / BYMA / ARS / A-24HS", row["data_quality"])
        rendered = self.page("/en-vivo/fuentes")
        self.assertIn("Reloj del libro del mismo recibo", rendered)
        self.assertIn("Última recepción de mercado del scanner", self.page("/en-vivo"))
        with sqlite3.connect(self.database) as db:
            evidence["identity"] = ["CEPU", *key[1:]]
            db.execute("UPDATE market_snapshots SET iol_trade_evidence=? WHERE id=1", (json.dumps(evidence),))
        with Store(self.database, now=NOW) as store:
            self.assertIsNone(Projection(store).iol_scanner_sample["provider_clock"])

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

    def test_empty_native_decisions_are_distinct_from_a_missing_dataset(self):
        self.assertIn("Total de filas sin acreditar", self.page("/analitica/senales"))
        with sqlite3.connect(self.database) as db:
            db.execute("""CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY, source TEXT,
                strategy_version TEXT, decision_key TEXT, decided_at TEXT, symbol TEXT,
                action TEXT, score TEXT, reason TEXT, features_json TEXT)""")
        page = self.page("/analitica/senales")
        self.assertIn("Señales factuales PAPER", page)
        self.assertIn("0 de 0", page)
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO paper_decisions VALUES(1,'LEGACY_IMPORT','v1','historic',?,"
                       "'OLD_SIGNAL','BUY','0.9','HISTORICAL_RECEIPT','{}')", (STAMP,))
        page = self.page("/analitica/senales")
        self.assertIn("0 de 0", page)
        self.assertNotIn("OLD_SIGNAL", page)

    def test_report_links_depend_on_the_registry_provenance_marker(self):
        page = self.page("/analitica/reportes")
        self.assertIn("href='/api/reports/1/pdf'", page)
        self.assertNotIn("href='/api/reports/2/pdf'", page)
        self.assertNotIn("/private/report.pdf", page)
        self.assertNotIn("href", value_html({"download": "//example.org/report.pdf"},
                                           Field("download", "PDF", "report_download")))

"""Bounded UI contract regressions for the RC6 #732 findings."""
import unittest
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import da_dashboard_ux_hf6 as legacy_ux
import bg_paper_dashboard as legacy_dashboard
from er_dashboard_truth_projection_rc6 import normalize_family
from rc6_trader_dashboard import components, view_common, views_analytics, views_home, views_instruments, views_trading, views_universe
from rc6_trader_dashboard.datasets import paper_family_activity
from rc6_trader_dashboard.projection import Page, Projection, Store


class FamilyUiContractTests(unittest.TestCase):
    def test_repeated_identity_has_distinct_row_dialog_targets(self):
        identity = '["AL30","BONOS","BYMA","ARS","A-24HS"]'
        page = Page("market_snapshots", [
            {"identity": identity, "symbol": "AL30", "last": "100"},
            {"identity": identity, "symbol": "AL30", "last": "101"},
        ], 2, "AVAILABLE")
        markup = components.table(page, "Mercado", components.fields("symbol|Ticker;last|Último"),
                                  table_id="market")
        row_ids = re.findall(r"<tr id='([^']+)' data-row='true'>", markup)
        self.assertEqual(len(row_ids), 2)
        self.assertEqual(len(set(row_ids)), 2)
        for row_id in row_ids:
            self.assertIn(f"data-detail-dialog='{row_id}-dialog'", markup)
            self.assertIn(f"<dialog id='{row_id}-dialog'", markup)

    def test_all_ten_paper_families_visible_without_claiming_readiness(self):
        canonical = {
            "ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS",
            "OBLIGACIONES", "OPCIONES", "FUTUROS", "CAUCIONES", "FCI",
        }
        self.assertEqual(legacy_ux.OPERATIONAL_FAMILIES, canonical)
        legacy_ux.assert_ux_invariants()
        self.assertIn("ETFS", legacy_ux.families_for_group("etf"))
        self.assertIn("OBLIGACIONES", legacy_ux.families_for_group("on"))
        self.assertIn("OBLIGACIONES", views_trading.FAMILY_GROUPS["renta-fija"])
        self.assertIn("metadata.nominal_unit", [f.key for f in views_instruments.family_fields("OBLIGACIONES")])

    def test_paper_families_use_only_current_release_cycle_and_factual_decision(self):
        now = datetime(2026, 12, 4, 13, 42, tzinfo=timezone.utc)
        started = "2026-12-04T13:41:00+00:00"
        finished = "2026-12-04T13:41:55+00:00"
        scan = {"source_sha": "a" * 40, "source_tree": "b" * 40, "complete": True,
                "eligible": {"ACCIONES": 78, "BONOS": 3}, "selected": {"BONOS": 1}, "fresh_pairs": {"BONOS": 1}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "family-ledger.db"
            with sqlite3.connect(path) as db:
                db.executescript("""CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,started_at,finished_at,detail);
                  CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY,source,decision_key,action,decided_at,features_json,reason);
                  CREATE TABLE paper_caucion_cash_sweep_state(id INTEGER PRIMARY KEY,heartbeat_at,code,real_orders_sent);""")
                db.execute("INSERT INTO universe_cycle_metrics VALUES(1,?,?,?)",
                           (started, finished, "Factura de ciclo " + json.dumps({"paper_family_scan": scan})))
                db.execute("INSERT INTO paper_decisions VALUES(1,?,?,?,?,?,?)",
                           ("PRODUCTION_PAPER", "FI_EVIDENCE_GATED_PAPER_V1:AL30:BONOS:A-24HS:ARS:BYMA:BUCKET:HOLD",
                            "HOLD", finished, json.dumps({"reason_code": "FI_EVIDENCE_RELEASE_PIN_MISSING"}), "HOLD"))
                db.execute("INSERT INTO paper_caucion_cash_sweep_state VALUES(1,?,?,0)",
                           (finished, "SWEEP_WINDOW_NOT_OPEN"))
            with patch.dict("os.environ", {"POROTA_BUILD_SHA": scan["source_sha"], "POROTA_CANDIDATE_TREE_SHA": scan["source_tree"]}):
                with Store(path, now=now) as store:
                    rows = {r["family"]: r for r in paper_family_activity(Projection(store)).rows}
                self.assertEqual(set(rows), legacy_ux.OPERATIONAL_FAMILIES)
                self.assertEqual((rows["BONOS"]["eligible"], rows["BONOS"]["fresh_pairs"]), (3, 1))
                self.assertEqual(rows["BONOS"]["reason"], "Falta el manifiesto aprobado de renta fija")
                self.assertEqual((rows["ETFS"]["eligible"], rows["ETFS"]["state"]), (0, "Sin variantes en el escáner"))
                self.assertEqual(rows["CAUCIONES"]["reason"], "La ventana de colocación está cerrada")
                self.assertIsNone(rows["FUTUROS"]["eligible"])
                with Store(path, now=now.replace(minute=50)) as store:
                    stale = {r["family"]: r for r in paper_family_activity(Projection(store)).rows}
                self.assertIsNone(stale["BONOS"]["eligible"])
                self.assertEqual(stale["BONOS"]["state"], "Sin corte vigente")
            with patch.dict("os.environ", {"POROTA_BUILD_SHA": "c" * 40, "POROTA_CANDIDATE_TREE_SHA": scan["source_tree"]}):
                with Store(path, now=now) as store:
                    mismatched = {r["family"]: r for r in paper_family_activity(Projection(store)).rows}
                self.assertIsNone(mismatched["ACCIONES"]["fresh_pairs"])

    def test_legacy_aliases_do_not_duplicate_family_rows_or_totals(self):
        for group in legacy_ux.FAMILY_GROUPS:
            families = [normalize_family(family) for family in legacy_ux.families_for_group(group)]
            self.assertEqual(len(families), len(set(families)), group)
        truth = {"readiness": {"families": [{"family": "OBLIGACIONES", "runtime_ready": 3,
                                                  "candidate_total": 5, "catalog_total": 5}]},
                 "contract": {"families": []}}
        rows = legacy_dashboard._family_ux_snapshot(
            legacy_ux.families_for_group("on"), truth=truth, paper_history={})
        self.assertEqual([(row["family"], row["ready"]) for row in rows], [("OBLIGACIONES", 3)])

    def test_catalog_state_explains_its_limited_authority(self):
        readiness = next(f for f in view_common.CATALOG if f.key == "readiness")
        self.assertEqual(readiness.label, "Aptitud de catálogo")
        self.assertIn("Apta en catálogo", components.value_html({"readiness": "CATALOG_ELIGIBLE"}, readiness))
        class Ficha:
            filters = {"identity": '["YPF","OBLIGACIONES","BYMA","ARS","A-24HS"]'}

            def catalog(self):
                return Page("catalog", [{"symbol": "YPF", "family": "OBLIGACIONES",
                                         "readiness": "CATALOG_BLOCKED", "market": "BYMA",
                                         "catalog_reason": "Contrato de la ON pendiente",
                                         "currency": "ARS", "settlement": "A-24HS",
                                         "identity": self.filters["identity"]}], 1, "AVAILABLE")

        ficha = views_instruments.render(Ficha(), None, "ficha")
        self.assertIn("La admisión PAPER se decide en rueda", ficha)
        self.assertIn("Motivo de aptitud", ficha)
        self.assertIn("Contrato de la ON pendiente", ficha)
        self.assertIn("Convención nominal", ficha)

    def test_market_requires_exact_identity_without_source_failure_message(self):
        page = Page("market_snapshots", reason="SELECT_EXACT_IDENTITY_FOR_MARKET")
        markup = components.table(page, "Mercado", components.fields("symbol|Ticker"), table_id="market")
        self.assertIn("REQUIERE_IDENTIDAD", markup)
        self.assertNotIn("NO_VERIFICADO · SELECT_EXACT_IDENTITY_FOR_MARKET", markup)
        self.assertNotIn("data-status='NO_VERIFICADO'", markup)

    def test_trading_renders_current_inventory_capability_alongside_a_paused_candidate(self):
        now = datetime(2026, 12, 10, 15, 13, tzinfo=timezone.utc)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "catalog.db"
            with sqlite3.connect(path) as db:
                db.executescript("""
                  CREATE TABLE financial_instrument_catalog(
                    ticker,instrument_type,market,currency,settlement,status,capability,last_seen_at);
                  CREATE TABLE candidate_identity_v2(
                    ticker,instrument_type,market,currency,settlement,can_simulate,status,detail,checked_at);
                  INSERT INTO financial_instrument_catalog VALUES
                    ('YMCIO','OBLIGACIONES','BYMA','ARS','A-24HS','AVAILABLE','READY_PAPER_SPOT','2026-12-10T14:00:00Z'),
                    ('YMCIO','OBLIGACIONES','BYMA','USD','A-24HS','STALE','READY_PAPER_SPOT','2026-11-11T14:00:00Z');
                  INSERT INTO candidate_identity_v2 VALUES
                    ('YMCIO','OBLIGACIONES','BYMA','ARS','A-24HS',0,'PAUSED_EXPLICIT','Pausa de candidato','2026-11-10T14:00:00Z');
                """)
            with Store(path, now=now) as store:
                projection = Projection(store)
                projection.market_provider = "PPI"
                destination = SimpleNamespace(path="/trading", tabs=(("resumen", "Resumen"), ("renta-fija", "Renta fija")))
                markup = views_trading.render(projection, destination, "renta-fija")
        self.assertIn("Ficha disponible para evaluación PAPER", markup)
        self.assertIn("Ficha de catálogo vencida", markup)
        self.assertIn("Capacidad contractual publicada", markup)
        self.assertIn("Estado del registro de candidatos", markup)
        self.assertIn("Pausa de candidato", markup)
        self.assertIn("Candidato con impedimento registrado", markup)
        self.assertNotIn("Sin aptitud de catálogo", markup)

    def test_home_preserves_current_iol_trade_when_market_control_reports_red(self):
        now = datetime(2026, 12, 10, 15, 2, 42, tzinfo=timezone.utc)
        projection = SimpleNamespace(
            now=now, market_provider="IOL_REST", shadow_fresh=True,
            store=SimpleNamespace(query=lambda *_: [{"state": "ROJO", "checked_at": now.isoformat()}]),
            iol_scanner_sample={"data_freshness": "FRESH", "provider_clock": "2026-12-10T15:01:52Z"},
            iol_authentication={"state": "VERDE"}, runtime={"heartbeat_freshness": "FRESH"},
        )
        markup, _ = views_home.attention(projection, Page("positions"), Page("risk"))
        self.assertIn("control de mercado ROJO · último negocio fresco", markup)
        self.assertIn("12:01:52", markup)
        self.assertIn("/en-vivo/fuentes", markup)
        real_error = components.table(Page("market_snapshots", reason="CATALOG_READ_ERROR"),
                                      "Mercado", components.fields("symbol|Ticker"), table_id="market")
        self.assertIn("Falló la lectura del catálogo para resolver la identidad exacta.", real_error)
        self.assertIn("CATALOG_READ_ERROR", real_error)
        self.assertNotIn("NO_VERIFICADO · CATALOG_READ_ERROR", real_error)

    def test_shadow_family_channel_is_explicit(self):
        page = Page("committed SHADOW", [{"family": "OBLIGACIONES", "strategy": "OBSERVE_ONLY"}], 1, "AVAILABLE")
        with patch.object(views_universe, "shadow_rows", return_value=page), \
             patch.object(views_universe, "render_table", return_value="rendered") as render:
            self.assertEqual(views_universe.render(None, None, "familias"), "rendered")
        self.assertIn("SHADOW experimental", render.call_args.kwargs["note"])
        self.assertIn("observer PAPER", render.call_args.kwargs["note"])
        fallback = Page("financial_instrument_catalog", [{"family": "BONOS"}], 1, "AVAILABLE")
        rejected = Page("SHADOW", reason="COMMITTED_GENERATION_REJECTED")
        with patch.object(views_universe, "shadow_rows", return_value=rejected), \
             patch.object(views_universe, "family_summary", return_value=fallback), \
             patch.object(views_universe, "render_table", return_value="rendered") as render:
            views_universe.render(None, None, "familias")
        self.assertEqual(render.call_args.args[4], "Aptitud del catálogo por familia")
        self.assertIn("La lectura rechazó la generación SHADOW", render.call_args.kwargs["note"])
        # A valid but empty cut also has no rows. The fallback cannot call
        # it nonexistent just because the catalog has rows to display.
        with patch.object(views_universe, "shadow_rows", return_value=Page("committed SHADOW", [], 0, "AVAILABLE")), \
             patch.object(views_universe, "family_summary", return_value=fallback), \
             patch.object(views_universe, "render_table", return_value="rendered") as render:
            views_universe.render(None, None, "familias")
        self.assertIn("publicó el enrutamiento sin filas", render.call_args.kwargs["note"])

    def test_signal_cohort_does_not_claim_instrument_score(self):
        page = Page("committed SHADOW", [], 0, "AVAILABLE")
        with patch.object(views_analytics, "shadow_rows", return_value=page), \
             patch.object(views_analytics, "render_table", return_value="rendered") as render:
            self.assertEqual(views_analytics.render(None, None, "senales"), "rendered")
        columns = render.call_args.args[5]
        details = render.call_args.args[6]
        column_keys = [f.key for f in columns]
        detail_keys = [f.key for f in details]
        # The immutable lab publishes variant identity and measured rates, not
        # a score bucket. An obsolete empty column does not prove OOS validity.
        self.assertIn("cohort", column_keys)
        self.assertIn("sample_size", column_keys)
        self.assertIn("hit_rate_gross_pct", column_keys)
        self.assertIn("net_economic_observations", column_keys)
        self.assertIn("hit_rate_modeled_net_pct", column_keys)
        self.assertIn("net_cost_basis", column_keys)
        for field in ("score", "score_bucket", "symbol"):
            self.assertNotIn(field, column_keys + detail_keys)
        self.assertIn("AUC", render.call_args.kwargs["note"])
        self.assertIn("No comparar con el win rate de cierres PAPER", render.call_args.kwargs["note"])


if __name__ == "__main__":
    unittest.main()

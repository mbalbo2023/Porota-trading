"""Global ledger inventory, sector blocks and selector allocation have distinct meaning."""
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from rc6_trader_dashboard.capacity import (current_position_capacity, sector_capacity_context,
    _position_capacity_panel, _sector_capacity_panel)
from rc6_trader_dashboard.components import table
from rc6_trader_dashboard.datasets import selection_count, selection_rows
from rc6_trader_dashboard.projection import Store
from rc6_trader_dashboard.view_common import capacity_columns, CAPACITY_DETAIL

AT = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
OLD = (AT - timedelta(hours=1)).isoformat()
ENV = {
    "EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED",
    "PAPER_DAILY_SOFT_STOP_PCT": "2.0", "MAX_DAILY_LOSS_PCT": "2.5",
    "PAPER_RISK_PER_TRADE": "0.002", "PAPER_EMERGENCY_MAX_OPEN_POSITIONS": "AUTO",
    "PAPER_SECTOR_CONCENTRATION_POLICY": "BINDING", "PAPER_MAX_POSITIONS_PER_SECTOR": "2",
}
SECTOR = "SECTOR_CONCENTRATION_LIMIT_SOBERANO_ARGENTINA"


class CurrentCapacityTests(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "test.sqlite"
        self.env = patch.dict(os.environ, ENV, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        with sqlite3.connect(self.path) as c:
            c.executescript("""
                CREATE TABLE paper_positions (source TEXT, status TEXT, opened_at TEXT, closed_at TEXT);
                CREATE TABLE paper_future_positions (status TEXT, opened_at TEXT, closed_at TEXT);
                CREATE TABLE paper_family_lifecycle (family TEXT, lifecycle_id TEXT, state TEXT, updated_at TEXT);
                CREATE TABLE paper_family_lifecycle_events (family TEXT, lifecycle_id TEXT,
                    from_state TEXT, to_state TEXT, occurred_at TEXT);
                CREATE TABLE trade_gate_evaluations (decision_key TEXT UNIQUE, evaluated_at TEXT,
                    final_result TEXT, reason TEXT);
                CREATE TABLE paper_decisions (decision_key TEXT UNIQUE, source TEXT, action TEXT);
                CREATE INDEX idx_gate_hold_session ON trade_gate_evaluations(julianday(evaluated_at))
                    WHERE final_result IN ('HOLD','BLOCKED');
            """)
            c.executemany("INSERT INTO paper_positions VALUES (?,?,?,?)", [
                ("PRODUCTION_PAPER", "OPEN", OLD, None)] * 3 + [
                ("PRODUCTION_PAPER", "CLOSED", OLD, OLD)])
            c.executemany("INSERT INTO paper_family_lifecycle VALUES (?,?,?,?)", [
                ("FCI", "a", "SUBSCRIBE_REQUESTED", OLD), ("FCI", "b", "REDEEM_REQUESTED", OLD),
                ("FCI", "c", "REDEEMED", OLD)])
            c.executemany("INSERT INTO paper_family_lifecycle_events VALUES (?,?,?,?,?)", [
                ("FCI", "a", None, "SUBSCRIBE_REQUESTED", OLD),
                ("FCI", "b", None, "SUBSCRIBE", OLD),
                ("FCI", "b", "SUBSCRIBE", "REDEEM_REQUESTED", OLD),
                ("FCI", "c", None, "SUBSCRIBE", OLD), ("FCI", "c", "SUBSCRIBE", "REDEEMED", OLD)])
            def insert_gate(i, reason=SECTOR, result="BLOCKED", action="BUY", source="PRODUCTION_PAPER", at=OLD):
                c.execute("INSERT INTO paper_decisions VALUES(?,?,?)", (str(i), source, action))
                c.execute("INSERT INTO trade_gate_evaluations VALUES(?,?,?,?)", (str(i), at, result, reason))
            for i in range(56):
                insert_gate(i, SECTOR if i % 2 else SECTOR + "_BINDING")
            insert_gate(57, action="HOLD")
            insert_gate(58, source="SHADOW")
            insert_gate(59, result="OPENED_SIMULATED")
            insert_gate(60, reason="EMERGENCY_POSITION_CAP")
            insert_gate(61, at=(AT - timedelta(days=1)).isoformat())
            insert_gate(62, at=(AT + timedelta(seconds=1)).isoformat())

    def projection(self, store):
        return SimpleNamespace(store=store, now=AT, release_evidence=({"candidate_sha": "a"*40}, ""),
                               runtime={"mode": "PRODUCTION_PAPER", "real_orders_sent": 0})

    def test_global_inventory_and_sector_limit_separate(self):
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            row = current_position_capacity(p)
            self.assertEqual((row["spot"], row["futures"], row["funds"], row["total"], row["cap"], row["remaining"]),
                             (3, 0, 2, 5, 10, 5))
            self.assertEqual(row["basis"], "DERIVED")
            self.assertIn("No acredita capacidad financiera", _position_capacity_panel(p))
            sector = sector_capacity_context(p)
            self.assertEqual((sector["authority"], sector["limit"], sector["total_blocks"]), ("BINDING", 2, 56))
            self.assertEqual(sector["blocks"], {"SOBERANO_ARGENTINA": 56})
            dom = _sector_capacity_panel(p)
            self.assertIn("2 posiciones por sector", dom)
            self.assertIn("SOBERANO ARGENTINA: 56", dom)
            self.assertIn("aunque exista margen global", dom)
            self.assertEqual(store.connection.total_changes, 0)

    def test_fci_shared_count_and_broker_delegate_preserve_exact_cut_and_orphan_guard(self):
        from be_paper_engine import PaperBroker
        from bs_instrument_contracts import register_exact_time_sql
        from rc6_paper_family_lifecycle import fund_admission_position_count
        with Store(self.path, now=AT) as store:
            c=store.connection
            register_exact_time_sql(c)
            opened=datetime.fromisoformat(OLD)
            for cut,expected in ((opened-timedelta(microseconds=1),0),(opened,2),(AT,2)):
                self.assertEqual(fund_admission_position_count(cut,connection=c),expected)
                self.assertEqual(PaperBroker._admission_fund_count(None,cut,connection=c),expected)
            self.assertEqual(c.total_changes,0)
        with sqlite3.connect(self.path) as c:
            c.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id='a'")
        with Store(self.path, now=AT) as store:
            c=store.connection
            register_exact_time_sql(c)
            for count in (fund_admission_position_count,
                          lambda at,*,connection: PaperBroker._admission_fund_count(None,at,connection=connection)):
                with self.assertRaisesRegex(ValueError,"FCI_POSITION_LEDGER_UNVERIFIED"):
                    count(AT,connection=c)

    def test_incomplete_or_future_ledgers_do_not_invent_free_slots(self):
        with sqlite3.connect(self.path) as c:
            c.execute("DELETE FROM paper_family_lifecycle_events WHERE lifecycle_id='a'")
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            self.assertNotIn("remaining", current_position_capacity(p))
            self.assertIn("No se deduce un saldo", _position_capacity_panel(p))
        with sqlite3.connect(self.path) as c:
            c.execute("INSERT INTO paper_family_lifecycle_events VALUES (?,?,?,?,?)", ("FCI", "a", None, "SUBSCRIBE", OLD))
            c.execute("INSERT INTO paper_future_positions VALUES (?,?,?)", ("ACTIVE", (AT+timedelta(seconds=1)).isoformat(), None))
        with Store(self.path, now=AT) as store:
            self.assertNotIn("remaining", current_position_capacity(self.projection(store)))

    def test_missing_marker_config_and_history_index_are_unverified(self):
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            p.release_evidence = ({}, "MISMATCH")
            self.assertNotIn("remaining", current_position_capacity(p))
            self.assertNotIn("limit", sector_capacity_context(p))
            p.release_evidence = ({"candidate_sha": "a"*40}, "")
            with patch.dict(os.environ, {"PAPER_MAX_POSITIONS_PER_SECTOR": "unknown"}):
                self.assertNotIn("limit", sector_capacity_context(p))
            with patch.dict(os.environ, {"PAPER_RISK_PER_TRADE": "unknown"}):
                self.assertNotIn("remaining", current_position_capacity(p))
        with sqlite3.connect(self.path) as c:
            c.execute("DROP INDEX idx_gate_hold_session")
        with Store(self.path, now=AT) as store:
            row = sector_capacity_context(self.projection(store))
            self.assertEqual(row["limit"], 2)
            self.assertNotIn("total_blocks", row)

    def test_retired_sector_authority_from_producer_never_becomes_current_limit(self):
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            # A stale/alternate producer returning the retired value must not
            # be accepted by this independent display boundary.
            with patch("ck_policy_gate_hf6.active_policies", return_value={
                    "sector_concentration": "SHADOW", "sector_limit": 2}):
                row = sector_capacity_context(p)
                self.assertNotIn("authority", row)
                self.assertNotIn("limit", row)
                self.assertEqual(row["total_blocks"], 56)
                self.assertEqual(row["blocks"], {"SOBERANO_ARGENTINA": 56})
                panel = _sector_capacity_panel(p)
                self.assertIn("Sin configuración sectorial acreditada", panel)
                self.assertNotIn("Autoridad de la política: SHADOW", panel)
                self.assertIn("SOBERANO ARGENTINA: 56", panel)
            self.assertEqual(store.connection.total_changes, 0)

    def test_retired_sector_configuration_does_not_suppress_factual_history(self):
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            with patch.dict(os.environ, {"PAPER_SECTOR_CONCENTRATION_POLICY": "SHADOW"}):
                # The real policy parser rejects this retired value. Its
                # current-config failure cannot erase the independent SQL fact.
                row = sector_capacity_context(p)
                self.assertNotIn("authority", row)
                self.assertNotIn("limit", row)
                self.assertEqual(row["total_blocks"], 56)
                self.assertEqual(row["blocks"], {"SOBERANO_ARGENTINA": 56})
                self.assertIn("SOBERANO ARGENTINA: 56", _sector_capacity_panel(p))
            self.assertEqual(store.connection.total_changes, 0)

    def test_current_sector_authorities_and_off_preserve_existing_display(self):
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            for authority in ("BINDING", "OBSERVATION_ONLY", "ALERT_ONLY", "OFF"):
                with self.subTest(authority=authority), patch.dict(
                        os.environ, {"PAPER_SECTOR_CONCENTRATION_POLICY": authority}):
                    row = sector_capacity_context(p)
                    self.assertEqual(row["total_blocks"], 56)
                    if authority == "OFF":
                        self.assertNotIn("authority", row)
                        self.assertNotIn("limit", row)
                    else:
                        self.assertEqual((row["authority"], row["limit"]), (authority, 2))
            self.assertEqual(store.connection.total_changes, 0)

    def test_verified_zero_is_separate_from_missing(self):
        with sqlite3.connect(self.path) as c:
            c.execute("DELETE FROM paper_positions")
            c.execute("DELETE FROM paper_family_lifecycle_events")
            c.execute("DELETE FROM paper_family_lifecycle")
            c.execute("DELETE FROM trade_gate_evaluations")
        with Store(self.path, now=AT) as store:
            p = self.projection(store)
            self.assertEqual(current_position_capacity(p)["total"], 0)
            self.assertEqual(sector_capacity_context(p)["total_blocks"], 0)

    def test_paper_measured_one_and_selected_zero_are_visible_together(self):
        capacity = {"source":"IOL_REST", "status":"PAPER_OPERATIONAL_CAPACITY", "mode":"PRODUCTION_PAPER",
            "real_orders_sent":0, "real_routes":"NOT_CALLED", "production_limit_modified":False,
            "safe_limit":1, "evidence_digest":"b"*64, "configuration_fingerprint":"c"*64,
            "generated_at":AT.isoformat(), "expires_at":(AT+timedelta(seconds=60)).isoformat()}
        plan = {"phase":"OPEN", "selected":[], "capacity":capacity, "hot_count":0, "warm_count":0}
        report = {"as_of":AT.isoformat(), "engines":{"EQUITY_SPOT":plan, "SCALPING":plan}}
        p = SimpleNamespace(market_provider="IOL_REST", now=AT, offset=0,
            paper_selection={"state":"PAPER_OPERATIONAL_SELECTION", "report":report})
        page=selection_rows(p, "capacity")
        self.assertEqual([(row["safe_capacity"],row["selection_count"]) for row in page.rows],[(1,0),(1,0)])
        columns = capacity_columns(p)
        self.assertEqual([col.key for col in columns[:3]], ["engine", "safe_capacity", "selection_count"])
        dom=table(page,"Capacidad",columns,CAPACITY_DETAIL,identity=False,evidence=False)
        self.assertIn("Cupo de prioridad recomendado (variantes)", dom)
        self.assertIn("Seleccionadas PAPER (variantes)", dom)
        self.assertIn("data-label='Seleccionadas PAPER (variantes)' class=''", dom)
        self.assertIsNone(selection_count({}))
        k=["GGAL","ACCIONES","BYMA","ARS","INMEDIATA"]
        self.assertIsNone(selection_count({"selected":[k,k]}))
        self.assertEqual(selection_count({"selected":[k]}),1)


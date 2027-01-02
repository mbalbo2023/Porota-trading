"""An impossible administrative-reversal history requires only one overflow row.

Tests use a real, temporary SQLite FAMILY ledger; no broker, real order, host
database, administrative execution on a runtime book, or authority changes.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bs_instrument_contracts import InstrumentContract
from rc6_a3_future_contract_policy import standard_dlr_terms
from rc6_paper_family_lifecycle import (
    FamilyPaperExecutor, FUTURE_ADMIN_CANCEL_AUTHORITY_A207,
    cancel_open_future_admin, future_cash_effect, plan_open_future_admin,
)
from rc6_workspace_path_policy import DB_ENV

OPEN = datetime.fromisoformat("2026-11-03T11:00:00-03:00")
CANCEL = OPEN + timedelta(seconds=1)
STATES = "FUTURES_ADMIN_OPEN_RESERVE_EVENTS_INVALID"
REVERSAL = "FUTURES_RUNTIME_ADMIN_REVERSAL_UNRECONCILED"


class AuditedConnection(sqlite3.Connection):
    """Count rows hydrated by each exact-cardinality history scan."""
    def execute(self, sql, parameters=(), /):
        cursor = super().execute(sql, parameters)
        normalized = " ".join(sql.split())
        if ("FROM paper_family_lifecycle_events WHERE lifecycle_id=? ORDER BY rowid"
                in normalized):
            observed = {"sql": normalized, "parameters": parameters, "rows": 0}
            self.history_scans.append(observed)

            def record_row(cur, row):
                observed["rows"] += 1
                return sqlite3.Row(cur, row)

            cursor.row_factory = record_row
        return cursor


class FixtureStore:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(str(self.path), factory=AuditedConnection)) as db, db:
            db.row_factory = sqlite3.Row
            db.history_scans = []
            yield db


class FutureAdminCardinalityBudget(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = FixtureStore(root / "offline.db")
        env = patch.dict(os.environ, {DB_ENV: str(root / "different-runtime.db"),
                                  "POROTA_RUNTIME_SCHEMA_READY": "0"})
        env.start()
        self.addCleanup(env.stop)
        executor = FamilyPaperExecutor(self.store)
        terms = standard_dlr_terms("DLR/DIC26")
        contract = InstrumentContract(
            "DLR/DIC26", "FUTUROS", "ARS", "A3", "INMEDIATA", Decimal("1000"),
            Decimal("1"), "EXPLICIT_TEST", expires_at=terms["expires_at"],
            underlying=terms["underlying"], minimum_quantity=Decimal("1"),
            paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE", paper_margin_rate=Decimal("1"))
        executor.open_future(
            contract, lifecycle_id="fixture", event_id="fixture:open",
            entry_price="1000", quantity="1", entry_cost="100", occurred_at=OPEN)

    def cancel(self):
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return cancel_open_future_admin(db, "fixture", CANCEL,
                                            FUTURE_ADMIN_CANCEL_AUTHORITY_A207)

    def append_corrupt_history(self, n):
        # Direct fixture corruption models an impossible surplus of immutable
        # events. Their observed times lie beyond the requested cash projection,
        # but the existing ADMIN_CANCEL guard checks the complete history.
        with self.store.connect() as db:
            db.executemany("""INSERT INTO paper_family_lifecycle_events
                VALUES(?, 'fixture','FUTUROS','MARGIN_RESERVED','MARGIN_RESERVED',
                       '0',?,'{}')""", ((f"corrupt:{i}", (CANCEL+timedelta(seconds=1)).isoformat())
                                        for i in range(n)))

    def assert_bounded_scan(self, db, rows):
        self.assertEqual(len(db.history_scans), 1)
        observation = db.history_scans[0]
        self.assertEqual(observation["rows"], rows)
        plan = db.execute("EXPLAIN QUERY PLAN " + observation["sql"],
                          observation["parameters"]).fetchall()
        plan_text = " ".join(str(row[3]) for row in plan)
        self.assertIn("idx_paper_family_events_lifecycle", plan_text)
        self.assertNotIn("TEMP B-TREE", plan_text)

    def test_clean_planner_and_reversal_keep_cash_and_event_history(self):
        with self.store.connect() as db:
            before = db.total_changes
            _, booked, reserve, fee, _ = plan_open_future_admin(db, "fixture", CANCEL)
            self.assertEqual((booked, reserve, fee),
                             (Decimal("-1000100"), Decimal("1000000"), Decimal("100")))
            self.assert_bounded_scan(db, 2)
            self.assertEqual(db.total_changes, before)
        cancelled = self.cancel()
        self.assertEqual(cancelled["cash_reversal"], "1000100")
        self.assertEqual(cancelled["real_routes_used"], [])
        with patch.dict(os.environ, {DB_ENV: str(self.store.path)}):
            with self.store.connect() as db:
                before = db.total_changes
                self.assertEqual(future_cash_effect(self.store, "ARS", CANCEL,
                                 connection=db, exclusive=True), Decimal("-1000100"))
                self.assertEqual(future_cash_effect(self.store, "ARS", CANCEL,
                                 connection=db), Decimal("0"))
                self.assert_bounded_scan(db, 3)
                self.assertEqual(db.total_changes, before)
                self.assertEqual(db.execute("SELECT count(*) FROM paper_family_lifecycle_events"
                                            " WHERE lifecycle_id='fixture'").fetchone()[0], 3)

    def test_planner_one_extra_keeps_exact_rejection(self):
        self.append_corrupt_history(1)
        with self.store.connect() as db:
            with self.assertRaisesRegex(ValueError, "^" + STATES + "$"):
                plan_open_future_admin(db, "fixture", CANCEL)
            self.assert_bounded_scan(db, 3)

    def test_runtime_one_extra_keeps_exact_rejection_even_after_pit(self):
        self.cancel()
        self.append_corrupt_history(1)
        with patch.dict(os.environ, {DB_ENV: str(self.store.path)}):
            with self.store.connect() as db:
                with self.assertRaisesRegex(ValueError, "^" + REVERSAL + "$"):
                    future_cash_effect(self.store, "ARS", CANCEL, connection=db)
                self.assert_bounded_scan(db, 4)

    def test_planner_surplus_reads_only_three_without_writing(self):
        self.append_corrupt_history(10000)
        with self.store.connect() as db:
            before = db.total_changes
            with self.assertRaisesRegex(ValueError, "^" + STATES + "$"):
                plan_open_future_admin(db, "fixture", CANCEL)
            self.assert_bounded_scan(db, 3)
            self.assertEqual(db.total_changes, before)

    def test_runtime_surplus_reads_only_four_without_writing(self):
        self.cancel()
        self.append_corrupt_history(10000)
        with patch.dict(os.environ, {DB_ENV: str(self.store.path)}):
            with self.store.connect() as db:
                before = db.total_changes
                with self.assertRaisesRegex(ValueError, "^" + REVERSAL + "$"):
                    future_cash_effect(self.store, "ARS", CANCEL, connection=db)
                self.assert_bounded_scan(db, 4)
                self.assertEqual(db.total_changes, before)


if __name__ == "__main__":
    unittest.main()

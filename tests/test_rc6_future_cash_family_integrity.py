"""Futures cash reads must fail closed on a mixed-family durable lifecycle."""
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bs_instrument_contracts import InstrumentContract
from rc6_a3_future_contract_policy import standard_dlr_terms
from rc6_paper_family_lifecycle import FamilyPaperExecutor, future_cash_effect
from rc6_paper_runtime_safety import runtime_admission_context
from rc6_workspace_path_policy import DB_ENV


OPEN = datetime.fromisoformat("2026-11-03T11:00:00-03:00")
MISMATCH = "FUTURES_RUNTIME_EVENT_FAMILY_MISMATCH"


class FixtureStore:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(str(self.path))) as db, db:
            db.row_factory = sqlite3.Row
            yield db


class TestFutureCashFamilyIntegrity(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = FixtureStore(root / "offline.db")
        self.env = patch.dict(os.environ, {
            DB_ENV: str(root / "different-runtime.db"),
            "POROTA_RUNTIME_SCHEMA_READY": "0",
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.executor = FamilyPaperExecutor(self.store)
        self.contract = self.open("one", "DLR/DIC26")

    def open(self, lifecycle, symbol):
        terms = standard_dlr_terms(symbol)
        contract = InstrumentContract(
            symbol, "FUTUROS", "ARS", "A3", "INMEDIATA", Decimal("1000"),
            Decimal("1"), "EXPLICIT_TEST", expires_at=terms["expires_at"],
            underlying=terms["underlying"], minimum_quantity=Decimal("1"),
            paper_margin_policy="CONSERVATIVE_NOTIONAL_RATE", paper_margin_rate=Decimal("1"))
        self.executor.open_future(
            contract, lifecycle_id=lifecycle, event_id=lifecycle + ":open",
            entry_price="1000", quantity="1", entry_cost="100", occurred_at=OPEN)
        return contract

    def cash(self, instant, *, exclusive=False, connection=None):
        return future_cash_effect(self.store, "ARS", instant,
                                  connection=connection, exclusive=exclusive)

    def add_foreign_event(self, *, lifecycle="one"):
        when = OPEN + timedelta(microseconds=1)
        # Synthetic direct fixture corruption: the normal writer refuses a
        # family mismatch. The event is *visible* at this exact PIT instant.
        with self.store.connect() as db:
            db.execute("""INSERT INTO paper_family_lifecycle_events
                VALUES(?,?,'FCI','MARGIN_RESERVED','DAILY_VARIATION','-5000',?,'{}')""",
                (lifecycle + ":corrupt", lifecycle, when.isoformat()))
        return when

    def test_runtime_cash_does_not_silently_drop_mismatched_event(self):
        at = self.add_foreign_event()
        with patch.dict(os.environ, {DB_ENV: str(self.store.path)}):
            self.assertEqual(runtime_admission_context(self.store), (True, ""))
            self.assertEqual(self.cash(at, exclusive=True), Decimal("-1000100"))
            with self.assertRaisesRegex(ValueError, MISMATCH):
                self.cash(at)

    def test_offline_and_exact_utc_cut_do_not_drop_visible_mismatch(self):
        at = self.add_foreign_event()
        utc = at.astimezone(timezone.utc)
        with self.store.connect() as db:
            db.execute("BEGIN")
            self.assertEqual(self.cash(utc, exclusive=True, connection=db), Decimal("-1000100"))
            with self.assertRaisesRegex(ValueError, MISMATCH):
                self.cash(utc, connection=db)

    def test_valid_unrelated_fci_root_remains_excluded(self):
        with self.store.connect() as db:
            db.execute("""INSERT INTO paper_family_lifecycle VALUES
                ('fund','FCI','FUND','ARS','SUBSCRIBE',?,'-999','{}')""", (OPEN.isoformat(),))
            db.execute("""INSERT INTO paper_family_lifecycle_events VALUES
                ('fund:event','fund','FCI',NULL,'SUBSCRIBE','-999',?,'{}')""",
                (OPEN.isoformat(),))
        self.assertEqual(self.cash(OPEN), Decimal("-1000100"))

    def test_valid_variation_margin_release_close_and_history_remain_exact(self):
        mark_at = OPEN + timedelta(seconds=1)
        close_at = mark_at + timedelta(seconds=1)
        self.executor.mark_future(
            self.contract, lifecycle_id="one", event_id="one:variation", mark_price="900",
            book_at=mark_at, occurred_at=mark_at, settlement=True)
        self.executor.close_future(
            self.contract, lifecycle_id="one", event_id="one:close", exit_price="950",
            exit_cost="50", book_at=close_at, occurred_at=close_at)
        self.assertEqual(self.cash(OPEN), Decimal("-1000100"))
        self.assertEqual(self.cash(mark_at), Decimal("-1000100"))
        self.assertEqual(self.cash(close_at, exclusive=True), Decimal("-1000100"))
        self.assertEqual(self.cash(close_at), Decimal("-50150"))

    def test_valid_other_position_can_close_even_when_cash_guard_holds(self):
        self.add_foreign_event()
        other = self.open("two", "DLR/NOV26")
        mark_at = OPEN + timedelta(seconds=2)
        close_at = mark_at + timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError, MISMATCH):
            self.cash(mark_at)
        # The existing mark writer catches unavailable buying power instead
        # of preventing a valid EXIT. The other clean lifecycle is untouched.
        marked = self.executor.mark_future(
            other, lifecycle_id="two", event_id="two:variation", mark_price="1100",
            book_at=mark_at, occurred_at=mark_at, settlement=True,
            cash_guard=lambda db: self.cash(mark_at, connection=db))
        self.assertEqual(marked["state"], "ACTIVE")
        with self.store.connect() as db:
            state, raw = db.execute("""SELECT to_state,detail_json
                FROM paper_family_lifecycle_events WHERE event_id='two:variation:MARGIN'""").fetchone()
            self.assertEqual(state, "MARGIN_DEFICIT")
            detail = json.loads(raw)
            self.assertIsNone(detail["margin_accounting_v1"]["cash_available_after_variation"])
            self.assertEqual(Decimal(detail["margin_deficit"]), Decimal("100000"))
        closed = self.executor.close_future(
            other, lifecycle_id="two", event_id="two:close", exit_price="1100",
            book_at=close_at, occurred_at=close_at)
        self.assertEqual(closed["state"], "CLOSED")
        self.assertTrue(closed["paper_only"])
        self.assertEqual(closed["real_routes_used"], [])


if __name__ == "__main__":
    unittest.main()

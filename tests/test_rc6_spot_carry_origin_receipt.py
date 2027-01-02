"""A carry receipt must bind a PAPER event at its exact, aware instant.

The small local SQLite fixture models the production columns in the three
tables needed by the actual receipt writer and prior-session reader. No trading
process, provider, runtime DB, or risk authority is invoked.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3
import unittest

from rc6_spot_carry import _persist, _validated, prior_session_reference

OPENED = "2026-08-27T11:00:00-03:00"
EVALUATED = "2026-08-27T16:50:00.100100-03:00"
RESUME = "2026-08-28T10:30:00-03:00"
DEADLINE = "2026-08-28T11:30:00-03:00"
MARK = Decimal("150")


class CarryOriginReceipt(unittest.TestCase):
    def setUp(self):
        db = self.db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript("""
            CREATE TABLE paper_positions(
              paper_id TEXT PRIMARY KEY, source TEXT NOT NULL, strategy_version TEXT NOT NULL,
              symbol TEXT NOT NULL, asset_class TEXT NOT NULL, settlement TEXT NOT NULL,
              status TEXT NOT NULL, quantity TEXT NOT NULL, entry_price TEXT NOT NULL,
              entry_cost TEXT NOT NULL, stop_price TEXT NOT NULL, target_price TEXT NOT NULL,
              opened_at TEXT NOT NULL, closed_at TEXT, exit_price TEXT, exit_cost TEXT,
              gross_pnl TEXT, net_pnl TEXT, close_reason TEXT, features_json TEXT NOT NULL,
              max_favorable TEXT NOT NULL DEFAULT '0', max_adverse TEXT NOT NULL DEFAULT '0',
              currency TEXT NOT NULL DEFAULT 'ARS', market TEXT NOT NULL DEFAULT 'BYMA',
              currency_source TEXT NOT NULL DEFAULT 'LEGACY_ASSUMED_ARS');
            CREATE TABLE paper_events(
              id INTEGER PRIMARY KEY AUTOINCREMENT, event_at TEXT NOT NULL,
              source TEXT NOT NULL, event_type TEXT NOT NULL, paper_id TEXT,
              detail TEXT NOT NULL);
            CREATE TABLE paper_spot_carry(
              paper_id TEXT PRIMARY KEY REFERENCES paper_positions(paper_id),
              evaluated_at TEXT NOT NULL, decision TEXT NOT NULL CHECK(decision IN ('CARRY','EXIT')),
              resume_at TEXT, deadline_at TEXT, reference_net TEXT, receipt_json TEXT NOT NULL);
        """)
        db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,
            asset_class,settlement,status,quantity,entry_price,entry_cost,stop_price,target_price,
            opened_at,features_json)
            VALUES('fixture','PRODUCTION_PAPER','TEST','TEST','ACCIONES','INMEDIATA','OPEN',
                '10','100','1','90','120',?,'{}')""", (OPENED,))
        self.p = dict(db.execute("SELECT * FROM paper_positions").fetchone())
        _persist(db, self.p, dict(evaluated_at=EVALUATED, decision="CARRY",
            reference_net=str(MARK), reason="QUALIFIED", resume_at=RESUME, deadline_at=DEADLINE))
        db.commit()

    def read_reference(self):
        return prior_session_reference(self.db, self.p, RESUME)

    def assert_rejected(self):
        before = self.db.total_changes
        row = self.db.execute("SELECT * FROM paper_spot_carry").fetchone()
        with self.assertRaisesRegex(ValueError, "^CARRY_ORIGIN_INVALID$"):
            _validated(self.db, self.p, row)
        self.assertIsNone(self.read_reference())
        self.assertEqual(self.db.total_changes, before)

    def test_valid_writer_origin_and_partial_allocation_keep_exact_reference(self):
        self.assertEqual(self.read_reference(), MARK)
        self.assertEqual(prior_session_reference(self.db, dict(self.p, quantity="4"), RESUME),
                         Decimal("60"))
        row = self.db.execute("SELECT source,event_at FROM paper_events").fetchone()
        self.assertEqual(tuple(row), ("PRODUCTION_PAPER", EVALUATED))

    def test_equivalent_utc_text_is_still_same_instant(self):
        when = datetime.fromisoformat(EVALUATED).astimezone(timezone.utc).isoformat()
        self.db.execute("UPDATE paper_events SET event_at=?", (when,))
        self.assertEqual(self.read_reference(), MARK)

    def test_different_event_source_cannot_attest_paper_carry(self):
        self.db.execute("UPDATE paper_events SET source='DIAGNOSTIC'")
        self.assert_rejected()

    def test_distinct_sub_millisecond_instant_is_not_origin(self):
        for delta in (-1, 1):
            with self.subTest(microseconds=delta):
                when = (datetime.fromisoformat(EVALUATED) +
                        timedelta(microseconds=delta)).isoformat()
                self.db.execute("UPDATE paper_events SET event_at=?", (when,))
                # This establishes the exact pre-existing SQLite alias; the
                # application must not treat the Julian floats as an identity.
                self.assertEqual(self.db.execute(
                    "SELECT julianday(?)=julianday(?)", (EVALUATED, when)).fetchone()[0], 1)
                self.assert_rejected()

    def test_unrelated_bad_clock_cannot_hide_a_valid_event(self):
        payload = self.db.execute("SELECT detail FROM paper_events").fetchone()[0]
        self.db.execute("UPDATE paper_events SET event_at='bad-clock'")
        self.db.execute("INSERT INTO paper_events VALUES(NULL,?,?,?,?,?)",
                        (EVALUATED, "PRODUCTION_PAPER", "PAPER_SPOT_CARRY", "fixture", payload))
        self.assertEqual(self.read_reference(), MARK)

    def test_bad_clock_or_missing_event_remains_invalid(self):
        self.db.execute("UPDATE paper_events SET event_at='bad-clock'")
        self.assert_rejected()
        self.db.execute("DELETE FROM paper_events")
        self.assert_rejected()


if __name__ == "__main__":
    unittest.main()

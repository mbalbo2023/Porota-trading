"""Exact receipt semantics and bounded reader for consumed PAPER books."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3
import unittest

from cc_spot_liquidity import available, book, record
from rc6_market_quote_contract import Quote
from rc6_receipt_primitives import stamp

D = Decimal
AT = datetime(2026, 12, 30, 15, 0, 0, 123456, tzinfo=timezone.utc)


class SpotBookIndexedCut(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        # Exact field types and the production index; unrelated ledger
        # fields are omitted from this fixture. No runtime DB is opened.
        self.db.executescript("""
            CREATE TABLE paper_fills(
                id INTEGER PRIMARY KEY, paper_id TEXT NOT NULL, side TEXT NOT NULL,
                filled_at TEXT NOT NULL, quantity TEXT NOT NULL);
            CREATE TABLE paper_positions(
                paper_id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
                asset_class TEXT NOT NULL, settlement TEXT NOT NULL,
                currency TEXT NOT NULL, market TEXT NOT NULL);
            CREATE TABLE paper_book_consumption(
                fill_id INTEGER PRIMARY KEY REFERENCES paper_fills(id),
                instrument_key TEXT NOT NULL, book_at TEXT NOT NULL,
                side TEXT NOT NULL, quantity TEXT NOT NULL, book_json TEXT NOT NULL);
            CREATE INDEX idx_book_consumption ON paper_book_consumption(instrument_key,book_at);
            INSERT INTO paper_positions VALUES('P','ABC','ACCIONES','INMEDIATA','ARS','BYMA');
        """)
        self.q = Quote("ABC", "ACCIONES", "INMEDIATA", D("10"), D("9"), D("10"),
                       D("100"), D("100"), stamp(AT), currency="ARS",
                       market="BYMA", book_at=stamp(AT))
        self.key, self.at, self.payload = book(self.q)

    def consumed(self, identity, when, side="BUY_SIMULATED", qty="10", payload=None):
        self.db.execute("INSERT INTO paper_fills VALUES(?,?,?,?,?)",
                        (identity, "P", side, when, qty))
        if payload is None and when == self.at:
            record(self.db, identity, self.q)
        else:
            self.db.execute("INSERT INTO paper_book_consumption VALUES(?,?,?,?,?,?)",
                            (identity, self.key, when, side, qty,
                             json.dumps(self.payload if payload is None else payload)))

    def remaining(self, side="BUY_SIMULATED"):
        return available(self.db, self.q, side, D("0.25"))

    def test_indexed_cut_skips_only_strictly_older_receipts(self):
        old = stamp(AT - timedelta(microseconds=1))
        self.db.executemany("INSERT INTO paper_fills VALUES(?,?,?,?,?)",
                            [(i, "P", "BUY_SIMULATED", old, "15")
                             for i in range(1, 10001)])
        self.db.executemany("INSERT INTO paper_book_consumption VALUES(?,?,?,?,?,?)",
                            [(i, self.key, old, "BUY_SIMULATED", "15", json.dumps(self.payload))
                             for i in range(1, 10001)])
        self.consumed(10001, self.at)
        self.consumed(10002, self.at, "SELL_SIMULATED", "4")
        rows = 0
        def count(cursor, values):
            nonlocal rows
            rows += 1
            return sqlite3.Row(cursor, values)
        self.db.row_factory = count
        self.assertEqual(self.remaining(), D("15"))
        # Independent structural bound: historical receipts must not cross
        # the SQLite/Python boundary; legacy check yields no rows here.
        self.assertLessEqual(rows, 2)

    def test_exact_side_and_precision_are_preserved(self):
        self.consumed(1, stamp(AT - timedelta(microseconds=1)), qty="100")
        self.consumed(2, self.at)
        self.consumed(3, self.at, "SELL_SIMULATED", "4")
        self.assertEqual(self.remaining(), D("15"))
        self.assertEqual(self.remaining("SELL_SIMULATED"), D("21"))
        self.consumed(4, stamp(AT + timedelta(microseconds=1)))
        with self.assertRaisesRegex(ValueError, "SPOT_BOOK_OLDER_THAN_CONSUMED"):
            self.remaining()

    def test_equal_clock_conflict_held_even_for_opposite_side(self):
        self.consumed(1, self.at, "SELL_SIMULATED", payload={**self.payload, "ask":"11"})
        with self.assertRaisesRegex(ValueError, "SPOT_BOOK_CONFLICTING_SNAPSHOT"):
            self.remaining()

    def test_legacy_receipt_at_cut_or_future_stays_blocked(self):
        self.db.execute("INSERT INTO paper_fills VALUES(1,'P','BUY_SIMULATED',?,'3')",
                        (stamp(AT - timedelta(microseconds=1)),))
        self.assertEqual(self.remaining(), D("25"))
        for when in (self.at, stamp(AT + timedelta(microseconds=1))):
            self.db.execute("UPDATE paper_fills SET filled_at=? WHERE id=1",(when,))
            with self.assertRaisesRegex(ValueError, "SPOT_LEGACY_DEPTH_UNKNOWN"):
                self.remaining()

    def test_record_normalizes_offset_input_and_vetoes_future(self):
        # Supported write path: offsets are accepted as input, never stored
        # as differently formatted keys. Both instants compare in exact UTC.
        later = AT + timedelta(microseconds=1)
        local = later.astimezone(timezone(timedelta(hours=-3))).isoformat()
        self.db.execute("INSERT INTO paper_fills VALUES(1,'P','BUY_SIMULATED',?,'3')", (local,))
        record(self.db, 1, replace(self.q, book_at=local))
        stored = self.db.execute("SELECT book_at FROM paper_book_consumption").fetchone()[0]
        self.assertEqual(stored, stamp(later))
        with self.assertRaisesRegex(ValueError, "SPOT_BOOK_OLDER_THAN_CONSUMED"):
            self.remaining()

    def test_legacy_offset_future_and_malformed_clock_stay_blocked(self):
        local = (AT + timedelta(microseconds=1)).astimezone(timezone(timedelta(hours=-3))).isoformat()
        self.db.execute("INSERT INTO paper_fills VALUES(1,'P','BUY_SIMULATED',?,'3')", (local,))
        with self.assertRaisesRegex(ValueError, "SPOT_LEGACY_DEPTH_UNKNOWN"):
            self.remaining()
        self.db.execute("UPDATE paper_fills SET filled_at='bad' WHERE id=1")
        with self.assertRaises(ValueError):
            self.remaining()

    def test_malformed_future_key_and_storage_class_do_not_gain_authority(self):
        # Compatibility with prior lexical guard for corrupted, unsupported
        # records: future text is vetoed, a BLOB causes type failure. This is
        # not validation that arbitrary noncanonical DB clocks are trustworthy.
        self.db.execute("INSERT INTO paper_book_consumption VALUES(1,?,?,?,?,?)",
                        (self.key, "ZZ", "BUY_SIMULATED", "3", "{}"))
        with self.assertRaisesRegex(ValueError, "SPOT_BOOK_OLDER_THAN_CONSUMED"):
            self.remaining()
        self.db.execute("UPDATE paper_book_consumption SET book_at=? WHERE fill_id=1",
                        (sqlite3.Binary(b"2000"),))
        with self.assertRaises(TypeError):
            self.remaining()

    def test_old_malformed_payload_is_not_reinterpreted(self):
        self.db.execute("INSERT INTO paper_book_consumption VALUES(1,?,?,?,?,?)",
            (self.key, stamp(AT - timedelta(microseconds=1)), "BUY_SIMULATED", "3", "broken"))
        self.assertEqual(self.remaining(), D("25"))


if __name__ == "__main__":
    unittest.main()

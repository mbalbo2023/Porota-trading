"""Regression for SQLite REPLACE evading immutable DELETE triggers."""
import sqlite3
import unittest

from rc6_spot_exit_facts import _append, init_schema


class _Store:
    def __init__(self, db):
        self.db = db

    def connect(self):
        return self.db


class TestSpotExitFactImmutability(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("PRAGMA recursive_triggers=OFF")
        self.db.execute("CREATE TABLE paper_events(paper_id TEXT,event_type TEXT)")
        init_schema(_Store(self.db))
        self.start = _append(self.db, "A", "START", "at", {"value": 1})
        self.observation = _append(self.db, "A", "OBSERVATION", "at", {"value": 2}, 123)
        self.end = _append(self.db, "A", "END", "at", {"value": 3})
        self.initial = self.rows()

    def rows(self):
        return self.db.execute("SELECT * FROM paper_spot_exit_facts ORDER BY id").fetchall()

    def replaced(self, row_id, paper_id, kind, book_us):
        return self.db.execute(
            "INSERT OR REPLACE INTO paper_spot_exit_facts"
            "(id,paper_id,kind,at,book_us,previous_sha256,payload_sha256,payload_json)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (row_id, paper_id, kind, "changed", book_us, "", "mutated", "{}"),
        )

    def assertBlocked(self, *args):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "IMMUTABLE_SPOT_EXIT_FACT"):
            self.replaced(*args)
        self.assertEqual(self.rows(), self.initial)

    def test_start_replace_rejected(self):
        self.assertBlocked(None, "A", "START", None)

    def test_end_replace_rejected(self):
        self.assertBlocked(None, "A", "END", None)

    def test_book_replace_rejected(self):
        self.assertBlocked(None, "A", "OBSERVATION", 123)

    def test_primary_key_replace_rejected_across_papers_and_kinds(self):
        self.assertBlocked(self.initial[1][0], "B", "GAP", None)

    def test_explicit_mutations_still_rejected(self):
        for sql in ("DELETE FROM paper_spot_exit_facts WHERE id=1",
                    "UPDATE paper_spot_exit_facts SET payload_json='{}' WHERE id=1"):
            with self.subTest(sql=sql):
                with self.assertRaisesRegex(sqlite3.IntegrityError, "IMMUTABLE_SPOT_EXIT_FACT"):
                    self.db.execute(sql)
        self.assertEqual(self.rows(), self.initial)

    def test_ordinary_append_retains_chain_and_other_book_and_gap(self):
        init_schema(_Store(self.db))  # Schema re-init against existing live rows.
        self.assertEqual(self.rows(), self.initial)
        gap = _append(self.db, "A", "GAP", "at", {"reason": "x"})
        observation = _append(self.db, "A", "OBSERVATION", "at", {"value": 4}, 124)
        _append(self.db, "B", "START", "at", {"value": 5})
        _append(self.db, "B", "OBSERVATION", "at", {"value": 6}, 123)
        rows = self.rows()
        self.assertEqual(rows[:3], self.initial)
        self.assertEqual(rows[3][5:7], (self.end, gap))
        self.assertEqual(rows[4][5:7], (gap, observation))
        self.assertEqual(rows[5][5], "")
        self.assertEqual(len(rows), 7)


if __name__ == "__main__":
    unittest.main()

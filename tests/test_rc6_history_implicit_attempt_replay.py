"""Committed implicit History v2 attempts must retain their original revision."""
from contextlib import closing, contextmanager
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest

from cu_history_store_v2_hf6 import (
    Candle, SOURCE_REPORTED, append_many, read_as_of, source_reported_adjustment, utc,
)

T1 = "2026-10-01T16:00:00Z"
T2 = "2026-10-01T17:00:00Z"
T3 = "2026-10-01T18:00:00Z"
ADJUSTMENT = source_reported_adjustment("DATA912")
TABLES = (
    "history_versions_v2", "history_canonical_v2", "history_checks_v2",
    "history_batch_attempts_v2", "history_batch_rows_v2", "history_source_conflicts_v2",
)


class FixtureStore:
    """Actual History v2 writer and schema, isolated source-reported SQLite."""
    source_reported_only = True

    def __init__(self, path):
        self.path = path
        self.latest_revision_queries = 0

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(str(self.path))) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")

            def trace(sql):
                if "AND source=" in sql and "ORDER BY version_known_at DESC,id DESC LIMIT 1" in sql:
                    self.latest_revision_queries += 1
            db.set_trace_callback(trace)
            yield db


def candle(symbol="TEST", *, close=100, at=T1):
    return Candle(symbol=symbol, instrument_type="ACCIONES", market="BCBA",
        settlement="UNKNOWN", date="2026-09-30", open=100, high=103,
        low=97, close=close, volume=1000, source="DATA912", observed_at=at,
        currency="UNKNOWN", price_basis=SOURCE_REPORTED,
        adjustment_basis=ADJUSTMENT, volume_kind="UNKNOWN",
        metadata={"historical_only": True, "execution_allowed": False,
                  "reported_currency": "UNKNOWN", "ready_paper_implication": "NONE"})


class ImplicitHistoryReplay(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = FixtureStore(Path(root.name) / "history.sqlite")

    def snapshot(self):
        with self.store.connect() as db:
            return {t: [tuple(row) for row in db.execute("SELECT * FROM " + t + " ORDER BY rowid")]
                    for t in TABLES}

    def receipt_rows(self, key):
        with self.store.connect() as db:
            return [tuple(row) for row in db.execute(
                "SELECT ordinal,version_id,payload_hash FROM history_batch_rows_v2 "
                "WHERE attempt_key=? ORDER BY ordinal", (key,))]

    def pit(self, at):
        with self.store.connect() as db:
            rows = read_as_of(db, symbol="TEST", instrument_type="ACCIONES", market="BCBA",
                currency="UNKNOWN", settlement="UNKNOWN", price_basis=SOURCE_REPORTED,
                adjustment_basis=ADJUSTMENT, as_of=at)
            return [(row["id"], row["close"], row["version_known_at"]) for row in rows]

    def test_implicit_replay_after_aba_cannot_reassign_first_attempt(self):
        a = candle()
        first = append_many(self.store, [a])
        original_receipt = self.receipt_rows(first["attempt_key"])
        b = append_many(self.store, [replace(a, close=101, observed_at=T2)])
        latest = append_many(self.store, [replace(a, observed_at=T3)])
        self.assertEqual([first["versions_appended"], b["versions_appended"],
                          latest["versions_appended"]], [1, 1, 1])
        original = first["row_results"][0]["version_id"]
        later_a = latest["row_results"][0]["version_id"]
        self.assertNotEqual(original, later_a)
        self.assertEqual(self.pit(T1), [(original, 100, utc(T1))])
        self.assertEqual(self.pit(T3), [(later_a, 100, utc(T3))])
        before = self.snapshot()
        retry = append_many(self.store, [a])
        self.assertEqual(retry["row_results"][0]["version_id"], original)
        self.assertEqual(self.receipt_rows(first["attempt_key"]), original_receipt)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(retry["replayed_committed_attempt"])
        self.assertEqual(retry["versions_appended"], 0)
        self.assertEqual(self.pit(T3), [(later_a, 100, utc(T3))])

    def test_implicit_replay_after_correction_is_not_a_new_backdated_revision(self):
        a = candle()
        first = append_many(self.store, [a])
        correction = append_many(self.store, [replace(a, close=101, observed_at=T2)])
        before = self.snapshot()
        retry = append_many(self.store, [a])
        self.assertTrue(retry["replayed_committed_attempt"])
        self.assertEqual(retry["row_results"][0]["version_id"],
                         first["row_results"][0]["version_id"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.pit(T2), [(correction["row_results"][0]["version_id"], 101, utc(T2))])

    def test_same_current_multirow_implicit_batch_uses_its_existing_receipt(self):
        values = [candle(symbol=f"TEST{i}") for i in range(100)]
        first = append_many(self.store, values)
        before = self.snapshot()
        self.store.latest_revision_queries = 0
        retry = append_many(self.store, values)
        self.assertEqual(self.store.latest_revision_queries, 0)
        self.assertTrue(retry["replayed_committed_attempt"])
        self.assertEqual(retry["attempt_key"], first["attempt_key"])
        self.assertEqual(retry["committed_rows"], 100)
        self.assertEqual(self.snapshot(), before)

    def test_uncommitted_backdated_or_same_clock_conflict_remains_rejected(self):
        append_many(self.store, [candle(close=101, at=T2)])
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "^HISTORY_REVISION_BACKDATED$"):
            append_many(self.store, [candle(close=102, at=T1)])
        with self.assertRaisesRegex(ValueError, "^HISTORY_REVISION_TIME_CONFLICT$"):
            append_many(self.store, [candle(close=102, at=T2)])
        self.assertEqual(self.snapshot(), before)

    def test_explicit_retry_retains_historical_version_and_payload_conflict(self):
        first = append_many(self.store, [candle()], attempt_key="EXPLICIT")
        append_many(self.store, [candle(close=101, at=T2)])
        retry = append_many(self.store, [candle(at=T3)], attempt_key="EXPLICIT")
        self.assertTrue(retry["replayed_committed_attempt"])
        self.assertEqual(retry["row_results"][0]["version_id"],
                         first["row_results"][0]["version_id"])
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "^HISTORY_ATTEMPT_KEY_PAYLOAD_CONFLICT$"):
            append_many(self.store, [candle(close=101, at=T3)], attempt_key="EXPLICIT")
        self.assertEqual(self.snapshot(), before)

    def test_fill_missing_reference_still_skips_existing_series(self):
        append_many(self.store, [candle()])
        before = self.snapshot()
        skip = append_many(self.store, [candle(close=101, at=T2)], fill_missing_reference=True)
        self.assertEqual(skip["already_present"], 1)
        self.assertEqual(skip["committed_rows"], 0)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()

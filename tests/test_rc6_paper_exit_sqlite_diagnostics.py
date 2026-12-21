"""Permanent regression for fail-closed promotion SQLite diagnostics."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from scripts import porota_rootless_host as host

REASON = "PAPER_EXIT_CONTINUITY_LEDGER_UNVERIFIED"


class PaperExitSQLiteDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "observer.db"
        with closing(sqlite3.connect(self.path)) as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE observer_state(id INTEGER,mode TEXT,real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
                CREATE TABLE paper_workspace(id INTEGER,dataset_id TEXT);
                INSERT INTO paper_workspace VALUES(1,'test-dataset');
                CREATE TABLE paper_positions(status TEXT);
                CREATE TABLE paper_cauciones(status TEXT);
                CREATE TABLE paper_future_positions(status TEXT);
                CREATE TABLE paper_family_lifecycle(family TEXT,state TEXT);
            """)
        self.identity = host.database_snapshot(self.path)

    def evidence(self, error, stage, code, name):
        self.assertEqual(str(error), REASON)
        self.assertEqual(host.failure_evidence(error), {
            "failure_signature": REASON,
            "paper_exit_sqlite_failure": {"stage": stage, "sqlite_errorcode": code, "sqlite_errorname": name},
        })

    def test_read_preflight_passes_but_real_writer_contention_holds_cutover(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with host.paper_exit_handoff(self.path, self.identity, read_only=True) as count:
                self.assertEqual(count, 0)
            with self.assertRaises(host.Hold) as failure:
                with host.paper_exit_handoff(self.path, self.identity):
                    self.fail("busy writer must prevent handoff")
            self.evidence(failure.exception, "BEGIN_WRITE", 5, "SQLITE_BUSY")
            self.assertTrue(writer.in_transaction)
            writer.rollback()
        # After the writer releases, the guard can succeed, maintaining its
        # reserve until exit; this is not an automatic retry or wait extension.
        with host.paper_exit_handoff(self.path, self.identity) as count:
            self.assertEqual(count, 0)
            with closing(sqlite3.connect(self.path, timeout=0)) as contender:
                with self.assertRaises(sqlite3.OperationalError):
                    contender.execute("BEGIN IMMEDIATE")
        self.assertEqual(host.database_snapshot(self.path), self.identity)

    def test_real_sqlite_progress_interrupt_held_and_sanitized(self):
        original = sqlite3.connect

        class InterruptConnection(sqlite3.Connection):
            def set_progress_handler(self, callback, instructions):
                # Expire the original timeout callback deterministically and
                # let the engine emit SQLITE_INTERRUPT on subsequent SQL.
                with patch.object(host.time, "monotonic", return_value=float("inf")):
                    expired = callback()
                return super().set_progress_handler(lambda: expired, 1)

        def connect(*args, **kwargs):
            return original(*args, **kwargs, factory=InterruptConnection)

        with patch.object(host.sqlite3, "connect", side_effect=connect):
            with self.assertRaises(host.Hold) as failure:
                with host.paper_exit_handoff(self.path, self.identity):
                    self.fail("interrupted query must prevent handoff")
        self.evidence(failure.exception, "NON_FCI_EXPOSURE", 9, "SQLITE_INTERRUPT")
        self.assertEqual(host.database_snapshot(self.path), self.identity)

    def test_missing_schema_is_not_misclassified_as_busy(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("DROP TABLE paper_future_positions")
            connection.commit()
        with self.assertRaises(host.Hold) as failure:
            with host.paper_exit_handoff(self.path, self.identity, read_only=True):
                self.fail("missing exposure schema must prevent handoff")
        self.evidence(failure.exception, "NON_FCI_EXPOSURE", 1, "SQLITE_ERROR")
        self.assertNotIn("paper_future_positions", json.dumps(host.failure_evidence(failure.exception)))

    def test_open_exposure_remains_distinct_and_fails_closed(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute("INSERT INTO paper_positions VALUES('OPEN')")
            connection.commit()
        with self.assertRaises(host.Hold) as failure:
            with host.paper_exit_handoff(self.path, self.identity):
                self.fail("open exposure must prevent handoff")
        self.assertEqual(host.failure_evidence(failure.exception),
                         {"failure_signature": "PAPER_EXIT_CONTINUITY_OPEN_SPOT"})

    def test_only_fixed_primary_codes_and_stage_are_exported(self):
        for code, expected_code, expected_name in (
            (517, 5, "SQLITE_BUSY"), (None, None, "SQLITE_UNCLASSIFIED"),
            (1234, None, "SQLITE_UNCLASSIFIED"), (True, None, "SQLITE_UNCLASSIFIED"),
            (10**100, None, "SQLITE_UNCLASSIFIED"),
        ):
            with self.subTest(code=code):
                error = sqlite3.OperationalError("SECRET SQL path and values")
                error.sqlite_errorname = "SECRET NAME"
                error.sqlite_errorcode = code
                hold = host.paper_exit_sqlite_hold(error, "SECRET STAGE")
                self.evidence(hold, "UNKNOWN", expected_code, expected_name)
                hold.public_details["paper_exit_sqlite_failure"]["sqlite_errorname"] = "SECRET NAME"
                self.evidence(hold, "UNKNOWN", expected_code, expected_name)
                self.assertNotIn("SECRET", json.dumps(host.failure_evidence(hold)))


if __name__ == "__main__":
    unittest.main()

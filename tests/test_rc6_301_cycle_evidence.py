"""A fresh publication must not certify an older scanner decision."""
import hashlib
import json
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from rc6_performance.capture import BoundedCapture, EvidenceStore, publish_report
from rc6_performance.common import canonical
from rc6_performance.report import evidence_report


class TestCycleEvidence(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "source.db"
        with closing(sqlite3.connect(self.source)) as c:
            c.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
                INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
                CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at TEXT,
                    finished_at TEXT, detail TEXT);
            """)
        self.store = EvidenceStore(Path(tmp.name) / "shadow.db")
        self.reader = BoundedCapture(self.source, self.store, report_only=True)
        self.reader.read_batch()

    def append(self, feasible, size, *, detail=None, extra=0):
        if detail is None:
            budget = {"rotation_pool": 20, "rotation_slots": 3, "estimated_cycle_seconds": 4,
                      "required_samples": 4, "window_minutes": 10, "feasible": feasible,
                      "active_plan": {"active_budget": {"status": "FEASIBLE" if feasible else "INFEASIBLE",
                                                       "note": "a" * extra},
                                      "full_catalog_budget": {"status": "INFEASIBLE"}},
                      "other": "ó" * size}
            detail = "scanner " + canonical(budget)
        with closing(sqlite3.connect(self.source)) as c, c:
            c.row_factory = sqlite3.Row
            c.execute("INSERT INTO universe_cycle_metrics(started_at,finished_at,detail) VALUES(?,?,?)",
                      ("2026-12-15T19:00:00Z", "2026-12-15T19:00:01Z", detail))
            row = c.execute("SELECT rowid AS _rowid,* FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1")
            return canonical(dict(row.fetchone())).encode()

    def test_large_negative_replaces_positive_with_exact_provenance(self):
        first = self.append(True, 10)
        self.reader.read_batch()
        self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "FEASIBLE")
        second = self.append(False, 75000)
        batch = self.reader.read_batch()
        publish_report(self.store, batch)
        report = json.loads(Path(str(self.store.path) + ".latest.json").read_text())
        self.assertEqual(report["scanner"]["status"], "INFEASIBLE")
        self.assertEqual(report["scanner"]["active_budget"]["status"], "INFEASIBLE")
        self.assertEqual(report["scanner"]["full_catalog_budget"]["status"], "INFEASIBLE")
        self.assertEqual(batch["oversize_rows_not_captured"], 0)
        self.assertEqual(batch["projected_scanner_rows"], 1)
        self.assertEqual(self.reader.read_batch()["rows"], 0)
        with closing(self.store.connect()) as c:
            raw, small = [r[0].encode() for r in c.execute("SELECT payload_json FROM events ORDER BY id")]
            self.assertEqual(raw, first)
            self.assertLessEqual(len(small), 65536)
            self.assertNotIn(b'"other"', small)
            receipt = json.loads(small)["scanner_projection"]
            self.assertEqual(receipt["source_bytes"], len(second))
            self.assertEqual(receipt["source_sha256"], hashlib.sha256(second).hexdigest())
            self.assertEqual(receipt, report["scanner_source"]["projection"])
            self.assertEqual(report["scanner_source"]["rowid"], 2)
            self.assertEqual(c.execute("SELECT last_rowid FROM cursors").fetchone()[0], 2)
            c.execute("UPDATE events SET payload_json='{}' WHERE source_rowid=2")
            c.commit()
        with self.assertRaisesRegex(ValueError, "EVIDENCE_HASH_MISMATCH"):
            evidence_report(self.store.path)

    def test_cursor_gap_cannot_reuse_an_older_status_or_import_history(self):
        self.append(True, 2)
        self.reader.read_batch()
        self.append(False, 62000)
        with closing(self.store.connect()) as c, c:
            c.execute("UPDATE cursors SET last_rowid=2")
        self.assertEqual(self.reader.read_batch()["rows"], 0)
        report = evidence_report(self.store.path)
        self.assertEqual(report["scanner"]["status"], "NO_VERIFICADO")
        self.assertEqual(report["scanner"]["reason"], "scanner_cursor_unrepresented")
        self.assertEqual(report["selection"]["captured_events"], 1)
        self.append(False, 42000)
        self.assertEqual(self.reader.read_batch()["rows"], 1)
        self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "INFEASIBLE")

    def test_malformed_or_still_oversize_is_not_a_green_cycle(self):
        self.append(True, 0)
        self.reader.read_batch()
        for kwargs in ({"detail": "{" + "x" * 80000}, {"extra": 68000}):
            with self.subTest(kind=list(kwargs)):
                self.append(True, 0, **kwargs)
                batch = self.reader.read_batch()
                self.assertEqual(batch["oversize_rows_not_captured"], 1)
                self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "NO_VERIFICADO")
        self.append("false", 48000)
        self.reader.read_batch()
        self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "NO_VERIFICADO")

    def test_same_number_on_another_source_and_initial_tail_are_not_evidence(self):
        self.append(True, 10)
        self.reader.read_batch()
        other = BoundedCapture(self.source, self.store, report_only=False)
        self.assertEqual(other.read_batch()["rows"], 0)
        self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "NO_VERIFICADO")

    def test_projection_does_not_raise_the_byte_cap_or_skip_a_batch_boundary(self):
        for i in range(20):
            self.append(i % 2 == 0, 50000, extra=55000)
        first = self.reader.read_batch()
        self.assertTrue(0 < first["rows"] < 20)
        self.assertEqual(first["rows"], first["projected_scanner_rows"])
        with closing(self.store.connect()) as c:
            size = c.execute("SELECT sum(length(cast(payload_json AS BLOB))) FROM events").fetchone()[0]
            self.assertLessEqual(size, 1024 * 1024)
        self.assertEqual(first["rows"] + self.reader.read_batch()["rows"], 20)
        self.assertEqual(self.reader.read_batch()["rows"], 0)
        self.assertEqual(evidence_report(self.store.path)["scanner"]["status"], "INFEASIBLE")

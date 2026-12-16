"""Reproduce the difference between warning lines and interrupted capture polls in #234."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from rc6_performance import capture
from tests.test_rc6_299_performance_capture import Polls


def source_file(tmp_path):
    path = tmp_path / "paper.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript("""
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INTEGER);
            INSERT INTO observer_state VALUES (1, 'PRODUCTION_PAPER', 0);
            CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, detail TEXT);
        """)
    return path


def test_repeated_interruptions_are_counted_once_per_poll_and_reported_after_recovery(tmp_path, monkeypatch):
    path = source_file(tmp_path)
    original = capture.BoundedCapture.read_batch
    failures = iter(("SOURCE_CATALOG", "SOURCE_CATALOG", "SOURCE_OPEN", None))
    def read(self):
        stage = next(failures)
        if not stage:
            return original(self)
        self.stage = stage
        self.source_deadline_hit = True
        if stage == "SOURCE_OPEN":
            raise TimeoutError("private")
        error = sqlite3.OperationalError("private")
        error.sqlite_errorcode = sqlite3.SQLITE_INTERRUPT
        raise error
    monkeypatch.setattr(capture.os, "nice", lambda _: None)
    monkeypatch.setattr(capture.BoundedCapture, "read_batch", read)
    capture.run_worker(path, Polls(4))
    output = Path(str(path) + ".performance.sqlite.latest.json").read_text()
    assert "private" not in output
    payload = json.loads(output)
    window = payload["capture"]["polls"]
    assert window["attempts"] == 4 and window["completed"] == 1
    assert window["deadlines"] == {"SOURCE_CATALOG": 2, "SOURCE_OPEN": 1}
    assert window["source_budget_ms"] == 150 and window["partial"] == 0
    assert window["first_deadline_at"] <= window["last_deadline_at"] <= payload["generated_at"]
    assert payload["decision_effect"] == "NONE" and payload["real_order_routes"] == []


def test_no_double_count_on_failed_report_and_no_leak_across_publications(tmp_path, monkeypatch):
    path = source_file(tmp_path)
    saved = []
    def publish(store, report):
        saved.append(report["polls"])
        if len(saved) == 1:
            busy = sqlite3.OperationalError("busy")
            busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
            raise busy
    monkeypatch.setattr(capture.os, "nice", lambda _: None)
    monkeypatch.setattr(capture, "publish_report", publish)
    results = iter(("CAPTURED", "CAPTURED", "EVIDENCE_CAPACITY_REACHED"))
    monkeypatch.setattr(capture.BoundedCapture, "read_batch", lambda _: {"status": next(results), "rows": 0})
    capture.run_worker(path, Polls(3))
    assert [item["attempts"] for item in saved] == [1, 2, 1]
    assert [item["completed"] for item in saved] == [1, 2, 0]
    assert [item["publication_failures"] for item in saved] == [0, 1, 0]
    assert all(item["deadlines"] == {} for item in saved)


def test_partial_poll_seals_only_complete_rows_and_exposes_stage(tmp_path, monkeypatch):
    path = source_file(tmp_path)
    store = capture.EvidenceStore(tmp_path / "evidence.db")
    reader = capture.BoundedCapture(path, store, report_only=True)
    reader.read_batch()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executemany("INSERT INTO universe_cycle_metrics VALUES(?,?)", [(1, "one"), (2, "two")])
    original = capture.canonical
    clock = [0.0]
    def advance(payload):
        if isinstance(payload, dict) and payload.get("_rowid") == 1:
            clock[0] = 1.0
        return original(payload)
    with monkeypatch.context() as scoped:
        scoped.setattr(capture, "canonical", advance)
        scoped.setattr(capture.time, "monotonic", lambda: clock[0])
        first = reader.read_batch()
    assert first["rows"] == 1 and first["source_deadline_stage"] == "SOURCE_UNIVERSE_CYCLE_METRICS"
    assert reader.read_batch()["rows"] == 1 and reader.read_batch()["rows"] == 0
    with closing(store.connect()) as evidence:
        assert [r[0] for r in evidence.execute("SELECT source_rowid FROM events ORDER BY id")] == [1, 2]


def test_schema_change_is_detected_and_guard_is_checked_even_on_empty_polls(tmp_path):
    path = source_file(tmp_path)
    reader = capture.BoundedCapture(path, capture.EvidenceStore(tmp_path / "evidence.db"), report_only=True)
    reader.read_batch()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.executescript("CREATE TABLE decision_evidence_snapshots(payload_json TEXT, payload_sha256 TEXT);"
                           "INSERT INTO decision_evidence_snapshots VALUES ('old', 'historical');")
    assert reader.read_batch()["started_at_tail"]["decision_evidence_snapshots"]["rowid"] == 1
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="PAPER_SOURCE_SAFETY_REQUIRED"):
        reader.read_batch()


def test_database_replacement_cannot_inherit_a_cursor_or_schema(tmp_path):
    path = source_file(tmp_path)
    store = capture.EvidenceStore(tmp_path / "evidence.db")
    reader = capture.BoundedCapture(path, store, report_only=True)
    reader.read_batch()
    old = path.rename(tmp_path / "old.sqlite")
    assert old.exists()
    source_file(tmp_path)
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("INSERT INTO universe_cycle_metrics VALUES(1, 'another source')")
    with pytest.raises(ValueError, match="CAPTURE_SOURCE_CHANGED"):
        reader.read_batch()
    with closing(store.connect()) as evidence:
        assert evidence.execute("SELECT count(*) FROM events").fetchone()[0] == 0
    replacement = capture.BoundedCapture(path, store, report_only=True)
    assert replacement.source_key != reader.source_key
    assert replacement.read_batch()["started_at_tail"]["universe_cycle_metrics"]["rowid"] == 1

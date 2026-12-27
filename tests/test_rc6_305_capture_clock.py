"""Attribute one bounded capture clock across evidence, SQLite and the final row."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from unittest.mock import Mock

import pytest

from rc6_performance import capture, segments


@pytest.fixture
def reader(tmp_path):
    source = tmp_path / "paper.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
            CREATE TABLE decision_evidence_snapshots(id INTEGER PRIMARY KEY,payload_json TEXT,payload_sha256 TEXT);
        """)
    base = tmp_path / "paper.db.performance.sqlite"
    names = [base.name] + [f"{base.name}.segment.{n:06d}.sqlite" for n in range(1, 5)]
    for name in names:
        capture.EvidenceStore(tmp_path / name)
    segments.manifest_path(base).write_text(json.dumps(dict(schema=segments.SCHEMA, segments=names, active=names[-1])))
    result = capture.BoundedCapture(source, capture.EvidenceStore(base), report_only=True)
    assert result.seconds == .15 and result.read_batch()["rows"] == 0
    return result


def append(reader):
    with closing(sqlite3.connect(reader.source)) as db, db:
        db.execute("INSERT INTO decision_evidence_snapshots VALUES(1,'{}',?)", (sha256(b"{}").hexdigest(),))


def ledger(reader):
    with closing(reader.evidence.connect()) as db:
        return tuple(db.execute("SELECT last_rowid,(SELECT COUNT(*) FROM events) FROM cursors").fetchone())


def test_late_manifest_never_opens_source_or_advances_evidence(reader, monkeypatch):
    append(reader)
    clock = Mock(return_value=0.)
    monkeypatch.setattr(capture.time, "monotonic", clock)
    original = capture.evidence_paths

    def delayed(base):
        paths = original(base)
        clock.return_value = .151
        return paths

    monkeypatch.setattr(capture, "evidence_paths", delayed)
    connections = Mock(wraps=sqlite3.connect)
    monkeypatch.setattr(sqlite3, "connect", connections)
    with pytest.raises(TimeoutError) as error:
        reader.read_batch()
    assert all(call.args[0] != reader.source.as_uri() + "?mode=ro" for call in connections.call_args_list)
    assert ledger(reader) == (0, 0)
    assert capture._capture_failure(reader, error.value)[1:] == ("EVIDENCE_CURSOR", -1, "SOURCE_DEADLINE")
    assert reader.read_batch()["rows"] == 1 and ledger(reader) == (1, 1)
    assert reader.read_batch()["rows"] == 0


@pytest.mark.parametrize("stall,stage", [
    ("CONNECT", "SOURCE_OPEN"), ("observer_state", "SOURCE_SAFETY"),
    ("schema_version", "SOURCE_CATALOG"), ("decision_evidence_snapshots", "SOURCE_DECISION_EVIDENCE_SNAPSHOTS"),
])
def test_short_statements_share_deadline_even_when_final_query_is_empty(reader, monkeypatch, stall, stage):
    # No artificial sleep or SQLite interrupt. The schema fits below a progress callback.
    clock = Mock(return_value=0.)
    monkeypatch.setattr(capture.time, "monotonic", clock)
    connect = sqlite3.connect

    class Source(sqlite3.Connection):
        def execute(self, sql, *args):
            rows = super().execute(sql, *args)
            if stall in sql:
                clock.return_value = .151
            return rows

    def slow(path, *args, **kwargs):
        if path != reader.source.as_uri() + "?mode=ro":
            return connect(path, *args, **kwargs)
        db = connect(path, *args, factory=Source, **kwargs)
        if stall == "CONNECT":
            clock.return_value = .151
        return db

    monkeypatch.setattr(sqlite3, "connect", slow)
    with pytest.raises(TimeoutError) as error:
        reader.read_batch()
    assert capture._capture_failure(reader, error.value)[1:] == (stage, -1, "SOURCE_DEADLINE")
    assert ledger(reader) == (0, 0)


def test_cursor_cost_reduces_remaining_budget_and_final_row_is_committed_once(reader, monkeypatch):
    append(reader)
    clock = Mock(return_value=0.)
    monkeypatch.setattr(capture.time, "monotonic", clock)
    original = capture.canonical

    def slow_manifest(base):
        paths = segments.evidence_paths(base)
        if reader.stage == "EVIDENCE_CURSOR":
            clock.return_value += .14
        return paths

    def slow_final_row(row):
        data = original(row)
        if isinstance(row, dict) and "payload_sha256" in row:
            clock.return_value += .011
        return data

    monkeypatch.setattr(capture, "evidence_paths", slow_manifest)
    monkeypatch.setattr(capture, "canonical", slow_final_row)
    result = reader.read_batch()
    assert result["source_deadline_stage"] == "SOURCE_DECISION_EVIDENCE_SNAPSHOTS"
    assert result["evidence_cursor_seconds"] == pytest.approx(.14)
    assert result["source_read_seconds"] == pytest.approx(.011)
    assert result["rows"] == 1 and ledger(reader) == (1, 1)
    assert reader.read_batch()["rows"] == 0 and ledger(reader) == (1, 1)


def test_worker_publication_charges_cursor_expiry_once_on_normal_cadence(reader, monkeypatch):
    clock = Mock(return_value=0.)
    monkeypatch.setattr(capture.time, "monotonic", clock)
    monkeypatch.setattr(capture.os, "nice", lambda _: None)
    monkeypatch.setattr(capture, "BoundedCapture", lambda *args, **kwargs: reader)
    publish = Mock()
    monkeypatch.setattr(capture, "publish_report", publish)

    def delayed(base):
        paths = segments.evidence_paths(base)
        if reader.stage == "EVIDENCE_CURSOR":
            clock.return_value = .151
        return paths

    monkeypatch.setattr(capture, "evidence_paths", delayed)
    stop = Mock()
    stop.is_set.side_effect = [False, False, True]
    capture.run_worker(reader.source, stop)
    assert [call.args for call in stop.wait.call_args_list] == [(5,), (5,)]
    assert publish.call_count == 1
    polls = publish.call_args.args[1]["polls"]
    assert (polls["attempts"], polls["failed"], polls["partial"], polls["completed"]) == (2, 1, 0, 1)
    assert polls["deadlines"] == {"EVIDENCE_CURSOR": 1}
    assert polls["source_budget_ms"] == 150

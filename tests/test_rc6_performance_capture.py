import json
import sqlite3
import sys
import time
from pathlib import Path
from dataclasses import replace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from be_paper_engine import PaperStore, PaperBroker, D, Quote
from bm_exit_supervisor import PositionExitSupervisor
from rc6_performance.capture import BoundedCapture, EvidenceStore, ExitTelemetry, run_worker
from datetime import datetime, timedelta, timezone


def quote(price="100", minute=0, at=None):
    at = at or (datetime(2026, 8, 25, 14, tzinfo=timezone.utc)+timedelta(minutes=minute)).isoformat()
    price = D(price)
    return Quote("GGAL", "ACCIONES", "A-24HS", price, price-D(".1"), price+D(".1"),
                 D(1000), D(1000), at, currency="ARS", market="BYMA", metadata_source="TEST_FIXTURE",
                 book_at=at, trade_at=at, last_kind="TRADE")


@pytest.fixture(autouse=True)
def isolate_execution_ledger_from_admission_policy(monkeypatch):
    # These synthetic cases test capture/exit execution, not admission policy.
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")


def test_capture_is_read_only_incremental_atomic_and_does_not_backfill(tmp_path, monkeypatch):
    # This tests cursor semantics, not elapsed runtime on a contended CI host.
    # The 150-ms fail-closed deadline is covered independently by #305 and the
    # real WAL contention test below; do not enlarge the production budget.
    from types import SimpleNamespace
    from rc6_performance import capture as capture_module
    monkeypatch.setattr(capture_module, "time", SimpleNamespace(monotonic=lambda: 0.0))
    source = PaperStore(str(tmp_path/"source.db"))
    source.add_quote(quote())
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    assert capture.seconds == .15
    start = capture.read_batch()
    assert start["rows"] == 0 and start["started_at_tail"]
    source.add_quote(quote(minute=1))
    a = capture.read_batch()
    assert a["rows"] == 1
    assert capture.read_batch()["rows"] == 0
    resumed = BoundedCapture(source.path, target)
    assert resumed.read_batch()["rows"] == 0
    with source.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM market_snapshots").fetchone()[0] == 2
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone()


def test_report_capture_starts_at_tail_then_records_only_report_inputs(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    evidence = EvidenceStore(tmp_path/"evidence.db")
    legacy = BoundedCapture(source.path, evidence)
    legacy.read_batch()
    source.add_quote(quote(minute=1))
    source.record_decision("during-pause", quote(minute=1), "HOLD", D(".1"), "test", {})

    capture = BoundedCapture(source.path, evidence, report_only=True)
    start = capture.read_batch()
    assert start["rows"] == 0
    assert start["started_at_tail"]["decision_evidence_snapshots"]["rowid"] == 1
    assert "market_snapshots" not in start["started_at_tail"]
    source.add_quote(quote(minute=2))
    source.record_decision("after-enable", quote(minute=2), "HOLD", D(".1"), "test", {})
    assert capture.read_batch()["rows"] == 1
    assert BoundedCapture(source.path, evidence, report_only=True).read_batch()["rows"] == 0
    with evidence.connect() as connection:
        rows = connection.execute("SELECT source_table,source_rowid FROM events").fetchall()
        assert [tuple(row) for row in rows] == [("decision_evidence_snapshots", 2)]


def test_managed_capture_protects_disk_before_an_active_segment_is_full(tmp_path, monkeypatch):
    from rc6_performance.segments import SHADOW_DISK_RESERVE_BYTES
    from types import SimpleNamespace

    source = PaperStore(str(tmp_path/"source.db"))
    evidence = EvidenceStore(tmp_path/"evidence.db", minimum_free_bytes=SHADOW_DISK_RESERVE_BYTES)
    capture = BoundedCapture(source.path, evidence)
    monkeypatch.setattr("rc6_performance.segments.shutil.disk_usage",
                        lambda _: SimpleNamespace(free=SHADOW_DISK_RESERVE_BYTES + evidence.maximum_bytes))
    capture.read_batch()
    source.add_quote(quote(minute=1))
    monkeypatch.setattr("rc6_performance.segments.shutil.disk_usage",
                        lambda _: SimpleNamespace(free=SHADOW_DISK_RESERVE_BYTES + evidence.maximum_bytes - 1))
    assert not evidence.at_capacity()
    assert capture.read_batch()["status"] == "EVIDENCE_DISK_RESERVE_REQUIRED"
    with evidence.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        assert connection.execute("SELECT MAX(last_rowid) FROM cursors").fetchone()[0] == 0


def test_read_only_capture_survives_real_wal_writer_without_waiting_twenty_seconds(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    capture = BoundedCapture(source.path, EvidenceStore(tmp_path/"evidence.db"))
    capture.read_batch()
    blocker = sqlite3.connect(source.path)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        at = time.monotonic()
        assert capture.read_batch()["status"] == "CAPTURED"
        assert time.monotonic()-at < .5
    finally:
        blocker.rollback()
        blocker.close()


def test_source_paper_state_and_separate_database_are_required(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    with pytest.raises(ValueError, match="SEPARATE"):
        BoundedCapture(source.path, EvidenceStore(source.path))
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    source.state(real_orders_sent=1)
    with pytest.raises(ValueError, match="SAFETY"): capture.read_batch()


def test_tampered_immutable_snapshot_does_not_advance_checkpoint(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    capture.read_batch()
    source.record_decision("k", quote(), "HOLD", D(".1"), "test", {})
    with source.connect() as c:
        c.execute("UPDATE decision_evidence_snapshots SET payload_sha256='bad'")
    with pytest.raises(ValueError, match="HASH"): capture.read_batch()
    with target.connect() as c:
        assert c.execute("SELECT last_rowid FROM cursors WHERE source_table='decision_evidence_snapshots'").fetchone()[0] == 0


def test_capture_storage_quota_is_explicit(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    target = EvidenceStore(tmp_path/"evidence.db", maximum_bytes=1)
    assert BoundedCapture(source.path, target).read_batch()["status"] == "EVIDENCE_CAPACITY_REACHED"


def test_existing_128m_evidence_remains_writable_under_bounded_default_quota(tmp_path):
    evidence = EvidenceStore(tmp_path/"evidence.db")
    # A sparse sidecar exercises the quota arithmetic without allocating 128 MiB.
    sidecar = Path(str(evidence.path)+"-shm")
    with sidecar.open("wb") as output:
        output.truncate(128*1024*1024 + 65536)
    assert evidence.at_capacity() is False
    with sidecar.open("wb") as output:
        output.truncate(256*1024*1024)
    assert evidence.at_capacity() is True


def test_performance_worker_refreshes_report_even_when_capture_is_at_capacity(tmp_path, monkeypatch):
    from rc6_performance import capture as capture_module
    source = PaperStore(str(tmp_path/"source.db"))
    monkeypatch.setattr(capture_module.os, "nice", lambda _value: None)
    monkeypatch.setattr(BoundedCapture, "read_batch",
                        lambda _self: {"status": "EVIDENCE_CAPACITY_REACHED", "rows": 0})

    class OneCycle:
        finished = False

        def is_set(self):
            return self.finished

        def wait(self, _seconds):
            self.finished = True

    run_worker(source.path, OneCycle())
    output = Path(str(source.path)+".performance.sqlite.latest.json")
    assert output.is_file()
    report = json.loads(output.read_text())
    assert report["schema"] == "rc6.performance-report.v1"
    assert report["selection"]["captured_events"] == 0


def test_exit_probe_tracks_commit_and_final_fill_and_does_not_rewrite(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    broker = PaperBroker(source)
    q = quote(at="2026-08-28T11:00:00-03:00")
    assert broker._open(q, D(".8"), {})[0]
    p = source.open_positions()[0]
    telemetry = ExitTelemetry(tmp_path/"evidence.db")
    at = "2026-08-28T11:01:00-03:00"
    supervisor = PositionExitSupervisor(broker, clock_fn=lambda: at, telemetry=telemetry)
    q = quote(price="90", at=at)
    assert supervisor.supervise(p, q, at).state == "CLOSED"
    with telemetry.store.connect() as c:
        rows = c.execute("SELECT stage,at FROM exit_probes ORDER BY stage").fetchall()
        assert {r[0] for r in rows} == {"CONDITION", "INTENT_COMMITTED", "FINAL_FILL"}
    telemetry.record(p["paper_id"], "CONDITION", "2026-08-28T12:00:00-03:00", "OTHER")
    with telemetry.store.connect() as c:
        assert c.execute("SELECT at FROM exit_probes WHERE stage='CONDITION'").fetchone()[0] == at


def test_diagnostic_failure_cannot_block_exit_or_fake_fill(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    broker = PaperBroker(source)
    q = quote(at="2026-08-28T11:00:00-03:00")
    assert broker._open(q, D(".8"), {})[0]
    p = source.open_positions()[0]
    class Broken:
        def record(self, *args): raise sqlite3.OperationalError("database is locked")
    at = "2026-08-28T11:01:00-03:00"
    sup = PositionExitSupervisor(broker, clock_fn=lambda: at, telemetry=Broken())
    assert sup.supervise(p, quote(price="90", at=at), at).state == "CLOSED"
    assert len(source.recent_closed()) == 1

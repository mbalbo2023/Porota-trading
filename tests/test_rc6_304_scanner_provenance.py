"""The latest SHADOW publication can contain a scanner row from a previous release."""
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from rc6_performance import capture, report
from rc6_performance.common import canonical
from rc6_performance.scanner import ScanBudget
from tests.test_rc6_299_performance_capture import Polls


SHA, TREE = "a" * 40, "b" * 40


class Clock(datetime):
    value = "2026-12-16T16:00:10+00:00"

    @classmethod
    def now(cls, tz=None):
        return datetime.fromisoformat(cls.value).astimezone(tz)


@pytest.fixture(params=[0, 75000], ids=["raw", "projected"])
def scanner(tmp_path, monkeypatch, request):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    monkeypatch.setattr(report, "datetime", Clock)
    monkeypatch.setattr(capture.os, "nice", lambda _: None)
    path = tmp_path / "source.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE observer_state(id INTEGER, mode TEXT, real_orders_sent INTEGER);
            INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0);
            CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY, started_at TEXT,
                finished_at TEXT, detail TEXT);
        """)
    store = capture.EvidenceStore(str(path) + ".performance.sqlite")
    reader = capture.BoundedCapture(path, store, report_only=True)
    reader.read_batch()

    def publish(*, start="2026-12-16T15:59:56Z", end="2026-12-16T16:00:01Z", source=True):
        budget = ScanBudget(9, 9, 2, 5, 4, 600).report()
        data = dict(rotation_pool=9, rotation_slots=2, estimated_cycle_seconds=5,
                    required_samples=4, window_minutes=10, feasible=True,
                    active_plan=dict(active_budget=budget, full_catalog_budget=budget),
                    other="x" * request.param)
        if source:
            data["paper_family_scan"] = dict(source_sha=SHA, source_tree=TREE, complete=True)
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("INSERT INTO universe_cycle_metrics VALUES(?,?,?,?)",
                       (20871, start, end, "Límite=2; foco+rotación; factibilidad=" + json.dumps(data)))
            raw = canonical(dict(db.execute("SELECT rowid AS _rowid,* FROM universe_cycle_metrics").fetchone()))
        assert reader.read_batch()["rows"] == 1
        # The publication timer may fire on an empty poll, including after restart.
        capture.run_worker(path, Polls(1))
        live = json.loads(Path(str(store.path) + ".latest.json").read_bytes())
        assert live["capture"]["rows"] == 0 and live["capture"]["polls"]["completed"] == 1
        assert live["scanner_source"]["rowid"] == live["scanner_source"]["cursor"] == 20871
        if request.param:
            assert live["scanner_source"]["projection"]["source_sha256"] == hashlib.sha256(raw.encode()).hexdigest()
        assert report.evidence_report(store.path)["scanner"]["status"] == "FEASIBLE"
        assert live["decision_effect"] == "NONE" and live["real_order_routes"] == []
        return live

    return publish


@pytest.mark.parametrize("field", ["POROTA_BUILD_SHA", "POROTA_CANDIDATE_TREE_SHA"])
def test_publisher_cannot_claim_another_release(scanner, monkeypatch, field):
    monkeypatch.setenv(field, "c" * 40)
    live = scanner()
    assert live["scanner"] == {"status": "NO_VERIFICADO", "reason": "scanner_release_mismatch"}
    assert live["scanner_source"]["source_sha"] == SHA and live["scanner_source"]["source_tree"] == TREE
    assert live["scanner_source"]["recorded_status"] == "FEASIBLE"


def test_old_projection_without_release_is_explicitly_unverified(scanner):
    assert scanner(source=False)["scanner"] == {"status": "NO_VERIFICADO", "reason": "scanner_release_unverified"}


@pytest.mark.parametrize(("published", "expected"), [
    ("2026-12-17T02:59:59+00:00", "FEASIBLE"),  # Still the 16th in Argentina.
    ("2026-12-17T03:00:00+00:00", "NO_VERIFICADO"),
])
def test_publication_uses_the_scanner_session_in_argentina(scanner, monkeypatch, published, expected):
    monkeypatch.setattr(Clock, "value", published)
    live = scanner()
    assert live["scanner"]["status"] == expected
    if expected == "NO_VERIFICADO":
        assert live["scanner"]["reason"] == "scanner_other_session"
    assert live["scanner_source"]["finished_at"] == "2026-12-16T16:00:01Z"


@pytest.mark.parametrize("end", ["2026-12-16T16:00:11Z", "2026-12-16T15:59:55Z", "2026-12-16T16:00:01"])
def test_future_reversed_or_naive_clock_is_not_current(scanner, end):
    assert scanner(end=end)["scanner"] == {"status": "NO_VERIFICADO", "reason": "scanner_clock_invalid"}

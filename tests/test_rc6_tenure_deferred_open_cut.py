from dataclasses import replace
from pathlib import Path
from datetime import timedelta
import sqlite3

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import ledger_source_identity
from rc6_shadow_runtime import tenure, tenure_deferred as deferred
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_shadow_fund_execution import noon
from tests.test_rc6_shadow_runtime_wiring import make_store
from tests.test_rc6_economic_horizons_279 import KEY, READY, book


@pytest.fixture(autouse=True)
def build_binding(monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", "1"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "2"*40)


def setup_case(tmp_path):
    store, _ = make_store(tmp_path, count=0)
    source = ledger_source_identity(store.path)
    old, at = noon("2026-11-04"), noon("2026-12-10")
    files = EvidenceFiles(tmp_path/"dynamic-shadow", protected=(store.path,))
    initial = tenure.advance(None, [READY], {KEY:book(old)}, old, source)
    with store.connect() as c:
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (*KEY, "FIXTURE", "fixture", at.isoformat(), "test", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
    q = book(at)
    q = replace(q, iol_trade_evidence=dict(identity=list(KEY), gateway_generation="b"*64,
        trade_at=q.trade_at, price=str(q.last), received_at=q.trade_at, quote_received_at=q.observed_at))
    store.add_quote(q)
    close = at + timedelta(hours=10)
    due = digest([source, tenure.SCHEMA, KEY, 1])
    return store, source, at, close, files, initial, due


def test_open_raw_only_and_closed_marketwide_replay_without_source(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    from be_paper_engine import PaperStore
    with files:
        files.write(tenure.FILE, initial)
        with monkeypatch.context() as guard:
            guard.setattr(tenure, "advance", lambda *_a, **_k: pytest.fail("OPEN economy"))
            guard.setattr(PaperStore, "quote_from_snapshot", lambda *_: pytest.fail("OPEN quote reconstruction"))
            result = tenure.continue_due(files, store.path, at, source)
        assert result["status"] == "CAPTURED_RAW_ONLY"
        assert files.read(tenure.FILE) == initial
        assert deferred.pending(files, initial) == 1
        cut = deferred.next_cut(files, initial)[3]
        assert cut["rows"][0]["quote"]["snapshot_id"] > 0 and cut["dataset"] == source
        # BYMA closed, but A3/US may still trade. Replay must not run.
        early = at + timedelta(hours=5, minutes=5)
        assert tenure.replay_due(files, early, source, clock=lambda: early)["status"] == "NOT_CLOSED"
        assert files.read(tenure.FILE) == initial
        tenure.publish(files, [], {}, close, source, closed_observation=True)
        assert files.read(tenure.FILE) == initial
        with monkeypatch.context() as guard:
            guard.setattr(PaperStore, "connect", lambda *_a, **_k: pytest.fail("replay source DB"))
            result = tenure.replay_due(files, close, source, clock=lambda: close)
        assert result["updated"] == 1 and result["pending"] == 0
        report = files.read(tenure.FILE)
        assert report["cases"][due]["state"] == "CLOSED"
        assert report["as_of"] == tenure.stamp(at).isoformat()
        assert report[deferred.CURSOR]["sequence"] == 1
        # Cursor and economy commit together. Replay is idempotent.
        assert tenure.replay_due(files, close, source, clock=lambda: close)["replayed"] == 0
        assert files.read(tenure.FILE) == report


def test_interrupted_report_write_retries_exact_same_cut(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    with files:
        files.write(tenure.FILE, initial)
        tenure.continue_due(files, store.path, at, source)
        with monkeypatch.context() as guard:
            def crash(*a, **kw): raise OSError("simulated interruption")
            guard.setattr(files, "write", crash)
            with pytest.raises(OSError, match="simulated"):
                tenure.replay_due(files, close, source, clock=lambda: close)
        assert deferred.pending(files, files.read(tenure.FILE)) == 1
        assert files.read(tenure.FILE) == initial
        assert tenure.replay_due(files, close, source, clock=lambda: close)["updated"] == 1
        assert files.read(tenure.FILE)["cases"][due]["observations"] == initial["cases"][due]["observations"] + 1


def test_deploy_or_fee_change_records_terminal_gap_never_reprices(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    with files:
        files.write(tenure.FILE, initial)
        monkeypatch.setenv("POROTA_BUILD_SHA", "1"*40)
        tenure.continue_due(files, store.path, at, source)
        monkeypatch.setenv("POROTA_BUILD_SHA", "2"*40)
        result = tenure.replay_due(files, close, source, clock=lambda: close)
        report = files.read(tenure.FILE)
        assert result["status"] == "NO_VERIFICADO_REPLAY_GAPS" and result["pending"] == 0
        assert report["as_of"] == initial["as_of"] and report["cases"] == initial["cases"]
        assert report[deferred.CURSOR]["last_terminal_gap"] == "BUILD_OR_POLICY_CHANGED"
        assert report[deferred.CURSOR]["input_source_sha"] == "1"*40
        assert report["prospective_intraday_replay"] == "NO_VERIFICADO_DEFERRED_INPUT_GAPS"


def test_mutation_guard_and_authenticated_cut_chain(tmp_path):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    with files:
        files.write(tenure.FILE, initial)
        tenure.continue_due(files, store.path, at, source)
        path = files.root / deferred.DIRECTORY / deferred.JOURNAL
        with sqlite3.connect(path) as c:
            with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE"):
                c.execute("UPDATE cuts SET body=x'00'")
            with pytest.raises(sqlite3.IntegrityError, match="IMMUTABLE"):
                c.execute("DELETE FROM cuts")
            # Simulate corruption bypassing SQL guard; digest still detects it.
            c.execute("DROP TRIGGER cuts_no_update")
            c.execute("UPDATE cuts SET sha=?", ("f"*64,))
        with pytest.raises(ValueError, match="CHAIN_INVALID"):
            tenure.replay_due(files, close, source, clock=lambda: close)
        assert files.read(tenure.FILE) == initial


def test_bounded_spool_gap_is_durable_without_mutating_cases(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    monkeypatch.setattr(deferred, "MAX_CUT_BYTES", 1)
    with files:
        files.write(tenure.FILE, initial)
        assert tenure.continue_due(files, store.path, at, source)["status"] == "NO_VERIFICADO_CAPTURE_GAP"
        assert files.read(tenure.FILE) == initial
        result = tenure.replay_due(files, close, source, clock=lambda: close)
        report = files.read(tenure.FILE)
        assert result["status"] == "NO_VERIFICADO_REPLAY_GAPS"
        assert report["cases"] == initial["cases"] and report["as_of"] == initial["as_of"]
        assert report["deferred_capture_gap"]["count"] == 1
        assert report["prospective_intraday_replay"] == "NO_VERIFICADO_DEFERRED_INPUT_GAPS"


def test_retention_pressure_stops_capture_without_deleting_or_reopening_paper(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    monkeypatch.setattr(deferred, "MAX_CUTS", 1)
    with files:
        files.write(tenure.FILE, initial)
        assert tenure.continue_due(files, store.path, at, source)["status"] == "CAPTURED_RAW_ONLY"
        assert tenure.continue_due(files, store.path, at, source)["status"] == "CAPTURED_IDENTICAL_RETRY"
        later = at + timedelta(seconds=30)
        assert tenure.continue_due(files, store.path, later, source)["status"] == "NO_VERIFICADO_RETENTION_PRESSURE"
        gap = deferred.capture_gaps(files)
        assert gap["retention_pressure"] is True
        assert tenure.continue_due(files, tmp_path/"does-not-exist", later, source)["status"] == "NO_VERIFICADO_RETENTION_PRESSURE"
        assert deferred.capture_gaps(files) == gap
        assert deferred.pending(files, initial) == 1
        result = tenure.replay_due(files, close, source, clock=lambda: close)
        assert result["pending"] == 0 and result["status"] == "NO_VERIFICADO_REPLAY_GAPS"
        report = files.read(tenure.FILE)
        assert report[deferred.CURSOR]["sequence"] == 1
        assert report["prospective_intraday_replay"] == "NO_VERIFICADO_DEFERRED_INPUT_GAPS"
        with sqlite3.connect(files.root/deferred.DIRECTORY/deferred.JOURNAL) as c:
            assert c.execute("SELECT COUNT(*) FROM cuts").fetchone()[0] == 1


def test_source_sql_failure_has_durable_gap_and_no_fake_close(tmp_path, monkeypatch):
    store, source, at, close, files, initial, due = setup_case(tmp_path)
    with files:
        files.write(tenure.FILE, initial)
        original = sqlite3.connect
        def unavailable(path, *args, **kwargs):
            if str(path).startswith(Path(store.path).as_uri() + "?"):
                raise sqlite3.OperationalError("interrupted")
            return original(path, *args, **kwargs)
        with monkeypatch.context() as guard:
            guard.setattr(sqlite3, "connect", unavailable)
            result = tenure.continue_due(files, store.path, at, source)
        assert result["status"] == "NO_VERIFICADO_CAPTURE_GAP"
        assert deferred.capture_gaps(files)["last_reason"] == "TENURE_DEFERRED_SOURCE_READ_FAILED"
        assert files.read(tenure.FILE) == initial
        assert tenure.replay_due(files, close, source, clock=lambda: close)["updated"] == 0
        report = files.read(tenure.FILE)
        assert report["cases"] == initial["cases"] and report["as_of"] == initial["as_of"]

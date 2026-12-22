"""Real journal + selector seal; no authorisation via fabricated completion."""
from datetime import date, timedelta
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import sqlite3
from threading import Event

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import ledger_source_identity, root
from rc6_paper_selection_reader import read_paper_operational_selection
from rc6_paper_selector_schedule import Ledger, _path
from rc6_shadow_runtime.deferred_learning import Journal
from rc6_shadow_runtime import live_learning as ll
from rc6_shadow_runtime.worker import ShadowRuntime
from scripts import rc6_deferred_incomplete_custody as custody
from scripts.rc6_deferred_deploy_continuity import observe
from scripts.rc6_source_cycle_dispatch import postclose_window
from tests.test_rc6_paper_selector_owner import SHA, TREE
from tests.test_rc6_shadow_runtime_wiring import make_store, OPEN, PRE


@contextmanager
def _journal(path, database):
    journal = Journal(path, binding=Journal.peek_binding(path), protected=(database,), resume=True)
    try:
        yield journal
    finally:
        journal.close()


@pytest.fixture
def epoch(tmp_path, monkeypatch):
    for key, value in {
        "POROTA_BUILD_SHA": SHA, "POROTA_CANDIDATE_TREE_SHA": TREE,
        "EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED",
        "ALLOW_REAL_ORDERS": "false", "POROTA_SHADOW_DEFERRED_LEARNING": "true",
        "POROTA_RC6_MARKET_PROVIDER": "IOL_REST",
    }.items():
        monkeypatch.setenv(key, value)

    def make(*, incomplete=True, continuity=True):
        store, _ = make_store(tmp_path, count=1)
        paper = root(store.path)
        producer = ShadowRuntime(store.path, evidence_root=paper, source_roots=[], paper_selection_owner=True)
        consumer = ShadowRuntime(store.path, evidence_root=paper.parent / "dynamic-shadow",
                                 source_roots=[], downstream_paper=True)
        producer.tick(PRE, live_selection=True)
        session = OPEN.date().isoformat()
        close = postclose_window(date.fromisoformat(session))[0] + timedelta(minutes=45)
        with Ledger(paper, session, ledger_source_identity(store.path)) as ledger:
            for seconds in (1, 31, 61):
                at = OPEN + timedelta(seconds=seconds)
                attempt = ledger.begin(at)
                report = producer.tick(at, live_selection=True, planned_attempt=attempt)
                ledger.commit(attempt, report)
                received = read_paper_operational_selection(paper, as_of=at, include_schedule=True)
                ll.advance_from_paper(consumer, received, clock=lambda: at, stop=Event())
            if incomplete:
                at = OPEN + timedelta(seconds=91)
                ledger.fail(ledger.begin(at), "PAPER_PLANNED_PREVIOUS_UNRESOLVED")
                active = ll.active_deferred_epoch(consumer)
                # Fixture models the historical predecessor's irreversible
                # marker; use the original Journal protocol, not the new
                # SHADOW transient-read policy under separate development.
                with _journal(active, store.path) as journal:
                    journal.mark_missed(4, at, "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
                    assert journal.status()["unresolved_reason"] == "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED"
            ledger.seal(close, continuity_verified=continuity and ledger.reconcile_latest(paper))
        path = next((paper.parent / custody.ACTIVE).glob("*/shadow-cuts.sqlite"))
        return store.path, paper, path, _path(paper, session), close
    return make


def plan(db, now):
    return custody.plan_incomplete_custody(db, enabled=True, source_sha=SHA, source_tree=TREE, now=now)


def commit(db, prepared, now):
    return custody.commit_incomplete_custody(db, plan=prepared, now=now)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_exact_incomplete_epoch_preserved_without_bridge_or_learning(epoch):
    db, paper, path, selector, close = epoch()
    raw, ledger, database = sha(path), sha(selector), sha(db)
    before = sorted(p.name for p in path.parent.iterdir())
    prepared = plan(db, close)
    assert prepared["failed_attempts"] == 1 and prepared["committed_attempts"] == 3
    assert prepared["seal_complete"] is False and prepared["bridge_present"] is False
    assert prepared["learning_complete"] is False and prepared["unresolved_sequence"] == 4
    assert prepared["unresolved_reason"] == "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED"
    assert prepared["source_database_effect"] == "READ_ONLY" and prepared["decision_effect"] == "NONE"
    assert prepared["raw_sha256"] == raw and prepared["selector_sha256"] == ledger
    assert prepared["plan_sha256"] == digest({k: v for k, v in prepared.items() if k != "plan_sha256"})
    assert sha(path) == raw and sha(selector) == ledger and sha(db) == database
    assert sorted(p.name for p in path.parent.iterdir()) == before
    assert not (paper.parent / custody.CUSTODY).exists()

    # No concurrent writer, even if host retirement checks were wrong.
    fd = os.open(path.parent / custody.LOCK, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            commit(db, prepared, close)
        assert path.exists()
    finally:
        os.close(fd)

    receipt = commit(db, prepared, close)
    archived = paper.parent / custody.CUSTODY / path.parent.name / path.name
    assert receipt["state"] == "INCOMPLETE_CUSTODY_VERIFIED"
    assert receipt["receipt_sha256"] == digest({k: v for k, v in receipt.items() if k != "receipt_sha256"})
    assert receipt["learning_complete"] is False and receipt["bridge_present"] is False
    assert not path.exists() and sha(archived) == raw and sha(selector) == ledger and sha(db) == database
    assert not Journal.bridge_exists(archived)
    assert custody.verify_incomplete_custody(db, plan=prepared, receipt=receipt) == receipt
    assert commit(db, prepared, close) == receipt
    assert observe(db, enabled=True, source_sha=SHA, source_tree=TREE, now=close)["state"] == "NO_ACTIVE_EPOCH"
    # Retained selector seal is part of original custody; mutation must be detected.
    with sqlite3.connect(selector) as c:
        c.execute("UPDATE seal SET sha='invalid' WHERE id=1")
    with pytest.raises(ValueError):
        custody.verify_incomplete_custody(db, plan=prepared, receipt=receipt)


def test_complete_or_live_or_foreign_epoch_never_quarantined(epoch):
    db, paper, path, selector, close = epoch(incomplete=False)
    with pytest.raises(ValueError, match="NOT_CLOSED"):
        plan(db, OPEN)
    with pytest.raises(ValueError, match="LANE_DISABLED"):
        custody.plan_incomplete_custody(db, enabled=False, source_sha=SHA, source_tree=TREE, now=close)
    with pytest.raises(ValueError, match="BINDING_MISMATCH"):
        custody.plan_incomplete_custody(db, enabled=True, source_sha="c"*40, source_tree=TREE, now=close)
    with pytest.raises(ValueError, match="UNRESOLVED_MARKER_REQUIRED"):
        plan(db, close)
    with _journal(path, db) as journal:
        journal.mark_missed(4, close, "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
    with pytest.raises(ValueError, match="TERMINAL_INCOMPLETE_SEAL_REQUIRED"):
        plan(db, close)
    assert path.exists() and not (paper.parent / custody.CUSTODY).exists()


@pytest.mark.parametrize("incomplete", [False, True])
def test_continuity_false_is_not_sufficient_even_with_failed_attempt(epoch, incomplete):
    db, paper, path, selector, close = epoch(incomplete=incomplete, continuity=False)
    if not incomplete:
        with _journal(path, db) as journal:
            journal.mark_missed(4, close, "DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED")
    with pytest.raises(ValueError, match="TERMINAL_INCOMPLETE_SEAL_REQUIRED"):
        plan(db, close)
    assert path.exists()


def test_closed_before_replay_floor_cannot_plan_or_commit(epoch):
    db, paper, path, selector, close = epoch()
    prepared = plan(db, close)
    start, _ = postclose_window(OPEN.date())
    early = start - timedelta(seconds=82)
    with pytest.raises(ValueError, match="POSTCLOSE_REPLAY_FLOOR_REQUIRED"):
        plan(db, early)
    with pytest.raises(ValueError, match="POSTCLOSE_REPLAY_FLOOR_REQUIRED"):
        commit(db, prepared, early)
    assert path.exists() and not (paper.parent / custody.CUSTODY).exists()


def test_exact_plan_changes_and_unknown_file_fail_closed(epoch):
    db, paper, path, selector, close = epoch()
    prepared = plan(db, close)
    altered = {**prepared, "captured": 0}
    with pytest.raises(ValueError, match="PLAN_INVALID"):
        commit(db, altered, close)
    (path.parent / "unknown").symlink_to(path)
    with pytest.raises(ValueError, match="UNKNOWN_EPOCH_FILE"):
        commit(db, prepared, close)
    (path.parent / "unknown").unlink()
    with sqlite3.connect(path) as c:
        c.execute("UPDATE capture_attempt SET reason='DEFERRED_CAPTURE_GUARD' WHERE id=1")
    with pytest.raises(ValueError, match="PLAN_CHANGED"):
        commit(db, prepared, close)
    assert path.exists() and not (paper.parent / custody.CUSTODY).exists()


@pytest.mark.parametrize("after_rename", [False, True])
def test_crash_safe_prepared_or_moved_retry(epoch, monkeypatch, after_rename):
    db, paper, path, selector, close = epoch()
    prepared = plan(db, close)
    if after_rename:
        original = custody._sync_dir
        def crash(directory):
            if directory == path.parent.parent:
                raise OSError("simulated crash after rename")
            return original(directory)
        monkeypatch.setattr(custody, "_sync_dir", crash)
    else:
        original = os.rename
        def crash(*args, **kw):
            raise OSError("simulated crash before rename")
        monkeypatch.setattr(os, "rename", crash)
    with pytest.raises(OSError, match="simulated crash"):
        commit(db, prepared, close)
    archived = paper.parent / custody.CUSTODY / path.parent.name / path.name
    assert path.exists() != archived.exists()
    assert sha(archived if after_rename else path) == prepared["raw_sha256"]
    if after_rename:
        monkeypatch.setattr(custody, "_sync_dir", original)
    else:
        monkeypatch.setattr(os, "rename", original)
        assert plan(db, close) == prepared
    receipt = commit(db, prepared, close)
    assert receipt["state"] == "INCOMPLETE_CUSTODY_VERIFIED"
    assert archived.exists() and not path.exists() and not Journal.bridge_exists(archived)

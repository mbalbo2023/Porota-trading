"""Strict production capture plus offline verification of historical evaluator behaviour."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import time

import pytest

from rc6_shadow_runtime import live_learning as learning, worker
from rc6_shadow_runtime.persistence import EvidenceFiles, read_committed_generation
from rc6_paper_selection_contract import root as paper_root, ledger_source_identity
from rc6_paper_selection_reader import read_paper_operational_selection
from rc6_paper_operational_selector import run_worker as paper_tick
from rc6_trader_dashboard.counterfactuals import exits
from rc6_trader_dashboard.datasets import shadow_rows
from rc6_trader_dashboard.experiments import render_experiments
from rc6_trader_dashboard.projection import Projection, Store
from tests.rc6_native_storage import native_storage
from tests.test_rc6_shadow_entry_signals import insert_book, insert_decision, native_book, native_decision
from tests.test_rc6_shadow_runtime_wiring import OPEN, PRE, make_store


class Once:
    finished = False

    def is_set(self):
        return self.finished

    def wait(self, seconds):
        self.finished = True


@pytest.fixture
def source(tmp_path, monkeypatch, request):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b"*40)
    # The detached historical CLOSE bridge and the real PAPER selector must
    # share one exact history configuration. A previous shard may leave the
    # checkout default market_history.db (or an ambient HIST_DB_PATH). This
    # synthetic fixture supplies no history; do not inherit another test\'s.
    history = tmp_path / "fixture-no-history.sqlite"
    assert not history.exists()
    monkeypatch.setenv("HIST_DB_PATH", str(history))
    # The incremental incumbent path remains tested separately from the new
    # deferred scheduler (test_rc6_deferred_activation/local_archive).
    monkeypatch.setenv("POROTA_SHADOW_DEFERRED_LEARNING", "false")
    monkeypatch.setattr(worker.os, "nice", lambda n: 0)
    if request.node.name == "test_production_open_captures_without_online_learning":
        from tests import test_rc6_shadow_runtime_wiring as wiring
        monkeypatch.setattr(wiring,"PRE",datetime(2026,12,23,13,20,tzinfo=timezone.utc))
    store, _ = make_store(tmp_path, count=2)
    # Use the actual dataset-scoped root. Monkeypatching the shared resolver
    # while a lazy import captures it can leak this fixture into later tests.
    root = paper_root(store.path).parent / "dynamic-shadow"
    monkeypatch.setenv("POROTA_SHADOW_RUNTIME_ROOT", str(root))
    return store, root


def tick(store, at, *, legacy_offline=False):
    paper_tick(store.path, Once(), clock_fn=at.isoformat)
    if legacy_offline and worker.session_context(at)["phase"] == "OPEN":
        # Exercise the historical evaluator only in an explicit detached
        # harness. The real production worker below must never take this path.
        root = paper_root(store.path).parent / "dynamic-shadow"
        offline = SimpleNamespace(database=store.path, root=root,
                                  files=EvidenceFiles(root, protected=(store.path,)),
                                  downstream_paper=False, market_provider="IOL_REST")
        selection = read_paper_operational_selection(paper_root(store.path), as_of=at,
                                    expected_source_identity=ledger_source_identity(store.path))
        learning.advance_from_paper(offline, selection, clock=at.isoformat, stop=Once())
    elif legacy_offline:
        # Explicit detached historical evaluator: exercising its retrospective
        # cut is not a production daily SHADOW admission.
        if worker.session_context(at)["phase"] == "CLOSED":
            if worker.postclose_session(at) is not None:
                # Direct retrospective unit cut: preserve the exact PAPER
                # owner binding in resume_at_close, without invoking the
                # production daily admission loop on this historical clock.
                root = paper_root(store.path).parent / "dynamic-shadow"
                detached = worker.ShadowRuntime(store.path, evidence_root=root,
                                                downstream_paper=True, spool_audit=True)
                detached.tick(at)
            else:
                worker.run_worker(store.path, Once(), clock_fn=at.isoformat, downstream_paper=False)
    else:
        worker.run_worker(store.path, Once(), clock_fn=at.isoformat, downstream_paper=True)
    # Real dashboard read transaction is required to attest the dataset.
    with Store(store.path, now=at) as read_store:
        # Offline historical cuts do not claim runtime DAILY/PARKED status.
        # Keep the production projection and calendar guards untouched.
        projection = Projection(read_store,
                                generation_reader=read_committed_generation if legacy_offline else None)
        _ = projection.paper_selection, projection.live_learning
    read_store.connection = None
    return projection


def test_legacy_offline_incremental_experiments_restart_and_close(source, monkeypatch, tmp_path):
    monkeypatch.setattr("rc6_shadow_runtime.persistence._native_json_bound", native_storage(tmp_path))
    store, root = source
    cold = tick(store, PRE - timedelta(minutes=51), legacy_offline=True)
    assert cold.shadow["report"]["phase"] == "CLOSED"
    stamp = (root / "CURRENT.json").read_bytes()
    tick(store, PRE, legacy_offline=True)
    first = tick(store, OPEN, legacy_offline=True)
    assert first.paper_selection["state"] == "PAPER_OPERATIONAL_SELECTION"
    assert first.live_learning["report"]["entry_signal_lab"]["registered"] == 0
    insert_decision(store, native_decision(OPEN + timedelta(seconds=5)))
    sample = tick(store, OPEN + timedelta(seconds=30), legacy_offline=True)
    assert sample.live_learning["report"]["entry_signal_lab"]["registered"] == 1
    assert shadow_rows(sample, "experiments").as_of == sample.now.isoformat()
    assert "data-experiment-retained='1'" in render_experiments(sample)
    assert exits(sample).as_of == sample.now.isoformat()
    assert (root / "CURRENT.json").read_bytes() == stamp
    insert_book(store, native_book(OPEN + timedelta(seconds=310)))
    measured = tick(store, OPEN + timedelta(seconds=320), legacy_offline=True)
    assert measured.live_learning["report"]["entry_signal_lab"]["registered"] == 1
    assert shadow_rows(measured, "signals").total > 0
    closed = tick(store, OPEN + timedelta(hours=8), legacy_offline=True)
    assert closed.live_learning == {}
    state = EvidenceFiles(root).read("checkpoint.json.gz")["entry_signals"]
    assert state["registered"] == 1 and state["retired"] == 1
    assert state["archive"][0]["labels"][0]["status"] == "MEDIDO"


def test_legacy_offline_close_bridge_requires_exact_paper_owner_binding(source):
    import copy
    store, root = source
    tick(store, PRE, legacy_offline=True)
    tick(store, OPEN, legacy_offline=True)
    at = OPEN + timedelta(hours=8)
    paper = paper_root(store.path)
    before = (paper / "operational-selection.json.gz").read_bytes()
    with EvidenceFiles(root) as files:
        original = files.read(learning.STATE)
        report = files.read(learning.REPORT)
        expected = original["runtime_configuration"]
        base = {"source_identity":original["source_identity"],
                "runtime_configuration":"unrelated-downstream-config", "session":"2026-10-06",
                "as_of":at.isoformat()}
        assert learning.resume_at_close(files,{},base,expected_paper_configuration=expected)==original
        assert not learning.resume_at_close(files,{},base,expected_paper_configuration="wrong-paper-config")
        assert not learning.resume_at_close(files,{},dict(base,source_identity="wrong-source"),
                                            expected_paper_configuration=expected)
        assert not learning.resume_at_close(files,{},dict(base,session="2026-10-05"),
                                            expected_paper_configuration=expected)
        tomorrow=dict(base,session="2026-10-07",as_of=(at+timedelta(days=1)).isoformat())
        assert not learning.resume_at_close(files,{},tomorrow,expected_paper_configuration=expected)
        for key,value in (("source_sha","f"*40),("source_tree","f"*40),
                          ("selector_digest_at_capture","f"*64),("selector_owner","SHADOW"),
                          ("selector_as_of",(OPEN-timedelta(seconds=1)).isoformat())):
            changed=copy.deepcopy(original)
            changed["paper_capture"][key]=value
            files.write(learning.STATE,changed)
            assert not learning.resume_at_close(files,{},base,expected_paper_configuration=expected)
        files.write(learning.STATE,original)
        files.write(learning.REPORT,{**report,"entry_authority":True})
        assert not learning.resume_at_close(files,{},base,expected_paper_configuration=expected)
        files.write(learning.REPORT,report)
        assert learning.resume_at_close(files,{},base,expected_paper_configuration=expected)==original
    assert (paper / "operational-selection.json.gz").read_bytes()==before


def test_legacy_offline_learning_error_does_not_revoke_fresh_selector(source):
    store, root = source
    tick(store, PRE, legacy_offline=True)
    tick(store, OPEN, legacy_offline=True)
    cp = (root / learning.STATE).read_bytes()
    insert_decision(store, native_decision(OPEN + timedelta(seconds=2)), corrupt=True)
    at = OPEN + timedelta(minutes=3)
    cut = tick(store, at, legacy_offline=True)
    assert cut.paper_selection["state"] == "PAPER_OPERATIONAL_SELECTION"
    assert cut.live_learning == {}
    assert (root / learning.STATE).read_bytes() == cp
    assert EvidenceFiles(root).read(learning.REPORT)["as_of"] == OPEN.isoformat()


def test_only_verified_historical_learning_receipt_is_visible(source):
    store, root = source
    tick(store, PRE, legacy_offline=True)
    tick(store, OPEN, legacy_offline=True)
    select = read_paper_operational_selection(paper_root(store.path), as_of=OPEN,
                    expected_source_identity=ledger_source_identity(store.path))
    assert learning.read(root, now=OPEN, selection=select)["state"] == "LIVE_LEARNING"
    assert not learning.read(root, now=OPEN + timedelta(seconds=121), selection=select)
    assert not learning.read(root, now=OPEN - timedelta(seconds=1), selection=select)
    assert not learning.read(root, now=OPEN, selection={"state": "UNAVAILABLE"})
    for key, value in [("source_sha", "f"*40), ("source_tree", "f"*40), ("source_identity", "other"),
                       ("runtime_configuration", "other"), ("session", "2026-10-04"), ("entry_authority", True),
                       ("real_routes", "CALLED"), ("real_orders_sent", False), ("provider_requests", 1)]:
        with EvidenceFiles(root) as files:
            original = files.read(learning.REPORT)
            files.write(learning.REPORT, {**original, key: value})
            assert not learning.read(root, now=OPEN, selection=select)
            files.write(learning.REPORT, original)


def test_slow_selector_consumes_sleep_without_learning_work(monkeypatch):
    status = {"phase": "OPEN", "status": "SHADOW_OBSERVING", "source_identity": "fixture",
              "session": "2026-10-05", "runtime_configuration": "fixture"}
    from contextlib import nullcontext
    calls = []
    monkeypatch.setattr(learning, "_prior", lambda *args: calls.append("read"))
    learning.advance(SimpleNamespace(files=nullcontext()), status, clock=OPEN.isoformat,
                     started=time.monotonic() - learning.POLL_SECONDS, stop=Once())
    assert not calls


def test_legacy_offline_bounded_backlog_visible_and_resumed_without_duplicate_inputs(source):
    store, root = source
    tick(store, PRE, legacy_offline=True)
    tick(store, OPEN, legacy_offline=True)
    for i in range(201):
        insert_decision(store, native_decision(OPEN + timedelta(seconds=5), key=f"d{i}"))
    first = tick(store, OPEN + timedelta(seconds=30), legacy_offline=True)
    assert "Muestra parcial" in render_experiments(first)
    assert first.live_learning["report"]["entry_signal_lab"]["registered"] == 200
    next_cut = tick(store, OPEN + timedelta(seconds=60), legacy_offline=True)
    assert "Muestra parcial" not in render_experiments(next_cut)
    assert next_cut.live_learning["report"]["entry_signal_lab"]["registered"] == 201
    assert (root / learning.REPORT).stat().st_size <= learning.REPORT_LIMIT



def test_production_open_captures_without_online_learning(source, monkeypatch, tmp_path):
    from rc6_shadow_runtime import entry_signals, lab
    from scripts.rc6_source_cycle_dispatch import postclose_window
    import sqlite3
    monkeypatch.setattr("rc6_shadow_runtime.persistence._native_json_bound", native_storage(tmp_path))
    for key, value in {"EXECUTION_MODE": "SIMULATION", "REAL_ORDER_CAPABILITY": "BLOCKED",
                       "ALLOW_REAL_ORDERS": "false"}.items():
        monkeypatch.setenv(key, value)
    store, root = source
    open_at = datetime(2026,12,23,13,30,tzinfo=timezone.utc)
    pre_at = open_at-timedelta(minutes=10)
    tick(store, pre_at)
    with monkeypatch.context() as local:
        # The PAPER selector holds its independent imported owner. The
        # downstream OPEN follower must use only the causal capture adapter.
        local.setattr(worker, "ShadowRuntime",
                      lambda *a, **kw: pytest.fail("analytics instantiated during OPEN"))
        local.setattr(entry_signals, "evaluate_runtime_entry_signals",
                      lambda *a, **kw: pytest.fail("production OPEN evaluator invoked"))
        local.setattr(lab, "evaluate_runtime_lab",
                      lambda *a, **kw: pytest.fail("production OPEN evaluator invoked"))
        first = tick(store, open_at)
        assert first.paper_selection["state"] == "PAPER_OPERATIONAL_SELECTION"
        assert first.live_learning == {}
        assert not (root / learning.STATE).exists() and not (root / learning.REPORT).exists()
        initial = EvidenceFiles(root).read(learning.DEFERRED_STATUS_FILE)
        assert initial["captured"] == 1 and initial["processed"] == 0
        insert_decision(store, native_decision(open_at + timedelta(seconds=5)))
        sample = tick(store, open_at + timedelta(seconds=30))
        assert sample.paper_selection["state"] == "PAPER_OPERATIONAL_SELECTION"
        assert sample.live_learning == {}
        insert_book(store, native_book(open_at + timedelta(seconds=310)))
        measured = tick(store, open_at + timedelta(seconds=320))
        assert measured.live_learning == {}
        receipt = EvidenceFiles(root).read(learning.DEFERRED_STATUS_FILE)
        assert receipt["captured"] == 3 and receipt["processed"] == 0
        assert receipt["backlog"] == 3 and receipt["entry_authority"] is False
        assert receipt["real_orders_sent"] == receipt["provider_requests"] == 0
        assert receipt["source_identity"] == ledger_source_identity(store.path)
        assert receipt["source_sha"] == "a" * 40 and receipt["source_tree"] == "b" * 40
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE observer_state SET session_state='CLOSED'")
    # The CLOSED worker drains the exact captured prefix; no retroactive OPEN
    # report and no online calculation were needed to produce the result.
    close = postclose_window(open_at.date())[0]
    closed = tick(store, close)
    assert closed.live_learning == {}
    state = EvidenceFiles(root).read("checkpoint.json.gz")["entry_signals"]
    assert state["registered"] == 1 and state["retired"] == 1
    assert state["archive"][0]["labels"][0]["status"] == "MEDIDO"
    # The real postclose lazily imports the replay module. A patched global
    # artifact_root captured at import time would subsequently route every
    # dataset to this fixture's replay database, despite monkeypatch teardown.
    from cg_paper_workspace import artifact_root
    from rc6_shadow_runtime.spot_exit_replay import _path
    independent = tmp_path / "independent.sqlite"
    assert _path(store.path) == artifact_root(store.path) / "shadow-spot-exit" / "replay.sqlite"
    assert _path(independent) == artifact_root(independent) / "shadow-spot-exit" / "replay.sqlite"
    assert _path(store.path) != _path(independent)
    assert not _path(independent).exists()

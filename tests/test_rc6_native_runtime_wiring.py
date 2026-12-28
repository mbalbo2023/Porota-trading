"""Real PAPER runtime ownership and evidence boundaries after evaluator retirement."""
from datetime import timedelta
from pathlib import Path
import sqlite3

import pytest

from rc6_paper_evidence_files import EvidenceFiles
from rc6_observation_clock import session_context
from rc6_dynamic_universe.runtime import read_runtime
from tests.fixtures.rc6_paper_market_fixtures import OPEN, PRE, make_store


def test_catalog_read_uses_one_bounded_query_with_same_ready_view(tmp_path, monkeypatch):
    import rc6_dynamic_universe.runtime as runtime
    store, assets = make_store(tmp_path, count=2)
    with store.connect() as c:
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("LOWER", "ACCIONES", "BYMA", "ARS", "A-24HS",
             "FIXTURE", "fixture", PRE.isoformat(), "test",
             "AVAILABLE", "ready_paper_spot", "{}"))
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("BLOCKED", "ACCIONES", "BYMA", "ARS", "A-24HS",
             "FIXTURE", "fixture", PRE.isoformat(), "test",
             "PAUSED", "READY_PAPER_SPOT", "{}"))
    sql = []
    original = sqlite3.connect
    def traced(*args, **kwargs):
        connection = original(*args, **kwargs)
        connection.set_trace_callback(sql.append)
        return connection
    monkeypatch.setattr(runtime.sqlite3, "connect", traced)
    inputs = runtime.read_runtime(store.path, as_of=PRE, row_limit=10,
                                  query_budget_seconds=2)
    assert sum("FROM financial_instrument_catalog" in statement for statement in sql) == 1
    assert [row["ticker"] for row in inputs["catalog"]] == ["LOWER", "S0", "S1"]
    assert [row["ticker"] for row in inputs["full_catalog"]] == ["BLOCKED", "LOWER", "S0", "S1"]
    assert inputs["safety"] == {"mode": "PRODUCTION_PAPER",
                                "real_orders_sent": 0, "real_routes": "NOT_CALLED"}


def test_exclusive_evidence_lock_alias_and_quota_never_overwrite_input(tmp_path):
    source = tmp_path / "source.json"
    source.write_text('{"private":"input"}')
    with EvidenceFiles(tmp_path / "out", protected=[source]) as files:
        files.write("freeze.json.gz", {"rank": 1}, immutable=True)
        with pytest.raises(BlockingIOError):
            with EvidenceFiles(tmp_path / "out"):
                pass
        with pytest.raises(ValueError, match="IMMUTABLE"):
            files.write("freeze.json.gz", {"rank": 2}, immutable=True)
    with EvidenceFiles(tmp_path / "small", maximum_bytes=10) as files:
        with pytest.raises(ValueError, match="CAPACITY"):
            files.write("report.json", {"rank": 1})
    assert source.read_text() == '{"private":"input"}'
    with pytest.raises(ValueError, match="SEPARATE"):
        EvidenceFiles(tmp_path, protected=[source])
    target = tmp_path / "out" / "aliased.json"
    target.symlink_to(source)
    with EvidenceFiles(tmp_path / "out") as files:
        with pytest.raises(ValueError, match="ALIAS"):
            files.write("aliased.json", {})


def test_audited_session_uses_next_operational_day_and_previous_close():
    saturday = session_context("2026-10-03T22:00:00+00:00")
    assert saturday["opening"] == OPEN and saturday["cutoff"].isoformat() == "2026-10-02T20:00:00+00:00"
    with pytest.raises(ValueError, match="CALENDAR"):
        session_context("2027-01-01T12:00:00+00:00")


def test_atomic_replacement_quota_bounds_peak_and_preserves_prior_audit_file(tmp_path):
    root = tmp_path / "paper-evidence"
    with EvidenceFiles(root) as files:
        files.write("latest.json", {"evidence": "a" * 120})
    target = root / "latest.json"
    original = target.read_bytes()
    with EvidenceFiles(root, maximum_bytes=2 * len(original) - 1) as files:
        with pytest.raises(ValueError, match="CAPACITY"):
            files.write("latest.json", {"evidence": "b" * 120})
    assert target.read_bytes() == original
    assert not list(root.glob("*.tmp"))


def test_readonly_worker_does_not_wait_for_trading_write_lock(tmp_path):
    store, _ = make_store(tmp_path)
    blocker = sqlite3.connect(store.path)
    blocker.execute("BEGIN IMMEDIATE")
    try:
        inputs = read_runtime(store.path, as_of=PRE, market_provider="IOL_REST", live_selection=True)
        assert inputs["source_database_effect"] == "READ_ONLY"
        assert inputs["safety"]["real_orders_sent"] == 0
    finally:
        blocker.rollback()
        blocker.close()


def test_canonical_child_entry_never_constructs_trading_store(tmp_path, monkeypatch):
    import bv_paper_runtime as runtime
    import rc6_paper_operational_selector as selector

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store, _ = make_store(tmp_path)
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    monkeypatch.setattr(runtime, "runtime_store", lambda *a, **kw: pytest.fail("Trading init forbidden"))
    calls = []
    monkeypatch.setattr(selector, "run_worker", lambda path, stop, **kw: calls.append(Path(path)))
    assert runtime.main(["--paper-operational-selector"]) == 0
    assert calls == [Path(store.path)]
    for retired in ("--dynamic-shadow-worker", "--performance-worker"):
        with pytest.raises(ValueError, match="Argumentos desconocidos"):
            runtime.main([retired])
    assert len(calls) == 1


def test_canonical_supervisor_installs_only_factual_children(tmp_path, monkeypatch):
    import bv_paper_runtime as runtime
    from scripts import porota_rootless_host as host
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store, _ = make_store(tmp_path)
    monkeypatch.setattr(runtime, "runtime_store", lambda: store)
    monkeypatch.setenv("POROTA_RUNTIME_SCHEMA_READY", "")
    monkeypatch.setenv(runtime.DB_ENV, store.path)
    children = []
    monkeypatch.setattr(runtime, "run_clock", lambda s, c, stop: children.append(c))
    assert runtime.main([]) == 0
    assert set(children[0].commands) == set(host.controller_roles("IOL_REST", paper_only=True))
    assert children[0].commands["paper_operational_selector"][-1] == "--paper-operational-selector"
    assert all("--dynamic-shadow-worker" not in cmd and "--performance-worker" not in cmd
               for cmd in children[0].commands.values())


def test_worker_real_runtime_calls_framework_freezes_and_restarts_without_source_writes(tmp_path, monkeypatch):
    from rc6_paper_selector_core import PaperSelectionCore
    from rc6_paper_selection_contract import root
    from rc6_paper_preopen_revision import read_existing

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, assets = make_store(tmp_path)
    paper = root(store.path)
    with sqlite3.connect(store.path) as db:
        before = tuple(db.iterdump())
    worker = PaperSelectionCore(store.path, evidence_root=paper, source_roots=[])
    report = worker.tick(PRE)
    assert set(report["engines"]) == {"SCALPING", "EQUITY_SPOT"}
    assert report["catalog_ready_count"] == len(assets)
    assert report["source_database_effect"] == "READ_ONLY"
    assert report["provider_requests"] == 0
    name, frozen = read_existing(EvidenceFiles(paper), source_id=report["source_identity"],
                                context=session_context(PRE), at=PRE, iol=True)
    assert frozen is not None and name
    restarted = PaperSelectionCore(store.path, evidence_root=paper, source_roots=[])
    again = restarted.tick(PRE + timedelta(seconds=30))
    assert again["source_database_effect"] == "READ_ONLY"
    n2, f2 = read_existing(EvidenceFiles(paper), source_id=report["source_identity"],
                           context=session_context(PRE), at=PRE + timedelta(seconds=30), iol=True)
    assert (n2, f2) == (name, frozen)
    with sqlite3.connect(store.path) as db:
        assert tuple(db.iterdump()) == before
    assert not list(paper.glob("*.tmp"))

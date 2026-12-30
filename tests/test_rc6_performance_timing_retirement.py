"""No per-cycle performance timing; retain PAPER's same-cut SQLite authority."""
from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from rc6_performance.snapshot_writer import (
    ProjectionWriter, SnapshotUnavailable, risk_tables_have_triggers,
)

ROOT = Path(__file__).resolve().parents[1]


def test_retired_timing_emitters_and_calls_are_physically_absent():
    for relative in ("rc6_performance/controller_timing.py",
                     "rc6_performance/writer_timing.py"):
        assert not (ROOT / relative).exists(), relative
    for relative in ("bv_paper_runtime.py", "bm_exit_supervisor.py",
                     "be_paper_engine.py", "bw_daily_risk.py",
                     "dh_paper_dynamic_risk_gate_hf6.py",
                     "rc6_performance/snapshot_writer.py"):
        source = (ROOT / relative).read_text()
        for token in ("ControllerTiming", "WriterTiming", "emit_controller_timing",
                      "last_cycle_timing", "PAPER_CONTROLLER_STAGE_TIMING_V1",
                      "PAPER_SQLITE_WRITER_SCOPE_SLOW_V1", "timing.before_begin",
                      "timing.acquired", "timing.stage("):
            assert token not in source, (relative, token)


def setup_wal(c):
    assert c.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    c.executescript("""
        CREATE TABLE paper_position_marks(marked_at INTEGER);
        INSERT INTO paper_position_marks VALUES(1);
        CREATE TABLE paper_daily_risk(evaluated_at INTEGER);
    """)
    c.execute("PRAGMA busy_timeout=123")


def test_projection_upgrades_same_read_cut_without_counting_writes(tmp_path):
    path = tmp_path / "paper.sqlite"
    with closing(sqlite3.connect(path)) as c:
        setup_wal(c)
        writer = ProjectionWriter(c, "EQUITY_MARK")
        assert c.in_transaction
        assert c.execute("PRAGMA query_only").fetchone()[0] == 1
        assert c.execute("SELECT marked_at FROM paper_position_marks").fetchone() == (1,)
        previous = c.total_changes
        writer.acquire()
        assert writer.upgraded
        assert c.total_changes == previous
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 123
        assert c.execute("PRAGMA query_only").fetchone()[0] == 0
        c.execute("UPDATE paper_position_marks SET marked_at=2")
        c.commit()
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT marked_at FROM paper_position_marks").fetchone() == (2,)


def test_projection_contention_fails_before_mutation_and_restores_timeout(tmp_path):
    path = tmp_path / "paper.sqlite"
    with closing(sqlite3.connect(path)) as c, closing(sqlite3.connect(path)) as other:
        setup_wal(c)
        writer = ProjectionWriter(c, "EQUITY_MARK")
        assert c.execute("SELECT marked_at FROM paper_position_marks").fetchone() == (1,)
        previous = c.total_changes
        other.execute("UPDATE paper_position_marks SET marked_at=3")
        other.commit()
        with pytest.raises(SnapshotUnavailable, match="PAPER_PROJECTION_SNAPSHOT_BUSY"):
            writer.acquire()
        assert not writer.upgraded
        assert c.total_changes == previous
        assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 123
        c.rollback()
        assert c.execute("SELECT marked_at FROM paper_position_marks").fetchone() == (3,)


def test_projection_rejects_changed_cut_and_preserves_trigger_guard(tmp_path):
    path = tmp_path / "paper.sqlite"
    with closing(sqlite3.connect(path)) as c:
        setup_wal(c)
        assert not risk_tables_have_triggers(c)
        c.execute("""CREATE TEMP TRIGGER test_trigger AFTER UPDATE ON paper_daily_risk
                     BEGIN SELECT 1; END""")
        assert risk_tables_have_triggers(c)
        writer = ProjectionWriter(c, "DAILY_RISK")
        c.execute("PRAGMA query_only=OFF")
        with pytest.raises(ValueError, match="PAPER_PROJECTION_READ_CUT_CHANGED"):
            writer.acquire()
        assert not writer.upgraded
        c.rollback()


def test_projection_requires_wal_and_keeps_transaction_boundary(tmp_path):
    path = tmp_path / "paper.sqlite"
    with closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE paper_position_marks(marked_at INTEGER)")
        with pytest.raises(SnapshotUnavailable, match="PAPER_PROJECTION_WAL_REQUIRED"):
            ProjectionWriter(c, "EQUITY_MARK")
        assert not c.in_transaction
        c.execute("BEGIN")
        with pytest.raises(ValueError, match="PAPER_PROJECTION_TRANSACTION_ALREADY_OPEN"):
            ProjectionWriter(c, "EQUITY_MARK")
        assert c.in_transaction
        c.rollback()


def test_selector_has_no_optional_timing_producer():
    runtime = (ROOT / "rc6_paper_operational_selector.py").read_text()
    core = (ROOT / "rc6_paper_selector_core.py").read_text()
    for token in ("publish_timing", "operational-selector-timing.json",
                  "time.process_time", "process_started_at", "PROFILE_TIMING_SCHEMA"):
        assert token not in runtime, token
    for token in ("last_live_selector_profile", "last_sqlite_diagnostics",
                  "time.process_time", "diagnostics=self.last_sqlite_diagnostics",
                  "measured_live(", "VmRSS:"):
        assert token not in core, token
    # Safety deadlines, allocation reclaim, and authoritative publication
    # are not performance measurements.
    assert "query_budget_seconds=2.0" in core
    assert "started=tick_started" in core
    assert "gc.collect()" in core and "malloc_trim" in core


def test_selector_operational_cuts_publish_without_sql_profiling(tmp_path, monkeypatch):
    from datetime import timedelta
    from rc6_dynamic_universe.common import digest
    from rc6_paper_evidence_files import EvidenceFiles
    from rc6_paper_selection_contract import FILE, READY, root
    import rc6_paper_selector_core as core
    from tests.rc6_paper_selector_fixtures import make_store, OPEN, PRE

    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b" * 40)
    store, _ = make_store(tmp_path, count=2)
    paper = root(store.path)
    original = core.read_runtime
    seen = []

    def read_without_profile(*args, **kwargs):
        assert kwargs.get("diagnostics") is None
        assert kwargs["query_budget_seconds"] == 2.0
        seen.append(kwargs["as_of"])
        return original(*args, **kwargs)

    monkeypatch.setattr(core, "read_runtime", read_without_profile)
    producer = core.PaperSelectionCore(store.path, evidence_root=paper, source_roots=[])
    for clock in (PRE, OPEN + timedelta(seconds=1)):
        report = producer.tick(clock)
        assert report["status"] == READY and report["real_orders_sent"] == 0
        assert report["entry_authority"] is False
        assert EvidenceFiles(paper, payload_limit=4 * 1024**2).read(FILE)["sha256"] == digest(report)
    assert len(seen) == 2
    assert not hasattr(producer, "last_live_selector_profile")
    assert not (paper / "operational-selector-timing.json").exists()


def test_retired_timing_nodes_have_source_custody_not_test_exclusions():
    import ast
    import json

    registry = ROOT / "docs/audit/RC6_PERFORMANCE_TIMING_RETIREMENT_SOURCE_CUSTODY_20261229.json"
    custody = json.loads(registry.read_text())
    assert custody["schema"] == "RC6_PERFORMANCE_TIMING_RETIREMENT_SOURCE_CUSTODY_V1"
    assert custody["base_source_sha"] == "403a1dda0710ef0dda09158b44a934b1e632d255"
    assert custody["base_source_tree"] == "308656493f15b0f2d25ca0771f5f534ba9bf0fc4"
    expected = {
        "tests/test_rc6_writer_timing.py": {
            "test_begin_busy", "test_clock_error_cannot_change_commit", "test_commit",
            "test_filter_fast_and_unknown", "test_logging_error_cannot_change_commit",
            "test_rollback_error",
        },
        "tests/test_rc6_paper_selector_owner.py": {
            "test_paper_timing_independent_of_current_selector_and_clock",
            "test_timing_upgrade_only_for_bound_complete_profile",
        },
    }
    nodeids = []
    assert len(custody["retired_tests"]) == 2
    for row in custody["retired_tests"]:
        path = row["path"]
        retired = {node.rsplit("::", 1)[-1] for node in row["nodeids"]}
        assert retired == expected[path]
        assert all(node.startswith(path + "::") for node in row["nodeids"])
        assert len(row["git_blob_sha1"]) == 40 and len(row["sha256"]) == 64
        nodeids.extend(row["nodeids"])
        actual = ROOT / path
        if actual.exists():
            names = {n.name for n in ast.walk(ast.parse(actual.read_text()))
                     if isinstance(n, ast.FunctionDef)}
            assert not retired & names
    assert len(nodeids) == len(set(nodeids)) == custody["retired_test_nodeid_count"] == 8
    assert not (ROOT / "tests/test_rc6_writer_timing.py").exists()
    exclusions = json.loads((ROOT / "ops/policy/retired-release-tests.json").read_text())
    assert not set(nodeids) & {row["nodeid"] for row in exclusions}


def test_retired_performance_imports_are_absent_from_product_and_test_sources():
    import ast

    # Run this focused guard before the full product collection. A lingering
    # test import can abort collection before *any* financial regression runs.
    retired = {"rc6_performance.capture", "rc6_performance.report",
               "rc6_performance.segments", "rc6_performance.controller_timing",
               "rc6_performance.writer_timing", "rc6_paper_selector_timing",
               "scripts.rc6_performance_report", "tests.performance_archive_fixture",
               "performance_archive_fixture"}
    source_roots = (ROOT / "tests", ROOT / "scripts", ROOT / "rc6_performance",
                    ROOT / "rc6_trader_dashboard", ROOT / "rc6_dynamic_universe")
    paths = set(ROOT.glob("*.py"))
    for base in source_roots:
        paths.update(base.rglob("*.py"))
    failures = []
    for path in sorted(paths):
        rel = path.relative_to(ROOT)
        if any(part.startswith(".") or part == "__pycache__" for part in rel.parts):
            continue
        for node in ast.walk(ast.parse(path.read_bytes(), filename=str(rel))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                parent = node.module or ""
                if node.level == 1 and rel.parts[0] in {"rc6_performance", "tests", "scripts"}:
                    parent = rel.parts[0] + ("." + parent if parent else "")
                elif node.level:
                    continue
                names = [parent] + [parent + "." + alias.name for alias in node.names]
            for name in names:
                if any(name == item or name.startswith(item + ".") for item in retired):
                    failures.append((str(rel), node.lineno, name))
    assert not failures, failures

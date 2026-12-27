"""Historical report compatibility without a live evidence writer."""
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from rc6_performance.common import canonical, digest
from rc6_performance.report import evidence_report
from tests.performance_archive_fixture import AT, insert_event, make_archive


def test_evidence_pipeline_has_immutable_rejections_without_inventing_clocks(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    quote = dict(symbol="GGAL", asset_class="ACCIONES", market="BYMA", currency="ARS",
                 settlement="A-24HS", observed_at=AT, book_at=AT)
    snapshots = [
        {"decision_key": "hold", "quote_used": quote, "captured_at": AT,
         "decision": {"action": "HOLD", "reason": "HOLD", "final_result": "HOLD"}},
        {"decision_key": "buy", "quote_used": quote, "captured_at": AT,
         "decision": {"action": "BUY", "technical_gate": "APPROVE",
                      "reason": "risk_limit", "final_result": "BLOCKED"}},
    ]
    with closing(sqlite3.connect(target)) as db, db:
        for i, snapshot in enumerate(snapshots):
            raw = canonical(snapshot)
            insert_event(db, str(i), "decision_evidence_snapshots", i,
                         {"payload_json": raw, "payload_sha256": hashlib.sha256(raw.encode()).hexdigest()})
    original = target.read_bytes()
    result = evidence_report(target)
    assert result["funnel"]["decisions"] == 2
    assert result["funnel"]["stages"]["BUY_CANDIDATE"] == 1
    assert result["funnel"]["stages"]["REJECTED"] == 1
    assert result["funnel"]["evidence_gaps"]["decision_at"] == 2
    assert result["schema"] == "rc6.performance-archive-report.v2"
    assert result["mode"] == "ARCHIVE_READ_ONLY"
    assert result["decision_effect"] == "NONE"
    assert result["runtime_status_verified"] is False and result["entry_authority"] is False
    assert result["real_order_routes"] == []
    assert "shadow_gate" not in result and "generated_at" not in result
    assert target.read_bytes() == original


def test_financial_pipeline_reconciles_complete_trades_and_not_missing_entries(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    closed_at = "2026-11-02T16:26:00-03:00"
    shared = dict(paper_id="paper-1", symbol="GGAL", asset_class="ACCIONES",
                  settlement="A-24HS", currency="ARS", market="BYMA", position_quantity="1",
                  quantity="1", entry_price="100", entry_cost=".1", exit_cost=".1",
                  gross_pnl="5", net_pnl="4.8", position_status="CLOSED",
                  strategy_version="fixture", close_reason="TAKE_PROFIT_PAPER",
                  closed_at=closed_at)
    buy = dict(shared, id="entry", side="BUY_SIMULATED", price="100", costs=".1", filled_at=AT)
    sell = dict(shared, id="exit", side="SELL_SIMULATED", price="105", costs=".1", filled_at=closed_at)
    with closing(sqlite3.connect(target)) as db, db:
        for rowid, item in enumerate((buy, sell), 1):
            insert_event(db, item["id"], "paper_fills", rowid, item)
    report = evidence_report(target)
    assert report["economic_cohorts"] and not report["unverified_positions"]
    assert {row["currency"] for row in report["economic_cohorts"]} == {"ARS"}
    assert report["economic_edge_validated"] is False
    trimmed = evidence_report(target, event_limit=1)
    assert trimmed["selection"]["truncated"] is True
    assert trimmed["unverified_positions"] == [
        {"paper_id": "paper-1", "status":"NO_VERIFICADO", "reason":"BUY_FILL_NOT_CAPTURED"}]
    assert not trimmed["economic_cohorts"]


def test_evidence_hash_mismatch_blocks_report(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    with closing(sqlite3.connect(target)) as db, db:
        insert_event(db, "market", "market_snapshots", 1, {"_rowid": 1})
        db.execute("UPDATE events SET payload_sha256='bad'")
    with pytest.raises(ValueError, match="HASH"):
        evidence_report(target)


def test_recorded_scanner_provenance_stays_historical_and_cursor_gap_fails_closed(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    source_key = "historical-source"
    data = dict(rotation_pool=9, rotation_slots=2, estimated_cycle_seconds=5,
                required_samples=4, window_minutes=10, feasible=True,
                active_plan=dict(active_budget={"status":"FEASIBLE"}, full_catalog_budget={"status":"INFEASIBLE"}),
                paper_family_scan=dict(source_sha="a"*40, source_tree="b"*40))
    historical = {"mode": "SHADOW", "source_key": source_key, "capture_git_sha": "a"*40}
    with closing(sqlite3.connect(target)) as db, db:
        insert_event(db, digest([source_key,"universe_cycle_metrics",1]), "universe_cycle_metrics", 1,
                     {"_rowid": 1, "started_at": AT, "finished_at": AT, "detail": canonical(data)})
        db.execute("INSERT INTO cursors VALUES(?,?,?)", (source_key, "universe_cycle_metrics", 1))
        db.execute("INSERT INTO state VALUES(?,?)", ("last_capture", canonical(historical)))
    report = evidence_report(target)
    assert report["recorded_scanner"]["status"] == "FEASIBLE"
    assert report["recorded_scanner_source"]["source_sha"] == "a"*40
    assert report["recorded_scanner_source"]["source_tree"] == "b"*40
    assert report["historical_last_capture"] == historical
    assert report["evidence_scope"] == "HISTORICAL_ARCHIVE_ONLY"
    assert report["runtime_status_verified"] is False
    assert "scanner" not in report and "publication" not in report
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("UPDATE cursors SET last_rowid=2")
    report = evidence_report(target)
    assert report["recorded_scanner"] == {"status":"NO_VERIFICADO", "reason":"scanner_cursor_unrepresented"}


def test_archive_cli_creates_only_new_report_and_never_overwrites_archive(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    original = target.read_bytes()
    output = tmp_path / "report.json"
    cli = Path(__file__).resolve().parents[1] / "scripts/rc6_performance_report.py"
    args = [sys.executable, str(cli), "--evidence", str(target), "--out"]
    subprocess.run([*args,str(output)], check=True, capture_output=True)
    payload = output.read_bytes()
    assert json.loads(payload)["mode"] == "ARCHIVE_READ_ONLY"
    for path in (target, output):
        result = subprocess.run([*args,str(path)], capture_output=True)
        assert result.returncode != 0
        assert b"REPORT_OUTPUT_MUST_BE_NEW" in result.stderr
    assert target.read_bytes() == original and output.read_bytes() == payload


def test_immutable_snapshot_inner_digest_cannot_be_replaced_with_valid_outer_hash(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    with closing(sqlite3.connect(target)) as db, db:
        insert_event(db, "snapshot", "decision_evidence_snapshots", 1,
                     {"payload_json": canonical({"decision_key":"changed"}), "payload_sha256":"f"*64})
    with pytest.raises(ValueError, match="IMMUTABLE_DECISION_HASH_MISMATCH"):
        evidence_report(target)


def test_reader_rejects_native_or_arbitrary_tables_not_archive(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    with closing(sqlite3.connect(target)) as db, db:
        db.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY)")
    with pytest.raises(ValueError, match="PERFORMANCE_ARCHIVE_SCHEMA_REQUIRED"):
        evidence_report(target)


def test_archive_cli_does_not_create_reserved_sidecars(tmp_path):
    target = make_archive(tmp_path / "evidence.db")
    cli = Path(__file__).resolve().parents[1] / "scripts/rc6_performance_report.py"
    for suffix in ("-wal","-shm",".segments.json",".latest.json",".segment.000001.sqlite"):
        output = Path(str(target)+suffix)
        assert not output.exists()
        result = subprocess.run([sys.executable,str(cli),"--evidence",str(target),"--out",str(output)],
                                capture_output=True)
        assert result.returncode != 0
        assert b"REPORT_CANNOT_OVERWRITE_ARCHIVE_COORDINATES" in result.stderr
        assert not output.exists()

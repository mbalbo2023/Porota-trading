import hashlib
import json
import sys
from contextlib import closing
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from be_paper_engine import PaperStore, PaperBroker, D
from rc6_performance.capture import BoundedCapture, EvidenceStore, ExitTelemetry
from rc6_performance.common import canonical
from rc6_performance.report import REPORT_FILE_LIMIT_BYTES, evidence_report, worker_report_bytes
from rc6_performance.segments import SHADOW_DISK_RESERVE_BYTES
from test_rc6_performance_capture import quote


def test_evidence_pipeline_has_immutable_rejections_without_inventing_clocks(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    capture.read_batch()
    q = quote()
    source.record_decision("hold", q, "HOLD", D(".1"), "Score paper debajo del umbral", {})
    source.record_decision("buy", q, "BUY", D(".8"), "candidate", {})
    source.record_gates(q, "buy", "APPROVE", "NOT_USED", "BLOCKED", "BLOCKED", "risk_limit")
    capture.read_batch()
    result = evidence_report(target.path)
    assert result["funnel"]["decisions"] == 2
    assert result["funnel"]["stages"]["BUY_CANDIDATE"] == 1
    assert result["funnel"]["stages"]["REJECTED"] == 1
    assert result["funnel"]["evidence_gaps"]["decision_at"] == 2
    assert result["shadow_gate"]["status"] == "NO_VERIFICADO"
    assert result["real_order_routes"] == []


def test_worker_summary_fits_the_reader_and_keeps_a_detailed_archive(tmp_path, monkeypatch):
    from scripts.porota_rootless_host import read_performance_capture

    target = EvidenceStore(tmp_path/"evidence.db")
    at = "2026-12-03T16:00:00Z"
    reason = "Confirmación REST pendiente por falta de libro fresco y verificación del reloj del mercado. " * 2
    records = []
    for i in range(1000):
        snapshot = {"decision_key": f"sample-{i}", "quote_used": {
            "symbol": "GGAL", "asset_class": "ACCIONES", "market": "BYMA", "currency": "ARS", "settlement": "A-24HS",
            "observed_at": at, "book_at": at}, "decision_at": at, "signal_at": at, "captured_at": at,
            "decision": {"action": "HOLD", "reason_code": "BOOK_NOT_FRESH", "reason": reason, "final_result": "BLOCKED"},
            "runtime": {"strategy_version": "RC6-fixture", "strategy_id": "EQUITY_SPOT",
                        "git_sha": "a"*40, "configuration_fingerprint": "b"*64}}
        payload = canonical({"payload_json": canonical(snapshot)})
        records.append((f"fixture-{i}", "decision_evidence_snapshots", i, at,
                        hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload))
    with closing(target.connect()) as connection, connection:
        connection.executemany("INSERT INTO events VALUES(NULL,?,?,?,?,?,?)", records)
    detailed = evidence_report(target.path)
    assert len(detailed["funnel"]["lineage"]) == 1000
    assert len((canonical(detailed)+"\n").encode("utf-8")) > REPORT_FILE_LIMIT_BYTES
    monkeypatch.setenv("POROTA_BUILD_SHA", "a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b"*40)
    payload = worker_report_bytes(target.path, {"status": "CAPTURED", "rows": 10},
                                  segment_limit=target.maximum_bytes, disk_reserve=SHADOW_DISK_RESERVE_BYTES)
    assert len(payload) <= REPORT_FILE_LIMIT_BYTES
    report = json.loads(payload)
    assert report["funnel"]["decisions"] == 1000
    assert report["funnel"]["rejection_reasons"] == {"BOOK_NOT_FRESH": 1000}
    assert "lineage" not in report["funnel"]
    path = tmp_path / "latest.json"
    path.write_bytes(payload)
    observed = read_performance_capture(path)
    assert observed["source_sha"] == "a"*40 and observed["source_tree"] == "b"*40
    assert observed["report_bytes"] == len(payload) and observed["status"] == "CAPTURED"
    assert observed["segments"] == 1 and observed["active_bytes"] == observed["retained_bytes"]


def test_worker_byte_budget_fallback_discloses_the_failed_publication(tmp_path, monkeypatch):
    target = EvidenceStore(tmp_path/"evidence.db")
    report = evidence_report(target.path)
    report["funnel"]["rejection_reasons"] = {"fixture": "x"*REPORT_FILE_LIMIT_BYTES}
    monkeypatch.setattr("rc6_performance.report.evidence_report", lambda *_args, **_kwargs: report)
    payload = worker_report_bytes(target.path, {"status": "CAPTURED", "rows": 0},
                                  segment_limit=target.maximum_bytes, disk_reserve=SHADOW_DISK_RESERVE_BYTES)
    result = json.loads(payload)
    assert len(payload) <= REPORT_FILE_LIMIT_BYTES
    assert result["generated_at"] is None
    assert result["publication"]["status"] == "REPORT_BYTE_BUDGET_EXHAUSTED"
    assert result["publication"]["attempted_bytes"] > REPORT_FILE_LIMIT_BYTES


def test_financial_pipeline_reconciles_complete_trades_and_not_missing_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    source = PaperStore(str(tmp_path/"source.db"))
    broker = PaperBroker(source)
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    capture.read_batch()
    q = quote()
    assert broker._open(q, D(".8"), {})[0]
    p = source.open_positions()[0]
    capture.read_batch()
    assert broker._close(p, quote(price="110", minute=1), "TEST")
    capture.read_batch()
    report = evidence_report(target.path)
    assert report["economic_cohorts"] and not report["unverified_positions"]
    assert {r["currency"] for r in report["economic_cohorts"]} == {"ARS"}
    assert report["economic_edge_validated"] is False
    # A capture beginning after the entry cannot create its missing BUY fill.
    trimmed = evidence_report(target.path, event_limit=1)
    assert trimmed["selection"]["truncated"] is True


def test_evidence_hash_mismatch_blocks_report(tmp_path):
    source = PaperStore(str(tmp_path/"source.db"))
    target = EvidenceStore(tmp_path/"evidence.db")
    capture = BoundedCapture(source.path, target)
    capture.read_batch()
    source.add_quote(quote())
    capture.read_batch()
    with target.connect() as c: c.execute("UPDATE events SET payload_sha256='bad'")
    with pytest.raises(ValueError, match="HASH"): evidence_report(target.path)


def test_telemetry_lock_is_bounded_and_drop_is_explicit(tmp_path, caplog):
    telemetry = ExitTelemetry(tmp_path/"evidence.db")
    blocker = telemetry.store.connect()
    blocker.execute("BEGIN IMMEDIATE")
    try:
        telemetry.record("p", "CONDITION", "2026-09-09T14:00:00Z", "STOP_PAPER")
        assert "EXIT_TELEMETRY_DROPPED" in caplog.text
    finally:
        blocker.rollback()
        blocker.close()

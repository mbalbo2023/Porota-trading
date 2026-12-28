"""Factual decision receipt integration; the committed closure owns comparisons."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from cg_paper_workspace import mark_new_database
import rc6_decision_evidence_report as report
import rc6_decision_evidence_view as view
from rc6_counterfactual_learning import read_bounded


CAPTURE = datetime(2026, 12, 2, 14, tzinfo=timezone.utc)
CLOSED_AT = CAPTURE + timedelta(hours=2)
AS_OF = CAPTURE.replace(hour=21, minute=25)
VARIANT = {"asset_class": "ACCIONES", "market": "BYMA", "currency": "ARS", "settlement": "A-24HS"}


def _payload():
    return {
        "schema": "rc6.decision-inputs.v1", "decision_key": "d-1",
        "captured_at": CAPTURE.isoformat(),
        "decision": {"symbol": "GGAL", "final_result": "OPENED_SIMULATED", "reason": "ok", "paper_id": "PAPER-1"},
        "quote_used": {"symbol": "GGAL", "last": "100", "observed_at": CAPTURE.isoformat(), **VARIANT},
        "runtime": {"real_money_authorized": False},
        "inputs_used": {
            "candidate": {
                "action": "BUY", "score": "0.70", "score_threshold": "0.62",
                "spread_bps": "90", "max_spread_bps": "200",
                "confirmation_count": 8, "required_confirmations": 8,
            },
            "hard_safety": {
                "operational_scope": True, "quote_identity": True,
                "market_admission": True, "real_orders_blocked": True,
            },
        },
    }


def _db(path, payload, digest, monkeypatch, *, closed_at=CLOSED_AT.isoformat()):
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    with sqlite3.connect(path) as c:
        mark_new_database(c)
        c.execute("CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,schema_version TEXT,payload_sha256 TEXT,payload_json TEXT)")
        c.execute("CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key)")
        c.execute("CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT)")
        c.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)", ("d-1", CAPTURE.isoformat(), "v1", digest, json.dumps(payload)))
        c.execute("INSERT INTO paper_positions VALUES(?,?,?,?)", ("PAPER-1", "CLOSED", "12.5", closed_at))


def test_report_verifies_hash_and_writes_factual_projection(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    before = database.read_bytes()
    result = report.build(db_path=database, as_of=AS_OF)
    row = result["decisions"][0]
    assert all(row[k] == v for k, v in VARIANT.items())
    assert result["read_only"] is True and result["real_orders_authorized"] is False
    assert result["aggregate"]["profiles_mode"] == "POSTCLOSE_COUNTERFACTUAL_ONLY"
    assert row["state"] == "VERIFIED" and row["outcome"] == "CLOSED:12.5"
    assert row["factual_decision"] == "OPENED_SIMULATED" and "profiles" not in row
    target = report.write(result, root=tmp_path)
    assert json.loads(target.read_text(encoding="utf-8"))["decisions"][0] == row
    receipt = view.read(tmp_path)
    assert receipt["available"] and receipt["rows"][0]["decision_key"] == "d-1"
    assert receipt["rows"][0]["outcome"] == "CLOSED:12.5"
    assert database.read_bytes() == before


def test_bad_hash_is_insufficient_evidence(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, "bad", monkeypatch)
    result = report.build(db_path=database, as_of=AS_OF)
    row = result["decisions"][0]
    assert row["state"] == "INSUFFICIENT_EVIDENCE" and row["outcome"] == "NO_VERIFICADO"
    assert not (VARIANT.keys() & row.keys()) and "profiles" not in row
    assert row["factual_decision"] is None and row["sources"] == {}
    assert row["reason"] == "DECISION_HASH_MISMATCH"
    report.write(result, root=tmp_path)
    assert view.read(tmp_path)["counts"]["VERIFIED"] == 0


def test_hard_block_stays_factual_and_missing_result_is_insufficient(tmp_path, monkeypatch):
    payload = _payload()
    payload["decision"] = {"symbol": "GGAL", "final_result": "HOLD", "reason": "MARKET_ADMISSION"}
    payload["inputs_used"]["hard_safety"]["market_admission"] = False
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    row = report.build(as_of=AS_OF)["decisions"][0]
    assert row["state"] == "VERIFIED" and row["factual_decision"] == "HOLD"
    assert row["outcome"] == "PENDING" and "profiles" not in row
    payload["decision"].pop("final_result")
    with sqlite3.connect(database) as c:
        c.execute("UPDATE decision_evidence_snapshots SET payload_sha256=?,payload_json=?",
                  (report._canonical_hash(payload), json.dumps(payload)))
    row = report.build(as_of=AS_OF)["decisions"][0]
    assert row["state"] == "INSUFFICIENT_EVIDENCE" and row["outcome"] == "NO_VERIFICADO"
    assert "profiles" not in row


def test_factual_report_respects_source_sample_budget(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    with sqlite3.connect(database) as c:
        for index in range(2, report.MAX_ROWS + 2):
            other = dict(payload, decision_key=f"d-{index}")
            c.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",
                      (other["decision_key"], other["captured_at"], "v1", report._canonical_hash(other), json.dumps(other)))
    result = report.build(db_path=database, as_of=AS_OF, limit=report.MAX_ROWS + 100)
    assert len(result["decisions"]) == result["aggregate"]["source_sample_limit"] == report.MAX_ROWS
    assert result["counts"]["VERIFIED"] == report.MAX_ROWS
    assert all("profiles" not in row for row in result["decisions"])


def test_future_factual_receipt_does_not_claim_verified_at_earlier_cut(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    result = report.build(as_of=CAPTURE - timedelta(seconds=1))
    assert result["counts"]["VERIFIED"] == 0
    assert result["decisions"][0]["state"] == "INSUFFICIENT_EVIDENCE"
    assert result["decisions"][0]["outcome"] == "NO_VERIFICADO"
    assert result["decisions"][0]["factual_decision"] is None
    assert result["decisions"][0]["reason"] == "DECISION_CLOCK_AFTER_REPORT_CUT"


@pytest.mark.parametrize("closed_at,expected", [
    (CLOSED_AT.isoformat(), "CLOSED:12.5"),
    ((AS_OF + timedelta(seconds=1)).isoformat(), "PENDING"),
    ((CAPTURE - timedelta(seconds=1)).isoformat(), "NO_VERIFICADO"),
    ("2026-12-02T16:00:00", "NO_VERIFICADO"),
    (None, "NO_VERIFICADO"),
])
def test_factual_report_outcome_requires_causal_close_clock(tmp_path, monkeypatch, closed_at, expected):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch, closed_at=closed_at)
    row = report.build(db_path=database, as_of=AS_OF)["decisions"][0]
    assert row["state"] == "VERIFIED"
    assert row["outcome"] == expected


@pytest.mark.parametrize("invalid_pnl", [None, "NaN", "Infinity", "not measured"])
def test_closed_result_with_missing_or_nonfinite_pnl_is_unknown(tmp_path, monkeypatch, invalid_pnl):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    with sqlite3.connect(database) as c:
        c.execute("UPDATE paper_positions SET net_pnl=?", (invalid_pnl,))
    row = report.build(as_of=AS_OF)["decisions"][0]
    assert row["state"] == "VERIFIED" and row["outcome"] == "NO_VERIFICADO"


def test_factual_publication_never_becomes_counterfactual_generation(tmp_path, monkeypatch):
    from rc6_trader_dashboard.counterfactuals import profile_decisions
    from rc6_trader_dashboard.projection import Projection, Store
    from rc6_learning_storage import DB_NAME, reports

    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    root = reports(database, None)
    result = report.build(db_path=database, as_of=AS_OF)
    monkeypatch.setattr(report, "DEFAULT_ROOT", root)
    target = report.write(result)
    assert target == root / report.OUTPUT_NAME and view.read(root)["available"]
    # A current factual publication, even an oversized one, never acts as the
    # generation independently committed by the postclose producer.
    result["decisions"][0]["sources"] = {"data": "x" * (1024 * 1024)}
    assert report.write(result).stat().st_size > 1024 * 1024
    with Store(database, now=AS_OF) as store:
        page = profile_decisions(Projection(store))
    assert page.total is None and not page.rows
    projected = read_bounded(as_of=AS_OF)
    assert projected["state"] == "NO_VERIFICADO" and projected["total"] is None
    assert not (root / DB_NAME).exists()


@pytest.mark.parametrize("clock_kwargs", [{"source_at": AS_OF}, {"as_of": AS_OF},
                                         {"source_at": AS_OF, "as_of": AS_OF}])
def test_postclose_reports_share_cutoff_and_do_not_publish_future_pnl(tmp_path, monkeypatch, clock_kwargs):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch,
        closed_at=(AS_OF + timedelta(seconds=1)).isoformat())
    seen = []
    def observe(at, **kwargs):
        seen.append(at)
        return {}
    def close(**kwargs):
        seen.append(kwargs["at"])
        return {key: None for key in ("session", "revision", "inspected", "decisions", "auxiliary",
                                      "completed_at", "manifest", "rules", "release_sha")}
    monkeypatch.setattr(report, "postclose_eod_receipt", observe)
    monkeypatch.setattr(report, "materialize", close)
    import rc6_monthly_learning
    import rc6_paper_retrospective
    import rc6_scalping_retrospective
    def record(**kwargs):
        seen.append(kwargs["at"])
        return {"state": "COMPLETE"}
    monkeypatch.setattr(rc6_monthly_learning, "materialize", record)
    monkeypatch.setattr(rc6_paper_retrospective, "materialize", record)
    monkeypatch.setattr(rc6_scalping_retrospective, "materialize_until_complete", record)
    report_root = tmp_path / "reports"
    result = report.publish(db_path=database, root=report_root, postclose=True, **clock_kwargs)
    assert result["generated_at"] == AS_OF.isoformat()
    assert result["decisions"][0]["outcome"] == "PENDING"
    assert seen == [AS_OF] * 5
    assert view.read(report_root)["rows"][0]["outcome"] == "PENDING"


def test_postclose_rejects_two_conflicting_clocks_before_reads_or_writes(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("conflicting cutoffs permitted postclose read")
    monkeypatch.setattr(report, "postclose_eod_receipt", forbidden)
    monkeypatch.setattr(report, "build", forbidden)
    with pytest.raises(ValueError, match="POSTCLOSE_REPORT_CUTOFF_MISMATCH"):
        report.publish(root=tmp_path, postclose=True, source_at=AS_OF,
                       as_of=AS_OF - timedelta(seconds=1))
    assert not (tmp_path / report.OUTPUT_NAME).exists()

import json
import sqlite3
from datetime import datetime, timezone

from cg_paper_workspace import artifact_root, mark_new_database
import rc6_decision_evidence_report as report
from rc6_counterfactual_learning import read_bounded


def _payload():
    return {
        "schema": "rc6.decision-inputs.v1", "decision_key": "d-1",
        "captured_at": "2026-09-19T14:00:00+00:00",
        "decision": {"symbol": "GGAL", "final_result": "OPENED_SIMULATED", "reason": "ok", "paper_id": "PAPER-1"},
        "quote_used": {"symbol": "GGAL", "last": "100"},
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


def _db(path, payload, digest, monkeypatch):
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    scratch = artifact_root(path) / "sqlite-read-scratch"
    scratch.mkdir(parents=True, mode=0o700)
    scratch.chmod(0o700)
    with sqlite3.connect(path) as c:
        mark_new_database(c)
        c.execute("CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,schema_version TEXT,payload_sha256 TEXT,payload_json TEXT)")
        c.execute("CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT)")
        c.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)", ("d-1", "2026-09-19T14:00:00+00:00", "v1", digest, json.dumps(payload)))
        c.execute("INSERT INTO paper_positions VALUES(?,?,?,?)", ("PAPER-1", "CLOSED", "12.5", "2026-09-19T16:00:00+00:00"))


def test_report_verifies_hash_and_writes_bounded_projection(tmp_path, monkeypatch):
    payload = _payload()
    variant = {"asset_class": "ACCIONES", "market": "BYMA", "currency": "ARS", "settlement": "A-24HS"}
    payload["quote_used"].update(variant)
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    result = report.build(db_path=database)
    assert all(result["decisions"][0][k] == v for k, v in variant.items())
    result["generated_at"] = "2026-09-19T20:00:00+00:00"
    report.write_counterfactual(result, root=tmp_path)
    projected = read_bounded(tmp_path, as_of=datetime(2026, 9, 20, tzinfo=timezone.utc))
    assert {(r["symbol"], r["family"], r["market"], r["currency"], r["settlement"]) for r in projected["rows"]} == {
        ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")}
    assert result["read_only"] is True
    assert result["decisions"][0]["state"] == "VERIFIED"
    assert result["decisions"][0]["outcome"] == "CLOSED:12.5"
    assert result["decisions"][0]["profiles"][0]["name"] == "BASELINE_CONSERVATIVE_V1"
    assert result["decisions"][0]["profiles"][1]["state"] == "VERIFIED"
    assert result["decisions"][0]["profiles"][1]["action"] == "CANDIDATE_OPEN"
    target = report.write(result, root=tmp_path)
    assert json.loads(target.read_text(encoding="utf-8"))["decisions"][0]["decision_key"] == "d-1"


def test_bad_hash_is_insufficient_evidence(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, "bad", monkeypatch)
    result = report.build(db_path=database)
    assert result["decisions"][0]["state"] == "INSUFFICIENT_EVIDENCE"
    assert result["decisions"][0]["profiles"] == []


def test_hard_block_is_an_observed_hold_and_bad_factual_is_insufficient(tmp_path):
    payload = _payload()
    payload["inputs_used"]["hard_safety"]["market_admission"] = False
    decision = {"decision_key": "d1", "state": "VERIFIED", "evidence_at": payload["captured_at"],
                "factual_decision": "HOLD", "profiles": report._profile_rows(payload)}
    cut = {"generated_at": payload["captured_at"], "decisions": [decision],
           "projection_status": "VERIFIED_PRIVATE_SOURCE"}
    for factual, expected in (("HOLD", "WOULD_REJECT"), ("OPENED_SIMULATED", "WOULD_WARN"),
                              (None, "INSUFFICIENT_EVIDENCE")):
        decision["factual_decision"] = factual
        report.write_counterfactual(cut, root=tmp_path)
        read = read_bounded(tmp_path, as_of=datetime(2026, 9, 20, tzinfo=timezone.utc))
        assert read["counts"][expected] == 2 and read["total"] == 2


def test_compact_verified_publication_survives_oversized_full_report(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    result = report.build(db_path=database)
    result["generated_at"] = "2026-09-19T20:00:00+00:00"
    result["decisions"][0]["sources"] = {"irrelevant_to_profile": "x" * (1024 * 1024)}
    assert report.write(result, root=tmp_path).stat().st_size > 1024 * 1024
    compact = report.write_counterfactual(result, root=tmp_path)
    assert compact.stat().st_size <= 1024 * 1024
    view = read_bounded(tmp_path, as_of=datetime(2026, 9, 20, tzinfo=timezone.utc))
    assert view["state"] == "HISTORICAL_OBSERVABLE"
    assert view["counts"]["WOULD_CONFIRM"] > 0
    assert "counterfactual_latest.json" in view["source"]
    assert all(row["entry_authority"] is False for row in view["rows"])


def test_compact_does_not_promote_bad_hash_or_future_publication(tmp_path, monkeypatch):
    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, "bad", monkeypatch)
    result = report.build(db_path=database)
    result["generated_at"] = "2026-09-21T20:00:00+00:00"
    report.write_counterfactual(result, root=tmp_path)
    view = read_bounded(tmp_path, as_of=datetime(2026, 9, 20, tzinfo=timezone.utc))
    assert view["state"] == "NO_VERIFICADO"
    assert view["total"] is None


def test_default_compact_publication_reaches_both_dashboard_readers(tmp_path, monkeypatch):
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.counterfactuals import profile_decisions
    from rc6_trader_dashboard.projection import Projection, Store

    payload = _payload()
    database = tmp_path / "paper.db"
    _db(database, payload, report._canonical_hash(payload), monkeypatch)
    result = report.build(db_path=database)
    result["generated_at"] = "2026-09-19T20:00:00+00:00"
    compact = report.write_counterfactual(result)
    assert compact == artifact_root(database) / "reports" / report.COUNTERFACTUAL_NAME
    now = datetime(2026, 9, 20, tzinfo=timezone.utc)
    with Store(database, now=now) as store:
        page = profile_decisions(Projection(store))
    assert page.total == 1
    view = read_bounded(as_of=now)
    assert view["state"] == "HISTORICAL_OBSERVABLE"
    assert view["counts"]["WOULD_CONFIRM"] > 0

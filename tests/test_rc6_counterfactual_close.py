from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from cg_paper_workspace import mark_new_database
import rc6_counterfactual_close as close
from rc6_decision_evidence_report import _canonical_hash, publish
from rc6_counterfactual_learning import read_bounded
from rc6_trader_dashboard.counterfactuals import profile_decisions, profiles
from rc6_trader_dashboard.projection import Projection, Store

UTC = timezone.utc
NOW = datetime(2026, 12, 2, 21, 10, tzinfo=UTC)
FIRST = NOW.replace(hour=14, minute=0)


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a" * 40)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        mark_new_database(writer)
        writer.executescript("""
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER,session_state TEXT);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'MARKET_CLOSED');
            CREATE TABLE decision_evidence_snapshots(decision_key TEXT PRIMARY KEY,captured_at TEXT,
                payload_sha256 TEXT,payload_json TEXT);
            CREATE INDEX idx_decision_evidence_captured ON decision_evidence_snapshots(captured_at,decision_key);
            CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,status TEXT,net_pnl TEXT,closed_at TEXT);
        """)
        yield path, writer


def add(writer, key, at=FIRST, *, change=None, wrong_hash=False):
    stamp = at.isoformat() if isinstance(at, datetime) else at
    data = {"schema": "rc6.decision-inputs.v1", "capture_phase": "NATIVE_DECISION",
            "decision_key": str(key), "captured_at": stamp,
            "decision": {"final_result": "HOLD", "symbol": "GGAL"},
            "quote_used": {"symbol": "GGAL", "currency": "ARS", "asset_class": "ACCIONES",
                           "market": "BYMA", "settlement": "A-24HS", "observed_at": stamp},
            "inputs_used": {"hard_safety": {"real_orders_blocked": True, "market_admission": True},
                            "candidate": {"action": "BUY", "score": ".7", "score_threshold": ".65",
                                          "spread_bps": 90, "max_spread_bps": 200,
                                          "confirmation_count": 8, "required_confirmations": 8}}}
    if change:
        change(data)
    writer.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?)",
                   (str(key), stamp, "bad" if wrong_hash else _canonical_hash(data), json.dumps(data)))


def test_full_session_uses_existing_job_and_both_dashboard_panels(source, monkeypatch):
    path, db = source
    import rc6_decision_evidence_report as compatibility_report
    monkeypatch.setattr(compatibility_report, "DEFAULT_ROOT", path.parent / "compatibility")
    for k in range(510):
        add(db, k, FIRST + timedelta(seconds=k))
    add(db, "older", "2026-12-02T02:59:59.999999+00:00")
    add(db, "boundary", "2026-12-02T00:00:00-03:00")
    add(db, "aux", change=lambda d: d.update(schema="RC6_FUTURE_ATOMIC_PPI_QUOTE_V1"))
    db.commit()
    from rc6_audit_evidence import sqlite_snapshot
    def unexpected(*args, **kwargs):
        pytest.fail("the IOL decision producer attempted a full database copy")
    monkeypatch.setattr(sqlite_snapshot, "readonly_copy", unexpected)
    before = path.read_bytes(), path.with_name(path.name+"-wal").read_bytes()
    report = publish(db_path=path, postclose=True, source_at=NOW, snapshot_path=path.with_name("missing.json"))
    assert report["counterfactual_closure"]["state"] == "COMPLETE"
    assert report["counterfactual_closure"]["inspected"] == 512
    assert report["counterfactual_closure"]["decisions"] == 511
    assert report["counterfactual_closure"]["auxiliary"] == 1
    assert report["counterfactual_closure"]["release_sha"] == "a"*40
    assert (path.read_bytes(), path.with_name(path.name+"-wal").read_bytes()) == before
    assert not (path.parent / "artifacts" / path.name / "sqlite-read-scratch").exists()
    rows = read_bounded(as_of=NOW, offset=1020)
    assert len(rows["rows"]) == 2 and rows["total"] == rows["counts"]["WOULD_CONFIRM"] == 1022
    assert all(row["original_decision"] == "HOLD" and row["entry_authority"] is False for row in rows["rows"])
    with Store(path, now=NOW) as store:
        p = Projection(store)
        main, counts = profiles(p)
        first = profile_decisions(p)
        assert main.total == sum(counts.values()) == 1022 and first.total == 511
        assert first.rows and all(r["balanced"] == "CANDIDATE_OPEN" for r in first.rows)


def test_manifest_late_input_failure_retry_and_hash_divergence(source, monkeypatch):
    _, db = source
    for i in range(75):
        add(db, f"{i:03d}")
    db.commit()
    original = close._insert_result
    def concurrent(out, cid, r, at):
        if r["decision_key"] == "001":
            add(db, "late")
            db.commit()
        original(out, cid, r, at)
    monkeypatch.setattr(close, "_insert_result", concurrent)
    assert close.materialize(at=NOW)["decisions"] == 75
    def interrupted(out, cid, r, at):
        original(out, cid, r, at)
        raise sqlite3.OperationalError("INTERRUPTED_TEST")
    monkeypatch.setattr(close, "_insert_result", interrupted)
    with pytest.raises(sqlite3.OperationalError):
        close.materialize(at=NOW+timedelta(seconds=1))
    after = read_bounded(as_of=NOW+timedelta(seconds=1))
    assert after["total"] == 150 and "INTERRUPTED_TEST" in after["reason"]
    monkeypatch.setattr(close, "_insert_result", original)
    retry = close.materialize(at=NOW+timedelta(seconds=2))
    assert (retry["decisions"], retry["revision"]) == (76, 2)
    assert close.materialize(at=NOW+timedelta(seconds=3))["revision"] == 2
    assert read_bounded(as_of=NOW+timedelta(seconds=3))["total"] == 152
    assert read_bounded(as_of=NOW)["total"] == 150
    db.execute("UPDATE decision_evidence_snapshots SET payload_sha256='different' WHERE decision_key='002'")
    db.commit()
    with pytest.raises(ValueError, match="IMMUTABLE_DECISION_DIVERGED"):
        close.materialize(at=NOW+timedelta(seconds=4))
    assert read_bounded(as_of=NOW+timedelta(seconds=4))["total"] == 152


def test_empty_session_is_measured_and_bad_inputs_have_reasons(source):
    _, db = source
    assert close.materialize(at=NOW)["decisions"] == 0
    zero = read_bounded(as_of=NOW)
    assert zero["total"] == 0 and set(zero["counts"].values()) == {0}
    add(db, "bad-hash", wrong_hash=True)
    add(db, "unknown-identity", change=lambda d: d["quote_used"].update(settlement=""))
    add(db, "future-quote", change=lambda d: d["quote_used"].update(book_at=NOW.isoformat()))
    add(db, "hard-gate", change=lambda d: d["inputs_used"]["hard_safety"].update(market_admission=False))
    db.commit()
    when = NOW+timedelta(seconds=1)
    close.materialize(at=when)
    page = read_bounded(as_of=when)
    assert page["total"] == 8 and page["counts"]["INSUFFICIENT_EVIDENCE"] == 6
    assert page["counts"]["WOULD_REJECT"] == 2
    assert {r["reason"] for r in page["rows"] if r["outcome"] == "INSUFFICIENT_EVIDENCE"} == {
        "DECISION_HASH_MISMATCH", "CONTRACT_IDENTITY_INCOMPLETE", "DECISION_INPUT_AFTER_CAPTURE"}
    with pytest.raises(ValueError, match="POSTCLOSE_SESSION_REQUIRED"):
        close.materialize(at=FIRST)
    db.execute("UPDATE observer_state SET real_orders_sent=1")
    db.commit()
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_STATE_UNVERIFIED"):
        close.materialize(at=when)
    assert "POSTCLOSE_PAPER_STATE_UNVERIFIED" in read_bounded(as_of=when)["reason"]

def test_previous_close_reconciles_late_decision_without_mixing_next_day(source):
    _, db = source
    add(db, "early")
    db.commit()
    first = close.materialize(at=NOW)
    add(db, "late")
    add(db, "today", FIRST + timedelta(days=1))
    db.commit()
    tomorrow = NOW + timedelta(days=1)
    second = close.materialize(at=tomorrow)
    previous = read_bounded(as_of=tomorrow, session=first["session"])
    assert second["decisions"] == 1 and second["previous_session"]["revision"] == 2
    assert previous["decision_total"] == 2 and previous["total"] == 4
    assert read_bounded(as_of=tomorrow)["total"] == 2
    assert read_bounded(as_of=tomorrow, session="2026-11-26")["total"] is None


def test_first_failure_cannot_expose_legacy_counts_as_current(source, monkeypatch):
    _, db = source
    add(db, "closed")
    db.commit()
    monkeypatch.setenv("ALLOW_REAL_ORDERS", "true")
    with pytest.raises(ValueError, match="POSTCLOSE_PAPER_SAFETY_CONTRADICTION"):
        close.materialize(at=NOW)
    first = read_bounded(as_of=NOW)
    assert first["total"] is None and first["counts"] == {} and "SAFETY_CONTRADICTION" in first["reason"]

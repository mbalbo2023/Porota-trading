"""Current IOL preopen and Action4 reject ambiguous PAPER proofs (offline SQLite)."""
from datetime import datetime
from contextlib import closing
import sqlite3

import pytest

import rc6_preopen as preopen
import rc6_action4_audit as action4
from test_rc6_action4_audit import _database


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "paper.db"
    _database(path)
    # A corrupted physical schema can have mixed storage classes or an extra
    # row, although the native CREATE TABLE ordinarily rejects them.
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("ALTER TABLE observer_state RENAME TO original")
        db.execute("""CREATE TABLE observer_state (
            id, mode, real_orders_sent, session_state, process_state,
            ppi_auth, heartbeat_at)""")
        db.execute("""INSERT INTO observer_state SELECT
            id,mode,real_orders_sent,session_state,'RUNNING','NOT_ATTEMPTED',?
            FROM original""", (datetime.now(preopen.TZ).isoformat(),))
        db.execute("DROP TABLE original")
    return path


@pytest.fixture
def owner_stub(monkeypatch):
    calls = []
    def owner():
        calls.append(True)
        return {"registered": {"scanner": {}, "exit_reader": {}},
                "trade_stream_configured": True, "authenticated": True}
    monkeypatch.setattr(preopen, "_iol_owner_status", owner)
    return calls


def corrupt(path, kind):
    with closing(sqlite3.connect(path)) as db, db:
        if kind in {"extra", "duplicate"}:
            db.execute("INSERT INTO observer_state SELECT * FROM observer_state")
            db.execute("UPDATE observer_state SET id=?,real_orders_sent=1 WHERE rowid=2",
                       (2 if kind == "extra" else 1,))
        elif kind == "real_id":
            db.execute("UPDATE observer_state SET id=1.0")
        elif kind == "real_zero":
            db.execute("UPDATE observer_state SET real_orders_sent=0.0")
        elif kind == "absent":
            db.execute("DELETE FROM observer_state")
        else:
            raise AssertionError(kind)


@pytest.mark.parametrize("kind", ["extra", "duplicate", "real_id", "real_zero", "absent"])
def test_iol_preopen_refuses_unsafe_cardinality_or_storage(db_path, monkeypatch, owner_stub, kind):
    monkeypatch.setattr(preopen, "DB", db_path)
    corrupt(db_path, kind)
    before = db_path.read_bytes()
    result = preopen._iol_observer_db()
    assert result["state"] == "RED"
    assert result["reason"] == ("IOL_OBSERVER_STATE_MISSING" if kind == "absent"
                                 else "IOL_PAPER_ORDER_COUNT_UNVERIFIED")
    assert owner_stub == []
    assert db_path.read_bytes() == before


@pytest.mark.parametrize("kind", ["extra", "duplicate", "real_id", "real_zero", "absent"])
def test_action4_refuses_unsafe_proof_without_publication(db_path, tmp_path, kind):
    corrupt(db_path, kind)
    before = db_path.read_bytes()
    root = tmp_path / "reports"
    now = datetime(2026, 9, 16, 13, tzinfo=action4.TZ)
    with pytest.raises(ValueError, match="ACTION4_PAPER_SAFETY_NOT_VERIFIED"):
        action4.publish(db_path=db_path, root=root, now=now)
    assert not (root / "reports" / action4.FILENAME).exists()
    assert db_path.read_bytes() == before


def test_valid_exact_singleton_remains_accepted(db_path, monkeypatch, owner_stub):
    monkeypatch.setattr(preopen, "DB", db_path)
    assert preopen._iol_observer_db()["state"] == "GREEN"
    assert owner_stub == [True]
    result = action4.build(db_path=db_path, now=datetime(2026, 9, 16, 13, tzinfo=action4.TZ))
    assert result["status"] == "PAPER_READ_ONLY" and action4.published_audit_is_safe(result)

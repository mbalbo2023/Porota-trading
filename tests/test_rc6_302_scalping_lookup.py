"""Scalping promotion must seek a single frozen signal without scanning the ledger."""
import hashlib
import json

import pytest

import cf_intraday_scalping as scalping
from tests import test_rc6_a222_spot_scalping_guarded_release as synthetic


@pytest.fixture
def candidate(monkeypatch):
    # Exercise the same candidate writer and book as the guarded-release suite.
    case = synthetic.A222GuardedScalpingTests()
    case.setUp()
    try:
        monkeypatch.setenv("PAPER_SCALPING_MODE", "ACTIVE_PAPER")
        record, _ = case._scalping_buy_candidate()
        with case.store.connect() as db:
            row = dict(db.execute("SELECT * FROM decision_evidence_snapshots").fetchone())
        yield case.store, record, row
        with case.store.connect() as db:
            assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
    finally:
        case.doCleanups()


def test_native_prefix_is_an_index_search_and_case_sensitive(candidate, monkeypatch):
    store, record, row = candidate
    sql = []
    original = store.connect

    def traced():
        db = original()
        db.set_trace_callback(sql.append)
        return db

    monkeypatch.setattr(store, "connect", traced)
    monkeypatch.setattr(synthetic.preopen, "admission_status", lambda **kw: (False, "NO_GO_PAPER_SCALPING"))
    monkeypatch.setattr(synthetic.runtime, "now_iso", lambda: synthetic.AT.isoformat())
    with store.connect() as db:
        key = row["decision_key"]
        db.executemany("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)", (
            (other, row["captured_at"], row["schema_version"], row["payload_sha256"], row["payload_json"])
            for other in (key.upper(), key.replace(".000000+", ".000001+"), key.replace("+00:00:", "+00:00;"))))
    sql.clear()
    assert scalping.promote_paper_candidate(store, record, at=synthetic.AT) == "BLOCKED:NO_GO_PAPER_SCALPING"
    searches = [s for s in sql if s.lstrip().upper().startswith("SELECT") and
                "FROM decision_evidence_snapshots" in s and "scalping-native:" in s]
    assert len(searches) == 1
    with store.connect() as db:
        plan = [r[3] for r in db.execute("EXPLAIN QUERY PLAN " + searches[0])]
    assert len(plan) == 1 and plan[0].startswith("SEARCH decision_evidence_snapshots "), plan


@pytest.mark.parametrize("change", ["ambiguous", "missing", "signal_at", "decision_at", "book_suffix"])
def test_prefix_collision_or_inconsistent_clock_never_creates_an_intent(candidate, change):
    store, record, row = candidate
    with store.connect() as db:
        key = row["decision_key"]
        if change != "ambiguous":
            db.execute("DELETE FROM decision_evidence_snapshots WHERE decision_key=?", (key,))
        if change in {"signal_at", "decision_at", "book_suffix"}:
            native = json.loads(row["payload_json"])
            if change == "book_suffix":
                key = native["decision_key"] = key + ".1"
            else:
                native[change] = native[change].replace(".000000+", ".000001+")
            payload = json.dumps(native)
            db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",
                       (key, row["captured_at"], row["schema_version"], hashlib.sha256(payload.encode()).hexdigest(), payload))
        elif change == "ambiguous":
            db.executemany("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)", (
                (key + suffix, row["captured_at"], row["schema_version"], row["payload_sha256"], row["payload_json"])
                for suffix in ("%_", "Z", "ñ")))
    expected = ("SCALPING_NATIVE_EVIDENCE_UNAVAILABLE" if change in {"ambiguous", "missing"}
                else "SCALPING_NATIVE_EVIDENCE_CLOCK_INVALID")
    assert scalping.promote_paper_candidate(store, record, at=synthetic.AT) == expected
    with store.connect() as db:
        assert not db.execute("SELECT 1 FROM paper_decisions").fetchone()

"""Current bounded factual source custody and postclose control, not experimental labels."""
from contextlib import closing
import sqlite3

import pytest

from rc6_learning_storage import source_reader, MAX_DECISION_RECEIPT_BYTES
from rc6_audit_evidence.sqlite_scratch import SnapshotError
from rc6_dynamic_universe.runtime import read_runtime
from tests.fixtures.rc6_paper_market_fixtures import PRE, make_store
from tests.test_rc6_counterfactual_retirement_boundary import CLOSE, source, payload, insert
from rc6_counterfactual_close import materialize


def test_read_only_runtime_survives_live_wal_writer_and_never_initializes_paperstore(tmp_path, monkeypatch):
    store, _ = make_store(tmp_path)
    monkeypatch.setenv("PAPER_V17_DB_PATH", store.path)
    import be_paper_engine
    monkeypatch.setattr(be_paper_engine.PaperStore, "__init__",
                        lambda *_: pytest.fail("PaperStore initialization is forbidden"))
    with closing(sqlite3.connect(store.path)) as writer:
        before = tuple(writer.iterdump())
        writer.execute("BEGIN IMMEDIATE")
        try:
            with source_reader(store.path) as reader:
                assert reader.execute("PRAGMA query_only").fetchone()[0] == 1
                assert tuple(reader.iterdump()) == before
                with pytest.raises(sqlite3.OperationalError, match="readonly"):
                    reader.execute("DELETE FROM observer_state")
                assert reader.total_changes == 0
        finally:
            writer.rollback()
        assert tuple(writer.iterdump()) == before
    with pytest.raises(SnapshotError, match="PAPER_SOURCE_DATABASE_UNVERIFIED"):
        with source_reader(tmp_path / "other.db"):
            pytest.fail("unowned source opened")


def test_real_orders_and_reversed_runtime_clock_fail_closed(tmp_path):
    store, _ = make_store(tmp_path)
    safe = read_runtime(store.path, as_of=PRE, market_provider="IOL_REST", live_selection=True)
    assert safe["safety"]["real_orders_sent"] == 0
    with store.connect() as connection:
        connection.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="PAPER_SAFETY_REQUIRED"):
        read_runtime(store.path, as_of=PRE, market_provider="IOL_REST", live_selection=True)


def test_source_oversize_json_is_not_materialized_into_checkpoint(source):
    row = payload("oversize")
    row["inputs_used"]["huge"] = "x" * (MAX_DECISION_RECEIPT_BYTES + 1)
    insert(source, row)
    before = tuple(source.execute("SELECT * FROM decision_evidence_snapshots"))
    with pytest.raises(SnapshotError, match="DECISION_PAYLOAD_READ_BUDGET"):
        materialize(at=CLOSE, scheduled=True)
    assert tuple(source.execute("SELECT * FROM decision_evidence_snapshots")) == before


def test_tampered_immutable_evidence_is_not_registered(source):
    from rc6_decision_evidence_report import build
    row = payload("tampered")
    insert(source, row)
    source.execute("UPDATE decision_evidence_snapshots SET payload_sha256='bad'")
    source.commit()
    before = tuple(source.execute("SELECT * FROM decision_evidence_snapshots"))
    view = build(as_of=CLOSE)
    assert view["decisions"][0]["state"] == "INSUFFICIENT_EVIDENCE"
    assert view["real_orders_authorized"] is False
    assert tuple(source.execute("SELECT * FROM decision_evidence_snapshots")) == before


def test_future_position_timestamp_does_not_register_when_clock_later_catches_up(source):
    from datetime import timedelta
    row = payload("future")
    row["captured_at"] = (CLOSE + timedelta(seconds=1)).isoformat()
    insert(source, row)
    before = tuple(source.execute("SELECT * FROM decision_evidence_snapshots"))
    with pytest.raises(SnapshotError, match="DECISION_CLOCK_AFTER_CLOSE_CUT"):
        materialize(at=CLOSE, scheduled=True)
    assert tuple(source.execute("SELECT * FROM decision_evidence_snapshots")) == before

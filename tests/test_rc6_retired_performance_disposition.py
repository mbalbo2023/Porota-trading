import hashlib
import sqlite3

import pytest

from rc6_performance.common import canonical, digest
from scripts.rc6_retired_performance_disposition import classify_segment


ARCHIVE = """
CREATE TABLE events(id INTEGER PRIMARY KEY, event_key TEXT NOT NULL UNIQUE,
 source_table TEXT NOT NULL, source_rowid INTEGER NOT NULL, recorded_at TEXT NOT NULL,
 payload_sha256 TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE TABLE cursors(source_key TEXT NOT NULL, source_table TEXT NOT NULL, last_rowid INTEGER NOT NULL,
 PRIMARY KEY(source_key,source_table));
CREATE TABLE state(key TEXT PRIMARY KEY,value_json TEXT NOT NULL);
CREATE TABLE exit_probes(paper_id TEXT NOT NULL, stage TEXT NOT NULL, at TEXT NOT NULL,
 detail_json TEXT NOT NULL, PRIMARY KEY(paper_id,stage));
"""


@pytest.fixture
def db():
    a, s = sqlite3.connect(":memory:"), sqlite3.connect(":memory:")
    a.row_factory = s.row_factory = sqlite3.Row
    a.executescript(ARCHIVE)
    s.executescript("""CREATE TABLE observer_state(id INT, mode TEXT, real_orders_sent INT);
                     INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0);
                     CREATE TABLE paper_events(id INTEGER PRIMARY KEY, detail TEXT);
                     INSERT INTO paper_events VALUES(1,'private-example-one');
                     INSERT INTO paper_events VALUES(2,'private-example-two');""")
    yield a,s
    a.close()
    s.close()


def digest_key(table,rid):
    return digest(["a"*64, table, rid])


def event(a, rid=1, payload=None, table="paper_events", digest=None):
    if payload is None:
        payload = canonical({"_rowid":rid,"id":rid,"detail":{1:"private-example-one",2:"private-example-two"}[rid]})
    a.execute("INSERT INTO events(event_key,source_table,source_rowid,recorded_at,payload_sha256,payload_json) VALUES(?,?,?,?,?,?)",
              (digest_key(table,rid),table,rid,"2026-12-29T00:00:00Z", digest or hashlib.sha256(payload.encode()).hexdigest(),payload))
    a.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?)",("a"*64,table,rid))


def freeze(a,s):
    for d in (a,s):
        d.commit()
        d.execute("PRAGMA query_only=ON")
        d.execute("BEGIN")


def expect_hold(x, reason):
    assert x["state"] == "RETAIN" and x["reason"] == reason
    assert x["deletion_authority"] is False
    assert x["requires_physical_custody_attestation"] is True
    assert "private-example" not in str(x)


def test_exact_duplicate_only_no_delete_authority(db):
    a,s=db; event(a); event(a,2)
    a.execute("INSERT INTO state VALUES(?,?)",("last_capture",canonical({"status":"CAPTURED","rows":2,"oversize_rows_not_captured":0,"started_at_tail":{},"source_key":"a"*64,"projected_scanner_rows":0,"evidence_cursor_seconds":0.01,"source_read_seconds":0.02,"source_deadline_stage":None,"context":{"mode":"SHADOW","decision_effect":"NONE","real_order_routes":[],"capture_git_sha":"b"*40,"configured_inputs_sha256":"c"*64,"configuration_fingerprint":"NO_VERIFICADO","note":"capture provenance does not rewrite historical decision provenance"}})))
    a.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?)",("a"*64,"paper_events",2))
    freeze(a,s)
    before=[x.total_changes for x in (a,s)]
    result=classify_segment(a,s)
    assert result["state"] == "DUPLICATE_CONTENT_ONLY" and result["checked_events"] == 2
    assert result["deletion_authority"] is False and result["requires_physical_custody_attestation"]
    assert before==[x.total_changes for x in (a,s)]
    assert "private-example" not in str(result)


def test_unique_exit_probes_must_be_retained(db):
    a,s=db; event(a)
    a.execute("INSERT INTO exit_probes VALUES('private-id','exit','2026-12-29','{}')")
    freeze(a,s); expect_hold(classify_segment(a,s),"EXIT_PROBE_CUSTODY_REQUIRED")


def test_missing_native_record(db):
    a,s=db; event(a); s.execute("delete from paper_events where id=1")
    freeze(a,s); expect_hold(classify_segment(a,s),"NATIVE_COPY_NOT_PROVEN")


def test_nonidentical_native_data(db):
    a,s=db; event(a); s.execute("update paper_events set detail='changed' where id=1")
    freeze(a,s); expect_hold(classify_segment(a,s),"NATIVE_COPY_NOT_PROVEN")


def test_archive_digest_tampered(db):
    a,s=db; event(a,digest="0"*64)
    freeze(a,s); expect_hold(classify_segment(a,s),"ARCHIVE_PAYLOAD_UNVERIFIED")


def test_projected_not_proven(db):
    a,s=db; event(a,payload=canonical({"_rowid":1,"scanner_projection":{}}),table="universe_cycle_metrics")
    freeze(a,s); expect_hold(classify_segment(a,s),"PROJECTED_EVENT_CUSTODY_REQUIRED")


def test_unknown_event_table_retain(db):
    a,s=db; event(a,table="sqlite_master")
    a.execute("DELETE FROM cursors WHERE source_table='sqlite_master'")
    freeze(a,s); expect_hold(classify_segment(a,s),"UNKNOWN_EVENT_SOURCE")


def test_extra_table_retain(db):
    a,s=db; a.execute("create table extra(x)")
    freeze(a,s); expect_hold(classify_segment(a,s),"UNKNOWN_ARCHIVE_SCHEMA")


def test_unknown_collector_state_retain(db):
    a,s=db; a.execute("insert into state values('unexpected','{}')")
    freeze(a,s); expect_hold(classify_segment(a,s),"UNKNOWN_COLLECTOR_STATE")


def test_census_bound(db):
    a,s=db; event(a); event(a,2)
    freeze(a,s); expect_hold(classify_segment(a,s,max_rows=1),"EVENT_CENSUS_BOUND")


def test_requires_snapshot(db):
    a,s=db; event(a); a.commit()
    expect_hold(classify_segment(a,s),"READ_ONLY_SNAPSHOT_REQUIRED")


def test_requires_paper_zero(db):
    a,s=db; s.execute("update observer_state set real_orders_sent=1")
    freeze(a,s); expect_hold(classify_segment(a,s),"PAPER_SOURCE_UNVERIFIED")


def test_deadline_no_false_success(db):
    a,s=db; event(a); freeze(a,s)
    t=iter([0,31]+[31]*1000)
    expect_hold(classify_segment(a,s,clock=lambda:next(t)),"DIAGNOSTIC_DEADLINE")


def test_arbitrary_capture_metadata_retain(db):
    a,s=db; event(a)
    a.execute("insert into state values('last_capture',?)",(canonical({"status":"CAPTURED","unique_trade_data":"private-example"}),))
    freeze(a,s); expect_hold(classify_segment(a,s),"COLLECTOR_STATE_INVALID")

def test_event_source_provenance_missing(db):
    a,s=db; event(a)
    a.execute("DELETE FROM cursors")
    freeze(a,s); expect_hold(classify_segment(a,s),"ARCHIVE_EVENT_PROVENANCE_UNVERIFIED")

def test_corrupt_event_key(db):
    a,s=db; event(a)
    a.execute("UPDATE events SET event_key=?",("f"*64,))
    freeze(a,s); expect_hold(classify_segment(a,s),"ARCHIVE_EVENT_PROVENANCE_UNVERIFIED")

def test_invalid_event_timestamp(db):
    a,s=db; event(a)
    a.execute("UPDATE events SET recorded_at='unique-unclassified-data'")
    freeze(a,s); expect_hold(classify_segment(a,s),"ARCHIVE_EVENT_CLOCK_UNVERIFIED")

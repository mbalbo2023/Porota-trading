import sqlite3
from datetime import datetime

import pytest

from scripts.rc6_supervision_readonly import closed_session_audit


REQUESTED = datetime.fromisoformat("2026-12-04T01:20:00+00:00")
OBSERVED = datetime.fromisoformat("2026-12-04T01:21:00+00:00")


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "paper.sqlite"
    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE paper_decisions(id INTEGER PRIMARY KEY, decision_key TEXT, decided_at TEXT,
                action TEXT, reason TEXT, features_json TEXT, source TEXT);
            CREATE TABLE trade_gate_evaluations(decision_key TEXT, final_result TEXT, technical_gate TEXT,
                ai_gate TEXT, patrimonial_gate TEXT, reason TEXT, evaluated_at TEXT);
            CREATE TABLE decision_evidence_snapshots(decision_key TEXT, payload_sha256 TEXT, captured_at TEXT);
        """)
        connection.executemany("INSERT INTO paper_decisions VALUES(?,?,?,?,?,?,?)", [
            (1, "a", "2026-11-30T18:00:00+00:00", "HOLD", "WARMUP", "{}", "PRODUCTION_PAPER"),
            (2, "b", "2026-12-03T02:59:59+00:00", "HOLD", "WARMUP", "{}", "PRODUCTION_PAPER"),
            (5, "c", "2026-12-03T03:00:00+00:00", "HOLD", "WARMUP", "{}", "PRODUCTION_PAPER"),
            (6, "d", "2026-12-03T17:15:00+00:00", "HOLD", "WARMUP", "{}", "PRODUCTION_PAPER"),
            (8, "e", "2026-12-04T01:00:00+00:00", "HOLD", "WARMUP", "{}", "PRODUCTION_PAPER"),
            (9, "f", "2026-12-03T18:00:00+00:00", "HOLD", "WARMUP", "{}", "SHADOW"),
        ])
    return path


@pytest.mark.parametrize(("date", "total", "ids"), [
    ("2026-11-30", 1, [1, 1]), ("2026-12-02", 1, [2, 2]), ("2026-12-03", 3, [5, 8]),
])
def test_art_session_and_non_contiguous_id_range(database, date, total, ids):
    result = closed_session_audit(database, OBSERVED, REQUESTED, {"session": date})
    assert result["session"] == date
    assert result["from_utc"] == f"{date}T03:00:00+00:00"
    assert result["requested_at_art"].startswith("2026-12-03T22:20")
    assert result["sql_decisions"] == result["decision_rows_examined"] == total
    assert result["sql_decision_ids"] == ids
    assert "decision_pages" not in result["gaps"]


def test_mismatched_range_never_narrows_denominator_and_release_cuts_are_half_open(database):
    result = closed_session_audit(database, OBSERVED, REQUESTED, {
        "session": "2026-12-03", "decision_ids": {"first": 6, "last": 8, "artifact_id": 123},
        "release_cuts": [{"number": 241, "started_at": "2026-12-03T17:15:00Z",
                          "observed_at": "2026-12-03T17:16:00Z", "artifact_id": 456}],
    })
    assert result["decision_rows_examined"] == 3
    assert result["gaps"]["requested_decision_ids"] == "SESSION_AUDIT_ID_RANGE_DOES_NOT_COVER_SQL_SESSION"
    assert [row[0] for row in result["decision_counts"]] == ["241", "RELEASE_UNATTRIBUTED", "TRANSITION_241"]


@pytest.mark.parametrize(("session", "cause"), [
    ("2026-11-31", "SESSION_AUDIT_DATE_INVALID"), ("2026-12-04", "SESSION_AUDIT_NOT_CLOSED_AT_REQUEST"),
])
def test_wrong_or_unclosed_date_never_queries_different_data(database, session, cause):
    with pytest.raises(ValueError, match=cause):
        closed_session_audit(database, OBSERVED, REQUESTED, {"session": session})

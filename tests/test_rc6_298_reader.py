"""The morning SHADOW read keeps the PAPER book cut and daily knowledge distinct."""
import json
import sqlite3

import pytest

from rc6_shadow_runtime import preopen
from tests.test_rc6_shadow_preopen_runtime import (
    AS_OF, CUT, _books, _history, _make_database, _payload, _points, _production, _read,
)

PAPER_CLOSE = "2026-12-14T17:00:00-03:00"
KNOWN = "2026-12-15T09:40:00-03:00"


def _morning(path, history, knowledge_cutoff):
    return preopen.build_preopen_inputs(
        path, history, cutoff=PAPER_CLOSE, as_of="2026-12-15T09:45:00-03:00",
        session_open="2026-12-15T10:30:00-03:00", knowledge_cutoff=knowledge_cutoff)


def test_t1_close_after_paper_session_requires_exact_knowledge_and_separate_book_cut(tmp_path):
    path = _make_database(tmp_path / "trading.db")
    history = tmp_path / "history.db"
    _history(history)
    _books(path, explicit_units=True)
    with sqlite3.connect(history) as db:
        db.execute("DELETE FROM history_versions_v2 WHERE id<>1")
        db.execute("""UPDATE history_versions_v2 SET date='2026-12-14',
          provider_at='2026-12-14T18:05:08-03:00', observed_at='2026-12-14T18:18:00-03:00',
          version_known_at=?, metadata_json=json_remove(metadata_json,'$.source_at')""", (KNOWN,))
    with sqlite3.connect(path) as db:
        db.execute("""UPDATE market_snapshots SET book_at='2026-12-14T16:59:57-03:00',
                      observed_at='2026-12-14T16:59:58-03:00' WHERE id=1""")
        db.execute("""UPDATE market_snapshots SET book_at='2026-12-14T17:00:01-03:00',
                      observed_at='2026-12-14T17:00:01-03:00' WHERE id=2""")
    assert not _morning(path, history, None)["history"]
    assert not _morning(path, history, "2026-12-15T09:39:59.999999-03:00")["history"]
    result = _morning(path, history, KNOWN)
    row, = result["history"]
    assert row["observed_at"] == "2026-12-14T21:05:08+00:00"
    assert row["published_at"] == "2026-12-15T12:40:00+00:00"
    assert row["session"] == result["sessions"][-1] == "2026-12-14"
    book, = result["preopen_observations"]
    assert book["observed_at"] == "2026-12-14T19:59:57+00:00"
    assert result["quality"]["cutoff"] == "2026-12-14T20:00:00+00:00"
    assert result["quality"]["knowledge_cutoff"] == row["published_at"]
    with sqlite3.connect(history) as db:
        db.execute("""UPDATE history_versions_v2 SET provider_at='2026-12-14T17:01:00-03:00',
                      observed_at='2026-12-14T17:59:59-03:00'""")
    early = _morning(path, history, KNOWN)
    assert not early["history"]
    assert early["quality"]["rejected_inputs"]["DAILY_SESSION_NOT_CLOSED_AT_AVAILABILITY"] == 1


def test_after_close_release_does_not_move_intraday_cut_or_admit_future_knowledge(tmp_path):
    path = _make_database(tmp_path / "trading.db")
    _production(path, available=AS_OF)
    _points(path, revised_after_cut=True)
    assert not _read(path)["history"]
    received = _read(path, knowledge_cutoff=AS_OF)
    assert len(received["history"]) == 20
    assert not received["intraday_history"]
    for invalid in ("2026-10-05T13:15:00.000001+00:00", "2026-10-02T19:59:59+00:00"):
        with pytest.raises(ValueError, match="PREOPEN_KNOWLEDGE_OUTSIDE"):
            _read(path, knowledge_cutoff=invalid)


def test_morning_window_cannot_reassign_or_backdate_daily_evidence(tmp_path):
    path = _make_database(tmp_path / "trading.db")
    payload = _payload()
    payload[0].update(currency="USD")
    payload[1].update(settlement="INMEDIATA")
    payload[-1].update(source_at="2026-10-02T20:05:00Z", published_at=AS_OF)
    _production(path, payload=payload, available=CUT)
    result = _read(path, knowledge_cutoff=AS_OF)
    assert len(result["history"]) == 17
    assert result["quality"]["rejected_inputs"] == {
        "SOURCE_IDENTITY_NO_VERIFICADO": 2, "SOURCE_CLOCK_ORDER_INVALID": 1}
    history = tmp_path / "history.db"
    _history(history)
    with sqlite3.connect(history) as db:
        db.execute("""UPDATE history_versions_v2 SET metadata_json=
                      json_set(metadata_json, '$.settlement', 'INMEDIATA') WHERE id=1""")
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM production_history")
    result = _read(path, history, knowledge_cutoff=AS_OF)
    assert len(result["history"]) == 19
    assert result["quality"]["rejected_inputs"]["SOURCE_IDENTITY_NO_VERIFICADO"] == 1


def test_disjoint_legacy_payload_never_consumes_byte_budget(tmp_path, monkeypatch):
    path = _make_database(tmp_path / "trading.db")
    _production(path)
    with sqlite3.connect(path) as db:
        size = db.execute("SELECT length(payload_json) FROM production_history").fetchone()[0]
        db.execute("""INSERT INTO production_history VALUES
          ('A','ACCIONES','A-24HS','2018-01-01','2019-01-01',?,9000,?)""",
                   (AS_OF, "x" * (size + 1)))
    monkeypatch.setattr(preopen, "MAX_TOTAL_PAYLOAD_BYTES", size)
    result = _read(path, knowledge_cutoff=AS_OF)
    assert len(result["history"]) == 20
    assert result["quality"]["source_rows_read"]["production_history"] == 1
    assert result["quality"]["payload_bytes_read"] == size
    assert not result["quality"]["truncated_sources"]


def test_exact_inputs_survive_legacy_timeout_and_report_stage(tmp_path, monkeypatch):
    path = _make_database(tmp_path / "trading.db")
    history = tmp_path / "history.db"
    _history(history)
    _books(path, explicit_units=True)
    _production(path)
    original = preopen._read_daily
    clock = [0.0]
    monkeypatch.setattr(preopen, "monotonic", lambda: clock[0])

    def depleted(*args):
        clock[0] = 2.0
        return original(*args)

    monkeypatch.setattr(preopen, "_read_daily", depleted)
    result = _read(path, history, knowledge_cutoff=CUT)
    assert len(result["history"]) == 20 and len(result["preopen_observations"]) == 3
    q = result["quality"]
    assert q["status"] == "NO_VERIFICADO"
    assert q["budget_exhausted"] == ["legacy_daily"]
    assert q["stage_ms"]["legacy_daily"] == q["stage_ms"]["total"] == 2000
    assert list(q["stage_ms"]).index("iol_exact_activity") < list(q["stage_ms"]).index("legacy_daily")
    assert q["read_errors"] == {"legacy_daily": "TimeoutError"}


def test_lock_and_bad_legacy_schema_have_distinct_path_free_receipts(tmp_path):
    path = _make_database(tmp_path / "trading.db")
    history = tmp_path / "private-history.db"
    _history(history)
    _books(path)
    with sqlite3.connect(path) as db:
        db.execute("ALTER TABLE production_history RENAME COLUMN downloaded_at TO incompatible")
    with sqlite3.connect(history) as writer:
        writer.execute("BEGIN EXCLUSIVE")
        result = _read(path, history, knowledge_cutoff=AS_OF)
    q = result["quality"]
    assert len(result["preopen_observations"]) == 3
    assert q["read_errors"] == {"history_versions": "SQLITE_BUSY", "legacy_daily": "SQLITE_ERROR"}
    assert not q["budget_exhausted"]
    assert "private-history" not in json.dumps(q)


def test_exhausted_budget_skips_later_sources_without_erasing_books(tmp_path, monkeypatch):
    path = _make_database(tmp_path / "trading.db")
    _books(path)
    clock = [0.0]
    monkeypatch.setattr(preopen, "monotonic", lambda: clock[0])
    original = preopen._read_books

    def last_success(*args):
        books = original(*args)
        clock[0] = 2.0
        return books

    monkeypatch.setattr(preopen, "_read_books", last_success)
    result = _read(path, tmp_path / "not-opened.db", knowledge_cutoff=CUT)
    assert len(result["preopen_observations"]) == 3
    assert not result["quality"]["unavailable_sources"]
    assert result["quality"]["budget_exhausted"] == [
        "trading_versions", "history_versions", "iol_exact_activity", "intraday", "legacy_daily"]

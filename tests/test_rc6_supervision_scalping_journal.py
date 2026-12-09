"""Bounded journal evidence; no source rows, prices, credentials or DB copies."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from cg_paper_workspace import artifact_root
from rc6_counterfactual_close import DB_NAME
import rc6_scalping_retrospective as retrospective
from scripts import rc6_supervision_readonly as probe


AT = "2026-12-09T01:03:41.143134+00:00"
PRIVATE = "PRIVATE_PAYLOAD_MUST_NOT_LEAVE"


def add_run(db, source, number, *, rows=False):
    meta = source.stat()
    body = {"schema": retrospective.SCHEMA, "algorithm": retrospective.ALGORITHM, "state": "OBSERVED",
        "known_at": AT, "source_cutoff_at": AT, "paper_dataset_id": PRIVATE, "private": PRIVATE,
        "counts": {"candidate_rows": 3, "cycle_rows": 2, "exactly_linked_candidates": 1, "unlinked_candidate_rows": 2},
        "coverage": {"captured_cycle_manifest": "b"*64, "continuation": {"run_id": number}},
        "days": {"2026-09-01": {"candidate_rows": 1}, "2026-12-04": {"candidate_rows": 2}, "INVALID": PRIVATE}}
    summary = json.dumps(body, separators=(",", ":"))
    digest = sha256(("REPORT_"+str(number)).encode()).hexdigest()
    db.execute("""INSERT INTO scalping_audit_runs(id,dataset,source_dev,source_inode,algorithm,release_sha,cutoff,
        candidate_upper,candidate_expected,cycle_upper,cycle_expected,candidate_cursor,cycle_cursor,
        candidate_scanned,cycle_scanned,stage,aggregates,manifest,cycle_table,candidate_table,processing_sha256)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (number, PRIVATE, meta.st_dev, meta.st_ino, retrospective.ALGORITHM, "a"*40, AT,
         3, 3, 2, 2, 3, 2, 3, 2, "DONE", "{}", "b"*64, 1, 1, "c"*64))
    db.execute("""INSERT INTO scalping_audit_publications(run_id,prepared_sha256,prepared_summary,prepared_at,
        published_sha256,published_summary,published_at,working_state) VALUES(?,?,?,?,?,?,?,?)""",
        (number, digest, summary, AT, digest, summary, AT, "RETAINED"))
    if rows:
        db.executemany("INSERT INTO scalping_audit_cycles VALUES(?,?,?,?,?)",
            [(number, key, AT, PRIVATE, "d"*64) for key in (1, 2)])
        db.execute("INSERT INTO scalping_audit_claims VALUES(?,?,?)", (number, PRIVATE, 1))
        db.executemany("INSERT INTO scalping_audit_evaluations VALUES(?,?,?,?,?,?)",
            [(number, PRIVATE+str(key), "2026-12-04", 1, 1, 0) for key in (1, 2, 3)])
        db.executemany("INSERT INTO scalping_audit_details VALUES(?,?,?,?,?)",
            [(number, key, stamp, PRIVATE, PRIVATE) for key, stamp in
             ((1, "2026-09-01T14:00:00+00:00"), (2, "2026-12-04T18:09:00+00:00"))])
    return {"file": {"state": "OBSERVED", "sha256": digest}, "data": probe.native_learning_report_state(body)}


@pytest.fixture
def journal(tmp_path):
    source = tmp_path/"paper.sqlite"
    with sqlite3.connect(source) as db:
        db.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER)")
        db.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
    path = artifact_root(source)/"reports"/DB_NAME
    path.parent.mkdir(parents=True)
    with sqlite3.connect(path) as db:
        db.executescript(retrospective._SCHEMA)
        report = add_run(db, source, 1, rows=True)
    return SimpleNamespace(source=source, path=path, report=report)


def test_fixed_existing_journal_is_read_only_bounded_and_preserves_only_typed_proof(journal, monkeypatch):
    before = (journal.path.stat().st_size, journal.path.stat().st_mtime_ns, set(journal.path.parent.iterdir()))
    real_connect, statements, connections = sqlite3.connect, [], []
    def connect(database, **options):
        connections.append((database, options))
        db = real_connect(database, **options)
        db.set_trace_callback(statements.append)
        return db
    monkeypatch.setattr(probe.sqlite3, "connect", connect)
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "OBSERVED" and result["read_mode"] == "CHECKPOINTED_IMMUTABLE_READ_ONLY"
    assert result["sampled_report"]["prepared_hash_matches"] is True
    assert result["sampled_report"]["published_hash_matches"] is True
    assert result["working_counts_complete"] and result["working_cohort_count"] == 1
    assert {name: row["total_rows"] for name, row in result["working_tables"].items()} == {
        "scalping_audit_cycles": 2, "scalping_audit_claims": 1, "scalping_audit_evaluations": 3, "scalping_audit_details": 2}
    row = result["journal"][0]
    assert row["dataset_sha256"] == sha256(PRIVATE.encode()).hexdigest() and row["source_coordinates_match"]
    assert row["case_clocks"]["minimum"] == "2026-09-01T14:00:00+00:00"
    assert row["case_clocks"]["maximum"] == "2026-12-04T18:09:00+00:00"
    assert row["prepared_summary"]["aggregate_days"] == {"state": "OBSERVED", "count": 2, "invalid_keys": 1,
        "minimum": "2026-09-01", "maximum": "2026-12-04"}
    assert PRIVATE not in json.dumps(result)
    assert all("mode=ro" in uri and options["uri"] and options["timeout"] == .15 for uri, options in connections)
    assert "PRAGMA query_only=ON" in statements and "BEGIN" in statements
    assert not any(sql.upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "VACUUM", "ATTACH")) for sql in statements)
    assert before == (journal.path.stat().st_size, journal.path.stat().st_mtime_ns, set(journal.path.parent.iterdir()))
    assert result["cross_file_atomic_snapshot"] is False and result["full_database_hash_computed"] is False
    assert len(json.dumps(result).encode()) <= 32768


def test_unpublished_or_mismatched_report_hash_is_never_promoted_to_a_match(journal):
    with sqlite3.connect(journal.path) as db:
        db.execute("UPDATE scalping_audit_publications SET published_sha256=NULL,published_summary=NULL,published_at=NULL")
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["sampled_report"]["prepared_hash_matches"] is True
    assert result["sampled_report"]["published_hash_matches"] is False
    assert result["journal"][0]["published_summary"]["state"] == "UNAVAILABLE"
    altered = journal.report | {"file": {"sha256": "f"*64}}
    assert probe.native_scalping_working_state(journal.source, altered)["sampled_report"]["prepared_hash_matches"] is False


def test_run_and_working_table_rosters_are_bounded_with_explicit_truncation(journal):
    with sqlite3.connect(journal.path) as db:
        for number in range(2, 11):
            add_run(db, journal.source, number, rows=True)
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "OBSERVED" and result["journal_truncated"]
    assert len(result["journal"]) == 8 and all(len(row["by_run"]) == 8 and row["truncated"] for row in result["working_tables"].values())
    assert result["working_cohort_count"] is None and result["working_cohort_count_lower_bound"] >= 9
    assert result["working_counts_complete"] is False
    assert result["sampled_report"]["journal_run_returned"] is False
    assert result["sampled_report"]["published_hash_matches"] is None


@pytest.mark.parametrize("damage", ["MISSING_FILE", "MISSING_TABLE", "OLD_SCHEMA", "WAL_WITHOUT_SHM"])
def test_absent_or_unsafe_journal_is_explicitly_unavailable(journal, damage):
    if damage == "MISSING_FILE":
        journal.path.unlink()
    elif damage == "MISSING_TABLE":
        with sqlite3.connect(journal.path) as db:
            db.execute("DROP TABLE scalping_audit_publications")
    elif damage == "OLD_SCHEMA":
        with sqlite3.connect(journal.path) as db:
            db.execute("ALTER TABLE scalping_audit_runs DROP COLUMN processing_sha256")
    else:
        Path(str(journal.path)+"-wal").write_bytes(b"not-checkpointed")
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "UNAVAILABLE" and result["reason"]
    assert "sampled_report" not in result and not result.get("working_counts_complete")
    if damage == "MISSING_TABLE":
        assert result["missing_tables"] == ["scalping_audit_publications"]


@pytest.mark.parametrize("alias", ["SYMLINK", "HARDLINK", "SIDECAR"])
def test_aliases_are_rejected_before_opening_learning_store(journal, alias):
    if alias == "SIDECAR":
        Path(str(journal.path)+"-shm").symlink_to(journal.source)
    else:
        original = journal.path.with_name("other.sqlite")
        journal.path.rename(original)
        if alias == "SYMLINK":
            journal.path.symlink_to(original)
        else:
            os.link(original, journal.path)
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "UNAVAILABLE"
    assert result["reason"] in {"NATIVE_SCALPING_WORKING_ALIAS", "NATIVE_SCALPING_WORKING_NOT_REGULAR"}


def test_live_wal_uses_existing_index_and_transaction_instead_of_ignoring_committed_wal(journal):
    with sqlite3.connect(journal.path) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("UPDATE scalping_audit_publications SET published_sha256=?", ("e"*64,))
        writer.commit()
        assert Path(str(journal.path)+"-wal").stat().st_size > 0
        result = probe.native_scalping_working_state(journal.source, journal.report)
        assert result["state"] == "OBSERVED" and result["read_mode"] == "READ_ONLY_WAL"
        assert result["journal"][0]["published_sha256"] == "e"*64
        assert result["sampled_report"]["published_hash_matches"] is False


def test_summary_and_case_clock_budgets_remain_explicit_without_exporting_payloads(journal):
    with sqlite3.connect(journal.path) as db:
        db.execute("UPDATE scalping_audit_publications SET prepared_summary=?", (PRIVATE*4000,))
        db.executemany("INSERT INTO scalping_audit_details VALUES(1,?,?,?,?)",
            ((number, AT, PRIVATE, PRIVATE) for number in range(3, 5002)))
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "OBSERVED"
    row = result["journal"][0]
    assert row["prepared_summary"]["state"] == "UNAVAILABLE"
    assert row["case_clocks"] == {"state": "UNAVAILABLE", "reason": "CASE_CLOCK_ROW_BUDGET", "count": 5001}
    assert PRIVATE not in json.dumps(result)


def test_actual_size_retained_roster_counts_and_five_thousand_case_clocks_fit_budget(journal):
    with sqlite3.connect(journal.path) as db:
        db.execute("DELETE FROM scalping_audit_evaluations")
        db.executemany("INSERT INTO scalping_audit_evaluations VALUES(1,?,'2026-12-04',0,1,0)",
            ((str(number),) for number in range(99332)))
        db.executemany("INSERT INTO scalping_audit_cycles VALUES(1,?,?,?,?)",
            ((number, AT, PRIVATE, "d"*64) for number in range(3, 870)))
        db.executemany("INSERT INTO scalping_audit_details VALUES(1,?,?,?,?)",
            ((number, AT, PRIVATE, PRIVATE) for number in range(3, 5001)))
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "OBSERVED" and result["working_counts_complete"]
    assert result["working_tables"]["scalping_audit_evaluations"]["total_rows"] == 99332
    assert result["working_tables"]["scalping_audit_cycles"]["total_rows"] == 869
    assert result["journal"][0]["case_clocks"]["count"] == 5000
    assert result["journal"][0]["case_clocks"]["valid_clocks"] == 5000


def test_oversized_scalar_metadata_is_capped_inside_sql_before_projection(journal):
    with sqlite3.connect(journal.path) as db:
        db.execute("UPDATE scalping_audit_runs SET dataset=?,algorithm=?,source_dev=?", (PRIVATE*200, PRIVATE*200, PRIVATE*200))
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "OBSERVED"
    assert result["journal"][0]["dataset_sha256"] is None
    assert result["journal"][0]["algorithm"] is None
    assert result["journal"][0]["source_coordinates_match"] is False
    assert PRIVATE not in json.dumps(result)


def test_sql_interrupt_is_unavailable_with_no_partial_complete_claim(journal, monkeypatch):
    real_connect = sqlite3.connect
    class Interrupted(sqlite3.Connection):
        def execute(self, sql, *args):
            if "GROUP BY run_id" in sql:
                error = sqlite3.OperationalError("private failure must not leave")
                error.sqlite_errorname = "SQLITE_INTERRUPT"
                raise error
            return super().execute(sql, *args)
    monkeypatch.setattr(probe.sqlite3, "connect", lambda *args, **options: real_connect(*args, factory=Interrupted, **options))
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "UNAVAILABLE" and result["reason"] == "NATIVE_SCALPING_WORKING_SQL_BUDGET"
    assert "working_tables" not in result and "private failure" not in json.dumps(result)


def test_total_sql_deadline_is_two_seconds_without_sleep_or_budget_extension(journal, monkeypatch):
    ticks = iter([0])
    monkeypatch.setattr(probe, "monotonic", lambda: next(ticks, 3))
    result = probe.native_scalping_working_state(journal.source, journal.report)
    assert result["state"] == "UNAVAILABLE" and result["reason"] == "NATIVE_SCALPING_WORKING_SQL_BUDGET"
    assert result["limits"]["sql_seconds"] == 2


def test_p7_phase_projection_exports_only_known_table_counts_states_and_missing_count():
    body = {"failure_phase": "PAPER_DECISIONS", "coverage": {"tables": {
        "paper_positions": {"state": "ALL_RETAINED_ROWS", "count": 145, "missing_columns": [PRIVATE, "other"], "private": PRIVATE},
        "paper_fills": {"state": PRIVATE+" unsafe", "count": True, "missing_columns": [PRIVATE]*129},
        "PRIVATE_UNKNOWN_TABLE": {"state": PRIVATE, "count": 999}}}}
    rows = probe.native_learning_report_state(body)["coverage"]["tables"]
    assert rows == {"paper_positions": {"state": "ALL_RETAINED_ROWS", "count": 145, "missing_columns_count": 2},
                    "paper_fills": {"state": None, "count": None, "missing_columns_count": None}}
    assert PRIVATE not in json.dumps(rows)
    assert probe.native_learning_report_state(body)["failure_phase"] == "PAPER_DECISIONS"
    assert probe.native_learning_report_state(body | {"failure_phase": PRIVATE+" free text"})["failure_phase"] is None

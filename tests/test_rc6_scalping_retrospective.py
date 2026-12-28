from datetime import datetime, timedelta, timezone
import json
from hashlib import sha256
from pathlib import Path
import sqlite3

import pytest

from be_paper_engine import PaperStore
import cf_intraday_scalping as scalping
import rc6_scalping_retrospective as retrospective


AT = datetime(2026, 12, 4, 18, 9, tzinfo=timezone.utc)
KEYS = [(symbol, "ACCIONES", "BYMA", "ARS", "A-24HS") for symbol in ("GGAL", "YPFD")]


def comparison(at):
    return {"intraday_cost_comparison": {"state": "SHADOW_COMPARISON", "entry_authority": False,
        "scope": "SAME_VISIBLE_LOT_AT_CURRENT_BOOK", "observed_at": scalping._stamp(at), "currency": "ARS",
        "quantity": "10", "buy_notional": "1000", "sell_notional": "990", "full_fees": "10",
        "intraday_fees": "6", "modeled_rebate": "4", "full_required_move_fraction": "0.02",
        "intraday_required_move_fraction": "0.015", "observed_range_fraction": "0.017",
        "full_range_above_cost": False, "intraday_range_above_cost": True}}


def setup(tmp_path, monkeypatch):
    source = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(source))
    store = PaperStore(source)
    scalping.init_schema(store)
    with store.connect() as connection:
        for index, key in enumerate(KEYS):
            connection.execute("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (scalping._stamp(AT), *key, "HOLD", "0.8", "100", "1", 15,
                 "ECONOMICS_BINDING_RANGE_BELOW_COST", json.dumps(comparison(AT))))
        detail = {"evaluated_at": scalping._stamp(AT), "evaluated": KEYS, "evaluated_count": 2,
                  "incomplete": True, "count_scope": "COMPLETED_EVALUATIONS_LOWER_BOUND"}
        connection.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,?,?)",
            (scalping._stamp(AT), scalping._stamp(AT + timedelta(seconds=1)), 2, json.dumps(detail)))
        old = AT - timedelta(days=1)
        connection.execute("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (scalping._stamp(old), *KEYS[0], "HOLD", "0.8", "100", "1", 15, "OLD_SAMPLE", "{}"))
        connection.execute("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,0,?)",
            (scalping._stamp(old), scalping._stamp(old + timedelta(seconds=1)),
             json.dumps({"reason": "IOL_SCALPING_SAMPLE_READ_UNAVAILABLE", "evaluated_count": 0})))
    return store


def test_retrospective_separates_exact_committed_counts_from_legacy_unknown_gaps(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    report = retrospective.materialize(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports")
    assert report["state"] == "OBSERVED" and report["coverage"]["all_retained_rows_scanned"]
    assert report["counts"]["candidate_rows"] == 3
    assert report["counts"]["reported_cycle_evaluations"] == report["counts"]["exactly_linked_candidates"] == 2
    assert report["counts"]["unlinked_candidate_rows"] == 1
    assert report["issues"]["LEGACY_FAILURE_CYCLES_UNRESOLVED"] == 1
    assert report["issues"]["CYCLE_EVALUATION_CLOCK_OR_KEYS_UNRECORDED"] == 1
    body = json.loads(open(report["path"]).read())
    assert body["days"]["2026-12-03"]["candidate_rows"] == 1
    assert body["days"]["2026-12-04"]["reported_cycle_evaluations"] == 2
    compared = [row for row in body["candidate_records"] if row["cost_comparison"]]
    assert len(compared) == 2 and all(row["cost_comparison"]["quantity"] == "10" for row in compared)
    assert all(row["cost_comparison"]["rebate_changes_range_screen"] for row in compared)
    assert all(row["cost_comparison"]["realized_pnl"] is None for row in compared)
    assert body["cost_comparison_by_day_currency"] == [{"day": "2026-12-04", "currency": "ARS",
        "comparable_candidates": 2, "full_range_above_cost": 0, "intraday_range_above_cost": 2,
        "rebate_changes_range_screen": 2}]
    with store.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM scalping_candidates").fetchone()[0] == 3
        assert connection.execute("SELECT COUNT(*) FROM intraday_scalping_iol_cycles").fetchone()[0] == 2
        assert connection.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def test_retrospective_row_budget_publishes_partial_scope_instead_of_total_counts(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    result = retrospective.materialize(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports")
    assert result["state"] == "PARTIAL" and not result["coverage"]["all_retained_rows_scanned"]
    assert result["coverage"]["scanned_rows"] == 2
    assert result["coverage"]["count_scope"] == "SCANNED_ROWS_LOWER_BOUND"
    assert result["issues"]["ROW_OR_TIME_BUDGET"] == 1


def test_cost_diagnostic_with_different_clock_is_unavailable_without_changing_candidate(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as connection:
        connection.execute("UPDATE scalping_candidates SET economics_json=? WHERE symbol='YPFD'",
                           (json.dumps(comparison(AT + timedelta(seconds=1))),))
    result = retrospective.materialize(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports")
    assert result["counts"]["comparable_candidate_rows"] == 1
    assert result["issues"]["COMPARISON_INVALID_OR_OVERSIZE"] == 1
    assert result["counts"]["exactly_linked_candidates"] == 2


def body(result):
    return json.loads(Path(result["path"]).read_text())


def materialize(store, root, **kwargs):
    return retrospective.materialize(db_path=store.path, at=AT + timedelta(minutes=1), root=root, **kwargs)


REJECTED_KEY = ("GGAL", "ACCIONES", "BYMA", "USD", "A-24HS")
MISSING_KEY = ("AAPL", "CEDEARS", "BYMA", "ARS", "A-24HS")


def census_receipt(at, *, prioritized=True):
    cases = [{"identity": list(key), "result": "EVALUATED"} for key in KEYS]
    cases.extend([
        {"identity": list(REJECTED_KEY), "result": "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE",
         "source": "IOL_REST_TRADE_SAMPLE", "local_trade_at": scalping._stamp(at - timedelta(seconds=2))},
        {"identity": list(MISSING_KEY), "result": "NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY",
         "source": None, "local_trade_at": None},
    ])
    return {"evaluated_at": scalping._stamp(at), "evaluated": [list(key) for key in KEYS],
            "evaluated_count": len(KEYS), "incomplete": False, "variant_results": cases,
            "prioritized_count": len(cases) if prioritized else None,
            "observed": [case["identity"] for case in (cases[:-1] if prioritized else cases)]}


def add_census_receipt(store, at, detail, *, replace=False):
    sql = "INSERT OR REPLACE" if replace else "INSERT"
    with store.connect() as db:
        return db.execute(f"{sql} INTO intraday_scalping_iol_cycles VALUES(?,?,?,?)",
            (scalping._stamp(at), scalping._stamp(at + timedelta(seconds=1)), len(KEYS),
             json.dumps(detail))).lastrowid


def test_census_exports_exact_rejections_and_keeps_evaluated_holds(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    rowid = add_census_receipt(store, AT, census_receipt(AT), replace=True)
    report = body(materialize(store, tmp_path / "reports"))
    census = report["pre_evaluation_census"]
    assert census["motor"] == "SCALPING"
    day = census["by_art_day"]["2026-12-04"]
    assert day["state"] == "COMPLETE" and day["excluded_total"] == 2
    assert day["assessed"] == 4 and day["evaluation_claims"] == 2
    assert day["excluded_by_family_and_reason"] == {
        "ACCIONES": {"IOL_CATALOG_IDENTITY_NOT_ELIGIBLE": 1},
        "CEDEARS": {"NO_LOCAL_RECEIPT_FOR_EXACT_IDENTITY": 1},
    }
    assert census["state"] == "PARTIAL" and census["excluded_total"] is None
    assert census["by_art_day"]["2026-12-03"]["gaps"] == {"VARIANT_RESULTS_MISSING": 1}
    assert report["counts"]["exactly_linked_candidates"] == 2
    assert all(row["action"] == "HOLD" for row in report["candidate_records"])
    cycle = next(row for row in report["cycle_records"] if row["source_rowid"] == rowid)
    assert len(cycle["source_sha256"]) == 64
    exclusions = {tuple(row["identity"]): row for row in cycle["pre_evaluation_exclusions"]}
    assert set(exclusions) == {REJECTED_KEY, MISSING_KEY}
    assert exclusions[REJECTED_KEY] == {
        "identity": list(REJECTED_KEY), "at": scalping._stamp(AT), "stage": "PRE_EVALUATION",
        "reason": "IOL_CATALOG_IDENTITY_NOT_ELIGIBLE", "data_source": "IOL_REST_TRADE_SAMPLE",
        "local_trade_at": scalping._stamp(AT - timedelta(seconds=2)),
    }
    assert exclusions[MISSING_KEY]["data_source"] is None and exclusions[MISSING_KEY]["local_trade_at"] is None


@pytest.mark.parametrize("gap", ["incomplete", "count", "duplicate", "legacy", "clock", "payload"])
def test_census_keeps_partial_data_out_of_certified_totals(tmp_path, monkeypatch, gap):
    store = setup(tmp_path, monkeypatch)
    add_census_receipt(store, AT, census_receipt(AT), replace=True)
    at = AT + timedelta(seconds=10)
    detail = census_receipt(at)
    if gap == "incomplete":
        detail["incomplete"] = True
    elif gap == "count":
        detail["prioritized_count"] += 1
    elif gap == "duplicate":
        detail["variant_results"][-1]["identity"] = list(REJECTED_KEY)
    elif gap == "legacy":
        del detail["variant_results"]
    elif gap == "clock":
        detail["evaluated_at"] = scalping._stamp(at + timedelta(seconds=2))
    else:
        detail["ignored"] = "X" * retrospective.MAX_CELL
    add_census_receipt(store, at, detail)
    day = body(materialize(store, tmp_path / "reports"))["pre_evaluation_census"]["by_art_day"]["2026-12-04"]
    assert day["state"] == "PARTIAL" and day["excluded_total"] is None
    assert day["excluded_observed"] == 2 and day["cycles_reconciled"] == 1
    assert sum(day["gaps"].values()) == 1


def test_census_totals_include_repeated_keys_and_survive_detail_budget(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    add_census_receipt(store, AT, census_receipt(AT), replace=True)
    at = AT + timedelta(seconds=10)
    add_census_receipt(store, at, census_receipt(at, prioritized=False))
    monkeypatch.setattr(retrospective, "MAX_DETAIL", 1)
    report = body(materialize(store, tmp_path / "reports"))
    day = report["pre_evaluation_census"]["by_art_day"]["2026-12-04"]
    assert day["state"] == "COMPLETE" and day["excluded_total"] == 4
    assert day["excluded_by_family_and_reason"]["ACCIONES"]["IOL_CATALOG_IDENTITY_NOT_ELIGIBLE"] == 2
    assert day["exclusion_rows_exported"] == day["exclusion_rows_omitted"] == 2
    assert report["coverage"]["detail_truncated"]


def test_close_census_publishes_once_with_the_remaining_close_budget(tmp_path, monkeypatch):
    from types import SimpleNamespace

    store = setup(tmp_path, monkeypatch)
    add_census_receipt(store, AT, census_receipt(AT), replace=True)
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(retrospective, "time", clock)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 1)
    original = retrospective._report
    report_stages = []

    def slow_final_report(out, run, aggregate, at, reason):
        report_stages.append(run["stage"])
        if run["stage"] == "DONE":
            clock.now += retrospective.MAX_SECONDS + 1
        return original(out, run, aggregate, at, reason)

    monkeypatch.setattr(retrospective, "_report", slow_final_report)
    receipt = retrospective.materialize_until_complete(
        at=AT + timedelta(minutes=1), db_path=store.path, root=tmp_path / "reports")
    report = body(receipt)
    assert receipt["state"] == "OBSERVED" and report_stages == ["DONE"]
    assert report["pre_evaluation_census"]["by_art_day"]["2026-12-04"]["excluded_total"] == 2
    assert report["coverage"]["maximum_rows_per_chunk"] == 1
    assert report["coverage"]["maximum_seconds"] == retrospective.MAX_SECONDS


def test_close_resumes_the_completed_274_projection_after_publication_timeout(tmp_path, monkeypatch):
    prior_sha = "707b023f865c62b53d9b630a78f5beefe381000ad3aab068632e17c1cbc0f4ee"
    current_sha = "f" * 64
    store = setup(tmp_path, monkeypatch)
    add_census_receipt(store, AT, census_receipt(AT), replace=True)
    root = tmp_path / "reports"
    original = retrospective._publish_report

    def interrupted(*args):
        raise OSError("publication interrupted after preparing digest")

    monkeypatch.setattr(retrospective, "_publish_report", interrupted)
    monkeypatch.setattr(retrospective, "PROCESSING_SHA256", prior_sha)
    monkeypatch.setenv("POROTA_BUILD_SHA", "274")
    with pytest.raises(OSError, match="publication interrupted"):
        materialize(store, root)
    with sqlite3.connect(root / retrospective.DB_NAME) as journal:
        run_id, stage, prepared, published = journal.execute("""SELECT r.id,r.stage,p.prepared_sha256,p.published_sha256
            FROM scalping_audit_runs r JOIN scalping_audit_publications p ON p.run_id=r.id""").fetchone()
        assert stage == "DONE" and prepared and published is None

    monkeypatch.setattr(retrospective, "_publish_report", original)
    monkeypatch.setattr(retrospective, "PROCESSING_SHA256", current_sha)
    monkeypatch.setenv("POROTA_BUILD_SHA", "275")
    monkeypatch.setattr(retrospective, "_cycle", lambda *args: pytest.fail("the complete census was rescanned"))
    result = retrospective.materialize_until_complete(at=AT + timedelta(minutes=1), db_path=store.path, root=root)
    report = body(result)
    assert report["coverage"]["continuation"]["run_id"] == run_id
    assert report["capture_release_sha"] == "274" and report["release_sha"] == "275"
    assert report["processing_module_sha256"] == prior_sha
    assert report["publication_module_sha256"] == current_sha
    assert report["pre_evaluation_census"]["by_art_day"]["2026-12-04"]["excluded_total"] == 2
    assert sha256(Path(result["path"]).read_bytes()).hexdigest() == result["sha256"]


def assert_accounted(report):
    accounting = report["coverage"]["row_accounting"]
    assert accounting["candidate_source_rows_visited"] == accounting["candidate_source_rows_accounted"]
    assert accounting["cycle_source_rows_visited"] == accounting["cycle_source_rows_accounted"]
    if report["coverage"]["all_retained_rows_scanned"]:
        assert accounting["candidate_linkage_partition"] == report["counts"]["candidate_rows"]


def append_candidate(store, number):
    with store.connect() as db:
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,settlement,
            action,score,price,volume,points,reason,economics_json)
            SELECT ?,symbol,asset_class,market,currency,settlement,action,score,price,volume,points,reason,economics_json
            FROM scalping_candidates ORDER BY id LIMIT 1""", (scalping._stamp(AT + timedelta(seconds=10 * number)),))


def working_run_ids(db):
    return {row[0] for table in ("cycles", "claims", "evaluations", "details")
            for row in db.execute(f"SELECT DISTINCT run_id FROM scalping_audit_{table}")}


def test_keep_exact_time_and_id_top_k_without_serializing_dropped_details(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        for i, n in enumerate((1, 5, 3, 2, 5, 4, 5, 1)):
            db.execute("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (scalping._stamp(AT + timedelta(seconds=n)), f"SYN{i}", *KEYS[0][1:],
                        "HOLD", "0.8", "100", "1", 15, "SCORE_BELOW", "{}"))
    monkeypatch.setattr(retrospective, "MAX_DETAIL", 2)
    monkeypatch.setattr(retrospective, "BATCH", 2)
    encoded = []
    original = retrospective._encode

    def traced(item):
        if isinstance(item, dict) and "cycle_attempts" in item and "linkage_state" not in item:
            encoded.append(item["id"])
        return original(item)

    monkeypatch.setattr(retrospective, "_encode", traced)
    report = body(materialize(store, tmp_path / "reports"))
    assert report["state"] == "OBSERVED"
    assert report["counts"]["candidate_rows"] == 11
    assert report["counts"]["exactly_linked_candidates"] == 2
    assert report["counts"]["comparable_candidate_rows"] == 2
    assert sorted(r["id"] for r in report["candidate_records"]) == [8, 10]
    assert sorted(encoded) == [8, 10]
    assert_accounted(report)


def test_interrupted_detail_write_never_advances_checkpoint(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"

    def interrupt(*args):
        exc = sqlite3.OperationalError("interrupted")
        exc.sqlite_errorname = "SQLITE_INTERRUPT"
        raise exc

    with monkeypatch.context() as broken:
        broken.setattr(retrospective, "_trim_details", interrupt)
        with pytest.raises(ValueError, match="DETAIL_COMMIT_FAILED"):
            materialize(store, root)
    with sqlite3.connect(root / retrospective.DB_NAME) as db:
        assert not working_run_ids(db)
        assert not db.execute("SELECT id FROM scalping_audit_runs WHERE candidate_scanned>0").fetchall()
    report = body(materialize(store, root))
    assert report["counts"]["candidate_rows"] == len(report["candidate_records"]) == 3
    assert_accounted(report)


def test_bounded_chunks_resume_cycle_first_and_do_not_repeat_oldest_prefix(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    root = tmp_path / "reports"
    first = body(materialize(store, root))
    assert first["counts"]["cycle_rows"] == 2 and first["counts"]["candidate_rows"] == 0
    assert first["coverage"]["cycle_capture_complete"]
    assert first["coverage"]["continuation"]["stage"] == "CANDIDATES"
    second = body(materialize(store, root))
    assert second["counts"]["candidate_rows"] == 2
    assert not second["coverage"]["candidate_linkage_finalized"]
    assert second["counts"]["candidate_linkage_not_assessed"] == 2
    assert second["counts"]["unlinked_candidate_rows"] == 0
    assert all(row["linkage_state"] == "NOT_ASSESSED" for row in second["candidate_records"])
    final = body(materialize(store, root))
    assert final["state"] == "OBSERVED" and final["counts"]["candidate_rows"] == 3
    assert final["counts"]["exactly_linked_candidates"] == 2 and final["counts"]["unlinked_candidate_rows"] == 1
    assert final["coverage"]["continuation"]["run_id"] == first["coverage"]["continuation"]["run_id"]
    repeated = body(materialize(store, root))
    assert repeated["counts"] == final["counts"] and repeated["days"] == final["days"]
    assert repeated["coverage"]["continuation"] == final["coverage"]["continuation"]
    assert all(report["coverage"]["maximum_rows_per_chunk"] == 2 for report in (first, second, final))
    for report in (first, second, final, repeated):
        assert_accounted(report)


def test_same_instant_with_different_iso_offsets_is_ambiguous_without_losing_source_row(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        source = db.execute("SELECT * FROM scalping_candidates WHERE symbol='GGAL' ORDER BY id LIMIT 1").fetchone()
        alternate = source["evaluated_at"].replace("+00:00", "Z")
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,settlement,
            action,score,price,volume,points,reason,economics_json)
            SELECT ?,symbol,asset_class,market,currency,settlement,action,score,price,volume,points,reason,economics_json
            FROM scalping_candidates WHERE id=?""", (alternate, source["id"]))
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    result = retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports")
    report = body(result)
    assert report["counts"]["candidate_rows"] == 4
    assert report["counts"]["exactly_linked_candidates"] == 1
    assert report["counts"]["ambiguous_cycle_claims"] == 2
    assert report["counts"]["unlinked_candidate_rows"] == 1
    assert report["issues"]["CANONICAL_DUPLICATE_CANDIDATE_ROWS"] == 2
    assert len(report["candidate_records"]) == 4
    assert {row["linkage_state"] for row in report["candidate_records"] if row["identity"][0] == "GGAL" and row["day"] == "2026-12-04"} == {"AMBIGUOUS"}
    assert_accounted(report)


def test_duplicate_canonical_candidates_without_cycle_claims_are_also_explicitly_ambiguous(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        source = db.execute("SELECT * FROM scalping_candidates WHERE id=3").fetchone()
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,settlement,
            action,score,price,volume,points,reason,economics_json)
            SELECT ?,symbol,asset_class,market,currency,settlement,action,score,price,volume,points,reason,economics_json
            FROM scalping_candidates WHERE id=3""", (source["evaluated_at"].replace("+00:00", "Z"),))
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    report = body(retrospective.materialize_until_complete(
        db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports"))
    assert report["counts"]["candidate_rows"] == 4
    assert report["counts"]["exactly_linked_candidates"] == 2
    assert report["counts"]["ambiguous_cycle_claims"] == 2
    assert report["counts"]["unlinked_candidate_rows"] == 0
    assert report["issues"]["CANONICAL_DUPLICATE_CANDIDATE_ROWS"] == 2
    assert all(row["linkage_state"] == "AMBIGUOUS" for row in report["candidate_records"] if row["id"] in {3, 4})
    assert_accounted(report)


def test_linked_candidate_day_uses_evaluation_clock_when_cycle_crosses_art_midnight(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    evaluated = datetime(2026, 12, 4, 3, 0, 1, tzinfo=timezone.utc)
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
        db.execute("UPDATE scalping_candidates SET evaluated_at=? WHERE id IN (1,2)", (scalping._stamp(evaluated),))
        db.execute("""INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,2,?)""",
            (scalping._stamp(evaluated - timedelta(seconds=2)), scalping._stamp(evaluated + timedelta(seconds=1)),
             json.dumps({"evaluated_at": scalping._stamp(evaluated), "evaluated": KEYS, "evaluated_count": 2})))
    report = body(materialize(store, tmp_path / "reports"))
    assert report["days"]["2026-12-04"]["exactly_linked_candidates"] == 2
    assert report["days"]["2026-12-04"]["unlinked_candidate_rows"] == 0
    assert report["days"]["2026-12-03"]["unlinked_candidate_rows"] == 1
    assert_accounted(report)


def test_captured_cycle_claims_survive_postcut_retention_without_restarting_candidate_progress(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    root = tmp_path / "reports"
    first = body(materialize(store, root))
    manifest = first["coverage"]["captured_cycle_manifest"]
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
    result = retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=1), root=root)
    report = body(result)
    assert report["state"] == "OBSERVED" and report["counts"]["exactly_linked_candidates"] == 2
    assert report["coverage"]["captured_cycle_manifest"] == manifest
    assert report["coverage"]["cycle_source_rows"] == report["coverage"]["cycle_rows_scanned"] == 2
    assert_accounted(report)


def test_append_after_frozen_upper_id_is_deferred_to_a_new_cohort(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    root = tmp_path / "reports"
    first = body(materialize(store, root))
    with store.connect() as db:
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,settlement,
            action,score,price,volume,points,reason,economics_json)
            SELECT ?,symbol,asset_class,market,currency,settlement,action,score,price,volume,points,reason,economics_json
            FROM scalping_candidates ORDER BY id LIMIT 1""", (scalping._stamp(AT + timedelta(seconds=10)),))
    old = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=1), root=root))
    assert old["counts"]["candidate_rows"] == 3 and old["coverage"]["candidate_upper_id"] == 3
    new = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    assert new["counts"]["candidate_rows"] == 4 and new["coverage"]["candidate_upper_id"] == 4
    assert new["coverage"]["continuation"]["run_id"] != first["coverage"]["continuation"]["run_id"]
    assert old["source_cutoff_at"] < new["source_cutoff_at"]
    assert_accounted(old)
    assert_accounted(new)


def test_later_wallclock_wrapper_resumes_frozen_cohort_before_new_source_revision(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    root = tmp_path / "reports"
    first_at = AT + timedelta(minutes=1)
    first = body(retrospective.materialize_until_complete(
        db_path=store.path, at=first_at, root=root, budget_seconds=5))
    assert first["state"] == "PARTIAL"
    assert first["coverage"]["cycle_capture_complete"]
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
        db.execute("""INSERT INTO scalping_candidates(evaluated_at,symbol,asset_class,market,currency,settlement,
            action,score,price,volume,points,reason,economics_json)
            SELECT ?,symbol,asset_class,market,currency,settlement,action,score,price,volume,points,reason,economics_json
            FROM scalping_candidates ORDER BY id LIMIT 1""", (scalping._stamp(first_at + timedelta(seconds=10)),))
    later_at = first_at + timedelta(minutes=1)
    resumed = body(retrospective.materialize_until_complete(db_path=store.path, at=later_at, root=root))
    assert resumed["state"] == "OBSERVED"
    assert resumed["source_cutoff_at"] == first["source_cutoff_at"]
    assert resumed["known_at"] == retrospective._clock(later_at)
    assert resumed["coverage"]["continuation"]["run_id"] == first["coverage"]["continuation"]["run_id"]
    assert resumed["coverage"]["candidate_upper_id"] == 3
    assert resumed["counts"]["candidate_rows"] == 3
    assert resumed["counts"]["exactly_linked_candidates"] == 2
    assert resumed["coverage"]["captured_cycle_manifest"] == first["coverage"]["captured_cycle_manifest"]
    revised = body(retrospective.materialize_until_complete(
        db_path=store.path, at=later_at + timedelta(minutes=1), root=root))
    assert revised["coverage"]["continuation"]["run_id"] != resumed["coverage"]["continuation"]["run_id"]
    assert revised["coverage"]["candidate_upper_id"] == 4
    assert revised["counts"]["candidate_rows"] == 4
    assert revised["source_cutoff_at"] > resumed["source_cutoff_at"]
    for report in (first, resumed, revised):
        assert_accounted(report)


def test_deleted_unread_candidate_prevents_false_completion(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    root = tmp_path / "reports"
    first = materialize(store, root)
    with store.connect() as db:
        db.execute("DELETE FROM scalping_candidates WHERE id=3")
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_CANDIDATE_COHORT_CHANGED"):
        materialize(store, root)
    assert body(first)["state"] == "PARTIAL"


def test_resume_rechecks_paper_guard_and_does_not_reclassify_invalid_or_future_rows(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        db.execute("UPDATE scalping_candidates SET currency=? WHERE id=1", ("X" * 81,))
        db.execute("UPDATE scalping_candidates SET evaluated_at=? WHERE id=2", (scalping._stamp(AT + timedelta(days=1)),))
        db.execute("UPDATE scalping_candidates SET evaluated_at='bad-clock' WHERE id=3")
        db.execute("UPDATE intraday_scalping_iol_cycles SET completed_at='bad-clock' WHERE evaluated_count=0")
    report = body(materialize(store, tmp_path / "reports"))
    assert report["counts"]["invalid_candidate_identity_rows"] == 1
    assert report["counts"]["future_candidate_rows_excluded"] == 1
    assert report["counts"]["invalid_candidate_clock_rows"] == 1
    assert report["counts"]["invalid_cycle_rows"] == 1
    assert_accounted(report)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED"):
        materialize(store, tmp_path / "reports")


def test_missing_cycle_table_never_calls_candidates_unlinked_or_complete(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    with store.connect() as db:
        db.execute("DROP TABLE intraday_scalping_iol_cycles")
    report = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports"))
    assert report["state"] == "PARTIAL" and not report["coverage"]["continuation"]["resumable"]
    assert report["counts"]["candidate_linkage_not_assessed"] == 3
    assert report["counts"]["unlinked_candidate_rows"] == 0
    assert not report["coverage"]["candidate_linkage_finalized"]
    assert_accounted(report)


def test_more_than_actual_global_limit_is_drained_and_recent_cases_are_kept(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    old = AT - timedelta(days=60)
    with store.connect() as db:
        db.executemany("INSERT INTO scalping_candidates VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ((scalping._stamp(old + timedelta(microseconds=i)), *KEYS[0], "HOLD", "0.8", "100", "1", 15,
              "OLD_RETAINED_SAMPLE", "{}") for i in range(retrospective.MAX_ROWS + 3)))
    report = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=1), root=tmp_path / "reports"))
    assert report["state"] == "OBSERVED" and report["counts"]["candidate_rows"] == retrospective.MAX_ROWS + 6
    assert report["coverage"]["scanned_rows"] == retrospective.MAX_ROWS + 8
    assert report["coverage"]["maximum_rows_per_chunk"] == 50000
    assert report["coverage"]["maximum_seconds"] == 5
    assert report["counts"]["exactly_linked_candidates"] == 2
    assert len(report["candidate_records"]) <= retrospective.MAX_DETAIL
    assert {row["identity"][0] for row in report["candidate_records"] if row["day"] == "2026-12-04"} == {"GGAL", "YPFD"}
    assert_accounted(report)
    append_candidate(store, 1)
    next_report = body(retrospective.materialize_until_complete(
        db_path=store.path, at=AT + timedelta(minutes=2), root=tmp_path / "reports"))
    assert next_report["state"] == "OBSERVED"
    assert next_report["counts"]["candidate_rows"] == retrospective.MAX_ROWS + 7
    with sqlite3.connect(tmp_path / "reports" / "counterfactual_learning.sqlite") as db:
        assert working_run_ids(db) == {next_report["coverage"]["continuation"]["run_id"]}
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_runs").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_publications WHERE published_sha256 IS NOT NULL").fetchone()[0] == 2
    assert_accounted(next_report)


@pytest.mark.parametrize("budget", [0, 1, -1, 46, True, float("nan"), float("inf")])
def test_completion_budget_is_bounded(budget):
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_COMPLETION_BUDGET_INVALID"):
        retrospective.materialize_until_complete(at=AT, budget_seconds=budget)


def test_retention_of_unread_cycle_is_a_gap_not_a_complete_cohort(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 1)
    root = tmp_path / "reports"
    first = body(materialize(store, root))
    assert first["coverage"]["continuation"]["stage"] == "CYCLES"
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles WHERE rowid=2")
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED"):
        materialize(store, root)
    assert first["state"] == "PARTIAL"


def test_checkpoint_contains_only_claims_aggregates_and_derived_cases_not_source_features(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    private = "SOURCE_FEATURE_MUST_NOT_BE_COPIED_" + "x" * 1000
    with store.connect() as db:
        db.execute("UPDATE scalping_candidates SET economics_json=? WHERE id=3", (json.dumps({"unused_raw_feature": private}),))
    root = tmp_path / "reports"
    report = body(materialize(store, root))
    assert report["state"] == "OBSERVED"
    checkpoint = root / "counterfactual_learning.sqlite"
    with sqlite3.connect(checkpoint) as db:
        records = db.execute("SELECT record FROM scalping_audit_details").fetchall()
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "scalping_candidates" not in tables
        assert private not in json.dumps(records)
    assert private not in json.dumps(report)
    assert private.encode() not in checkpoint.read_bytes()


def test_candidate_cycle_reference_details_are_bounded_while_claim_counts_are_exact(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    extra = retrospective.MAX_CYCLE_LINK_DETAIL + 1
    with store.connect() as db:
        detail = json.dumps({"evaluated_at": scalping._stamp(AT), "evaluated": KEYS, "evaluated_count": 2})
        db.executemany("INSERT INTO intraday_scalping_iol_cycles VALUES(?,?,2,?)",
            ((scalping._stamp(AT - timedelta(microseconds=i + 1)), scalping._stamp(AT + timedelta(seconds=1)), detail)
             for i in range(extra)))
    report = body(materialize(store, tmp_path / "reports"))
    linked = [row for row in report["candidate_records"] if row["day"] == "2026-12-04"]
    assert report["counts"]["ambiguous_cycle_claims"] == 2
    assert all(row["cycle_attempt_count"] == extra + 1 for row in linked)
    assert all(len(row["cycle_attempts"]) == retrospective.MAX_CYCLE_LINK_DETAIL for row in linked)
    assert all(row["cycle_attempts_truncated"] for row in linked)
    assert_accounted(report)


def test_detail_byte_budget_includes_expanded_linkage_metadata(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    materialize(store, root)
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        raw = db.execute("SELECT record FROM scalping_audit_details ORDER BY evaluated_at DESC,source_id DESC LIMIT 1").fetchone()[0]
    monkeypatch.setattr(retrospective, "DETAIL_BYTES", len(raw.encode()))
    report = body(materialize(store, root))
    assert report["candidate_records"] == []
    assert report["coverage"]["detail_truncated"]
    actual_bytes = sum(len(retrospective._encode(row).encode()) for row in report["candidate_records"] + report["cycle_records"])
    assert report["coverage"]["detail_bytes"] == actual_bytes
    assert actual_bytes <= 2 * retrospective.DETAIL_BYTES


def test_busy_checkpoint_lock_does_not_change_report_or_counts(tmp_path, monkeypatch):
    import fcntl
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    result = materialize(store, root)
    before = Path(result["path"]).read_bytes()
    with (root / ".scalping-retrospective.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_BUSY"):
            materialize(store, root)
    assert Path(result["path"]).read_bytes() == before


def test_expired_chunk_checkpoints_progress_and_next_call_resumes(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    original = retrospective._candidate
    def interrupt_after_one(out, run, row, aggregate):
        if run["candidate_scanned"] == 1:
            error = sqlite3.OperationalError("interrupted")
            error.sqlite_errorname = "SQLITE_INTERRUPT"
            raise error
        return original(out, run, row, aggregate)
    monkeypatch.setattr(retrospective, "_candidate", interrupt_after_one)
    first = body(materialize(store, root))
    assert first["coverage"]["candidate_rows_scanned"] == 1
    assert first["issues"]["TIME_BUDGET"] == 1
    monkeypatch.setattr(retrospective, "_candidate", original)
    final = body(materialize(store, root))
    assert final["state"] == "OBSERVED" and final["counts"]["candidate_rows"] == 3
    assert_accounted(first)
    assert_accounted(final)


def test_completed_revisions_keep_one_working_cohort_and_all_historical_aggregates(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    # Historical counterfactual tables come from their actual owner, not
    # incidental initialization by the factual Scalping report.
    from rc6_counterfactual_close import _writer as cf_writer
    cf_writer(root / retrospective.DB_NAME).close()
    reports = []
    for number in range(4):
        if number:
            append_candidate(store, number)
        report = body(retrospective.materialize_until_complete(
            db_path=store.path, at=AT + timedelta(minutes=number + 1), root=root))
        reports.append(report)
        with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
            current = report["coverage"]["continuation"]["run_id"]
            assert working_run_ids(db) == {current}
            assert db.execute("SELECT COUNT(*) FROM scalping_audit_runs").fetchone()[0] == number + 1
            assert db.execute("SELECT COUNT(*) FROM scalping_audit_publications WHERE working_state='RETAINED'").fetchone()[0] == 1
            if number == 0:
                db.execute("INSERT INTO attempts VALUES(1,'CF_SENTINEL','unchanged','KEEP')")
            else:
                assert db.execute("SELECT * FROM attempts").fetchall() == [(1, "CF_SENTINEL", "unchanged", "KEEP")]
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        for report, row in zip(reports, db.execute("""SELECT r.aggregates,r.manifest,p.prepared_sha256,p.published_sha256,
                p.published_summary FROM scalping_audit_runs r JOIN scalping_audit_publications p ON p.run_id=r.id ORDER BY r.id""")):
            assert json.loads(row[0])["counts"]["candidate_rows"] == report["counts"]["candidate_rows"]
            assert row[1] == report["coverage"]["captured_cycle_manifest"]
            assert row[2] == row[3] == sha256(retrospective._encode(report).encode()).hexdigest()
            archived = json.loads(row[4])
            assert archived["counts"] == report["counts"] and archived["days"] == report["days"]
            assert "candidate_records" not in archived and "cycle_records" not in archived
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM scalping_candidates").fetchone()[0] == 6
        assert db.execute("SELECT COUNT(*) FROM intraday_scalping_iol_cycles").fetchone()[0] == 2
        assert db.execute("SELECT real_orders_sent FROM observer_state WHERE id=1").fetchone()[0] == 0


def test_partial_revision_keeps_only_current_and_last_published_complete_working_cohort(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    previous = body(materialize(store, root))
    append_candidate(store, 1)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 1)
    current = body(materialize(store, root))
    previous_id, current_id = [report["coverage"]["continuation"]["run_id"] for report in (previous, current)]
    assert current["state"] == "PARTIAL"
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert working_run_ids(db) == {previous_id, current_id}
    final = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert working_run_ids(db) == {current_id}
        assert db.execute("SELECT working_state FROM scalping_audit_publications WHERE run_id=?", (previous_id,)).fetchone()[0] == "COMPACTED"
    assert final["counts"]["candidate_rows"] == 4


def test_cross_release_resume_requires_same_processing_module_hash(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 2)
    monkeypatch.setenv("POROTA_BUILD_SHA", "capture-release")
    root = tmp_path / "reports"
    first = body(materialize(store, root))
    monkeypatch.setenv("POROTA_BUILD_SHA", "publisher-release")
    resumed = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    assert resumed["coverage"]["continuation"]["run_id"] == first["coverage"]["continuation"]["run_id"]
    assert resumed["capture_release_sha"] == "capture-release"
    assert resumed["release_sha"] == "publisher-release"
    assert resumed["processing_module_sha256"] == first["processing_module_sha256"]
    monkeypatch.setattr(retrospective, "PROCESSING_SHA256", "different-processing-module-hash")
    changed = body(materialize(store, root))
    assert changed["coverage"]["continuation"]["run_id"] != resumed["coverage"]["continuation"]["run_id"]
    assert changed["processing_module_sha256"] != resumed["processing_module_sha256"]


@pytest.mark.parametrize("failure_point", ["BEFORE_REPLACE", "AFTER_DURABLE_REPLACE"])
def test_publication_failure_preserves_history_and_resumes_prepared_cohort(tmp_path, monkeypatch, failure_point):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    old_result = materialize(store, root)
    old = body(old_result)
    append_candidate(store, 1)
    hook = "_publish_report" if failure_point == "BEFORE_REPLACE" else "_confirm_publication"
    original = getattr(retrospective, hook)
    def fail(*args):
        raise OSError("simulated publication crash")
    monkeypatch.setattr(retrospective, hook, fail)
    with pytest.raises(OSError, match="simulated publication crash"):
        materialize(store, root)
    visible = body(old_result)
    assert visible["counts"]["candidate_rows"] == (3 if failure_point == "BEFORE_REPLACE" else 4)
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        rows = db.execute("SELECT run_id,prepared_sha256,published_sha256,working_state FROM scalping_audit_publications ORDER BY run_id").fetchall()
        assert len(rows) == 2
        assert rows[0][1] == rows[0][2] == old_result["sha256"]
        assert rows[1][1] and rows[1][2] is None
        assert all(row[3] == "RETAINED" for row in rows)
        assert working_run_ids(db) == {row[0] for row in rows}
        prepared_id = rows[1][0]
    append_candidate(store, 2)
    monkeypatch.setattr(retrospective, hook, original)
    resumed = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    assert resumed["coverage"]["continuation"]["run_id"] == prepared_id
    assert resumed["counts"]["candidate_rows"] == 4
    assert resumed["coverage"]["candidate_upper_id"] == 4
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert working_run_ids(db) == {prepared_id}
        assert db.execute("SELECT published_sha256 FROM scalping_audit_publications WHERE run_id=?", (old["coverage"]["continuation"]["run_id"],)).fetchone()[0] == old_result["sha256"]


@pytest.mark.parametrize("interrupt", [False, True])
def test_compaction_transaction_rolls_back_and_can_be_retried_idempotently(tmp_path, monkeypatch, interrupt):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    old = body(materialize(store, root))
    old_id = old["coverage"]["continuation"]["run_id"]
    append_candidate(store, 1)
    original = retrospective._compact_working
    def fail(out):
        out.execute("DELETE FROM scalping_audit_claims WHERE run_id=?", (old_id,))
        if interrupt:
            error = sqlite3.OperationalError("interrupted")
            error.sqlite_errorname = "SQLITE_INTERRUPT"
            raise error
        raise RuntimeError("simulated compaction crash")
    monkeypatch.setattr(retrospective, "_compact_working", fail)
    error_type, message = (ValueError, "SCALPING_RETROSPECTIVE_TIME_BUDGET") if interrupt else (RuntimeError, "simulated compaction crash")
    with pytest.raises(error_type, match=message):
        materialize(store, root)
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_claims WHERE run_id=?", (old_id,)).fetchone()[0] == 2
        assert db.execute("SELECT working_state FROM scalping_audit_publications WHERE run_id=?", (old_id,)).fetchone()[0] == "RETAINED"
        assert db.execute("SELECT published_sha256 FROM scalping_audit_publications ORDER BY run_id DESC LIMIT 1").fetchone()[0] is None
    monkeypatch.setattr(retrospective, "_compact_working", original)
    final = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    repeated = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=3), root=root))
    assert final["counts"] == repeated["counts"]
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert working_run_ids(db) == {final["coverage"]["continuation"]["run_id"]}
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_runs").fetchone()[0] == 2


def test_lock_is_held_until_json_publication_and_compaction_finish(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    original = retrospective._publish_report
    observed = []
    def publish(target, encoded):
        with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_BUSY"):
            materialize(store, root)
        observed.append(True)
        return original(target, encoded)
    monkeypatch.setattr(retrospective, "_publish_report", publish)
    assert materialize(store, root)["state"] == "OBSERVED"
    assert observed == [True]


def test_old_checkpoint_schema_migrates_additively_without_reusing_unknown_processing_code(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    # Historical counterfactual tables come from their actual owner, not
    # incidental initialization by the factual Scalping report.
    from rc6_counterfactual_close import _writer as cf_writer
    cf_writer(root / retrospective.DB_NAME).close()
    first = body(materialize(store, root))
    first_id = first["coverage"]["continuation"]["run_id"]
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        historical = db.execute("SELECT aggregates,manifest FROM scalping_audit_runs WHERE id=?", (first_id,)).fetchone()
        db.execute("ALTER TABLE scalping_audit_runs DROP COLUMN processing_sha256")
        db.execute("DROP TABLE scalping_audit_publications")
        db.execute("INSERT INTO attempts VALUES(1,'LEGACY_CF','unchanged','KEEP')")
    current = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    assert current["coverage"]["continuation"]["run_id"] != first_id
    with sqlite3.connect(root / "counterfactual_learning.sqlite") as db:
        assert db.execute("SELECT aggregates,manifest FROM scalping_audit_runs WHERE id=?", (first_id,)).fetchone() == historical
        row = db.execute("SELECT prepared_sha256,published_sha256,prepared_summary,working_state FROM scalping_audit_publications WHERE run_id=?", (first_id,)).fetchone()
        assert row[0] is row[1] is None
        assert json.loads(row[2])["state"] == "CHECKPOINT_ONLY_NO_PUBLISHED_REPORT"
        assert row[3] == "COMPACTED"
        assert working_run_ids(db) == {current["coverage"]["continuation"]["run_id"]}
        assert db.execute("SELECT * FROM attempts").fetchall() == [(1, "LEGACY_CF", "unchanged", "KEEP")]


def test_published_cycle_evidence_survives_native_rotation_and_working_compaction(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    add_census_receipt(store, AT, census_receipt(AT), replace=True)
    old = body(materialize(store, root))
    source = next(c for c in old["cycle_records"] if c["day"] == "2026-12-04")
    old_id = old["coverage"]["continuation"]["run_id"]
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
    append_candidate(store, 1)  # Same contract, different evaluation clock.
    for attempt in range(2):
        if attempt:
            append_candidate(store, 2)
        new = body(materialize(store, root))
        assert new["counts"]["cycle_rows"] == new["counts"]["exactly_linked_candidates"] == 0
        assert new["counts"]["unlinked_candidate_rows"] == 4 + attempt
        assert new["counts"]["historically_linked_candidates"] == 2
        assert new["counts"]["unlinked_after_history"] == 2 + attempt
        assert new["days"]["2026-12-04"]["historically_linked_candidates"] == 2
        assert new["days"]["2026-12-03"]["historically_linked_candidates"] == 0
        for row in new["candidate_records"]:
            assert row["linkage_state"] == "UNLINKED_RETAINED_EVIDENCE"
            if row["id"] in (1, 2):
                archived = row["historical_cycle_link"]
                assert archived["source_sha256"] == source["source_sha256"]
                assert archived["attempted_at"] == source["attempted_at"]
                assert archived["run_id"] == old_id
            else:
                assert "historical_cycle_link" not in row
        assert_accounted(new)
    with sqlite3.connect(root / retrospective.DB_NAME) as db:
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_cycle_links").fetchone()[0] == 2
        assert working_run_ids(db) == {new["coverage"]["continuation"]["run_id"]}
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM intraday_scalping_iol_cycles").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


def test_history_never_chooses_between_distinct_cycle_attestations(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    for index in (0, 1):
        detail = census_receipt(AT)
        detail["native_revision"] = index
        add_census_receipt(store, AT, detail, replace=True)
        body(materialize(store, root))
    with store.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
    new = body(materialize(store, root))
    assert new["counts"]["historically_linked_candidates"] == 0
    assert new["counts"]["historical_conflicts"] == 2
    assert new["counts"]["unlinked_after_history"] == 3
    assert all("historical_cycle_link" not in row for row in new["candidate_records"])


def test_cycle_links_commit_only_with_publication_and_stay_in_the_source_dataset(tmp_path, monkeypatch):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    add_census_receipt(store, AT, census_receipt(AT), replace=True)

    def interrupted(out):
        assert out.execute("SELECT COUNT(*) FROM scalping_audit_cycle_links").fetchone()[0] == 2
        raise RuntimeError("interrupted publication")

    with monkeypatch.context() as scoped:
        scoped.setattr(retrospective, "_compact_working", interrupted)
        with pytest.raises(RuntimeError, match="interrupted publication"):
            materialize(store, root)
    with sqlite3.connect(root / retrospective.DB_NAME) as db:
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_cycle_links").fetchone()[0] == 0

    first = body(materialize(store, root))
    assert body(materialize(store, root)) == first
    with sqlite3.connect(root / retrospective.DB_NAME) as db:
        assert db.execute("SELECT COUNT(*) FROM scalping_audit_cycle_links").fetchone()[0] == 2

    # An unrelated source can contain the very same symbols and clocks.
    folder = tmp_path / "other"
    folder.mkdir()
    other = setup(folder, monkeypatch)
    with other.connect() as db:
        db.execute("DELETE FROM intraday_scalping_iol_cycles")
    result = body(materialize(other, root))
    assert result["counts"]["historically_linked_candidates"] == 0
    assert result["counts"]["unlinked_after_history"] == 3


@pytest.mark.parametrize("prior_partial", [False, True])
@pytest.mark.parametrize("previous", [
    "5faa1d113350329400431b9e5be6e75a0f9e2ec48da21103a9c54f128978d9c6",
    "621a62c3a41302537d1a1937ace9a5d60c008b44d36c5cfe6db324a60adcf6af",
    "722c9ea6655d495326e71590247a2e964b79a913b3e39cefacb926533a10baac",
])
def test_publish_prior_done_before_admitting_new_cohort(tmp_path, monkeypatch, prior_partial, previous):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    with monkeypatch.context() as old:
        old.setattr(retrospective, "PROCESSING_SHA256", previous)
        if prior_partial:
            with monkeypatch.context() as small:
                small.setattr(retrospective, "MAX_ROWS", 1)
                assert materialize(store, root)["state"] == "PARTIAL"

        def interrupted(*args):
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")

        old.setattr(retrospective, "_report", interrupted)
        with pytest.raises(ValueError, match="TIME_BUDGET"):
            materialize(store, root)
    with sqlite3.connect(root / retrospective.DB_NAME) as journal:
        run_id, stage, upper, count = journal.execute(
            "SELECT id,stage,candidate_upper,candidate_scanned FROM scalping_audit_runs").fetchone()
        assert stage == "DONE"
    append_candidate(store, 8)
    with monkeypatch.context() as publishing:
        publishing.setattr(retrospective, "_cycle", lambda *a: pytest.fail("rescanned before publishing"))
        result = retrospective.materialize_until_complete(at=AT + timedelta(minutes=2), db_path=store.path, root=root)
    report = body(result)
    assert report["state"] == "OBSERVED"
    assert report["coverage"]["continuation"]["run_id"] == run_id
    assert report["coverage"]["candidate_upper_id"] == upper
    assert report["coverage"]["candidate_rows_scanned"] == count
    assert report["processing_module_sha256"] == previous
    assert report["publication_module_sha256"] == retrospective.PROCESSING_SHA256
    with sqlite3.connect(root / retrospective.DB_NAME) as journal:
        digest, = journal.execute("SELECT published_sha256 FROM scalping_audit_publications WHERE run_id=?",
                                  (run_id,)).fetchone()
    assert digest == result["sha256"] == sha256(Path(result["path"]).read_bytes()).hexdigest()
    newer = retrospective.materialize_until_complete(at=AT + timedelta(minutes=3), db_path=store.path, root=root)
    assert newer["coverage"]["continuation"]["run_id"] > run_id
    assert newer["coverage"]["candidate_rows_scanned"] == count + 1


@pytest.mark.parametrize("step", ["REPORT", "PREPARED", "REPLACED"])
@pytest.mark.parametrize("reserve,finish,valid", [(0, 46, False), (10, 46, True), (10, 56, False)])
def test_release_publication_budget_is_separate_only_for_a_completed_cohort(
        tmp_path, monkeypatch, step, reserve, finish, valid):
    """Reproduce #289 before digest and #299 on either side of atomic replace."""
    from types import SimpleNamespace

    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(retrospective, "time", clock)
    seen = []
    original = retrospective._save

    def end_scan(out, run, aggregate):
        original(out, run, aggregate)
        seen.append((run["id"], run["stage"]))
        clock.now = 44

    monkeypatch.setattr(retrospective, "_save", end_scan)
    name = {"REPORT": "_report", "PREPARED": "_prepare_publication", "REPLACED": "_publish_report"}[step]
    operation = getattr(retrospective, name)

    def advance(*args, **kwargs):
        result = operation(*args, **kwargs)
        clock.now = finish
        return result

    monkeypatch.setattr(retrospective, name, advance)
    args = dict(at=AT + timedelta(minutes=1), db_path=store.path, root=root)
    if valid:
        result = retrospective.materialize_until_complete(**args, publication_reserve_seconds=reserve)
    else:
        with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_TIME_BUDGET"):
            retrospective.materialize_until_complete(**args, publication_reserve_seconds=reserve)
        with sqlite3.connect(root / retrospective.DB_NAME) as db:
            assert db.execute("SELECT COUNT(*) FROM scalping_audit_publications "
                              "WHERE published_sha256 IS NOT NULL").fetchone()[0] == 0
    assert seen == [(1, "DONE")]
    if not valid:
        monkeypatch.setattr(retrospective, name, operation)
        monkeypatch.setattr(retrospective, "_save", original)
        monkeypatch.setattr(retrospective, "_candidate", lambda *a: pytest.fail("rescanned candidate"))
        monkeypatch.setattr(retrospective, "_cycle", lambda *a: pytest.fail("rescanned cycle"))
        result = retrospective.materialize_until_complete(**args)
    assert result["state"] == "OBSERVED"
    assert result["coverage"]["continuation"]["run_id"] == 1
    assert result["coverage"]["scanned_rows"] == 5
    with sqlite3.connect(root / retrospective.DB_NAME) as db:
        prepared, published = db.execute("SELECT prepared_sha256,published_sha256 FROM "
                                         "scalping_audit_publications WHERE run_id=1").fetchone()
    assert prepared == published == result["sha256"] == sha256(Path(result["path"]).read_bytes()).hexdigest()


@pytest.mark.parametrize("invalid", [-1, 11, True, float("nan"), float("inf"), "3"])
def test_release_reserve_cannot_expand_scan_budget(invalid):
    with pytest.raises(ValueError, match="PUBLICATION_BUDGET_INVALID"):
        retrospective.materialize_until_complete(at=AT, publication_reserve_seconds=invalid)


def test_unfinished_scan_never_spends_release_publication_reserve(tmp_path, monkeypatch):
    from types import SimpleNamespace

    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    clock = SimpleNamespace(now=0.0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(retrospective, "time", clock)
    monkeypatch.setattr(retrospective, "MAX_ROWS", 1)
    original = retrospective._save

    def expire(out, run, aggregate):
        original(out, run, aggregate)
        clock.now = 46

    monkeypatch.setattr(retrospective, "_save", expire)
    with pytest.raises(ValueError, match="SCALPING_RETROSPECTIVE_TIME_BUDGET"):
        retrospective.materialize_until_complete(at=AT + timedelta(minutes=1), db_path=store.path,
                                                 root=root, publication_reserve_seconds=10)
    with sqlite3.connect(root / retrospective.DB_NAME) as journal:
        assert journal.execute("SELECT stage,cycle_scanned FROM scalping_audit_runs").fetchall() == [("CYCLES", 1)]
        assert not journal.execute("SELECT 1 FROM scalping_audit_publications").fetchall()
    assert not (root / retrospective.FILENAME).exists()


@pytest.mark.parametrize("rows", [1, 2])
@pytest.mark.parametrize("previous,scope", [
    (retrospective._COMPATIBLE_REPORT_319, "PUBLICATION_READ_PLAN_ONLY"),
    (retrospective._COMPATIBLE_STORAGE_PREDECESSOR, "STORAGE_SCHEMA_OWNERSHIP_ONLY"),
])
def test_exact_compatible_successor_preserves_incomplete_capture(tmp_path, monkeypatch, rows, previous, scope):
    store = setup(tmp_path, monkeypatch)
    root = tmp_path / "reports"
    current = retrospective.PROCESSING_SHA256
    monkeypatch.setattr(retrospective, "MAX_ROWS", rows)
    monkeypatch.setattr(retrospective, "PROCESSING_SHA256", previous)
    first = body(materialize(store, root))
    assert first["coverage"]["continuation"]["stage"] in ("CYCLES", "CANDIDATES")
    monkeypatch.setattr(retrospective, "PROCESSING_SHA256", current)
    final = body(retrospective.materialize_until_complete(db_path=store.path, at=AT + timedelta(minutes=2), root=root))
    assert final["state"] == "OBSERVED"
    assert final["coverage"]["continuation"]["run_id"] == first["coverage"]["continuation"]["run_id"]
    assert final["processing_compatibility"]["scope"] == scope
    assert final["processing_module_sha256"] == previous
    assert final["publication_module_sha256"] == current
    assert_accounted(final)


def test_records_reads_shared_immutable_cycle_once(tmp_path):
    import json
    import sqlite3
    with sqlite3.connect(":memory:") as db:
        db.row_factory = sqlite3.Row
        db.executescript(retrospective._SCHEMA)
        t = "2026-12-23T12:01:02+00:00"
        identities = [list(KEYS[0]), list(KEYS[1])]
        cycle = {"evaluated_at": t, "attempted_at": t, "evaluated": identities}
        db.execute("INSERT INTO scalping_audit_cycles VALUES(?,?,?,?,?)", (1, 10, t, json.dumps(cycle), "a"*64))
        for i, identity in enumerate(identities, 1):
            key = str(i)
            row = {"identity": identity, "evaluated_at": t, "cycle_attempts": []}
            db.execute("INSERT INTO scalping_audit_details VALUES(?,?,?,?,?)", (1, i, t, key, json.dumps(row)))
            db.execute("INSERT INTO scalping_audit_claims VALUES(?,?,?)", (1, key, 10))
            db.execute("INSERT INTO scalping_audit_evaluations VALUES(?,?,?,?,?,?)", (1, key, "2026-12-23", 1, 1, 0))
        seen = []
        db.set_trace_callback(seen.append)
        result, _ = retrospective._records(db, {"id": 1, "stage": "DONE"}, "scalping_audit_details", "source_id DESC")
        assert len(result) == 2 and all(r["linkage_state"] == "EXACT" and r["cycle_attempts"] == [t] for r in result)
        assert sum(q.startswith("SELECT record FROM scalping_audit_cycles") for q in seen) == 1

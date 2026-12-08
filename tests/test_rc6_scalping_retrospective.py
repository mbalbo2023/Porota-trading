from datetime import datetime, timedelta, timezone
import json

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

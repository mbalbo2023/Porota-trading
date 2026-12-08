from datetime import datetime, timezone
from hashlib import sha256
import json

import pytest

from cg_paper_workspace import runtime_store
import rc6_paper_retrospective as retrospective

AT = datetime(2026, 12, 8, 16, tzinfo=timezone.utc)


@pytest.fixture
def native(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    monkeypatch.setenv("POROTA_BUILD_SHA", "d" * 40)
    store = runtime_store(path)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET session_state='OPEN'")
    return path, store


def position(db, key, *, opened, closed, currency="ARS", partial=False):
    quantity, entry_fee = ("2", "2") if partial else ("1", "1")
    status = "CLOSED" if closed else "OPEN"
    exit_price, exit_fee, gross, net = (("100", "2", "0", "-4") if partial else ("105", "1", "5", "3")) if closed else (None,) * 4
    db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,market,currency,
        currency_source,settlement,status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,
        exit_price,exit_cost,gross_pnl,net_pnl,close_reason,features_json)
        VALUES(?,'PRODUCTION_PAPER','TEST','GGAL','ACCIONES','BYMA',?,'IOL_REST','INMEDIATA',?,?, '100',?,'90','110',?,?,?,?,?,?,?,'{}')""",
        (key,currency,status,quantity,entry_fee,opened,closed,exit_price,exit_fee,gross,net,"MAX_HOLD_PAPER" if closed else None))
    db.execute("""INSERT INTO paper_fills VALUES(NULL,?,'PRODUCTION_PAPER','BUY_SIMULATED',?,?, '100',?,'0')""",
        (key,opened,quantity,entry_fee))
    if partial:
        first = "2026-10-05T19:00:00+00:00" if closed else "2026-11-04T19:00:00+00:00"
        sales = [(first,"110","10","8","109")]
        if closed:
            sales.append((closed,"90","-10","-12","89"))
        for stamp, price, gross_part, net_part, proceeds in sales:
            fill = db.execute("INSERT INTO paper_fills VALUES(NULL,?,'PRODUCTION_PAPER','SELL_SIMULATED',?,'1',?,'1','0')",
                              (key,stamp,price))
            db.execute("INSERT INTO paper_spot_sales VALUES(?,?,'1',?,?,?,?, 'PAPER_CONSERVATIVE_CALENDAR','MAX_HOLD_PAPER')",
                       (fill.lastrowid,key,gross_part,net_part,proceeds,stamp))
    elif closed:
        db.execute("INSERT INTO paper_fills VALUES(NULL,?,'PRODUCTION_PAPER','SELL_SIMULATED',?,'1','105','1','0')", (key,closed))


def read_report(summary):
    from pathlib import Path
    raw = Path(summary["path"]).read_bytes()
    assert sha256(raw).hexdigest() == summary["sha256"]
    return json.loads(raw)


def test_all_retained_months_partial_fills_and_open_position_reconcile_without_duplicate_pnl(native):
    path, store = native
    with store.connect() as db:
        position(db,"old",opened="2026-09-01T17:00:00+00:00",closed="2026-09-02T19:00:00+00:00",currency="USD_MEP")
        position(db,"simple",opened="2026-10-01T17:00:00+00:00",closed="2026-10-02T19:00:00+00:00")
        position(db,"partial",opened="2026-10-02T17:00:00+00:00",closed="2026-10-06T19:00:00+00:00",partial=True)
        position(db,"open",opened="2026-11-02T17:00:00+00:00",closed=None,partial=True)
        before = db.execute("SELECT count(*),sum(id) FROM paper_fills").fetchone()
    summary = retrospective.materialize(at=AT)
    report = read_report(summary)
    assert summary["state"] == "COMPLETE" and summary["counts"] == {"positions":4,"fills":9,"simulated_order_intents":0}
    assert summary["coverage"]["first_session"] == "2026-09-01"
    assert summary["coverage"]["last_session"] == "2026-11-04"
    assert report["totals"]["spot_realized_net_by_currency"] == {"ARS":"7", "USD_MEP":"3"}
    assert report["totals"]["spot_realized_fees_by_currency"] == {"ARS":"8", "USD_MEP":"2"}
    assert report["totals"]["account_realized_net_by_currency"] == {"ARS":"7", "USD_MEP":"3"}
    assert report["totals"]["open_positions"] == 1 and report["totals"]["unreconciled_spot_positions"] == 0
    opened = next(row for row in report["operations"] if row["paper_id"] == "open")
    assert opened["effective_state"] == "OPEN" and opened["remaining_quantity"] == "1" and opened["realized_net_pnl"] == "8"
    assert opened["exit_assessment"]["position_state"] == "OPEN_OPERATION_EXIT_NOT_YET_DUE_OR_COMPLETED"
    assert all(row["orders"] is None for row in report["roster"])
    assert report["safety"]["real_order_source"] == "NOT_CONSULTED"
    with store.connect() as db:
        assert tuple(db.execute("SELECT count(*),sum(id) FROM paper_fills").fetchone()) == tuple(before)


def test_original_assessment_gate_and_typed_errors_are_preserved_without_optimality_or_raw_messages(native):
    _, store = native
    stamp = "2026-10-02T19:00:00+00:00"
    with store.connect() as db:
        position(db,"evidence",opened="2026-10-01T17:00:00+00:00",closed=stamp)
        detail = {"economics":{"passed":True,"net_return_pct":"1.5"},
                  "scanner":{"error_type":"TimeoutError","message":"private account password"}}
        db.execute("""INSERT INTO trade_gate_evaluations VALUES(NULL,?,'gate','GGAL','APPROVE','NOT_USED',
            'APPROVE','OPENED_SIMULATED','RECORDED','evidence',?)""", ("2026-10-01T17:00:00+00:00",json.dumps(detail)))
        assessment = {"hold_cause":"MAX_HOLD_PAPER","eod_due":False,"price_state":"WITHIN_THRESHOLDS",
                      "error_type":"TimeoutError","detail":"private account password"}
        db.execute("INSERT INTO paper_exit_assessments VALUES('evidence','ORIGINAL',?,1,?)", (stamp,json.dumps(assessment)))
        db.execute("INSERT INTO paper_exit_triggers VALUES('evidence','MAX_HOLD_PAPER',?,?,?,'90','95','1','IOL_REST')",
                   (stamp,stamp,stamp))
    report = read_report(retrospective.materialize(at=AT))
    row = report["operations"][0]
    assert row["entry_assessment"]["state"] == "RECORDED_GATE_ADMISSION"
    assert row["entry_assessment"]["economic_correctness"] == "RECORDED_GATE_PASSED"
    assert row["entry_assessment"]["safe_error_types"]["scanner.error_type"] == "TimeoutError"
    exit = row["exit_assessment"]
    assert exit["original_exit_reason"] == "MAX_HOLD_PAPER"
    assert exit["original_assessment"]["evidence"]["hold_cause"] == "MAX_HOLD_PAPER"
    assert exit["first_trigger"]["clock_state"] == "ORDERED_RECORDED_CLOCKS"
    assert exit["optimality"] == "NO_VERIFICADO" and exit["state"] == "HISTORICAL_INPUTS_NOT_RETAINED"
    assert "private account password" not in json.dumps(report)


@pytest.mark.parametrize("budget", ["positions", "fills", "time"])
def test_budgets_publish_explicit_incomplete_receipt_and_never_successful_partial_totals(native, monkeypatch, budget):
    _, store = native
    with store.connect() as db:
        position(db,"p",opened="2026-10-01T17:00:00+00:00",closed="2026-10-02T19:00:00+00:00")
    monkeypatch.setattr(retrospective, {"positions":"MAX_POSITIONS","fills":"MAX_FILLS","time":"MAX_SECONDS"}[budget], 0)
    summary = retrospective.materialize(at=AT)
    report = read_report(summary)
    assert report["state"] == "NO_VERIFICADO" and report["coverage"]["all_retained_rows_read"] is False
    assert report["totals"] is None and summary["coverage"]["unreconciled_positions"] is None
    assert "BUDGET" in report["reason"]


def test_safety_guard_precedes_any_report_publication(native):
    _, store = native
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError, match="RETROSPECTIVE_PAPER_STATE_UNVERIFIED"):
        retrospective.materialize(at=AT)


def test_legacy_buy_reason_presence_and_hash_do_not_relabel_a_human_reason(native):
    _, store = native
    reason = "Capital insuficiente para esta compra"
    with store.connect() as db:
        db.execute("""INSERT INTO paper_decisions VALUES(108796,'PRODUCTION_PAPER','TEST','legacy-buy',
            '2026-12-01T17:00:00+00:00','GGAL','BUY','.7',?,'{}')""", (reason,))
        db.execute("""INSERT INTO trade_gate_evaluations VALUES(NULL,'2026-12-01T17:00:00+00:00','legacy-buy',
            'GGAL','APPROVE','NOT_USED','BLOCKED','BLOCKED',?,NULL,'{}')""", (reason,))
    report = read_report(retrospective.materialize(at=AT))
    case = report["legacy_gate_reason_cases"][0]
    assert case["original_reason_present"] is True and case["reason_sha256"] == sha256(reason.encode()).hexdigest()
    assert case["original_reason_code"] is None and case["projected_reason_class"] == "PATRIMONIAL_ADMISSION_REJECTED"
    assert case["projected_class_is_original_code"] is False and reason not in json.dumps(report)

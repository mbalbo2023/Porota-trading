from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
import json
import sqlite3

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


def test_atomic_sample_after_position_insert_is_linked_without_rewriting_the_ledger(tmp_path, monkeypatch):
    """Exercise the two actual writes inside the broker's offline BUY transaction."""
    from be_paper_engine import PaperBroker, PaperStore
    from test_rc6_performance_runtime import AT as opened, quote

    monkeypatch.setenv("PAPER_SECTOR_CONCENTRATION_POLICY", "OBSERVATION_ONLY")
    monkeypatch.setenv("PAPER_HISTORICAL_CANDLE_SHADOW", "OFF")
    store = PaperStore(str(tmp_path / "simulation.db"))
    tick = opened + timedelta(seconds=1)

    def clock():
        nonlocal tick
        tick += timedelta(microseconds=100)
        return tick.isoformat()

    broker = PaperBroker(store, clock_fn=clock, signal_min_samples=3,
                         score_threshold=".50", ai_mode="OFF", daily_loss_pct="100")
    for i in range(6):
        q = quote(str(95+i), opened + timedelta(minutes=i-5))
        store.add_quote(q)
    broker.on_quote(q)
    with store.connect() as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        before = db.total_changes
        position_json, sample_json = db.execute("""SELECT p.features_json,s.features_json FROM
            paper_positions p JOIN paper_learning_samples s USING(paper_id)""").fetchone()
        assert "financial_admission_snapshot_key" not in json.loads(position_json)
        digest = json.loads(sample_json)["financial_admission_snapshot_sha256"]
        out = retrospective._build(retrospective.Reader(db), {"dataset_id":"offline"}, tick, store.path)
        row, = out["operations"]
        entry = row["entry_assessment"]
        assert entry["state"] == "RECORDED_ATOMIC_ADMISSION"
        assert entry["atomic_admission_sha256"] == digest
        assert entry["admission_at"] == row["opened_at"] < entry["captured_at"]
        assert entry["edge_state"] == "NO_VERIFICADO" and db.total_changes == before


@pytest.mark.parametrize("fault", ["digest", "identity", "admission", "future", "conflict", "mode", "missing",
                                   "malformed_sample", "oversize_sample", "missing_table"])
def test_mutable_approval_cannot_overwrite_a_rejected_atomic_sample(native, fault):
    from be_paper_engine import Quote, _atomic_admission_snapshot, _insert_evidence_snapshot
    _, store = native
    opened = "2026-12-01T15:00:00+00:00"
    captured = "2026-12-01T15:00:01+00:00"
    q = Quote("GGAL", "ACCIONES", "INMEDIATA", *(Decimal(n) for n in (100,99,100,10,10)),
              opened, currency="ARS", market="BYMA", metadata_source="TEST")
    with store.connect() as db:
        position(db, "lot", opened=opened, closed=None)
        db.execute("""INSERT INTO trade_gate_evaluations VALUES(NULL,?,'gate','GGAL','APPROVE',
            'NOT_USED','APPROVE','OPENED_SIMULATED','ok','lot','{}')""", (opened,))
        atomic = _atomic_admission_snapshot(q, {"native_decision_key":"gate"}, "lot", opened, captured, ".8")
        if fault == "identity":
            atomic["quote_used"]["settlement"] = "A-24HS"
        if fault == "admission":
            atomic["admission_at"] = "2026-12-01T14:59:59+00:00"
        if fault == "future":
            atomic["entry_fill_recorded_at"] = atomic["captured_at"] = (AT + timedelta(seconds=1)).isoformat()
        if fault == "mode":
            atomic["runtime"]["real_money_authorized"] = True
        digest = _insert_evidence_snapshot(db, atomic) if fault != "missing" else "a"*64
        link = {"financial_admission_snapshot_key": atomic["decision_key"],
                "financial_admission_snapshot_sha256": "c"*64 if fault == "digest" else digest}
        db.execute("""INSERT INTO paper_learning_samples VALUES('lot','PRODUCTION_PAPER','TEST',?,?,NULL,NULL,NULL,NULL)""",
                   (opened, json.dumps(link)))
        if fault == "conflict":
            link["financial_admission_snapshot_sha256"] = "c"*64
            db.execute("UPDATE paper_positions SET features_json=?", (json.dumps(link),))
        if fault == "malformed_sample":
            db.execute("UPDATE paper_learning_samples SET features_json='{'")
        if fault == "oversize_sample":
            db.execute("UPDATE paper_learning_samples SET features_json=?", (json.dumps(link) + " "*65536,))
        if fault == "missing_table":
            db.execute("DROP TABLE decision_evidence_snapshots")
    entry = read_report(retrospective.materialize(at=AT))["operations"][0]["entry_assessment"]
    assert entry["reason"] == ("ENTRY_ATOMIC_RECEIPT_NOT_RETAINED" if fault in {"missing", "missing_table"}
                               else "ENTRY_ATOMIC_RECEIPT_UNRECONCILED")
    assert entry["correctness"] == "NO_VERIFICADO" and entry["gate_receipts"]


def _fund_history(db, symbol, *, redeemed):
    """Synthetic ARS allocation. Only a completed redemption contributes to realized PnL."""
    import rc6_fund_paper_runtime as funds
    from rc6_fund_nav_history import observed_iol_redemption_terms
    from rc6_paper_family_lifecycle import PaperFundTerms, fund_subscription_detail

    start = "2026-12-09T13:00:00-03:00"
    key = funds.PREFIX + "2026-12-09:" + symbol
    policy = funds.NATIVE_PAPER_POLICY
    terms = PaperFundTerms(symbol, "FCI", "ARS", "BCBA", "INMEDIATA", "IOL_NATIVE_SYMBOL_PAPER_V2",
                           paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT")
    paid = Decimal("1000")
    entry = dict(schema=funds.NATIVE_SCHEMA, currency="ARS", market="BCBA", symbol=symbol,
                 real_routes_used=[], paper_policy=policy, paper_policy_sha256=funds.digest(policy),
                 dataset_id=funds.identity_from_connection(db)["dataset_id"],
                 redemption_terms=observed_iol_redemption_terms(symbol, "ARS", start))

    def mark(day, nav):
        return {"nav":nav, "valuation_date":day, "reference":"a"*64 + ":" + symbol + ":" + day,
                "provider_bar_at":day+"T19:10:00-03:00", "known_at":day+"T19:12:00-03:00"}

    opening = mark("2026-12-09", "10")
    allocation = funds._native_allocation(paid, opening, policy)
    at = "2026-12-10T12:00:00-03:00"
    rows = [
        ("SUBSCRIBE_REQUESTED", start, "-1000", fund_subscription_detail(terms, paid) | {"fci_entry_v1":entry}),
        ("PENDING", at, "0", funds._native_event_detail(entry)),
        ("NAV_APPLIED", at, "0", funds._native_event_detail(entry, mark=opening)),
        ("SETTLED", at, "0", funds._native_event_detail(entry, mark=opening, **allocation))]
    if redeemed:
        rows.extend([
            ("REDEEM_REQUESTED", at, "0", funds._native_event_detail(entry, units=allocation["units"])),
            ("REDEEMED", "2026-12-11T12:00:00-03:00", "1100", funds._native_event_detail(
                entry, mark=mark("2026-12-10", "11"), units=allocation["units"],
                redemption_fee_ars="0", rounding_cash_ars="0"))])
    db.execute("INSERT INTO paper_family_lifecycle VALUES(?,'FCI',?,'ARS',?,?,?,'{}')",
               (key, symbol, rows[-1][0], rows[-1][1], "100" if redeemed else "-1000"))
    previous = None
    for state, stamp, amount, detail in rows:
        db.execute("INSERT INTO paper_family_lifecycle_events VALUES(?,?,'FCI',?,?,?,?,?)",
                   (key+":"+state,key,previous,state,amount,stamp,json.dumps(detail)))
        previous = state
    assert funds.validate_native_lifecycle(db, key, rows[-1][1])["state"] == rows[-1][0]


def _valuation(db, value, at):
    db.execute("""INSERT INTO paper_equity_by_currency VALUES(NULL,?,'ARS','0','0','0','0','0','0',?,'0')""",
               (at.isoformat(), str(value)))


def test_specialized_realized_paper_net_requires_native_events_and_same_currency_valuation(native):
    _, store = native
    at = datetime(2026, 12, 11, 20, tzinfo=timezone.utc)
    with store.connect() as db:
        position(db, "lot", opened="2026-12-09T17:00:00+00:00", closed="2026-12-09T18:00:00+00:00")
        _fund_history(db, "IOLCAMA", redeemed=True)
        _fund_history(db, "IOLPORA", redeemed=False)

    def totals():
        return read_report(retrospective.materialize(at=at))["totals"]

    assert totals()["account_net_state"] == "NO_VERIFICADO"
    for value, stamp in ((103, at-timedelta(days=1)), (104, at)):
        with store.connect() as db:
            _valuation(db, value, stamp)
        assert totals()["account_realized_net_by_currency"] is None
    with store.connect() as db:
        _valuation(db, 103, at)
    report = totals()
    assert report["account_net_state"] == "RECONCILED_PAPER_REALIZED"
    assert Decimal(report["account_realized_net_by_currency"]["ARS"]) == 103
    assert Decimal(report["specialized_proof"]["ARS"]["fund_cash_effect"]) == -900
    assert Decimal(report["specialized_proof"]["ARS"]["fund_realized"]) == 100
    with store.connect() as db:
        db.execute("UPDATE paper_family_lifecycle_events SET amount='1101' WHERE to_state='REDEEMED'")
    assert totals()["account_net_state"] == "NO_VERIFICADO"
    assert totals()["spot_realized_net_by_currency"] == {"ARS":"3"}


def test_missing_specialized_table_does_not_imply_no_specialized_trades(native):
    _, store = native
    with store.connect() as db:
        position(db, "lot", opened="2026-12-01T17:00:00+00:00", closed="2026-12-01T18:00:00+00:00")
        db.execute("DROP TABLE paper_fi_cash_entries")
    totals = read_report(retrospective.materialize(at=AT))["totals"]
    assert totals["account_net_state"] == "NO_VERIFICADO"
    assert totals["account_realized_net_by_currency"] is None
    assert totals["spot_realized_net_by_currency"] == {"ARS":"3"}


def test_matured_paper_repo_net_counts_interest_less_fees_only(tmp_path):
    from au_fee_schedule import CAUCION_PAPER_FEE_AUTHORITY
    from be_paper_engine import PaperStore
    from bt_caucion_paper import CaucionBook, CaucionOffer

    store = PaperStore(str(tmp_path/"simulation.db"))
    book = CaucionBook(store)
    offer = CaucionOffer(instrument_id="CAUCION-PAPER-TEST", currency="ARS",
        annual_rate_fraction=Decimal(".365"), start_date="2026-08-28", maturity_at="2026-08-31T15:00:00-03:00",
        quoted_at="2026-08-28T11:00:00-03:00", available_principal=Decimal("100000"),
        minimum_principal=Decimal("100"), principal_step=Decimal("1"), day_count_basis=365,
        fee_payment="MATURITY", paper_fill_policy="CONSERVATIVE_NOTIONAL_CAP",
        metadata_source="CONTRACT_EVIDENCE_V2:SYNTHETIC_TEST_ONLY", fee_authority=CAUCION_PAPER_FEE_AUTHORITY)
    book.place(offer, 1000, "paper", offer.quoted_at, lambda *_: Decimal(2000))
    book.settle_due(offer.maturity_at)
    net = book.cash_effect("ARS", AT)
    with store.connect() as db:
        _valuation(db, net, AT)
        db.execute("PRAGMA query_only=ON")
        out = retrospective._build(retrospective.Reader(db), {"dataset_id":"offline"}, AT, store.path)
    assert Decimal(out["totals"]["account_realized_net_by_currency"]["ARS"]) == net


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


@pytest.mark.parametrize(("passed", "expected"), [
    ([True], "RECORDED_GATE_PASSED"),
    ([False], "RECORDED_GATE_FAILED"),
    ([False, False], "RECORDED_GATE_FAILED"),
    ([True, False], "RECORDED_GATE_CONFLICT"),
    ([False, True], "RECORDED_GATE_CONFLICT"),
    ([0, 1, "false", None], "HISTORICAL_ECONOMIC_EXPECTATION_NOT_RETAINED"),
    ([], "HISTORICAL_ECONOMIC_EXPECTATION_NOT_RETAINED"),
])
def test_mutable_economic_gate_distinguishes_false_conflict_and_absence(native, passed, expected):
    _, store = native
    with store.connect() as db:
        position(db, "economic", opened="2026-08-31T14:09:12+00:00", closed="2026-08-31T17:09:12+00:00")
        for index, value in enumerate(passed):
            db.execute("""INSERT INTO trade_gate_evaluations VALUES(NULL,'2026-08-31T14:09:12+00:00',?,
                'GGAL','APPROVE','NOT_USED','APPROVE','OPENED_SIMULATED','RECORDED','economic',?)""",
                ("economic-" + str(index), json.dumps({"economics": {"passed": value}})))
    report = read_report(retrospective.materialize(at=AT))
    row, = report["operations"]
    assessment = row["entry_assessment"]
    assert assessment["economic_correctness"] == expected
    assert assessment["state"] == ("RECORDED_GATE_ADMISSION" if passed else "HISTORICAL_INPUTS_NOT_RETAINED")
    assert assessment["edge_state"] == assessment["correctness"] == "NO_VERIFICADO"
    assert row["ledger_state"] == "RECONCILED"


def test_six_retained_august_false_bits_remain_false_without_recreating_unretained_binding_mode(native):
    """Regression of the six old RC3-HF1 false receipts documented in P7."""
    _, store = native
    with store.connect() as db:
        for index in range(6):
            key = "rc3-hf1-false-" + str(index)
            position(db, key, opened="2026-08-31T14:09:12+00:00", closed="2026-08-31T17:09:12+00:00")
            db.execute("UPDATE paper_positions SET strategy_version='paper-momentum-v17.0-rc3-hf1' WHERE paper_id=?", (key,))
            db.execute("""INSERT INTO trade_gate_evaluations VALUES(NULL,'2026-08-31T14:09:12+00:00',?,
                'GGAL','APPROVE','NOT_USED','APPROVE','OPENED_SIMULATED','RECORDED',?,?)""",
                (key, key, json.dumps({"economics": {"passed": False}})))
    report = read_report(retrospective.materialize(at=AT))
    assert len(report["operations"]) == 6
    for row in report["operations"]:
        evidence = row["entry_assessment"]
        assert evidence["recorded_economics"]["passed"] is False
        assert evidence["economic_correctness"] == "RECORDED_GATE_FAILED"
        assert evidence["state"] == "RECORDED_GATE_ADMISSION"
        assert evidence["edge_state"] == evidence["correctness"] == "NO_VERIFICADO"
        assert "economics_mode" not in evidence


@pytest.mark.parametrize("mutation", ["absent", "wrong_predicate", "wrong_columns"])
def test_decision_partial_index_is_a_read_requirement_not_reader_owned_ddl(native, mutation):
    path, store = native
    with store.connect() as db:
        position(db, "p", opened="2026-10-01T17:00:00+00:00", closed="2026-10-02T19:00:00+00:00")
        db.execute("DROP INDEX " + retrospective.DECISION_INDEX)
        if mutation != "absent":
            columns = "symbol" if mutation == "wrong_columns" else "id"
            predicate = retrospective.DECISION_PREDICATE if mutation == "wrong_columns" else "action='BUY'"
            db.execute("CREATE INDEX " + retrospective.DECISION_INDEX + " ON paper_decisions(" + columns + ") WHERE " + predicate)
        before = tuple(db.execute("SELECT count(*),sum(id) FROM paper_fills").fetchone())
    inode = path.stat().st_ino
    summary = retrospective.materialize(at=AT)
    report = read_report(summary)
    assert report["state"] == "NO_VERIFICADO" and report["totals"] is None
    assert report["reason"] == "RETROSPECTIVE_DECISION_INDEX_REQUIRED"
    assert report["failure_phase"] == summary["failure_phase"] == "PAPER_DECISIONS"
    assert set(report["coverage"]["tables"]) == {"paper_positions", "paper_fills"}
    with store.connect() as db:
        assert tuple(db.execute("SELECT count(*),sum(id) FROM paper_fills").fetchone()) == before
        if mutation == "absent":
            assert db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (retrospective.DECISION_INDEX,)).fetchone() is None
    assert path.stat().st_ino == inode
    if mutation == "absent":
        # Migration is the normal startup path invoked by the release hook;
        # the reader neither changes the source schema nor copies the source.
        store.init_db()
        assert read_report(retrospective.materialize(at=AT))["state"] == "COMPLETE"


def test_native_sqlite_interrupt_reports_failed_decision_phase_without_partial_totals(native, monkeypatch):
    _, store = native
    with store.connect() as db:
        position(db, "p", opened="2026-10-01T17:00:00+00:00", closed="2026-10-02T19:00:00+00:00")
    rows = retrospective.Reader.rows

    def interrupted_decisions(reader, table, *args, **kwargs):
        if table == "paper_decisions":
            reader.conn.set_progress_handler(lambda: 1, 1)
        return rows(reader, table, *args, **kwargs)

    monkeypatch.setattr(retrospective.Reader, "rows", interrupted_decisions)
    summary = retrospective.materialize(at=AT)
    report = read_report(summary)
    assert report["reason"] == "RETROSPECTIVE_QUERY_TIME_BUDGET"
    assert report["failure_phase"] == summary["failure_phase"] == "PAPER_DECISIONS"
    assert report["totals"] is None and report["coverage"]["all_retained_rows_read"] is False
    assert set(report["coverage"]["tables"]) == {"paper_positions", "paper_fills"}


def test_sparse_intent_index_avoids_dense_hold_feature_scan_under_same_vm_budget(native):
    """117534 source decisions / 706 intents reproduce the installed density.

    SQLite VM work gives a deterministic scan budget; this test does not rely
    on the CI machine's cache or pretend that a wall-time increase is a fix.
    """
    path, store = native
    # Small payloads retain the real row density and planner work while keeping
    # the regression inexpensive inside the immutable replay container.
    features = json.dumps({"retained_hold_input": "fixture_only"})
    with store.connect() as db:
        db.execute("DROP INDEX " + retrospective.DECISION_INDEX)
        db.executemany("""INSERT INTO paper_decisions VALUES(?,'PRODUCTION_PAPER','DENSITY',?,
            '2026-12-04T15:00:00+00:00','GGAL',?,'.5','RECORDED',?)""",
            ((identifier, "density-" + str(identifier),
              "BUY" if identifier % 332 == 0 else "SELL" if identifier % 166 == 0 and identifier <= 117196 else "HOLD",
              features) for identifier in range(1, 117535)))
        # Keep exactly the retained 706 actionable rows, dispersed throughout
        # the source; newer HOLD rows must not shrink the native denominator.
        db.execute("UPDATE paper_decisions SET action='HOLD' WHERE id>117196")
        assert db.execute("SELECT count(*) FROM paper_decisions WHERE " + retrospective.DECISION_PREDICATE).fetchone()[0] == 706
    fields = "id source strategy_version decision_key decided_at symbol action score reason"
    expressions = [f"CASE WHEN length(CAST({name} AS BLOB))<={1000 if name == 'reason' else 256} THEN {name} END AS {name}"
                   for name in fields.split()]
    legacy_sql = "SELECT " + ",".join(expressions) + " FROM paper_decisions WHERE " + retrospective.DECISION_PREDICATE + " LIMIT ?"
    vm_calls = 0
    vm_limit = 200

    def bounded_vm():
        nonlocal vm_calls
        vm_calls += 1
        return int(vm_calls > vm_limit)

    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        assert any(row[3] == "SCAN paper_decisions" for row in db.execute("EXPLAIN QUERY PLAN " + legacy_sql, (200001,)))
        db.set_progress_handler(bounded_vm, 1000)
        with pytest.raises(sqlite3.OperationalError, match="interrupted"):
            db.execute(legacy_sql, (200001,)).fetchall()
    store.init_db()  # The canonical additive migration creates the sparse index.
    statements = []
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        read = retrospective.Reader(db)
        vm_calls = 0
        db.set_progress_handler(bounded_vm, 1000)
        db.set_trace_callback(statements.append)
        rows = read.rows("paper_decisions", fields, 200000, where=retrospective.DECISION_PREDICATE)
        assert len(rows) == 706 and len({row["id"] for row in rows}) == 706
        assert all(row["action"] in {"BUY", "SELL"} for row in rows)
        assert db.total_changes == 0 and vm_calls < vm_limit
        plan = [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + legacy_sql, (200001,))]
        assert any("USING INDEX " + retrospective.DECISION_INDEX in row for row in plan)
        assert any(" INDEXED BY " + retrospective.DECISION_INDEX in sql for sql in statements)
        assert not any(sql.lstrip().upper().startswith(("CREATE ", "INSERT ", "UPDATE ", "DELETE ", "ALTER ")) for sql in statements)
    report = read_report(retrospective.materialize(at=AT))
    assert report["state"] == "COMPLETE"
    assert report["coverage"]["simulated_order_intents"] == 706
    assert report["limits"]["query_seconds"] == 5
    assert report["totals"]["unreconciled_spot_positions"] == 0


def test_scalping_motor_is_exact_atomic_fill_attribution_not_shared_version(native):
    """Two closed same-ticker cases, one unrelated and one conflicting witness."""
    from be_paper_engine import Quote, _atomic_admission_snapshot, _insert_evidence_snapshot

    _, store = native
    with store.connect() as db:
        for i, mode in enumerate(("scalping", "scalping", "other", "conflict", "missing"), start=1):
            opened = f"2026-12-0{i}T15:00:00+00:00"
            evaluated = f"2026-12-0{i}T14:59:59+00:00"
            captured = f"2026-12-0{i}T15:00:01+00:00"
            closed = f"2026-12-0{i}T15:02:00+00:00"
            pk = f"lot-{i}"
            position(db, pk, opened=opened, closed=closed)
            db.execute("UPDATE paper_positions SET strategy_version='paper-momentum-v17.0.0-rc6' WHERE paper_id=?", (pk,))
            if mode == "missing":
                # Neither the shared version nor a raw feature tag is evidence.
                db.execute("UPDATE paper_positions SET features_json=? WHERE paper_id=?",
                           (json.dumps({"execution_style": "SCALPING_PAPER"}), pk))
                continue
            decision = ("SPOT_NATIVE:" + evaluated if mode == "other" else
                        "SCALPING:" + ("WRONG" if mode == "conflict" else "GGAL")
                        + ":ACCIONES:BYMA:ARS:INMEDIATA:" + evaluated)
            q = Quote("GGAL", "ACCIONES", "INMEDIATA", *(Decimal(n) for n in (100,99,100,10,10)),
                      opened, currency="ARS", market="BYMA", metadata_source="TEST")
            atomic = _atomic_admission_snapshot(q, {"native_decision_key": decision,
                **({"execution_style": "SCALPING_PAPER"} if mode != "other" else {})},
                pk, opened, captured, ".8")
            digest = _insert_evidence_snapshot(db, atomic)
            link = {"financial_admission_snapshot_key": atomic["decision_key"],
                    "financial_admission_snapshot_sha256": digest}
            db.execute("UPDATE paper_positions SET features_json=? WHERE paper_id=?", (json.dumps(link), pk))
    report = read_report(retrospective.materialize(at=AT))
    assert report["coverage"]["positions"] == 5 and report["coverage"]["fills"] == 10
    assert report["totals"]["spot_realized_net_by_currency"] == {"ARS": "15"}
    rows = {row["paper_id"]: row for row in report["operations"]}
    assert all(row["strategy_version"] == "paper-momentum-v17.0.0-rc6" for row in rows.values())
    assert rows["lot-1"]["execution_motor"] == rows["lot-2"]["execution_motor"] == "SCALPING_PAPER"
    assert rows["lot-1"]["execution_candidate_key"].startswith("SCALPING:GGAL:ACCIONES:BYMA:ARS:INMEDIATA:")
    assert rows["lot-3"]["execution_motor"] == "OTHER_NATIVE_PAPER"
    assert rows["lot-4"]["execution_motor"] is None and rows["lot-5"]["execution_motor"] is None
    assert report["scalping_execution"] == {
        "state": "VERIFIED_MINIMUM", "scope": "RECONCILED_ATOMIC_NATIVE_ADMISSIONS_ONLY",
        "verified_positions": 2, "verified_closed_positions": 2, "verified_fills": 4,
        "unknown_motor_positions": 2, "orphan_fills": 0, "realized_net_by_currency": {"ARS": "6"}}
    assert report["safety"]["native_real_orders_sent"] == 0


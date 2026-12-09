from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker
from cg_paper_workspace import runtime_store
from rc6_monthly_learning import (
    _close_window, _trading_days, linked_twr, materialize, materialize_benchmarks,
    read_benchmarks, read_snapshots, record_equity_close,
)
from rc6_trader_dashboard import monthly_performance as view
from rc6_trader_dashboard.projection import Projection, Store


@pytest.fixture
def paper(tmp_path, monkeypatch):
    path = tmp_path / "paper.db"
    monkeypatch.setenv("PAPER_V17_DB_PATH", str(path))
    monkeypatch.setenv("PAPER_INITIAL_CAPITAL_ARS", "1000")
    monkeypatch.setenv("POROTA_BUILD_SHA", "1" * 40)
    store = runtime_store(path)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET session_state='MARKET_CLOSED'")
    return path, store


def _clock(value):
    return datetime.fromisoformat(value).astimezone(timezone.utc)


def _position(db, key, closed, pnl, *, currency="ARS", source="PRODUCTION_PAPER", sell=True):
    gross = pnl+2
    price = 100+gross
    db.execute("""INSERT INTO paper_positions(paper_id,source,strategy_version,symbol,asset_class,settlement,
                status,quantity,entry_price,entry_cost,stop_price,target_price,opened_at,closed_at,exit_price,
                exit_cost,gross_pnl,net_pnl,close_reason,features_json,currency,market,currency_source)
                VALUES (?,?,'TEST','GGAL','ACCIONES','A-CI','CLOSED','1','100','1','90','110',
                '2026-10-28T17:00:00+00:00',?,?,'1',?,?,'TIME','{}',?,'BYMA','IOL_REST')""",
               (key, source, closed, str(price), str(gross), str(pnl), currency))
    db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
                VALUES (?,?,'BUY_SIMULATED','2026-10-28T17:00:00+00:00','1','100','1','0')""", (key, source))
    if sell:
        db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
                    VALUES (?,?,'SELL_SIMULATED',?,'1',?,'1','0')""", (key, source, closed, str(price)))


def _partial_position(db):
    close = "2026-11-12T19:00:00+00:00"
    _position(db, "partial", close, 4, sell=False)
    db.execute("""UPDATE paper_positions SET entry_cost='2',exit_cost='2',quantity='2',
                exit_price='104',gross_pnl='8',net_pnl='4' WHERE paper_id='partial'""")
    db.execute("UPDATE paper_fills SET quantity='2',costs='2' WHERE paper_id='partial'")
    for stamp, price in (("2026-10-29T19:00:00+00:00", 109), (close, 99)):
        fill = db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
                              VALUES ('partial','PRODUCTION_PAPER','SELL_SIMULATED',?,'1',?,'1','0')""", (stamp, str(price)))
        db.execute("INSERT INTO paper_spot_sales VALUES (?,'partial','1',?,?,?,?,'TEST','TIME')",
                   (fill.lastrowid, str(price-100), str(price-102), str(price-1), stamp))


def _mark(db, day, equity, *, pending="0", quality="CURRENT", capital="1000"):
    stamp = _close_window(day)[0] + timedelta(seconds=30)
    cash = str(Decimal(equity)-Decimal(pending))
    write = db.execute("INSERT INTO paper_equity_by_currency VALUES(NULL,?,'ARS',?,'0',?,'0','0','0','0',?)",
                       (stamp.isoformat(), cash, pending, equity))
    record_equity_close(db, equity_id=write.lastrowid, measured_at=stamp, quality=quality,
                        capital={"ARS": Decimal(capital), "USD": Decimal(0), "USD_MEP": Decimal(0), "USD_CCL": Decimal(0)})


def _read(path, now, filters=None):
    with Store(path, now=now) as store:
        # The HTTP projection reads only the committed learning snapshots.
        rows, evidence = view.monthly_rows(Projection(store, filters))
        assert store.query_count == 0
    return rows, evidence


def test_nightly_cut_reads_verified_ledger_and_capital_separately(paper):
    path, store = paper
    with store.connect() as db:
        base = date(2026, 10, 30)
        _mark(db, base, "1000", pending="100")
        for day in _trading_days(date(2026, 11, 1), date(2026, 12, 1)):
            _mark(db, day, "990")
        _mark(db, date(2026, 12, 4), "1010", quality="STALE_MARKS")
        _partial_position(db)
        _position(db, "boundary-nov", "2026-12-01T02:59:59.999999+00:00", 0)
        _position(db, "boundary-dec", "2026-12-01T03:00:00+00:00", 1)
        for idx, pnl in enumerate([1, 1, 1, -4, -5, -7]):
            _position(db, f"dec-{idx}", "2026-12-04T20:00:00+00:00", pnl)
        _position(db, "usd", "2026-12-04T20:00:00+00:00", 10, currency="USD")
        _position(db, "shadow", "2026-12-04T20:00:00+00:00", 10, source="SHADOW")
        plan = db.execute("""EXPLAIN QUERY PLAN SELECT * FROM paper_positions INDEXED BY idx_learning_paper_closed
             WHERE source='PRODUCTION_PAPER' AND status='CLOSED' AND currency='ARS' AND closed_at>=? AND closed_at<?""",
                          ("2026-12-01", "2027-01-01"))
        assert "SEARCH paper_positions USING INDEX idx_learning_paper_closed" in next(plan)[3]
    cutoff = _clock("2026-12-04T18:25:00-03:00")
    first = materialize(at=cutoff)
    assert materialize(at=cutoff+timedelta(seconds=30))["revisions"] == first["revisions"]
    assert read_snapshots(path, cutoff-timedelta(seconds=1), ["2026-11", "2026-12"]) == {}
    rows, evidence = _read(path, _clock("2026-12-08T13:00:00-03:00"))
    dec, nov = rows
    assert (dec["period_state"], nov["period_state"]) == ("PARTIAL", "COMPLETE")
    assert (dec["sample_size"], dec["wins"], dec["losses"], dec["net_pnl"]) == (7, 4, 3, "-12")
    assert (nov["sample_size"], nov["wins"], nov["breakeven"], nov["costs"], nov["expectancy"]) == (2, 1, 1, "6", "2")
    assert Decimal(nov["return_pct"]) == Decimal("-1") and Decimal(nov["drawdown_pct"]) == 1
    assert dec.get("return_pct") is None and dec.get("rem_real_pct") is None
    assert (nov["rem_pct"], nov["rem_version"], nov["rem_released_on"]) == ("1.8", "REM-2026-11", "2026-12-04")
    assert (dec["rem_pct"], nov["ipc_state"], nov["ipc_release_at"]) == ("1.9", "PENDING", "2026-12-15T16:00:00-03:00")
    assert nov["rem_real_pct"] == view._real(Decimal(-1), Decimal("1.8"))
    assert evidence["cumulative"]["sample_size"] == 9 and evidence["cumulative"]["wins"] == 5
    assert Decimal(evidence["cumulative"]["return_pct"]) == -1
    assert evidence["cumulative"]["real_return_pct"] is None
    assert len(_read(path, cutoff, {"mes":"2026-11"})[0]) == 1


def test_equity_producer_captures_only_compatible_mark_and_does_not_backfill(paper):
    path, store = paper
    when = _clock("2026-12-04T18:01:00-03:00")
    PaperBroker(store, initial_cash="2000").mark_equity({}, as_of=when.isoformat())
    PaperBroker(store, initial_cash="1000").mark_equity({}, as_of=(when+timedelta(seconds=20)).isoformat())
    PaperBroker(store, initial_cash="1000").mark_equity({}, as_of=(when+timedelta(minutes=5)).isoformat())
    with store.connect() as db:
        mark = db.execute("""SELECT c.quality,e.equity FROM paper_learning_equity_closes c
                             JOIN paper_equity_by_currency e ON e.id=c.equity_id""").fetchone()
        assert tuple(mark) == ("CURRENT", "1000")
    clock = when + timedelta(minutes=25)
    materialize(at=clock)
    rows, _ = _read(path, clock)
    assert rows[0]["sample_size"] == 0 and rows[0]["win_rate"] is None
    assert rows[0]["closing_at"] and rows[0]["baseline_at"] is None and rows[0].get("return_pct") is None


def test_old_schema_migration_preserves_ledger_and_cannot_certify_old_equity_quality(paper):
    path, store = paper
    with store.connect() as db:
        db.execute("DROP TABLE paper_learning_equity_closes")
        db.execute("DROP INDEX idx_learning_paper_closed")
        _position(db, "breakeven", "2026-11-30T20:00:00+00:00", 0)
        for day in (date(2026, 10, 30), date(2026, 11, 30)):
            at = _close_window(day)[0] + timedelta(seconds=30)
            db.execute("INSERT INTO paper_equity_by_currency VALUES(NULL,?,'ARS','1000','0','0','0','0','0','0','1000')",
                       (at.isoformat(),))
        # The live table preserves one status per currency. This newer stamp
        # cannot certify either historical endpoint, even on a fixed seed.
        db.execute("INSERT INTO paper_valuation_quality VALUES('ARS','2026-12-04T18:01:00-03:00','CURRENT',0)")
    cutoff = _clock("2026-12-04T18:25:00-03:00")
    assert materialize(at=cutoff)["state"] == "COMPLETE"
    assert _read(path, cutoff, {"mes": "2026-11"})[0][0].get("sample_size") is None
    runtime_store(path)
    next_try = cutoff + timedelta(seconds=1)
    materialize(at=next_try)
    nov = _read(path, next_try, {"mes": "2026-11"})[0][0]
    assert nov["sample_size"] == 1 and Decimal(nov["win_rate"]) == 0 and Decimal(nov["net_pnl"]) == 0
    assert nov.get("return_pct") is None and nov.get("baseline_at") is None and nov.get("closing_at") is None


def test_certified_equity_receipt_requires_same_mark_clock_and_positive_basis(paper):
    path, store = paper
    with store.connect() as db:
        _mark(db, date(2026, 10, 30), "1000")
        _mark(db, date(2026, 11, 30), "1050")
        db.execute("UPDATE paper_equity_by_currency SET measured_at='2026-11-30T18:01:00-03:00' WHERE equity='1050'")
    cutoff = _clock("2026-12-04T18:25:00-03:00")
    materialize(at=cutoff)
    row = _read(path, cutoff, {"mes":"2026-11"})[0][0]
    assert row["baseline_at"] and row["closing_at"] is None and row.get("return_pct") is None


def test_benchmark_uses_known_at_and_only_linkable_months(monkeypatch):
    nov = {"month": "2026-11", "period_state": "COMPLETE", "return_pct": "2"}
    at = _clock("2026-12-04T13:00:00-03:00")
    assert view._merge_benchmarks(dict(nov), at)["rem_pct"] == "1.7"
    release = _clock("2026-12-15T16:00:00-03:00")
    correction = _clock("2026-12-16T16:00:00-03:00")
    monkeypatch.setattr(view, "IPC", (("2026-11", "1.9", "V1", release, "INDEC TEST"),
                                    ("2026-11", "2.1", "V2", correction, "INDEC TEST")))
    first = view._merge_benchmarks(dict(nov), release)
    latest = view._merge_benchmarks(dict(nov), correction)
    assert first["ipc_pct"] == "1.9" and first["ipc_version"] == "V1" and Decimal(first["real_return_pct"]) > 0
    assert latest["ipc_pct"] == "2.1" and latest["ipc_version"] == "V2" and Decimal(latest["real_return_pct"]) < 0
    dec = {"period_state":"COMPLETE", "return_pct":"-3", "ipc_pct":"1.5"}
    linked = view._cumulative([latest, dec])
    assert Decimal(linked["return_pct"]) == Decimal("-1.06")
    assert Decimal(linked["ipc_pct"]) == Decimal("3.6315")
    assert view._cumulative([latest, dec | {"period_state": "PARTIAL"}])["periods"] == 1
    waiting = view._cumulative([latest, dec | {"period_state": "AWAITING_FINAL_CUT"}])
    assert waiting["periods"] == 2 and waiting["return_pct"] is None


def test_external_flow_math_requires_balanced_before_and_after_valuations():
    D = Decimal
    flows = [(D(110), D(220), D(110)), (D(242), D(121), D(-121))]
    assert linked_twr(D(100), D(121), flows) == D(".21")
    assert linked_twr(D(100), D(100)) == 0
    with pytest.raises(ValueError, match="EXTERNAL_FLOW_VALUATION_UNVERIFIED"):
        linked_twr(D(100), D(120), [(D(100), D(120), D(25))])


def _historical_flat_month(db):
    from bt_caucion_paper import record_sale
    db.execute("UPDATE paper_workspace SET created_at='2026-10-01T00:00:00+00:00'")
    close = "2026-11-03T19:00:00+00:00"
    _position(db, "flat-ars", close, 20)
    db.execute("UPDATE paper_positions SET opened_at='2026-11-02T17:00:00+00:00',settlement='A-24HS'")
    db.execute("UPDATE paper_fills SET filled_at='2026-11-02T17:00:00+00:00' WHERE side='BUY_SIMULATED'")
    record_sale(db, "flat-ars", "A-24HS", close, "121", currency="ARS")
    for day, equity, cash, pending, pnl in ((date(2026, 10, 30), "1000", "1000", "0", "0"),
                                          (date(2026, 11, 30), "1020", "899", "121", "20")):
        at = _close_window(day)[0] + timedelta(seconds=30)
        db.execute("""INSERT INTO paper_equity_by_currency
                      VALUES(NULL,?,'ARS',?,'0',?,'0','0','0',?,?)""",
                   (at.isoformat(), cash, pending, pnl, equity))


def test_holiday_publication_uses_native_flat_ledger_without_inventing_old_quality(paper):
    from rc6_counterfactual_close import latest_complete_session
    path, store = paper
    with store.connect() as db:
        _historical_flat_month(db)
        db.execute("INSERT INTO paper_valuation_quality VALUES('ARS','2026-12-04T18:01:00-03:00','STALE_MARKS',1)")
    at = _clock("2026-12-08T13:00:00-03:00")
    day = latest_complete_session(at)
    assert day == date(2026, 12, 4)
    result = materialize(at=at, session=day)
    assert result["session"] == "2026-12-04"
    assert read_snapshots(path, at-timedelta(microseconds=1), ["2026-11"]) == {}
    nov = _read(path, at, {"mes":"2026-11"})[0][0]
    assert nov["sample_size"] == 1 and nov["net_pnl"] == "20"
    assert nov["return_state"] == "LEDGER_RECONSTRUCTED" and Decimal(nov["return_pct"]) == 2
    assert (nov["baseline_equity_ars"], nov["closing_equity_ars"]) == ("1000", "1020")
    receipt = nov["closing_evidence"]
    assert receipt["pending_proceeds_ars"] == "121" and receipt["cash_ars"] == "899"
    assert receipt["quality"] == "RETROSPECTIVE_LEDGER_RECONCILIATION" and receipt["fills"] == 2
    assert len(receipt["ledger_sha256"]) == 64 and nov.get("drawdown_pct") is None
    assert nov["known_at"] == at.isoformat(timespec="microseconds")
    with store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_learning_equity_closes").fetchone()[0] == 0
        assert db.execute("SELECT state FROM paper_valuation_quality").fetchone()[0] == "STALE_MARKS"


@pytest.mark.parametrize("missing", ["open_position", "wrong_cash", "unknown_origin", "family_collateral", "receivable"])
def test_retrospective_flat_mark_fails_closed_on_unreconciled_account(paper, missing):
    _, store = paper
    with store.connect() as db:
        _historical_flat_month(db)
        if missing == "open_position":
            db.execute("UPDATE paper_positions SET closed_at=NULL,status='OPEN'")
            db.execute("DELETE FROM paper_fills WHERE side='SELL_SIMULATED'")
        elif missing == "wrong_cash":
            db.execute("UPDATE paper_equity_by_currency SET cash='900' WHERE equity='1020'")
        elif missing == "unknown_origin":
            db.execute("UPDATE paper_workspace SET created_at='2026-12-01T00:00:00+00:00'")
        elif missing == "family_collateral":
            db.execute("INSERT INTO paper_family_lifecycle VALUES('future','FUTUROS','DLR','ARS','CLOSED','2026-11-10T18:00:00+00:00','0','{}')")
            db.execute("INSERT INTO paper_family_lifecycle_events VALUES('e','future','FUTUROS',NULL,'CLOSED','0','2026-11-10T18:00:00+00:00','{}')")
        else:
            db.execute("DELETE FROM paper_sale_receivables")
    at = _clock("2026-12-08T13:00:00-03:00")
    materialize(at=at, session=date(2026, 12, 4))
    nov = _read(paper[0], at, {"mes":"2026-11"})[0][0]
    assert nov.get("return_pct") is None and nov["return_state"] == "NO_VERIFICADO"


def test_existing_macro_source_publishes_ipc_revisions_without_retroactive_knowledge(paper):
    path, store = paper
    with store.connect() as db:
        _historical_flat_month(db)
        db.execute("""CREATE TABLE financial_series(source,indicator,observed_date,value,unit,fetched_at,
                       PRIMARY KEY(source,indicator,observed_date))""")
    initial = _clock("2026-12-08T13:00:00-03:00")
    materialize(at=initial, session=date(2026, 12, 4))
    assert _read(path, initial, {"mes":"2026-11"})[0][0]["ipc_state"] == "PENDING"
    received = _clock("2026-12-15T16:10:00-03:00")
    published = received + timedelta(minutes=1)
    with store.connect() as db:
        db.execute("INSERT INTO financial_series VALUES('INDEC / datos.gob.ar','IPC mensual INDEC','2026-11-01',1.9,'% mensual',?)",
                   (received.isoformat(),))
    assert materialize_benchmarks(at=published)["published"] == 1
    assert read_benchmarks(path, published-timedelta(microseconds=1), ["2026-11"]) == ()
    first = _read(path, published, {"mes":"2026-11"})[0][0]
    assert first["ipc_pct"] == "1.9" and first["ipc_state"] == "OBSERVED"
    assert first["ipc_known_at"] == published.isoformat() and Decimal(first["real_return_pct"]) > 0
    corrected = published + timedelta(days=1)
    with store.connect() as db:
        db.execute("UPDATE financial_series SET value=2.1,fetched_at=?", (corrected.isoformat(),))
    assert materialize_benchmarks(at=corrected)["published"] == 1
    latest = _read(path, corrected, {"mes":"2026-11"})[0][0]
    assert latest["ipc_pct"] == "2.1" and latest["ipc_version"] != first["ipc_version"]
    assert Decimal(latest["real_return_pct"]) < 0
    assert _read(path, published, {"mes":"2026-11"})[0][0]["ipc_pct"] == "1.9"
    assert materialize_benchmarks(at=corrected+timedelta(minutes=1))["published"] == 0


def test_equity_budget_does_not_discard_completed_native_close_totals(paper, monkeypatch):
    import sqlite3
    import rc6_monthly_learning as monthly
    _, store = paper
    with store.connect() as db:
        _position(db, "closed", "2026-11-30T20:00:00+00:00", 7)
    def over_budget(*args):
        error = sqlite3.OperationalError("interrupted")
        error.sqlite_errorname = "SQLITE_INTERRUPT"
        raise error
    monkeypatch.setattr(monthly, "_portfolio_return", over_budget)
    at = _clock("2026-12-08T13:00:00-03:00")
    materialize(at=at, session=date(2026, 12, 4))
    nov = _read(paper[0], at, {"mes":"2026-11"})[0][0]
    assert nov["sample_size"] == 1 and nov["net_pnl"] == "7" and nov.get("return_pct") is None
    assert nov["return_error"] == "SQLITE_INTERRUPT"


@pytest.fixture
def flat_with_settled_cauciones(paper, tmp_path):
    """Native six-row/sealed-fee authority; no broker-fee attestation is invented."""
    import json
    import sqlite3
    from test_rc6_a150_caucion_ro_provenance import _six_legacy_matured, LEGACY_AUTHORITY
    from scripts.rc6_caucion_fee_restatement_apply import apply_restatement
    from bt_caucion_paper import CaucionBook
    from cd_spot_ledger import ADMIN_CANCEL_AUTHORITY, cancel_open_paper_position

    legacy_root = tmp_path / "legacy"
    legacy_root.mkdir()
    legacy = _six_legacy_matured(legacy_root)
    with sqlite3.connect(legacy) as seed:
        rows = seed.execute("SELECT * FROM paper_cauciones").fetchall()
    path, store = paper
    with store.connect() as db:
        db.executemany("INSERT INTO paper_cauciones VALUES(" + ",".join("?" for _ in range(18)) + ")", rows)
        for row in db.execute("SELECT * FROM paper_cauciones").fetchall():
            body = {"paper_id": row["paper_id"], "mode": "PAPER_CAUCION_PLAN", "promotion_allowed": False,
                    "data_certified": False, "status": "PLACED_SIMULATED",
                    "selected": {"principal": row["principal"], "gross_interest": row["gross_interest"], "fees": row["total_fees"]},
                    "manifest": {"offers": [{"instrument_id": row["instrument_id"], "fee_authority": LEGACY_AUTHORITY}]}}
            db.execute("INSERT INTO paper_caucion_allocations VALUES(?,?,?,?,?)",
                       (row["request_id"], "fixture-only", row["opened_at"], json.dumps(body), row["paper_id"]))
    known = _clock("2026-10-28T05:00:00+00:00")
    origin = {"candidate_sha": "a" * 40, "candidate_tree": "c" * 40, "deploy_sha": "d" * 40,
              "run_id": "40700000000", "run_attempt": "1", "quiescence_mode": "CLOSED",
              "owner_approval_comment_id": 1001, "owner_deferred_comment_id": 1002, "owner_intraday_comment_id": None}
    apply_restatement(path, "a" * 40, now=known, origin=origin)
    with store.connect() as db:
        net = CaucionBook(None).cash_effect("ARS", _clock("2026-10-30T20:00:30+00:00"), connection=db)
        _historical_flat_month(db)
        db.execute("UPDATE paper_workspace SET created_at='2026-08-01T00:00:00+00:00'")
        for row in db.execute("SELECT id,cash,equity,realized_pnl FROM paper_equity_by_currency").fetchall():
            db.execute("UPDATE paper_equity_by_currency SET cash=?,equity=?,realized_pnl=? WHERE id=?",
                       (str(Decimal(row["cash"])+net), str(Decimal(row["equity"])+net),
                        str(Decimal(row["realized_pnl"])+net), row["id"]))
        _position(db, "admin-void", "2026-10-20T04:34:28+00:00", 0, sell=False)
        db.execute("""UPDATE paper_positions SET opened_at='2026-10-19T18:51:58+00:00',status='OPEN',closed_at=NULL,
                   exit_price=NULL,exit_cost=NULL,gross_pnl=NULL,net_pnl=NULL,close_reason=NULL WHERE paper_id='admin-void'""")
        db.execute("UPDATE paper_fills SET filled_at='2026-10-19T18:51:58+00:00' WHERE paper_id='admin-void'")
        db.execute("INSERT INTO paper_exit_intents VALUES('admin-void','EXIT_PENDING_MARKET_CLOSED','EOD_PAPER',"
                   "'2026-10-19T21:00:00+00:00','OUTSIDE_PAPER_EXECUTION_WINDOW','2026-10-19T21:00:00+00:00',0)")
        cancel_open_paper_position(db, "admin-void", "2026-10-20T04:34:28+00:00", ADMIN_CANCEL_AUTHORITY)
    return path, store, net


def test_monthly_flat_boundaries_include_only_sealed_matured_caucion_net_once(flat_with_settled_cauciones):
    path, store, net = flat_with_settled_cauciones
    with store.connect() as db:
        original = [tuple(row) for row in db.execute("SELECT * FROM paper_cauciones ORDER BY paper_id")]
        marks = [tuple(row) for row in db.execute("SELECT * FROM paper_equity_by_currency ORDER BY id")]
    at = _clock("2026-12-08T13:00:00-03:00")
    materialize(at=at, session=date(2026, 12, 4))
    nov = _read(path, at, {"mes": "2026-11"})[0][0]
    assert nov["return_state"] == "LEDGER_RECONSTRUCTED"
    assert Decimal(nov["baseline_equity_ars"]) == 1000 + net
    assert Decimal(nov["closing_equity_ars"]) == 1020 + net
    assert Decimal(nov["return_pct"]) == 100 * (Decimal(1020 + net)/Decimal(1000 + net)-1)
    assert nov["net_pnl"] == "20" and nov["sample_size"] == 1
    assert nov["baseline_evidence"]["matured_cauciones"] == nov["closing_evidence"]["matured_cauciones"] == 6
    assert Decimal(nov["closing_evidence"]["caucion_net_ars"]) == net
    assert Decimal(nov["closing_evidence"]["cash_ars"]) == 899 + net
    assert nov["closing_evidence"]["pending_proceeds_ars"] == "121"
    assert len(nov["closing_evidence"]["caucion_ledger_sha256"]) == 64
    assert nov["closing_evidence"]["administrative_voids"] == 1
    assert nov["closing_evidence"]["administrative_void_net_cash_ars"] == "0"
    assert len(nov["closing_evidence"]["administrative_void_sha256"]) == 64
    with store.connect() as db:
        assert [tuple(row) for row in db.execute("SELECT * FROM paper_cauciones ORDER BY paper_id")] == original
        assert [tuple(row) for row in db.execute("SELECT * FROM paper_equity_by_currency ORDER BY id")] == marks
        assert db.execute("SELECT COUNT(*) FROM paper_learning_equity_closes").fetchone()[0] == 0


def test_caucion_boundary_projection_keeps_original_fees_before_later_restatement(flat_with_settled_cauciones):
    import rc6_monthly_learning as monthly
    from bt_caucion_paper import CaucionBook
    _, store, net = flat_with_settled_cauciones
    with store.connect() as db:
        before = _clock("2026-09-01T12:00:00-03:00")
        old, old_proof = monthly._matured_caucion_cash(db, before)
        assert old == Decimal("16.80") and old > net
        assert old == CaucionBook(None).cash_effect("ARS", before, connection=db)
        later, new_proof = monthly._matured_caucion_cash(db, _clock("2026-10-30T17:00:00-03:00"))
        assert later == net and old_proof["caucion_ledger_sha256"] != new_proof["caucion_ledger_sha256"]


@pytest.mark.parametrize("damage", ["missing_fee_receipt", "unsettled_at_boundary", "wrong_historical_body", "other_family_cash",
                                   "cancel_receipt", "cancel_buy", "cancel_event"])
def test_matured_caucion_extension_still_rejects_unproven_cash(flat_with_settled_cauciones, damage):
    path, store, _ = flat_with_settled_cauciones
    with store.connect() as db:
        if damage == "missing_fee_receipt":
            db.execute("DROP TRIGGER paper_caucion_fee_restatements_no_delete")
            db.execute("DELETE FROM paper_caucion_fee_restatements WHERE paper_id=(SELECT paper_id FROM paper_cauciones LIMIT 1)")
        elif damage == "unsettled_at_boundary":
            db.execute("UPDATE paper_cauciones SET settled_at='2026-12-01T20:00:00+00:00'")
        elif damage == "wrong_historical_body":
            db.execute("UPDATE paper_equity_by_currency SET cash='999' WHERE realized_pnl>'20'")
        elif damage == "cancel_receipt":
            db.execute("DELETE FROM paper_admin_cancellations WHERE paper_id='admin-void'")
        elif damage == "cancel_buy":
            db.execute("UPDATE paper_fills SET costs='0' WHERE paper_id='admin-void'")
        elif damage == "cancel_event":
            db.execute("DELETE FROM paper_events WHERE paper_id='admin-void'")
        else:
            db.execute("INSERT INTO paper_family_lifecycle VALUES('future','FUTUROS','DLR','ARS','CLOSED','2026-10-20T18:00:00+00:00','0','{}')")
            db.execute("INSERT INTO paper_family_lifecycle_events VALUES('e','future','FUTUROS',NULL,'CLOSED','0','2026-10-20T18:00:00+00:00','{}')")
    at = _clock("2026-12-08T13:00:00-03:00")
    materialize(at=at, session=date(2026, 12, 4))
    nov = _read(path, at, {"mes": "2026-11"})[0][0]
    assert nov.get("return_pct") is None and nov["return_state"] == "NO_VERIFICADO"


def test_administrative_void_is_still_exposure_before_its_actual_clock(flat_with_settled_cauciones):
    import rc6_monthly_learning as monthly
    _, store, _ = flat_with_settled_cauciones
    with store.connect() as db:
        profile = db.execute("SELECT initial_capital_json FROM paper_workspace").fetchone()[0]
        mark = dict(db.execute("SELECT * FROM paper_equity_by_currency ORDER BY id LIMIT 1").fetchone())
        mark["measured_at"] = "2026-10-19T20:00:00+00:00"
        with pytest.raises(ValueError, match="ARS_FLAT_OPEN_POSITION"):
            monthly._flat_equity_receipt(db, mark, profile)

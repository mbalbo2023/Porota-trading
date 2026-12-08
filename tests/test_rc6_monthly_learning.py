from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker
from cg_paper_workspace import runtime_store
from rc6_monthly_learning import (
    _close_window, _trading_days, linked_twr, materialize, read_snapshots, record_equity_close,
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
    cutoff = _clock("2026-12-04T18:10:00-03:00")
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
    clock = when + timedelta(minutes=10)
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
    cutoff = _clock("2026-12-04T18:10:00-03:00")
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
    cutoff = _clock("2026-12-04T18:10:00-03:00")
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

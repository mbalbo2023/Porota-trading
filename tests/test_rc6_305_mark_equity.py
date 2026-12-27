"""One checked ledger cut per locked valuation. No cash reuse across calls."""
from contextlib import closing
from decimal import Decimal
import sqlite3

import pytest

import be_paper_engine as engine
from bs_instrument_contracts import CASH_CURRENCIES, aware_datetime
import bt_caucion_paper as settlement_ledger
from bt_caucion_paper import _pending_from_sales, pending_proceeds
import test_production_paper_v1634 as spot
import test_rc6_fi_market_sale_authority as native
from test_rc6_fixed_income_event_ledger import BOOKED, KNOWN, apply, lot, receipt


partial_spot = spot.partial_spot


def checked_mark(broker, cutoff, monkeypatch):
    """Count actual reconciliations and compare to separate cash and settlement reads."""
    positions, settlements = [], []
    project = broker._positions_at

    def observed_positions(at, connection):
        assert connection.in_transaction and at == aware_datetime(cutoff)
        with closing(sqlite3.connect(broker.store.path, timeout=0)) as rival:
            with pytest.raises(sqlite3.OperationalError) as blocked:
                rival.execute("BEGIN IMMEDIATE")
            assert blocked.value.sqlite_errorcode == sqlite3.SQLITE_BUSY
        positions.append(connection)
        return project(at, connection)

    def observed_pending(connection, at, currency, native_pending):
        assert connection.in_transaction and aware_datetime(at) == aware_datetime(cutoff)
        settlements.append((currency, connection))
        return _pending_from_sales(connection, at, currency, native_pending)

    with monkeypatch.context() as watch:
        watch.setattr(broker, "_positions_at", observed_positions)
        watch.setattr(settlement_ledger, "_pending_from_sales", observed_pending)
        result = broker.mark_equity({}, as_of=cutoff)
    assert len(positions) == 1
    assert settlements == [(name, positions[0]) for name in sorted(CASH_CURRENCIES)]
    assert set(result) == CASH_CURRENCIES
    with closing(broker.store.connect()) as db:
        for currency, amounts in result.items():
            assert amounts["cash"] == broker._cash(cutoff, currency)
            assert amounts["pending_proceeds"] == pending_proceeds(broker.store, cutoff, currency)
            row = db.execute("""SELECT * FROM paper_equity_by_currency
                WHERE currency=? ORDER BY id DESC LIMIT 1""", (currency,)).fetchone()
            assert row["measured_at"] == cutoff
            assert {key: Decimal(row[key]) for key in amounts} == amounts
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    return result


@pytest.mark.parametrize("currency", ["ARS", "USD_MEP", "USD_CCL"])
@pytest.mark.parametrize("settlement", ["A-24HS", "INMEDIATA"])
def test_partial_sales_preserve_history_and_unsettled_proceeds(partial_spot, monkeypatch, currency, settlement):
    broker, position, quote, sell = partial_spot(settlement, currency)
    assert broker._close(position, sell(), "TEST")
    assert broker._close(broker.store.open_positions()[0], sell(2, "100", "105"), "TEST")
    # Revisit earlier cuts after the entire lot has closed.
    for cutoff, proceeds, equity in (
            (sell(2).observed_at, "1060.3760", "10051.3060"),
            (quote.observed_at, "0", "9992.1300"),
            (sell().observed_at, "436.0520", "10027.7020")):
        amounts = checked_mark(broker, cutoff, monkeypatch)[currency]
        pending = Decimal(proceeds) if settlement == "A-24HS" else Decimal(0)
        assert amounts["pending_proceeds"] == pending
        assert amounts["cash"] == Decimal("8990.9300") + Decimal(proceeds) - pending
        assert amounts["equity"] == Decimal(equity)
    with pytest.raises(ValueError, match="CASH_CLOCK_ROLLBACK"):
        broker._cash(quote.observed_at, currency, for_execution=True)


@pytest.mark.parametrize("depth,remaining,equity", [(320, "68", "998.503600"), (1000, "0", "998.760000")])
def test_native_sale_keeps_signed_depth_and_cash_pending(tmp_path, monkeypatch, depth, remaining, equity):
    store, paper_id, key, decision, book, _, _ = native.setup(
        tmp_path, monkeypatch, ticker="AL30", family="BONOS", settlement="A-24HS", bid_qty=depth)
    book(30, 100)
    proof = native.authority.attest_market_sale_book2(
        store.path, decision_key=decision, signing_key_path=key, release=native.RELEASE)
    cutoff = (native.AT + 50 * native.MILLISECOND).isoformat()
    broker = engine.PaperBroker(store, initial_cash="1000")
    sale = native.apply_paper_market_sale(store, broker, paper_id=paper_id, applied_at=cutoff, witness=proof)
    assert Decimal(sale["residual_after"]) == Decimal(remaining)
    amounts = checked_mark(broker, cutoff, monkeypatch)["ARS"]
    assert amounts["pending_proceeds"] == Decimal(sale["net_proceeds"])
    assert amounts["cash"] == Decimal("899.39")
    assert amounts["equity"] == Decimal(equity)


def test_same_cut_rechecks_coupon_currency_and_execution_clock(tmp_path, monkeypatch):
    store, settled = lot(tmp_path)
    broker = engine.PaperBroker(store, initial_cash="1000", initial_cash_usd="100")
    assert checked_mark(broker, BOOKED, monkeypatch)["USD"]["cash"] == 100
    apply(store, receipt(settled))
    values = checked_mark(broker, BOOKED, monkeypatch)
    assert values["ARS"]["cash"] == Decimal("899.39")
    assert values["USD"]["cash"] == 102
    assert values["USD_MEP"]["cash"] == values["USD_CCL"]["cash"] == 0
    assert checked_mark(broker, KNOWN, monkeypatch)["USD"]["cash"] == 100
    with pytest.raises(ValueError, match="CASH_CLOCK_ROLLBACK"):
        broker._cash(KNOWN, "USD", for_execution=True)
    with closing(store.connect()) as db, db:
        db.execute("UPDATE paper_fi_cash_entries SET amount='999'")
    with pytest.raises(ValueError, match="FI_PORTFOLIO_EVENT_CASH_CONFLICT"):
        broker.mark_equity({}, as_of=BOOKED)


def test_repeated_mark_cannot_reuse_a_corrupt_settlement(partial_spot, monkeypatch):
    broker, position, _, sell = partial_spot("A-24HS")
    assert broker._close(position, sell(), "TEST")
    cutoff = sell().observed_at
    assert checked_mark(broker, cutoff, monkeypatch)["ARS"]["pending_proceeds"] > 0
    with closing(broker.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert broker._cash(cutoff, "ARS", connection=db, for_execution=True) == Decimal("8990.9300")
        db.execute("UPDATE paper_spot_sales SET basis='UNKNOWN'")
        with pytest.raises(ValueError) as execution:
            broker._cash(cutoff, "ARS", connection=db, for_execution=True)
    with pytest.raises(ValueError) as direct:
        broker._cash(cutoff, "ARS")
    with pytest.raises(ValueError) as valuation:
        broker.mark_equity({}, as_of=cutoff)
    assert str(valuation.value) == str(direct.value) == str(execution.value)
    with closing(broker.store.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM paper_equity_by_currency").fetchone()[0] == len(CASH_CURRENCIES)


@pytest.mark.parametrize("stage", ["before_cash", "last_settlement"])
def test_same_connection_mutation_aborts_the_whole_valuation(partial_spot, monkeypatch, stage):
    broker, position, quote, _ = partial_spot()
    original = broker.cauciones.cash_and_valuation_by_currency

    def mutate(db):
        db.execute("UPDATE paper_positions SET entry_price='555' WHERE paper_id=?", (position["paper_id"],))

    def changed_valuation(currencies, at, *, connection):
        result = original(currencies, at, connection=connection)
        mutate(connection)
        return result

    def changed_pending(connection, at, currency, native_pending):
        result = _pending_from_sales(connection, at, currency, native_pending)
        if currency == max(CASH_CURRENCIES):
            mutate(connection)
        return result

    if stage == "before_cash":
        monkeypatch.setattr(broker.cauciones, "cash_and_valuation_by_currency", changed_valuation)
    else:
        monkeypatch.setattr(settlement_ledger, "_pending_from_sales", changed_pending)
    with pytest.raises(ValueError, match="PAPER_EQUITY_LEDGER_CHANGED"):
        broker.mark_equity({}, as_of=quote.observed_at)
    with closing(broker.store.connect()) as db:
        assert db.execute("SELECT entry_price FROM paper_positions").fetchone()[0] == position["entry_price"]
        for table in ("paper_equity", "paper_equity_by_currency", "paper_equity_reconciliation"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def _trace_mark_reads(broker, monkeypatch):
    statements = []
    connect = broker.store.connect

    def traced():
        db = connect()
        db.set_trace_callback(lambda sql: statements.append(sql) if (
            sql.lstrip().upper().startswith('SELECT') and 'FROM paper_position_marks' in sql) else None)
        return db

    monkeypatch.setattr(broker.store, 'connect', traced)
    return statements


@pytest.mark.parametrize('periodic', [False, True])
def test_equity_never_reads_marks_for_an_empty_pit_portfolio(partial_spot, monkeypatch, periodic):
    broker, position, quote, sell = partial_spot()
    assert broker._close(position, sell(2, '100'), 'TEST')
    with closing(broker.store.connect()) as db, db:
        db.execute('INSERT INTO paper_position_marks VALUES(?,?,?,?)',
                   (position['paper_id'], '110', quote.book_at, quote.observed_at))
    mark_reads = _trace_mark_reads(broker, monkeypatch)
    result = broker.mark_equity({}, as_of=sell(2, '100').observed_at, periodic=periodic)
    assert result['ARS']['exposure'] == 0
    assert not mark_reads


@pytest.mark.parametrize('periodic', [False, True])
@pytest.mark.parametrize('future_clock', [None, 'book_at', 'marked_at'])
def test_equity_fallback_reads_only_the_pit_open_position_and_checks_both_clocks(
        partial_spot, monkeypatch, periodic, future_clock):
    broker, position, quote, sell = partial_spot()
    assert broker._close(position, sell(2, '100'), 'TEST')
    # The position is CLOSED now, but OPEN at this historical cut. Offset
    # timestamps must compare by instant; the other marks are unrelated.
    clocks = {'book_at': '2026-08-25T11:00:00-03:00',
              'marked_at': '2026-08-25T14:00:00+00:00'}
    if future_clock:
        clocks[future_clock] = '2026-08-25T11:00:01-03:00'
    with closing(broker.store.connect()) as db, db:
        db.executemany('INSERT INTO paper_position_marks VALUES(?,?,?,?)', [
            (position['paper_id'], '110', clocks['book_at'], clocks['marked_at']),
            *[(f'history-{i}', '99999', quote.book_at, quote.observed_at) for i in range(200)]])
    mark_reads = _trace_mark_reads(broker, monkeypatch)
    result = broker.mark_equity({}, as_of=quote.observed_at, periodic=periodic)
    expected = Decimal(position['entry_price']) if future_clock else Decimal('110')
    assert result['ARS']['exposure'] == expected * Decimal(position['quantity'])
    assert result['ARS']['realized_pnl'] == 0
    assert len(mark_reads) == 1 and "WHERE paper_id IS " in mark_reads[0]
    assert position['paper_id'] in mark_reads[0] and 'history-' not in mark_reads[0]
    with closing(broker.store.connect()) as db:
        quality = db.execute("SELECT state,stale_positions FROM paper_valuation_quality WHERE currency='ARS'").fetchone()
        assert tuple(quality) == ('STALE_MARKS', 1)
        assert db.execute('SELECT count(*) FROM paper_position_marks').fetchone()[0] == 201
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


def test_equity_uses_fresh_book_without_loading_any_fallback_mark(partial_spot, monkeypatch):
    broker, position, quote, _ = partial_spot()
    with closing(broker.store.connect()) as db, db:
        db.execute('INSERT INTO paper_position_marks VALUES(?,?,?,?)',
                   (position['paper_id'], '50', quote.book_at, quote.observed_at))
    mark_reads = _trace_mark_reads(broker, monkeypatch)
    result = broker.mark_equity({quote.symbol: quote}, as_of=quote.observed_at)
    assert result['ARS']['exposure'] == quote.bid * Decimal(position['quantity'])
    assert not mark_reads
    with closing(broker.store.connect()) as db:
        assert Decimal(db.execute('SELECT mark_price FROM paper_position_marks').fetchone()[0]) == quote.bid
        quality = db.execute("SELECT state,stale_positions FROM paper_valuation_quality WHERE currency='ARS'").fetchone()
        assert tuple(quality) == ('CURRENT', 0)

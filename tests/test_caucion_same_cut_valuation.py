"""One complete caucion proof for the four-currency equity writer cut."""
from contextlib import closing
from decimal import Decimal

import pytest

from be_paper_engine import PaperBroker, PaperStore
from bs_instrument_contracts import CASH_CURRENCIES
import bt_caucion_paper as caucions
from test_production_paper_v1634 import caucion_offer


AT = '2026-08-28T11:00:00-03:00'
FIRST = '2026-08-31T15:00:00-03:00'
LAST = '2026-09-01T15:00:00-03:00'


@pytest.fixture
def book(tmp_path):
    broker = PaperBroker(PaperStore(str(tmp_path / 'caucions.db')), initial_cash='10000',
                         initial_cash_usd='10000',
                         initial_cash_by_currency={'USD_MEP': '10000', 'USD_CCL': '10000'})
    for currency, payment, maturity in [('ARS', 'UPFRONT', FIRST), ('USD', 'MATURITY', FIRST),
                                          ('USD_MEP', 'MATURITY', LAST), ('USD_CCL', 'UPFRONT', LAST)]:
        offer = caucion_offer(instrument_id='CAUCION-' + currency, currency=currency,
                              fee_payment=payment, maturity_at=maturity)
        broker.place_caucion(offer, '1000', currency, AT)
    assert len(broker.settle_cauciones(FIRST)) == 2
    assert len(broker.settle_cauciones(LAST)) == 2
    return broker


@pytest.mark.parametrize('cut', ['2026-08-28T10:59:00-03:00', AT, FIRST, LAST])
def test_locked_mark_projects_once_and_matches_independent_cash_and_valuation(book, cut, monkeypatch):
    units = sorted(CASH_CURRENCIES)
    expected = {unit: (book._cash(cut, unit), book.cauciones.valuation(cut, unit)) for unit in units}
    calls = []
    original = caucions.paper_caucion_economic_projection

    def counted(connection, rows, *, as_of=None):
        assert connection.in_transaction
        # The projection accepts an iterable (possibly a lazy SQLite cursor).
        # Count the validated projection without consuming the input early.
        projected = original(connection, rows, as_of=as_of)
        calls.append((len(projected), as_of))
        return projected

    monkeypatch.setattr(caucions, 'paper_caucion_economic_projection', counted)
    marks = book.mark_equity({}, as_of=cut)
    assert calls == [(4, cut)]
    for unit in units:
        cash, valuation = expected[unit]
        actual = marks[unit]
        assert actual['cash'] == cash
        assert actual['caucion_principal'] == valuation['principal']
        assert actual['caucion_accrued'] == valuation['accrued']
        assert actual['unrealized_pnl'] == valuation['unrealized']
        assert actual['realized_pnl'] == valuation['realized']
        assert actual['equity'] == cash + valuation['principal'] + valuation['accrued']
    if cut == FIRST:
        assert marks['ARS']['caucion_principal'] == marks['USD']['caucion_principal'] == 0
        assert marks['USD_MEP']['caucion_principal'] == marks['USD_CCL']['caucion_principal'] == 1000
    # No reuse in execution outside the valuation call, including same-clock access.
    assert book._cash(LAST, 'ARS', for_execution=True) == Decimal('10002')
    assert len(calls) == 2


def test_non_requested_currency_corruption_cannot_hide_or_reuse_previous_cut(book):
    book.mark_equity({}, as_of=FIRST)
    with closing(book.store.connect()) as db, db:
        db.execute("UPDATE paper_cauciones SET total_fees='999' WHERE currency='USD_CCL'")
    with pytest.raises(ValueError, match='CAUCION_LEDGER') as standalone:
        book._cash(FIRST, 'ARS')
    with closing(book.store.connect()) as db, db:
        db.execute('BEGIN')
        with pytest.raises(ValueError) as aggregate:
            book.cauciones.cash_and_valuation_by_currency(('ARS',), FIRST, connection=db)
    with pytest.raises(ValueError) as marking:
        book.mark_equity({}, as_of=FIRST)
    assert str(standalone.value) == str(aggregate.value) == str(marking.value)
    with closing(book.store.connect()) as db:
        assert db.execute('SELECT COUNT(*) FROM paper_equity_by_currency').fetchone()[0] == len(CASH_CURRENCIES)
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


def test_aggregate_requires_pinned_transaction(book):
    with closing(book.store.connect()) as db:
        assert not db.in_transaction
        with pytest.raises(ValueError, match='CAUCION_PROJECTION_TRANSACTION_REQUIRED'):
            book.cauciones.cash_and_valuation_by_currency(('ARS',), AT, connection=db)

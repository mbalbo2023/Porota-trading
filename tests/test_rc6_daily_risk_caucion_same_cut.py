"""Daily risk shares caucion validation only inside one unchanged WAL cut."""
from contextlib import closing

import pytest

from test_caucion_same_cut_valuation import AT, FIRST, LAST, book as caucion_book


@pytest.fixture
def risk_book(caucion_book):
    # The placement fixture already persisted its original risk configuration;
    # do not change its daily limit while testing a historical opening cut.
    assert caucion_book.daily_risk is not None
    return caucion_book


def count_projections(book, monkeypatch):
    calls = []
    original = book.cauciones.positions

    def counted(**kwargs):
        calls.append(kwargs.copy())
        return original(**kwargs)

    monkeypatch.setattr(book.cauciones, 'positions', counted)
    return calls


@pytest.mark.parametrize('cut', [AT, FIRST, LAST])
def test_one_validation_matches_independent_currency_daily_results(risk_book, monkeypatch, cut):
    book = risk_book
    balances = dict(book.initial_balances)
    calls = count_projections(book, monkeypatch)
    with closing(book.store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('SAVEPOINT reference')
        expected = {}
        for currency, capital in sorted(balances.items()):
            with monkeypatch.context() as patch:
                patch.setattr(book, 'initial_balances', {currency: capital})
                expected.update(book.daily_risk.evaluate(cut, connection=db))
        assert len(calls) == 4
        persisted = [tuple(r) for r in db.execute('SELECT * FROM paper_daily_risk ORDER BY currency')]
        db.execute('ROLLBACK TO reference')
        db.execute('RELEASE reference')
        calls.clear()
        actual = book.daily_risk.evaluate(cut, connection=db)
        assert actual == expected
        assert all(r['state'] == 'READY' for r in actual.values())
        assert [tuple(r) for r in db.execute('SELECT * FROM paper_daily_risk ORDER BY currency')] == persisted
        assert calls == [{'connection': db}]
        assert db.in_transaction
        assert db.execute('SELECT real_orders_sent FROM observer_state').fetchone()[0] == 0


def test_caucion_mutation_trigger_fences_cached_projection(risk_book, monkeypatch):
    book = risk_book
    calls = count_projections(book, monkeypatch)
    with closing(book.store.connect()) as db, db:
        db.execute("""CREATE TEMP TRIGGER mutate_other_caucion AFTER INSERT ON paper_daily_risk
                    WHEN NEW.currency='ARS' BEGIN
                      UPDATE paper_cauciones SET total_fees='999' WHERE currency='USD_CCL';
                    END""")
        db.execute('BEGIN IMMEDIATE')
        result = book.daily_risk.evaluate(LAST, connection=db)
        assert result['ARS']['state'] == 'READY'
        # Even USD must block: validation always covers every currency.
        assert all(r['state'] == 'INVALID_LEDGER' for k, r in result.items() if k != 'ARS')
        assert len(calls) == 4


def test_caucion_same_clock_call_after_damage_and_rollback_revalidates(risk_book):
    book = risk_book
    with closing(book.store.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        before = book.daily_risk.evaluate(LAST, connection=db)
        db.execute('SAVEPOINT damaged')
        db.execute("UPDATE paper_cauciones SET total_fees='999' WHERE currency='USD_CCL'")
        invalid = book.daily_risk.evaluate(LAST, connection=db)
        assert all(r['state'] == 'INVALID_LEDGER' for r in invalid.values())
        db.execute('ROLLBACK TO damaged')
        db.execute('RELEASE damaged')
        assert book.daily_risk.evaluate(LAST, connection=db) == before


def test_autocommit_caucion_validation_does_not_share_unpinned_source(risk_book, monkeypatch):
    book = risk_book
    calls = count_projections(book, monkeypatch)
    with closing(book.store.connect()) as db:
        db.isolation_level = None
        assert all(r['state'] == 'READY' for r in book.daily_risk.evaluate(LAST, connection=db).values())
        assert [kwargs['currency'] for kwargs in calls] == sorted(book.initial_balances)

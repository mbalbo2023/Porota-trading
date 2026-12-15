"""The ledger walk is shared only inside one unchanged SQLite valuation."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from be_paper_engine import PaperBroker, PaperStore


AT = datetime(2026, 12, 15, 17, tzinfo=timezone.utc)
CURRENCIES = ("ARS", "USD", "USD_CCL", "USD_MEP")


@pytest.fixture
def book(tmp_path, monkeypatch):
    store = PaperStore(str(tmp_path / "risk.sqlite"))
    broker = PaperBroker(store, initial_cash_by_currency=dict.fromkeys(CURRENCIES, 1000),
                         daily_loss_pct="5", daily_soft_stop_pct="4")
    with closing(store.connect()) as db, db:
        for index, currency in enumerate(CURRENCIES):
            # The ARS hard loss writes the latch and event during the walk.
            gross = -60 if currency == "ARS" else 2 + index
            opened = (AT - timedelta(minutes=2)).isoformat()
            closed = (AT - timedelta(minutes=1)).isoformat()
            db.execute("""INSERT INTO paper_positions(
                paper_id,source,strategy_version,symbol,asset_class,settlement,status,quantity,entry_price,
                entry_cost,stop_price,target_price,opened_at,closed_at,exit_price,exit_cost,
                gross_pnl,net_pnl,close_reason,features_json,currency) VALUES(
                ?,'PRODUCTION_PAPER','fixture',?,'ACCIONES','INMEDIATA','CLOSED','1','100',
                '1','99','101',?,?,?,'1',?,?,'TARGET','{}',?)""",
                (currency, "T" + str(index), opened, closed, 100 + gross, gross, gross - 2, currency))
            db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
                       VALUES(?,'PRODUCTION_PAPER','SELL_SIMULATED',?,'1',?,'1','0')""",
                       (currency, closed, 100 + gross))
    monkeypatch.setattr(broker, "_positions_at", Mock(wraps=broker._positions_at))
    return broker


@pytest.mark.parametrize("latch", [False, True])
def test_shared_walk_matches_independent_currency_results_and_writes(book, monkeypatch, latch):
    if not latch:
        book.daily_risk.limit_pct = Decimal(10)
    balances = dict(book.initial_balances)
    with closing(book.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("SAVEPOINT reference")
        independent = {}
        for currency in CURRENCIES:
            with monkeypatch.context() as patch:
                patch.setattr(book, "initial_balances", {currency: balances[currency]})
                independent.update(book.daily_risk.evaluate(AT, connection=db))
        assert book._positions_at.call_count == 4
        def writes():
            return [list(map(tuple, db.execute("SELECT * FROM " + name + " ORDER BY rowid")))
                    for name in ("paper_risk_capital", "paper_daily_risk", "paper_events", "paper_exit_intents",
                                 "paper_notification_outbox")]
        expected = writes()
        db.execute("ROLLBACK TO reference")
        db.execute("RELEASE reference")
        book._positions_at.reset_mock()
        actual = book.daily_risk.evaluate(AT, connection=db)
        assert actual == independent and writes() == expected
        assert actual["ARS"]["state"] == ("LATCHED" if latch else "READY")
        assert [actual[key]["daily_pnl"] for key in CURRENCIES] == ["-62", "1", "2", "3"]
        # The alert trigger writes an outbox row and fences the previous snapshot.
        assert book._positions_at.call_count == (2 if latch else 1)


def test_no_reuse_within_later_calls_even_at_same_instant_or_after_rollback(book):
    with closing(book.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        before = book.daily_risk.evaluate(AT, connection=db)
        db.execute("SAVEPOINT damaged")
        db.execute("UPDATE paper_fills SET costs='999' WHERE paper_id='USD'")
        invalid = book.daily_risk.evaluate(AT, connection=db)
        assert invalid["ARS"]["state"] == "LATCHED"
        assert all(invalid[k]["state"] == "INVALID_LEDGER" for k in CURRENCIES[1:])
        db.execute("ROLLBACK TO damaged")
        db.execute("RELEASE damaged")
        assert book.daily_risk.evaluate(AT, connection=db) == before
    assert book.daily_risk.evaluate(AT) == before


def test_clock_rollback_keeps_reuse_and_veto_rules_without_a_walk(book):
    actual = book.daily_risk.evaluate(AT)
    book._positions_at.reset_mock()
    fresh = book.daily_risk.evaluate(AT - timedelta(seconds=30))
    assert all(fresh[key]["state"] == actual[key]["state"] for key in CURRENCIES)
    assert all(row["clock_skew_seconds"] == 30 for row in fresh.values())
    blocked = book.daily_risk.evaluate(AT - timedelta(seconds=121))
    assert all(row["state"] == "CLOCK_ROLLBACK" for row in blocked.values())
    book._positions_at.assert_not_called()


def test_unexpected_trigger_mutation_fences_the_prior_projection(book):
    book.daily_risk.limit_pct = Decimal(10)
    with closing(book.store.connect()) as db, db:
        db.execute("""CREATE TEMP TRIGGER mutate_foreign_fill AFTER INSERT ON paper_daily_risk
                    WHEN NEW.currency='ARS' BEGIN
                      UPDATE paper_fills SET costs='999' WHERE paper_id='USD';
                    END""")
        db.execute("BEGIN IMMEDIATE")
        result = book.daily_risk.evaluate(AT, connection=db)
        assert result["ARS"]["state"] == "READY"
        assert result["USD"]["state"] == "INVALID_LEDGER"
        assert book._positions_at.call_count > 1


def test_projection_cannot_change_while_reading_the_ledger(book, monkeypatch):
    project = book._positions_at
    def writing_reader(at, db):
        result = project(at, db)
        db.execute("UPDATE paper_fills SET costs=costs WHERE paper_id='USD'")
        return result
    monkeypatch.setattr(book, "_positions_at", writing_reader)
    assert all(row["state"] == "INVALID_LEDGER" for row in book.daily_risk.evaluate(AT).values())


def test_ledger_projection_is_detached_before_any_currency_consumer(book, monkeypatch):
    book.daily_risk.limit_pct = Decimal(10)
    projected, positions = book._positions_at, book.cauciones.positions
    exposed = []
    def capture(at, db):
        opened, closed = projected(at, db)
        exposed.extend(closed)
        return opened, closed
    def mutate(**kwargs):
        for row in exposed:
            row["net_pnl"] = "-99999"
        return positions(**kwargs)
    monkeypatch.setattr(book, "_positions_at", capture)
    monkeypatch.setattr(book.cauciones, "positions", mutate)
    result = book.daily_risk.evaluate(AT)
    assert [result[key]["daily_pnl"] for key in CURRENCIES] == ["-62", "1", "2", "3"]
    assert projected.call_count == 1


def test_autocommit_connection_cannot_share_a_projection(book):
    with closing(book.store.connect()) as db:
        db.isolation_level = None
        assert book.daily_risk.evaluate(AT, connection=db)["USD"]["state"] == "READY"
        assert book._positions_at.call_count == 4


def test_warm_wal_ledger_uses_one_walk_even_with_two_empty_currencies(book):
    # Synthetic closed lots at the observed currency counts, including
    # empty USD/CCL. Warm the risk rows to exercise UPSERT and INSERT OR IGNORE.
    with closing(book.store.connect()) as db, db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.execute("UPDATE paper_positions SET currency='ARS' WHERE currency IN ('USD','USD_CCL')")
        db.executemany("""INSERT INTO paper_positions(
            paper_id,source,strategy_version,symbol,asset_class,settlement,status,quantity,entry_price,
            entry_cost,stop_price,target_price,opened_at,closed_at,exit_price,exit_cost,
            gross_pnl,net_pnl,close_reason,features_json,currency)
            SELECT ?,source,strategy_version,symbol,asset_class,settlement,status,quantity,entry_price,
            entry_cost,stop_price,target_price,opened_at,closed_at,exit_price,exit_cost,
            gross_pnl,net_pnl,close_reason,features_json,? FROM paper_positions WHERE paper_id='USD'""",
            [(f"closed-{i}", "ARS" if i < 163 else "USD_MEP") for i in range(170)])
        db.execute("""INSERT INTO paper_fills(paper_id,source,side,filled_at,quantity,price,costs,slippage)
            SELECT paper_id,source,'SELL_SIMULATED',closed_at,quantity,exit_price,exit_cost,'0'
            FROM paper_positions WHERE paper_id LIKE 'closed-%'""")
        assert dict(db.execute("SELECT currency,count(*) FROM paper_positions GROUP BY currency")) == {
            "ARS": 166, "USD_MEP": 8}
    expected = book.daily_risk.evaluate(AT)
    assert all(row["state"] == "READY" for row in expected.values())
    book._positions_at.reset_mock()
    with closing(book.store.connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        assert book.daily_risk.evaluate(AT, connection=db) == expected
        book._positions_at.assert_called_once_with(AT, db)

"""Native PAPER terminal notifications. Local SQLite only, no Telegram transport."""

import pytest

from be_paper_engine import PaperStore
from tests.test_rc6_a456_fi_native_maturity_chain import NEXT, broker, lot, mature, paid
from tests.test_rc6_native_fi_catalog_path import _exercise_regular_fi_path, model_env


def notices(store):
    with store.connect() as db:
        return [dict(row) for row in db.execute(
            "SELECT * FROM paper_notification_outbox ORDER BY id")]


@pytest.mark.parametrize("drift", [False, True])
def test_signed_sale_notifies_only_after_final_fill_even_across_restart(
        tmp_path, tmp_path_factory, monkeypatch, model_env, drift):
    _exercise_regular_fi_path(tmp_path, tmp_path_factory, monkeypatch, model_env,
                              "BONOS", "AL30", 84000, drift=drift)
    store = PaperStore(str(tmp_path / "native-fi.db"))
    with store.connect() as db:
        position = db.execute("SELECT * FROM paper_positions").fetchone()
        sales = db.execute("SELECT applied_at FROM paper_fi_native_sales ORDER BY fill_id").fetchall()
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
    paper_id = position["paper_id"]
    rows = notices(store)
    pending, = [row for row in rows if row["event_key"] == "paper-exit:" + paper_id]
    assert "EXIT_PENDING_FI_NATIVE_EVIDENCE" in pending["body"]
    closes = [row for row in rows if row["kind"] == "PAPER_FILLED_SELL"]
    if drift:
        assert len(sales) == 1 and position["status"] == "OPEN" and not closes
        return
    assert len(sales) == 2 and position["status"] == "CLOSED"
    closed, = closes
    assert pending["id"] < closed["id"]
    assert closed["created_at"] == sales[-1][0] == position["closed_at"]
    assert closed["event_key"] == "paper-event:fi-close:" + paper_id
    assert closed["state"] == "PENDING" and closed["attempts"] == 0
    for text in ("AL30", "BONOS", paper_id, "ART", "Venta simulada", "salida pendiente", "liquidación"):
        assert text in closed["body"]
    assert not any(row["created_at"] == sales[0][0] for row in closes)
    with store.connect() as db:
        db.execute("""INSERT INTO paper_events(event_at,source,event_type,paper_id,detail)
                      VALUES(?, 'PRODUCTION_PAPER','FI_NATIVE_PAPER_MARKET_SALE',?,'duplicate')""",
                   (position["closed_at"], paper_id))
    assert notices(PaperStore(store.path)) == rows


def test_maturity_is_not_a_sale_or_a_second_cash_credit(lot):
    review = paid(lot)
    assert not notices(lot.store)
    account = broker(lot)
    cash = account._cash(as_of=NEXT, currency="ARS")
    first = mature(lot, review)
    assert mature(lot, review) == first
    assert account._cash(as_of=NEXT, currency="ARS") == cash
    closed, = notices(lot.store)
    assert closed["kind"] == "FI_NATIVE_MATURITY_NO_SELL"
    assert closed["created_at"] == first["closed_at"]
    assert "Vencimiento" in closed["body"] and "pago ya registrado" in closed["body"]
    assert "salida pendiente" not in closed["body"] and "Venta simulada" not in closed["body"]
    with lot.store.connect() as db:
        assert db.execute("SELECT count(*) FROM paper_fills WHERE side='SELL_SIMULATED'").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM paper_fi_cash_entries").fetchone()[0] == 1


def test_position_and_event_alone_cannot_claim_native_settlement(lot):
    with lot.store.connect() as db:
        for event, reason in (("FI_NATIVE_PAPER_MARKET_SALE", "FI_PAPER_MARKET_SALE_MODELED_SETTLEMENT"),
                              ("FI_NATIVE_MATURITY_NO_SELL", "FI_NATIVE_MATURITY_REVIEWED")):
            db.execute("UPDATE paper_positions SET status='CLOSED',closed_at=?,close_reason=?",
                       (NEXT, reason))
            db.execute("""INSERT INTO paper_events(event_at,source,event_type,paper_id,detail)
                          VALUES(?, 'PRODUCTION_PAPER',?,'PAPER-AL30','unverified')""", (NEXT, event))
    assert not notices(lot.store)


def test_upgrading_does_not_replay_previous_maturities(lot):
    review = paid(lot)
    with lot.store.connect() as db:
        db.execute("DROP TRIGGER IF EXISTS paper_events_notify_native_fi_v1")
    mature(lot, review)
    assert not notices(PaperStore(lot.store.path))
    assert not notices(PaperStore(lot.store.path))


def test_failed_terminal_reconciliation_rolls_back_its_notice(lot, monkeypatch):
    import rc6_fixed_income_native_exit as terminal

    review = paid(lot)
    original = terminal.terminal_at

    def reject_postwrite(db, paper_id, *args, **kwargs):
        checked = original(db, paper_id, *args, **kwargs)
        if checked:
            assert db.execute("SELECT count(*) FROM paper_notification_outbox").fetchone()[0] == 1
            return None
        return checked

    monkeypatch.setattr(terminal, "terminal_at", reject_postwrite)
    with pytest.raises(ValueError, match="POSTWRITE_RECONCILIATION_FAILED"):
        mature(lot, review)
    assert not notices(lot.store)
    with lot.store.connect() as db:
        assert db.execute("SELECT status FROM paper_positions").fetchone()[0] == "OPEN"

"""P7 uses the report cutoff even when a later PAPER mark is already in the WAL."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

import rc6_paper_retrospective as paper
from tests.test_rc6_paper_retrospective import _fund_history, _valuation, native, position, read_report


CUTOFF = datetime.fromisoformat("2026-12-15T23:16:10.506735+00:00")
ART = timezone(timedelta(hours=-3))
TICK = timedelta(microseconds=1)


@pytest.fixture
def account(native):
    _, store = native
    with store.connect() as db:
        _fund_history(db, "IOLCAMA", redeemed=True)
    return store


def test_cutoff_is_inclusive_per_currency_and_ignores_future_marks_in_other_zones(account):
    with account.connect() as db:
        position(db, "mep", opened="2026-12-09T17:00:00+00:00", closed="2026-12-09T18:00:00+00:00",
                 currency="USD_MEP")
        _valuation(db, 101, CUTOFF)
        _valuation(db, 100, CUTOFF.astimezone(ART))
        ars_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("""INSERT INTO paper_equity_by_currency
            VALUES(NULL,?,'USD_MEP','0','0','0','0','0','0','3','0')""", ((CUTOFF - TICK).isoformat(),))
    original = paper.materialize(at=CUTOFF)
    with account.connect() as db:
        _valuation(db, "not-an-amount", (CUTOFF + TICK).astimezone(ART))
        _valuation(db, 0, CUTOFF + 2*TICK)
        db.execute("""INSERT INTO paper_equity_by_currency
            VALUES(NULL,?,'USD_MEP','0','0','0','0','0','0','999','0')""",
            ((CUTOFF + TICK).astimezone(ART).isoformat(),))
    summary = paper.materialize(at=CUTOFF)
    totals = read_report(summary)["totals"]
    assert totals["account_net_state"] == "RECONCILED_PAPER_REALIZED"
    assert summary["sha256"] == original["sha256"]
    assert summary["coverage"]["account_net_state"] == totals["account_net_state"]
    assert {key: Decimal(val) for key, val in totals["account_realized_net_by_currency"].items()} == {
        "ARS": Decimal(100), "USD_MEP": Decimal(3)}
    proof = totals["specialized_proof"]["ARS"]
    assert proof["equity_id"] == ars_id
    assert datetime.fromisoformat(proof["measured_at"]) == CUTOFF
    assert datetime.fromisoformat(proof["last_movement_at"]) <= CUTOFF
    with account.connect() as db:
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0


@pytest.mark.parametrize(("condition", "reason"), [
    ("absent", "MISSING"),
    ("future", "FUTURE_ONLY"),
    ("stale", "PRECEDES_MOVEMENT"),
    ("mismatch", "PNL_MISMATCH"),
    ("invalid_amount", "AMOUNT_UNVERIFIED"),
    ("invalid_clock", "CLOCK_UNVERIFIED"),
    ("no_table", "SOURCE_MISSING"),
    ("incomplete_table", "SCHEMA_UNVERIFIED"),
    ("budget", "ROW_BUDGET"),
])
def test_reconciliation_never_shops_for_a_matching_earlier_mark(account, monkeypatch, condition, reason):
    with account.connect() as db:
        if condition == "no_table":
            db.execute("DROP TABLE paper_equity_by_currency")
        if condition == "stale":
            last = db.execute("SELECT updated_at FROM paper_family_lifecycle").fetchone()[0]
            _valuation(db, 100, datetime.fromisoformat(last) - TICK)
        if condition in {"invalid_clock", "invalid_amount", "mismatch", "budget"}:
            _valuation(db, 100, CUTOFF - TICK)
            if condition == "invalid_clock":
                _valuation(db, 100, CUTOFF.replace(tzinfo=None))
            elif condition == "invalid_amount":
                _valuation(db, "NaN", CUTOFF)
            elif condition == "mismatch":
                _valuation(db, 101, CUTOFF)
            else:
                monkeypatch.setattr(paper, "MAX_VALUATIONS_PER_CURRENCY", 1)
        if condition not in {"absent", "no_table"}:
            _valuation(db, 100, CUTOFF + TICK)
        if condition == "incomplete_table":
            db.execute("ALTER TABLE paper_equity_by_currency RENAME COLUMN realized_pnl TO unknown_pnl")
    summary = paper.materialize(at=CUTOFF)
    totals = read_report(summary)["totals"]
    assert totals["account_net_state"] == "NO_VERIFICADO"
    assert totals["account_net_reason"] == "PAPER_REALIZED_VALUATION_" + reason
    assert summary["coverage"]["account_net_reason"] == totals["account_net_reason"]
    assert totals["account_realized_net_by_currency"] is None
    assert totals["specialized_proof"] == {}
    assert summary["state"] == "COMPLETE" and summary["coverage"]["all_retained_rows_read"]
    if condition not in {"no_table", "incomplete_table"}:
        detail = totals["account_net_detail"]
        assert detail["currency"] == "ARS"
        if condition == "stale":
            assert datetime.fromisoformat(detail["measured_at"]) + TICK == datetime.fromisoformat(detail["last_movement_at"])
        elif condition in {"mismatch", "invalid_amount"}:
            assert datetime.fromisoformat(detail["measured_at"]) == CUTOFF
        else:
            assert detail["measured_at"] is None


def test_valuation_must_cover_each_currency_and_may_match_the_last_movement_exactly(account):
    with account.connect() as db:
        movement = db.execute("SELECT updated_at FROM paper_family_lifecycle").fetchone()[0]
        _valuation(db, 100, datetime.fromisoformat(movement))
        position(db, "mep", opened="2026-12-09T17:00:00+00:00", closed="2026-12-09T18:00:00+00:00",
                 currency="USD_MEP")
        db.execute("""INSERT INTO paper_equity_by_currency
            VALUES(NULL,?,'USD','0','0','0','0','0','0','3','0')""", (CUTOFF.isoformat(),))
    report = read_report(paper.materialize(at=CUTOFF))
    totals = report["totals"]
    assert totals["account_net_reason"] == "PAPER_REALIZED_VALUATION_MISSING"
    assert totals["account_net_detail"]["currency"] == "USD_MEP"
    assert totals["account_realized_net_by_currency"] is None and not totals["specialized_proof"]
    assert totals["spot_realized_net_by_currency"] == {"USD_MEP": "3"}

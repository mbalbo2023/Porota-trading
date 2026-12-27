"""PAPER terminal accounting. No historical intent is rewritten at read time."""
import sqlite3

import pytest

from rc6_fixed_income_event_ledger import complete_native_exit_intent
from scripts.rc6_paper_state_inventory import exit_intent_counts, inspect_observer


@pytest.fixture
def ledger(tmp_path):
    path = tmp_path / "positions.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY, status TEXT, closed_at TEXT);
        CREATE TABLE paper_exit_intents(paper_id TEXT PRIMARY KEY, state TEXT, blocked_reason TEXT);
        INSERT INTO paper_positions VALUES ('pending','OPEN',NULL),('partial','OPEN',NULL),
            ('legacy','CLOSED','2026-12-14T16:00:00Z'),('done','CLOSED','2026-12-14T16:00:00Z'),
            ('cancelled','CANCELLED_ADMIN',NULL),('no_intent','CLOSED','2026-12-14T16:00:00Z');
        INSERT INTO paper_exit_intents VALUES ('pending','EXIT_DUE','book'),
            ('partial','EXIT_PARTIAL','remaining'), ('legacy','EXIT_DUE','book'),
            ('done','CLOSED',''),('cancelled','CANCELLED_ADMIN',''),('missing','EXIT_DUE','book');
    """)
    try:
        yield path, db
    finally:
        db.close()


def test_inventory_preserves_unmatched_rows_and_excludes_completed_sales(ledger):
    path, db = ledger
    before = list(db.iterdump())
    audit = inspect_observer(path)
    assert audit["pending_exit_intents"] == 2
    assert audit["terminal_positions_with_stale_intent"] == 1
    assert audit["unmatched_exit_intents"] == 1
    assert list(db.iterdump()) == before


def test_incomplete_schema_is_not_zero(ledger):
    _, db = ledger
    db.execute("DROP TABLE paper_positions")
    assert set(exit_intent_counts(db).values()) == {None}


def test_terminal_transition_requires_closed_position_and_never_creates_an_intent(ledger):
    _, db = ledger
    before = list(db.iterdump())
    with pytest.raises(ValueError, match="TERMINAL_TRANSACTION"):
        complete_native_exit_intent(db, "legacy")
    db.execute("BEGIN")
    for pid in ("pending", "partial", "no_intent", "cancelled", "missing", "done"):
        complete_native_exit_intent(db, pid)
    assert list(db.iterdump()) == before
    db.execute("UPDATE paper_positions SET status='CLOSED', closed_at='2026-12-14T17:00:00Z' "
               "WHERE paper_id='partial'")
    complete_native_exit_intent(db, "partial")
    assert exit_intent_counts(db)["pending_exit_intents"] == 1
    changed = db.total_changes
    complete_native_exit_intent(db, "partial")
    assert db.total_changes == changed
    db.rollback()
    assert list(db.iterdump()) == before

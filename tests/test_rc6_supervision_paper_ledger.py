"""Supervision must count the side codes written by the PAPER broker."""

import sqlite3
from datetime import datetime, timezone

from scripts.rc6_supervision_readonly import fills_metrics, session_ledger


def test_paper_simulated_fills_are_counted_for_the_entire_art_session():
    cutoff = datetime(2026, 11, 30, 15, 1, tzinfo=timezone.utc)
    installed = datetime(2026, 11, 30, 2, 58, tzinfo=timezone.utc)
    same_day = cutoff.isoformat()
    older_day = "2026-11-30T02:59:00+00:00"
    with sqlite3.connect(":memory:") as connection:
        connection.executescript("""
            CREATE TABLE paper_positions (paper_id TEXT, asset_class TEXT, source TEXT, status TEXT);
            CREATE TABLE paper_fills (paper_id TEXT, side TEXT, filled_at TEXT, source TEXT);
            CREATE TABLE paper_events (event_type TEXT, event_at TEXT, source TEXT);
            INSERT INTO paper_positions VALUES ('PAPER', 'ACCIONES', 'PRODUCTION_PAPER', 'OPEN');
        """)
        connection.executemany("INSERT INTO paper_fills VALUES ('PAPER',?,?,?)", [
            ("BUY_SIMULATED", same_day, "PRODUCTION_PAPER"),
            ("SELL_SIMULATED", same_day, "PRODUCTION_PAPER"),
            ("BUY_SIMULATED", older_day, "PRODUCTION_PAPER"),
            ("BUY_SIMULATED", same_day, "SIMULATION_ONLY"),
        ])
        connection.execute("PRAGMA query_only=ON")
        gaps = {}
        receipt = session_ledger(connection, gaps, cutoff, installed)
    expected = {"ACCIONES/BUY": 1, "ACCIONES/SELL": 1}
    assert not gaps and receipt["fills_state"] == "OBSERVED"
    assert receipt["spot_fills_total"] == 2
    assert receipt["spot_fills_by_family_and_side"] == expected
    sample = [("ACCIONES", "BUY_SIMULATED", same_day), ("ACCIONES", "SELL_SIMULATED", same_day)]
    assert fills_metrics(sample, cutoff, installed, None)["observed_by_family_and_side"] == expected

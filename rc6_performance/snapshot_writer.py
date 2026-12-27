"""Opportunistic, exact-cut WAL read projection before a short writer scope.

No cached financial values, no new clock, no authority to skip risk or exits.
A BUSY snapshot is abandoned BEFORE any write and recomputed using the
original locked transaction. Non-contention errors remain errors.
"""
import sqlite3



class SnapshotUnavailable(Exception):
    """No safe optimistic projection; use the existing locked path."""


_UPGRADE_SQL = {
    "DAILY_RISK": "UPDATE main.paper_daily_risk SET evaluated_at=evaluated_at WHERE 0",
    "EQUITY_MARK": "UPDATE main.paper_position_marks SET marked_at=marked_at WHERE 0",
}


class ProjectionWriter:
    def __init__(self, c, timing, stage):
        if stage not in _UPGRADE_SQL:
            raise ValueError("PAPER_PROJECTION_STAGE_UNKNOWN")
        if c.in_transaction:
            raise ValueError("PAPER_PROJECTION_TRANSACTION_ALREADY_OPEN")
        self.c = c
        self.timing = timing
        self.stage = stage
        self.upgraded = False
        if c.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            raise SnapshotUnavailable("PAPER_PROJECTION_WAL_REQUIRED")
        c.execute("PRAGMA query_only=ON")
        c.execute("BEGIN")
        # Force a read snapshot even for a completely empty portfolio.
        c.execute("SELECT count(*) FROM main.sqlite_schema").fetchone()
        self.changes = c.total_changes

    def require_read_cut(self):
        if (self.upgraded or not self.c.in_transaction
                or self.c.total_changes != self.changes
                or self.c.execute("PRAGMA query_only").fetchone()[0] != 1):
            raise ValueError("PAPER_PROJECTION_READ_CUT_CHANGED")

    def acquire(self):
        self.require_read_cut()
        # SQLite WAL upgrades the *same* transaction or fails with BUSY:
        # a committed writer since snapshot establishment cannot be missed.
        # A zero-row UPDATE acquires the writer lock without changing a row,
        # firing a row trigger, or touching the real-orders counter.
        c = self.c
        c.execute("PRAGMA query_only=OFF")
        budget = c.execute("PRAGMA busy_timeout").fetchone()[0]
        c.execute("PRAGMA busy_timeout=0")
        self.timing.before_begin()
        try:
            c.execute(_UPGRADE_SQL[self.stage])
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", None)
            if (code is not None and code & 0xFF == sqlite3.SQLITE_BUSY
                    and c.total_changes == self.changes):
                raise SnapshotUnavailable("PAPER_PROJECTION_SNAPSHOT_BUSY") from exc
            raise
        finally:
            c.execute(f"PRAGMA busy_timeout={budget}")
        self.timing.acquired()
        if not c.in_transaction or c.total_changes != self.changes:
            raise ValueError("PAPER_PROJECTION_UPGRADE_CHANGED")
        self.upgraded = True


def risk_tables_have_triggers(c):
    # Unexpected risk-table triggers can make an early currency upsert
    # change later computation. Keep the original sequential locked path.
    return any(c.execute(f"""SELECT 1 FROM {schema}.sqlite_schema
        WHERE type='trigger' AND lower(tbl_name) IN
          ('paper_risk_capital','paper_daily_risk') LIMIT 1""").fetchone()
               for schema in ("main", "temp"))

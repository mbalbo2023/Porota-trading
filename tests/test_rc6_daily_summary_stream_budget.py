"""Bound risk-history row delivery without changing daily PAPER reporting."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from df_daily_operation_summary_hf6 import summarize

# Projection of the exact paper_daily_risk schema in bw_daily_risk.init_schema.
RISK_SCHEMA = """CREATE TABLE paper_daily_risk(
  day TEXT NOT NULL, currency TEXT NOT NULL, baseline_equity TEXT,
  limit_pct TEXT NOT NULL, loss_budget TEXT, last_equity TEXT,
  daily_pnl TEXT, state TEXT NOT NULL, latched_at TEXT,
  evaluated_at TEXT NOT NULL, detail TEXT NOT NULL, PRIMARY KEY(day,currency))"""
CURRENCIES = ("ARS", "USD_CCL", "USD_MEP", "USD")


class CountingRows:
    def __init__(self, cursor):
        self.cursor = cursor
        self.rows_read = 0
        self.is_closed = False

    def __iter__(self):
        return self

    def __next__(self):
        row = next(self.cursor)
        self.rows_read += 1
        return row

    def close(self):
        self.is_closed = True
        self.cursor.close()


class CountingConnection:
    def __init__(self, connection):
        self.connection = connection
        self.risk_rows = None

    def execute(self, sql, parameters=()):
        cursor = self.connection.execute(sql, parameters)
        if "FROM paper_daily_risk ORDER BY day DESC,currency" in sql:
            self.risk_rows = CountingRows(cursor)
            return self.risk_rows
        return cursor


def seed_history(connection):
    connection.execute(RISK_SCHEMA)
    first = date(2012, 1, 1)
    last = date(2027, 1, 4)
    rows = []
    for offset in range((last - first).days + 1):
        day = (first + timedelta(days=offset)).isoformat()
        for currency in CURRENCIES:
            pnl = {"ARS": "25", "USD": "0", "USD_CCL": None, "USD_MEP": "-2"}[currency]
            rows.append((day, currency, None if currency == "USD_CCL" else "100",
                         "1", "1", "100", pnl, "NORMAL", None,
                         day + "T18:00:00-03:00", "{}"))
    connection.executemany("INSERT INTO paper_daily_risk VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    connection.commit()
    return len(rows)


class DailySummaryStreamBudget(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "paper.sqlite"

    def read_only(self):
        connection = sqlite3.connect(self.db_path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        self.addCleanup(connection.close)
        return connection

    def test_read_only_dashboard_consumes_only_needed_risk_rows(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            count = seed_history(db)
        connection = self.read_only()
        wrapped = CountingConnection(connection)
        summaries = summarize(wrapped, limit_days=8)
        self.assertEqual([s["day"] for s in summaries],
                         ["2026-12-30", "2026-12-29", "2026-12-28", "2026-12-23",
                          "2026-12-22", "2026-12-21", "2026-12-18", "2026-12-17"])
        self.assertGreater(count, 20_000)
        # 4 rows per day, including skipped 2027, weekends and known holidays.
        # Reading the first row of the ninth eligible day is sufficient.
        self.assertLessEqual(wrapped.risk_rows.rows_read, 100)
        self.assertTrue(wrapped.risk_rows.is_closed)
        self.assertEqual(connection.total_changes, 0)

    def test_exact_currencies_and_missing_return_preserved(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            seed_history(db)
        rows = summarize(self.read_only(), limit_days=1)
        self.assertEqual(len(rows), 1)
        day = rows[0]
        self.assertEqual(day["state"], "MIXTO_POR_MONEDA")
        currencies = {r["currency"]: r for r in day["currencies"]}
        self.assertEqual(set(currencies), set(CURRENCIES))
        self.assertEqual(currencies["ARS"]["return_pct"], "25.0000")
        self.assertEqual(currencies["USD_MEP"]["return_pct"], "-2.0000")
        self.assertIsNone(currencies["USD_CCL"]["daily_pnl"])
        self.assertIsNone(currencies["USD_CCL"]["return_pct"])
        self.assertEqual(currencies["USD"]["return_pct"], "0.0000")
        self.assertEqual(day["fills"], 0)
        self.assertEqual(day["actions"], {})
        self.assertFalse(day["has_activity"])

    def test_day_boundary_and_activity_projection_preserved(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            seed_history(db)
            # Fixture only supplies columns consumed by the existing read-only query.
            db.executescript("""
                CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY,symbol,asset_class,status,closed_at,currency);
                CREATE TABLE paper_fills(paper_id,side,filled_at);
                CREATE TABLE paper_cauciones(instrument_id,currency,opened_at,settled_at);
                INSERT INTO paper_positions VALUES
                   ('p','GGAL','ACCIONES','CLOSED','2026-12-30T23:59:00-03:00','ARS');
                INSERT INTO paper_fills VALUES
                   ('p','BUY_SIMULATED','2026-12-30T03:00:00Z'),
                   ('p','SELL_SIMULATED','2026-12-31T02:59:00Z'),
                   ('p','SELL_SIMULATED','2026-12-31T03:00:00Z'),
                   ('p','BUY_SIMULATED','2026-12-30T02:59:59Z');
                INSERT INTO paper_cauciones VALUES
                   ('C-ARS','ARS','2026-12-30T12:01:00-03:00','2027-01-04T12:01:00-03:00');
            """)
            db.commit()
        rows = summarize(self.read_only(), limit_days=1)
        self.assertEqual(rows[0]["actions"],
                         {"CAUCIONES_COLOCADAS": 1, "COMPRAS": 1, "VENTAS": 1})
        self.assertEqual(rows[0]["closed_positions"], 1)
        self.assertEqual(rows[0]["fills"], 2)
        self.assertEqual(rows[0]["symbols"], ["C-ARS", "GGAL"])
        self.assertEqual(rows[0]["families"], ["ACCIONES", "CAUCIONES"])
        self.assertTrue(rows[0]["has_activity"])

    def test_fewer_valid_days_unknown_calendar_and_invalid_day(self):
        with closing(sqlite3.connect(self.db_path)) as db:
            db.execute(RISK_SCHEMA)
            for day in ("not-a-date", "2027-01-04", "2026-12-31", "2026-12-30"):
                db.execute("INSERT INTO paper_daily_risk VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (day, "ARS", "100", "1", "1", "100", "0", "NORMAL",
                            None, day + "T18:00:00-03:00", "{}"))
            db.commit()
        rows = summarize(self.read_only(), limit_days=31)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["day"], "2026-12-30")
        self.assertEqual(rows[0]["state"], "NEUTRO")

    def test_empty_schema_no_invented_result(self):
        with closing(sqlite3.connect(self.db_path)):
            pass
        self.assertEqual(summarize(self.read_only(), limit_days=8), [])


if __name__ == "__main__":
    unittest.main()

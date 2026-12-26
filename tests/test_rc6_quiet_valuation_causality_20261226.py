"""Exact controller causal scheduling on real local SQLite cuts (no provider/order route)."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bv_paper_runtime as runtime


SCHEMA = """
CREATE TABLE paper_positions(paper_id TEXT PRIMARY KEY, status TEXT, asset_class TEXT, opened_at TEXT, closed_at TEXT);
CREATE TABLE paper_fills(id INTEGER PRIMARY KEY, filled_at TEXT, quantity TEXT);
CREATE TABLE paper_spot_sales(fill_id INTEGER PRIMARY KEY, available_at TEXT);
CREATE TABLE paper_sale_receivables(paper_id TEXT PRIMARY KEY, available_at TEXT, net_proceeds TEXT);
CREATE TABLE paper_cauciones(paper_id TEXT PRIMARY KEY, opened_at TEXT, maturity_at TEXT, settled_at TEXT, principal TEXT);
CREATE TABLE paper_caucion_admin_cancellations(paper_id TEXT PRIMARY KEY, cancelled_at TEXT);
CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY, family TEXT, updated_at TEXT);
CREATE TABLE paper_family_lifecycle_events(event_id TEXT PRIMARY KEY, occurred_at TEXT, amount TEXT);
CREATE TABLE paper_fi_lots(paper_id TEXT PRIMARY KEY);
CREATE TABLE paper_fi_economic_events(id INTEGER PRIMARY KEY);
CREATE TABLE paper_fi_cash_entries(id INTEGER PRIMARY KEY);
CREATE TABLE paper_future_positions(lifecycle_id TEXT PRIMARY KEY, status TEXT NOT NULL);
CREATE TABLE paper_future_marks(event_id TEXT PRIMARY KEY);
CREATE TABLE paper_supervisor_state(id INTEGER PRIMARY KEY, heartbeat_at TEXT);
CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, symbol TEXT);
"""


class QuietValuationCausalityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "quiet.db"
        self.store = SimpleNamespace(connect=lambda: sqlite3.connect(self.db))
        with self.store.connect() as c:
            c.executescript(SCHEMA)
        self.start = datetime.fromisoformat("2026-12-26T12:00:00-03:00")
        self.scheduler = runtime._PaperQuietValuation()

    def put(self, sql, params=()):
        with self.store.connect() as c:
            c.execute(sql, params)

    def at(self, seconds):
        return self.start + timedelta(seconds=seconds)

    def tick(self, seconds, *, transition=False, quiet=True, mark=True):
        due, cut = self.scheduler.due(self.store, self.at(seconds), seconds,
                                      quiet=quiet, transition=transition)
        if due and mark:
            self.scheduler.marked(seconds, cut)
        return due, cut

    def test_stable_nonempty_causal_cut_ignores_unrelated_health_and_market_noise(self):
        old = self.at(-180).isoformat()
        self.put("INSERT INTO paper_positions VALUES('h','CLOSED','ACCIONES',?,?)", (old, old))
        self.put("INSERT INTO paper_fills VALUES(1,?,'5')", (old,))
        self.put("INSERT INTO paper_family_lifecycle VALUES('f','FCI',?)", (old,))
        self.put("INSERT INTO paper_family_lifecycle_events VALUES('e1',?,'10')", (old,))
        self.put("INSERT INTO paper_cauciones VALUES('c',?,?,NULL,'100')",
                 (old, self.at(7200).isoformat()))
        first, cut = self.tick(0, transition=True)
        self.assertTrue(first)
        self.assertIsNotNone(cut)
        for t in (60, 120, 180, 240):
            self.put("INSERT OR REPLACE INTO paper_supervisor_state VALUES(1,?)", (self.at(t).isoformat(),))
            self.put("INSERT INTO market_snapshots(symbol) VALUES('unheld')")
            self.assertFalse(self.tick(t)[0])
        # Still validate a full cut on the reconciliation watchdog.
        self.assertTrue(self.tick(300)[0])

    def test_updates_existing_receipt_and_nav_change_wake_without_row_count_change(self):
        old = self.at(-120).isoformat()
        self.put("INSERT INTO paper_family_lifecycle VALUES('f','FCI',?)", (old,))
        self.put("INSERT INTO paper_family_lifecycle_events VALUES('e1',?,'10')", (old,))
        self.assertTrue(self.tick(0)[0])
        self.put("UPDATE paper_family_lifecycle_events SET amount='11' WHERE event_id='e1'")
        self.assertTrue(self.tick(60)[0])
        self.assertFalse(self.tick(120)[0])
        self.put("INSERT INTO paper_family_lifecycle_events VALUES('NAV_MARKED',?,'12')", (self.at(125).isoformat(),))
        self.assertTrue(self.tick(180)[0])

    def test_receivable_and_caucion_due_clock_wake_without_new_db_write(self):
        old = self.at(-120).isoformat()
        self.put("INSERT INTO paper_sale_receivables VALUES ('s',?,'35')", (self.at(25).isoformat(),))
        self.put("INSERT INTO paper_cauciones VALUES ('c',?,?,NULL,'99')", (old,self.at(40).isoformat()))
        self.assertTrue(self.tick(0)[0])
        self.assertFalse(self.tick(20)[0])
        self.assertTrue(self.tick(25)[0])
        self.assertFalse(self.tick(35)[0])
        self.assertTrue(self.tick(40)[0])
        # A settlement receipt remains a causal mutation beyond the deadline.
        self.put("UPDATE paper_cauciones SET settled_at=? WHERE paper_id='c'", (self.at(45).isoformat(),))
        self.assertTrue(self.tick(100)[0])

    def test_day_boundary_watchdog_active_transition_and_failed_commit(self):
        self.start = datetime.fromisoformat("2026-12-26T23:59:50-03:00")
        self.assertTrue(self.tick(0)[0])
        self.assertTrue(self.tick(10)[0])
        self.assertTrue(self.tick(15, transition=True, quiet=False)[0])
        self.assertFalse(self.tick(20, quiet=False)[0])
        self.assertTrue(self.tick(45, quiet=False)[0])
        self.assertTrue(self.tick(50, transition=True, mark=False)[0])
        self.scheduler.failed()
        self.assertTrue(self.tick(55)[0])

    def test_pre_mark_revision_does_not_consume_racing_financial_write(self):
        due, before = self.tick(0, transition=True, mark=False)
        self.assertTrue(due)
        self.put("INSERT INTO paper_family_lifecycle VALUES('f','FCI',?)", (self.at(1).isoformat(),))
        self.scheduler.marked(1, before)
        self.assertTrue(self.tick(60)[0])

    def test_complex_or_missing_schema_falls_back_without_faking_valuation(self):
        self.put("INSERT INTO paper_positions VALUES('live','OPEN','ACCIONES',?,NULL)", (self.at(-5).isoformat(),))
        for t in (0, 60, 120):
            due, cut = self.tick(t)
            self.assertTrue(due)
            self.assertIsNone(cut)
        self.put("DELETE FROM paper_positions")
        self.put("DROP TABLE paper_fi_lots")
        self.assertIsNone(runtime._paper_quiet_valuation_cut(self.store, self.at(180)))

    def test_quiet_cut_is_query_only_and_deadline_falls_back(self):
        sql = []
        def traced_connect():
            c = sqlite3.connect(self.db)
            c.set_trace_callback(sql.append)
            return c
        traced = SimpleNamespace(connect=traced_connect)
        self.assertIsNotNone(runtime._paper_quiet_valuation_cut(traced, self.start))
        self.assertIn("PRAGMA query_only=ON", sql)
        self.assertIn("PRAGMA busy_timeout=250", sql)
        self.assertFalse(any(statement.startswith(("UPDATE", "INSERT", "DELETE", "CREATE", "DROP"))
                             for statement in sql))
        with patch.object(runtime, "_PAPER_QUIET_CUT_SECONDS", 0):
            with self.assertLogs(runtime.LOG, level="WARNING") as logs:
                self.assertIsNone(runtime._paper_quiet_valuation_cut(traced, self.start))
            self.assertTrue(any("full reconciliation fallback" in item for item in logs.output))
            due, cut = self.scheduler.due(traced, self.start, 0, quiet=True, transition=True)
            self.assertTrue(due)
            self.assertIsNone(cut)

    def test_capped_scan_and_monthly_close(self):
        for i in range(4):
            self.put("INSERT INTO paper_fills VALUES(?,?,?)", (i, self.at(-10).isoformat(), "5"))
        with patch.object(runtime, "_PAPER_QUIET_MARK_ROWS", 2):
            self.assertIsNone(runtime._paper_quiet_valuation_cut(self.store, self.at(0)))
        self.start = datetime.fromisoformat("2026-12-28T18:00:00-03:00")
        self.assertTrue(self.tick(0)[0])
        self.assertTrue(self.tick(30)[0])
        self.assertTrue(self.tick(60)[0])

    def test_unknown_calendar_does_not_connect_or_route_new_futures_but_keeps_held_exit(self):
        unknown_open = "2027-01-04T11:00:00-03:00"
        # The independent A3 physical clock remains usable for existing exits.
        from rc6_ppi_future_contract_policy import paper_session_state
        self.assertEqual(paper_session_state(unknown_open), "")
        self.assertFalse(runtime._controller_a3_feed_allowed(self.store, unknown_open))
        self.assertTrue(runtime._controller_quiet_window(unknown_open, a3_feed_allowed=False))
        feed = SimpleNamespace(observation=lambda _: self.fail("unknown calendar routed entry observation"))
        self.assertEqual(runtime._controller_futures_status(feed, unknown_open),
                         ("FUTURES_CALENDAR_YEAR_UNVERIFIED", {}))
        # Exact existing held contract can use the physical source, fast EXIT
        # supervision; still no entry-scope observation.
        self.put("INSERT INTO paper_future_positions VALUES('held','ACTIVE')")
        self.assertTrue(runtime._controller_a3_feed_allowed(self.store, unknown_open))
        self.assertFalse(runtime._controller_quiet_window(unknown_open, a3_feed_allowed=True))
        self.assertEqual(runtime._controller_futures_status(feed, unknown_open)[1], {})
        self.assertFalse(runtime._controller_a3_feed_allowed(self.store, "2027-01-04T18:00:00-03:00"))
        self.put("DROP TABLE paper_future_positions")
        # Broken/unknown ledger is not proof that there are no held obligations.
        self.assertTrue(runtime._controller_a3_feed_allowed(self.store, unknown_open))

    def test_visor_no_native_connect_with_closed_controller_gate(self):
        from rc6_futures_visor import VisorFuturesFeed
        gate = [False]
        feed = VisorFuturesFeed(book_seconds=15, trade_seconds=15, session_allowed=lambda: gate[0])
        class Stop:
            done = False
            def is_set(self):
                return self.done
            def wait(self, seconds):
                self.done = True
                return True
        with patch("rc6_futures_visor.paper_session_state", return_value=""), patch(
            "websockets.sync.client.connect", side_effect=AssertionError("native source must stay dormant")
        ) as connect:
            feed.serve(Stop())
            connect.assert_not_called()
        self.assertEqual(feed.state, "FUTURES_CALENDAR_YEAR_UNVERIFIED_NO_ACTIVE_EXIT")

    def test_wall_clock_rollback_forces_revaluation_at_same_local_date(self):
        due, cut = self.tick(0)
        self.assertTrue(due)
        due, cut = self.scheduler.due(self.store, self.at(-10), 5, quiet=True, transition=False)
        self.assertTrue(due)

    def test_futures_closed_and_open_use_distinct_observation_paths(self):
        feed = SimpleNamespace(observation=lambda _: ("OBSERVED", {"exact": "fixture"}))
        state, quotes = runtime._controller_futures_status(feed, self.start)
        self.assertTrue(state)
        self.assertEqual(quotes, {})
        self.assertEqual(runtime._controller_futures_status(feed, "2026-12-28T10:01:00-03:00"),
                         ("OBSERVED", {"exact": "fixture"}))


if __name__ == "__main__":
    unittest.main()

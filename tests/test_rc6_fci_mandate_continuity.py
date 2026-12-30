"""Existing native FCI lifecycle management must not depend on a new entry route."""
from contextlib import contextmanager, ExitStack
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import rc6_fund_nav_history as nav
import rc6_fund_paper_runtime as runtime
import rc6_paper_family_lifecycle as lifecycle

AT = datetime.fromisoformat("2026-12-30T12:00:00-03:00")
NATIVE = "FUND_NATIVE"
NEW = "FUND_NEW"
EXISTING = runtime.PREFIX + "2026-12-29:" + NATIVE


class Store:
    def __init__(self, path):
        self.path = str(path)

    @contextmanager
    def connect(self):
        with sqlite3.connect(self.path) as db:
            db.row_factory = sqlite3.Row
            yield db


class MandateContinuityTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(Path(directory.name) / "paper.db")
        with self.store.connect() as db:
            db.executescript("""
                CREATE TABLE paper_family_lifecycle(lifecycle_id TEXT PRIMARY KEY,
                    instrument TEXT,family TEXT,state TEXT);
                CREATE TABLE paper_family_lifecycle_events(lifecycle_id TEXT,
                    to_state TEXT,detail_json TEXT,occurred_at TEXT);
            """)
        self.add(EXISTING, NATIVE, "REDEEM_REQUESTED", runtime.NATIVE_SCHEMA)
        self.calls = []
        self.reference = {"fci_asset_references": {NEW: {"currency": "ARS"}, NATIVE: {"currency": "ARS"}},
                          "fci_nav_histories": {}, "fci_nav_reads": {}}
        outer = self

        class Executor:
            def __init__(self, store):
                self.store = store

            def advance_native_fund(self, lifecycle_id):
                outer.calls.append(("advance", lifecycle_id))
                return {"state": "REDEEMED", "idempotent": False}

            def subscribe_current_fund(self, *, native_symbol=None):
                outer.calls.append(("subscribe", native_symbol))
                if native_symbol is None:
                    with self.store.connect() as db:
                        if db.execute("SELECT 1 FROM paper_family_lifecycle WHERE family='FCI' "
                                      "AND state<>'REDEEMED' LIMIT 1").fetchone():
                            raise ValueError("FCI_OUTSTANDING_LIFECYCLE")
                return {"state": "SUBSCRIBE_REQUESTED"}

        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.object(lifecycle, "FamilyPaperExecutor", Executor))
        patches.enter_context(patch.object(runtime, "_reference", return_value=(self.reference, None, None)))
        patches.enter_context(patch.object(runtime, "_native_redemption_schedule", return_value={}))
        patches.enter_context(patch.object(nav, "observed_iol_redemption_terms", return_value=None))
        patches.enter_context(patch.object(nav, "nav_attempt", return_value={}))
        self.gate = patches.enter_context(patch.object(lifecycle, "_fund_market_error", return_value=""))

    def add(self, identity, symbol, state, schema):
        with self.store.connect() as db:
            db.execute("INSERT INTO paper_family_lifecycle VALUES (?,?,?,?)", (identity, symbol, "FCI", state))
            db.execute("INSERT INTO paper_family_lifecycle_events VALUES (?,?,?,?)",
                (identity, "SUBSCRIBE_REQUESTED", json.dumps({"fci_entry_v1":{"schema":schema}}),
                 "2026-12-29T12:00:00-03:00"))
            if state == "REDEEM_REQUESTED":
                db.execute("INSERT INTO paper_family_lifecycle_events VALUES (?,?,?,?)",
                    (identity, "REDEEM_REQUESTED", "{}", "2026-12-30T10:30:00-03:00"))

    def tick(self, value=None, failure=None):
        report = {"state":"HOLD", "real_routes_used":[]}
        before = Path(self.store.path).read_bytes()
        with patch.object(runtime, "_authority", return_value=value, side_effect=failure):
            code = runtime._tick(self.store, AT, report)
        self.assertEqual(Path(self.store.path).read_bytes(), before)
        self.assertEqual(report["real_routes_used"], [])
        return code, report

    def assert_continuity(self, code, report, reason):
        self.assertEqual(code, "FCI_NATIVE_PAPER_REDEEMED")
        self.assertEqual(self.calls, [("advance", EXISTING)])
        self.assertEqual(report["native_entry_hold"], reason)
        self.assertEqual([r["symbol"] for r in report["instrument_results"]], [NATIVE])
        self.assertEqual(report["unevaluated_instruments"], 1)
        self.assertEqual(report["state"], "REDEEMED")

    def test_valid_new_mandate_does_not_starve_outstanding_native_redemption(self):
        self.gate.return_value = "FCI_ENTRY_SESSION_CLOSED"
        result = self.tick({"channel":{"symbol":"FUND_ATTESTED"}})
        self.assert_continuity(*result, "FCI_ATTESTED_MANDATE_PRESENT")
        self.assertEqual(result[1]["mandated_classes"], 1)

    def test_untrusted_mandate_is_not_authority_for_new_debit_but_native_exit_continues(self):
        self.gate.return_value = "FCI_ENTRY_SESSION_CLOSED"
        self.assert_continuity(*self.tick(failure=ValueError("FCI_ENTRY_AUTHORITY_UNTRUSTED")),
                               "FCI_ENTRY_AUTHORITY_UNTRUSTED")

    def test_shape_invalid_mandate_still_cannot_starve_active_native(self):
        self.assert_continuity(*self.tick({}), "FCI_ATTESTED_MANDATE_PRESENT")

    def test_completed_attested_today_does_not_starve_native(self):
        self.add(runtime.PREFIX + "2026-12-30", "FUND_ATTESTED", "REDEEMED", runtime.SCHEMA)
        self.assert_continuity(*self.tick({"channel":{"symbol":"FUND_ATTESTED"}}),
                               "FCI_ATTESTED_SESSION_ALREADY_COMPLETED")

    def test_missing_mandate_preserves_native_route_without_new_authority(self):
        code, report = self.tick(failure=ValueError("FCI_AUTHENTICATED_CHANNEL_AND_CLASS_MISSING"))
        self.assertEqual(code, "FCI_NATIVE_PAPER_REDEEMED")
        self.assertEqual(self.calls, [("advance", EXISTING), ("subscribe", NEW)])
        self.assertNotIn("native_entry_hold", report)

    def test_untrusted_mandate_without_positions_remains_fail_closed(self):
        with self.store.connect() as db:
            db.execute("DELETE FROM paper_family_lifecycle_events")
            db.execute("DELETE FROM paper_family_lifecycle")
        with self.assertRaisesRegex(ValueError, "FCI_ENTRY_AUTHORITY_UNTRUSTED"):
            self.tick(failure=ValueError("FCI_ENTRY_AUTHORITY_UNTRUSTED"))
        self.assertEqual(self.calls, [])

    def test_existing_attested_settlement_retains_original_path(self):
        with self.store.connect() as db:
            db.execute("DELETE FROM paper_family_lifecycle_events")
            db.execute("DELETE FROM paper_family_lifecycle")
        self.add(runtime.PREFIX + "2026-12-30", "FUND_ATTESTED", "SETTLED", runtime.SCHEMA)
        with patch.object(runtime, "_advance", return_value="REDEEMED") as advance:
            code, report = self.tick({})
        self.assertEqual(code, "FCI_ATTESTED_SETTLEMENT")
        self.assertEqual(report["state"], "REDEEMED")
        advance.assert_called_once()
        self.assertEqual(self.calls, [])

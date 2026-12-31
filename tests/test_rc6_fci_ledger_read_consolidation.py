"""Regression at the real FCI replay/advancement boundary with SQLite fixtures."""
from datetime import datetime, timedelta
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace

import unittest

from cg_paper_workspace import identity_from_connection, mark_new_database
from rc6_fund_nav_history import observed_iol_redemption_terms
import rc6_fund_paper_runtime as native
from rc6_fund_paper_reconciler import FundClassEvidence, read_locked_fund_events
from rc6_paper_family_lifecycle import PaperFundTerms, fund_subscription_detail, init_schema


OPEN = "2026-12-09T13:00:00-03:00"
SYMBOL = "IOLCAMA"
KEY = "test-fci-ledger"


def _terms(native_entry=False):
    policy = native.NATIVE_PAPER_POLICY
    return PaperFundTerms(
        SYMBOL, "FCI", "ARS", "BCBA", "INMEDIATA",
        "IOL_NATIVE_SYMBOL_PAPER_V2" if native_entry else "SYNTHETIC_CLASS",
        paper_subscription_policy="INTERNAL_RISK_BUDGET_BY_AMOUNT",
        paper_subscription_min=policy["subscription_min_ars"],
        paper_amount_unit=policy["subscription_amount_unit_ars"])


def _root(db, state="SUBSCRIBE_REQUESTED", updated_at=OPEN, amount="-1000"):
    db.execute("""INSERT INTO paper_family_lifecycle
        (lifecycle_id, family, instrument, currency, state, updated_at, ledger_total)
        VALUES (?, 'FCI', ?, 'ARS', ?, ?, ?)""", (KEY, SYMBOL, state, updated_at, amount))


def _event(db, event_id, to_state, *, at=OPEN, detail=None, amount="0", from_state=None):
    db.execute("""INSERT INTO paper_family_lifecycle_events
        (event_id, lifecycle_id, family, from_state, to_state, amount, occurred_at, detail_json)
        VALUES (?, ?, 'FCI', ?, ?, ?, ?, ?)""",
        (event_id, KEY, from_state, to_state, amount, at, json.dumps(detail or {})))


def _opening(db):
    terms = _terms(native_entry=True)
    policy = native.NATIVE_PAPER_POLICY
    redemption = observed_iol_redemption_terms(SYMBOL, "ARS", OPEN)
    if redemption is None:
        raise RuntimeError("test pinned redemption receipt missing")
    entry = {"schema": native.NATIVE_SCHEMA, "paper_policy": policy,
        "paper_policy_sha256": native.digest(policy), "real_routes_used": [],
        "dataset_id": identity_from_connection(db)["dataset_id"], "market": "BCBA",
        "currency": "ARS", "symbol": SYMBOL, "redemption_terms": redemption}
    _root(db)
    _event(db, "opening", "SUBSCRIBE_REQUESTED", amount="-1000",
        detail={**fund_subscription_detail(terms, Decimal("1000")), "fci_entry_v1": entry})


def _trace_events(db):
    queries = []
    db.set_trace_callback(lambda sql: queries.append(sql)
        if "SELECT * FROM PAPER_FAMILY_LIFECYCLE_EVENTS" in sql.upper() else None)
    return queries


class FciLedgerReadConsolidation(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        init_schema(SimpleNamespace(connect=lambda: self.db))
        mark_new_database(self.db)

    def test_native_advancement_replays_one_snapshot_not_two(self):
        db = self.db
        _opening(db)
        queries = _trace_events(db)
        self.assertEqual(native.native_advancement(None, db, KEY, datetime.fromisoformat(OPEN), {}), [])
        self.assertEqual(len(queries), 1, queries)

    def test_native_rewind_and_prefix_replay_not_truncated(self):
        db = self.db
        _opening(db)
        future = datetime.fromisoformat(OPEN) + timedelta(days=1)
        for i in range(12):
            _event(db, f"future-{i}", "NAV_MARKED", at=future.isoformat())
        db.execute("UPDATE paper_family_lifecycle SET updated_at=? WHERE lifecycle_id=?",
                   (future.isoformat(), KEY))
        self.assertEqual(native.validate_native_lifecycle(db, KEY, OPEN)["state"], "SUBSCRIBE_REQUESTED")
        with self.assertRaisesRegex(ValueError, "FCI_NATIVE_CLOCK_REWIND"):
            native.native_advancement(None, db, KEY, datetime.fromisoformat(OPEN), {})
        # Future rows are not silently dropped when advancing at their timestamp.
        with self.assertRaisesRegex(ValueError, "FCI_NATIVE_EVENT_INVALID"):
            native.validate_native_lifecycle(db, KEY, future)

    def test_native_tampered_root_still_rejected_before_advancement(self):
        db = self.db
        _opening(db)
        db.execute("UPDATE paper_family_lifecycle SET ledger_total='0' WHERE lifecycle_id=?", (KEY,))
        with self.assertRaisesRegex(ValueError, "FCI_NATIVE_EVENT_INVALID"):
            native.native_advancement(None, db, KEY, datetime.fromisoformat(OPEN), {})

    def test_external_ledger_overflow_fails_before_materializing_corrupt_history(self):
        db = self.db
        evidence = FundClassEvidence(_terms(), SYMBOL, "synthetic", "a" * 64, OPEN)
        _root(db)
        for i in range(100):
            _event(db, f"e{i}", "SUBSCRIBE_REQUESTED")
        rows = []
        def count_rows(cursor, row):
            rows.append(row)
            return sqlite3.Row(cursor, row)
        db.row_factory = count_rows
        with self.assertRaisesRegex(ValueError, "FCI_EVENT_SEQUENCE_INVALID"):
            read_locked_fund_events(db, KEY, evidence)
        self.assertEqual(len(rows), 8)  # one root plus six valid rows and overflow sentinel

    def test_external_valid_prefix_preserves_row_order_and_details(self):
        db = self.db
        evidence = FundClassEvidence(_terms(), SYMBOL, "synthetic", "a" * 64, OPEN)
        _root(db)
        for i, code in enumerate(("SUBSCRIBE_REQUESTED", "PENDING", "NAV_APPLIED",
                                  "SETTLED", "REDEEM_REQUESTED", "REDEEMED")):
            _event(db, f"reverse-{5-i}", code, detail={"order": i})
        root, rows = read_locked_fund_events(db, KEY, evidence)
        self.assertEqual(root["family"], "FCI")
        self.assertEqual([row["event_id"] for row in rows], [f"reverse-{5-i}" for i in range(6)])
        self.assertEqual([row["detail"]["order"] for row in rows], list(range(6)))


if __name__ == "__main__":
    unittest.main()

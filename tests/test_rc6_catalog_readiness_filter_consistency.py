"""Read-only catalog classification must agree with the exact-key SQL filter."""
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rc6_trader_dashboard import catalog_controls
from rc6_trader_dashboard.projection import Projection, Store

NOW = datetime(2026, 12, 30, 20, tzinfo=timezone.utc)


class CatalogReadinessConsistencyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "catalog.db"
        self.variants = {
            "A_DUP": ("ARS", "CATALOG_AMBIGUOUS"),
            "B_READY": ("ARS", "CATALOG_ELIGIBLE"),
            "C_BLOCK": ("ARS", "CATALOG_BLOCKED"),
            "D_PENDING": ("ARS", "CATALOG_PENDING"),
            "E_TEXT": ("ARS", "CATALOG_BLOCKED"),
            "F_VARIANT": ("USD", "CATALOG_PENDING"),
            "G_BIG": ("ARS", "CATALOG_ELIGIBLE"),
        }
        with sqlite3.connect(self.path) as db:
            db.executescript("""
                CREATE TABLE financial_instrument_catalog(
                    ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
                    settlement_source TEXT,description TEXT,last_seen_at TEXT,status TEXT,
                    capability TEXT,metadata_json TEXT,
                    PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
                CREATE TABLE candidate_identity_v2(
                    ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
                    can_simulate,status TEXT,detail TEXT,checked_at TEXT);
                CREATE INDEX candidate_identity_test ON candidate_identity_v2
                    (ticker,instrument_type,market,currency,settlement);
            """)
            for ticker, (currency, _) in self.variants.items():
                db.execute("INSERT INTO financial_instrument_catalog VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                           (ticker, "ACCIONES", "BYMA", currency, "T1", "fixture", "", NOW.isoformat(),
                            "AVAILABLE", "PAPER", "{}"))
            # Deliberately corrupted fixture: duplicate candidates exceed the
            # old global LIMIT, including a seemingly ready row.
            for i in range(25):
                self.insert(db, "A_DUP", "ARS", 1 if i == 0 else 0,
                            "AVAILABLE" if i == 0 else "PAUSED", "duplicate-secret-detail")
            self.insert(db, "B_READY", "ARS", 1, "AVAILABLE", "exact-ready")
            self.insert(db, "C_BLOCK", "ARS", 0, "AVAILABLE", "risk-blocked")
            self.insert(db, "E_TEXT", "ARS", "1", "AVAILABLE", "invalid-type")
            self.insert(db, "F_VARIANT", "ARS", 1, "AVAILABLE", "wrong-currency")
            self.insert(db, "G_BIG", "ARS", 1, "AVAILABLE", "z" * 40000)

    @staticmethod
    def insert(db, ticker, currency, ready, status, detail):
        db.execute("INSERT INTO candidate_identity_v2 VALUES (?,?,?,?,?,?,?,?,?)",
                   (ticker, "ACCIONES", "BYMA", currency, "T1", ready, status, detail, NOW.isoformat()))

    def page(self, **filters):
        # The catalog classification is independent of supplemental control
        # annotation, which has its own tests and cannot change this ledger.
        before = self.path.read_bytes()
        with patch.object(Projection, "market_provider", "FIXTURE_ONLY"), \
                patch.object(catalog_controls, "annotate", lambda *args: None), \
                Store(self.path, now=NOW) as store:
            page = Projection(store, filters).catalog()
            self.assertEqual(store.errors, [])
        self.assertEqual(before, self.path.read_bytes())
        return page

    def test_all_rows_classify_exact_identity_after_duplicate_burst(self):
        page = self.page()
        self.assertEqual(page.total, len(self.variants))
        self.assertEqual({r["ticker"]: r["readiness"] for r in page.rows},
                         {k: v[1] for k, v in self.variants.items()})
        dup = page.rows[0]
        self.assertIsNone(dup["readiness_as_of"])
        self.assertNotIn("duplicate-secret-detail", dup["catalog_reason"])
        self.assertNotIn("z" * 100, page.rows[-1]["catalog_reason"])

    def test_filter_and_count_share_classification(self):
        for state in ("CATALOG_ELIGIBLE", "CATALOG_AMBIGUOUS", "CATALOG_BLOCKED", "CATALOG_PENDING"):
            with self.subTest(state=state):
                expected = {k for k, v in self.variants.items() if v[1] == state}
                page = self.page(state=state)
                self.assertEqual(page.total, len(expected))
                self.assertEqual({r["ticker"] for r in page.rows}, expected)
                self.assertTrue(all(r["readiness"] == state for r in page.rows))

    def test_legacy_aliases_and_pagination(self):
        eligible = self.page(state="RUNTIME_READY")
        self.assertEqual({r["ticker"] for r in eligible.rows}, {"B_READY", "G_BIG"})
        expected = sorted(k for k, v in self.variants.items() if v[1] != "CATALOG_ELIGIBLE")
        page = self.page(state="NO_READY", offset=1)
        self.assertEqual(page.total, len(expected))
        self.assertEqual([r["ticker"] for r in page.rows], expected[1:])

    def test_missing_candidate_table_pending_not_blocked_or_ready(self):
        with sqlite3.connect(self.path) as db:
            db.execute("DROP TABLE candidate_identity_v2")
        for state, expected in (("CATALOG_PENDING", len(self.variants)),
                                ("NO_READY", len(self.variants)),
                                ("CATALOG_BLOCKED", 0), ("CATALOG_AMBIGUOUS", 0),
                                ("CATALOG_ELIGIBLE", 0)):
            with self.subTest(state=state):
                page = self.page(state=state)
                self.assertEqual(page.total, expected)
                self.assertTrue(all(r["readiness"] == "CATALOG_PENDING" for r in page.rows))

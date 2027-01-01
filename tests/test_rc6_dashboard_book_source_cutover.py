"""Synthetic SQLite regression for the dashboard's historical PPI boundary.

No provider, real runtime, credentials, broker, or trading writes. Exercise the
same retained native-book parser and trajectory reader used by the terminal.
"""
from contextlib import closing
from datetime import datetime, time as civil_time, timedelta, timezone
import json
import sqlite3
import time
import unittest

from rc6_fixed_income_sale_authority import native_book_fields
from rc6_operational_market_profile import LIVE_SOURCE_ONLY_FROM, LOCAL
from rc6_ppi_shared_feed import NATIVE_READ_SCHEMA
from rc6_readonly_unix_transport import _sha
from rc6_trader_dashboard import paper_evidence


CUTOVER = datetime.combine(LIVE_SOURCE_ONLY_FROM, civil_time.min, tzinfo=LOCAL).astimezone(timezone.utc)
SECOND = timedelta(seconds=1)
IDENTITY = ("AL30", "BONOS", "BYMA", "ARS", "A-24HS")
FIELDS = ("symbol", "asset_class", "market", "currency", "settlement")
DISCARD = "recibo PPI fuera del período histórico autorizado"


def receipt(book_at, received_at):
    raw = {"date": book_at.isoformat(),
           "bids": [{"position": 0, "price": 99, "quantity": 1000}],
           "offers": [{"position": 0, "price": 100, "quantity": 1000}]}
    value = {"schema": NATIVE_READ_SCHEMA, "method": "book", "capture_type": "REST_BOOK",
             "source": "PPI", "identity_provenance": "GUARDED_REQUEST_CONTEXT_NOT_NATIVE_PAYLOAD",
             "native_time_basis": "REST_NATIVE_DATE", "ppi_five_key": list(IDENTITY),
             "ppi_catalog_source_digest": "c" * 64, "ppi_catalog_authority": "NO_VERIFICADO",
             "native_at_utc": book_at.isoformat(), "received_at_utc": received_at.isoformat(),
             "receive_monotonic_ns": 1_000_000_000, "session_fingerprint": "b" * 64,
             "guard_budget_receipt_sha256": "f" * 64, "guard_budget_receipt_authority": "NO_VERIFICADO",
             "raw_payload": raw, "raw_sha256": _sha(raw), "paper_ready": False,
             "order_route": "NOT_PRESENT"}
    value["receipt_sha256"] = _sha(value)
    return value


class MemoryBookStore:
    """Only the SQLite/column/query-count interface of the dashboard Store."""
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("""CREATE TABLE market_snapshots (
            id INTEGER PRIMARY KEY, symbol, asset_class, market, currency, settlement,
            book_at, observed_at, bid, ask, bid_size, ask_size, source, metadata_source,
            ppi_native_rest_book)""")
        self.query_count = 0

    def columns(self, table):
        if table != "market_snapshots":
            raise ValueError("UNEXPECTED_TABLE")
        return {row[1] for row in self.connection.execute("PRAGMA table_info(market_snapshots)")}

    def close(self):
        self.connection.close()

    def add(self, book_at, received_at, observed_at, *, source="PPI", corrupt=False):
        raw = None
        if source == "PPI":
            value = receipt(book_at, received_at)
            # Ensure the fixture really satisfies the existing archive parser;
            # a fake parser or unverified receipt would not reproduce the bug.
            native_book_fields(value, IDENTITY)
            if corrupt:
                value["receipt_sha256"] = "0" * 64
            raw = json.dumps(value)
        self.connection.execute("""INSERT INTO market_snapshots
            (symbol,asset_class,market,currency,settlement,book_at,observed_at,
             bid,ask,bid_size,ask_size,source,metadata_source,ppi_native_rest_book)
             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (*IDENTITY, book_at.isoformat(),
                observed_at.isoformat(), "99", "100", "1000", "1000", "PRODUCTION_PAPER",
                "PPI_CATALOG:PRIMARY" if source == "PPI" else "IOL_REST", raw))


def evaluate(store, opening, as_of):
    row = dict(zip(FIELDS, IDENTITY))
    row.update(paper_id="synthetic-cutover", opened_at=opening.isoformat(), entry_price="100")
    return paper_evidence.book_window(store, row, "LONG", as_of, 120, time.monotonic() + 3)


class TestDashboardBookSourceCutover(unittest.TestCase):
    def test_last_pre_cutover_receipt_keeps_historical_mark_and_trajectory(self):
        self.assertEqual(CUTOVER.isoformat(), "2026-12-26T03:00:00+00:00")
        with closing(MemoryBookStore()) as store:
            store.add(CUTOVER - 4*SECOND, CUTOVER - 3*SECOND, CUTOVER - 2*SECOND)
            result = evaluate(store, CUTOVER - 5*SECOND, CUTOVER - SECOND)
        self.assertEqual(result["exit_quote_price"], "99")
        self.assertEqual(result["trajectory_coverage"]["fuentes de mercado"], ["PPI"])
        self.assertEqual(result["trajectory_coverage"]["libros válidos"], 1)

    def test_pre_cutover_trajectory_retained_but_no_current_ppi_mark(self):
        with closing(MemoryBookStore()) as store:
            store.add(CUTOVER - 3*SECOND, CUTOVER - 2*SECOND, CUTOVER - SECOND)
            result = evaluate(store, CUTOVER - 4*SECOND, CUTOVER)
        self.assertEqual(result["executable_mark"], "NO_VERIFICADO")
        self.assertNotIn("exit_quote_price", result)
        self.assertEqual(result["trajectory_coverage"]["fuentes de mercado"], ["PPI"])
        self.assertEqual(result["trajectory_coverage"]["libros válidos"], 1)
        self.assertNotEqual(result["mfe"], "NO_MEDIDO")

    def test_any_native_receipt_or_snapshot_clock_on_or_after_cutover_rejected(self):
        cases = ((CUTOVER-SECOND, CUTOVER, CUTOVER),
                 (CUTOVER-2*SECOND, CUTOVER-SECOND, CUTOVER),
                 (CUTOVER, CUTOVER, CUTOVER),
                 (CUTOVER+timedelta(days=5),)*3)
        for book, received, observed in cases:
            with self.subTest(book=book, received=received, observed=observed):
                with closing(MemoryBookStore()) as store:
                    store.add(book, received, observed)
                    result = evaluate(store, book-SECOND, observed+SECOND)
                self.assertEqual(result["executable_mark"], "NO_VERIFICADO")
                self.assertEqual(result["trajectory_coverage"]["libros válidos"], 0)
                self.assertEqual(result["trajectory_coverage"]["motivos de descarte"], {DISCARD: 1})

    def test_iol_current_mark_and_archival_trajectory_both_preserved(self):
        with closing(MemoryBookStore()) as store:
            store.add(CUTOVER-3*SECOND, CUTOVER-2*SECOND, CUTOVER-SECOND)
            store.add(CUTOVER, CUTOVER, CUTOVER, source="IOL_REST")
            result = evaluate(store, CUTOVER-4*SECOND, CUTOVER+SECOND)
        self.assertEqual(result["exit_quote_price"], "99")
        self.assertEqual(result["exit_quote_at"], CUTOVER.isoformat())
        self.assertEqual(result["trajectory_coverage"]["fuentes de mercado"], ["IOL_REST", "PPI"])
        self.assertEqual(result["trajectory_coverage"]["libros válidos"], 2)

    def test_identical_cross_cutover_book_keeps_trajectory_and_iol_receipt_clock(self):
        book = CUTOVER - 3*SECOND
        with closing(MemoryBookStore()) as store:
            store.add(book, CUTOVER-2*SECOND, CUTOVER-SECOND)
            store.add(book, CUTOVER, CUTOVER, source="IOL_REST")
            result = evaluate(store, CUTOVER-4*SECOND, CUTOVER+SECOND)
        self.assertEqual(result["exit_quote_at"], book.isoformat())
        self.assertEqual(result["exit_quote_received_at"], CUTOVER.isoformat())
        self.assertEqual(result["trajectory_coverage"]["fuentes de mercado"], ["IOL_REST + PPI"])
        self.assertEqual(result["trajectory_coverage"]["libros válidos"], 1)
        self.assertEqual(result["trajectory_coverage"]["recapturas idénticas"], 0)

    def test_corrupt_historical_receipt_remains_rejected(self):
        with closing(MemoryBookStore()) as store:
            store.add(CUTOVER-3*SECOND, CUTOVER-2*SECOND, CUTOVER-SECOND, corrupt=True)
            result = evaluate(store, CUTOVER-4*SECOND, CUTOVER-SECOND)
        self.assertEqual(result["executable_mark"], "NO_VERIFICADO")
        self.assertEqual(result["trajectory_coverage"]["libros válidos"], 0)
        self.assertEqual(result["trajectory_coverage"]["motivos de descarte"],
                         {"recibo histórico inválido o contrato distinto": 1})


if __name__ == "__main__":
    unittest.main()

"""Synthetic-only full/partial PPI historical day arbitration; no order or network I/O."""
from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
import unittest
from unittest.mock import patch

import ct_ppi_history_salvage_hf6 as salvage
from cp_history_ingest_policy_hf6 import RejectedRow
from ea_history_close_series_hf2 import extract_rejected_close_evidence


class MemoryStore:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row

    @contextmanager
    def connect(self):
        with self.connection:
            yield self.connection


class HistoryDayConsistencyTest(unittest.TestCase):
    SYNTHETIC = "SYNTHETIC_HISTORY_DAY_TEST"

    def row(self, day, close, *, partial=False):
        return {
            "date": f"2026-09-{day:02d}T00:00:00-03:00",
            "price": close, "openingPrice": 0 if partial else close,
            "max": close + 1, "min": close - 1, "volume": 1,
            "currency": "ARS", "priceBasis": "RAW",
            "adjustmentBasis": "RAW_NO_ADJUSTMENT", "adjusted": False,
        }

    def stores(self):
        history, observer = MemoryStore(), MemoryStore()
        self.addCleanup(history.connection.close)
        self.addCleanup(observer.connection.close)
        return history, observer

    def ingest(self, payload, *, contract_verified=True, stores=None, attempted_at="2026-09-05T12:00:00+00:00"):
        if stores is None:
            stores = self.stores()
        history, observer = stores
        with patch.object(salvage, "VERIFIED_PPI_HISTORY_CONTRACTS",
                          frozenset({self.SYNTHETIC}) if contract_verified else frozenset()):
            result = salvage.ingest_ppi_payload(
                observer, symbol="ABC", instrument_type="CEDEARS", market="BYMA",
                settlement="A-24HS", currency="ARS", payload=payload,
                requested_from="2026-09-01", requested_to="2026-09-04",
                attempted_at=attempted_at,
                history_store=history, provider_contract_id=self.SYNTHETIC,
            )
        self.assertEqual(result["ready_paper_implication"], "NONE")
        self.assertEqual(result["execution_price_implication"], "NONE")
        def rows(table):
            if not history.connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
                return []
            return [tuple(row) for row in history.connection.execute(
                f"SELECT date,close FROM {table} ORDER BY date")]
        reasons = [tuple(r) for r in observer.connection.execute(
            "SELECT row_index,reason FROM history_row_rejections_v2 ORDER BY row_index")]
        return result, rows("history_versions_v2"), rows("history_close_versions_v1"), reasons

    def test_conflicting_partial_closes_never_select_input_order(self):
        for payload in ([self.row(3, 10, partial=True), self.row(3, 12, partial=True)],
                        [self.row(3, 12, partial=True), self.row(3, 10, partial=True)]):
            with self.subTest(payload=payload):
                result, full, partial, reasons = self.ingest(payload)
                self.assertEqual(full, [])
                self.assertEqual(partial, [])
                self.assertEqual(result["close_only_rows"], 0)
                self.assertEqual(reasons, [(0, "HISTORY_DUPLICATE_DAY_CONFLICT"),
                                           (1, "HISTORY_DUPLICATE_DAY_CONFLICT")])

    def test_contradictory_full_and_partial_close_quarantine_day_only(self):
        payload = [self.row(2, 9), self.row(3, 10), self.row(3, 12, partial=True)]
        for items in (payload, list(reversed(payload))):
            with self.subTest(payload=items):
                result, full, partial, reasons = self.ingest(items)
                self.assertEqual(full, [("2026-09-02", 9.0)])
                self.assertEqual(partial, [])
                self.assertEqual(result["full_ohlc_rows"], 1)
                self.assertEqual([r[1] for r in reasons], ["HISTORY_DUPLICATE_DAY_CONFLICT"] * 2)

    def test_equal_close_prefers_full_without_duplicate_parallel_storage(self):
        result, full, partial, reasons = self.ingest([
            self.row(3, 10, partial=True), self.row(3, 10), self.row(4, 11, partial=True)])
        self.assertEqual(full, [("2026-09-03", 10.0)])
        self.assertEqual(partial, [("2026-09-04", 11.0)])
        self.assertEqual(result["close_only_rows"], 1)
        self.assertEqual(len(reasons), 2)

    def test_full_full_conflict_cannot_leak_through_partial_duplicate(self):
        result, full, partial, reasons = self.ingest([
            self.row(3, 10), self.row(3, 12), self.row(3, 10, partial=True)])
        self.assertEqual(full, [])
        self.assertEqual(partial, [])
        self.assertEqual(result["close_only_rows"], 0)
        self.assertEqual([r[1] for r in reasons], ["HISTORY_DUPLICATE_DAY_CONFLICT"] * 3)

    def test_equal_partial_close_dedupes_and_unambiguous_day_is_preserved(self):
        result, full, partial, reasons = self.ingest([
            self.row(3, 10, partial=True), self.row(3, 10, partial=True), self.row(4, 12)])
        self.assertEqual(full, [("2026-09-04", 12.0)])
        self.assertEqual(partial, [("2026-09-03", 10.0)])
        self.assertEqual(result["close_only_rows"], 1)
        self.assertEqual(len(reasons), 2)

    def test_unverified_or_invalid_partial_cannot_veto_valid_full(self):
        foreign = dict(self.row(3, 12, partial=True), currency="USD")
        bad_close = dict(self.row(3, 12, partial=True), price="not-a-price")
        result, full, partial, reasons = self.ingest([self.row(3, 10), foreign, bad_close])
        self.assertEqual(full, [("2026-09-03", 10.0)])
        self.assertEqual(partial, [])
        self.assertEqual(result["full_ohlc_rows"], 1)
        self.assertEqual(reasons, [(1, "HISTORY_CURRENCY_CONFLICT"), (2, "OPEN_NONPOSITIVE")])

    def test_conflict_retry_stays_deduplicated_and_other_day_is_immutable(self):
        stores = self.stores()
        rows = [self.row(2, 9), self.row(3, 10, partial=True), self.row(3, 12, partial=True)]
        first, full, partial, reasons = self.ingest(rows, stores=stores)
        retry, full2, partial2, reasons2 = self.ingest(
            rows, stores=stores, attempted_at="2026-09-05T14:00:00+00:00")
        self.assertEqual((full, partial, reasons), (full2, partial2, reasons2))
        self.assertEqual(full2, [("2026-09-02", 9.0)])
        self.assertEqual(partial2, [])
        self.assertEqual(retry["attempt_id"], first["attempt_id"])
        self.assertEqual(retry["versions_appended"], 0)
        self.assertEqual(stores[1].connection.execute(
            "SELECT count(*) FROM history_attempt_ledger_v2").fetchone()[0], 1)
        self.assertEqual(stores[0].connection.execute(
            "SELECT version_known_at FROM history_versions_v2").fetchone()[0],
            "2026-09-05T12:00:00.000000+00:00")

    def test_standalone_close_extractor_rejects_ambiguous_day(self):
        payload = [self.row(3, 10, partial=True), self.row(3, 12, partial=True),
                   self.row(4, 11, partial=True)]
        items = extract_rejected_close_evidence(
            payload, [RejectedRow(i,"OPEN_NONPOSITIVE") for i in range(3)],
            symbol="ABC", instrument_type="CEDEARS", market="BYMA", currency="ARS",
            settlement="A-24HS", observed_at="2026-09-05T12:00:00+00:00",
            as_of=datetime(2026,9,5,12,tzinfo=timezone.utc))
        self.assertEqual([(item.date,item.close) for item in items],[("2026-09-04", 11.0)])

    def test_empty_native_contract_does_not_admit_historical_prices(self):
        result, full, partial, reasons = self.ingest(
            [self.row(3, 10), self.row(4, 11, partial=True)], contract_verified=False)
        self.assertEqual(full, [])
        self.assertEqual(partial, [])
        self.assertEqual(result["close_only_rows"], 0)
        self.assertEqual([r[1] for r in reasons], ["HISTORY_PROVENANCE_UNVERIFIED"] * 2)


if __name__ == "__main__":
    unittest.main()

"""Post-cutover contract authority never inherits an archived provider hint."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bu_instrument_catalog as catalog
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_market_data import IOLMarketReader
from rc6_iol_reference_inventory import NATIVE_SPOT_SOURCE, publish
from rc6_ppi_shared_feed import _sha


AT = datetime(2026, 12, 28, 15, tzinfo=timezone.utc)
LEGACY = datetime(2026, 12, 26, 2, 59, tzinfo=timezone.utc)  # still Dec 25 ART
ARCHIVED_AT = datetime(2026, 12, 24, 14, tzinfo=timezone.utc)
ARCHIVE_CONTRACT = "PPI_SEARCH_INSTRUMENT + BYMA_SPOT_UNIT_CONVENTION"
KEYS = tuple(("IOL" + str(i), f, "BYMA", "ARS", "A-24HS")
             for i, f in enumerate(("ACCIONES", "CEDEARS", "ETFS")))


class ArchivedSpotCutover(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "paper.db"
        env = patch.dict(os.environ, POROTA_IOL_OBSERVATION_ROOT=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        def connect():
            db = sqlite3.connect(self.db)
            db.row_factory = sqlite3.Row
            return db
        self.store = SimpleNamespace(path=str(self.db), connect=connect)
        catalog.init_schema(self.store)
        with self.store.connect() as db:
            db.executescript("""CREATE TABLE candidate_universe(
                ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, settlement TEXT NOT NULL,
                market TEXT NOT NULL, can_simulate INTEGER NOT NULL, status TEXT NOT NULL,
                detail TEXT NOT NULL, last_checked_at TEXT NOT NULL,
                PRIMARY KEY(ticker,instrument_type,market));
                CREATE TABLE iol_catalog_receipts(
                ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, market TEXT NOT NULL,
                currency TEXT NOT NULL, settlement TEXT NOT NULL, asset_received_at TEXT NOT NULL,
                settlement_received_at TEXT NOT NULL, asset_sha256 TEXT NOT NULL, settlement_sha256 TEXT NOT NULL,
                rejected_at TEXT,
                PRIMARY KEY(ticker,instrument_type,market,currency,settlement)) WITHOUT ROWID;""")
            for key in KEYS:
                raw = dict(ticker=key[0], type=key[1], market=key[2], currency=key[3], settlement=key[4])
                catalog.persist(db, catalog.normalize_record(raw, key[4], ARCHIVED_AT.isoformat(), "ARCHIVED"))
            catalog.sync_candidate_universe(db, ARCHIVED_AT.isoformat())

    def _record(self, key, now=AT):
        return catalog.iol_spot_catalog(self.store, now=now, identity=key, include_contracts=True)[key]

    def _terms(self, key, now=AT):
        return catalog.quote_terms(self._record(key, now), now=now, iol_live_settlement=True)

    def _digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def _asset(self, key, **overrides):
        return dict(symbol=key[0], market="BCBA", currency=key[3], type=key[1],
                    term="T1", units_per_lot=1) | overrides

    def _receipt(self, key):
        receipt = dict(provider="IOL_REST", consumer="collector", method="get_asset_info",
                       arguments=dict(symbol=key[0], market="BCBA"), session_generation="1" * 64,
                       received_at=(AT - timedelta(minutes=5)).isoformat(), payload=self._asset(key))
        receipt["receipt_sha256"] = _sha(receipt)
        publish(SimpleNamespace(catalog_asset_receipts={key[0]: receipt}), self.root)

    def _reader(self, key, calls, *, asset=None, now=AT):
        def capture(endpoint, identity):
            self.assertEqual(tuple(identity), key)
            calls.append(endpoint)
            if endpoint == "asset":
                data = asset if asset is not None else self._asset(key)
            elif endpoint == "quote":
                data = dict(symbol=key[0], market="BCBA", currency=key[3], settlement_term="T1",
                            prices={"current": 100})
            elif endpoint == "depth":
                data = dict(symbol=key[0], market="BCBA", currency=key[3], settlement_term="T1",
                            last_updated=now.isoformat(), bids=[{"price": 99, "size": 10}],
                            asks=[{"price": 101, "size": 10}])
            else:
                self.fail("UNEXPECTED_ENDPOINT")
            return data, now
        return IOLMarketReader(None, capture=capture, clock=lambda: now, trade_clock=lambda _: now)

    def test_archived_fallback_is_discovery_only_without_native_witness(self):
        before = self._digest()
        plan = catalog.iol_spot_catalog(self.store, now=AT, scanner_plan=True, include_contracts=True)
        for key in KEYS:
            with self.subTest(key=key):
                self.assertIn(key, plan, "keep discovery coverage")
                observed = self._record(key)
                terms = self._terms(key)
                self.assertEqual(observed["settlement_source"], "PPI_FIELD")
                self.assertEqual(terms["opening_block_reason"], "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")
                self.assertIsNone(terms["metadata_source"], "no current source claim from archived key")
        self.assertEqual(self._digest(), before)

    def test_archived_one_unit_contract_contradiction_stops_before_quote_depth(self):
        # This is the real archived fallback contract, not a synthetic source label.
        key = KEYS[0]
        contract = self._terms(key)["contract"]
        self.assertEqual(contract.metadata_source, ARCHIVE_CONTRACT)
        for case in ("10", "bool", "missing", "wrong_term"):
            with self.subTest(case=case):
                asset = self._asset(key)
                if case == "10":
                    asset["units_per_lot"] = 10
                elif case == "bool":
                    asset["units_per_lot"] = True
                elif case == "missing":
                    del asset["units_per_lot"]
                else:
                    asset["term"] = "T0"
                calls = []
                reader = self._reader(key, calls, asset=asset)
                with self.assertRaisesRegex(IOLRestError, "^IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED$"):
                    reader.observe(key, contract=contract)
                self.assertEqual(calls, ["asset"])

    def test_fresh_native_read_of_archived_hint_does_not_create_entry_authority(self):
        key = KEYS[0]
        terms = self._terms(key)
        calls = []
        observation = self._reader(key, calls).observe(key, contract=terms["contract"])
        self.assertEqual(calls, ["asset", "quote", "depth"])
        self.assertEqual(observation.quote.metadata_source, "IOL_REST")
        self.assertEqual(observation.quote.opening_block_reason,
                         "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")

    def test_native_witness_and_live_proof_allow_exact_spot_contract(self):
        before = self._digest()
        for key in KEYS:
            with self.subTest(key=key):
                self._receipt(key)
                terms = self._terms(key)
                self.assertEqual(terms["opening_block_reason"], "")
                self.assertEqual(terms["contract"].metadata_source, NATIVE_SPOT_SOURCE)
                self.assertEqual(terms["contract"].cash_multiplier, Decimal(1))
                calls = []
                obs = self._reader(key, calls).observe(key, contract=terms["contract"])
                self.assertEqual(calls, ["asset", "quote", "depth"])
                self.assertEqual(obs.quote.metadata_source, "IOL_REST")
                self.assertEqual(obs.quote.contract.key, key)
        self.assertEqual(self._digest(), before)

    def test_held_archive_contract_exit_only_does_not_require_entry_witness(self):
        key = KEYS[0]
        held = self._terms(key, now=LEGACY)["contract"]
        self.assertEqual(held.metadata_source, ARCHIVE_CONTRACT)
        calls = []
        # Absence of current unit/term is not a new ENTRY authorization.
        asset = self._asset(key); asset.pop("units_per_lot"); asset.pop("term")
        observation = self._reader(key, calls, asset=asset).observe(key, contract=held, exit_only=True)
        self.assertEqual(observation.quote.contract, held)
        self.assertEqual(calls, ["asset", "depth"])
        self.assertEqual(observation.quote.opening_block_reason, "IOL_EXIT_OBSERVATION_ONLY")

    def _seed_explicit_archive(self, key, label):
        raw = dict(ticker=key[0], type=key[1], market=key[2], currency=key[3], settlement=key[4],
                   financial_contract_v17=dict(currency=key[3], market=key[2], settlement=key[4],
                                               cash_multiplier="1", quantity_step="1", metadata_source=label))
        with self.store.connect() as db:
            catalog.persist(db, catalog.normalize_record(raw, key[4], ARCHIVED_AT.isoformat(), "ARCHIVED"))
            catalog.sync_candidate_universe(db, ARCHIVED_AT.isoformat())

    def test_explicit_archive_source_labels_never_grant_current_spot_authority(self):
        for key, label in zip(KEYS, ("PPI_EXPLICIT_CONTRACT", "CONTRACT_EVIDENCE_V2_BOUND", NATIVE_SPOT_SOURCE)):
            with self.subTest(key=key, label=label):
                self._seed_explicit_archive(key, label)
                before = self._digest()
                terms = self._terms(key)
                self.assertEqual(terms["contract"].metadata_source, label, "preserve historical economics")
                self.assertEqual(terms["opening_block_reason"], "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")
                self.assertIsNone(terms["metadata_source"])
                legacy = self._terms(key, now=LEGACY)
                self.assertEqual(legacy["opening_block_reason"], "")
                self.assertTrue(legacy["metadata_source"].startswith("PPI_CATALOG:"))
                self.assertEqual(self._digest(), before)

    def test_explicit_archive_current_quote_holds_and_preserves_held_exit(self):
        key = KEYS[0]
        self._seed_explicit_archive(key, "PPI_EXPLICIT_CONTRACT")
        contract = self._terms(key)["contract"]
        calls = []
        observed = self._reader(key, calls).observe(key, contract=contract)
        self.assertEqual(calls, ["asset", "quote", "depth"])
        self.assertEqual(observed.quote.opening_block_reason, "IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED")
        self.assertEqual(observed.quote.contract, contract)
        calls = []
        observed = self._reader(key, calls).observe(key, contract=contract, exit_only=True)
        self.assertEqual(calls, ["asset", "depth"])
        self.assertEqual(observed.quote.opening_block_reason, "IOL_EXIT_OBSERVATION_ONLY")
        self.assertEqual(observed.quote.contract, contract)

    def test_pre_cutover_replay_unchanged(self):
        key = KEYS[0]
        terms = self._terms(key, now=LEGACY)
        self.assertEqual(terms["opening_block_reason"], "")
        self.assertTrue(terms["metadata_source"].startswith("PPI_CATALOG:"))
        calls = []
        self._reader(key, calls, now=LEGACY, asset=self._asset(key, units_per_lot=10)).observe(key, contract=terms["contract"])
        self.assertEqual(calls, ["asset", "quote", "depth"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

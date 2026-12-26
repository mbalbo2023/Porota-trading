"""Native repo proof and inventory do not require a retired provider marker."""
import builtins
import hashlib
import json
import os
import sqlite3
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime
from decimal import Decimal as D
from unittest.mock import patch

import rc6_caucion_repo_book as repo
from bt_caucion_paper import CaucionOffer
from rc6_readonly_unix_transport import _canonical_bytes
from rc6_release_identity import release_coordinates

AT = datetime.fromisoformat("2026-12-28T14:30:00+00:00")
KEY = ("PESOS1", "CAUCIONES", "BYMA", "ARS", "INMEDIATA")


def connection():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""CREATE TABLE financial_instrument_catalog(
        ticker TEXT, instrument_type TEXT, market TEXT, currency TEXT, settlement TEXT,
        status TEXT, last_seen_at TEXT, metadata_json TEXT, capability TEXT);
        CREATE TABLE candidate_identity_v2(
        ticker TEXT, instrument_type TEXT, market TEXT, currency TEXT, settlement TEXT,
        can_simulate INTEGER, status TEXT, detail TEXT);""")
    return db


def catalog(db, key=KEY, raw=None, status="AVAILABLE", clock="2026-12-28T14:29:00Z"):
    db.execute("INSERT INTO financial_instrument_catalog VALUES (?,?,?,?,?,?,?,?,?)",
        (*key,status,clock,json.dumps({} if raw is None else raw), "READY_PAPER_CAUCION_PLACING"))


def ledger(db, allowed=1, detail="READY_PAPER_CAUCION_PLACING", status="AVAILABLE"):
    db.execute("INSERT INTO candidate_identity_v2 VALUES (?,?,?,?,?,?,?,?)",
               (*KEY,allowed,status,detail))


def book(**overrides):
    return {
        "identity": list(KEY), "provider_instrument_id": "repo-1", "provider_payload_sha256": "a"*64,
        "side": "COLOCADORA", "term_days": 1, "freshness_basis": "PROVIDER_BOOK_TIMESTAMP",
        "provider_book_at": "2026-12-28T14:29:52Z", "received_at": "2026-12-28T14:29:55Z",
        "maturity_at": "2026-12-29T20:00:00Z", "annual_rate_fraction": ".30",
        "available_principal": "100000", "minimum_principal": "100",
        "principal_step": "1", "day_count_basis": 365, "fee_payment": "MATURITY",
        "quoted_total_fees": "1", "fee_quote_principal": "10000", **overrides,
    }


class TestNativeRepoNeutralCatalog(unittest.TestCase):
    def setUp(self):
        self.db = connection()
        self.addCleanup(self.db.close)

    def qualify(self, pending=()):
        with patch("bu_instrument_catalog._candidate_retry_ambiguities", return_value=set()):
            return repo._catalog_reason(self.db, KEY, at=AT, pending=pending)

    def test_native_identity_can_qualify_without_archived_provider_label(self):
        catalog(self.db, raw={"_discovery_source": "IOL_REST", "ticker": "PESOS1",
                              "type": "CAUCION", "currency": "ARS", "market": "BYMA"})
        ledger(self.db)
        self.assertEqual(self.qualify(), "")
        # Only the private qualifier AFTER verified native/signed fields.
        # Public iol_offers_from_store still owns independent signature check.
        with patch("cp_contract_evidence_v2_hf6.pending_material_changes", return_value=set()), \
                patch("bu_instrument_catalog._candidate_retry_ambiguities", return_value=set()):
            offers, rejected = repo._qualified_offers(
                self.db, {"provider":"IOL_REST","books":[book()]}, AT)
            self.assertEqual(rejected, [])
            self.assertEqual(len(offers), 1)
            self.assertEqual(offers[0].quoted_total_fees, D(1))
            for change in ({"side":"TOMADORA"}, {"term_days":2}, {"quoted_total_fees":None},
                           {"provider_book_at":"2026-12-28T14:20:00Z"}):
                with self.subTest(change=change):
                    bad, reasons = repo._qualified_offers(
                        self.db, {"provider":"IOL_REST","books":[book(**change)]}, AT)
                    self.assertEqual(bad, [])
                    self.assertTrue(reasons)

    def test_public_path_requires_real_signature_for_independent_native_book(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        catalog(self.db, raw={"_discovery_source":"IOL_REST"})
        ledger(self.db)
        release = ["a"*40,"b"*40]
        secret = Ed25519PrivateKey.generate()
        public = secret.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        pin = {"schema":repo.AUTHORITY_SCHEMA,"release":release,"provider":"IOL_REST",
               "signer_sha256":hashlib.sha256(public).hexdigest()}
        claims = {"schema":repo.SCHEMA,"release":release,"provider":"IOL_REST","books":[book()]}
        receipt = {"claims":claims,"public_key_hex":public.hex(),
                   "signature_hex":secret.sign(_canonical_bytes(claims)).hex()}
        with tempfile.TemporaryDirectory() as directory, \
                patch.dict(os.environ, {"POROTA_BUILD_SHA":release[0],"POROTA_CANDIDATE_TREE_SHA":release[1]}), \
                patch.object(repo,"artifact_root",return_value=Path(directory)), \
                patch.object(repo,"_native_reference_offers",return_value=([],["IOL_REPO_REFERENCE_MISSING"])), \
                patch("scripts.rc6_operator_paper_rearm._root_owned_receipt",return_value=pin), \
                patch("cp_contract_evidence_v2_hf6.pending_material_changes",return_value=set()), \
                patch("bu_instrument_catalog._candidate_retry_ambiguities",return_value=set()):
            path=Path(directory)/repo.RECEIPT_NAME
            path.write_text(json.dumps(receipt))
            store=SimpleNamespace(path="synthetic.db")
            offers,reasons=repo.iol_offers_from_store(store,at=AT,connection=self.db)
            self.assertEqual(len(offers),1)
            self.assertEqual(reasons,[])
            receipt["signature_hex"]="00"*64
            path.write_text(json.dumps(receipt))
            offers,reasons=repo.iol_offers_from_store(store,at=AT,connection=self.db)
            self.assertEqual(offers,[])
            self.assertEqual(reasons,["CAUCION_REPO_BOOK_SIGNATURE_INVALID"])

    def test_ambiguous_inventory_negative_or_explicit_conflict_stays_closed(self):
        catalog(self.db, raw={"ticker":"PESOS1"})
        ledger(self.db)
        catalog(self.db, key=("PESOS1","BONOS","BYMA","ARS","A-24HS"), status="STALE")
        self.assertEqual(self.qualify(), "CAUCION_REPO_BOOK_CATALOG_IDENTITY_NOT_UNIQUE")
        self.db.execute("DELETE FROM financial_instrument_catalog WHERE instrument_type='BONOS'")
        for raw, expected in (
            ({"operable":False}, "CAUCION_REPO_BOOK_CATALOG_IDENTITY_UNVERIFIED"),
            ({"_contract_conflicts":["currency"]}, "CAUCION_REPO_BOOK_CATALOG_IDENTITY_UNVERIFIED"),
            ({"symbol":"PESOS2"}, "CAUCION_REPO_BOOK_CATALOG_IDENTITY_CONFLICT"),
            ({"currency":"USD"}, "CAUCION_REPO_BOOK_CATALOG_IDENTITY_CONFLICT"),
        ):
            self.db.execute("UPDATE financial_instrument_catalog SET metadata_json=?", (json.dumps(raw),))
            self.assertEqual(self.qualify(), expected)

    def test_pending_retry_and_unrelated_ledger_holds_remain_binding(self):
        catalog(self.db)
        ledger(self.db, allowed=0, detail="CAPABILITY:NEEDS_CAUCION_TERMS")
        self.assertEqual(self.qualify(), "")
        self.assertEqual(self.qualify({(KEY[1],KEY[0],*KEY[2:])}), "CHANGED_REVIEW_REQUIRED")
        with patch("bu_instrument_catalog._candidate_retry_ambiguities", return_value={KEY}):
            self.assertEqual(repo._catalog_reason(self.db, KEY, at=AT, pending=set()), "RETRY_IDENTITY_AMBIGUOUS")
        self.db.execute("UPDATE candidate_identity_v2 SET detail='OPERATOR_HOLD'")
        self.assertEqual(self.qualify(), "CAUCION_REPO_BOOK_CANDIDATE_BLOCKED")

    def test_native_reference_same_side_is_still_not_an_executable_fill(self):
        with patch.object(repo, "_native_reference_offers", return_value=([object()], [])), \
                patch.object(repo, "_read_signed_books", side_effect=AssertionError("signed fallback used")):
            offers, rejected = repo.iol_offers_from_store(None, at=AT, connection=self.db)
            self.assertEqual(offers, [])
            self.assertIn(repo.COUNTERPARTY_FILL_UNVERIFIED, rejected)

    def test_native_offer_hash_and_release_coordinates_no_retired_import(self):
        evidence = {"schema":repo.NATIVE_MODEL, "provider_book_clock_verified":False,
                    "account_tariff_verified":False, "real_routes_used":[]}
        pin = hashlib.sha256(_canonical_bytes(evidence)).hexdigest()
        original = builtins.__import__
        def guarded(name,*args,**kwargs):
            if name in ("au_fee_schedule", "rc6_ppi_shared_feed", "rc6_ppi_native_request_receipt"):
                raise AssertionError("retired module imported by native offer: " + name)
            return original(name,*args,**kwargs)
        with patch("builtins.__import__",side_effect=guarded):
            offer = CaucionOffer(
                instrument_id="PESOS1", currency="ARS", annual_rate_fraction=D(".30"),
                start_date="2026-12-28", maturity_at="2026-12-29T20:00:00Z",
                quoted_at="2026-12-28T14:29:55Z", available_principal=D(1000),
                minimum_principal=D(100), principal_step=D(1), day_count_basis=365,
                fee_payment="MATURITY", metadata_source=repo.NATIVE_SOURCE_PREFIX+pin,
                paper_fill_policy=repo.NATIVE_FILL_POLICY, fee_authority=repo.NATIVE_FEE_AUTHORITY,
                paper_model_evidence=evidence)
            self.assertEqual(offer.fee_authority,repo.NATIVE_FEE_AUTHORITY)
            with patch.dict(os.environ, {"POROTA_BUILD_SHA":"a"*40,"POROTA_CANDIDATE_TREE_SHA":"b"*40}):
                self.assertEqual(release_coordinates(),["a"*40,"b"*40])
            with patch.dict(os.environ, {"POROTA_BUILD_SHA":"BAD","POROTA_CANDIDATE_TREE_SHA":"b"*40}):
                self.assertIsNone(release_coordinates())

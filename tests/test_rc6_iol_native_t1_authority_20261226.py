"""Native receipts, not archived labels, authorize restricted IOL reference reads."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import sqlite3

import pytest

from iol_shadow_collector_rc6 import is_verified_t1_reference_window
from rc6_iol_catalog_receipt import CatalogReceipt, persist, reject
from rc6_iol_reference_inventory import (
    SCHEMA, _bucket, native_t1_reference_keys, IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS,
)
from rc6_ppi_shared_feed import _sha


AT = datetime.fromisoformat("2026-12-28T17:30:00-03:00")
KEY = ("GGAL", "ACCIONES", "BYMA", "ARS", "A-24HS")
BASIS = AT - timedelta(minutes=10)
SEEN = BASIS - timedelta(hours=1)


@pytest.fixture
def db():
    with sqlite3.connect(":memory:") as connection:
        connection.executescript("""
        CREATE TABLE financial_instrument_catalog(
            ticker, instrument_type, market, currency, settlement,
            status, last_seen_at, settlement_source,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        CREATE TABLE iol_catalog_receipts(
            ticker, instrument_type, market, currency, settlement,
            asset_received_at, settlement_received_at, asset_sha256,
            settlement_sha256, rejected_at,
            PRIMARY KEY(ticker,instrument_type,market,currency,settlement));
        """)
        yield connection


def insert(db, key=KEY, *, source="PPI_FIELD", status="AVAILABLE", seen=SEEN):
    db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?)",
               (*key, status, seen.isoformat(), source))


def scanner(db, key=KEY, *, stamp=BASIS):
    persist(db, CatalogReceipt(key, stamp.isoformat(), stamp.isoformat(),
                              "a"*64, "b"*64), max(AT, stamp))


def collector(root, key=KEY, *, stamp=BASIS, family=None, term="T1", tamper=False):
    payload = {"symbol": key[0], "market": "BCBA", "type": family or key[1],
               "currency": key[3], "term": term}
    receipt = {"provider": "IOL_REST", "session_generation": "c"*64,
               "consumer": "collector", "method": "get_asset_info",
               "arguments": {"symbol": key[0], "market": "BCBA"},
               "received_at": stamp.isoformat(), "payload": payload}
    receipt["receipt_sha256"] = _sha(receipt)
    if tamper:
        receipt["receipt_sha256"] = "0"*64
    file = _bucket(root, key[0])
    file.write_text(json.dumps({"schema": SCHEMA, "receipts": {key[0]: receipt}}))


def test_archived_label_never_grants_native_t1(db, tmp_path):
    insert(db)
    assert not native_t1_reference_keys(db, tmp_path, AT)
    assert not is_verified_t1_reference_window(AT, family=KEY[1], market=KEY[2],
                                               settlement=KEY[4], settlement_source="PPI_FIELD")
    assert is_verified_t1_reference_window(AT, family=KEY[1], market=KEY[2],
                                           settlement=KEY[4], native_receipt=True)
    scanner(db)
    assert native_t1_reference_keys(db, tmp_path, AT) == {KEY}
    # The proof, not historical labels, owns late native authority.
    db.execute("UPDATE financial_instrument_catalog SET settlement_source='ARCHIVED_HINT'")
    assert native_t1_reference_keys(db, tmp_path, AT) == {KEY}
    assert not native_t1_reference_keys(db, tmp_path, AT, candidates=set())


@pytest.mark.parametrize("change", ["negative", "collision", "stale", "newer_lineage",
                                     "old_receipt", "future_receipt", "bad_digest"])
def test_exact_scanner_receipt_vetoes(db, tmp_path, change):
    insert(db, seen=AT-timedelta(days=20))
    scanner(db, stamp=AT-timedelta(seconds=IOL_NATIVE_IDENTITY_MAX_AGE_SECONDS+1)
            if change == "old_receipt" else AT+timedelta(seconds=1)
            if change == "future_receipt" else BASIS)
    if change == "negative":
        reject(db, KEY, BASIS + timedelta(seconds=1))
    elif change == "collision":
        insert(db, (*KEY[:3], "USD", KEY[4]), status="STALE")
    elif change == "stale":
        db.execute("UPDATE financial_instrument_catalog SET status='STALE'")
    elif change == "newer_lineage":
        db.execute("UPDATE financial_instrument_catalog SET last_seen_at=?", (AT.isoformat(),))
    elif change == "bad_digest":
        db.execute("UPDATE iol_catalog_receipts SET settlement_sha256='bad'")
    assert not native_t1_reference_keys(db, tmp_path, AT)


def test_collector_receipt_is_exact_and_can_veto_older_scanner(db, tmp_path):
    insert(db)
    collector(tmp_path, term="T0")
    assert not native_t1_reference_keys(db, tmp_path, AT)
    collector(tmp_path, tamper=True)
    assert not native_t1_reference_keys(db, tmp_path, AT)
    collector(tmp_path)
    assert native_t1_reference_keys(db, tmp_path, AT) == {KEY}
    scanner(db)
    collector(tmp_path, term="T0", stamp=BASIS + timedelta(seconds=1))
    # Native default T0 isn't a contradiction to an exact T1 scanner book.
    assert native_t1_reference_keys(db, tmp_path, AT) == {KEY}
    collector(tmp_path, family="CEDEARS", stamp=BASIS + timedelta(seconds=1))
    assert not native_t1_reference_keys(db, tmp_path, AT)
    collector(tmp_path, stamp=BASIS + timedelta(seconds=2))
    assert native_t1_reference_keys(db, tmp_path, AT) == {KEY}
    reject(db, KEY, BASIS + timedelta(seconds=2))
    assert not native_t1_reference_keys(db, tmp_path, AT)


def test_capacity_and_closed_session_never_access_proof_without_window(db, tmp_path):
    insert(db)
    scanner(db)
    with pytest.raises(ValueError, match="LATE_CATALOG_CAPACITY_UNVERIFIED"):
        native_t1_reference_keys(db, tmp_path, AT, max_rows=0)
    assert not native_t1_reference_keys(db, tmp_path, AT.replace(hour=22), max_rows=0)

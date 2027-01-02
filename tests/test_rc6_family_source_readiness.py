"""Local synthetic census of the installed native catalog and IOL clocks."""
from datetime import datetime, timedelta, timezone
import json
import sqlite3

import pytest

from bs_instrument_contracts import FAMILIES
from scripts import rc6_family_source_readiness as audit

NOW = datetime(2026, 12, 27, 20, tzinfo=timezone.utc)
STAMP = NOW.isoformat()
KEY = ("ticker", "instrument_type", "market", "currency", "settlement")


@pytest.fixture
def db():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE financial_instrument_catalog(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,
      settlement TEXT,status TEXT,capability TEXT,last_seen_at TEXT,settlement_source TEXT);
    CREATE TABLE candidate_identity_v2(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
      can_simulate INTEGER,status TEXT,detail TEXT,checked_at TEXT);
    CREATE TABLE candidate_refresh_state(id INTEGER,state TEXT,checked_at TEXT);
    CREATE TABLE iol_catalog_receipts(ticker TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,
      asset_received_at TEXT,settlement_received_at TEXT,asset_sha256 TEXT,settlement_sha256 TEXT,rejected_at TEXT);
    CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY, symbol TEXT,asset_class TEXT,market TEXT,currency TEXT,
      settlement TEXT,source TEXT,metadata_source TEXT,observed_at TEXT,trade_at TEXT,book_at TEXT,last_kind TEXT,
      iol_trade_evidence TEXT);
    CREATE INDEX idx_snapshot_identity ON market_snapshots(symbol,asset_class,settlement,currency,market,id);
    """)
    db.execute("INSERT INTO candidate_refresh_state VALUES(1,'COMPLETE',?)", (STAMP,))
    for family in sorted(FAMILIES):
        add(db, ("PRIVATE_FIXTURE", family, "BYMA", "ARS", "INMEDIATA"))
    db.commit()
    yield db
    db.close()


def add(db, key, *, eligible=1, detail=""):
    db.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,'AVAILABLE','READY_PAPER_TEST',?,'PPI_FIELD')", (*key, STAMP))
    db.execute("INSERT INTO candidate_identity_v2 VALUES(?,?,?,?,?,?,?, ?,?)",
               (*key, eligible, "AVAILABLE" if eligible else "PAUSED_EXPLICIT", detail, STAMP))
    db.execute("INSERT INTO iol_catalog_receipts VALUES(?,?,?,?,?,?,?,?,?,NULL)", (*key, STAMP, STAMP, "a"*64, "b"*64))
    witness = {"identity": list(key), "trade_at": STAMP, "received_at": STAMP, "gateway_generation": "c"*64}
    db.execute("INSERT INTO market_snapshots VALUES(NULL,?,?,?,?,?,'PRODUCTION_PAPER','IOL_REST',?,?,?,'TRADE',?)",
               (*key, STAMP, STAMP, STAMP, json.dumps(witness)))


def observe(db):
    db.commit()
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    return audit.audit_family_readiness(db, NOW)


def test_denominator_exact_five_keys_ten_families_and_no_authority(db):
    add(db, ("PRIVATE_FIXTURE", "ACCIONES", "BCBA", "ARS", "24HS"), eligible=0,
        detail="PPI_PRIMARY_IDENTITY_NOT_VERIFIED; PRIVATE_SECRET")
    add(db, ("REFERENCE", "INDICES", "BYMA", "ARS", "INMEDIATA"))
    result = observe(db)
    assert result["state"] == "OBSERVED"
    assert result["catalog_rows"] == 12 and result["outside_canonical_catalog_identities"] == 1
    assert set(result["families"]) == FAMILIES
    family = result["families"]["ACCIONES"]
    assert family["catalog_identities"] == 2
    assert family["catalog_eligible"] == family["catalog_blocked"] == 1
    assert family["blocked_reasons"] == {"PPI_PRIMARY_IDENTITY_NOT_VERIFIED": 1}
    assert result["runtime_entry_authority"] is False
    assert result["full_runtime_readiness_state"] == "NO_VERIFICADO"
    assert audit.acceptable_family_readiness(result)
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize("scenario", ["marker", "candidate-clock", "missing", "duplicate"])
def test_incomplete_or_ambiguous_candidate_never_eligible(db, scenario):
    if scenario == "marker":
        db.execute("UPDATE candidate_refresh_state SET state='RUNNING'")
    elif scenario == "candidate-clock":
        db.execute("UPDATE candidate_identity_v2 SET checked_at=? WHERE instrument_type='ACCIONES'",
                   ((NOW-timedelta(seconds=1)).isoformat(),))
    elif scenario == "missing":
        db.execute("DELETE FROM candidate_identity_v2 WHERE instrument_type='ACCIONES'")
    else:
        db.execute("INSERT INTO candidate_identity_v2 SELECT * FROM candidate_identity_v2 WHERE instrument_type='ACCIONES'")
    result = observe(db)
    assert result["state"] == "NO_VERIFICADO"
    assert result["families"]["ACCIONES"]["catalog_eligible"] == 0
    assert audit.acceptable_family_readiness(result)


def test_stale_rejected_future_and_inexact_iol_evidence_do_not_become_fresh(db):
    old = (NOW-timedelta(days=15)).isoformat()
    db.execute("UPDATE financial_instrument_catalog SET last_seen_at=? WHERE instrument_type='BONOS'", (old,))
    db.execute("UPDATE iol_catalog_receipts SET asset_received_at=?,settlement_received_at=? WHERE instrument_type='BONOS'", (old, old))
    db.execute("UPDATE iol_catalog_receipts SET rejected_at=? WHERE instrument_type='CEDEARS'", (STAMP,))
    db.execute("UPDATE iol_catalog_receipts SET settlement_received_at=? WHERE instrument_type='ETFS'", ((NOW+timedelta(seconds=1)).isoformat(),))
    stale_witness={"identity":["PRIVATE_FIXTURE","BONOS","BYMA","ARS","INMEDIATA"],"trade_at":old,"received_at":old,"gateway_generation":"c"*64}
    db.execute("UPDATE market_snapshots SET trade_at=?,book_at=?,observed_at=?,iol_trade_evidence=? WHERE asset_class='BONOS'", (old,old,old,json.dumps(stale_witness)))
    db.execute("UPDATE market_snapshots SET iol_trade_evidence='{}' WHERE asset_class='ACCIONES'")
    result=observe(db)
    assert result["families"]["BONOS"]["iol_identity"]["STALE"] == 1
    assert result["families"]["CEDEARS"]["iol_identity"]["BLOCKED"] == 1
    assert result["families"]["ETFS"]["iol_identity"]["NO_VERIFICADO"] == 1
    assert result["families"]["ACCIONES"]["iol_market_clocks"]["NO_VERIFICADO"] == 1
    assert result["families"]["BONOS"]["iol_market_clocks"]["STALE"] == 1
    assert result["full_runtime_readiness_state"] == "NO_VERIFICADO"


def test_missing_transaction_table_and_forged_denominator_are_rejected(db):
    result=audit.audit_family_readiness(db,NOW)
    assert not audit.acceptable_family_readiness(result)
    result=observe(db)
    result["families"]["FCI"]["catalog_identities"] += 1
    assert not audit.acceptable_family_readiness(result)


def test_missing_optional_iol_tables_do_not_fabricate_freshness(db):
    db.execute("DROP TABLE iol_catalog_receipts")
    db.execute("DROP TABLE market_snapshots")
    proof=observe(db)
    assert proof["state"]=="OBSERVED"  # census scope only
    assert not proof["iol_identity_read"] and not proof["iol_market_clock_read"]
    assert all(x["iol_identity"]["NO_VERIFICADO"]==x["catalog_identities"] and
               x["iol_market_clocks"]["NO_VERIFICADO"]==x["catalog_identities"] for x in proof["families"].values())
    assert audit.acceptable_family_readiness(proof)


def test_budget_exhaustion_and_future_marker_are_not_observed(db):
    db.execute("UPDATE candidate_refresh_state SET checked_at=?", ((NOW+timedelta(seconds=1)).isoformat(),))
    proof=observe(db)
    assert proof["state"]=="NO_VERIFICADO" and not proof["generation_complete"]
    assert all(x["catalog_eligible"]==0 for x in proof["families"].values())
    assert audit.acceptable_family_readiness(proof)
    result=audit.audit_family_readiness(db,NOW,deadline=0)
    assert result["state"]=="NO_VERIFICADO" and result["reason"]=="FAMILY_SOURCE_QUERY_BUDGET"
    assert not audit.acceptable_family_readiness(result)


def test_native_iol_clock_can_be_fresh_without_admission_in_closed_market(db):
    result=observe(db)
    assert result["families"]["ACCIONES"]["iol_identity"]["FRESH"]==1
    assert result["families"]["ACCIONES"]["iol_market_clocks"]["FRESH"]==1
    assert result["families"]["ACCIONES"]["eligible_with_fresh_iol_identity"]==1
    assert result["families"]["ACCIONES"]["eligible_with_fresh_iol_market_clocks"]==1
    assert result["full_runtime_readiness_state"]=="NO_VERIFICADO" and result["runtime_entry_authority"] is False


def test_advanced_catalog_origin_cannot_inherit_prior_positive_candidate(db):
    previous = NOW - timedelta(minutes=1)
    db.execute("UPDATE candidate_refresh_state SET checked_at=?", (previous.isoformat(),))
    db.execute("UPDATE candidate_identity_v2 SET checked_at=?", (previous.isoformat(),))
    db.execute("UPDATE financial_instrument_catalog SET last_seen_at=?", (previous.isoformat(),))
    # In-place source revision: exact key still unchanged, marker and candidate
    # rows still from one coherent but earlier generation.
    db.execute("UPDATE financial_instrument_catalog SET last_seen_at=? WHERE instrument_type='ACCIONES'", (STAMP,))
    result = observe(db)
    group = result["families"]["ACCIONES"]
    assert result["generation_complete"] is True  # marker remains structurally complete
    assert result["state"] == "NO_VERIFICADO"
    assert group["catalog_eligible"] == 0 and group["catalog_unknown"] == 1
    assert group["eligible_with_fresh_iol_identity"] == 0
    assert result["families"]["FCI"]["catalog_eligible"] == 1
    assert result["runtime_entry_authority"] is False
    assert audit.acceptable_family_readiness(result)


@pytest.mark.parametrize("generation", [int("1"*64), "1"*64])
def test_market_clock_requires_native_generation_string(db, generation):
    key = ["PRIVATE_FIXTURE", "ACCIONES", "BYMA", "ARS", "INMEDIATA"]
    witness = {"identity": key, "trade_at": STAMP, "received_at": STAMP,
               "gateway_generation": generation}
    db.execute("UPDATE market_snapshots SET iol_trade_evidence=? WHERE asset_class='ACCIONES'",
               (json.dumps(witness),))
    proof = observe(db)
    family = proof["families"]["ACCIONES"]
    assert proof["state"] == "OBSERVED"  # census does not claim market authority
    assert proof["runtime_entry_authority"] is False
    expected = "FRESH" if isinstance(generation, str) else "NO_VERIFICADO"
    assert family["iol_market_clocks"][expected] == 1
    assert family["eligible_with_fresh_iol_market_clocks"] == int(expected == "FRESH")
    assert audit.acceptable_family_readiness(proof)

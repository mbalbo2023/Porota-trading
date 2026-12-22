"""Separate FI admin exemption is not a trade, and never leaks target authority."""
from dataclasses import asdict
from datetime import datetime, timedelta
import gc
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from bs_instrument_contracts import contract_from_metadata
from rc6_audit_evidence.package import (EvidenceError, FI_ADMIN_VOID_AUTHORITY,
                                        FI_ADMIN_VOID_SOURCE_PROOF, canonical, export_package)
from rc6_audit_evidence.recompute import verify_package
from rc6_fixed_income_admin_cancel import cancel_open_fi_position, plan_open_fi_admin_cancel
from rc6_fixed_income_event_ledger import record_opening_lot
from rc6_fixed_income_sale_witness import init_schema as init_witness_schema
from test_rc6_fixed_income_event_ledger import lot
from test_rc6_fixed_income_paper_bridge import OPENED

PAPER_ID = "PAPER-AL30"  # synthetic fixture only; never a live target
CUT = "2026-10-29T16:00:00+00:00"
DUE = "2026-10-28T16:00:00+00:00"


def pristine_on(path, *, cancel=True):
    store, _ = lot(path)
    terms = contract_from_metadata("SYNTH-ON", "OBLIGACIONES", {
        "market": "BYMA", "currency": "ARS", "settlement": "A-24HS",
        "cash_multiplier": "0.01", "quantity_step": "1", "minimum_quantity": "1",
        "metadata_source": "SYNTHETIC_PPI_EXACT_CONTRACT",
    })
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        features = {"financial_contract": asdict(terms), "contract_cash_multiplier": "0.01"}
        db.execute("UPDATE paper_positions SET symbol=?,asset_class=?,features_json=? WHERE paper_id=?",
                   ("SYNTH-ON","OBLIGACIONES",json.dumps(features, default=str),PAPER_ID))
        init_witness_schema(db)
        record_opening_lot(db,PAPER_ID)
        db.execute("""INSERT INTO paper_exit_intents(paper_id,state,cause,due_at,blocked_reason,supervised_at)
                      VALUES(?,?,?,?,?,?)""",(PAPER_ID,"EXIT_PENDING_MARKET_CLOSED","MAX_HOLD_PAPER",DUE,"PAPER_SYNTHETIC",DUE))
        db.execute("""INSERT INTO paper_learning_samples(paper_id,source,strategy_version,feature_timestamp,features_json)
                      VALUES(?,?,?,?,?)""",(PAPER_ID,"PRODUCTION_PAPER","SYNTH",OPENED,"{}"))
        plan=plan_open_fi_admin_cancel(db,PAPER_ID,CUT)
        authority={"candidate_sha":"a"*40,"candidate_tree":"b"*40,"predecessor_sha":"c"*40,
                   "predecessor_tree":"d"*40,"predecessor_attempt":"123456-1","approval_comment_id":"12345678",
                   "paper_id":PAPER_ID,"plan_sha256":plan["plan_sha256"]}
        if cancel:
            cancel_open_fi_position(db,PAPER_ID,CUT,authority,expected_plan_sha256=plan["plan_sha256"])
    return store,plan,authority


def emit(store, path, end_day):
    day=datetime.fromisoformat(end_day).date()
    gc.collect()
    return export_package(store.path,path,sessions=[(day-timedelta(days=i)).isoformat() for i in range(19,-1,-1)],
                          pseudonym_key=b"fi-admin-test-seed"+bytes(range(32)))


@pytest.fixture
def private_dir():
    with TemporaryDirectory(prefix="rc6-fi-admin-evidence-",dir="/tmp") as name:
        yield Path(name)


def test_fi_void_pristine_seed_is_excluded_not_realized_and_redacted(private_dir):
    store,plan,authority=pristine_on(private_dir/"db")
    destination=private_dir/"evidence"
    result=emit(store,destination,CUT)
    report=verify_package(destination,expected_manifest_sha256=result["manifest_sha256"])
    assert report["counts"]=={"positions":0,"fills":0,"closed_positions":0,"open_survivors":0,"admin_voids":1}
    item=report["administrative_voids"][0]
    assert item["authority"]==FI_ADMIN_VOID_AUTHORITY and item["source_proof"]==FI_ADMIN_VOID_SOURCE_PROOF
    assert item["family"]=="OBLIGACIONES" and item["sell_simulated_fills"]==0 and item["realized_pnl"] is None
    assert item["a207_batch_commitment"] is None and item["a207_full_batch_complete"]=="NOT_APPLICABLE"
    raw=(destination/"voids.jsonl").read_text()
    assert PAPER_ID not in raw and plan["plan_sha256"] not in raw and authority["approval_comment_id"] not in raw
    assert report["currencies"]=={}
    before=emit(store,private_dir/"before","2026-10-28T21:00:00+00:00")
    historical=verify_package(private_dir/"before",expected_manifest_sha256=before["manifest_sha256"])
    assert historical["counts"]=={"positions":1,"fills":1,"closed_positions":0,"open_survivors":1}


def test_fi_void_tampered_event_or_disguised_authority_rejected(private_dir):
    store,_,_=pristine_on(private_dir/"db")
    with store.connect() as db:
        db.execute("UPDATE paper_events SET detail='{}' WHERE paper_id=? AND event_type='PAPER_ADMIN_CANCELLED_NO_MARKET'",(PAPER_ID,))
    with pytest.raises(EvidenceError,match="ADMIN_VOID_FI_RECEIPT_UNVERIFIED"):
        emit(store,private_dir/"tampered",CUT)
    assert not (private_dir/"tampered").exists()


def test_fi_void_independent_recompute_rejects_fake_generic_proof(private_dir):
    store,_,_=pristine_on(private_dir/"db")
    destination=private_dir/"evidence"
    emit(store,destination,CUT)
    p=destination/"voids.jsonl"
    row=json.loads(p.read_text());row["source_proof"]="BOUNDED_READ_ONLY_SOURCE_RECEIPT_VERIFIED"
    row.pop("row_sha256");row["row_sha256"]=hashlib.sha256(canonical(row).encode()).hexdigest()
    raw=(canonical(row)+"\n").encode();p.write_bytes(raw)
    m=destination/"manifest.json";manifest=json.loads(m.read_text())
    manifest["files"]["voids.jsonl"]["sha256"]=hashlib.sha256(raw).hexdigest()
    manifest["files"]["voids.jsonl"]["bytes"]=len(raw)
    payload=(canonical(manifest)+"\n").encode();m.write_bytes(payload)
    with pytest.raises(EvidenceError,match="ADMIN_VOID_ECONOMIC_TREATMENT_MISMATCH"):
        verify_package(destination,expected_manifest_sha256=hashlib.sha256(payload).hexdigest())

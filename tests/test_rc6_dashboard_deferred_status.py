from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
import pytest

from rc6_shadow_runtime.persistence import EvidenceFiles
from rc6_trader_dashboard.deferred import FILE, SCHEMA, read_deferred_status, render_deferred_status

NOW=datetime(2026,12,21,15,tzinfo=timezone.utc)
SHA,TREE,IDENTITY="a"*40,"b"*40,"c"*64


@pytest.fixture
def receipt(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    root=tmp_path/"dynamic-shadow"
    row={"schema":SCHEMA,"source_sha":SHA,"source_tree":TREE,"source_identity":IDENTITY,
         "mode":"SHADOW","entry_authority":False,"decision_effect":"NONE","real_orders_sent":0,"provider_requests":0,
         "scope":"PLANNED_CAPTURED_PREFIX_NOT_COMPLETE_UNIVERSE","status":"DEFERRED_BACKLOG","session":"2026-12-21",
         "phase":"OPEN","as_of":NOW.isoformat(),"selector_as_of":(NOW-timedelta(seconds=1)).isoformat(),
         "captured":3,"processed":2,"backlog":1,"planned_base":2,"last_planned_sequence":5,
         "oldest_unprocessed_at":(NOW-timedelta(seconds=3)).isoformat(),"retained_epochs":1,"retained_epoch_limit":21}
    return root,row


def publish(root,row):
    with EvidenceFiles(root) as files:
        files.write(FILE,row,payload_limit=8192)


def test_exact_current_and_historical_no_read_of_operational_selection(receipt):
    root,row=receipt
    publish(root,row)
    data=read_deferred_status(root,as_of=NOW,expected_source_identity=IDENTITY)
    assert data["state"]=="CURRENT_RECEIPT" and data["backlog"]==1 and data["processed"]==2
    assert "source_identity" not in data and "source_sha" not in data
    old=read_deferred_status(root,as_of=NOW+timedelta(seconds=121),expected_source_identity=IDENTITY)
    assert old["state"]=="HISTORICAL_RECEIPT"
    closed=read_deferred_status(root,as_of=NOW+timedelta(hours=9),expected_source_identity=IDENTITY)
    assert closed["state"]=="HISTORICAL_RECEIPT"
    p=SimpleNamespace(shadow_root=root,market_provider="IOL_REST",now=NOW,paper_selection_source_identity=IDENTITY)
    html=render_deferred_status(p)
    assert "no universo completo, señal de entrada ni fill" in html and "Cortes capturados pendientes" in html


@pytest.mark.parametrize("key,value",[("backlog",2),("processed",4),("captured",True),
    ("source_sha","d"*40),("source_identity","d"*64),("entry_authority",True),("provider_requests",1),
    ("as_of",(NOW+timedelta(seconds=1)).isoformat()),("effective_as_of",(NOW+timedelta(seconds=1)).isoformat())])
def test_invalid_receipt_no_counts(receipt,key,value):
    root,row=receipt
    row[key]=value
    publish(root,row)
    data=read_deferred_status(root,as_of=NOW,expected_source_identity=IDENTITY)
    assert data["state"]=="NO_VERIFICADO" and "captured" not in data


def test_missing_identity_and_missing_receipt_not_zero(receipt):
    root,row=receipt
    assert read_deferred_status(root,as_of=NOW,expected_source_identity=IDENTITY)["state"]=="NO_VERIFICADO"
    row.pop("source_identity")
    publish(root,row)
    data=read_deferred_status(root,as_of=NOW,expected_source_identity=IDENTITY)
    assert data["state"]=="NO_VERIFICADO" and "captured" not in data
    assert data["producer_status"]=="DEFERRED_BACKLOG"

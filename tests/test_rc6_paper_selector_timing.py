from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selector_timing import FILE, TIMING_SCHEMA, read_paper_selector_timing
from rc6_paper_selection_reader import SCHEMA, REPORT_SCHEMA, PUBLISHER, STATE

NOW=datetime(2026,12,21,15,tzinfo=timezone.utc)
SOURCE="c"*64
SHA="a"*40
TREE="b"*40


def write(path,payload):
    raw=json.dumps({"payload":payload,"digest":digest(payload)}).encode()
    path.write_bytes(gzip.compress(raw) if path.suffix==".gz" else raw)


@pytest.fixture
def evidence(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    root=tmp_path/"paper-operational-selection"
    root.mkdir()
    cut=NOW-timedelta(seconds=5)
    start=NOW-timedelta(seconds=20)
    report={"schema":REPORT_SCHEMA,"mode":"PRODUCTION_PAPER","source_identity":SOURCE,
            "status":"PAPER_SELECTION_OBSERVED","selection_authority":"OBSERVATION_PRIORITY_ONLY",
            "entry_authority":False,"source_database_effect":"READ_ONLY","factual_execution":"NOT_CALLED",
            "real_routes":"NOT_CALLED","real_orders_sent":0,"provider_requests":0,"production_limits_modified":False,
            "as_of":cut.isoformat(),"phase":"OPEN","session":"2026-12-21"}
    selection={"state":STATE,"report":report,"pointer":{"generation_id":digest(report)}}
    receipt={"schema":TIMING_SCHEMA,"source_sha":SHA,"source_tree":TREE,
             "selector_digest":digest(report),"source_as_of":report["as_of"],"phase":"OPEN",
             "observed_at":(NOW-timedelta(seconds=1)).isoformat(),"worker_pid":42,
             "worker_started_at":start.isoformat(),"selector_wall_seconds":3.5,
             "selector_cpu_seconds":1.2,"poll_seconds":30}
    write(root/FILE,receipt)
    write(root/"operational-selection.json.gz",{"schema":SCHEMA,"publisher":PUBLISHER,"source_sha":SHA,
          "source_tree":TREE,"report":report,"sha256":digest(report),"retained_receipt":{"status":"RETENTION_UNAVAILABLE"}})
    worker={"pid_alive":True,"pid":42,"started_at":(start+timedelta(milliseconds=200)).isoformat()}
    return root, selection, receipt, worker


def read(evidence, **kwargs):
    root,sel,_,worker=evidence
    return read_paper_selector_timing(root, as_of=kwargs.pop("as_of",NOW),
        selection=kwargs.pop("selection",sel), expected_source_identity=kwargs.pop("expected_source_identity",SOURCE),
        worker=kwargs.pop("worker",worker), **kwargs)


def test_exact_current_and_ui_only_diagnostic(evidence):
    out=read(evidence)
    assert out["state"]=="OBSERVED_CURRENT_WORKER" and out["current_process_bound"] is True
    assert out["selector_wall_seconds"]==3.5 and out["selector_cpu_seconds"]==1.2
    assert "worker_pid" not in out and "selector_digest" not in out
    ui=read(evidence,worker=None)
    assert ui["state"]=="OBSERVED_RECEIPT" and ui["current_process_bound"] is False
    assert ui["current_open_cut"] is True


@pytest.mark.parametrize("key,value",
  [("worker_pid",43),("selector_digest","d"*64),("source_sha","f"*40),("phase","CLOSED"),
   ("selector_wall_seconds",True),("selector_wall_seconds",-1),("poll_seconds",31),
   ("observed_at",(NOW+timedelta(seconds=1)).isoformat()),("worker_started_at",(NOW-timedelta(minutes=4)).isoformat())])
def test_invalid_timing_no_numeric_metrics(evidence,key,value):
    root,_,receipt,_=evidence
    receipt[key]=value
    write(root/FILE,receipt)
    out=read(evidence)
    assert out["state"]=="NO_VERIFICADO" and "selector_wall_seconds" not in out


def test_historical_only_and_missing_current_cut(evidence):
    out=read(evidence,as_of=NOW+timedelta(hours=9),selection={})
    assert out["state"]=="HISTORICAL_RECEIPT"
    assert out["current_open_cut"] is False and out["current_process_bound"] is False
    assert read(evidence,selection={})["state"]=="NO_VERIFICADO"
    assert read(evidence,expected_source_identity="e"*64)["state"]=="NO_VERIFICADO"


def test_symlink_and_oversized_fail_closed(evidence):
    root,*_=evidence
    path=root/FILE
    raw=path.read_bytes()
    path.unlink()
    other=root/"other.json"
    other.write_bytes(raw)
    path.symlink_to(other)
    assert read(evidence)["state"]=="NO_VERIFICADO"
    path.unlink()
    path.write_bytes(b" "*16385)
    assert read(evidence)["state"]=="NO_VERIFICADO"

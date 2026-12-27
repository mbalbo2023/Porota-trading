from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selector_timing import (FILE, TIMING_SCHEMA, PROFILE_TIMING_SCHEMA,
    PROFILE_STAGES, read_paper_selector_timing)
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
    assert ui["phase_profile_state"] == "NO_VERIFICADO"


def _profile():
    return {"stages": {name: {"wall_seconds": .4, "cpu_seconds": .15}
                       for name in PROFILE_STAGES},
            "sql": {"elapsed_ms": 120, "transform_ms": 100, "stage_count": 6},
            "trace_state": "RETURNED"}


def test_profile_v2_exact_current_and_historical(evidence):
    root,_,receipt,_=evidence
    profile=_profile()
    receipt.update(schema=PROFILE_TIMING_SCHEMA, phase_profile=profile)
    write(root/FILE,receipt)
    current=read(evidence)
    assert current["state"]=="OBSERVED_CURRENT_WORKER"
    assert current["phase_profile_state"]=="OBSERVED" and current["phase_profile"]==profile
    historical=read(evidence,as_of=NOW+timedelta(hours=9),selection={})
    assert historical["state"]=="HISTORICAL_RECEIPT" and historical["phase_profile"]==profile


@pytest.mark.parametrize("corruption", ["unknown_stage", "boolean_cpu", "over_total",
    "unknown_sql", "sql_over_phase", "invalid_trace", "schema", "missing_stage", "unknown_key"])
def test_invalid_profile_is_not_a_measurement(evidence,corruption):
    root,_,receipt,_=evidence
    profile=_profile()
    receipt.update(schema=PROFILE_TIMING_SCHEMA,phase_profile=profile)
    if corruption=="unknown_stage":profile["stages"]["raw"]={"wall_seconds":0,"cpu_seconds":0}
    elif corruption=="boolean_cpu":profile["stages"]["preopen"]["cpu_seconds"]=True
    elif corruption=="over_total":profile["stages"]["preopen"]["wall_seconds"]=4
    elif corruption=="unknown_sql":profile["sql"]["plan"]="unexpected"
    elif corruption=="sql_over_phase":profile["sql"]["elapsed_ms"]=400
    elif corruption=="invalid_trace":profile["trace_state"]="untrusted"
    elif corruption=="schema":receipt["schema"]=TIMING_SCHEMA
    elif corruption=="missing_stage":del profile["stages"]["preopen"]
    elif corruption=="unknown_key":profile["identity"]="unexpected"
    write(root/FILE,receipt)
    result=read(evidence)
    assert result["state"]=="NO_VERIFICADO" and "phase_profile" not in result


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

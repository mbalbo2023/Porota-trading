from datetime import timedelta
from pathlib import Path
from copy import deepcopy
import sqlite3

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import FILE, SCHEMA, REPORT_SCHEMA, READY, CAPACITY_READY, PUBLISHER, root, operational_report, envelope, failure
from rc6_paper_selector_core import PaperSelectionCore
from rc6_paper_evidence_files import EvidenceFiles
LIVE_SELECTION_FILE = "live-selection.json.gz"
import rc6_paper_preopen_revision as preopen_revision
from rc6_observation_clock import session_context
from tests.rc6_paper_selector_fixtures import make_store, OPEN, PRE

SHA = 'a'*40
TREE = 'b'*40
IDENT = ['S1','ACCIONES','BYMA','ARS','A-24HS']

def core():
    engine = {"phase":"OPEN","selected":[IDENT],"opened_priority":[],
              "preopen_digest":"d"*64, "capacity":{"status":CAPACITY_READY,
              "mode":"PRODUCTION_PAPER","safe_limit":1,"evidence_digest":"c"*64},
              "telemetry":[{"identity":IDENT,"entry_authority":False,"exit_priority":False}]}
    return {"mode":"OBSERVE_ONLY","status":"OBSERVATION_PLAN_READY","phase":"OPEN",
            "as_of":OPEN.isoformat(),"source_database_effect":"READ_ONLY","factual_execution":"NOT_CALLED",
            "real_routes":"NOT_CALLED","real_orders_sent":0,"provider_requests":0,
            "source_identity":"e"*64,"runtime_configuration":"f"*64,"production_limits_modified":False,
            "engines":{"SCALPING":engine,"EQUITY_SPOT":deepcopy(engine)}}

def test_paper_adapter_preserves_native_capacity_not_math():
    original=core(); baseline=deepcopy(original)
    report=operational_report(original)
    assert original==baseline
    assert report["schema"]==REPORT_SCHEMA and report["status"]==READY
    for name,item in report["engines"].items():
        expected=baseline["engines"][name]
        assert item["capacity"]["status"]==CAPACITY_READY
        assert item["capacity"]["mode"]=="PRODUCTION_PAPER"
        assert item["capacity"]["evidence_digest"]==expected["capacity"]["evidence_digest"]
        assert item["telemetry"]==expected["telemetry"]
        assert item["selected"]==expected["selected"]
    receipt={"status":"RETENTION_UNAVAILABLE"}
    obj=envelope(report,receipt,source_sha=SHA,source_tree=TREE)
    assert obj["publisher"]==PUBLISHER and obj["schema"]==SCHEMA
    assert obj["sha256"]==digest(report)
    bad=failure(OPEN,source_sha=SHA,source_tree=TREE)
    assert bad["failure_digest"]==digest({k:v for k,v in bad.items() if k!="failure_digest"})
    assert "report" not in bad

@pytest.mark.parametrize('field,value',[("real_orders_sent",True),("provider_requests",1),("factual_execution","CALLED"),("entry_authority",True),("source_database_effect","WRITE")])
def test_producer_cannot_publish_unsafe_math(field,value):
    report=core(); report[field]=value
    with pytest.raises(ValueError): operational_report(report)

def test_unsafe_row_not_published():
    report=core(); report["engines"]["SCALPING"]["telemetry"][0]["entry_authority"]=True
    with pytest.raises(ValueError): operational_report(report)

@pytest.mark.parametrize("status,mode", [("SHADOW_RECOMMENDATION", "SHADOW"),
    ("SHADOW_RECOMMENDATION", "PRODUCTION_PAPER"), (CAPACITY_READY, "SHADOW")])
def test_retired_capacity_cannot_be_promoted_by_native_adapter(status, mode):
    from rc6_dynamic_universe.orchestrator import observed_capacity_ready
    report = core()
    capacity = report["engines"]["SCALPING"]["capacity"]
    capacity.update(status=status, mode=mode)
    assert not observed_capacity_ready(capacity, "IOL_REST")
    with pytest.raises(ValueError, match="PAPER_SELECTION_CAPACITY_NATIVE_REQUIRED"):
        operational_report(report)


def test_actual_paper_worker_owns_preopen_and_receipt_not_shadow(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA); monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    store,_=make_store(tmp_path,count=2)
    paper=root(store.path); shadow=paper.parent/"dynamic-shadow"
    producer=PaperSelectionCore(store.path,evidence_root=paper,source_roots=[])
    import builtins
    original_import = builtins.__import__
    def prohibit_historical_capacity(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "rc6_dynamic_universe.capacity" or (name == "capacity" and level == 1
                and (globals or {}).get("__package__") == "rc6_dynamic_universe"):
            pytest.fail("native IOL selector imported historical provider capacity")
        return original_import(name, globals, locals, fromlist, level)
    monkeypatch.setattr(builtins, "__import__", prohibit_historical_capacity)
    assert not shadow.exists()
    pre=producer.tick(PRE)
    assert pre["mode"]=="PRODUCTION_PAPER" and pre["status"]==READY
    assert not shadow.exists()
    cut=EvidenceFiles(paper,payload_limit=4*1024**2).read(FILE)
    assert cut["source_sha"]==SHA and cut["sha256"]==digest(pre)
    assert not (paper/LIVE_SELECTION_FILE).exists()
    current=producer.tick(OPEN+timedelta(seconds=1))
    assert current["phase"]=="OPEN" and current["status"]==READY
    from rc6_paper_selector_timing import PROFILE_STAGES, validated_phase_profile
    profile=producer.last_live_selector_profile
    assert profile["selector_digest"]==digest(current)
    assert "phase_profile" not in current
    assert set(profile["profile"]["stages"])==PROFILE_STAGES
    assert profile["profile"]["sql"]["stage_count"]>0
    assert validated_phase_profile(profile["profile"],3600,3600)==profile["profile"]
    from rc6_paper_selection_reader import read_paper_operational_selection
    from rc6_paper_selection_contract import ledger_source_identity
    actual=read_paper_operational_selection(paper,as_of=OPEN+timedelta(seconds=2),
                            expected_source_identity=ledger_source_identity(store.path))
    assert actual["state"]=="PAPER_OPERATIONAL_SELECTION" and actual["report"]==current
    assert not shadow.exists()
    source=current["source_identity"]
    name, frozen=preopen_revision.read_existing(EvidenceFiles(paper),source_id=source,context=session_context(OPEN),at=OPEN, iol=True)
    assert frozen is not None and name
    with pytest.raises(ValueError,match="PAPER_SELECTOR_DIRECTORY_OR_PROVIDER_INVALID"):
        PaperSelectionCore(store.path,evidence_root=shadow,source_roots=[])


def test_paper_owner_requires_canonical_safe_dataset(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    producer=PaperSelectionCore(store.path,evidence_root=root(store.path),source_roots=[])
    with store.connect() as db: db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError,match="PAPER_SELECTION_LEDGER_SAFETY_INVALID"):
        producer.tick(PRE)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=0")
        db.execute("UPDATE paper_workspace SET dataset_id='bad'")
    with pytest.raises(ValueError,match="PAPER_V17_UNVERIFIED_DATABASE"):
        producer.tick(PRE)
    assert not (root(store.path)/FILE).exists()

def test_paper_scheduling_closed_provisional_once_preopen_open_native_cadence(tmp_path,monkeypatch,caplog):
    from rc6_paper_operational_selector import run_worker
    import rc6_paper_operational_selector as producer
    from types import SimpleNamespace
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setattr(producer.os,"nice",lambda _:None)
    def diagnostic_failure(*args,**kwargs):raise RuntimeError("fixture timing failure")
    monkeypatch.setattr(producer,"publish_timing",diagnostic_failure)
    closed=OPEN-timedelta(hours=6)
    times=[closed,closed+timedelta(seconds=30),PRE,OPEN+timedelta(seconds=1)]
    ticks=[];waits=[]
    class Stop:
        index=0
        def is_set(self): return self.index>=len(times)
        def wait(self,period): waits.append(period); self.index+=1
    stop=Stop()
    class Worker:
        def __init__(self,*args,**kwargs): assert "paper_selection_owner" not in kwargs
        def tick(self,at,*,planned_attempt=None):
            ticks.append(at)
            return {"as_of":at.isoformat(),"phase":session_context(at)["phase"],
                    "status":READY,"preopen_immutable":True}
    monkeypatch.setattr(producer,"PaperSelectionCore",Worker)
    store,_=make_store(tmp_path,count=1)
    run_worker(store.path,stop,clock_fn=lambda:times[stop.index])
    assert ticks==[times[0],times[2],times[3]]
    assert len(waits)==4 and all(0 <= t <= 30 for t in waits)
    assert "PAPER_SELECTOR_TIMING_UNAVAILABLE" in caplog.text
    assert "PAPER_OPERATIONAL_SELECTOR_FAIL_CLOSED" not in caplog.text


def test_host_open_gate_requires_current_paper_child_and_no_authority():
    from scripts.porota_rootless_host import classify_paper_selector
    child_at=OPEN+timedelta(seconds=1)
    cut=OPEN+timedelta(seconds=2)
    now=OPEN+timedelta(seconds=3)
    controller={"children":{"paper_operational_selector":{"state":"RUNNING","alive":True,
                                              "started_at":child_at.isoformat()}}}
    receipt={"source_sha":SHA,"source_tree":TREE,"phase":"OPEN","state":"PAPER_OPERATIONAL_SELECTION",
             "observed_at":now.isoformat(),"worker_started_at":child_at.isoformat(),
             "current_worker_bound":True,"source_observation_required":True,"after_worker_start":True,
             "dataset_identity_verified":True,"real_orders_sent":0,"entry_authority":False,
             "selection_authority":"OBSERVATION_PRIORITY_ONLY","at":cut.isoformat(),"age_s":1.0}
    kwargs=dict(controller=controller,session_state="MARKET_OPEN",source_sha=SHA,source_tree=TREE,now=now,started=OPEN)
    assert classify_paper_selector(receipt,**kwargs)["status"]=="READY"
    for changes in ({"entry_authority":True},{"real_orders_sent":True},{"source_sha":"f"*40},
                    {"state":"LIVE_SELECTION"},{"source_observation_required":False},
                    {"age_s":float("nan")},{"at":OPEN.isoformat(),"age_s":3.0},
                    {"dataset_identity_verified":False}):
        assert classify_paper_selector({**receipt,**changes},**kwargs)["status"]=="PENDING"
    controller["children"]={"dynamic_shadow":controller["children"]["paper_operational_selector"]}
    assert classify_paper_selector(receipt,**kwargs)["status"]=="PENDING"

@pytest.mark.parametrize('session,phase',[("MARKET_CLOSED","CLOSED"),("PREOPEN","PREOPEN")])
def test_host_offhours_gate_no_false_current_selection(session,phase):
    from scripts.porota_rootless_host import classify_paper_selector
    child_at=OPEN-timedelta(minutes=5)
    now=OPEN-timedelta(minutes=4)
    receipt={"source_sha":SHA,"source_tree":TREE,"phase":phase,"state":"PAPER_SELECTION_NOT_DUE",
             "observed_at":now.isoformat(),"worker_started_at":child_at.isoformat(),
             "current_worker_bound":True,"source_observation_required":False,"at":None,"age_s":None}
    kwargs=dict(controller={"children":{"paper_operational_selector":{"state":"RUNNING","alive":True,
                "started_at":child_at.isoformat()}}},session_state=session,source_sha=SHA,
                source_tree=TREE,now=now,started=child_at)
    assert classify_paper_selector(receipt,**kwargs)["status"]=="READY"
    assert classify_paper_selector({**receipt,"at":now.isoformat(),"age_s":0},**kwargs)["status"]=="PENDING"
    assert classify_paper_selector({**receipt,"state":"PAPER_OPERATIONAL_SELECTION"},**kwargs)["status"]=="PENDING"







def test_paper_timing_independent_of_current_selector_and_clock(tmp_path,monkeypatch):
    from rc6_paper_operational_selector import publish_timing,TIMING_FILE,TIMING_SCHEMA
    from types import SimpleNamespace
    from datetime import datetime,timezone
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    actual=datetime.now(timezone.utc)
    report=operational_report({**core(),"as_of":(actual-timedelta(seconds=1)).isoformat()})
    worker=SimpleNamespace(files=EvidenceFiles(tmp_path/"paper"))
    started=(actual-timedelta(seconds=2)).isoformat()
    publish_timing(worker,report,started=started,wall=.4,cpu=.3)
    receipt=worker.files.read(TIMING_FILE)
    assert receipt["schema"]==TIMING_SCHEMA and receipt["selector_digest"]==digest(report)
    assert receipt["source_as_of"]==report["as_of"] and receipt["worker_started_at"]==started
    assert receipt["selector_cpu_seconds"]==.3 and receipt["selector_wall_seconds"]==.4
    assert worker.files.read(FILE) is None
    publish_timing(worker,report,started=actual.isoformat(),wall=.2,cpu=.1)
    assert worker.files.read(TIMING_FILE)==receipt


def test_timing_upgrade_only_for_bound_complete_profile(tmp_path,monkeypatch):
    from rc6_paper_operational_selector import publish_timing,TIMING_FILE,TIMING_SCHEMA
    from rc6_paper_selector_timing import PROFILE_STAGES,PROFILE_TIMING_SCHEMA
    from types import SimpleNamespace
    from datetime import datetime,timezone
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    actual=datetime.now(timezone.utc)
    report=operational_report({**core(),"as_of":(actual-timedelta(seconds=1)).isoformat()})
    frozen=deepcopy(report)
    profile={"stages":{name:{"wall_seconds":.03,"cpu_seconds":.02} for name in PROFILE_STAGES},
             "sql":None,"trace_state":"FAILED"}
    worker=SimpleNamespace(files=EvidenceFiles(tmp_path/"paper"),
                           last_live_selector_profile={"selector_digest":digest(report),"profile":profile})
    started=(actual-timedelta(seconds=2)).isoformat()
    publish_timing(worker,report,started=started,wall=.4,cpu=.3)
    receipt=worker.files.read(TIMING_FILE)
    assert receipt["schema"]==PROFILE_TIMING_SCHEMA and receipt["phase_profile"]==profile
    assert report==frozen and worker.files.read(FILE) is None
    worker.last_live_selector_profile["selector_digest"]="0"*64
    publish_timing(worker,report,started=started,wall=.4,cpu=.3)
    assert worker.files.read(TIMING_FILE)["schema"]==TIMING_SCHEMA
    worker.last_live_selector_profile["selector_digest"]=digest(report)
    profile["stages"]["preopen"]["cpu_seconds"]=4000
    publish_timing(worker,report,started=started,wall=.4,cpu=.3)
    assert worker.files.read(TIMING_FILE)["schema"]==TIMING_SCHEMA


def test_live_trace_failure_remains_observability_only(tmp_path,monkeypatch):
    import rc6_paper_selection_trace as selection_trace
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    store,_=make_store(tmp_path,count=1)
    paper=root(store.path)
    producer=PaperSelectionCore(store.path,evidence_root=paper,source_roots=[])
    producer.tick(PRE)
    def fail(*args,**kwargs):raise RuntimeError("fixture trace failure")
    monkeypatch.setattr(selection_trace,"publish",fail)
    report=producer.tick(OPEN+timedelta(seconds=1))
    assert report["status"]==READY
    assert producer.last_live_selector_profile["selector_digest"]==digest(report)
    assert producer.last_live_selector_profile["profile"]["trace_state"]=="FAILED"
    assert EvidenceFiles(paper,payload_limit=4*1024**2).read(FILE)["sha256"]==digest(report)


@pytest.mark.parametrize("boundary", ["owner", "publication"])
@pytest.mark.parametrize("rows", [
    [(1, "PRODUCTION_PAPER", 0.0)],
    [(1.0, "PRODUCTION_PAPER", 0)],
    [(1, "PRODUCTION_PAPER", 0), (1, "PRODUCTION_PAPER", 7)],
    [(1, "PRODUCTION_PAPER", 0), (2, "PRODUCTION_PAPER", 7)],
    [(2, "PRODUCTION_PAPER", 0)],
    [],
    [(1, "PRODUCTION_PAPER", None)],
    [(1, "PRODUCTION_PAPER", "0")],
    [(1, "PRODUCTION_PAPER", 1)],
    [(1, "SIMULATION", 0)],
])
def test_exact_ledger_zero_required_by_selector_owner_and_publication(tmp_path, monkeypatch, rows, boundary):
    from rc6_paper_selection_contract import ledger_source_identity
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store, _ = make_store(tmp_path, count=1)
    producer = PaperSelectionCore(store.path, evidence_root=root(store.path), source_roots=[])
    with sqlite3.connect(store.path) as db:
        db.execute("DROP TABLE observer_state")
        db.execute("CREATE TABLE observer_state(id, mode, real_orders_sent)")
        db.executemany("INSERT INTO observer_state VALUES(?,?,?)", rows)
    check = (lambda: producer._metadata(PRE, PRE.isoformat())) if boundary == "owner" else (
        lambda: ledger_source_identity(store.path))
    with pytest.raises(ValueError, match="^PAPER_SELECTION_LEDGER_SAFETY_INVALID$"):
        check()


def test_exact_ledger_zero_integer_affinity_preserves_selector_identity(tmp_path, monkeypatch):
    from rc6_paper_selection_contract import ledger_source_identity
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    store, _ = make_store(tmp_path, count=1)
    producer = PaperSelectionCore(store.path, evidence_root=root(store.path), source_roots=[])
    expected = ledger_source_identity(store.path)
    assert producer._metadata(PRE, PRE.isoformat()) == (expected, [])
    with sqlite3.connect(store.path) as db:
        # Exactly convertible values are canonically stored as INTEGER; the
        # ledger can attest that storage class, not the original writer type.
        db.execute("UPDATE observer_state SET real_orders_sent=?", (0.0,))
        assert db.execute("SELECT typeof(id), typeof(real_orders_sent) FROM observer_state").fetchone() == ("integer", "integer")
    assert ledger_source_identity(store.path) == expected
    assert producer._metadata(PRE, PRE.isoformat()) == (expected, [])

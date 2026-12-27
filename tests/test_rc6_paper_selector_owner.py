from datetime import timedelta
from pathlib import Path
from copy import deepcopy
import sqlite3

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import FILE, SCHEMA, REPORT_SCHEMA, READY, CAPACITY_READY, PUBLISHER, root, operational_report, envelope, failure
from rc6_shadow_runtime.worker import ShadowRuntime
from rc6_shadow_runtime.persistence import EvidenceFiles, LIVE_SELECTION_FILE
from rc6_shadow_runtime import preopen_revision
from rc6_shadow_runtime.worker import session_context
from tests.test_rc6_shadow_runtime_wiring import make_store, OPEN, PRE

SHA = 'a'*40
TREE = 'b'*40
IDENT = ['S1','ACCIONES','BYMA','ARS','A-24HS']

def core():
    engine = {"phase":"OPEN","selected":[IDENT],"opened_priority":[],
              "preopen_digest":"d"*64, "capacity":{"status":"SHADOW_RECOMMENDATION",
              "mode":"SHADOW","safe_limit":1,"evidence_digest":"c"*64},
              "telemetry":[{"identity":IDENT,"entry_authority":False,"exit_priority":False}]}
    return {"mode":"SHADOW","status":"SHADOW_OBSERVING","phase":"OPEN",
            "as_of":OPEN.isoformat(),"source_database_effect":"READ_ONLY","factual_execution":"NOT_CALLED",
            "real_routes":"NOT_CALLED","real_orders_sent":0,"provider_requests":0,
            "source_identity":"e"*64,"runtime_configuration":"f"*64,"production_limits_modified":False,
            "engines":{"SCALPING":engine,"EQUITY_SPOT":deepcopy(engine)}}

def test_paper_adapter_renames_authority_not_math():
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

def test_actual_paper_worker_owns_preopen_and_receipt_not_shadow(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA); monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    store,_=make_store(tmp_path,count=2)
    paper=root(store.path); shadow=paper.parent/"dynamic-shadow"
    producer=ShadowRuntime(store.path,evidence_root=paper,source_roots=[],paper_selection_owner=True)
    assert not shadow.exists()
    pre=producer.tick(PRE,live_selection=True)
    assert pre["mode"]=="PRODUCTION_PAPER" and pre["status"]==READY
    assert not shadow.exists()
    cut=EvidenceFiles(paper,payload_limit=4*1024**2).read(FILE)
    assert cut["source_sha"]==SHA and cut["sha256"]==digest(pre)
    assert not (paper/LIVE_SELECTION_FILE).exists()
    current=producer.tick(OPEN+timedelta(seconds=1),live_selection=True)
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
    # The downstream instance cannot publish operational selection even
    # if called directly (window scheduling is an additional defense).
    analytics=ShadowRuntime(store.path,evidence_root=shadow,source_roots=[],downstream_paper=True)
    with pytest.raises(ValueError,match="PAPER_SELECTOR_WRONG_OWNER"):
        analytics.tick(OPEN,live_selection=True)
    with pytest.raises(ValueError,match="PAPER_SELECTOR_WRONG_OWNER"):
        producer.tick(OPEN)
    with pytest.raises(ValueError,match="PAPER_SELECTOR_DIRECTORY_OR_PROVIDER_INVALID"):
        ShadowRuntime(store.path,evidence_root=shadow,source_roots=[],paper_selection_owner=True)

def test_native_selector_output_exact_equivalence_and_no_analytics_dependencies(tmp_path,monkeypatch):
    from rc6_dynamic_universe.promotion import RuntimeCapacityController
    from rc6_shadow_runtime.selection_measurements import selection_measurements
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA); monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    store,assets=make_store(tmp_path,count=3)
    paper=root(store.path); shadow=paper.parent/"dynamic-shadow"
    # The old producer writes independently; compare exact plan on same DB.
    legacy=ShadowRuntime(store.path,evidence_root=shadow,source_roots=[])
    actual=ShadowRuntime(store.path,evidence_root=paper,source_roots=[],paper_selection_owner=True)
    monkeypatch.setattr(RuntimeCapacityController,"shadow_report",lambda self: pytest.fail("operational selector used SHADOW plan"))
    from tests.test_rc6_shadow_runtime_wiring import quote
    for at in (PRE,OPEN+timedelta(seconds=1),OPEN+timedelta(seconds=31)):
        if at>=OPEN:
            for asset in assets: store.add_quote(quote(asset,at))
        baseline=legacy.tick(at,live_selection=True)
        current=actual.tick(at,live_selection=True)
        expected=operational_report(baseline)
        for field in ("engines","source_identity","as_of","phase","session",
                      "selection_measurements","preopen_file","input_quality"):
            assert current[field]==expected[field],field
        # The PAPER native-only policy must invalidate the old shared-source
        # checkpoint, even when the supplied source_roots are empty.
        assert current["runtime_configuration"] != expected["runtime_configuration"]
        # Poison legacy selector file; the operational publisher ignores it.
        with EvidenceFiles(shadow) as files:
            files.write(LIVE_SELECTION_FILE,{"schema":"tampered","future":"not operational"})
    with pytest.raises(ValueError,match="PAPER_SELECTION_SHADOW_ANALYTICS_SOURCE_FORBIDDEN"):
        ShadowRuntime(store.path,evidence_root=paper, source_roots=[shadow],paper_selection_owner=True)

def test_paper_owner_requires_canonical_safe_dataset(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    producer=ShadowRuntime(store.path,evidence_root=root(store.path),source_roots=[],paper_selection_owner=True)
    with store.connect() as db: db.execute("UPDATE observer_state SET real_orders_sent=1")
    with pytest.raises(ValueError,match="PAPER_SELECTION_LEDGER_SAFETY_INVALID"):
        producer.tick(PRE,live_selection=True)
    with store.connect() as db:
        db.execute("UPDATE observer_state SET real_orders_sent=0")
        db.execute("UPDATE paper_workspace SET dataset_id='bad'")
    with pytest.raises(ValueError,match="PAPER_V17_UNVERIFIED_DATABASE"):
        producer.tick(PRE,live_selection=True)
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
        def __init__(self,*args,**kwargs): assert kwargs["paper_selection_owner"] is True
        def tick(self,at,*,live_selection,planned_attempt=None):
            assert live_selection is True
            ticks.append(at)
            return {"as_of":at.isoformat(),"phase":session_context(at)["phase"],
                    "status":READY,"preopen_immutable":True}
    monkeypatch.setattr(producer,"ShadowRuntime",Worker)
    store,_=make_store(tmp_path,count=1)
    run_worker(store.path,stop,clock_fn=lambda:times[stop.index])
    assert ticks==[times[0],times[2],times[3]]
    assert len(waits)==4 and all(0 <= t <= 30 for t in waits)
    assert "PAPER_SELECTOR_TIMING_UNAVAILABLE" in caplog.text
    assert "PAPER_OPERATIONAL_SELECTOR_FAIL_CLOSED" not in caplog.text

def test_downstream_learning_uses_original_cut_remaining_budget(monkeypatch):
    from rc6_shadow_runtime import live_learning
    called=[]
    monkeypatch.setattr(live_learning.time,"monotonic",lambda:500.0)
    monkeypatch.setattr(live_learning,"advance",lambda worker,selector,**kw:called.append(kw))
    from types import SimpleNamespace
    import rc6_paper_selection_contract as contract
    cut=operational_report(core())
    worker=SimpleNamespace(database="fixture")
    monkeypatch.setattr(contract,"ledger_source_identity",lambda db:cut["source_identity"])
    selection={"state":"PAPER_OPERATIONAL_SELECTION","report":cut}
    live_learning.advance_from_paper(worker,selection,clock=lambda:OPEN+timedelta(seconds=10),stop=None)
    assert called[0]["started"]==490.0 and called[0]["paper_owned"] is True
    live_learning.advance_from_paper(worker,selection,clock=lambda:OPEN+timedelta(seconds=31),stop=None)
    assert len(called)==1
    monkeypatch.setattr(contract,"ledger_source_identity",lambda db:"0"*64)
    live_learning.advance_from_paper(worker,selection,clock=lambda:OPEN+timedelta(seconds=10),stop=None)
    assert len(called)==1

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

def test_closed_shadow_input_signatures_follow_paper_preopen_not_self(tmp_path,monkeypatch):
    from rc6_shadow_runtime.worker import closed_input_signature
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    paper=root(store.path); shadow=paper.parent/"dynamic-shadow"
    monkeypatch.setenv("POROTA_CAPACITY_SHADOW_PATH",str(shadow/"latest.json.gz"))
    worker=ShadowRuntime(store.path,evidence_root=shadow,source_roots=[],downstream_paper=True)
    closed=OPEN+timedelta(hours=7,minutes=35)
    before=[closed_input_signature(worker,closed,deep_catalog=deep) for deep in (False,True)]
    assert all(before)
    with EvidenceFiles(shadow) as files:
        files.write("latest.json.gz", {"test":"new own output"})
    assert [closed_input_signature(worker,closed,deep_catalog=d) for d in (False,True)]==before
    session=session_context(closed)["session"]
    with EvidenceFiles(paper) as files:
        files.write(f"preopen-{session}.json.gz",{"test":"new upstream immutable input"},immutable=True)
    after=[closed_input_signature(worker,closed,deep_catalog=d) for d in (False,True)]
    assert all(after) and all(a!=b for a,b in zip(after,before))
    with EvidenceFiles(paper) as files:
        files.write("operational-selector-timing.json",{"test":"unrelated diagnostic"})
    assert [closed_input_signature(worker,closed,deep_catalog=d) for d in (False,True)]==after


def test_learning_progress_reconciles_actual_tail_not_only_truncation(tmp_path,monkeypatch):
    from rc6_shadow_runtime.worker import closed_learning_progress
    from rc6_shadow_runtime.lab import TABLES as LT
    from rc6_shadow_runtime.funnel import TABLES as FT
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    worker=ShadowRuntime(store.path,evidence_root=root(store.path).parent/"dynamic-shadow",source_roots=[],downstream_paper=True)
    roles={"lab":LT,"entry_signals":("decision_evidence_snapshots","market_snapshots"),"funnel":FT}
    with store.connect() as db:
        checkpoint={k:{"cursors":{t:db.execute(f'SELECT COALESCE(MAX(rowid),0) FROM "{t}"').fetchone()[0]
                                     for t in tables}} for k,tables in roles.items()}
    checkpoint["lab"].update(active={},pending_positions={},pending_evidence={})
    checkpoint["entry_signals"]["active"]={}
    report={key:{"source_read_truncated":False} for key in ("economic_exit_lab","entry_signal_lab","operational_funnel")}
    assert closed_learning_progress(worker,checkpoint,report)["state"]=="DRAINED"
    with store.connect() as db:
        db.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?,?,?)",("new",OPEN.isoformat(),"test","a"*64,"{}"))
    backlog=closed_learning_progress(worker,checkpoint,report)
    assert backlog["state"]=="BACKLOG"
    assert all(x["pending_tail_tables"]==1 for x in backlog["consumers"].values())
    for role in checkpoint:
        checkpoint[role]["cursors"]["decision_evidence_snapshots"]=1
    assert closed_learning_progress(worker,checkpoint,report)["state"]=="DRAINED"
    report["entry_signal_lab"]["source_read_truncated"]=True
    assert closed_learning_progress(worker,checkpoint,report)["state"]=="BACKLOG"
    report["entry_signal_lab"]["source_read_truncated"]=False
    checkpoint["entry_signals"]["active"]["open"]={}
    assert closed_learning_progress(worker,checkpoint,report)["state"]=="BACKLOG"


def test_closed_downstream_stable_signature_cannot_idle_until_drained(tmp_path,monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace
    from cg_paper_workspace import artifact_root
    from rc6_shadow_runtime import worker as runtime, spot_exit_replay
    from rc6_shadow_runtime.daily_work import DailyWork, FILE as DAILY, PARKED

    database=tmp_path/"paper.db"
    database.touch()
    root=artifact_root(database)/"dynamic-shadow"
    daily=DailyWork(root)
    closed=datetime.fromisoformat("2026-12-23T18:23:00-03:00")
    elapsed=[0.0]
    def clock():
        return (closed+timedelta(seconds=elapsed[0])).isoformat()
    # Advance both logical calendars when the loop waits; the 120s
    # same-proof retry is not accelerated by CPU speed or real CI date.
    monkeypatch.setattr(runtime,"time",SimpleNamespace(
        monotonic=lambda:elapsed[0], process_time=runtime.time.process_time))
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)

    class FakeWorker:
        defer_audit=True
        source_inputs=[]
        market_provider="IOL_REST"
        def __init__(self):
            self.root=root
            self.files=EvidenceFiles(root)
            self.ticks=0
        def tick(self,as_of):
            self.ticks+=1
            # Logical daily admission may have multiple cursor cuts, but
            # DRAINED alone cannot certify the COLD publication.
            self.last_closed_learning_progress={
                "state":"BACKLOG" if self.ticks<14 else "DRAINED",
                "cursor_progress_sha256":f"{self.ticks:064x}"}
            self.last_closed_audit_reference={"state":"PENDING","snapshot_id":str(self.ticks),
                "manifest_sha256":"a"*64,"source_as_of":as_of,"configuration_fingerprint":"b"*64,"epoch":"test"}
            with self.files as files:
                pointer={"generation_id":f"{self.ticks:064x}","manifest_sha256":"a"*64,
                         "sequence":self.ticks}
                files.write("status.json",{"phase":"CLOSED","status":"SHADOW_OBSERVING","as_of":as_of,
                    "closed_learning_progress":self.last_closed_learning_progress,
                    "real_orders_sent":0,"provider_requests":0,"real_routes":"NOT_CALLED"})
                files.write("CURRENT.json",pointer)
                files.write("publication.json",{"schema":"rc6.publication-cost.v1",
                    **pointer,"source_as_of":as_of})
            return {"status":"SHADOW_OBSERVING","phase":"CLOSED"}
    instance=FakeWorker()
    incomplete_observed=[]
    class Stop:
        waits=0
        def is_set(self):return self.waits>=25
        def wait(self,seconds):
            self.waits+=1
            elapsed[0]+=seconds
            if instance.ticks==14:
                row=daily.files.read(DAILY)
                incomplete_observed.append(row["state"])
                assert row["state"]!="COMPLETE"
                assert daily.files.read(PARKED) is None
    monkeypatch.setattr(runtime,"ShadowRuntime",lambda *a,**kw:instance)
    monkeypatch.setattr(runtime,"closed_input_signature",lambda *a,**kw:"same")
    monkeypatch.setattr(runtime,"_closed_batch_frontier",lambda *a,**kw:"same")
    monkeypatch.setattr(spot_exit_replay,"run_closed",lambda *a,**kw:{
        "state":"DRAINED","cursor":0,"highest":0,"debt_capacity":{"state":"DRAINED","cursor":0}})
    drain_calls={}
    def drain(*args):
        reference=getattr(instance,"last_closed_audit_reference",None)
        if reference is not None:
            tick=instance.ticks
            drain_calls[tick]=drain_calls.get(tick,0)+1
            # Explicit pending synthetic receipt spanning cuts 13/14.
            # At cut 14 the learning cursor is DRAINED but COLD remains
            # PENDING; before cut 15 the earlier debt is finally COMPLETE.
            pending=tick==13 or (tick==14 and drain_calls[tick]==1)
            return {**reference,"state":"PENDING" if pending else "COMPLETE"}
    monkeypatch.setattr(runtime.cold_audit,"drain",drain)
    monkeypatch.setattr(runtime.cold_audit,"prune_completed",lambda *a:None)
    monkeypatch.setattr(runtime.cold_audit,"park_expired",lambda *a:None)
    monkeypatch.setattr(runtime,"release_idle_heap",lambda:{})
    monkeypatch.setattr(runtime.os,"nice",lambda _:None)
    runtime.run_worker(database,Stop(),clock_fn=clock,downstream_paper=True)
    assert instance.ticks==15 and incomplete_observed
    with instance.files as files:
        # One daily admission; completion binds the final generation and
        # cursor. After the 15th cut the worker parks without another cut.
        row=files.read(DAILY)
        assert row["session"]=="2026-12-23" and row["state"]=="COMPLETE"
        assert row["completion_proof"]["generation_id"]==f"{15:064x}"
        assert row["completion_proof"]["cursor_progress_sha256"]==f"{15:064x}"
        assert files.read(PARKED)["reason"]=="DAILY_BATCH_COMPLETE"
        assert files.read("idle.json") is None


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
    from rc6_shadow_runtime import selection_trace
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    store,_=make_store(tmp_path,count=1)
    paper=root(store.path)
    producer=ShadowRuntime(store.path,evidence_root=paper,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    def fail(*args,**kwargs):raise RuntimeError("fixture trace failure")
    monkeypatch.setattr(selection_trace,"publish",fail)
    report=producer.tick(OPEN+timedelta(seconds=1),live_selection=True)
    assert report["status"]==READY
    assert producer.last_live_selector_profile["selector_digest"]==digest(report)
    assert producer.last_live_selector_profile["profile"]["trace_state"]=="FAILED"
    assert EvidenceFiles(paper,payload_limit=4*1024**2).read(FILE)["sha256"]==digest(report)

"""Current selector contract cannot safely enable prospective deferred replay."""
from datetime import timedelta,date
from types import SimpleNamespace
from threading import Event
from unittest.mock import patch
import sqlite3

import pytest
from rc6_shadow_runtime import live_learning as ll,entry_signals as entry,lab,deferred_learning as deferred
from rc6_shadow_runtime.persistence import EvidenceFiles
from rc6_paper_selection_contract import envelope,operational_report,FILE
from rc6_paper_selection_reader import read_paper_operational_selection
from tests.test_rc6_paper_selector_owner import core,OPEN,SHA,TREE
from tests.test_rc6_shadow_lab_runtime import source,add_quote,quote,clock,CONFIG
from tests.test_rc6_deferred_learning import journal,capture

def test_latest_committed_selection_histories_indistinguishable(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    first=core();first["session"]="2026-10-05";first=operational_report(first)
    last=core();last["session"]="2026-10-05";last["as_of"]=(OPEN+timedelta(seconds=30)).isoformat();last=operational_report(last)
    retained={"status":"RETENTION_UNAVAILABLE"}
    p1=tmp_path/"history-one"/"paper-operational-selection"
    p2=tmp_path/"history-two"/"paper-operational-selection"
    with EvidenceFiles(p1) as files:
        files.write(FILE,envelope(first,retained,source_sha=SHA,source_tree=TREE))
        files.write(FILE,envelope(last,retained,source_sha=SHA,source_tree=TREE))
    with EvidenceFiles(p2) as files:
        files.write(FILE,envelope(last,retained,source_sha=SHA,source_tree=TREE))
    # Distinct committed histories produce identical valid current selection.
    # The retained diagnostic can legally be unavailable; no sequence exists.
    assert (p1/FILE).read_bytes()==(p2/FILE).read_bytes()
    a=read_paper_operational_selection(p1,as_of=OPEN+timedelta(seconds=31))
    b=read_paper_operational_selection(p2,as_of=OPEN+timedelta(seconds=31))
    assert a==b and a["state"]=="PAPER_OPERATIONAL_SELECTION"
    assert "planned_sequence" not in a and "planned_sequence" not in a["report"]
    blocked=ll.deferred_activation_status(a,requested=True)
    assert blocked==ll.deferred_activation_status(b,requested=True)
    assert blocked["enabled"] is False and blocked["reason"]=="DEFERRED_ACTIVATION_NO_DURABLE_PLANNED_SEQUENCE"


def test_feature_request_never_disables_incumbent(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_SHADOW_DEFERRED_LEARNING","true")
    cut=operational_report(core());worker=SimpleNamespace(database="fixture")
    selection={"state":"PAPER_OPERATIONAL_SELECTION","report":cut}
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value=cut["source_identity"]), \
            patch.object(ll,"advance") as incumbent, patch.object(ll,"capture_deferred") as capture:
        ll.advance_from_paper(worker,selection,clock=lambda:OPEN+timedelta(seconds=1),stop=Event())
    assert incumbent.call_count==1 and capture.call_count==0
    assert ll.deferred_activation_status(selection)["incumbent_learning_continues"]
    assert ll.deferred_activation_status(selection,requested=False)["status"]=="DISABLED"
    assert ll.deferred_activation_status(selection,requested="garbage")["status"]=="BLOCKED"


def test_atomic_incumbent_state_and_anchors_same_cut(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA);monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    db=source(tmp_path);add_quote(db,quote(clock(1)))
    eg,lg=deferred.HandoffReadGuard(),deferred.HandoffReadGuard()
    def e_reader(database,**kw):return entry._read_rows(database,**kw,_capture=eg)
    def l_reader(database,at,previous,row_limit):return lab._read(database,at,previous,row_limit,_capture=lg)
    _,es=entry.evaluate_runtime_entry_signals(db,as_of=clock(2),_source_reader=e_reader)
    _,ls=lab.evaluate_runtime_lab(db,as_of=clock(2),runtime_config=CONFIG,_source_reader=l_reader)
    selector={"session":"2026-10-05","source_identity":"fixture","runtime_configuration":"cfg","as_of":clock(1)}
    state={**{k:selector[k] for k in ll.BINDINGS},"schema":ll.SCHEMA,"as_of":clock(2),"entry_signals":es,"lab":ls}
    with EvidenceFiles(tmp_path/"private",protected=(db,)) as files:
        files.write(ll.STATE,state,payload_limit=ll.STATE_LIMIT)
        with pytest.raises(ValueError,match="DEFERRED_HANDOFF_NOT_COMMITTED"):
            ll.verified_handoff(files,selector=selector)
        result=ll.commit_incumbent_handoff(files,state,eg,lg,selector=selector)
        assert files.read(ll.STATE)==result and ll._live_state(files)==result
        seed,anchors=ll.verified_handoff(files,selector=selector)
        assert seed=={"entry":es,"lab":ls}
        assert anchors=={"entry":eg.anchors,"lab":lg.anchors}
        unchanged=files.path(ll.STATE).read_bytes()
        eg.valid=False
        with pytest.raises(ValueError,match="DEFERRED_HANDOFF_ANCHOR_UNVERIFIED"):
            ll.commit_incumbent_handoff(files,state,eg,lg,selector=selector)
        assert files.path(ll.STATE).read_bytes()==unchanged
        with pytest.raises(ValueError,match="DEFERRED_HANDOFF_MISMATCH"):
            ll.verified_handoff(files,selector={**selector,"as_of":clock(2)})


def test_journal_exclusive_owner_and_replay_idempotent(tmp_path,monkeypatch):
    db=source(tmp_path);j=journal(tmp_path)
    with pytest.raises(ValueError,match="DEFERRED_SINGLE_WRITER_BUSY"):
        journal(tmp_path)
    capture(j,db,clock(0));capture(j,db,clock(1));capture(j,db,clock(2))
    for key,value in {"POROTA_BUILD_SHA":SHA,"POROTA_CANDIDATE_TREE_SHA":TREE,
        "EXECUTION_MODE":"SIMULATION","REAL_ORDER_CAPABILITY":"BLOCKED","ALLOW_REAL_ORDERS":"false"}.items():
        monkeypatch.setenv(key,value)
    from scripts.rc6_source_cycle_dispatch import postclose_window
    now=postclose_window(date(2026,10,5))[0]+timedelta(hours=1,seconds=1)
    with sqlite3.connect(db) as c:
        c.execute("ALTER TABLE observer_state ADD COLUMN session_state TEXT NOT NULL DEFAULT 'CLOSED'")
    worker=SimpleNamespace(database=db);stop=Event()
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value="fixture"):
        a=ll.drain_deferred_postclose(worker,journal=j,clock=lambda:now,stop=stop,max_cuts=1)
        assert a["processed_this_drain"]==1 and a["backlog"]==2
        j.close();j=journal(tmp_path)
        b=ll.drain_deferred_postclose(worker,journal=j,clock=lambda:now,stop=stop)
        assert b["processed_this_drain"]==2 and b["backlog"]==0
        c=ll.drain_deferred_postclose(worker,journal=j,clock=lambda:now,stop=stop)
        assert c["processed_this_drain"]==0 and c["backlog"]==0
    j.close()


def _scheduled_selection(seconds,seq,previous_terminal):
    selector=operational_report({**core(),"session":"2026-10-05","as_of":clock(seconds)})
    start=ll.digest({"attempt":seq})
    terminal=ll.digest({"terminal":seq})
    selector["planned_attempt"]={"epoch":"a"*64,"sequence":seq,"attempt_start_sha":start,
                                 "prev_terminal_sha":previous_terminal,"planned_as_of":clock(seconds)}
    selector_digest=ll.digest(selector)
    schedule={"schema":"rc6.paper-selector-planned-attempt.v1","state":"COMMITTED","epoch":"a"*64,
              "sequence":seq,"session":selector["session"],"source_sha":SHA,"source_tree":TREE,
              "source_identity":selector["source_identity"],"selector_as_of":selector["as_of"],
              "selector_digest":selector_digest,"attempt_start_sha":start,"terminal_sha":terminal,"planned_as_of":clock(seconds),
              "prev_terminal_sha":previous_terminal}
    return {"state":"PAPER_OPERATIONAL_SELECTION","report":selector,"schedule":schedule,
            "pointer":{"generation_id":selector_digest}}


def _env(monkeypatch):
    for key,value in {"POROTA_BUILD_SHA":SHA,"POROTA_CANDIDATE_TREE_SHA":TREE,
        "EXECUTION_MODE":"SIMULATION","REAL_ORDER_CAPABILITY":"BLOCKED","ALLOW_REAL_ORDERS":"false",
        "POROTA_SHADOW_DEFERRED_LEARNING":"true"}.items():
        monkeypatch.setenv(key,value)


def test_actual_incumbent_handoff_then_capture_only_sequence_and_gap(tmp_path,monkeypatch):
    _env(monkeypatch)
    db=source(tmp_path);runtime=tmp_path/"private"/"dynamic-shadow"
    worker=SimpleNamespace(database=db,root=runtime,files=EvidenceFiles(runtime,protected=(db,)))
    first=_scheduled_selection(1,10,"b"*64);stop=Event()
    identity=first["report"]["source_identity"]
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value=identity):
        ll.advance_from_paper(worker,first,clock=lambda:clock(1),stop=stop)
        with worker.files as files:
            committed=ll._live_state(files)
            assert committed["deferred_handoff"]["producer_sequence"]==10
            assert committed["as_of"]==clock(1)
        add_quote(db,quote(clock(30)))
        second=_scheduled_selection(31,11,first["schedule"]["terminal_sha"])
        with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("must not run live")), \
             patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("must not run live")):
            s=ll.advance_from_paper(worker,second,clock=lambda:clock(31),stop=stop)
            assert s["captured"]==1 and s["last_planned_sequence"]==11,s
            repeat=ll.advance_from_paper(worker,second,clock=lambda:clock(32),stop=stop)
            assert repeat["captured"]==1
            fourth=_scheduled_selection(91,13,"c"*64)
            failed=ll.advance_from_paper(worker,fourth,clock=lambda:clock(91),stop=stop)
            assert failed["unresolved_sequence"]==12 and failed["unresolved_reason"]=="DEFERRED_PLANNED_CUT_GAP",failed
        with worker.files as files:
            assert ll._live_state(files)==committed


def test_actual_producer_ledger_reader_consumer_and_sealed_bridge(tmp_path,monkeypatch):
    from rc6_paper_selector_schedule import Ledger, report_binding, planned_session_seal
    from rc6_paper_selection_contract import root,ledger_source_identity
    from rc6_shadow_runtime.worker import ShadowRuntime
    from tests.test_rc6_shadow_runtime_wiring import make_store,PRE
    from scripts.rc6_source_cycle_dispatch import postclose_window
    _env(monkeypatch)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path);identity=ledger_source_identity(store.path)
    producer=ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    consumer=ShadowRuntime(store.path,evidence_root=namespace.parent/"dynamic-shadow",
                           source_roots=[],downstream_paper=True)
    session=OPEN.date().isoformat()
    stop=Event()
    with Ledger(namespace,session,identity) as ledger:
        assert ledger.reconcile_latest(namespace)
        one=ledger.begin(OPEN+timedelta(seconds=1))
        report1=producer.tick(OPEN+timedelta(seconds=1),live_selection=True,planned_attempt=one)
        pending=read_paper_operational_selection(namespace,as_of=OPEN+timedelta(seconds=1),include_schedule=True)
        assert pending["schedule"]["state"]=="STARTED" and ll._verified_schedule(pending) is None
        ledger.commit(one,report1)
        first=read_paper_operational_selection(namespace,as_of=OPEN+timedelta(seconds=1),include_schedule=True)
        with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("live forbidden")), \
                patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("live forbidden")):
            first_status=ll.advance_from_paper(consumer,first,clock=lambda:OPEN+timedelta(seconds=1),stop=stop)
        assert first_status["captured"]==1 and first_status["last_planned_sequence"]==1
        with consumer.files as files:assert not ll._live_state(files)
        for offset in (31,61):
            at=OPEN+timedelta(seconds=offset)
            planned=ledger.begin(at)
            current=producer.tick(at,live_selection=True,planned_attempt=planned)
            pending=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
            assert pending["schedule"]["state"]=="STARTED"
            with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("live forbidden")), \
                    patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("live forbidden")):
                for unavailable in (pending,{**pending,"schedule":{"state":"NO_VERIFICADO","reason":"PAPER_PLANNED_UNVERIFIED"}}):
                    waiting=ll.advance_from_paper(consumer,unavailable,clock=lambda:at,stop=stop)
                    assert waiting["status"]=="DEFERRED_STATUS_UNAVAILABLE"
                    assert waiting["last_planned_sequence"]==planned["sequence"]-1
                    assert waiting["unresolved_sequence"] is None
            ledger.commit(planned,current)
            received=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
            with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("live forbidden")), \
                    patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("live forbidden")):
                result=ll.advance_from_paper(consumer,received,clock=lambda:at,stop=stop)
            assert result["last_planned_sequence"]==planned["sequence"]
        # Entire CLOSED interval, not only the seven-minute source publication window.
        close=postclose_window(date.fromisoformat(session))[0]+timedelta(minutes=45)
        ledger.seal(close,continuity_verified=ledger.reconcile_latest(namespace))
    seal=planned_session_seal(namespace,session,expected_source_identity=identity)
    assert seal["complete"] is True and seal["final_sequence"]==3
    with sqlite3.connect(store.path) as db:db.execute("UPDATE observer_state SET session_state='CLOSED'")
    done=ll.progress_deferred_close(consumer,clock=lambda:close,stop=stop)
    assert done["active"] is False and done["status"]=="DEFERRED_CLOSE_BRIDGED",done
    with consumer.files as files:
        state=ll._live_state(files)
        assert state["as_of"]==(OPEN+timedelta(seconds=61)).isoformat()
        assert state["deferred_completed"]["final_sequence"]==3
        recovered=ll.resume_at_close(files,{},{"source_identity":identity,"runtime_configuration":"postclose-different",
                                              "session":"2026-10-06","as_of":close.isoformat()})
        assert recovered==state
    assert ll.progress_deferred_close(consumer,clock=lambda:close,stop=stop)["active"] is False

def test_compose_activation_pinned_to_network_isolated_shadow_only():
    import yaml
    from pathlib import Path
    services=yaml.safe_load((Path(__file__).resolve().parents[1]/"compose.rootless.yml").read_text())["services"]
    assert services["shadow"]["environment"]["POROTA_SHADOW_DEFERRED_LEARNING"]=="true"
    assert services["shadow"]["network_mode"]=="none"
    assert all("POROTA_SHADOW_DEFERRED_LEARNING" not in cfg.get("environment",{})
               for name,cfg in services.items() if name!="shadow")


def test_bounded_analytics_receipt_identity_counters_and_private_raw_excluded(tmp_path,monkeypatch):
    _env(monkeypatch)
    worker=SimpleNamespace(root=tmp_path/"dynamic-shadow",files=EvidenceFiles(tmp_path/"dynamic-shadow"))
    cut=_scheduled_selection(1,1,"0"*64)
    outcome={"status":"DEFERRED_BACKLOG","captured":2,"processed":0,"backlog":2,"bytes":123,"expanded_bytes":456,
             "raw_payload":"should-not-leak","unresolved_reason":"raw SQL and private payload"}
    actual=ll.publish_deferred_status(worker,outcome,clock=lambda:clock(1),phase="OPEN",selection=cut)
    with worker.files as files:assert files.read(ll.DEFERRED_STATUS_FILE)==actual
    assert actual["schema"]==ll.DEFERRED_STATUS_SCHEMA and actual["session"]==cut["report"]["session"]
    assert actual["source_identity"]==cut["report"]["source_identity"]
    assert actual["unresolved_reason"] is None and "raw_payload" not in actual
    assert actual["retained_epoch_limit"]==deferred.MAX_EPOCHS and actual["archive_custody_required"] is False
    assert actual["decision_effect"]=="NONE" and actual["real_orders_sent"]==0


def test_verified_terminal_failed_marks_only_proven_next_gap(tmp_path,monkeypatch):
    from rc6_paper_selector_schedule import Ledger
    from rc6_paper_selection_contract import root,ledger_source_identity
    from rc6_shadow_runtime.worker import ShadowRuntime
    from tests.test_rc6_shadow_runtime_wiring import make_store,PRE
    _env(monkeypatch)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER","IOL_REST")
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path);identity=ledger_source_identity(store.path)
    producer=ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    consumer=ShadowRuntime(store.path,evidence_root=namespace.parent/"dynamic-shadow",
                           source_roots=[],downstream_paper=True)
    with Ledger(namespace,OPEN.date().isoformat(),identity) as ledger:
        first=ledger.begin(OPEN+timedelta(seconds=1))
        report=producer.tick(OPEN+timedelta(seconds=1),live_selection=True,planned_attempt=first)
        ledger.commit(first,report)
        cut=read_paper_operational_selection(namespace,as_of=OPEN+timedelta(seconds=1),include_schedule=True)
        result=ll.advance_from_paper(consumer,cut,clock=lambda:OPEN+timedelta(seconds=1),stop=Event())
        assert result["captured"]==1
        # Merely reading the old publication after its window cannot prove a
        # new sequence was missed.
        stale=ll.advance_from_paper(consumer,cut,clock=lambda:OPEN+timedelta(seconds=32),stop=Event())
        assert stale["unresolved_sequence"] is None
        at=OPEN+timedelta(seconds=31)
        attempt=ledger.begin(at)
        producer.tick(at,live_selection=True,planned_attempt=attempt)
        ledger.fail(attempt)
        failed=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
        assert failed["schedule"]["state"]=="FAILED"
        with patch.object(entry,"evaluate_runtime_entry_signals",side_effect=AssertionError("live forbidden")), \
             patch.object(lab,"evaluate_runtime_lab",side_effect=AssertionError("live forbidden")):
            false_proof={**failed,"schedule":{**failed["schedule"],"epoch":"c"*64}}
            waiting=ll.advance_from_paper(consumer,false_proof,clock=lambda:at,stop=Event())
            assert waiting["unresolved_sequence"] is None
            blocked=ll.advance_from_paper(consumer,failed,clock=lambda:at,stop=Event())
        assert blocked["captured"]==1 and blocked["unresolved_sequence"]==2
        assert blocked["unresolved_reason"]=="DEFERRED_PRODUCER_ATTEMPT_UNVERIFIED"


def test_production_iol_downstream_does_not_fall_back_to_open_evaluator(tmp_path, monkeypatch):
    _env(monkeypatch)
    # Even a disabled/invalid legacy feature flag cannot grant online learning
    # authority to the isolated IOL follower.
    monkeypatch.setenv("POROTA_SHADOW_DEFERRED_LEARNING", "false")
    cut=operational_report(core())
    worker=SimpleNamespace(database="fixture", downstream_paper=True, market_provider="IOL_REST")
    selection={"state":"PAPER_OPERATIONAL_SELECTION","report":cut}
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value=cut["source_identity"]), \
            patch.object(ll,"advance",side_effect=AssertionError("no in-market learning")), \
            patch.object(ll,"block_unverified_active_epoch",return_value=None):
        result=ll.advance_from_paper(worker,selection,clock=lambda:OPEN+timedelta(seconds=1),stop=Event())
    assert result["status"]=="DEFERRED_CAPTURE_UNRESOLVED"
    assert result["unresolved_reason"]=="DEFERRED_ACTIVATION_NO_DURABLE_PLANNED_SEQUENCE"
    with patch.object(ll.entry_signals,"evaluate_runtime_entry_signals",side_effect=AssertionError("no learning")):
        assert ll.advance(worker,cut,clock=lambda:OPEN,started=0,stop=Event(),paper_owned=True)["unresolved_reason"]=="DEFERRED_CLOSED_ONLY_LEARNING_REQUIRED"


def test_production_iol_missing_handoff_does_not_run_incumbent(tmp_path,monkeypatch):
    _env(monkeypatch)
    db=source(tmp_path);root=tmp_path/"private"/"dynamic-shadow"
    worker=SimpleNamespace(database=db,root=root,files=EvidenceFiles(root,protected=(db,)),
                           downstream_paper=True,market_provider="IOL_REST")
    selection=_scheduled_selection(1,10,"b"*64)
    with patch("rc6_paper_selection_contract.ledger_source_identity",return_value=selection["report"]["source_identity"]), \
            patch.object(ll,"advance",side_effect=AssertionError("no in-market learning")):
        result=ll.advance_from_paper(worker,selection,clock=lambda:clock(1),stop=Event())
    assert result["status"]=="DEFERRED_CAPTURE_UNRESOLVED"
    assert result["unresolved_reason"]=="DEFERRED_INCUMBENT_HANDOFF_REQUIRED"

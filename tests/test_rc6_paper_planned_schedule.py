from datetime import timedelta
from pathlib import Path
import sqlite3

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import root, ledger_source_identity, FILE
from rc6_paper_selection_reader import read_paper_operational_selection
from rc6_paper_selector_schedule import Ledger, planned_attempt_status, planned_session_seal, report_binding, _path
from rc6_shadow_runtime.worker import ShadowRuntime
from tests.test_rc6_shadow_runtime_wiring import make_store, OPEN, PRE

SESSION=OPEN.date().isoformat()
CLOSE=OPEN+timedelta(hours=6,minutes=30)

@pytest.fixture
def paper(tmp_path,monkeypatch):
    monkeypatch.setenv('POROTA_RC6_MARKET_PROVIDER','IOL_REST')
    monkeypatch.setenv('POROTA_BUILD_SHA','a'*40)
    monkeypatch.setenv('POROTA_CANDIDATE_TREE_SHA','b'*40)
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path); source=ledger_source_identity(store.path)
    worker=ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    worker.tick(PRE,live_selection=True)
    return store,namespace,source,worker


def actual(paper,offset):
    store,namespace,source,worker=paper
    at=OPEN+timedelta(seconds=offset)
    with Ledger(namespace,SESSION,source) as ledger:
        assert ledger.reconcile_latest(namespace)
        attempt=ledger.begin(at)
        assert planned_attempt_status(namespace,SESSION,attempt['sequence'])==attempt
        report=worker.tick(at,live_selection=True,planned_attempt=attempt)
        pending=read_paper_operational_selection(namespace,as_of=at,expected_source_identity=source,include_schedule=True)
        assert pending['state']=='PAPER_OPERATIONAL_SELECTION'
        assert pending['schedule']['state']=='STARTED'
        assert 'schedule' not in read_paper_operational_selection(namespace,as_of=at)
        ending=ledger.commit(attempt,report)
        assert ending['selector_digest']==digest(report)
    return at,report,ending


def test_exact_due_sequence_restart_overwrite_and_terminal_seal(paper):
    store,namespace,source,_=paper
    db=Path(store.path).read_bytes()
    at1,report1,one=actual(paper,1)
    at2,report2,two=actual(paper,31)
    assert two['sequence']==one['sequence']+1==2
    assert one['epoch']==two['epoch']
    assert two['prev_terminal_sha']==one['terminal_sha']
    assert planned_attempt_status(namespace,SESSION,1)==one
    result=read_paper_operational_selection(namespace,as_of=at2,include_schedule=True,expected_source_identity=source)
    assert result['schedule']==two and result['report']==report2
    assert result['report']!=report1
    assert planned_session_seal(namespace,SESSION)['state']=='NO_VERIFICADO'
    with Ledger(namespace,SESSION,source) as ledger:
        with pytest.raises(ValueError,match='CLOSE_NOT_DUE'):ledger.seal(at2,continuity_verified=True)
        ledger.seal(CLOSE,continuity_verified=ledger.reconcile_latest(namespace))
        with pytest.raises(ValueError,match='ALREADY_SEALED'):ledger.begin(at2+timedelta(seconds=30))
    seal=planned_session_seal(namespace,SESSION,expected_source_identity=source)
    assert seal['state']=='SEALED' and seal['complete'] is True and seal['final_sequence']==2
    assert seal['final_terminal_sha']==two['terminal_sha']
    assert Path(store.path).read_bytes()==db
    assert not (namespace.parent/'dynamic-shadow').exists()


def test_started_crash_is_retained_and_never_reconstructed(paper):
    _,namespace,source,_=paper
    with Ledger(namespace,SESSION,source) as ledger:
        first=ledger.begin(OPEN)
    assert first['state']=='STARTED'
    with Ledger(namespace,SESSION,source) as ledger:
        second=ledger.begin(OPEN+timedelta(seconds=30))
        assert second['sequence']==2
        previous=planned_attempt_status(namespace,SESSION,1)
        assert previous['state']=='FAILED' and previous['reason']=='PAPER_PLANNED_PREVIOUS_UNRESOLVED'
        ledger.fail(second)
        ledger.seal(CLOSE,continuity_verified=True)
    seal=planned_session_seal(namespace,SESSION)
    assert seal['state']=='SEALED' and seal['complete'] is False and seal['final_sequence']==2


def test_tamper_and_release_identity_are_fail_closed_learning_only(paper,monkeypatch):
    _,namespace,source,_=paper
    at,report,one=actual(paper,1)
    assert planned_attempt_status(namespace,SESSION,1,expected_source_identity='c'*64)['state']=='NO_VERIFICADO'
    with Ledger(namespace,SESSION,source) as ledger:
        ledger.seal(CLOSE,continuity_verified=True)
    with sqlite3.connect(_path(namespace,SESSION)) as db:
        db.execute("UPDATE attempts SET terminal_sha='broken' WHERE seq=1")
    assert planned_session_seal(namespace,SESSION)['state']=='NO_VERIFICADO'
    result=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
    assert result['state']=='PAPER_OPERATIONAL_SELECTION' and result['schedule']['state']=='NO_VERIFICADO'
    monkeypatch.setenv('POROTA_BUILD_SHA','d'*40)
    assert planned_attempt_status(namespace,SESSION,1)['state']=='NO_VERIFICADO'


def test_unlogged_current_receipt_is_not_silently_reconciled(paper):
    _,namespace,source,worker=paper
    actual(paper,1)
    worker.tick(OPEN+timedelta(seconds=31),live_selection=True,planned_attempt={'state':'NO_VERIFICADO'})
    with Ledger(namespace,SESSION,source) as ledger:
        assert not ledger.reconcile_latest(namespace)
        ledger.seal(CLOSE,continuity_verified=False)
    seal=planned_session_seal(namespace,SESSION)
    assert seal['state']=='SEALED' and seal['complete'] is False


def test_commit_wrong_report_does_not_become_terminal(paper):
    _,namespace,source,worker=paper
    at=OPEN+timedelta(seconds=1)
    with Ledger(namespace,SESSION,source) as ledger:
        attempt=ledger.begin(at)
        report=worker.tick(at,live_selection=True,planned_attempt=attempt)
        report['planned_attempt']={**report['planned_attempt'],'sequence':2}
        with pytest.raises(ValueError,match='REPORT_MISMATCH'):ledger.commit(attempt,report)
        assert planned_attempt_status(namespace,SESSION,1)['state']=='STARTED'


def test_non_owner_cannot_take_writer_lock(paper):
    _,namespace,source,_=paper
    with Ledger(namespace,SESSION,source):
        with pytest.raises(BlockingIOError):
            with Ledger(namespace,SESSION,source):pass


def test_production_loop_publishes_and_seals_before_closed_overwrite(paper,monkeypatch):
    import rc6_paper_operational_selector as producer
    store,namespace,source,_=paper
    monkeypatch.setattr(producer.os,'nice',lambda value:None)
    cuts=[OPEN+timedelta(seconds=1),OPEN+timedelta(seconds=31),CLOSE+timedelta(seconds=1)]
    class Stop:
        i=0
        def is_set(self):return self.i>=len(cuts)
        def wait(self,_):self.i+=1
    stop=Stop()
    producer.run_worker(store.path,stop,clock_fn=lambda:cuts[stop.i])
    terminal=planned_attempt_status(namespace,SESSION,2,expected_source_identity=source)
    seal=planned_session_seal(namespace,SESSION,expected_source_identity=source)
    assert terminal['state']=='COMMITTED' and seal['complete'] is True
    assert seal['final_sequence']==2 and seal['final_terminal_sha']==terminal['terminal_sha']
    assert not (namespace.parent/'dynamic-shadow').exists()


def test_schedule_unavailable_does_not_revoke_paper_observation(paper,monkeypatch):
    import rc6_paper_operational_selector as producer
    store,namespace,source,_=paper
    at=OPEN+timedelta(seconds=1)
    monkeypatch.setattr(producer.os,'nice',lambda value:None)
    monkeypatch.setattr(producer,'ledger_source_identity',lambda db:(_ for _ in ()).throw(OSError('fixture lease unavailable')))
    class Stop:
        done=False
        def is_set(self):return self.done
        def wait(self,_):self.done=True
    producer.run_worker(store.path,Stop(),clock_fn=lambda:at)
    read=read_paper_operational_selection(namespace,as_of=at,expected_source_identity=source,include_schedule=True)
    assert read['state']=='PAPER_OPERATIONAL_SELECTION'
    assert read['report']['real_orders_sent']==0 and read['report']['entry_authority'] is False
    assert read['schedule']['state']=='NO_VERIFICADO'


def test_planned_storage_bounded_inventory_and_private_files(paper):
    from rc6_paper_selector_schedule import planned_storage_status
    _,namespace,source,_=paper
    assert planned_storage_status(namespace)['state']=='NOT_CREATED'
    actual(paper,1)
    inventory=planned_storage_status(namespace)
    assert inventory['state']=='WITHIN_RESERVE' and inventory['epoch_count']==1
    assert inventory['file_count']==2 and inventory['bytes_total']==_path(namespace,SESSION).stat().st_size
    assert inventory['archive_policy']=='NO_UNVERIFIED_DISPOSAL'
    with _path(namespace,SESSION).open('rb') as _:
        _path(namespace,SESSION).chmod(0o644)
    assert planned_attempt_status(namespace,SESSION,1)['state']=='NO_VERIFICADO'
    assert planned_storage_status(namespace)['state']=='NO_VERIFICADO'


def test_foreign_schema_and_alias_rejected_without_change(paper):
    _,namespace,source,_=paper
    actual(paper,1)
    path=_path(namespace,SESSION)
    with sqlite3.connect(path) as db:db.execute('ALTER TABLE attempts ADD COLUMN extra TEXT')
    saved=path.read_bytes()
    assert planned_attempt_status(namespace,SESSION,1)['state']=='NO_VERIFICADO'
    with pytest.raises(ValueError,match='SCHEMA_INVALID'):
        with Ledger(namespace,SESSION,source):pass
    assert path.read_bytes()==saved
    alias=path.with_name('unexpected')
    alias.symlink_to(path)
    from rc6_paper_selector_schedule import planned_storage_status
    assert planned_storage_status(namespace)['state']=='NO_VERIFICADO'


def test_commit_native_selected_tuple_wire_identity_not_python_equality(paper):
    from rc6_paper_selection_contract import envelope
    from rc6_shadow_runtime.persistence import EvidenceFiles
    from rc6_paper_selection_reader import _read
    _,namespace,source,worker=paper
    at=OPEN+timedelta(seconds=1)
    with Ledger(namespace,SESSION,source) as ledger:
        attempt=ledger.begin(at)
        report=worker.tick(at,live_selection=True,planned_attempt=attempt)
        # Native planner's selected/opened identity arrays are lists of
        # tuples. Atomic JSON publication decodes those identities as lists.
        key=("AL30","BONO","BYMA","ARS","CI")
        plan=report["engines"]["EQUITY_SPOT"]
        plan["selected"]=[key]
        plan["telemetry"]=[{"identity":key,"entry_authority":False}]
        with EvidenceFiles(namespace) as files:
            files.write(FILE,envelope(report,{"status":"RETENTION_UNAVAILABLE"},
                                    source_sha="a"*40,source_tree="b"*40))
        persisted=_read(namespace)["report"]
        assert persisted!=report and digest(persisted)==digest(report)
        committed=ledger.commit(attempt,report)
        assert committed["state"]=="COMMITTED" and committed["selector_digest"]==digest(report)
        assert ledger.reconcile_latest(namespace)


def test_recover_exact_already_published_terminal_after_restart(paper):
    store,namespace,source,worker=paper
    at=OPEN+timedelta(seconds=1)
    before=Path(store.path).read_bytes()
    with Ledger(namespace,SESSION,source) as ledger:
        attempt=ledger.begin(at)
        report=worker.tick(at,live_selection=True,planned_attempt=attempt)
        # Crash after atomic publication before terminal SQLite write.
    assert planned_attempt_status(namespace,SESSION,1)["state"]=="STARTED"
    with Ledger(namespace,SESSION,source) as ledger:
        assert ledger.reconcile_latest(namespace)
        recovered=planned_attempt_status(namespace,SESSION,1)
        assert recovered["state"]=="COMMITTED" and recovered["selector_digest"]==digest(report)
        ledger.seal(CLOSE,continuity_verified=True)
    assert planned_session_seal(namespace,SESSION)["complete"] is True
    assert Path(store.path).read_bytes()==before


def test_transient_publication_read_does_not_terminalize_unproven_attempt(paper,monkeypatch):
    import rc6_paper_selection_reader as reader
    _,namespace,source,worker=paper
    at=OPEN+timedelta(seconds=1)
    with Ledger(namespace,SESSION,source) as ledger:
        attempt=ledger.begin(at)
        report=worker.tick(at,live_selection=True,planned_attempt=attempt)
    with Ledger(namespace,SESSION,source) as ledger:
        with monkeypatch.context() as m:
            m.setattr(reader,"_read",lambda root:(_ for _ in ()).throw(OSError("transient")))
            with pytest.raises(OSError,match="transient"):
                ledger.reconcile_latest(namespace)
            assert planned_attempt_status(namespace,SESSION,1)["state"]=="STARTED"
        assert ledger.reconcile_latest(namespace)
        assert planned_attempt_status(namespace,SESSION,1)["selector_digest"]==digest(report)


def test_same_token_retries_unknown_and_started_then_consumes_once(paper,monkeypatch):
    from unittest.mock import Mock
    from rc6_shadow_runtime import worker as mod,live_learning as ll
    import rc6_paper_selection_reader as reader
    store,namespace,source,_=paper
    at,report,terminal=actual(paper,1)
    valid=reader.read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
    transient={**valid,"schedule":{"state":"NO_VERIFICADO","reason":"PAPER_PLANNED_UNVERIFIED"}}
    started={**valid,"schedule":{**terminal,"state":"STARTED","terminal_sha":None}}
    read=Mock(side_effect=[transient,started,valid])
    advance=Mock(return_value={"status":"DEFERRED_BACKLOG"})
    receipt=Mock()
    fake=Mock(market_provider="IOL_REST")
    monkeypatch.setenv("POROTA_SHADOW_DEFERRED_LEARNING","true")
    monkeypatch.setattr(mod.os,"nice",lambda *_:None)
    monkeypatch.setattr(mod,"ShadowRuntime",lambda *a,**k:pytest.fail("analytic OPEN construction forbidden"))
    monkeypatch.setattr(mod,"OpenCapture",lambda *a,**k:fake)
    monkeypatch.setattr(reader,"read_paper_operational_selection",read)
    monkeypatch.setattr(ll,"advance_from_paper",advance)
    monkeypatch.setattr(ll,"publish_deferred_status",receipt)
    class Stop:
        i=0
        def is_set(self):return self.i>=4
        def wait(self,_):self.i+=1
    stop=Stop()
    mod.run_worker(store.path,stop,clock_fn=lambda:at+timedelta(seconds=stop.i),downstream_paper=True)
    assert read.call_count==3
    assert advance.call_count==receipt.call_count==1
    assert advance.call_args.args[1]==valid


def test_last_audited_close_seals_after_selector_restart_without_next_session(tmp_path, monkeypatch):
    import rc6_paper_operational_selector as producer
    from datetime import datetime
    at = datetime.fromisoformat("2026-12-30T16:59:00-03:00")
    closed = datetime.fromisoformat("2026-12-30T17:00:00-03:00")
    session = at.date().isoformat()
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b"*40)
    monkeypatch.setattr(producer.os, "nice", lambda _: None)
    store, _ = make_store(tmp_path, count=1)
    namespace, source = root(store.path), ledger_source_identity(store.path)
    owner = ShadowRuntime(store.path, evidence_root=namespace, source_roots=[], paper_selection_owner=True)
    owner.tick(datetime.fromisoformat("2026-12-30T10:20:00-03:00"), live_selection=True)
    with Ledger(namespace, session, source) as ledger:
        attempt = ledger.begin(at)
        report = owner.tick(at, live_selection=True, planned_attempt=attempt)
        terminal = ledger.commit(attempt, report)
    assert planned_session_seal(namespace, session)["state"] == "NO_VERIFICADO"
    before = Path(store.path).read_bytes()

    class Once:
        done = False
        def is_set(self): return self.done
        def wait(self, _): self.done = True

    monkeypatch.setattr(producer, "ShadowRuntime", lambda *a, **k: pytest.fail("unaudited next session must not start runtime"))
    producer.run_worker(store.path, Once(), clock_fn=lambda: closed)
    sealed = planned_session_seal(namespace, session, expected_source_identity=source)
    assert sealed["state"] == "SEALED" and sealed["complete"] is True
    assert sealed["final_terminal_sha"] == terminal["terminal_sha"]
    assert owner.files.read(FILE)["status"] == "FAIL_CLOSED"
    assert Path(store.path).read_bytes() == before

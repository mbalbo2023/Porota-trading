from datetime import timedelta,date
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch
import hashlib,json,os,sqlite3
from pathlib import Path
import pytest

from scripts.rc6_deferred_deploy_continuity import observe
from scripts import porota_rootless_host as host
from rc6_paper_selector_schedule import Ledger,planned_session_seal,_path
from rc6_paper_selection_contract import root,ledger_source_identity
from rc6_paper_selection_reader import read_paper_operational_selection
from rc6_shadow_runtime.worker import ShadowRuntime
from rc6_shadow_runtime import live_learning as ll
from tests.test_rc6_shadow_runtime_wiring import make_store,OPEN,PRE
from tests.test_rc6_paper_selector_owner import SHA,TREE
from scripts.rc6_source_cycle_dispatch import postclose_window


def test_actual_bridge_archives_raw_atomically_and_restart_recovers(tmp_path,monkeypatch):
    for k,v in {'POROTA_BUILD_SHA':SHA,'POROTA_CANDIDATE_TREE_SHA':TREE,'EXECUTION_MODE':'SIMULATION',
                'REAL_ORDER_CAPABILITY':'BLOCKED','ALLOW_REAL_ORDERS':'false','POROTA_SHADOW_DEFERRED_LEARNING':'true',
                'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}.items():monkeypatch.setenv(k,v)
    store,_=make_store(tmp_path,count=1)
    namespace=root(store.path);source=ledger_source_identity(store.path)
    producer=ShadowRuntime(store.path,evidence_root=namespace,source_roots=[],paper_selection_owner=True)
    producer.tick(PRE,live_selection=True)
    consumer=ShadowRuntime(store.path,evidence_root=namespace.parent/'dynamic-shadow',source_roots=[],downstream_paper=True)
    session=OPEN.date().isoformat();stop=Event()
    with Ledger(namespace,session,source) as ledger:
        for i in (1,31,61):
            at=OPEN+timedelta(seconds=i);planned=ledger.begin(at)
            report=producer.tick(at,live_selection=True,planned_attempt=planned);ledger.commit(planned,report)
            received=read_paper_operational_selection(namespace,as_of=at,include_schedule=True)
            result=ll.advance_from_paper(consumer,received,clock=lambda:at,stop=stop)
            assert result['last_planned_sequence']==planned['sequence']
        before=observe(store.path,enabled=True,source_sha=SHA,source_tree=TREE,now=at)
        assert before['state']=='UNBRIDGED_EVIDENCE' and before['unbridged']==[{'session':session,'producer_epoch':planned['epoch'],'source_sha':SHA,'source_tree':TREE}]
        close=postclose_window(date.fromisoformat(session))[0]+timedelta(minutes=45)
        ledger.seal(close,continuity_verified=ledger.reconcile_latest(namespace))
    with sqlite3.connect(store.path) as db:db.execute("UPDATE observer_state SET session_state='CLOSED'")
    from rc6_shadow_runtime.deferred_archive import archive_inventory, archive_epoch, recover_one_prepared, _read_manifest, _write_manifest, _file_digest, MANIFEST
    from rc6_shadow_runtime.deferred_learning import Journal
    path=next((namespace.parent/'dynamic-shadow-deferred').glob('*/shadow-cuts.sqlite'))
    with pytest.raises(ValueError,match='UNBRIDGED'):
        archive_epoch(path,namespace,clock=lambda:close,stop=stop)
    assert path.exists()
    done=ll.progress_deferred_close(consumer,clock=lambda:close,stop=stop)
    assert done['active'] is False and done['status']=='DEFERRED_CLOSE_BRIDGED' and done['archive_state']=='LOCAL_ARCHIVE_VERIFIED',done
    archived=namespace.parent/'dynamic-shadow-deferred-archive'/path.parent.name/path.name
    assert not path.exists() and archived.exists() and Journal.bridge_exists(archived)
    receipt=_read_manifest(archived.parent/MANIFEST)
    assert receipt['state']=='LOCAL_ARCHIVE_VERIFIED' and receipt['disposal']=='NOT_AUTHORIZED'
    assert _file_digest(archived)=={k:receipt[k] for k in ('raw_sha256','raw_bytes')}
    inventory=archive_inventory(namespace.parent)
    assert inventory['archived_epochs']==1 and inventory['archive_physical_bytes']==archived.stat().st_size
    # Simulate a process interruption just after rename but before final manifest.
    prepared={k:v for k,v in receipt.items() if k!='verified_at'};prepared['state']='ARCHIVE_PREPARED'
    _write_manifest(archived.parent/MANIFEST,prepared)
    assert archive_inventory(namespace.parent)['state']=='NO_VERIFICADO'
    recovery=recover_one_prepared(namespace.parent,namespace,clock=lambda:close,stop=stop)
    assert recovery['state']=='LOCAL_ARCHIVE_VERIFIED' and _read_manifest(archived.parent/MANIFEST)['state']=='LOCAL_ARCHIVE_VERIFIED'
    assert archived.exists() and not path.exists()



@pytest.mark.parametrize("scoped", [False, True])
def test_last_audited_close_drains_real_journal_but_never_completes_next_generation(tmp_path, monkeypatch, scoped):
    from datetime import datetime
    from rc6_shadow_runtime import worker as runtime
    from rc6_shadow_runtime.daily_work import DailyWork, FILE as DAILY_FILE
    from rc6_shadow_runtime.deferred_learning import Journal
    from rc6_paper_operational_selector import run_worker as paper_run
    for k,v in {'POROTA_BUILD_SHA':SHA,'POROTA_CANDIDATE_TREE_SHA':TREE,'EXECUTION_MODE':'SIMULATION',
                'REAL_ORDER_CAPABILITY':'BLOCKED','ALLOW_REAL_ORDERS':'false','POROTA_SHADOW_DEFERRED_LEARNING':'true',
                'POROTA_RC6_MARKET_PROVIDER':'IOL_REST'}.items():monkeypatch.setenv(k,v)
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)
    store,_ = make_store(tmp_path, count=1)
    namespace, source = root(store.path), ledger_source_identity(store.path)
    learning_root = namespace.parent/"dynamic-shadow"
    producer = ShadowRuntime(store.path, evidence_root=namespace, source_roots=[], paper_selection_owner=True)
    consumer = ShadowRuntime(store.path, evidence_root=learning_root, source_roots=[], downstream_paper=True)
    pre = datetime.fromisoformat("2026-12-30T10:20:00-03:00")
    at = datetime.fromisoformat("2026-12-30T10:30:01-03:00")
    close = datetime.fromisoformat("2026-12-30T18:23:00-03:00")
    session = at.date().isoformat()
    producer.tick(pre, live_selection=True)
    with Ledger(namespace, session, source) as ledger:
        planned = ledger.begin(at)
        report = producer.tick(at, live_selection=True, planned_attempt=planned)
        ledger.commit(planned, report)
        received = read_paper_operational_selection(namespace, as_of=at, include_schedule=True)
        result = ll.advance_from_paper(consumer, received, clock=lambda:at, stop=Event())
        assert result["captured"] == 1
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE observer_state SET session_state='CLOSED'")
    before = Path(store.path).read_bytes()

    class Once:
        done = False
        def is_set(self): return self.done
        def wait(self, _): self.done = True

    monkeypatch.setattr(ShadowRuntime, "tick", lambda *a, **kw: pytest.fail("no successor generation"))
    paper_run(store.path, Once(), clock_fn=lambda:close)
    seal = planned_session_seal(namespace, session, expected_source_identity=source)
    assert seal["state"] == "SEALED" and seal["complete"] is True
    # Prove the exact real worker lane and existing journal bridge operate,
    # not merely a mocked post-close hook or a newly guessed market session.
    path = next((namespace.parent/"dynamic-shadow-deferred").glob("*/shadow-cuts.sqlite"))
    # Even with the real terminal seal, before the native postclose cushion,
    # on a known holiday, and on unaudited future dates, replay stays denied.
    for not_due in ("2026-12-30T18:22:59-03:00", "2026-12-31T18:23:00-03:00",
                    "2027-01-04T18:23:00-03:00"):
        denied = ll.progress_deferred_close(consumer, clock=lambda:datetime.fromisoformat(not_due), stop=Event())
        assert denied["active"] is True and denied["status"] == "DEFERRED_POSTCLOSE_GUARD"
        assert path.exists() and not Journal.bridge_exists(path)
    from rc6_shadow_runtime.learning_clock import PhaseRunScope, PhaseRunExit
    scope=PhaseRunScope(session,"POSTCLOSE_BATCH") if scoped else None
    result=runtime.run_worker(store.path, Once(), clock_fn=lambda:close, downstream_paper=True, phase_scope=scope)
    assert result is (PhaseRunExit.FAIL_CLOSED if scoped else None)
    archived = namespace.parent/"dynamic-shadow-deferred-archive"/path.parent.name/path.name
    assert archived.is_file() and Journal.bridge_exists(archived) and not path.exists()
    state = DailyWork(learning_root)
    assert state.files.read(DAILY_FILE)["state"] == "ACTIVE"
    assert state.files.read(ll.DEFERRED_STATUS_FILE)["status"] == "DEFERRED_CLOSE_BRIDGED"
    assert state.files.read("status.json")["status"] == "FAIL_CLOSED"
    assert not state.files.path("CURRENT.json").exists()
    assert not state.files.path("postclose-parked.json").exists()
    assert Path(store.path).read_bytes() == before
    # Neither an unaudited next day nor a restart of ambiguous ACTIVE can
    # authorize a fresh generation or relabel the bridge as full completion.
    assert DailyWork(learning_root).admit(close) is None
    assert DailyWork(learning_root).admit("2027-01-04T18:23:00-03:00") is None

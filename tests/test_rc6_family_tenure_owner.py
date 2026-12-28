from datetime import timedelta
from pathlib import Path
import sqlite3
import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import root,ledger_source_identity
import rc6_paper_selector_core as runtime
from rc6_paper_evidence_files import EvidenceFiles
from tests.rc6_paper_selector_fixtures import make_store,OPEN,PRE
from tests.test_rc6_paper_selector_owner import SHA,TREE

CLOSED=OPEN+timedelta(hours=7,minutes=30)


def _env(monkeypatch):
    for k,v in {'POROTA_RC6_MARKET_PROVIDER':'IOL_REST','POROTA_BUILD_SHA':SHA,'POROTA_CANDIDATE_TREE_SHA':TREE}.items():
        monkeypatch.setenv(k,v)


def test_paper_never_executes_experimental_models_or_optional_quote_sql(tmp_path,monkeypatch):
    _env(monkeypatch)
    store,_=make_store(tmp_path,count=2)
    namespace=root(store.path)
    producer=runtime.PaperSelectionCore(store.path,evidence_root=namespace,source_roots=[])
    import builtins
    import_original=builtins.__import__
    def guarded(name,*args,**kwargs):
        if name.startswith("rc6_shadow_runtime"):
            pytest.fail("PAPER called retired family or tenure model")
        return import_original(name,*args,**kwargs)
    monkeypatch.setattr(builtins,"__import__",guarded)
    import rc6_dynamic_universe.runtime as native
    monkeypatch.setattr(native,'_read_tenure_books',lambda *a,**kw:pytest.fail('PAPER requested optional full quote SQL'))
    original=runtime.read_runtime;calls=[]
    def reader(*a,**kw):
        assert kw['tenure_quotes'] is None
        calls.append(kw['as_of'])
        return original(*a,**kw)
    monkeypatch.setattr(runtime,'read_runtime',reader)
    # Compare logical source records; a WAL checkpoint can legitimately change
    # main-file bytes without a factual write.
    def source_snapshot():
        with sqlite3.connect(Path(store.path).as_uri()+"?mode=ro",uri=True) as db:
            return tuple(db.iterdump())
    before=source_snapshot()
    for at in (PRE,OPEN+timedelta(seconds=1),CLOSED):
        report=producer.tick(at)
        assert report['entry_authority'] is False and report['real_orders_sent']==0
        assert report['provider_requests']==0 and 'family_execution' not in report
    assert len(calls)==3 and source_snapshot()==before
    assert not (namespace.parent/'dynamic-shadow').exists()

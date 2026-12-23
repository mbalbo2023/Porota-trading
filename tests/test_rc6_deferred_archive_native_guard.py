"""A deferred archive can never contend with a native-open clock or lose custody."""
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import deferred_archive as archive, live_learning as learning
from rc6_shadow_runtime.learning_clock import downstream_learning_closed
from co_market_sessions_hf6 import byma_paper_spot_phase

DAY = '2026-12-23'
EPOCH = 'a'*64
CLOSED = datetime(2026,12,23,12,29,tzinfo=timezone.utc)
A3_PREOPEN = datetime(2026,12,23,12,30,tzinfo=timezone.utc)
POST_SPOT = datetime(2026,12,23,20,10,tzinfo=timezone.utc)
US_ONLY = datetime(2026,12,8,18,0,tzinfo=timezone.utc)


def fixture(tmp_path, monkeypatch):
    # The existing actual bridge test proves real journal/seal parity; here
    # exercise actual filesystem/lock/manifest/hash with a fixed verified
    # bridge to inject deterministic clock crossings around atomic effects.
    root = tmp_path/'artifacts'
    root.mkdir(mode=0o700)
    active = root/'dynamic-shadow-deferred'
    active.mkdir(mode=0o700)
    src = active/f'{DAY}-{EPOCH}'
    src.mkdir(mode=0o700)
    path = src/'shadow-cuts.sqlite'
    path.write_bytes(b'original-private-archive-bytes'*50000)
    path.chmod(0o600)
    (src/'deferred-writer.lock').touch(mode=0o600)
    proof = {'session':DAY,'producer_epoch':EPOCH,'source_sha':'b'*40,'source_tree':'c'*40,
             'source_identity':'d'*64,'seal_sha':'e'*64,'journal_head':'f'*64,'final_sequence':3}
    monkeypatch.setattr(archive,'_bridge',lambda *_args: dict(proof))
    # This test does not depend on the local runner's free disk capacity.
    monkeypatch.setattr(archive,'FREE_FLOOR_BYTES',1)
    destination = root/'dynamic-shadow-deferred-archive'/src.name/path.name
    raw = archive._file_digest(path)
    return root,path,destination,raw


@pytest.mark.parametrize('at',[A3_PREOPEN,POST_SPOT,US_ONLY])
def test_global_guard_blocks_direct_archive_and_recovery(tmp_path,monkeypatch,at):
    assert byma_paper_spot_phase(at)=='CLOSED'
    assert not downstream_learning_closed(at)
    root,path,dest,raw=fixture(tmp_path,monkeypatch)
    with pytest.raises(ValueError,match='NOT_DUE'):
        archive.archive_epoch(path,root,clock=lambda:at,stop=Event())
    assert path.is_file() and not dest.parent.parent.exists()
    assert archive._file_digest(path)==raw
    # An already-moved PREPARED archive also must not be verified in a
    # native OPEN/PREOPEN window, even though spot is CLOSED.
    archive.archive_epoch(path,root,clock=lambda:CLOSED,stop=Event())
    verified=archive._read_manifest(dest.parent/archive.MANIFEST)
    prepared={k:v for k,v in verified.items() if k!='verified_at'}
    prepared['state']='ARCHIVE_PREPARED'
    archive._write_manifest(dest.parent/archive.MANIFEST,prepared)
    assert archive.recover_one_prepared(root,root,clock=lambda:at,stop=Event())=={'state':'NOT_DUE'}
    assert archive._read_manifest(dest.parent/archive.MANIFEST)==prepared
    assert archive._file_digest(dest)==raw


@pytest.mark.parametrize('crossing',['prepared_fsync','rename','readback','verified_fsync'])
def test_crossing_preserves_original_bytes_and_resumes_next_global_close(tmp_path,monkeypatch,crossing):
    root,path,dest,raw=fixture(tmp_path,monkeypatch)
    now=[CLOSED]
    original_manifest=archive._write_manifest
    original_rename=archive.os.rename
    original_digest=archive._file_digest

    def write_manifest(target,value,*,guard=None):
        if crossing=='verified_fsync' and value['state']=='LOCAL_ARCHIVE_VERIFIED':
            # Cross after the temporary manifest has been created, just
            # before its atomic replacement, by injecting at its guard.
            def cross_guard():
                now[0]=A3_PREOPEN
                return guard()
            return original_manifest(target,value,guard=cross_guard)
        out=original_manifest(target,value,guard=guard)
        if crossing=='prepared_fsync' and value['state']=='ARCHIVE_PREPARED':now[0]=A3_PREOPEN
        return out

    def rename(src,dst):
        original_rename(src,dst)
        if crossing=='rename':now[0]=A3_PREOPEN

    def file_digest(target,**kwargs):
        if crossing=='readback' and target==dest:now[0]=A3_PREOPEN
        return original_digest(target,**kwargs)

    with monkeypatch.context() as m:
        m.setattr(archive,'_write_manifest',write_manifest)
        m.setattr(archive.os,'rename',rename)
        m.setattr(archive,'_file_digest',file_digest)
        with pytest.raises(ValueError,match='NOT_DUE'):
            archive.archive_epoch(path,root,clock=lambda:now[0],stop=Event())
    expected=path if crossing=='prepared_fsync' else dest
    assert expected.exists() and (path.exists()!=dest.exists())
    assert archive._file_digest(expected)==raw
    assert archive._read_manifest(expected.parent/archive.MANIFEST)['state']=='ARCHIVE_PREPARED'
    if expected==path:
        result=archive.archive_epoch(path,root,clock=lambda:CLOSED,stop=Event())
    else:
        result=archive.recover_one_prepared(root,root,clock=lambda:CLOSED,stop=Event())
    assert result['state']=='LOCAL_ARCHIVE_VERIFIED'
    assert dest.exists() and not path.exists() and archive._file_digest(dest)==raw
    receipt=archive._read_manifest(dest.parent/archive.MANIFEST)
    assert receipt['state']=='LOCAL_ARCHIVE_VERIFIED' and receipt['disposal']=='NOT_AUTHORIZED'


def test_recovery_retries_at_existing_poll_without_busy_retry_or_terminal_false_proof(tmp_path,monkeypatch):
    root=tmp_path/'artifacts';root.mkdir(mode=0o700)
    (root/'dynamic-shadow-deferred').mkdir(mode=0o700)
    worker=SimpleNamespace(root=root/'dynamic-shadow',database=tmp_path/'paper.db')
    now=[0];calls=[]
    monkeypatch.setattr(learning.time,'monotonic',lambda:now[0])
    outcomes=iter(['NOT_DUE','LOCAL_ARCHIVE_VERIFIED','LOCAL_ARCHIVE_VERIFIED','NO_PREPARED_ARCHIVE'])
    def recover(*_a,**_kw):
        calls.append(now[0]);return {'state':next(outcomes)}
    monkeypatch.setattr(archive,'recover_one_prepared',recover)
    monkeypatch.setattr(archive,'archive_inventory',lambda *a,**kw:{'state':'LOCAL_ARCHIVE_INVENTORY'})
    progress=lambda:learning.progress_deferred_close(worker,clock=lambda:CLOSED,stop=Event())
    assert progress()['archive_state']=='NO_VERIFICADO'
    assert not getattr(worker,'_deferred_archive_recovery_checked',False)
    now[0]=learning._ARCHIVE_RETRY_SECONDS-1
    assert progress()['archive_state']=='NO_VERIFICADO' and calls==[0]
    now[0]+=1
    assert progress()['archive_state']=='LOCAL_ARCHIVE_VERIFIED'
    assert not getattr(worker,'_deferred_archive_recovery_checked',False)
    assert progress()['archive_state']=='LOCAL_ARCHIVE_VERIFIED'
    assert not getattr(worker,'_deferred_archive_recovery_checked',False)
    assert progress()['status']=='DEFERRED_NOT_ACTIVE'
    assert worker._deferred_archive_recovery_checked
    assert progress()['status']=='DEFERRED_NOT_ACTIVE'
    assert len(calls)==4


def test_failed_move_backoff_and_new_prepared_invalidates_completed_scan(tmp_path,monkeypatch):
    worker=SimpleNamespace(root=tmp_path/'dynamic-shadow',database=tmp_path/'paper.db',
                           _deferred_archive_recovery_checked=True)
    now=[0];calls=[]
    monkeypatch.setattr(learning.time,'monotonic',lambda:now[0])
    def failed(path,*_a,**_kw):
        calls.append(path);raise ValueError('fixture')
    monkeypatch.setattr(archive,'archive_epoch',failed)
    path=tmp_path/'one.sqlite'
    move=lambda p:learning._archive_completed(worker,p,clock=lambda:CLOSED,stop=Event())
    assert move(path)['archive_state']=='NO_VERIFICADO'
    assert not worker._deferred_archive_recovery_checked
    assert move(path)['archive_state']=='NO_VERIFICADO' and calls==[path]
    now[0]=learning._ARCHIVE_RETRY_SECONDS
    assert move(path)['archive_state']=='NO_VERIFICADO' and calls==[path,path]
    other=tmp_path/'other.sqlite'
    assert move(other)['archive_state']=='NO_VERIFICADO' and calls==[path,path,other]

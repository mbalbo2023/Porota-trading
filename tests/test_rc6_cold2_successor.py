"""Replay the 20/10 COMPLETE→COMPLETE→FAILED live COLD lineage."""
import hashlib
import gzip
import json
import os
import pytest
from unittest.mock import patch

from scripts import rc6_cold2_quarantine as old
from scripts import rc6_cold2_successor as new
from scripts import rc6_cold2_apply_guard as guard
from scripts import rc6_failed_cold_fix_forward as recovery
from tests.test_rc6_cold2_quarantine import state, admitted, EXPECTED, put
from tests.test_rc6_cold2_apply_guard import receipt as deploy_receipt, CANDIDATE

ID = 'e7f8eb9dfc954b4c99346a14ed280e4f'
CUT = 'b3d10eb98e51b04c2d11039dd3fd98394348b6078c1369f99e3a1371903a07eb'


@pytest.fixture
def successor(state):
    root, source, archive, _ = state
    old.quarantine(root, admission=admitted, expected_owned_ids=EXPECTED)
    assert old.verify_original_archive(root)['old_cut_revoked']
    for other in ('87f18ab0f25749c0bf3f0b3ad73a164b',
                  'b024ef43497d4108af829947f8855701'):
        complete={'snapshot_id':other,'pack':other+'.pack'}
        put(source/('manifest-'+other+'.json'),complete,cold=True)
        put(source/('receipt-'+other+'.json'),{'snapshot_id':other,
            'state':'COMPLETE','manifest_sha256':old.digest(complete)},cold=True)
    pack = source/(ID+'.pack')
    raw = b'actual sealed successor input' * 200
    pack.write_bytes(raw)
    pack.chmod(0o600)
    st = pack.stat()
    sealed = 1792485190.2664664
    manifest = {'epoch':'rc6.audit-actual-values.v1','snapshot_id':ID,'pack':pack.name,
                'pack_bytes':len(raw),'pack_sha256':hashlib.sha256(raw).hexdigest(),
                'pack_identity':[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns],
                'source_as_of':'2026-10-20T08:32:29.850494+00:00',
                'configuration_fingerprint':'c'*64,
                'sealed_at':sealed,'deadline_at':sealed+30.0}
    digest = old.digest(manifest)
    put(source/('manifest-'+ID+'.json'),manifest,cold=True)
    put(source/('receipt-'+ID+'.json'),{'state':'FAILED','snapshot_id':ID,
        'manifest_sha256':digest,'error_class':'ValueError',
        'error_code':'SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED',
        'error_phase':'REPORT_WRITE','failed_at':sealed+30.04},cold=True)
    put(source/'queue.json',{'snapshot_id':ID,'manifest_sha256':digest,'state':'FAILED'},cold=True)
    shadow=source.parent
    put(shadow/'CURRENT.json',{'generation_id':CUT,'file':'cut-'+CUT+'.json.gz'})
    put(shadow/('cut-'+CUT+'.json.gz'),{
        'report':{'computed_report':{'schema':'rc6.computed-audit-reference.v2',
            'state':'PENDING','snapshot_id':ID,'manifest_sha256':digest,
            'deadline_at':sealed+30.0,'source_as_of':manifest['source_as_of'],
            'configuration_fingerprint':manifest['configuration_fingerprint']}},
        'status':{'real_orders_sent':0,'real_routes':'NOT_CALLED'}},zipped=True)
    put(shadow/'status.json',{'status':'FAIL_CLOSED','real_orders_sent':0,
                             'real_routes':'NOT_CALLED'})
    (shadow/('cut-'+old.CUT+'.json.gz')).unlink()  # bounded two-cut GC on host
    return root, source, root/'data/deploy'/('rc6-failed-cold-'+ID), raw


def test_new_failed_successor_is_archived_without_touching_complete_history(successor):
    root, source, archive, raw=successor
    complete={n:(source/n).read_bytes() for n in old.OTHER}
    with pytest.raises(ValueError,match='COLD2_UNEXPECTED_SOURCE'):
        old.inspect(root)
    before=new.inspect(root)
    assert before['snapshot_id']==ID and before['queue_failed']
    result=new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert result['state']=='QUARANTINED_FAILED' and result['old_cut_revoked']
    assert (archive/(ID+'.pack')).read_bytes()==raw
    assert {n:(source/n).read_bytes() for n in old.OTHER}==complete
    assert not (source/'queue.json').exists()
    assert new.inspect(root)['archive_complete']
    assert new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)['state']=='ALREADY_QUARANTINED'
    assert old.verify_original_archive(root)['old_cut_revoked']


def test_canonical_apply_admits_exact_successor_after_original_archive(successor):
    root,source,archive,_=successor
    value=deploy_receipt()
    deploy=root/'data/deploy'
    (deploy/'.deploy-quiescence.lock').touch()
    (deploy/('quiescence-'+CANDIDATE+'.json')).write_text(json.dumps(value))
    ids={name:value['containers'][name]['id'] for name in guard.OWNED}
    live={name:{'Id':ids[name],'Image':'sha256:'+'a'*64,
                'State':{'Status':'exited','ExitCode':0}} for name in guard.OWNED}
    live['porota_critical_approval_rc6']={'State':{'Status':'running',
        'Health':{'Status':'healthy'},'OOMKilled':False}}
    with (patch.object(guard,'ppi_units',return_value={}),
          patch.object(guard.drain,'admit',return_value='STOPPED'),
          patch.object(guard.drain,'inspect',side_effect=lambda name:live[name])):
        result=guard.apply(root,CANDIDATE)
    assert result['original']['state']=='ALREADY_QUARANTINED'
    assert result['successor']['state']=='QUARANTINED_FAILED'
    assert not (source/'queue.json').exists() and new.inspect(root)['archive_complete']


@pytest.mark.parametrize('stage',['archive_manifest-'+ID+'.json',
    'archive_receipt-'+ID+'.json','archive_queue.json','pack_moved',
    'source_manifest-'+ID+'.json_removed','source_receipt-'+ID+'.json_removed',
    'receipt_durable','queue_removed'])
def test_every_successor_crash_boundary_resumes(successor,stage):
    root,source,archive,raw=successor
    def crash(at):
        if at==stage:raise RuntimeError('crash')
    with pytest.raises(RuntimeError,match='crash'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED,checkpoint=crash)
    assert new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)['old_cut_revoked']
    assert (archive/(ID+'.pack')).read_bytes()==raw
    assert {p.name for p in source.iterdir()}==old.OTHER


@pytest.mark.parametrize('change',['pack','queue','cut','extra_failed','alias'])
def test_divergence_refuses_without_archive(successor,change):
    root,source,archive,_=successor
    if change=='pack':
        with (source/(ID+'.pack')).open('r+b') as stream:stream.write(b'X')
    elif change=='queue':
        put(source/'queue.json',{'snapshot_id':ID,'manifest_sha256':'0'*64,'state':'FAILED'},cold=True)
    elif change=='cut':
        put(source.parent/'CURRENT.json',{'generation_id':'0'*64,'file':'cut-'+'0'*64+'.json.gz'})
    elif change=='extra_failed':
        put(source/('receipt-'+'f'*32+'.json'),{'state':'FAILED','snapshot_id':'f'*32},cold=True)
    else:
        (source/(ID+'.pack')).unlink()
        (source/(ID+'.pack')).symlink_to(root/'outside')
    with pytest.raises((ValueError,FileNotFoundError)):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert not archive.exists()
    assert (source/'queue.json').exists()


def test_memory_reserve_failed_successor_archives_with_exact_pack_binding(successor):
    root,source,archive,raw=successor
    path=source/('receipt-'+ID+'.json')
    receipt=old.envelope(path,cold=True)
    receipt['error_code']='SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED'
    receipt['error_phase']='PACK_HASH'
    receipt['failed_at']=1792485190.2664664+5
    put(path,receipt,cold=True)
    assert new.inspect(root)['snapshot_id']==ID
    result=new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert result['state']=='QUARANTINED_FAILED'
    assert (archive/(ID+'.pack')).read_bytes()==raw
    assert not (source/'queue.json').exists()


def _report_verify_failure(source, *, add_report=True):
    path=source/('receipt-'+ID+'.json')
    receipt=old.envelope(path,cold=True)
    receipt['error_phase']='REPORT_VERIFY'
    put(path,receipt,cold=True)
    if not add_report:
        return None
    raw=b'failed verification audit evidence' * 200
    report=source.parent/('computed-'+hashlib.sha256(raw).hexdigest()+'.json.gz')
    report.write_bytes(gzip.compress(raw))
    report.chmod(0o600)
    sealed=old.envelope(source/('manifest-'+ID+'.json'),cold=True)['sealed_at']
    os.utime(report,(sealed+29,sealed+29))
    return report


def _memory_report_verify_failure(source):
    report=_report_verify_failure(source)
    path=source/('receipt-'+ID+'.json')
    receipt=old.envelope(path,cold=True)
    receipt['error_code']='SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED'
    receipt['error_phase']='REPORT_VERIFY'
    put(path,receipt,cold=True)
    return report


def _original_archive(root):
    return root/'data/deploy'/('rc6-failed-cold-'+recovery.IDENT)


def test_current_memory_report_verify_successor_proves_distinct_reentry(successor):
    root,source,archive,_=successor
    report=_memory_report_verify_failure(source)
    before=new.inspect(root)
    assert before['snapshot_id']==ID and before['failed_computed_report']['name']==report.name
    assert recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)
    assert not recovery.proven_distinct_failed_successor(_original_archive(root),'f'*64,ID)
    assert not recovery.proven_distinct_failed_successor(_original_archive(root),CUT,'f'*32)
    new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    after=new.inspect(root)
    assert after['archive_complete'] and not after['queue_failed']
    assert old.envelope(archive/'quarantine.json')['failed_computed_report']==before['failed_computed_report']
    assert recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)
    assert new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)['state']=='ALREADY_QUARANTINED'


@pytest.mark.parametrize('stage',['report_copied','archive_manifest-'+ID+'.json',
    'archive_receipt-'+ID+'.json','archive_queue.json','pack_moved',
    'source_manifest-'+ID+'.json_removed','source_receipt-'+ID+'.json_removed',
    'receipt_durable','queue_removed'])
def test_memory_report_verify_crash_retry_keeps_original_guard_bound(successor,stage):
    root,source,archive,_=successor
    _memory_report_verify_failure(source)
    def crash(at):
        if at==stage:raise RuntimeError('crash')
    with pytest.raises(RuntimeError,match='crash'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED,checkpoint=crash)
    # A partially staged archive is proved by the verified FAILED queue;
    # after queue unlink, the durable quarantine receipt takes over.
    intermediate=new.inspect(root)
    assert intermediate['queue_failed'] or intermediate['archive_complete']
    assert recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)
    new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)
    assert new.inspect(root)['archive_complete']


@pytest.mark.parametrize('corruption',['pack','queue','current','manifest',
    'missing_report','duplicate_report','status','orders','partial_without_queue'])
def test_memory_report_verify_guard_denies_divergence(successor,corruption):
    root,source,archive,_=successor
    report=_memory_report_verify_failure(source)
    if corruption=='pack':
        (source/(ID+'.pack')).write_bytes(b'tampered input')
    elif corruption=='queue':
        put(source/'queue.json',{'snapshot_id':ID,'manifest_sha256':'0'*64,'state':'FAILED'},cold=True)
    elif corruption=='current':
        put(source.parent/'CURRENT.json',{'generation_id':'0'*64,'file':'cut-'+'0'*64+'.json.gz'})
    elif corruption=='manifest':
        path=source/('manifest-'+ID+'.json')
        value=old.envelope(path,cold=True)
        value['pack_sha256']='0'*64
        put(path,value,cold=True)
    elif corruption=='missing_report':
        report.unlink()
    elif corruption=='duplicate_report':
        other=source.parent/('computed-'+'f'*64+'.json.gz')
        other.write_bytes(b'duplicate');other.chmod(0o600)
        os.utime(other,(1792485219.2664664,1792485219.2664664))
    elif corruption=='status':
        put(source.parent/'status.json',{'status':'SHADOW_OBSERVING',
            'real_orders_sent':0,'real_routes':'NOT_CALLED'})
    elif corruption=='orders':
        put(source.parent/'status.json',{'status':'FAIL_CLOSED',
            'real_orders_sent':1,'real_routes':'NOT_CALLED'})
    elif corruption=='partial_without_queue':
        (source/'queue.json').unlink()
    assert not recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)


def test_report_verify_failure_preserves_computed_bytes_without_promoting(successor):
    root,source,archive,_=successor
    report=_report_verify_failure(source)
    expected=report.read_bytes()
    before=new.inspect(root)
    assert before['failed_computed_report']['sha256']==hashlib.sha256(expected).hexdigest()
    with pytest.raises(RuntimeError,match='crash'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED,
                       checkpoint=lambda at: (_ for _ in ()).throw(RuntimeError('crash'))
                       if at=='report_copied' else None)
    assert (archive/report.name).read_bytes()==expected
    assert new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)['state']=='QUARANTINED_FAILED'
    assert (archive/report.name).read_bytes()==expected
    assert old.envelope(archive/'quarantine.json')['failed_computed_report']==before['failed_computed_report']
    assert old.envelope(source.parent/'status.json')['status']=='FAIL_CLOSED'
    assert not (source/'queue.json').exists()


@pytest.mark.parametrize('problem',['missing','ambiguous','changed_archive'])
def test_report_verify_fail_closed_when_evidence_is_not_unique(successor,problem):
    root,source,archive,_=successor
    report=_report_verify_failure(source,add_report=problem!='missing')
    if problem=='ambiguous':
        other=source.parent/('computed-'+'f'*64+'.json.gz')
        other.write_bytes(b'other')
        other.chmod(0o600)
        sealed=old.envelope(source/('manifest-'+ID+'.json'),cold=True)['sealed_at']
        os.utime(other,(sealed+29,sealed+29))
    if problem=='changed_archive':
        archive.mkdir(mode=0o700)
        copy=archive/report.name
        copy.write_bytes(b'not the same report')
        copy.chmod(0o600)
    with pytest.raises(ValueError,match='REPORT_VERIFY_EVIDENCE_AMBIGUOUS|REPORT_ARCHIVE_CHANGED'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert (source/'queue.json').exists()


@pytest.mark.parametrize('error_code,error_phase',[
    ('SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED','REPORT_WRITE'),
    ('SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED','PACK_HASH'),
    ('SHADOW_COLD_HOST_MEMORY_RESERVE_BREACHED','OTHER'),
])
def test_successor_rejects_unpaired_failure_reason(successor,error_code,error_phase):
    root,source,archive,_=successor
    path=source/('receipt-'+ID+'.json')
    receipt=old.envelope(path,cold=True)
    receipt['error_code']=error_code
    receipt['error_phase']=error_phase
    put(path,receipt,cold=True)
    with pytest.raises(ValueError,match='COLD2_SUCCESSOR_BINDING'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED)
    assert not archive.exists()


def _capacity_failure(source):
    path = source/('receipt-'+ID+'.json')
    receipt = old.envelope(path,cold=True)
    receipt.update(epoch=new.EPOCH,error_code=new.CAPACITY_FAILURE[0],error_phase=new.CAPACITY_FAILURE[1],
                   failed_at=1792485190.2664664+5.819)
    put(path,receipt,cold=True)
    cut = source.parent/('cut-'+CUT+'.json.gz')
    value = old.envelope(cut,zipped=True)
    value['report']['computed_report']['epoch'] = new.EPOCH
    put(cut,value,zipped=True)


def _parked_history(source, *, duplicates=2):
    ident = 'd'*32
    pack = source/(ident+'.pack')
    pack.write_bytes(b'parked immutable original'*512)
    pack.chmod(0o600)
    st = pack.stat()
    manifest = {'epoch':new.EPOCH,'snapshot_id':ident,'pack':pack.name,
                'pack_bytes':st.st_size,'pack_sha256':old.sha(pack),
                'pack_identity':[st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns],
                'sealed_at':100.0,'deadline_at':130.0}
    digest = old.digest(manifest)
    failure = {'state':'FAILED','epoch':new.EPOCH,'snapshot_id':ident,
               'manifest_sha256':digest,'error_class':'ValueError',
               'error_code':'SHADOW_COLD_DEADLINE_EXPIRED_OR_CLOCK_REGRESSED',
               'error_phase':'REPORT_VERIFY','failed_at':130.01}
    queue = {'state':'FAILED','snapshot_id':ident,'manifest_sha256':digest}
    put(source/('manifest-'+ident+'.json'),manifest,cold=True)
    put(source/('receipt-'+ident+'.json'),failure,cold=True)
    record = {'schema':new.PARKING_SCHEMA,'queue':queue,'failure':failure}
    paths=[pack,source/('manifest-'+ident+'.json'),source/('receipt-'+ident+'.json')]
    for i in range(duplicates):
        path=source.parent/('cold-expired-'+str(i)*40+'.json')
        put(path,record)
        paths.append(path)
    return ident,paths


ROOTLESS_IDS={'observer':'a'*64,'dashboard':'b'*64,'shadow':'c'*64}


def rootless_admitted():
    value=admitted()
    value.update(owned_ids=ROOTLESS_IDS.copy(),critical_safety_verified=True,
                 rootless_native_fund_handoff_verified=True,no_positions=False)
    value.pop('critical_healthy')
    return value


@pytest.fixture
def capacity_successor(successor,monkeypatch):
    from rc6_shadow_runtime import cold_audit
    root,source,archive,raw=successor
    _capacity_failure(source)
    _,paths=_parked_history(source,duplicates=4)
    calls=[]
    def recover(files,*,directory,before_move,should_abort):
        assert files.lock is not None
        assert directory.read('receipt-'+ID+'.json')['error_code']==new.CAPACITY_FAILURE[0]
        assert directory.read('manifest-'+ID+'.json')['snapshot_id']==ID
        assert should_abort is None or not should_abort()
        before_move()  # The real capacity custodian revalidates each rename.
        calls.append('report_capacity_reconciled')
    monkeypatch.setattr(cold_audit,'recover_report_capacity',recover)
    return root,source,archive,raw,paths,calls


def test_rootless_capacity_archive_preserves_other_parked_bytes_and_inode(capacity_successor):
    root,source,archive,raw,paths,calls=capacity_successor
    before={path:(path.read_bytes(),path.stat().st_ino,path.stat().st_ctime_ns) for path in paths}
    active_inode=(source/(ID+'.pack')).stat().st_ino
    plan=new.rootless_plan(root)
    assert plan['failure_code']==new.CAPACITY_FAILURE[0] and plan['parked_failed_count']==1
    assert new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,
                          rootless_admission=True)['state']=='QUARANTINED_FAILED'
    assert calls==['report_capacity_reconciled']
    assert (archive/(ID+'.pack')).stat().st_ino==active_inode
    assert (archive/(ID+'.pack')).read_bytes()==raw
    assert {path:(path.read_bytes(),path.stat().st_ino,path.stat().st_ctime_ns) for path in paths}==before
    after=new.rootless_plan(root)
    assert after['archive_complete'] and not after['queue_failed']
    assert new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,
                          rootless_admission=True)['state']=='ALREADY_QUARANTINED'
    assert calls==['report_capacity_reconciled']
    assert recovery.proven_distinct_failed_successor(_original_archive(root),CUT,ID)


@pytest.mark.parametrize('stage',['report_capacity_reconciled','archive_manifest-'+ID+'.json',
    'archive_receipt-'+ID+'.json','archive_queue.json','pack_moved',
    'source_manifest-'+ID+'.json_removed','source_receipt-'+ID+'.json_removed',
    'receipt_durable','queue_removed'])
def test_rootless_capacity_crash_boundaries_resumable(capacity_successor,stage):
    root,source,archive,raw,paths,calls=capacity_successor
    before={path:path.read_bytes() for path in paths}
    def crash(at):
        if at==stage:raise RuntimeError('crash')
    with pytest.raises(RuntimeError,match='crash'):
        new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,
                       rootless_admission=True,checkpoint=crash)
    partial=new.rootless_plan(root)
    assert partial['queue_failed'] or partial['archive_complete']
    new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    assert (archive/(ID+'.pack')).read_bytes()==raw
    assert {path:path.read_bytes() for path in paths}==before
    assert new.rootless_plan(root)['archive_complete']


@pytest.mark.parametrize('corruption',['no_parking','changed_parking','changed_pack','changed_receipt',
                                     'wrong_first_receipt','late_capacity','different_phase','report_exists'])
def test_rootless_never_unblocks_unproven_failed_capacity(capacity_successor,corruption):
    root,source,archive,_,paths,calls=capacity_successor
    active_receipt=source/('receipt-'+ID+'.json')
    if corruption=='no_parking':
        for path in paths[3:]:path.unlink()
    elif corruption=='changed_parking':
        record=old.envelope(paths[-1])
        record['queue']['manifest_sha256']='0'*64
        put(paths[-1],record)
    elif corruption=='changed_pack':
        paths[0].write_bytes(b'tampered')
    elif corruption=='changed_receipt':
        receipt=old.envelope(paths[2],cold=True);receipt['failed_at']+=1
        put(paths[2],receipt,cold=True)
    elif corruption=='report_exists':
        report=source.parent/('computed-'+'a'*64+'.json.gz')
        report.write_bytes(b'exact failed output')
        report.chmod(0o600)
        sealed=old.envelope(source/('manifest-'+ID+'.json'),cold=True)['sealed_at']
        os.utime(report,(sealed+1,sealed+1))
    else:
        receipt=old.envelope(active_receipt,cold=True)
        if corruption=='wrong_first_receipt':receipt['previous_receipt']={'state':'COMPLETE'}
        elif corruption=='late_capacity':receipt['failed_at']+=30
        elif corruption=='different_phase':receipt['error_phase']='REPORT_VERIFY'
        put(active_receipt,receipt,cold=True)
    with pytest.raises((ValueError,FileNotFoundError)):
        new.rootless_plan(root)
    with pytest.raises((ValueError,FileNotFoundError)):
        new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    assert not archive.exists() and (source/'queue.json').exists() and not calls


def test_rootless_capacity_rejects_legacy_and_partial_role_admission(capacity_successor):
    root,source,archive,_,_,calls=capacity_successor
    with pytest.raises(ValueError,match='EXPECTED_OWNED_IDS'):
        new.quarantine(root,admission=admitted,expected_owned_ids=EXPECTED,rootless_admission=True)
    duplicate = dict(ROOTLESS_IDS,shadow=ROOTLESS_IDS['observer'])
    with pytest.raises(ValueError,match='EXPECTED_OWNED_IDS'):
        new.quarantine(root,admission=lambda:{**rootless_admitted(),'owned_ids':duplicate},
                       expected_owned_ids=duplicate,rootless_admission=True)
    for key,value in (('rootless_native_fund_handoff_verified',False),('critical_safety_verified',False),
                      ('owned_stopped',False),('market_closed',False),('lock_held',False),
                      ('real_orders_sent',1),('ppi_watch_accessed',True),('owned_ids',EXPECTED)):
        with pytest.raises(ValueError,match='COLD2_QUIESCENCE_REQUIRED'):
            new.quarantine(root,admission=lambda:{**rootless_admitted(),key:value},
                           expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    assert not archive.exists() and not calls and (source/'queue.json').exists()


def test_rootless_no_capacity_target_does_not_modify_complete_or_other_failed(successor):
    root,source,archive,_=successor
    with pytest.raises(ValueError,match='ROOTLESS_CAPACITY_REQUIRED'):
        new.rootless_plan(root)
    queue=old.envelope(source/'queue.json',cold=True)
    put(source/'queue.json',{**queue,'state':'COMPLETE'},cold=True)
    assert new.rootless_plan(root) is None
    assert not archive.exists()
    (source/'queue.json').unlink()
    assert new.rootless_plan(root) is None
    assert not archive.exists()


def test_rootless_archive_can_be_verified_after_current_moves_without_touching_live_state(capacity_successor):
    root,source,archive,_,_,calls=capacity_successor
    plan=new.rootless_plan(root)
    new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    current='a'*64
    put(source.parent/'CURRENT.json',{'file':'cut-'+current+'.json.gz','generation_id':current})
    put(source.parent/('cut-'+current+'.json.gz'),{'report':{'computed_report':{}},
         'status':{'real_orders_sent':0,'real_routes':'NOT_CALLED'}},zipped=True)
    put(source.parent/'status.json',{'status':'SHADOW_OBSERVING','real_orders_sent':0,'real_routes':'NOT_CALLED'})
    current_bytes=(source.parent/'CURRENT.json').read_bytes()
    assert new.rootless_plan(root) is None
    result=new.verify_rootless_custody(root,plan)
    assert result['state']=='PRESERVED' and result['receipt_sha256']==plan['receipt_sha256']
    assert (source.parent/'CURRENT.json').read_bytes()==current_bytes
    receipt_path=archive/('receipt-'+ID+'.json')
    tampered=old.envelope(receipt_path,cold=True)
    tampered['failed_at']+=1
    put(receipt_path,tampered,cold=True)
    with pytest.raises(ValueError,match='ARCHIVE_BINDING_CHANGED'):
        new.verify_rootless_custody(root,plan)


def test_rootless_writer_lock_busy_or_quota_recovery_failure_never_moves_active_pack(capacity_successor,monkeypatch):
    from rc6_shadow_runtime import cold_audit
    from rc6_shadow_runtime.persistence import EvidenceFiles
    root,source,archive,_,_,calls=capacity_successor
    plan=new.rootless_plan(root)
    with EvidenceFiles(source.parent):
        with pytest.raises(BlockingIOError):
            new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    def fail(*args,**kwargs):raise ValueError('SHADOW_CUSTODY_CAPACITY_REACHED')
    monkeypatch.setattr(cold_audit,'recover_report_capacity',fail)
    with pytest.raises(ValueError,match='SHADOW_CUSTODY_CAPACITY_REACHED'):
        new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    assert not archive.exists() and not calls and new.rootless_plan(root)==plan


def test_capacity_report_rename_rechecks_admission_before_any_pack_moves(capacity_successor,monkeypatch):
    from rc6_shadow_runtime import cold_audit
    root,source,archive,_,_,calls=capacity_successor
    state={'market_closed':True}
    def admission():return {**rootless_admitted(),'market_closed':state['market_closed']}
    def lose_gate(files,*,directory,before_move,should_abort):
        state['market_closed']=False
        before_move()
        pytest.fail('Capacity recovery must stop before first unauthorized rename')
    monkeypatch.setattr(cold_audit,'recover_report_capacity',lose_gate)
    with pytest.raises(ValueError,match='COLD2_QUIESCENCE_REQUIRED'):
        new.quarantine(root,admission=admission,expected_owned_ids=ROOTLESS_IDS,rootless_admission=True)
    assert not archive.exists() and not calls and (source/'queue.json').exists()


def test_capacity_abort_callback_is_forwarded_without_pack_archive(capacity_successor,monkeypatch):
    from rc6_shadow_runtime import cold_audit
    root,source,archive,_,_,calls=capacity_successor
    seen=[]
    def cancelled():
        seen.append('pause_market_lock_readback')
        return True
    def recover(files,*,directory,before_move,should_abort):
        if should_abort():
            raise ValueError('SHADOW_CUSTODY_CANCELLED')
        pytest.fail('A cancellation must stop before moving computed reports')
    monkeypatch.setattr(cold_audit,'recover_report_capacity',recover)
    with pytest.raises(ValueError,match='SHADOW_CUSTODY_CANCELLED'):
        new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,
                       rootless_admission=True,should_abort=cancelled)
    assert seen==['pause_market_lock_readback'] and not calls and not archive.exists()
    assert (source/'queue.json').exists()


@pytest.mark.parametrize('stage,name', [('pack_moved','manifest-'+ID+'.json'),
    ('source_manifest-'+ID+'.json_removed','receipt-'+ID+'.json'),
    ('receipt_durable','queue.json')])
def test_capacity_refuses_to_unlink_changed_metadata_after_archive_checkpoint(capacity_successor,stage,name):
    root,source,archive,_,_,calls=capacity_successor
    def change(at):
        if at==stage:
            value=old.envelope(source/name,cold=True)
            value['changed_after_custody']=True
            put(source/name,value,cold=True)
    with pytest.raises(ValueError,match='COLD2_SUCCESSOR_METADATA_CHANGED'):
        new.quarantine(root,admission=rootless_admitted,expected_owned_ids=ROOTLESS_IDS,
                       rootless_admission=True,checkpoint=change)
    assert (source/name).exists() and (source/'queue.json').exists() and (archive/(ID+'.pack')).exists()

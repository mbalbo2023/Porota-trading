"""Hermetic rehearsal; fixtures are NOT GitHub or security authority."""
from copy import deepcopy

import pytest

from scripts import rc6_legacy_workflow_freeze as f
from scripts import rc6_legacy_workflow_freeze_actions as a
from test_rc6_legacy_workflow_freeze import fixture, sha


def setup(*, alter=None, **faults):
    p, approval, authority, before, _, after, _ = fixture()
    if alter:
        alter(p, approval, authority, before, after)
        approval['catalog_before_sha256'] = f.canonical_digest(before)
        authority['approval_sha256'] = f.canonical_digest(approval)
    binding = a.fixture_control_binding(approval, authority)
    control = {'schema':a.CONTROL_SCHEMA, 'mode':a.FIXTURE_MODE, 'binding':binding,
               'observed_at_utc':'2026-12-27T22:08:00Z'}
    transport = a.FixtureFreezeTransport(p,before,after,control,**faults)
    return p,approval,authority,before,transport,control


def run(setup_args, **overrides):
    p,approval,authority,before,transport,control=setup_args
    args={'mode':a.FIXTURE_MODE, 'expected_approval_sha256':f.canonical_digest(approval),
          'expected_authority_sha256':f.canonical_digest(authority),
          'expected_control_binding_sha256':f.canonical_digest(control['binding'])}
    args.update(overrides)
    return a.rehearse(p,approval,authority,before,transport,**args)


def assert_no_authority(result):
    assert result['mode']==a.FIXTURE_MODE and result['actual_remote_operations']==0
    for key in ('external_authority_authenticated','legacy_routes_frozen','mutation_authority','automatic_go',
                'release_authority','runtime_authority'):
        assert result[key] is False


def test_exact_full_sequence_is_simulated_hold_only():
    args=setup();p,_,_,_,transport,_=args
    result=run(args)
    assert_no_authority(result)
    assert result['state']=='REHEARSAL_SEQUENCE_MATCHED_HOLD'
    ids=[r['id'] for r in p['targets']]
    assert result['simulated_disable_attempt_ids']==ids==list(transport.disable_calls)
    assert [r['id'] for r in result['simulated_events']]==ids
    # The synthetic chronology models a GET, a single disable, a GET for each ID.
    for wid in ids:
        assert [x for x in transport.calls if len(x)==2 and x[1]==wid]==[('GET_WORKFLOW',wid),('DISABLE_FIXTURE_ID',wid),('GET_WORKFLOW',wid)]


def test_unsupported_adapter_and_missing_protected_inputs_never_mutate_fixture():
    args=setup();p,approval,authority,before,transport,control=args
    for changed in ({'mode':None},{'expected_approval_sha256':None},{'expected_authority_sha256':'0'*64},
                    {'expected_control_binding_sha256':None}):
        result=run(args,**changed);assert_no_authority(result)
        assert result['state']=='REHEARSAL_BLOCKED_HOLD' and not transport.disable_calls and not transport.calls
    class UntrustedAdapter:
        def __getattribute__(self,name):
            raise AssertionError('arbitrary transport must not be invoked')
    result=a.rehearse(p,approval,authority,before,UntrustedAdapter(),mode=a.FIXTURE_MODE,
         expected_approval_sha256=f.canonical_digest(approval),expected_authority_sha256=f.canonical_digest(authority),
         expected_control_binding_sha256=f.canonical_digest(control['binding']))
    assert_no_authority(result); assert result['state']=='REHEARSAL_BLOCKED_HOLD'


def test_resealed_precondition_missing_admin_evidence_no_calls():
    def alter(p,approval,authority,before,after):
        authority['observations'].pop('admin_freeze_new_routes_and_reenable_authority')
    args=setup(alter=alter)
    assert run(args)['state']=='REHEARSAL_BLOCKED_HOLD'
    assert not args[4].disable_calls and not args[4].calls


@pytest.mark.parametrize('key,value',[('main_sha','d'*40),('owner_lease_comment',111),('protected_main',False),
                                     ('authority_sha256','f'*64),('refs_coverage_sha256','e'*64),('admin_freeze_sha256','e'*64),
                                     ('run_attempt',2),('job_id',111),('approval_sha256','f'*64)])
def test_control_binding_drift_stops_before_first_disable(key,value):
    normal=setup();control=deepcopy(normal[5]);control['binding'][key]=value
    args=setup(control_overrides={1:control})
    result=run(args);assert_no_authority(result)
    assert result['state']=='REHEARSAL_BLOCKED_HOLD' and not args[4].disable_calls


def test_stale_approval_and_live_catalog_drift_stop_before_first_disable():
    normal=setup();control=deepcopy(normal[5]);control['observed_at_utc']='2026-12-27T22:16:00Z'
    args=setup(control_overrides={1:control})
    assert run(args)['state']=='REHEARSAL_BLOCKED_HOLD' and not args[4].disable_calls
    cat=deepcopy(normal[3]);cat['catalog_evidence_sha256']=sha('different catalog')
    args=setup(catalog_overrides={1:cat})
    assert run(args)['state']=='REHEARSAL_BLOCKED_HOLD' and not args[4].disable_calls


def test_route_404_reassigned_path_or_unexpected_state_stop_before_put():
    wid=fixture()[0]['targets'][0]['id']
    for row in (None, {'id':wid,'path':'.github/workflows/unknown.yml','state':'active'},
                {'id':wid,'path':fixture()[0]['targets'][0]['path'],'state':'deleted'}):
        args=setup(workflow_overrides={(wid,1):row})
        result=run(args);assert_no_authority(result)
        assert result['state']=='REHEARSAL_BLOCKED_HOLD' and not args[4].disable_calls


def test_http_denial_or_wrong_readback_stops_partial_no_retry():
    ids=[r['id'] for r in fixture()[0]['targets']];first,second=ids[:2]
    for faults in ({'disable_status':{second:403}}, {'workflow_overrides':{(second,2):None}}):
        args=setup(**faults);result=run(args);assert_no_authority(result)
        assert result['state']=='REHEARSAL_PARTIAL_HOLD'
        assert list(args[4].disable_calls)==[first,second]
        assert [r['id'] for r in result['simulated_events']]==[first]


def test_lease_drift_after_simulated_put_stops_partial_without_rollback():
    normal=setup();control=deepcopy(normal[5]);control['binding']['owner_lease_comment']=111
    # One initial control check, then per-target pre and post checks.
    args=setup(control_overrides={3:control});result=run(args);assert_no_authority(result)
    assert result['state']=='REHEARSAL_PARTIAL_HOLD' and len(args[4].disable_calls)==1
    assert not result['simulated_events']


def test_already_inactive_targets_never_receive_simulated_put():
    def alter(p,approval,authority,before,after):
        ids=[r['id'] for r in p['targets']][:2]
        for wid,state in zip(ids,('deleted','disabled_manually')):
            for snapshot in (before,after):
                next(row for row in snapshot['workflows'] if row['id']==wid)['state']=state
    args=setup(alter=alter);result=run(args);assert_no_authority(result)
    assert result['state']=='REHEARSAL_SEQUENCE_MATCHED_HOLD'
    assert len(args[4].disable_calls)==60
    assert all(r['operation']=='OBSERVE_ALREADY_INACTIVE' and r['http_status'] is None for r in result['simulated_events'][:2])


@pytest.mark.parametrize('drift',['busy_target','busy_inactive','unknown_path','non_target_changed','run_count_drift','stale_refs'])
def test_complete_simulated_disables_still_hold_when_post_observation_is_unproved(drift):
    before,after=fixture()[3],fixture()[5]
    if drift=='busy_target':
        next(r for r in after['workflows'] if r['route']=='TARGET_LEGACY')['noncompleted']['queued']=1
        after['repository_noncompleted']['queued']=1
    elif drift=='busy_inactive':
        next(r for r in after['workflows'] if r['route']=='INACTIVE_VERIFIED')['noncompleted']['in_progress']=1
        after['repository_noncompleted']['in_progress']+=1
    elif drift=='unknown_path': after['unknown_paths']=['.github/workflows/unknown.yml']
    elif drift=='non_target_changed': next(r for r in after['workflows'] if r['route']=='OFFHOST_VERIFIED')['state']='disabled_manually'
    elif drift=='run_count_drift': after['repository_noncompleted']['waiting']=1
    elif drift=='stale_refs': after['refs_evidence_sha256']=before['refs_evidence_sha256']
    args=setup(catalog_overrides={2:after});result=run(args);assert_no_authority(result)
    assert result['state']=='REHEARSAL_PARTIAL_HOLD' and len(args[4].disable_calls)==62


def test_fixture_rejects_non_data_callback_objects_without_invoking_them():
    seen=[]
    class CallbackLike:
        def __deepcopy__(self,memo):
            seen.append('called')
            return 'fake'
    normal=setup();p,_,_,before,_,control=normal
    with pytest.raises(a.RehearsalHold):
        a.FixtureFreezeTransport(p,before,fixture()[5],control,control_overrides={1:CallbackLike()})
    assert not seen

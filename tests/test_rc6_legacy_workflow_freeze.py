"""RC6 source-only exact freeze contract; synthetic independent anchors, no API."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import pytest

from scripts import rc6_legacy_workflow_freeze as f

ROOT = Path(__file__).resolve().parents[1]

def sha(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def fixture():
    plan = json.loads((ROOT/f.PLAN_PATH).read_bytes())
    targets = {r['id'] for r in plan['targets']}
    rows=[]
    for row in plan['targets']+plan['preserve']+plan['non_target_catalog_floor']:
        wid=row['id'];state=row['observed_state']
        rows.append({'id':wid,'path':row['path'],'state':state,'route':
                     'TARGET_LEGACY' if wid in targets else 'OFFHOST_VERIFIED' if state=='active' else 'INACTIVE_VERIFIED',
                     'classification_evidence_sha256':sha('classification'+str(wid)),
                     'noncompleted':dict.fromkeys(f.RUN_STATES,0)})
    # Synthetic future offhost freeze workflow: never a target; its own active
    # job is accounted for in the repository run count, not a guest session.
    rows.append({'id':999999999,'path':f.WORKFLOW_PATH,'state':'active','route':'OFFHOST_VERIFIED',
                 'classification_evidence_sha256':sha('freeze route source'),'noncompleted':{**dict.fromkeys(f.RUN_STATES,0),'in_progress':1}})
    rows.sort(key=lambda r:r['id'])
    before={'schema':f.CATALOG_SCHEMA,'repository':f.REPOSITORY,'main_sha':'a'*40,'main_tree_sha':'b'*40,
            'observed_at_utc':'2026-12-27T22:00:00Z','catalog_complete':True,'all_eligible_refs_classified':True,
            'catalog_evidence_sha256':sha('catalog pages'),'refs_evidence_sha256':sha('refs pages'),
            'workflow_count':len(rows),'workflows':rows,'unknown_paths':[],
            'historical_path_resolutions':[{'path':p,'resolution':'ABSENT_FROM_ELIGIBLE_REFS_AND_CATALOG','workflow_id':None,
                                           'evidence_sha256':sha('resolution'+p)} for p in plan['unresolved_historical_paths']],
            'repository_noncompleted':{**dict.fromkeys(f.RUN_STATES,0),'in_progress':1}}
    approval={'schema':f.APPROVAL_SCHEMA,'repository':f.REPOSITORY,'proposal_sha256':f.canonical_digest(plan),
              'owner_issue':980,'owner_id':151845499,'owner_lease_comment':321,'owner_approval_comment':654,
              'operation':'DISABLE_EXACT_APPROVED_IDS_ONLY','approved_target_ids':sorted(targets),
              'main_sha':'a'*40,'main_tree_sha':'b'*40,'workflow_path':f.WORKFLOW_PATH,
              'workflow_sha256':sha('workflow'),'workflow_id':999999999,'run_id':987,'run_attempt':1,'job_id':876,
              'catalog_before_sha256':f.canonical_digest(before),'mutex_group':'rc6-unified-paper-deploy','cancel_in_progress':False,
              'issued_at_utc':'2026-12-27T22:00:01Z','expires_at_utc':'2026-12-27T22:15:01Z'}
    independent={'schema':f.AUTHORITY_SCHEMA,'approval_sha256':f.canonical_digest(approval),
                 'observed_at_utc':'2026-12-27T22:00:05Z','observations':{k:sha('authority'+k) for k in f.EXTERNAL_PREREQUISITES}}
    after=deepcopy(before);after['observed_at_utc']='2026-12-27T22:10:01Z'
    after['catalog_evidence_sha256']=sha('fresh catalog pages');after['refs_evidence_sha256']=sha('fresh refs pages')
    events=[]
    for row in after['workflows']:
        if row['id'] in targets:
            events.append({'id':row['id'],'path':row['path'],'before':'active','operation':'DISABLE_WORKFLOW_ID',
                           'http_status':204,'after':'disabled_manually','observed_at_utc':'2026-12-27T22:08:00Z',
                           'evidence_sha256':sha('transition'+str(row['id']))})
            row['state']='disabled_manually'
    final_anchor={'schema':f.FINAL_SCHEMA,'approval_sha256':f.canonical_digest(approval),
                  'authority_sha256':f.canonical_digest(independent),'catalog_after_sha256':f.canonical_digest(after),
                  'events_sha256':f.canonical_digest(events),'observed_at_utc':'2026-12-27T22:10:02Z',
                  'observations':{k:sha('final'+k) for k in f.EXTERNAL_FINAL}}
    return plan,approval,independent,before,events,after,final_anchor


def verify(args,*,reseal=False):
    plan,approval,independent,before,events,after,final_anchor=args
    if reseal:
        # Simulate individually authenticated *bytes*, not authenticated claims.
        approval['catalog_before_sha256']=f.canonical_digest(before)
        independent['approval_sha256']=f.canonical_digest(approval)
        final_anchor.update(approval_sha256=f.canonical_digest(approval),authority_sha256=f.canonical_digest(independent),
                            catalog_after_sha256=f.canonical_digest(after),events_sha256=f.canonical_digest(events))
    return f.verify_freeze_observation(plan,approval,independent,before,events,after,final_anchor,
                 expected_approval_sha256=f.canonical_digest(approval),expected_authority_sha256=f.canonical_digest(independent),
                 expected_final_anchor_sha256=f.canonical_digest(final_anchor),as_of_utc='2026-12-27T22:11:00Z')


def test_exact_observation_plan_and_structural_match_never_grant_authority():
    args=fixture(); p=args[0]
    assert f.canonical_digest(p)==f.PROPOSAL_SHA256
    assert len(p['targets'])==62 and len(p['non_target_catalog_floor'])==131 and len(p['preserve'])==4
    assert len([r for r in p['targets'] if r['live_push_ref']])==11
    result=verify(args)
    assert result['state']=='FREEZE_OBSERVATION_MATCH_ONLY_HOLD' and result['matched_target_transitions']==62
    for key in ('automatic_go','mutation_authority','release_authority','runtime_authority','external_authority_authenticated','legacy_routes_frozen'):
        assert result[key] is False
    assert result['prior_host_sessions']=='NO_VERIFICADO'


@pytest.mark.parametrize('mutation', ['extra_target','remove_target','target_path','unknown_path','workflow_404','catalog_incomplete',
    'missing_known_floor','unknown_active','non_target_changed','non_target_route','new_catalog_id','missing_resolution','bad_resolution',
    'partial_sequence','bad_http','enable','cancel','bad_transition_id','not_disabled','busy_target','run_count_mismatch',
    'old_snapshot','missing_authority','missing_final','scope_comment_only','lease_scope_comment_only','different_mutex','rereun','stale_approval',
    'same_catalog_witness','same_ref_witness','duplicate_classification','duplicate_transition_proof','busy_inactive_non_target'])
def test_resealed_unsafe_observation_still_fails_closed(mutation):
    p,a,i,b,e,z,w=args=fixture(); row=next(r for r in z['workflows'] if r['route']=='TARGET_LEGACY')
    if mutation=='extra_target': a['approved_target_ids'].append(999999999)
    elif mutation=='remove_target': a['approved_target_ids'].pop()
    elif mutation=='target_path': row['path']='.github/workflows/wrong.yml'
    elif mutation=='unknown_path': b['unknown_paths']=['.github/workflows/unknown.yml']
    elif mutation=='workflow_404': b['workflows'][0]['state']='404'
    elif mutation=='catalog_incomplete': b['catalog_complete']=False
    elif mutation=='missing_known_floor':
        b['workflows']=[r for r in b['workflows'] if r['id']!=p['non_target_catalog_floor'][0]['id']];b['workflow_count']-=1
    elif mutation=='unknown_active':
        b['workflows'].append({'id':999999998,'path':'.github/workflows/unknown.yml','state':'active','route':'UNKNOWN',
                               'classification_evidence_sha256':sha('unknown'),'noncompleted':dict.fromkeys(f.RUN_STATES,0)})
        b['workflows'].sort(key=lambda r:r['id']);b['workflow_count']+=1
    elif mutation=='non_target_changed': next(r for r in z['workflows'] if r['route']=='OFFHOST_VERIFIED')['state']='disabled_manually'
    elif mutation=='non_target_route': next(r for r in z['workflows'] if r['route']=='OFFHOST_VERIFIED')['route']='UNKNOWN'
    elif mutation=='new_catalog_id': z['workflows'].append({**z['workflows'][-1],'id':9999999999,'path':'.github/workflows/new.yml','classification_evidence_sha256':sha('new')});z['workflow_count']+=1
    elif mutation=='missing_resolution': b['historical_path_resolutions'].pop()
    elif mutation=='bad_resolution': b['historical_path_resolutions'][0]['resolution']='HTTP_404'
    elif mutation=='partial_sequence': e.pop()
    elif mutation=='bad_http': e[0]['http_status']=403
    elif mutation=='enable': e[0]['operation']='ENABLE_WORKFLOW_ID'
    elif mutation=='cancel': e[0]['operation']='CANCEL_RUN'
    elif mutation=='bad_transition_id': e[0]['id']=9999999999
    elif mutation=='not_disabled': row['state']='active'
    elif mutation=='busy_target': row['noncompleted']['queued']=1;z['repository_noncompleted']['queued']=1
    elif mutation=='busy_inactive_non_target':
        inactive=next(r for r in z['workflows'] if r['route']=='INACTIVE_VERIFIED');inactive['noncompleted']['in_progress']=1
        z['repository_noncompleted']['in_progress']+=1
    elif mutation=='run_count_mismatch': z['repository_noncompleted']['waiting']=1
    elif mutation=='old_snapshot': z['observed_at_utc']='2026-12-27T22:00:00Z'
    elif mutation=='missing_authority': i['observations'].pop(next(iter(f.EXTERNAL_PREREQUISITES)))
    elif mutation=='missing_final': w['observations'].pop(next(iter(f.EXTERNAL_FINAL)))
    elif mutation=='scope_comment_only': a['owner_approval_comment']=p['source_scope_comment']
    elif mutation=='lease_scope_comment_only': a['owner_lease_comment']=p['source_scope_comment']
    elif mutation=='different_mutex': a['mutex_group']='other'
    elif mutation=='rereun': a['run_attempt']=2
    elif mutation=='stale_approval': a['expires_at_utc']='2026-12-27T22:05:01Z'
    elif mutation=='same_catalog_witness': z['catalog_evidence_sha256']=b['catalog_evidence_sha256']
    elif mutation=='same_ref_witness': z['refs_evidence_sha256']=b['refs_evidence_sha256']
    elif mutation=='duplicate_classification': z['workflows'][1]['classification_evidence_sha256']=z['workflows'][0]['classification_evidence_sha256']
    elif mutation=='duplicate_transition_proof': e[1]['evidence_sha256']=e[0]['evidence_sha256']
    with pytest.raises(f.FreezeHold): verify(args,reseal=True)


def test_pre_disabled_or_deleted_target_is_observation_not_put():
    p,a,i,b,e,z,w=args=fixture()
    for idx,state in enumerate(('disabled_manually','deleted')):
        event=e[idx];wid=event['id'];event.update(before=state,after=state,operation='OBSERVE_ALREADY_INACTIVE',http_status=None)
        next(r for r in b['workflows'] if r['id']==wid)['state']=state
        next(r for r in z['workflows'] if r['id']==wid)['state']=state
    assert verify(args,reseal=True)['matched_target_transitions']==62
    args=fixture();p,a,i,b,e,z,w=args
    next(r for r in b['workflows'] if r['id']==e[0]['id'])['state']='disabled_manually'
    with pytest.raises(f.FreezeHold): verify(args,reseal=True)


def test_external_pins_are_required_and_plan_cannot_self_expand():
    args=fixture();p,a,i,b,e,z,w=args
    with pytest.raises(f.FreezeHold):
        f.verify_freeze_observation(*args,expected_approval_sha256='0'*64,expected_authority_sha256=f.canonical_digest(i),
             expected_final_anchor_sha256=f.canonical_digest(w),as_of_utc='2026-12-27T22:11:00Z')
    p['targets'][0]['path']='.github/workflows/reassigned.yml'
    with pytest.raises(f.FreezeHold): verify(args,reseal=True)

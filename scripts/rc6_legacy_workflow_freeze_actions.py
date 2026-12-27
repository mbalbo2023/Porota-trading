"""Hermetic rehearsal of the proposed exact legacy Actions-disable sequence.

No adapter, network client, token, environment, CLI, workflow dispatch or real
mutation path exists. The ONLY accepted transport is the concrete in-memory
fixture below (not a protocol, subclass, callback or arbitrary injected client).
Synthetic approval/control pins exercise the order/validation of a future
reviewed runner; they do NOT authenticate external admin/owner evidence.
A future actual runner needs separately verified authority and protected main
workflow; this module is never that authority or a release/runtime gate.
"""
from __future__ import annotations

from scripts import rc6_legacy_workflow_freeze as f

FIXTURE_MODE = 'SYNTHETIC_FIXTURE_ONLY'
CONTROL_SCHEMA = 'rc6.legacy-workflow-freeze.fixture-control.v1'
RESULT_SCHEMA = 'rc6.legacy-workflow-freeze.rehearsal.v1'


class RehearsalHold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise RehearsalHold(reason)


def _fixture_copy(value):
    # Accept only plain data; deepcopy on an arbitrary object may execute
    # __deepcopy__ or pickle hooks. The rehearsal has no adapter/callback path.
    kind=type(value)
    if kind is dict:
        result={}
        for key,row in value.items():
            require(type(key) in (str,int) or (type(key) is tuple and all(type(k) is int for k in key)),
                    'FIXTURE_NON_DATA')
            result[key]=_fixture_copy(row)
        return result
    if kind is tuple:
        return tuple(_fixture_copy(row) for row in value)
    if kind is list:
        return [_fixture_copy(row) for row in value]
    require(kind in (bool,int,str,type(None)), 'FIXTURE_NON_DATA')
    return value


def fixture_control_binding(approval, authority):
    """Build synthetic runner/lease/protection binding; never external authentication."""
    observations = authority.get('observations', {})
    return {
        'repository':f.REPOSITORY, 'event':'workflow_dispatch', 'ref':'refs/heads/main',
        'protected_main':True, 'runner_environment':'github-hosted', 'actor_id':151845499,
        'triggering_actor_id':151845499, 'owner_association':'OWNER',
        'proposal_sha256':approval.get('proposal_sha256'), 'main_sha':approval.get('main_sha'),
        'main_tree_sha':approval.get('main_tree_sha'), 'workflow_path':approval.get('workflow_path'),
        'workflow_sha256':approval.get('workflow_sha256'), 'workflow_id':approval.get('workflow_id'),
        'run_id':approval.get('run_id'), 'run_attempt':approval.get('run_attempt'), 'job_id':approval.get('job_id'),
        'owner_lease_comment':approval.get('owner_lease_comment'), 'owner_approval_comment':approval.get('owner_approval_comment'),
        'mutex_group':approval.get('mutex_group'), 'cancel_in_progress':approval.get('cancel_in_progress'),
        'approval_sha256':f.canonical_digest(approval), 'authority_sha256':f.canonical_digest(authority),
        'lease_evidence_sha256':observations.get('owner_current_exclusive_lease'),
        'admin_freeze_sha256':observations.get('admin_freeze_new_routes_and_reenable_authority'),
        'refs_coverage_sha256':observations.get('all_eligible_ref_source_and_catalog_coverage'),
        'mutex_evidence_sha256':observations.get('global_mutex_active_no_concurrent_deployment'),
        'token_policy_evidence_sha256':observations.get('ephemeral_actions_write_requested_and_repo_policy_checked'),
    }


class FixtureFreezeTransport:
    """Memory-only GET/disable/GET model with explicit deterministic faults.

    No callbacks, URLs, tokens or operator commands. `disable` can change only
    in-memory state of exact proposal target IDs. The post snapshot represents
    a *simulated* complete catalog/run/refs observation, not actual pagination
    or GitHub evidence. Test faults can alter a response but never invoke IO.
    """
    __slots__ = ('_targets','_before','_after','_control','_rows','_control_overrides',
                 '_workflow_overrides','_disable_status','_catalog_overrides','_calls','_disable_calls',
                 '_control_reads','_route_reads','_catalog_reads')

    def __init__(self, proposal, before, after, control, *, control_overrides=None,
                 workflow_overrides=None, disable_status=None, catalog_overrides=None):
        targets,_,_ = f.check_proposal(_fixture_copy(proposal))
        self._targets = targets
        self._before,self._after,self._control = _fixture_copy((before,after,control))
        self._rows = {r['id']:_fixture_copy(r) for r in before['workflows']}
        self._control_overrides = _fixture_copy({} if control_overrides is None else control_overrides)
        self._workflow_overrides = _fixture_copy({} if workflow_overrides is None else workflow_overrides)
        self._disable_status = _fixture_copy({} if disable_status is None else disable_status)
        self._catalog_overrides = _fixture_copy({} if catalog_overrides is None else catalog_overrides)
        self._calls,self._disable_calls = [],[]
        self._control_reads,self._catalog_reads,self._route_reads = 0,0,{}

    @property
    def calls(self):
        return tuple(self._calls)

    @property
    def disable_calls(self):
        return tuple(self._disable_calls)

    def get_control(self):
        self._calls.append(('GET_CONTROL',));self._control_reads += 1
        frame=_fixture_copy(self._control)
        if self._catalog_reads >= 2:
            frame['observed_at_utc']=self._after['observed_at_utc']
        return _fixture_copy(self._control_overrides.get(self._control_reads,frame))

    def get_catalog(self):
        self._calls.append(('GET_CATALOG',));self._catalog_reads += 1
        frame=_fixture_copy(self._before if self._catalog_reads==1 else self._after)
        # The synthetic catalogue after the sequence reflects the actual fake
        # states, not a pre-written successful disable acknowledgment.
        for row in frame['workflows']:
            if row['id'] in self._rows:
                row['state']=self._rows[row['id']]['state']
        return _fixture_copy(self._catalog_overrides.get(self._catalog_reads,frame))

    def get_workflow(self, wid):
        self._calls.append(('GET_WORKFLOW',wid))
        self._route_reads[wid]=self._route_reads.get(wid,0)+1
        row=self._rows.get(wid)
        get=None if row is None else {key:row[key] for key in ('id','path','state')}
        return _fixture_copy(self._workflow_overrides.get((wid,self._route_reads[wid]),get))

    def disable(self, wid):
        require(type(wid) is int and wid in self._targets, 'FIXTURE_TARGET_NOT_APPROVED')
        row=self._rows.get(wid)
        require(row is not None and row['path']==self._targets[wid] and row['state']=='active', 'FIXTURE_TARGET_DRIFT')
        self._calls.append(('DISABLE_FIXTURE_ID',wid));self._disable_calls.append(wid)
        status=self._disable_status.get(wid,204)
        if type(status) is int and status==204:
            row['state']='disabled_manually'
        return status


def _checkpoint(transport, binding, binding_pin, previous, earliest, expires):
    frame=transport.get_control()
    f.exact(frame, {'schema','mode','binding','observed_at_utc'})
    require(frame['schema']==CONTROL_SCHEMA and frame['mode']==FIXTURE_MODE, 'FIXTURE_CONTROL_SCHEMA')
    f.pinned(frame['binding'],binding_pin,'FIXTURE_CONTROL_PIN')
    require(f.canonical_digest(frame['binding'])==f.canonical_digest(binding), 'FIXTURE_CONTROL_DRIFT')
    observed=f.timestamp(frame['observed_at_utc'])
    require(earliest <= observed < expires and (previous is None or previous <= observed), 'FIXTURE_CONTROL_EXPIRED_OR_DRIFT')
    return observed


def _route(transport, wid, path, state):
    row=transport.get_workflow(wid)
    f.exact(row, {'id','path','state'})
    require(type(row['id']) is int and row['id']==wid and row['path']==path and row['state']==state, 'FIXTURE_ROUTE_DRIFT')


def _result(attempts, events, *, matched=False, reason=None):
    return {'schema':RESULT_SCHEMA,'mode':FIXTURE_MODE,'state':('REHEARSAL_SEQUENCE_MATCHED_HOLD' if matched else
                'REHEARSAL_PARTIAL_HOLD' if attempts or events else 'REHEARSAL_BLOCKED_HOLD'),
            'reason':reason,'simulated_disable_attempt_ids':list(attempts),'simulated_events':_fixture_copy(events),
            'actual_remote_operations':0,'external_authority_authenticated':False,'legacy_routes_frozen':False,
            'mutation_authority':False,'automatic_go':False,'release_authority':False,'runtime_authority':False,
            'prior_host_sessions':'NO_VERIFICADO','credential_custody':'NO_VERIFICADO'}


def rehearse(proposal, approval, authority, before, transport, *, mode=None,
             expected_approval_sha256=None, expected_authority_sha256=None, expected_control_binding_sha256=None):
    """Model future sequencing, with only synthetic data and memory mutations.

    Reject arbitrary transports/subclasses before accessing them. A separate
    independently authenticated admin evidence adapter does not exist here;
    no valid invocation can perform a real REST operation. Full rehearsal
    remains HOLD, never an independent final anchor or operational receipt.
    """
    attempts,events=[],[]
    try:
        require(type(mode) is str and mode==FIXTURE_MODE and type(transport) is FixtureFreezeTransport, 'FIXTURE_ONLY_REQUIRED')
        require(not transport.calls, 'FIXTURE_NOT_FRESH')
        proposal,approval,authority,before=_fixture_copy((proposal,approval,authority,before))
        require(all(type(value) is str for value in (expected_approval_sha256,expected_authority_sha256,expected_control_binding_sha256)), 'FIXTURE_PIN_MISSING')
        targets,preserve,floor=f.check_proposal(proposal)
        issued,expires=f.check_approval(proposal,approval,targets,expected_approval_sha256)
        auth_at=f.check_authority(expected_approval_sha256,authority,expected_authority_sha256,issued,expires)
        unresolved=proposal['unresolved_historical_paths']
        pre,pre_at=f.check_catalog(before,approval,targets,preserve,floor,unresolved)
        f.pinned(before,approval['catalog_before_sha256'],'BEFORE_CATALOG_PIN')
        require(pre_at<=issued and (issued-pre_at).total_seconds()<=f.MAX_BEFORE_AGE_SECONDS, 'FIXTURE_BEFORE_CATALOG_TIME')
        binding=fixture_control_binding(approval,authority)
        f.pinned(binding,expected_control_binding_sha256,'FIXTURE_CONTROL_PIN')
        last=_checkpoint(transport,binding,expected_control_binding_sha256,None,auth_at,expires)
        current=transport.get_catalog()
        f.check_catalog(current,approval,targets,preserve,floor,unresolved)
        f.pinned(current,approval['catalog_before_sha256'],'FIXTURE_BEFORE_CATALOG_DRIFT')
        for wid,path in sorted(targets.items()):
            last=_checkpoint(transport,binding,expected_control_binding_sha256,last,auth_at,expires)
            state=pre[wid]['state']
            _route(transport,wid,path,state)
            if state=='active':
                attempts.append(wid)
                status=transport.disable(wid)
                require(type(status) is int and status==204, 'FIXTURE_DISABLE_REFUSED')
                final,operation='disabled_manually','DISABLE_WORKFLOW_ID'
            else:
                require(state in {'deleted','disabled_manually'}, 'FIXTURE_TARGET_STATE')
                status,final,operation=None,state,'OBSERVE_ALREADY_INACTIVE'
            _route(transport,wid,path,final)
            last=_checkpoint(transport,binding,expected_control_binding_sha256,last,auth_at,expires)
            observed={'id':wid,'path':path,'before':state,'operation':operation,'http_status':status,'after':final,
                      'observed_at_utc':last.strftime('%Y-%m-%dT%H:%M:%SZ')}
            events.append({**observed,'evidence_sha256':f.canonical_digest({'mode':FIXTURE_MODE,'observation':observed})})
        after=transport.get_catalog()
        post,post_at=f.check_catalog(after,approval,targets,preserve,floor,unresolved)
        last=_checkpoint(transport,binding,expected_control_binding_sha256,last,auth_at,expires)
        require(auth_at<post_at<=last<expires, 'FIXTURE_POST_CATALOG_TIME')
        require(before['catalog_evidence_sha256']!=after['catalog_evidence_sha256'] and
                before['refs_evidence_sha256']!=after['refs_evidence_sha256'], 'FIXTURE_STALE_POST_OBSERVATION')
        require(set(pre)==set(post) and all(pre[k]['path']==post[k]['path'] and pre[k]['route']==post[k]['route'] for k in pre),
                'FIXTURE_CATALOG_DRIFT')
        require(all(pre[k]['state']==post[k]['state'] for k in pre if k not in targets), 'FIXTURE_NON_TARGET_MUTATION')
        f.verify_events(events,pre,post,targets,auth_at,post_at)
        require(all(all(v==0 for v in r['noncompleted'].values()) for r in post.values() if r['state'] in f.INACTIVE),
                'FIXTURE_INACTIVE_RUNS_NOT_QUIESCENT')
        return _result(attempts,events,matched=True)
    except RehearsalHold as exc:
        # All RehearsalHold messages originate from fixed codes above.
        return _result(attempts,events,reason=str(exc))
    except Exception:
        # No arbitrary exception text, fixture data, pins or runtime secrets.
        return _result(attempts,events,reason='FIXTURE_EVIDENCE_REJECTED')

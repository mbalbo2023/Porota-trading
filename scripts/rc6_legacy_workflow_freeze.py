"""Offline exact legacy workflow freeze *observation* contract (always HOLD).

No HTTP client, CLI, token, action dispatch, cancellation, enable, secret or
host operation. This verifies a proposed disable-ID sequence only against
separately obtained, independently authenticated external approval and before/
after metadata. Matching data do not authenticate their origin: the caller
must obtain the three expected digest pins independently, never from candidate
assertions, a workflow's self-attestation or its own supplied receipt bytes.
No result is guest/session/credential evidence or authority to mutate/release.
"""
from __future__ import annotations

import re

from scripts import rc6_host_credential_rotation as rotation
from scripts.rc6_rotation_metadata_observer import RUN_STATES, WORKFLOW_STATES

PLAN_PATH = 'ops/policy/rc6-legacy-workflow-freeze-plan-v1.json'
PROPOSAL_SHA256 = 'a2693346c8001fbeb94f6f8fd842db0ef9022f83a5fbcb80459301a19859d523'
REPOSITORY = rotation.REPO
WORKFLOW_PATH = '.github/workflows/rc6-security-legacy-workflow-freeze.yml'  # absent; future reviewed source only
APPROVAL_SCHEMA = 'rc6.legacy-workflow-freeze.approval.v1'
AUTHORITY_SCHEMA = 'rc6.legacy-workflow-freeze.external-authority.v1'
CATALOG_SCHEMA = 'rc6.legacy-workflow-freeze.catalog-observation.v1'
FINAL_SCHEMA = 'rc6.legacy-workflow-freeze.external-final-anchor.v1'
EXTERNAL_PREREQUISITES = frozenset({
    'owner_current_exclusive_lease', 'owner_exact_disable_scope_approval',
    'protected_main_no_bypass', 'exact_workflow_bytes_and_action_run_identity',
    'global_mutex_active_no_concurrent_deployment', 'all_eligible_ref_source_and_catalog_coverage',
    'admin_freeze_new_routes_and_reenable_authority', 'non_target_active_routes_and_noncompleted_attempt_sources_verified_offhost',
    'ephemeral_actions_write_requested_and_repo_policy_checked',
})
EXTERNAL_FINAL = frozenset({
    'independent_transition_requests_and_responses', 'current_main_lease_mutex_and_admin_freeze_rechecked',
    'independent_complete_catalog_and_ref_coverage_rechecked',
    'independent_terminal_run_counts_and_noncompleted_offhost_attempt_sources_rechecked',
})
MAX_CATALOG = 5000
MAX_APPROVAL_SECONDS = 900
MAX_BEFORE_AGE_SECONDS = 120
INACTIVE = WORKFLOW_STATES - {'active'}
canonical_digest = rotation.canonical_digest


class FreezeHold(ValueError):
    """A fixed refusal, no attacker-controlled or secret material in messages."""


def require(ok, code):
    if not ok:
        raise FreezeHold('LEGACY_WORKFLOW_FREEZE_' + code)


def exact(row, fields):
    require(type(row) is dict and set(row) == set(fields), 'SCHEMA')


def positive(value):
    return rotation.positive(value)


def digest(value):
    return rotation.hex_digest(value)


def timestamp(value):
    return rotation.timestamp(value)


def pinned(row, expected, code):
    require(digest(expected) and canonical_digest(row) == expected, code)


def workflow_path(value):
    return type(value) is str and bool(re.fullmatch(r'\.github/workflows/[a-zA-Z0-9_.-]{1,180}\.ya?ml', value))


def check_proposal(proposal):
    # The compact catalog floor is a known minimum; it is not the mutation
    # target set, nor does the historic observation authorize any future run.
    pinned(proposal, PROPOSAL_SHA256, 'PROPOSAL_PIN')
    targets = {r['id']:r['path'] for r in proposal['targets']}
    preserve = {r['id']:r['path'] for r in proposal['preserve']}
    floor = {r['id']:r['path'] for r in proposal['non_target_catalog_floor']}
    require(proposal['state'] == 'PROPUESTO_HOLD_NO_EXECUTION' and len(targets) == 62
            and len(preserve) == 4 and len(floor) == 131 and not (targets.keys() & preserve.keys())
            and not (targets.keys() & floor.keys()) and not (preserve.keys() & floor.keys()), 'PROPOSAL_SCOPE')
    return targets, preserve, floor


def check_approval(proposal, approval, targets, expected_pin):
    exact(approval, {'schema','repository','proposal_sha256','owner_issue','owner_id','owner_lease_comment',
                     'owner_approval_comment','operation','approved_target_ids','main_sha','main_tree_sha','workflow_path',
                     'workflow_sha256','workflow_id','run_id','run_attempt','job_id','catalog_before_sha256',
                     'mutex_group','cancel_in_progress','issued_at_utc','expires_at_utc'})
    require(approval['schema'] == APPROVAL_SCHEMA and approval['repository'] == REPOSITORY
            and approval['proposal_sha256'] == PROPOSAL_SHA256 and type(approval['owner_issue']) is int
            and approval['owner_issue'] == 980 and type(approval['owner_id']) is int and approval['owner_id'] == 151845499
            and all(positive(approval[k]) for k in ('owner_lease_comment','owner_approval_comment','workflow_id','run_id','job_id'))
            and proposal['source_scope_comment'] not in {approval['owner_approval_comment'],approval['owner_lease_comment']}
            and approval['owner_approval_comment'] != approval['owner_lease_comment']
            and approval['operation'] == 'DISABLE_EXACT_APPROVED_IDS_ONLY'
            and approval['approved_target_ids'] == sorted(targets) and all(positive(v) for v in approval['approved_target_ids'])
            and all(rotation.hex_digest(approval[k], rotation.HEX40) for k in ('main_sha','main_tree_sha'))
            and approval['workflow_path'] == WORKFLOW_PATH and digest(approval['workflow_sha256'])
            and type(approval['run_attempt']) is int and approval['run_attempt'] == 1
            and digest(approval['catalog_before_sha256']) and approval['mutex_group'] == 'rc6-unified-paper-deploy'
            and approval['cancel_in_progress'] is False, 'APPROVAL_SCOPE')
    pinned(approval, expected_pin, 'APPROVAL_PIN')
    issued, expires = timestamp(approval['issued_at_utc']), timestamp(approval['expires_at_utc'])
    require(0 < (expires-issued).total_seconds() <= MAX_APPROVAL_SECONDS, 'APPROVAL_TTL')
    return issued, expires


def observations(value, required):
    exact(value, required)
    require(all(digest(v) for v in value.values()) and len(set(value.values())) == len(required), 'EXTERNAL_EVIDENCE')


def check_authority(approval_pin, authority, expected_pin, issued, expires):
    exact(authority, {'schema','approval_sha256','observed_at_utc','observations'})
    require(authority['schema'] == AUTHORITY_SCHEMA and authority['approval_sha256'] == approval_pin, 'AUTHORITY_BINDING')
    observations(authority['observations'], EXTERNAL_PREREQUISITES)
    pinned(authority, expected_pin, 'AUTHORITY_PIN')
    observed = timestamp(authority['observed_at_utc'])
    require(issued <= observed < expires, 'AUTHORITY_TIME')
    return observed


def counts(value):
    exact(value, RUN_STATES)
    require(all(type(v) is int and 0 <= v <= 1000000 for v in value.values()), 'RUN_COUNTS')
    return value


def check_catalog(catalog, approval, targets, preserve, floor, unresolved):
    exact(catalog, {'schema','repository','main_sha','main_tree_sha','observed_at_utc','catalog_complete',
                    'all_eligible_refs_classified','catalog_evidence_sha256','refs_evidence_sha256','workflow_count',
                    'workflows','unknown_paths','historical_path_resolutions','repository_noncompleted'})
    require(catalog['schema'] == CATALOG_SCHEMA and catalog['repository'] == REPOSITORY
            and catalog['main_sha'] == approval['main_sha'] and catalog['main_tree_sha'] == approval['main_tree_sha']
            and catalog['catalog_complete'] is True and catalog['all_eligible_refs_classified'] is True
            and digest(catalog['catalog_evidence_sha256']) and digest(catalog['refs_evidence_sha256'])
            and catalog['catalog_evidence_sha256'] != catalog['refs_evidence_sha256'] and catalog['unknown_paths'] == [], 'CATALOG_SCOPE')
    rows = catalog['workflows']
    require(type(rows) is list and type(catalog['workflow_count']) is int
            and 0 < len(rows) == catalog['workflow_count'] <= MAX_CATALOG, 'CATALOG_COUNT')
    actual, paths, proofs = {}, set(), set()
    totals = dict.fromkeys(RUN_STATES, 0)
    for row in rows:
        exact(row, {'id','path','state','route','classification_evidence_sha256','noncompleted'})
        wid, path, state, proof = row['id'], row['path'], row['state'], row['classification_evidence_sha256']
        require(positive(wid) and wid not in actual and workflow_path(path) and path not in paths
                and state in WORKFLOW_STATES and digest(proof) and proof not in proofs, 'CATALOG_IDENTITY')
        actual[wid] = row; paths.add(path); proofs.add(proof)
        if wid in targets:
            require(path == targets[wid] and row['route'] == 'TARGET_LEGACY'
                    and state in {'active','disabled_manually','deleted'}, 'TARGET_STATE')
        else:
            # An active, non-target route is allowed as a *structural match*
            # only with externally pinned proof covering every eligible ref.
            # Unknown or ambiguous routes are never implied safe by absence
            # of a literal secret alias in one historical YAML.
            require(row['route'] == ('OFFHOST_VERIFIED' if state == 'active' else 'INACTIVE_VERIFIED'), 'UNKNOWN_ROUTE')
            if wid in preserve:
                require(path == preserve[wid] and state == 'active', 'PRESERVE_ROUTE')
            if wid in floor:
                require(path == floor[wid], 'HISTORICAL_ROUTE_IDENTITY')
        for status, value in counts(row['noncompleted']).items():
            totals[status] += value
    require(list(actual) == sorted(actual) and set(targets)|set(preserve)|set(floor) <= set(actual), 'CATALOG_FLOOR')
    require(counts(catalog['repository_noncompleted']) == totals, 'RUN_COUNT_RECONCILIATION')
    future = actual.get(approval['workflow_id'])
    require(approval['workflow_id'] not in set(targets)|set(preserve)|set(floor) and future is not None
            and future['path'] == WORKFLOW_PATH and future['state'] == 'active' and future['route'] == 'OFFHOST_VERIFIED'
            and future['noncompleted']['in_progress'] >= 1, 'FREEZE_OBSERVER_IDENTITY')
    # Previous 404s are a blocker. A mere 404 or missing page is never a
    # resolution; an independently corroborated catalog/eligible-ref absence
    # or exact registered inactive ID must be supplied for every known gap.
    resolutions = catalog['historical_path_resolutions']
    require(type(resolutions) is list and len(resolutions) == len(unresolved), 'UNRESOLVED_PATHS')
    seen = []
    for resolution in resolutions:
        exact(resolution, {'path','resolution','workflow_id','evidence_sha256'})
        path, mode, wid, proof = (resolution[k] for k in ('path','resolution','workflow_id','evidence_sha256'))
        require(workflow_path(path) and digest(proof) and proof not in proofs, 'UNRESOLVED_PATHS')
        proofs.add(proof); seen.append(path)
        if mode == 'ABSENT_FROM_ELIGIBLE_REFS_AND_CATALOG':
            require(wid is None and path not in paths, 'UNRESOLVED_PATHS')
        elif mode == 'REGISTERED_INACTIVE_VERIFIED':
            require(positive(wid) and wid in actual and actual[wid]['path'] == path
                    and actual[wid]['state'] in INACTIVE and actual[wid]['route'] == 'INACTIVE_VERIFIED', 'UNRESOLVED_PATHS')
        else:
            require(False, 'UNRESOLVED_PATHS')
    require(seen == unresolved, 'UNRESOLVED_PATHS')
    return actual, timestamp(catalog['observed_at_utc'])


def verify_events(events, pre, post, targets, earliest, latest):
    require(type(events) is list and len(events) == len(targets), 'PARTIAL_SEQUENCE')
    ids, proofs, prior_at = [], set(), earliest
    for row in events:
        exact(row, {'id','path','before','operation','http_status','after','observed_at_utc','evidence_sha256'})
        wid, proof = row['id'],row['evidence_sha256']
        require(positive(wid) and wid in targets and row['path'] == targets[wid] and digest(proof) and proof not in proofs,
                'TRANSITION_IDENTITY')
        ids.append(wid); proofs.add(proof)
        before, after = pre[wid]['state'],post[wid]['state']
        require(row['before'] == before and row['after'] == after, 'TRANSITION_STATE')
        if before == 'active':
            require(row['operation'] == 'DISABLE_WORKFLOW_ID' and type(row['http_status']) is int
                    and row['http_status'] == 204 and after == 'disabled_manually', 'TRANSITION_DISABLE_ONLY')
        else:
            require(before in {'disabled_manually','deleted'} and after == before
                    and row['operation'] == 'OBSERVE_ALREADY_INACTIVE' and row['http_status'] is None, 'TRANSITION_DISABLE_ONLY')
        observed = timestamp(row['observed_at_utc'])
        require(prior_at <= observed <= latest, 'TRANSITION_TIME'); prior_at = observed
        require(all(v == 0 for v in post[wid]['noncompleted'].values()), 'LEGACY_RUNS_NOT_QUIESCENT')
    require(ids == sorted(targets), 'TRANSITION_ORDER')


def verify_freeze_observation(proposal, approval, authority, before, events, after, final_anchor, *,
                              expected_approval_sha256, expected_authority_sha256, expected_final_anchor_sha256, as_of_utc):
    """Check structural correspondence only; caller must authenticate all external inputs.

    The external authority observations must cover the exact real owner lease,
    approval, no-bypass protected main, Actions run/job/attempt, global mutex,
    all eligible refs and catalog, write/creation/re-enable freeze, non-target
    route safety and current token policy. Final observations must independently
    verify every transition, paginated snapshots/run counts and continued scope.
    No API calls, and no authority flags are granted even after a full match.
    """
    try:
        targets,preserve,floor = check_proposal(proposal)
        issued,expires = check_approval(proposal,approval,targets,expected_approval_sha256)
        auth_at = check_authority(expected_approval_sha256,authority,expected_authority_sha256,issued,expires)
        unresolved = proposal['unresolved_historical_paths']
        pre,pre_at = check_catalog(before,approval,targets,preserve,floor,unresolved)
        post,post_at = check_catalog(after,approval,targets,preserve,floor,unresolved)
        pinned(before,approval['catalog_before_sha256'],'BEFORE_CATALOG_PIN')
        require(pre_at <= issued and (issued-pre_at).total_seconds() <= MAX_BEFORE_AGE_SECONDS
                and auth_at < post_at < expires, 'CATALOG_TIME')
        require(before['catalog_evidence_sha256'] != after['catalog_evidence_sha256']
                and before['refs_evidence_sha256'] != after['refs_evidence_sha256'], 'STALE_OBSERVATION')
        require(set(pre) == set(post) and all(pre[k]['path'] == post[k]['path'] and pre[k]['route'] == post[k]['route'] for k in pre),
                'CATALOG_DRIFT')
        require(all(pre[k]['state'] == post[k]['state'] for k in pre if k not in targets), 'NON_TARGET_MUTATION')
        verify_events(events,pre,post,targets,auth_at,post_at)
        # Disabled/deleted non-target workflows can still have pre-disable
        # runs. An inactive workflow state never certifies job quiescence.
        require(all(all(v == 0 for v in r['noncompleted'].values())
                    for r in post.values() if r['state'] in INACTIVE), 'INACTIVE_RUNS_NOT_QUIESCENT')
        exact(final_anchor, {'schema','approval_sha256','authority_sha256','catalog_after_sha256','events_sha256',
                             'observed_at_utc','observations'})
        require(final_anchor['schema'] == FINAL_SCHEMA and final_anchor['approval_sha256'] == expected_approval_sha256
                and final_anchor['authority_sha256'] == expected_authority_sha256
                and final_anchor['catalog_after_sha256'] == canonical_digest(after)
                and final_anchor['events_sha256'] == canonical_digest(events), 'FINAL_BINDING')
        observations(final_anchor['observations'],EXTERNAL_FINAL)
        require(not set(authority['observations'].values()) & set(final_anchor['observations'].values()), 'EXTERNAL_EVIDENCE_REUSED')
        pinned(final_anchor,expected_final_anchor_sha256,'FINAL_ANCHOR_PIN')
        final_at,as_of = timestamp(final_anchor['observed_at_utc']),timestamp(as_of_utc)
        require(post_at <= final_at <= as_of < expires, 'FINAL_TIME')
        return {'state':'FREEZE_OBSERVATION_MATCH_ONLY_HOLD','matched_target_transitions':len(targets),
                'legacy_routes_frozen':False,'external_authority_authenticated':False,'automatic_go':False,
                'mutation_authority':False,'release_authority':False,'runtime_authority':False,
                'prior_host_sessions':'NO_VERIFICADO','credential_custody':'NO_VERIFICADO'}
    except FreezeHold:
        raise
    except Exception:
        raise FreezeHold('LEGACY_WORKFLOW_FREEZE_INVALID_EVIDENCE') from None

#!/usr/bin/env python3
"""Execute the versioned RC6 host procedure from GitHub Actions over strict SSH."""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

REPO = Path(__file__).resolve().parent.parent
RELEASE_COORDINATES = ('source_sha', 'source_tree', 'image_id', 'attempt')
# The existing collector holds its lock for stages bounded by 110, 50 and 25
# seconds. Give a single running cycle time to finish during postflight.
SOURCE_CYCLE_WAIT_SECONDS = 200
SOURCE_CYCLE_WAIT_INTERVAL = 5
DASHBOARD_RECEIPT_SCHEMA = 'porota.dashboard.playwright.v1'
DASHBOARD_EXPLAINED_SCOPE = 'EXPLAINED_DOM_POSTFLIGHT'
DASHBOARD_DETAIL_COMPARISON = 'DOM_ROW_DIALOG_PARITY_ONLY'
DASHBOARD_DETAIL_CHECKS = ('attempted', 'opened', 'labels_match', 'fields_match', 'layout_match', 'focus_restored')
# The browser aggregates route summaries and family cases. Its receipt is
# not a single host-command reply.
# Keep that aggregate bounded independently; #256 produced 173,567 bytes.
DASHBOARD_RECEIPT_MAX_BYTES = 1024 * 1024
DASHBOARD_RECEIPT_ERRORS = frozenset({
    'DASHBOARD_RECEIPT_UNAVAILABLE', 'DASHBOARD_RECEIPT_OVERSIZE',
    'DASHBOARD_RECEIPT_DUPLICATE_KEY', 'DASHBOARD_RECEIPT_NONFINITE',
    'DASHBOARD_RECEIPT_NOT_OBJECT', 'DASHBOARD_RECEIPT_INVALID_JSON',
    'DASHBOARD_RECEIPT_TYPE',
    'DASHBOARD_RECEIPT_SCHEMA_OR_STATE', 'DASHBOARD_RECEIPT_COORDINATES',
    'DASHBOARD_RECEIPT_PAPER_SAFETY', 'DASHBOARD_RECEIPT_NOT_SERIALIZABLE',
})
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from scripts.rc6_disk_space_guard import (DISK_POLICY_PATH, inode_minimum, inode_reserve_satisfied,
                                          load_policy, verified_inode_minimum)


class HostFailure(ValueError):
    def __init__(self, reason, receipt):
        super().__init__(reason)
        self.receipt = receipt


class IOLUnitFailure(ValueError):
    def __init__(self, reason, checks):
        super().__init__(reason)
        allowed = {'loaded', 'fragment_path', 'working_directory', 'daemon_reloaded',
                   'single_execstart', 'direct_identity', 'direct_command', 'root_wrapper_identity',
                   'root_wrapper_command', 'canonical_execution_profile', 'no_execstart_override',
                   'no_rootful_docker_dependency', 'same_service_config', 'same_timer_config'}
        self.checks = {key: value for key, value in checks.items()
                       if key in allowed and type(value) is bool} if type(checks) is dict else {}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def connection_values(env):
    host, user = env.get('DO_HOST', ''), env.get('DO_USER', '')
    key, known = env.get('DO_SSH_KEY', ''), env.get('DO_KNOWN_HOSTS', '')
    require(type(host) is str and bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}', host))
            and user == 'porotaadmin'
            and all(type(value) is str and 0 < len(value) < 32768 and bool(value.strip())
                    and '\x00' not in value and '\r' not in value for value in (key, known)),
            'SSH_CONFIGURATION_INVALID')
    return host, user, key, known


def _decode_receipt_object(raw, *, limit, prefix):
    require(len(raw) <= limit, prefix + '_RECEIPT_OVERSIZE')
    def distinct(items):
        result = {}
        for key, value in items:
            require(key not in result, prefix + '_RECEIPT_DUPLICATE_KEY')
            result[key] = value
        return result
    def reject(_):
        raise ValueError(prefix + '_RECEIPT_NONFINITE')
    def number(value):
        result = float(value)
        require(math.isfinite(result), prefix + '_RECEIPT_NONFINITE')
        return result
    result = json.loads(raw, object_pairs_hook=distinct, parse_constant=reject, parse_float=number)
    require(type(result) is dict, prefix + '_RECEIPT_NOT_OBJECT')
    return result


def decode_receipt(raw):
    return _decode_receipt_object(raw, limit=131072, prefix='HOST')


def decode_dashboard_receipt(raw):
    """Decode the bounded browser aggregate without relaxing host replies."""
    require(type(raw) is bytes, 'DASHBOARD_RECEIPT_TYPE')
    try:
        result = _decode_receipt_object(raw, limit=DASHBOARD_RECEIPT_MAX_BYTES, prefix='DASHBOARD')
    except RecursionError:
        raise ValueError('DASHBOARD_RECEIPT_INVALID_JSON') from None
    require(result.get('schema') == DASHBOARD_RECEIPT_SCHEMA
            and type(result.get('state')) is str
            and result['state'] in {'VERIFICADO', 'NO_VERIFICADO'}, 'DASHBOARD_RECEIPT_SCHEMA_OR_STATE')
    if result['state'] == 'VERIFICADO':
        require(all(isinstance(result.get(key), str) and re.fullmatch(r'[0-9a-f]{40}', result[key])
                    for key in ('source_sha', 'source_tree'))
                and isinstance(result.get('image_id'), str)
                and re.fullmatch(r'sha256:[0-9a-f]{64}', result['image_id'])
                and isinstance(result.get('attempt'), str)
                and re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', result['attempt'])
                and isinstance(result.get('dashboard_cid'), str)
                and re.fullmatch(r'[0-9a-f]{64}', result['dashboard_cid']), 'DASHBOARD_RECEIPT_COORDINATES')
        require(result.get('read_only') is True and type(result.get('real_orders_sent')) is int
                and result['real_orders_sent'] == 0, 'DASHBOARD_RECEIPT_PAPER_SAFETY')
    return result


def encode_dashboard_receipt(value):
    """The producer and consumer share schema, size and JSON safety checks."""
    try:
        raw = (json.dumps(value, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')
    except (ValueError, TypeError, RecursionError):
        raise ValueError('DASHBOARD_RECEIPT_NOT_SERIALIZABLE') from None
    decode_dashboard_receipt(raw)
    return raw


def validate_stage(path):
    require(isinstance(path, str) and bool(re.fullmatch(
        r'/[A-Za-z0-9_./-]+/\.local/state/porota-rc6/stage\.[A-Za-z0-9_-]+', path))
        and '..' not in Path(path).parts, 'REMOTE_STAGE_INVALID')


_FI_ADMIN_HISTORICAL = object()
_SHADOW_MAINTENANCE_HISTORICAL = object()


def validate_shadow_maintenance_receipt(receipt, release, requested):
    """An OPEN-window maintenance release must prove both fences, not a fake CLOSED."""
    reason = 'SHADOW_MAINTENANCE_RECEIPT_UNVERIFIED'
    continuity = receipt.get('deferred_deploy_continuity', {})
    require(type(continuity) is dict, reason)
    proof = continuity.get('maintenance_pause')
    drain = receipt.get('collector_drain')
    if requested is _SHADOW_MAINTENANCE_HISTORICAL:
        requested = proof.get('receipt_sha256') if type(proof) is dict else None
    if requested is None:
        require(proof is None and drain is None, reason)
        require(continuity.get('state') != 'ACTIVE_WINDOW' or
                continuity.get('recovery_state') == 'OFFLINE_RECOVERY_REQUIRED', reason)
        return
    require(type(requested) is str and re.fullmatch(r'[0-9a-f]{64}', requested)
            and type(proof) is dict and type(drain) is dict
            and proof.get('state') == 'RETIRED_ZERO_EPOCHS'
            and proof.get('receipt_sha256') == requested
            and continuity.get('source_sha') == proof.get('predecessor_sha')
            and continuity.get('source_tree') == proof.get('predecessor_tree')
            and all(type(proof.get(k)) is str and re.fullmatch(r'[0-9a-f]{40}', proof[k])
                    for k in ('predecessor_sha', 'predecessor_tree'))
            and proof.get('predecessor_sha') != release['source_sha']
            and proof.get('predecessor_tree') != release['source_tree']
            and type(proof.get('predecessor_attempt')) is str
            and re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', proof['predecessor_attempt'])
            and all(type(proof.get(k)) is int and proof[k] > 0
                    for k in ('operator_comment_id', 'rearm_run_id'))
            and proof.get('retired_roles') == ['dashboard', 'observer', 'shadow']
            and continuity.get('schema') == 'rc6.deferred-deploy-continuity.v1'
            and continuity.get('enabled') is True
            and ((continuity.get('phase') in {'PREOPEN', 'OPEN'} and continuity.get('state') == 'ACTIVE_WINDOW')
                 or (continuity.get('phase') == 'CLOSED' and continuity.get('state') == 'NO_ACTIVE_EPOCH'))
            and all(type(continuity.get(k)) is int and continuity[k] == 0
                    for k in ('epoch_count', 'bridged_count', 'bytes_total'))
            and continuity.get('unbridged') == []
            and drain.get('state') == 'RESTORED'
            and drain.get('unit') == 'porota-iol-shadow-collector-rc6.timer'
            and drain.get('timer_active_before') in {'active', 'inactive'}
            and drain.get('timer_active_after') == drain.get('timer_active_before')
            and drain.get('timer_enabled_before') == drain.get('timer_enabled_after')
            and drain.get('timer_enabled_before') in {'enabled', 'enabled-runtime', 'disabled'}
            and (drain.get('timer_active_before') != 'inactive' or drain.get('timer_enabled_before') == 'disabled')
            and type(drain.get('timer_config_sha256')) is str
            and re.fullmatch(r'[0-9a-f]{64}', drain['timer_config_sha256'])
            and drain.get('service_drained') is True and drain.get('service_force_stopped') is False,
            reason)
    try:
        from zoneinfo import ZoneInfo
        issued = datetime.fromisoformat(proof['issued_at_ar'])
        checked = datetime.fromisoformat(continuity['checked_at'])
        verified = datetime.fromisoformat(proof['verified_at'])
        zone = ZoneInfo('America/Argentina/Buenos_Aires')
        require(issued.tzinfo is not None and checked.tzinfo is not None and verified.tzinfo is not None
                and issued <= checked <= verified
                and issued.astimezone(zone).date() == verified.astimezone(zone).date(), reason)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(reason) from error


def _custody_digest(value):
    # Independently reproduce the manifest's canonical JSON wire digest.
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     allow_nan=False, default=str).encode()).hexdigest()


def validate_deferred_incomplete_receipt(receipt, release):
    """An incomplete epoch can permit promotion, never claim learning success."""
    reason = 'DEFERRED_INCOMPLETE_RECEIPT_UNVERIFIED'
    history = receipt.get('deferred_incomplete_custody', [])
    continuity = receipt.get('deferred_deploy_continuity', {})
    images = receipt.get('deferred_recovery_custody', [])
    require(type(history) is list and len(history) <= 64 and type(continuity) is dict
            and type(images) is list and len(images) <= 64
            and 'deferred_incomplete_pending' not in receipt
            and 'fi_admin_pending_custody' not in receipt, reason)

    def hex_field(value, key, pattern=r'[0-9a-f]{64}'):
        return type(value.get(key)) is str and re.fullmatch(pattern, value[key]) is not None

    seen, current = set(), []
    for entry in history:
        require(type(entry) is dict and entry.get('state') == 'INCOMPLETE_CUSTODY_VERIFIED'
                and all(hex_field(entry, k, r'[0-9a-f]{40}') for k in
                        ('candidate_sha', 'candidate_tree', 'predecessor_sha', 'predecessor_tree'))
                and hex_field(entry, 'predecessor_attempt', r'[1-9][0-9]*-[1-9][0-9]*')
                and hex_field(entry, 'predecessor_image_id', r'sha256:[0-9a-f]{64}')
                and entry['candidate_sha'] != entry['predecessor_sha']
                and entry['candidate_tree'] != entry['predecessor_tree'], reason)
        plan, proof = entry.get('plan'), entry.get('receipt')
        require(type(plan) is dict and type(proof) is dict
                and plan.get('schema') == 'rc6.shadow-deferred-incomplete-custody.v1'
                and plan.get('state') == 'INCOMPLETE_CUSTODY_READY'
                and plan.get('source_sha') == entry['predecessor_sha']
                and plan.get('source_tree') == entry['predecessor_tree']
                and hex_field(plan, 'session', r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
                and all(hex_field(plan, k) for k in ('producer_epoch', 'source_identity', 'seal_sha',
                    'final_terminal_sha', 'journal_head', 'raw_sha256', 'selector_sha256', 'plan_sha256'))
                and plan['producer_epoch'] not in seen, reason)
        require(all(type(plan.get(k)) is int and plan[k] >= 0 for k in ('final_sequence',
                    'committed_attempts', 'failed_attempts', 'planned_base', 'captured',
                    'processed', 'backlog', 'unresolved_sequence', 'raw_bytes', 'selector_bytes',
                    'real_orders_sent', 'provider_requests'))
                and plan['committed_attempts'] + plan['failed_attempts'] == plan['final_sequence']
                and plan['failed_attempts'] > 0 and plan['processed'] <= plan['captured']
                and plan['backlog'] == plan['captured'] - plan['processed']
                and plan['planned_base'] + plan['captured'] + 1 == plan['unresolved_sequence']
                and plan['unresolved_sequence'] <= plan['final_sequence']
                and plan['raw_bytes'] > 0 and plan['selector_bytes'] > 0
                and type(plan.get('unresolved_reason')) is str and plan['unresolved_reason'].startswith('DEFERRED_')
                and plan['real_orders_sent'] == plan['provider_requests'] == 0
                and plan.get('seal_complete') is False and plan.get('continuity_verified') is True
                and plan.get('bridge_present') is False and plan.get('learning_complete') is False
                and plan.get('decision_effect') == 'NONE' and plan.get('source_database_effect') == 'READ_ONLY'
                and plan.get('external_custody') == 'NOT_CLAIMED' and plan.get('disposal') == 'NOT_AUTHORIZED', reason)
        require(plan['plan_sha256'] == _custody_digest({k: v for k, v in plan.items() if k != 'plan_sha256'}), reason)
        expected = {**plan, 'state': 'INCOMPLETE_CUSTODY_VERIFIED', 'custody': 'LOCAL_TERMINAL_INCOMPLETE'}
        require(proof == {**expected, 'receipt_sha256': _custody_digest(expected)}, reason)
        matching = [image for image in images if type(image) is dict
                    and image.get('source_sha') == entry['predecessor_sha']
                    and image.get('source_tree') == entry['predecessor_tree']
                    and image.get('image_id') == entry['predecessor_image_id']
                    and image.get('scope') == 'EXACT_PREDECESSOR_IMAGE_OFFLINE_ONLY'
                    and hex_field(image, 'release_manifest_sha256')]
        require(len(matching) == 1, reason)
        seen.add(plan['producer_epoch'])
        if entry['candidate_sha'] == release['source_sha'] and entry['candidate_tree'] == release['source_tree']:
            current.append(entry)

    recovery = continuity.get('recovery_state')
    if recovery == 'INCOMPLETE_CUSTODY_VERIFIED':
        require(len(current) == 1 and continuity.get('predecessor_image_custody_verified') is True
                and continuity.get('predecessor_image_retained') is True, reason)
        plan = current[0]['plan']
        require(continuity.get('phase') == 'CLOSED'
                and continuity.get('incomplete_plan_sha256') == plan['plan_sha256'], reason)
        if continuity.get('state') == 'UNBRIDGED_EVIDENCE':
            coordinates = {k: plan[k] for k in ('source_sha', 'source_tree', 'session', 'producer_epoch')}
            require(continuity.get('unbridged') == [coordinates], reason)
        else:
            # Exact stopped recovery after the atomic move may observe no
            # active epoch. Its durable plan and verified receipt remain required.
            require(continuity.get('state') == 'NO_ACTIVE_EPOCH'
                    and continuity.get('unbridged') == [], reason)
    else:
        require(not current and recovery != 'INCOMPLETE_CUSTODY_PREPARED', reason)
        if continuity.get('state') == 'UNBRIDGED_EVIDENCE':
            require(recovery == 'OFFLINE_RECOVERY_REQUIRED'
                    and continuity.get('predecessor_image_custody_verified') is True
                    and continuity.get('predecessor_image_retained') is True, reason)


def validate_runtime_receipt(receipt, release, returncode, *, download=None, fi_admin=_FI_ADMIN_HISTORICAL,
                             shadow_maintenance_pause_sha256=_SHADOW_MAINTENANCE_HISTORICAL, require_paper_only=False,
                             require_current_history=False):
    from scripts.porota_rootless_host import runtime_roles, paper_only_runtime, validate_resource_evidence, fi_admin_request, Hold

    require(returncode == 0, 'HOST_COMMAND_FAILED')
    require(receipt.get('schema') == 'porota.rootless.deploy.v1'
            and receipt.get('state') == 'VALIDADO_RUNTIME' and receipt.get('phase') == 'COMPLETE',
            'RUNTIME_VALIDATION_INCOMPLETE')
    require(all(receipt.get(key) == release[key] for key in ('source_sha', 'source_tree', 'image_id')),
            'RUNTIME_RELEASE_MISMATCH')
    if download:
        require(all(receipt.get(key) == value for key, value in download.items()),
                'RUNTIME_DEPLOYMENT_PROVENANCE_MISMATCH')
    require(receipt.get('operating_mode') == 'PRODUCTION_PAPER'
            and receipt.get('execution_mode') == 'SIMULATION'
            and type(receipt.get('real_orders_sent')) is int and receipt['real_orders_sent'] == 0,
            'RUNTIME_PAPER_ZERO_UNVERIFIED')
    require(receipt.get('ppi_watch_touched') is False and receipt.get('boca_touched') is False,
            'PROTECTED_SCOPE_UNVERIFIED')
    try:
        new_topology = paper_only_runtime(receipt)
    except Hold as exc:
        raise ValueError('RUNTIME_TOPOLOGY_INVALID') from exc
    if require_paper_only:
        require(new_topology, 'PAPER_ONLY_RUNTIME_REQUIRED')
    if new_topology:
        require(receipt.get('market_provider') == 'IOL_REST', 'PAPER_ONLY_PROVIDER_REQUIRED')
    roles = receipt.get('roles', {})
    require(isinstance(roles, dict) and set(roles) == set(runtime_roles(receipt)) and all(
        isinstance(cid, str) and re.fullmatch(r'[0-9a-f]{64}', cid) for cid in roles.values()) and
        len(set(roles.values())) == len(roles),
        'RUNTIME_CONTAINERS_UNVERIFIED')
    health = receipt.get('health', {})
    require(health.get('dashboard') == 'healthy' and health.get('observer') == 'running'
            and health.get('orders_guard') == 'BLOCKED', 'RUNTIME_HEALTH_UNVERIFIED')
    if new_topology:
        validate_resource_evidence(health.get('resources'), paper_only=True)
        custody = receipt.get('retired_runtime_history')
        inv = custody.get('inventory', {}) if type(custody) is dict else {}
        require(type(custody) is dict and type(inv) is dict
                and custody.get('analytical_completion') == 'NO_VERIFICADO'
                and custody.get('historical_files_modified') is False
                and type(inv.get('inventory_sha256')) is str
                and re.fullmatch(r'[0-9a-f]{64}', inv['inventory_sha256'])
                and all(type(inv.get(k)) is int and inv[k] >= 0 for k in ('files', 'entries', 'bytes'))
                and inv['files'] <= inv['entries'],
                'RETIRED_HISTORY_CUSTODY_UNVERIFIED')
        if inv.get('schema') == 'rc6.retired-history.v1':
            require(not require_current_history and custody.get('state') == 'RETIRED_HISTORY_PRESERVED'
                    and health.get('retired_history_unchanged') is True
                    and 'cold2_archive_policy' not in inv and 'cold2_archive_policy' not in health,
                    'RETIRED_HISTORY_CUSTODY_UNVERIFIED')
        else:
            require(inv.get('schema') == 'rc6.retired-history.v3'
                    and set(inv) == {'schema', 'files', 'entries', 'bytes', 'inventory_sha256', 'cold2_archive_policy'}
                    and inv.get('cold2_archive_policy') == 'DECOMMISSIONED_OUT_OF_SCOPE'
                    and custody.get('state') == 'RETIRED_NON_COLD2_HISTORY_PRESERVED'
                    and health.get('retired_history_unchanged') is False
                    and health.get('retired_non_cold2_history_unchanged') is True
                    and health.get('cold2_archive_policy') == 'DECOMMISSIONED_OUT_OF_SCOPE'
                    and 'cold2_custody' not in receipt and 'cold2_pending' not in receipt,
                    'RETIRED_HISTORY_CUSTODY_UNVERIFIED')
    elif receipt.get('shadow_isolated'):
        validate_resource_evidence(health.get('resources'))
    require(receipt.get('cleanup', {}).get('state') == 'COMPLETE', 'RUNTIME_CLEANUP_INCOMPLETE')
    validate_deferred_incomplete_receipt(receipt, release)
    validate_shadow_maintenance_receipt(receipt, release, shadow_maintenance_pause_sha256)
    proof = receipt.get('fi_admin_cancellation')
    if fi_admin is _FI_ADMIN_HISTORICAL:
        # Read-only postdeploy consumers inspect the already validated receipt.
        # The live transport always supplies an explicit request (or None).
        if proof is None:
            fi_admin = None
        else:
            require(type(proof) is dict, 'FI_ADMIN_RECEIPT_UNVERIFIED')
            try:
                fi_admin = fi_admin_request(proof.get('target_sha256'), proof.get('approval_comment_id'),
                                            proof.get('plan_sha256'))
            except Hold as error:
                raise ValueError('FI_ADMIN_RECEIPT_UNVERIFIED') from error
            require(fi_admin is not None, 'FI_ADMIN_RECEIPT_UNVERIFIED')
    if fi_admin is None:
        require(proof is None, 'FI_ADMIN_UNREQUESTED_RECEIPT')
    else:
        require(type(proof) is dict and all(proof.get(key) == value for key, value in fi_admin.items())
                and proof.get('policy') == 'POROTA_FI_ADMIN_CANCEL_V1'
                and proof.get('state') == 'CANCELLED_ADMIN'
                and type(proof.get('count')) is int and proof['count'] == 1
                and type(proof.get('real_orders_sent')) is int and proof['real_orders_sent'] == 0
                and proof.get('market_sale_created') is False
                and proof.get('real_routes_used') == []
                and proof.get('writer_reserved_through_retire') is True
                and proof.get('fund_prefixes_unchanged_at_commit') is True
                and proof.get('verified_after_start') is True
                and all(type(proof.get(key)) is str and re.fullmatch(pattern, proof[key]) for key, pattern in (
                    ('receipt_sha256', r'[0-9a-f]{64}'), ('predecessor_source_sha', r'[0-9a-f]{40}'),
                    ('predecessor_source_tree', r'[0-9a-f]{40}'), ('predecessor_attempt', r'[1-9][0-9]*-[1-9][0-9]*')))
                and proof['predecessor_source_sha'] != release['source_sha']
                and proof['predecessor_source_tree'] != release['source_tree'],
                'FI_ADMIN_RECEIPT_UNVERIFIED')
        continuity = receipt.get('paper_exit_continuity', {})
        require(continuity.get('writer_reserved_through_retire') is True and
                ('native_ledger_sha256' not in continuity or
                 continuity.get('native_prefixes_verified_after_start') is True), 'FI_ADMIN_RECEIPT_UNVERIFIED')


def verify_fi_admin_approval(request, release, env):
    """An owner-only dispatch still needs a separately bound exact comment."""
    require(env.get('GITHUB_REPOSITORY') == 'mbalbo2023/Porota-trading'
            and env.get('GITHUB_ACTOR') == env.get('GITHUB_TRIGGERING_ACTOR') == 'mbalbo2023'
            and bool(env.get('GH_TOKEN')), 'FI_ADMIN_APPROVAL_OWNER_UNVERIFIED')
    try:
        proc = subprocess.run(['gh', 'api', 'repos/mbalbo2023/Porota-trading/issues/comments/' +
                               request['approval_comment_id']], check=False, capture_output=True, timeout=20)
        require(proc.returncode == 0, 'FI_ADMIN_APPROVAL_UNVERIFIED')
        comment = decode_receipt(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as error:
        raise ValueError('FI_ADMIN_APPROVAL_UNVERIFIED') from error
    line = ('POROTA_FI_ADMIN_CANCEL_V1 candidate_sha=' + release['source_sha'] +
            ' target_sha256=' + request['target_sha256'] + ' plan_sha256=' + request['plan_sha256'])
    require(str(comment.get('id')) == request['approval_comment_id'] and
            _evidence_row(comment.get('user')).get('login') == 'mbalbo2023' and
            comment.get('author_association') == 'OWNER' and
            re.fullmatch(r'https://api.github.com/repos/mbalbo2023/Porota-trading/issues/[1-9][0-9]*',
                         comment.get('issue_url', '')) and
            type(comment.get('body')) is str and line in comment['body'].splitlines(),
            'FI_ADMIN_APPROVAL_UNVERIFIED')


def deployment_phases(receipt, *, host_verified=False):
    phases = _evidence_row(receipt.get('deployment_phases'))
    receipt['deployment_phases'] = phases
    for name, confirmed in (('physical_installation', 'DESPLEGADO'), ('initial_health', 'VALIDADO_RUNTIME')):
        if host_verified:
            phases.setdefault(name, {'state': confirmed, 'receipt_observed_at': datetime.now(timezone.utc).isoformat()})
        else:
            phases.setdefault(name, {'state': 'NO_VERIFICADO'})
    return phases


def _matches_installed(proof, receipt):
    return all(key in receipt and proof.get(key) == receipt[key] for key in RELEASE_COORDINATES)


def _evidence_row(value):
    return value if type(value) is dict else {}


def dashboard_table_details_complete(proof):
    """The independent counts of generic table rows cannot be replaced by button counts."""
    proof = _evidence_row(proof)
    coverage = _evidence_row(proof.get('table_coverage'))
    tables = coverage.get('tables')
    available = proof.get('available')
    if (type(available) is not int or available < 0 or not isinstance(tables, list)
            or type(coverage.get('unscoped_rows')) is not int or coverage['unscoped_rows'] != 0
            or type(coverage.get('other_tables')) is not int or coverage['other_tables'] < 0
            or coverage.get('unique_targets') is not True or 'first_failure' in proof):
        return False
    for table in tables:
        if (not isinstance(table, dict) or type(table.get('rows')) is not int or not 0 <= table['rows'] <= 10
                or type(table.get('triggers')) is not int or table['triggers'] != table['rows']
                or type(table.get('invalid_rows')) is not int or table['invalid_rows'] != 0):
            return False
    return (sum(table['rows'] for table in tables) == available
            and all(type(proof.get(key)) is int and proof[key] == available for key in DASHBOARD_DETAIL_CHECKS))


def dashboard_detail_coverage_complete(dashboard):
    """Independently reconcile exact views, per-table counts and viewport totals."""
    from rc6_trader_dashboard.navigation import CANONICAL_PATHS

    routes = dashboard.get('routes')
    if (not isinstance(routes, list) or len(routes) != len(CANONICAL_PATHS)
            or any(not isinstance(row, dict) or row.get('verified') is not True
                   or not isinstance(row.get('path'), str) for row in routes)
            or {row['path'] for row in routes} != set(CANONICAL_PATHS)):
        return False
    keys = ('available', *DASHBOARD_DETAIL_CHECKS)
    viewports = ('first_page_details', 'tablet_first_page_details')
    for row in routes:
        if (not all(dashboard_table_details_complete(row.get(viewport)) for viewport in viewports)
                or row[viewports[0]]['available'] != row[viewports[1]]['available']
                or ('later_page_details' in row and not dashboard_table_details_complete(row['later_page_details']))):
            return False
    for viewport in viewports:
        totals = _evidence_row(dashboard.get(viewport))
        if any(type(totals.get(key)) is not int or totals[key] != sum(row[viewport][key] for row in routes)
               for key in keys):
            return False
    selection = _evidence_row(dashboard.get('selected_identity'))
    selected = selection.get('routes')
    return (selection.get('state') == 'CHECKED' and isinstance(selected, list) and len(selected) == 4
            and all(dashboard_table_details_complete(_evidence_row(row).get('details')) for row in selected))


def _complete_sqlite_inventory(inventory):
    """Require the two independent read snapshots, including source breakdowns."""
    from scripts.rc6_iol_installed_inventory import HISTORY_TABLES, OBSERVER_TABLES, SOURCES
    runtime = _evidence_row(inventory.get('runtime'))
    observer = _evidence_row(runtime.get('observer'))
    history = _evidence_row(runtime.get('history'))
    for result, tables in ((observer, OBSERVER_TABLES), (history, HISTORY_TABLES)):
        rows = _evidence_row(result.get('rows'))
        if (result.get('state') != 'OBSERVED' or result.get('query_only') is not True
                or type(result.get('schema_version')) is not int or result.get('tables_missing') != []
                or result.get('query_failures') != {}
                or any(type(rows.get(t)) is not int or rows[t] < 0 for t in tables)):
            return False
    if (observer.get('paper_mode') != 'PRODUCTION_PAPER' or observer['rows']['observer_state'] != 1
            or type(observer.get('real_orders_sent')) is not int or observer['real_orders_sent'] != 0
            or observer.get('observer_state_quick_check') is not True):
        return False
    for key in ('latest_candle_at', 'last_ingested_candle_at'):
        if observer['rows']['candle_versions'] > 0:
            try:
                if datetime.fromisoformat(observer.get(key)).tzinfo is None:
                    return False
            except (TypeError, ValueError):
                return False
        elif key not in observer or observer[key] is not None:
            return False
    for result, table, field in (
            (observer, 'candle_series', 'candle_series_by_source'),
            (history, 'history_versions_v2', 'versions_by_source'),
            (history, 'history_canonical_v2', 'canonical_by_source')):
        groups = result.get(field)
        if not isinstance(groups, list):
            return False
        seen, total = set(), 0
        for group in groups:
            item = _evidence_row(group)
            label, count = item.get('source'), item.get('rows')
            resolution = item.get('resolution') if result is observer else None
            if (label not in (*SOURCES, 'OTHER') or type(count) is not int or count <= 0
                    or result is observer and resolution not in ('1m', '5m', '1d', 'OTHER')
                    or (label, resolution) in seen):
                return False
            seen.add((label, resolution))
            total += count
        if total != result['rows'][table]:
            return False
    return True


def _observation_timer_verified(receipt, scheduler):
    # Exact retirement evidence from the privileged one-way transition and
    # independent read-only inventory; neither alone certifies live ownership.
    service = 'porota-iol-observation-rc6.service'
    timer_name = 'porota-iol-observation-rc6.timer'
    old_service = 'porota-iol-shadow-collector-rc6.service'
    old_timer = 'porota-iol-shadow-collector-rc6.timer'
    retired = _evidence_row(_evidence_row(receipt.get('collector_retirement')).get('collector_transition'))
    installed = _evidence_row(_evidence_row(receipt.get('iol_rest')).get('collector_transition'))
    digest = retired.get('archive_sha256')
    timers = _evidence_row(scheduler.get('timers'))
    services = _evidence_row(scheduler.get('services'))
    timer = _evidence_row(timers.get(timer_name))
    return (retired.get('state') == 'FENCED' and installed.get('state') == 'EFFECTIVE'
            and isinstance(digest, str) and re.fullmatch(r'[0-9a-f]{64}', digest) is not None
            and installed.get('archive_sha256') == digest
            and all(row.get('old_masked') is True and row.get('calendar_preserved') is True
                    and row.get('service_force_stopped') is False and row.get('timer') == timer_name
                    for row in (retired, installed))
            and installed.get('timer_active') == 'active'
            and installed.get('timer_enabled') in ('enabled', 'enabled-runtime')
            and timer.get('active') == 'active' and timer.get('enabled') == installed.get('timer_enabled')
            and timer.get('binding') == 'MATCH' and timer.get('service_observed') == service
            and _evidence_row(services.get(service)).get('load') == 'loaded'
            and all(item.get('active') == 'inactive' and item.get('load') == 'masked'
                    and item.get('enabled') == 'masked'
                    for item in (_evidence_row(timers.get(old_timer)), _evidence_row(services.get(old_service)))))



_BOUNDED_CASES_KEY = 'trader_bounded_postflight_cases'
_BOUNDED_TRANSPORT_KEY = 'trader_bounded_postflight_transport'
_BOUNDED_CASE_SCOPE = 'SEPARATE_BOUNDED_SQL_RENDER_CAPTURES_ONLY'
_BOUNDED_CASE_COUNTS = (0, 6, 12, 18, 23)
_BOUNDED_UNKNOWN_FIELDS = ('universal_sql_state', 'browser_same_document_state', 'runtime_binding_state')
_BOUNDED_TRANSPORT_FIELDS = {
    'schema', 'state', 'reason', 'read_only', 'verified_sessions', 'case_count',
    *RELEASE_COORDINATES, 'dashboard_cid', 'browser_same_document_state',
    'runtime_binding_state', 'admission_authority',
}
_BOUNDED_AGGREGATE_FIELDS = {
    'schema', 'scope', 'state', 'source_sha', 'source_tree', 'release_identity_scope',
    'expected_case_count', 'observed_case_count', 'missing_case_count', 'invalid_case_count',
    'duplicate_case_or_digest_count', 'incomplete_component_case_count', 'case_states',
    'global_snapshot', 'source_scope_complete', 'admission_authority', *_BOUNDED_UNKNOWN_FIELDS,
}


def _bounded_case_contract():
    # This validator imports the lightweight case/schema contract, not the
    # capture/render modules. Older receipts need no optional import at all.
    from scripts import rc6_trader_bounded_postflight as bounded
    return bounded.CASE_IDS, bounded.aggregate_cases


def _bounded_transport_valid(transport, cases, receipt, dashboard):
    if (type(transport) is not dict or set(transport) != _BOUNDED_TRANSPORT_FIELDS
            or transport['schema'] != 'rc6.trader-bounded-postflight-transport.v1'
            or type(cases) is not list
            or transport['read_only'] is not True or transport['admission_authority'] is not False
            or any(transport[field] != 'NO_VERIFICADO' for field in _BOUNDED_UNKNOWN_FIELDS[1:])):
        return False
    sessions, count = transport['verified_sessions'], transport['case_count']
    if (type(sessions) is not int or not 0 <= sessions < len(_BOUNDED_CASE_COUNTS)
            or type(count) is not int or count != len(cases) or count != _BOUNDED_CASE_COUNTS[sessions]):
        return False
    complete = sessions == len(_BOUNDED_CASE_COUNTS) - 1
    if complete:
        if transport['state'] != 'OBSERVED' or transport['reason'] is not None:
            return False
    elif (transport['state'] != 'NO_VERIFICADO'
          or transport['reason'] not in ('DASHBOARD_POSTFLIGHT_TRANSPORT_UNAVAILABLE',
                                         'DASHBOARD_POSTFLIGHT_RECEIPT_BOUND')):
        return False
    expected = {key: receipt.get(key) for key in RELEASE_COORDINATES}
    expected['dashboard_cid'] = _evidence_row(receipt.get('roles')).get('dashboard')
    for key, pattern in (
            ('source_sha', r'[0-9a-f]{40}'), ('source_tree', r'[0-9a-f]{40}'),
            ('image_id', r'sha256:[0-9a-f]{64}'), ('attempt', r'[1-9][0-9]*-[1-9][0-9]*'),
            ('dashboard_cid', r'[0-9a-f]{64}')):
        value = expected[key]
        if (type(value) is not str or len(value) > 128 or not re.fullmatch(pattern, value)
                or (key != 'attempt' and not value.removeprefix('sha256:').strip('0'))
                or transport[key] != value or (key in dashboard and dashboard[key] != value)):
            return False
    return (type(receipt.get('real_orders_sent')) is int and receipt['real_orders_sent'] == 0
            and ('read_only' not in dashboard or dashboard['read_only'] is True)
            and ('real_orders_sent' not in dashboard or
                 type(dashboard['real_orders_sent']) is int and dashboard['real_orders_sent'] == 0))



def _bounded_aggregate_valid(aggregate, ids, receipt, count):
    if (type(aggregate) is not dict or set(aggregate) != _BOUNDED_AGGREGATE_FIELDS
            or aggregate['schema'] != 'rc6.trader-bounded-postflight.v1'
            or aggregate['scope'] != _BOUNDED_CASE_SCOPE
            or aggregate['release_identity_scope'] != 'CONTAINER_ENV_COMPARISON_NOT_RUNTIME_ATTESTATION'
            or aggregate['source_sha'] != receipt['source_sha'] or aggregate['source_tree'] != receipt['source_tree']
            or any(aggregate[key] is not False for key in ('global_snapshot', 'source_scope_complete',
                                                           'admission_authority'))
            or any(aggregate[key] != 'NO_VERIFICADO' for key in _BOUNDED_UNKNOWN_FIELDS)
            or any(type(aggregate[key]) is not int or aggregate[key] < 0 for key in (
                'expected_case_count', 'observed_case_count', 'missing_case_count', 'invalid_case_count',
                'duplicate_case_or_digest_count', 'incomplete_component_case_count'))):
        return False
    states = aggregate['case_states']
    if (type(states) is not dict or set(states) != set(ids)
            or any(value not in ('OBSERVED', 'NO_VERIFICADO', 'BLOQUEADO') for value in states.values())
            or any(states[key] != 'NO_VERIFICADO' for key in ids[count:])):
        return False
    observed, invalid, duplicates, incomplete = (aggregate[key] for key in (
        'observed_case_count', 'invalid_case_count', 'duplicate_case_or_digest_count',
        'incomplete_component_case_count'))
    # The validator counts a receipt's original OBSERVED state before marking
    # any replayed cut digest BLOQUEADO. Retain that measured RED rather than
    # treating the duplicate-adjusted count as a malformed aggregate.
    observed_states = sum(value == 'OBSERVED' for value in states.values())
    blocked_states = sum(value == 'BLOQUEADO' for value in states.values())
    if (aggregate['expected_case_count'] != len(ids)
            or aggregate['missing_case_count'] != len(ids) - count
            or not observed_states <= observed <= count
            or observed - observed_states > min(duplicates, blocked_states)
            or invalid > count or invalid > blocked_states
            or duplicates > 3 * count or incomplete > observed):
        return False
    red = bool(invalid or duplicates or blocked_states)
    expected_state = ('BLOQUEADO' if red else 'OBSERVED'
                      if observed == len(ids) and incomplete == 0 else 'NO_VERIFICADO')
    return aggregate['state'] == expected_state


def _bounded_case_audit(receipt, dashboard):
    """Re-aggregate only completed transport sessions; never trust a caller verdict."""
    result = {'schema': 'rc6.trader-bounded-postflight-host-audit.v1',
              'scope': _BOUNDED_CASE_SCOPE, 'state': 'NO_VERIFICADO',
              'reason': 'BOUNDED_TRADER_POSTFLIGHT_NOT_PROVIDED',
              'transport_state': 'NO_VERIFICADO', 'verified_sessions': None, 'case_count': None,
              'aggregate': None, 'global_snapshot': False, 'source_scope_complete': False,
              'admission_authority': False, **dict.fromkeys(_BOUNDED_UNKNOWN_FIELDS, 'NO_VERIFICADO')}

    def blocked(reason):
        return {**result, 'state': 'BLOQUEADO', 'reason': reason}

    if _BOUNDED_CASES_KEY not in dashboard and _BOUNDED_TRANSPORT_KEY not in dashboard:
        return result
    transport, cases = dashboard.get(_BOUNDED_TRANSPORT_KEY), dashboard.get(_BOUNDED_CASES_KEY)
    if not _bounded_transport_valid(transport, cases, receipt, dashboard):
        return blocked('BOUNDED_TRADER_POSTFLIGHT_TRANSPORT_INVALID')
    try:
        ids, validate = _bounded_case_contract()
        if (type(ids) is not tuple or len(ids) != _BOUNDED_CASE_COUNTS[-1]
                or any(type(key) is not str or not key for key in ids)
                or len(set(ids)) != len(ids) or not callable(validate)):
            return blocked('BOUNDED_TRADER_POSTFLIGHT_VALIDATOR_UNAVAILABLE')
    except Exception:
        # Do not serialize dependency failures or uncontrolled exception text.
        return blocked('BOUNDED_TRADER_POSTFLIGHT_VALIDATOR_UNAVAILABLE')
    count = transport['case_count']
    if (any(type(case) is not dict for case in cases)
            or tuple(case.get('case') for case in cases) != ids[:count]):
        return blocked('BOUNDED_TRADER_POSTFLIGHT_TRANSPORT_INVALID')
    result.update(transport_state=transport['state'], verified_sessions=transport['verified_sessions'],
                  case_count=count)
    try:
        aggregate = validate(cases, expected_release_sha=receipt['source_sha'],
                             expected_release_tree=receipt['source_tree'])
        if not _bounded_aggregate_valid(aggregate, ids, receipt, count):
            return blocked('BOUNDED_TRADER_POSTFLIGHT_AGGREGATE_INVALID')
    except Exception:
        return blocked('BOUNDED_TRADER_POSTFLIGHT_AGGREGATE_INVALID')
    # The exact, bounded aggregate schema contains no raw case rows, hashes,
    # private values or authority. It cannot establish a global/browser cut.
    state = aggregate['state']
    return {**result, 'state': state, 'aggregate': aggregate,
            'reason': ('BOUNDED_TRADER_POSTFLIGHT_CASE_BLOCKED' if state == 'BLOQUEADO'
                       else 'BOUNDED_TRADER_POSTFLIGHT_INCOMPLETE' if state == 'NO_VERIFICADO' else None)}


def _telegram_ack_integral(receipt):
    """Validate only the inventory receipt from the same physical procedure."""
    from scripts.rc6_telegram_ack_postflight import telegram_postflight_valid
    from scripts import porota_rootless_host as host_api
    proof = _evidence_row(receipt.get('installed_inventory')).get('telegram_ack_postflight')
    result = {'state': 'NO_VERIFICADO', 'reason': 'TELEGRAM_ACK_POSTFLIGHT_UNAVAILABLE',
              'recipient_verification_state': 'NO_VERIFICADO', 'release_delivery_binding_state': 'NO_VERIFICADO'}
    if proof is None:
        return result
    if not telegram_postflight_valid(proof, receipt, host_api=host_api):
        if type(proof) is dict and proof.get('state') == 'NO_VERIFICADO' and proof.get('runtime_identity_state') == 'NO_VERIFICADO':
            return result
        return {**result, 'state': 'BLOQUEADO', 'reason': 'TELEGRAM_ACK_POSTFLIGHT_RECEIPT_INVALID'}
    return {**result, 'state': proof['state'], 'reason': proof['reason'],
            'ack_window_state': proof['sql_ack']['ack_window_state']}


def audit_promotion(receipt, dashboard, *, operation, host_succeeded, dashboard_succeeded):
    """Record Actions' integral verdict without rewriting the physical result."""
    from scripts.porota_rootless_jobs import release_evidence_valid
    from scripts.rc6_installed_runtime_metrics import runtime_functional_health_complete, PERFORMANCE_RETIRED
    from scripts.rc6_trader_sql_audit import trader_source_audit_acceptable
    phases = deployment_phases(receipt)
    checks = {}
    bounded_state = 'NO_VERIFICADO'
    if not host_succeeded:
        bounded_state = 'BLOQUEADO'
        state, reason = 'BLOQUEADO', 'HOST_PROCEDURE_INCOMPLETE'
    elif operation == 'migrate' or receipt.get('market_provider') != 'IOL_REST':
        state, reason = 'NO_VERIFICADO', 'INTEGRAL_IOL_AUDIT_NOT_APPLIED'
    else:
        inventory = _evidence_row(receipt.get('installed_inventory'))
        scheduler = _evidence_row(inventory.get('scheduler'))
        functional = _evidence_row(inventory.get('runtime_functional_health'))
        replay = _evidence_row(receipt.get('synthetic_replay'))
        refreshed = _evidence_row(receipt.get('release_evidence'))
        retired_units = scheduler.get('operational_ppi_units')
        requested = scheduler.get('requested_units')
        checks = {
            'physical_and_initial_health': (receipt.get('state') == 'VALIDADO_RUNTIME'
                and _evidence_row(phases['physical_installation']).get('state') == 'DESPLEGADO'
                and _evidence_row(phases['initial_health']).get('state') == 'VALIDADO_RUNTIME'),
            'installed_inventory': (_matches_installed(inventory, receipt) and _matches_installed(functional, receipt)
                and _complete_sqlite_inventory(inventory)
                and scheduler.get('state') == 'OBSERVED' and type(requested) is int and requested > 0
                and requested == scheduler.get('observed_units')
                and isinstance(retired_units, dict)
                and all(value == 'INACTIVE_OR_ABSENT' for value in retired_units.values())
                and inventory.get('read_only') is True
                and type(inventory.get('real_orders_sent')) is int and inventory['real_orders_sent'] == 0
                and runtime_functional_health_complete(functional, receipt)),
            'critical_scheduler_bindings': _evidence_row(scheduler.get('critical_bindings')).get('state') == 'VALIDADO_RUNTIME',
            'unique_observation_timer': _observation_timer_verified(receipt, scheduler),
            'isolated_replay': (_matches_installed(replay, receipt) and replay.get('status') == 'PASS'
                and _evidence_row(replay.get('multi_instrument_replay')).get('status') == 'PASS'
                and replay.get('network') == 'NONE'
                and replay.get('execution_location') == 'GITHUB_ACTIONS_RUNNER'
                and _evidence_row(replay.get('fixture_storage')) == {'kind': 'ANONYMOUS_LOCAL_VOLUME', 'mounted': 1, 'remaining': 0}
                and type(replay.get('operational_mounts')) is int and replay['operational_mounts'] == 0
                and type(replay.get('real_orders_sent')) is int and replay['real_orders_sent'] == 0),
            'dashboard_playwright': (dashboard_succeeded and _matches_installed(dashboard, receipt)
                and dashboard.get('state') == 'VERIFICADO' and dashboard.get('schema') == 'porota.dashboard.playwright.v1'
                and dashboard.get('dashboard_cid') == _evidence_row(receipt.get('roles')).get('dashboard')
                and dashboard.get('coverage_scope') == DASHBOARD_EXPLAINED_SCOPE
                and dashboard.get('trader_detail_comparison') == DASHBOARD_DETAIL_COMPARISON
                and dashboard.get('trader_sql_reconciliation_state') == 'NO_VERIFICADO'
                and trader_source_audit_acceptable(dashboard.get('trader_source_sql_audit'), receipt)
                and dashboard_detail_coverage_complete(dashboard)
                and dashboard.get('read_only') is True
                and type(dashboard.get('real_orders_sent')) is int and dashboard['real_orders_sent'] == 0),
            'release_evidence': (_matches_installed(refreshed, receipt)
                and refreshed.get('state') == 'OBSERVED' and refreshed.get('result') == 'REFRESHED'
                and refreshed.get('source') == 'RC6_RELEASE_EVIDENCE' and refreshed.get('exit_code') == 0
                and release_evidence_valid(refreshed, receipt.get('source_sha'))),
        }
        if all(checks.values()):
            bounded_state = 'VALIDADO_RUNTIME'
            # DOM parity and the explicitly bounded six-check source audit do
            # not reconcile every Trader table against the same physical SQL
            # cut. The present producer/consumer cannot certify universal SQL.
            # Preserve successful technical checks without promoting that gap.
            state, reason = 'NO_VERIFICADO', 'UNIVERSAL_TRADER_SQL_RECONCILIATION_UNVERIFIED'
        else:
            bounded_state = 'BLOQUEADO'
            state, reason = 'BLOQUEADO', 'INTEGRAL_POSTFLIGHT_INCOMPLETE'
    bounded_cases = _bounded_case_audit(receipt, dashboard)
    telegram_ack = _telegram_ack_integral(receipt) if operation == 'deploy' and host_succeeded else {'state':'NO_VERIFICADO','reason':'TELEGRAM_ACK_POSTFLIGHT_UNAVAILABLE'}
    if telegram_ack['state'] == 'BLOQUEADO':
        state, reason = 'BLOQUEADO', 'TELEGRAM_ACK_POSTFLIGHT_BLOCKED'
    if operation == 'deploy' and bounded_cases['state'] == 'BLOQUEADO':
        state, reason = 'BLOQUEADO', 'BOUNDED_TRADER_POSTFLIGHT_BLOCKED'
    phases['integral_audit'] = {'state': state, 'reason': reason, 'scope': 'DEPLOY_V2_POSTFLIGHT',
                                'trader_bounded_postflight': bounded_cases,
                                'telegram_ack_postflight': telegram_ack,
                                'bounded_postflight_state': bounded_state,
                                'trader_sql_reconciliation_state': 'NO_VERIFICADO',
                                'observed_at': datetime.now(timezone.utc).isoformat(), 'checks': checks,
                                'performance_measurement': {'state': 'NO_VERIFICADO', 'reason': PERFORMANCE_RETIRED}}
    decode_error = dashboard.get('receipt_decode_error', dashboard.get('reason'))
    if isinstance(decode_error, str) and decode_error in DASHBOARD_RECEIPT_ERRORS:
        phases['integral_audit']['diagnostics'] = {'dashboard_receipt': decode_error}
    # Migration is an explicitly physical-only transition; a completed final
    # deploy must not emit a successful audit exit code while SQL is unknown.
    return state == 'VALIDADO_RUNTIME' or (operation == 'migrate' and
        state == 'NO_VERIFICADO' and reason == 'INTEGRAL_IOL_AUDIT_NOT_APPLIED')


def _verify_key_fingerprint(keypath, expected):
    """Compare the exact ephemeral identity's OpenSSH fingerprint before connecting."""
    require(type(expected) is str and re.fullmatch(r'[a-f0-9]{64}', expected)
            and expected != '0'*64, 'SSH_KEY_FINGERPRINT_INVALID')
    try:
        result = subprocess.run(['/usr/bin/ssh-keygen', '-l', '-E', 'sha256', '-f', str(keypath)],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10,
                                env={'PATH':'/usr/bin:/bin','LC_ALL':'C'})
        match = re.fullmatch(rb'[0-9]{1,6} SHA256:([A-Za-z0-9+/]{43}) [^\r\n]{1,4096}\n', result.stdout)
        require(result.returncode == 0 and match is not None, 'SSH_KEY_FINGERPRINT_UNVERIFIED')
        fingerprint = base64.b64decode(match.group(1)+b'=', validate=True)
        require(base64.b64encode(fingerprint).rstrip(b'=') == match.group(1), 'SSH_KEY_FINGERPRINT_UNVERIFIED')
    except (OSError, subprocess.TimeoutExpired, TypeError, ValueError):
        raise ValueError('SSH_KEY_FINGERPRINT_UNVERIFIED') from None
    require(fingerprint.hex() == expected, 'SSH_KEY_FINGERPRINT_MISMATCH')


@contextmanager
def connection(env, *, expected_key_fingerprint=None):
    from scripts import rc6_droplet_identity_guard as identity
    host, user, key, known = connection_values(env)
    # The two expected selectors must come from the protected environment
    # (mapped production secret aliases), not a dispatch input or fallback.
    expected_id, expected_region = identity.validate_expected_identity(
        env.get('RC6_EXPECTED_DO_ID'), env.get('RC6_EXPECTED_DO_REGION'))
    with tempfile.TemporaryDirectory(prefix='porota-ssh-') as temporary:
        keypath, hostpath = Path(temporary)/'key', Path(temporary)/'known_hosts'
        for path, value in ((keypath, key), (hostpath, known)):
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                         getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                stream.write(value.rstrip()+'\n')
                os.fchmod(stream.fileno(), 0o600)
        if expected_key_fingerprint is not None:
            _verify_key_fingerprint(keypath, expected_key_fingerprint)
        # Only the exact ephemeral private key and provided host pins can
        # authenticate. IdentitiesOnly/StrictHostKeyChecking alone still allow
        # agent/global-known-hosts and other ambient authentication sources.
        # Do not clear explicit forwarding: the separately scoped authenticated
        # dashboard uses a local -L argument with this same connection.
        options = ['-F', '/dev/null', '-i', str(keypath), '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                   '-o', 'IdentityAgent=none', '-o', 'StrictHostKeyChecking=yes',
                   '-o', 'UserKnownHostsFile='+str(hostpath), '-o', 'GlobalKnownHostsFile=/dev/null',
                   '-o', 'UpdateHostKeys=no', '-o', 'VerifyHostKeyDNS=no', '-o', 'KnownHostsCommand=none',
                   '-o', 'PreferredAuthentications=publickey', '-o', 'PubkeyAuthentication=yes',
                   '-o', 'PasswordAuthentication=no', '-o', 'KbdInteractiveAuthentication=no',
                   '-o', 'GSSAPIAuthentication=no', '-o', 'HostbasedAuthentication=no',
                   '-o', 'ControlMaster=no', '-o', 'ControlPath=none',
                   '-o', 'ProxyCommand=none', '-o', 'ProxyJump=none',
                   '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=3']
        ssh = ['/usr/bin/ssh', *options, user+'@'+host]
        # Reuse the existing bounded metadata verifier over the exact
        # strict-pinned SSH connection before any caller can upload, start a
        # dashboard tunnel, or mutate. Only a fixed success code is accepted;
        # no raw remote stdout or stderr enters logs or receipts.
        result = ssh_run(ssh, ['/usr/bin/python3', '-I', '-B', '-',
                               '--expected-id', expected_id, '--expected-region', expected_region,
                               '--require-fixed-account'],
                         data=(REPO/'scripts/rc6_droplet_identity_guard.py').read_bytes(), timeout=20)
        require(result.returncode == 0 and result.stdout == b'RC6_DROPLET_IDENTITY=GREEN\n',
                'DROPLET_IDENTITY_UNVERIFIED')
        yield ssh, ['/usr/bin/scp', *options], user+'@'+host


def ssh_run(ssh, command, *, data=None, timeout=180):
    try:
        return subprocess.run([*ssh, shlex.join([str(x) for x in command])], input=data,
                              capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        raise ValueError('SSH_TRANSPORT_FAILED') from None


# The remote staging probe precedes upload of the verified source bundle.
# Embed only the pure, reviewed size-independent inode predicate from checkout.
STAGE_CREATE = ('import os,pwd,pathlib,shutil,stat,tempfile,sys\n'
                + inspect.getsource(inode_reserve_satisfied) + '''
uid=os.getuid()
assert uid==os.geteuid() and uid>0
home=pathlib.Path(pwd.getpwuid(uid).pw_dir)
base=home/'.local/state/porota-rc6'
assert not any(p.is_symlink() for p in (base,*base.parents))
base.mkdir(mode=0o700,parents=True,exist_ok=True)
meta=base.stat()
assert meta.st_uid==uid and not meta.st_mode & 0o077
store=home/'.local/share/porota-rc6/docker'
probe=store
while not probe.exists(): probe=probe.parent
mode=sys.argv[2] if len(sys.argv)>2 else 'release'
assert mode in ('release','staging-only')
for path in ((base,) if mode=='staging-only' else (base,probe)):
 assert shutil.disk_usage(path).free>=int(sys.argv[1])
 if not inode_reserve_satisfied(os.statvfs(path), float(sys.argv[3])):
  raise SystemExit('HOST_STAGING_INODE_RESERVE')
print(tempfile.mkdtemp(prefix='stage.',dir=base))
''')

STAGE_REMOVE = '''import os,pathlib,shutil,stat,sys
p=pathlib.Path(sys.argv[1])
assert p.parent==pathlib.Path.home()/'.local/state/porota-rc6' and p.name.startswith('stage.')
assert not any(x.is_symlink() for x in (p,*p.parents))
assert p.stat().st_uid==os.getuid() and stat.S_ISDIR(p.stat().st_mode)
shutil.rmtree(p)
'''


SCHEDULER_UNIT_PROBE = '''import os,pathlib,pwd,sys
account=pwd.getpwuid(os.getuid())
assert account.pw_uid==os.geteuid()>0 and len(sys.argv)==2
roles={'health':('porota-iol-oauth-health-rc6.service','--verify-iol-rest'),
       'paper_opening':('porota-preopen-rc6.service','--revalidate-paper-gate')}
unit=sys.argv[1]
launcher=pathlib.Path(account.pw_dir)/'.local/state/porota-rc6/scheduler-dispatch.py'
args=['/usr/bin/python3','-B',str(launcher)]
args+=['--refresh-release-evidence'] if unit=='release_evidence' else ['--unit',*roles[unit]]
os.chdir('/opt/porota-trading')
os.execve(args[0],args,{'HOME':account.pw_dir,'USER':account.pw_name,'LOGNAME':account.pw_name,
           'PATH':'/usr/bin:/bin:/usr/sbin:/sbin','POROTA_RUNTIME_BACKEND':'ROOTLESS','PYTHONDONTWRITEBYTECODE':'1'})
'''


def iol_rest_units(ssh, installer, mode):
    result = ssh_run(ssh, ['/usr/bin/sudo', '-n', '--', '/usr/bin/python3', '-I', '-B', '-', mode],
                     data=installer, timeout=360 if mode == 'retire-collector' else 120)
    receipt = decode_receipt(result.stdout) if result.stdout else {}
    if not (result.returncode == 0 and receipt.get('source') == 'IOL_REST'
            and receipt.get('state') == {'install': 'EFFECTIVE', 'preflight': 'PREFLIGHT_OK', 'retire-collector': 'COLLECTOR_FENCED'}[mode]):
        reason = receipt.get('reason')
        if not isinstance(reason, str) or not re.fullmatch(r'IOL_[A-Z_]+', reason):
            reason = 'IOL_UNIT_' + mode.upper() + '_UNVERIFIED'
        raise IOLUnitFailure(reason, receipt.get('checks'))
    return receipt


def paper_opening_diagnostics(command, release):
    from rc6_paper_admission_gate import IOL_T10_STATES
    from rc6_scheduler_snapshot import instant
    from scripts.porota_rootless_jobs import PREOPEN_RED_KEYS

    details = {}
    for key in ('source_sha', 'source_tree', 'image_id'):
        if key in command:
            require(command[key] == release[key], 'RUNTIME_RELEASE_MISMATCH')
            details[key] = release[key]
    for key in ('checked_at_utc', 'checked_at_ar'):
        checked = instant(command.get(key))
        if checked is not None:
            details[key] = checked.isoformat()
    t10 = command.get('t10_state')
    if isinstance(t10, str) and t10 in IOL_T10_STATES:
        details['t10_state'] = t10
    if command.get('t10_timer_state') == 'T10_TIMER_NOT_READY':
        details['t10_timer_state'] = 'T10_TIMER_NOT_READY'
    names = command.get('preopen_red_checks')
    if (isinstance(names, list) and 0 < len(names) <= len(PREOPEN_RED_KEYS)
            and all(isinstance(name, str) and name in PREOPEN_RED_KEYS for name in names)):
        details['preopen_red_checks'] = names
        reasons = command.get('preopen_red_reasons')
        if isinstance(reasons, dict):
            details['preopen_red_reasons'] = {
                name: code for name, code in reasons.items() if name in names
                and isinstance(code, str) and re.fullmatch(r'(?:BYMA_WATCH_|BYMA_AUTHORITY_|BYMA_PENDING_|BYMA_DRY_|IOL_)[A-Z_0-9]{1,73}', code)
            }
    return details


def scheduler_postflight(ssh, release, role, source):
    unverified = {'state': 'NO_VERIFICADO', 'source': source, 'role': role}
    try:
        proc = ssh_run(ssh, ['/usr/bin/python3', '-I', '-B', '-c', SCHEDULER_UNIT_PROBE, role],
                       timeout=600 + SOURCE_CYCLE_WAIT_SECONDS if role == 'release_evidence' else 220)
    except ValueError:
        return {**unverified, 'reason': 'SCHEDULER_PROBE_TRANSPORT_UNAVAILABLE'}
    try:
        receipt = decode_receipt(proc.stdout)
    except ValueError:
        return {**unverified, 'reason': 'SCHEDULER_PROBE_RECEIPT_INVALID'}
    for name, reason in (('source_sha', 'RUNTIME_RELEASE_MISMATCH'),
                         ('image_id', 'RUNTIME_RELEASE_MISMATCH'),
                         ('real_orders_sent', 'RUNTIME_PAPER_ZERO_UNVERIFIED')):
        if name in receipt:
            expected = 0 if name == 'real_orders_sent' else release[name]
            require(type(receipt[name]) is type(expected) and receipt[name] == expected, reason)
    failure = receipt.get('failure_signature')
    if failure in ('SCHEDULER_DAEMON_CHANGED', 'SCHEDULER_RUNTIME_STOPPED', 'PAPER_DATABASE_SAFETY',
                   'DATABASE_REPLACED', 'IOL_RELEASE_DATABASE_IDENTITY_UNVERIFIED',
                   'IOL_RELEASE_DATABASE_IDENTITY_CHANGED', 'PAPER_RELEASE_DATABASE_IDENTITY_UNVERIFIED',
                   'PAPER_RELEASE_DATABASE_IDENTITY_CHANGED'):
        raise ValueError(failure)
    commands = receipt.get('commands') or []
    if (proc.returncode in (0, 2) and receipt.get('state') == 'EXECUTED'
            and receipt.get('schema') == 'porota.rootless.job.v1'
            and all(key in receipt for key in ('source_sha', 'image_id', 'real_orders_sent'))
            and isinstance(commands, list) and len(commands) == 1 and type(commands[0]) is dict
            and commands[0].get('source') == source and type(commands[0].get('exit_code')) is int
            and commands[0]['exit_code'] == proc.returncode):
        evidence = {'state': 'OBSERVED', 'source': source, 'role': role, 'exit_code': proc.returncode}
        for field in ('result', 'reason'):
            code = commands[0].get(field)
            if isinstance(code, str) and re.fullmatch(r'[A-Z_0-9]{1,96}', code):
                evidence[field] = code
        http_status = commands[0].get('http_status')
        if type(http_status) is int and 100 <= http_status <= 599:
            evidence['http_status'] = http_status
        if role == 'paper_opening':
            evidence.update(paper_opening_diagnostics(commands[0], release))
        if role == 'release_evidence':
            for key in ('source_sha', 'source_tree', 'image_id', 'attempt'):
                if key in receipt:
                    evidence[key] = receipt[key]
            require(all(evidence.get(key) == release[key] for key in ('source_sha', 'source_tree', 'image_id')),
                    'RUNTIME_RELEASE_MISMATCH')
            evidence['details'] = _evidence_row(commands[0].get('details'))
            evidence['fund_collection'] = commands[0].get('fund_collection')
            evidence['fund_collection_receipt'] = commands[0].get('fund_collection_receipt')
            from scripts.porota_rootless_jobs import release_evidence_valid
            require(release_evidence_valid(evidence, release['source_sha']), 'RELEASE_EVIDENCE_RECEIPT_UNVERIFIED')
        return evidence
    reason = (failure if isinstance(failure, str) and re.fullmatch(r'[A-Z_0-9]{1,96}', failure)
              else 'SCHEDULER_PROBE_CONTRACT_UNVERIFIED')
    evidence = {**unverified, 'reason': reason, 'exit_code': proc.returncode}
    if role == 'release_evidence' and reason in {
            'LEARNING_RELEASE_REFRESH_INCOMPLETE', 'LEARNING_RELEASE_RECEIPT_INVALID',
            'LEARNING_RELEASE_RECEIPT_OVERSIZE'} and 'learning_failure' in receipt:
        from scripts.porota_rootless_jobs import learning_failure_receipt_valid
        diagnostics = receipt['learning_failure']
        if learning_failure_receipt_valid(diagnostics, release):
            evidence['learning_failure'] = diagnostics
        else:
            evidence['diagnostic_error'] = 'LEARNING_FAILURE_RECEIPT_INVALID'
    return evidence


def release_evidence_postflight(ssh, release):
    deadline = time.monotonic() + SOURCE_CYCLE_WAIT_SECONDS
    while True:
        result = scheduler_postflight(ssh, release, 'release_evidence', 'RC6_RELEASE_EVIDENCE')
        if (result.get('state'), result.get('reason'), result.get('exit_code')) != (
                'NO_VERIFICADO', 'OWNER_BUSY', 1):
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return result
        # OWNER_BUSY is emitted before any evidence producer runs.
        time.sleep(min(SOURCE_CYCLE_WAIT_INTERVAL, remaining))


def installed_iol_postflight(ssh, stage, release, attempt, operation, *, timeout):
    command = ['python3', '-B', stage+'/source/scripts/porota_rootless_host.py', operation,
               '--source-sha', release['source_sha'], '--source-tree', release['source_tree'], '--attempt', attempt]
    try:
        proc = ssh_run(ssh, command, timeout=timeout)
        proof = decode_receipt(proc.stdout)
    except ValueError:
        return {'status': 'NO_VERIFICADO', 'reason': 'INSTALLED_POSTFLIGHT_TRANSPORT_UNAVAILABLE'}
    if proc.returncode == 0 and all(proof.get(key) == release[key] for key in ('source_sha', 'source_tree', 'image_id')):
        return proof
    reason = proof.get('failure_signature')
    failure = {'status': 'NO_VERIFICADO',
               'reason': reason if isinstance(reason, str) and re.fullmatch(r'[A-Z_0-9]{1,96}', reason)
                         else 'INSTALLED_POSTFLIGHT_RECEIPT_UNVERIFIED'}
    # The host exports a typed Docker error, never CLI text. Preserve it at
    # the integral postflight boundary instead of erasing the causal stage.
    from scripts.porota_rootless_host import DOCKER_OPERATIONS
    docker = proof.get('docker_failure')
    if (isinstance(docker, dict) and isinstance(docker.get('operation'), str)
            and docker['operation'] in {*DOCKER_OPERATIONS.values(), 'INFO', 'COMPOSE', 'OTHER'}
            and isinstance(docker.get('result'), str)
            and docker['result'] in {'EXIT_NONZERO', 'TIMEOUT', 'UNAVAILABLE'}):
        code = docker.get('returncode')
        if code is None or (type(code) is int and -255 <= code <= 255):
            failure['docker_failure'] = {'operation': docker['operation'],
                                         'result': docker['result'], 'returncode': code}
    return failure


def runner_isolated_replay(release_dir, release, physical):
    """Replay the exact physically installed image on the Actions runner.

    The live Droplet supplies the independently verified installed image ID;
    only the already verified immutable archive is loaded here. No rebuild,
    network, operational volume or provider access is introduced. This
    preserves the native fixture gate without competing with the 2-vCPU host.
    """
    from scripts.rc6_iol_installed_replay import workspace_volume
    from scripts.porota_rootless_host import Hold
    from scripts.rc6_iol_offhost import FCI_NATIVE_MIN_CASES, fixture_execution_valid

    cid = None
    volume = None
    image = release['image_id']
    label = 'rc6-iol-offhost-postflight-' + str(physical.get('attempt', ''))
    base = {'source_sha': release['source_sha'], 'source_tree': release['source_tree'],
            'image_id': image, 'attempt': physical.get('attempt'),
            'execution_location': 'GITHUB_ACTIONS_RUNNER', 'dataset': 'SYNTHETIC_ISOLATED'}

    def docker(*args, timeout=30):
        proc = subprocess.run(['docker', *args], capture_output=True, timeout=timeout)
        require(proc.returncode == 0, 'RUNNER_REPLAY_DOCKER_FAILED')
        return proc.stdout

    def owned():
        row, = json.loads(docker('container', 'inspect', cid))
        require(row.get('Id') == cid and row.get('Image') == image
                and (row.get('Config', {}).get('Labels') or {}).get('io.porota.scope') == label,
                'RUNNER_REPLAY_CONTAINER_IDENTITY_UNVERIFIED')
        return row

    failure = None
    try:
        require(physical.get('state') == 'VALIDADO_RUNTIME'
                and physical.get('real_orders_sent') == 0
                and _matches_installed(base, physical),
                'RUNNER_REPLAY_INSTALLED_RELEASE_MISMATCH')
        # execute verified the archive before transfer; check immutable
        # archive and configuration again immediately before loading on runner.
        from scripts.porota_release import verify_release
        verify_release(release_dir, expected_sha=release['source_sha'],
                       expected_tree=release['source_tree'], expected_image_id=image)
        docker('image', 'load', '--input', str(release_dir/'porota-predeploy-image.tar.gz'), timeout=180)
        loaded = docker('image', 'inspect', '-f', '{{.Id}}', image).decode().strip()
        require(loaded == image, 'RUNNER_REPLAY_IMAGE_ID_UNVERIFIED')
        cid = docker('container', 'create', '--pull', 'never', '--label', 'io.porota.scope='+label,
                     '--network', 'none', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges:true',
                     '--user', '0:0', '--cpus', '0.75', '--memory', '512m', '--pids-limit', '96',
                     '--mount', 'type=volume,dst=/tmp', '--env', 'TMPDIR=/tmp',
                     '--env', 'POROTA_IOL_OFFHOST_IPC=1', '--no-healthcheck', '--entrypoint', 'python',
                     image, '-B', '-m', 'scripts.rc6_iol_installed_replay').decode().strip()
        require(bool(re.fullmatch(r'[a-f0-9]{64}', cid)), 'RUNNER_REPLAY_CONTAINER_ID_INVALID')
        volume = workspace_volume(owned())
        output = docker('container', 'start', '--attach', cid, timeout=385)
        state = owned()['State']
        require(state.get('OOMKilled') is False and state.get('ExitCode') == 0,
                'RUNNER_REPLAY_FIXTURE_PROCESS_UNVERIFIED')
        result = decode_receipt(output)
        require(result.get('schema') == 'porota.iol.focus.v1' and
                fixture_execution_valid(result.get('fixture_execution'), result),
                'RUNNER_REPLAY_FIXTURE_RECEIPT_UNVERIFIED')
        native = result.get('native_fund_paper', {})
        if result.get('status') == 'PASS':
            require(isinstance(native, dict) and
                    all(type(native.get(k)) is int for k in ('collected','executed','skipped','failed'))
                    and native['collected'] >= FCI_NATIVE_MIN_CASES
                    and native['executed'] == native['collected'] and native['skipped'] == native['failed'] == 0
                    and native.get('status') == 'PASS', 'RUNNER_REPLAY_NATIVE_FUND_NOT_EXERCISED')
        result.update(base, network='NONE', operational_mounts=0, real_orders_sent=0,
                      workspace='DISPOSABLE_CONTAINER', observed_at=datetime.now(timezone.utc).isoformat())
    except (ValueError, Hold, OSError, subprocess.SubprocessError, KeyError, TypeError) as exc:
        failure = str(exc) if isinstance(exc, (ValueError, Hold)) and re.fullmatch(r'[A-Z_0-9]{1,96}', str(exc)) else type(exc).__name__
        result = {**base, 'status': 'NO_VERIFICADO', 'reason': failure}
    finally:
        if cid and re.fullmatch(r'[a-f0-9]{64}', cid):
            try:
                row = owned()
                if row['State'].get('Running') is True:
                    docker('container', 'stop', '--time', '5', cid)
                if volume is not None:
                    require(workspace_volume(owned()) == volume, 'RUNNER_REPLAY_WORKSPACE_CHANGED')
                    docker('container', 'rm', '--volumes', cid)
                    require(volume not in docker('volume','ls','--quiet','--filter','name='+volume).decode().splitlines(),
                            'RUNNER_REPLAY_WORKSPACE_NOT_REMOVED')
                    result['fixture_storage'] = {'kind': 'ANONYMOUS_LOCAL_VOLUME', 'mounted': 1, 'remaining': 0}
                else:
                    docker('container', 'rm', cid)
            except (ValueError, Hold, OSError, subprocess.SubprocessError, KeyError, TypeError):
                result = {**base, 'status': 'NO_VERIFICADO', 'reason': 'RUNNER_REPLAY_CLEANUP_UNVERIFIED'}
    return result


def execute(operation, repository, release_dir=None, *, env=None, fi_admin=None):
    from scripts.porota_release import ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS

    env = os.environ if env is None else env
    require(operation in {'inspect', 'prepare', 'deploy', 'migrate'}, 'HOST_OPERATION_INVALID')
    if fi_admin is not None:
        from scripts.porota_rootless_host import fi_admin_request, Hold
        require(operation == 'deploy' and type(fi_admin) is dict and
                set(fi_admin) == {'target_sha256', 'approval_comment_id', 'plan_sha256'}, 'FI_ADMIN_REQUEST_INVALID')
        try:
            require(fi_admin_request(fi_admin['target_sha256'], fi_admin['approval_comment_id'],
                                     fi_admin['plan_sha256']) == fi_admin, 'FI_ADMIN_REQUEST_INVALID')
        except Hold as error:
            raise ValueError('FI_ADMIN_REQUEST_INVALID') from error
    repository = Path(repository).resolve()
    require(repository == REPO, 'HOST_CONTROL_CHECKOUT_MISMATCH')
    with connection(env) as (ssh, scp, target):
        if operation == 'inspect':
            proc = ssh_run(ssh, ['python3', '-B', '-', 'inspect', '--root', '/opt/porota-trading'],
                           data=(repository/'scripts/porota_rootless_setup.py').read_bytes())
            result = decode_receipt(proc.stdout)
            require(proc.returncode == 0 and result.get('host_mutations') == 0
                    and result.get('schema') == 'porota.rootless.inspect.v1', 'HOST_INSPECTION_UNVERIFIED')
            return result
        stage = None
        result = None
        iol_installer = None
        host_started = host_finished = False
        with tempfile.TemporaryDirectory(prefix='porota-control-source-') as temporary:
            if operation in {'deploy', 'migrate'}:
                require(release_dir is not None, 'RELEASE_DIRECTORY_REQUIRED')
                release_dir = Path(release_dir)
                require(release_dir.name == 'release', 'RELEASE_DIRECTORY_NAME_INVALID')
                release = decode_receipt((release_dir/'release.json').read_bytes())
                source = release_dir.parent/'source'
                require(source.is_dir() and not source.is_symlink(), 'VERIFIED_SOURCE_REQUIRED')
                from scripts.porota_actions_release import git, promotion_source
                from scripts.porota_release import verify_release
                from scripts.porota_rootless_host import Hold, download_evidence, read_regular
                verify_release(release_dir, expected_sha=release['source_sha'], expected_tree=release['source_tree'])
                if fi_admin is not None:
                    verify_fi_admin_approval(fi_admin, release, env)
                try:
                    raw_download = read_regular(release_dir.parent/'download.json', 4096)
                    download = download_evidence(raw_download, release)
                    # Reuse the tested-tree check from artifact acquisition and
                    # attest the distinct deployment commit before any upload.
                    require(promotion_source(repository, release['source_sha']) ==
                            (release['source_sha'], release['source_tree'])
                            and download['deployment_sha'] == git(repository, 'rev-parse', 'HEAD'),
                            'DOWNLOAD_DEPLOYMENT_CHECKOUT_MISMATCH')
                except Hold as exc:
                    raise ValueError(str(exc)) from None
                except subprocess.CalledProcessError:
                    raise ValueError('DEPLOYMENT_CHECKOUT_UNVERIFIED') from None
                try:
                    raw_manifest = read_regular(release_dir/'porota-deploy-bundle-v2-manifest.json', 2*1024**2)
                    require(hashlib.sha256(raw_manifest).hexdigest() ==
                            release['members']['porota-deploy-bundle-v2-manifest.json']['sha256'],
                            'HOST_DISK_POLICY_MANIFEST_MISMATCH')
                    min_inode = verified_inode_minimum(read_regular(source/DISK_POLICY_PATH, 65536),
                                                       raw_manifest)
                except (OSError, KeyError, ValueError, TypeError, Hold):
                    raise ValueError('HOST_DISK_POLICY_UNVERIFIED') from None
                verified_download = Path(temporary)/'download.json'
                verified_download.write_bytes(raw_download)
                installer_path = source/'scripts/rc6_iol_rest_units.py'
                require(installer_path.is_file(), 'IOL_OBSERVATION_UNIT_INSTALLER_REQUIRED')
                if installer_path.is_file():
                    iol_installer = read_regular(installer_path, 65536)
                    try:
                        iol_rest_units(ssh, iol_installer, 'preflight')
                    except ValueError as exc:
                        blocked = {'state': 'BLOQUEADO', 'phase': 'IOL_UNIT_PREFLIGHT',
                                   'failure_signature': str(exc)}
                        if isinstance(exc, IOLUnitFailure) and exc.checks:
                            blocked['iol_unit_checks'] = exc.checks
                        raise HostFailure(str(exc), blocked) from exc
                required = (release['members']['porota-predeploy-image.tar.gz']['bytes']
                            + 2*release['image_size_bytes']
                            + 2*release['members']['porota-deploy-bundle-v2.tgz']['bytes']
                            + len(raw_download) + 2147483648)
            else:
                source = Path(temporary)/'source'
                (source/'scripts').mkdir(parents=True)
                for name in ('porota_rootless_setup.py', 'porota_rootless_host.py'):
                    shutil.copyfile(repository/'scripts'/name, source/'scripts'/name)
                required = 2147483648
                try:
                    min_inode = inode_minimum(load_policy(repository/DISK_POLICY_PATH))
                except (OSError, KeyError, ValueError, TypeError):
                    raise ValueError('HOST_DISK_POLICY_UNVERIFIED') from None
            # Actual free bytes and available inodes on staging and Docker filesystems BEFORE upload.
            required += sum(p.stat().st_size for p in source.rglob('*') if p.is_file())
            created = ssh_run(ssh, ['python3', '-I', '-B', '-c', STAGE_CREATE,
                                    str(required), 'release', str(min_inode)])
            require(created.returncode == 0, 'HOST_STAGING_OR_DISK_PREFLIGHT_FAILED')
            stage = created.stdout.decode().strip()
            validate_stage(stage)
            try:
                upload = [str(source)]
                if operation in {'deploy', 'migrate'}:
                    upload.extend((str(release_dir), str(verified_download)))
                try:
                    sent = subprocess.run([*scp, '-r', *upload, target+':'+stage+'/'],
                                          capture_output=True, timeout=900)
                except (OSError, subprocess.TimeoutExpired):
                    raise ValueError('RELEASE_TRANSFER_FAILED') from None
                require(sent.returncode == 0, 'RELEASE_TRANSFER_FAILED')
                helper = 'porota_rootless_host.py' if operation == 'deploy' else 'porota_rootless_setup.py'
                command = ['python3', '-B', stage+'/source/scripts/'+helper, operation,
                           '--root', '/opt/porota-trading']
                if operation in {'deploy', 'migrate'}:
                    attempt = env.get('GITHUB_RUN_ID', '')+'-'+env.get('GITHUB_RUN_ATTEMPT', '')
                    require(bool(re.fullmatch(r'[1-9][0-9]*-[1-9][0-9]*', attempt)), 'ACTIONS_ATTEMPT_INVALID')
                    command += ['--release-dir', stage+'/release', '--source-sha', release['source_sha'],
                                '--source-tree', release['source_tree'], '--attempt', attempt]
                    if fi_admin is not None:
                        command += ['--admin-fi-target-sha256', fi_admin['target_sha256'],
                                    '--admin-fi-approval-comment', fi_admin['approval_comment_id'],
                                    '--admin-fi-plan-sha256', fi_admin['plan_sha256']]
                host_started = True
                try:
                    # The host permits 10 minutes for image loading and 20 for
                    # startup. Leave time for verification and final receipts.
                    proc = ssh_run(ssh, command, timeout=ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS)
                    if proc.returncode == 255:
                        raise ValueError('SSH_TRANSPORT_FAILED')
                except ValueError as exc:
                    result = {'state': 'NO_VERIFICADO', 'phase': 'TRANSPORT',
                              'staging_name': Path(stage).name,
                              'transfer_cleanup': 'RETAINED_COMMAND_OUTCOME_UNKNOWN'}
                    raise HostFailure(str(exc), result) from exc
                host_finished = True
                result = decode_receipt(proc.stdout)
                if operation in {'deploy', 'migrate'}:
                    try:
                        validate_runtime_receipt(result, release, proc.returncode, download=download, fi_admin=fi_admin,
                            require_paper_only=True, require_current_history=True)
                    except ValueError as exc:
                        raise HostFailure(str(exc), result) from exc
                    deployment_phases(result, host_verified=True)
                    # Apply the reviewed existing timer before collecting the
                    # installed inventory and today's technical projection.
                    # Otherwise their fresh timestamps would attest the old
                    # postclose calendar rather than this release's binding.
                    if iol_installer is not None:
                        try:
                            # Retire only after physical candidate proof. A
                            # blocked host preflight or failed image never
                            # disables the sole factual source timer.
                            result['collector_retirement'] = iol_rest_units(ssh, iol_installer, 'retire-collector')
                            result['iol_rest'] = iol_rest_units(ssh, iol_installer, 'install')
                            result['iol_rest']['collector'] = {'state': 'TIMER_MANAGED'}
                        except ValueError as exc:
                            if isinstance(exc, IOLUnitFailure) and exc.checks:
                                result['iol_unit_checks'] = exc.checks
                            raise HostFailure(str(exc), result) from exc
                    if operation == 'deploy' and result.get('market_provider') == 'IOL_REST':
                        result['installed_inventory'] = installed_iol_postflight(ssh, stage, release, attempt,
                                                                                'inventory', timeout=115)
                        result['synthetic_replay'] = runner_isolated_replay(release_dir, release, result)
                    try:
                        if operation == 'deploy':
                            result['paper_opening'] = scheduler_postflight(
                                ssh, release, 'paper_opening', 'PAPER_RELEASE_REVALIDATION')
                            if result.get('market_provider') == 'IOL_REST':
                                result['release_evidence'] = release_evidence_postflight(ssh, release)
                                require(result['release_evidence'].get('state') == 'OBSERVED'
                                        and result['release_evidence'].get('result') == 'REFRESHED',
                                        'RELEASE_EVIDENCE_REFRESH_INCOMPLETE')
                        if iol_installer is not None:
                            result['iol_rest']['health'] = scheduler_postflight(ssh, release, 'health', 'IOL_REST')
                    except ValueError as exc:
                        raise HostFailure(str(exc), result) from exc
                else:
                    if proc.returncode != 0:
                        raise HostFailure('ROOTLESS_PREPARATION_FAILED', result)
                return result
            finally:
                # Disconnecting SSH does not prove the remote writer stopped.
                # Preserve its source and package until a read-only observation
                # resolves that outcome; never delete live inputs on timeout.
                if stage and not (host_started and not host_finished):
                    pending_error = sys.exc_info()[1]
                    try:
                        cleaned = ssh_run(ssh, ['python3', '-I', '-B', '-c', STAGE_REMOVE, stage])
                        cleanup_state = ('COMPLETE' if cleaned.returncode == 0 else
                                         'NO_VERIFICADO' if cleaned.returncode == 255 else 'INCOMPLETE')
                    except ValueError:
                        cleanup_state = 'NO_VERIFICADO'
                    if result is not None:
                        result['transfer_cleanup'] = cleanup_state
                    if cleanup_state != 'COMPLETE' and pending_error is None:
                        raise HostFailure('TRANSFER_CLEANUP_INCOMPLETE', result or {
                            'state': 'NO_VERIFICADO', 'staging_name': Path(stage).name,
                            'transfer_cleanup': cleanup_state})


def read_local_receipt(path):
    try:
        return decode_receipt(path.read_bytes())
    except (OSError, ValueError):
        return {}


def read_local_dashboard_receipt(path):
    try:
        with path.open('rb') as stream:
            raw = stream.read(DASHBOARD_RECEIPT_MAX_BYTES + 1)
        return decode_dashboard_receipt(raw)
    except OSError:
        reason = 'DASHBOARD_RECEIPT_UNAVAILABLE'
    except (ValueError, RecursionError) as exc:
        reason = str(exc) if str(exc) in DASHBOARD_RECEIPT_ERRORS else 'DASHBOARD_RECEIPT_INVALID_JSON'
    return {'schema': DASHBOARD_RECEIPT_SCHEMA, 'state': 'NO_VERIFICADO', 'receipt_decode_error': reason}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('inspect', 'prepare', 'deploy', 'migrate', 'audit-promotion'))
    parser.add_argument('--repository', type=Path, default=Path.cwd())
    parser.add_argument('--release-dir', type=Path)
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--dashboard-receipt', type=Path)
    parser.add_argument('--promotion-operation', choices=('deploy', 'migrate'))
    parser.add_argument('--host-outcome')
    parser.add_argument('--dashboard-outcome')
    parser.add_argument('--admin-fi-target-sha256')
    parser.add_argument('--admin-fi-approval-comment')
    parser.add_argument('--admin-fi-plan-sha256')
    args = parser.parse_args()
    if args.operation == 'audit-promotion':
        if any((args.admin_fi_target_sha256, args.admin_fi_approval_comment, args.admin_fi_plan_sha256,
                )):
            parser.error('FI admin is deploy-only')
        if args.dashboard_receipt is None or args.promotion_operation is None:
            parser.error('audit-promotion requires --dashboard-receipt and --promotion-operation')
        result = read_local_receipt(args.receipt) or {'state': 'NO_VERIFICADO', 'real_orders_sent': None}
        dashboard = read_local_dashboard_receipt(args.dashboard_receipt)
        ok = audit_promotion(result, dashboard, operation=args.promotion_operation,
            host_succeeded=args.host_outcome == 'success' and result.get('state') == 'VALIDADO_RUNTIME',
            dashboard_succeeded=args.dashboard_outcome == 'success')
        args.receipt.parent.mkdir(parents=True, exist_ok=True)
        pending = args.receipt.with_suffix('.audit.tmp')
        pending.write_text(json.dumps(result, sort_keys=True) + '\n')
        pending.replace(args.receipt)
        print(json.dumps(result['deployment_phases'], sort_keys=True))
        raise SystemExit(0 if ok else 1)
    try:
        from scripts.porota_rootless_host import fi_admin_request, Hold
        try:
            fi_admin = fi_admin_request(args.admin_fi_target_sha256, args.admin_fi_approval_comment,
                                        args.admin_fi_plan_sha256)
        except Hold as error:
            raise ValueError('FI_ADMIN_REQUEST_INVALID') from error
        result = execute(args.operation, args.repository, args.release_dir, fi_admin=fi_admin)
        code = 0
    except (ValueError, OSError, KeyError) as exc:
        # No raw command, connection value, credential or stderr is published.
        reason = str(exc) if isinstance(exc, ValueError) and re.fullmatch(r'[A-Z_]+', str(exc)) else type(exc).__name__
        result = exc.receipt if isinstance(exc, HostFailure) else {}
        result.update(state='BLOQUEADO', transport_failure=reason)
        if args.operation in {'deploy', 'migrate'}:
            deployment_phases(result)
        result.setdefault('real_orders_sent', None)
        code = 1
    args.receipt.parent.mkdir(parents=True, exist_ok=True)
    args.receipt.write_text(json.dumps(result, sort_keys=True)+'\n')
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(code)


if __name__ == '__main__':
    main()

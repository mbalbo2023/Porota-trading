"""PAPER persisted Telegram ACK observation bound to an installed release.

Call only from the existing Actions host inventory under its shared release
lock, after verified_host. This module performs no Docker exec, transport,
provider request, migration, notification send or operational file write.
A valid receipt verifies a bounded aggregate observation, not delivery to a
recipient, release attribution of historical events, or promotion authority.
"""
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
import re
import stat

from scripts import rc6_telegram_ack_sql_audit as ack
from scripts.rc6_telegram_ack_sql_audit import audit_telegram_ack

SCHEMA = 'rc6.telegram-ack-postflight.v1'
SCOPE = 'INSTALLED_PAPER_PERSISTED_TELEGRAM_ACK_WINDOW_ONLY'
WINDOW_SCOPE = 'MAX_24H_AFTER_VALIDATED_MARKER_AND_OBSERVER_GENERATION_START'
WINDOW_US = 24 * 60 * 60 * 1_000_000
MARKER = 'data/deploy/CURRENT_STATE_V2.json'
HEX = re.compile(r'[0-9a-f]{64}\Z')
DOCKER_CLOCK = re.compile(r'(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})\Z')
RELEASE_FIELDS = ('source_sha', 'source_tree', 'image_id', 'attempt')
ACK_COUNTERS = ('total', 'valid_acks', 'valid_acks_in_window', 'valid_acks_for_window_events',
                'events_created_in_window', 'pending_due', 'expired_sending', 'invalid_ack_rows', 'invalid_queue_rows')


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def _need(ok):
    if not ok:
        raise ValueError('POSTFLIGHT_IDENTITY_UNVERIFIED')


def _clock(value):
    stamp = ack._micros(value)
    _need(stamp is not None)
    return stamp


def _receipt_clock(value):
    _need(type(value) is str)
    parsed = _clock(value)
    _need(ack._stamp(parsed) == value)
    return parsed


def _generation_clock(raw):
    if type(raw) is not str or (match := DOCKER_CLOCK.fullmatch(raw)) is None:
        raise ValueError('OBSERVER_GENERATION_UNVERIFIED')
    # Docker uses nanoseconds, SQLite proof uses microseconds. Round the lower
    # time boundary UP so no event before the real generation can enter it.
    digits = (match[2] or '').ljust(9, '0')
    return _clock(match[1] + '.' + digits[:6] + match[3]) + int(digits[6:] != '000')


def _coordinates(current, host_api):
    _need(type(current) is dict and current.get('state') == 'VALIDADO_RUNTIME'
          and host_api.paper_only_runtime(current) and current.get('market_provider') == 'IOL_REST'
          and current.get('operating_mode') == 'PRODUCTION_PAPER' and current.get('execution_mode') == 'SIMULATION'
          and type(current.get('real_orders_sent')) is int and current['real_orders_sent'] == 0)
    result = {}
    for field, pattern in zip(RELEASE_FIELDS, (host_api.SHA, host_api.SHA, host_api.IMAGE_ID, host_api.ATTEMPT)):
        value = current.get(field)
        _need(type(value) is str and pattern.fullmatch(value) is not None)
        result[field] = value
    roles = current.get('roles')
    _need(type(roles) is dict and set(roles) == {'observer','dashboard'}
          and all(type(cid) is str and host_api.CID.fullmatch(cid) for cid in roles.values()) and len(set(roles.values())) == 2)
    result['observer_cid'] = roles['observer']
    return result


def _marker(root, coordinates, host_api):
    path = host_api.no_alias(root / MARKER)
    def fingerprint(s):
        _need(stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_size <= 65536)
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    before = fingerprint(path.lstat())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    try:
        _need(fingerprint(os.fstat(fd)) == before)
        raw = bytearray()
        while len(raw) <= before[2]:
            part = os.read(fd, min(8192, before[2] + 1 - len(raw)))
            if not part:
                break
            raw.extend(part)
        _need(len(raw) == before[2] and fingerprint(os.fstat(fd)) == before
              and fingerprint(host_api.no_alias(path).lstat()) == before)
    finally:
        os.close(fd)
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            _need(key not in obj)
            obj[key] = value
        return obj
    marker = json.loads(raw, object_pairs_hook=unique)
    _need(type(marker) is dict and marker.get('candidate_sha') == coordinates['source_sha']
          and marker.get('candidate_tree_sha') == coordinates['source_tree'] and marker.get('image_id') == coordinates['image_id']
          and marker.get('validation_status') == 'VALIDATED_RUNTIME' and marker.get('mode') == 'PRODUCTION_PAPER'
          and marker.get('real_order_capability') == 'BLOCKED' and marker.get('real_order_routes') == 'NOT_CALLED'
          and marker.get('deployment_backend') == 'ROOTLESS_SPLIT' and marker.get('market_provider') == 'IOL_REST'
          and type(marker.get('real_orders_sent')) is int and marker['real_orders_sent'] == 0)
    return before, sha256(raw).hexdigest(), _clock(marker.get('recorded_at'))


def _generation(manager, current, cid):
    item = manager.check_role(current, 'observer')
    state = item.get('State')
    _need(item.get('Id') == cid and type(state) is dict and state.get('Running') is True
          and state.get('Restarting') is False and type(state.get('Pid')) is int and state['Pid'] > 0
          and type(item.get('RestartCount')) is int and item['RestartCount'] >= 0)
    return state['Pid'], state['StartedAt'], item['RestartCount'], _generation_clock(state['StartedAt'])


def _bound_release(manager, current, coordinates, host_api):
    observed, release = host_api.read_release_state(manager.identity)
    _need(observed == current and _coordinates(observed, host_api) == coordinates
          and all(release.get(field) == coordinates[field] for field in RELEASE_FIELDS[:3]))


def _empty():
    return {'schema': SCHEMA, 'scope': SCOPE, 'window_scope': WINDOW_SCOPE,
            'state': 'NO_VERIFICADO', 'reason': 'INSTALLED_TELEGRAM_RUNTIME_IDENTITY_UNVERIFIED',
            **dict.fromkeys((*RELEASE_FIELDS, 'observer_cid', 'marker_sha256', 'database_identity_sha256',
                            'marker_recorded_at', 'observer_started_at', 'observer_restart_count',
                            'window_started_at', 'observed_at', 'sql_ack', 'real_orders_sent')),
            'runtime_identity_state': 'NO_VERIFICADO', 'read_only': True, 'provider_requests': 0,
            'admission_authority': False, 'recipient_verification_state': 'NO_VERIFICADO',
            'release_delivery_binding_state': 'NO_VERIFICADO'}


def observe_telegram_postflight(manager, current, *, host_api, now=None):
    """Under caller's existing shared release lock; no physical action in tests.

    Reobserve exact private release, installed observer generation, marker,
    and database identity around the existing single-snapshot SQL audit.
    The composition root supplies its existing host API; this observer never imports it.
    A changed identity discards all result counts. Never use a claimed window
    before the validated marker or current observer generation.
    """
    result = _empty()
    try:
        coordinates = _coordinates(current, host_api)
        result.update(coordinates)
        _bound_release(manager, current, coordinates, host_api)
        marker = _marker(manager.root, coordinates, host_api)
        generation = _generation(manager, current, coordinates['observer_cid'])
        database = manager.root / host_api.DB_RELATIVE
        before = host_api.database_snapshot(database)
        _need(before == current.get('database'))
        cut = _clock(datetime.now(timezone.utc) if now is None else now)
        _need(max(marker[2], generation[3]) <= cut)
        start = max(marker[2], generation[3], cut - WINDOW_US)
        sql = audit_telegram_ack(database, since=ack._stamp(start), now=ack._stamp(cut))
        # Actual SQL may be unavailable or contradictory; do not discard that
        # outcome if the physical identities remain intact.
        _need(host_api.database_snapshot(database) == before and _marker(manager.root, coordinates, host_api) == marker
              and _generation(manager, current, coordinates['observer_cid']) == generation)
        _bound_release(manager, current, coordinates, host_api)
        candidate = {**result, 'state': sql['state'], 'reason': sql['reason'], 'runtime_identity_state': 'OBSERVED',
                     'marker_sha256': marker[1], 'database_identity_sha256': _digest(before),
                     'marker_recorded_at': ack._stamp(marker[2]), 'observer_started_at': ack._stamp(generation[3]),
                     'observer_restart_count': generation[2], 'window_started_at': ack._stamp(start),
                     'observed_at': ack._stamp(cut), 'sql_ack': sql, 'real_orders_sent': sql['real_orders_sent']}
        if telegram_postflight_valid(candidate,current,host_api=host_api):
            return candidate
    except Exception:
        # Diagnostic-only fixed reason: never expose a DB path, private IDs,
        # log/error text, Docker Config/Env or exception content.
        pass
    return result


def _count(value):
    return type(value) is int and 0 <= value <= 2**63-1


def _counts_valid(outbox, start, cut):
    if (type(outbox) is not dict or set(outbox) != {*ACK_COUNTERS, 'counts','latest_valid_ack_at'}
            or not all(_count(outbox[k]) and outbox[k] <= outbox['total'] for k in ACK_COUNTERS)):
        return False
    counts = outbox['counts']
    if (type(counts) is not dict or set(counts) != set(ack.STATES) or not all(_count(v) for v in counts.values())
            or sum(counts.values()) != outbox['total']):
        return False
    n, in_window, current = (outbox[k] for k in ('valid_acks','valid_acks_in_window','valid_acks_for_window_events'))
    latest = outbox['latest_valid_ack_at']
    return (0 <= current <= in_window <= n <= counts['SENT'] and current <= outbox['events_created_in_window']
            and outbox['pending_due'] <= counts['PENDING'] and outbox['expired_sending'] <= counts['SENDING']
            and outbox['invalid_ack_rows'] >= counts['SENT'] - n and outbox['invalid_queue_rows'] >= counts['UNKNOWN']
            and (latest is None if n == 0 else (_receipt_clock(latest) <= cut and (_receipt_clock(latest) >= start) == bool(in_window))))


def _worker_valid(worker, cut):
    if type(worker) is not dict:
        return False
    if worker.get('state') == 'NO_VERIFICADO':
        return set(worker) == {'state','reason'} and worker['reason'] in {'WORKER_SOURCE_UNAVAILABLE','WORKER_RECEIPT_UNVERIFIED'}
    if (set(worker) != {'state','reason','published_state','heartbeat_at','heartbeat_age_s','cooldown_until'}
            or worker['state'] != 'OBSERVED' or worker['reason'] is not None or worker['published_state'] not in ack.WORKER_STATES):
        return False
    expected = (cut-_receipt_clock(worker['heartbeat_at']))/1_000_000
    age = worker['heartbeat_age_s']
    return (expected >= 0 and type(age) in (int,float) and math.isfinite(age) and age == expected
            and (worker['cooldown_until'] is None or _receipt_clock(worker['cooldown_until']) is not None))


def _ack_valid(sql, start, cut):
    if (type(sql) is not dict or set(sql) != set(ack._proof()) or sql['schema'] != ack.SCHEMA or sql['scope'] != ack.SCOPE
            or sql['read_only'] is not True or type(sql['provider_requests']) is not int or sql['provider_requests'] != 0
            or sql['recipient_verification_state'] != 'NO_VERIFICADO' or sql['release_delivery_binding_state'] != 'NO_VERIFICADO'
            or _receipt_clock(sql['window_started_at']) != start or _receipt_clock(sql['observed_at']) != cut
            or type(sql['query_only']) is not bool or type(sql['snapshot_transaction']) is not bool
            or not _worker_valid(sql['worker'], cut)):
        return False
    state, reason, outbox = (sql[k] for k in ('state','reason','outbox'))
    if outbox is None:
        return (sql['real_orders_sent'] is None and sql['ack_window_state'] == 'NO_VERIFICADO'
                and sql['worker']['state'] == 'NO_VERIFICADO'
                and ((state == 'NO_VERIFICADO' and reason == 'TELEGRAM_ACK_SOURCE_UNAVAILABLE' and not sql['snapshot_transaction'])
                  or (state == 'BLOQUEADO' and reason == 'PAPER_LEDGER_ZERO_UNVERIFIED' and sql['snapshot_transaction'] and sql['query_only'])))
    if not (sql['snapshot_transaction'] and sql['query_only'] and type(sql['real_orders_sent']) is int
            and sql['real_orders_sent'] == 0 and _counts_valid(outbox,start,cut)):
        return False
    if outbox['invalid_ack_rows'] or outbox['invalid_queue_rows']:
        return state == 'BLOQUEADO' and reason == 'PERSISTED_OUTBOX_CONTRADICTION' and sql['ack_window_state']=='NO_VERIFICADO'
    window = ('ACK_PERSISTED_IN_WINDOW' if outbox['valid_acks_in_window'] else
              'NO_ACK_PERSISTED_IN_WINDOW' if outbox['events_created_in_window'] else 'NO_EVENTS_IN_WINDOW')
    return sql['ack_window_state'] == window and ((state=='OBSERVED' and reason is None and sql['worker']['state']=='OBSERVED')
           or (state=='NO_VERIFICADO' and reason=='WORKER_RECEIPT_UNVERIFIED' and sql['worker']['state']=='NO_VERIFICADO'))


def telegram_postflight_valid(receipt, current, *, host_api):
    """Check exact bounded schema and release coordinates; valid != OBSERVED.

    The consumer must independently bind its current host receipt/transport;
    this function does not authenticate a standalone caller-supplied JSON.
    Valid negative SQL evidence remains negative. No delivery is attested.
    """
    try:
        coords = _coordinates(current, host_api)
        _need(type(receipt) is dict and set(receipt) == set(_empty())
              and receipt['schema'] == SCHEMA and receipt['scope'] == SCOPE and receipt['window_scope'] == WINDOW_SCOPE
              and all(receipt[key] == value for key,value in coords.items())
              and receipt['runtime_identity_state'] == 'OBSERVED' and receipt['read_only'] is True
              and receipt['admission_authority'] is False and type(receipt['provider_requests']) is int and receipt['provider_requests'] == 0
              and receipt['recipient_verification_state'] == receipt['release_delivery_binding_state'] == 'NO_VERIFICADO'
              and type(receipt['marker_sha256']) is str and HEX.fullmatch(receipt['marker_sha256'])
              and receipt['database_identity_sha256'] == _digest(current['database']) and _count(receipt['observer_restart_count']))
        start, cut, marker, generation = (_receipt_clock(receipt[k]) for k in ('window_started_at','observed_at','marker_recorded_at','observer_started_at'))
        _need(start == max(marker,generation,cut-WINDOW_US) and start <= cut)
        sql = receipt['sql_ack']
        return (_ack_valid(sql,start,cut) and receipt['state'] == sql['state'] and receipt['reason'] == sql['reason']
                and type(receipt['real_orders_sent']) is type(sql['real_orders_sent']) and receipt['real_orders_sent'] == sql['real_orders_sent'])
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RuntimeError):
        return False

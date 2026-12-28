"""Bounded passive metrics from the exact installed RC6 IOL release."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import math
import os
from pathlib import Path
import time

from scripts.porota_rootless_host import DB_RELATIVE, ROLES, controller_roles, database_snapshot, decode, require


SCHEMA = "porota.rc6.installed-runtime-metrics.v1"
ROLE_RESOURCE_SCOPE = "BOUNDED_ROLE_RESOURCE_SNAPSHOT"
WORKER_RESOURCE_SCOPE = "EXACT_CONTROLLER_CHILDREN_BOUNDED_PROC_SAMPLE"
def measurement_phase(now):
    # The generic phase helper fails CLOSED on unavailable calendar. That
    # cannot justify a NOT_APPLICABLE performance window in audit evidence.
    from ak_byma_calendar import ANIOS_AUDITADOS, es_dia_habil_operativo
    from co_market_sessions_hf6 import BYMA_PAPER_SPOT, TZ, phase_for
    try:
        local = now.astimezone(TZ)
        if local.year not in ANIOS_AUDITADOS:
            return 'UNKNOWN'
        return phase_for(BYMA_PAPER_SPOT, local) if es_dia_habil_operativo(local.date()) else 'CLOSED'
    except (ValueError, TypeError, OSError, AttributeError):
        return 'UNKNOWN'


CONTAINER_PROBE = r'''
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import stat
import sys
import time

from bl_candle_engine import fingerprint
from cg_paper_workspace import artifact_root
from co_market_sessions_hf6 import TZ
from rc6_scheduler_snapshot import instant
from scripts.porota_rootless_host import (
    controller_roles, observe_iol_owner, read_controller_health,
)
from scripts.rc6_installed_runtime_metrics import measurement_phase

HOT = Path('/app/data/paper_v17/observer_v17.db')
COLD = Path('/app/data/market_history.db')
CG = Path('/sys/fs/cgroup')
START = time.monotonic()
STATES = {
    'RUNNING', 'STARTUP_WAIT', 'STARTING', 'READY', 'READY_PREOPEN', 'WAITING_MARKET', 'WAITING_WINDOW',
    'OBSERVING_IOL',
    'DEGRADED', 'STOPPED', 'RESTART_WAIT', 'EXITED', 'FAILED', 'BACKOFF', 'COOLDOWN', 'IDLE',
    'MARKET_CLOSED', 'MARKET_OPEN', 'CLOSED', 'OPEN', 'PREOPEN', 'CHECKING', 'STOPPING',
    'IOL_GATEWAY_REATTACH_PENDING',
    'SHADOW_OBSERVING', 'SHADOW_IDLE_MARKET_CLOSED', 'FAIL_CLOSED', 'LOCAL_EOD_READY', 'BACKLOG',
    'PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION', 'COMPLETE', 'COMMITTED', 'NOT_ATTEMPTED', 'OK', 'ERROR',
}
SOURCES = {'IOL_REST', 'IOL_REST_TRADE_SAMPLE', 'PPI_GUARDED_CURRENT', 'PPI_MARKETDATA_CURRENT',
           'PRODUCTION_PAPER_SNAPSHOTS', 'PRODUCTION_PAPER', 'IOL_MCP', 'A3_CEM_CLOSING',
           'PPI_PRODUCTION_HISTORY_REPORTED', 'BYMA_INTERVALORES', 'DATA912'}

def timestamp(value):
    parsed = instant(value)
    return parsed.astimezone(timezone.utc).isoformat() if parsed else None

def age(value):
    parsed = instant(value)
    return round((datetime.now(timezone.utc) - parsed).total_seconds(), 3) if parsed else None

def state(value):
    return value if isinstance(value, str) and value in STATES else None

def integer(value):
    return int(value) if isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 24 else None

def count(value):
    return value if type(value) is int and value >= 0 else None

def read_small(path):
    try:
        with path.open(encoding='ascii') as source:
            return source.read(8192).strip()
    except (OSError, UnicodeError):
        return ''

def counters(name, allowed):
    result = {}
    for line in read_small(CG / name).splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0] in allowed and integer(fields[1]) is not None:
            result[fields[0]] = integer(fields[1])
    return result

def cgroup():
    cpu = read_small(CG / 'cpu.max').split()
    fields = ('memory.current', 'memory.max', 'pids.current', 'pids.max')
    raw = {name: read_small(CG / name) for name in fields}
    usage = {name.replace('.', '_'): integer(value) for name, value in raw.items()}
    return {**usage, 'state': 'OBSERVED' if len(cpu) == 2 else 'NO_VERIFICADO',
            'reason': None if len(cpu) == 2 else 'CGROUP_V2_CPU_LIMIT_UNAVAILABLE',
            'cpu_quota_us': integer(cpu[0]) if len(cpu) == 2 else None,
            'cpu_period_us': integer(cpu[1]) if len(cpu) == 2 else None,
            'cpu_unlimited': cpu[0] == 'max' if len(cpu) == 2 else None,
            'cpu_weight': integer(read_small(CG / 'cpu.weight')),
            'memory_unlimited': raw['memory.max'] == 'max' if raw['memory.max'] else None,
            'cpu_stat': counters('cpu.stat', {'usage_usec', 'user_usec', 'system_usec', 'nr_periods', 'nr_throttled', 'throttled_usec'}),
            'memory_stat': counters('memory.stat', {'anon', 'file', 'kernel', 'inactive_file', 'active_file'}),
            'memory_events': counters('memory.events', {'low', 'high', 'max', 'oom', 'oom_kill', 'oom_group_kill'})}

def cgroup_delta(first, last, seconds):
    cpu_delta = {}
    mem_events = {}
    for name, deltas in (('cpu_stat', cpu_delta), ('memory_events', mem_events)):
        for key, before in first[name].items():
            after = last[name].get(key)
            if after is not None and after >= before:
                deltas[key] = after - before
    period_count = cpu_delta.get('nr_periods')
    throttled = cpu_delta.get('nr_throttled')
    before, after = first['memory_current'], last['memory_current']
    file_cache = last['memory_stat'].get('inactive_file')
    return {'state': 'OBSERVED' if 'usage_usec' in cpu_delta and after is not None else 'NO_VERIFICADO',
            'duration_s': round(seconds, 6), 'cpu_delta': cpu_delta, 'memory_event_delta': mem_events,
            'cpu_cores_mean': round(cpu_delta['usage_usec'] / (seconds * 1e6), 4)
                              if seconds > 0 and 'usage_usec' in cpu_delta else None,
            'cpu_throttled_period_fraction': round(throttled / period_count, 5)
                if period_count and throttled is not None and throttled <= period_count else None,
            'memory_current_delta_bytes': after - before if before is not None and after is not None else None,
            'memory_less_inactive_file_bytes': max(0, after - file_cache)
                if after is not None and file_cache is not None else None}

def wal_size(database):
    try:
        if not stat.S_ISREG(database.lstat().st_mode):
            return None
    except OSError:
        return None
    try:
        info = database.with_name(database.name + '-wal').lstat()
        return info.st_size if stat.S_ISREG(info.st_mode) else None
    except FileNotFoundError:
        return 0
    except OSError:
        return None

def wal_window(before, after):
    return {'start_bytes': before, 'end_bytes': after,
            'delta_bytes': after - before if before is not None and after is not None else None}

def observation_lag(observations, clock_column):
    latencies = []
    for row in observations:
        event, received = instant(row[clock_column]), instant(row[1])
        if event and received and event <= received:
            latencies.append(round((received - event).total_seconds(), 3))
    if not latencies:
        return {'samples': 0, 'reason': 'NO_VALID_IOL_EVENT_CLOCKS_IN_SAMPLE'}
    latencies.sort()
    middle = len(latencies) // 2
    median = latencies[middle] if len(latencies) % 2 else (latencies[middle-1] + latencies[middle]) / 2
    return {'samples': len(latencies), 'min_s': latencies[0], 'median_s': round(median, 3), 'max_s': latencies[-1]}

def worker_pulse(value, checked_at):
    return {'state': state(value), 'heartbeat_at': timestamp(checked_at), 'heartbeat_age_s': age(checked_at)}

def controller_metrics(sha, tree):
    path = artifact_root(HOT) / 'runtime-health.json'
    report = read_controller_health(path, provider='IOL_REST', paper_only=True)
    if not report or report.get('schema') != 'rc6.runtime-child-health.v1' or report.get('source_sha') != sha or report.get('candidate_tree_sha') != tree or report.get('market_provider') != 'IOL_REST':
        return {'state': 'NO_VERIFICADO', 'reason': 'CONTROLLER_RECEIPT_MISSING_OR_RELEASE_MISMATCH'}
    children = report['children']
    workers = {}
    for role in controller_roles('IOL_REST', paper_only=True):
        row = children.get(role, {})
        workers[role] = {'state': state(row.get('state')), 'pid_alive': row.get('alive') is True,
                         'started_at': timestamp(row.get('started_at')), 'pid': count(row.get('pid'))}
    stamp = age(report.get('recorded_at'))
    return {'state': 'OBSERVED', 'roles_match': report.get('roles_match') is True,
            'controller_age_s': stamp, 'fresh_within_120s': stamp is not None and 0 <= stamp <= 120,
            'recorded_at': timestamp(report.get('recorded_at')), 'workers': workers}

# These four quantities are kernel metadata only, not process arguments,
# environment, cumulative descendants, broker activity or throughput.
PROC = Path('/proc')
WORKER_SCOPE = 'EXACT_CONTROLLER_CHILDREN_BOUNDED_PROC_SAMPLE'
LIVE = {b'R', b'S', b'D', b'I'}

def proc_bytes(path, maximum):
    with path.open('rb') as source:
        data = source.read(maximum + 1)
    if not data or len(data) > maximum:
        raise ValueError('WORKER_PROC_BOUND')
    return data

def parse_proc_stat(raw, pid):
    # Linux comm is parenthesized and can itself contain spaces, ")" or a
    # newline. Parse only numeric fields after the LAST closing delimiter.
    prefix, delim, tail = raw.rpartition(b') ')
    if not delim or not prefix.startswith(str(pid).encode() + b' ('):
        raise ValueError('WORKER_STAT_PID')
    fields = tail.split()
    if len(fields) < 22 or fields[0] not in LIVE:
        raise ValueError('WORKER_STAT_NOT_LIVE')
    ppid, user, system, start = (fields[k] for k in (1, 11, 12, 19))
    if any(not value.isdigit() or len(value) > 20 for value in (ppid, user, system, start)):
        raise ValueError('WORKER_STAT_NUMERIC')
    return int(ppid), int(start), int(user) + int(system)

def parse_proc_status(raw, pid, ppid):
    fields = {}
    for line in raw.splitlines():
        key, sep, value = line.partition(b':')
        if sep and key in {b'Pid', b'PPid', b'VmRSS', b'State'}:
            if key in fields:
                raise ValueError('WORKER_STATUS_DUPLICATE')
            fields[key] = value.split()
    if (fields.get(b'Pid') != [str(pid).encode()] or fields.get(b'PPid') != [str(ppid).encode()]
            or not fields.get(b'State') or fields[b'State'][0] not in LIVE):
        raise ValueError('WORKER_STATUS_NOT_LIVE')
    rss = fields.get(b'VmRSS', [])
    if len(rss) != 2 or rss[1] != b'kB' or not rss[0].isdigit() or len(rss[0]) > 20:
        raise ValueError('WORKER_STATUS_RSS')
    return int(rss[0]) * 1024

def process_sample(pid, started_at, *, proc=PROC, clock=time.monotonic,
                   wall=time.time, boot=lambda: time.clock_gettime(time.CLOCK_BOOTTIME),
                   hz=lambda: os.sysconf('SC_CLK_TCK')):
    try:
        started = instant(started_at)
        ticks = hz()
        if type(pid) is not int or pid <= 1 or started is None or type(ticks) is not int or ticks <= 0:
            return None
        directory = proc / str(pid)
        first = parse_proc_stat(proc_bytes(directory / 'stat', 4096), pid)
        # The verified observer command is the controller as container PID1;
        # its direct Popen children must have this parent, not the probe.
        if first[0] != 1 or first[1] <= 0:
            return None
        rss = parse_proc_status(proc_bytes(directory / 'status', 32768), pid, first[0])
        last = parse_proc_stat(proc_bytes(directory / 'stat', 4096), pid)
        if last[:2] != first[:2] or last[2] < first[2]:
            return None
        kernel_started = wall() - boot() + last[1] / ticks
        observed = clock()
        # Popen's recorded UTC stamp is after spawn. Allow limited scheduling
        # and clock granularity, but reject a recycled PID before our window.
        if (not math.isfinite(kernel_started) or not math.isfinite(observed)
                or abs(kernel_started - started.timestamp()) > 2):
            return None
        return {'pid': pid, 'parent_pid': last[0], 'start_ticks': last[1],
                'kernel_started_unix_s': kernel_started, 'cpu_ticks': last[2],
                'clock_ticks_per_s': ticks, 'rss_bytes': rss, 'monotonic_s': observed}
    except (OSError, ValueError, TypeError, OverflowError, AttributeError):
        return None

def worker_samples(controller):
    names = controller_roles('IOL_REST', paper_only=True)
    if (controller.get('state') != 'OBSERVED' or controller.get('roles_match') is not True
            or controller.get('fresh_within_120s') is not True
            or set(controller.get('workers', {})) != set(names)):
        return {}
    workers = controller['workers']
    stamp = instant(controller.get('recorded_at'))
    if stamp is None:
        return {}
    pids = [row.get('pid') for row in workers.values()]
    result = {}
    for name in names:
        row = workers[name]
        started = instant(row.get('started_at'))
        pid = row.get('pid')
        if (row.get('state') == 'RUNNING' and row.get('pid_alive') is True
                and type(pid) is int and pid > 1 and pids.count(pid) == 1
                and started is not None and started <= stamp):
            sample = process_sample(pid, row.get('started_at'))
            if sample is not None:
                result[name] = sample
    return result

def worker_resource_window(first_controller, last_controller, first, last, phase_first_at, phase_last_at):
    phase_first, phase_last = measurement_phase(phase_first_at), measurement_phase(phase_last_at)
    names = controller_roles('IOL_REST', paper_only=True)
    workers = {}
    for name in names:
        begin, end = first.get(name), last.get(name)
        prior = first_controller.get('workers', {}).get(name, {})
        final = last_controller.get('workers', {}).get(name, {})
        if (not begin or not end or
                any(prior.get(k) != final.get(k) for k in ('pid', 'started_at'))):
            workers[name] = {'state': 'NO_VERIFICADO', 'reason': 'WORKER_SAMPLE_OR_RECEIPT_UNAVAILABLE'}
            continue
        duration = round(end['monotonic_s'] - begin['monotonic_s'], 6)
        delta = end['cpu_ticks'] - begin['cpu_ticks']
        if (any(begin[k] != end[k] for k in ('pid', 'parent_pid', 'start_ticks', 'clock_ticks_per_s'))
                or delta < 0 or not 0 < duration <= 9):
            workers[name] = {'state': 'NO_VERIFICADO', 'reason': 'WORKER_IDENTITY_OR_WINDOW_CHANGED'}
            continue
        workers[name] = {'state': 'OBSERVED', 'reason': None, 'first': begin, 'last': end,
            'duration_s': duration, 'cpu_ticks_delta': delta,
            'cpu_cores_mean': round(delta / begin['clock_ticks_per_s'] / duration, 6),
            'rss_delta_bytes': end['rss_bytes'] - begin['rss_bytes']}
    return {'state': 'OBSERVED' if all(row['state'] == 'OBSERVED' for row in workers.values()) else 'NO_VERIFICADO',
            'scope': WORKER_SCOPE, 'phase_first': phase_first, 'phase_last': phase_last,
            'phase_first_at': phase_first_at.isoformat(), 'phase_last_at': phase_last_at.isoformat(),
            'performance_window_state': ('NOT_APPLICABLE_CLOSED_WINDOW' if phase_first == phase_last == 'CLOSED'
                                         else 'NO_VERIFICADO'),
            'workers': workers}

def paper_selection_metrics(root, worker, sha, tree, *, now=None, database=None):
    """A PAPER selection is not a SHADOW publication or a native decision."""
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from rc6_paper_selection_reader import read_paper_operational_selection, paper_selection_source_identity
    now = now or datetime.now(timezone.utc)
    if sha != os.getenv('POROTA_BUILD_SHA') or tree != os.getenv('POROTA_CANDIDATE_TREE_SHA'):
        return {'state': 'NO_VERIFICADO', 'reason': 'PAPER_SELECTION_RELEASE_MISMATCH'}
    phase = byma_paper_spot_phase(now)
    started = instant(worker.get('started_at'))
    if worker.get('pid_alive') is not True or started is None or started > now:
        return {'state': 'NO_VERIFICADO', 'reason': 'PAPER_SELECTOR_CURRENT_WORKER_UNVERIFIED', 'phase': phase}
    from rc6_paper_selector_timing import read_paper_selector_timing
    source_id = None
    if database is not None:
        try:
            with closing(sqlite3.connect(Path(database).resolve().as_uri() + '?mode=ro', uri=True, timeout=0.15)) as connection:
                connection.execute('PRAGMA query_only=ON')
                connection.execute('BEGIN')
                source_id = paper_selection_source_identity(database, connection)
        except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
            pass
    if phase != 'OPEN':
        return {'state': 'PAPER_SELECTION_NOT_DUE', 'phase': phase,
                'reason': 'PAPER_SELECTION_PHASE_NOT_OPEN', 'source_observation_required': False,
                'at': None, 'age_s': None, 'timing_current': {'state': 'NOT_DUE'},
                'timing_historical': read_paper_selector_timing(root, as_of=now, selection={},
                    expected_source_identity=source_id)}
    if source_id is None:
        return {'state': 'NO_VERIFICADO', 'reason': 'PAPER_SELECTION_DATASET_UNVERIFIED', 'phase': phase}
    cut = read_paper_operational_selection(root, as_of=now, expected_source_identity=source_id)
    if cut['state'] != 'PAPER_OPERATIONAL_SELECTION':
        return {'state': 'NO_VERIFICADO', 'reason': cut['reason'], 'phase': phase}
    clock = cut['report']['as_of']
    observed = instant(clock)
    if observed is None or not started <= observed <= now or (now-observed).total_seconds() > 120:
        return {'state': 'NO_VERIFICADO', 'reason': 'PAPER_SELECTION_NOT_FROM_CURRENT_WORKER', 'phase': phase}
    return {'state': 'PAPER_OPERATIONAL_SELECTION', 'at': timestamp(clock),
            'age_s': round((now-observed).total_seconds(), 3), 'phase': phase,
            'after_worker_start': True, 'source_observation_required': True,
            'dataset_identity_verified': True, 'real_orders_sent': 0,
             'selection_authority': 'OBSERVATION_PRIORITY_ONLY', 'entry_authority': False,
            'timing_current': read_paper_selector_timing(root, as_of=now, selection=cut,
                expected_source_identity=source_id, worker=worker)}

def quote_provenance(value):
    if value in SOURCES:
        return value
    if isinstance(value, str) and value.startswith('PPI_CATALOG:'):
        return 'PPI_CATALOG_PROVENANCE'
    return 'OTHER' if value else 'UNATTRIBUTED'

def rows(db, sql, params=()):
    until = min(START + 6, time.monotonic() + .33)
    try:
        if time.monotonic() < until:
            db.set_progress_handler(lambda: int(time.monotonic() >= until), 1000)
            return db.execute(sql, params).fetchall()
    except sqlite3.Error:
        pass
    finally:
        db.set_progress_handler(None, 0)
    return None

def one(db, sql, params=()):
    observed = rows(db, sql, params)
    return observed[0] if observed else None

def open_ro(path):
    connection = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.2)
    connection.execute('PRAGMA query_only=ON')
    connection.execute('BEGIN')
    return connection

def sqlite_metrics(db):
    started = time.perf_counter()
    read_ok = one(db, 'SELECT 1') == (1,)
    elapsed = round((time.perf_counter() - started) * 1000, 3)
    info = {'query_only': one(db, 'PRAGMA query_only') == (1,),
            'select_1_ok': read_ok, 'select_1_ms': elapsed if read_ok else None}
    for name in ('schema_version', 'page_count', 'page_size', 'freelist_count', 'journal_mode'):
        row = one(db, 'PRAGMA ' + name)
        value = row[0] if row else None
        if type(value) is int or isinstance(value, str) and value in {'wal', 'delete', 'truncate', 'persist', 'off', 'memory'}:
            info[name] = value
    return info

def hot_metrics():
    try:
        with closing(open_ro(HOT)) as db:
            result = {'state': 'OBSERVED', 'sqlite': sqlite_metrics(db), 'worker_pulses': {}}
            started = time.perf_counter()
            scanner = one(db, 'SELECT process_state,heartbeat_at,session_state,last_market_data_at,ppi_auth,mode,real_orders_sent FROM observer_state WHERE id=1')
            result['sqlite']['observer_state_read_ms'] = round((time.perf_counter() - started) * 1000, 3) if scanner else None
            pulses = result['worker_pulses']
            if scanner:
                pulses['scanner'] = worker_pulse(*scanner[:2])
                result.update({'session': state(scanner[2]), 'last_market_data_at': timestamp(scanner[3]),
                               'ppi_auth': state(scanner[4]), 'paper_mode': scanner[5] == 'PRODUCTION_PAPER',
                               'real_orders_sent': scanner[6] if type(scanner[6]) is int else None})
            for role, table in (('supervisor', 'paper_supervisor_state'), ('exit_reader', 'paper_exit_reader_state'),
                                ('notifications', 'paper_notification_worker'), ('candles', 'candle_worker_state'),
                                ('intraday_scalping_prior', 'intraday_scalping_worker_state'),
                                ('caucion_cash_sweep_prior', 'paper_caucion_cash_sweep_state')):
                row = one(db, 'SELECT state,heartbeat_at FROM ' + table + ' WHERE id=1')
                pulses[role] = worker_pulse(*row) if row else None
            clocks = rows(db, 'SELECT metadata_source,observed_at,trade_at,book_at FROM market_snapshots ORDER BY id DESC LIMIT 128')
            if clocks is not None:
                counts = Counter(quote_provenance(row[0]) for row in clocks)
                newest = max((stamp for row in clocks if (stamp := timestamp(row[1]))), default=None)
                iol = [row for row in clocks if row[0] == 'IOL_REST']
                result['snapshot_tail'] = {'sample_limit': 128, 'rows_by_source': dict(counts), 'latest_observed_at': newest,
                                           'iol_trade_event_to_observation': observation_lag(iol, 2),
                                           'iol_book_event_to_observation': observation_lag(iol, 3)}
            refresh = one(db, 'SELECT state,checked_at FROM candidate_refresh_state WHERE id=1')
            result['catalog_refresh'] = {'state': state(refresh[0]), 'checked_at': timestamp(refresh[1])} if refresh else None
            candles = one(db, 'SELECT id,bar_end,known_at FROM candle_versions ORDER BY id DESC LIMIT 1')
            worker = one(db, 'SELECT cursor FROM candle_worker_state WHERE id=1')
            counts = one(db, 'SELECT COUNT(*) FROM candle_dirty')
            result['candles'] = {'latest_revision_id': count(candles[0]) if candles else None,
                                 'last_revision_bar_end': timestamp(candles[1]) if candles else None,
                                 'last_revision_known_at': timestamp(candles[2]) if candles else None,
                                 'worker_cursor': count(worker[0]) if worker else None,
                                 'dirty_bars': count(counts[0]) if counts else None}
            return result
    except (OSError, sqlite3.Error):
        return {'state': 'NO_VERIFICADO', 'reason': 'HOT_DATABASE_READ_UNAVAILABLE'}

def cold_metrics():
    try:
        info = HOT.stat()
        source_id = fingerprint({'path': str(HOT), 'device': info.st_dev, 'inode': info.st_ino})
        with closing(open_ro(COLD)) as db:
            result = {'state': 'OBSERVED', 'sqlite': sqlite_metrics(db)}
            started = time.perf_counter()
            cursor = one(db, 'SELECT cursor,as_of,state FROM local_eod_cursor_v1 WHERE source_id=?', (source_id,))
            result['sqlite']['archive_cursor_read_ms'] = round((time.perf_counter() - started) * 1000, 3) if cursor else None
            if cursor and count(cursor[0]) is not None:
                receipt = one(db, 'SELECT published_at FROM local_eod_receipts_v1 WHERE source_id=? AND version_id=?', (source_id, cursor[0]))
                result['local_eod'] = {'cursor': cursor[0], 'as_of': timestamp(cursor[1]), 'state': state(cursor[2]),
                                       'cursor_has_receipt': bool(receipt), 'receipt_published_at': timestamp(receipt[0]) if receipt else None}
            latest = one(db, 'SELECT source,version_known_at FROM history_versions_v2 ORDER BY id DESC LIMIT 1')
            if latest:
                result['latest_history_version'] = {'source': latest[0] if latest[0] in SOURCES else 'OTHER',
                                                    'known_at': timestamp(latest[1])}
            return result
    except (OSError, sqlite3.Error):
        return {'state': 'NO_VERIFICADO', 'reason': 'COLD_DATABASE_READ_UNAVAILABLE'}

def main():
    role, = sys.argv[1:]
    assert role in ('observer', 'dashboard') and os.getenv('POROTA_RC6_MARKET_PROVIDER') == 'IOL_REST'
    sha, tree = os.getenv('POROTA_BUILD_SHA'), os.getenv('POROTA_CANDIDATE_TREE_SHA')
    started_at, sample_start = datetime.now(timezone.utc), time.monotonic()
    first = cgroup()
    result = {'source_sha': sha, 'source_tree': tree, 'role': role}
    if role == 'observer':
        wal_before = {'hot': wal_size(HOT), 'cold': wal_size(COLD)}
        started = time.perf_counter()
        owner = observe_iol_owner(HOT)
        result['gateway_control'] = {'state': 'OBSERVED' if owner else 'NO_VERIFICADO',
                                     'reason': None if owner else 'GATEWAY_CONTROL_RECEIPT_UNAVAILABLE',
                                     'elapsed_ms': round((time.perf_counter() - started) * 1000, 3),
                                     'authenticated': owner.get('authenticated') is True if owner else None,
                                     'wire_attempts': count(owner.get('wire_attempts')) if owner else None, 'provider_probed': False}
        controller = controller_metrics(sha, tree)
        worker_phase_first = datetime.now(timezone.utc)
        worker_first = worker_samples(controller)
        result.update({'controller': controller, 'hot': hot_metrics(), 'cold': cold_metrics()})
        selector = controller.get('workers', {}).get('paper_operational_selector', {}) if controller.get('fresh_within_120s') else {}
        result['paper_operational_selection'] = paper_selection_metrics(
            artifact_root(HOT) / 'paper-operational-selection', selector, sha, tree, database=HOT)
    time.sleep(max(0.0, sample_start + 1 - time.monotonic()))
    if role == 'observer':
        controller_after = controller_metrics(sha, tree)
        worker_last = worker_samples(controller_after)
        worker_phase_last = datetime.now(timezone.utc)
        result['controller_after'] = controller_after
        result['worker_resources'] = worker_resource_window(controller, controller_after,
            worker_first, worker_last, worker_phase_first, worker_phase_last)
    last = cgroup()
    result['cgroup'] = last
    result['sample_window'] = cgroup_delta(first, last, time.monotonic() - sample_start)
    result['sample_window'].update(started_at=started_at.isoformat(), finished_at=datetime.now(timezone.utc).isoformat())
    if role == 'observer':
        result['sample_window']['wal'] = {name: wal_window(wal_before[name], wal_size(path))
                                         for name, path in (('hot', HOT), ('cold', COLD))}
    print(json.dumps(result, sort_keys=True, allow_nan=False))

if __name__ == '__main__':
    main()
'''


def _host_capacity(manager):
    filesystems = {}
    for label, path in (("data", manager.root / "data"), ("docker", manager.identity.store)):
        try:
            fs = os.statvfs(path)
            filesystems[label] = {"free_bytes": fs.f_bavail * fs.f_frsize, "total_bytes": fs.f_blocks * fs.f_frsize,
                                  "free_inodes": fs.f_favail, "total_inodes": fs.f_files}
        except OSError:
            filesystems[label] = None
    memory = {}
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            key, _, values = line.partition(":")
            if key in {"MemTotal", "MemAvailable", "SwapTotal", "SwapFree"}:
                amount, unit = values.split()
                if amount.isdecimal() and unit == "kB":
                    memory[key] = int(amount) * 1024
    except (OSError, UnicodeError, ValueError):
        pass
    try:
        load = [round(value, 3) for value in os.getloadavg()]
    except OSError:
        load = None
    return {"filesystems": filesystems, "memory_bytes": memory, "load_average_1_5_15m": load,
            "visible_logical_cpus": os.cpu_count()}


def _container_metrics(manager, current, role):
    started = time.perf_counter()
    try:
        raw = manager.docker.call("container", "exec", current["roles"][role], "timeout", "--kill-after=1s",
                                  "9s", "python", "-B", "-c", CONTAINER_PROBE, role, timeout=11)
        result = decode(raw)
        require(isinstance(result, dict) and result.get("role") == role and
                all(result.get(key) == current[key] for key in ("source_sha", "source_tree")),
                "METRICS_CONTAINER_RELEASE_MISMATCH")
    except (RuntimeError, OSError, ValueError, TypeError):
        return {"state": "NO_VERIFICADO", "reason": "INSTALLED_CONTAINER_METRICS_UNAVAILABLE"}
    return {**result, "state": "OBSERVED", "container_id": current["roles"][role],
            "container_exec_ms": round((time.perf_counter() - started) * 1000, 3)}


def _numeric(value):
    return type(value) is int or type(value) is float and math.isfinite(value)


def _aware_clock(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _nonnegative_int(value):
    return type(value) is int and 0 <= value <= 2**64-1


def _worker_resource_metrics_complete(proof):
    names = controller_roles("IOL_REST", paper_only=True)
    workers = proof.get("worker_resources")
    phases = {"OPEN", "PREOPEN", "CLOSED", "UNKNOWN"}
    if (type(workers) is not dict or set(workers) != {"state", "scope", "phase_first", "phase_last",
            "phase_first_at", "phase_last_at", "performance_window_state", "workers"} or workers["state"] != "OBSERVED"
            or workers["scope"] != WORKER_RESOURCE_SCOPE or type(workers["workers"]) is not dict
            or set(workers["workers"]) != set(names)
            or any(type(workers.get(k)) is not str or workers[k] not in phases for k in ("phase_first", "phase_last"))
            or workers["performance_window_state"] != ("NOT_APPLICABLE_CLOSED_WINDOW"
                if workers["phase_first"] == workers["phase_last"] == "CLOSED" else "NO_VERIFICADO")):
        return False
    first_at, last_at = (_aware_clock(workers.get(k)) for k in ("phase_first_at", "phase_last_at"))
    window_start, window_end = (_aware_clock(proof["sample_window"].get(k)) for k in ("started_at", "finished_at"))
    if (None in (first_at, last_at, window_start, window_end)
            or not window_start <= first_at <= last_at <= window_end
            or measurement_phase(first_at) != workers["phase_first"]
            or measurement_phase(last_at) != workers["phase_last"]):
        return False
    receipts = [proof.get("controller"), proof.get("controller_after")]
    receipt_stamps, receipt_workers = [], []
    for receipt in receipts:
        if (type(receipt) is not dict or receipt.get("state") != "OBSERVED"
                or receipt.get("roles_match") is not True or receipt.get("fresh_within_120s") is not True
                or not _numeric(receipt.get("controller_age_s")) or not 0 <= receipt["controller_age_s"] <= 120
                or type(receipt.get("workers")) is not dict or set(receipt["workers"]) != set(names)):
            return False
        stamp = _aware_clock(receipt.get("recorded_at"))
        if stamp is None:
            return False
        receipt_stamps.append(stamp)
        receipt_workers.append(receipt["workers"])
    if receipt_stamps[1] < receipt_stamps[0]:
        return False
    seen = set()
    sample_keys = {"pid", "parent_pid", "start_ticks", "kernel_started_unix_s", "cpu_ticks",
                   "clock_ticks_per_s", "rss_bytes", "monotonic_s"}
    for name in names:
        row = workers["workers"][name]
        if (type(row) is not dict or set(row) != {"state", "reason", "first", "last", "duration_s",
                "cpu_ticks_delta", "cpu_cores_mean", "rss_delta_bytes"} or row["state"] != "OBSERVED"
                or row["reason"] is not None):
            return False
        for i, sample in enumerate((row["first"], row["last"])):
            child = receipt_workers[i][name]
            if type(child) is not dict:
                return False
            started = _aware_clock(child.get("started_at"))
            if (type(sample) is not dict or set(sample) != sample_keys or started is None
                    or started > receipt_stamps[i] or child.get("state") != "RUNNING"
                    or child.get("pid_alive") is not True or type(child.get("pid")) is not int
                    or not all(_nonnegative_int(sample[k]) for k in ("pid", "parent_pid", "start_ticks",
                        "cpu_ticks", "clock_ticks_per_s", "rss_bytes"))
                    or not 1 < sample["pid"] < 2**31 or sample["pid"] != child["pid"] or sample["parent_pid"] != 1
                    or sample["start_ticks"] <= 0 or not 0 < sample["clock_ticks_per_s"] <= 10**6
                    or sample["rss_bytes"] % 1024
                    or not _numeric(sample["monotonic_s"]) or not 0 <= sample["monotonic_s"] <= 10**12
                    or not _numeric(sample["kernel_started_unix_s"]) or not 0 <= sample["kernel_started_unix_s"] <= 10**12
                    or abs(sample["kernel_started_unix_s"] - started.timestamp()) > 2):
                return False
        first, last = row["first"], row["last"]
        if (first["pid"] in seen or receipt_workers[0][name]["started_at"] != receipt_workers[1][name]["started_at"]
                or any(first[k] != last[k] for k in ("pid", "parent_pid", "start_ticks", "clock_ticks_per_s"))):
            return False
        seen.add(first["pid"])
        seconds = round(last["monotonic_s"] - first["monotonic_s"], 6)
        ticks = last["cpu_ticks"] - first["cpu_ticks"]
        if (not 0 < seconds <= 9 or seconds > proof["sample_window"]["duration_s"] + .01
                or not _numeric(row["duration_s"]) or row["duration_s"] != seconds
                or not _nonnegative_int(row["cpu_ticks_delta"]) or row["cpu_ticks_delta"] != ticks
                or not _numeric(row["cpu_cores_mean"])
                or row["cpu_cores_mean"] != round(ticks / first["clock_ticks_per_s"] / seconds, 6)
                or type(row["rss_delta_bytes"]) is not int
                or row["rss_delta_bytes"] != last["rss_bytes"] - first["rss_bytes"]):
            return False
    return True


def role_resource_metrics_complete(containers, current):
    """Verify bounded CPU/memory evidence for each exact installed PAPER role."""
    roles = current.get("roles")
    if (not isinstance(roles, dict) or set(roles) != set(ROLES)
            or not isinstance(containers, dict) or set(containers) != set(ROLES)
            or not all(current.get(key) for key in ("source_sha", "source_tree"))):
        return False
    for role in ROLES:
        cid = roles[role]
        proof = containers[role]
        if (not isinstance(cid, str) or not cid or not isinstance(proof, dict)
                or proof.get("state") != "OBSERVED" or proof.get("role") != role
                or proof.get("container_id") != cid
                or any(proof.get(key) != current[key] for key in ("source_sha", "source_tree"))):
            return False
        cgroup, window = proof.get("cgroup"), proof.get("sample_window")
        if (not isinstance(cgroup, dict) or cgroup.get("state") != "OBSERVED"
                or type(cgroup.get("memory_current")) is not int or cgroup["memory_current"] < 0
                or not isinstance(window, dict) or window.get("state") != "OBSERVED"
                or not _numeric(window.get("duration_s")) or not 0 < window["duration_s"] <= 9
                or not _numeric(window.get("cpu_cores_mean")) or window["cpu_cores_mean"] < 0):
            return False
        if role == "observer" and not _worker_resource_metrics_complete(proof):
            return False
    return len(set(roles.values())) == len(ROLES)


def observe_runtime_metrics(manager, current):
    """Use the caller's verified rootless manager and shared release lock."""
    from rc6_backup_policy import backups_suspended
    from scripts.porota_rootless_host import runtime_roles, paper_only_runtime

    require(current.get("state") == "VALIDADO_RUNTIME" and current.get("market_provider") == "IOL_REST",
            "INSTALLED_IOL_RELEASE_REQUIRED")
    before = database_snapshot(manager.root / DB_RELATIVE)
    require(before == current.get("database"), "METRICS_DATABASE_IDENTITY_CHANGED")
    require(paper_only_runtime(current), "PAPER_ONLY_RUNTIME_REQUIRED")
    roles = runtime_roles(current)
    with ThreadPoolExecutor(max_workers=len(roles)) as executor:
        probes = {role: executor.submit(_container_metrics, manager, current, role) for role in roles}
        capacity = _host_capacity(manager)
        containers = {role: future.result() for role, future in probes.items()}
    after = database_snapshot(manager.root / DB_RELATIVE)
    require(after == before, "METRICS_DATABASE_IDENTITY_CHANGED")
    observer = containers["observer"]
    hot = observer.get("hot", {})
    require(hot.get("real_orders_sent") in (None, 0), "METRICS_REAL_ORDER_OBSERVED")
    complete = role_resource_metrics_complete(containers, current)
    return {"schema": SCHEMA, "state": "OBSERVED" if complete else "NO_VERIFICADO",
            "reason": None if complete else "INSTALLED_ROLE_RESOURCE_METRICS_INCOMPLETE",
            "scope": ROLE_RESOURCE_SCOPE, "operational_window_state": "NO_VERIFICADO",
            **{key: current[key] for key in ("source_sha", "source_tree", "image_id", "attempt")},
            "observed_at": datetime.now(timezone.utc).isoformat(), "provider_traffic_generated": 0,
            "read_only": True, "real_orders_sent": after["real_orders_sent"], "host_capacity": capacity,
            "recovery": {"production_backup_policy": "SUSPENDED" if backups_suspended() else "ENABLED",
                         "production_restore_state": "NO_VERIFICADO", "rpo_rto_state": "NO_VERIFICADO"},
            "container_probe_sha256": hashlib.sha256(CONTAINER_PROBE.encode()).hexdigest(), "containers": containers}

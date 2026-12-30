"""Synthetic legacy receipt interpretation only; never an operational module.

The full historical RC6 measurement driver is preserved by immutable Git
source 403a1dda0710ef0dda09158b44a934b1e632d255 / blob
abca144bc996bd5041c28cec212736910c82991f, not by copying a live probe.
These regression helpers have no provider, cgroup, real proc, SQL, or
filesystem source of their own. Tests supply all input bytes and stat facts.
"""
from datetime import datetime, timezone
import math
import stat

from rc6_scheduler_snapshot import instant
from scripts.porota_rootless_host import ROLES, controller_roles

SCHEMA = "porota.rc6.installed-runtime-metrics.v1"
ROLE_RESOURCE_SCOPE = "BOUNDED_ROLE_RESOURCE_SNAPSHOT"
WORKER_RESOURCE_SCOPE = "EXACT_CONTROLLER_CHILDREN_BOUNDED_PROC_SAMPLE"

STATES = {
    'RUNNING', 'STARTUP_WAIT', 'STARTING', 'READY', 'READY_PREOPEN', 'WAITING_MARKET', 'WAITING_WINDOW',
    'OBSERVING_IOL',
    'DEGRADED', 'STOPPED', 'RESTART_WAIT', 'EXITED', 'FAILED', 'BACKOFF', 'COOLDOWN', 'IDLE',
    'MARKET_CLOSED', 'MARKET_OPEN', 'CLOSED', 'OPEN', 'PREOPEN', 'CHECKING', 'STOPPING',
    'IOL_GATEWAY_REATTACH_PENDING',
    'SHADOW_OBSERVING', 'SHADOW_IDLE_MARKET_CLOSED', 'FAIL_CLOSED', 'LOCAL_EOD_READY', 'BACKLOG',
    'PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION', 'COMPLETE', 'COMMITTED', 'NOT_ATTEMPTED', 'OK', 'ERROR',
}

LIVE = {b'R', b'S', b'D', b'I'}

WORKER_SCOPE = 'EXACT_CONTROLLER_CHILDREN_BOUNDED_PROC_SAMPLE'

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

def timestamp(value):
    parsed = instant(value)
    return parsed.astimezone(timezone.utc).isoformat() if parsed else None

def age(value):
    parsed = instant(value)
    return round((datetime.now(timezone.utc) - parsed).total_seconds(), 3) if parsed else None

def state(value):
    return value if isinstance(value, str) and value in STATES else None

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

def wal_size(database, *, lstat):
    try:
        if not stat.S_ISREG(lstat(database).st_mode):
            return None
    except OSError:
        return None
    try:
        info = lstat(database.with_name(database.name + '-wal'))
        return info.st_size if stat.S_ISREG(info.st_mode) else None
    except FileNotFoundError:
        return 0
    except OSError:
        return None

def wal_window(before, after):
    return {'start_bytes': before, 'end_bytes': after,
            'delta_bytes': after - before if before is not None and after is not None else None}

def worker_pulse(value, checked_at):
    return {'state': state(value), 'heartbeat_at': timestamp(checked_at), 'heartbeat_age_s': age(checked_at)}

def proc_bytes(path, maximum, *, read_bytes):
    data = read_bytes(path, maximum + 1)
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

def process_sample(pid, started_at, *, proc, clock, wall, boot, hz, read_bytes):
    try:
        started = instant(started_at)
        ticks = hz()
        if type(pid) is not int or pid <= 1 or started is None or type(ticks) is not int or ticks <= 0:
            return None
        directory = proc / str(pid)
        first = parse_proc_stat(proc_bytes(directory / 'stat', 4096, read_bytes=read_bytes), pid)
        # The verified observer command is the controller as container PID1;
        # its direct Popen children must have this parent, not the probe.
        if first[0] != 1 or first[1] <= 0:
            return None
        rss = parse_proc_status(proc_bytes(directory / 'status', 32768, read_bytes=read_bytes), pid, first[0])
        last = parse_proc_stat(proc_bytes(directory / 'stat', 4096, read_bytes=read_bytes), pid)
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

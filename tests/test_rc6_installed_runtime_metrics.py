from datetime import datetime, timezone

import pytest

from scripts.rc6_installed_runtime_metrics import CONTAINER_PROBE


@pytest.fixture
def probe():
    namespace = {'__name__': 'rc6_metrics_test'}
    exec(compile(CONTAINER_PROBE, '<rc6-runtime-probe>', 'exec'), namespace)
    return namespace


def test_scalping_observation_pulse_preserves_literal_without_granting_readiness(probe):
    # A native IOL cycle can be alive with zero confirmed windows. Its exact
    # persisted state is evidence of observation, never RUNNING/GO authority.
    stamp = datetime.now(timezone.utc).isoformat()
    pulse = probe['worker_pulse']('OBSERVING_IOL', stamp)
    assert pulse['state'] == 'OBSERVING_IOL'
    assert pulse['heartbeat_at'] == stamp
    assert pulse['heartbeat_age_s'] >= 0
    assert probe['worker_pulse']('OBSERVING_IOL_UNREVIEWED', stamp)['state'] is None
    assert probe['worker_pulse'](None, stamp)['state'] is None


def test_cgroup_interval_is_based_on_deltas_and_excludes_inactive_cache(probe):
    first = {'cpu_stat': {'usage_usec': 50_000_000, 'nr_periods': 100, 'nr_throttled': 56},
             'memory_events': {'oom_kill': 0}, 'memory_current': 980}
    last = {'cpu_stat': {'usage_usec': 50_500_000, 'nr_periods': 110, 'nr_throttled': 58},
            'memory_events': {'oom_kill': 0}, 'memory_current': 1000, 'memory_stat': {'inactive_file': 550}}
    projection = probe['cgroup_delta'](first, last, 1)
    assert projection['state'] == 'OBSERVED'
    assert projection['cpu_cores_mean'] == .5
    assert projection['cpu_throttled_period_fraction'] == .2
    assert projection['memory_current_delta_bytes'] == 20
    assert projection['memory_less_inactive_file_bytes'] == 450
    assert projection['memory_event_delta']['oom_kill'] == 0
    last['cpu_stat']['usage_usec'] = 0
    assert probe['cgroup_delta'](first, last, 1)['state'] == 'NO_VERIFICADO'


def test_wal_size_distinguishes_absent_and_unavailable_without_writing(tmp_path, probe):
    database = tmp_path / 'paper.db'
    assert probe['wal_size'](database) is None
    database.touch()
    assert probe['wal_size'](database) == 0
    wal = database.with_name('paper.db-wal')
    wal.write_bytes(b'fake')
    assert probe['wal_size'](database) == 4
    assert probe['wal_window'](4, 0)['delta_bytes'] == -4
    wal.unlink()
    wal.symlink_to(database)
    assert probe['wal_size'](database) is None

def synthetic_worker_metrics():
    """Test-only receipt for the eight exact children, not real runtime data."""
    from copy import deepcopy
    from scripts import rc6_installed_runtime_metrics as metrics
    from scripts.porota_rootless_host import controller_roles
    stamp = "2026-12-27T19:50:00+00:00"
    epoch = datetime.fromisoformat(stamp).timestamp()
    rows, children = {}, {}
    for i, name in enumerate(controller_roles("IOL_REST", paper_only=True), 2):
        children[name] = {"state":"RUNNING", "pid_alive":True, "started_at":stamp, "pid":i}
        first = {"pid":i,"parent_pid":1,"start_ticks":i*100,"kernel_started_unix_s":epoch,
                 "cpu_ticks":12,"clock_ticks_per_s":100,"rss_bytes":1024,"monotonic_s":100.0}
        last = {**first,"cpu_ticks":22,"rss_bytes":2048,"monotonic_s":101.0}
        rows[name] = {"state":"OBSERVED","reason":None,"first":first,"last":last,
                      "duration_s":1.0,"cpu_ticks_delta":10,"cpu_cores_mean":.1,"rss_delta_bytes":1024}
    controller = {"state":"OBSERVED","roles_match":True,"controller_age_s":1.0,
                  "fresh_within_120s":True,"recorded_at":stamp,"workers":children}
    return {"controller":controller,"controller_after":deepcopy(controller),
        "sample_window":{"state":"OBSERVED","duration_s":1.0,"cpu_cores_mean":0.0,
                         "started_at":stamp,"finished_at":"2026-12-27T19:50:01+00:00"},
        "worker_resources":{
        "state":"OBSERVED","scope":metrics.WORKER_RESOURCE_SCOPE,"phase_first":"CLOSED","phase_last":"CLOSED",
        "phase_first_at":stamp,"phase_last_at":"2026-12-27T19:50:01+00:00",
        "performance_window_state":"NOT_APPLICABLE_CLOSED_WINDOW","workers":rows}}


def _metrics_case(tmp_path):
    from types import SimpleNamespace
    manager = SimpleNamespace(root=tmp_path)
    current = {'state': 'VALIDADO_RUNTIME', 'market_provider': 'IOL_REST',
               'runtime_topology': 'PAPER_ONLY_V1', 'database': {'real_orders_sent': 0},
               'source_sha': 'a' * 40, 'source_tree': 'b' * 40,
               'image_id': 'sha256:' + 'c' * 64, 'attempt': '99-1',
               'roles': {'observer': 'd' * 64, 'dashboard': 'e' * 64}}
    containers = {
        role: {'state': 'OBSERVED', 'role': role, 'container_id': cid,
               'source_sha': current['source_sha'], 'source_tree': current['source_tree'],
               'cgroup': {'state': 'OBSERVED', 'memory_current': 1024},
               'sample_window': {'state': 'OBSERVED', 'duration_s': 1.0, 'cpu_cores_mean': 0.0}}
        for role, cid in current['roles'].items()
    }
    containers["observer"].update(synthetic_worker_metrics())
    return manager, current, containers


@pytest.mark.parametrize('failure', ['role_absent', 'role_probe_failed', 'wrong_cid', 'wrong_source_tree',
                                    'wrong_role', 'cgroup_missing', 'cgroup_memory_missing',
                                    'window_failed', 'window_cpu_missing', 'window_duration_zero',
                                    'window_cpu_bool', 'window_cpu_infinite'])
def test_aggregate_cannot_certify_partial_role_resource_evidence(tmp_path, monkeypatch, failure):
    from scripts import rc6_installed_runtime_metrics as metrics
    manager, current, containers = _metrics_case(tmp_path)
    dashboard = containers['dashboard']
    if failure == 'role_absent':
        # An emitted role slot without result is not evidence.
        containers['dashboard'] = {}
    elif failure == 'role_probe_failed':
        containers['dashboard'] = {'state': 'NO_VERIFICADO', 'reason': 'INSTALLED_CONTAINER_METRICS_UNAVAILABLE'}
    elif failure == 'wrong_cid':
        dashboard['container_id'] = current['roles']['observer']
    elif failure == 'wrong_source_tree':
        dashboard['source_tree'] = 'f' * 40
    elif failure == 'wrong_role':
        dashboard['role'] = 'observer'
    elif failure == 'cgroup_missing':
        dashboard.pop('cgroup')
    elif failure == 'cgroup_memory_missing':
        dashboard['cgroup'].pop('memory_current')
    elif failure == 'window_failed':
        dashboard['sample_window']['state'] = 'NO_VERIFICADO'
    elif failure == 'window_cpu_missing':
        dashboard['sample_window'].pop('cpu_cores_mean')
    elif failure == 'window_duration_zero':
        dashboard['sample_window']['duration_s'] = 0
    elif failure == 'window_cpu_bool':
        dashboard['sample_window']['cpu_cores_mean'] = True
    elif failure == 'window_cpu_infinite':
        dashboard['sample_window']['cpu_cores_mean'] = float('inf')
    monkeypatch.setattr(metrics, 'database_snapshot', lambda _path: current['database'])
    monkeypatch.setattr(metrics, '_host_capacity', lambda _manager: {})
    monkeypatch.setattr(metrics, '_container_metrics', lambda _manager, _current, role: containers[role])
    observed = metrics.observe_runtime_metrics(manager, current)
    assert observed['state'] == 'NO_VERIFICADO'
    assert observed['reason'] == 'INSTALLED_ROLE_RESOURCE_METRICS_INCOMPLETE'
    assert observed['containers'] == containers


def test_complete_bounded_role_resource_snapshot_does_not_certify_operational_window(tmp_path, monkeypatch):
    from scripts import rc6_installed_runtime_metrics as metrics
    manager, current, containers = _metrics_case(tmp_path)
    monkeypatch.setattr(metrics, 'database_snapshot', lambda _path: current['database'])
    monkeypatch.setattr(metrics, '_host_capacity', lambda _manager: {})
    monkeypatch.setattr(metrics, '_container_metrics', lambda _manager, _current, role: containers[role])
    observed = metrics.observe_runtime_metrics(manager, current)
    assert observed['state'] == 'OBSERVED'
    assert observed['scope'] == 'BOUNDED_ROLE_RESOURCE_SNAPSHOT'
    assert observed['reason'] is None
    assert observed['operational_window_state'] == 'NO_VERIFICADO'
    assert observed['real_orders_sent'] == 0


def test_missing_exact_worker_resource_metrics_cannot_certify_integral_inventory(tmp_path):
    from scripts import rc6_installed_runtime_metrics as metrics
    _, current, containers = _metrics_case(tmp_path)
    containers['observer'].pop('worker_resources', None)
    assert not metrics.role_resource_metrics_complete(containers, current)


def test_proc_stat_status_extracts_only_exact_numeric_fields_and_rejects_pid_reuse(tmp_path, probe):
    pid = 42
    directory = tmp_path / str(pid)
    directory.mkdir()
    def stat(start=100, cpu=17, state=b'S'):
        fields = [b'0']*22
        fields[0], fields[1], fields[11], fields[12], fields[19] = state,b'1',str(cpu).encode(),b'3',str(start).encode()
        return b'42 (worker ) name\nsecret) ' + b' '.join(fields)
    (directory/'stat').write_bytes(stat())
    (directory/'status').write_bytes(b'Name:\tignored\nState:\tS (sleeping)\nPid:\t42\nPPid:\t1\nVmRSS:\t1024 kB\n')
    clock = datetime.fromtimestamp(1001,timezone.utc).isoformat()
    args = dict(proc=tmp_path,clock=lambda:10.,wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100)
    result = probe['process_sample'](pid,clock,**args)
    assert result == {'pid':42,'parent_pid':1,'start_ticks':100,'kernel_started_unix_s':1001.,
                      'cpu_ticks':20,'clock_ticks_per_s':100,'rss_bytes':1048576,'monotonic_s':10.}
    # Existing PID whose generation predates/does not match the controller.
    (directory/'stat').write_bytes(stat(start=800))
    assert probe['process_sample'](pid,clock,**args) is None
    (directory/'stat').write_bytes(stat(state=b'Z'))
    assert probe['process_sample'](pid,clock,**args) is None
    (directory/'stat').write_bytes(stat())
    (directory/'status').write_bytes(b'Pid: 42\nPPid: 1\nState: S\nVmRSS: 10 kB\nVmRSS: 20 kB\n')
    assert probe['process_sample'](pid,clock,**args) is None


def test_proc_generation_cannot_change_between_stat_and_status_reads(tmp_path, probe, monkeypatch):
    def row(start):
        values = [b'0'] * 22
        values[0], values[1], values[19] = b'S', b'1', str(start).encode()
        return b'42 (worker) ' + b' '.join(values)
    values = iter([row(100), b'Pid: 42\nPPid: 1\nState: S\nVmRSS: 10 kB\n', row(101)])
    monkeypatch.setitem(probe,'proc_bytes',lambda *_:next(values))
    assert probe['process_sample'](42,datetime.fromtimestamp(1001,timezone.utc).isoformat(),
        proc=tmp_path,clock=lambda:10.,wall=lambda:2000.,boot=lambda:1000.,hz=lambda:100) is None


@pytest.mark.parametrize("mutation",["reused","exited","duplicate","controller_changed","dirty_math","missing_child",
                                     "closed_is_not_absence","stale_receipt","unknown_phase_claim","wrong_parent"])
def test_worker_consumer_rejects_missing_or_incoherent_sample(tmp_path, mutation):
    from scripts import rc6_installed_runtime_metrics as metrics
    _,current,containers=_metrics_case(tmp_path)
    p=containers["observer"]
    rows=p["worker_resources"]["workers"]
    r=rows["scanner"]
    if mutation=="reused":r["last"]["start_ticks"]+=1
    elif mutation=="exited":r["state"]="NO_VERIFICADO"
    elif mutation=="duplicate":
        for k in ("first","last"):r[k]["pid"]=rows["iol_gateway"][k]["pid"]
        for k in ("controller","controller_after"):p[k]["workers"]["scanner"]["pid"]=r["first"]["pid"]
    elif mutation=="controller_changed":p["controller_after"]["workers"]["scanner"]["pid"]+=10
    elif mutation=="dirty_math":r["cpu_cores_mean"]=0.
    elif mutation=="missing_child":rows.pop("scanner")
    elif mutation=="closed_is_not_absence":rows["scanner"]={"state":"NO_VERIFICADO","reason":"MISSING"}
    elif mutation=="stale_receipt":p["controller_after"]["fresh_within_120s"]=False
    elif mutation=="unknown_phase_claim":p["worker_resources"]["phase_first"]="UNKNOWN"
    elif mutation=="wrong_parent":r["first"]["parent_pid"]=99
    assert not metrics.role_resource_metrics_complete(containers,current)


def test_bounded_worker_window_observes_idle_and_does_not_declare_performance(probe):
    evidence=synthetic_worker_metrics()
    controller=evidence["controller"]
    rows=evidence["worker_resources"]["workers"]
    first={k:r["first"] for k,r in rows.items()}
    last={k:{**r["last"],"cpu_ticks":r["first"]["cpu_ticks"]} for k,r in rows.items()}
    closed=datetime(2026,12,27,20,tzinfo=timezone.utc)
    proof=probe["worker_resource_window"](controller,controller,first,last,closed,closed)
    assert proof["state"]=="OBSERVED" and proof["performance_window_state"]=="NOT_APPLICABLE_CLOSED_WINDOW"
    assert proof["workers"]["scanner"]["cpu_cores_mean"]==0
    last.pop("scanner")
    missing=probe["worker_resource_window"](controller,controller,first,last,closed,closed)
    assert missing["state"]=="NO_VERIFICADO" and missing["workers"]["scanner"]["state"]=="NO_VERIFICADO"
    unknown=datetime(2099,1,1,20,tzinfo=timezone.utc)
    assert probe["worker_resource_window"](controller,controller,first,first,unknown,unknown)["performance_window_state"]=="NO_VERIFICADO"

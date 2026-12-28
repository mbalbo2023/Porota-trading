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

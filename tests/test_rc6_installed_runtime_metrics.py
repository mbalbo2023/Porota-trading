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

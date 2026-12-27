"""Guard completion-clock scheduling and scope semantics without relaxing EXIT proof."""
import os
from types import SimpleNamespace

import unittest
from unittest.mock import patch

import bv_paper_runtime as runtime
import bm_exit_supervisor as exit_supervisor


class StopAfterWait:
    def __init__(self):
        self.delays = []

    def is_set(self):
        return bool(self.delays)

    def wait(self, delay):
        self.delays.append(delay)
        return True


def check_supervisor_period(test, elapsed, expected_wait):
    monkeypatch = test
    # Simulate a monotonic clock without wall time or a Droplet; the
    # admission silence and all EXIT business rules remain untouched.
    clock = [100.0]
    monkeypatch.patch_attr(runtime.time, 'monotonic', lambda: clock[0])
    broker = SimpleNamespace(session_policy=None, supervise_futures=lambda *_: None,
                             mark_equity=lambda *_a, **_kw: None)
    monkeypatch.patch_attr(runtime, 'broker_from_environment', lambda *_a, **_kw: broker)
    pulses = []
    class Supervisor:
        def __init__(self, *_a, **_kw):
            pass

        def tick(self):
            clock[0] += elapsed

        def heartbeat(self, _at, state, detail):
            pulses.append(state)
    monkeypatch.patch_attr(runtime, 'PositionExitSupervisor', Supervisor)
    monkeypatch.patch_attr(runtime, 'publish_child_health', lambda *_a, **_kw: None)
    children = SimpleNamespace(poll=lambda: None, close=lambda: None)
    stop = StopAfterWait()
    runtime.run_clock(object(), children, stop,
                      clock_fn=lambda: '2026-12-21T14:30:00+00:00', interval=5)
    assert stop.delays == [expected_wait]
    assert pulses == ['STOPPED']


def check_exit_round(test, changes, expected):
    monkeypatch = test
    original = {'paper_id': 'p1', 'symbol': 'GGAL', 'asset_class': 'ACCIONES',
                'market': 'BYMA', 'currency': 'ARS', 'settlement': 'A-24HS',
                'status': 'OPEN', 'quantity': '10', 'features_json': '{}',
                'max_favorable': '0', 'max_adverse': '0'}
    portfolios = iter((([original], []), ([{**original, **changes}], [])))
    monkeypatch.patch_attr(runtime, '_exit_portfolio', lambda *_a, **_kw: next(portfolios))
    monkeypatch.patch_attr(exit_supervisor, 'iol_exit_proof_required', lambda: True)
    monkeypatch.patch_attr(exit_supervisor, 'iol_exit_socket_digest', lambda _: '5' * 64)
    monkeypatch.patch_attr(runtime.time, 'monotonic', lambda: 100.0)
    def collect(*_a, verified, book_expiries, **_kw):
        verified.add('p1')
        book_expiries.append(1797863520000000)
        return 0
    monkeypatch.patch_attr(runtime, 'collect_exit_books', collect)
    reader = SimpleNamespace(exit_status=lambda: {
        'session_generation': 'a' * 64, 'provider':'IOL_REST', 'authenticated': True,
        'wire_budget_attached': True, 'registered_clients': {'exit_reader': {'pid': os.getpid()}},
    })
    state, detail, elapsed = runtime._collect_iol_exit_round(
        reader, object(), object(), '2026-12-21T14:30:00+00:00',
        StopAfterWait(), beat=lambda: None, deadline_seconds=5)
    assert state == expected
    assert ('iol_exit_proof=' in detail) == (expected == 'READY')
    assert elapsed == 0


class ExitCadenceAndScopeTest(unittest.TestCase):
    def patch_attr(self, target, attr, value):
        patcher = patch.object(target, attr, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_under_interval_waits_only_remainder(self):
        check_supervisor_period(self, 3, 2)

    def test_overshoot_has_no_additive_wait(self):
        check_supervisor_period(self, 16, 0)

    def test_non_execution_high_low_telemetry(self):
        check_exit_round(self, {'max_favorable': '3', 'max_adverse': '-2'}, 'READY')

    def test_quantity_change_invalidates_round(self):
        check_exit_round(self, {'quantity': '5'}, 'DEGRADED')

    def test_contract_change_invalidates_round(self):
        check_exit_round(self, {'features_json': '{"financial_contract":"changed"}'}, 'DEGRADED')

    def test_status_change_invalidates_round(self):
        check_exit_round(self, {'status': 'CLOSED'}, 'DEGRADED')


if __name__ == "__main__":
    unittest.main()

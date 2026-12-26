"""Regressions of the exact PAPER/owner loop, not a simulated production load.

Quiet scheduling changes only the expensive all-market projections. No gates,
position evaluation, roles, real-order settings or provider budgets are relaxed.
"""
import json
import sqlite3
import sys
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bv_paper_runtime as runtime


CLOCK_CASES = [
    ("2026-12-28T09:45:00-03:00", True),
    ("2026-12-28T10:00:00-03:00", False),  # A3 DLR before BYMA warmup
    ("2026-12-28T10:15:00-03:00", False),  # BYMA PREOPEN
    ("2026-12-28T10:30:00-03:00", False),
    ("2026-12-28T17:30:00-03:00", False),  # exact late T1 source window
    ("2026-12-28T18:05:00-03:00", True),
    ("2026-12-24T11:00:00-03:00", False),  # limited T1 holiday
    ("2026-12-26T09:10:00-03:00", True),
    ("2099-01-01T09:00:00-03:00", False),  # no calendar authority
    ("2026-12-28T09:45:00", False),  # no aware clock
    ("malformed", False),
]


def _check_scope_cadence(monkeypatch):
    clock = [0]
    quiet = [True]
    refreshes, retires, failures, trims = [], [], [], []
    fail = [False]

    def refresh(at):
        refreshes.append(at)
        if fail[0]:
            raise sqlite3.OperationalError("fixture scope unavailable")

    def retire(at):
        retires.append(at)

    owner = SimpleNamespace(note_scope_refresh_failed=lambda: failures.append(clock[0]))
    monkeypatch.setattr(runtime, "_release_quiet_heap", lambda: trims.append(clock[0]))
    cadence = runtime._IOLScopeCadence(owner, refresh, retire, clock=lambda: clock[0],
        wall_clock=lambda: clock[0], quiet=lambda _: quiet[0])

    def advance(at, demand=False):
        clock[0] = at
        return cadence.ensure(demand=demand)

    assert advance(1) is True and trims == [1]
    for at in range(2, 3600):
        assert advance(at) is True
    assert refreshes == retires == []  # an entire idle hour, no catalogue query
    assert advance(3600, True) is True and refreshes == [3600]
    assert advance(3614, True) is True and refreshes == [3600]
    assert advance(3615, True) is True and refreshes == [3600, 3615]
    assert advance(3674) is True and not retires
    assert advance(3675) is True and retires == [3675]
    assert advance(3700) is True and refreshes == [3600, 3615]
    fail[0] = True
    assert advance(3701, True) is False
    assert failures == [3701]
    assert advance(3701.5, True) is False and refreshes[-1] == 3701
    assert advance(3720) is False and refreshes[-1] == 3701  # no speculative retries
    fail[0] = False
    assert advance(3721, True) is True and refreshes[-1] == 3721
    quiet[0] = False
    assert advance(3722, True) is True and refreshes[-1] == 3722
    assert advance(3737, True) is True and refreshes[-1] == 3722
    assert advance(3737) is True and refreshes[-1] == 3737
    quiet[0] = True
    assert advance(3738) is True and retires == [3675, 3738]
    assert trims == [1, 3675, 3738]


def _check_calendar_first_gateway(monkeypatch):
    for raw, idle in (
        ("2026-12-25T11:00:00-03:00", True),
        ("2026-12-26T11:00:00-03:00", True),
        ("2026-12-28T10:00:00-03:00", True),  # A3 not an IOL scope grant
        ("2026-12-28T10:15:00-03:00", False),
        ("2026-12-28T10:30:00-03:00", False),
        ("2026-12-28T17:30:00-03:00", False),
        ("2026-12-28T18:01:00-03:00", True),
        ("2026-12-31T11:00:00-03:00", True),
        ("2027-01-04T11:00:00-03:00", True),
        ("2026-12-28T11:00:00", True),
        ("malformed", True),
    ):
        assert runtime._iol_scope_idle(raw) is idle, raw
    # Closed bootstrap/retirement use held-key projection alone, even if the
    # whole universe is inaccessible. Never invent scanner/reference authority.
    key = ("GD30", "BONOS", "BYMA", "ARS", "A-24HS")
    def forbid(*args, **kwargs):
        raise AssertionError("closed scope queried full catalogue")
    monkeypatch.setattr(runtime, "_iol_gateway_scopes", forbid)
    monkeypatch.setattr(runtime, "_iol_gateway_exit_keys", lambda _: (key, key))
    hints = SimpleNamespace(clear=lambda: None)
    assert runtime._iol_gateway_dormant_scopes(object(), hints=hints) == (
        {"scanner": (), "exit_reader": ()}, (key, key), (), ())



def _exercise_clock(monkeypatch, *, stop_at=75, fail_first=False):
    clock = [0]
    counts = {name: [] for name in ("poll", "health", "spot", "future", "mark", "trim", "heartbeat")}
    def seen(name):
        counts[name].append(clock[0])

    broker = SimpleNamespace(session_policy=None, quote_max_age_seconds=15,
        trade_max_age_seconds=15, supervise_futures=lambda *_: seen("future"),
        mark_equity=lambda *_args, **_kw: seen("mark"))
    class Supervisor:
        def __init__(self, *_args, **_kw):
            pass
        def tick(self):
            seen("spot")
            if fail_first and clock[0] == 0:
                raise sqlite3.OperationalError("fixture tick interrupted")
        def heartbeat(self, _at, state, _detail):
            counts["heartbeat"].append((clock[0], state))

    class Feed:
        def __init__(self, **_kw):
            pass
        def serve(self, _stop):
            raise AssertionError("no real provider thread")
        def observation(self, _at):
            return "OUTSIDE_FUTURES_PAPER_WINDOW", {}
        def invalidate(self, _):
            pass

    class Thread:
        def __init__(self, *_args, **kwargs):
            assert kwargs["name"] == "porota-a3-futures-data"
        def start(self):
            pass
        def join(self, timeout):
            assert timeout == 3

    monkeypatch.setitem(sys.modules, "rc6_futures_visor", SimpleNamespace(VisorFuturesFeed=Feed))
    monkeypatch.setitem(sys.modules, "rc6_paper_admission_gate",
                        SimpleNamespace(visor_futures_admission_guard=lambda **_: None))
    monkeypatch.setattr(runtime.threading, "Thread", Thread)
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(runtime, "broker_from_environment", lambda *_args, **_kw: broker)
    monkeypatch.setattr(runtime, "_role_component", lambda name: Supervisor)
    monkeypatch.setattr(runtime, "_quiet_paper_window", lambda _: clock[0] < 65)
    monkeypatch.setattr(runtime, "_release_quiet_heap", lambda: seen("trim"))
    monkeypatch.setattr(runtime, "publish_child_health", lambda *_args, **_kw: seen("health"))
    monkeypatch.setattr(runtime, "_best_effort_runtime_event", lambda *_args, **_kw: True)
    children = SimpleNamespace(gateway_role="iol_gateway", poll=lambda: seen("poll"),
                               close=lambda: None)

    class Stop:
        def is_set(self):
            return clock[0] >= stop_at
        def wait(self, delay):
            assert delay == 5  # actual child and health clock never slowed
            clock[0] += delay
            return self.is_set()

    runtime.run_clock(object(), children, Stop(),
                      clock_fn=lambda: "2026-12-26T12:00:00+00:00")
    return counts


def _check_controller(monkeypatch):
    c = _exercise_clock(monkeypatch)
    assert c["poll"] == c["health"] == list(range(0, 75, 5))
    assert c["spot"] == c["future"] == [0, 15, 30, 45, 60, 65, 70]
    assert c["mark"] == [0, 60, 65]  # immediate valuation at active transition
    assert c["trim"] == [0]
    assert c["heartbeat"] == [(75, "STOPPED")]


def _check_retry(monkeypatch):
    c = _exercise_clock(monkeypatch, stop_at=25, fail_first=True)
    assert c["spot"] == [0, 5, 20]
    assert c["future"] == [5, 20]
    assert c["poll"] == c["health"] == [0, 5, 10, 15, 20]
    assert c["heartbeat"] == [(0, "DEGRADED"), (25, "STOPPED")]


def _check_provenance(monkeypatch, tmp_path):
    # Create an actual health receipt using safe paths and valid existing
    # release coordinates. The provenance fallback should not be touched.
    monkeypatch.setenv("POROTA_BUILD_SHA", "1" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "2" * 40)
    monkeypatch.setattr(runtime, "ROOT", tmp_path)
    provenance = tmp_path / "POROTA_SOURCE_PROVENANCE.json"
    provenance.write_text(json.dumps({"candidate_sha": "3" * 40}))
    original = Path.read_text
    def guarded(path, *args, **kwargs):
        if path == provenance:
            raise AssertionError("unnecessary provenance read with both explicit pins")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", guarded)

    child = SimpleNamespace(gateway_role="iol_gateway", snapshot=lambda: {"scanner": {"pid": 123}})
    store = SimpleNamespace(path=str(tmp_path / "paper_v17" / "observer_v17.db"))
    row = runtime.publish_child_health(store, child, recorded_at="2026-12-26T12:00:00+00:00")
    assert row["source_sha"] == "1" * 40 and row["candidate_tree_sha"] == "2" * 40
    assert row["children"] == {"scanner": {"pid": 123}}
    assert row["mode"] == "PRODUCTION_PAPER" and row["real_orders_sent"] == 0

class _Patches:
    def __init__(self, stack):
        self.stack = stack

    def setattr(self, target, name, value):
        self.stack.enter_context(patch.object(target, name, value))

    def setitem(self, target, name, value):
        self.stack.enter_context(patch.dict(target, {name: value}))

    def setenv(self, name, value):
        import os
        self.setitem(os.environ, name, value)


class ClosedPaperCadenceTest(unittest.TestCase):
    def test_quiet_market_clock_covers_independent_native_windows(self):
        for at, quiet in CLOCK_CASES:
            with self.subTest(at=at):
                self.assertIs(runtime._quiet_paper_window(at), quiet)

    def test_gateway_calendar_first_and_dormant_scope(self):
        with ExitStack() as stack:
            _check_calendar_first_gateway(_Patches(stack))

    def test_scope_quiet_refresh_and_valid_native_demand_preserve_15s_freshness(self):
        with ExitStack() as stack:
            _check_scope_cadence(_Patches(stack))

    def test_controller_keeps_real_child_clock_and_all_obligations_while_quiet(self):
        with ExitStack() as stack:
            _check_controller(_Patches(stack))

    def test_controller_failed_supervision_retries_at_normal_child_clock(self):
        with ExitStack() as stack:
            _check_retry(_Patches(stack))

    def test_child_health_uses_exact_environment_pins_without_reading_provenance(self):
        with ExitStack() as stack:
            tmp = Path(stack.enter_context(TemporaryDirectory()))
            _check_provenance(_Patches(stack), tmp)


if __name__ == "__main__":
    unittest.main()

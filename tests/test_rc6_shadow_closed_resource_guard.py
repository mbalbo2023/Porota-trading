"""Closed-only resource backpressure and process-owned SHADOW diagnostics."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import live_learning, worker as runtime
from rc6_shadow_runtime.persistence import EvidenceFiles
from datetime import datetime, timezone
CLOSED = datetime(2026,12,23,21,23,tzinfo=timezone.utc)
NEXT_PREOPEN = datetime(2026,12,28,13,20,tzinfo=timezone.utc)


def test_overdue_recovery_reuses_existing_bounded_budgets():
    assert runtime._closed_recovery_delay(10, 20) == 20
    assert runtime._closed_recovery_delay(runtime.POLL_SECONDS, 0) == runtime.POLL_SECONDS
    assert runtime._closed_recovery_delay(45, 0) == 45
    assert runtime._closed_recovery_delay(1000, 0) == runtime.CLOSED_UNCERTAIN_RETRY_SECONDS
    assert runtime._closed_recovery_delay(27, 3, cpu_seconds=27) == 27
    assert runtime._closed_recovery_delay(20, 10, cpu_seconds=5) == 10


@pytest.mark.parametrize("boundary", [False, True])
def test_recovery_is_interruptible_and_checks_native_clock(boundary):
    class Stop:
        def __init__(self):
            self.waits = []
        def is_set(self):
            return False
        def wait(self, seconds):
            self.waits.append(seconds)

    stop = Stop()
    assert runtime.downstream_learning_closed(CLOSED)
    assert not runtime.downstream_learning_closed(NEXT_PREOPEN)
    runtime._wait_closed_recovery(stop, 75,
        lambda: NEXT_PREOPEN if boundary and stop.waits else CLOSED)
    assert stop.waits == ([30] if boundary else [30, 30, 15])


@pytest.mark.parametrize("work_seconds", [45, 27])
def test_overdue_full_downstream_cycle_cools_without_redating_source(tmp_path, monkeypatch, work_seconds):
    """Actual run_worker control flow, not merely an isolated pacing helper."""
    elapsed = [0.0]
    calls = []
    waits = []
    db = tmp_path / "paper.db"  # absent here: the replay stage is independent

    class Worker:
        market_provider = "IOL_REST"
        defer_audit = True
        source_inputs = []
        last_closed_learning_progress = {"state": "BACKLOG"}
        last_closed_audit_reference = None
        pointer_committed_monotonic = None
        def __init__(self):
            self.files = EvidenceFiles(tmp_path / "shadow")
        def tick(self, as_of):
            calls.append(as_of)
            with self.files as files:
                files.write("status.json", {"as_of": as_of, "status": "SHADOW_OBSERVING",
                    "phase": "CLOSED", "mode": "SHADOW", "provider_requests": 0,
                    "real_orders_sent": 0, "real_routes": "NOT_CALLED"})
                files.write("CURRENT.json", {"generation_id": "a"*64})
            # Deterministic measured compute overrun; no stress or sleep.
            elapsed[0] += work_seconds
            self.pointer_committed_monotonic = elapsed[0]
            return {"status": "SHADOW_OBSERVING", "phase": "CLOSED"}

    class Stop:
        def is_set(self):
            return sum(waits) >= work_seconds
        def wait(self, seconds):
            waits.append(seconds)
            elapsed[0] += seconds

    instance = Worker()
    at = CLOSED.isoformat()
    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *args, **kwargs: instance)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(
        monotonic=lambda: elapsed[0], process_time=lambda: elapsed[0]))
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime, "_closed_probe", lambda *a, **kw: None)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "drain", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *_: False)

    runtime.run_worker(db, Stop(), clock_fn=lambda: (CLOSED+timedelta(seconds=elapsed[0])).isoformat(),
                       downstream_paper=True)

    assert calls == [at]
    assert waits == ([30, 15] if work_seconds == 45 else [27])
    with instance.files as files:
        diag = files.read("closed-work.json")
        status = files.read("status.json")
        assert files.read("CURRENT.json") == {"generation_id": "a"*64}
    assert status["as_of"] == at  # no fake renewal or live publication
    assert diag["schema"] == "rc6.shadow-closed-work.v1"
    assert diag["diagnostic_only"] is True
    assert diag["source_freshness_renewed"] is False
    assert diag["overdue_recovery"] is True
    assert diag["next_wait_seconds"] == work_seconds
    assert diag["cycle_cpu_seconds"] == work_seconds
    assert diag["stages"]["hot_cut"]["wall_seconds"] == work_seconds
    assert {"cold_drain_before", "cold_drain_after", "source_probe", "hot_cut"} <= set(diag["stages"])


def test_optional_profile_write_failure_keeps_committed_work_result():
    class BadFiles:
        def __enter__(self):
            raise OSError("private path must not be exported")
        def __exit__(self, *_):
            return False

    profile = runtime._ClosedCycleProfile()
    profile.enabled = True
    assert profile.call("hot_cut", lambda: {"committed": True}) == {"committed": True}
    profile.publish(SimpleNamespace(files=BadFiles()), 40, 40, True)
    assert profile.rows["hot_cut"]["calls"] == 1

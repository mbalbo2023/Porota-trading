"""No new downstream CLOSED analytics starts once a phase boundary is crossed."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import worker as runtime, live_learning
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_679_closed_idle import NEXT_PREOPEN
from tests.test_rc6_shadow_runtime_wiring import OPEN


@pytest.mark.parametrize("live_at", [datetime(2026,12,28,13,20,tzinfo=timezone.utc),
                                        datetime(2026,12,28,13,30,tzinfo=timezone.utc)])
@pytest.mark.parametrize("boundary", ["deferred", "drain", "before_tick", "deep_probe"])
def test_downstream_rechecks_phase_after_closed_work(tmp_path, monkeypatch, live_at, boundary):
    closed = datetime(2026,12,23,21,23,tzinfo=timezone.utc)
    assert runtime.session_context(closed)["phase"] == "CLOSED"
    assert runtime.session_context(live_at)["phase"] in {"PREOPEN", "OPEN"}
    # Downstream restart no longer manufactures eleven full publications:
    # the first proof is checked before any full cut.
    clock_now = [closed]
    actions = []
    class Worker:
        defer_audit = True
        market_provider = "IOL_REST"
        source_inputs = []
        ticks = 0
        database = tmp_path / "paper.sqlite"
        files = EvidenceFiles(tmp_path / "shadow")
        root = files.root
        def tick(self, as_of):
            assert clock_now[0] == closed, "started new analytics after phase boundary"
            self.ticks += 1
            actions.append("tick")
            return {"status":"SHADOW_OBSERVING", "phase":"CLOSED"}
    instance = Worker()
    class Stop:
        waits = []
        def is_set(self):
            return bool(self.waits and clock_now[0] == live_at)
        def wait(self, seconds):
            self.waits.append(seconds)
    stop = Stop()

    def progress(*args, **kwargs):
        actions.append("replay_committed")
        clock_now[0] = live_at
        return {"active": False, "status":"DEFERRED_BRIDGED"}

    def drain(*args):
        actions.append("existing_audit_drained")
        if boundary == "drain":
            clock_now[0] = live_at
        return {"state":"COMPLETE"}

    def probe(*args, **kwargs):
        if boundary == "deep_probe":
            actions.append("probe")
            clock_now[0] = live_at
        return None

    def clock():
        if boundary == "before_tick" and actions == ["existing_audit_drained"]:
            # First refresh after COLD drain is still CLOSED; the independent
            # immediately-before-compute clock is live.
            actions.append("closed_clock_seen")
            return closed
        if boundary == "before_tick" and actions == ["existing_audit_drained", "closed_clock_seen"]:
            clock_now[0] = live_at
        return clock_now[0]

    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime, "_closed_probe", probe)
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *a: boundary == "deferred")
    monkeypatch.setattr(live_learning, "progress_deferred_close", progress)
    monkeypatch.setattr(live_learning, "publish_deferred_status", lambda *a, **kw: pytest.fail("re-dated CLOSED receipt"))
    runtime.run_worker(instance.database, stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == 0
    assert stop.waits[-1] == 1
    assert ("replay_committed" in actions) == (boundary == "deferred")
    assert ("existing_audit_drained" in actions) == (boundary != "deferred")


@pytest.mark.parametrize("at", [NEXT_PREOPEN, OPEN, OPEN + timedelta(hours=7)])
def test_downstream_tick_direct_call_is_guarded_before_evidence_lock(at):
    # No DB or EvidenceFiles required: this role guard must precede all work.
    worker = object.__new__(runtime.ShadowRuntime)
    worker.paper_selection_owner = False
    worker.downstream_paper = True
    worker.market_provider = "IOL_REST"
    with pytest.raises(ValueError, match="SHADOW_NEW_CLOSED_WORK_OUTSIDE_CLOSED"):
        worker.tick(at)

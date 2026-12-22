"""Isolated CLOSED learning does not manufacture new cuts for restart proof."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import worker as runtime
from rc6_shadow_runtime.persistence import EvidenceFiles, read_committed_generation
from tests.test_rc6_679_closed_idle import CLOSED, NEXT_PREOPEN
from tests.test_rc6_shadow_runtime_wiring import OPEN, make_store


@pytest.mark.parametrize("scenario,expected_ticks", [
    ("stable", 1), ("unavailable", 2), ("proof_recovers", 2),
    ("known_backlog", 3), ("incomplete_cold", 2),
    ("after_proof_lost", 2), ("unsettled", 8), ("phase_boundary", 1),
    ("missing_freeze", 2), ("missing_current", 2), ("unsafe_status", 2),
])
def test_downstream_closed_admission_and_recheck(tmp_path, monkeypatch, scenario, expected_ticks):
    class Stop:
        waits = 0
        elapsed = 100.0

        def is_set(self):
            return self.waits >= 8

        def wait(self, seconds):
            self.waits += 1
            self.elapsed += seconds

    stop = Stop()

    class FakeWorker:
        market_provider = "IOL_REST"
        defer_audit = True
        source_inputs = []

        def __init__(self):
            self.root = tmp_path / "shadow"
            self.files = EvidenceFiles(self.root)
            self.ticks = 0
            self.last_closed_learning_progress = None

        def tick(self, at):
            self.ticks += 1
            progress = "BACKLOG" if scenario == "known_backlog" and self.ticks < 3 else "DRAINED"
            self.last_closed_learning_progress = {"state": progress}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": str(self.ticks),
                "manifest_sha256": "a"*64, "source_as_of": at,
                "configuration_fingerprint": "b"*64, "epoch": "test"}
            with self.files as files:
                files.write("status.json", {"phase": "CLOSED", "mode": "SHADOW", "provider_requests": 0,
                    "status": "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION" if scenario=="missing_freeze" else "SHADOW_OBSERVING",
                    "as_of": at, "real_orders_sent": 1 if scenario=="unsafe_status" else 0, "real_routes": "NOT_CALLED"})
                if scenario!="missing_current":
                    files.write("CURRENT.json", {"generation_id": f"{self.ticks:064x}"})
                files.write("checkpoint.json.gz", {"n": self.ticks})
            return {"status": "SHADOW_OBSERVING", "phase": "CLOSED"}

    instance = FakeWorker()

    def signature(worker, at, *, deep_catalog=False):
        if scenario in ("unavailable", "unsettled") or (scenario == "proof_recovers" and stop.waits == 0):
            return None
        if scenario == "after_proof_lost" and stop.waits in (0, 4) and instance.ticks > stop.waits//4:
            return None
        return "deep" if deep_catalog else "shallow"

    def drain(*args):
        reference = getattr(instance, "last_closed_audit_reference", None)
        if reference is not None:
            return {**reference, "state": "PENDING" if scenario=="incomplete_cold" else "COMPLETE"}

    def clock():
        if scenario=="phase_boundary" and stop.waits:
            return NEXT_PREOPEN.isoformat()
        if scenario=="unsettled":
            return (OPEN+timedelta(hours=6,minutes=40)).isoformat()  # 17:10 ART
        return (CLOSED+timedelta(seconds=stop.elapsed)).isoformat()

    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime, "closed_input_signature", signature)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: stop.elapsed))
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)

    runtime.run_worker(tmp_path/"paper.db", stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == expected_ticks
    with instance.files as files:
        status, idle = files.read("status.json"), files.read("idle.json")
        pointer = files.read("CURRENT.json")
        if scenario=="missing_current":
            assert pointer is None
        else:
            assert pointer["generation_id"] == f"{expected_ticks:064x}"
        assert files.read("checkpoint.json.gz") == {"n": expected_ticks}
    if scenario in ("stable", "proof_recovers", "known_backlog"):
        assert idle["last_generation_id"] == pointer["generation_id"]
        assert idle["source_freshness_renewed"] is False
    elif scenario in ("unavailable", "incomplete_cold", "after_proof_lost", "missing_freeze", "missing_current"):
        assert idle is None
        assert status["status"] == "FAIL_CLOSED"
        assert status["reason"] == "SHADOW_CLOSED_INPUT_PROOF_RETRY"
        assert status["source_state"] == "NO_VERIFICADO"
        assert status["source_freshness_renewed"] is False
        assert status["real_orders_sent"] == 0
    elif scenario=="unsafe_status":
        assert idle is None and status["real_orders_sent"]==1  # never mask prior unsafe evidence


def test_uncertainty_revokes_live_without_altering_historical_receipt(tmp_path):
    store, _ = make_store(tmp_path, count=1)
    worker = runtime.ShadowRuntime(store.path, evidence_root=tmp_path/"shadow", source_roots=[])
    worker.tick(CLOSED)
    old = read_committed_generation(worker.root)
    runtime.publish_closed_uncertainty(worker, CLOSED+timedelta(seconds=30))
    with pytest.raises(ValueError, match="GENERATION_REVOKED_OR_PUBLICATION_IN_PROGRESS"):
        read_committed_generation(worker.root)
    historical = read_committed_generation(worker.root, require_current_status=False)
    assert historical["pointer"] == old["pointer"]
    assert historical["status"] == old["status"]
    assert historical["report"] == old["report"]
    negative = worker.files.read("status.json")
    assert negative["source_freshness_renewed"] is False
    runtime.publish_closed_uncertainty(worker, CLOSED+timedelta(seconds=60))
    assert worker.files.read("status.json")==negative

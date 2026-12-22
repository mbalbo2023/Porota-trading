"""A bounded exact native CLOSED proof may recover a shallow timeout."""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from rc6_shadow_runtime import worker as runtime
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_679_closed_idle import CLOSED, NEXT_PREOPEN
from tests.test_rc6_shadow_runtime_wiring import OPEN, make_store


def test_fallback_preserves_native_exact_catalog_and_phase_guards(tmp_path, monkeypatch):
    store, assets = make_store(tmp_path, count=1)
    worker = runtime.ShadowRuntime(store.path, evidence_root=tmp_path / "shadow", source_roots=[])
    # Exercise the actual native deadline (not a mocked signature): a jump
    # just after the first deadline makes the .75s native probe fail. A
    # stable clock thereafter allows the independent native 2s deep proof.
    ticks = iter((0.0, 1.0))
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: next(ticks, 1.0)))
    before = runtime._closed_probe(worker, CLOSED)
    assert before is not None and before[0] == "deep"
    assert before[1] == runtime.closed_input_signature(worker, CLOSED, deep_catalog=True)
    with store.connect() as c:
        c.execute("UPDATE financial_instrument_catalog SET metadata_json=? WHERE ticker=?",
                  ('{"changed":true}', assets[0]["ticker"]))
    changed = runtime._closed_probe(worker, CLOSED + timedelta(seconds=1), prefer_deep=True)
    assert changed is not None and changed[0] == "deep" and changed != before
    for at in (OPEN, NEXT_PREOPEN, OPEN + timedelta(hours=6, minutes=31)):
        assert runtime._closed_probe(worker, at) is None
        assert runtime._closed_probe(worker, at, prefer_deep=True) is None
    with store.connect() as c:
        c.execute("ALTER TABLE paper_daily_risk ADD COLUMN unreviewed_policy TEXT")
    assert runtime._closed_probe(worker, CLOSED) is None


@pytest.mark.parametrize("scenario,expected_ticks", [
    ("stable", 12), ("mutation_during_tick", 13), ("mode_switch", 13),
    ("mode_switch_equal_strings", 13), ("both_unavailable", 17),
    ("deep_unavailable_after_baseline", 17), ("learning_backlog", 14),
    ("wrong_cold_receipt", 14), ("pending_cold_receipt", 14),
    ("phase_boundary", 17),
])
def test_worker_closed_fallback_keeps_same_mode_and_completion_guards(
        tmp_path, monkeypatch, scenario, expected_ticks):
    class FakeWorker:
        defer_audit = True
        source_inputs = []

        def __init__(self):
            self.files = EvidenceFiles(tmp_path / "shadow")
            self.ticks = 0

        def tick(self, as_of):
            self.ticks += 1
            self.last_closed_learning_progress = {
                "state": "BACKLOG" if scenario == "learning_backlog" and self.ticks < 14 else "DRAINED"}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": str(self.ticks),
                "manifest_sha256": "a" * 64, "source_as_of": as_of,
                "configuration_fingerprint": "b" * 64, "epoch": "test"}
            phase = runtime.session_context(as_of)["phase"]
            with self.files as files:
                files.write("status.json", {"phase": phase, "status": "SHADOW_OBSERVING",
                    "as_of": as_of, "real_orders_sent": 0, "real_routes": "NOT_CALLED"})
                files.write("CURRENT.json", {"generation_id": f"{self.ticks:064x}"})
            return {"status": "SHADOW_OBSERVING", "phase": phase}

    instance = FakeWorker()

    class Stop:
        waits = 0

        def is_set(self):
            return self.waits >= 17

        def wait(self, seconds):
            self.waits += 1

    stop = Stop()
    calls = []

    def signature(worker, at, *, deep_catalog=False):
        calls.append((stop.waits, instance.ticks, deep_catalog))
        if runtime.session_context(at)["phase"] != "CLOSED":
            return None
        if scenario == "both_unavailable":
            return None
        if scenario == "deep_unavailable_after_baseline" and deep_catalog and stop.waits >= 12:
            return None
        if scenario in {"mode_switch", "mode_switch_equal_strings"}:
            if not deep_catalog:
                return ("equal" if scenario == "mode_switch_equal_strings" else "shallow") if stop.waits < 12 else None
            return "equal" if scenario == "mode_switch_equal_strings" else "deep"
        if deep_catalog:
            return "changed" if scenario == "mutation_during_tick" and instance.ticks >= 12 else "deep"
        return None

    def drain(*args):
        reference = getattr(instance, "last_closed_audit_reference", None)
        if reference is not None:
            receipt = {**reference, "state": "COMPLETE"}
            if instance.ticks < 14 and scenario == "wrong_cold_receipt":
                receipt["manifest_sha256"] = "c" * 64
            if instance.ticks < 14 and scenario == "pending_cold_receipt":
                receipt["state"] = "PENDING"
            return receipt

    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime, "closed_input_signature", signature)
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)

    def clock():
        if scenario == "phase_boundary" and instance.ticks >= 12:
            return NEXT_PREOPEN.isoformat()
        return CLOSED.isoformat()

    runtime.run_worker(tmp_path / "paper.db", stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == expected_ticks
    with instance.files as files:
        idle = files.read("idle.json")
    if expected_ticks == 17:
        assert idle is None
    else:
        assert idle["last_generation_id"] == f"{expected_ticks:064x}"
        assert idle["source_freshness_renewed"] is False
    if scenario == "stable":
        # Twelve forced startup cuts still run. A settled exact proof is
        # evaluated once per idle poll, with no preliminary shallow retry.
        assert [c[2] for c in calls if c[0] == 11] == [False, True, True]
        assert [c[2] for c in calls if c[0] >= 12] == [True] * 5

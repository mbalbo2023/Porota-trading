"""A bounded exact native CLOSED proof may recover a shallow timeout."""
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

from cg_paper_workspace import artifact_root
from rc6_shadow_runtime import worker as runtime
from rc6_shadow_runtime.daily_work import FILE as DAILY, PARKED
from scripts.rc6_source_cycle_dispatch import postclose_window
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


@pytest.mark.parametrize("scenario,expected_ticks,complete", [
    ("stable", 1, True), ("mutation_during_tick", 1, True), ("mode_switch", 1, True),
    ("mode_switch_equal_strings", 1, True), ("both_unavailable", 1, True),
    ("deep_unavailable_after_baseline", 1, True), ("learning_backlog", 3, True),
    ("wrong_cold_receipt", 1, False), ("pending_cold_receipt", 1, False),
    ("phase_boundary", 1, False),
])
def test_worker_closed_fallback_keeps_same_mode_and_completion_guards(
        tmp_path, monkeypatch, scenario, expected_ticks, complete):
    # The old Oct-05 18:05 cut is outside its 17:23–17:30 daily slot.
    # Use a real audited common postclose window after COM19031. Only an
    # admitted batch may drain known backlog; no twelve redundant startup
    # cuts or new cut to turn an uncertain proof into source freshness.
    admitted = postclose_window(date(2026, 12, 22))[0]
    next_preopen = admitted + timedelta(hours=15, minutes=57)
    database = tmp_path / "paper.db"
    database.touch()

    class FakeWorker:
        market_provider = "IOL_REST"
        defer_audit = True
        source_inputs = []

        def __init__(self):
            self.database = database
            self.root = artifact_root(database) / "dynamic-shadow"
            self.files = EvidenceFiles(self.root)
            self.ticks = 0
            self.last_closed_audit_reference = None
            self.last_closed_learning_progress = None

        def tick(self, as_of):
            self.ticks += 1
            pending = scenario == "learning_backlog" and self.ticks < 3
            self.last_closed_learning_progress = {
                "state": "BACKLOG" if pending else "DRAINED",
                "cursor_progress_sha256": f"{self.ticks:064x}"}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": str(self.ticks),
                "manifest_sha256": "a" * 64, "source_as_of": as_of,
                "configuration_fingerprint": "b" * 64, "epoch": "test"}
            with self.files as files:
                files.write("status.json", {"phase": "CLOSED", "mode": "SHADOW",
                    "status": "SHADOW_OBSERVING", "as_of": as_of, "provider_requests": 0,
                    "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                    "closed_learning_progress": self.last_closed_learning_progress})
                pointer={"generation_id":f"{self.ticks:064x}","manifest_sha256":"f"*64,"sequence":self.ticks}
                files.write("CURRENT.json", pointer)
                files.write("publication.json", {"schema":"rc6.publication-cost.v1", **pointer, "source_as_of":as_of})
            return {"status": "SHADOW_OBSERVING", "phase": "CLOSED"}

    instance = FakeWorker()

    class Stop:
        waits = 0
        limit = 8
        def is_set(self):
            return self.waits >= self.limit
        def wait(self, seconds):
            self.waits += 1

    stop = Stop()
    calls = []

    def signature(worker, at, *, deep_catalog=False):
        result = None
        if runtime.session_context(at)["phase"] == "CLOSED" and scenario != "both_unavailable":
            if scenario == "deep_unavailable_after_baseline":
                result = "deep" if deep_catalog and instance.ticks == 0 else None if deep_catalog else "shallow"
            elif scenario in {"mode_switch", "mode_switch_equal_strings"}:
                if deep_catalog:
                    result = "equal" if scenario == "mode_switch_equal_strings" else "deep"
                elif instance.ticks == 0:
                    result = "equal" if scenario == "mode_switch_equal_strings" else "shallow"
            elif deep_catalog:
                result = "changed" if scenario == "mutation_during_tick" and instance.ticks >= 1 else "deep"
        calls.append((instance.ticks, deep_catalog, result))
        return result

    def drain(*args):
        reference = instance.last_closed_audit_reference
        if reference is not None:
            receipt = {**reference, "state": "COMPLETE"}
            if scenario == "wrong_cold_receipt":
                receipt["manifest_sha256"] = "c" * 64
            if scenario == "pending_cold_receipt":
                receipt["state"] = "PENDING"
            return receipt

    from rc6_shadow_runtime import spot_exit_replay, live_learning
    monkeypatch.setattr(spot_exit_replay, "run_closed", lambda *a, **kw:{
        "state":"DRAINED","cursor":1,"highest":1,"debt_capacity":{"state":"DRAINED","cursor":1}})
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *_:False)
    monkeypatch.setattr(runtime, "_closed_batch_frontier", lambda *_:"same")
    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime, "closed_input_signature", signature)
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)

    def clock():
        if scenario == "phase_boundary" and instance.ticks:
            return next_preopen.isoformat()
        return admitted.isoformat()

    runtime.run_worker(database, stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == expected_ticks
    with instance.files as files:
        daily = files.read(DAILY)
        parked = files.read(PARKED)
        assert daily["state"] == ("COMPLETE" if complete else "ACTIVE")
        assert daily["session"] == "2026-12-22"
        assert files.read("idle.json") is None
        pointer = files.read("CURRENT.json")
        assert pointer["generation_id"] == f"{expected_ticks:064x}"
        status = files.read("status.json")
        assert status["real_orders_sent"] == status["provider_requests"] == 0
        if complete:
            assert daily["completion_proof"]["generation_id"] == pointer["generation_id"]
            assert daily["source_freshness_renewed"] is False
            assert parked["reason"] == "DAILY_BATCH_COMPLETE"
        elif scenario != "phase_boundary":
            assert parked["reason"] == "DAILY_BATCH_DEFERRED"
        assert parked["source_freshness_renewed"] is False
    if scenario == "stable":
        assert calls == [(0, False, None), (0, True, "deep"), (1, True, "deep")]
    elif scenario == "mutation_during_tick":
        assert calls == [(0, False, None), (0, True, "deep"), (1, True, "changed")]
    elif scenario in {"mode_switch", "mode_switch_equal_strings"}:
        # An after-cut shallow failure cannot be substituted with a deep
        # digest, even when the strings happen to match.
        assert calls[-1] == (1, False, None)
    elif scenario == "deep_unavailable_after_baseline":
        assert (1, True, None) in calls
    # Restart at the same canonical slot: COMPLETE or ambiguous ACTIVE
    # cannot create a new generation. A deferred day needs real evidence.
    stop.limit = stop.waits + 1
    runtime.run_worker(database, stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == expected_ticks

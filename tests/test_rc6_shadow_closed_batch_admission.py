"""Bounded, wake-only CLOSED admission; exact proof remains authoritative."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sqlite3

import pytest

from rc6_shadow_runtime import legacy_family, live_learning, spot_exit_replay, tenure, worker as runtime
from rc6_shadow_runtime.persistence import EvidenceFiles
CLOSED = datetime(2026, 12, 23, 21, 23, tzinfo=timezone.utc)
NEXT_PREOPEN = datetime(2026, 12, 28, 13, 20, tzinfo=timezone.utc)


def test_batch_frontier_is_wake_hint_not_financial_proof(tmp_path, monkeypatch):
    db = tmp_path/"paper.db"
    selection = tmp_path/"selection"
    own = tmp_path/"dynamic-shadow"
    selection.mkdir()
    own.mkdir()
    source = tmp_path/"external-source.json"
    source.write_text("{}")
    with sqlite3.connect(db) as c:
        c.executescript("""
            CREATE TABLE observer_state(id INTEGER PRIMARY KEY,mode TEXT,real_orders_sent INTEGER,heartbeat INTEGER);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,0);
            CREATE TABLE paper_events(id INTEGER PRIMARY KEY,detail TEXT);
            CREATE TABLE paper_positions(id INTEGER PRIMARY KEY,quantity INTEGER);
            INSERT INTO paper_positions VALUES(1,5);
        """)
    instance = SimpleNamespace(database=db, root=own, source_inputs=[source],
        capacity_controller=SimpleNamespace(protected_paths=[], environ={}))
    monkeypatch.setattr("rc6_paper_selection_contract.root", lambda _: selection)
    first = runtime._closed_batch_frontier(instance, CLOSED)
    assert first is not None
    # Redundant observer heartbeat must not globally wake CLOSED learning.
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET heartbeat=1")
        c.execute("UPDATE paper_positions SET quantity=7 WHERE id=1")
    assert runtime._closed_batch_frontier(instance, CLOSED) == first
    # This is explicitly not content equality: a mutable row changed in
    # place. The admission deadline must force the existing exact proof.
    lease = runtime._ClosedBatchAdmission()
    lease.arm(first, first, until=60, now=0, kind="EXACT_IDLE")
    assert lease.can_wait(first, 30)
    assert not lease.can_wait(first, 60)
    # A new native append wakes without waiting for that reconciliation.
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO paper_events(detail) VALUES('new fact')")
    new = runtime._closed_batch_frontier(instance, CLOSED)
    assert new is not None and new != first
    assert not lease.can_wait(new, 30)
    # Independent source revision and new pending private COLD capture wake.
    source.write_text('{"new":true}')
    changed = runtime._closed_batch_frontier(instance, CLOSED)
    assert changed is not None and changed != new
    cold = own/"cold-audit"
    cold.mkdir()
    (cold/"queue.json").write_text('{"state":"PENDING"}')
    queued = runtime._closed_batch_frontier(instance, CLOSED)
    assert queued is not None and queued != changed
    # Unknown source/paper safety are never eligible.
    with sqlite3.connect(db) as c:
        c.execute("UPDATE observer_state SET real_orders_sent=1")
    assert runtime._closed_batch_frontier(instance, CLOSED) is None
    assert runtime._closed_batch_frontier(instance, NEXT_PREOPEN) is None


def test_admission_not_rolling_or_persisted():
    lease = runtime._ClosedBatchAdmission()
    assert not lease.can_wait("same", 0)
    lease.arm("same", "changed", until=60, now=0, kind="EXACT_IDLE")
    assert not lease.can_wait("same", 1)
    lease.arm("same", "same", until=60, now=0, kind="EXACT_IDLE")
    assert lease.can_wait("same", 59)
    assert not lease.can_wait(None, 59)
    assert not lease.can_wait("changed", 59)
    assert not lease.can_wait("same", 60)
    # The restart cannot inherit a private admission shortcut.
    assert not runtime._ClosedBatchAdmission().can_wait("same", 1)


@pytest.mark.parametrize("scenario", [
    "unchanged", "new_input", "partial_backlog", "native_phase", "restart",
    "uncertain", "stalled", "active_clock", "legacy_partial_gap", "malformed_receipt",
])
def test_actual_closed_loop_batch_admission(tmp_path, monkeypatch, scenario):
    db = tmp_path/"paper.db"
    db.touch()
    calls = {"replay": [], "cold": [], "proof": [], "hot": [], "frontier": [],
             "legacy": [], "tenure": []}

    class Stop:
        waits = 0
        elapsed = 100.0
        limit = 4
        def is_set(self):
            return self.waits >= self.limit
        def wait(self, seconds):
            self.waits += 1
            self.elapsed += seconds

    stop = Stop()
    if scenario in ("uncertain", "stalled"):
        stop.limit = 6

    class Worker:
        market_provider = "IOL_REST"
        defer_audit = True
        source_inputs = []
        def __init__(self):
            self.database = db
            self.root = tmp_path/"dynamic-shadow"
            self.files = EvidenceFiles(self.root)
            self.ticks = 0
            self.last_closed_audit_reference = None
        def tick(self, at):
            calls["hot"].append(stop.waits)
            self.ticks += 1
            self.last_closed_learning_progress = {"state": "DRAINED", "cursor_progress_sha256":"c"*64}
            if scenario in ("stalled", "active_clock"):
                self.last_closed_learning_progress = {"state":"BACKLOG",
                    "no_active_clock_work":scenario == "stalled",
                    "cursor_progress_sha256":"a"*64}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": str(self.ticks),
                "manifest_sha256": "a"*64, "source_as_of": at,
                "configuration_fingerprint": "b"*64, "epoch": "test"}
            with self.files as files:
                files.write("status.json", {"phase":"CLOSED", "mode":"SHADOW", "provider_requests":0,
                    "as_of":at, "status":"SHADOW_OBSERVING", "real_orders_sent":0,"real_routes":"NOT_CALLED",
                    "closed_learning_progress":self.last_closed_learning_progress})
                pointer={"generation_id":f"{self.ticks:064x}","manifest_sha256":"f"*64,"sequence":self.ticks}
                files.write("CURRENT.json",pointer)
                files.write("publication.json",{"schema":"rc6.publication-cost.v1",**pointer,"source_as_of":at})
            return {"status":"SHADOW_OBSERVING","phase":"CLOSED"}

    instance = Worker()
    if scenario == "legacy_partial_gap":
        instance.root.mkdir()
        instance.files.path("family-execution.sqlite3").touch()
        with instance.files as files:
            files.write("fixture-gap.json", {"state":"PARTIAL_GAP","gaps":1})
    def latest_fact():
        return "new" if scenario == "new_input" and stop.waits >= 2 else "same"
    def marker(worker, at):
        calls["frontier"].append(stop.waits)
        if scenario in ("uncertain", "stalled"):
            # Real hint includes status.json's revision: first negative
            # publication changes it, so no admission lease can be armed.
            status = instance.files.read("status.json") or {}
            return (latest_fact(), status.get("status"))
        return latest_fact()
    def signature(worker, at, *, deep_catalog=False):
        calls["proof"].append(stop.waits)
        if scenario == "uncertain":
            return None
        return ("deep" if deep_catalog else "shallow") + latest_fact()
    def replay(*args, **kwargs):
        calls["replay"].append(stop.waits)
        if scenario == "malformed_receipt":
            return {"state":"DRAINED","debt_capacity":{"state":"DRAINED"}}
        return {"state":"BACKLOG" if scenario == "partial_backlog" else "DRAINED",
                "cursor":1,"highest":2 if scenario == "partial_backlog" else 1,
                "debt_capacity":{"state":"DRAINED","cursor":1}}
    def drain(*args):
        calls["cold"].append(stop.waits)
        ref = instance.last_closed_audit_reference
        return {**ref, "state":"COMPLETE"} if ref is not None else None
    def family_drain(*args, **kwargs):
        calls["legacy"].append(stop.waits)
        return {"status":"PARTIAL_GAP","active":False,"backlog":0,"gaps":1}
    def tenure_replay(*args, **kwargs):
        calls["tenure"].append(stop.waits)
        return {"status":"NO_VERIFICADO_REPLAY_GAPS","pending":0}
    def clock():
        if scenario == "native_phase" and stop.waits >= 2:
            return NEXT_PREOPEN.isoformat()
        return (CLOSED+timedelta(seconds=stop.elapsed)).isoformat()

    monkeypatch.setattr("cg_paper_workspace.artifact_root", lambda _:tmp_path)
    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda:stop.elapsed))
    monkeypatch.setattr(runtime.os, "nice", lambda _:None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda:{})
    monkeypatch.setattr(runtime, "_closed_batch_frontier", marker)
    monkeypatch.setattr(runtime, "closed_input_signature", signature)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a:None)
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a:None)
    monkeypatch.setattr(spot_exit_replay, "run_closed", replay)
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *_:False)
    monkeypatch.setattr("rc6_paper_selection_contract.ledger_source_identity", lambda _:"fixture")
    monkeypatch.setattr(legacy_family, "drain", family_drain)
    monkeypatch.setattr(tenure, "replay_due", tenure_replay)
    runtime.run_worker(db, stop, clock_fn=clock, downstream_paper=True)

    terminal = {"unchanged", "restart", "legacy_partial_gap", "new_input",
                "native_phase", "uncertain"}
    if scenario in terminal:
        # The admitted logical batch completed once. New data and restarts
        # cannot authorize a second same-day compute.
        assert calls["hot"] == [0]
        assert calls["replay"] == [0]
        assert calls["frontier"] == [0]
        if scenario == "legacy_partial_gap":
            assert calls["legacy"] == [0] and calls["tenure"] == [0]
            assert instance.files.read("fixture-gap.json") == {"state":"PARTIAL_GAP","gaps":1}
        from rc6_shadow_runtime.daily_work import FILE
        assert instance.files.read(FILE)["state"] == "COMPLETE"
    elif scenario == "malformed_receipt":
        assert calls["hot"] == [0] and calls["replay"] == [0]
        from rc6_shadow_runtime.daily_work import FILE
        assert instance.files.read(FILE)["state"] == "ACTIVE" # not falsely complete
    elif scenario == "partial_backlog":
        assert calls["hot"][0] == 0
        assert len(calls["replay"]) > 1 # known auxiliary work remains in same admission
    elif scenario in ("stalled", "active_clock"):
        assert calls["hot"][0] == 0 and len(calls["hot"]) > 1
        assert len(calls["replay"]) > 1 # known cursor remains in same batch

    status = instance.files.read("status.json")
    assert status["real_orders_sent"] == 0
    if scenario == "restart":
        ticks = instance.ticks
        stop.limit = stop.waits+1
        runtime.run_worker(db, stop, clock_fn=clock, downstream_paper=True)
        assert instance.ticks == ticks

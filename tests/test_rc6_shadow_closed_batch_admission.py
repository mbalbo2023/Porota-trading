"""Bounded, wake-only CLOSED admission; exact proof remains authoritative."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sqlite3

import pytest

from cg_paper_workspace import artifact_root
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
            self.root = artifact_root(db)/"dynamic-shadow"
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
        instance.root.mkdir(parents=True)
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


@pytest.mark.parametrize(("terminal", "boundary"), [
    (True, None), (False, None), (True, "PREOPEN"), (True, "OPEN"),
], ids=["complete", "ambiguous-no-cursor", "next-preopen", "next-open"])
def test_unowned_downstream_runtime_released_before_first_idle_wait(tmp_path, monkeypatch, terminal, boundary):
    """A completed/ambiguous logical batch must relinquish the analytical object before sleeping."""
    _assert_unowned_downstream_release(tmp_path, monkeypatch, terminal, boundary)


@pytest.mark.parametrize("terminal", [True, False], ids=["complete", "ambiguous-no-cursor"])
def test_phase_scoped_batch_exits_without_wait_or_resident_heartbeat(tmp_path, monkeypatch, terminal):
    _assert_unowned_downstream_release(tmp_path, monkeypatch, terminal, None, scoped=True)


def _assert_unowned_downstream_release(tmp_path, monkeypatch, terminal, boundary, *, scoped=False):
    import weakref
    from rc6_shadow_runtime.daily_work import FILE, PARKED
    db = tmp_path / "paper.db"
    db.touch()
    root = artifact_root(db) / "dynamic-shadow"
    evidence = EvidenceFiles(root)
    live_refs = []
    constructed = []
    trims = []
    calls = []
    elapsed = [100.0]
    crossed_after_release = [False]
    captures = []

    class Worker:
        market_provider = "IOL_REST"
        defer_audit = True
        source_inputs = []
        pointer_committed_monotonic = None

        def __init__(self):
            self.files = EvidenceFiles(root)
            self.root = root
            self.database = db
            self.last_closed_audit_reference = None
            live_refs.append(weakref.ref(self))
            constructed.append("ANALYTICS")

        def tick(self, at):
            calls.append(at)
            self.last_closed_learning_progress = {"state": "DRAINED", "cursor_progress_sha256": "c" * 64}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": "1",
                "manifest_sha256": "a" * 64, "source_as_of": at,
                "configuration_fingerprint": "b" * 64, "epoch": "test"}
            pointer = {"generation_id": "1" * 64, "manifest_sha256": "f" * 64, "sequence": 1}
            with self.files as files:
                files.write("status.json", {"phase": "CLOSED", "mode": "SHADOW",
                    "provider_requests": 0, "as_of": at, "status": "SHADOW_OBSERVING",
                    "real_orders_sent": 0, "real_routes": "NOT_CALLED",
                    "closed_learning_progress": self.last_closed_learning_progress})
                files.write("CURRENT.json", pointer)
                files.write("publication.json", {"schema": "rc6.publication-cost.v1",
                    **pointer, "source_as_of": at})
            # A measured overdue cycle would otherwise schedule extended recovery.
            elapsed[0] += 45
            self.pointer_committed_monotonic = elapsed[0]
            return {"status": "SHADOW_OBSERVING", "phase": "CLOSED"}

    class Capture:
        market_provider = "IOL_REST"

        def __init__(self):
            live_refs.append(weakref.ref(self))
            constructed.append("CAPTURE")

        def _continue_legacy_cases(self, at):
            captures.append(at)

    class Stop:
        waits = 0
        def is_set(self):
            return self.waits >= 1
        def wait(self, seconds):
            if scoped:
                pytest.fail("a scoped terminal owner must return, not park or sleep")
            self.waits += 1
            receipt = evidence.read(FILE)
            assert receipt["state"] == ("COMPLETE" if terminal else "ACTIVE")
            assert live_refs[0]() is None, "unowned analytical worker held across sleep"
            assert any(trims), "heap release must occur after relinquishing worker"
            parked = evidence.read(PARKED)
            if boundary == "OPEN":
                # A new legitimate capture adapter may exist, but not the
                # prior analytical runtime or its old daily admission.
                assert len(live_refs) == 2 and live_refs[1]() is not None
                assert constructed == ["ANALYTICS", "CAPTURE"]
                assert parked is None and seconds == 1
                assert len(captures) == 1
            else:
                assert len(live_refs) == 1 and captures == []
                assert constructed == ["ANALYTICS"]
                assert parked["reason"] == ("POSTCLOSE_NOT_DUE" if boundary else
                    "DAILY_BATCH_COMPLETE" if terminal else "DAILY_BATCH_DEFERRED")
                assert parked["source_freshness_renewed"] is False
                expected_date = "2026-12-28" if boundary else "2026-12-23"
                assert parked["session_date_ar"] == expected_date
            profile = evidence.read("closed-work.json")
            assert profile["overdue_recovery"] is False and profile["next_wait_seconds"] == 0
            assert "idle_allocator" in profile["stages"]
            elapsed[0] += seconds

    def drain(*_):
        current = live_refs[-1]()
        ref = current.last_closed_audit_reference
        return {**ref, "state": "COMPLETE"} if ref is not None else None

    def replay(*args, **kwargs):
        return {"state": "DRAINED", "cursor": 1, "highest": 1,
                "debt_capacity": {"state": "DRAINED", **({"cursor": 1} if terminal else {})}}

    def trim():
        released = live_refs[-1]() is None
        trims.append(released)
        # Move directly across calendar phases after the completed object's
        # release, before the next park decision, without sleep or real clock.
        if released and boundary:
            crossed_after_release[0] = True
        return {}

    def clock():
        if crossed_after_release[0]:
            at = NEXT_PREOPEN if boundary == "PREOPEN" else NEXT_PREOPEN + timedelta(minutes=40)
        else:
            at = CLOSED + timedelta(seconds=elapsed[0])
        return at.isoformat()

    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: Worker())
    monkeypatch.setattr(runtime, "OpenCapture", lambda *a, **kw: Capture())
    monkeypatch.setattr(runtime._PaperPublicationCursor, "capture", lambda *a, **kw: False)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: elapsed[0],
                                                        process_time=lambda: elapsed[0]))
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)
    monkeypatch.setattr(runtime, "release_idle_heap", trim)
    monkeypatch.setattr(runtime, "_closed_batch_frontier", lambda *_: "stable")
    monkeypatch.setattr(runtime, "closed_input_signature", lambda *a, deep_catalog=False, **kw: "deep" if deep_catalog else "shallow")
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(spot_exit_replay, "run_closed", replay)
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *_: False)

    from rc6_shadow_runtime.learning_clock import PhaseRunScope, PhaseRunExit
    scope=PhaseRunScope("2026-12-23","POSTCLOSE_BATCH") if scoped else None
    outcome=runtime.run_worker(db, Stop(), clock_fn=clock, downstream_paper=True, phase_scope=scope)
    assert len(calls) == 1
    assert evidence.read("status.json")["as_of"] == calls[0]
    if scoped:
        assert outcome is PhaseRunExit.BATCH_OWNER_RELEASED
        assert evidence.read(FILE)["state"] == ("COMPLETE" if terminal else "ACTIVE")
        assert evidence.read(PARKED) is None
        assert live_refs[0]() is None and any(trims)
        assert constructed == ["ANALYTICS"] and not captures

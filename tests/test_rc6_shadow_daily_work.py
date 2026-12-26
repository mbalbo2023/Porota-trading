from datetime import datetime, timedelta, timezone
import json

import pytest

from cg_paper_workspace import artifact_root
from rc6_shadow_runtime import worker
from rc6_shadow_runtime.daily_work import DailyWork, FILE, PARKED
from rc6_shadow_runtime.learning_clock import postclose_session, workload_reason
from scripts.rc6_deploy_generation_gate import collect, parked_receipt

SATURDAY = "2026-12-26T18:30:00-03:00"
FIRST = "2026-12-23T18:23:00-03:00"
NEXT = "2026-12-28T18:23:00-03:00"
SHA, TREE = "a"*40, "b"*40

@pytest.mark.parametrize("at, reason", [
    (SATURDAY, "NO_TRADING_SESSION"),
    ("2026-12-27T18:30:00-03:00", "NO_TRADING_SESSION"),
    ("2026-12-24T18:30:00-03:00", "NO_TRADING_SESSION"),
    ("2026-12-25T18:30:00-03:00", "NO_TRADING_SESSION"),
    ("2027-01-04T18:30:00-03:00", "UNAUDITED_CALENDAR"),
    ("2026-12-23T18:22:59-03:00", "POSTCLOSE_NOT_DUE"),
    ("2026-12-23T15:00:00-03:00", "OPEN_CAPTURE_ONLY"),
])
def test_calendar_gate_before_worker_initialization(tmp_path, monkeypatch, at, reason):
    assert workload_reason(at) == reason
    assert postclose_session(at) is None
    if reason == "OPEN_CAPTURE_ONLY":
        return
    db = tmp_path/"observer_v17.db"
    db.touch()
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    monkeypatch.setattr(worker, "ShadowRuntime", lambda *a, **k: pytest.fail("heavy worker started"))
    monkeypatch.setattr(worker.os, "nice", lambda *a: None)
    class Stop:
        waits = 0
        def is_set(self): return self.waits >= 3
        def wait(self, seconds): self.waits += 1
    worker.run_worker(db, Stop(), clock_fn=lambda:at, downstream_paper=True)
    own = DailyWork(artifact_root(db)/"dynamic-shadow")
    assert own.files.read(FILE) is None
    row = own.files.read(PARKED)
    assert row["reason"] == reason and row["source_sha"] == SHA
    assert row["candidate_tree_sha"] == TREE and row["source_freshness_renewed"] is False
    assert not own.files.path("CURRENT.json").exists()
    assert not own.files.path("status.json").exists()


def test_durable_admission_fences_restart_and_clock_regression(tmp_path):
    daily = DailyWork(tmp_path/"shadow")
    assert daily.admit(FIRST) == "2026-12-23"
    assert daily.admit(FIRST) == "2026-12-23" # same logical owner's chunk
    other = DailyWork(daily.files.root)
    assert other.admit(FIRST) is None # ambiguous previous ACTIVE cannot restart
    assert daily.admit(SATURDAY) is None
    assert daily.admit(FIRST) is None # clock rollback cannot revive old attempt
    assert daily.admit(NEXT) == "2026-12-28"
    progress={"state":"DRAINED","cursor_progress_sha256":"c"*64}
    with daily.files as files:
        pointer={"generation_id":"d"*64,"manifest_sha256":"e"*64,"sequence":1}
        files.write("CURRENT.json", pointer)
        files.write("publication.json",{"schema":"rc6.publication-cost.v1",**pointer,"source_as_of":NEXT})
        files.write("status.json", {"as_of":NEXT, "closed_learning_progress":progress,
                    "real_orders_sent":0,"provider_requests":0,"real_routes":"NOT_CALLED"})
    daily.complete("2026-12-28", NEXT, progress,
                   {"source_as_of":NEXT,"snapshot_id":"snapshot","manifest_sha256":"d"*64})
    assert daily.files.read(FILE)["state"] == "COMPLETE"
    assert DailyWork(daily.files.root).admit(NEXT) is None
    assert DailyWork(daily.files.root).admit(FIRST) is None


def test_restart_pending_only_with_exact_cursor(tmp_path):
    daily = DailyWork(tmp_path/"shadow")
    session = daily.admit(FIRST)
    progress = {"state":"BACKLOG", "cursor_progress_sha256":"c"*64}
    status = {"as_of":FIRST,"closed_learning_progress":progress,
              "provider_requests":0,"real_orders_sent":0,"real_routes":"NOT_CALLED"}
    with daily.files as files:
        pointer={"generation_id":"d"*64,"manifest_sha256":"e"*64,"sequence":1}
        files.write("CURRENT.json",pointer)
        files.write("publication.json",{"schema":"rc6.publication-cost.v1",**pointer,"source_as_of":FIRST})
        files.write("status.json",status)
    assert daily.pending(session,FIRST,progress,{"source_as_of":FIRST})
    other = DailyWork(daily.files.root)
    assert other.admit(SATURDAY) is None
    assert other.admit(FIRST) == session
    assert DailyWork(daily.files.root).admit(FIRST) is None
    assert other.pending(session,FIRST,progress,{"source_as_of":FIRST})
    with daily.files as files:
        files.write("CURRENT.json",{"generation_id":"e"*64})
    assert DailyWork(daily.files.root).admit(FIRST) is None


def test_postflight_parked_is_readonly_not_learning_freshness(tmp_path, monkeypatch):
    daily = DailyWork(tmp_path/"shadow")
    monkeypatch.setenv("POROTA_BUILD_SHA",SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA",TREE)
    health = {"source_sha":SHA,"candidate_tree_sha":TREE}
    (tmp_path/"runtime-health.json").write_text(json.dumps(health))
    start = datetime.fromisoformat(SATURDAY)
    elapsed = [0]
    def now(): return start + timedelta(seconds=elapsed[0])
    daily.park(now())
    def wait(seconds):
        elapsed[0]+=seconds
        if elapsed[0]==60:
            daily.park(now())
    result = collect(daily.files.root,SHA,TREE,allow_closed_idle=True,
                     clock=lambda:elapsed[0], wait=wait, now=now, timeout=100,
                     reader=lambda *a,**k:pytest.fail("no historical cut should be read"))
    assert result["status"]=="GREEN" and result["acceptance_mode"]=="PARKED_NOT_DUE"
    assert result["generations"]==[] and result["learning_validated"] is False
    assert result["parked_heartbeat_count"]==2 and result["source_freshness_renewed"] is False
    with pytest.raises(ValueError,match="GENERATION_PARKED_SESSION_UNVERIFIED"):
        parked_receipt(daily.files.root,health,SHA,TREE,datetime.fromisoformat(NEXT))
    with daily.files as files:
        row = files.read(PARKED)
        files.write(PARKED,{**row,"real_orders_sent":1})
    with pytest.raises(ValueError,match="GENERATION_PARKED_RECEIPT_UNVERIFIED"):
        parked_receipt(daily.files.root,health,SHA,TREE,now())


def test_late_start_cannot_make_a_missed_batch_due(tmp_path):
    late = "2026-12-23T18:31:00-03:00"
    daily = DailyWork(tmp_path/"shadow")
    assert workload_reason(late)=="POSTCLOSE_WINDOW_MISSED"
    assert postclose_session(late)=="2026-12-23" # active continuation only
    assert daily.admit(late) is None
    assert daily.files.read(FILE) is None
    assert daily.admit(FIRST) == "2026-12-23"
    assert daily.admit(late) == "2026-12-23"
    assert DailyWork(daily.files.root).admit(late) is None


def test_historical_source_window_conflict_never_relaxes_a3():
    from scripts.rc6_source_cycle_dispatch import postclose_window
    from datetime import date
    start, end = postclose_window(date(2026,10,5))
    assert postclose_session(start) is None
    assert postclose_session(end-timedelta(seconds=1)) is None
    assert workload_reason(end+timedelta(hours=1)) == "POSTCLOSE_WINDOW_MISSED"

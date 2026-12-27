"""Isolated CLOSED learning does not manufacture new cuts for restart proof."""
from datetime import datetime, date, timedelta
from types import SimpleNamespace
import sqlite3

import pytest

from cg_paper_workspace import artifact_root
from rc6_shadow_runtime import worker as runtime
from rc6_shadow_runtime.daily_work import FILE as DAILY, PARKED
from rc6_shadow_runtime.learning_clock import postclose_admission_session
from scripts.rc6_source_cycle_dispatch import postclose_window
from rc6_shadow_runtime.persistence import EvidenceFiles, read_committed_generation
from tests.test_rc6_679_closed_idle import CLOSED, NEXT_PREOPEN
from tests.test_rc6_shadow_runtime_wiring import OPEN, make_store

ADMITTED = postclose_window(date(2026,12,22))[0]
FOLLOWING_PREOPEN = ADMITTED + timedelta(hours=15,minutes=57)


@pytest.mark.parametrize("scenario,expected_ticks", [
    ("stable", 1), ("unavailable", 1), ("proof_recovers", 1),
    ("known_backlog", 3), ("incomplete_cold", 1),
    ("after_proof_lost", 1), ("unsettled", 0), ("phase_boundary", 1),
    ("missed_window", 0), ("weekend", 0), ("holiday", 0),
    ("missing_freeze", 1), ("missing_current", 1), ("unsafe_status", 1),
    ("unsafe_provider", 1), ("unsafe_routes", 1), ("invalid_safety", 1),
    ("missing_safety", 1), ("missing_status", 1), ("nonfinite_safety", 1),
    ("corrupt_status", 1), ("nonenum_route", 1),
    ("stagnant_backlog", 3), ("advancing_backlog", 8), ("active_clock_backlog", 8),
    ("stagnant_source_changes", 4),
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
            self.last_closed_learning_progress = None

        def tick(self, at):
            self.ticks += 1
            progress = "BACKLOG" if scenario == "known_backlog" and self.ticks < 3 else "DRAINED"
            self.last_closed_learning_progress = {"state": progress, "cursor_progress_sha256": "a"*64}
            if scenario in ("stagnant_backlog", "advancing_backlog", "active_clock_backlog", "stagnant_source_changes"):
                self.last_closed_learning_progress = {"state": "BACKLOG",
                    "cursor_progress_sha256": f"{self.ticks if scenario == 'advancing_backlog' else 1:064x}",
                    "no_active_clock_work": scenario != "active_clock_backlog"}
            self.last_closed_audit_reference = {"state": "PENDING", "snapshot_id": str(self.ticks),
                "manifest_sha256": "a"*64, "source_as_of": at,
                "configuration_fingerprint": "b"*64, "epoch": "test"}
            with self.files as files:
                status = {"phase": "CLOSED", "mode": "SHADOW",
                    "provider_requests": 1 if scenario=="unsafe_provider" else 0,
                    "status": "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION" if scenario=="missing_freeze" else "SHADOW_OBSERVING",
                    "as_of": at, "real_orders_sent": 1 if scenario=="unsafe_status" else 0,
                    "real_routes": "CALLED" if scenario=="unsafe_routes" else "NOT_CALLED",
                    "closed_learning_progress": self.last_closed_learning_progress if scenario != "missing_freeze" else None}
                if scenario=="invalid_safety":
                    status.update(real_orders_sent=True, provider_requests=0.0)
                if scenario=="nonfinite_safety":
                    status["provider_requests"] = float("nan")
                if scenario=="nonenum_route":
                    status["real_routes"] = "PRIVATE_UNRECOGNIZED_VALUE"
                if scenario=="missing_safety":
                    status.pop("real_orders_sent")
                if scenario=="corrupt_status":
                    files.path("status.json").write_text("{PRIVATE_CORRUPT")
                elif scenario!="missing_status":
                    files.write("status.json", status)
                if scenario!="missing_current":
                    pointer={"generation_id": f"{self.ticks:064x}", "manifest_sha256": "f"*64, "sequence": self.ticks}
                    files.write("CURRENT.json", pointer)
                    files.write("publication.json", {"schema":"rc6.publication-cost.v1", **pointer, "source_as_of":at})
                files.write("checkpoint.json.gz", {"n": self.ticks})
            return {"status": "SHADOW_OBSERVING", "phase": "CLOSED"}

    instance = FakeWorker()

    def signature(worker, at, *, deep_catalog=False):
        if scenario in ("unavailable", "unsettled") or (scenario == "proof_recovers" and stop.waits == 0):
            return None
        if scenario == "after_proof_lost" and stop.waits in (0, 4) and instance.ticks > stop.waits//4:
            return None
        if scenario == "stagnant_source_changes" and stop.waits >= 3:
            return "deep-changed" if deep_catalog else "shallow-changed"
        return "deep" if deep_catalog else "shallow"

    def drain(*args):
        reference = getattr(instance, "last_closed_audit_reference", None)
        if reference is not None:
            return {**reference, "state": "PENDING" if scenario=="incomplete_cold" else "COMPLETE"}

    def clock():
        if scenario=="phase_boundary" and stop.waits:
            return FOLLOWING_PREOPEN.isoformat()
        if scenario=="unsettled":
            return (ADMITTED-timedelta(minutes=73)).isoformat()  # 17:10 ART
        if scenario=="missed_window":
            return (ADMITTED+timedelta(minutes=8)).isoformat()
        if scenario in ("weekend", "holiday"):
            return (ADMITTED+timedelta(days=4 if scenario=="weekend" else 3)).isoformat()
        return (ADMITTED+timedelta(seconds=stop.elapsed)).isoformat()

    from rc6_shadow_runtime import spot_exit_replay, live_learning
    monkeypatch.setattr(spot_exit_replay, "run_closed", lambda *a, **kw:{
        "state":"DRAINED","cursor":1,"highest":1,"debt_capacity":{"state":"DRAINED","cursor":1}})
    monkeypatch.setattr(live_learning, "_deferred_root_exists", lambda *_:False)
    monkeypatch.setattr(runtime, "_closed_batch_frontier",
        lambda *_: "changed" if scenario=="stagnant_source_changes" and stop.waits>=3 else "same")
    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: instance)
    monkeypatch.setattr(runtime, "closed_input_signature", signature)
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: stop.elapsed))
    monkeypatch.setattr(runtime.cold_audit, "drain", drain)
    monkeypatch.setattr(runtime.cold_audit, "park_expired", lambda *a: None)
    monkeypatch.setattr(runtime.cold_audit, "prune_completed", lambda *a: None)
    monkeypatch.setattr(runtime, "release_idle_heap", lambda: {})
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)

    runtime.run_worker(database, stop, clock_fn=clock, downstream_paper=True)
    assert instance.ticks == expected_ticks
    with instance.files as files:
        daily = files.read(DAILY)
        parked = files.read(PARKED)
        status, idle = files.read("status.json"), files.read("idle.json")
        pointer = files.read("CURRENT.json")
        assert idle is None  # no fabricated daily freshness
        if scenario in ("unsettled", "missed_window", "weekend", "holiday"):
            assert pointer is None and status is None and daily is None
            assert files.read("checkpoint.json.gz") is None
            assert parked["reason"] == {
                "unsettled": "POSTCLOSE_NOT_DUE", "missed_window": "POSTCLOSE_WINDOW_MISSED",
                "weekend": "NO_TRADING_SESSION", "holiday": "NO_TRADING_SESSION",
            }[scenario]
            assert parked["source_freshness_renewed"] is False
            return
        if scenario in ("missing_current", "nonfinite_safety"):
            assert pointer is None
        else:
            assert pointer["generation_id"] == f"{expected_ticks:064x}"
        assert files.read("checkpoint.json.gz") == (None if scenario=="nonfinite_safety" else {"n": expected_ticks})
    if scenario in ("stable", "unavailable", "proof_recovers", "known_backlog", "after_proof_lost", "phase_boundary"):
        assert daily["state"] == "COMPLETE"
        assert daily["completion_proof"]["generation_id"] == pointer["generation_id"]
        assert daily["source_freshness_renewed"] is False
        assert parked["source_freshness_renewed"] is False
        assert parked["reason"] == ("POSTCLOSE_NOT_DUE" if scenario=="phase_boundary" else "DAILY_BATCH_COMPLETE")
    elif scenario=="incomplete_cold":
        assert daily["state"] == "ACTIVE"
        assert "completion_proof" not in daily
        assert parked["reason"] == "DAILY_BATCH_DEFERRED"
        assert status["status"] == "SHADOW_OBSERVING"  # historical committed HOT only
    elif scenario in ("missing_freeze", "missing_current", "unsafe_status", "unsafe_provider", "unsafe_routes",
                       "invalid_safety", "missing_safety", "missing_status", "nonfinite_safety", "corrupt_status", "nonenum_route"):
        assert daily["state"] == "ACTIVE" and "completion_proof" not in daily
        assert parked["reason"] == "DAILY_BATCH_DEFERRED"
        assert status["status"] == "FAIL_CLOSED"
        assert status["source_state"] == "NO_VERIFICADO"
        assert status["source_freshness_renewed"] is False
        expected = {
            "unsafe_status": (1, 0, "NOT_CALLED", "PRIOR_STATUS"),
            "unsafe_provider": (0, 1, "NOT_CALLED", "PRIOR_STATUS"),
            "unsafe_routes": (0, 0, "CALLED", "PRIOR_STATUS"),
            "invalid_safety": (None, None, "NOT_CALLED", "NO_VERIFICADO"),
            "missing_safety": (None, 0, "NOT_CALLED", "NO_VERIFICADO"),
            "missing_status": (None, None, None, "NO_VERIFICADO"),
            "nonfinite_safety": (None, None, None, "NO_VERIFICADO"),
            "corrupt_status": (None, None, None, "NO_VERIFICADO"),
            "nonenum_route": (0, 0, None, "NO_VERIFICADO"),
        }.get(scenario, (0, 0, "NOT_CALLED", "PRIOR_STATUS"))
        assert (status["real_orders_sent"], status["provider_requests"], status["real_routes"],
                status["safety_observation"]) == expected
        assert "PRIVATE_" not in str(status)
    elif scenario in ("stagnant_backlog", "stagnant_source_changes"):
        assert daily["state"] == "ACTIVE" and "completion_proof" not in daily
        assert status["status"] == "FAIL_CLOSED"
        assert status["reason"] == "SHADOW_CLOSED_BACKLOG_STALLED"
        assert status["source_freshness_renewed"] is False
    elif scenario in ("advancing_backlog", "active_clock_backlog"):
        assert daily["state"] == "PENDING"
        assert daily["pending_proof"]["generation_id"] == pointer["generation_id"]
        assert status["status"] == "SHADOW_OBSERVING"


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

@pytest.mark.parametrize("deep", [False, True])
def test_large_mutable_history_streams_all_rows_and_detects_old_edits(tmp_path, deep):
    # Reproduction of the 4097th row disabling equality permanently.
    db = tmp_path / "large.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INT)")
        c.execute("INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0)")
        c.execute("CREATE TABLE paper_positions(paper_id TEXT, status TEXT, economics TEXT)")
        c.executemany("INSERT INTO paper_positions VALUES(?, 'CLOSED', '100')",
                      ((str(i),) for i in range(4096)))
    fake = SimpleNamespace(database=db, root=tmp_path, source_inputs=[],
        capacity_controller=SimpleNamespace(protected_paths=[], environ={}))
    before = runtime.closed_input_signature(fake, CLOSED, deep_catalog=deep)
    assert before is not None
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO paper_positions VALUES('4097','CLOSED','100')")
    large = runtime.closed_input_signature(fake, CLOSED, deep_catalog=deep)
    assert large and large != before
    assert runtime.closed_input_signature(fake, CLOSED+timedelta(seconds=1), deep_catalog=deep) == large
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_positions SET economics='101' WHERE paper_id='0'")
    edited = runtime.closed_input_signature(fake, CLOSED+timedelta(seconds=2), deep_catalog=deep)
    assert edited and edited != large
    # An input which exceeds the existing row budget remains unverified.
    with sqlite3.connect(db) as c:
        c.execute("UPDATE paper_positions SET economics=? WHERE paper_id='0'", ("x"*70000,))
    assert runtime.closed_input_signature(fake, CLOSED+timedelta(seconds=3), deep_catalog=deep) is None


def test_exact_cursor_progress_witness_changes_only_for_real_tail_or_cursor(tmp_path):
    from rc6_shadow_runtime.lab import TABLES as LAB
    from rc6_shadow_runtime.funnel import TABLES as FUNNEL
    entry = ("decision_evidence_snapshots", "market_snapshots")
    roles = {"lab": ("economic_exit_lab", LAB),
             "entry_signals": ("entry_signal_lab", entry),
             "funnel": ("operational_funnel", FUNNEL)}
    db = tmp_path / "progress.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE observer_state(id INTEGER PRIMARY KEY, mode TEXT, real_orders_sent INT)")
        c.execute("INSERT INTO observer_state VALUES(1, 'PRODUCTION_PAPER', 0)")
        for table in set().union(*(tables for _, tables in roles.values())):
            c.execute(f'CREATE TABLE "{table}" (id INTEGER PRIMARY KEY)')
            c.execute(f'INSERT INTO "{table}" VALUES(1)')
    checkpoint = {role: {"cursors": {table:0 for table in tables}}
                  for role, (_,tables) in roles.items()}
    checkpoint["lab"].update(active={}, pending_positions={}, pending_evidence={})
    checkpoint["entry_signals"]["active"] = {}
    report = {key: {"source_read_truncated":False} for key,_ in roles.values()}
    fake = SimpleNamespace(database=db)
    first = runtime.closed_learning_progress(fake, checkpoint, report)
    assert first["state"] == "BACKLOG" and first["no_active_clock_work"] is True
    assert runtime.closed_learning_progress(fake, checkpoint, report) == first
    checkpoint["funnel"]["cursors"]["paper_fills"] = 1
    advanced = runtime.closed_learning_progress(fake, checkpoint, report)
    assert advanced["cursor_progress_sha256"] != first["cursor_progress_sha256"]
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO paper_fills VALUES(2)")
    new_input = runtime.closed_learning_progress(fake, checkpoint, report)
    assert new_input["cursor_progress_sha256"] != advanced["cursor_progress_sha256"]
    checkpoint["lab"]["active"]["p"] = {}
    assert runtime.closed_learning_progress(fake, checkpoint, report)["no_active_clock_work"] is False


def test_downstream_learning_closed_uses_all_native_market_clocks():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    art = ZoneInfo("America/Argentina/Buenos_Aires")
    def at(hour, minute, day=22):
        return datetime(2026, 12, day, hour, minute, tzinfo=art)
    assert not runtime.downstream_learning_closed(at(9, 29))  # no pre-wheel analytics
    assert not runtime.downstream_learning_closed(at(9, 30))  # A3 PREOPEN
    assert not runtime.downstream_learning_closed(at(17, 10))  # spot CLOSED, A3/USA OPEN
    assert not runtime.downstream_learning_closed(at(17, 59))
    assert not runtime.downstream_learning_closed(at(18, 0))  # publication cushion
    assert not runtime.downstream_learning_closed(at(18, 22))
    assert runtime.downstream_learning_closed(at(18, 23))
    assert postclose_admission_session(at(18, 23)) == "2026-12-22"
    assert postclose_admission_session(at(18, 29)) == "2026-12-22"
    assert postclose_admission_session(at(18, 30)) is None
    assert runtime.downstream_learning_closed(at(18, 30))  # only admitted batch may drain
    assert not runtime.downstream_learning_closed(at(15, 0, day=8))  # AR holiday, US OPEN
    assert not runtime.downstream_learning_closed(at(18, 23, day=25))  # holiday
    assert not runtime.downstream_learning_closed(at(18, 23, day=26))  # Saturday


def test_native_legacy_lane_calls_capture_not_model(tmp_path, monkeypatch):
    from rc6_shadow_runtime import family_execution, legacy_family, tenure
    from rc6_paper_selection_contract import ledger_source_identity
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    with files as owner:
        owner.path(family_execution.JOURNAL).touch()
        owner.path(tenure.FILE).touch()
    worker = SimpleNamespace(paper_selection_owner=False, downstream_paper=True,
        market_provider="IOL_REST", files=files, database=tmp_path/"paper.db",
        source_paths={}, _legacy_tenure_no_due=None)
    called = []
    monkeypatch.setattr("rc6_paper_selection_contract.ledger_source_identity", lambda path: "dataset")
    monkeypatch.setattr(family_execution, "continue_open_cases", lambda *a, **kw: pytest.fail("family model in OPEN"))
    monkeypatch.setattr(tenure, "advance", lambda *a, **kw: pytest.fail("tenure model in OPEN"))
    def capture(*a, **kw):
        called.append("family")
        return {"active": True, "status": "BACKLOG", "backlog": 1}
    def capture_due(*a, **kw):
        called.append("tenure")
        return {"due": 1, "status": "CAPTURED_RAW_ONLY", "captured": 1}
    monkeypatch.setattr(legacy_family, "capture", capture)
    monkeypatch.setattr(tenure, "continue_due", capture_due)
    runtime.ShadowRuntime._continue_legacy_cases(worker, OPEN)
    assert called == ["family", "tenure"]


def test_closed_legacy_replay_precedes_new_full_shadow_cut(tmp_path, monkeypatch):
    from rc6_shadow_runtime import family_execution, legacy_family, tenure, spot_exit_replay
    database = tmp_path/"paper.db"
    database.touch()
    files = EvidenceFiles(artifact_root(database)/"dynamic-shadow")
    with files as owner:
        owner.path(family_execution.JOURNAL).touch()
        owner.path(tenure.FILE).touch()
    called = []
    worker = SimpleNamespace(market_provider="IOL_REST", database=database, root=files.root, files=files, source_inputs=[], defer_audit=False,
        tick=lambda *a, **kw: pytest.fail("new model must not outrun captured inputs"))
    class Stop:
        done = False
        def is_set(self):
            return self.done
        def wait(self, sec):
            self.done = True
    monkeypatch.setattr(runtime, "ShadowRuntime", lambda *a, **kw: worker)
    monkeypatch.setattr(runtime.os, "nice", lambda _: None)
    monkeypatch.setattr(spot_exit_replay, "run_closed", lambda *a, **kw: called.append("exit"))
    monkeypatch.setattr("rc6_paper_selection_contract.ledger_source_identity", lambda path: "dataset")
    def drain(*a, **kw):
        called.append("family")
        return {"active": True, "status": "BACKLOG", "backlog": 1}
    def replay(*a, **kw):
        called.append("tenure")
        return {"pending": 0, "status": "DRAINED", "replayed": 1}
    monkeypatch.setattr(legacy_family, "drain", drain)
    monkeypatch.setattr(tenure, "replay_due", replay)
    runtime.run_worker(database, Stop(), clock_fn=lambda: ADMITTED, downstream_paper=True)
    assert called == ["exit", "family", "tenure"]

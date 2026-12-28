"""Exercise the actual IOL worker, both checkpoints and an immutable close."""
from datetime import timedelta

import pytest

from rc6_dynamic_universe.common import identity
from rc6_dynamic_universe.orchestrator import UniverseOrchestrator
import rc6_paper_preopen as preopen
import rc6_paper_preopen_reference as preopen_reference
from rc6_paper_selector_core import PaperSelectionCore
from rc6_observation_clock import session_context
from rc6_paper_selection_contract import root

def worker_root(tmp_path):
    return root(tmp_path / "paper.db")
from tests.rc6_paper_selector_fixtures import make_store, OPEN


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "a"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "b"*40)
    store, catalog = make_store(tmp_path, count=2)
    def create():
        return PaperSelectionCore(store.path, source_roots=[])
    return create, catalog


def test_close_revised_on_existing_milestones_then_stable_across_open_restart(tmp_path, monkeypatch):
    create, catalog = _setup(tmp_path, monkeypatch)
    worker = create()
    close = session_context(OPEN)["cutoff"]
    first = worker.tick(close + timedelta(seconds=8))
    assert first["preopen_quality"]["stage"] == "PROVISIONAL"
    original = worker.files.path(first["preopen_file"])
    old = original.read_bytes()
    captured = []
    read = preopen.build_preopen_inputs
    def record(*args, **kwargs):
        captured.append(kwargs["knowledge_cutoff"])
        return read(*args, **kwargs)
    monkeypatch.setattr(preopen, "build_preopen_inputs", record)
    assert worker.tick(OPEN - timedelta(minutes=46))["preopen_file"] == original.name
    for minutes in (45, 20, 10):
        at = OPEN - timedelta(minutes=minutes)
        fresh = create().tick(at)
        assert fresh["preopen_file"] == f"preopen-2026-10-05-t{minutes}.json.gz"
        assert fresh["preopen_quality"]["knowledge_cutoff"] == at.isoformat()
        assert fresh["preopen_quality"]["morning_minutes"] == minutes
        again = create().tick(at + timedelta(seconds=20))
        assert again["preopen_file"] == fresh["preopen_file"]
        assert all(p["preopen_digest"] == again["engines"][k]["preopen_digest"]
                   for k, p in fresh["engines"].items())
    after = create().tick(OPEN)
    assert after["preopen_file"] == fresh["preopen_file"]
    assert after["provider_requests"] == after["real_orders_sent"] == 0
    assert original.read_bytes() == old
    assert captured == [OPEN - timedelta(minutes=i) for i in (45, 20, 10)]


def test_no_morning_retrofit_at_open(tmp_path, monkeypatch):
    create, _ = _setup(tmp_path, monkeypatch)
    previous = create().tick(OPEN - timedelta(hours=3))
    monkeypatch.setattr(preopen, "build_preopen_inputs", lambda *a, **k: pytest.fail("late rebuild"))
    new = create().tick(OPEN)
    assert previous["preopen_file"] == new["preopen_file"]
    assert not list(worker_root(tmp_path).glob("preopen-*-t*.json.gz"))


def test_degraded_retry_preserves_better_cut_and_does_not_loop(tmp_path, monkeypatch):
    create, _ = _setup(tmp_path, monkeypatch)
    read = preopen.build_preopen_inputs
    calls = []
    def change(*a, **kw):
        reply = read(*a, **kw)
        if calls:
            reply["quality"]["unavailable_sources"].append("history:OperationalError")
        else:
            reply["quality"]["accepted_rows"]["history"] = 1
        calls.append(1)
        return reply
    monkeypatch.setattr(preopen, "build_preopen_inputs", change)
    original = create().tick(OPEN - timedelta(minutes=45))
    for delta in (20, 19):
        r = create().tick(OPEN - timedelta(minutes=delta))
        assert r["preopen_file"] == original["preopen_file"]
    assert len(calls) == 2
    assert list(worker_root(tmp_path).glob("preopen-*-t20-rejected.json"))


def test_reference_breaks_discovery_tie_only_and_keeps_missing_units(tmp_path, monkeypatch):
    create, catalog = _setup(tmp_path, monkeypatch)
    key = identity(catalog[-1])
    def hints(db, **kw):
        ref = {"entry_authority": False, "scope": "SYMBOL_ONLY", "settlement": "UNREPORTED",
               "session": kw["session"], "known_at": kw["knowledge_cutoff"].isoformat(),
               "provider_at": session_context(OPEN)["cutoff"].isoformat(), "capture_sha256": "d" * 64}
        return {key[:4]: ref}, {"symbols": 1}
    monkeypatch.setattr(preopen_reference, "read_references", hints)
    worker = create()
    r = worker.tick(OPEN - timedelta(minutes=10))
    with worker.files as files:
        frozen = files.read(r["preopen_file"], compact_preopen=True)["frozen"]["SCALPING"]
    match, = (row for row in frozen["payload"]["rows"] if "discovery_reference" in row)
    assert tuple(match["identity"]) == key and not match["tradeable"]
    assert "DEPTH_NO_VERIFICADO" in match["reason_codes"]
    cap = dict(status="PAPER_OPERATIONAL_CAPACITY", mode="PRODUCTION_PAPER", safe_limit=2,
               generated_at=OPEN.isoformat(), expires_at=(OPEN+timedelta(minutes=2)).isoformat())
    result = UniverseOrchestrator(catalog).plan(at=OPEN, session_open=OPEN, frozen=frozen,
              capacity=cap, market_provider="IOL_REST")
    assert list(map(tuple, result["selected"])) == [key]
    assert not any(row["entry_authority"] for row in result["telemetry"])

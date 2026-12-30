"""Synthetic consumer contract: no operational SHADOW fallback, exact clock/DB."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from rc6_trader_dashboard.projection import Projection
from rc6_trader_dashboard.datasets import OPERATIONAL_KINDS, selection_rows
from rc6_paper_selection_measurements import FIELDS
import rc6_paper_selection_reader as reader


NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
SHA = "a" * 40
TREE = "b" * 40


class ProjectionWithoutShadow(Projection):
    @property
    def shadow(self):
        raise AssertionError("operational reader tried SHADOW")
    @property
    def shadow_history(self):
        raise AssertionError("operational reader tried SHADOW archive")


def fake_projection(cut):
    p = ProjectionWithoutShadow.__new__(ProjectionWithoutShadow)
    p.store = SimpleNamespace(columns=lambda _: set(), path=Path("/tmp/fake-paper/observer_v17.db"))
    p.now, p.filters, p.offset = NOW, {}, 0
    p.__dict__["paper_selection"] = cut
    return p


@pytest.mark.parametrize("reason", ["PAPER_SELECTION_NOT_PUBLISHED", "PAPER_SELECTION_STALE", "PAPER_SELECTION_PHASE_NOT_OPEN", "PAPER_SELECTION_DATASET_MISMATCH"])
def test_operational_no_shadow_fallback(reason):
    p = fake_projection({"state": "NO_VERIFICADO", "reason": reason, "report": {}})
    assert p.counts()["HOT"] is None
    assert p.counts()["SIGNAL"] is None
    assert p.paper_selection_worker()["as_of"] is None
    for kind in OPERATIONAL_KINDS:
        page = selection_rows(p, kind)
        assert page.state == "NO_VERIFICADO"
        assert page.reason == reason
        assert page.total is None


def test_verified_observation_not_native_decision():
    fields = dict.fromkeys(FIELDS, 0)
    fields.update(evaluated=3, eligible=3, tradeable=2, hot=1, signal_evaluated=2, signals=1)
    cut = {"state": "PAPER_OPERATIONAL_SELECTION", "reason":"PAPER_OPERATIONAL_SELECTION_VERIFIED",
           "report": {"as_of": NOW.isoformat(), "real_orders_sent": 0,
                      "engines": {"EQUITY_SPOT":{"telemetry":[]}},
                      "selection_measurements":{"missing_plans":[], "by_currency":{"ARS":fields},
                                                  "plans":{"EQUITY_SPOT":{"evaluated":3,"retained":0, "event_examples":[]}}}}}
    p = fake_projection(cut)
    counts = p.counts()
    assert (counts["HOT"],counts["SIGNAL"],counts["SIGNAL_EVALUATED"]) == (1,1,2)
    assert "PAPER" not in counts and "RISK" not in counts
    assert p.paper_selection_worker()["detail"]["autoridad_entrada"] is False
    page = selection_rows(p, "events")
    assert page.state == "AVAILABLE" and page.total == 0
    p.filters["currency"] = "USD"
    assert p.counts()["SIGNAL"] is None


def test_paper_functional_receipt_bound_to_current_pid_clock_and_ledger(monkeypatch, tmp_path):
    from rc6_paper_selection_contract import ledger_source_identity, root
    from scripts import porota_rootless_host as host
    from tests.rc6_paper_selector_fixtures import make_store

    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    store, _ = make_store(tmp_path, count=1)
    db = Path(store.path)
    source = ledger_source_identity(db)
    selector_root = root(db)
    clock = [NOW]

    class FrozenClock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == timezone.utc
            return clock[0]

    monkeypatch.setattr(host, "datetime", FrozenClock)
    # No real /proc access: model the exact current child's command and start
    # generation; the host observer must read and independently recheck them.
    fake_proc = tmp_path / "proc"
    pid = 42
    proc = fake_proc / str(pid)
    proc.mkdir(parents=True)
    command = b"python\0/app/bv_paper_runtime.py\0--paper-operational-selector\0"
    (proc / "cmdline").write_bytes(command)

    def stat(tick):
        fields = ["0"] * 22
        fields[0], fields[19] = "S", str(tick)
        (proc / "stat").write_text("42 (paper child) " + " ".join(fields), encoding="ascii")

    stat(100)
    monkeypatch.setattr(host, "Path", lambda *parts: fake_proc if parts == ("/proc",) else Path(*parts))
    child_at = NOW - timedelta(seconds=10)
    worker = {"state": "RUNNING", "alive": True, "pid": pid, "started_at": child_at.isoformat()}
    controller = {"source_sha": SHA, "candidate_tree_sha": TREE,
                  "children": {"paper_operational_selector": worker}}
    seen = []

    def read(path, *, as_of, expected_source_identity):
        assert path == selector_root and as_of == NOW and expected_source_identity == source
        seen.append(path)
        return {"state": "PAPER_OPERATIONAL_SELECTION", "report": {"as_of": NOW.isoformat()}}

    monkeypatch.setattr(reader, "read_paper_operational_selection", read)
    def observe():
        return host.observe_paper_selector(db, controller)

    mode = lambda receipt, session: host.classify_paper_selector(
        receipt, controller=controller, session_state=session, source_sha=SHA, source_tree=TREE,
        now=clock[0], started=child_at-timedelta(seconds=1))
    result = observe()
    assert result["state"] == "PAPER_OPERATIONAL_SELECTION" and result["dataset_identity_verified"]
    assert result["after_worker_start"] and result["entry_authority"] is False
    assert result["real_orders_sent"] == 0 and result["current_worker_bound"] is True
    assert mode(result, "MARKET_OPEN")["status"] == "READY"
    with store.connect() as conn:
        conn.execute("UPDATE observer_state SET real_orders_sent=1 WHERE id=1")
    assert observe()["state"] == "NO_VERIFICADO"
    with store.connect() as conn:
        conn.execute("UPDATE observer_state SET real_orders_sent=0 WHERE id=1")
    worker["started_at"] = (NOW + timedelta(seconds=5)).isoformat()
    assert observe()["state"] == "NO_VERIFICADO"
    worker["started_at"] = child_at.isoformat()
    monkeypatch.setattr(reader, "read_paper_operational_selection", lambda *a, **k: {
        "state": "PAPER_OPERATIONAL_SELECTION", "report": {"as_of": (NOW-timedelta(seconds=11)).isoformat()}})
    assert observe()["state"] == "NO_VERIFICADO"

    def recycled(*args, **kwargs):
        stat(101)
        return {"state": "PAPER_OPERATIONAL_SELECTION", "report": {"as_of": NOW.isoformat()}}

    monkeypatch.setattr(reader, "read_paper_operational_selection", recycled)
    assert observe()["state"] == "NO_VERIFICADO"
    stat(100)
    monkeypatch.setattr(reader, "read_paper_operational_selection",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("unexpected reader call")))
    clock[0] = NOW + timedelta(hours=12)
    not_due = observe()
    assert not_due["state"] == "PAPER_SELECTION_NOT_DUE" and not_due["at"] is None and not_due["age_s"] is None
    assert not_due["source_observation_required"] is False
    assert mode(not_due, "MARKET_CLOSED")["status"] == "READY"
    worker["alive"] = False
    assert observe()["state"] == "NO_VERIFICADO"
    worker["alive"] = True
    controller["source_sha"] = "f"*40
    assert observe()["state"] == "NO_VERIFICADO"
    controller["source_sha"] = SHA
    (proc / "cmdline").write_bytes(b"python\0wrong_worker.py\0--paper-operational-selector\0")
    assert observe()["state"] == "NO_VERIFICADO"
    assert len(seen) == 1


def test_retired_selector_timing_reader_has_source_custody_not_runtime_import_or_exclusions():
    from importlib.util import find_spec

    repo = Path(__file__).resolve().parents[1]
    custody = json.loads((repo / "docs/audit/RC6_SELECTOR_TIMING_READER_RETIREMENT_SOURCE_CUSTODY_20261229.json").read_text())
    assert custody["schema"] == "RC6_SELECTOR_TIMING_READER_RETIREMENT_SOURCE_CUSTODY_V1"
    assert custody["base_source_sha"] == "403a1dda0710ef0dda09158b44a934b1e632d255"
    assert custody["base_source_tree"] == "308656493f15b0f2d25ca0771f5f534ba9bf0fc4"
    module, tests = custody["retired_module"], custody["retired_tests"]
    assert module["path"] == "rc6_paper_selector_timing.py"
    assert tests["path"] == "tests/test_rc6_paper_selector_timing.py"
    assert module["git_blob_sha1"] == "6fa4e428081434c33931219e4ceb26e5f27fcfaf"
    assert tests["git_blob_sha1"] == "60b95a5d1ffb8792fbe803d8d6bd3fe9d5922253"
    assert len(module["sha256"]) == len(tests["sha256"]) == 64
    nodes = tests["nodeids"]
    assert len(nodes) == len(set(nodes)) == tests["node_count"] == 22
    assert all(node.startswith(tests["path"]+"::") for node in nodes)
    assert not (repo / module["path"]).exists()
    assert not (repo / tests["path"]).exists()
    assert find_spec("rc6_paper_selector_timing") is None
    architecture = json.loads((repo / "ops/policy/rc6-architecture-import-debt-v1.json").read_text())
    assert module["path"] not in architecture["protected_owner_pins"]
    exclusions = json.loads((repo / "ops/policy/retired-release-tests.json").read_text())
    assert not set(nodes) & {row["nodeid"] for row in exclusions}

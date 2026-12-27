"""Synthetic consumer contract: no operational SHADOW fallback, exact clock/DB."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sqlite3
import importlib.util

import pytest
from rc6_trader_dashboard.projection import Projection
from rc6_trader_dashboard.datasets import OPERATIONAL_KINDS, selection_rows, shadow_rows
from rc6_shadow_runtime.selection_measurements import FIELDS
import rc6_paper_selection_reader as reader


NOW = datetime(2026, 12, 21, 15, tzinfo=timezone.utc)
SHA = "a" * 40
TREE = "b" * 40
SOURCE = "c" * 64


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
        for page in (selection_rows(p, kind), shadow_rows(p, kind)):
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


@pytest.fixture
def probe():
    path = Path(__file__).parents[1] / "scripts" / "rc6_installed_runtime_metrics.py"
    spec = importlib.util.spec_from_file_location("selection_metrics", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ns = {"__name__":"not_main"}
    exec(mod.CONTAINER_PROBE, ns)
    return ns


def test_paper_metrics_receipt_bound_to_pid_clock_and_db(probe, monkeypatch, tmp_path):
    monkeypatch.setenv("POROTA_BUILD_SHA", SHA)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", TREE)
    db = tmp_path / "hot.db"
    with sqlite3.connect(db) as conn:
        conn.execute("create table evidence(x)")
    monkeypatch.setattr(reader, "paper_selection_source_identity", lambda path, conn: SOURCE)
    root = tmp_path / "paper-operational-selection"
    seen = []
    def read(path, *, as_of, expected_source_identity):
        assert path == root and as_of == NOW and expected_source_identity == SOURCE
        seen.append(path)
        return {"state":"PAPER_OPERATIONAL_SELECTION", "report":{"as_of":NOW.isoformat()}}
    monkeypatch.setattr(reader, "read_paper_operational_selection", read)
    worker = {"pid_alive":True, "started_at":(NOW-timedelta(seconds=10)).isoformat()}
    f = probe["paper_selection_metrics"]
    result = f(root, worker, SHA, TREE, now=NOW, database=db)
    assert result["state"] == "PAPER_OPERATIONAL_SELECTION" and result["dataset_identity_verified"]
    assert result["after_worker_start"] and result["entry_authority"] is False
    worker["started_at"] = (NOW + timedelta(seconds=5)).isoformat()
    assert f(root, worker, SHA, TREE, now=NOW, database=db)["state"] == "NO_VERIFICADO"
    worker["started_at"] = (NOW - timedelta(seconds=10)).isoformat()
    monkeypatch.setattr(reader, "read_paper_operational_selection", lambda *a,**k: {"state":"PAPER_OPERATIONAL_SELECTION", "report":{"as_of":(NOW-timedelta(seconds=11)).isoformat()}})
    assert f(root, worker, SHA, TREE, now=NOW, database=db)["reason"] == "PAPER_SELECTION_NOT_FROM_CURRENT_WORKER"
    monkeypatch.setattr(reader, "read_paper_operational_selection", lambda *a,**k: (_ for _ in ()).throw(AssertionError("closed read")))
    closed=NOW+timedelta(hours=12)
    not_due=f(root, worker, SHA, TREE, now=closed, database=db)
    assert not_due["state"]=="PAPER_SELECTION_NOT_DUE" and not_due["at"] is None and not_due["age_s"] is None
    assert not_due["source_observation_required"] is False
    assert f(root, {}, SHA, TREE, now=closed, database=db)["state"] == "NO_VERIFICADO"
    assert f(root, worker, "f"*40, TREE, now=NOW, database=db)["state"] == "NO_VERIFICADO"
    assert len(seen)==1

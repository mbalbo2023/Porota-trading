from datetime import datetime, timedelta, timezone
from decimal import Decimal
import sqlite3

import pytest

from rc6_shadow_runtime import family_execution as execution
from rc6_shadow_runtime.persistence import EvidenceFiles

AT = datetime(2026, 12, 5, 17, tzinfo=timezone.utc)


def decision(state, **overrides):
    row = {"family": "FCI", "instrument": "IOLCAMA", "currency": "ARS",
           "reference": "test/dated-cash", "source_at": AT.isoformat(),
           "entry_at": AT.isoformat(), "entry_cash": "1000.00", "state": state,
           "basis": "SIMULATION_FIXTURE", "reason": "FCI_MODEL"}
    if state == "CLOSED":
        row.update(exit_at=(AT + timedelta(days=1)).isoformat(), exit_cash="999.93", net_pnl="-0.07")
    return dict(row, **overrides)


def test_journal_restarts_settles_once_and_keeps_original_cash(tmp_path):
    def tick(rows, at, *, dataset="same"):
        def evaluate(inputs, _at):
            seen.append(inputs["OPEN_FAMILY_CASES"])
            return rows
        with EvidenceFiles(tmp_path) as files:
            return execution.run(files, {}, at, dataset=dataset, evaluators=[(("FCI",), evaluate)])

    seen = []
    opened = decision("OPEN")
    closed = decision("CLOSED")
    later = AT + timedelta(days=1)
    assert tick([opened], AT)["rows"] == [opened]
    changed = dict(opened, stage="REDEEM_REQUESTED")
    assert tick([changed], AT)["rows"] == [changed]
    assert tick([closed], later)["rows"] == [closed]
    assert seen[-1] == [changed]
    assert tick([closed], later)["rows"] == [closed]
    assert seen[-1] == []
    assert tick([opened], later)["rows"] == [closed]
    assert tick([dict(opened, entry_at=later.isoformat(), entry_cash="1003.00")], later)["rows"] == [closed]
    disputed = dict(closed, exit_cash="999.90", net_pnl="-0.10")
    assert tick([disputed], later)["rows"][0]["reason"] == "SHADOW_SETTLEMENT_RECEIPT_CONFLICT"
    tick([], later, dataset="other")
    assert seen[-1] == []
    with sqlite3.connect(tmp_path / execution.JOURNAL) as db:
        assert db.execute("SELECT state, COUNT(*) FROM family_cases GROUP BY state").fetchall() == [
            ("CLOSED", 1), ("OPEN", 1)]


@pytest.mark.parametrize(("row", "reason"), [
    (decision("OPEN", source_at=(AT + timedelta(seconds=1)).isoformat()), "SHADOW_SOURCE_IN_FUTURE"),
    (decision("OPEN", entry_cash="NaN"), "SHADOW_NONFINITE_CASH"),
    (decision("CLOSED"), "SHADOW_SETTLEMENT_NOT_RECONCILED"),
    (decision("CLOSED", exit_at=AT.isoformat(), net_pnl="0"), "SHADOW_SETTLEMENT_NOT_RECONCILED"),
])
def test_unsupported_cash_or_time_never_books(tmp_path, row, reason):
    with EvidenceFiles(tmp_path) as files:
        report = execution.run(files, {}, AT, dataset="case", evaluators=[(("FCI",), lambda *_: [row])])
    assert report["rows"][0]["reason"] == reason
    assert report["counts"]["FCI"] == {"HOLD": 1}
    with sqlite3.connect(tmp_path / execution.JOURNAL) as db:
        assert db.execute("SELECT COUNT(*) FROM family_cases").fetchone() == (0,)


def test_forward_treasury_cash_excludes_replays_other_currencies_and_future_settlements(tmp_path):
    amounts = []
    rows = [decision("CLOSED", basis=basis, reference=ref, currency=currency)
            for ref, basis, currency in (("cash", "FORWARD_SHADOW", "ARS"),
                                         ("replay", "HISTORICAL_REPLAY", "ARS"),
                                         ("usd", "FORWARD_SHADOW", "USD"))]
    def evaluate(inputs, at):
        amounts.append(Decimal(inputs["FCI_FORWARD_REALIZED_ARS"]))
        if len(amounts) == 1:
            return [dict(row, state="OPEN") for row in rows if row["basis"] == "FORWARD_SHADOW"]
        return rows if len(amounts) == 2 else []
    with EvidenceFiles(tmp_path) as files:
        for at in (AT, AT + timedelta(days=1), AT, AT + timedelta(days=2)):
            execution.run(files, {}, at, dataset="test", evaluators=[(("FCI",), evaluate)])
    assert amounts == [0, 0, 0, Decimal("-0.07")]


def test_forward_credit_requires_a_journaled_opening(tmp_path):
    with EvidenceFiles(tmp_path) as files:
        report = execution.run(files, {}, AT + timedelta(days=1), dataset="case",
                               evaluators=[(("FCI",), lambda *_: [decision("CLOSED")])])
    assert report["rows"][0]["reason"] == "SHADOW_SETTLEMENT_WITHOUT_OPENING"


def test_regular_collector_still_reads_family_sources_with_empty_spot_universe(tmp_path, monkeypatch, capsys):
    from scripts import rc6_iol_shadow_collect as collector
    from types import SimpleNamespace

    calls = []
    gateway = SimpleNamespace(calls_total=0, calls_oauth=0, owner_status=lambda: {})
    monkeypatch.setattr(collector, "DEFAULT_ROOT", tmp_path)
    monkeypatch.setenv("POROTA_IOL_SHADOW_SCOPE", "AUDIT_ALL")
    monkeypatch.setattr(collector, "_evidence_universe_with_source", lambda: ([], "ALL_AUDITABLE_CATALOG"))
    monkeypatch.setattr(collector, "IOLGatewayReferenceClient", lambda *args, **kwargs: gateway)
    monkeypatch.setattr(collector.family_reference, "collect", lambda client, **kw: calls.append(client))
    assert collector.main(datetime(2026, 12, 9, 13, 32, tzinfo=timezone.utc)) == 0
    assert calls == [gateway]
    assert "FAMILY_REFERENCE_ONLY" in capsys.readouterr().out
    assert collector.main(AT) == 0
    assert calls == [gateway]


@pytest.mark.parametrize("live", [False, True], ids=["committed", "live_selection"])
def test_installed_worker_dispatches_each_family_without_a_broker_fill(tmp_path, monkeypatch, live):
    from rc6_shadow_runtime.persistence import read_committed_generation, read_live_selection
    from rc6_shadow_runtime.worker import ShadowRuntime
    from tests.test_rc6_shadow_runtime_wiring import make_store

    sha, tree = "a" * 40, "b" * 40
    for key, value in (("POROTA_RC6_MARKET_PROVIDER", "IOL_REST"),
                       ("POROTA_BUILD_SHA", sha), ("POROTA_CANDIDATE_TREE_SHA", tree)):
        monkeypatch.setenv(key, value)
    store, _ = make_store(tmp_path, count=0)
    root = tmp_path / "shadow"
    worker = ShadowRuntime(store.path, evidence_root=root, source_roots=[],
                           spool_audit=True, defer_audit=True)
    at = AT if not live else datetime(2026, 12, 9, 15, tzinfo=timezone.utc)
    if live:
        worker.tick(at.replace(hour=13, minute=20), live_selection=True)
    worker.tick(at, live_selection=live)
    # Read the canonical persistent cut that the operator dashboard consumes.
    cut = (read_live_selection(root, as_of=at) if live else
           read_committed_generation(root, require_current_status=False))["report"]
    result = cut["family_execution"]
    assert execution.read_cut(root, as_of=at)["report"]["family_execution"] == result
    assert result["schema"] == execution.SCHEMA
    assert (result["mode"], result["entry_authority"], result["real_routes_used"]) == ("SHADOW", False, [])
    assert (result["source_sha"], result["source_tree"]) == (sha, tree)
    assert set(result["counts"]) == set(execution.FAMILIES)
    for family in execution.FAMILIES:
        rows = [r for r in result["rows"] if r["family"] == family]
        assert rows and all(r["reason"] not in {
            "SHADOW_FAMILY_JOURNAL_UNAVAILABLE", "SHADOW_MODEL_INPUT_INVALID",
            "SHADOW_ADAPTER_RECEIPT_INVALID", "SHADOW_SETTLEMENT_NOT_RECONCILED"} for r in rows)
        settlements = [r for r in rows if r["state"] == "CLOSED"]
        if family == "LETRAS":
            # The archived source has no reconciled letter cashflows. Dispatch
            # must expose that missing input, without inventing a past fill.
            assert not settlements
            assert all(r["state"] == "HOLD" for r in rows)
            continue
        assert settlements, (family, rows)
        for r in settlements:
            assert Decimal(r["exit_cash"]) - Decimal(r["entry_cash"]) == Decimal(r["net_pnl"])
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM paper_fills").fetchone()[0] == 0
        assert db.execute("SELECT real_orders_sent FROM observer_state").fetchone()[0] == 0
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='family_cases'").fetchone()


def test_independent_cut_survives_spot_failure_and_rejects_another_release(tmp_path, monkeypatch):
    from rc6_shadow_runtime import worker as module
    from tests.test_rc6_shadow_runtime_wiring import make_store

    store, _ = make_store(tmp_path, count=0)
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "IOL_REST")
    monkeypatch.setenv("POROTA_BUILD_SHA", "d" * 40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "e" * 40)
    root = tmp_path / "shadow"
    worker = module.ShadowRuntime(store.path, evidence_root=root, source_roots=[])
    def unavailable(*args, **kwargs):
        raise ValueError("SPOT_UNAVAILABLE")
    monkeypatch.setattr(module, "read_runtime", unavailable)
    with pytest.raises(ValueError, match="SPOT_UNAVAILABLE"):
        worker.tick(AT, live_selection=True)
    cut = execution.read_cut(root, as_of=AT)
    assert cut["state"] == "FAMILY_MODEL_CUT"
    assert set(cut["report"]["family_execution"]["counts"]) == set(execution.FAMILIES)
    assert execution.read_cut(root, as_of=AT - timedelta(seconds=1))["state"] == "UNAVAILABLE"
    monkeypatch.setenv("POROTA_BUILD_SHA", "f" * 40)
    assert execution.read_cut(root, as_of=AT)["state"] == "UNAVAILABLE"

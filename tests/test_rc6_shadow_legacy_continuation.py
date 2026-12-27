"""Existing SHADOW reservations may finish, but OPEN never seeds analytics."""
from datetime import datetime, timedelta
from dataclasses import replace
import json
import sqlite3

import pytest

from rc6_dynamic_universe.common import digest
from rc6_paper_selection_contract import ledger_source_identity
from rc6_shadow_runtime import family_execution as journal, fund_execution as fund, debt_execution as debt, tenure
from rc6_shadow_runtime.persistence import EvidenceFiles
from tests.test_rc6_shadow_fund_execution import noon, native_history
from tests.test_rc6_shadow_debt_execution import AT, quote
from tests.test_rc6_shadow_runtime_wiring import make_store
from tests.test_rc6_economic_horizons_279 import KEY, READY, book


def entries(files):
    with sqlite3.connect(files.path(journal.JOURNAL)) as c:
        return {(d, f, i, u, r, s): json.loads(p)
                for d, f, i, u, r, s, p in c.execute("SELECT * FROM family_cases")}


def test_legacy_fci_release_needs_real_open_and_does_not_seed_another_case(tmp_path):
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    symbol = "PRCPPEB"
    first = native_history(symbol, "2026-12-09", [("2026-12-04", "173.709006")])
    second = native_history(symbol, "2026-12-10", [("2026-12-09", "173.70")], first)
    final = native_history(symbol, "2026-12-11", [("2026-12-10", "172.22")], second)
    def sources(history):
        return {"IOL_FAMILY_REFERENCE": {"fci_nav_histories": {symbol: history}}}
    with files:
        absent = journal.continue_open_cases(files, lambda: pytest.fail("No journal: no sources"), noon("2026-12-09"), dataset="legacy")
        assert absent["active"] == 0 and not files.path(journal.JOURNAL).exists()
        journal.run(files, sources(first), noon("2026-12-09"), dataset="legacy", evaluators=[(("FCI",), fund.evaluate)])
        before = entries(files)
        key = next(k for k,r in before.items() if r["basis"] == fund.FORWARD and k[-1] == "OPEN")
        opened = before[key]
        assert opened["instrument"] == symbol
        closed_clock = noon("2026-12-10") + timedelta(hours=7)
        journal.continue_open_cases(files, lambda: pytest.fail("Closed: no sources"), closed_clock, dataset="legacy")
        journal.continue_open_cases(files, lambda: pytest.fail("Foreign dataset: no sources"), noon("2026-12-10"), dataset="different")
        journal.continue_open_cases(files, lambda: {}, noon("2026-12-10"), dataset="legacy")
        assert entries(files) == before
        result = journal.continue_open_cases(files, lambda: sources(second), noon("2026-12-10"), dataset="legacy")
        redeemed = entries(files)
        assert result["status"] == "LEGACY_EXISTING_CASES_ONLY"
        assert redeemed.keys() == before.keys()
        stage = redeemed[key]
        assert stage["reason"] == "FCI_SHADOW_REDEMPTION_NAV_PENDING"
        assert stage["entry_at"] == opened["entry_at"] and stage["entry_cash"] == opened["entry_cash"]
        assert datetime.fromisoformat(stage["redemption_requested_at"]) == noon("2026-12-10")
        journal.continue_open_cases(files, lambda: sources(second), noon("2026-12-10"), dataset="legacy")
        assert entries(files) == redeemed
        journal.continue_open_cases(files, lambda: sources(final), noon("2026-12-11"), dataset="legacy")
        done = entries(files)
        assert done.keys() == before.keys() | {key[:-1] + ("CLOSED",)}
        assert done[key[:-1] + ("CLOSED",)]["net_pnl"] == "-8.52"
        journal.continue_open_cases(files, lambda: sources(final), noon("2026-12-11"), dataset="legacy")
        assert entries(files) == done
        assert not files.path(journal.CUT).exists()


def test_native_fci_legacy_only_does_not_create_new_eligible_symbol_or_months(tmp_path):
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    native = "BAVBALDA"
    first = native_history(native, "2026-12-05", [("2026-12-04","1.09")])
    next_history = native_history(native, "2026-12-10", [("2026-12-09","1.10")], first)
    additional = native_history("PRCPPEB", "2026-12-10", [("2026-12-09","173.70")])
    def sources(histories):
        return {"IOL_FAMILY_REFERENCE":{"fci_nav_histories":histories}}
    with files:
        journal.run(files, sources({native:first}), noon("2026-12-09"), dataset="legacy",
                    evaluators=[(("FCI",), fund.evaluate)])
        before = entries(files)
        key = next(k for k,r in before.items() if r["instrument"] == native and r["basis"] == fund.NATIVE_FORWARD)
        result = journal.continue_open_cases(files, lambda: sources({native:next_history,"PRCPPEB":additional}),
                                            noon("2026-12-10"), dataset="legacy")
        after = entries(files)
        assert result["updated"] >= 1
        assert after.keys() == before.keys()
        assert after[key]["entry_nav"] == "1.10"
        assert after[key]["entry_cash"] == before[key]["entry_cash"]
        assert not any(r["basis"] == fund.TENURE for r in after.values())


def test_debt_continuation_existing_exact_identity_only(tmp_path):
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    later = AT + timedelta(minutes=35)
    def sources(rows):
        return {"IOL_FAMILY_REFERENCE":{"fixed_income_shadow_books": {r["symbol"]: r for r in rows}}}
    first = sources([quote("AL30", AT, 89990, 90000)])
    with files:
        journal.run(files, first, AT, dataset="legacy", evaluators=[(debt.FAMILIES, debt.evaluate)])
        before = entries(files)
        key = next(k for k,r in before.items() if r["instrument"] == "AL30" and r["state"] == "OPEN")
        journal.continue_open_cases(files, lambda: sources([quote("YMCJO", later, 89990, 90000)]), later, dataset="legacy")
        no_book = entries(files)
        assert no_book.keys() == before.keys() and no_book[key]["entry_cash"] == before[key]["entry_cash"]
        journal.continue_open_cases(files, lambda: sources([quote("AL30", later, 89990, 90000), quote("YMCJO", later, 89990, 90000)]), later, dataset="legacy")
        after = entries(files)
        assert after.keys() == before.keys() | {key[:-1]+("CLOSED",)}
        assert after[key[:-1]+("CLOSED",)]["entry_at"] == before[key]["entry_at"]
        assert after[key[:-1]+("CLOSED",)]["reason"] == "FI_SHADOW_HORIZON_EXIT"
        assert not files.path(journal.CUT).exists()
        # The actual CLOSED model must not replace a settled compatibility
        # reference with its generic same-session HOLD assessment.
        at_close = AT + timedelta(hours=7)
        report = journal.publish(files, {}, at_close, "legacy", closed_observation=True)
        visible = [r for r in report["rows"] if r["reference"] == key[-2]]
        assert len(visible) == 1 and visible[0] == after[key[:-1]+("CLOSED",)]
        assert report["legacy_closed_visibility"] == {"state":"AVAILABLE","rows":1,
                                                        "scope":journal.LEGACY_CLOSE_SCOPE}
        assert journal.publish(files, {}, at_close, "legacy", closed_observation=True)["rows"] == report["rows"]


def test_tenure_due_exact_latest_quote_closes_no_other_horizons_and_never_writes_paper(tmp_path,monkeypatch):
    monkeypatch.setenv("POROTA_BUILD_SHA", "1"*40)
    monkeypatch.setenv("POROTA_CANDIDATE_TREE_SHA", "2"*40)
    store, _ = make_store(tmp_path, count=0)
    source = ledger_source_identity(store.path)
    old, at = noon("2026-11-04"), noon("2026-12-10")
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    initial = tenure.advance(None,[READY],{KEY:book(old)},old,source)
    first = digest([source,tenure.SCHEMA,KEY,1])
    # A pre-existing partial cohort is not repaired/seeded during OPEN.
    third = digest([source,tenure.SCHEMA,KEY,3])
    initial["cases"].pop(third)
    with store.connect() as c:
        c.execute("INSERT INTO financial_instrument_catalog VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (*KEY, "FIXTURE", "fixture", at.isoformat(), "test", "AVAILABLE", "READY_PAPER_SPOT", "{}"))
    q = book(at)
    proof = dict(identity=list(KEY), gateway_generation="b"*64, trade_at=q.trade_at,
                 price=str(q.last), received_at=q.trade_at, quote_received_at=q.observed_at)
    q = replace(q,iol_trade_evidence=proof)
    store.add_quote(q)
    store.add_quote(replace(q, iol_trade_evidence=None))
    with files:
        files.write(tenure.FILE, initial)
        assert tenure.continue_due(files, store.path, at, source)["updated"] == 0
        assert files.read(tenure.FILE) == initial
        store.add_quote(q)
        result = tenure.continue_due(files, store.path, at, source)
        # OPEN captures only raw exact latest input, even on the due day.
        assert result["updated"] == 0 and result["status"] == "CAPTURED_RAW_ONLY"
        assert files.read(tenure.FILE) == initial
        assert tenure.replay_due(files, at, source, clock=lambda: at)["status"] == "NOT_CLOSED"
        closed = at + timedelta(hours=10)
        result = tenure.replay_due(files, closed, source, clock=lambda: closed)
        assert result["updated"] == 1 and result["replayed"] == 2 and result["pending"] == 0
        report = files.read(tenure.FILE)
        assert report["as_of"] == tenure.stamp(at).isoformat()
        assert report["cases"].keys() == initial["cases"].keys()
        assert report["cases"][first]["state"] == "CLOSED"
        assert report["cases"][first]["entry"] == initial["cases"][first]["entry"]
        assert report["observation_scope"] == "LEGACY_DUE_CASE_DEFERRED_OPEN_REPLAY"
        assert report["prospective_intraday_replay"] == "AVAILABLE_DURABLE_OPEN_INPUT"
        assert all(report["cases"][k] == initial["cases"][k] for k in report["cases"] if k != first)
        assert tenure.replay_due(files, closed, source, clock=lambda: closed)["replayed"] == 0
        assert files.read(tenure.FILE) == report
        tenure.publish(files, [], {}, closed, source, closed_observation=True)
        assert files.read(tenure.FILE) == report
    with EvidenceFiles(tmp_path/"paper-operational-selection") as paper:
        with pytest.raises(ValueError,match="OWNER_REQUIRED"):
            tenure.continue_due(paper,store.path,at,source)
        with pytest.raises(ValueError,match="OWNER_REQUIRED"):
            journal.continue_open_cases(paper,lambda: pytest.fail("No paper mutation"),at,dataset=source)
        assert not paper.path(tenure.FILE).exists() and not paper.path(journal.JOURNAL).exists()


def test_legacy_requires_exact_stored_case_key_and_never_inserts_adapter_proposals(tmp_path,monkeypatch):
    files = EvidenceFiles(tmp_path/"dynamic-shadow")
    old={"family":"FCI","instrument":"A","currency":"ARS","reference":"existing","state":"OPEN",
         "basis":"FORWARD_SHADOW","reason":"fixture","entry_cash":"1","entry_at":AT.isoformat(),"source_at":AT.isoformat()}
    with files:
        journal.run(files,{},AT,dataset="legacy",evaluators=[(("FCI",),lambda *_:[old])])
        before = entries(files)
        malicious=[dict(old,reference="new"),dict(old,basis="different"),dict(old,entry_cash="2")]
        monkeypatch.setattr(journal,"_evaluators",lambda:[(("FCI",),lambda *a,**kw:malicious)])
        assert journal.continue_open_cases(files,lambda:{},AT,dataset="legacy")["updated"] == 0
        assert entries(files) == before
        with sqlite3.connect(files.path(journal.JOURNAL)) as c:
            c.execute("UPDATE family_cases SET payload=?",(json.dumps(dict(old,reference="forged")),))
        corrupt = entries(files)
        with pytest.raises(ValueError,match="IDENTITY_MISMATCH"):
            journal.continue_open_cases(files,lambda:pytest.fail("No source after corrupt proof"),AT,dataset="legacy")
        assert entries(files) == corrupt


def test_worker_legacy_real_open_path_independent_of_missing_selector(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from rc6_shadow_runtime import worker as runtime
    store,_=make_store(tmp_path,count=0)
    calls=[]
    ticks=[]
    fake=SimpleNamespace(market_provider="IOL_REST",_continue_legacy_cases=lambda at:calls.append(at),
                         tick=lambda *a,**kw:pytest.fail("Full OPEN tick forbidden"))
    monkeypatch.setattr(runtime,"ShadowRuntime",lambda *a,**kw:pytest.fail("analytic OPEN construction forbidden"))
    monkeypatch.setattr(runtime,"OpenCapture",lambda *a,**kw:fake)
    monkeypatch.setattr(runtime.os,"nice",lambda *_:0)
    class Stop:
        def is_set(self):return bool(ticks)
        def wait(self,n):ticks.append(n)
    runtime.run_worker(store.path,Stop(),clock_fn=lambda:AT,downstream_paper=True)
    assert calls==[AT] and ticks==[1]

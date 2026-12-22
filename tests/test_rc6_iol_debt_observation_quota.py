"""Direct SHADOW book reads are discretionary only after a real journal proof."""
from datetime import timedelta
import json
import sqlite3

import pytest

from cg_paper_workspace import artifact_root
from rc6_paper_selection_contract import ledger_source_identity
from rc6_shadow_runtime import debt_execution as debt, family_execution as journal
from rc6_shadow_runtime.persistence import EvidenceFiles
import rc6_iol_family_reference as reference
from tests.test_rc6_shadow_debt_execution import AT, quote
from tests.test_rc6_shadow_runtime_wiring import make_store
from tests.test_rc6_iol_migration_offhost import open_fixture_iol_gateway, _scheduled_reference_clients


KEY = ("AL30", "BONOS", "BYMA", "ARS", "A-24HS")
LATER = AT + timedelta(minutes=35)


def _sources(at):
    return {"IOL_FAMILY_REFERENCE": {"fixed_income_shadow_books":
            {"AL30": quote("AL30", at, 89990, 90000)}}}


def _journal(store, state):
    directory = artifact_root(store.path) / "dynamic-shadow"
    directory.mkdir(parents=True)
    files = EvidenceFiles(directory)
    path = files.path(journal.JOURNAL)
    if state == "missing":
        return path
    if state == "malformed":
        path.write_bytes(b"not-a-database")
        return path
    if state == "bad-schema":
        with sqlite3.connect(path) as con:
            con.execute("CREATE TABLE family_cases(dataset, family, state)")
        return path
    dataset = ledger_source_identity(store.path) if state != "mismatch" else "prior-dataset"
    with files:
        journal.run(files, _sources(AT), AT, dataset=dataset,
                    evaluators=[(debt.FAMILIES, debt.evaluate)])
        if state == "closed":
            result = journal.continue_open_cases(files, lambda: _sources(LATER), LATER,
                                                 dataset=dataset)
            assert result["updated"] >= 1
    return path


@pytest.mark.parametrize("state,expected", [
    ("closed", "NO_EXISTING_CASES"), ("pending", "LEGACY_CASES_EXIST"),
    ("missing", "JOURNAL_UNVERIFIED"), ("malformed", "JOURNAL_UNVERIFIED"),
    ("bad-schema", "JOURNAL_UNVERIFIED"), ("mismatch", "JOURNAL_UNVERIFIED"),
])
def test_only_bound_current_journal_proves_no_debt_cases(tmp_path, state, expected):
    store, _ = make_store(tmp_path, count=0)
    path = _journal(store, state)
    before = path.read_bytes() if path.exists() else None
    assert reference._shadow_debt_case_need(store.path, LATER) == expected
    assert (path.read_bytes() if path.exists() else None) == before
    assert reference._shadow_debt_case_need(store.path, LATER + timedelta(hours=8)) == "OUTSIDE_OPEN"


@pytest.mark.parametrize("state,extra_calls", [("closed", 0), ("pending", 1), ("mismatch", 1)])
@pytest.mark.parametrize("priority", ["ordinary", "caucion", "fci"])
def test_real_gateway_preserves_native_asset_but_omits_only_discretionary_book(
        tmp_path, tmp_path_factory, monkeypatch, state, extra_calls, priority):
    store, _ = make_store(tmp_path, count=0)
    # Force the existing sweep predicate only; actual gateway calls remain native.
    monkeypatch.setattr(reference, "_caucion_sweep_window", lambda at: priority == "caucion")
    fund = "IOLCAMA"
    if priority == "fci":
        from rc6_fund_paper_runtime import NATIVE_SCHEMA
        from rc6_paper_family_lifecycle import init_schema
        init_schema(store)
        requested = AT - timedelta(days=2)  # already completed historical session
        with store.connect() as db:
            db.execute("""INSERT INTO paper_family_lifecycle
                (lifecycle_id,family,instrument,currency,state,updated_at)
                VALUES('test-fund','FCI',?,'ARS','SUBSCRIBE_REQUESTED',?)""",
                (fund, requested.isoformat()))
            db.execute("""INSERT INTO paper_family_lifecycle_events
                (event_id,lifecycle_id,family,to_state,amount,occurred_at,detail_json)
                VALUES('test-fund-entry','test-fund','FCI','SUBSCRIBE_REQUESTED','-100',?,?)""",
                (requested.isoformat(), json.dumps({"fci_entry_v1": {"schema": NATIVE_SCHEMA,
                  "symbol": fund, "currency": "ARS", "market": "BCBA"}})))
        assert reference._fund_valuation_obligation(store.path, {}, LATER) == (fund, requested.date().isoformat())
    _journal(store, state)
    market = tmp_path / "market"
    market.mkdir()
    prior_book = _sources(AT)["IOL_FAMILY_REFERENCE"]["fixed_income_shadow_books"]
    (market / "iol_family_reference_latest.json").write_text(json.dumps({
        "source": "IOL_REST", "rotation": {"debt_book": 0}, "fixed_income_shadow_books": prior_book}))
    catalog = [dict(zip(("ticker", "instrument_type", "market", "currency", "settlement"), KEY))]
    monkeypatch.setattr(reference, "_catalog", lambda _: catalog)
    with open_fixture_iol_gateway(tmp_path, tmp_path_factory, KEY, rate=150, collector_slots=20) as (
            server, client, http, _):
        http.now, http.price = LATER, 89990
        http.responses.update(options=[], terms=[])
        if priority == "fci":
            http.responses[fund] = {"symbol": fund, "market": "BCBA", "currency": "ARS",
                                    "asset_type": "Fondo Común de Inversión", "name": "Native Fund " + fund}
            http.responses["bars"] = {"symbol": fund, "market": "BCBA", "total_bars": 0, "bars": []}
        http.overrides["depth"] = {"last_updated": None}
        server.refresh_scope({"scanner": [], "exit_reader": []}, reference_allowed=[KEY])
        collector, _ = _scheduled_reference_clients(server, client)
        result = reference.collect(collector, root=market, db_path=store.path, now=LATER)
        # Native identity remains a genuine, signed asset receipt even when
        # the optional quote/depth pair is not required.
        assert http.calls.count("AL30") == 1
        if priority == "caucion":
            assert http.calls.index("terms") < http.calls.index("AL30")
        if priority == "fci":
            assert http.calls.index(fund) < http.calls.index("AL30")
            assert result["fci_collection"]["symbol"] == fund
            assert result["fci_collection"]["required_valuation_date"] == requested.date().isoformat()
        asset = collector.catalog_asset_receipts["AL30"]
        assert asset["received_at"] == LATER.isoformat() and asset["receipt_sha256"]
        assert http.calls.count("quote") == http.calls.count("depth") == extra_calls
        assert result["real_money_authorized"] is False and result["decision_effect"] == "OBSERVE_ONLY"
        assert result["rotation"]["debt_book"] == 0
        state = result["fixed_income_shadow_book_collection"]
        assert state["direct_shadow_book_enabled"] is bool(extra_calls)
        assert state["entry_authority"] is False and state["checked_at"] == LATER.isoformat()
        if not extra_calls:
            assert state["state"] == "DEFERRED_NO_EXISTING_SHADOW_DEBT_CASES"
            assert result["fixed_income_shadow_books"] == prior_book  # no new clock or fake coverage
        else:
            assert result["fixed_income_shadow_books"]["AL30"]["captured_at"] == LATER.isoformat()

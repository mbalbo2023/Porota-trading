"""Provider-neutral venue policy and archive-only requalification boundary."""
import ast
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import rc6_a3_future_contract_policy as a3
import rc6_ppi_future_contract_policy as historical_a3
import rc6_byma_option_reference as byma
import rc6_ppi_option_contract_policy as historical_byma
import rc6_iol_catalog_review as review
from rc6_ppi_shared_feed import _sha, SharedFeedUnavailable as HistoricalUnavailable
from rc6_readonly_unix_transport import SharedFeedUnavailable
from rc6_futures_visor import CONTRACTS


def test_exact_neutral_venue_terms_keep_archived_interface_and_a3_2027_entry_guard():
    assert historical_a3.paper_session_state is a3.paper_session_state
    assert historical_a3.standard_dlr_terms is a3.standard_dlr_terms
    assert historical_byma.OPTION_DESCRIPTION is byma.OPTION_DESCRIPTION_HINT
    assert historical_byma.PPI_OPTION_UNDERLYING_SETTLEMENT == byma.BYMA_OPTION_UNDERLYING_ADMISSION_SETTLEMENT
    assert historical_byma.BYMA_OPTION_REFERENCE_LOTS == byma.BYMA_OPTION_REFERENCE_LOTS
    assert byma.BYMA_OPTION_REFERENCE_LOTS == {"ACCIONES":"100","CEDEARS":"10","BONOS":"1000"}
    assert SharedFeedUnavailable is HistoricalUnavailable
    contract=CONTRACTS['DLR/ENE27']
    ts=datetime(2027,1,4,14,tzinfo=timezone.utc)
    assert not a3.paper_session_state(ts,contract)  # Existing contractual exit observations may continue.
    assert a3.admission_error(ts,contract)=="FUTURES_CALENDAR_YEAR_UNVERIFIED"
    assert a3.exit_due(datetime(2027,1,4,18,tzinfo=timezone.utc),contract)


def test_observer_does_not_eagerly_import_retired_provider_adapters():
    import importlib.util
    path=Path(importlib.util.find_spec('bf_production_paper_observer').origin)
    tree=ast.parse(path.read_text())
    imports={node.module for node in tree.body if isinstance(node,ast.ImportFrom)}
    assert {'bd_ppi_readonly_guard','rc6_ppi_global_budget','rc6_ppi_scanner_provenance'}.isdisjoint(imports)


def test_archived_review_receipt_does_not_authorize_active_scope(monkeypatch,tmp_path):
    key=('NEWFI','BONOS','BYMA','USD_MEP','A-24HS')
    now=datetime(2026,12,24,14,tzinfo=timezone.utc)
    receipt={'provider':'IOL_REST','consumer':'collector','method':'get_asset_info','arguments':{'symbol':key[0],'market':'BCBA'},
          'session_generation':'1'*64,'received_at':now.isoformat(),'payload':{'symbol':key[0],'market':'BCBA','currency':'USD',
          'type':key[1],'term':'T1','units_per_lot':100}}
    receipt['receipt_sha256']=_sha(receipt)
    monkeypatch.setattr(review,'_load',lambda root:{'|'.join(key):{'reason':'RECHECK_NATIVE_BOOK','receipt':receipt}})
    assert not hasattr(review, '_project')  # historical evaluator is test-fixture-only
    assert review.reviewed_candidates(None,SimpleNamespace(path=str(tmp_path/'paper.db')),now,key)=={}
    def missing(*args,**kwargs):
        raise review.Hold('IOL_INDEPENDENT_NOMINAL_ECONOMICS_UNVERIFIED')
    monkeypatch.setattr(review,'_native_debt_project',missing)
    with pytest.raises(review.Hold,match='IOL_INDEPENDENT_NOMINAL_ECONOMICS_UNVERIFIED'):
        review._current_projection(None,key,receipt,now,tmp_path,{},store=SimpleNamespace(path='fake'))


def test_debt_review_queue_does_not_consume_equity_discovery_slots():
    import sqlite3
    with sqlite3.connect(":memory:") as db:
        db.execute("""CREATE TABLE financial_instrument_catalog
            (ticker TEXT, instrument_type TEXT, market TEXT, currency TEXT, settlement TEXT,
             status TEXT, capability TEXT, settlement_source TEXT)""")
        rows = [("FIXEQ", "ACCIONES", "BYMA", "USD_MEP", "A-24HS", "STALE", "NEEDS_NOMINAL_UNITS", "REQUEST_CANDIDATE"),
                ("FIXCED", "CEDEARS", "BYMA", "USD_MEP", "A-24HS", "STALE", "NEEDS_NOMINAL_UNITS", "REQUEST_CANDIDATE"),
                ("FIXDEBT", "BONOS", "BYMA", "USD_MEP", "A-24HS", "STALE", "NEEDS_NOMINAL_UNITS", "REQUEST_CANDIDATE")]
        db.executemany("INSERT INTO financial_instrument_catalog VALUES (?,?,?,?,?,?,?,?)", rows)
        assert review._excluded(db) == {"FIXDEBT|BONOS|BYMA|USD_MEP|A-24HS": ("STALE", "NEEDS_NOMINAL_UNITS")}


def test_catalog_review_preserves_public_dashboard_exports():
    import rc6_iol_reference_inventory as inventory
    assert review.family_catalog_assessments is inventory.family_catalog_assessments
    assert review.IOL_CATALOG_UNAMBIGUOUS == inventory.IOL_CATALOG_UNAMBIGUOUS

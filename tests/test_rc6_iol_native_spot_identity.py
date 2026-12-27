"""Native IOL identity must not depend on an archived provider catalog row."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import sqlite3
from types import SimpleNamespace

import pytest

import bu_instrument_catalog as catalog
from iol_rest_readonly_rc6 import IOLRestError
from rc6_iol_catalog_receipt import reject
from rc6_iol_market_data import IOLMarketReader
from rc6_iol_reference_inventory import NATIVE_SPOT_SOURCE, publish, _bucket
from rc6_ppi_shared_feed import _sha

AT = datetime(2026, 11, 24, 14, 30, tzinfo=timezone.utc)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    monkeypatch.setenv('POROTA_IOL_OBSERVATION_ROOT', str(tmp_path))
    path = tmp_path / 'paper.db'
    def connect():
        db = sqlite3.connect(path)
        db.row_factory = sqlite3.Row
        return db
    store = SimpleNamespace(path=str(path), connect=connect)
    catalog.init_schema(store)
    with connect() as db:
        db.executescript("""CREATE TABLE candidate_universe(
          ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, settlement TEXT NOT NULL,
          market TEXT NOT NULL, can_simulate INTEGER NOT NULL, status TEXT NOT NULL,
          detail TEXT NOT NULL, last_checked_at TEXT NOT NULL,
          PRIMARY KEY(ticker,instrument_type,market));
        CREATE TABLE iol_catalog_receipts(
          ticker TEXT NOT NULL, instrument_type TEXT NOT NULL, market TEXT NOT NULL,
          currency TEXT NOT NULL, settlement TEXT NOT NULL, asset_received_at TEXT NOT NULL,
          settlement_received_at TEXT NOT NULL, asset_sha256 TEXT NOT NULL, settlement_sha256 TEXT NOT NULL,
          rejected_at TEXT,
          PRIMARY KEY(ticker,instrument_type,market,currency,settlement)) WITHOUT ROWID;""")
    return store


def _seed(store, key, at=AT):
    row = catalog.normalize_complementary_record({
        'ticker': key[0], 'instrument_type': key[1], 'market': key[2],
        'currency': key[3], 'settlement': key[4], 'source': 'IOL_COMPLEMENTARY',
        'observed_at': (at - timedelta(days=1)).isoformat(),
    }, at.isoformat(), 'IOL_ONLY_HINT')
    with store.connect() as db:
        catalog.persist(db, row)
        catalog.sync_candidate_universe(db, at.isoformat())
    return row


def _asset(key, **overrides):
    return {'symbol': key[0], 'market': 'BCBA', 'currency': key[3],
            'type': key[1], 'term': 'T1', 'units_per_lot': 1, **overrides}


def _receipt(root, key, **overrides):
    # Test-only native reference RPC receipt; no network or provider SDK.
    # Product publish and read recheck the complete digest, args and clock.
    receipt = {'provider': 'IOL_REST', 'consumer': 'collector', 'method': 'get_asset_info',
               'arguments': {'symbol': key[0], 'market': 'BCBA'}, 'session_generation': '1' * 64,
               'received_at': AT.isoformat(), 'payload': _asset(key, **overrides)}
    receipt['receipt_sha256'] = _sha(receipt)
    publish(SimpleNamespace(catalog_asset_receipts={key[0]: receipt}), root)


def _scan(store, key, now=AT):
    return catalog.iol_spot_catalog(store, now=now, identity=key, include_contracts=True)


@pytest.mark.parametrize('family', ['ACCIONES', 'CEDEARS', 'ETFS'])
def test_exact_native_one_unit_reference_seeds_candidate_without_legacy_lineage(runtime, tmp_path, family):
    key = ('IOLX', family, 'BYMA', 'ARS', 'A-24HS')
    original = _seed(runtime, key)
    assert key not in _scan(runtime, key)  # source label is not identity evidence
    _receipt(tmp_path, key)
    record = _scan(runtime, key)[key]
    assert record['raw'] == original['raw']
    assert key in catalog.iol_spot_catalog(runtime, now=AT, scanner_plan=True, include_contracts=True)
    terms = catalog.quote_terms(record, now=AT, iol_live_settlement=True)
    assert not terms['opening_block_reason']
    assert terms['contract'].key == key and terms['contract'].cash_multiplier == Decimal(1)
    assert terms['contract'].metadata_source == NATIVE_SPOT_SOURCE
    assert catalog.quote_terms(record, now=AT)['opening_block_reason']
    with runtime.connect() as db:
        rows = db.execute('SELECT settlement_source,metadata_json FROM financial_instrument_catalog').fetchall()
        assert len(rows) == 1 and rows[0][0] == 'IOL_COMPLEMENTARY'
        assert json.loads(rows[0][1]) == original['raw']
        assert db.execute('SELECT can_simulate FROM candidate_identity_v2').fetchone()[0] == 0


@pytest.mark.parametrize('case', ['lot', 'term', 'family', 'market', 'currency', 'tamper', 'newer_rejection', 'future', 'stale', 'manual_hold', 'ambiguous'])
def test_bad_native_witness_or_ledger_never_enters_scanner(runtime, tmp_path, case):
    key = ('IOLX', 'ACCIONES', 'BYMA', 'ARS', 'A-24HS')
    kwargs = {'lot': {'units_per_lot': 10}, 'term': {'term': 'T0'}, 'family': {'type': 'CEDEARS'},
              'market': {'market': 'NASDAQ'}, 'currency': {'currency': 'USD'}}.get(case, {})
    _seed(runtime, key)
    _receipt(tmp_path, key, **kwargs)
    cutoff = AT
    if case == 'tamper':
        path = _bucket(tmp_path, key[0]); body = json.loads(path.read_text())
        body['receipts'][key[0]]['payload']['units_per_lot'] = 20
        path.write_text(json.dumps(body))
    elif case == 'future':
        cutoff = AT - timedelta(seconds=1)
    elif case == 'stale':
        cutoff = AT + timedelta(days=15)
    elif case == 'newer_rejection':
        with runtime.connect() as db:
            reject(db, key, AT)
    elif case == 'manual_hold':
        with runtime.connect() as db:
            db.execute("UPDATE candidate_identity_v2 SET detail='MANUAL_HOLD'")
    elif case == 'ambiguous':
        _seed(runtime, (key[0], key[1], key[2], 'USD', key[4]))
    assert key not in _scan(runtime, key, cutoff)


def test_live_native_unit_recheck_cannot_reuse_prior_reference(runtime, tmp_path):
    key = ('IOLX', 'ACCIONES', 'BYMA', 'ARS', 'A-24HS')
    _seed(runtime, key)
    _receipt(tmp_path, key)
    terms = catalog.quote_terms(_scan(runtime, key)[key], now=AT, iol_live_settlement=True)
    def capture(endpoint, identity):
        assert endpoint == 'asset' and identity == key  # no quote/depth on contradiction
        return _asset(key, units_per_lot=10), AT
    reader = IOLMarketReader(None, capture=capture, clock=lambda: AT)
    with pytest.raises(IOLRestError, match='IOL_NATIVE_SPOT_IDENTITY_OR_UNIT_UNVERIFIED'):
        reader.observe(key, contract=terms['contract'])


def test_bulk_witness_cache_is_compact_and_rechecks_changed_bucket_and_ledger(runtime, tmp_path, monkeypatch):
    import rc6_iol_reference_inventory as inventory
    key = ('IOLX', 'ACCIONES', 'BYMA', 'ARS', 'A-24HS')
    _seed(runtime, key)
    _receipt(tmp_path, key)
    calls = []
    load = inventory._load
    monkeypatch.setattr(inventory, '_load', lambda path: (calls.append(path), load(path))[1])
    scan = lambda: catalog.iol_spot_catalog(runtime, now=AT, scanner_plan=True, include_contracts=True)
    assert key in scan() and len(calls) == 1
    compact = scan()[key]
    assert len(calls) == 1 and 'iol_native_spot_receipt' not in compact
    # Compact planning cache is not a contract receipt for execution.
    assert catalog.quote_terms(compact, now=AT, iol_live_settlement=True)['opening_block_reason']
    assert key in catalog.iol_spot_catalog(runtime, now=AT, eod_keys_only=True, include_contracts=True)
    assert len(calls) == 1
    path = _bucket(tmp_path, key[0]); body = json.loads(path.read_text())
    body['receipts'][key[0]]['payload']['units_per_lot'] = 10  # invalid digest
    path.write_text(json.dumps(body))
    assert key not in scan() and len(calls) == 2
    path.unlink()
    _receipt(tmp_path, key)
    assert key in scan()
    with runtime.connect() as db:
        reject(db, key, AT)
    assert key not in scan()


def test_archived_hint_uses_verified_native_contract_without_relabeling(runtime, tmp_path):
    key = ('IOLX', 'ACCIONES', 'BYMA', 'ARS', 'A-24HS')
    raw = {'ticker': key[0], 'type': key[1], 'market': key[2], 'currency': key[3], 'settlement': key[4]}
    historical = catalog.normalize_record(raw, key[4], (AT - timedelta(days=1)).isoformat(), 'ARCHIVE')
    with runtime.connect() as db:
        catalog.persist(db, historical)
        catalog.sync_candidate_universe(db, AT.isoformat())
    _receipt(tmp_path, key)
    observed = _scan(runtime, key)[key]
    terms = catalog.quote_terms(observed, now=AT, iol_live_settlement=True)
    assert terms['contract'].metadata_source == NATIVE_SPOT_SOURCE
    assert not terms['opening_block_reason'] and observed['raw'] == historical['raw']
    assert observed['settlement_source'] == 'PPI_FIELD'

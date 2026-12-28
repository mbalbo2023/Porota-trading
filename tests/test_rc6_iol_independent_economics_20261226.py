"""Independent native economics, no provider SDK or online credentials."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import pytest
import bu_instrument_catalog as catalog
import rc6_iol_catalog_review as review
import rc6_fixed_income_iol_evidence as fi
from rc6_fixed_income_sale_authority import sale_release_anchor
from rc6_ppi_shared_feed import _sha
from bs_instrument_contracts import InstrumentContract
import cp_contract_evidence_v2_hf6 as v2
from rc6_paper_admission_gate import _iol_option_official_contract_reason, _OPTION_OFFICIAL_SERIES_HOLD

AT = datetime(2026,12,15,14,30,tzinfo=timezone.utc)
FI = ('NEWFI','BONOS','BYMA','ARS','A-24HS')
OPT = ('NEWOPT','OPCIONES','BYMA','ARS','INMEDIATA')
PARENT = ('NEWPARENT','ACCIONES','BYMA','ARS','INMEDIATA')

@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path/'paper.db'
    def connect():
        db=sqlite3.connect(path); db.row_factory=sqlite3.Row; return db
    store=SimpleNamespace(path=str(path),connect=connect)
    monkeypatch.setenv('POROTA_IOL_OBSERVATION_ROOT',str(tmp_path))
    catalog.init_schema(store)
    with connect() as db:
        db.executescript("""CREATE TABLE candidate_universe(ticker TEXT, instrument_type TEXT, settlement TEXT,
           market TEXT, can_simulate INTEGER, status TEXT, detail TEXT, last_checked_at TEXT,
           PRIMARY KEY(ticker,instrument_type,market));
        CREATE TABLE iol_catalog_receipts(ticker TEXT, instrument_type TEXT, market TEXT,
           currency TEXT, settlement TEXT, asset_received_at TEXT,settlement_received_at TEXT,
           asset_sha256 TEXT,settlement_sha256 TEXT,rejected_at TEXT,
           PRIMARY KEY(ticker,instrument_type,market,currency,settlement));""")
    v2.init_schema(store)
    return store


def _seed(store,key):
    row=catalog.normalize_complementary_record({'ticker':key[0],'instrument_type':key[1],'market':key[2],
           'currency':key[3],'settlement':key[4],'source':'IOL_COMPLEMENTARY','observed_at':(AT-timedelta(days=1)).isoformat()},
           AT.isoformat(),'IOL_ONLY_HINT')
    with store.connect() as db:
        catalog.persist(db,row); catalog.sync_candidate_universe(db,AT.isoformat())
    return row


def _receipt(key,basis=100):
    receipt={'provider':'IOL_REST','consumer':'collector','method':'get_asset_info','arguments':{'symbol':key[0],'market':'BCBA'},
          'session_generation':'1'*64,'received_at':AT.isoformat(),'payload':{'symbol':key[0],'market':'BCBA','currency':key[3],
          'type':key[1],'term':'T1','units_per_lot':basis}}
    receipt['receipt_sha256']=_sha(receipt)
    return receipt


def _policy(tmp_path,monkeypatch,key=FI,basis=100):
    """A local fixture exercising the exact release/hash-bound policy reader."""
    root=tmp_path/'economics'; root.mkdir()
    monkeypatch.setenv('POROTA_FI_EVIDENCE_DIRECTORY',str(root)); monkeypatch.setenv('POROTA_BUILD_SHA','a'*40)
    monkeypatch.setenv('POROTA_CANDIDATE_TREE_SHA','b'*40)
    def write(name,raw):
        digest=hashlib.sha256(raw).hexdigest(); (root/name.format(digest)).write_bytes(raw); return digest
    window={'known_at':(AT-timedelta(days=1)).isoformat(),'valid_until':(AT+timedelta(days=1)).isoformat()}
    provider=write('iol-source-{}.bin',b'offhost test native exact nominal document')
    terms={**window,'schema':fi.ECONOMICS_SCHEMA,'identity':list(key),'provider':'IOL_REST','price_basis':'CONTRACT_QUOTE_PRICE',
           'depth_size_unit':'VN','order_quantity_unit':'VN','cash_multiplier':str(Decimal(1)/basis),
           'minimum_quantity':'1','quantity_step':'1','provider_evidence_sha256':provider}
    pin=write('iol-economics-{}.json',json.dumps(terms).encode())
    policy={**window,'schema':fi.POLICY_SCHEMA,'paper_only':True,'real_routes_used':[],
            'release_sha256':sale_release_anchor('a'*40,'b'*40),'source_authority':fi.ECONOMICS_AUTHORITY,
            'instruments':[{'identity':list(key),'economics_sha256':pin}]}
    monkeypatch.setenv(fi.POLICY_PIN,write('iol-market-policy.json',json.dumps(policy).encode()))
    return root


def test_native_debt_exact_receipt_and_pinned_terms_no_legacy_source(store,tmp_path,monkeypatch):
    original=_seed(store,FI)
    _policy(tmp_path,monkeypatch)
    with store.connect() as db:
        assert '|'.join(FI) in review._excluded(db)
        record=review._native_debt_project(db,store,FI,_receipt(FI),AT)
        assert record['raw']==original['raw'] and record['settlement_source']=='IOL_COMPLEMENTARY'
        compact=review._native_debt_project(db,store,FI,_receipt(FI),AT,
                 prior={'native_economics':record['iol_native_debt_economics']},compact=True)
    assert catalog.quote_terms(compact,now=AT,iol_live_settlement=True)['opening_block_reason']
    terms=catalog.quote_terms(record,now=AT,iol_live_settlement=True)
    assert not terms['opening_block_reason'] and terms['contract'].cash_multiplier==Decimal('0.01')
    path=tmp_path/review.FILE
    path.write_text(json.dumps({'schema':review.SCHEMA,'reviews':{'|'.join(FI):{
        'reason':'RECHECK_NATIVE_BOOK','receipt':_receipt(FI),'native_economics':record['iol_native_debt_economics']}}}))
    assert FI in catalog.iol_spot_catalog(store,now=AT,identity=FI,include_contracts=True)
    assert FI in catalog.iol_spot_catalog(store,now=AT,include_contracts=True,scanner_plan=True)


@pytest.mark.parametrize('case',['lot_mismatch','bad_source','manual_hold','wrong_variant'])
def test_native_debt_economic_or_ledger_contradiction_holds(store,tmp_path,monkeypatch,case):
    _seed(store,FI)
    root=_policy(tmp_path,monkeypatch,key=('OTHER',*FI[1:]) if case=='wrong_variant' else FI)
    with store.connect() as db:
        if case=='manual_hold': db.execute("UPDATE candidate_identity_v2 SET detail='MANUAL_HOLD'")
        if case=='bad_source': next(root.glob('iol-source-*.bin')).write_bytes(b'changed')
        with pytest.raises(review.Hold):
            review._native_debt_project(db,store,FI,_receipt(FI,1 if case=='lot_mismatch' else 100),AT)


def _option_contract():
    return InstrumentContract(OPT[0],OPT[1],OPT[3],OPT[2],OPT[4],Decimal(100),Decimal(1),'CONTRACT_EVIDENCE_V2_BOUND',
       minimum_quantity=Decimal(1),underlying=PARENT[0],strike=Decimal(123),option_right='CALL',
       expires_at=(AT+timedelta(days=10)).isoformat())


@pytest.mark.parametrize('case',['missing','chain_only','no_adjustment','wrong_terms','official'])
def test_option_needs_actual_effective_dated_official_series(store,case):
    _seed(store,OPT); _seed(store,PARENT); spec=_option_contract()
    if case!='missing':
        fields={'identity':list(OPT),'underlying_identity':list(PARENT),'series_adjustment_state':
                'NO_VERIFICADO' if case=='no_adjustment' else 'VERIFIED_CURRENT_SERIES',
                'currency':'ARS','cash_multiplier':'100','quantity_step':'1','minimum_quantity':'1',
                'underlying':PARENT[0],'strike':'124' if case=='wrong_terms' else '123','option_right':'CALL',
                'expires_at':spec.expires_at}
        v2.record_snapshot(store,family='OPCIONES',ticker=OPT[0],market='BYMA',currency='ARS',settlement='INMEDIATA',
             source_class='IOL_STRUCTURED_API' if case=='chain_only' else 'BYMA_OFFICIAL_DOCUMENTATION',
             source_ref='https://www.byma.com.ar/offhost-fixture',evidence=fields,
             observed_at=(AT-timedelta(hours=1)).isoformat(),effective_at=(AT-timedelta(days=1)).isoformat())
    reason=_iol_option_official_contract_reason(store,None,spec,AT)
    assert reason==('' if case=='official' else _OPTION_OFFICIAL_SERIES_HOLD)

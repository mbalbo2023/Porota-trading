"""Issue599 verified adenda: retrospective evidence cannot attest live health."""
from datetime import timedelta
import json
import sqlite3

from bs4 import BeautifulSoup
import pytest

from rc6_counterfactual_learning import read_bounded
from rc6_trader_dashboard import counterfactuals as cf
from rc6_trader_dashboard.datasets import instrument_market
from rc6_trader_dashboard.projection import Projection, Store
from tests.test_ws_dash_trader_terminal_08 import database, client, NOW, STAMP


def publication(tmp_path, count=12):
    value={'generated_at':STAMP,'source':'api_token=private-source', 'entries':[
        {'candidate_id':str(i),'symbol':'T000','profile':'FROZEN_PROFILE','currency':'ARS',
         'original_decision':'BUY','outcome':'WOULD_CONFIRM','comparable':True,
         'evidence_at':STAMP,'compared_at':STAMP,'reason':'Comparable archived decision'} for i in range(count)]}
    (tmp_path/'counterfactual_learning_rc6.json').write_text(json.dumps(value))
    return value


def test_old_publication_remains_historical_with_bounded_pagination(tmp_path):
    publication(tmp_path,121)
    result=read_bounded(tmp_path,as_of=NOW+timedelta(days=20),offset=90)
    assert result['state']=='NO_VERIFICADO'
    assert result['reason']=='SIN_CIERRE_CONTRAFACTICO_VERIFICADO'
    assert result['total'] is None and not result['rows']


@pytest.mark.parametrize('change', ['future','naive','noncomparable','reversed'])
def test_pit_comparability_is_required(tmp_path,change):
    value=publication(tmp_path,1)
    if change=='future': value['generated_at']=(NOW+timedelta(seconds=1)).isoformat()
    elif change=='naive': value['generated_at']='2026-10-05T16:00:00'
    elif change=='noncomparable': value['entries'][0]['comparable']=False
    else: value['entries'][0]['evidence_at']=(NOW+timedelta(seconds=1)).isoformat()
    (tmp_path/'counterfactual_learning_rc6.json').write_text(json.dumps(value))
    result=read_bounded(tmp_path,as_of=NOW)
    assert result['state']=='NO_VERIFICADO' and result['total'] is None and result['counts']=={}


@pytest.mark.parametrize('bad', ['{broken','x'*(1024**2+1)],
                         ids=['MALFORMED','OVERSIZED_1M'])
def test_corrupt_or_oversized_fallback_cannot_resurrect_other_publications(tmp_path,bad):
    (tmp_path/'decision_evidence_latest.json').write_text(bad)
    result=read_bounded(tmp_path,as_of=NOW)
    assert result['reason']=='SIN_CIERRE_CONTRAFACTICO_VERIFICADO' and result['total'] is None


def test_missing_or_symlink_publication_is_unknown(tmp_path):
    assert read_bounded(tmp_path,as_of=NOW)['counts']=={}
    (tmp_path/'counterfactual_learning_rc6.json').symlink_to('/etc/passwd')
    assert read_bounded(tmp_path,as_of=NOW)['reason']=='SIN_CIERRE_CONTRAFACTICO_VERIFICADO'


def test_profile_adapter_uses_published_decisions_without_live_cut(tmp_path):
    value={'generated_at':STAMP,'decisions':[{'state':'VERIFIED','decision_key':'fact-1',
        'symbol':'T000','factual_decision':'BUY','evidence_at':STAMP,'currency':'ARS',
        'profiles':[{'name':'SHADOW','state':'EVALUATED','action':'CANDIDATE_OPEN'}]}]}
    (tmp_path/'decision_evidence_latest.json').write_text(json.dumps(value))
    result=read_bounded(tmp_path,as_of=NOW)
    assert result['total'] is None and not result['rows']


def test_canonical_aliases_auth_pagination_and_redaction(client,tmp_path,monkeypatch):
    monkeypatch.setenv('POROTA_VALIDATION_ROOT',str(tmp_path))
    value=publication(tmp_path)
    value['entries'][0]['reason']='api_token=do-not-render-secret'
    (tmp_path/'counterfactual_learning_rc6.json').write_text(json.dumps(value))
    for path in ('/aprendizaje','/analitica/contrafactuales'):
        response=client.get(path)
        assert response.status_code==200
        assert 'do-not-render-secret' not in response.text
        assert 'FROZEN_PROFILE' not in response.text
    assert client.get('/validacion').status_code == 404
    client.headers.pop('Authorization')
    assert client.get('/analitica/contrafactuales').status_code==401




def test_gate_sample_deduplicates_exact_positions_and_separates_currencies(database):
    with sqlite3.connect(database) as c:
        c.execute('CREATE TABLE trade_gate_evaluations(id INTEGER PRIMARY KEY,evaluated_at TEXT,symbol TEXT,paper_id TEXT,detail_json TEXT)')
        at=(NOW-timedelta(minutes=11)).isoformat()
        detail=json.dumps({'economics':{'passed':False}})
        for i,pid in enumerate(('closed-0','closed-0','closed-2','open-1','missing-position')):
            c.execute('INSERT INTO trade_gate_evaluations VALUES(?,?,?,?,?)',(i,at,'T000',pid,detail))
    with Store(database,now=NOW) as store:
        page=cf.gates(Projection(store))
        from rc6_trader_dashboard.views_analytics import render
        from rc6_trader_dashboard.navigation import BY_KEY
        html=render(Projection(store, {"channel":"gates"}),BY_KEY["analitica"],"contrafactuales")
        assert "Modelo si gate BINDING" not in html
        assert "requiere una publicación contrafactual de cierre verificada" in html
    ars=next(r for r in page.rows if r['currency']=='ARS')
    usd=next(r for r in page.rows if r['currency']=='USD')
    unknown=next(r for r in page.rows if r['currency']=='NO_VERIFICADO')
    assert ars['evaluated']==2 and ars['outcome_closed']==1 and ars['outcome_pending']==1
    assert ars['actual_paper_pnl']=='0.1' and usd['actual_paper_pnl']=='5'
    assert all(r['counterfactual_if_bound'] is None and r['losses_avoided'] is None and r['gains_removed'] is None for r in page.rows)
    assert all(r['counterfactual_if_bound_reason'] == 'SIN_PUBLICACION_CONTRAFACTICA_GATE_DE_CIERRE' for r in page.rows)
    assert unknown['actual_paper_pnl'] is None and unknown['outcome_pending']==1
    assert not any(k.startswith('_') for r in page.rows for k in r)




def test_exit_lane_never_promotes_censored_results_or_unknown_currency(database):
    with Store(database,now=NOW) as store:
        result=cf.exits(Projection(store))
    assert result.total is None and not result.rows
    assert 'No hay publicación autónoma' in result.reason


@pytest.mark.parametrize(
    ("receipt", "receipt_state"),
    [(STAMP, "FRESH"), ((NOW - timedelta(minutes=3)).isoformat(), "STALE"),
     ("invalid", "NO_VERIFICADO"), (None, "NO_VERIFICADO")],
)
def test_quote_receipt_and_book_keep_independent_clocks(database, receipt, receipt_state):
    old = (NOW - timedelta(minutes=5)).isoformat()
    with sqlite3.connect(database) as c:
        # PAPER persists the receipt as observed_at, with no received_at column.
        c.execute("ALTER TABLE market_snapshots DROP COLUMN received_at")
        c.executemany("""
            INSERT INTO market_snapshots
            (id,symbol,asset_class,market,currency,settlement,observed_at,book_at,trade_at)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, [(1, "T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA", receipt, old, old),
              (2, "T000", "ACCIONES", "BYMA", "USD", "INMEDIATA", STAMP, STAMP, STAMP)])
    with Store(database, now=NOW) as store:
        identity = json.dumps(["T000", "ACCIONES", "BYMA", "ARS", "INMEDIATA"])
        p = Projection(store, {"identity": identity})
        assert p.runtime["market_freshness"] == "FRESH"
        rows = p.market_freshness_cohort().rows
        detail = instrument_market(p).rows[0]
    ars, usd = rows
    assert ars["currency"] == "ARS" and ars["book_freshness"] == "STALE"
    assert ars["received_at"] == detail["receipt_clock"] == receipt
    assert ars["receipt_freshness"] == detail["receipt_freshness"] == receipt_state
    assert detail["book_freshness"] == "STALE" and detail["provider_clock"] == old
    assert usd["currency"] == "USD" and usd["book_freshness"] == "FRESH"
    assert usd["received_at"] == STAMP


def test_recent_ingestion_cannot_refresh_old_history_session(database):
    with sqlite3.connect(database) as c:
        c.execute('CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,price_basis TEXT,adjustment_basis TEXT,date TEXT,observed_at TEXT,source TEXT)')
        c.execute("INSERT INTO history_canonical_v2 VALUES('T000','ACCIONES','BYMA','ARS','INMEDIATA','RAW','RAW_NO_ADJUSTMENT','2026-09-28',?,'fixture')",(STAMP,))
    with Store(database,now=NOW) as store:
        row=Projection(store).history().rows[0]
    assert row['ingest_freshness']=='FRESH' and row['freshness']=='STALE'
    assert row['series_last_session']=='2026-09-28' and row['expected_last_session']>'2026-09-28'


def test_analysis_alias_restores_annual_view_and_requires_full_monetary_identity(client):
    response=client.get('/analisis')
    assert response.status_code==200
    assert 'Análisis anual por instrumento' in response.text
    assert BeautifulSoup(response.text,'html.parser').select_one('#terminal-content')['data-view']=='analitica/anual'
    response=client.get('/analitica/anual',params={'identity':'["T000","ACCIONES","BYMA","ARS","INMEDIATA"]'})
    assert 'ANNUAL_FULL_IDENTITY_AND_BASES_REQUIRED' in response.text


def test_annual_report_reads_exact_currency_and_basis_without_legacy_io(client,tmp_path,monkeypatch):
    from datetime import datetime
    import rc6_annual_instrument_analysis as legacy
    from rc6_trader_dashboard import projection
    # One point-in-time clock for the fixture and actual HTTP projection.
    # In January a synthetic January 5 row can still be in the future.
    class ReplayDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz) if tz is not None else NOW.replace(tzinfo=None)

    monkeypatch.setattr(projection, "datetime", ReplayDateTime)
    path=tmp_path/'annual.db';at=STAMP
    past=(NOW-timedelta(days=3)).date().isoformat()
    future=(NOW+timedelta(days=1)).date().isoformat()
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE history_canonical_v2(symbol TEXT,instrument_type TEXT,market TEXT,currency TEXT,settlement TEXT,price_basis TEXT,adjustment_basis TEXT,date TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL,source TEXT,adjusted INTEGER,observed_at TEXT,version_known_at TEXT)')
        for currency,basis,price,day in [('ARS','RAW',123.45,past),('USD','RAW',99999,past),
                                         ('ARS','ADJUSTED',88888,past),('ARS','RAW',77777,future)]:
            c.execute('INSERT INTO history_canonical_v2 VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('T000','ACCIONES','BYMA',currency,'INMEDIATA',basis,'RAW_NO_ADJUSTMENT',day,price,price,price,price,1,'fixture',0,at,at))
    monkeypatch.setenv('HIST_DB_PATH',str(path))
    monkeypatch.setattr(legacy,'render_page',lambda *a,**kw:pytest.fail('unbounded legacy I/O'))
    response=client.get('/analisis',params={'identity':'["T000","ACCIONES","BYMA","ARS","INMEDIATA"]',
                                          'price_basis':'RAW','adjustment_basis':'RAW_NO_ADJUSTMENT'})
    assert response.status_code==200 and 'Último cierre' in response.text
    assert '123,4500' in response.text and '99999' not in response.text and '88888' not in response.text
    assert '77777' not in response.text and '77.777' not in response.text
    assert 'Última rueda '+past in response.text and 'Última rueda '+future not in response.text
    assert 'Moneda ARS' in response.text and 'No habilita operatoria' in response.text

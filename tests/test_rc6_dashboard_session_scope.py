"""A PAPER journal belongs to one ART session and one factual ledger source."""
from datetime import datetime
import sqlite3

from bs4 import BeautifulSoup
import pytest

from rc6_action4_audit import build
from rc6_trader_dashboard import routes
from rc6_trader_dashboard.projection import Projection, Store


SATURDAY = datetime.fromisoformat('2026-12-05T03:30:00+00:00')
FRIDAY = datetime.fromisoformat('2026-12-04T23:30:00+00:00')


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    path = tmp_path / 'test.db'
    with sqlite3.connect(path) as c:
        c.executescript('''CREATE TABLE observer_state(id,mode,real_orders_sent,session_state);
            INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0,'MARKET_CLOSED');
            CREATE TABLE trade_gate_evaluations(evaluated_at,final_result,detail_json);
            CREATE TABLE paper_positions(paper_id,status,symbol,asset_class,market,currency,settlement,
                strategy_version,source,quantity,entry_cost,exit_cost,gross_pnl,net_pnl,opened_at,closed_at,close_reason);''')
        for key,source,day,net,state in [('FRI','PRODUCTION_PAPER','2026-12-04','7','CLOSED'),
                ('QA','TEST_ONLY','2026-12-04','200','CLOSED'),('SAT','PRODUCTION_PAPER','2026-12-05','12','CLOSED'),
                ('OPEN','PRODUCTION_PAPER','2026-12-04','0','OPEN'),('OTHER','SHADOW','2026-12-04','0','OPEN')]:
            # 03:10 UTC is 00:10 in Buenos Aires. The two neighboring sessions each have one PAPER close.
            c.execute('INSERT INTO paper_positions VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (key,state,key,'ACCIONES','BYMA','ARS','T0',key,source,'1','0','0',net,net,
                 day+'T03:01:00Z',day+'T03:10:00Z' if state=='CLOSED' else None,'STOP_PAPER'))
    monkeypatch.setattr(routes,'Store',lambda path: Store(path,now=SATURDAY))
    return path


def test_source_matches_counts_list_journal_and_action4(mixed):
    with Store(mixed,now=FRIDAY) as s:
        p=Projection(s)
        assert (p.counts()['open_positions'],p.counts()['closed_today']) == (1,1)
        assert [r['symbol'] for r in p.positions().rows] == ['OPEN']
        assert [r['symbol'] for r in p.positions(closed=True,today=True).rows] == ['FRI']
        assert [(r['strategy'],r['net_pnl']) for r in p.performance(today=True).rows] == [('FRI','7')]
        assert p.close_win_rate_today()['sample']==1
    report=build(mixed,now=FRIDAY)
    assert report['separation']['executed_closed']==1
    assert report['dashboard_daily_report']['scope_evidence']['position_source']=='PRODUCTION_PAPER'


def test_historical_journal_uses_art_day_and_dated_links(mixed):
    def main(params):
        html,_=routes.build_page('/analitica/cierre-diario',params,mixed)
        return BeautifulSoup(html,'html.parser').select_one('#terminal-content')
    selected=main({'rueda':'2026-12-04'})
    assert selected.select_one('input[name=rueda]')['value']=='2026-12-04'
    assert [cell.text.strip() for cell in selected.select('#main-table td[data-label="Versión del motor"]')] == ['FRI']
    assert selected.select_one('a[href="/analitica/contrafactuales?rueda=2026-12-04"]')
    assert not selected.select_one('a[href="/api/reports/action4"]')
    today=main({})
    assert [cell.text.strip() for cell in today.select('#main-table td[data-label="Versión del motor"]')] == ['SAT']
    for invalid in ('2026-12-06','20261204','2026-02-30','2026-12-04Z'):
        assert not main({'rueda':invalid}).select('#main-table td[data-label="Versión del motor"]')


def test_archived_receipt_must_match_the_selected_session_source_and_release(mixed):
    from types import SimpleNamespace
    from datetime import date
    from rc6_trader_dashboard.daily import current_close, report_session

    day = date(2026, 12, 4)
    release = {'candidate_sha': 'a' * 40, 'deployment_sha': 'b' * 40}
    projection = SimpleNamespace(now=SATURDAY, release_evidence=(release, 'AVAILABLE'))
    receipt = build(mixed, now=FRIDAY)
    receipt['origin'].update(commit=release['candidate_sha'], deployment_sha=release['deployment_sha'])
    publication = (receipt, 'AVAILABLE')
    assert report_session(projection, publication) == day
    assert current_close(projection, publication, day)
    assert not current_close(projection, publication)
    receipt['origin']['commit'] = 'c' * 40
    assert not current_close(projection, publication, day)
    receipt['dashboard_daily_report']['scope_evidence'].pop('position_source')
    assert report_session(projection, publication) is None

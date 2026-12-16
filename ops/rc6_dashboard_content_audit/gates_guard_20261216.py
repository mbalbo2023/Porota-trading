"""Verify audit joins, bounded output and MERV variants in local SQLite, independent of the host."""
import ast
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time


def check():
    audit=Path(__file__).with_name('read_wheel_now.py')
    src,=[ast.literal_eval(x.value) for x in ast.parse(audit.read_bytes()).body
          if isinstance(x,ast.Assign) and getattr(x.targets[0],"id","")=="OBSERVER"]
    funcs={'gates_cut','merv_mentions','code','safe','whitelist','stamp'}
    sub=[x for x in ast.walk(ast.parse(src)) if isinstance(x,ast.FunctionDef) and x.name in funcs]
    assert len(sub)==len(funcs)
    env={"datetime": datetime, "Counter": Counter, "re": re, "hashlib": hashlib, "time": time, "json": json}
    exec(compile(ast.Module(body=sub,type_ignores=[]),'<offline>','exec'),env)
    a=['MERV','ETFS','BYMA','ARS','A-24HS']
    b=a[:-1]+['INMEDIATA']
    rows=env['merv_mentions'](dict(active_plan=dict(discovery=[b],iol_family_rechecks=[dict(identity=a,reason='RESET')]),
        paper_family_scan=dict(outcomes=[dict(identity=b,reason="Q",read_started=True),
                                     dict(request=[a[0],a[1],a[4]],first_veto="DEFERRED")])))
    assert len(rows)==4
    assert any(tag.endswith('discovery') and k==tuple(b) and not v for tag,k,v in rows)
    assert any(tag.endswith('rechecks.identity') and k==tuple(a) and dict(v)['reason']=='RESET' for tag,k,v in rows)
    assert any(tag.endswith('outcomes.identity') and k==tuple(b) and dict(v)['read_started'] is True for tag,k,v in rows)
    assert all(len(k)==3 for tag,k,v in rows if tag.endswith('request'))
    w=sqlite3.connect(':memory:')
    w.executescript("""
      CREATE TABLE trade_gate_evaluations(decision_key,symbol,evaluated_at,final_result,reason,detail_json);
      CREATE TABLE paper_decisions(id,decision_key,source,symbol,decided_at,action,features_json);
      CREATE TABLE decision_evidence_snapshots(decision_key,payload_sha256,payload_json);
      CREATE TABLE paper_positions(paper_id,symbol,asset_class,market,currency,settlement,source,opened_at,closed_at);
      CREATE TABLE paper_fi_native_sales(paper_id,request_id,applied_at,available_at);
    """)
    at='2026-12-16T14:00:00+00:00'
    identity=['DEBT','BONOS','BYMA','ARS','A-24HS']
    row=dict(state='FAIL',limit=2,open_positions=2,sector='SOBERANO_ARGENTINA',would_block=True,authority='BINDING')
    ev=dict(policy_evaluation=dict(gates=dict(sector=row)),sector_mapping=dict(sector=row['sector'],author='MUST_NOT_APPEAR'),
            exit_admission=dict(reason='EXIT_READER_UNAVAILABLE',reader_state='DEGRADED',reader_heartbeat_at=at,
                                reader_detail='round_seconds=7.38 open_positions=3 verified_books=3'))
    for i in (1,2):
        key='DECISION'+str(i)
        p=json.dumps(dict(decision_key=key,inputs_used=ev,decision=dict(final_result='BLOCKED',reason='FAIL'),
              runtime=dict(real_money_authorized=False),quote_used=dict(zip(('symbol','asset_class','market','currency','settlement'),identity))))
        w.execute("INSERT INTO paper_decisions VALUES(?,?,'PRODUCTION_PAPER','DEBT',?,'BUY','{}')",(i,key,at))
        w.execute("INSERT INTO trade_gate_evaluations VALUES(?,'DEBT',?,'BLOCKED','FAIL',?)",(key,at,json.dumps(ev)))
        w.execute("INSERT INTO decision_evidence_snapshots VALUES(?,?,?)",(key,hashlib.sha256(p.encode()).hexdigest() if i==1 else 'a'*64,p))
    it=dict(performance_lineage=dict(decision_at=at),fixed_income_market_sale=dict(paper_id="MUST_NOT_APPEAR",request_id="ABC",identity=identity,cause="MAX_HOLD_PAPER"))
    w.execute("INSERT INTO paper_decisions VALUES(3,'FI_SELL:ABC','PRODUCTION_PAPER','DEBT',?,'SELL',?)",(at,json.dumps(it)))
    w.execute("INSERT INTO paper_positions VALUES('MUST_NOT_APPEAR','DEBT','BONOS','BYMA','ARS','A-24HS','PRODUCTION_PAPER',?,?)",(at,at))
    w.execute("INSERT INTO paper_fi_native_sales VALUES('MUST_NOT_APPEAR','ABC',?,NULL)",(at,))
    w.commit()
    r=sqlite3.connect(':memory:')
    r.row_factory=sqlite3.Row
    w.backup(r)
    r.execute('PRAGMA query_only=ON')
    r.execute('BEGIN')
    env.update(db=r,report=dict(decisions_today=dict(intents=[dict(id=i,action='SELL' if i==3 else 'BUY') for i in (1,2,3)])),
               deadline=time.monotonic()+4)
    data=env['gates_cut']()
    assert data['issues']=={'AssertionError':1} and not data['truncated']
    assert data['rows'][0]['published']==row and data['rows'][0]['evaluation_equal'] and data['rows'][0]['eq']
    assert data['rows'][0]['exit']['timing']['round_seconds']=='7.38'
    assert 'published' not in data['rows'][1]
    assert data['sales'][0]['key']==identity and data['sales'][0]['sale']==data['sales'][0]['judged']==at and not data['sales'][0]['available']
    assert 'MUST_NOT_APPEAR' not in json.dumps(data) and not data['entry_authority'] and not r.total_changes
    r.close()
    w.close()
    print('PASS sector votes, native sale linkage, corrupt digest rejection, exact MERV terms and read-only guard')


if __name__=='__main__':
    check()

"""Reproduce the MERV recount and native dollar venue keys offline."""
import ast
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo


def check():
    work=Path(__file__).with_name('read_wheel_now.py')
    body,=[node.value.value for node in ast.parse(work.read_bytes()).body
           if isinstance(node,ast.Assign) and getattr(node.targets[0],"id",None)=="OBSERVER"]
    names={'merv_votes','code','safe','stamp','venue_receipts'}
    funcs=[node for node in ast.walk(ast.parse(body)) if isinstance(node,ast.FunctionDef) and node.name in names]
    assert len(funcs)==len(names)
    db=sqlite3.connect(':memory:')
    db.execute('CREATE TABLE universe_cycle_metrics(id INTEGER PRIMARY KEY,finished_at,detail)')
    db.execute('INSERT INTO universe_cycle_metrics VALUES(20939,?,?)',('2026-12-16T13:59:54.701021+00:00','{}'))
    stamp='2026-12-16T14:03:52+00:00'
    ev=dict(venue_field='dollar',venue_reason='LINK_MISSING',asset_at=stamp,asset_sha256='b'*64)
    item=dict(identity=['ABCD','BONOS','BYMA','USD_MEP','A-24HS'],reason='IOL_ASSET_DOLLAR_VENUE_UNVERIFIED',
              read_started=True,stage='QUOTE_READ',source_evidence=ev)
    rows=[item,dict(item,stage='BEFORE_REST',read_started=False),
          dict(item,source_evidence=dict(ev,asset_at='2026-12-16T14:03:53+00:00')),
          dict(item,source_evidence=dict(ev,venue_field='cable')),dict(item,source_evidence=dict(ev,x='sensitive')),
          dict(item,identity=['YYC','BONOS','BYMA','USD_CCL','A-24HS'],source_evidence=dict(ev,venue_field='cable'))]
    for i,src in enumerate(('s','other'),20940):
        p=dict(source_sha=src,source_tree='t',outcomes=rows)
        db.execute('INSERT INTO universe_cycle_metrics VALUES(?,?,?)',(i,stamp,'prefix '+json.dumps(dict(paper_family_scan=p))))
    db.commit()
    db.execute('PRAGMA query_only=1')
    db.execute('BEGIN')
    env=dict(globals(),db=db,sys=SimpleNamespace(argv=['','s','t']),TZ=ZoneInfo('America/Argentina/Buenos_Aires'),
             local=datetime.fromisoformat(stamp))
    exec(compile(ast.Module(body=funcs,type_ignores=[]),'probe','exec'),env)
    # A fresh sqlite connection reports total_changes=0. Use a copy of the prepared snapshot.
    copy=sqlite3.connect(':memory:')
    db.backup(copy)
    copy.execute('PRAGMA query_only=1')
    copy.execute('BEGIN')
    env['db']=copy
    result=env['venue_receipts']()
    assert result['counts']=={'USD_MEP.LINK_MISSING':1,'USD_MEP.UNVERIFIED':4,'USD_CCL.LINK_MISSING':1}
    assert result['gaps']=={'LINK_UNPROVEN':4,'OTHER_SOURCE':1}
    assert all(r[-1] is None for r in result['events'][1:5]) and 'sensitive' not in str(result)
    key=['NATIVE','MERV','ETF','A-24HS','ARS','BYMA']
    ledger=dict(holds=[dict(key=key,why={'BLOCK':4}),dict(key=['NATIVE','OTRO'],why={'BLOCK':7})],
                intents=[dict(key=key,action='BUY',reason='OK')])
    assert env['merv_votes'](ledger)=={'NATIVE.HOLD.BLOCK':4,'NATIVE.BUY.OK':1}
    print('PASS MERV in-memory counts and venue receipt source, time, field and redaction boundaries')


if __name__=='__main__':
    check()

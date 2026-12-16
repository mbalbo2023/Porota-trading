"""Export observed PAPER events per exact identity. Input is an unmodified 16 Dec 2026 Actions zip."""
from collections import Counter
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfo

KEY = ['symbol','family','market','currency','settlement']
TZ = ZoneInfo('America/Argentina/Buenos_Aires')
SCAN = ['planned_turn','stage','read_started','scanner_turn','allow_new_openings','observation_only','fresh_pair',
        'equity_priority','decision_state','decision_action','first_veto','budget_cause','scanner_reason',
        'gate_result','gate_veto','fill_state','source','result','reason','action','admission_result','confirmation_pending']


def observed(path, expected):
    assert hashlib.sha256(path.read_bytes()).hexdigest() == expected.removeprefix('sha256:')
    with ZipFile(path) as z:
        assert z.namelist().count('inspect.json') == 1 and z.getinfo('inspect.json').file_size <= 16 * 1024**2
        x = json.loads(z.read('inspect.json'))
    c, = x['chunks']
    assert x['operating_mode'] == 'PRODUCTION_PAPER' and x['execution_mode'] == 'SIMULATION'
    assert x['orders_guard'] == 'BLOCKED' and x['read_only'] and x['roles_running'] and x['shadow_isolated']
    assert x['provider_requests'] == x['postflight']['orders'] == c['real_orders_sent'] == 0 and c['query_only']
    assert datetime.fromisoformat(c['observed_at_utc']).astimezone(TZ).date().isoformat() == '2026-12-16'
    return c['report']


def dec_key(parts):
    if len(parts) != 6:
        return ['UNVERIFIED',parts[1],'','','','']
    engine,symbol,family,a,ccy,b = parts
    return list(parts) if engine=='SCALPING' else [engine,symbol,family,b,ccy,a]


def safe(v):
    if v is None:
        return ''
    if isinstance(v,bool):
        return int(v)
    if isinstance(v,str) and v.lstrip().startswith(('=', '+', '-', '@', '\t', '\r')):
        return "'" + v
    return v


def write(path, columns, rows):
    with path.open('w',encoding='utf-8',newline='') as f:
        w = csv.writer(f,lineterminator='\n')
        w.writerow(columns)
        for row in rows:
            assert len(row)==len(columns)
            w.writerow([safe(v) for v in row])
    print(path,len(rows),hashlib.sha256(path.read_bytes()).hexdigest())


def scan_rows(r):
    rows = []
    for plan, cycles in r['scan_cut']['rows'].items():
        for cycle in cycles:
            pairs = {tuple(v) for v in cycle.get('pair_keys',[]) if v}
            for i,d in enumerate(cycle['details'],1):
                key = d['key'] or ['']*5
                request = d['request'] or ['']*3
                assert len(key)==5 and len(request)==3
                if d['key'] and d['request']:
                    assert [key[0],key[1],key[4]]==request
                rows.append([cycle['start'],cycle['end'],plan,i,d.get('engine') or plan,*key,
                             *request,tuple(key) in pairs if plan=='SCANNER' else None,
                             *[d.get(k) for k in SCAN]])
    return rows


def decision_rows(r):
    src = r['decisions_today']
    rows = [[*dec_key(v['key']),'HOLD',n,reason,None,None,None,None]
            for v in src['holds'] for reason,n in v['why'].items()]
    assert sum(row[7] for row in rows)==src['hold_count']
    for v in src['intents']:
        rows.append([*dec_key(v['key']),v['action'],1,v['reason'],v['at'],v['id'],v['gate'],v['veto']])
    return rows


def shadow_rows(r):
    src=r['shadow_cut']
    rows=[]
    for plan,p in src.get('plans',{}).items():
        data={}
        for collection in ('retained_rows','examples'):
            for row in p[collection]:
                k=tuple(row['identity'])
                if k in data:
                    assert (data[k]['stage'],data[k]['rejected'])==(row['stage'],row['rejected'])
                else:
                    data[k]=row
        for k,v in sorted(data.items()):
            rows.append([src['cut'],plan,*k,v['stage'],v['limit'],v['rejected'][0] if v['rejected'] else None,
                         '|'.join(v['rejected']),v['signal'].get('action'),v['signal'].get('reason'),v['book'],v['seen']])
    return rows


def run(path,expected,number):
    assert str(number).isdigit()
    r=observed(path,expected)
    files=[('turnos',['start_utc','end_utc','plan','ordinal','engine',*KEY,
                      'requested_symbol','requested_family','requested_settlement','in_pair_set',*SCAN],scan_rows(r)),
           ('decisiones',['engine',*KEY,'action','count','reason','at_utc','decision_id','gate','veto'],decision_rows(r)),
           ('muestra_shadow',['at_utc','plan',*KEY,'stage','capacity','first_reason','codes','action','reason',
                              'book_utc','seen_utc'],shadow_rows(r))]
    for name,columns,data in files:
        if data:
            write(Path(f'{name}_20261216_{number}.csv'),columns,data)


if __name__=='__main__':
    run(Path(sys.argv[1]),sys.argv[2],sys.argv[3])

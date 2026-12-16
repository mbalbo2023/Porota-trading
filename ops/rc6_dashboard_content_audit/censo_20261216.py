"""Reconcile one completed window in ART with 10:21 catalogue. Input: Actions ZIP and SHA256.

Ordinal, trigger and native decisions remain separate. One observation is
not a market admission. Missing evidence is never a negative quote or veto.
"""
from collections import Counter,defaultdict
import csv
from zoneinfo import ZoneInfo
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile
from rueda_20261216 import observed, write, KEY

SOURCE='08f9a136deb51a80b087960865fd1d7a6cb4c71b'
TREE='e308014261182503e5c12baf32cac50d44a2e2ee'
FILES={'acciones':'751730124b86b7e6236ed6f740d857106fff74278a0175282b90c1d356246c51',
       'cedears':'1bf803128a6d111a471bf8fc452418047157cbfd236adb21d907aed8541e6ed4'}
DAY='20261216'
DT=datetime.fromisoformat


def catalogue():
    origin={}
    for tag,sha in FILES.items():
        path=Path(__file__).with_name('catalog_'+tag+'_'+DAY+'.csv')
        assert sha256(path.read_bytes()).hexdigest()==sha
        with path.open(encoding='utf-8',newline='') as f:
            for d in csv.DictReader(f):
                k=tuple(d[c] for c in KEY)
                assert k not in origin and all(k)
                origin[k]=d['review_scope_102104_ART']
    assert len(origin)==2730
    return origin


def read(path,digest):
    r=observed(path,digest)
    with ZipFile(path) as z:
        x=json.loads(z.read('inspect.json'))
    assert x['source_sha']==SOURCE and x['source_tree']==TREE
    key, = [k for k in ('first_half_hour','hour_census') if k in r]
    q=r[key]
    low,high=map(DT,q['span'])
    assert low.tzinfo and high.tzinfo and low<high<=DT(x['chunks'][0]['observed_at_utc'])
    if key=='first_half_hour':
        assert q['span']==['2026-12-16T13:30:00+00:00','2026-12-16T14:00:00+00:00']
    else:
        a,b=(v.astimezone(ZoneInfo('America/Argentina/Buenos_Aires')) for v in (low,high))
        assert a.date().isoformat()==b.date().isoformat()=='2026-12-16'
        assert 11<=a.hour<17 and not (a.minute or a.second or a.microsecond)
        assert (b-a).total_seconds()==3600
    assert q['basis']=='COMPLETED' and q['entry_authority'] is False
    assert q['key_order']=='symbol family market currency term' and q['row_order']=='cycle_index ordinal key_index pattern_index'
    assert q['native_order']=='id at key_index action score points reason'
    assert q['pattern_order']=='engine trigger stage plan turn result veto reason budget action gate gate_veto decision source started fresh'
    return q


def coded(b):
    return '|'.join(f"{k}={b[k]}" for k in sorted(b,key=str) if k is not None)


def explode(q):
    lo,hi=map(DT,q['span'])
    cycles=q['cycles']
    idx=[tuple(k) for k in q['keys']]
    assert len(idx)==len(set(idx)) and all(len(k)==5 for k in idx)
    names=q['pattern_order'].split()
    pats=[dict(zip(names,p,strict=True)) for p in q['patterns']]
    nr=Counter()
    groups=defaultdict(list)
    for ci,ordinal,ki,pi in q['turns']:
        assert 0<=ci<len(cycles) and 0<=pi<len(pats) and -1<=ki<len(idx)
        v=cycles[ci]
        nr[ci]+=1
        assert nr[ci]==ordinal
        k=idx[ki] if ki>=0 else (None,)*5
        groups[(v['engine'],k)].append((v,ordinal,pats[pi]))
    assert len({(v['engine'],v['id']) for v in cycles})==len(cycles)
    for ci,v in enumerate(cycles):
        assert DT(v['start'])<=DT(v['end']) and lo<=DT(v['end'])<hi
        assert nr[ci]==v.get('n',0)
        if 'n' in v:
            assert re.fullmatch('[0-9a-f]{64}',v['digest'])
    seen=set()
    native=defaultdict(list)
    for ident,at,ki,act,score,points,reason in q['native']:
        assert ident not in seen and lo<=DT(at)<hi and 0<=ki<len(idx)
        seen.add(ident)
        native[idx[ki]].append((ident,at,act,score,points,reason))
    return groups,native


def export(q,origin,detail=False):
    label=DT(q['span'][0]).astimezone(ZoneInfo('America/Argentina/Buenos_Aires')).strftime('%H%M')
    groups,native=explode(q)
    cycles=q['cycles']
    allkeys=set(origin) | set(native) | {k for eng,k in groups}
    matrix=[]
    for k in sorted(allkeys,key=str):
        stats=[]
        for eng in ('SCANNER','SCALPING'):
            turns=groups.get((eng,k),[])
            primary=Counter()
            for v,ordinal,p in turns:
                if p['veto']:
                    primary[p['veto']]+=1
            stats.extend([len(turns),sum(p['trigger']=='REST_CONFIRMATION' for v,i,p in turns),
                          sum(p['started'] is True for v,i,p in turns) if any(type(p['started']) is bool for v,i,p in turns) else None,
                          sum(p['fresh'] is True for v,i,p in turns) if any(type(p['fresh']) is bool for v,i,p in turns) else None,
                          coded(primary),coded(Counter(p['result'] for v,i,p in turns)),coded(Counter(p['reason'] for v,i,p in turns))])
        state='TURNO_REGISTRADO' if stats[0] or stats[7] else 'SIN_TURNO_REGISTRADO'
        rows=native.get(k,[])
        matrix.append([*k,origin.get(k,'OTRA_CLAVE'),state,*stats,len(rows),
                       coded(Counter(r[2] for r in rows)),coded(Counter(r[5] for r in rows))])
    assert sum(row[7]+row[14] for row in matrix)==len(q['turns']) and sum(row[21] for row in matrix)==len(q['native'])
    schema=['turns','rest_confirmation','started_true','fresh_true','first_veto','result','reason']
    write(Path('censo_'+DAY+'_'+label+'.csv'),[*KEY,'scope_1021','turn_state',
          *[e+'_'+c for e in ('scanner','scalping') for c in schema],'native_n','native_action','native_reason'],matrix)
    if detail:
        cols=q['pattern_order'].split()
        rows=[[v['engine'],v['id'],v['start'],v['end'],v['digest'],v['complete'],i,*k,*[p[c] for c in cols]]
              for (eng,k),events in groups.items() for v,i,p in events]
        write(Path('eventos_'+DAY+'_'+label+'.csv'),['component','id','start','end','digest','complete','ordinal',*KEY,*cols],rows)
        write(Path('nativos_'+DAY+'_'+label+'.csv'),[*KEY,'id','at','action','score','points','reason'],
              [[*k,*item] for k,sub in native.items() for item in sub])
    cycle_columns='engine id start end n complete trigger reason digest'.split()
    write(Path('ciclos_'+DAY+'_'+label+'.csv'),cycle_columns,[[v.get(k) for k in cycle_columns] for v in cycles])
    print('gaps',q['gaps'],'cycles',Counter((v['engine'],v.get('trigger'),v.get('complete')) for v in cycles))
    print('turns',Counter((e,k[1],p['trigger']) for (e,k),items in groups.items() for v,i,p in items))
    print('review scope',Counter((r[1],bool(r[7]),bool(r[14]),bool(r[21])) for r in matrix if r[5]=='IOL_REVIEW_SCOPE'))
    print('native',Counter((k[1],item[2]) for k,sub in native.items() for item in sub))


if __name__=='__main__':
    if not __debug__ or len(sys.argv) not in (3,4):
        raise SystemExit('Need Actions ZIP, SHA256 and optionally --detail')
    export(read(Path(sys.argv[1]),sys.argv[2]),catalogue(),sys.argv[3:]==['--detail'])

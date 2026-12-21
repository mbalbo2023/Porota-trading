import ast,json,sqlite3,sys,time,traceback,hashlib,re
from pathlib import Path
from collections import Counter,defaultdict
from datetime import datetime,timezone
from unittest.mock import patch
root=Path(__file__).parent
from scanner_causal_followup_311 import OBSERVER
from read_live_wheel_20261221 import OBSERVER as OLD_OBSERVER
old=next(ast.get_source_segment(OLD_OBSERVER,n) for n in ast.walk(ast.parse(OLD_OBSERVER)) if isinstance(n,ast.FunctionDef) and n.name=='scanner_rca').replace('\n        ','\n')
new=next(ast.get_source_segment(OBSERVER,n) for n in ast.walk(ast.parse(OBSERVER)) if isinstance(n,ast.FunctionDef) and n.name=='scanner_rca')
new=new.replace('\n    ','\n');pre=OBSERVER[OBSERVER.index('def tag('):OBSERVER.index('assert os.getenv')]
S='a'*40;T='b'*40;O='c'*40;U='d'*40
AT='2026-12-21T14:00:00+00:00';AT2='2026-12-21T14:00:01+00:00'
low='2026-12-21T00:00:00-03:00';high='2026-12-22T00:00:00-03:00'

def outcome(i=1, market='BYMA', ccy='ARS', identity=True, f='ACCIONES'):
    req=[f'S{i}',f,'A-24HS'];k=[req[0],f,market,ccy,req[2]]
    row={'request':req,'identity':k if identity else None,'stage':'QUOTE_READ','reason':'IOL_TRADE_QUOTE_MISMATCH','first_veto':'IOL_TRADE_QUOTE_MISMATCH','scanner_turn':'REJECTED','read_started':True,'fresh_pair':False,
         'source_evidence':dict(zip(('before_trade_at','before_received_at','after_trade_at','after_received_at','quote_started_at','quote_received_at'),(AT,AT,AT2,AT2,AT,AT2))),'secret':'DO_NOT_EXPORT'}
    row['source_evidence'].update(before_match_price='MATCH',after_match_shares='MISMATCH',before_match_clock='DO_NOT_EXPORT',match_history='NOT_ELIGIBLE')
    return row

def cycle(rows,s=S,t=T,planned=None):
    return 'meta '+json.dumps({'paper_family_scan':{'source_sha':s,'source_tree':t,'selected':dict(Counter(x['request'][1] for x in rows)) if planned is None else planned,'eligible':{'ACCIONES':100,'CEDEARS':200},'outcomes':rows}})

def connect(cycles):
    db=sqlite3.connect(':memory:');db.execute('CREATE TABLE universe_cycle_metrics(started_at,detail)')
    db.executemany('INSERT INTO universe_cycle_metrics VALUES(?,?)',((AT,x) for x in cycles));db.commit();db.execute('PRAGMA query_only=ON');return db

def run(db,source,new_code=True,seconds=9):
    g=globals().copy();g.update(db=db,clock=time,deadline=time.monotonic()+seconds)
    exec(pre,g);exec(compile(source,'scanner_new' if new_code else 'scanner_old','exec'),g)
    with patch.object(sys,'argv',['probe',S,T]):return g['scanner_rca']()

def validate(r):
    assert 'DO_NOT_EXPORT' not in json.dumps(r)
    assert 'S1' not in json.dumps(r) # hashed exact identities; request is never emitted

def main():
    # Old full-session bound collapses a well-formed 500x64 scanner sample.
    db=connect([cycle([outcome(i) for i in range(64)])]*500)
    try:run(db,old,False,seconds=60)
    except AssertionError as e:
        tb=traceback.extract_tb(e.__traceback__); print('RED_OLD_FULL_SESSION_ASSERT',tb[-1].lineno, old.splitlines()[tb[-1].lineno-1].strip())
    else:raise AssertionError('Expected old cumulative chars failure')
    r=run(db,new);validate(r);assert r['status']=='OBSERVED' and r['cycles']==128 and r['current_cycles']==128,r
    x=r['releases'][0]['families']['ACCIONES']; assert x['selected']==128*64 and x['exact_identity_count']==64 and x['identity_unverified']==0 and sum(z['selected'] for z in x['exact_identities'].values())==x['selected'],x
    assert x['clock_receipts']['all_six']==x['selected'];assert x['match_categories']['before_match_price']['MATCH']==x['selected'];assert x['match_categories']['after_match_shares']['MISMATCH']==x['selected'];assert x['match_categories']['before_match_clock']['UNVERIFIED_FIELD']==x['selected'];assert x['match_categories']['after_match_clock']['ABSENT_FIELD']==x['selected'];print('GREEN_RECENT_SCOPE',r['cycles'],x['selected'],x['exact_identity_count'])
    # Two variants of the same ticker must not collapse; missing identity counted.
    db=connect([cycle([outcome(1)]),cycle([outcome(1,ccy='USD_MEP')]),cycle([outcome(1,identity=False)]),cycle([outcome()],s=O,t=U)])
    r=run(db,new);validate(r);x=r['releases'][0]['families']['ACCIONES'];assert (r['cycles'],r['current_cycles'],r['other_release_cycles'],x['selected'],x['exact_identity_count'],x['identity_unverified'])==(4,3,1,3,2,1);assert r['latest_eligible']['total']==300;print('GREEN_EXACT_IDENTITY_AND_RELEASE')
    # Malformed inputs retain prior good aggregates and explicit failure codes.
    db=connect([cycle([outcome()],planned={'ACCIONES':2}),cycle([outcome(f='FUTUROS')]),cycle([outcome(i) for i in range(129)]),cycle([outcome(),outcome()]),cycle([outcome()])]);r=run(db,new);validate(r)
    assert r['status']=='NO_VERIFICADO' and r['current_cycles']==1 and r['unverified_cycles']==4,r
    assert r['unverified_reasons']=={'SCANNER_PLAN_OUTCOME_COUNT_MISMATCH':1,'SCANNER_FAMILY_UNSUPPORTED':1,'SCANNER_OUTCOME_ROW_BUDGET':1,'SCANNER_DUPLICATE_REQUEST':1};print('GREEN_TYPED_PARTIAL')
    # Deadline is a named partial condition, not an assertion.
    r=run(db,new,seconds=-1);assert r['status']=='NO_VERIFICADO' and r['partial_reason']=='SCANNER_READ_DEADLINE';print('GREEN_DEADLINE')
    # Empty current scope is not evidence of zero selected.
    db=connect([cycle([outcome()],s=O,t=U)]);r=run(db,new);assert r['status']=='NO_VERIFICADO' and r['other_release_cycles']==1 and not r['releases'];print('GREEN_NO_CURRENT')
    # Query only verification throughout test, no broker calls or writes after setup.
    assert db.execute('PRAGMA query_only').fetchone()[0]==1
    print('PASS 5 focused cases')
if __name__=='__main__':main()

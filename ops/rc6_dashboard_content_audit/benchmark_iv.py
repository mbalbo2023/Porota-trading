"""Isolated synthetic benchmark: no network, database, or orders."""
from __future__ import annotations
import itertools, json, math, statistics, subprocess, sys, time, types
from pathlib import Path
from importlib.metadata import version
from scipy.special import ndtr
from scipy.optimize import brentq

ROOT=Path(__file__).resolve().parent.parent/'repo_rc6'
def load(ref):
    source=subprocess.check_output(['git','-C',str(ROOT),'show',ref+':as_greeks_engine.py'],text=True)
    name='synthetic_iv_'+ref.replace('~','_')
    module=types.ModuleType(name)
    sys.modules[name]=module
    exec(compile(source,str(ROOT/'as_greeks_engine.py'),'exec'),module.__dict__)
    return module

def independent_price(S,K,T,r,sigma,es_call):
    d1=(math.log(S/K)+(r+.5*sigma*sigma)*T)/(sigma*math.sqrt(T))
    d2=d1-sigma*math.sqrt(T)
    if es_call:
        return S*float(ndtr(d1))-K*math.exp(-r*T)*float(ndtr(d2))
    return K*math.exp(-r*T)*float(ndtr(-d2))-S*float(ndtr(-d1))

def cases():
    for K,T,r,sigma,call in itertools.product(
        (60,90,100,110,140), (1/365,30/365,.5,1), (0,.29),
        (.005,.05,.2,.8,3.,8.), (True,False)):
        S=100
        p=independent_price(S,K,T,r,sigma,call)
        discount=K*math.exp(-r*T)
        lo=max(S-discount,0.) if call else max(discount-S,0.)
        hi=S if call else discount
        # Exclude prices with unidentified roots at the resolution of the input.
        if not lo < p < hi: continue
        yield (p,S,K,T,r,call,sigma,lo,hi)
def oracle(p,S,K,T,r,call):
    return brentq(lambda sigma: independent_price(S,K,T,r,sigma,call)-p,1e-12,32)
def summarize(name,func,grid):
    rows=[]
    for p,S,K,T,r,call,sigma,lo,hi in grid:
        start=time.perf_counter_ns()
        try: result=func(p,S,K,T,r,call)
        except (ArithmeticError,ValueError,TypeError): result=None
        elapsed=time.perf_counter_ns()-start
        price_err=None if result is None or not math.isfinite(result) or result<=0 else abs(independent_price(S,K,T,r,result,call)-p)/p
        rows.append(dict(p=p,S=S,K=K,T=T,r=r,call=call,sigma=sigma,solved=result,relative_price_error=price_err,ns=elapsed,degenerate_relative_time_value=(p-lo)/hi<1e-12))
    measurable=[x for x in rows if not x['degenerate_relative_time_value']]
    invalid=[x for x in measurable if x['relative_price_error'] is None or x['relative_price_error']>1e-6]
    return dict(method=name, n=len(rows), nondegenerate=len(measurable), returned=sum(x['solved'] is not None for x in rows), errors_reprice_rel_1e_6=sum(x['relative_price_error'] is None or x['relative_price_error']>1e-6 for x in rows), nondegenerate_errors=len(invalid), examples=invalid[:5], median_us=statistics.median(x['ns'] for x in rows)/1000, p95_us=sorted(x['ns'] for x in rows)[math.ceil(.95*len(rows))-1]/1000, max_relative_reprice_error=max(x['relative_price_error'] for x in rows if x['relative_price_error'] is not None))
def main():
    before=load('83012fb'); after=load('HEAD')
    grid=list(cases())
    improved=load('HEAD'); improved._norm_cdf=lambda x: .5*math.erfc(-x/math.sqrt(2.0))
    rows=[summarize('before #306',before.volatilidad_implicita,grid),summarize('after #307',after.volatilidad_implicita,grid),summarize('after #307 + erfc native CDF',improved.volatilidad_implicita,grid),summarize('scipy brentq (independent price)',oracle,grid)]
    print(json.dumps(dict(scope='SYNTHETIC_ONLY_NOT_MARKET_OR_PNL',py=sys.version.split()[0],numpy=version('numpy'),scipy=version('scipy'),grid_total=5*4*2*6*2,results=rows),indent=2,allow_nan=False))
if __name__=='__main__': main()

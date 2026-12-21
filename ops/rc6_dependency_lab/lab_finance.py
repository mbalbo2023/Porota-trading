"""Only generated fixtures. No repo market code, DB, providers or real trades."""
import importlib.metadata as md
import json
import math
import resource
import statistics
import sys
import time
from decimal import Decimal
from pathlib import Path

def price_reference(S,K,T,r,sigma,call=True):
    cdf=lambda x: .5*math.erfc(-x/math.sqrt(2.))
    d1=(math.log(S/K)+(r+.5*sigma*sigma)*T)/(sigma*math.sqrt(T))
    d2=d1-sigma*math.sqrt(T)
    return (S*cdf(d1)-K*math.exp(-r*T)*cdf(d2)) if call else (K*math.exp(-r*T)*cdf(-d2)-S*cdf(-d1))

def synthetic_returns(n=350,seed=20261221):
    import numpy as np
    rng=np.random.default_rng(seed)
    noise=rng.normal(size=n)
    # Fixed generator parameters are simulation fixtures, never market/risk policy.
    omega,alpha,beta=.02,.08,.90
    variance=np.empty(n); values=np.empty(n)
    variance[0]=omega/(1-alpha-beta)
    for t in range(n):
        if t: variance[t]=omega+alpha*values[t-1]**2+beta*variance[t-1]
        values[t]=math.sqrt(variance[t])*noise[t]
    return values

def quantlib_checks():
    import QuantLib as ql
    now=ql.Date(1,1,2026); expiry=ql.Date(1,1,2027)
    ql.Settings.instance().evaluationDate=now
    dc=ql.Actual365Fixed()
    curve=ql.YieldTermStructureHandle(ql.FlatForward(now,.05,dc,ql.Continuous,ql.Annual))
    bond=ql.ZeroCouponBond(0,ql.NullCalendar(),100.,expiry,ql.Unadjusted,100.,now)
    bond.setPricingEngine(ql.DiscountingBondEngine(curve))
    expected=100*math.exp(-.05)
    actual=bond.NPV()
    assert math.isclose(actual,expected,rel_tol=1e-10,abs_tol=0.0)
    dividend=ql.YieldTermStructureHandle(ql.FlatForward(now,0.,dc))
    spot=ql.QuoteHandle(ql.SimpleQuote(100.))
    volatility=ql.BlackVolTermStructureHandle(ql.BlackConstantVol(now,ql.NullCalendar(),.2,dc))
    process=ql.BlackScholesMertonProcess(spot,dividend,curve,volatility)
    call=ql.VanillaOption(ql.PlainVanillaPayoff(ql.Option.Call,100.),ql.EuropeanExercise(expiry))
    call.setPricingEngine(ql.AnalyticEuropeanEngine(process))
    reference=price_reference(100,100,1,.05,.2,True)
    assert math.isclose(call.NPV(),reference,rel_tol=1e-10,abs_tol=0.0)
    # Exercise policy comparison for an explicitly synthetic American put.
    deep_spot=ql.QuoteHandle(ql.SimpleQuote(80.))
    deep_process=ql.BlackScholesMertonProcess(deep_spot,dividend,curve,volatility)
    payoff=ql.PlainVanillaPayoff(ql.Option.Put,100.)
    european=ql.VanillaOption(payoff,ql.EuropeanExercise(expiry))
    european.setPricingEngine(ql.AnalyticEuropeanEngine(deep_process))
    american=ql.VanillaOption(payoff,ql.AmericanExercise(now,expiry))
    american.setPricingEngine(ql.BinomialVanillaEngine(deep_process,"crr",801))
    assert american.NPV()>=max(20.,european.NPV())
    return {"bond_abs_error":abs(actual-expected),"european_call_abs_error":abs(call.NPV()-reference),
            "american_put_premium_over_european":american.NPV()-european.NPV(),
            "scope":"SYNTHETIC_TERMS_NOT_BYMA_CONTRACT"}

def vollib_checks():
    from vollib.black_scholes import black_scholes
    from vollib.black_scholes.implied_volatility import implied_volatility
    worst=0.; n=0
    for S,K,T,r,sigma in ((100,100,1,.05,.2),(100,140,30/365,0,.2),(100,100,.5,0,.005),(100,100,.01,0,8.)):
        for flag in ("c","p"):
            p=price_reference(S,K,T,r,sigma,flag=="c")
            low=max(S-K*math.exp(-r*T),0.) if flag=="c" else max(K*math.exp(-r*T)-S,0.)
            upper=S if flag=="c" else K*math.exp(-r*T)
            if not low<p<upper: continue
            iv=implied_volatility(p,S,K,T,r,flag)
            repriced=price_reference(S,K,T,r,iv,flag=="c")
            model=black_scholes(flag,S,K,T,r,sigma)
            err=max(abs(repriced-p)/p,abs(model-p)/p)
            assert math.isfinite(iv) and iv>0 and err<=1e-6
            worst=max(worst,err);n+=1
    assert n>0
    return {"n":n,"max_relative_reprice_error":worst,"scope":"EUROPEAN_SYNTHETIC_ONLY"}

def arch_checks():
    import numpy as np
    from arch import arch_model
    values=synthetic_returns()
    split=300
    train=values[:split]
    model=arch_model(train,mean="Zero",vol="GARCH",p=1,q=1,rescale=False)
    result=model.fit(disp="off",update_freq=0)
    assert result.convergence_flag==0 and np.all(np.isfinite(result.params))
    constant=float(np.var(train))
    actual=[]; forecasts=[]
    for i in range(split,len(values)):
        # Fix parameters on training prefix, update state using observations
        # strictly before target i. Future cannot enter the forecast call.
        updated=arch_model(values[:i],mean="Zero",vol="GARCH",p=1,q=1,rescale=False).fix(result.params)
        forecast=float(updated.forecast(horizon=1,reindex=False).variance.iloc[-1,0])
        assert math.isfinite(forecast) and forecast>0
        actual.append(float(values[i]**2));forecasts.append(forecast)
    mse=lambda a,b: statistics.mean((x-y)**2 for x,y in zip(a,b))
    return {"train":split,"holdout":len(actual),"garch_mse":mse(actual,forecasts),
            "constant_variance_mse":mse(actual,[constant]*len(actual)),"scope":"WALK_FORWARD_GENERATED_RETURNS_NO_PNL"}

def measured(fn):
    start=time.perf_counter_ns()
    result=fn()
    result["wall_ms"]=(time.perf_counter_ns()-start)/1e6
    return result

def main():
    result={"scope":"SYNTHETIC_FIXTURES_ONLY_NEVER_RUNTIME_AUTHORITY",
            "python":sys.version.split()[0],"versions":{p:md.version(p) for p in
              ("numpy","pandas","scipy","scikit-learn","QuantLib","vollib","arch")},
            "quantlib":measured(quantlib_checks),"vollib":measured(vollib_checks),"arch":measured(arch_checks),
            "process_peak_rss_kb":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))

if __name__=="__main__": main()

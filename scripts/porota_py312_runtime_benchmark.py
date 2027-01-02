#!/usr/bin/env python3
"""Isolated repeat of the qualified V3 parity vector on the exact release image."""
from __future__ import annotations
import hashlib, json, math, resource, statistics, sys, time
from pathlib import Path
import importlib.metadata
from types import SimpleNamespace
from scripts.rc6_ci_sdk_partition import _sdk_scope_check, SDKDenyFinder


def _require(condition, message=None):
    """Keep parity checks and their workload active under Python optimization."""
    if not condition:
        if message is None:
            raise AssertionError()
        raise AssertionError(message)

def iol_native_vector():
    """Synthetic native IOL quote and depth parser; no constructor or wire."""
    from iol_rest_readonly_rc6 import IOLRestReadOnly, IOLRestError
    identity = ("GGAL", "BCBA", "24HS")
    stamp = "2026-11-24T13:00:00+00:00"
    quote = {"symbol": identity[0], "market": identity[1], "settlement_term": identity[2],
             "last_updated": stamp, "prices": {"current": 101.0},
             "change": {"percent": 1.5}, "volume": {"amount": 30000}, "currency": "ARS"}
    depth = {"symbol": identity[0], "market": identity[1], "settlement_term": identity[2],
             "last_updated": stamp, "currency": "ARS",
             "bids": [{"price": 100.9, "size": 20}], "asks": [{"price": 101.1, "size": 15}]}
    calls = []
    def read(kind, *key):
        _require(key == identity)
        calls.append(kind)
        return {"quote": quote, "depth": depth}[kind]
    fixture = SimpleNamespace(read_market_data=read)
    fixture._quote_depth = lambda *args: IOLRestReadOnly._quote_depth(fixture, *args)
    matched = IOLRestReadOnly._quote(fixture, *identity)
    _require(matched == {"last": 101.0, "variation_pct": 1.5, "cash_volume": 30000,
                       "provider_observed_at": stamp, "currency": "ARS",
                       "provider_book_at": stamp, "bid": 100.9, "bid_size": 20,
                       "ask": 101.1, "ask_size": 15})
    _require(calls == ["quote", "depth"])
    depth["currency"] = "USD"
    _require(not {"bid", "ask", "bid_size", "ask_size"} & IOLRestReadOnly._quote(fixture, *identity).keys())
    quote["symbol"] = "OTHER"
    try:
        IOLRestReadOnly._quote(fixture, *identity)
    except IOLRestError as error:
        _require(str(error) == "IOL_REST_QUOTE_IDENTITY_UNVERIFIED")
    else:
        raise AssertionError("IOL_NATIVE_QUOTE_IDENTITY_MISMATCH_ACCEPTED")
    _require(calls == ["quote", "depth", "quote", "depth", "quote"])
    return {"scope": "OFFHOST_SYNTHETIC_NATIVE_IOL", "cases": 3,
            "result_sha256": hashlib.sha256(json.dumps(matched, sort_keys=True,
                              separators=(",", ":")).encode()).hexdigest(),
            "identity_mismatch_rejected": True, "currency_mismatch_depth_rejected": True}


# Artifact 17481764120 qualified a *binary snapshot* codec on these values.
# The current native module is a sizing predicate only; the stdlib canonical
# ASCII JSON bytes are the content authority (no snapshot codec restoration).
# This separately versioned contract pins the present representation. The
# historical fixture and its qualification digest remain unchanged.
CANONICAL_NATIVE_DOMAIN = "STDLIB_CANONICAL_ASCII_SHA256_V1"
CANONICAL_NATIVE_DIGESTS = (
    "9b7c9f71c4b2b2453448c64a1ff320a4948f30b4befcb26ccd7b527d0ad8c67c",
    "d64f397b7efb31c6144c8404d9fb2319c0afcd7d9642718e6f20b9d44c4895ff",
    "7d788ab5d1b606041febe130953ae7daafe05ca38538dec4faf898b4238d3474",
    "49a64717d5d4cb19952e6eac2946415cf6879adacf9908e7d872332d32c6e684",
)
CANONICAL_NATIVE_SHA256 = "ec230b5bb514041eb5e4dc3e3bccb431fba1f026656ceb9045fb541100d47002"


def canonical_native_inputs():
    """A fresh instance of each of the four qualified synthetic JSON values."""
    return [{"actual":1},{"a":"ññ","b":[-10**100,0.0,1.25,True,None,"😀"]},{"nested":[{"x":"same","y":"same"}]*10},[1,2]]


def canonical_native_vector():
    from rc6_json_codec import _native_json_bound as n, FrozenJSONDict, _small_json_tree_python, canonical_ascii_chunks
    _require(n is not None, "NATIVE_FALLBACK_FORBIDDEN")
    native=[]
    for value in canonical_native_inputs():
        _require(n.is_small(value,FrozenJSONDict) == _small_json_tree_python(value))
        encoded=b"".join(canonical_ascii_chunks(value))
        _require(encoded == json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False,default=str).encode("ascii"))
        native.append(hashlib.sha256(encoded).hexdigest())
    return native


def exercise(*, archive_sdk=False):
    import numpy as np
    import pandas as pd
    import scipy
    from scipy.special import ndtr
    import sklearn
    import ta
    import chromadb
    import fastapi
    import pydantic
    import uvicorn
    import requests
    import websocket
    import tokenizers
    import onnxruntime
    import sqlite3
    import msgpack
    if archive_sdk:
        from signalrcore.protocol.messagepack_protocol import MessagePackHubProtocol
        from ppi_client.ppi import PPI
        _require(MessagePackHubProtocol is not None and PPI is not None)
    import d_economics as economics
    from sklearn.ensemble import IsolationForest
    import e_technical_engine as tech
    import q_backtest as backtest
    msgpack_backend=msgpack.Packer.__module__
    _require(msgpack_backend in {"msgpack._cmsgpack","msgpack.fallback"})
    # No connection, login, provider calls, or client constructor.
    sample={"instrument":"AAPL","book":[[10.2,2],[10.3,5]],"value":None,"nested":{"x":True}}
    wire=msgpack.packb(sample,use_bin_type=True)
    _require(msgpack.unpackb(wire,raw=False)==sample)
    broker_wire=hashlib.sha256(wire).hexdigest()
    # Fixed isolated workload for actual technical indicators and AIOps
    # output, not merely library import.
    training=np.array([[100+i%13,150+i%7,0.2+(i%5)*0.01] for i in range(100)],dtype=float)
    forest=IsolationForest(contamination=0.1,random_state=42,n_jobs=1).fit(training)
    aiops_labels=forest.predict(np.array([[100,150,0.21],[300,650,3.2],[111,156,.23]])).tolist()

    from ta.momentum import RSIIndicator
    from ta.trend import EMAIndicator
    native=canonical_native_vector()
    f=lambda x:float(x).hex()
    def calc():
        finance=[]
        for family,currency in [(f,"ARS") for f in ("ACCIONES","CEDEARS","BONOS","LETRAS","OBLIGACIONES","ETFS","OPCIONES","FUTUROS")]+[("LETRAS","USD")]:
            cost=economics.calculate_trade_costs_fraction(0.25,family,currency=currency)
            pct=economics.calculate_trade_costs_pct(0.25,family,currency=currency)
            _require(abs(pct-cost*100)<1e-8)
            for gross in (-4,0,1,1.999,2,10):
                net=economics.calculate_net_return_pct(gross,spread_pct=0.25,asset_class=family,currency=currency)
                decision=economics.passes_hurdle(net,days_held_estimate=5,hurdle_monthly_pct=3.0)
                finance.append([family,currency,gross,f(cost),f(pct),f(net),decision["approved"],f(decision["hurdle_prorated_pct"])])
        for s in (90,95,99.9,100,101):
            finance.append(["position",s,economics.calculate_position_size(1_000_000,100.0,s,1.0)])
        _require(economics.passes_hurdle(float("inf"),1,3)["approved"] is False)
        series=pd.Series([(100_000+i*17+(i%13)*81)/1000 for i in range(2048)],dtype=float)
        ema=EMAIndicator(series,window=14).ema_indicator().iloc[-16:]
        rsi=RSIIndicator(series,window=14).rsi().iloc[-16:]
        res=[float(x) for x in list(ema)+list(rsi)+list(ndtr(np.linspace(-5,5,32)))+list(np.percentile(series,[5,25,50,75,95]))]
        # Compare actual app formulas on upward, downward, flat, alternating
        # and missing observations; score/flags exact and floats tolerant.
        flags=[]
        for case,values in [
          ("up",list(range(100,196))),("down",list(range(200,104,-1))),
          ("flat",[100]*96),("alternating",[100+(i%9) for i in range(96)]),
          ("missing",[100+i%11 if i not in (0,7,95) else float("nan") for i in range(96)])]:
            close=pd.Series(values,dtype=float)
            df=pd.DataFrame({"Close":close,"High":close+2,"Low":close-2})
            result=backtest._compute_daily_scores(df)
            _require(df.columns.tolist()==["Close","High","Low"])
            cols=("ema_fast","ema_slow","rsi","atr")
            for col in cols:
                for v in result[col]:
                    if pd.isna(v): flags.append([case,col,"nan"])
                    else: res.append(float(v))
            flags.append([case,result["trend_up"].astype(bool).tolist(),result["score_tech"].tolist()])
        return {"finance":finance,"numeric_values":res,"native":native,"broker_wire":broker_wire,"aiops_labels":aiops_labels,"technical_flags":flags}
    first=calc()
    encoded=lambda data:json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")).encode()
    wall=[];cpu=[]
    for _ in range(5):
        w=time.perf_counter();c=time.process_time()
        for i in range(20): _require(calc()==first)
        wall.append(time.perf_counter()-w);cpu.append(time.process_time()-c)
    return ({"status":"OFFHOST_SYNTHETIC_VECTOR_PASS","vector":first,
      "strict_finance_sha256":hashlib.sha256(encoded(first["finance"])).hexdigest(),
      "native_digest_domain":CANONICAL_NATIVE_DOMAIN,
      "native_sha256":hashlib.sha256(encoded(first["native"])).hexdigest(),
      "synthetic_numerical_sha256":hashlib.sha256(encoded(first["numeric_values"])).hexdigest(),
      "wall_median_20_iterations_seconds":statistics.median(wall),"cpu_median_20_iterations_seconds":statistics.median(cpu),
      "peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,"msgpack_backend":msgpack_backend,
      "sqlite":sqlite3.sqlite_version,"python":sys.version.split()[0],"numpy":np.__version__,"pandas":pd.__version__,
      "scipy":scipy.__version__,"sklearn":sklearn.__version__})

def verify_semantics(actual, expected, *, archive_sdk=False):
    """Release gate: version, protocol, ABI, and the frozen decision vector."""
    _require(actual["python"]=="3.12.16" and actual["msgpack_backend"]=="msgpack.fallback")
    for name,v in {"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0","pandas":"2.3.3",
                   "websocket-client":"1.0.0","msgpack":"1.0.2"}.items():
        _require(importlib.metadata.version(name)==v)
    if archive_sdk:
        for name, v in {"ppi-client":"1.3.0", "signalrcoreppi":"0.9.2","requests-toolbelt":"1.0.0"}.items():
            _require(importlib.metadata.version(name)==v)
    av,ev=actual["vector"],expected["vector"]
    _require(av["finance"]==ev["finance"], "PARITY_MISMATCH:finance")
    # Historical snapshot hashes have no byte-comparability with canonical
    # JSON. Both the ordered current values and their aggregate remain exact.
    _require(actual.get("native_digest_domain")==CANONICAL_NATIVE_DOMAIN, "PARITY_MISMATCH:native_domain")
    _require(type(av.get("native")) is list and tuple(av["native"])==CANONICAL_NATIVE_DIGESTS, "PARITY_MISMATCH:native")
    _require(actual.get("native_sha256")==CANONICAL_NATIVE_SHA256, "PARITY_MISMATCH:native_sha256")
    for k in ("broker_wire","aiops_labels","technical_flags"):
        _require(av[k]==ev[k], f"PARITY_MISMATCH:{k}")
    numbers=av["numeric_values"]; frozen=ev["numeric_values"]
    _require(len(numbers)==len(frozen))
    _require(all(math.isclose(x,y,abs_tol=1e-10,rel_tol=1e-12) for x,y in zip(numbers,frozen)))
    return max(abs(x-y) for x,y in zip(numbers,frozen))


def performance_diagnostic(actual, base):
    """Historical offhost timings are not a live or same-run comparator.

    Preserve the original thresholds as diagnostic indicators. A hosted
    runner's absolute CPU/wall time divided by a different runner's timing
    does not establish a release regression or a Droplet performance result.
    Live load is assessed separately by a bounded manual wheel-time audit.
    """
    limits={"cpu_median_20_iterations_seconds":1.25,
            "wall_median_20_iterations_seconds":1.5,"peak_rss_kib":1.15}
    valid=lambda n:type(n) in (int,float) and math.isfinite(n) and n>0
    if set(base)!=set(limits) or any(not valid(base.get(k)) or not valid(actual.get(k)) for k in limits):
        return {"performance_diagnostic":"NO_VERIFICADO","historical_thresholds":limits,
                "ratios_to_offhost_311":None,"runtime_performance":"NO_VERIFICADO"}
    ratios={k:actual[k]/base[k] for k in limits}
    exceeds=[k for k in limits if ratios[k]>limits[k]]
    return {"performance_diagnostic":"OUTSIDE_HISTORICAL_LIMITS" if exceeds else "WITHIN_HISTORICAL_LIMITS",
            "historical_thresholds":limits,"ratios_to_offhost_311":ratios,
            "historical_thresholds_exceeded":exceeds,"runtime_performance":"NO_VERIFICADO"}


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-sdk", action="store_true")
    archive_sdk = parser.parse_args().archive_sdk
    scope = "ARCHIVE_FIXTURES" if archive_sdk else "ACTIVE"
    _sdk_scope_check(scope)
    if not archive_sdk:
        sys.meta_path.insert(0, SDKDenyFinder())
    reference=json.loads((Path(__file__).resolve().parents[1]/"tests/fixtures/rc6_py312_parity.json").read_text())
    actual=exercise(archive_sdk=archive_sdk)
    delta=verify_semantics(actual,reference["modern"],archive_sdk=archive_sdk)
    iol_native = None if archive_sdk else iol_native_vector()
    _sdk_scope_check(scope)
    base=reference["baseline_resources"]
    receipt={"schema":("porota.python.archive-sdk-parity.v1" if archive_sdk else "porota.python.semantic-parity.v2"),
             "sdk_scope":("PINNED_OFFHOST_OVERLAY_ONLY" if archive_sdk else "SDK_ABSENT"),
             "status":"PASS","semantic_status":"PASS",
             "performance_scope":"OFFHOST_HISTORICAL_DIAGNOSTIC_ONLY","python":actual["python"],
             "numpy":actual["numpy"],"scipy":actual["scipy"],"sklearn":actual["sklearn"],
             "msgpack_backend":actual["msgpack_backend"],
             "native_digest_domain":actual["native_digest_domain"],
             "native_sha256":actual["native_sha256"],
             "numeric_max_abs_delta":delta,
             "resources":{k:actual.get(k) if type(actual.get(k)) in (int,float) and math.isfinite(actual[k]) else None for k in base},
             **performance_diagnostic(actual,base)}
    if iol_native is not None:
        receipt["iol_native_vector"] = iol_native
    print(json.dumps(receipt,sort_keys=True,allow_nan=False))

if __name__=="__main__": main()

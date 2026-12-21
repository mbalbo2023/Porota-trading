"""Read-only migration benchmark for explicitly local, authorized sanitized RC6 receipts.

No writes to source, no network, no broker. Only aggregate output. Inputs are
receipt ZIPs, not market-code execution; no counterfactual fills claimed.
"""
from __future__ import annotations
import collections
from datetime import datetime
from decimal import Decimal as D, localcontext
import hashlib
import importlib.metadata as md
import json
import math
from pathlib import Path
import resource
import statistics
import sys
import time
import tracemalloc
import zipfile
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import scipy
from sklearn.compose import ColumnTransformer
from sklearn.dummy import DummyClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder
from rc6_performance.metrics import trade_metrics

ROOT = Path(__file__).resolve().parents[2]
ART = ZoneInfo("America/Argentina/Buenos_Aires")
DAYS = ("2026-12-16", "2026-12-17", "2026-12-18")
FI = frozenset(("BONOS", "LETRAS", "OBLIGACIONES"))
SPOT = FI | frozenset(("ACCIONES", "CEDEARS"))
ZERO = D(0)
SOURCE_SHA = "6af4a539b8df53817db452694de5f6569f4e4c88"
TREE = "2fa2063cb50e7cb136d8e49cc9540fa6faea6943"
IMAGE = "sha256:5b35c2f96408c7c2ded91da4c5ab2729f1f63c9d2363a383b89a3082e9332087"


def need(cond, reason):
    if not cond:
        raise ValueError(reason)


def d(value):
    val = D(str(value))
    need(val.is_finite(), "NONFINITE_AMOUNT")
    return val


def stamp(value):
    dt = datetime.fromisoformat(value)
    need(dt.tzinfo is not None, "MISSING_SOURCE_CLOCK_ZONE")
    return dt


def day(value):
    return stamp(value).astimezone(ART).date().isoformat()


def read_receipts(root):
    with zipfile.ZipFile(root / "runtime-50716183673.zip") as z:
        receipt = json.loads(z.read("runtime.json"))
        paper = json.loads(z.read("reports/rc6_paper_retrospective_latest.json"))
        scalping = json.loads(z.read("reports/scalping_retrospective_latest.json"))
    need(receipt["source_sha"] == SOURCE_SHA and receipt["source_tree"] == TREE and
         receipt["image_id"] == IMAGE and receipt["real_orders_sent"] == 0,
         "RUNTIME_RECEIPT_SCOPE")
    need(paper["release_sha"] == SOURCE_SHA and
         paper["safety"]["native_real_orders_sent"] == 0 and scalping["real_orders_sent"] == 0,
         "REPORT_SCOPE")
    with zipfile.ZipFile(root / "reconcile-50718141586.zip") as z:
        reconciled = json.loads(z.read("fine_historical_rca_16_18.json"))
    need(reconciled["source_sha"] == SOURCE_SHA and reconciled["source_tree"] == TREE and
         reconciled["image_id"] == IMAGE and reconciled["baseline"]["all_ledger_days_match"] is True and
         reconciled["real_orders_sent"] == 0 and reconciled["read_only"] is True and
         reconciled["query_only"] is True, "RECONCILE_SCOPE")
    return paper, scalping, reconciled


def rows_from_paper(paper):
    rows = []
    seen = set()
    for op in paper["operations"]:
        if not op.get("closed_at") or day(op["closed_at"]) not in DAYS:
            continue
        ident, family, curr = op["paper_id"], op["asset_class"], op["currency"]
        need(ident not in seen and family in SPOT and curr == "ARS", "IDENTITY_OR_CURRENCY_SCOPE")
        seen.add(ident)
        multiplier = d(op["entry_assessment"]["recorded_economics"].get("cash_multiplier") or (
            1 if family in {"ACCIONES", "CEDEARS"} else 0))
        need(multiplier == (D(".01") if family in FI else D(1)), "UNEXPECTED_CONTRACT_MULTIPLIER")
        trades = op["fills"]
        sell_qty = buy_qty = sell_cash = buy_cash = fees = ZERO
        need(trades and all(f["paper_id"] == ident for f in trades), "FILL_LINKAGE_SCOPE")
        for fill in trades:
            qty, px, fee = d(fill["quantity"]), d(fill["price"]), d(fill["costs"])
            need(qty > 0 and px > 0 and fee >= 0, "INVALID_FILL_ARITHMETIC")
            need(stamp(fill["filled_at"]) <= stamp(op["closed_at"]), "FILL_AFTER_CLOSE")
            if fill["side"] == "BUY_SIMULATED":
                buy_qty += qty
                buy_cash += qty * px * multiplier
            elif fill["side"] == "SELL_SIMULATED":
                sell_qty += qty
                sell_cash += qty * px * multiplier
            else:
                raise ValueError("NONPAPER_FILL_SIDE")
            fees += fee
        gross, net = sell_cash - buy_cash, sell_cash - buy_cash - fees
        need(buy_qty == sell_qty == d(op["quantity"]) and d(op["remaining_quantity"]) == 0,
             "QUANTITY_RECONCILIATION")
        need(gross == d(op["gross_pnl"]) == d(op["realized_gross_pnl"]) and
             fees == d(op["entry_cost"]) + d(op["exit_cost"]) == d(op["realized_fees"]) == d(op["paid_fill_fees"]) and
             net == d(op["net_pnl"]) == d(op["realized_net_pnl"]), "FILL_LEDGER_RECONCILIATION")
        opened, closed = stamp(op["opened_at"]), stamp(op["closed_at"])
        need(opened <= closed, "CLOSE_BEFORE_OPEN")
        entry = op["entry_assessment"]
        rows.append({
            "paper_id": ident, "family": family, "currency": curr, "day": day(op["closed_at"]),
            "opened_at": opened, "closed_at": closed, "capture_after_admission": (
                stamp(entry["captured_at"]) > stamp(entry["admission_at"])) if entry.get("captured_at") and entry.get("admission_at") else None,
            "gross": gross, "fees": fees, "net": net, "filled": len(trades),
            "raw": {"paper_id": ident, "closed_at": op["closed_at"], "entry_price": op["entry_price"],
                    "entry_cost": op["entry_cost"], "exit_cost": op["exit_cost"], "quantity": op["quantity"],
                    "gross_pnl": op["gross_pnl"], "net_pnl": op["net_pnl"],
                    "contract_cash_multiplier": str(multiplier),
                    "close_reason": op["exit_assessment"].get("ledger_close_reason", "NO_VERIFICADO")},
        })
    need(rows, "EMPTY_HISTORICAL_SAMPLE")
    return rows


KEYS = ["day", "family", "currency"]
MONEY = ["gross", "fees", "net"]


def decimal_group(rows):
    out = {}
    for row in rows:
        key = tuple(row[k] for k in KEYS)
        if key not in out:
            out[key] = [0, 0, ZERO, ZERO, ZERO]
        vals = out[key]
        vals[0] += 1
        vals[1] += row["net"] > 0
        for i, field in enumerate(MONEY, 2):
            vals[i] += row[field]
    return {k: tuple(v) for k, v in out.items()}


def exact_scale(rows):
    places = max(max(0, -row[k].as_tuple().exponent) for row in rows for k in MONEY)
    quantum = D(1).scaleb(-places)
    # Preserve exact fixed point; bound sum absolute terms across ANY grouping
    # to guarantee no signed int64 overflow even before grouping.
    with localcontext() as ctx:
        ctx.prec = max(50, places + 40)
        columns = {k: [int(row[k] * D(10)**places) for row in rows] for k in MONEY}
        for k in MONEY:
            need(all(D(v)*quantum == row[k] for v,row in zip(columns[k],rows)), "INEXACT_FIXED_POINT")
            need(sum(abs(v) for v in columns[k]) <= np.iinfo(np.int64).max, "FIXED_POINT_OVERFLOW_RISK")
    return quantum, columns


def pandas_group(rows, *, mode):
    arr = {k: [row[k] for row in rows] for k in KEYS}
    arr["n"] = np.ones(len(rows), dtype=np.int64)
    arr["wins"] = [row["net"] > 0 for row in rows]  # exact label, not float-derived
    quantum = None
    if mode == "int64":
        quantum, columns = exact_scale(rows)
        arr.update({k: np.asarray(v, dtype=np.int64) for k,v in columns.items()})
    elif mode == "float64":
        arr.update({k: [float(row[k]) for row in rows] for k in MONEY})
    elif mode == "decimal_object":
        arr.update({k: [row[k] for row in rows] for k in MONEY})
    else:
        raise ValueError("UNSUPPORTED_BENCHMARK_MODE")
    # No copying implicit dtype='object' assumptions; explicit aggregations
    # work across pandas 2.x/3.x.
    groups = pd.DataFrame(arr).groupby(KEYS, sort=True)[["n", "wins", *MONEY]].sum()
    out = {}
    for key, record in groups.iterrows():
        values = [record[k] for k in MONEY]
        if mode == "int64":
            # row dtype all integers: never .to_numpy(float) / allow overflow.
            values = [D(int(v))*quantum for v in values]
        elif mode == "float64":
            values = [D.from_float(float(v)) for v in values]
        else:
            values = [d(v) for v in values]
        out[tuple(key)] = (int(record["n"]), int(record["wins"]), *values)
    return out


def compare_group(expected, observed, quantum):
    need(expected.keys() == observed.keys(), "GROUP_IDENTITIES_MISMATCH")
    counts = exact = quantum_match = 0
    err = ZERO
    for key in expected:
        x, y = expected[key], observed[key]
        counts += int(x[:2] == y[:2])
        exact += int(x == y)
        quantum_match += int(x[:2] == y[:2] and all(a == b.quantize(quantum) for a,b in zip(x[2:],y[2:])))
        err = max(err, *(abs(a-b) for a,b in zip(x[2:],y[2:])))
    return {"groups": len(expected), "exact_counts": counts, "exact_all_fields": exact,
            "at_recorded_quantum_all_fields": quantum_match,
            "max_abs_money_error": str(err), "quantum_for_comparison": str(quantum)}


def measured(func, rounds=31):
    # Timing includes conversion/grouping but not ZIP or package import.
    func()
    elapsed = []
    for _ in range(rounds):
        started = time.perf_counter_ns()
        func()
        elapsed.append(time.perf_counter_ns() - started)
    tracemalloc.start()
    func()
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"iterations": rounds, "median_ms": round(statistics.median(elapsed)/1e6, 6),
            "p95_ms": round(sorted(elapsed)[math.ceil(.95*rounds)-1]/1e6, 6),
            "tracemalloc_peak_bytes": peak}


def recon_summary(rows, rec):
    summary, perday = {}, {}
    for dt in DAYS:
        subset=[r for r in rows if r["day"] == dt]
        actual = {"n":len(subset), "fills":sum(r["filled"] for r in subset),
                  "wins":sum(r["net"] > 0 for r in subset),
                  "net":str(sum((r["net"] for r in subset),ZERO)),
                  "fees":str(sum((r["fees"] for r in subset),ZERO))}
        target = next(x["ledger"]["census"] for x in rec["days"] if x["session_date_art"]==dt)
        need(actual["n"]==target["closed"] and actual["fills"]==target["fills"] and actual["wins"]==target["wins"]
             and d(actual["net"]) == d(target["net"]) and d(actual["fees"]) == d(target["fees"]),
             "INDEPENDENT_HISTORICAL_RECONCILIATION_FAILED")
        perday[dt]=actual
    summary["dates"] = perday
    summary["count"] = len(rows)
    summary["fills"] = sum(r["filled"] for r in rows)
    summary["total_net"] = str(sum((r["net"] for r in rows),ZERO))
    summary["total_cost"] = str(sum((r["fees"] for r in rows),ZERO))
    summary["currency"] = "ARS"
    return summary


def compare_native_metrics(rows):
    metrics = trade_metrics([x["raw"] for x in rows])
    order = sorted(rows,key=lambda x:(x["closed_at"],x["paper_id"]))
    quantum, columns = exact_scale(order)
    ints = np.asarray(columns["net"],dtype=np.int64)
    equity = np.concatenate(([np.int64(0)], np.cumsum(ints)))
    trough = int(np.min(equity - np.maximum.accumulate(equity)))
    # Any equity and drawdown difference bounded by SUM(abs(net)).
    need(D(trough)*quantum == metrics["realized_trade_drawdown"], "FIXEDPOINT_DRAWDOWN_DIVERGENCE")
    return {"n":metrics["n"],"wins":metrics["wins"],"win_rate":metrics["win_rate"],
            "native_net":str(metrics["net"]),"native_costs":str(metrics["costs"]),
            "native_trade_drawdown":str(metrics["realized_trade_drawdown"]),
            "int64_trade_drawdown_equal":True,"score_auc":"NOT_MEASURED_NO_NATIVE_SCORE_INPUT"}


def scalp_compare(scalping):
    relevant = [c for c in scalping["candidate_records"] if c["day"] in DAYS]
    pairs = [c["cost_comparison"] for c in relevant if c.get("cost_comparison") is not None]
    reference=[]
    for pair in pairs:
        need(pair["scope"]=="RECORDED_CANDIDATE_VISIBLE_LOT" and pair["realized_pnl"] is None
             and pair["actual_fill_attribution"] == "NOT_ASSESSED", "SCALP_SCOPE")
        observed=d(pair["observed_range_fraction"])
        full=d(pair["full_required_move_fraction"])
        intra=d(pair["intraday_required_move_fraction"])
        need(d(pair["full_fees"])-d(pair["intraday_fees"])==d(pair["modeled_rebate"]), "SCALP_FEE_MISMATCH")
        expected=(observed>full, observed>intra, intra<observed<=full)
        need(expected==(pair["full_range_above_cost"],pair["intraday_range_above_cost"],pair["rebate_changes_range_screen"]),
             "SCALP_BOOLEAN_RECONCILIATION")
        reference.append((observed,full,intra,expected))
    def py():
        return [(x>y,x>z,z<x<=y) for x,y,z,_ in reference]
    def vector():
        a=np.array([(float(x),float(y),float(z)) for x,y,z,_ in reference])
        return np.column_stack((a[:,0]>a[:,1], a[:,0]>a[:,2], (a[:,0]>a[:,2])&(a[:,0]<=a[:,1])))
    ref=np.asarray(py(),dtype=bool)
    actual=vector()
    return {"candidate_rows":len(relevant),"comparable":len(pairs),"not_comparable":len(relevant)-len(pairs),
            "native_decimal_check":len(pairs), "numpy_float_exact_flag_rows":int(np.sum(np.all(ref==actual,axis=1))),
            "above_full_modeled_cost":int(np.sum(ref[:,0])),
            "above_reduced_modeled_cost":int(np.sum(ref[:,1])),
            "rebate_changes_modeled_screen":int(np.sum(ref[:,2])),
            "scope":"RECORDED_RANGE_VS_COST_NOT_FILL_FORECAST",
            "decimal_benchmark":measured(py),"numpy_float_benchmark":measured(vector)}


def walk_forward(rows):
    # An intentionally minimal benchmark of migration APIs only. Train each
    # day on closed positions strictly before target day starts. Inputs are
    # family/category known before an opening, no delayed economic receipts.
    predictions=[]
    for target_day in DAYS[1:]:
        start=stamp(target_day+"T00:00:00-03:00")
        train=[r for r in rows if r["closed_at"]<start]
        test=[r for r in rows if r["day"]==target_day and r["opened_at"]>=start]
        X=pd.DataFrame({"family":[r["family"] for r in train]})
        y=np.asarray([r["net"]>0 for r in train])
        Xt=pd.DataFrame({"family":[r["family"] for r in test]})
        yt=np.asarray([r["net"]>0 for r in test])
        need(len(set(y))==2 and test,"WALK_FORWARD_CLASS_COVERAGE")
        dummy=DummyClassifier(strategy="prior")
        model=make_pipeline(OneHotEncoder(handle_unknown="ignore"),LogisticRegression(random_state=0))
        a=dummy.fit(X,y).predict_proba(Xt)[:,1]
        b=model.fit(X,y).predict_proba(Xt)[:,1]
        predictions.append({"test_date":target_day,"train_rows":len(train),"train_wins":int(y.sum()),
                            "test_rows":len(test),"test_wins":int(yt.sum()),"dummy_brier":float(brier_score_loss(yt,a)),
                            "family_logistic_brier":float(brier_score_loss(yt,b)),
                            "dummy_log_loss":float(log_loss(yt,a,labels=[False,True])),
                            "family_logistic_log_loss":float(log_loss(yt,b,labels=[False,True]))})
    return {"folds":predictions,"scope":"CLOSED_PAPER_SELECTED_COHORT_EXPLORATORY_ONLY",
            "excluded_entry_economics_capture_after_admission": sum(x["capture_after_admission"] is True for x in rows),
            "causal_training":"closed strictly before target session 00:00 ART; no future inputs",
            "not_pnl_forecast":"3 sessions 3 wins, insufficient out-of-sample market universe; no entry authority"}


def metadata():
    versions = {}
    for pkg in ("numpy","pandas","scipy","scikit-learn","ta","ppi-client","websocket-client","signalrcoreppi",
                "requests","chromadb","langgraph","quantlib","vollib","arch","statsmodels","polars","duckdb","pyarrow"):
        try:
            dist=md.distribution(pkg)
            versions[pkg]={"version":dist.version,"requires_python":dist.metadata.get("Requires-Python")}
        except md.PackageNotFoundError:
            versions[pkg]={"state":"NOT_INSTALLED_LOCAL"}
    return {"python":sys.version.split()[0],"packages":versions}


def main():
    paper,scalping,rec=read_receipts(ROOT)
    rows=rows_from_paper(paper)
    summary=recon_summary(rows,rec)
    base=decimal_group(rows)
    quantum,_=exact_scale(rows)
    variants={"stdlib_decimal":lambda:decimal_group(rows),
              **{"pandas_"+mode:(lambda mode=mode:pandas_group(rows,mode=mode)) for mode in
                 ("decimal_object","int64","float64")}}
    bench={}
    for name,func in variants.items():
        observed=func()
        cmp=compare_group(base,observed,quantum)
        if name!="pandas_float64":
            need(cmp["exact_all_fields"]==cmp["groups"], "EXACT_AGGREGATION_DIVERGENCE")
        bench[name]={"comparison":cmp,"benchmark":measured(func)}
    # Import process cost is captured by an OS RSS peak, distinct from each
    # local tracemalloc call (native arrays/BLAS not fully accounted by tracemalloc).
    result={"scope":"LOCAL_AUTHORIZED_RECEIPTS_ONLY_NO_NETWORK_NO_BROKER_NO_NEW_TRADES",
            "input_sha256":{f:hashlib.sha256((ROOT/f).read_bytes()).hexdigest() for f in
                            ("runtime-50716183673.zip","reconcile-50718141586.zip")},
            "environment":metadata(),"historical_reconciliation":summary,"aggregations":bench,
            "native_metric_comparison":compare_native_metrics(rows),"scalping_recheck":scalp_compare(scalping),
            "migration_api_walk_forward":walk_forward(rows),
            "process_peak_rss_kb":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    print(json.dumps(result,sort_keys=True,indent=2,allow_nan=False))


if __name__ == "__main__":
    main()

"""Offline capacity-only replay of candidate guard across historical factual cut ranges.
No full strategy or alternative trade simulation. Inputs hash-pinned; 10 is a
historical observed cap on 16 Dec, a same-cap scenario only on 17 and 18.
"""
import argparse, collections, hashlib, json
from pathlib import Path
from de_concurrent_risk_capacity_hf6 import emergency_position_guard, derive_emergency_position_cap

p=argparse.ArgumentParser(); p.add_argument('input'); p.add_argument('sha256'); p.add_argument('--source-tree',required=True); a=p.parse_args()
raw=Path(a.input).read_bytes()
assert hashlib.sha256(raw).hexdigest()==a.sha256, 'INPUT_MISMATCH'
report=json.loads(raw); assert report['new_orders_generated'] is False and report['broker_calls'] is False
assert len(report['days'])==3
cap,source=derive_emergency_position_cap(soft_stop_pct='2',risk_per_trade_fraction='0.002',configured='AUTO')
assert cap==10
results=[]
for d in report['days']:
    r=d['independent_runtime_receipt'] if 'independent_runtime_receipt' in d else d
    s=r['slot_estimates']; sums=collections.Counter()
    for cut,n in s['all_slot_ranges'].items():
        lo,hi=map(int,cut.split(':'))
        assert 0<=lo<=hi and n>0
        verdict_lo=emergency_position_guard(lo,emergency_cap=cap);verdict_hi=emergency_position_guard(hi,emergency_cap=cap)
        sums['boundary_uncertain' if verdict_lo!=verdict_hi else 'would_fail_capacity_only' if verdict_hi else 'would_pass_capacity_only']+=n
    assert dict(sums)==s['conditional_cap_10_at_buy_intents']
    assert sum(sums.values())==s['buy_count']
    results.append({'session':d['session_date_art'],'factual_intents':s['buy_count'],'guard_verdicts':dict(sums),'configured_cap_PIT_verified':d['session_date_art']=='2026-12-16','new_fills':None,'candidate_pnl':None})
print(json.dumps({'state':'CANDIDATE_CAPACITY_GUARD_VERIFIED_OFFHOST_ONLY','candidate_tree':a.source_tree,'source_input_sha256':a.sha256,'scenario_cap':cap,'cap_source':source,'guard_module_sha256':hashlib.sha256(Path(__import__('de_concurrent_risk_capacity_hf6').__file__).read_bytes()).hexdigest(),'real_routes_used':[],'results':results},indent=2))

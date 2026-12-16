"""Decision-by-decision risk and fee sensitivity. No calendar, admission or settlement override.

Execute with the exact bound checkout on PYTHONPATH, the receipt and its Action SHA256.
The size scenarios are conditional replacements of one admitted lot at a time.
They do not activate blocked entries, aggregate overlapping paths, or certify future liquidity.
"""
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal as D
import json
from pathlib import Path
from subprocess import check_output
import sys

import rc6_performance.costs as costs
from rc6_shadow_runtime.debt_execution import MAX_QUANTITY, MAX_CASH_ARS
from deuda_20261216 import read, SOURCE
from rueda_20261216 import KEY, write

TREE = "e308014261182503e5c12baf32cac50d44a2e2ee"
DT = datetime.fromisoformat


def verify_source():
    root = Path(costs.__file__).resolve().parents[1]
    def git(*args):
        return check_output(["git", "-C", str(root), *args], text=True).strip()
    assert git("rev-parse","HEAD")==SOURCE and git("rev-parse","HEAD^{tree}")==TREE
    assert git("status","--porcelain","--untracked-files=normal")==""


def contract(row, at):
    sym, family, venue, unit, term = row['key']
    assert (venue,unit,term)==("BYMA","ARS","A-24HS")
    tariff=costs.paper_cost_contract(family,unit,at,symbol=sym,market=venue,settlement=term,
                                    market_data_channel="IOL_REST")
    assert not tariff.binding_error(at) and tariff.diagnostic()['policy_sha256']==row['fee_digest']
    return tariff


def cash(row, qty):
    at=DT(row['t'])
    base=D(row["entry"])*qty*D(row["multiplier"])
    policy=contract(row,at)
    fee=policy.leg_cost(base,decision_at=at)
    return base+fee, fee


def mark(row, qty, debit, asof):
    point=row['mark']
    review=DT(row['review'])
    assert review==DT(row['t'])+timedelta(minutes=30)
    if point["status"]!="SHADOW_MARK":
        return point['status'],None,None
    book, seen=DT(point["book"]),DT(point["received"])
    assert DT(row['t'])<book<=seen<=review<=asof and review-book<=timedelta(seconds=120)
    if D(point["bid_size"])*D(".10")<qty:
        return "INSUFFICIENT_BID_AT_REVIEW",None,None
    price=(D(point["bid"])*D(".9998")).quantize(D(".0001"))
    assert D(point["price"])==price
    gross=price*qty*D(row["multiplier"])
    fee=contract(row,review).leg_cost(gross,decision_at=review)
    net=gross-fee-debit
    if qty==D(row['vn']):
        assert net==D(point["net_at_bid"]) and fee==D(point["fee_out"])
    return "SHADOW_MARK",net,fee


def grid_fill(value, side, tick, slip):
    from decimal import ROUND_CEILING, ROUND_FLOOR
    assert side in {"BUY","SELL"} and value>0 and 0<=slip<1
    raw=value*(1+slip if side=="BUY" else 1-slip)
    if tick is None:
        return raw.quantize(D("0.0001"))
    assert tick>0
    return (raw/tick).to_integral_value(rounding=ROUND_CEILING if side=="BUY" else ROUND_FLOOR)*tick


def spot_reserves(r,f):
    """Same-session only. Bind opening risk to the consumed quote, grid, fill and two fees."""
    from spot_20261216 import FAMILIES, audit, tariff
    from de_concurrent_risk_capacity_hf6 import full_trade_stop_risk
    positions=[p for p in f["positions"] if p["family"] in FAMILIES and p.get("stop")]
    if not positions:
        return {}
    audit(r)
    controls=[g for g in r["gates_cut"]["rows"] if g["key"][1] in FAMILIES and g["gate"]=="OPENED_SIMULATED"]
    byref={g["lot"]["ref"]:g for g in controls}
    assert len(byref)==len(controls)
    reserves={}
    for p in positions:
        g=byref[p["ref"]]
        lot=g["lot"]
        k=g["key"]
        assert k[:2]==[p["symbol"],p["family"]] and k[3]==p["unit"]=="ARS"
        assert p["opened"]==lot["admitted"]
        start=DT(p["opened"])
        assert all(not p[z] or DT(p[z])<=start for z in ("known","effective"))
        buy,=[z for z in r["decisions_today"]["fills"] if z["id"]==lot["fill"]]
        q,m=D(p["qty"]),D(p["multiplier"])
        tick=D(p["tick"]) if p["tick"] is not None else None
        slip=D(f["slip_bps"])/10000
        assert q==D(buy["quantity"]) and m==D(lot["contract_cash_multiplier"])
        entry=grid_fill(D(lot["ask"]),"BUY",tick,slip)
        assert entry==D(p["entry"])==D(buy["price"]) and D(p["fee"])==D(buy["costs"])
        stop=grid_fill(D(p["stop"]),"SELL",tick,slip)
        assert 0<stop<entry
        reserve=full_trade_stop_risk(entry_price=entry,modeled_stop_fill=stop,quantity=q,cash_multiplier=m,
                entry_cost=D(p["fee"]),modeled_exit_cost=tariff(k,p["opened"]).leg_cost(stop*q*m,decision_at=start))
        assert reserve==D(p["opening_risk"])
        reserves[p["ref"]]=reserve
    return reserves


def risk_at(row, positions, f, spot=None):
    # A missing instrument or partial sale leaves the reconstruction unverified.
    spot=spot or {}
    before=row['before']
    slots=before['slots']
    assert sum(slots.values())==before['total_slots']
    by_family=Counter()
    loss=Counter()
    held=D(before["fund_principal"])
    t=DT(before['at'])
    for p in positions:
        if DT(p['opened'])>t or p['ref']==(row.get('actual') or {}).get('ref'):
            continue
        if p["unit"]!="ARS" or (p['family'] not in ("BONOS","LETRAS","OBLIGACIONES") and p["ref"] not in spot):
            return None
        sold=[v for v in p['slices'] if DT(v[0])<=t]
        if sold:
            if len(sold)!=1 or D(sold[0][1])!=D(p["qty"]) or sold[0][5] is None:
                return None
            loss[p['family']]+=max(D(0),-D(sold[0][5]))
        else:
            reserved=D(p["entry"])*D(p["multiplier"])*D(p["qty"])+D(p["fee"])
            reserved=spot.get(p["ref"],reserved)
            assert reserved==D(p["opening_risk"])
            held+=reserved
            by_family[p['family']]+=1
    if slots.get('FUTUROS') or before['total_slots']!=slots.get('FCI',0)+sum(by_family.values()):
        return None
    assert all(slots[fam]==num for fam,num in by_family.items())
    assert sum(map(D,before['losses'].values()))==D(before['loss_ars'])
    assert all(loss[k]==D(before['losses'].get(k,0)) for k in ('BONOS','LETRAS','OBLIGACIONES'))
    return max(D(0),D(f['soft_budget'])-held-D(before['loss_ars']))


def alternative(row, f, free, reserve):
    actual=row.get('actual')
    if not actual:
        return "KEEP_VETO",None,None,None,None,None
    if free is None:
        return "RISK_UNVERIFIED",None,None,None,None,None
    lim=row['limits']
    base=D(row["vn"])
    step=D(row["step"])
    per_trade=D(lim['per_trade_risk_budget'])
    assert per_trade==D(lim["risk_capital"])*D(f['trade'])
    risk=row["risk"]
    assert row["locked"] and free==D(risk["remaining_before_candidate"])
    assert free-D(row['debit'])==D(risk['remaining_after_candidate'])
    assert row["before"]["total_slots"]<f['cap']
    ceiling=min(D(lim['qty_by_'+k]) for k in ('cash','risk','liquidity','position_cap','total_cap'))
    threshold=min(MAX_CASH_ARS, D(f['initial'])*D(f['trade']), free-reserve, per_trade)
    assert ceiling>=base and base>=D(row['minimum']) and base%step==0
    # Preserve every gate, including full principal and frozen monetary limits.
    low, high=0,int(ceiling//step)
    assert 0<high<10**11
    while low<high:
        n=(low+high+1)//2
        if cash(row,step*n)[0]<=threshold:
            low=n
        else:
            high=n-1
    qty=step*low
    if qty<D(row['minimum']):
        return "RESERVED_NO_LOT",None,None,None,None,None
    debit,fee=cash(row,qty)
    assert debit<=threshold and (qty+step>ceiling or cash(row,qty+step)[0]>threshold)
    state,net,out=mark(row,qty,debit,DT(f['asof']))
    return state,qty,debit,fee,out,net


def run(path, digest, seq):
    assert __debug__ and seq.isdigit()
    verify_source()
    r,f=read(path,digest)
    assert f['slip_bps']==2 and f['policy']=='PRE_REVIEW_FULL_PRINCIPAL_V1' and MAX_QUANTITY==10
    assert D(f['soft_budget'])==D(f['baseline'])*D(f['soft'])/100 and D(f['trade'])==D(".002")
    assert f['slice_fields']=="time qty price fee net net_day"
    assert len(set(v['ref'] for v in f['positions']))==len(f['positions'])
    spot=spot_reserves(r,f)
    records=[]
    proof=Counter()
    scenarios=[]
    for row in f["rows"]:
        if row['stage']!="VERIFIED":
            proof["UNVERIFIED"]+=1
            continue
        opened=bool(row.get("actual"))
        assert opened==(row['gate']=="OPENED_SIMULATED")
        assert D(row['vn'])<=MAX_QUANTITY
        assert (D(row["ask"])*D("1.0002")).quantize(D("0.0001"))==D(row["entry"])
        debit, fee=cash(row,D(row["vn"]))
        assert debit==D(row["debit"]) and fee==D(row['entry_fee'])
        free=risk_at(row,f['positions'],f,spot)
        status,net,out=mark(row,D(row['vn']),debit,DT(f["asof"]))
        label="ADMITTED" if opened else "BLOCKED"
        proof[label+"."+status]+=1
        if net is not None and net>0:
            proof[label+".NET_POSITIVE"]+=1
        base=[row["id"],row['t'],*row["key"],row['gate'],row['reason'],row['vn'],debit,
              row['before']['slots'].get('FCI',0),row['before']['total_slots'],f['cap'],
              row['before']['fund_principal'],row['before']['loss_ars'],free,row['review'],status,out,net]
        sized=alternative(row,f,free,D(0))
        # A separate stress variant keeps one full trade budget free for another family.
        # This reserves money, never an extra concurrent slot.
        protected=alternative(row,f,free,D(row['limits'].get('per_trade_risk_budget',0)))
        if opened and sized[1]!=D(row['vn']):
            scenarios.append([row["id"],row['key'][0],row['vn'],net,sized,protected])
        records.append(base+list(sized)+list(protected))
    assert len(records)+proof["UNVERIFIED"]==len(f['rows'])
    columns=["id","decision_utc",*KEY,"gate","reason","vn","debit","fund_slots","slots_before","cap",
             "fund_principal","losses","risk_free_before","review_utc","observed","exit_fee","net_30m"]
    columns.extend(prefix+"_"+k for prefix in ("monetary","reserve") for k in
                   ("state","vn","debit","entry_fee","exit_fee","net_30m"))
    write(Path("sensibilidad_20261216_"+seq+".csv"),columns,records)
    print(json.dumps(dict(source=SOURCE,digest=digest,counts=proof,changed=scenarios,partial=f["truncated"],
                          authority=False,real_orders_sent=0),default=str))


if __name__=="__main__":
    run(*sys.argv[1:])

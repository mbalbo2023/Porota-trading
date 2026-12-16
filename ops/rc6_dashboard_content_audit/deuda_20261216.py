"""PAPER ledger baseline and SHADOW reservation test using immutable Actions receipts.

Run with the #272 ZIP, optionally followed by a later same-source ZIP and its
sha256. Only cases in the initial sample are measured. The sensitivity pass
can veto a fill but cannot turn a blocked intent into an admission.
"""
import csv
import hashlib
import json
import sys
import zipfile
from collections import Counter
from datetime import datetime, timedelta
from decimal import Decimal as D
from pathlib import Path


PIN = 'cd90ac4d837884f420f9a1aba5cf8d931ff00e905d0ebfd0cc36159589300b65'
SOURCE = '08f9a136deb51a80b087960865fd1d7a6cb4c71b'
SECTOR = 'SECTOR_CONCENTRATION_LIMIT_SOBERANO_ARGENTINA'
DT = datetime.fromisoformat


def read(path, digest):
    assert __debug__ and hashlib.sha256(Path(path).read_bytes()).hexdigest()==digest.removeprefix('sha256:')
    with zipfile.ZipFile(path) as z:
        assert z.namelist().count('inspect.json')==1 and z.getinfo('inspect.json').file_size < 16*1024**2
        x=json.loads(z.read('inspect.json'))
    c,=x['chunks']
    assert x['source_sha']==SOURCE and x['orders_guard']=='BLOCKED' and x['read_only'] and c['query_only']
    assert x['operating_mode']=='PRODUCTION_PAPER' and x['execution_mode']=='SIMULATION' and x['shadow_isolated']
    assert x['provider_requests']==x['postflight']['orders']==c['real_orders_sent']==0
    r=c['report']
    f=r['fi_proof']
    assert f['changes']==f['real_orders_sent']==0 and f['mode']=='SHADOW' and not f['entry_authority']
    assert f['mark_anchor']=='PAPER_DECIDED_AT_PLUS_30M' and f['depth_pct']==10 and f['age']==120
    return r,f


def replay(base, later=None, digest=None):
    r,f=read(base,PIN)
    latest=f if later is None else read(later,digest)[1]
    benchmark={v['id']:v for v in latest['rows'] if v['stage']=='VERIFIED'}
    assert len(benchmark)==sum(i['stage']=='VERIFIED' for i in latest['rows'])
    assert DT(latest['asof'])>=DT(f['asof'])
    budget=D(f['soft_budget'])
    cap=f['cap']
    assert budget==D(f['baseline'])*D(f['soft'])/100 and D(f['trade'])==D('.002') and cap==10
    intents={v['id']:v for v in r['decisions_today']['intents']}
    fills={v['ref']:v for v in r['decisions_today']['fills']}
    assert not f['truncated'] and len(intents)==len(f['rows'])==17 and len(fills)==3
    assert len({x['id'] for x in f['rows']})==17
    assert not any(p['slices'] or p['closed'] for p in f['positions'])
    principal=D(r['budget']['retained'])
    assert principal==D('10863.55')
    held=Counter()
    gross=Counter()
    reserves=Counter()
    accepted=[]
    output=[]
    marks=Counter()
    for z in sorted(f['rows'], key=lambda a:(DT(a['before']['at']),a['id'])):
        k=z['id']
        i=intents[k]
        sym,family,market,ccy,term=z['key']
        assert [sym,family,term,ccy,market]==i['key'][1:] and ccy=='ARS'
        assert z['stage']=='VERIFIED' and i['action']=='BUY' and (z['reason'],z['gate'])==(i['veto'],i['gate'])
        before=z['before']
        assert D(before['loss_ars'])==0 and before['total_slots']==sum(before['slots'].values())==6+len(accepted)
        assert before['slots']['FCI']==6 and D(before['fund_principal'])==principal
        for fam,total in gross.items():
            assert total==D(before['exposure'][fam])
        debit=D(z['debit'])
        assert debit>0 and debit==D(z['entry'])*D(z['multiplier'])*D(z['vn'])+D(z['entry_fee'])
        assert D(z['vn'])>=D(z['minimum']) and not D(z['vn'])%D(z['step'])
        free=budget-principal-sum(held.values())
        opened=z.get('actual') or {}
        if opened:
            assert z['locked'] and z['gate']=='OPENED_SIMULATED' and z['patrimonial']=='APPROVE'
            risk=z['risk']
            assert D(risk['remaining_before_candidate'])==free and D(risk['remaining_after_candidate'])==free-debit
            fill=fills[opened['ref']]
            assert fill['key']==[sym,family,term,ccy,market] and fill['at']==opened['opened']==before['at']
            assert all(D(fill[a])==D(z[b]) for a,b in [('price','entry'),('quantity','vn'),('costs','entry_fee')])
            assert not fill['closed'] and fill['side']=='BUY_SIMULATED'
            # Prior hypothesis. Keep one risk unit if a repeat would exclude
            # the absent family. Use the actual locked capital at this instant.
            unit=D(z['limits']['per_trade_risk_budget'])
            assert unit==D(z['limits']['risk_capital'])*D(f['trade'])
            if not (reserves[family] and len(reserves)==1 and budget-principal-sum(reserves.values())-debit<unit):
                reserves[family]+=debit
                trial='SAME_FILL'
            else:
                trial='RESERVE_ONE_UNIT'
            held[family]+=debit
            gross[family]+=debit-D(z["entry_fee"])
            accepted.append(k)
        else:
            assert z['gate']=='BLOCKED' and z['reason']==SECTOR and not z['locked']
            trial='KEEP_SECTOR_VETO'
        mark={'status':'NO_FOLLOWUP'}
        if k in benchmark:
            z2=benchmark[k]
            assert all(z2[key]==z[key] for key in ('key','t','snapshot','terms','book_digest','review','fee_digest','debit','gate','reason'))
            assert DT(z2['review'])==DT(z2['t'])+timedelta(minutes=30)
            mark=z2['mark']
        marks[mark['status']]+=1
        if mark['status']=='SHADOW_MARK':
            assert DT(z['t'])<DT(mark['book'])<=DT(mark['received'])<=DT(z['review'])<=DT(latest['asof'])
            assert D(mark['bid_size'])*D('.10')>=D(z['vn'])
            assert D(mark['price'])==(D(mark['bid'])*D('.9998')).quantize(D('.0001'))
            net=D(mark['price'])*D(z['multiplier'])*D(z['vn'])-D(mark['fee_out'])-debit
            assert net==D(mark['net_at_bid'])
        output.append([k,z['t'],*z['key'],z['vn'],z['entry'],z['entry_fee'],debit,z['gate'],z['reason'],trial,
            before['total_slots'],free,budget-principal-sum(held.values()),z['review'],mark['status'],mark.get('bid'),
            mark.get('price'),mark.get('fee_out'),mark.get('net_at_bid')])
    assert accepted==[147903,147927,148067]
    assert sum(held.values())==-D(r['after_roll']['non_fund_change_since_0918'])
    assert len(accepted)+6<=cap
    headers='decision_id quote_utc symbol family market currency settlement vn entry fee debit_ars gate reason shadow_reserve slots_before risk_before risk_after review_utc mark_status bid modeled_exit fee_out shadow_net_ars'.split()
    assert all(len(x)==len(headers) for x in output)
    with Path('deuda_20261216_272.csv').open('w', newline='',encoding='utf-8') as dest:
        w=csv.writer(dest,lineterminator='\n')
        w.writerow(headers)
        w.writerows(output)
    print(json.dumps(dict(primary=PIN,followup=digest,coverage=marks,accepted=accepted,exposure=gross,live=held,shadow=reserves,
        free=budget-principal-sum(held.values()),funds=principal,cap=cap,used=6+len(accepted),real_orders_sent=0),default=str))


if __name__=='__main__':
    if len(sys.argv) not in (2,4) or not __debug__:
        raise SystemExit("Need the #272 ZIP, optionally a later audit ZIP and its SHA256")
    replay(*sys.argv[1:])

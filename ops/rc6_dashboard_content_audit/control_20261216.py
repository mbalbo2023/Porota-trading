"""Cross-check one immutable PAPER cut. No broker, network access or write to a DB."""
from collections import Counter
from datetime import datetime
from decimal import Decimal as D
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from audit_replay_20261216 import read, verified, stress
from rueda_20261216 import KEY, TZ, dec_key, decision_rows, write


def index(rows, field='id'):
    result = {row[field]: row for row in rows}
    assert len(result) == len(rows)
    return result


def instant(s):
    dt = datetime.fromisoformat(s)
    assert dt.tzinfo is not None
    return dt.astimezone(TZ)


def applied_sales(sales, decisions):
    # A SELL decision precedes book 2. Only a matching native receipt is a sale.
    # This reconciliation covers whole lots; multiple actual fills still fail closed.
    applied=[]
    for s in sales.values():
        d=decisions[s["id"]]
        assert d["action"]=="SELL" and d["at"]==s["at"] and d["key"][1]==s["key"][0]
        if s["sale"] is None:
            assert s["available"] is None
            continue
        assert instant(s["opened"])<=instant(s["at"])<=instant(s["sale"])
        assert s["sale"]==s["closed"]
        applied.append(s)
    return index(applied,"ref")


def reconcile(r, seq):
    d = r['decisions_today']
    decisions = index(d['intents'])
    gates = index(r['gates_cut']['rows'])
    sales = index(r['gates_cut']['sales'])
    fills = index(d['fills'])
    assert not r['gates_cut']['entry_authority']
    detail = []
    for n, dec in decisions.items():
        if dec['action'] != 'BUY':
            continue
        entry = gates.get(n)
        vote = {}
        timing = {}
        engine, *key = dec_key(dec['key'])
        if entry is not None:
            assert entry['at'] == dec['at'] and key == entry['key'] and entry['sym'] == key[0]
            assert entry['gate'] == dec['gate'] and entry['reason'] == dec['veto']
            vote = entry.get('locked') or {}
            timing = entry.get('exit') or {}
        detail.append([n,dec['at'],engine,*key,dec['gate'],dec['veto'],
                       vote.get('sector'),vote.get('open_positions'),vote.get('limit'),vote.get('state'),
                       timing.get('reason'),(timing.get('timing') or {}).get('round_seconds'),
                       entry['eq'] if entry else None,entry['evaluation_equal'] if entry else None])
    write(Path(f'sectores_20261216_{seq}.csv'),
          ['id','utc','motor',*KEY,'resultado','causa','sector','previas','limite','estado','exit','segundos',
           'veredicto_coincide','evaluacion_coincide'], detail)
    byref = applied_sales(sales, decisions)
    byid = index(r['fi_proof']['rows'])
    ledger = []
    prior = {}
    totals = Counter()
    seen = set()
    sellkeys = {}
    attempts = {}
    for row in sorted((x for x in byid.values() if x.get('stage') == 'VERIFIED' and x.get('actual')),
                      key=lambda x:instant(x['actual']['opened'])):
        ident = row['id']
        key = row['key']
        assert key == dec_key(decisions[ident]['key'])[1:] and row['gate'] == 'OPENED_SIMULATED'
        actual = row['actual']
        ref = actual['ref']
        legs = [x for x in fills.values() if x['ref'] == ref]
        sym, family, market, unit, term = key
        assert all(x['key'] == [sym, family, term, unit, market] for x in legs)
        assert ref not in seen and unit == 'ARS' and len(legs) in (1,2)
        seen.add(ref)
        buy, = (x for x in legs if x['side'] == 'BUY_SIMULATED')
        assert buy['at'] == actual['opened'] and D(buy['price']) == D(row['entry'])
        qty, factor = D(row['vn']), D(row['multiplier'])
        assert qty == D(buy['quantity']) and qty > 0 and factor > 0
        cost = D(buy['price'])*factor*qty + D(buy['costs'])
        assert cost == D(row['debit']) and D(buy['price'])-D(buy['slippage']) == D(row['ask'])
        comparison = None
        prev = prior.get(tuple(key))
        if prev and prev[0] == qty and prev[1] < instant(buy['at']) and prev[1].date() == instant(buy['at']).date():
            comparison = cost - prev[2]
        common = [ident,*key,buy['id'],buy['at'],qty,cost,comparison]
        for attempt in sales.values():
            if attempt["ref"]==ref:
                assert attempt["key"]==key and attempt["opened"]==buy["at"]
                assert attempt["closed"]==actual["closed"]
                attempts[attempt["id"]]=[decisions[ident]["key"][0],*key]
        if not actual['closed']:
            assert len(legs) == 1
            ledger.append(common + [None]*12)
            continue
        sell, = (x for x in legs if x['side'] == 'SELL_SIMULATED')
        assert sell['at'] == actual['closed'] and D(sell['quantity']) == qty
        linked = byref.get(ref)
        if linked:
            assert linked['key'] == key and linked['opened'] == buy['at'] and linked['sale'] == sell['at']
            sd = decisions[linked['id']]
            assert sd['at'] == linked['at'] and sd['action'] == 'SELL' and sd['key'][1] == sym
            sellkeys[linked['id']] = [decisions[ident]['key'][0],*key]
        proceeds = D(sell['price'])*factor*qty - D(sell['costs'])
        prior[tuple(key)] = (qty,instant(sell['at']),proceeds)
        gross = (D(sell['price'])-D(buy['price']))*factor*qty
        slip = (D(buy['slippage'])+D(sell['slippage']))*factor*qty
        fees = D(buy['costs'])+D(sell['costs'])
        net = proceeds-cost
        assert gross-fees == net == D(sell['net_pnl']) == D(actual['net'])
        totals.update(dict(movement=gross+slip,slip=slip,fees_in=D(buy['costs']),fees_out=D(sell['costs']),net=net,closed=1))
        checks = stress(actual)
        verdict = checks[-1] if checks else [None]*7
        ledger.append(common + [sell['id'],sell['at'],proceeds,gross+slip,slip,fees,net,actual['cause'],
                                verdict[1],verdict[2],*(D(v) if v is not None else None for v in (verdict[3],verdict[6]))])
    assert totals['movement']-totals['slip']-totals['fees_in']-totals['fees_out'] == totals['net']
    write(Path(f'revisiones_20261216_{seq}.csv'),
          ['id',*KEY,'fill_compra','apertura_utc','vn','debito','recompra_menos_venta_anterior','fill_venta',
           'cierre_utc','producido','movimiento','deslizamiento','costos','neto','disparador','decision','causa',
           'neto_inmediato_evaluado','ventaja_tras_estres'],ledger)
    rows = decision_rows(r)
    for v in rows:
        if v[6] == 'SELL' and v[10] in attempts:
            v[:6] = attempts[v[10]]
    write(Path(f'decisiones_20261216_{seq}.csv'),
          ['engine',*KEY,'action','count','reason','at_utc','decision_id','gate','veto'],rows)
    print(json.dumps(dict(totals=totals,fi_rows=len(ledger),fills_without_complete_fi_proof=sorted(
        k for k,v in fills.items() if v['ref'] not in seen),sales_linked=len(sellkeys),attempts_without_sale=sorted(set(attempts)-set(sellkeys)),
        without_gate=sorted(v[0] for v in detail if not v[8]),real_orders_sent=0),default=str))


if __name__ == '__main__':
    runtime, path, digest, seq = sys.argv[1:]
    assert __debug__ and seq.isdigit()
    with ZipFile(runtime) as z:
        run = json.loads(z.read('runtime.json'))
    x = read(path,digest)
    assert instant(x['chunks'][0]['observed_at_utc']).date().isoformat() == '2026-12-16'
    reconcile(verified(x,run),seq)

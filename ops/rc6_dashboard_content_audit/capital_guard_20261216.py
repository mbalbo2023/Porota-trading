"""Fail closed on changed fees, cash, partial exits and mismatched timestamps.

Run beside sensibilidad_20261216.py with the authenticated pre-noon #278 input.
"""
from copy import deepcopy
from decimal import Decimal as D
from datetime import datetime
import sys
from sensibilidad_20261216 import alternative, mark, risk_at, verify_source, cash
from deuda_20261216 import read


def rejected(fn):
    try:
        fn()
    except AssertionError:
        return
    raise RuntimeError("INVALID_CASE_ACCEPTED")


def test_bound_278(path):
    verify_source()
    _, f = read(path, "0a49e07c47a0f44b58824573f071906cf89e97fcf1256a218a20e745d8ffa174")
    rows = {row['id']:row for row in f['rows']}
    x=rows[148569]
    assert x['key']==["S26F7","LETRAS","BYMA","ARS","A-24HS"]
    free=risk_at(x,f['positions'],f)
    assert free==D('2212.9252576') and D(x["vn"])==10 and D(x["debit"])==D("10.346060")
    for reserve,lot,debit in [(D(0),1748,D('1808.625288')),(D(x['limits']['per_trade_risk_budget']),390,D('403.526340'))]:
        trial=alternative(x,f,free,reserve)
        assert trial[:3]==("PENDING",lot,debit) and trial[-1] is None
        assert debit+reserve<=free
    assert alternative(rows[147967],f,free,0)[0]=="KEEP_VETO"
    rejected(lambda:alternative(x,f,free+1,D(0)))
    rejected(lambda:cash(dict(x,fee_digest='a'*64),D(10)))
    partial=deepcopy(f["positions"])
    partial[0]["slices"][0][1]="0.9"
    assert risk_at(x,partial,f) is None
    candidate=rows[147903]
    now=datetime.fromisoformat(f["asof"])
    assert mark(candidate,D(1),D(candidate['debit']),now)[1]==D('0.556400')
    short=dict(candidate,mark=dict(candidate['mark'],bid_size="9"))
    assert mark(short,D(1),D(candidate['debit']),now)[0]=="INSUFFICIENT_BID_AT_REVIEW"
    crossed=dict(candidate,mark=dict(candidate['mark'],book=candidate['t']))
    rejected(lambda:mark(crossed,D(1),D(candidate['debit']),now))
    print("PASS fee digest, full principal, no blocked entry, no fallback, bid depth and review clock")


if __name__=="__main__":
    assert __debug__
    test_bound_278(sys.argv[1])

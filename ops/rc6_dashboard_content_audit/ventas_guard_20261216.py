"""A deferred FI sale decision is never a second sale or a missing order."""
from control_20261216 import applied_sales


def check():
    t0,t1,t2,t3=["2026-12-16T17:"+t+"+00:00" for t in ("00:00","07:54","08:25","08:51")]
    first=dict(id=1,ref="lot",key=["AO28","BONOS","BYMA","ARS","A-24HS"],opened=t0,at=t1,
               closed=t3,sale=None,available=None)
    paid=dict(first,id=2,at=t2,sale=t3)
    rows={s['id']:s for s in (first,paid)}
    decisions={i:dict(at=s["at"],action="SELL",key=["FI","AO28"]) for i,s in rows.items()}
    assert applied_sales(rows,decisions)=={"lot":paid}
    assert applied_sales({1:first},decisions)=={}
    for invalid in (dict(first,sale=t3),dict(first,available=t3),dict(first,at=t2),
                    dict(first,key=["OTHER"]),dict(first,sale=t0)):
        try:applied_sales({1:invalid,2:paid},decisions)
        except AssertionError:continue
        raise AssertionError(invalid)
    print("PASS replan, duplicate settlement rejection and exact sale binding")


if __name__=="__main__":
    assert __debug__
    check()

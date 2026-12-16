"""Exercise observed admission against corrupt, stale, mixed, duplicated and missing inputs."""
import copy
import sys
from spot_20261216 import audit, verify_source, read, verified
from pathlib import Path
from hashlib import sha256
from zipfile import ZipFile
import json


def check(runtime=None,path=None,digest=None):
    verify_source()
    if runtime:
        with ZipFile(runtime) as z:run=json.loads(z.read("runtime.json"))
        base=verified(read(path,digest),run)
    else:
        raw=Path(__file__).with_name("spot_20261216_285.json").read_bytes()
        assert sha256(raw).hexdigest()=="f9635146af5622363893eb0fb4f71008d83ceaed8bbf556c0998f1cb08548ba4"
        obj=json.loads(raw)
        assert obj["sha"]=="sha256:6dc0b036b3de7d67fe08bc6e5d3d45fb711b6ff30e43d32bda2bea6907224981" and obj["source"]=="08f9a136deb51a80b087960865fd1d7a6cb4c71b"
        base=obj["report"]
    assert audit(base)
    from sensibilidad_20261216 import D, grid_fill, spot_reserves
    # Synthetic stop for the recorded trade. These amounts are test-only, not evidence of the active risk.
    trade,=[x["lot"] for x in base["gates_cut"]["rows"] if x["id"]==148947]
    position=dict(family="ACCIONES",unit="ARS",symbol="GGAL",ref=trade["ref"],opened=trade["admitted"],
                  stop="5200",tick=None,known=None,effective=None,entry="5286.057",fee="374.17",
                  multiplier="1",qty="9",opening_risk="1526.0530")
    def reserves(p):
        return spot_reserves(base,{"positions":[p],"slip_bps":2})
    assert reserves(position)=={trade["ref"]:D("1526.0530")}
    assert reserves({**position,"stop":None})=={}
    for field,value in (("stop","5100"),("opening_risk","1526.06"),("entry","5286.06"),
                        ("qty","8"),("multiplier","2"),("tick","5"),("effective","2026-12-16T20:00:00Z")):
        try:reserves({**position,field:value})
        except (AssertionError,ValueError):continue
        raise AssertionError(field)
    assert grid_fill(D("100"),"BUY",D("1"),D("0.0002"))==101
    assert grid_fill(D("100"),"SELL",D("1"),D("0.0002"))==99
    print("PASS stop, fees, grid, admission and payout binding")
    for field,val in (("book_limit",13),("trade_limit",34),("same_quote",False),("same_clock",False),
                      ("qty_by_risk","8"),("cost","0"*64),("buys",[]),("committed","2026-12-16T15:26:05Z"),
                      ("kind","PRICE"),("key","wrong"),("orphan",None),("duplicate",None)):
        r=copy.deepcopy(base)
        gate,=[g for g in r["gates_cut"]["rows"] if g["id"]==148947]
        if field=="key":gate["key"][4]="INMEDIATA"
        elif field=="orphan":r["gates_cut"]["rows"].remove(gate)
        elif field=="duplicate":r["gates_cut"]["rows"].append(gate)
        else:gate["lot"][field]=val
        try:audit(r)
        except (AssertionError,ValueError):continue
        raise AssertionError(field)
    print("PASS binding to the GGAL fill and twelve independent corruptions")


if __name__=="__main__":
    assert __debug__
    check(*sys.argv[1:])

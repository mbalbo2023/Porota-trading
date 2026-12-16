"""Boundaries, immutable fills, exit integrity and prefix stability for the reserve comparison."""
from copy import deepcopy
from csv import reader
from hashlib import sha256
from pathlib import Path
import sys

from trayectorias_20261216 import evaluate, ARMS, D, reject, read

PINS={
    "295":"3b00f88627e2d57825755dd5ed62e18ff53aa8649b2339d701ecce2c6f1c62c9",
    "299":"569893f2c453b6de0ab9a406b68443793d4611969f191f85b1f824820a94345f",
}


def prefix(path, previous):
    def rows(p):
        with p.open(encoding="utf-8") as f:
            header,*data=list(reader(f))
        assert header[:2]==["arm","fill"]
        m={(x[0],x[1]):x for x in data}
        assert len(m)==len(data) and {k[0] for k in m}==set(ARMS)
        assert len({tuple(x[1] for x in data if x[0]==arm) for arm in ARMS})==1
        return m
    old,new=rows(previous),rows(path)
    assert all(new.get(k)==v for k,v in old.items())
    return len(old)


def guard():
    assert __debug__
    def check(arm,held,free,slots=10,family="BONOS"):
        return reject(arm,family,held,D(free),D("1800"),slots,10)
    _,one,two,three=ARMS
    assert check(one,["BONOS"],"1799.99")=="KEEP_UNIT"
    assert check(one,["BONOS"],"1800")==""
    assert check(one,["BONOS","OBLIGACIONES"],"0")==""
    assert check(two,["BONOS","OBLIGACIONES"],"0")=="KEEP_UNIT"
    assert check(three,["BONOS"],"1800",9)==""
    assert check(three,["BONOS"],"1800")=="KEEP_SLOT"
    for arm in ARMS:
        assert check(arm,[],"1")==""
        assert check(arm,["ACCIONES","FCI"],"0")==""
        assert check(arm,["BONOS"],"0",family="LETRAS")==""
        assert check(arm,["BONOS","OBLIGACIONES","LETRAS"],"0")==""
    root=Path(__file__).parent
    files=[]
    for seq,pin in PINS.items():
        path=root/("trayectorias_20261216_"+seq+".csv")
        assert sha256(path.read_bytes()).hexdigest()==pin
        files.append(path)
    assert prefix(files[1],files[0])==184
    print("PASS frozen 295 → 299, boundary, family, room, slots")


def mutations(path):
    r,f=read(path,"sha256:91edda8c58b21fe7a053bad45c9a58c72317e2281df904ed3bfc6c34d737a459")
    _,res=evaluate(r,f)
    assert res["OBSERVED"]["closed_net"]==D("-1782.887080")
    assert res["UNIT_IF_ONLY"]==res["OBSERVED"]
    assert res["UNIT_IF_MISSING"]["ids"]=={"KEEP_UNIT":[402,410,422,439,446]}
    assert res["UNIT_AND_SLOT_IF_MISSING"]["ids"]["KEEP_SLOT"]==[432]
    for field,val in [("id",399),("costs","0"),("price","0"),("at",r["decisions_today"]["fills"][0]["at"]),
                      ("quantity","0"),("net_pnl","0"),("side","BUY_SIMULATED")]:
        bad=deepcopy(r)
        z=next(q for q in bad["decisions_today"]["fills"] if q["id"]==403)
        assert val!=z[field]
        z[field]=val
        try:
            evaluate(bad,f)
        except AssertionError:
            continue
        raise AssertionError(field)
    print("PASS seven changed receipt fields rejected")


if __name__=="__main__":
    guard()
    if len(sys.argv)>1:
        mutations(sys.argv[1])

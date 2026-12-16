"""Use actual SQLite expressions for the paired read's clock, identity and result ceiling."""
import ast
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3


def test():
    tree=ast.parse(Path(__file__).with_name("read_wheel_now.py").read_bytes())
    layer,=[ast.literal_eval(s.value) for s in tree.body if isinstance(s,ast.Assign) and getattr(s.targets[0],"id","")=="OBSERVER"]
    assert len(layer.encode())<125000
    fn,=[s for s in ast.walk(ast.parse(layer)) if isinstance(s,ast.FunctionDef) and s.name=="near_marks"]
    env={"dt":datetime.fromisoformat,"timedelta":timedelta,"defaultdict":defaultdict}
    exec(compile(ast.Module(body=[fn],type_ignores=[]),'<offline>','exec'),env)
    db=sqlite3.connect(":memory:")
    db.executescript("""CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol,asset_class,market,currency,settlement,observed_at,source);
        CREATE INDEX idx_snapshot_identity ON market_snapshots(symbol,asset_class,settlement,currency,market,id);
        CREATE INDEX idx_shadow_snapshot_observed_jd ON market_snapshots(julianday(observed_at),id);""")
    near=env["near_marks"]
    at=datetime.fromisoformat("2026-12-16T13:30:53.435889+00:00")
    horizon=timedelta(minutes=30)
    due=at+horizon
    key=("EX","BONOS","BYMA","ARS","A-24HS")
    alt=("EX","BONOS","BYMA","ARS","INMEDIATA")
    cases=[(1,"A",at.isoformat(),key)]
    put="INSERT INTO market_snapshots VALUES (?,?,?,?,?,?,?,?)"
    def row(i,us,k=key,source="PRODUCTION_PAPER"):
        return (i,*k,(due+timedelta(microseconds=us)).isoformat(),source)
    db.executemany(put,[row(1,-120000000),row(2,-120000001),row(3,0,alt),row(4,1),
                        row(5,-1),row(6,0,key,"SHADOW")])
    assert not near(db,cases,120,due-timedelta(microseconds=1),horizon)[0]
    win,n,limit=near(db,cases,120,due,horizon)
    assert not limit and set(win)=={key} and [x[1] for x in win[key][1]]==[1,5] and n==4
    # IDs across adjacent windows can be out of timestamp order.
    db.executemany(put,[row(20012,-20),row(20011,-10),row(20013,600000000),row(20014,1800000000)])
    pair=cases+[(2,"B",due.isoformat(),key)]
    win,n,limit=near(db,pair,120,due+horizon,horizon)
    assert not limit and [v[1] for v in win[key][1]]==[1,20012,20011,5,20014]
    db.executemany(put,[row(7,0),row(8,0)])
    ts,pts=near(db,cases,120,due,horizon)[0][key]
    i=bisect_right(ts,due)-1
    assert i and ts[i-1]==ts[i] and pts[i][1]==8
    db.executemany(put,(row(i,-60000000) for i in range(9,20010)))
    assert near(db,cases,120,due,horizon)==({},20001,True)
    db.close()
    print("PASS 120s exact microsecond edges, mixed terms, source isolation, tied clocks and result ceiling")


if __name__=="__main__":
    test()

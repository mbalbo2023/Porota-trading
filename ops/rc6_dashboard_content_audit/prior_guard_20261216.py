"""Reject any divergence in previously proven decisions before carrying their status forward."""
import ast
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo


def check():
    root=Path(__file__).with_name("read_wheel_now.py")
    body,=[ast.literal_eval(n.value) for n in ast.parse(root.read_bytes()).body
           if isinstance(n,ast.Assign) and getattr(n.targets[0],"id",None)=="OBSERVER"]
    env=dict(globals())
    sub,=[x for x in ast.walk(ast.parse(body))if isinstance(x,ast.FunctionDef) and x.name=="prefix"]
    exec(compile(ast.Module(body=[sub],type_ignores=[]),"prefix","exec"),env)
    old=dict(id=4,at="2026-12-16T14:05:30+00:00",key=["BB","BONOS","BYMA","ARS","A-24HS"],
             proof="d"*64,gate="BLOCKED",eq=True,reason="VETO")
    pin=hashlib.sha256(json.dumps([[4,old['at'],old['key'],old['proof'],'BLOCKED','VETO']],separators=(",",":")).encode()).hexdigest()
    assert env['prefix']([old,dict(old,id=6),dict(old,id=3,gate="OPENED_SIMULATED")],6,1,pin)=={4}
    for bad in ([],[dict(old,eq=False)],[dict(old,at="2026-12-16T14:05:31+00:00")],[dict(old,proof="f"*64)],
                [dict(old,gate="OPENED_SIMULATED")],[dict(old,reason="NEW")],[old,old]):
        try:env['prefix'](bad,6,1,pin)
        except AssertionError:pass
        else:raise AssertionError("accepted an unbound prefix")
    bound={k:v for k,v in old.items() if k!="eq"}
    assert env['prefix']([dict(bound,binding_only=True)],6,1,pin)=={4}
    print("PASS reused decisions require the same ID, binding, time, gate, reason and digest")


if __name__=='__main__':
    check()

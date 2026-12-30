"""Strict sanitized wire decoder. Metadata observation never means runtime GO."""
import json
from scripts import rc6_ancestor_metadata_host as host
from scripts import rc6_ancestor_mode_metadata as mode
from scripts import rc6_ancestor_disk_metadata as disk

class WireHold(ValueError):pass
def need(ok):
    if not ok:raise WireHold("ANCESTOR_METADATA_WIRE_UNVERIFIED")
def fixed(x,y):
    need(type(x) is dict and set(x)==set(y) and all(type(x[k]) is type(v) and x[k]==v for k,v in y.items()))

def decode_wire(raw,returncode):
    try:
        need(type(raw) is bytes and 0<len(raw)<=host.MAX_WIRE and type(returncode) is int and returncode in (0,2))
        def pairs(items):
            r={}
            for k,v in items:need(k not in r);r[k]=v
            return r
        def bad(_):raise WireHold("ANCESTOR_METADATA_WIRE_UNVERIFIED")
        x=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
        need(type(x) is dict and host.canonical(x)==raw)
        if x.get("schema")==host.HOLD_SCHEMA:
            need(returncode==2 and x.get("stage") in host.HOST_STAGES)
            fixed(x,host.host_hold(x["stage"]));return x
        need(x.get("schema")==host.SCHEMA)
        m=x["ancestor_mode"];d=x["disk_metadata"]
        need(type(m) is dict)
        fixed(m,mode._wire(m["state"],category=m["ancestor_category"],write_class=m["write_class"],reason=m["reason"]))
        need(disk.validate_disk_receipt(d)==d)
        fixed(x,host.observed(m,d))
        need(returncode==(2 if x["state"]=="HOLD" else 0))
        return x
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,OverflowError,RecursionError):
        raise WireHold("ANCESTOR_METADATA_WIRE_UNVERIFIED") from None

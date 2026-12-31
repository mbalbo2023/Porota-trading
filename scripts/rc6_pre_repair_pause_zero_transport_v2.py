"""V2 strict payload and wire contract; no live acquisition or CLI. Authority required."""
import json

from scripts import rc6_fci_namespace_transport as prior
from scripts import rc6_pre_repair_pause_zero_core_v2 as core
from scripts import rc6_pre_repair_pause_zero_host_v2 as host
from scripts import rc6_pre_repair_pause_zero_transport as consumed_transport

ACTOR="scripts/rc6_pre_repair_pause_zero_host_v2.py"
CORE="scripts/rc6_pre_repair_pause_zero_core_v2.py"
ADAPTER="scripts/rc6_pre_repair_pause_zero_adapter_v2.py"
NULL="scripts/rc6_current_metadata_devnull.py"
MAX_STDIN=consumed_transport.MAX_STDIN
STAGES=host.TRANSPORT_STAGES
class TransportHold(ValueError):
    def __init__(self,stage):
        self.stage=stage if stage in STAGES else "TRANSPORT_SSH_IO"
        super().__init__("PRE_REPAIR_"+self.stage+"_UNVERIFIED")
def need(ok,stage):
    if not ok:raise TransportHold(stage)
def transport_hold(stage):
    need(stage in STAGES,"TRANSPORT_WIRE_VALIDATION")
    return host.wire(stage=stage)
def _same(x,y):
    return type(x) is dict and set(x)==set(y) and all(type(x[k]) is type(v) and x[k]==v for k,v in y.items())
def decode_wire(raw,returncode,*,allow_transport=False):
    try:
        stage="TRANSPORT_WIRE_VALIDATION"
        need(type(raw) is bytes and 0<len(raw)<=host.MAX_WIRE and type(returncode) is int and returncode in (0,2),stage)
        def pairs(items):
            out={}
            for k,v in items:need(k not in out,stage);out[k]=v
            return out
        def bad(_):raise TransportHold(stage)
        x=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
        need(type(x) is dict and host.canonical(x)==raw,stage)
        wanted=x.get("stage")
        if returncode==0:need(wanted is None and _same(x,host.wire()),stage)
        else:
            stages=host.HOST_STAGES|host.TRANSPORT_STAGES if allow_transport is True else host.HOST_STAGES
            need(wanted in stages and _same(x,host.wire(stage=wanted)),stage)
        return x
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeError,OverflowError,RecursionError):
        raise TransportHold("TRANSPORT_WIRE_VALIDATION") from None

def build_payload(root,new_pins,metadata,ancestor_raw,runtime_raw,failed_raw,canonical_sources):
    from scripts import rc6_droplet_identity_guard as identity
    stage="TRANSPORT_PAYLOAD"
    need(type(new_pins) is dict and {ACTOR,CORE,ADAPTER}<=set(new_pins) and
         prior.IDENTITY not in new_pins and NULL not in new_pins,stage)
    meta_id,meta_region=identity.validate_expected_identity(*metadata)
    actor=prior.exact_bytes(root,ACTOR,new_pins)
    c=prior.exact_bytes(root,CORE,new_pins)
    a=prior.exact_bytes(root,ADAPTER,new_pins)
    g=prior.exact_bytes(root,prior.IDENTITY,{prior.IDENTITY:host.IDENTITY_PIN})
    n=prior.exact_bytes(root,NULL,{NULL:host.NULL_PIN})
    need(prior.digest(c)==host.CORE_PIN and prior.digest(a)==host.ADAPTER_PIN,stage)
    host.exact(failed_raw,host.FAILED_RECEIPT_SHA)
    core.candidate(ancestor_raw,host.PREVIOUS_RECEIPT_SHA)
    core.original_document(runtime_raw)
    core.MemoryLoader(canonical_sources)
    request={"role":host.ROLE,"previous_receipt_sha256":host.PREVIOUS_RECEIPT_SHA,
             "metadata_id":meta_id,"metadata_region":meta_region,"identity_guard":g,"null_guard":n,
             "core":c,"adapter":a,"ancestor_raw":ancestor_raw,"runtime_raw":runtime_raw,"failed_raw":failed_raw,
             "canonical_sources":canonical_sources}
    raw=("RC6_FIXED_REQUEST = "+repr(request)+"\n").encode()+actor
    need(0<len(raw)<=MAX_STDIN,stage)
    return raw


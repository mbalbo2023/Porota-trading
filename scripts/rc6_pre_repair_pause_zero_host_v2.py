"""V2 bounded pre-repair wire. Requires separate unconsumed authority; no repair or release authority."""
import hashlib
import json
import sys
import types
ROLE="EXACT_ANCESTOR_PRE_REPAIR_PAUSE_ZERO_PROOF_ONLY_V2"
SCHEMA="rc6.ancestor-pre-repair-pause-zero-wire.v2"
PASS="TWO_CUTS_MATCH_NOT_LOCK_BOUND"
PREVIOUS_RUN=52863396957
PREVIOUS_ARTIFACT=18287770986
PREVIOUS_ZIP_SHA="4e7430bc4bb38dfdac9e9ee6ad5028eea2752581d005ad92c9d504a3d5a287ff"
PREVIOUS_RECEIPT_SHA="39f6c143c15d329a76a99d031a20713c6adc4d6ee292a2feaba714c2e5c3adcb"
RUNTIME_SHA="6b3bcf3a8871079ad417f440c432e78623c07c7af65a63e3ea24eea5d836f825"
CORE_PIN="57aded1ecd601ded2fea6347ddd25d13802f6bb46ad29fabdc121ed74b077a1b"
ADAPTER_PIN="1db6369be513e49d222f32e66363b2bfde7fe524f417acff8b0ee02677b8f102"
IDENTITY_PIN="b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"
NULL_PIN="82bcaed049b2c9952c492f4661722045d9c68b90c301fc0b50e66fb90fd9a6aa"
PAUSE_SHA="3a362807bf1d88f4b752e1aa0b9daa7116055af7273fb82cc9a6b445bb83c9cc"
FAILED_RUN=52871788852
FAILED_ARTIFACT=18291831242
FAILED_ZIP_SHA="eef921f7ac8ac092d1aff159c6d96575fad13cd2dcfb68df2575de4d55f98d4d"
FAILED_RECEIPT_SHA="2d758d43527f484d7ff9d4644559201d185fc679f3bef04de5622935b2150dda"
COMPONENT_STAGES=frozenset(("INPUT","MEMORY_SOURCE","AUDIT","OBSERVATION","BOUNDARY","DB_CUSTODY",
                            "DAEMON","ROLE","LEDGER","HOST_PAUSE","OBSERVER_GATE","INTERCUT"))
MAX_WIRE=4096
MAX_SOURCE=256*1024
HOST_STAGES=frozenset(("REQUEST","HOST_IDENTITY","FIXED_NULL","WIRE"))|COMPONENT_STAGES
TRANSPORT_STAGES=frozenset("TRANSPORT_"+v for v in ("CREDENTIALS","PAYLOAD","SSH_SETUP","SSH_COMMAND","SSH_IO",
                                         "SSH_TIMEOUT","SSH_STDOUT_BOUND","REMOTE_EXIT","REMOTE_OUTPUT","WIRE_VALIDATION"))
_STAGE="REQUEST"
class Hold(ValueError):pass
def need(ok):
    if not ok:raise Hold("PRE_REPAIR_HOST_UNVERIFIED")
def canonical(x):return json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def exact(raw,pin):
    need(type(raw) is bytes and 0<len(raw)<=MAX_SOURCE and sha(raw)==pin)
def _module(name,raw,pin):
    exact(raw,pin);need(name not in sys.modules)
    m=types.ModuleType(name);sys.modules[name]=m
    exec(compile(raw,"<reviewed-pre-repair-in-memory>","exec"),m.__dict__)
    return m
def wire(*,stage=None):
    need(stage is None or (type(stage) is str and stage in HOST_STAGES|TRANSPORT_STAGES))
    ok=stage is None
    return {"schema":SCHEMA,"role":ROLE,"state":PASS if ok else "HOLD",
            "previous_diagnostic_run_id":PREVIOUS_RUN,"previous_artifact_id":PREVIOUS_ARTIFACT,
            "previous_artifact_sha256":PREVIOUS_ZIP_SHA,"previous_receipt_sha256":PREVIOUS_RECEIPT_SHA,
            "failed_diagnostic_run_id":FAILED_RUN,"failed_artifact_id":FAILED_ARTIFACT,
            "failed_artifact_sha256":FAILED_ZIP_SHA,"failed_receipt_sha256":FAILED_RECEIPT_SHA,
            "current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED",
            "physical_runtime":PASS if ok else "NO_VERIFICADO",
            "paper_mode":"PRODUCTION_PAPER" if ok else None,"real_orders_sent":0 if ok else None,
            "pause_sha256":PAUSE_SHA if ok else None,"stage":stage,"mutation_authority":False,
            "repair_authority":False,"release_authority":False,"automatic_go":False,
            "server_enforced_read_only":False}
def component_result(result):
    base={"schema":"rc6.pre-repair-pause-zero-component.v1","current_binding":"NO_VERIFICADO",
          "installed_source_custody":"NOT_AUTHENTICATED","mutation_authority":False,
          "repair_authority":False,"release_authority":False,"automatic_go":False}
    need(type(result) is dict)
    if result.get("state")=="HOLD":
        stage=result.get("stage")
        need(type(stage) is str and stage in COMPONENT_STAGES)
        expected={**base,"state":"HOLD","stage":stage,"real_orders_sent":None}
        need(set(result)==set(expected) and all(type(result[k]) is type(v) and result[k]==v for k,v in expected.items()))
        return wire(stage=stage)
    expected={**base,"state":PASS,"paper_mode":"PRODUCTION_PAPER","real_orders_sent":0,"pause_sha256":PAUSE_SHA}
    need(set(result)==set(expected) and all(type(result[k]) is type(v) and result[k]==v for k,v in expected.items()))
    return wire()
def _observe(request):
    global _STAGE
    _STAGE="REQUEST"
    need(type(request) is dict and set(request)=={"role","previous_receipt_sha256","metadata_id","metadata_region",
         "identity_guard","null_guard","core","adapter","ancestor_raw","runtime_raw","failed_raw","canonical_sources"} and
         request["role"]==ROLE and request["previous_receipt_sha256"]==PREVIOUS_RECEIPT_SHA)
    exact(request["ancestor_raw"],PREVIOUS_RECEIPT_SHA);exact(request["runtime_raw"],RUNTIME_SHA)
    # Exact known HOLD bytes, not proof of artifact origin. Authority must authenticate the archive.
    exact(request["failed_raw"],FAILED_RECEIPT_SHA)
    core=_module("_rc6_pre_repair_v2_core",request["core"],CORE_PIN)
    adapter=_module("_rc6_pre_repair_v2_adapter",request["adapter"],ADAPTER_PIN)
    identity=_module("_rc6_pre_repair_v2_identity",request["identity_guard"],IDENTITY_PIN)
    null=_module("_rc6_pre_repair_v2_fixed_null",request["null_guard"],NULL_PIN)
    core.candidate(request["ancestor_raw"],PREVIOUS_RECEIPT_SHA)
    core.original_document(request["runtime_raw"])
    core.MemoryLoader(request["canonical_sources"])
    _STAGE="HOST_IDENTITY"
    identity.verify_fixed_account()
    identity.verify(request["metadata_id"],request["metadata_region"])
    _STAGE="FIXED_NULL"
    with null.fixed_null_streams() as pair:
        result=adapter.observe_after_verified_identity(core,request["ancestor_raw"],request["runtime_raw"],request["canonical_sources"],pair)
    _STAGE="WIRE"
    return component_result(result)
def main():
    try:
        result=_observe(globals()["RC6_FIXED_REQUEST"])
        raw=canonical(result);need(0<len(raw)<=MAX_WIRE)
        sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
        return 2 if result["state"]=="HOLD" else 0
    except BaseException:
        try:
            raw=canonical(wire(stage=_STAGE));need(0<len(raw)<=MAX_WIRE)
            sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
        except BaseException:pass
        return 2
if __name__=="__main__":raise SystemExit(main())

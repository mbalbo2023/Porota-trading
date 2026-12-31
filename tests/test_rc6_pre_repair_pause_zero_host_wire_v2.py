"""V2 wire/actor regression. Synthetic local child only; never SSH/host access."""
from pathlib import Path
import hashlib
import subprocess
import sys
import ast
import unittest
from scripts import rc6_pre_repair_pause_zero_host_v2 as host
from scripts import rc6_pre_repair_pause_zero_host as old
from scripts import rc6_pre_repair_pause_zero_transport_v2 as transport
from scripts import rc6_pre_repair_pause_zero_core_v2 as core

ROOT=Path(__file__).resolve().parents[1]
def raw(name): return (ROOT/"scripts"/(name+".py")).read_bytes()
def sha(raw): return hashlib.sha256(raw).hexdigest()

def check_exact_successor_sources_and_consumed_hold():
    assert sha(raw("rc6_pre_repair_pause_zero_core_v2")) == host.CORE_PIN
    assert sha(raw("rc6_pre_repair_pause_zero_adapter_v2")) == host.ADAPTER_PIN
    assert sha(old.canonical(old.wire(stage="OBSERVATION"))) == host.FAILED_RECEIPT_SHA
    assert core.OBSERVATION_STAGES <= host.COMPONENT_STAGES
    assert not hasattr(transport, "acquire")

def check_typed_stage_roundtrip(stage):
    component={"schema":"rc6.pre-repair-pause-zero-component.v1","state":"HOLD","stage":stage,
        "real_orders_sent":None,"current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED",
        "mutation_authority":False,"repair_authority":False,"release_authority":False,"automatic_go":False}
    result=host.component_result(component)
    assert transport.decode_wire(host.canonical(result),2)==host.wire(stage=stage)
    assert result["real_orders_sent"] is None
    assert result["repair_authority"] is False

PATCHES=[
    {"schema":old.SCHEMA},{"role":old.ROLE},{"failed_diagnostic_run_id":52863396957},
    {"failed_artifact_id":18287770986},{"failed_receipt_sha256":"0"*64},{"failed_artifact_sha256":"0"*64},
    {"real_orders_sent":False},{"real_orders_sent":1},{"repair_authority":True},{"stage":"raw: secret"},
    {"stage":[]},{"current_binding":"VALIDADO_RUNTIME"},{"server_enforced_read_only":True},
    {"unexpected":"secret"},
]
def check_reject_drift_and_false_elevation(patch):
    with unittest.TestCase().assertRaises(transport.TransportHold):
        transport.decode_wire(host.canonical({**host.wire(),**patch}),0)

BAD_WIRES=[b'{"schema":1,"schema":2}', b'{"state":NaN}', b'x'*4097]
def check_wire_reject_bad(raw_bytes):
    with unittest.TestCase().assertRaises(transport.TransportHold):transport.decode_wire(raw_bytes,2)

def check_v1_wire_rejected_and_v2_success_strict():
    with unittest.TestCase().assertRaises(transport.TransportHold):transport.decode_wire(old.canonical(old.wire(stage="OBSERVATION")),2)
    assert transport.decode_wire(host.canonical(host.wire()),0)==host.wire()
    with unittest.TestCase().assertRaises(transport.TransportHold):transport.decode_wire(host.canonical(host.wire()),2)
    with unittest.TestCase().assertRaises(transport.TransportHold):transport.decode_wire(host.canonical(host.wire(stage="TRANSPORT_SSH_IO")),2)
    assert transport.decode_wire(host.canonical(host.wire(stage="TRANSPORT_SSH_IO")),2,allow_transport=True)==host.wire(stage="TRANSPORT_SSH_IO")

# Reuse the exact existing combined scenario, now run through the actual V2
# host _observe()/main() and strict transport wire. Only local child commands.
# This extension intentionally exercises endpoint boundaries absent in prior test.
_source=ast.parse((ROOT/"tests/test_rc6_pre_repair_pause_zero_combined_v2.py").read_text())
COMBINED_CHILD=next(ast.literal_eval(node.value) for node in _source.body
    if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=="CHILD" for t in node.targets))

CHILD_PREFIX=r"""
import contextlib,hashlib,sys,types,os
h=types.ModuleType("host_v2");sys.modules["host_v2"]=h
exec(compile(HOST,"<exact-host-v2>","exec"),h.__dict__)
h.PREVIOUS_RECEIPT_SHA=hashlib.sha256(b"ancestor-fixture").hexdigest()
h.RUNTIME_SHA=hashlib.sha256(b"runtime-fixture").hexdigest()
"""

# Keep the combined test's real core, adapter, audit and 8 child processes.
# Replace only module setup and the last caller so the actual host entrypoint
# loads the same exact source through its pin-checking memory loader.
START=COMBINED_CHILD.index("# Synthetic identity")
END=COMBINED_CHILD.index("stdin=os.open")
BODY=COMBINED_CHILD[START:END]
CHILD_SUFFIX=r"""
base=h._module
def loader(name,source,pin):
    m=base(name,source,pin)
    if name.endswith("_core"):
        c=m
        return c
    if name.endswith("_adapter"):
        a=m
        return a
    if name.endswith("_identity"):
        m.verify_fixed_account=lambda:None
        m.verify=lambda *args:None
    if name.endswith("_fixed_null"):
        @contextlib.contextmanager
        def streams():
            stdin=os.open("/dev/null",os.O_RDONLY|os.O_CLOEXEC)
            stderr=os.open("/dev/null",os.O_WRONLY|os.O_CLOEXEC)
            try:yield types.SimpleNamespace(streams=lambda:(stdin,stderr))
            finally:os.close(stdin);os.close(stderr)
        m.fixed_null_streams=streams
    return m
# Load actual pinned core and adapter once under host memory loader, then
# install local-only fixture bindings before the actual _observe invocation.
c=base("_fixture_core",CORE,h.CORE_PIN)
a=base("_fixture_adapter",ADAPTER,h.ADAPTER_PIN)
"""
# Setup fixture functions in global child namespace; host._observe still
# calls exact-byte validation via a wrapper when it receives each input.
CHILD_FINISH=r"""
c.MemoryLoader=lambda *args:None
def fixture_loader(name,source,pin):
    h.exact(source,pin)
    if name.endswith("_core"):return c
    if name.endswith("_adapter"):return a
    return loader(name,source,pin)
h._module=fixture_loader
req={"role":h.ROLE,"previous_receipt_sha256":h.PREVIOUS_RECEIPT_SHA,
     "metadata_id":"123456","metadata_region":"nyc1","core":CORE,"adapter":ADAPTER,
     "identity_guard":IDENTITY,"null_guard":NULL,"ancestor_raw":b"ancestor-fixture",
     "runtime_raw":b"runtime-fixture","failed_raw":FAILED_RAW,"canonical_sources":{}}
if MODE=="DRIFT":req["failed_raw"]=b"wrong"
# The synthetic receipts for ancestor/runtime are explicitly identified as
# fixtures. Restore only the previous ancestor wire pin in emitted output;
# verify actual strict wire after the host entrypoint, not a copied decoder.
real_wire=h.wire
def fixture_wire(*,stage=None):
    return {**real_wire(stage=stage),"previous_receipt_sha256":REAL_PREVIOUS}
h.wire=fixture_wire
h.RC6_FIXED_REQUEST=req
rc=h.main()
if MODE=="PASS":assert len(calls)==8
elif MODE=="LEDGER":assert len(calls)==3
elif MODE=="DRIFT":assert not calls
raise SystemExit(rc)
"""

def check_host_entrypoint_real_child_hook(mode,stage):
    # This fixture uses the old wire generator solely to obtain the exact
    # deterministic bytes of the known predecessor HOLD, never as authority.
    identity=(Path(old.__file__).parent/"rc6_droplet_identity_guard.py").read_bytes()
    null=(Path(old.__file__).parent/"rc6_current_metadata_devnull.py").read_bytes()
    fields={"HOST":raw("rc6_pre_repair_pause_zero_host_v2"),"CORE":raw("rc6_pre_repair_pause_zero_core_v2"),
            "ADAPTER":raw("rc6_pre_repair_pause_zero_adapter_v2"),"MODE":mode,
            "IDENTITY":identity,"NULL":null,"FAILED_RAW":old.canonical(old.wire(stage="OBSERVATION")),
            "REAL_PREVIOUS":host.PREVIOUS_RECEIPT_SHA}
    prefix="".join(k+"="+repr(v)+"\n" for k,v in fields.items())
    child=prefix+CHILD_PREFIX+"\nimport pathlib,pwd,json\n"+CHILD_SUFFIX+BODY+CHILD_FINISH
    out=subprocess.run([sys.executable,"-I","-B","-S","-"],input=child.encode(),capture_output=True,timeout=20)
    assert out.returncode==(0 if stage is None else 2),out.stderr.decode(errors="replace")
    result=transport.decode_wire(out.stdout,out.returncode)
    assert result["stage"]==stage
    assert result["real_orders_sent"]==(0 if stage is None else None)
    assert result["repair_authority"] is False

class WireTests(unittest.TestCase):
    def test_exact(self):check_exact_successor_sources_and_consumed_hold()
    def test_stages(self):
        for stage in sorted(host.COMPONENT_STAGES):
            with self.subTest(stage=stage):check_typed_stage_roundtrip(stage)
    def test_drift(self):
        for patch in PATCHES:
            with self.subTest(patch=patch):check_reject_drift_and_false_elevation(patch)
    def test_bad_wire(self):
        for raw_bytes in BAD_WIRES:
            with self.subTest(raw_bytes=raw_bytes):check_wire_reject_bad(raw_bytes)
    def test_versions(self):check_v1_wire_rejected_and_v2_success_strict()
    def test_integration(self):
        for mode,stage in (("PASS",None),("LEDGER","LEDGER"),("DRIFT","REQUEST")):
            with self.subTest(mode=mode):check_host_entrypoint_real_child_hook(mode,stage)

if __name__=="__main__":unittest.main()

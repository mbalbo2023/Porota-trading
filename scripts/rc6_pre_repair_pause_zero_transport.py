"""Fixed bounded transport after NEW protected pre-repair authority. No CLI."""
import json
import os
import selectors
import shlex
import signal
import subprocess
import time

from scripts import rc6_fci_namespace_transport as prior
from scripts import rc6_pre_repair_pause_zero_core as core
from scripts import rc6_pre_repair_pause_zero_host as host

ACTOR="scripts/rc6_pre_repair_pause_zero_host.py"
CORE="scripts/rc6_pre_repair_pause_zero_core.py"
ADAPTER="scripts/rc6_pre_repair_pause_zero_adapter.py"
NULL="scripts/rc6_current_metadata_devnull.py"
MAX_STDIN=512*1024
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

def build_payload(root,new_pins,metadata,ancestor_raw,runtime_raw,canonical_sources):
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
    core.candidate(ancestor_raw,host.PREVIOUS_RECEIPT_SHA)
    core.original_document(runtime_raw)
    core.MemoryLoader(canonical_sources)
    request={"role":host.ROLE,"previous_receipt_sha256":host.PREVIOUS_RECEIPT_SHA,
             "metadata_id":meta_id,"metadata_region":meta_region,"identity_guard":g,"null_guard":n,
             "core":c,"adapter":a,"ancestor_raw":ancestor_raw,"runtime_raw":runtime_raw,
             "canonical_sources":canonical_sources}
    raw=("RC6_FIXED_REQUEST = "+repr(request)+"\n").encode()+actor
    need(0<len(raw)<=MAX_STDIN,stage)
    return raw

def _bounded_exchange(argv,payload,*,_popen=subprocess.Popen):
    flags=prior.SSH_FLAGS
    need(type(argv) is tuple and argv[:1+len(flags)]==('/usr/bin/ssh',*flags)
         and len(argv)==1+len(flags)+7 and argv[-2].startswith('porotaadmin@') and argv[-3]=='--'
         and argv[-4].startswith('UserKnownHostsFile=/tmp/rc6-audit-ssh-')
         and argv[-5]=='-o' and argv[-6].startswith('/tmp/rc6-audit-ssh-') and argv[-7]=='-i'
         and argv[-1]==shlex.join(prior.REMOTE_COMMAND),'TRANSPORT_SSH_COMMAND')
    need(type(payload) is bytes and 0<len(payload)<=MAX_STDIN,'TRANSPORT_PAYLOAD')
    deadline=time.monotonic()+prior.LOCAL_TIMEOUT
    try:
        with _popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    start_new_session=True,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'},cwd='/') as p, selectors.DefaultSelector() as sel:
            try:
                os.set_blocking(p.stdin.fileno(),False);os.set_blocking(p.stdout.fileno(),False)
                sel.register(p.stdin,selectors.EVENT_WRITE,'in');sel.register(p.stdout,selectors.EVENT_READ,'out')
                pos=0;out=bytearray()
                while sel.get_map():
                    wait=deadline-time.monotonic();need(wait>0,'TRANSPORT_SSH_TIMEOUT')
                    for event,_ in sel.select(wait):
                        if event.data=='in':
                            try:pos+=os.write(p.stdin.fileno(),payload[pos:pos+8192])
                            except BlockingIOError:continue
                            if pos==len(payload):sel.unregister(p.stdin);p.stdin.close()
                        else:
                            try:raw=os.read(p.stdout.fileno(),8192)
                            except BlockingIOError:continue
                            if not raw:sel.unregister(p.stdout);p.stdout.close()
                            else:out.extend(raw);need(len(out)<=host.MAX_WIRE,'TRANSPORT_SSH_STDOUT_BOUND')
                need(pos==len(payload),'TRANSPORT_SSH_IO')
                rc=p.wait(timeout=max(.001,deadline-time.monotonic()))
                need(type(rc) is int and rc in (0,2),'TRANSPORT_REMOTE_EXIT')
                need(bool(out),'TRANSPORT_REMOTE_OUTPUT')
                return rc,bytes(out)
            except BaseException:
                if p.poll() is None:
                    try:os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                raise
    except TransportHold:raise
    except subprocess.TimeoutExpired:raise TransportHold('TRANSPORT_SSH_TIMEOUT') from None
    except (OSError,subprocess.SubprocessError):raise TransportHold('TRANSPORT_SSH_IO') from None

def acquire(*,control_repository,manifest,row,env,proof,ancestor_raw,runtime_raw,canonical_sources):
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_ancestor_pre_repair_authority as authority
    guard.verify(control_repository)
    actual=authority.validate_row(manifest,expected_revision_sha256=guard.ANCESTOR_PRE_REPAIR_REVISION_SHA256,
                                  expected_previous_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
                                  managed_stage=True)
    if type(manifest) is not dict or row!=actual:raise ValueError("PRE_REPAIR_AUTHORITY_REQUIRED")
    authority.verify_host_context(control_repository,row,proof)
    stage="TRANSPORT_PAYLOAD"
    try:
        need(type(env) is dict and set(env)==prior.HOST_ALIASES,stage)
        metadata=(env["RC6_EXPECTED_DO_ID"],env["RC6_EXPECTED_DO_REGION"])
        payload=build_payload(control_repository,row["new_files_sha256"],metadata,ancestor_raw,runtime_raw,canonical_sources)
        stage="TRANSPORT_CREDENTIALS"
        remote,user,key,known,verified_metadata=prior._transport_env(env)
        need(verified_metadata==metadata,stage)
        stage="TRANSPORT_SSH_SETUP"
        with prior._ssh_command(remote,user,key,known) as argv:
            stage="TRANSPORT_SSH_IO";rc,raw=_bounded_exchange(argv,payload)
        stage="TRANSPORT_WIRE_VALIDATION";return decode_wire(raw,rc)
    except TransportHold as exc:return transport_hold(exc.stage)
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        return transport_hold(stage)

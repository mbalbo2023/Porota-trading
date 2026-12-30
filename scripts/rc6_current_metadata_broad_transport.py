"""Fixed broader metadata transport. No CLI or dispatch.

A separately reviewed managed one-shot must supply the exact original
failed-physical admission plus the exact independent source row before using
the fixed payload and SSH machinery. Do not call or reuse FCI v1/v2 leases.
"""
import os
import selectors
import shlex
import signal
import subprocess
import time

from scripts import rc6_fci_namespace_transport as prior
from scripts import rc6_current_metadata_broad_host as host
from scripts import rc6_current_metadata_broad_receiver as receiver

ACTOR="scripts/rc6_current_metadata_broad_host.py"
DEVNULL="scripts/rc6_current_metadata_devnull.py"
# Fixed union of three pinned broad modules and the immutable 4.4 KiB FCI
# probe. This role-only ceiling accommodates exact reviewed source+admission;
# it is not a general transport limit or arbitrary request/command input.
MAX_STDIN=88*1024
TRANSPORT_HOLD_SCHEMA="rc6.current-metadata-transport-hold.v1"
TRANSPORT_STAGES=frozenset({"CREDENTIALS","PAYLOAD","SSH_SETUP","SSH_COMMAND","SSH_IO","SSH_TIMEOUT",
                            "SSH_STDOUT_BOUND","REMOTE_EXIT","REMOTE_OUTPUT","WIRE_VALIDATION"})

class TransportHold(ValueError):
    def __init__(self,stage):
        self.stage=stage if stage in TRANSPORT_STAGES else "SSH_IO"
        super().__init__("CURRENT_METADATA_TRANSPORT_"+self.stage+"_UNVERIFIED")

def need(ok,stage):
    if not ok:raise TransportHold(stage)

def transport_hold(stage):
    need(type(stage) is str and stage in TRANSPORT_STAGES,"WIRE_VALIDATION")
    return {"schema":TRANSPORT_HOLD_SCHEMA,"role":host.ROLE,"state":"HOLD","stage":stage,
            "reason":stage+"_UNVERIFIED",**host.ORIGINAL,"historical_integral_audit":"BLOQUEADO",
            "current_binding":"NO_VERIFICADO","real_orders_sent":None}

def build_payload(root,old_pins,successor_pins,new_pins,expected,metadata):
    """Strict fixed bytes construction; no network/materialization."""
    from scripts import rc6_droplet_identity_guard as identity
    from scripts import rc6_failed_physical_current_metadata as meta
    meta.validate_expected(expected)
    need(all(type(x) is dict for x in (old_pins,successor_pins,new_pins)),"PAYLOAD")
    required={ACTOR,*[name.replace(".","/")+".py" for name in host.CONTROL_PINS]}
    need(required<=set(new_pins) and not required&(set(old_pins)|set(successor_pins)),"PAYLOAD")
    need({prior.IDENTITY,prior.PROBE}<=set(old_pins) and DEVNULL in successor_pins
         and not {prior.IDENTITY,prior.PROBE}&(set(successor_pins)|set(new_pins))
         and DEVNULL not in old_pins and DEVNULL not in new_pins,"PAYLOAD")
    meta_id,meta_region=identity.validate_expected_identity(*metadata)
    actor=prior.exact_bytes(root,ACTOR,new_pins)
    ident=prior.exact_bytes(root,prior.IDENTITY,old_pins)
    probe=prior.exact_bytes(root,prior.PROBE,old_pins)
    devnull=prior.exact_bytes(root,DEVNULL,successor_pins)
    need(prior.digest(ident)==host.IDENTITY_PIN and prior.digest(devnull)==host.DEVNULL_PIN
         and prior.digest(probe)==host.PROBE_PIN,"PAYLOAD")
    controls={}
    for name,pin in host.CONTROL_PINS.items():
        source=prior.exact_bytes(root,name.replace(".","/")+".py",new_pins)
        need(prior.digest(source)==pin,"PAYLOAD")
        controls[name]=source
    request={"expected":expected,"metadata_id":meta_id,"metadata_region":meta_region,"metadata_sources":controls,
             "identity_guard":ident,"devnull_source":devnull,"probe_source":probe,"diagnostic_role":host.ROLE}
    payload=("RC6_FIXED_REQUEST = "+repr(request)+"\n").encode()+actor
    need(0<len(payload)<=MAX_STDIN,"PAYLOAD")
    return payload

def _bounded_exchange(argv,payload,*,_popen=subprocess.Popen):
    flags=prior.SSH_FLAGS
    need(type(argv) is tuple and argv[:1+len(flags)]==('/usr/bin/ssh',*flags)
         and len(argv)==1+len(flags)+7
         and argv[-2].startswith('porotaadmin@') and argv[-3]=='--'
         and argv[-4].startswith('UserKnownHostsFile=/tmp/rc6-audit-ssh-')
         and argv[-5]=='-o' and argv[-6].startswith('/tmp/rc6-audit-ssh-') and argv[-7]=='-i'
         and argv[-1]==shlex.join(prior.REMOTE_COMMAND),'SSH_COMMAND')
    need(type(payload) is bytes and 0<len(payload)<=MAX_STDIN,'PAYLOAD')
    deadline=time.monotonic()+prior.LOCAL_TIMEOUT
    # No raw stderr, inherited agent/proxy, arbitrary command, shell or
    # background surviving process. Always capture exact exit plus bytes;
    # actor HOLD (2) is never a success and never accepted as a success wire.
    try:
        with _popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    start_new_session=True,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'},cwd='/') as p, selectors.DefaultSelector() as sel:
            try:
                os.set_blocking(p.stdin.fileno(),False);os.set_blocking(p.stdout.fileno(),False)
                sel.register(p.stdin,selectors.EVENT_WRITE,'in');sel.register(p.stdout,selectors.EVENT_READ,'out')
                pos=0;out=bytearray()
                while sel.get_map():
                    wait=deadline-time.monotonic();need(wait>0,'SSH_TIMEOUT')
                    for event,_ in sel.select(wait):
                        if event.data=='in':
                            try:pos+=os.write(p.stdin.fileno(),payload[pos:pos+8192])
                            except BlockingIOError:continue
                            if pos==len(payload):sel.unregister(p.stdin);p.stdin.close()
                        else:
                            try:raw=os.read(p.stdout.fileno(),8192)
                            except BlockingIOError:continue
                            if not raw:sel.unregister(p.stdout);p.stdout.close()
                            else:out.extend(raw);need(len(out)<=prior.MAX_STDOUT,'SSH_STDOUT_BOUND')
                need(pos==len(payload),'SSH_IO')
                rc=p.wait(timeout=max(.001,deadline-time.monotonic()))
                need(type(rc) is int and rc in (0,2),'REMOTE_EXIT')
                need(bool(out),'REMOTE_OUTPUT')
                return rc,bytes(out)
            except BaseException:
                if p.poll() is None:
                    try:os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                raise
    except TransportHold:raise
    except subprocess.TimeoutExpired:raise TransportHold('SSH_TIMEOUT') from None
    except (OSError,subprocess.SubprocessError):raise TransportHold('SSH_IO') from None


def decode_wire(raw,returncode):
    try:return receiver.decode_wire(raw,returncode)
    except receiver.BroadHold:raise TransportHold("WIRE_VALIDATION") from None


def acquire(*,control_repository,manifest,row,expected,env,proof):
    """Only the separately reviewed exact broad source authority can enter SSH."""
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_current_metadata_broad_authority as authority
    from scripts import rc6_fci_namespace_authority as original
    from scripts import rc6_fci_namespace_authority_v2 as v2
    guard.verify(control_repository)
    actual=authority.validate_row(manifest,expected_revision_sha256=guard.CURRENT_METADATA_BROAD_REVISION_SHA256,
                expected_v2_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
    if type(manifest) is not dict or row!=actual:raise ValueError("BROAD_METADATA_AUTHORITY_REQUIRED")
    authority.verify_host_context(control_repository,row,expected,proof)
    stage="CREDENTIALS"
    try:
        host,user,key,known,metadata=prior._transport_env(env)
        stage="PAYLOAD"
        payload=build_payload(control_repository,manifest[original.REVISION]["files_sha256"],
                              manifest[v2.REVISION]["new_files_sha256"],row["new_files_sha256"],expected,metadata)
        stage="SSH_SETUP"
        with prior._ssh_command(host,user,key,known) as argv:
            stage="SSH_IO";rc,raw=_bounded_exchange(argv,payload)
        stage="WIRE_VALIDATION";return decode_wire(raw,rc)
    except TransportHold as exc:return transport_hold(exc.stage)
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        return transport_hold(stage)

"""One bounded fixed SSH exchange after new exact authority, never old actor lease."""
import os
import selectors
import shlex
import signal
import subprocess
import time
from scripts import rc6_fci_namespace_transport as prior
from scripts import rc6_ancestor_metadata_host as host
from scripts import rc6_ancestor_metadata_receiver as receiver

ACTOR="scripts/rc6_ancestor_metadata_host.py"
MODE="scripts/rc6_ancestor_mode_metadata.py"
DISK="scripts/rc6_ancestor_disk_metadata.py"
MAX_STDIN=48*1024
TRANSPORT_HOLD_SCHEMA="rc6.ancestor-metadata-transport-hold.v1"
STAGES=frozenset(("CREDENTIALS","PAYLOAD","SSH_SETUP","SSH_COMMAND","SSH_IO","SSH_TIMEOUT","SSH_STDOUT_BOUND",
                  "REMOTE_EXIT","REMOTE_OUTPUT","WIRE_VALIDATION"))
class TransportHold(ValueError):
    def __init__(self,stage):
        self.stage=stage if stage in STAGES else "SSH_IO"
        super().__init__("ANCESTOR_METADATA_TRANSPORT_"+self.stage+"_UNVERIFIED")
def need(ok,stage):
    if not ok:raise TransportHold(stage)
def transport_hold(stage):
    need(stage in STAGES,"WIRE_VALIDATION")
    return {**host._fixed(TRANSPORT_HOLD_SCHEMA,"HOLD"),"stage":stage,"reason":stage+"_UNVERIFIED"}

def build_payload(root,old_pins,new_pins,metadata):
    from scripts import rc6_droplet_identity_guard as identity
    need(type(old_pins) is dict and type(new_pins) is dict and {ACTOR,MODE,DISK}<=set(new_pins)
         and prior.IDENTITY in old_pins and not {ACTOR,MODE,DISK}&set(old_pins) and prior.IDENTITY not in new_pins,"PAYLOAD")
    meta_id,meta_region=identity.validate_expected_identity(*metadata)
    actor=prior.exact_bytes(root,ACTOR,new_pins);m=prior.exact_bytes(root,MODE,new_pins);d=prior.exact_bytes(root,DISK,new_pins)
    g=prior.exact_bytes(root,prior.IDENTITY,old_pins)
    need(prior.digest(m)==host.MODE_PIN and prior.digest(d)==host.DISK_PIN and prior.digest(g)==host.IDENTITY_PIN,"PAYLOAD")
    request={"role":host.ROLE,"previous_receipt_sha256":host.PREVIOUS_RECEIPT_SHA,"metadata_id":meta_id,
             "metadata_region":meta_region,"identity_guard":g,"mode_source":m,"disk_source":d}
    raw=("RC6_FIXED_REQUEST = "+repr(request)+"\n").encode()+actor
    need(0<len(raw)<=MAX_STDIN,"PAYLOAD");return raw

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


def acquire(*,control_repository,manifest,row,env,proof):
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_ancestor_metadata_authority as authority
    from scripts import rc6_fci_namespace_authority as legacy_source
    guard.verify(control_repository)
    actual=authority.validate_row(manifest,expected_revision_sha256=guard.ANCESTOR_METADATA_REVISION_SHA256,
       expected_previous_revision_sha256=guard.FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,managed_stage=True)
    if type(manifest) is not dict or row!=actual:raise ValueError("ANCESTOR_METADATA_AUTHORITY_REQUIRED")
    authority.verify_host_context(control_repository,row,proof)
    stage="CREDENTIALS"
    try:
        remote,user,key,known,metadata=prior._transport_env(env)
        stage="PAYLOAD";payload=build_payload(control_repository,manifest[legacy_source.REVISION]["files_sha256"],row["new_files_sha256"],metadata)
        stage="SSH_SETUP"
        with prior._ssh_command(remote,user,key,known) as argv:
            stage="SSH_IO";rc,raw=_bounded_exchange(argv,payload)
        stage="WIRE_VALIDATION";return receiver.decode_wire(raw,rc)
    except TransportHold as exc:return transport_hold(exc.stage)
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        return transport_hold(stage)

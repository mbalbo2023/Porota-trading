"""Successor fixed FCI namespace SSH transport, no generic remote command.

Reuse the consumed, immutable v1 transport's reviewed SSH arguments, credential
handling, source byte checker and strict success decoder. New transport accepts
only the new separately governed one-shot lease and the matching v2 wire.
"""
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import time

from scripts import rc6_fci_namespace_transport as prior

ACTOR='scripts/rc6_fci_namespace_host_v2.py'
DEVNULL='scripts/rc6_current_metadata_devnull.py'
TRANSPORT_HOLD_SCHEMA='rc6.fci-diagnostic-transport-hold.v2'
TRANSPORT_STAGES=frozenset({'CREDENTIALS','PAYLOAD','SSH_SETUP','SSH_COMMAND','SSH_IO','SSH_TIMEOUT',
                            'SSH_STDOUT_BOUND','REMOTE_EXIT','REMOTE_OUTPUT','WIRE_VALIDATION'})


class TransportHold(ValueError):
    def __init__(self,stage):
        self.stage=stage if stage in TRANSPORT_STAGES else 'SSH_IO'
        super().__init__('FCI_NAMESPACE_TRANSPORT_'+self.stage+'_UNVERIFIED')


def need(ok,stage):
    if not ok:raise TransportHold(stage)


def transport_hold(stage):
    from scripts import rc6_fci_namespace_host_v2 as host
    need(stage in TRANSPORT_STAGES,'WIRE_VALIDATION')
    return {'schema':TRANSPORT_HOLD_SCHEMA,'role':host.ROLE,'state':'HOLD','stage':stage,
            'reason':stage+'_UNVERIFIED',**host.ORIGINAL,
            'current_binding':'NO_VERIFICADO','real_orders_sent':None}


def _build(root,old_pins,new_pins,expected,metadata):
    from scripts import rc6_droplet_identity_guard as identity
    from scripts import rc6_fci_namespace_admission as admission
    from scripts import rc6_fci_namespace_host_v2 as host
    need(type(expected) is dict and expected.get('schema')=='rc6.fci-failed-physical-diagnostic-admission.v1'
         and expected.get('role')==admission.ROLE and expected.get('state')=='BLOCKED_RELEASE_PHYSICAL_ONLY'
         and expected.get('source_sha')==admission.SOURCE and expected.get('source_tree')==admission.TREE
         and expected.get('runtime_receipt_sha256')==admission.RUNTIME_DIGEST
         and expected.get('original_promotion_run_id')==admission.RUN
         and expected.get('host_procedure')=='BLOQUEADO' and expected.get('integral_audit')=='BLOQUEADO'
         and expected.get('current_runtime_state')=='NO_VERIFICADO'
         and all(expected.get(k) is False for k in ('release_authority','admission_authority','mutation_authority','automatic_go')),
         'PAYLOAD')
    need(type(old_pins) is dict and type(new_pins) is dict and not set(old_pins)&set(new_pins),'PAYLOAD')
    meta_id,meta_region=identity.validate_expected_identity(*metadata)
    actor=prior.exact_bytes(root,ACTOR,new_pins)
    probe=prior.exact_bytes(root,prior.PROBE,old_pins)
    ident=prior.exact_bytes(root,prior.IDENTITY,old_pins)
    devnull=prior.exact_bytes(root,DEVNULL,new_pins)
    need(prior.digest(probe)==host.PROBE_PIN and prior.digest(ident)==host.IDENTITY_PIN
         and prior.digest(devnull)==host.DEVNULL_PIN,'PAYLOAD')
    request={'expected':expected,'metadata_id':meta_id,'metadata_region':meta_region,'probe_source':probe,
             'identity_guard':ident,'devnull_source':devnull,'diagnostic_role':host.ROLE}
    payload=('RC6_FIXED_REQUEST = '+repr(request)+'\n').encode()+actor
    need(0<len(payload)<=prior.MAX_STDIN,'PAYLOAD')
    return payload


def _bounded_exchange(argv,payload,*,_popen=subprocess.Popen):
    flags=prior.SSH_FLAGS
    need(type(argv) is tuple and argv[:1+len(flags)]==('/usr/bin/ssh',*flags)
         and len(argv)==1+len(flags)+7
         and argv[-2].startswith('porotaadmin@') and argv[-3]=='--'
         and argv[-4].startswith('UserKnownHostsFile=/tmp/rc6-audit-ssh-')
         and argv[-5]=='-o' and argv[-6].startswith('/tmp/rc6-audit-ssh-') and argv[-7]=='-i'
         and argv[-1]==shlex.join(prior.REMOTE_COMMAND),'SSH_COMMAND')
    need(type(payload) is bytes and 0<len(payload)<=prior.MAX_STDIN,'PAYLOAD')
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


def _strict_wire(raw):
    need(type(raw) is bytes and 0<len(raw)<=prior.MAX_STDOUT,'WIRE_VALIDATION')
    def pairs(items):
        out={}
        for k,v in items:need(k not in out,'WIRE_VALIDATION');out[k]=v
        return out
    def bad(_):raise TransportHold('WIRE_VALIDATION')
    x=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
    need(type(x) is dict and raw==json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode(),'WIRE_VALIDATION')
    return x


def decode_wire(raw,returncode):
    from scripts import rc6_fci_namespace_host_v2 as host
    try:
        need(type(returncode) is int and returncode in (0,2),'WIRE_VALIDATION')
        x=_strict_wire(raw)
        need(x.get('role')==host.ROLE,'WIRE_VALIDATION')
        if returncode==2:
            stage=x.get('stage')
            need(type(stage) is str and stage in host.HOST_STAGES,'WIRE_VALIDATION')
            expected=host.host_hold(stage)
            need(set(x)==set(expected) and all(type(x[k]) is type(v) and x[k]==v for k,v in expected.items()),'WIRE_VALIDATION')
            return x
        need(x.get('schema')==host.SUCCESS_SCHEMA,'WIRE_VALIDATION')
        # Delegate every original successful physical binding field and the
        # exact metadata-only receipt to immutable proved v1 receiver, after
        # checking the separate v2 role and exact exit pairing. Do not reuse
        # its authorization/acquire path or consume old one-shot authority.
        old=dict(x);old.pop('role');old['schema']='rc6.fci-diagnostic-host-wire.v1'
        checked=prior.decode_wire(json.dumps(old,sort_keys=True,separators=(',',':'),allow_nan=False).encode())
        need(checked==old,'WIRE_VALIDATION')
        return x
    except TransportHold:raise
    except (ValueError,TypeError,UnicodeError,RecursionError,KeyError,OverflowError):
        raise TransportHold('WIRE_VALIDATION') from None


def acquire(*,control_repository,manifest,row,expected,env,proof):
    # An unqualified runner is not an authenticated diagnosis or an actor
    # receipt. Strict reviewed authority is required before *any* SSH setup.
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_fci_namespace_authority as old_authority
    from scripts import rc6_fci_namespace_authority_v2 as authority
    guard.verify(control_repository)
    authority.validate_row(manifest,expected_revision_sha256=guard.FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=True)
    if type(manifest) is not dict or row!=manifest[authority.REVISION]:
        raise ValueError('FCI_V2_AUTHORITY_REQUIRED')
    authority.verify_host_context(control_repository,row,expected,proof)
    stage='CREDENTIALS'
    try:
        host,user,key,known,metadata=prior._transport_env(env)
        stage='PAYLOAD'
        payload=_build(control_repository,manifest[old_authority.REVISION]['files_sha256'],row['new_files_sha256'],expected,metadata)
        stage='SSH_SETUP'
        with prior._ssh_command(host,user,key,known) as argv:
            stage='SSH_IO'
            rc,raw=_bounded_exchange(argv,payload)
        stage='WIRE_VALIDATION'
        return decode_wire(raw,rc)
    except TransportHold as exc:
        return transport_hold(exc.stage)
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        return transport_hold(stage)

"""INACTIVE single-SSH fixed observer transport, no generic remote command.

A final reviewed protected-main authority must supply the strict original
admission and exact source pins. No CLI, dispatch, stage, SCP, claims or rearm.
"""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import selectors
import shlex
import signal
import subprocess
import tempfile
import time

BASE='c2c334897bb9579256586529d4fa72b6b91bc2ee'
ACTOR='scripts/rc6_fci_namespace_host.py'
PROBE='scripts/rc6_fci_namespace_probe.py'
IDENTITY='scripts/rc6_droplet_identity_guard.py'
MAX_SOURCE_BYTES=256*1024
MAX_STDIN=64*1024
MAX_STDOUT=16384
REMOTE_TIMEOUT=150
LOCAL_TIMEOUT=160
REMOTE_COMMAND=('/usr/bin/timeout','--signal=TERM','--kill-after=3s',str(REMOTE_TIMEOUT)+'s',
                '/usr/bin/python3','-I','-B','-S','-')
# Exact existing canonical SSH hardening + explicit no forwarding/TTY for
# this observation-only role. No SCP command or reusable ssh accessor.
SSH_FLAGS=('-F','/dev/null','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','IdentityAgent=none',
    '-o','StrictHostKeyChecking=yes','-o','GlobalKnownHostsFile=/dev/null',
    '-o','UpdateHostKeys=no','-o','VerifyHostKeyDNS=no','-o','KnownHostsCommand=none',
    '-o','PreferredAuthentications=publickey','-o','PubkeyAuthentication=yes','-o','PasswordAuthentication=no',
    '-o','KbdInteractiveAuthentication=no','-o','GSSAPIAuthentication=no','-o','HostbasedAuthentication=no',
    '-o','ControlMaster=no','-o','ControlPath=none','-o','ProxyCommand=none','-o','ProxyJump=none',
    '-o','ConnectTimeout=10','-o','ServerAliveInterval=15','-o','ServerAliveCountMax=3',
    '-o','ClearAllForwardings=yes','-o','RequestTTY=no','-o','ForwardAgent=no','-o','ForwardX11=no',
    '-o','PermitLocalCommand=no','-o','Tunnel=no','-o','ConnectionAttempts=1','-o','LogLevel=ERROR')
HOST_ALIASES={'DO_HOST','DO_USER','DO_SSH_KEY','DO_KNOWN_HOSTS','RC6_EXPECTED_DO_ID','RC6_EXPECTED_DO_REGION'}


class TransportHold(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise TransportHold('POSTDEPLOY_TRANSPORT_'+reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def exact_bytes(root,rel,pins):
    root=Path(root); p=root
    need(rel in pins and type(pins[rel]) is str and len(pins[rel])==64,'SOURCE_PIN')
    for path in Path(rel).parts:
        need(path not in ('.','..','/'),'SOURCE_PATH')
        p=p/path; need(not p.is_symlink(),'SOURCE_PATH')
    need(p.is_file() and p.stat().st_nlink==1 and 0<p.stat().st_size<=MAX_SOURCE_BYTES,'SOURCE_PATH')
    raw=p.read_bytes()
    need(digest(raw)==pins[rel],'SOURCE_BYTES')
    return raw


def _build(root,pins,expected,metadata):
    from scripts import rc6_droplet_identity_guard as identity
    from scripts import rc6_fci_namespace_admission as admission
    need(type(expected) is dict and expected.get('schema')=='rc6.fci-failed-physical-diagnostic-admission.v1'
         and expected.get('state')=='BLOCKED_RELEASE_PHYSICAL_ONLY' and expected.get('source_sha')==admission.SOURCE
         and expected.get('source_tree')==admission.TREE and expected.get('runtime_receipt_sha256')==admission.RUNTIME_DIGEST
         and expected.get('host_procedure')=='BLOQUEADO' and expected.get('integral_audit')=='BLOQUEADO'
         and all(expected.get(k) is False for k in ('release_authority','admission_authority','mutation_authority','automatic_go')),
         'ORIGINAL_FAILURE_REQUIRED')
    meta_id,meta_region=identity.validate_expected_identity(*metadata)
    actor=exact_bytes(root,ACTOR,pins)
    request={'expected':expected,'metadata_id':meta_id,'metadata_region':meta_region,
             'probe_source':exact_bytes(root,PROBE,pins),'identity_guard':exact_bytes(root,IDENTITY,pins)}
    payload=('RC6_FIXED_REQUEST = '+repr(request)+'\n').encode()+actor
    need(len(payload)<=MAX_STDIN,'STDIN_BOUND')
    return payload


def _transport_env(env):
    from scripts.porota_actions_host import connection_values
    from scripts import rc6_droplet_identity_guard as identity
    # Production aliases only; no token or other production secret available.
    need(type(env) is dict and set(env)==HOST_ALIASES,'CREDENTIAL_SCOPE')
    host,user,key,known=connection_values(env)
    meta=identity.validate_expected_identity(env['RC6_EXPECTED_DO_ID'],env['RC6_EXPECTED_DO_REGION'])
    return host,user,key,known,meta


@contextmanager
def _ssh_command(host,user,key,known):
    # Runner-only temporary credential files, never transferred or logged.
    with tempfile.TemporaryDirectory(prefix='rc6-audit-ssh-',dir='/tmp') as tmp:
        keypath=Path(tmp)/'key'; hostpath=Path(tmp)/'known_hosts'
        for p,value in ((keypath,key),(hostpath,known)):
            fd=os.open(p,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                f.write(value.rstrip()+'\n'); os.fchmod(f.fileno(),0o600)
        yield ('/usr/bin/ssh',*SSH_FLAGS,'-i',str(keypath),'-o','UserKnownHostsFile='+str(hostpath),
               '--',user+'@'+host,shlex.join(REMOTE_COMMAND))


def _bounded_exchange(argv,payload,*,_popen=subprocess.Popen):
    need(type(argv) is tuple and argv[:1+len(SSH_FLAGS)]==('/usr/bin/ssh',*SSH_FLAGS)
         and len(argv)==1+len(SSH_FLAGS)+7
         and argv[-2].startswith('porotaadmin@') and argv[-3]=='--'
         and argv[-4].startswith('UserKnownHostsFile=/tmp/rc6-audit-ssh-')
         and argv[-5]=='-o' and argv[-6].startswith('/tmp/rc6-audit-ssh-') and argv[-7]=='-i'
         and argv[-1]==shlex.join(REMOTE_COMMAND),'COMMAND_SCOPE')
    need(type(payload) is bytes and 0<len(payload)<=MAX_STDIN,'STDIN_BOUND')
    # Only internal command builder may call this seam. No shell, raw stderr,
    # inherited agent/proxy environment or background surviving process.
    deadline=time.monotonic()+LOCAL_TIMEOUT
    with _popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                start_new_session=True,env={'PATH':'/usr/bin:/bin','LC_ALL':'C'},cwd='/') as p, selectors.DefaultSelector() as sel:
        try:
            os.set_blocking(p.stdin.fileno(),False);os.set_blocking(p.stdout.fileno(),False)
            sel.register(p.stdin,selectors.EVENT_WRITE,'in');sel.register(p.stdout,selectors.EVENT_READ,'out')
            pos=0; out=bytearray()
            while sel.get_map():
                wait=deadline-time.monotonic();need(wait>0,'TIMEOUT')
                for event,_ in sel.select(wait):
                    if event.data=='in':
                        try: pos+=os.write(p.stdin.fileno(),payload[pos:pos+8192])
                        except BlockingIOError: continue
                        if pos==len(payload):sel.unregister(p.stdin);p.stdin.close()
                    else:
                        try: raw=os.read(p.stdout.fileno(),8192)
                        except BlockingIOError: continue
                        if not raw:sel.unregister(p.stdout);p.stdout.close()
                        else:out.extend(raw);need(len(out)<=MAX_STDOUT,'STDOUT_BOUND')
            need(pos==len(payload) and p.wait(timeout=max(.001,deadline-time.monotonic()))==0,'REMOTE_HOLD')
            need(bool(out),'OUTPUT_REQUIRED')
            return bytes(out)
        except (OSError,subprocess.SubprocessError,TransportHold):
            if p.poll() is None:
                try: os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError: pass
            raise TransportHold('POSTDEPLOY_TRANSPORT_UNVERIFIED') from None


def decode_wire(raw):
    from scripts import rc6_fci_namespace_probe as probe
    from scripts import rc6_fci_namespace_admission as a
    need(type(raw) is bytes and 0<len(raw)<=MAX_STDOUT,'WIRE_BOUND')
    def pairs(items):
        out={}
        for k,v in items:need(k not in out,'WIRE_DUPLICATE');out[k]=v
        return out
    def bad(_):raise TransportHold('POSTDEPLOY_TRANSPORT_WIRE_INVALID')
    try:
        x=json.loads(raw,object_pairs_hook=pairs,parse_constant=bad)
        fixed={'schema':'rc6.fci-diagnostic-host-wire.v1','original_promotion_run_id':a.RUN,
               'runtime_receipt_sha256':a.RUNTIME_DIGEST,'source_sha':a.SOURCE,'source_tree':a.TREE,
               'historical_host_procedure':'BLOQUEADO','current_binding':'OBSERVED_EXACT_PHYSICAL_PAPER_ZERO_PAUSE',
               'physical_sidecar_changes':'NO_VERIFICADO','server_enforced_read_only':False,'real_orders_sent':0,
               'refresh_authority':False,'archive_authority':False,'mutation_authority':False,'automatic_go':False}
        need(type(x) is dict and set(x)==set(fixed)|{'receipt'} and all(type(x[k]) is type(v) and x[k]==v for k,v in fixed.items()),'WIRE_SCOPE')
        r=x['receipt']; rf={'schema':probe.SCHEMA,'state':'OBSERVED_METADATA_ONLY','collector_root_effective':'FORCED_CANONICAL',
            'effective_fci_failure_cause':'NO_VERIFICADO','content_reads':0,'content_hashes':0,'writes':0,'provider_calls':0,
            'refresh_authority':False,'archive_authority':False,'deletion_authority':False,'runtime_authority':False,
            'server_enforced_read_only':False,'automatic_go':False}
        need(type(r) is dict and set(r)==set(rf)|{'files','legacy_env_present','observer_root_config','observer_cache_config','possible_writer_root_blockers'}
             and all(type(r[k]) is type(v) and r[k]==v for k,v in rf.items()),'RECEIPT_SCOPE')
        need(type(r['files']) is dict and set(r['files'])==set(probe.FILES)|set(probe.LEGACY_FILES)
             and type(r['legacy_env_present']) is dict and set(r['legacy_env_present'])==set(probe.LEGACY_ENV)
             and all(type(v) is bool for v in r['legacy_env_present'].values())
             and r['observer_root_config'] in ('DEFAULT','CANONICAL','NONCANONICAL')
             and r['observer_cache_config'] in ('DEFAULT','CANONICAL','LEGACY','NONCANONICAL'),'RECEIPT_NAMESPACE')
        for m in r['files'].values():
            need(type(m) is dict and set(m)=={'present','kind','single_link','owner_matches'} and type(m['present']) is bool,'FILE_ROW')
            if not m['present']:need(m=={'present':False,'kind':'MISSING','single_link':None,'owner_matches':None},'FILE_ROW')
            else:need(m['kind'] in ('REGULAR','SYMLINK','DIRECTORY','OTHER') and type(m['single_link']) is bool and type(m['owner_matches']) is bool,'FILE_ROW')
        expected=[]
        if any(r['legacy_env_present'].values()):expected.append('IOL_OBSERVATION_RETIRED_CONFIGURATION')
        if r['observer_cache_config'] not in ('DEFAULT','CANONICAL'):expected.append('IOL_OBSERVATION_WRITER_CACHE_CONFLICT_OR_RETIRED_PATH')
        if any(r['files'][k]['present'] for k in probe.LEGACY_FILES):expected.append('IOL_OBSERVATION_CUSTODY_REQUIRED')
        if any(r['files'][k]['present'] and (r['files'][k]['kind']!='REGULAR' or r['files'][k]['single_link'] is not True) for k in probe.FILES):expected.append('IOL_OBSERVATION_CANONICAL_PATH_UNSAFE')
        need(r['possible_writer_root_blockers']==expected,'BLOCKER_CONTRADICTION')
        return x
    except (ValueError,TypeError,UnicodeError,RecursionError,KeyError):
        raise TransportHold('POSTDEPLOY_TRANSPORT_WIRE_INVALID') from None


def acquire(*,control_repository,row,expected,env,proof):
    # No access before exact one-shot source/lease and original evidence validation.
    from scripts import rc6_workflow_authority_guard as guard
    from scripts import rc6_fci_namespace_authority as authority
    try:
        guard.verify(control_repository)
        authority.validate_row(row,expected_revision_sha256=guard.FCI_NAMESPACE_REVISION_SHA256)
        authority.verify_host_context(control_repository,row,expected,proof)
        host,user,key,known,metadata=_transport_env(env)
        payload=_build(control_repository,row['files_sha256'],expected,metadata)
        with _ssh_command(host,user,key,known) as argv:
            raw=_bounded_exchange(argv,payload)
        return decode_wire(raw)
    except TransportHold:raise
    except (ValueError,OSError,RuntimeError,KeyError,TypeError,AttributeError,ImportError,OverflowError,subprocess.SubprocessError):
        raise TransportHold('POSTDEPLOY_TRANSPORT_UNVERIFIED') from None

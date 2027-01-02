"""Source-only proposed account-stage transport. Not installed or dispatchable.

No generic remote command entrypoint, no CLI, no current authorization. Future
protected Actions caller must independently enforce lease and successor guard.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager, ExitStack
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import signal
import stat
import subprocess
import tempfile
import time
import types

SCHEMA="rc6.account-stage-transport.v1"
WIRE_SCHEMA="rc6.account-stage-wire.v1"
MAX_OUT=65536
MAX_ERR=4096
MAX_IN=131072
DEADLINE=20
IDENTITY_PATH="scripts/rc6_droplet_identity_guard.py"
PAYLOAD_PATH="scripts/rc6_managed_account_stage_metadata.py"
TEMPLATE_PATH="scripts/rc6_account_stage_remote_envelope.py"
SOURCE_PINS={
    IDENTITY_PATH:"b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc",
    PAYLOAD_PATH:"7e4ddc14249389884df93f7ca62603e46d8ebcbc5e7cd5016e240954e8d15830",
    TEMPLATE_PATH:"163d79c9d4a2be4fccca1f7282552b98ab282c4b26afa319e099c650cc994ffb",
}
WORKFLOW="mbalbo2023/Porota-trading/.github/workflows/porota-rootless-host-production.yml@refs/heads/main"
OPERATION="inspect-account-stage-metadata"
BASE_CONTEXT={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted",
              "GITHUB_REPOSITORY":"mbalbo2023/Porota-trading","GITHUB_REPOSITORY_ID":"1338680554",
              "GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"workflow_dispatch",
              "GITHUB_ACTOR":"mbalbo2023","GITHUB_TRIGGERING_ACTOR":"mbalbo2023",
              "GITHUB_ACTOR_ID":"151845499","GITHUB_RUN_ATTEMPT":"1","GITHUB_WORKFLOW_REF":WORKFLOW}
HOLD_CODES=frozenset(("SOURCE_PIN","SOURCE_SCOPE","SOURCE_IO","CONTEXT_UNVERIFIED","CONFIG_UNVERIFIED",
    "INPUT_BOUND","TRANSPORT_IO","TRANSPORT_TIMEOUT","TRANSPORT_OUTPUT_BOUND","TRANSPORT_ERROR",
    "WIRE_UNVERIFIED","IDENTITY_UNVERIFIED","PAYLOAD_UNVERIFIED","PROBE_HOLD","SELECTORS_UNVERIFIED","WIRE_BOUND"))

class Hold(ValueError):pass

def need(condition,reason):
    if not condition:raise Hold(reason)

def sha(raw):return hashlib.sha256(raw).hexdigest()

def json_exact(raw,limit,reason):
    need(type(raw) is bytes and 0<len(raw)<=limit,reason)
    def pairs(rows):
        d=dict(rows);need(len(d)==len(rows),reason);return d
    def const(_):raise Hold(reason)
    try:return json.loads(raw,object_pairs_hook=pairs,parse_constant=const)
    except Hold:raise
    except (ValueError,TypeError,RecursionError,OverflowError):raise Hold(reason) from None

def action_coordinates(env,event_raw):
    # Defense in depth only; these variables cannot replace trusted GitHub
    # source admission, production environment and independent lease.
    need(all(env.get(k)==v for k,v in BASE_CONTEXT.items()),"CONTEXT_UNVERIFIED")
    commit=env.get("GITHUB_SHA");workflow=env.get("GITHUB_WORKFLOW_SHA");run=env.get("GITHUB_RUN_ID")
    need(type(commit) is str and re.fullmatch(r"[0-9a-f]{40}",commit) and workflow==commit
         and type(run) is str and re.fullmatch(r"[1-9][0-9]{0,19}",run),"CONTEXT_UNVERIFIED")
    event=json_exact(event_raw,MAX_IN,"CONTEXT_UNVERIFIED")
    need(type(event) is dict and event.get("inputs")=={"operation":OPERATION},"CONTEXT_UNVERIFIED")
    return {"run_id":run,"run_attempt":1,"source_sha":commit,"workflow_sha":workflow,
            "workflow_ref":WORKFLOW,"operation":OPERATION}

def read_exact_sources(root):
    flags=os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW
    dirs=flags|os.O_DIRECTORY
    root=Path(root).absolute()
    need(not any(p.is_symlink() for p in (root,*root.parents)),"SOURCE_IO")
    try:
        with ExitStack() as stack:
            r=os.open(root,dirs);stack.callback(os.close,r)
            scripts=os.open("scripts",dirs,dir_fd=r);stack.callback(os.close,scripts)
            raws={}
            for name,pin in SOURCE_PINS.items():
                fd=os.open(name.split("/")[1],flags|os.O_NONBLOCK,dir_fd=scripts);stack.callback(os.close,fd)
                st=os.fstat(fd)
                need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and 0<st.st_size<=MAX_IN,"SOURCE_IO")
                with os.fdopen(fd,"rb",closefd=False) as f:raw=f.read(MAX_IN+1)
                end=os.fstat(fd)
                coords=lambda m:(m.st_dev,m.st_ino,m.st_size,m.st_mtime_ns,m.st_ctime_ns)
                need(coords(st)==coords(end) and len(raw)==st.st_size and sha(raw)==pin,"SOURCE_PIN")
                raws[name]=raw
            return raws
    except OSError:raise Hold("SOURCE_IO") from None

def build_wire_program(raws):
    need(type(raws) is dict and set(raws)==set(SOURCE_PINS),"SOURCE_SCOPE")
    for name,pin in SOURCE_PINS.items():
        need(type(raws[name]) is bytes and sha(raws[name])==pin,"SOURCE_PIN")
    raw=(b"IDENTITY_B64="+repr(base64.b64encode(raws[IDENTITY_PATH])).encode("ascii")+b"\n"+
         b"PAYLOAD_B64="+repr(base64.b64encode(raws[PAYLOAD_PATH])).encode("ascii")+b"\n"+raws[TEMPLATE_PATH])
    need(len(raw)<=MAX_IN,"INPUT_BOUND")
    return raw

def config_values(env):
    host,user,key,known=(env.get(k,"") for k in ("DO_HOST","DO_USER","DO_SSH_KEY","DO_KNOWN_HOSTS"))
    eid,region=env.get("RC6_EXPECTED_DO_ID"),env.get("RC6_EXPECTED_DO_REGION")
    # Exact existing accepted config grammar; no fallback or user-provided
    # operation fields. Protected workflow supplies these six secret aliases.
    need(type(host) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.:-]{0,252}",host)
         and user=="porotaadmin" and all(type(v) is str and 0<len(v)<32768 and bool(v.strip())
                   and "\x00" not in v and "\r" not in v for v in (key,known))
         and type(eid) is str and re.fullmatch(r"[1-9][0-9]{5,19}",eid)
         and type(region) is str and re.fullmatch(r"[a-z]{2,12}[0-9]{1,2}",region),"CONFIG_UNVERIFIED")
    return host,user,key,known,eid,region

@contextmanager
def strict_argv(config):
    host,user,key,known,eid,region=config
    with tempfile.TemporaryDirectory(prefix="rc6-stage-observe-") as directory:
        keypath,hostpath=Path(directory)/"key",Path(directory)/"known_hosts"
        for path,value in ((keypath,key),(hostpath,known)):
            fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
            with os.fdopen(fd,"w",encoding="utf-8") as f:f.write(value.rstrip()+"\n");os.fchmod(f.fileno(),0o600)
        # Strict-pinned existing Porota transport options preserved, plus
        # disable forwarding, local command, TTY and escape interpretation.
        options=["-F","/dev/null","-i",str(keypath),"-o","BatchMode=yes","-o","IdentitiesOnly=yes",
          "-o","IdentityAgent=none","-o","StrictHostKeyChecking=yes","-o","UserKnownHostsFile="+str(hostpath),
          "-o","GlobalKnownHostsFile=/dev/null","-o","UpdateHostKeys=no","-o","VerifyHostKeyDNS=no",
          "-o","KnownHostsCommand=none","-o","PreferredAuthentications=publickey","-o","PubkeyAuthentication=yes",
          "-o","PasswordAuthentication=no","-o","KbdInteractiveAuthentication=no","-o","GSSAPIAuthentication=no",
          "-o","HostbasedAuthentication=no","-o","ControlMaster=no","-o","ControlPath=none","-o","ProxyCommand=none",
          "-o","ProxyJump=none","-o","ConnectTimeout=10","-o","ServerAliveInterval=15","-o","ServerAliveCountMax=3",
          "-o","ClearAllForwardings=yes","-o","ForwardAgent=no","-o","ForwardX11=no","-o","PermitLocalCommand=no",
          "-o","RequestTTY=no","-o","EscapeChar=none","-o","ConnectionAttempts=1","-T"]
        command=["/usr/bin/python3","-I","-S","-B","-","--expected-id",eid,"--expected-region",region]
        yield ["/usr/bin/ssh",*options,user+"@"+host,shlex.join(command)]

@dataclass(frozen=True)
class Capture:
    code:int
    stdout:bytes
    stderr:bytes

def _capture(argv,data,*,deadline=DEADLINE,max_out=MAX_OUT,max_err=MAX_ERR):
    # Internal generic primitive for local fixtures. No direct CLI; the only
    # production proposal call site supplies the fixed non-root SSH argv.
    need(type(data) is bytes and len(data)<=MAX_IN and 0<deadline<=DEADLINE
         and 0<max_out<=MAX_OUT and 0<max_err<=MAX_ERR,"INPUT_BOUND")
    start=time.monotonic()
    p=None
    try:
        p=subprocess.Popen(argv,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
             cwd="/",env={"PATH":"/usr/bin:/bin","LC_ALL":"C"},close_fds=True,start_new_session=True,bufsize=0)
        output={"out":bytearray(),"err":bytearray()};limits={"out":max_out,"err":max_err};offset=0
        with selectors.DefaultSelector() as sel:
            for pipe,mode,label in ((p.stdin,selectors.EVENT_WRITE,"in"),(p.stdout,selectors.EVENT_READ,"out"),
                                     (p.stderr,selectors.EVENT_READ,"err")):
                os.set_blocking(pipe.fileno(),False);sel.register(pipe,mode,label)
            while sel.get_map():
                elapsed=time.monotonic()-start;need(0<=elapsed<deadline,"TRANSPORT_TIMEOUT")
                ready=sel.select(deadline-elapsed)
                if not ready:raise Hold("TRANSPORT_TIMEOUT")
                for item,_ in ready:
                    pipe=item.fileobj;kind=item.data
                    need(time.monotonic()-start<deadline,"TRANSPORT_TIMEOUT")
                    if kind=="in":
                        try:
                            if offset<len(data):
                                offset+=os.write(pipe.fileno(),data[offset:offset+4096])
                            if offset==len(data):sel.unregister(pipe);pipe.close()
                        except BrokenPipeError:
                            sel.unregister(pipe);pipe.close();raise Hold("TRANSPORT_IO") from None
                        except BlockingIOError:continue
                    else:
                        try:chunk=os.read(pipe.fileno(),min(8192,limits[kind]-len(output[kind])+1))
                        except BlockingIOError:continue
                        if not chunk:sel.unregister(pipe);pipe.close();continue
                        need(len(output[kind])+len(chunk)<=limits[kind],"TRANSPORT_OUTPUT_BOUND")
                        output[kind].extend(chunk)
            need(offset==len(data),"TRANSPORT_IO")
        remaining=deadline-(time.monotonic()-start);need(remaining>0,"TRANSPORT_TIMEOUT")
        code=p.wait(timeout=remaining)
        result=Capture(code,bytes(output["out"]),bytes(output["err"]))
        return result
    except subprocess.TimeoutExpired:raise Hold("TRANSPORT_TIMEOUT") from None
    except OSError:raise Hold("TRANSPORT_IO") from None
    finally:
        if p is not None:
            if p.poll() is None:
                try:os.killpg(p.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                try:p.wait(timeout=2)
                except subprocess.TimeoutExpired:pass
            for pipe in (p.stdin,p.stdout,p.stderr):
                if pipe is not None and not pipe.closed:pipe.close()

def parse_wire(result,raws):
    need(type(result) is Capture and type(result.code) is int and result.code in (0,2)
         and type(result.stderr) is bytes and not result.stderr,"WIRE_UNVERIFIED")
    wire=json_exact(result.stdout,MAX_OUT,"WIRE_UNVERIFIED")
    need(type(wire) is dict and set(wire)=={"schema","identity_verified","identity_sha256","payload_sha256","probe","reason"}
         and wire["schema"]==WIRE_SCHEMA and type(wire["identity_verified"]) is bool
         and wire["identity_sha256"]==SOURCE_PINS[IDENTITY_PATH] and wire["payload_sha256"]==SOURCE_PINS[PAYLOAD_PATH],
         "WIRE_UNVERIFIED")
    reason=wire["reason"]
    if wire["identity_verified"] is False:
        need(result.code==2 and reason in ("IDENTITY_UNVERIFIED","SELECTORS_UNVERIFIED") and wire["probe"] is None,
             "WIRE_UNVERIFIED")
        return wire
    if wire["probe"] is None:
        need(result.code==2 and reason in ("PAYLOAD_UNVERIFIED","WIRE_BOUND"),"WIRE_UNVERIFIED")
        return wire
    # Execute only the independently verified local parser source; no import
    # path override and no host payload execution.
    raw=raws[PAYLOAD_PATH];need(type(raw) is bytes and sha(raw)==SOURCE_PINS[PAYLOAD_PATH],"SOURCE_PIN")
    parser=types.ModuleType("_rc6_pinned_local_receipt_parser")
    exec(compile(raw,"<fixed-local-receipt-parser>","exec"),parser.__dict__)
    try:probe=parser.validate_receipt(wire["probe"])
    except (ValueError,TypeError,KeyError,RecursionError,OverflowError):raise Hold("WIRE_UNVERIFIED") from None
    if probe["state"]=="HOLD":need(result.code==2 and reason=="PROBE_HOLD","WIRE_UNVERIFIED")
    else:need(result.code==0 and reason=="DIAGNOSTIC_ONLY" and probe["account_verified"] is True,"WIRE_UNVERIFIED")
    return wire

def local_receipt(coords,program_sha,wire=None,reason="TRANSPORT_ERROR"):
    known=type(coords) is dict and program_sha is not None
    state="HOLD";probe=None;identity=False;bound=False
    if wire is not None:
        bound=True;identity=wire["identity_verified"];probe=wire["probe"];reason=wire["reason"]
        if probe is not None:state=probe["state"]
    return {"schema":SCHEMA,"scope":"DIAGNOSTIC_ONLY","state":state,"reason":reason,
        "coordinates":coords,"wire_program_sha256":program_sha,
        "source_pins":dict(SOURCE_PINS),"source_bound_in_runner":known,
        "identity_reported_by_same_wire":identity,"wire_shape_verified":bound,
        "observation":probe,"host_mutations_requested":0,"cleanup_authority":False,"release_authority":False,
        "artifact_admission":False,"automatic_go":False,"reclaimable_bytes":None,
        "remote_process_exit_independently_verified":False,"writer_exclusion_verified":False,
        "transport_receipt_is_not_actions_authentication":True}

def proposed_observation(env,event_raw,source_root,*,capture=_capture):
    """Not a CLI; caller must be an independently admitted protected workflow.

    Injection exists solely for local tests. No automatic admission or lease.
    """
    coords=None;program_sha=None
    try:
        coords=action_coordinates(env,event_raw)
        raws=read_exact_sources(source_root);program=build_wire_program(raws);program_sha=sha(program)
        conf=config_values(env)
        with strict_argv(conf) as argv:
            result=capture(argv,program,deadline=DEADLINE,max_out=MAX_OUT,max_err=MAX_ERR)
        wire=parse_wire(result,raws)
        return local_receipt(coords,program_sha,wire=wire)
    except Hold as e:
        return local_receipt(coords,program_sha,reason=str(e) if str(e) in HOLD_CODES else "TRANSPORT_ERROR")
    except (ValueError,TypeError,OSError,KeyError,RecursionError,OverflowError):
        return local_receipt(coords,program_sha,reason="TRANSPORT_ERROR")

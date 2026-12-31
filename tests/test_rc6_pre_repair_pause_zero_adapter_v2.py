"""Exact audit regression in isolated synthetic local children; never Docker."""
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
OLD=(ROOT/"scripts/rc6_pre_repair_pause_zero_adapter.py").read_bytes()
NEW=(ROOT/"scripts/rc6_pre_repair_pause_zero_adapter_v2.py").read_bytes()
CHILD=r'''
import os,sys,types,pathlib,subprocess,fcntl
a=types.ModuleType("adapter");sys.modules["adapter"]=a
exec(compile(SOURCE,"<reviewed-adapter>","exec"),a.__dict__)
# Only this fixture substitutes the executable and the exact command validator;
# actual production Runner and audit are left intact. No Docker/SSH argv.
a.DOCKER=pathlib.Path(sys.executable)
code="import sys;sys.stdout.buffer.write(b'fixture');sys.exit(0)"
if MODE=="oversize":a.MAX_DOCKER=16;code="import sys;sys.stdout.buffer.write(b'x'*65536)"
if MODE=="timeout":
    code="import time;time.sleep(30)"
    time_ticks=iter((0,10,20))
    a.time.monotonic=lambda:next(time_ticks)
argv=(sys.executable,"-I","-B","-S","-c",code)
env={"LC_ALL":"C"}
identity=types.SimpleNamespace(environment=lambda:env)
host=types.SimpleNamespace(OPERATOR_PAUSE_PROBE="fixture")
doc={"roles":{"observer":"fixture"}}
core=types.SimpleNamespace(exact_docker_command=lambda actual,*rest:actual==argv)
stdin=os.open("/dev/null",os.O_RDONLY|os.O_CLOEXEC)
stderr=os.open("/dev/null",os.O_WRONLY|os.O_CLOEXEC)
pair=types.SimpleNamespace(streams=lambda:(stdin,stderr))
r=a.Runner(core,host,identity,doc,pair,boundary=lambda:("fixture boundary",))
events=[];owned=[];real_pipe2=os.pipe2
def record_pipe(flags):
    result=real_pipe2(flags);owned.extend(result);return result
os.pipe2=record_pipe
if MODE=="spawn_failure":
    def fail(*args,**kwargs):
        assert isinstance(kwargs["stdout"],int)
        raise OSError("synthetic spawn failure")
    subprocess.Popen=fail
parent=os.open(FIXTURE,a.DIR_FLAGS) if FIXTURE else None
hook=a.audit(r)
def instrument(event,args):
    if event=="open":events.append(("open",type(args[0]).__name__))
    elif event=="subprocess.Popen":events.append(("spawn",args[0]==sys.executable))
    elif event=="os.kill":events.append(("kill_owned",args[0]==r.active_pid))
    hook(event,args)
sys.addaudithook(instrument)
try:
    if MODE=="metadata":
        with a._directory(parent,"paper_v17",{(os.getuid(),os.getgid())}) as (fd,_):
            with a._file(fd,"observer_v17.db",(os.getuid(),os.getgid())) as meta:
                assert meta[0][2]==os.getuid()
        print("METADATA_OK")
    else:
        try:
            result=r(argv,timeout=2,env=env,cwd="/",check=False,text=True,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        except (a.Hold,OSError) as exc:
            print("FAIL",str(exc),events)
        else:
            assert result.returncode==0 and result.stdout=="fixture"
            assert ("spawn",True) in events
            print("PIPE_OK",events)
        if MODE in ("oversize","spawn_failure","success","timeout"):
            assert len(owned)==2 and r.active_pid is None
            for fd in owned:
                try:os.fstat(fd)
                except OSError:pass
                else:raise AssertionError("owned pipe descriptor leaked")
            # The original strict policy remains: arbitrary integer io.open denied.
            try:hook("open",(stdin,None,os.O_RDONLY))
            except a.Hold as exc:assert str(exc)=="HOST_OPEN_DENIED"
            else:raise AssertionError("integer-path audit weakened")
            print("CLEANUP_STRICT_OK")
finally:
    if parent is not None:os.close(parent)
    os.close(stdin);os.close(stderr)
'''

def run(source,mode,fixture=None):
    prefix=f"SOURCE={source!r}\nMODE={mode!r}\nFIXTURE={str(fixture) if fixture is not None else None!r}\n"
    p=subprocess.run([sys.executable,"-I","-B","-S","-"],input=(prefix+CHILD).encode(),
                     capture_output=True,timeout=10)
    assert p.returncode==0,p.stderr.decode(errors="replace")
    return p.stdout.decode()

def test_consumed_adapter_deterministic_audit_red_before_spawn():
    result=run(OLD,"old")
    assert "FAIL HOST_OPEN_DENIED [('open', 'int')]" in result
    assert "spawn" not in result

def test_new_explicit_pipe_under_exact_audit_actual_local_child():
    result=run(NEW,"success")
    assert "PIPE_OK [('spawn', True)]" in result and "CLEANUP_STRICT_OK" in result

def test_new_explicit_pipe_output_bound_and_fd_cleanup():
    result=run(NEW,"oversize")
    assert "FAIL DOCKER_OUTPUT_LIMIT" in result and "CLEANUP_STRICT_OK" in result

def test_new_explicit_pipe_spawn_failure_fd_cleanup():
    result=run(NEW,"spawn_failure")
    assert "FAIL synthetic spawn failure" in result and "CLEANUP_STRICT_OK" in result

def test_real_o_path_directory_and_file_under_original_audit(tmp_path):
    d=tmp_path/"paper_v17";d.mkdir(mode=0o700)
    (d/"observer_v17.db").write_bytes(b"synthetic")
    result=run(NEW,"metadata",tmp_path)
    assert "METADATA_OK" in result

def test_pipe_pair_wrong_flags_identity_and_order_rejected():
    import os
    from scripts import rc6_pre_repair_pause_zero_adapter_v2 as v2
    r,w=os.pipe2(os.O_CLOEXEC);other_r,other_w=os.pipe2(os.O_CLOEXEC);bad_r,bad_w=os.pipe2(0)
    try:
        v2._verify_output_pipe(r,w)
        for read,write in ((w,r),(r,other_w),(bad_r,bad_w),(r,r)):
            with pytest.raises(v2.Hold):v2._verify_output_pipe(read,write)
    finally:
        for fd in (r,w,other_r,other_w,bad_r,bad_w):os.close(fd)

def test_new_explicit_pipe_timeout_kills_only_owned_child_and_closes():
    result=run(NEW,"timeout")
    assert "FAIL DOCKER_TIMEOUT" in result and "('kill_owned', True)" in result and "CLEANUP_STRICT_OK" in result

@pytest.mark.parametrize("stage",["BOUNDARY","DB_CUSTODY","DAEMON","ROLE","LEDGER","HOST_PAUSE","OBSERVER_GATE","INTERCUT","OBSERVATION"])
def test_stage_redacted_exact_enum_in_isolated_child(stage):
    child=r'''
import os,sys,types,pwd
a=types.ModuleType("adapter");exec(compile(SOURCE,"<reviewed-adapter>","exec"),a.__dict__)
# Synthetic identity and boundaries ONLY, never actual host.
account=pwd.getpwuid(os.getuid())
a.UID,a.GID,a.NAME,a.HOME=account.pw_uid,account.pw_gid,account.pw_name,a.Path(account.pw_dir)
ident=types.SimpleNamespace(environment=lambda:{})
fakehost=types.SimpleNamespace(Identity=types.SimpleNamespace(current=lambda:ident),Docker=lambda *x,**y:object())
stages=frozenset(("BOUNDARY","DB_CUSTODY","DAEMON","ROLE","LEDGER","HOST_PAUSE","OBSERVER_GATE","INTERCUT"))
class ObservationHold(ValueError):
    def __init__(self,stage):self.stage=stage;super().__init__("SENSITIVE raw detail")
def observe(*x,**y):
    if STAGE=="OBSERVATION":raise ValueError("SENSITIVE raw detail")
    raise ObservationHold(STAGE)
core=types.SimpleNamespace(candidate=lambda *x:None,original_document=lambda *x:{},load_sources=lambda *x:fakehost,
    observe_cuts=observe,ObservationHold=ObservationHold,OBSERVATION_STAGES=stages)
def boundary(self):
    if STAGE=="BOUNDARY":raise a.Hold("SENSITIVE raw detail")
a.Runner.check_boundary=boundary
result=a.observe_after_verified_identity(core,b"",b"",{},object())
assert result["stage"]==STAGE and result["state"]=="HOLD" and result["real_orders_sent"] is None
assert "SENSITIVE" not in str(result)
print(STAGE)
'''
    p=subprocess.run([sys.executable,"-I","-B","-S","-"],input=(f"SOURCE={NEW!r}\nSTAGE={stage!r}\n"+child).encode(),
                     capture_output=True,timeout=10)
    assert p.returncode==0,p.stderr.decode(errors="replace")
    assert p.stdout.decode().strip()==stage

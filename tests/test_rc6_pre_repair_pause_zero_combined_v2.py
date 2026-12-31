"""Combined exact successor core+adapter, only local synthetic child commands."""
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
CORE=(ROOT/"scripts/rc6_pre_repair_pause_zero_core_v2.py").read_bytes()
ADAPTER=(ROOT/"scripts/rc6_pre_repair_pause_zero_adapter_v2.py").read_bytes()
CHILD=r'''
import json,os,pathlib,pwd,sys,types
def module(name,raw):
    m=types.ModuleType(name);sys.modules[name]=m
    exec(compile(raw,"<exact-successor-module>","exec"),m.__dict__)
    return m
c=module("core_v2",CORE);a=module("adapter_v2",ADAPTER)
# Synthetic identity, custody, original bytes and source contents only.
# No real runtime or socket. Keep actual Sidecars, Runner, audit,
# observe_after_verified_identity and core.observe_cuts.
a.UID,a.GID=os.getuid(),os.getgid()
a.pwd.getpwuid=lambda uid:types.SimpleNamespace(pw_uid=a.UID,pw_gid=a.GID,pw_name=a.NAME,pw_dir=str(a.HOME))
a.DOCKER=pathlib.Path(sys.executable)
a.Runner.__init__.__defaults__=(lambda:("synthetic serial boundary",),)
def db_custody():
    return (("fixture",),tuple(((1,n,1000,1000,0,1),3) for n in (2,3,4)))
a.Sidecars.__init__.__defaults__=(db_custody,)
identity=types.SimpleNamespace(uid=1000,gid=1000,name="porotaadmin",home=pathlib.Path("/home/porotaadmin"),
                               environment=lambda:{"LC_ALL":"C"})
pause={"receipt_sha256":c.PAUSE_SHA}
db={"device":1,"inode":2,"dataset_sha256":"a"*64,"paper_mode":"PRODUCTION_PAPER","real_orders_sent":0}
roles={"observer":"o","dashboard":"d"}
doc={"roles":roles,"database":db,"operator_pause":{"intent":pause},"daemon_id":"fixture"}
c.candidate=lambda *x:None
c.original_document=lambda *x:doc
payloads={"daemon":{"id":"fixture"},"gate":{"pause":pause,"gate":c.GATE}}
for i,role in enumerate(c.ROLES,1):
    payloads[role]={"Id":roles[role],"State":{"Running":True,"Restarting":False,"Pid":i,
                     "StartedAt":"synthetic"},"RestartCount":0}
argvs={k:(sys.executable,"-I","-B","-S","-c","print("+repr(json.dumps(v))+")") for k,v in payloads.items()}
assert all(args[0]==sys.executable for args in argvs.values())
# Test-only executable/argv validator for local synthetic child. Actual
# production validation implementation remains unchanged in source.
c.exact_docker_command=lambda argv,*rest:argv in argvs.values()
calls=[]
class Docker:
    def __init__(self,identity,run):self.identity=identity;self.run=run
    def json(self,key):
        calls.append(key)
        r=self.run(argvs[key],timeout=2,env=self.identity.environment(),cwd="/",check=False,
                   text=True,stdout=a.subprocess.PIPE,stderr=a.subprocess.DEVNULL)
        assert r.returncode==0
        return json.loads(r.stdout)
class Host:
    def __init__(self,root,identity,docker):self.docker=docker
    def boundary(self):return self.docker.json("daemon")["id"]
    def check_role(self,doc,role):return self.docker.json(role)
    def read_operator_pause(self):return pause
    def observe_transition_pause(self,doc,actual):
        r=self.docker.json("gate");assert r["pause"]==actual
        return r["gate"]
fakehost=types.SimpleNamespace(Identity=types.SimpleNamespace(current=lambda:identity),Host=Host,Docker=Docker,
    OPERATOR_PAUSE_PROBE="unused",database_snapshot=lambda _:db if MODE=="PASS" else {**db,"real_orders_sent":1})
c.load_sources=lambda *args:fakehost
stdin=os.open("/dev/null",os.O_RDONLY|os.O_CLOEXEC)
stderr=os.open("/dev/null",os.O_WRONLY|os.O_CLOEXEC)
try:
    result=a.observe_after_verified_identity(c,b"",b"",{},types.SimpleNamespace(streams=lambda:(stdin,stderr)))
    if MODE=="PASS":
        assert result["state"]=="TWO_CUTS_MATCH_NOT_LOCK_BOUND" and result["real_orders_sent"]==0
        assert calls==["daemon","dashboard","observer","gate"]*2,calls
    else:
        assert result["state"]=="HOLD" and result["stage"]=="LEDGER" and result["real_orders_sent"] is None
        assert calls==["daemon","dashboard","observer"],calls
    assert result["repair_authority"] is result["automatic_go"] is result["mutation_authority"] is False
    print(MODE)
finally:
    os.close(stdin);os.close(stderr)
'''

@pytest.mark.parametrize("mode",["PASS","LEDGER"])
def test_exact_successor_core_adapter_combined(mode):
    prefix=f"CORE={CORE!r}\nADAPTER={ADAPTER!r}\nMODE={mode!r}\n"
    p=subprocess.run([sys.executable,"-I","-B","-S","-"],input=(prefix+CHILD).encode(),capture_output=True,timeout=20)
    assert p.returncode==0,p.stderr.decode(errors="replace")
    assert p.stdout.decode().strip()==mode

"""V3 pure local metadata fixtures, actual fixed audit, no server or host."""
from pathlib import Path
import os
import stat
import subprocess
import sys
import tempfile
import unittest
SOURCE=(Path(__file__).resolve().parents[1]/"scripts/rc6_ancestor_boundary_metadata_v3.py").read_bytes()
CHILD=r''' 
import os,sys,types,json,fcntl
a=types.ModuleType("v3");exec(compile(SOURCE,"<v3-fixture>","exec"),a.__dict__)
rfd=os.open(FIXTURE,a.DIR_FLAGS)
# Dedicated synthetic child only: independently verify original fixed identity
# rejects a non-1000 fixture runner before adapting local fixture UID/GID.
if (os.getuid(),os.getgid())!=(a.UID,a.GID):
    assert a.observe_local_fixture(rfd)["stage"]=="BOUNDARY_IDENTITY_FD_SCOPE"
    assert os.getuid()==os.geteuid() and os.getgid()==os.getegid()
    a.UID,a.GID=os.getuid(),os.getgid(); a.LOGIN_OWNER=(a.UID,a.GID)
events=[]
# Instrument opened fd numbers and ensure every owned one closes, including
# fdinfo; no raw paths leave this synthetic local test.
real_open=os.open; owned=[rfd]
def opened(*args,**kwargs):
    fd=real_open(*args,**kwargs);owned.append(fd);return fd
os.open=opened
if MODE=="deny_audit":
    def skip(event,args):
        if event=="sys.addaudithook":raise RuntimeError("synthetic")
    sys.addaudithook(skip)
if MODE=="unexpected_fd":
    def fail_mount(self,role,fd):
        return self._open(role,"/proc/self/fdinfo/9999998",a.INFO_FLAGS)
    a._Boundary._mount=fail_mount
if MODE=="audit_payload":
    def fail_mount(self,role,fd):
        os.open(a.NAMES["INTENT"],os.O_RDONLY)
    a._Boundary._mount=fail_mount
if MODE=="mount_io":
    real_read=os.read
    def fail_read(fd,size):raise OSError(5,"fixture only")
    os.read=fail_read
if MODE=="close_error":
    real_close=os.close; closed=[]
    def fail_close(fd):
        result=real_close(fd);closed.append(fd)
        if len(closed)==1:raise OSError(5,"uncertain synthetic close")
        return result
    os.close=fail_close
if MODE=="cut_drift":
    original=a._Boundary._snapshot
    counts={}
    def drift(self,role,**kw):
        result=original(self,role,**kw)
        counts[role]=counts.get(role,0)+1
        if role=="ROOT" and counts[role]==3:return (result[0],result[1]+1)
        return result
    a._Boundary._snapshot=drift
r=a.observe_local_fixture(rfd)
assert r["scope"]=="FIXTURE_ONLY" and r["real_orders_sent"] is None
assert r["paper_mode"] is None and all(not r[k] for k in ("root_authority","repair_authority",
 "mutation_authority","runtime_authority","release_authority","automatic_go","server_enforced_read_only"))
# When audit registration itself was suppressed, fixture root ownership
# never transfers. The caller still owns it; close it once.
if MODE=="deny_audit":
    os.close(rfd)
for fd in set(owned):
    try:os.fstat(fd)
    except OSError:pass
    else:raise AssertionError("owned FD leaked")
if MODE!="deny_audit":
    # Permanent hook remains closed after receipt: no arbitrary open, SQL,
    # subprocess, socket, chmod can be admitted even through sys.audit.
    for e,args in (("open",("payload",None,os.O_RDONLY)),("sqlite3.connect",("db",)),
                   ("subprocess.Popen",("x",[],None,None)),("socket.__new__",()),("os.chmod",("x",0,None)),
                   ("fcntl.flock",(1,1)),("open",(1,None,os.O_RDONLY))):
        try:sys.audit(e,*args)
        except a.Hold:pass
        else:raise AssertionError("audit denied route accepted")
print(json.dumps(r,sort_keys=True))
'''
def _fixture(f,case):
    f=Path(f)
    paths=("home","home/porotaadmin","home/porotaadmin/.config",
          "home/porotaadmin/.config/porota-rc6","home/porotaadmin/.config/porota-rc6/operator",
          "home/porotaadmin/.config/porota-rc6/client","run","run/user","run/user/1000","usr","usr/bin")
    for p in paths:(f/p).mkdir(mode=0o700)
    op=f/"home/porotaadmin/.config/porota-rc6/operator"
    cl=f/"home/porotaadmin/.config/porota-rc6/client"
    intent=op/"paper-rearm-v1.json";intent.write_bytes(b"synthetic, unread")
    intent.chmod(0o600)
    docker=f/"usr/bin/docker";docker.write_bytes(b"synthetic, never execute")
    docker.chmod(0o755)
    # No listener/socket syscall in local sandbox: filesystem socket-type inode only.
    sock=f/"run/user/1000/porota-rc6-docker.sock";os.mknod(sock,stat.S_IFSOCK|0o660);sock.chmod(0o660)
    if case=="client_config": (cl/"config.json").write_bytes(b"synthetic")
    if case=="client_context": (cl/"contexts").mkdir()
    if case=="client_plugin": (cl/"cli-plugins").symlink_to("missing")
    if case=="intent_mode": intent.chmod(0o640)
    if case=="intent_alias": (op/"alias").hardlink_to(intent)
    if case=="operator_mode":op.chmod(0o750)
    if case=="runtime_mode":(f/"run/user/1000").chmod(0o750)
    if case=="socket_world_write":sock.chmod(0o666)
    if case=="docker_not_exec":docker.chmod(0o644)
    if case=="docker_alias":
        docker.unlink();docker.symlink_to("unused")
    if case=="config_group_write":(f/"home/porotaadmin/.config").chmod(0o770)
    if case=="client_missing": cl.rmdir()

CASES=[
 ("safe","normal",None),("client_config","normal","BOUNDARY_CLIENT_CONFIG_FORBIDDEN_INPUT_PRESENT"),
 ("client_context","normal","BOUNDARY_CLIENT_CONTEXTS_FORBIDDEN_INPUT_PRESENT"),
 ("client_plugin","normal","BOUNDARY_CLIENT_PLUGINS_FORBIDDEN_INPUT_PRESENT"),
 ("intent_mode","normal","BOUNDARY_INTENT_FILE_CUSTODY"),("intent_alias","normal","BOUNDARY_INTENT_FILE_CUSTODY"),
 ("operator_mode","normal","BOUNDARY_OPERATOR_PRIVATE_MODE"),("runtime_mode","normal","BOUNDARY_RUNTIME_PRIVATE_MODE"),
 ("socket_world_write","normal","BOUNDARY_SOCKET_FILE_CUSTODY"),("docker_not_exec","normal","BOUNDARY_DOCKER_EXECUTABLE_MODE"),
 ("docker_alias","normal","BOUNDARY_DOCKER_FILE_CUSTODY"),("config_group_write","normal","BOUNDARY_CONFIG_DIRECTORY_CUSTODY"),
 ("client_missing","normal","BOUNDARY_CLIENT_ABSENT"),
 ("safe","deny_audit","BOUNDARY_AUDIT_AUDIT_DENIED"),("safe","unexpected_fd","BOUNDARY_ROOT_FD_SCOPE"),
 ("safe","audit_payload","BOUNDARY_ROOT_AUDIT_DENIED"),("safe","mount_io","BOUNDARY_ROOT_IO_UNVERIFIED"),
 ("safe","cut_drift","BOUNDARY_CUT_METADATA_DRIFT"),
 ("safe","close_error","BOUNDARY_ROOT_IO_UNVERIFIED"),
]
def _check_metadata_only_success_hold_and_fd_lifecycle(case,mode,stage):
    import json
    with tempfile.TemporaryDirectory(prefix="rc6-v3-") as f:
        _fixture(f,case)
        p=subprocess.run([sys.executable,"-I","-B","-S","-"],input=(f"SOURCE={SOURCE!r}\nFIXTURE={f!r}\nMODE={mode!r}\n"+CHILD).encode(),
                         capture_output=True,timeout=8)
        assert p.returncode==0,p.stderr.decode(errors="replace")
        r=json.loads(p.stdout)
        assert r["stage"]==stage,r
        assert r["state"]==("METADATA_BOUNDARY_MATCH_ONLY" if stage is None else "HOLD")

class TestMetadataBoundary(unittest.TestCase):
    def test_fixed_cases(self):
        for case, mode, stage in CASES:
            with self.subTest(case=case,mode=mode):
                _check_metadata_only_success_hold_and_fd_lifecycle(case,mode,stage)

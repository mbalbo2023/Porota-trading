"""Exact old strict hook witness, no Docker/SSH exec; isolated local child only."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
HERE=ROOT/"scripts"
OLD=ROOT/"scripts/rc6_fci_namespace_host.py"
WITNESS=r"""
import importlib.util,json,os,subprocess,sys
from pathlib import Path
from types import SimpleNamespace
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    x=importlib.util.module_from_spec(spec);sys.modules[name]=x;spec.loader.exec_module(x);return x
h=load("exact_old_hook",sys.argv[1])
n=load("new_fixed_null",sys.argv[2])
h._SOCKET="unix:///local-test-only"
h._EXPECTED_ROLES={"observer":"TEST_OBSERVER","controller":"TEST_CONTROLLER"}
h._PAUSE_PROBE="test script"
h._EXPECTED_ENV={"PATH":"/usr/bin:/bin","LC_ALL":"C"}
argv=("/usr/bin/docker","--host",h._SOCKET,"info","--format","{{json .}}")
# This workspace user namespace maps / and /dev to UID1000 and /dev/null
# to nobody. Simulate only the production-root ownership metadata; all
# device numbers, inode, mode, descriptor flags and actual audit hooks remain real.
real_lstat=Path.lstat; real_fstat=os.fstat
def privileged_view(m):
    keys=("st_dev","st_ino","st_mode","st_uid","st_gid","st_rdev","st_nlink")
    return SimpleNamespace(**dict({k:getattr(m,k) for k in keys},st_uid=0,st_gid=0))
def fixed_lstat(p):
    q=real_lstat(p)
    return privileged_view(q) if str(p) in ("/","/dev","/dev/null") else q
def fixed_fstat(fd):
    return privileged_view(real_fstat(fd))
Path.lstat=fixed_lstat; os.fstat=fixed_fstat
opens=[];popen_events=[]
class StopBeforeExec(Exception):pass
def probe(event,args):
    if event=="open":
        opens.append(args[2])
    h.readonly_hook(event,args)
    if event=="subprocess.Popen":
        popen_events.append(True)
        raise StopBeforeExec()  # never execute /usr/bin/docker, even if installed
with n.fixed_null_streams() as null:
    i,e=null.streams()
    assert i!=e
    sys.addaudithook(probe)
    old_rejected=False
    try:
        subprocess.Popen(argv,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL,cwd="/",env=h._EXPECTED_ENV)
    except h.Hold:
        old_rejected=True
    assert old_rejected and not popen_events and any(f&os.O_RDWR for f in opens)
    opens.clear()
    new_reached=False
    try:
        i,e=null.streams()
        subprocess.Popen(argv,stdin=i,stdout=subprocess.PIPE,stderr=e,cwd="/",env=h._EXPECTED_ENV)
    except StopBeforeExec:
        new_reached=True
    assert new_reached and popen_events==[True]
    assert not any(f&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND) for f in opens)
    denied_after=False
    try:
        os.open("/dev/null",os.O_RDWR)
    except h.Hold:
        denied_after=True
    assert denied_after and len(popen_events)==1
    # Unapproved command remains rejected by exact old subprocess guard.
    bad_denied=False
    try:
        i,e=null.streams()
        subprocess.Popen(("/usr/bin/docker","--host",h._SOCKET,"ps"),stdin=i,
                         stdout=subprocess.PIPE,stderr=e,cwd="/",env=h._EXPECTED_ENV)
    except h.Hold:
        bad_denied=True
    assert bad_denied and popen_events==[True]
for fd in (i,e):
    try:os.fstat(fd)
    except OSError:pass
    else:raise AssertionError("fd leak")
print(json.dumps({"old_devnull_rejected_before_popen":True,"new_reached_exact_guard":True,
                  "forbidden_write_open_still_denied":True,"wrong_command_still_denied":True,
                  "closed":True,"executed_docker":False}))
"""

class NullPipeTest(unittest.TestCase):
    def test_exact_hook_differential_and_no_exec(self):
        p=subprocess.run([sys.executable,"-I","-B","-S","-c",WITNESS,str(OLD),
                          str(HERE/"rc6_current_metadata_devnull.py")],capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode,0,p.stderr)
        x=json.loads(p.stdout)
        self.assertEqual(x,{"old_devnull_rejected_before_popen":True,"new_reached_exact_guard":True,
                            "forbidden_write_open_still_denied":True,"wrong_command_still_denied":True,
                            "closed":True,"executed_docker":False})

    def test_no_symlink_alias_or_wrong_device_or_changed_fd(self):
        from unittest.mock import patch
        from scripts import rc6_current_metadata_devnull as n
        import stat
        from types import SimpleNamespace
        original=n._NULL.lstat()
        actual=Path.lstat;actual_fstat=os.fstat
        def privileged(m):
            values={k:getattr(m,k) for k in ("st_dev","st_ino","st_mode","st_uid","st_gid","st_rdev","st_nlink")}
            return SimpleNamespace(**dict(values,st_uid=0,st_gid=0))
        def normal(path):
            return privileged(actual(path)) if str(path) in ("/","/dev","/dev/null") else actual(path)
        values=vars(privileged(original))
        for replacement in ({"st_mode":stat.S_IFLNK|0o777},{"st_rdev":os.makedev(1,5)},
                            {"st_uid":1},{"st_nlink":2},{"st_mode":stat.S_IFCHR|0o777}):
            fake=SimpleNamespace(**dict(values,**replacement))
            def changed(path):
                return fake if path==n._NULL else normal(path)
            with patch.object(Path,"lstat",changed),self.assertRaises(n.NullHold):
                with n.fixed_null_streams():self.fail("opened unsafe node")
        if original.st_uid!=0 or actual(Path("/")).st_uid!=0 or actual(Path("/dev")).st_uid!=0:
            with self.assertRaises(n.NullHold):
                with n.fixed_null_streams():self.fail("accepted non-root metadata")
        with patch.object(Path,"lstat",normal),patch.object(os,"fstat",lambda fd:privileged(actual_fstat(fd))):
            with n.fixed_null_streams() as pair:
                i,e=pair.streams()
                with self.assertRaises(n.NullHold):n._verify(e,os.O_RDONLY,pair._identity)
                with self.assertRaises(n.NullHold):n._verify(i,os.O_WRONLY,pair._identity)

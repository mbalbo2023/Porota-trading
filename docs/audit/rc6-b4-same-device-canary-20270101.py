#!/usr/bin/python3
"""Fixed, disposable, same-mount physical immutable canary, NOT live B4.

This only creates/deletes its random root-owned fixture under the real user's
trusted home-parent on the same mount; no writes in real Porota state. Run only
inside an independently reviewed/pinned root bundle. Never grants sudo, never
installs policy. No command-line options or caller-selected target paths.
"""
import errno
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import pwd
import resource
import shutil
import signal
import stat
import tempfile
import time
import array
import struct

class Hold(RuntimeError): pass

FLAGS=os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK|os.O_RDONLY|os.O_NOATIME

LAYOUT=(("parent","local","state",True,0o775),
        ("state","parent","porota-rc6",True,0o700),
        ("admission","state","deploy-admission.lock",False,0o600),
        ("main","state","deploy.lock",False,0o600))

def need(ok,code):
    if not ok: raise Hold(code)

def _open_layout(local_fd, stack, uid, gid):
    fds={"local":os.dup(local_fd)}
    stack.callback(os.close,fds["local"])
    for role,parent,name,is_dir,_ in LAYOUT:
        fd=os.open(name,FLAGS|(os.O_DIRECTORY if is_dir else 0),dir_fd=fds[parent])
        stack.callback(os.close,fd)
        fds[role]=fd
    return fds

ANCHORS = ('local', 'state')

IMMUTABLE = 0x10

APPEND = 0x20

GETFLAGS = (2 << 30) | (struct.calcsize('l') << 16) | (ord('f') << 8) | 1

SETFLAGS = (1 << 30) | (struct.calcsize('l') << 16) | (ord('f') << 8) | 2

class CleanupUnknown(Hold): pass

class LinuxFlags:
    def get(self, fd):
        value = array.array('L', [0]); fcntl.ioctl(fd, GETFLAGS, value, True)
        need(0 <= value[0] <= 0xffffffff, 'B4_FLAG_WIDTH')
        return value[0]
    def set(self, fd, flags):
        need(type(flags) is int and 0 <= flags <= 0xffffffff, 'B4_FLAG_WIDTH')
        value = array.array('L', [flags]); fcntl.ioctl(fd, SETFLAGS, value, True)

class FlagFence:
    """Save exact values before writing. Never clear a preexisting bit.

    record callback must persist target identities/flags before any write in a
    real actor. A fixture recorder is not a host recovery journal. An unexpected
    concurrent third-party flags value is not overwritten. Try both restores.
    """
    def __init__(self, fds, flags, record):
        self.fds, self.flags, self.record = fds, flags, record
        self.original = {}; self.attempted = []
    def acquire(self):
        self.original = {r: self.flags.get(fd) for r, fd in self.fds.items()}
        need(not any(v & (IMMUTABLE | APPEND) for v in self.original.values()),
               'B4_PREEXISTING_IMMUTABLE_OR_APPEND') # do not change preexisting policy
        self.record({r: {'dev': os.fstat(self.fds[r]).st_dev,
                         'ino': os.fstat(self.fds[r]).st_ino,
                         'flags_original': self.original[r],
                         'flags_fenced': self.original[r] | IMMUTABLE}
                     for r in ANCHORS})
        for r in ANCHORS:
            need(self.flags.get(self.fds[r]) == self.original[r], 'B4_PRE_FLAG_DRIFT')
            self.attempted.append(r) # before ioctl: ioctl error may follow change
            self.flags.set(self.fds[r], self.original[r] | IMMUTABLE)
            need(self.flags.get(self.fds[r]) == self.original[r] | IMMUTABLE,
                   'B4_FLAG_UNVERIFIED')
        self.verify()
    def verify(self):
        for r, fd in self.fds.items():
            desired = self.original[r] | (IMMUTABLE if r in ANCHORS else 0)
            need(self.flags.get(fd) == desired, 'B4_FENCE_LOST_OR_FLAG_DRIFT')
    def restore(self):
        errors=[]
        for r in reversed(self.attempted):
            fd=self.fds[r]; old=self.original[r]
            try:
                current=self.flags.get(fd)
                if current != old:
                    # Never overwrite unrelated externally changed flags.
                    if current != old | IMMUTABLE:
                        raise CleanupUnknown('B4_UNEXPECTED_FLAG_DRIFT')
                    self.flags.set(fd, old)
                if self.flags.get(fd) != old:
                    raise CleanupUnknown('B4_FLAG_RESTORE_UNVERIFIED')
            except BaseException:
                errors.append(r)
        if errors:
            raise CleanupUnknown('B4_FLAG_RESTORE_UNKNOWN:' + ','.join(errors))

UID=1000
DIR_FLAGS=FLAGS|os.O_DIRECTORY

def mount_id(fd):
    with open('/proc/self/fdinfo/'+str(fd), 'rt', encoding='ascii') as f:
        data=f.read(8192)
    values=[line.split(':',1)[1].strip() for line in data.splitlines() if line.startswith('mnt_id:')]
    need(len(values)==1 and values[0].isdecimal(),'CANARY_MOUNT_ID_UNVERIFIED')
    return int(values[0])


def open_absolute(path, stack):
    need(path.is_absolute() and '..' not in path.parts,'CANARY_HOME_INVALID')
    fd=os.open('/', DIR_FLAGS);stack.callback(os.close,fd)
    for part in path.parts[1:]:
        fd=os.open(part,DIR_FLAGS,dir_fd=fd);stack.callback(os.close,fd)
    return fd


def verify_fixture_layout(home_fd, fds, uid, gid, expected, after=False):
    modes={'local':0o700,'parent':0o755 if after else 0o775,'state':0o700,'admission':0o600,'main':0o600}
    keys=set()
    for role,fd in fds.items():
        st=os.fstat(fd)
        kind=stat.S_IFDIR if role in ('local','parent','state') else stat.S_IFREG
        need(stat.S_IFMT(st.st_mode)==kind and stat.S_IMODE(st.st_mode)==modes[role] and
             st.st_uid==uid and st.st_gid==gid and st.st_nlink>0 and
             (kind!=stat.S_IFREG or st.st_nlink==1) and
             (st.st_dev,mount_id(fd))==expected and (st.st_dev,st.st_ino) not in keys,
             'CANARY_FIXTURE_FD_IDENTITY')
        keys.add((st.st_dev,st.st_ino))
    for role,parent,name in (('local',None,'.local'), *((r,p,n) for r,p,n,_,_ in LAYOUT)):
        named=os.stat(name,dir_fd=home_fd if parent is None else fds[parent],follow_symlinks=False)
        opened=os.fstat(fds[role])
        need((named.st_dev,named.st_ino,named.st_mode,named.st_uid,named.st_gid,named.st_nlink)==
             (opened.st_dev,opened.st_ino,opened.st_mode,opened.st_uid,opened.st_gid,opened.st_nlink),
             'CANARY_FIXTURE_NAME_DRIFT')

def setup(home, uid, gid):
    dirs=((home,0o700),(home/'.local',0o700),(home/'.local/state',0o775),
          (home/'.local/state/porota-rc6',0o700),(home/'.local/share',0o700),
          (home/'.local/state/porota-rc6/attempts',0o700))
    for p,mode in dirs:
        p.mkdir();p.chmod(mode);os.chown(p,uid,gid)
    ns=home/'.local/state/porota-rc6'
    for p in (ns/'deploy-admission.lock',ns/'deploy.lock',home/'.local/share/exit-read',ns/'attempts/probe'):
        p.write_bytes(b'disposable\n');p.chmod(0o600);os.chown(p,uid,gid)


def owner_ops(home, fenced):
    """Only disposable fixture operations; actual UID1000; no privileged bypass."""
    local=home/'.local';parent=local/'state';ns=parent/'porota-rc6'
    def check(fn, expected_denied):
        try:fn()
        except OSError as ex:
            if expected_denied and ex.errno in (errno.EPERM,errno.EACCES):return
            raise
        if expected_denied:raise RuntimeError('MUTATION_UNEXPECTEDLY_ALLOWED')
    def rename_roundtrip(p):
        alternate=p.with_name(p.name+'.canary-alt');p.rename(alternate);alternate.rename(p)
    # Test all ancestor/lock name pivots. Baseline ensures UID can do these
    # without immutable, avoiding false success due to wrong DAC/ownership.
    for p in (local,parent,ns,ns/'deploy-admission.lock',ns/'deploy.lock'):
        check(lambda p=p:rename_roundtrip(p),fenced)
    lock=ns/'deploy.lock'
    check(lambda:lock.unlink(),fenced)
    if not fenced: lock.write_bytes(b'disposable\n');lock.chmod(0o600)
    for p in (local/'new-direct',ns/'new-direct'):
        check(lambda p=p:p.write_bytes(b'x'),fenced)
        if not fenced:p.unlink()
    # Existing nested paths remain usable. Real EXIT continuity is not thereby
    # established: the code path and actual independent live checks are needed.
    if (local/'share/exit-read').read_bytes()!=b'disposable\n':raise RuntimeError('READ_CHANGED')
    (local/'share/nested-write').write_bytes(b'x')
    (ns/'attempts/probe').write_bytes(b'nested')
    if (ns/'attempts/probe').read_bytes()!=b'nested':raise RuntimeError('NESTED_WRITE_FAILED')


def run_owner(home, uid, gid, fenced):
    pid=os.fork()
    if pid==0:
        try:
            limit=resource.getrlimit(resource.RLIMIT_NOFILE)[0]
            need(type(limit) is int and 3<=limit<=2147483647,'CANARY_FD_LIMIT')
            os.closerange(3,limit)
            os.setgroups([]);os.setgid(gid);os.setuid(uid)
            if os.getresuid()!=(uid,uid,uid) or os.getresgid()!=(gid,gid,gid):os._exit(90)
            owner_ops(home,fenced)
        except BaseException:os._exit(91)
        os._exit(0)
    try:
        stop=time.monotonic()+15
        while time.monotonic()<stop:
            got,status=os.waitpid(pid,os.WNOHANG)
            if got:
                need(os.WIFEXITED(status) and os.WEXITSTATUS(status)==0,'CANARY_OWNER_OPERATION_FAILED')
                return
            time.sleep(.02)
        raise Hold('CANARY_OWNER_TIMEOUT')
    finally:
        try:
            # Reap on timeout or interruption without touching any other PID.
            got,_=os.waitpid(pid,os.WNOHANG)
            if not got:os.kill(pid,signal.SIGKILL);os.waitpid(pid,0)
        except ChildProcessError:pass


def persist_recovery_record(root_fd, temp, expected, anchors):
    """Persist exact disposable-root identity and two original flag words before ioctl."""
    st=os.fstat(root_fd)
    need((st.st_dev,mount_id(root_fd))==expected,'CANARY_JOURNAL_MOUNT_DRIFT')
    payload={'schema':'rc6.b4.disposable-canary-flags.v1',
             'fixture':{'path':str(temp),'dev':st.st_dev,'ino':st.st_ino,'mount_id':expected[1]},
             'anchors':anchors}
    raw=json.dumps(payload,sort_keys=True,separators=(',',':')).encode('ascii')
    fd=os.open('fixture-flags.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=root_fd)
    try:
        need(os.write(fd,raw)==len(raw),'CANARY_JOURNAL_WRITE');os.fsync(fd);os.fsync(root_fd)
    finally:os.close(fd)
    print(json.dumps({'phase':'CANARY_JOURNAL_READY','fixture':payload['fixture'],
                      'journal_sha256':hashlib.sha256(raw).hexdigest()},sort_keys=True),flush=True)

def same_device_canary():
    need(os.geteuid()==0 and os.getuid()==0,'CANARY_ROOT_REQUIRED')
    need(os.getresuid()==(0,0,0),'CANARY_ROOT_IDENTITY')
    need(shutil.rmtree.avoids_symlink_attacks,'CANARY_SAFE_CLEANUP_UNAVAILABLE')
    pw=pwd.getpwuid(UID);gid=pw.pw_gid
    need((pw.pw_name,gid,pw.pw_dir)==('porotaadmin',1000,'/home/porotaadmin'),
           'CANARY_ACCOUNT_IDENTITY')
    real_home=Path(pw.pw_dir);base=real_home.parent
    need(base!=Path('/') and real_home.name not in ('','.','..'),'CANARY_HOME_INVALID')
    retained=False;temp=None
    with ExitStack() as stack:
        base_fd=open_absolute(base,stack)
        parent_st=os.fstat(base_fd)
        need(parent_st.st_uid==0 and parent_st.st_mode&0o022==0,'CANARY_BASE_NOT_ROOT_PROTECTED')
        # Open real directories read-only solely to compare mount/device. Never
        # use their descriptors in a setflags or fchmod call.
        real_fd=os.open(real_home.name,DIR_FLAGS,dir_fd=base_fd);stack.callback(os.close,real_fd)
        need(os.fstat(real_fd).st_uid==UID,'CANARY_REAL_HOME_OWNER')
        real_local=os.open('.local',DIR_FLAGS,dir_fd=real_fd);stack.callback(os.close,real_local)
        real_parent=os.open('state',DIR_FLAGS,dir_fd=real_local);stack.callback(os.close,real_parent)
        real_ns=os.open('porota-rc6',DIR_FLAGS,dir_fd=real_parent);stack.callback(os.close,real_ns)
        expected=(parent_st.st_dev,mount_id(base_fd))
        need(all((os.fstat(fd).st_dev,mount_id(fd))==expected for fd in (real_fd,real_local,real_parent,real_ns)),
               'CANARY_TARGET_MOUNT_DIFFERS')
        temp=Path(tempfile.mkdtemp(prefix='.porota-b4-canary-',dir=base))
        temp.chmod(0o711)  # root owns the outer directory, UID can traverse only
        root_fd=os.open(temp.name,DIR_FLAGS,dir_fd=base_fd);stack.callback(os.close,root_fd)
        need(os.fstat(root_fd).st_uid==0 and (os.fstat(root_fd).st_dev,mount_id(root_fd))==expected,'CANARY_FIXTURE_MOUNT')
        home=temp/'fixture-home'
        try:
            setup(home,UID,gid)
            run_owner(home,UID,gid,False)
            home_fd=os.open('fixture-home',DIR_FLAGS,dir_fd=root_fd);stack.callback(os.close,home_fd)
            local_fd=os.open('.local',DIR_FLAGS,dir_fd=home_fd);stack.callback(os.close,local_fd)
            fds=_open_layout(local_fd,stack,UID,gid)
            verify_fixture_layout(home_fd,fds,UID,gid,expected)
            # A root-owned fsynced recovery journal records only fixture inode
            # identities/flags. If interrupted uncleanly, this survives. No real
            # state path or secret content in the journal.
            def record(obj):
                # Make fixture names durable before any flag write. A kill after
                # the flushed receipt can only leave this isolated fixture.
                for fd in (base_fd,root_fd,home_fd,*fds.values()):os.fsync(fd)
                persist_recovery_record(root_fd,temp,expected,obj)
            # The baseline positive operations occurred before lock acquisition.
            for role in ('admission','main'):fcntl.flock(fds[role],fcntl.LOCK_EX|fcntl.LOCK_NB)
            fence=FlagFence(fds,LinuxFlags(),record)
            try:
                fence.acquire()
                verify_fixture_layout(home_fd,fds,UID,gid,expected)
                run_owner(home,UID,gid,True)
                fence.verify()
                verify_fixture_layout(home_fd,fds,UID,gid,expected)
                # Test that root can change the exact target mode by FD while
                # both surrounding directory name anchors are immutable.
                os.fchmod(fds['parent'],0o755)
                verify_fixture_layout(home_fd,fds,UID,gid,expected,after=True)
                fence.verify()
            finally:
                try:fence.restore()
                except CleanupUnknown:
                    retained=True;raise
            need(all(LinuxFlags().get(fd)==fence.original[r] for r,fd in fds.items()),'CANARY_RESTORE_DRIFT')
            verify_fixture_layout(home_fd,fds,UID,gid,expected,after=True)
            # Check owner operations again after restoration; fixture target mode
            # now 0755; owner permissions are unchanged. No live state touched.
            run_owner(home,UID,gid,False)
            return {'canary':'PHYSICAL_SAME_MOUNT_FIXTURE_PASS','mount_id':expected[1],
                    'dev':expected[0],'owner_operations_before_and_after':True,
                    'name_replacement_denied_while_fenced':True,'nested_access_succeeded':True,
                    'target_chmod_succeeded':True,'original_flags_restored':True,
                    'B4':'HOLD','B5':'NOT_EXECUTED','B6':'NO_VERIFICADO','live_EXIT_PAUSE_real0':'NO_VERIFICADO'}
        finally:
            if not retained:
                # Path is random, root-owned outer directory and known inode.
                named=os.stat(temp.name,dir_fd=base_fd,follow_symlinks=False)
                opened=os.fstat(root_fd)
                need((named.st_dev,named.st_ino,named.st_uid)==(opened.st_dev,opened.st_ino,0) and stat.S_ISDIR(named.st_mode),
                       'CANARY_CLEANUP_NAME_DRIFT')
                shutil.rmtree(temp)
            else:
                print(json.dumps({'retained_fixture':str(temp),'status':'CANARY_FLAGS_RESTORE_UNKNOWN'}),flush=True)


def main():
    def interrupted(*_):raise Hold('CANARY_INTERRUPTED')
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGINT,interrupted)
    import sys
    if len(sys.argv)!=1:raise SystemExit('CANARY_NO_ARGUMENTS')
    try:print(json.dumps(same_device_canary(),sort_keys=True),flush=True)
    except Exception as ex:
        print(json.dumps({'canary':'HOLD','reason':str(ex) if isinstance(ex,Hold) else type(ex).__name__,
                          'B4':'HOLD','B5':'NOT_EXECUTED','B6':'NO_VERIFICADO'}),flush=True)
        raise SystemExit(2)

if __name__=='__main__':main()

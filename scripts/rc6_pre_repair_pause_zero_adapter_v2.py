"""LOCAL successor, non-entrypoint concrete adapters; needs NEW protected authority.
No SSH, dispatch, action, repair, state tree access or direct invocation."""
from contextlib import contextmanager, ExitStack
import fcntl
import os
from pathlib import Path
import pwd
import re
import selectors
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import types

# Caller loads exact reviewed core bytes in memory, never installed source.
ANCESTOR_WIRE_PIN = "39f6c143c15d329a76a99d031a20713c6adc4d6ee292a2feaba714c2e5c3adcb"
UID,GID,NAME,HOME = 1000,1000,"porotaadmin",Path("/home/porotaadmin")
ROOT = Path("/opt/porota-trading")
DB = ROOT/"data/paper_v17/observer_v17.db"
INTENT = HOME/".config/porota-rc6/operator/paper-rearm-v1.json"
SOCKET = Path("/run/user/1000/porota-rc6-docker.sock")
CLIENT = HOME/".config/porota-rc6/client"
DOCKER = Path("/usr/bin/docker")
DIR_FLAGS = os.O_PATH|os.O_NOFOLLOW|os.O_DIRECTORY|os.O_CLOEXEC
FILE_FLAGS = os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC
MAX_DOCKER = 2*1024**2
CHILD_CLEANUP_SECONDS=2
class Hold(ValueError): pass
def need(x, reason):
    if not x: raise Hold(reason)
def stamp(s): return (s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink)
def mount(fd):
    with open(f"/proc/self/fdinfo/{fd}","rb",buffering=0) as f: raw=f.read(4097)
    rows=re.findall(rb"^mnt_id:[ \t]*([0-9]+)$",raw,re.M)
    need(len(raw)<=4096 and len(rows)==1,"MOUNT_UNVERIFIED")
    return int(rows[0])

def safe_dir(s, owners):
    need(stat.S_ISDIR(s.st_mode) and (s.st_uid,s.st_gid) in owners and not s.st_mode&0o022,"DIRECTORY_CUSTODY")

@contextmanager
def _directory(parent,name,owners):
    need(type(name) is str and name not in ("",".","..") and "/" not in name,"PATH_COMPONENT")
    fd=os.open(name,DIR_FLAGS,dir_fd=parent)
    try:
        before=os.fstat(fd);safe_dir(before,owners)
        base=(stamp(before),mount(fd))
        need(stamp(os.stat(name,dir_fd=parent,follow_symlinks=False))==base[0],"DIRECTORY_DRIFT")
        yield fd,base
        need((stamp(os.fstat(fd)),mount(fd))==base and
             stamp(os.stat(name,dir_fd=parent,follow_symlinks=False))==base[0],"DIRECTORY_DRIFT")
    finally: os.close(fd)

@contextmanager
def _file(parent,name,owner,*,kind="regular",mode=None):
    fd=os.open(name,FILE_FLAGS,dir_fd=parent)
    try:
        before=os.fstat(fd)
        need((before.st_uid,before.st_gid)==owner and before.st_nlink==1 and
             (stat.S_ISREG(before.st_mode) if kind=="regular" else stat.S_ISSOCK(before.st_mode)) and
             not before.st_mode&(0o002 if kind=="socket" else 0o022) and (mode is None or stat.S_IMODE(before.st_mode)==mode),"FILE_CUSTODY")
        base=(stamp(before),mount(fd))
        need(stamp(os.stat(name,dir_fd=parent,follow_symlinks=False))==base[0],"FILE_DRIFT")
        yield base
        need((stamp(os.fstat(fd)),mount(fd))==base and
             stamp(os.stat(name,dir_fd=parent,follow_symlinks=False))==base[0],"FILE_DRIFT")
    finally:os.close(fd)

def _absent(parent,name):
    try: os.stat(name,dir_fd=parent,follow_symlinks=False)
    except FileNotFoundError: return
    raise Hold("JOURNAL_OR_UNEXPECTED_FILE")

@contextmanager
def _root():
    fd=os.open("/",DIR_FLAGS)
    try:
        s=os.fstat(fd);safe_dir(s,{(0,0)})
        before=(stamp(s),mount(fd))
        yield fd,before
        need((stamp(os.fstat(fd)),mount(fd))==before and stamp(os.lstat("/"))==before[0],"ROOT_DRIFT")
    finally:os.close(fd)

def _db_fixture(parent,owner,*,base_mount):
    """Exact filenames, metadata only (including O_PATH), no payload read."""
    with ExitStack() as stack:
        _absent(parent,"observer_v17.db-journal")
        files=[stack.enter_context(_file(parent,"observer_v17.db"+suffix,owner))
               for suffix in ("","-wal","-shm")]
        need(all(f[1]==base_mount for f in files) and len({f[0][0] for f in files})==1 and
             len({f[0][1] for f in files})==3,"SIDECAR_MOUNT_ALIAS")
        _absent(parent,"observer_v17.db-journal")
        return tuple(files)

def db_custody():
    owner=(UID,GID)
    with _root() as (root,rs), _directory(root,"opt",{(0,0)}) as (opt,os_):
        with _directory(opt,"porota-trading",{(0,0),owner}) as (project,ps):
            with _directory(project,"data",{owner}) as (data,ds):
                with _directory(data,"paper_v17",{owner}) as (paper,paps):
                    need(paps[1]==ds[1] and paps[0][0]==ds[0][0],"DATABASE_MOUNT")
                    f=_db_fixture(paper,owner,base_mount=paps[1])
                    return (rs,os_,ps,ds,paps),f

def operator_socket_custody():
    """Independent trusted .config / runtime socket endpoints, no state subtree."""
    owner=(UID,GID)
    with _root() as (r,rs), ExitStack() as st:
        h,hs=st.enter_context(_directory(r,"home",{(0,0)}))
        login,ls=st.enter_context(_directory(h,NAME,{owner}))
        config,cs=st.enter_context(_directory(login,".config",{owner}))
        porota,pcs=st.enter_context(_directory(config,"porota-rc6",{owner}))
        operator,ops=st.enter_context(_directory(porota,"operator",{owner}))
        need(stat.S_IMODE(ops[0][4])==0o700,"OPERATOR_MODE")
        intent=st.enter_context(_file(operator,"paper-rearm-v1.json",owner,mode=0o600))
        client,cls=st.enter_context(_directory(porota,"client",{owner}))
        # Provisioner creates the dedicated client directory. Refuse user
        # config/context/plugin inputs, including aliases, rather than reading
        # them or allowing a Docker CLI plugin/credential helper indirection.
        # This is metadata-only; absence can be verified but not assumed.
        for name in ("config.json","contexts","cli-plugins"):
            _absent(client,name)
        run,runs=st.enter_context(_directory(r,"run",{(0,0)}))
        user,us=st.enter_context(_directory(run,"user",{(0,0)}))
        runtime,rt=st.enter_context(_directory(user,"1000",{owner}))
        need(stat.S_IMODE(rt[0][4])==0o700,"ROOTLESS_RUNTIME_PRIVATE")
        sock=st.enter_context(_file(runtime,SOCKET.name,owner,kind="socket"))
        usr,urs=st.enter_context(_directory(r,"usr",{(0,0)}))
        binary,bs=st.enter_context(_directory(usr,"bin",{(0,0)}))
        docker=st.enter_context(_file(binary,"docker",(0,0)))
        need(bool(docker[0][4]&0o111) and not docker[0][4]&0o6000,"DOCKER_EXECUTABLE")
        return (rs,hs,ls,cs,pcs,ops,intent,cls,runs,us,rt,sock,urs,bs,docker)

class Sidecars:
    def __init__(self,capture=db_custody):
        self.capture=capture;self.baseline=None
    def __call__(self):
        current=self.capture()
        if self.baseline is None:self.baseline=current
        need(current==self.baseline,"DATABASE_CUSTODY_DRIFT")
        return tuple((x[0][0],x[0][1],x[0][2]) for x in current[1])

QUERIES=("PRAGMA query_only=ON","BEGIN","SELECT id,mode,real_orders_sent FROM observer_state LIMIT 2",
         "SELECT id,dataset_id FROM paper_workspace LIMIT 2")
class QueryConnection:
    """Guard exact canonical ordered SQL, no arbitrary SQL or commit API."""
    def __init__(self,connection):self.connection=connection;self.index=0
    def execute(self,sql):
        need(self.index<len(QUERIES) and sql==QUERIES[self.index],"SQL_QUERY_DENIED")
        self.index+=1
        return self.connection.execute(sql)
    def close(self):
        self.connection.close()

class QueryModule:
    Error=sqlite3.Error
    def __init__(self,uri,sidecars,connect=sqlite3.connect):
        self.uri=uri;self.sidecars=sidecars;self._connect=connect
    def connect(self,database,*,uri,timeout):
        need(database==self.uri and uri is True and type(timeout) is int and timeout==3,"SQL_URI_DENIED")
        self.sidecars()
        connection=self._connect(database,uri=True,timeout=3)
        return QueryConnection(connection)

def _verify_output_pipe(read_fd,write_fd):
    """Only our new anonymous FIFO pair, with exact access and FD_CLOEXEC.

    Popen(stdout=PIPE) emits Python's integer-path open audit while wrapping
    its read end. Passing the owned write fd instead preserves the existing
    open-deny hook, not an exemption for arbitrary integer-path opens.
    """
    need(type(read_fd) is int and type(write_fd) is int and read_fd>2 and write_fd>2 and read_fd!=write_fd,
         "DOCKER_PIPE_FD")
    a,b=os.fstat(read_fd), os.fstat(write_fd)
    need(stat.S_ISFIFO(a.st_mode) and stat.S_ISFIFO(b.st_mode) and
         (a.st_dev,a.st_ino)==(b.st_dev,b.st_ino),"DOCKER_PIPE_IDENTITY")
    for fd,access in ((read_fd,os.O_RDONLY),(write_fd,os.O_WRONLY)):
        need(fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE==access and
             not fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_NONBLOCK and
             bool(fcntl.fcntl(fd,fcntl.F_GETFD)&fcntl.FD_CLOEXEC) and not os.get_inheritable(fd),
             "DOCKER_PIPE_FLAGS")

class Runner:
    def __init__(self,core,host,identity,document,null_pair,boundary=operator_socket_custody):
        self.core=core;self.host=host;self.identity=identity;self.doc=document;self.null_pair=null_pair
        self.boundary=boundary;self.base=None;self.active_pid=None
        self.env=identity.environment()
    def check_boundary(self):
        now=self.boundary()
        if self.base is None:self.base=now
        need(now==self.base,"DOCKER_OPERATOR_PATH_DRIFT")
    def allowed(self,argv,env,cwd):
        return cwd=="/" and env==self.env and self.core.exact_docker_command(tuple(argv),self.identity,self.doc,self.host)
    def normalize(self,argv):
        a=tuple(argv); original=("container","exec",self.doc["roles"]["observer"],"python","-B","-c",self.host.OPERATOR_PAUSE_PROBE)
        if a[3:]==original:a=a[:6]+("/usr/bin/timeout","--signal=TERM","--kill-after=2s","12s")+a[6:]
        return a
    def __call__(self,argv,*,timeout,env,cwd,check,text,stdout,stderr):
        a=self.normalize(argv)
        need(self.allowed(a,env,cwd) and check is False and text is True and stdout==subprocess.PIPE and
             stderr==subprocess.DEVNULL and type(timeout) is int and 0<timeout<=60,"DOCKER_COMMAND_DENIED")
        self.check_boundary()
        stdin,err=self.null_pair.streams()
        deadline=time.monotonic()+min(timeout+5,24)
        process=None;read_fd=write_fd=None
        try:
            read_fd,write_fd=os.pipe2(os.O_CLOEXEC)
            _verify_output_pipe(read_fd,write_fd)
            need(len({stdin,err,read_fd,write_fd})==4,"DOCKER_PIPE_FD")
            process=subprocess.Popen(a,stdin=stdin,stdout=write_fd,stderr=err,env=env,cwd=cwd,close_fds=True)
            self.active_pid=process.pid
            # The child exec owns fd1; retaining our write end would prevent EOF.
            os.close(write_fd);write_fd=None
            with selectors.DefaultSelector() as sel:
                sel.register(read_fd,selectors.EVENT_READ);out=bytearray()
                while sel.get_map():
                    budget=deadline-time.monotonic();need(budget>0,"DOCKER_TIMEOUT")
                    for key,_ in sel.select(budget):
                        chunk=os.read(key.fd,min(8192,MAX_DOCKER+1-len(out)))
                        if not chunk:sel.unregister(key.fileobj)
                        else:out.extend(chunk);need(len(out)<=MAX_DOCKER,"DOCKER_OUTPUT_LIMIT")
                budget=deadline-time.monotonic();need(budget>0,"DOCKER_TIMEOUT")
                code=process.wait(timeout=budget)
            self.check_boundary()
            return subprocess.CompletedProcess(a,code,bytes(out).decode("utf-8"),"")
        finally:
            try:
                if process is not None and process.poll() is None:
                    # Existing audit permits SIGKILL only for own active PID.
                    process.kill();process.wait(timeout=CHILD_CLEANUP_SECONDS)
            finally:
                self.active_pid=None
                try:
                    if write_fd is not None:os.close(write_fd)
                finally:
                    if read_fd is not None:os.close(read_fd)

# Narrow Python process audit. SQLite C-level reads and trusted Docker CLI
# subprocess are bounded by exact URI/SQL/command and path custody, not by
# Python's audit hook. No claim of OS-enforced read-only or SHM byte immutability.
DIR_NAMES=frozenset(("/","opt","porota-trading","data","paper_v17","home",NAME,".config","porota-rc6","operator","client",
                     "run","user","1000","usr","bin",str(HOME)))
FILES=frozenset(("observer_v17.db","observer_v17.db-wal","observer_v17.db-shm",INTENT.name,SOCKET.name,"docker"))
def audit(runner):
    denied={"socket.__new__","socket.connect","socket.getaddrinfo","os.system","os.exec","os.posix_spawn","os.fork","os.forkpty",
            "os.mkdir","os.rmdir","os.remove","os.rename","os.chmod","os.chown","os.link","os.symlink","os.truncate",
            "os.utime","os.setxattr","os.removexattr","os.chdir","os.chroot","os.setuid","os.setgid","os.setgroups","os.setpriority","os.chflags","ctypes.dlopen",
            "ctypes.dlsym","fcntl.flock","fcntl.lockf","fcntl.ioctl","sys.addaudithook","os.listdir","os.scandir"}
    def hook(event,args):
        need(event not in denied,"HOST_IO_DENIED")
        if event=="open":
            path,_,flags=args
            need(type(path) is str and type(flags) is int and not flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND),"HOST_OPEN_DENIED")
            if flags&os.O_DIRECTORY:
                need(path in DIR_NAMES and flags&os.O_NOFOLLOW,"DIRECTORY_OPEN_DENIED")
            elif flags&os.O_PATH:
                need(path in FILES and flags&os.O_NOFOLLOW,"METADATA_OPEN_DENIED")
            else:
                match=re.fullmatch(r"/proc/self/fdinfo/([1-9][0-9]{0,6})",path)
                if match:
                    fd=int(match[1]);need(fd>2 and flags&os.O_ACCMODE==os.O_RDONLY and
                         not flags&~(os.O_RDONLY|os.O_CLOEXEC) and
                         (stat.S_ISDIR(os.fstat(fd).st_mode) or stat.S_ISREG(os.fstat(fd).st_mode) or stat.S_ISSOCK(os.fstat(fd).st_mode)),"FDINFO_DENIED")
                else:need(path==str(INTENT) and flags&os.O_NOFOLLOW and not flags&~(os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC),"PAYLOAD_OPEN_DENIED")
        elif event=="sqlite3.connect":need(args[0]==DB.as_uri()+"?mode=ro","SQL_CONNECT_DENIED")
        elif event=="subprocess.Popen":
            executable,argv,cwd,env=args
            need(executable==str(DOCKER) and type(argv) in (list,tuple) and runner.allowed(argv,env,cwd),"DOCKER_SPAWN_DENIED")
        elif event=="os.kill":need(args==(runner.active_pid,signal.SIGKILL),"PROCESS_SIGNAL_DENIED")
        elif event=="fcntl.fcntl":need(args[1] in (fcntl.F_GETFD,fcntl.F_GETFL),"FCNTL_DENIED")
    return hook

def observe_after_verified_identity(core,ancestor_raw,runtime_raw,sources,null_pair):
    """No entrypoint; external fresh authority MUST verify actual Droplet metadata
    identity, lease, archive and exact source/core/null helper receipt pins FIRST.
    This function installs a permanent audit hook in dedicated child only.
    """
    stage="INPUT"
    try:
        core.candidate(ancestor_raw,ANCESTOR_WIRE_PIN)
        doc=core.original_document(runtime_raw)
        a=pwd.getpwuid(os.getuid())
        need((os.getuid(),os.geteuid(),os.getgid(),os.getegid(),a.pw_uid,a.pw_gid,a.pw_name,a.pw_dir)==
             (UID,UID,GID,GID,UID,GID,NAME,str(HOME)),"HOST_IDENTITY")
        stage="MEMORY_SOURCE"
        host=core.load_sources(sources);identity=host.Identity.current()
        stage="AUDIT"
        side=Sidecars(); runner=Runner(core,host,identity,doc,null_pair)
        host.sqlite3=QueryModule(DB.as_uri()+"?mode=ro",side)
        sys.addaudithook(audit(runner))
        stage="BOUNDARY"
        runner.check_boundary()
        stage="OBSERVATION"
        result=core.observe_cuts(host,identity,doc,audited_docker=host.Docker(identity,run=runner),sidecar_identity=side)
        stage="BOUNDARY"
        runner.check_boundary()
        return result
    except Exception as exc:
        # Only the new core's fixed observation enum may refine the generic
        # stage; no raw exception, path, command, output or metadata crosses.
        if stage=="OBSERVATION" and isinstance(exc,core.ObservationHold):
            if type(exc.stage) is str and exc.stage in core.OBSERVATION_STAGES:
                stage=exc.stage
        return {"schema":"rc6.pre-repair-pause-zero-component.v1","state":"HOLD","stage":stage,
                "real_orders_sent":None,"current_binding":"NO_VERIFICADO","installed_source_custody":"NOT_AUTHENTICATED",
                "mutation_authority":False,"repair_authority":False,"release_authority":False,"automatic_go":False}

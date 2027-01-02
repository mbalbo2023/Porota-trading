"""Non-entrypoint V3 boundary metadata component. No host authority.

Dedicated isolated child only, after independently authenticated droplet and
one-shot lease / predecessor custody. Fixed O_PATH metadata walk, own-FD
fdinfo bounded reads, exact client absence. No payload, SQLite, Docker,
socket, subprocess, state traversal, creation or mutation. A success is
boundary metadata shape ONLY; never PAUSE/real0 or server-wide read-only.
"""
from contextlib import ExitStack
import errno
import fcntl
import os
import re
import stat
import sys

UID=GID=1000
LOGIN="porotaadmin"
HOME="/home/porotaadmin"
ROOT_OWNER=(0,0)
LOGIN_OWNER=(UID,GID)
DIR_FLAGS=os.O_PATH|os.O_NOFOLLOW|os.O_DIRECTORY|os.O_CLOEXEC
LEAF_FLAGS=os.O_PATH|os.O_NOFOLLOW|os.O_CLOEXEC
INFO_FLAGS=os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW
SCHEMA="rc6.ancestor-boundary-metadata-component.v3"
ROLES=("ROOT","HOME_PARENT","LOGIN","CONFIG","POROTA","OPERATOR","INTENT","CLIENT",
       "RUN","RUN_USER","RUNTIME","SOCKET","USR","BIN","DOCKER")
PARENT={"HOME_PARENT":"ROOT","LOGIN":"HOME_PARENT","CONFIG":"LOGIN","POROTA":"CONFIG",
        "OPERATOR":"POROTA","INTENT":"OPERATOR","CLIENT":"POROTA","RUN":"ROOT",
        "RUN_USER":"RUN","RUNTIME":"RUN_USER","SOCKET":"RUNTIME","USR":"ROOT",
        "BIN":"USR","DOCKER":"BIN"}
NAMES={"ROOT":"/","HOME_PARENT":"home","LOGIN":LOGIN,"CONFIG":".config","POROTA":"porota-rc6",
       "OPERATOR":"operator","INTENT":"paper-rearm-v1.json","CLIENT":"client","RUN":"run","RUN_USER":"user",
       "RUNTIME":"1000","SOCKET":"porota-rc6-docker.sock","USR":"usr","BIN":"bin","DOCKER":"docker"}
ROOT_ROLES=frozenset(("ROOT","HOME_PARENT","RUN","RUN_USER","USR","BIN","DOCKER"))
LEAVES=frozenset(("INTENT","SOCKET","DOCKER"))
ABSENCES=(("CLIENT_CONFIG","config.json"),("CLIENT_CONTEXTS","contexts"),("CLIENT_PLUGINS","cli-plugins"))
STAGE_ROLES=frozenset((*ROLES,*(r for r,_ in ABSENCES),"CUT","AUDIT","IDENTITY"))
CLASSES=frozenset(("ABSENT","ALIAS_OR_KIND","ACCESS_DENIED","IO_UNVERIFIED","DIRECTORY_CUSTODY",
    "FILE_CUSTODY","MOUNT_UNVERIFIED","METADATA_DRIFT","PRIVATE_MODE","EXECUTABLE_MODE",
    "FORBIDDEN_INPUT_PRESENT","AUDIT_DENIED","FD_SCOPE","UNVERIFIED"))
STAGES=frozenset(f"BOUNDARY_{r}_{k}" for r in STAGE_ROLES for k in CLASSES)
MAX_FD=9999999
MOUNT_LINE=re.compile(rb"^mnt_id:[ \t]*([0-9]+)$",re.M)

class Hold(ValueError):
    def __init__(self,role,kind):
        s=f"BOUNDARY_{role}_{kind}"
        self.stage=s if s in STAGES else "BOUNDARY_CUT_UNVERIFIED"
        super().__init__(self.stage)

def need(ok,role,kind):
    if not ok: raise Hold(role,kind)

def convert(role,exc):
    if isinstance(exc,Hold):raise exc
    if isinstance(exc,OSError):
        kind={errno.ENOENT:"ABSENT",errno.ENOTDIR:"ALIAS_OR_KIND",errno.ELOOP:"ALIAS_OR_KIND",
              errno.EACCES:"ACCESS_DENIED",errno.EPERM:"ACCESS_DENIED"}.get(exc.errno,"IO_UNVERIFIED")
        raise Hold(role,kind) from None
    raise Hold(role,"UNVERIFIED") from None

def stamp(s):
    # Exact V2 metadata predicate + same fd mount. No payload or listing.
    return (s.st_dev,s.st_ino,s.st_uid,s.st_gid,s.st_mode,s.st_nlink)

def _fd(fd):return type(fd) is int and 2<fd<=MAX_FD

class _Boundary:
    """Private, dedicated child. Not a security boundary against arbitrary Python."""
    def __init__(self):
        self.registry={}
        self.owned=set()
        self.pending=None
        self.closed=False
        self.install=False
        self.active_role="AUDIT"
        self.audit_probe=object()
        self.audit_seen=False

    def hook(self,event,args):
        # Unconditionally deny mutation/execution/network/SQL routes even when
        # a metadata operation is pending; no inherited V2 payload allowances.
        if event=="rc6.ancestor-boundary-v3.audit-probe":
            need(args==(self.audit_probe,) and not self.audit_seen,"AUDIT","AUDIT_DENIED")
            self.audit_seen=True
            return
        if event.startswith(("socket.","sqlite3.","subprocess.","ctypes.","os.","sys.")) or event in (
            "exec","compile","import","code.__new__","function.__new__","fcntl.flock","fcntl.lockf","fcntl.ioctl"):
            raise Hold(self.active_role,"AUDIT_DENIED")
        if event=="open":
            want=self.pending
            self.pending=None
            need(type(want) is tuple and type(args) is tuple and len(args)==3
                and type(args[0]) is str and args[0]==want[0]
                and args[1] is None and type(args[2]) is int and args[2]==want[1],
                self.active_role,"AUDIT_DENIED")
        elif event=="fcntl.fcntl":
            need(type(args) is tuple and len(args)>=2 and _fd(args[0]) and args[0] in self.owned
                 and args[1] in (fcntl.F_GETFD,fcntl.F_GETFL),self.active_role,"AUDIT_DENIED")

    def start(self):
        need(not self.install and not self.closed,"AUDIT","FD_SCOPE")
        sys.addaudithook(self.hook)
        sys.audit("rc6.ancestor-boundary-v3.audit-probe",self.audit_probe)
        need(self.audit_seen,"AUDIT","AUDIT_DENIED")
        self.install=True

    def _open(self,role,path,flags,*,parent=None):
        need(self.install and not self.closed and self.pending is None,role,"FD_SCOPE")
        if flags==INFO_FLAGS:
            need(parent is None and role in self.registry and
                 path==f"/proc/self/fdinfo/{self.registry[role]}",role,"FD_SCOPE")
        else:
            expected=LEAF_FLAGS if role in LEAVES else DIR_FLAGS
            need(role in ROLES and role not in self.registry and path==NAMES[role] and flags==expected
                 and ((role=="ROOT" and parent is None) or
                      (role!="ROOT" and parent==self.registry.get(PARENT.get(role)) and parent in self.owned)),
                 role,"FD_SCOPE")
        self.active_role=role
        self.pending=(path,flags)
        fd=None
        try:
            fd=os.open(path,flags) if parent is None else os.open(path,flags,dir_fd=parent)
            need(self.pending is None and _fd(fd) and fd not in self.owned,role,"FD_SCOPE")
            self.owned.add(fd)
            return fd
        except BaseException as exc:
            if fd is not None and fd not in self.owned:
                try:os.close(fd)
                except OSError:pass
            if isinstance(exc,(Hold,OSError)):convert(role,exc)
            raise
        finally:self.pending=None

    def _close(self,fd):
        # Never retry uncertain close (Linux can recycle an fd); only the
        # registered owner can close, and remove registration before close.
        need(fd in self.owned,self.active_role,"FD_SCOPE")
        self.owned.remove(fd)
        os.close(fd)

    def _flags(self,role,fd,expected):
        need(fd in self.owned and fcntl.fcntl(fd,fcntl.F_GETFL)==(expected&~os.O_CLOEXEC)
             and fcntl.fcntl(fd,fcntl.F_GETFD)==fcntl.FD_CLOEXEC and not os.get_inheritable(fd),
             role,"FD_SCOPE")

    def _mount(self,role,fd):
        self.active_role=role
        need(self.registry.get(role)==fd and fd in self.owned,role,"FD_SCOPE")
        info=self._open(role,f"/proc/self/fdinfo/{fd}",INFO_FLAGS)
        try:
            need(stat.S_ISREG(os.fstat(info).st_mode) and
                 fcntl.fcntl(info,fcntl.F_GETFL)&os.O_ACCMODE==os.O_RDONLY and
                 fcntl.fcntl(info,fcntl.F_GETFD)==fcntl.FD_CLOEXEC,role,"FD_SCOPE")
            raw=bytearray()
            while len(raw)<=4096:
                chunk=os.read(info,4097-len(raw))
                if not chunk:break
                raw.extend(chunk)
            rows=MOUNT_LINE.findall(raw)
            need(len(raw)<=4096 and len(rows)==1 and 0<len(rows[0])<=19 and
                 0<int(rows[0])<2**63,role,"MOUNT_UNVERIFIED")
            return int(rows[0])
        finally:self._close(info)

    def _shape(self,role,s,*,fixture_root_owner=None):
        owner=(fixture_root_owner if role in ROOT_ROLES and fixture_root_owner is not None else
               ROOT_OWNER if role in ROOT_ROLES else LOGIN_OWNER)
        if role not in LEAVES:
            need(stat.S_ISDIR(s.st_mode) and (s.st_uid,s.st_gid)==owner and not s.st_mode&0o022,
                 role,"DIRECTORY_CUSTODY")
            if role in ("OPERATOR","RUNTIME"):
                need(stat.S_IMODE(s.st_mode)==0o700,role,"PRIVATE_MODE")
        else:
            need((s.st_uid,s.st_gid)==owner and s.st_nlink==1 and
                 (stat.S_ISSOCK(s.st_mode) if role=="SOCKET" else stat.S_ISREG(s.st_mode))
                 and not s.st_mode&(0o002 if role=="SOCKET" else 0o022)
                 and (role!="INTENT" or stat.S_IMODE(s.st_mode)==0o600),role,"FILE_CUSTODY")
            if role=="DOCKER":
                need(bool(s.st_mode&0o111) and not s.st_mode&0o6000,role,"EXECUTABLE_MODE")

    def _snapshot(self,role,*,fixture_root_owner=None):
        self.active_role=role
        fd=self.registry[role]
        try:
            need(fd in self.owned,role,"FD_SCOPE")
            self._flags(role,fd,LEAF_FLAGS if role in LEAVES else DIR_FLAGS)
            before=os.fstat(fd);self._shape(role,before,fixture_root_owner=fixture_root_owner)
            m=self._mount(role,fd)
            if role=="ROOT":
                # Local fixtures use a preopened synthetic root and never
                # stat executor '/'; production always rechecks exact '/'.
                named=os.fstat(fd) if fixture_root_owner is not None else os.lstat("/")
            else:
                named=os.stat(NAMES[role],dir_fd=self.registry[PARENT[role]],follow_symlinks=False)
            need(stamp(before)==stamp(named)==stamp(os.fstat(fd)),role,"METADATA_DRIFT")
            return stamp(before),m
        except (Hold,OSError) as exc:convert(role,exc)

    def _absences(self):
        for role,name in ABSENCES:
            self.active_role=role
            try:os.stat(name,dir_fd=self.registry["CLIENT"],follow_symlinks=False)
            except FileNotFoundError:continue
            except OSError as exc:convert(role,exc)
            raise Hold(role,"FORBIDDEN_INPUT_PRESENT")

    def _walk(self,*,fixture_root_fd=None,fixture_root_owner=None):
        # The only fixture entry supplies already opened synthetic root; the
        # live entry below has no parameters and cannot route here as fixture.
        with ExitStack() as stack:
            initial=[]
            for role in ROLES:
                self.active_role=role
                if role=="ROOT" and fixture_root_fd is not None:
                    need(_fd(fixture_root_fd) and fixture_root_owner==LOGIN_OWNER,role,"FD_SCOPE")
                    fd=fixture_root_fd
                    need(fd not in self.owned,role,"FD_SCOPE");self.owned.add(fd)
                else:
                    parent=self.registry[PARENT[role]] if role!="ROOT" else None
                    fd=self._open(role,NAMES[role],LEAF_FLAGS if role in LEAVES else DIR_FLAGS,parent=parent)
                try:
                    self.registry[role]=fd
                    stack.callback(self._release,role,fd)
                except BaseException:
                    self._release(role,fd)
                    raise
                # Authenticate each ancestor before descending, not only in
                # the two cuts. Keep every descriptor through both cuts.
                initial.append(self._snapshot(role,fixture_root_owner=fixture_root_owner))
            def cut():
                records=tuple(self._snapshot(role,fixture_root_owner=fixture_root_owner) for role in ROLES)
                self._absences()
                return records
            first,second=cut(),cut()
            need(tuple(initial)==first==second,"CUT","METADATA_DRIFT")

    def _release(self,role,fd):
        self.active_role=role
        self.registry.pop(role,None)
        try:self._close(fd)
        except (Hold,OSError) as exc:convert(role,exc)

    def observe(self,*,fixture_root_fd=None,fixture_root_owner=None):
        try:
            self.start()
            self._walk(fixture_root_fd=fixture_root_fd,fixture_root_owner=fixture_root_owner)
            need(not self.registry and not self.owned and self.pending is None,"CUT","FD_SCOPE")
        finally:
            self.closed=True;self.pending=None

def receipt(stage=None,*,fixture=False):
    ok=stage is None
    need(ok or stage in STAGES,"CUT","UNVERIFIED")
    return {"schema":SCHEMA,"state":"METADATA_BOUNDARY_MATCH_ONLY" if ok else "HOLD",
            "stage":stage,"scope":"FIXTURE_ONLY" if fixture else "FIXED_HOST_COMPONENT_ONLY",
            "physical_runtime":"NO_VERIFICADO","current_binding":"NO_VERIFICADO",
            "installed_source_custody":"NOT_AUTHENTICATED","real_orders_sent":None,"paper_mode":None,
            "root_authority":False,"repair_authority":False,"mutation_authority":False,
            "runtime_authority":False,"release_authority":False,"automatic_go":False,
            "server_enforced_read_only":False}

def _execute(*,fixture_root_fd=None):
    fixture=fixture_root_fd is not None
    try:
        need((os.getuid(),os.geteuid(),os.getgid(),os.getegid())==(UID,UID,GID,GID),"IDENTITY","FD_SCOPE")
        _Boundary().observe(fixture_root_fd=fixture_root_fd,fixture_root_owner=LOGIN_OWNER if fixture else None)
        return receipt(fixture=fixture)
    except Hold as exc:return receipt(exc.stage,fixture=fixture)
    except Exception:return receipt("BOUNDARY_CUT_UNVERIFIED",fixture=fixture)

def observe_fixed_after_authenticated_identity():
    """No caller paths. External sealed authority must authenticate identity.
    The process must have no other untrusted code and must exit after receipt.
    """
    return _execute()

def observe_local_fixture(root_fd):
    """Synthetic root only; receipt cannot confer physical authority."""
    return _execute(fixture_root_fd=root_fd)

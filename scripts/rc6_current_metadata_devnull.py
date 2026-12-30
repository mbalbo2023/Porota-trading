"""Fixed /dev/null endpoints for a future separately reviewed READ_ONLY actor.

Call only before installing the strict readonly_hook, and retain the verified
descriptors while the actor is active. No process, arbitrary path or command
is accepted here; the existing subprocess audit hook remains unchanged.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import stat

_NULL=Path("/dev/null")
_PARENT=Path("/dev")
class NullHold(ValueError):pass

def need(ok):
    if not ok:raise NullHold("CURRENT_METADATA_FIXED_NULL_UNVERIFIED")

def _identity(m):
    return (m.st_dev,m.st_ino,m.st_mode,m.st_uid,m.st_gid,m.st_rdev,m.st_nlink)

def _named():
    root=Path("/").lstat(); parent=_PARENT.lstat()
    need(all(stat.S_ISDIR(x.st_mode) and x.st_uid==0 and not x.st_mode&0o022 for x in (root,parent)))
    node=_NULL.lstat()
    need(stat.S_ISCHR(node.st_mode) and node.st_uid==0 and node.st_gid==0 and node.st_nlink==1
         and stat.S_IMODE(node.st_mode)==0o666
         and os.major(node.st_rdev)==1 and os.minor(node.st_rdev)==3)
    return _identity(node)

def _verify(fd, access, identity):
    need(type(fd) is int and fd>2 and _identity(os.fstat(fd))==identity
         and fcntl.fcntl(fd,fcntl.F_GETFL)&os.O_ACCMODE==access
         and bool(fcntl.fcntl(fd,fcntl.F_GETFD)&fcntl.FD_CLOEXEC)
         and not os.get_inheritable(fd))

@dataclass(frozen=True)
class FixedNull:
    _stdin:int
    _stderr:int
    _identity:tuple

    def streams(self):
        # Recheck before each exact fixed Popen. No open, write, or repair.
        need(self._stdin!=self._stderr and _named()==self._identity)
        _verify(self._stdin,os.O_RDONLY,self._identity)
        _verify(self._stderr,os.O_WRONLY,self._identity)
        return self._stdin,self._stderr

@contextmanager
def fixed_null_streams():
    """Pre-hook fixed path opens only; never O_RDWR; no fallback."""
    identity=_named()
    flags=os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK
    stdin=stderr=None
    try:
        stdin=os.open(_NULL,os.O_RDONLY|flags)
        _verify(stdin,os.O_RDONLY,identity)
        stderr=os.open(_NULL,os.O_WRONLY|flags)
        _verify(stderr,os.O_WRONLY,identity)
        pair=FixedNull(stdin,stderr,identity)
        pair.streams()
        yield pair
    finally:
        if stderr is not None:os.close(stderr)
        if stdin is not None:os.close(stdin)

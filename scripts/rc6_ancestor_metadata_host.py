"""Isolated fixed stdin observer, not a host-installed script or authority."""
import hashlib
import json
import os
import re
import stat
import sys
import types

ROLE="EXACT_CURRENT_ANCESTOR_MODE_AND_BOUNDED_DISK_METADATA_ONLY_V1"
SCHEMA="rc6.fixed-ancestor-disk-metadata-host-wire.v1"
HOLD_SCHEMA="rc6.fixed-ancestor-disk-metadata-host-hold.v1"
PREVIOUS_RECEIPT_SHA="2addb9d71c6735a291468365b167ffb7e35c19e1c58df2ce7dc369d068966588"
IDENTITY_PIN="b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"
MODE_PIN="d56d84ff507ce4f750fc64e9662b4ce7d2fab0de61edb0cfa2bdb39de4481e8f"
DISK_PIN="6fed8d8482a0dde8711e1c4e81807b002cbcde834c8d0bbdbd78b787372e2c80"
MAX_SOURCE=256*1024
MAX_WIRE=16384
HOST_STAGES=frozenset(("REQUEST","HOST_IDENTITY","AUDIT_HOOK","MODE_METADATA","DISK_METADATA","WIRE"))
_STAGE="REQUEST"
class Hold(ValueError):pass
def need(ok):
    if not ok:raise Hold("ANCESTOR_METADATA_HOST_UNVERIFIED")
def canonical(x):return json.dumps(x,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def _fixed(schema,state):
    return {"schema":schema,"role":ROLE,"state":state,"previous_diagnostic_run_id":52851583920,
            "previous_receipt_sha256":PREVIOUS_RECEIPT_SHA,"current_binding":"NO_VERIFICADO","real_orders_sent":None,
            "installed_source_custody":"NOT_AUTHENTICATED","physical_runtime":"NO_VERIFICADO","automatic_go":False,
            "mutation_authority":False,"repair_authority":False,"release_authority":False,"disk_cleanup_authority":False,
            "server_enforced_read_only":False}

def host_hold(stage):
    need(stage in HOST_STAGES)
    return {**_fixed(HOLD_SCHEMA,"HOLD"),"stage":stage,"reason":stage+"_UNVERIFIED"}

def observed(mode,disk):
    need(type(mode) is dict and type(disk) is dict)
    state="HOLD" if mode.get("state")=="HOLD" or disk.get("state")=="HOLD" else "OBSERVED_METADATA_ONLY"
    return {**_fixed(SCHEMA,state),"ancestor_mode":mode,"disk_metadata":disk}

def _module(name,raw,pin):
    need(type(raw) is bytes and 0<len(raw)<=MAX_SOURCE and hashlib.sha256(raw).hexdigest()==pin and name not in sys.modules)
    module=types.ModuleType(name);sys.modules[name]=module
    exec(compile(raw,"<reviewed-fixed-metadata-module>","exec"),module.__dict__)
    return module

def readonly_hook(event,args):
    # Metadata only after identity. No file payload, process, DB or mutation.
    if event in {"socket.__new__","socket.connect","socket.getaddrinfo","os.system","os.exec","os.posix_spawn",
                 "os.fork","os.forkpty","os.mkdir","os.rmdir","os.remove","os.rename","os.chmod","os.chown","os.link",
                 "os.symlink","os.truncate","os.utime","os.setxattr","os.removexattr","os.chdir","os.chroot","ctypes.dlopen",
                 "ctypes.dlsym","subprocess.Popen","sqlite3.connect","fcntl.flock","fcntl.lockf","fcntl.ioctl"}:
        raise Hold("ANCESTOR_METADATA_HOST_IO_DENIED")
    if event=="open":
        path,_,flags=args
        need(type(flags) is int and not flags & (os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND))
        if flags & os.O_DIRECTORY:
            need(bool(flags & os.O_NOFOLLOW));return
        # The disk helper reads bounded kernel metadata for its own live
        # directory descriptor to detect mount crossings. No generic /proc.
        matched=re.fullmatch(r"/proc/self/fdinfo/([1-9][0-9]{0,6})",path) if type(path) is str else None
        need(matched is not None and int(matched[1])>2 and flags & os.O_ACCMODE==os.O_RDONLY
             and not flags & ~(os.O_RDONLY|os.O_CLOEXEC))
        need(stat.S_ISDIR(os.fstat(int(matched[1])).st_mode))

def _observe(request):
    global _STAGE
    _STAGE="REQUEST"
    need(type(request) is dict and set(request)=={"role","previous_receipt_sha256","metadata_id","metadata_region",
        "identity_guard","mode_source","disk_source"} and request["role"]==ROLE
        and request["previous_receipt_sha256"]==PREVIOUS_RECEIPT_SHA)
    guard=_module("_rc6_ancestor_identity",request["identity_guard"],IDENTITY_PIN)
    mode=_module("_rc6_ancestor_mode",request["mode_source"],MODE_PIN)
    disk=_module("_rc6_ancestor_disk",request["disk_source"],DISK_PIN)
    _STAGE="HOST_IDENTITY"
    guard.verify_fixed_account();guard.verify(request["metadata_id"],request["metadata_region"])
    _STAGE="AUDIT_HOOK";sys.addaudithook(readonly_hook)
    _STAGE="MODE_METADATA";m=mode.observe_current_ancestor_mode()
    _STAGE="DISK_METADATA";d=disk.observe_fixed_disk()
    _STAGE="WIRE";return observed(m,d)

def main():
    try:
        result=_observe(globals()["RC6_FIXED_REQUEST"])
        raw=canonical(result);need(0<len(raw)<=MAX_WIRE)
        sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
        return 2 if result["state"]=="HOLD" else 0
    except BaseException:
        try:
            raw=canonical(host_hold(_STAGE));need(0<len(raw)<=MAX_WIRE)
            sys.stdout.buffer.write(raw);sys.stdout.buffer.flush()
        except BaseException:pass
        return 2
if __name__=="__main__":raise SystemExit(main())

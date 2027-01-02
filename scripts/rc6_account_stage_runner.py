"""Fixed protected Actions runner for the read-only account-stage operation.

No cleanup, sudo or arbitrary host input. A protected, reviewed MAIN workflow
must call this only after the independent source/ownership gate; env alone is
not authority. Do not run from a local workspace.
"""
from __future__ import annotations
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import sys

from scripts import rc6_account_stage_transport as transport

EVENT_BOUND=128*1024
RECEIPT="account-stage-metadata.json"
RECEIPT_BOUND=128*1024
FLAGS=os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW|os.O_NONBLOCK

def fixed_directory(path):
    p=Path(path)
    if not p.is_absolute() or any(a.is_symlink() for a in (p,*p.parents)):
        raise transport.Hold("RUNNER_PATH")
    return p

def read_event(env,temp):
    p=fixed_directory(env.get("GITHUB_EVENT_PATH",""))
    if p!=temp/"_github_workflow"/"event.json":
        raise transport.Hold("RUNNER_EVENT")
    fd=os.open(p,FLAGS)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or not 0<before.st_size<=EVENT_BOUND:
            raise transport.Hold("RUNNER_EVENT")
        with os.fdopen(fd,"rb",closefd=False) as f:raw=f.read(EVENT_BOUND+1)
        after=os.fstat(fd)
        coord=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
        if len(raw)!=before.st_size or coord(before)!=coord(after):
            raise transport.Hold("RUNNER_EVENT")
        return raw
    finally:os.close(fd)

@contextmanager
def reserve_receipt(temp):
    fd=os.open(temp,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        leaf=os.open(RECEIPT,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
        with os.fdopen(leaf,"wb") as f:
            yield f
    finally:os.close(fd)

def write_receipt(stream,result):
    raw=json.dumps(result,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")+b"\n"
    if len(raw)>RECEIPT_BOUND:raise transport.Hold("RUNNER_RECEIPT_BOUND")
    stream.write(raw);stream.flush();os.fsync(stream.fileno())

def run(env,*,args,verify_sources,observe):
    """Injection seam for local fixtures, not a lease/admission override."""
    try:
        temp=fixed_directory(env.get("RUNNER_TEMP",""))
        # Reserve exclusive output BEFORE any host contact. Do not overwrite
        # prior evidence or follow a symlink, even for diagnostics.
        with reserve_receipt(temp) as receipt:
            result=transport.local_receipt(None,None,reason="RUNNER_PREFLIGHT")
            try:
                if args:raise transport.Hold("RUNNER_ARGUMENTS")
                workspace=fixed_directory(env.get("GITHUB_WORKSPACE",""))
                if workspace!=Path.cwd().absolute():raise transport.Hold("RUNNER_WORKSPACE")
                event=read_event(env,temp)
                transport.action_coordinates(env,event)
                verify_sources(workspace)
                result=observe(env,event,workspace)
            except (ValueError,TypeError,OSError,KeyError,RecursionError,OverflowError):
                pass
            write_receipt(receipt,result)
    except (ValueError,TypeError,OSError,OverflowError):return 2
    # PARTIAL remains useful diagnostic evidence but not success/completion.
    return 0 if result.get("state")=="OBSERVED" else 2

def main():
    from scripts import rc6_managed_inspect_authority as authority
    return run(os.environ,args=sys.argv[1:],verify_sources=authority.verify_diagnostic_sources,
               observe=transport.proposed_observation)

if __name__=="__main__":raise SystemExit(main())

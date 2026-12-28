"""GET-only exact public wheel acquisition; no install, closure or release grant."""
from __future__ import annotations
import argparse
from contextlib import contextmanager
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import ssl
import stat
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

from scripts import rc6_control_ci_wheelhouse as wheelhouse

MAX_JSON=2*1024*1024
MAX_RELEASE_FILES=256
CHUNK=64*1024
SOCKET_TIMEOUT=15
BODY_TIMEOUT=90
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"
METADATA_HOST="pypi.org"
FILE_HOST="files.pythonhosted.org"

def require(condition,reason):
    wheelhouse.require(condition,"ACQUISITION_"+reason)

@contextmanager
def _get(host,path,accept):
    # Direct HTTPS: no ambient proxy, credentials, cookies or redirects.
    require(host in {METADATA_HOST,FILE_HOST} and path.startswith("/") and
            not any(char in path for char in "\r\n?#"),"GET_TARGET")
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=CA_BUNDLE)
    require(context.check_hostname and context.verify_mode==ssl.CERT_REQUIRED,"TLS")
    connection=http.client.HTTPSConnection(host,443,timeout=SOCKET_TIMEOUT,context=context)
    try:
        connection.request("GET",path,headers={"Accept":accept,"Accept-Encoding":"identity",
                                               "User-Agent":"RC6-Control-Wheel-Observation/1"})
        response=connection.getresponse()
        try:
            yield response
        finally:
            response.close()
    finally:
        connection.close()

def _header(response,name):
    headers=response.headers
    values=headers.get_all(name,[]) if hasattr(headers,"get_all") else (
        [headers[name]] if name in headers else [])
    require(len(values)<=1,"HTTP_HEADER_AMBIGUOUS")
    return values[0] if values else None

def _stream(response,sink,limit,*,expected=None):
    require(response.status==200 and _header(response,"Location") is None,"HTTP_STATUS")
    require(_header(response,"Content-Encoding") in (None,"identity"),"HTTP_ENCODING")
    length=_header(response,"Content-Length")
    transfer=_header(response,"Transfer-Encoding")
    require(transfer in (None,"chunked") and not (transfer and length is not None),"HTTP_FRAMING")
    if length is not None:
        require(isinstance(length,str) and re.fullmatch(r"[1-9][0-9]{0,8}",length)
                and int(length)<=limit and (expected is None or int(length)==expected),"HTTP_LENGTH")
    digest=hashlib.sha256()
    count=0
    deadline=time.monotonic()+BODY_TIMEOUT
    while True:
        require(time.monotonic()<=deadline,"BODY_TIMEOUT")
        raw=response.read1(min(CHUNK,limit-count+1))
        require(type(raw) is bytes,"BODY_TYPE")
        if not raw:break
        count+=len(raw)
        require(count<=limit,"BODY_BOUND")
        sink.write(raw)
        digest.update(raw)
    require(time.monotonic()<=deadline and count>0 and
            (length is None or count==int(length)) and
            (expected is None or count==expected),"BODY_LENGTH")
    return count,digest.hexdigest()

def _unique_object(items):
    result={}
    for key,value in items:
        require(key not in result,"JSON_DUPLICATE_KEY")
        result[key]=value
    return result

def _reject_constant(_value):
    raise wheelhouse.WheelhouseHold("CONTROL_WHEELHOUSE_ACQUISITION_JSON_CONSTANT")


def _release_metadata(filename,pin):
    path=f"/pypi/{pin['name']}/{pin['version']}/json"
    require(re.fullmatch(r"/pypi/[a-z0-9-]+/[0-9.]+/json",path),"METADATA_PATH")
    with _get(METADATA_HOST,path,"application/json") as response:
        buffer=io.BytesIO()
        _,metadata_sha=_stream(response,buffer,MAX_JSON)
    data=json.loads(buffer.getvalue(),object_pairs_hook=_unique_object,parse_constant=_reject_constant)
    require(type(data) is dict and type(data.get("info")) is dict and type(data.get("urls")) is list,
            "METADATA_SCHEMA")
    info=data["info"]
    require(type(info.get("name")) is str and info["name"].lower()==pin["name"]
            and info.get("version")==pin["version"],"METADATA_IDENTITY")
    releases=data["urls"]
    require(0<len(releases)<=MAX_RELEASE_FILES and all(type(row) is dict for row in releases),
            "METADATA_FILES")
    matches=[row for row in releases if row.get("filename")==filename]
    require(len(matches)==1,"METADATA_EXACT_FILENAME")
    row=matches[0]
    size=row.get("size")
    require(row.get("packagetype")=="bdist_wheel" and row.get("yanked") is False
            and type(size) is int and 0<size<=wheelhouse.MAX_WHEEL and
            type(row.get("digests")) is dict and row["digests"].get("sha256")==pin["sha256"],
            "METADATA_PUBLISHED_PIN")
    url=row.get("url")
    require(type(url) is str and len(url)<=1024,"FILE_URL")
    parsed=urlsplit(url)
    require(parsed.scheme=="https" and parsed.netloc==FILE_HOST and
            url=="https://"+FILE_HOST+parsed.path and
            re.fullmatch(r"/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/"+re.escape(filename),parsed.path),
            "FILE_URL")
    return {"filename":filename,"size":size,"sha256":pin["sha256"],
            "metadata_url":"https://"+METADATA_HOST+path,"metadata_sha256":metadata_sha,
            "file_url":url,"path":parsed.path}


def _identity(info):
    return (info.st_dev,info.st_ino)


def _absent(fd,name):
    try:
        os.stat(name,dir_fd=fd,follow_symlinks=False)
    except FileNotFoundError:
        return
    require(False,"STAGE_EXISTS")


def _discard(parent,name,identity,created_files):
    # Only unlink exclusive files we created, never recursive arbitrary
    # paths. Unexpected mutation leaves HOLD and an untrusted stage.
    require(_identity(os.stat(name,dir_fd=parent,follow_symlinks=False))==identity,"CLEANUP_IDENTITY")
    with wheelhouse._directory(name,dir_fd=parent) as stage:
        require(_identity(os.fstat(stage))==identity,"CLEANUP_IDENTITY")
        try:
            with wheelhouse._directory("wheels",dir_fd=stage) as wheels:
                for filename in created_files:
                    try:os.unlink(filename,dir_fd=wheels)
                    except FileNotFoundError:pass
            os.rmdir("wheels",dir_fd=stage)
        except FileNotFoundError:
            require(not created_files,"CLEANUP_IDENTITY")
    os.rmdir(name,dir_fd=parent)


def _fetch_file(wheels,record,created_files):
    filename=record["filename"]
    fd=os.open(filename,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,
               0o600,dir_fd=wheels)
    created_files.append(filename)
    with os.fdopen(fd,"wb") as file:
        require(stat.S_IMODE(os.fstat(file.fileno()).st_mode)==0o600,"FILE_MODE")
        with _get(FILE_HOST,record["path"],"application/octet-stream") as response:
            size,digest=_stream(response,file,record["size"],expected=record["size"])
        require((size,digest)==(record["size"],record["sha256"]),"WHEEL_DIGEST")
        file.flush()
        os.fsync(file.fileno())


def acquire_proposed_control_wheels(staging_root,*,policy_root=wheelhouse.ROOT):
    """New private stage; exact official metadata, bytes, existing verifier.

    Caller owns the successful stage lifetime. No hosted identity or custody
    claim here; the actual CLI gates protected-main and discards its stage.
    """
    target=Path(staging_root).absolute()
    try:
        require(target.name not in {"",".",".."},"STAGE_PATH")
        with wheelhouse._directory(target.parent) as parent:
            _absent(parent,target.name)
            rows=wheelhouse.load_proposed_lock(policy_root)
            # All exact metadata rows must agree before acquiring any wheel.
            records=[_release_metadata(filename,pin) for filename,pin in sorted(rows.items())]
            require(sum(row["size"] for row in records)<=wheelhouse.MAX_WHEELS_BYTES,"TOTAL_SIZE")
            os.mkdir(target.name,0o700,dir_fd=parent)
            identity=_identity(os.stat(target.name,dir_fd=parent,follow_symlinks=False))
            created_files=[]
            try:
                with wheelhouse._directory(target.name,dir_fd=parent) as stage:
                    require(_identity(os.fstat(stage))==identity and
                            stat.S_IMODE(os.fstat(stage).st_mode)==0o700,"STAGE_MODE")
                    os.mkdir("wheels",0o700,dir_fd=stage)
                    with wheelhouse._directory("wheels",dir_fd=stage) as wheels:
                        require(stat.S_IMODE(os.fstat(wheels).st_mode)==0o700,"STAGE_MODE")
                        for record in records:
                            _fetch_file(wheels,record,created_files)
                    verified=wheelhouse.verify_staged_control_wheels(target,policy_root=policy_root)
                    require(verified["status"]=="WHEEL_CONTENT_MATCH_ONLY" and
                            verified["wheels_verified"]==len(records)==9 and
                            verified["lock_sha256"]==wheelhouse.LOCK_SHA256 and
                            _identity(os.stat(target.name,dir_fd=parent,follow_symlinks=False))==identity,
                            "STAGE_VERIFY")
                    return {**verified,"status":"ACQUIRED_WHEEL_CONTENT_MATCH_ONLY",
                            "schema":"rc6.control-ci-wheel-acquisition.v1",
                            "published_metadata_verified":True,"public_get_only":True,
                            "release_metadata":[{k:v for k,v in row.items() if k!="path"} for row in records]}
            except Exception:
                try:
                    _discard(parent,target.name,identity,created_files)
                except (OSError,wheelhouse.WheelhouseHold):
                    raise wheelhouse.WheelhouseHold("CONTROL_WHEELHOUSE_ACQUISITION_CLEANUP_UNVERIFIED") from None
                raise
    except wheelhouse.WheelhouseHold:
        raise
    except (OSError,ValueError,TypeError,RecursionError,http.client.HTTPException,ssl.SSLError):
        raise wheelhouse.WheelhouseHold("CONTROL_WHEELHOUSE_ACQUISITION_UNAVAILABLE") from None


def main():
    from scripts import rc6_hosted_toolchain_measurement as measurement
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    coordinates={}
    try:
        if args.output is not None:
            with wheelhouse._directory(args.output.parent) as parent:
                _absent(parent,args.output.name)
        coordinates=measurement.context(os.environ)
        with tempfile.TemporaryDirectory(prefix="rc6-control-wheel-observation-") as work:
            stage=Path(work)
            measurement.gate_host(stage,coordinates)
            result=acquire_proposed_control_wheels(stage/"staged")
        result.update(coordinates)
        result["stage_discarded"]=True
        code=0
    except (wheelhouse.WheelhouseHold,measurement.MeasurementHold,OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
        reason=str(exc) if isinstance(exc,(wheelhouse.WheelhouseHold,measurement.MeasurementHold)) else "CONTROL_WHEELHOUSE_ACQUISITION_UNAVAILABLE"
        result={"schema":"rc6.control-ci-wheel-acquisition.v1","status":"BLOQUEADO","reason":reason,
                "automatic_go":False,"release_authority":False,**coordinates}
        code=79
    raw=json.dumps(result,sort_keys=True,separators=(",",":"))+"\n"
    if args.output is None:
        print(raw,end="")
    else:
        try:
            with os.fdopen(os.open(args.output,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600),"w",encoding="utf-8") as file:
                file.write(raw)
        except OSError:
            return 79
    return code


if __name__=="__main__":
    raise SystemExit(main())

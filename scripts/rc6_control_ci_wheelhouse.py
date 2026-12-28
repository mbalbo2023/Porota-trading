"""Read-only staged CP311 wheel content verifier; no acquisition/install/release."""
from __future__ import annotations

import argparse
import base64
import csv
from contextlib import contextmanager
from email import policy
from email.errors import MessageError
from email.parser import BytesParser
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import zipfile
import zlib

# Use the already-present pip parser, not modules from staged wheel files.
# A system Python without that parser is an explicit HOLD, never a request
# to install pip or to substitute a dependency before verifying the lock.
try:
    from pip._vendor.packaging.specifiers import SpecifierSet, InvalidSpecifier
    from pip._vendor.packaging.tags import parse_tag
    from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename, InvalidWheelFilename
    _PARSER_AVAILABLE=True
except ImportError:
    _PARSER_AVAILABLE=False
    InvalidSpecifier=InvalidWheelFilename=ValueError

ROOT = Path(__file__).resolve().parents[1]
LOCK = ".github/requirements-control-ci-cp311-proposed.lock"
LOCK_SHA256 = "672aeda74e3fc5ea3c02ce85f1648718f89978efe036db70b479b1a4a52a4e24"
TARGET_PYTHON = "3.11.18"
MAX_LOCK = 8192
MAX_WHEEL = 16 * 1024 * 1024
MAX_WHEELS_BYTES = 32 * 1024 * 1024
MAX_MEMBERS = 10000
MAX_MEMBER = 64 * 1024 * 1024
MAX_EXPANDED = 128 * 1024 * 1024
MAX_METADATA = 1024 * 1024
MAX_WHEEL_METADATA = 32 * 1024
MAX_RECORD = 2 * 1024 * 1024
RELEASE = re.compile(r"# release=https://pypi\.org/project/([A-Za-z0-9_.-]+)/([0-9.]+)/ provenance=(PYPI_REPORTED|NOT_REPORTED)\Z")
ENTRY = re.compile(r"\./wheels/([A-Za-z0-9_.-]+\.whl) --hash=sha256:([0-9a-f]{64})\Z")


class WheelhouseHold(ValueError):
    """Fixed codes only; no archive content or private staging paths."""


def require(condition, reason):
    if not condition:
        raise WheelhouseHold("CONTROL_WHEELHOUSE_" + reason)


@contextmanager
def _directory(path, *, dir_fd=None):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=dir_fd)
    try:
        require(stat.S_ISDIR(os.fstat(fd).st_mode),"DIRECTORY")
        yield fd
    finally:
        os.close(fd)


def _fingerprint(info):
    return (info.st_dev,info.st_ino,info.st_mode,info.st_size,info.st_mtime_ns,info.st_ctime_ns)


def _read_regular(fd,name,maximum):
    flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK
    with os.fdopen(os.open(name,flags,dir_fd=fd),"rb") as file:
        before=os.fstat(file.fileno())
        require(stat.S_ISREG(before.st_mode) and 0<before.st_size<=maximum,"FILE_TYPE_OR_SIZE")
        raw=file.read(before.st_size+1)
        end=os.fstat(file.fileno())
    require(len(raw)==before.st_size and _fingerprint(before)==_fingerprint(end)
            ==_fingerprint(os.stat(name,dir_fd=fd,follow_symlinks=False)),"FILE_CHANGED")
    return raw, _fingerprint(end)


def _exact_entries(fd,expected):
    seen=set()
    with os.scandir(fd) as entries:
        for entry in entries:
            require(entry.name in expected and entry.name not in seen,"FILE_SET")
            seen.add(entry.name)
    require(seen==set(expected),"FILE_SET")


def load_proposed_lock(policy_root=ROOT):
    """Parse only the exact published-metadata lock; no alternate pin input."""
    try:
        require(_PARSER_AVAILABLE,"PARSER_UNAVAILABLE")
        with _directory(policy_root) as repo, _directory(".github",dir_fd=repo) as github:
            raw,_=_read_regular(github,Path(LOCK).name,MAX_LOCK)
        require(hashlib.sha256(raw).hexdigest()==LOCK_SHA256,"LOCK_DIGEST")
        for marker in (b"state=SOURCE_HOLD_PROPOSED_PUBLISHED_HASHES_ONLY",
                       b"actual_wheel_bytes=NO_VERIFICADO dependency_closure=NO_VERIFICADO",
                       b"python=CPython-3.11.18 platform=linux-x86_64",
                       b"automatic_go=false release_authority=false"):
            require(marker in raw,"LOCK_SCOPE")
        rows={}
        names=set()
        release=None
        for line in raw.decode("ascii").splitlines():
            if line.startswith("# release="):
                require(release is None,"LOCK_FORMAT")
                release=RELEASE.fullmatch(line)
                require(release is not None,"LOCK_FORMAT")
                continue
            if not line or line.startswith("#"):
                require(release is None,"LOCK_FORMAT")
                continue
            entry=ENTRY.fullmatch(line)
            require(entry is not None and release is not None,"LOCK_FORMAT")
            filename,sha=entry.groups()
            name,version,build,tags=parse_wheel_filename(filename)
            release_name,release_version,provenance=release.groups()
            require((release_name.lower(),release_version,build)==(name,str(version),())
                    and name not in names and filename not in rows and sha!="0"*64,"LOCK_IDENTITY")
            require(bool(tags) and all(
                (tag.interpreter=="py3" and tag.abi=="none" and tag.platform=="any")
                or (tag.interpreter=="cp311" and tag.abi in {"cp311","abi3"}
                    and tag.platform in {"manylinux2014_x86_64","manylinux_2_17_x86_64",
                                         "manylinux_2_28_x86_64","manylinux_2_34_x86_64"})
                for tag in tags),"LOCK_TAGS")
            rows[filename]={"name":str(name),"version":str(version),"sha256":sha,
                            "tags":sorted(map(str,tags)),"provenance":provenance}
            names.add(name)
            release=None
        require(release is None and len(rows)==len(names)==9,"LOCK_MEMBERSHIP")
        return rows
    except WheelhouseHold:
        raise
    except (OSError,ValueError,TypeError,UnicodeError,InvalidWheelFilename):
        raise WheelhouseHold("CONTROL_WHEELHOUSE_LOCK_UNAVAILABLE") from None


def _safe_member(name, directory):
    if not isinstance(name,str) or not name or len(name)>512:
        return False
    if any(ord(c)<32 or ord(c)==127 for c in name) or "\\" in name or ":" in name:
        return False
    path=name[:-1] if directory else name
    return bool(path) and not path.startswith("/") and all(part not in {"",".",".."} for part in path.split("/"))


def _metadata(archive,info,maximum):
    require(0<info.file_size<=maximum,"ZIP_METADATA_BOUND")
    with archive.open(info) as member:
        raw=member.read(maximum+1)
    require(len(raw)==info.file_size,"ZIP_METADATA_SIZE")
    message=BytesParser(policy=policy.compat32).parsebytes(raw)
    require(not message.defects,"ZIP_METADATA_FORMAT")
    return message,hashlib.sha256(raw).hexdigest()


def _one(message,field):
    values=message.get_all(field,[])
    require(len(values)==1,"METADATA_FIELD")
    value=str(values[0])
    require(0<len(value)<=512 and all(ord(c)>=32 and ord(c)!=127 for c in value),"METADATA_FIELD")
    return value


def _record_metadata(archive,info,files,metadata_hashes):
    # RECORD's paths/syntax and declared sizes must match this ZIP; payload
    # hashes other than the two read metadata members are deliberately not
    # decompressed or attested here. The outer published SHA pins all bytes.
    require(0<info.file_size<=MAX_RECORD,"ZIP_METADATA_BOUND")
    with archive.open(info) as member:
        raw=member.read(MAX_RECORD+1)
    require(len(raw)==info.file_size,"ZIP_METADATA_SIZE")
    seen=set()
    for row in csv.reader(io.StringIO(raw.decode("utf-8"),newline=""),strict=True):
        require(len(row)==3,"RECORD_FORMAT")
        name,digest,size=row
        require(_safe_member(name,False) and name in files and name not in seen,"RECORD_PATH")
        seen.add(name)
        if name==info.filename:
            require(not digest and not size,"RECORD_SELF")
        else:
            require(re.fullmatch(r"sha256=[A-Za-z0-9_-]{43}",digest) and
                    re.fullmatch(r"0|[1-9][0-9]{0,8}",size) and int(size)==files[name].file_size,"RECORD_FIELDS")
            if name in metadata_hashes:
                expected=base64.urlsafe_b64encode(bytes.fromhex(metadata_hashes[name])).decode().rstrip("=")
                require(digest=="sha256="+expected,"RECORD_METADATA_DIGEST")
        require(len(seen)<=MAX_MEMBERS,"RECORD_BOUND")
    # The wheel specification excludes optional RECORD signature sidecars.
    sidecars={info.filename+".jws",info.filename+".p7s"}
    require(seen==set(files)-sidecars,"RECORD_MEMBERSHIP")
    return hashlib.sha256(raw).hexdigest(),len(seen)


def _verify_zip(raw,pin):
    with zipfile.ZipFile(io.BytesIO(raw),"r") as archive:
        infos=archive.infolist()
        require(3<=len(infos)<=MAX_MEMBERS,"ZIP_MEMBER_COUNT")
        files={}
        paths={}
        roots=set()
        size=0
        for item in infos:
            name=item.filename
            directory=item.is_dir()
            normalized=name.rstrip("/")
            mode=item.external_attr>>16
            require(item.orig_filename==name and _safe_member(name,directory)
                    and normalized not in paths and stat.S_IFMT(mode) in (0,stat.S_IFDIR if directory else stat.S_IFREG)
                    and not mode&(stat.S_ISUID|stat.S_ISGID)
                    and not item.flag_bits&1 and item.compress_type in (zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED)
                    and 0<=item.file_size<=MAX_MEMBER and 0<=item.compress_size<=len(raw)
                    and (not directory or item.file_size==0),"ZIP_MEMBER")
            paths[normalized]=directory
            size+=item.file_size
            require(size<=MAX_EXPANDED,"ZIP_EXPANSION")
            first=normalized.split("/",1)[0]
            if first.lower().endswith(".dist-info"):
                roots.add(first)
            if not directory:
                files[name]=item
        # Reject a file that is also an ancestor of another path.
        for name in paths:
            parts=name.split("/")
            require(all(paths.get("/".join(parts[:i]),True) for i in range(1,len(parts))),"ZIP_PATH_COLLISION")
        require(len(roots)==1,"ZIP_DIST_INFO")
        dist=next(iter(roots))
        dist_name,sep,dist_version=dist[:-len(".dist-info")].rpartition("-")
        require(sep and canonicalize_name(dist_name)==pin["name"] and dist_version==pin["version"],"ZIP_DIST_IDENTITY")
        expected={part:dist+"/"+part for part in ("METADATA","WHEEL","RECORD")}
        require(all(path in files for path in expected.values()),"ZIP_METADATA_MISSING")
        meta,meta_sha=_metadata(archive,files[expected["METADATA"]],MAX_METADATA)
        wheel,wheel_sha=_metadata(archive,files[expected["WHEEL"]],MAX_WHEEL_METADATA)
        record_sha,record_count=_record_metadata(archive,files[expected["RECORD"]],files,
                {expected["METADATA"]:meta_sha,expected["WHEEL"]:wheel_sha})
        require(re.fullmatch(r"2\.[0-9]+",_one(meta,"Metadata-Version")) and
                canonicalize_name(_one(meta,"Name"))==pin["name"] and _one(meta,"Version")==pin["version"],
                "METADATA_IDENTITY")
        python=meta.get_all("Requires-Python",[])
        require(len(python)<=1,"METADATA_FIELD")
        if python:
            require(SpecifierSet(_one(meta,"Requires-Python")).contains(TARGET_PYTHON,prereleases=True),
                    "METADATA_PYTHON")
        pure=all(tag=="py3-none-any" for tag in pin["tags"])
        require(_one(wheel,"Wheel-Version")=="1.0" and
                _one(wheel,"Root-Is-Purelib")==("true" if pure else "false"),"WHEEL_IDENTITY")
        tags=wheel.get_all("Tag",[])
        require(0<len(tags)<=16 and all(len(str(tag))<=256 and
                re.fullmatch(r"[A-Za-z0-9_.]+-[A-Za-z0-9_.]+-[A-Za-z0-9_.]+",str(tag))
                and all(part.count(".")<=2 for part in str(tag).split("-")) for tag in tags),"WHEEL_TAGS")
        parsed=[str(tag) for raw_tag in tags for tag in parse_tag(str(raw_tag))]
        require(len(parsed)==len(set(parsed)) and sorted(parsed)==pin["tags"],"WHEEL_TAGS")
        return {"metadata_sha256":meta_sha,"wheel_metadata_sha256":wheel_sha,
                "record_sha256":record_sha,"record_membership_count":record_count,
                "member_count":len(infos),"expanded_bytes_declared":size,
                "requires_python_declared":bool(python)}


def verify_staged_control_wheels(staging_root,*,policy_root=ROOT):
    """Match the exact staged filenames/bytes and bounded ZIP metadata only."""
    try:
        rows=load_proposed_lock(policy_root)
        measured=[]
        fingerprints={}
        total=0
        with _directory(staging_root) as stage,_directory("wheels",dir_fd=stage) as wheels:
            _exact_entries(wheels,rows)
            for filename,pin in sorted(rows.items()):
                raw,fingerprint=_read_regular(wheels,filename,MAX_WHEEL)
                total+=len(raw)
                require(total<=MAX_WHEELS_BYTES,"TOTAL_SIZE")
                actual=hashlib.sha256(raw).hexdigest()
                require(actual==pin["sha256"],"WHEEL_DIGEST")
                metadata=_verify_zip(raw,pin)
                measured.append({"filename":filename,"bytes":len(raw),**pin,**metadata})
                fingerprints[filename]=fingerprint
            _exact_entries(wheels,rows)
            require(all(
                _fingerprint(os.stat(name,dir_fd=wheels,follow_symlinks=False))==fingerprints[name]
                for name in rows),"STAGE_DRIFT")
        return {"schema":"rc6.control-ci-wheel-content.v1","status":"WHEEL_CONTENT_MATCH_ONLY",
                "lock_sha256":LOCK_SHA256,"python":TARGET_PYTHON,"platform":"linux-x86_64",
                "wheels_verified":len(measured),"wheel_bytes":total,"wheels":measured,
                "dependency_closure":"NO_VERIFICADO","archive_payload_extraction_verified":False,
                "installation_verified":False,"physical_custody_certified":False,
                "automatic_go":False,"release_authority":False}
    except WheelhouseHold:
        raise
    except (OSError,ValueError,TypeError,UnicodeError,InvalidSpecifier,zipfile.BadZipFile,
            RuntimeError,NotImplementedError,OverflowError,EOFError,struct.error,zlib.error,
            MessageError,csv.Error):
        raise WheelhouseHold("CONTROL_WHEELHOUSE_CONTENT_UNAVAILABLE") from None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging-root",type=Path,required=True)
    args=parser.parse_args()
    try:
        result=verify_staged_control_wheels(args.staging_root)
    except WheelhouseHold as exc:
        print(json.dumps({"status":"BLOQUEADO","reason":str(exc),"automatic_go":False,"release_authority":False}))
        return 79
    print(json.dumps(result,sort_keys=True,separators=(",",":")))
    return 0


if __name__=="__main__":
    raise SystemExit(main())

"""GET-only exact public wheel acquisition; no install, closure or release grant."""
from __future__ import annotations
import argparse
import base64
from contextlib import contextmanager
import csv
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import ssl
import stat
import struct
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
import zipfile
import zlib

from scripts import rc6_control_ci_wheelhouse as wheelhouse

MAX_JSON=2*1024*1024
MAX_RELEASE_FILES=256
CHUNK=64*1024
SOCKET_TIMEOUT=15
BODY_TIMEOUT=90
CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt"
METADATA_HOST="pypi.org"
FILE_HOST="files.pythonhosted.org"

# Optional static observation only. These limits are below the staging
# expansion bounds and never authorize a provider or native execution.
ABI_MAX_ELF=64
ABI_MAX_ELF_BYTES=64*1024*1024
ABI_MAX_TOTAL_EXPANDED=128*1024*1024
ABI_MAX_TOTAL_MEMBERS=20000
ABI_MAX_RECEIPT=2*1024*1024
ABI_MAX_VERSIONS=1024
ABI_MAX_GROUPS=128
ABI_NAME=re.compile(rb"[A-Za-z0-9_][A-Za-z0-9._+\-]{0,254}")
ABI_DIAGNOSTIC_COMPONENT=re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+\-]{0,254}",re.ASCII)


class VersionChainHold(wheelhouse.WheelhouseHold):
    """Fixed reason plus bounded structural diagnostic; never archive contents."""

    def __init__(self,phase,invariant):
        super().__init__("CONTROL_WHEELHOUSE_ACQUISITION_ABI_VERSION_CHAIN")
        self.diagnostic={"phase":phase,"invariant":invariant}

    def public_member(self,filename,member):
        # This is called only after exact wheel pin and ELF RECORD checks.
        # Even then, names are archive-controlled; omit unfamiliar spellings,
        # dot components, controls, Unicode, or anything with path ambiguity.
        self.diagnostic["wheel_filename"]=(filename if ABI_DIAGNOSTIC_COMPONENT.fullmatch(filename) else None)
        self.diagnostic["member"]=(member if len(member)<=512 and all(
            ABI_DIAGNOSTIC_COMPONENT.fullmatch(part) for part in member.split("/")) else None)


def _elf_hash(raw):
    value=0
    for char in raw:
        value=(value<<4)+char
        high=value&0xf0000000
        if high:
            value^=high>>24
        value&=~high
    return value


def _abi_string(root,strings,offset):
    value=root._dynamic_string(strings,offset)
    require(ABI_NAME.fullmatch(value) is not None,"ABI_NAME")
    return value.decode("ascii")


def _abi_search(root,strings,offset):
    if offset is None:
        return []
    parts=root._dynamic_string(strings,offset).split(b":")
    # Merely observe the search path, never resolve it or approve it. Refuse
    # control characters or ambiguous empty path entries.
    require(0<len(parts)<=root.MAX_ELF_SEARCH_PARTS and len(parts)==len(set(parts))
            and all(0<len(part)<=512 and all(33<=b<=126 for b in part) for part in parts),"ABI_SEARCH")
    return [part.decode("ascii") for part in parts]


def _static_wheel_elf(raw):
    """Bounded in-memory ELF inspection; no section execution or host loader.

    Reuse strict program-header/dynamic string validation for the CP311 main
    ELF; extend the already validated dynamic segment with SONAME, PT_INTERP,
    GNU version definition/need records, and unsupported loader feature tags.
    Version names are declarations, not individual symbol bindings.
    """
    from scripts import rc6_control_python_root as root
    try:
        require(type(raw) is bytes and 0<len(raw)<=ABI_MAX_ELF_BYTES,"ABI_ELF_BOUND")
        strings,needed_offsets,base=root._dynamic_tables(raw)
        loads=[];dynamic=None;interpreter=None;interp_segment=None
        phoff=struct.unpack_from("<Q",raw,32)[0]
        phnum=struct.unpack_from("<H",raw,56)[0]
        kind=struct.unpack_from("<H",raw,16)[0]
        for index in range(phnum):
            type_,_flags,offset,vaddr,_paddr,filesz,memsz,_align=struct.unpack_from("<IIQQQQQQ",raw,phoff+index*56)
            if type_==1:
                loads.append((vaddr,offset,filesz,memsz))
            elif type_==2:
                dynamic=(vaddr,offset,filesz)
            elif type_==3:
                require(interpreter is None and 1<filesz<=512 and offset+filesz<=len(raw),"ABI_INTERPRETER")
                interp=raw[offset:offset+filesz]
                require(interp[-1:]==b"\0" and interp.startswith(b"/") and
                        all(33<=b<=126 for b in interp[:-1]),"ABI_INTERPRETER")
                interpreter=interp[:-1].decode("ascii")
                interp_segment=(vaddr,offset,filesz)
        require(dynamic is not None,"ABI_DYNAMIC")
        if interp_segment is not None:
            vaddr,offset,filesz=interp_segment
            require(root._mapped_elf_offset(loads,vaddr,filesz)==offset,"ABI_INTERPRETER_MAPPING")
        _,begin,size=dynamic
        tags={};unsupported=[]
        # Known standard tags; audit/filter/auxiliary/symbolic/textrel and
        # unknown tags are explicitly recorded as unsupported, never ignored.
        ordinary={1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,17,18,19,20,21,23,24,25,26,27,28,29,30,
                  32,33,34,35,36,37,0x6ffffef5,0x6ffffff0,0x6ffffff9,0x6ffffffa,
                  0x6ffffffb,0x6ffffffc,0x6ffffffd,0x6ffffffe,0x6fffffff}
        singleton={14,30,0x6ffffffb,0x6ffffffc,0x6ffffffd,0x6ffffffe,0x6fffffff}
        for pos in range(begin,begin+size,16):
            tag,value=struct.unpack_from("<qQ",raw,pos)
            if tag==0:
                break
            if tag in singleton:
                require(tag not in tags,"ABI_TAG_DUPLICATE")
                tags[tag]=value
            if tag not in ordinary:
                unsupported.append(f"DT_0x{tag & ((1<<64)-1):x}")
        if tags.get(30,0)&~8:
            unsupported.append("DT_FLAGS_UNSUPPORTED")
        if tags.get(0x6ffffffb,0)&~0x08000001:
            unsupported.append("DT_FLAGS_1_UNSUPPORTED")
        if interpreter is not None or kind!=3:
            unsupported.append("WHEEL_INTERPRETER_OR_EXECUTABLE")
        needed={}
        for name_offset in needed_offsets:
            name=_abi_string(root,strings,name_offset)
            require(name not in needed,"ABI_NEEDED_DUPLICATE")
            needed[name]={"versions":[]}
        # Re-use the uniquely mapped, file-backed PT_LOAD primitive. Reject
        # overlap with the dynamic/string table or other version records.
        occupied=[(begin,begin+size)]
        string_start=root._mapped_elf_offset(loads,base[5],base[10])
        occupied.append((string_start,string_start+base[10]))
        budget=0
        def record(at,fmt):
            nonlocal budget
            length=struct.calcsize(fmt)
            off=root._mapped_elf_offset(loads,at,length)
            # Elf64_Verneed/Vernaux and Verdef/Verdaux fields have 32-bit
            # natural alignment. Refuse unaligned addresses/file mappings.
            require(at%4==0 and off%4==0,"ABI_VERSION_ALIGNMENT")
            budget+=1
            require(budget<=2*ABI_MAX_VERSIONS+2*ABI_MAX_GROUPS and all(
                off+length<=lo or hi<=off for lo,hi in occupied),"ABI_VERSION_OVERLAP_OR_BOUND")
            occupied.append((off,off+length))
            return struct.unpack_from(fmt,raw,off)
        def count(address_tag,count_tag):
            require((address_tag in tags)==(count_tag in tags),"ABI_VERSION_TAG_PAIR")
            n=tags.get(count_tag,0)
            require((address_tag not in tags and n==0) or
                    (0<n<=ABI_MAX_GROUPS and tags[address_tag]>0),"ABI_VERSION_GROUPS")
            return n
        def advance(current,step,last,end,phase):
            # Each chain link has its own forward extent; actual intervals
            # are checked separately by record(). No ELF bytes go into the
            # diagnostic.
            if last and step!=0:
                raise VersionChainHold(phase,"FINAL_NEXT_NONZERO")
            if not last and step==0:
                raise VersionChainHold(phase,"NONFINAL_NEXT_ZERO")
            if not last and current+step<end:
                raise VersionChainHold(phase,"NEXT_BEFORE_CHAIN_END")
            return current+step
        version_indexes=set();seen_providers=set();used=0;need_rows=[]
        at=tags.get(0x6ffffffe,0)
        n=count(0x6ffffffe,0x6fffffff)
        for group in range(n):
            version,entries,file_off,aux,next_=record(at,"<HHIII")
            name=_abi_string(root,strings,file_off)
            require(version==1 and name in needed and name not in seen_providers and
                    0<entries<=ABI_MAX_VERSIONS-used and aux>=16,"ABI_VERSION_NEED")
            seen_providers.add(name)
            row_at=at+aux
            versions=set()
            for index in range(entries):
                hash_,flags,other,name_off,step=record(row_at,"<IHHII")
                ver=_abi_string(root,strings,name_off)
                require(flags in {0,2} and 2<=other<=32767 and other not in version_indexes and
                        ver not in versions and _elf_hash(ver.encode())==hash_,"ABI_VERSION_NEEDED_ROW")
                version_indexes.add(other);versions.add(ver);used+=1
                need_rows.append({"soname":name,"version":ver,"index":other,"weak":flags==2})
                end=row_at+16
                row_at=advance(row_at,step,index==entries-1,end,"VERNAUX")
            needed[name]["versions"]=sorted(versions)
            # LSB 5.0 Core Generic §10.7.4: independent Verneed and Vernaux
            # arrays linked by vn_next/vn_aux offsets. Another header may
            # precede its predecessor's auxiliary array in the file. Require
            # a forward link beyond this header, not beyond its aux records.
            # record() still refuses both partial and complete aliases of
            # ANY already visited header/aux, strings, or dynamic records;
            # it also uniquely maps and bounds every later record.
            at=advance(at,next_,group==n-1,at+16,"VERNEED")
        definitions=set();definition_names=set();definition_rows=[];at=tags.get(0x6ffffffc,0)
        n=count(0x6ffffffc,0x6ffffffd)
        for group in range(n):
            version,flags,index,entries,hash_,aux,next_=record(at,"<HHHHIII")
            require(version==1 and flags&~3==0 and 1<=index<=32767 and index not in version_indexes and
                    ((index==1)==bool(flags&1)) and
                    0<entries<=ABI_MAX_VERSIONS-used and aux>=20,"ABI_VERSION_DEFINITION")
            version_indexes.add(index);row_at=at+aux
            names=[]
            for row_index in range(entries):
                name_off,step=record(row_at,"<II")
                ver=_abi_string(root,strings,name_off)
                if row_index==0:
                    require(ver not in definition_names and _elf_hash(ver.encode())==hash_,"ABI_VERSION_DEFINED_ROW")
                    definition_names.add(ver)
                    if not flags&1:
                        definitions.add(ver)
                names.append(ver)
                used+=1
                end=row_at+8
                row_at=advance(row_at,step,row_index==entries-1,end,"VERDAUX")
            at=advance(at,next_,group==n-1,end,"VERDEF")
            definition_rows.append({"name":names[0],"index":index,"base":bool(flags&1),
                                    "weak":bool(flags&2),"parents":names[1:]})
        return {"format":"ELF64_LE_X86_64","kind":"ET_DYN" if kind==3 else "ET_EXEC",
                "sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw),
                "soname":_abi_string(root,strings,tags[14]) if 14 in tags else None,
                "interpreter":interpreter,"needed":needed,"defined_versions":sorted(definitions),
                "version_need_rows":need_rows,"version_definition_rows":definition_rows,
                "rpath":_abi_search(root,strings,base.get(15)),"runpath":_abi_search(root,strings,base.get(29)),
                "unsupported_loader_features":sorted(set(unsupported))}
    except (root.RootHold,struct.error,UnicodeError):
        raise wheelhouse.WheelhouseHold("CONTROL_WHEELHOUSE_ACQUISITION_ABI_ELF_UNAVAILABLE") from None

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


def _wheel_elf_members(raw,measured):
    """The existing verifier already bound exact ZIP and RECORD membership.

    Inspect magic of EVERY regular member (including those without a .so
    suffix), and verify full bytes/RECORD digest only for ELF payloads.
    Nothing is written, imported, installed, or given executable permissions.
    """
    with zipfile.ZipFile(io.BytesIO(raw),"r") as archive:
        infos=archive.infolist()
        require(len(infos)==measured["member_count"] and
                sum(x.file_size for x in infos)==measured["expanded_bytes_declared"],"ABI_ZIP_BINDING")
        files=[info for info in infos if not info.is_dir()]
        record=[info for info in files if info.filename.endswith(".dist-info/RECORD")]
        require(len(record)==1 and 0<record[0].file_size<=wheelhouse.MAX_RECORD,"ABI_RECORD")
        with archive.open(record[0]) as f:
            record_bytes=f.read(wheelhouse.MAX_RECORD+1)
        require(len(record_bytes)==record[0].file_size and
                hashlib.sha256(record_bytes).hexdigest()==measured["record_sha256"],"ABI_RECORD_BINDING")
        hashes={}
        for row in csv.reader(io.StringIO(record_bytes.decode("utf-8"),newline=""),strict=True):
            require(len(row)==3 and row[0] not in hashes,"ABI_RECORD_ROW")
            hashes[row[0]]=row[1:]
        pure=measured["tags"]==["py3-none-any"]
        elves=[];elf_bytes=0
        for info in files:
            with archive.open(info) as member:
                magic=member.read(4)
                named_elf=re.search(r"\.so(?:\.[A-Za-z0-9._+\-]+)?$",info.filename) is not None
                if magic!=b"\x7fELF":
                    require(not named_elf,"ABI_NATIVE_MAGIC")
                    continue
                require(not pure and len(elves)<ABI_MAX_ELF and
                        0<info.file_size<=ABI_MAX_ELF_BYTES-elf_bytes,"ABI_MEMBER_BOUND_OR_PURITY")
                body=magic+member.read(info.file_size-4+1)
                require(len(body)==info.file_size,"ABI_MEMBER_SIZE")
                expected="sha256="+base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
                require(hashes.get(info.filename)==[expected,str(len(body))],"ABI_RECORD_CONTENT")
                try:
                    result=_static_wheel_elf(body)
                except VersionChainHold as exc:
                    exc.public_member(measured["filename"],info.filename)
                    raise
                elves.append({"path":info.filename,"record_content_match":True,**result})
                elf_bytes+=len(body)
        require(pure or elves,"ABI_NATIVE_ABSENT")
        return {"filename":measured["filename"],"wheel_sha256":measured["sha256"],
                "regular_members_magic_checked":len(files),"elf_count":len(elves),
                "elf_bytes":elf_bytes,"elf_members":elves}


def _observe_wheel_abi(stage,rows,verified):
    """Same private stage and exact lock, after content verification, no GET."""
    try:
        measured={row["filename"]:row for row in verified["wheels"]}
        require(len(measured)==len(rows)==9 and set(measured)==set(rows),"ABI_STAGE_SET")
        require(sum(row["expanded_bytes_declared"] for row in measured.values())<=ABI_MAX_TOTAL_EXPANDED,
                "ABI_EXPANSION_BOUND")
        require(sum(row["member_count"] for row in measured.values())<=ABI_MAX_TOTAL_MEMBERS,"ABI_MEMBERS_BOUND")
        reports=[];fingerprints={};elf_count=elf_bytes=0
        with wheelhouse._directory("wheels",dir_fd=stage) as wheels:
            wheel_identity=_identity(os.fstat(wheels))
            require(wheel_identity==_identity(os.stat("wheels",dir_fd=stage,follow_symlinks=False)),"ABI_WHEELS_IDENTITY")
            wheelhouse._exact_entries(wheels,rows)
            for filename,pin in sorted(rows.items()):
                raw,fingerprint=wheelhouse._read_regular(wheels,filename,wheelhouse.MAX_WHEEL)
                row=measured[filename]
                require(len(raw)==row["bytes"] and hashlib.sha256(raw).hexdigest()==row["sha256"]==pin["sha256"],
                        "ABI_WHEEL_PIN")
                report=_wheel_elf_members(raw,row)
                elf_count+=report["elf_count"];elf_bytes+=report["elf_bytes"]
                require(elf_count<=ABI_MAX_ELF and elf_bytes<=ABI_MAX_ELF_BYTES,"ABI_TOTAL_BOUND")
                fingerprints[filename]=fingerprint
                reports.append(report)
            wheelhouse._exact_entries(wheels,rows)
            require(all(wheelhouse._fingerprint(os.stat(name,dir_fd=wheels,follow_symlinks=False))==fingerprint
                        for name,fingerprint in fingerprints.items()),"ABI_STAGE_DRIFT")
            require(wheel_identity==_identity(os.stat("wheels",dir_fd=stage,follow_symlinks=False)),"ABI_WHEELS_IDENTITY")
        internal={};external={};direct={}
        for report in reports:
            for member in report["elf_members"]:
                name=member["soname"]
                if name is not None:
                    require(name not in internal,"ABI_SONAME_AMBIGUOUS")
                    internal[name]={"wheel":report["filename"],"member":member["path"],"sha256":member["sha256"]}
        for report in reports:
            for member in report["elf_members"]:
                for provider,requirement in member["needed"].items():
                    direct.setdefault(provider,set()).update(requirement["versions"])
                    if provider not in internal:
                        external.setdefault(provider,set()).update(requirement["versions"])
        result={"schema":"rc6.control-ci-wheel-abi-observation.v1","state":"STATIC_CANDIDATE_ONLY",
                "decision":"HOLD","lock_sha256":verified["lock_sha256"],"wheel_count":len(reports),
                "elf_count":elf_count,"elf_bytes":elf_bytes,"wheels":reports,
                "private_soname_candidates":internal,
                "direct_requirements":{name:sorted(values) for name,values in sorted(direct.items())},
                "external_requirements":{name:sorted(values) for name,values in sorted(external.items())},
                "internal_candidate_resolution":"NO_VERIFICADO",
                "unsupported_loader_feature_count":sum(len(m["unsupported_loader_features"])
                    for report in reports for m in report["elf_members"]),
                "provider_resolution":"NO_VERIFICADO","dynamic_linkage":"NO_VERIFICADO",
                "symbol_binding":"NO_VERIFICADO","dependency_closure":"NO_VERIFICADO",
                "independent_approval":False,"runtime_verified":False,"physical_custody_certified":False,
                "payload_execution_performed":False,"artifact_admission":False,
                "release_authority":False,"automatic_go":False}
        require(len(json.dumps(result,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode())<=ABI_MAX_RECEIPT,
                "ABI_RECEIPT_BOUND")
        return result
    except wheelhouse.WheelhouseHold:
        raise
    except (OSError,ValueError,TypeError,OverflowError,EOFError,RuntimeError,struct.error,
            csv.Error,zipfile.BadZipFile,zlib.error,NotImplementedError):
        raise wheelhouse.WheelhouseHold("CONTROL_WHEELHOUSE_ACQUISITION_ABI_UNAVAILABLE") from None


def acquire_proposed_control_wheels(staging_root,*,policy_root=wheelhouse.ROOT,observe_abi=False):
    """New private stage; exact official metadata, bytes, existing verifier.

    Caller owns the successful stage lifetime. No hosted identity or custody
    claim here; the actual CLI gates protected-main and discards its stage.
    """
    target=Path(staging_root).absolute()
    try:
        require(type(observe_abi) is bool,"ABI_OPTION")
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
                    observation={}
                    if observe_abi:
                        observation["wheel_abi_observation"]=_observe_wheel_abi(stage,rows,verified)
                        require(_identity(os.stat(target.name,dir_fd=parent,follow_symlinks=False))==identity,
                                "ABI_STAGE_ROOT_DRIFT")
                    return {**verified,**observation,"status":"ACQUIRED_WHEEL_CONTENT_MATCH_ONLY",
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
    parser.add_argument("--observe-abi",action="store_true",help="Optional static ELF inventory before cleanup; HOLD only")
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
            result=(acquire_proposed_control_wheels(stage/"staged",observe_abi=True) if args.observe_abi
                    else acquire_proposed_control_wheels(stage/"staged"))
        result.update(coordinates)
        result["stage_discarded"]=True
        code=0
    except (wheelhouse.WheelhouseHold,measurement.MeasurementHold,OSError,ValueError,TypeError,subprocess.SubprocessError) as exc:
        reason=str(exc) if isinstance(exc,(wheelhouse.WheelhouseHold,measurement.MeasurementHold)) else "CONTROL_WHEELHOUSE_ACQUISITION_UNAVAILABLE"
        result={"schema":"rc6.control-ci-wheel-acquisition.v1","status":"BLOQUEADO","reason":reason,
                "automatic_go":False,"release_authority":False,**coordinates}
        if isinstance(exc,VersionChainHold):
            result["abi_chain_diagnostic"]=exc.diagnostic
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

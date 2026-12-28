"""Read-only candidate provider ELF declarations from one explicit stock-layout root.

No dynamic loader resolution: no ld.so cache, hwcaps, execution, mappings,
dlopen, ldd, or search of ambient paths. The caller supplies the already pinned
direct-need union and an explicit root. The strict wheel ELF parser is reused
unchanged; provider-only features that it cannot accept remain HOLD.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import time

from scripts.rc6_control_ci_wheel_acquisition import (
    ABI_MAX_ELF_BYTES, VersionChainHold, _static_wheel_elf)
from scripts.rc6_control_ci_wheelhouse import WheelhouseHold

SCHEMA="rc6.cp311-provider-elf-static-observation.v1"
UNION_SCHEMA="rc6.cp311-static-requirements-union-observation.v1"
PROVIDER=("usr","lib","x86_64-linux-gnu")
LOADER="ld-linux-x86-64.so.2"
LOADER_ALIAS=("lib64",LOADER)
DIRECTORY_PATHS=frozenset({
    ("usr",),("usr","lib"),PROVIDER,("lib",),("lib","x86_64-linux-gnu"),
    ("lib64",),("usr","lib64")})
FILE_PARENTS=frozenset({PROVIDER,("lib","x86_64-linux-gnu"),("lib64",),("usr","lib64")})
NAME=re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+\-]{0,254}",re.ASCII)
SHA256=re.compile(r"[0-9a-f]{64}",re.ASCII)
SHA40=re.compile(r"[0-9a-f]{40}",re.ASCII)
MAX_UNION_BYTES=128*1024
MAX_PROVIDERS=128
MAX_TOTAL_BYTES=128*1024**2
MAX_EDGES=1024
MAX_VERSION_REQUIREMENTS=8192
MAX_SYMLINKS=12
MAX_PATH_STEPS=80
MAX_LINK_BYTES=1024
MAX_HOLDS=1024
READ_CHUNK=128*1024
BUDGET_SECONDS=45
NO="NO_VERIFICADO"


class ProviderHold(ValueError):
    pass


class SnapshotChanged(ProviderHold):
    """Discard all provisional positives if any observed path identity changes."""


def require(ok,reason):
    if not ok:
        raise ProviderHold(reason)


def _unique_json(pairs):
    output={}
    for name,value in pairs:
        require(name not in output,"UNION_DUPLICATE_KEY")
        output[name]=value
    return output


def _invalid_constant(_):
    raise ProviderHold("UNION_JSON_CONSTANT")


def _name(value):
    return type(value) is str and NAME.fullmatch(value) is not None


def _union(raw,expected):
    require(type(raw) is bytes and 0<len(raw)<=MAX_UNION_BYTES and type(expected) is str
            and SHA256.fullmatch(expected) and hashlib.sha256(raw).hexdigest()==expected,
            "UNION_PIN_UNVERIFIED")
    try:
        value=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique_json,parse_constant=_invalid_constant)
    except (UnicodeError,ValueError,RecursionError) as exc:
        if isinstance(exc,ProviderHold):
            raise
        raise ProviderHold("UNION_JSON_UNVERIFIED") from None
    require(type(value) is dict and value.get("schema")==UNION_SCHEMA and value.get("decision")=="HOLD" and
            all(value.get(k) is False for k in ("automatic_go","release_authority","payload_executed")) and
            all(type(value.get(k)) is str and SHA40.fullmatch(value[k]) for k in ("source_sha","source_tree")) and
            all(type(value.get(k)) is int and value[k]>0 for k in ("run_id","run_attempt")),
            "UNION_SCOPE_UNVERIFIED")
    require(all(value.get(k,False) is False for k in ("physical_custody_certified","installation_verified",
                "runtime_verified")) and all(value.get(k,NO)==NO for k in (
                "provider_resolution","binary_attestation","transitive_closure","symbol_binding")),
            "UNION_SCOPE_PROMOTION")
    requirements=value.get("direct_requirement_union")
    require(type(requirements) is dict and 0<len(requirements)<=MAX_PROVIDERS and LOADER in requirements,
            "UNION_REQUIREMENTS_UNVERIFIED")
    for name,versions in requirements.items():
        require(_name(name) and type(versions) is list and len(versions)<=MAX_VERSION_REQUIREMENTS and
                all(_name(v) for v in versions) and len(versions)==len(set(versions)),
                "UNION_REQUIREMENT_SHAPE")
    count=sum(map(len,requirements.values()))
    require(count<=MAX_VERSION_REQUIREMENTS and type(value.get("combined_external_direct_soname_count")) is int and
            value["combined_external_direct_soname_count"]==len(requirements) and
            type(value.get("combined_distinct_version_requirements")) is int and
            value["combined_distinct_version_requirements"]==count,"UNION_DENOMINATOR_MISMATCH")
    return value,{k:sorted(v) for k,v in sorted(requirements.items())}


def _deadline(deadline):
    require(time.monotonic()<deadline,"OBSERVATION_DEADLINE")


def _fingerprint(st):
    return (st.st_dev,st.st_ino,st.st_uid,st.st_gid,st.st_mode,st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_nlink)


def _stock_owner_mode(info,strict_root_owned):
    if not strict_root_owned:
        return
    require(info.st_uid==0,"PROVIDER_STOCK_OWNER_UNVERIFIED")
    # POSIX symlink mode is conventionally 0777; do not treat it as file
    # write permissions. Every traversed link still has to be root-owned.
    if not stat.S_ISLNK(info.st_mode):
        require(not info.st_mode & 0o6022,"PROVIDER_STOCK_MODE_UNVERIFIED")


def _same(before,after):
    if before!=after:
        raise SnapshotChanged("PROVIDER_IDENTITY_CHANGED")


def _virtual(parts):
    return "/"+"/".join(parts)


def _allowed_file(parts):
    return len(parts)>0 and parts[:-1] in FILE_PARENTS and _name(parts[-1]) and (
        parts[:-1] not in {("lib64",),("usr","lib64")} or parts[-1]==LOADER)


def _link_path(base,target,tail):
    # Model absolute links relative to the explicit observed root, never the
    # Python process's absolute filesystem. A lexical escape is never opened.
    require(type(target) is str and 0<len(target)<=MAX_LINK_BYTES and target.isascii() and
            not any(ord(c)<33 or ord(c)>126 for c in target),"PROVIDER_SYMLINK_SHAPE")
    components=target.split("/")
    parts=[] if target.startswith("/") else list(base)
    if target.startswith("/"):
        components=components[1:]
    begun=False
    for part in components:
        require(part!="","PROVIDER_SYMLINK_SHAPE")
        if part==".":
            require(not begun and not target.startswith("/"),"PROVIDER_SYMLINK_AMBIGUOUS")
            continue
        if part=="..":
            # Leading relative parents are anchored to the already walked
            # real parent directory. Never collapse a named component that
            # could itself be a symlink before resolving that component.
            require(not begun and not target.startswith("/") and bool(parts),
                    "PROVIDER_SYMLINK_ESCAPE_OR_AMBIGUOUS")
            parts.pop()
        else:
            require(_name(part),"PROVIDER_SYMLINK_SHAPE")
            parts.append(part)
            begun=True
    result=tuple(parts)+tuple(tail)
    require(_allowed_file(result),"PROVIDER_SYMLINK_ESCAPE")
    return result


def _walk(root_fd,requested,deadline,*,strict_root_owned=False):
    """Return one regular file descriptor and a checked root-relative trace.

    Walk with directory FDs and O_NOFOLLOW even after checking lstat; never
    ask the kernel to follow an untrusted link. Directory aliases are allowed
    only at the enumerated merged-/usr loader paths. The canonical directory
    itself and its ancestors must be real directories.
    """
    require(_allowed_file(requested),"PROVIDER_PATH_UNVERIFIED")
    pending=tuple(requested)
    trace=[]
    links=steps=0
    flags=os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW
    while True:
        directory=os.dup(root_fd)
        restart=False
        try:
            parent_info=os.fstat(directory)
            parent_key=_fingerprint(parent_info)
            _stock_owner_mode(parent_info,strict_root_owned)
            for i,part in enumerate(pending):
                _deadline(deadline)
                parent_info=os.fstat(directory)
                _same(parent_key,_fingerprint(parent_info))
                _stock_owner_mode(parent_info,strict_root_owned)
                steps+=1
                require(steps<=MAX_PATH_STEPS,"PROVIDER_PATH_STEP_BOUND")
                current=pending[:i+1]
                final=i==len(pending)-1
                require(_allowed_file(current) if final else current in DIRECTORY_PATHS,
                        "PROVIDER_PATH_ESCAPE")
                before=os.stat(part,dir_fd=directory,follow_symlinks=False)
                key=_fingerprint(before)
                _stock_owner_mode(before,strict_root_owned)
                if stat.S_ISLNK(before.st_mode):
                    require(current not in {("usr",),("usr","lib"),PROVIDER},
                            "PROVIDER_CANONICAL_DIRECTORY_LINK")
                    links+=1
                    require(links<=MAX_SYMLINKS,"PROVIDER_LINK_BOUND")
                    target=os.readlink(part,dir_fd=directory)
                    _same(key,_fingerprint(os.stat(part,dir_fd=directory,follow_symlinks=False)))
                    trace.append((current,key,target))
                    pending=_link_path(current[:-1],target,pending[i+1:])
                    restart=True
                    break
                if final:
                    require(current[:-1]==PROVIDER and stat.S_ISREG(before.st_mode),
                            "PROVIDER_CANONICAL_FILE_UNVERIFIED")
                    # Nonblocking prevents a raced special-file replacement
                    # from hanging open; fstat then has to match exactly.
                    fd=os.open(part,flags|os.O_NONBLOCK,dir_fd=directory)
                    try:
                        opened=os.fstat(fd)
                        _same(key,_fingerprint(opened))
                        _stock_owner_mode(opened,strict_root_owned)
                    except BaseException:
                        os.close(fd)
                        raise
                    trace.append((current,key,None))
                    return fd,current,tuple(trace)
                require(stat.S_ISDIR(before.st_mode),"PROVIDER_DIRECTORY_UNVERIFIED")
                child=os.open(part,flags|os.O_DIRECTORY,dir_fd=directory)
                try:
                    opened=os.fstat(child)
                    _same(key,_fingerprint(opened))
                    _stock_owner_mode(opened,strict_root_owned)
                except BaseException:
                    os.close(child)
                    raise
                trace.append((current,key,None))
                os.close(directory)
                directory=child
                parent_key=key
        finally:
            os.close(directory)
        require(restart,"PROVIDER_PATH_UNVERIFIED")


def _snapshot_file(root_fd,requested,deadline,remaining,*,strict_root_owned=False):
    fd,canonical,trace=_walk(root_fd,requested,deadline,strict_root_owned=strict_root_owned)
    try:
        info=os.fstat(fd)
        _same(trace[-1][1],_fingerprint(info))
        _stock_owner_mode(info,strict_root_owned)
        size=info.st_size
        require(0<size<=min(ABI_MAX_ELF_BYTES,remaining),"PROVIDER_FILE_BYTE_BOUND")
        data=bytearray()
        while len(data)<size:
            _deadline(deadline)
            chunk=os.read(fd,min(READ_CHUNK,size-len(data)))
            if not chunk:
                raise SnapshotChanged("PROVIDER_FILE_TRUNCATED")
            data.extend(chunk)
        if os.read(fd,1):
            raise SnapshotChanged("PROVIDER_FILE_GREW")
        _same(_fingerprint(info),_fingerprint(os.fstat(fd)))
        return bytes(data),canonical,trace
    finally:
        os.close(fd)


def _recheck(root_fd,requested,canonical,trace,deadline,*,strict_root_owned=False):
    try:
        fd,path,current=_walk(root_fd,requested,deadline,strict_root_owned=strict_root_owned)
        try:
            _same((canonical,trace),(path,current))
        finally:
            os.close(fd)
    except (OSError,ProviderHold) as exc:
        if isinstance(exc,SnapshotChanged):
            raise
        raise SnapshotChanged("PROVIDER_PATH_CHANGED_OR_RECHECK_UNVERIFIED") from None


def _root_open(root,*,strict_root_owned=False):
    path=Path(root)
    require(path.is_absolute() and ".." not in path.parts,"OBSERVATION_ROOT_UNVERIFIED")
    before=os.stat(path,follow_symlinks=False)
    require(stat.S_ISDIR(before.st_mode),"OBSERVATION_ROOT_UNVERIFIED")
    _stock_owner_mode(before,strict_root_owned)
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC|os.O_NOFOLLOW)
    try:
        opened=os.fstat(fd)
        _same(_fingerprint(before),_fingerprint(opened))
        _stock_owner_mode(opened,strict_root_owned)
    except BaseException:
        os.close(fd)
        raise
    return path,fd,_fingerprint(before)


def _base(*,strict_root_owned=False):
    return {"schema":SCHEMA,"stock_ownership_guard_required":strict_root_owned,"state":NO,"decision":"HOLD","automatic_go":False,"release_authority":False,
            "payload_executed":False,"provider_loaded":False,"installation_verified":False,"runtime_verified":False,
            "binary_attestation":NO,"physical_custody_certified":False,"provider_resolution":NO,
            "transitive_closure":NO,"symbol_binding":NO,"read_only":True,
            "scope":"FIXED_STOCK_DIRECTORY_STATIC_DECLARATIONS_ONLY","provider_directory":_virtual(PROVIDER),
            "union_sha256":None,"union_source_sha":None,"union_source_tree":None,"union_run_id":None,
            "union_run_attempt":None,"direct_soname_count":None,"direct_version_requirement_count":None,
            "provider_count":0,"observed_byte_count":0,"declared_edge_count":0,
            "declared_version_requirement_count":None,"providers":{},"loader_alias":{"state":NO},"holds":[]}


def _add_hold(result,reason,*,soname=None,version=None,diagnostic=None):
    require(len(result["holds"])<MAX_HOLDS,"PROVIDER_HOLD_COUNT_BOUND")
    entry={"reason":reason}
    if soname is not None:
        entry["soname"]=soname
    if version is not None:
        entry["version"]=version
    if diagnostic is not None:
        entry["parser_diagnostic"]=diagnostic
    result["holds"].append(entry)


# Diagnostics only: the exact observed numeric tags responsible for the
# stock-provider HOLD. Do not infer their ABI semantics, accept specific
# flag bits, or modify the strict wheel parser's unsupported feature mask.
RAW_LOADER_TAGS={
    30:"DT_FLAGS",0x6ffffffb:"DT_FLAGS_1",0x70000000:"DT_0x70000000",
    0x70000001:"DT_0x70000001",0x70000003:"DT_0x70000003"}


def _provider_loader_tags(raw,elf):
    """Measure only five raw d_un values from the same bounded ELF bytes.

    Explicit null means absent; fixed-width hex preserves all 64 bits even
    in JSON consumers whose integer precision is smaller. No addresses
    are followed, flags interpreted, or interpreter path resolved here.
    """
    from scripts import rc6_control_python_root as root
    try:
        require(type(raw) is bytes and 0<len(raw)<=ABI_MAX_ELF_BYTES and
                elf["sha256"]==hashlib.sha256(raw).hexdigest() and elf["size"]==len(raw),
                "PROVIDER_RAW_LOADER_TAG_UNVERIFIED")
        # Reuse the root reader's exact header, unique PT_LOAD mapping,
        # bounded PT_DYNAMIC table, and null padding validation. Read
        # only the fixed tags, after the unchanged wheel parser succeeds.
        root._dynamic_tables(raw)
        phoff=struct.unpack_from("<Q",raw,32)[0]
        phnum=struct.unpack_from("<H",raw,56)[0]
        dynamics=[]
        for index in range(phnum):
            kind,_flags,offset,_vaddr,_paddr,filesz,_memsz,_align=struct.unpack_from(
                "<IIQQQQQQ",raw,phoff+index*56)
            if kind==2:
                dynamics.append((offset,filesz))
        require(len(dynamics)==1,"PROVIDER_RAW_LOADER_TAG_UNVERIFIED")
        begin,size=dynamics[0]
        found={}
        for pos in range(begin,begin+size,16):
            tag,value=struct.unpack_from("<qQ",raw,pos)
            if tag==0:
                break
            if tag in RAW_LOADER_TAGS:
                require(tag not in found,"PROVIDER_RAW_LOADER_TAG_DUPLICATE")
                found[tag]=value
        interpreter=elf["interpreter"]
        require(interpreter is None or type(interpreter) is str,"PROVIDER_RAW_LOADER_TAG_UNVERIFIED")
        return {"state":"OBSERVED_RAW_VALUES_ONLY","provider_sha256":elf["sha256"],
                "pt_interp":"ABSENT" if interpreter is None else (
                    "EXPECTED_FIXED_ALIAS" if interpreter==_virtual(LOADER_ALIAS) else "OTHER_ABSOLUTE_PATH"),
                "dynamic_value_hex":{name:f"0x{found[tag]:016x}" if tag in found else None
                    for tag,name in RAW_LOADER_TAGS.items()},
                "loader_feature_compatibility":NO}
    except (root.RootHold,struct.error,KeyError,TypeError):
        raise ProviderHold("PROVIDER_RAW_LOADER_TAG_UNVERIFIED") from None


# Applied glibc source (ELF_DYNAMIC_AFTER_RELOC, 2024-01):
# https://sourceware.org/pipermail/glibc-cvs/2024q1/083835.html
# Defines the three coordinates; its rewrite path checks entry >= 16,
# total >= entry and integral entry count, then uses bit-mask alignment.
# Here we only measure a conservative bounded aligned file mapping, not
# the validity of every ELF PLT or any actual loader rewrite capability.
PLT_COORDINATE_TAGS=(0x70000000,0x70000001,0x70000003)


def _unknown_plt():
    return {"state":NO,"loader_feature_compatibility":NO,
            "plt_contents_semantics":NO,"relocation_binding":NO}


def _provider_plt_coordinates(raw,elf,tags):
    """Additional structural observation; leave the raw-tag receipt intact.

    Require the same digest-bound bytes and unique executable file-backed
    PT_LOAD coordinates. Hash the range without interpreting any instructions
    or relocations. This neither validates PLT contents nor admits a loader.
    """
    from scripts import rc6_control_python_root as root
    proof=_unknown_plt()
    if tags.get("state")!= "OBSERVED_RAW_VALUES_ONLY":
        # The preceding raw diagnostic already reports its failure.
        return proof
    require(type(raw) is bytes and 0<len(raw)<=ABI_MAX_ELF_BYTES and
            elf["sha256"]==tags.get("provider_sha256")==hashlib.sha256(raw).hexdigest()
            and elf["size"]==len(raw),"PROVIDER_PLT_COORDINATE_PIN_UNVERIFIED")
    try:
        # Reuse the existing bounded header, table and unique-mapping
        # validation rather than introducing a second ELF trust parser.
        _,_,base=root._dynamic_tables(raw)
        phoff=struct.unpack_from("<Q",raw,32)[0]
        phnum=struct.unpack_from("<H",raw,56)[0]
        loads=[];flags=[];dynamics=[]
        for index in range(phnum):
            kind,flag,offset,vaddr,_paddr,filesz,memsz,_align=struct.unpack_from(
                "<IIQQQQQQ",raw,phoff+index*56)
            if kind==1:
                loads.append((vaddr,offset,filesz,memsz))
                flags.append(flag)
            elif kind==2:
                dynamics.append((offset,filesz))
        require(len(dynamics)==1,"PROVIDER_PLT_MAPPING_UNVERIFIED")
        begin,table_size=dynamics[0]
        found={}
        for pos in range(begin,begin+table_size,16):
            tag,value=struct.unpack_from("<qQ",raw,pos)
            if tag==0:
                break
            if tag in PLT_COORDINATE_TAGS:
                require(tag not in found,"PROVIDER_PLT_TAG_SET_UNVERIFIED")
                found[tag]=value
        # Re-read only the three numeric values from these same bytes and
        # independently compare the prior raw diagnostic. Never choose a
        # substitute value by SONAME or an expected stock provider hash.
        require(all(tags["dynamic_value_hex"][RAW_LOADER_TAGS[tag]]==
                    (f"0x{found[tag]:016x}" if tag in found else None)
                    for tag in PLT_COORDINATE_TAGS),"PROVIDER_PLT_COORDINATE_PIN_UNVERIFIED")
        if not found:
            return {**proof,"state":"OBSERVED_ALL_THREE_TAGS_ABSENT","provider_sha256":elf["sha256"]}
        require(set(found)==set(PLT_COORDINATE_TAGS),"PROVIDER_PLT_TAG_SET_UNVERIFIED")
        address,size,entry=(found[tag] for tag in PLT_COORDINATE_TAGS)
        require(address>0 and entry>=16 and entry&(entry-1)==0 and
                address%entry==0 and size>=entry and size%entry==0 and address+size<=1<<64,
                "PROVIDER_PLT_GEOMETRY_UNVERIFIED")
        file_offset=root._mapped_elf_offset(loads,address,size)
        touching=[flag for (start,_offset,_length,memsize),flag in zip(loads,flags)
                  if memsize and start<address+size and address<start+memsize]
        # The existing map primitive rejects even partially overlapping or
        # BSS-only mappings. Check PF_X of its sole containing load. Refuse
        # a declared range colliding with already identified ELF metadata.
        string_start=root._mapped_elf_offset(loads,base[5],base[10])
        metadata=((0,64),(phoff,phoff+phnum*56),(begin,begin+table_size),
                  (string_start,string_start+base[10]))
        require(len(touching)==1 and bool(touching[0]&1) and
                0<=file_offset<len(raw) and size<=len(raw)-file_offset and
                all(file_offset+size<=lo or hi<=file_offset for lo,hi in metadata),
                "PROVIDER_PLT_MAPPING_UNVERIFIED")
        return {**proof,"state":"OBSERVED_FILE_BACKED_EXECUTABLE_COORDINATES_ONLY",
                "provider_sha256":elf["sha256"],"file_offset_hex":f"0x{file_offset:016x}",
                "region_sha256":hashlib.sha256(memoryview(raw)[file_offset:file_offset+size]).hexdigest(),
                "declared_entry_count":size//entry}
    except (root.RootHold,struct.error,KeyError,TypeError):
        raise ProviderHold("PROVIDER_PLT_MAPPING_UNVERIFIED") from None


def observe_providers(root,union_bytes,*,expected_union_sha256,strict_root_owned=False):
    """Observe declared SONAME dependencies/versions, never confer GO.

    Input is the already acquired union bytes and an external pin. Caller
    must separately establish provenance/authority; hashing is not custody.
    Complete means the requested exact directory graph's supported static
    declarations were read and compared, not loader or symbol closure.
    Only the fixed CLI enables strict_root_owned; the callable default is
    non-authorizing fixture observation and cannot be accepted by the CLI.
    """
    output=_base(strict_root_owned=strict_root_owned is True)
    root_fd=None
    deadline=time.monotonic()+BUDGET_SECONDS
    try:
        require(type(strict_root_owned) is bool,"PROVIDER_STOCK_POLICY_UNVERIFIED")
        value,direct=_union(union_bytes,expected_union_sha256)
        output.update(union_sha256=expected_union_sha256,union_source_sha=value["source_sha"],
                      union_source_tree=value["source_tree"],union_run_id=value["run_id"],
                      union_run_attempt=value["run_attempt"],direct_soname_count=len(direct),
                      direct_version_requirement_count=sum(map(len,direct.values())))
        root_path,root_fd,root_key=_root_open(root,strict_root_owned=strict_root_owned)
        requirements={name:set(versions) for name,versions in direct.items()}
        attempted=set()
        snapshots={}
        providers=output["providers"]
        while set(requirements)-attempted:
            _deadline(deadline)
            require(len(requirements)<=MAX_PROVIDERS,"PROVIDER_RECURSION_BOUND")
            name=min(set(requirements)-attempted)
            attempted.add(name)
            requested=PROVIDER+(name,)
            try:
                raw,canonical,trace=_snapshot_file(root_fd,requested,deadline,
                                                    MAX_TOTAL_BYTES-output["observed_byte_count"],
                                                    strict_root_owned=strict_root_owned)
                output["observed_byte_count"]+=len(raw)
                snapshots[name]=(requested,canonical,trace)
                try:
                    elf=_static_wheel_elf(raw)
                except VersionChainHold as exc:
                    _add_hold(output,"PROVIDER_VERSION_TABLE_UNSUPPORTED",soname=name,
                              diagnostic=dict(exc.diagnostic))
                    continue
                except WheelhouseHold:
                    _add_hold(output,"PROVIDER_ELF_PARSER_UNSUPPORTED",soname=name)
                    continue
                _deadline(deadline)
                require(elf["kind"]=="ET_DYN" and elf["soname"]==name and
                        elf["sha256"]==hashlib.sha256(raw).hexdigest() and elf["size"]==len(raw),
                        "PROVIDER_SONAME_OR_FORMAT_MISMATCH")
                aliases=[_virtual(parts) for parts,_,target in trace if target is not None]
                # Publish bounded static observations only; not arbitrary
                # link target text, RPATH strings, or other host metadata.
                providers[name]={**{k:elf[k] for k in (
                    "format","kind","sha256","size","soname","needed","defined_versions",
                    "version_need_rows","version_definition_rows","unsupported_loader_features")},
                    "requested_path":_virtual(requested),"canonical_path":_virtual(canonical),
                    "alias_chain":aliases,"interpreter_observed":elf["interpreter"] is not None,
                    "rpath_count":len(elf["rpath"]),"runpath_count":len(elf["runpath"])}
                try:
                    providers[name]["loader_tag_observation"]=_provider_loader_tags(raw,elf)
                except ProviderHold as exc:
                    # Preserve the independent declarations but discard all
                    # provisional raw-tag values if this diagnostic fails.
                    providers[name]["loader_tag_observation"]={
                        "state":NO,"loader_feature_compatibility":NO}
                    _add_hold(output,str(exc),soname=name)
                try:
                    providers[name]["plt_coordinate_observation"]=_provider_plt_coordinates(
                        raw,elf,providers[name]["loader_tag_observation"])
                except ProviderHold as exc:
                    providers[name]["plt_coordinate_observation"]=_unknown_plt()
                    _add_hold(output,str(exc),soname=name)
                if elf["unsupported_loader_features"] or elf["interpreter"] is not None:
                    _add_hold(output,"PROVIDER_LOADER_FEATURE_UNSUPPORTED",soname=name)
                if elf["rpath"] or elf["runpath"]:
                    _add_hold(output,"PROVIDER_SEARCH_TAG_UNMODELED",soname=name)
                for dep,details in elf["needed"].items():
                    require(_name(dep) and dep!=name,"PROVIDER_NEEDED_UNSUPPORTED")
                    versions=details["versions"]
                    require(all(_name(v) for v in versions),"PROVIDER_VERSION_NAME_UNSUPPORTED")
                    requirements.setdefault(dep,set()).update(versions)
                    output["declared_edge_count"]+=1
                    require(output["declared_edge_count"]<=MAX_EDGES and
                            len(requirements)<=MAX_PROVIDERS and
                            sum(map(len,requirements.values()))<=MAX_VERSION_REQUIREMENTS,
                            "PROVIDER_GRAPH_BOUND")
            except SnapshotChanged:
                raise
            except OSError:
                _add_hold(output,"PROVIDER_PATH_UNAVAILABLE",soname=name)
            except ProviderHold as exc:
                # Global bounds terminate traversal; a single unresolvable
                # declared object must not prevent measuring other direct roots.
                if str(exc) in {"OBSERVATION_DEADLINE","PROVIDER_GRAPH_BOUND","PROVIDER_RECURSION_BOUND",
                                "PROVIDER_HOLD_COUNT_BOUND"}:
                    raise
                _add_hold(output,str(exc),soname=name)
        output["declared_version_requirement_count"]=sum(map(len,requirements.values()))
        for name,versions in sorted(requirements.items()):
            if name not in providers:
                continue
            for missing in sorted(versions-set(providers[name]["defined_versions"])):
                _add_hold(output,"PROVIDER_VERSION_DECLARATION_MISSING",soname=name,version=missing)
        # Resolve the known PT_INTERP alias independently inside the same
        # root; use exactly the already hashed loader file identity.
        try:
            require(LOADER in providers and LOADER in snapshots,"LOADER_PROVIDER_UNVERIFIED")
            fd,path,trace=_walk(root_fd,LOADER_ALIAS,deadline,strict_root_owned=strict_root_owned)
            try:
                _,loader_path,loader_trace=snapshots[LOADER]
                require(path==loader_path and trace[-1][1]==loader_trace[-1][1],"LOADER_ALIAS_FILE_MISMATCH")
            finally:
                os.close(fd)
            output["loader_alias"]={"state":"OBSERVED_SAME_FILE","requested_path":_virtual(LOADER_ALIAS),
                                    "canonical_path":_virtual(path),"sha256":providers[LOADER]["sha256"],
                                    "alias_chain":[_virtual(p) for p,_,t in trace if t is not None]}
            snapshots["__loader_alias"]=(LOADER_ALIAS,path,trace)
        except SnapshotChanged:
            raise
        except (OSError,ProviderHold):
            _add_hold(output,"LOADER_ALIAS_UNVERIFIED",soname=LOADER)
        # Recheck every successful byte read (including parser-rejected
        # files), every alias component, and the caller's root identity.
        for requested,canonical,trace in snapshots.values():
            _recheck(root_fd,requested,canonical,trace,deadline,strict_root_owned=strict_root_owned)
        _same(root_key,_fingerprint(os.fstat(root_fd)))
        _same(root_key,_fingerprint(os.stat(root_path,follow_symlinks=False)))
        output["provider_count"]=len(providers)
        if not output["holds"] and set(providers)==set(requirements) and output["loader_alias"]["state"]=="OBSERVED_SAME_FILE":
            output["state"]="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
        else:
            output["state"]="STATIC_DIRECTORY_OBSERVATION_PARTIAL"
        return output
    except (ProviderHold,OSError,TypeError,ValueError,RecursionError) as exc:
        # No positive proof survives a global cut/identity/budget failure.
        # The path/exception contents themselves are deliberately not echoed.
        failed=_base(strict_root_owned=strict_root_owned is True)
        for field in ("union_sha256","union_source_sha","union_source_tree","union_run_id",
                      "union_run_attempt","direct_soname_count","direct_version_requirement_count"):
            failed[field]=output[field]
        reason=str(exc) if isinstance(exc,ProviderHold) else "STATIC_OBSERVATION_UNVERIFIED"
        failed["holds"]=[{"reason":reason}]
        return failed
    finally:
        if root_fd is not None:
            os.close(root_fd)


# Fixed protected-main observation entry point. The input is the exact
# independently recorded aggregate from run 52316761446, not a new fetch.
PINNED_UNION_PATH=("ops","policy","rc6-cp311-static-requirements-union-20261228.json")
PINNED_UNION_SHA256="f2e769182d47e85f37e6676c9b08acc8796237783943996be52575f5abbc85e3"
PINNED_UNION_BYTES=3787
EXPECTED_IMAGE_OS="ubuntu26"
EXPECTED_IMAGE_VERSION="20261214.36.1"
MAX_CLI_OUTPUT=2*1024*1024
HOLD_EXIT=79


def _sterile_python_flags():
    flags=sys.flags
    return bool(flags.dont_write_bytecode and flags.ignore_environment and flags.no_user_site and flags.no_site)


def _cli_context(env):
    from scripts import rc6_hosted_toolchain_measurement as measurement
    from scripts import rc6_runner_resolute_observation as runner
    # Match the existing protected-main push coordinate contract, but apply
    # the exact independently observed Ubuntu 26 image rather than the
    # Ubuntu 24 gate_host routine. No remote runner attestation is inferred.
    require(not set(env)-runner.ENV_KEYS and env.get("ImageOS")==EXPECTED_IMAGE_OS and
            env.get("ImageVersion")==EXPECTED_IMAGE_VERSION and
            os.getuid()==os.geteuid()!=0 and os.getgid()==os.getegid()!=0 and 0 not in os.getgroups(),
            "CLI_CONTEXT_UNVERIFIED")
    coordinates=measurement.context(env)
    require(os.uname().sysname=="Linux" and _sterile_python_flags(),"CLI_CONTEXT_UNVERIFIED")
    python=runner._system_python()
    require(python.get("state")=="SYSTEM_PYTHON_OBSERVED_ONLY","CLI_SYSTEM_PYTHON_UNVERIFIED")
    release_file,release=runner._fixed_file(runner.OS_RELEASE)
    image=runner._image(release,env)
    require(release_file.get("state")=="FILESYSTEM_OBSERVED_ONLY" and image=={
        "os_release":"UBUNTU_26_04_RESOLUTE","image_os":"UBUNTU26","image_version":EXPECTED_IMAGE_VERSION},
        "CLI_IMAGE_UNVERIFIED")
    return {**coordinates,"runner_image":image,"system_python":python}


def _read_pinned_union():
    """Read only the fixed tracked file; no path or digest supplied by caller."""
    root=Path(__file__).absolute().parents[1]
    flags=os.O_RDONLY|os.O_CLOEXEC|os.O_NOFOLLOW
    directory=os.open(root,flags|os.O_DIRECTORY)
    try:
        for part in PINNED_UNION_PATH[:-1]:
            before=os.stat(part,dir_fd=directory,follow_symlinks=False)
            require(stat.S_ISDIR(before.st_mode),"CLI_UNION_PATH_UNVERIFIED")
            child=os.open(part,flags|os.O_DIRECTORY,dir_fd=directory)
            try:
                _same(_fingerprint(before),_fingerprint(os.fstat(child)))
            except BaseException:
                os.close(child)
                raise
            os.close(directory)
            directory=child
        name=PINNED_UNION_PATH[-1]
        before=os.stat(name,dir_fd=directory,follow_symlinks=False)
        require(stat.S_ISREG(before.st_mode) and before.st_size==PINNED_UNION_BYTES,"CLI_UNION_FILE_UNVERIFIED")
        fd=os.open(name,flags|os.O_NONBLOCK,dir_fd=directory)
        with os.fdopen(fd,"rb") as stream:
            _same(_fingerprint(before),_fingerprint(os.fstat(stream.fileno())))
            raw=stream.read(PINNED_UNION_BYTES+1)
            _same(_fingerprint(before),_fingerprint(os.fstat(stream.fileno())))
            _same(_fingerprint(before),_fingerprint(os.stat(name,dir_fd=directory,follow_symlinks=False)))
        require(len(raw)==PINNED_UNION_BYTES and hashlib.sha256(raw).hexdigest()==PINNED_UNION_SHA256,
                "CLI_UNION_PIN_UNVERIFIED")
        return raw
    finally:
        os.close(directory)


def _cli_report(reason,coordinates=None,*,context_gate_passed=False):
    return {**_base(strict_root_owned=True),"source_sha":None,"run_id":None,"run_attempt":None,
            "runner_image":None,"system_python":None,**(coordinates or {}),"hosted_identity_verified":False,
            "protected_main_context_gate_passed":context_gate_passed,
            "holds":[{"reason":reason}]}


def _cli_bytes(result):
    raw=(json.dumps(result,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)+"\n").encode("ascii")
    require(len(raw)<=MAX_CLI_OUTPUT,"CLI_OUTPUT_BOUND")
    return raw.decode("ascii")


def main(argv=None):
    """No args, no external root/path, no credentials, always terminal HOLD."""
    args=list(sys.argv[1:] if argv is None else argv)
    context={}
    context_passed=False
    phase="CLI_CONTEXT_UNVERIFIED"
    if args:
        result=_cli_report("INVALID_ARGUMENTS")
    else:
        try:
            context=_cli_context(dict(os.environ))
            context_passed=True
            phase="CLI_UNION_PIN_UNVERIFIED"
            raw=_read_pinned_union()
            # Verify the exact fixed pin again independently of the reader
            # before opening any provider object.
            _union(raw,PINNED_UNION_SHA256)
            phase="CLI_STATIC_OBSERVATION_UNVERIFIED"
            observed=observe_providers(Path("/"),raw,expected_union_sha256=PINNED_UNION_SHA256,strict_root_owned=True)
            require(type(observed) is dict and observed.get("schema")==SCHEMA and
                    observed.get("decision")=="HOLD" and observed.get("union_sha256")==PINNED_UNION_SHA256 and
                    observed.get("stock_ownership_guard_required") is True and
                    all(observed.get(k) is False for k in ("automatic_go","release_authority","payload_executed",
                       "provider_loaded","runtime_verified","installation_verified","physical_custody_certified")) and
                    all(observed.get(k)==NO for k in ("provider_resolution","transitive_closure","symbol_binding",
                       "binary_attestation")),"CLI_STATIC_OBSERVATION_UNVERIFIED")
            result={**observed,**context,"protected_main_context_gate_passed":True,"hosted_identity_verified":False}
        except Exception:
            # Never echo exception details, paths, credentials or raw errors.
            result=_cli_report(phase,context,context_gate_passed=context_passed)
    try:
        encoded=_cli_bytes(result)
    except (TypeError,ValueError,OverflowError,RecursionError):
        encoded=_cli_bytes(_cli_report("CLI_OUTPUT_BOUND",context,context_gate_passed=context_passed))
    try:
        sys.stdout.write(encoded)
        sys.stdout.flush()
    except OSError:
        pass
    return HOLD_EXIT


if __name__=="__main__":
    raise SystemExit(main())

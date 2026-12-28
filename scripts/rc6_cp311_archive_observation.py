"""Read-only candidate layout, inventory and ELF profile of a previously pinned asset.

The reviewed upstream builder creates a flat tar of "." with exactly three
sidecars (tag commit 9834b4e4911ca2950ff6c3b7547f09eacc006848). Header
census first observes literal framing/style/sidecar modes; it does not guess
a wrapper. Explicit V2 observation uses the same bounded GNU L parser as the
independently pinned V2 layout; V1 still refuses extended metadata. The separate strict inventory pass
shares the existing archive parser, and the existing ELF parser reads only the
bounded main-executable bytes in memory. None of these outputs is an approval.
"""
from __future__ import annotations

from contextlib import contextmanager
import re
import tarfile

from scripts import rc6_cp311_archive_inventory as archive
from scripts import rc6_control_python_root as root

SCHEMA="rc6.cp311-candidate-archive-observation.v1"
SUCCESS="CANDIDATE_ARCHIVE_AND_DYNAMIC_PROFILE_ONLY"
MAX_MAIN_ELF=8*1024*1024
EXTENSIONS={b"L":"GNU_LONGNAME",b"K":"GNU_LONGLINK",b"S":"GNU_SPARSE",
            b"x":"PAX_LOCAL",b"g":"PAX_GLOBAL",b"X":"SOLARIS_EXTENDED"}
FORMATS={tarfile.POSIX_MAGIC:"USTAR",tarfile.GNU_MAGIC:"GNU_BASIC"}


class CandidateHold(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise CandidateHold(reason)


def _header_census(reader, census, layout_schema=archive.LAYOUT_SCHEMA):
    """No extraction or inferred prefix; V2 is an explicit candidate only."""
    seen=set()
    exclusions={}
    layout={"schema":layout_schema,"asset_filename":archive.metadata.FILENAME,
            "tar_format":None,"member_path_style":None,"runtime_prefix":"","excluded_entries":exclusions}
    last_raw=None
    def read_header():
        nonlocal last_raw
        raw=reader.read(archive.BLOCK)
        archive.require(len(raw)==archive.BLOCK,"TAR_END_MISSING")
        if raw==archive.ZERO:
            return raw
        require(census["headers_seen"]<archive.MAX_MEMBERS,"HEADER_COUNT_BOUND")
        census["headers_seen"]+=1
        form=FORMATS.get(raw[257:265])
        census["last_header_format"]=form or "OTHER"
        require(form is not None,"UNSUPPORTED_TAR_FORMAT")
        last_raw=raw
        return raw
    while True:
        raw=read_header()
        if raw==archive.ZERO:
            archive._finish_tar(reader)
            break
        form=FORMATS.get(raw[257:265])
        kind=raw[156:157]
        longname=layout_schema==archive.LAYOUT_SCHEMA_V2 and kind==tarfile.GNUTYPE_LONGNAME
        if not longname and kind not in {tarfile.REGTYPE,tarfile.DIRTYPE,tarfile.SYMTYPE}:
            # The archive has already matched an independently observed raw
            # digest. Report only a fixed header-type category, not its data.
            try:
                header=tarfile.TarInfo.frombuf(raw,"ascii","strict")
            except (tarfile.HeaderError, UnicodeError, ValueError):
                raise CandidateHold("UNSUPPORTED_TAR_HEADER_INVALID") from None
            require(header.type==kind,"UNSUPPORTED_TAR_HEADER_INVALID")
            census["unsupported_kind"]=EXTENSIONS.get(kind,"OTHER")
            require(False,"UNSUPPORTED_TAR_EXTENSION" if kind in EXTENSIONS else "UNSUPPORTED_TAR_TYPE")
        name=archive._field(raw[:100])
        if form=="USTAR":
            prefix=archive._field(raw[345:500])
            if prefix:
                name=prefix+"/"+name
        style="DOT_PREFIXED" if name=="." or name.startswith("./") else "CANONICAL"
        census["last_member_path_style"]=style
        if layout["tar_format"] is None:
            layout["tar_format"],layout["member_path_style"]=form,style
        require(form==layout["tar_format"] and style==layout["member_path_style"],"MIXED_HEADER_SHAPE")
        if layout_schema==archive.LAYOUT_SCHEMA_V2:
            require(form=="GNU_BASIC" and style=="DOT_PREFIXED","V2_LAYOUT_SHAPE")
            if longname:
                census["gnu_longname_records"]=census.get("gnu_longname_records",0)+1
        try:
            name,row=archive._logical_member(reader,raw,layout,read_header)
        except archive.ArchiveHold as exc:
            if str(exc)=="CONTROL_CP311_ARCHIVE_TAR_DIR" and last_raw[156:157]==tarfile.DIRTYPE:
                # _member already verified framing, checksum, type, metadata
                # and path before reaching its directory predicate. Record
                # only the exact failing predicate inputs/classes, never the
                # path, link value or payload. Do not admit the member.
                item=tarfile.TarInfo.frombuf(last_raw,"ascii","strict")
                census["directory_rejection"]={
                    "header_ordinal":census["headers_seen"],
                    "mode":item.mode if 0<=item.mode<=0o7777 else None,
                    "mode_allowed":root._mode(archive._normalized_mode(item.mode,True,layout),True),
                    "size_zero":item.size==0,
                    "link_empty":item.linkname=="",
                }
            raise
        require(name not in seen,"HEADER_DUPLICATE")
        seen.add(name)
        if name=="" or name in archive.FLAT_SIDECARS:
            require(row["type"]==("dir" if name=="" else "file"),"FLAT_SIDECAR_SHAPE")
            exclusions[name]={"type":row["type"],"mode":row["mode"]}
            census["observed_sidecars"]=dict(exclusions)
        if row["type"]=="file":
            archive._payload(reader,row["size"])
    census["complete"]=True
    require(set(exclusions)-{""}==archive.FLAT_SIDECARS,"FLAT_SIDECAR_SHAPE")
    require(root.REQUIRED_RUNTIME<=seen,"FLAT_REQUIRED_RUNTIME_SHAPE")
    return layout


def _dynamic_profile(binary):
    """Reuse the strict ELF tables and classify, never self-approve a prefix."""
    strings,offsets,tags=root._dynamic_tables(binary)
    needed=root._dynamic_needed_classes(strings,offsets)
    prefixes=set()
    def classify(tag):
        if tag not in tags:
            return []
        parts=root._dynamic_string(strings,tags[tag]).split(b":")
        require(0<len(parts)<=root.MAX_ELF_SEARCH_PARTS and all(parts)
                and len(parts)==len(set(parts)),"ELF_SEARCH_SHAPE")
        classes=[]
        for part in parts:
            if part in root.APPROVED_ORIGIN_FORMS:
                classes.append("EXPLICIT_ORIGIN_PARENT_LIB")
            else:
                require(part.startswith(b"/") and part.endswith(b"/lib") and len(part)<=516,
                        "ELF_SEARCH_SHAPE")
                try:
                    prefix=part[:-4].decode("ascii","strict")
                    require(root._dynamic_approved_lib(prefix)==part,"ELF_SEARCH_SHAPE")
                except (UnicodeError,root.RootHold):
                    raise CandidateHold("ELF_SEARCH_SHAPE") from None
                prefixes.add(prefix)
                classes.append("OBSERVED_ABSOLUTE_PREFIX_LIB")
        return classes
    rpath,runpath=classify(15),classify(29)
    require(len(prefixes)<=1,"ELF_SEARCH_SHAPE")
    return {"scope":"MAIN_PYTHON_EXECUTABLE_ONLY","needed_count":len(offsets),
            "needed_classes":needed,"search_tags":("RPATH_AND_RUNPATH" if 15 in tags and 29 in tags else
                "RPATH_ONLY" if 15 in tags else "RUNPATH_ONLY" if 29 in tags else "NONE"),
            "rpath_classes":rpath,"runpath_classes":runpath,
            "candidate_absolute_prefix":next(iter(prefixes),None),"dynamic_linkage":"NO_VERIFICADO"}


def observe_candidate_archive(*,asset_path,expected_asset_sha256,expected_asset_size,
                              candidate_layout_schema=archive.LAYOUT_SCHEMA):
    """Return only bounded sanitized observations, never archive/member bytes."""
    census={"headers_seen":0,"complete":False,"observed_sidecars":{}}
    result={"schema":SCHEMA,"status":"BLOQUEADO","stage":"HEADER_CENSUS","header_census":census,
            "layout_independently_approved":False,"inventory_independently_approved":False,
            "prefix_independently_approved":False,"trusted_asset_provenance":"NO_VERIFICADO",
            "runtime_verified":False,"extraction_performed":False,"execution_performed":False,
            "physical_custody_certified":False,"release_authority":False,"automatic_go":False}
    args={"asset_path":asset_path,"expected_asset_sha256":expected_asset_sha256,
          "expected_asset_size":expected_asset_size}
    try:
        require(candidate_layout_schema in {archive.LAYOUT_SCHEMA,archive.LAYOUT_SCHEMA_V2},"UNSUPPORTED_LAYOUT_SCHEMA")
        if candidate_layout_schema==archive.LAYOUT_SCHEMA_V2:
            result["requested_layout_schema"]=candidate_layout_schema
        layout,expanded=archive._scan_pinned_archive(**args,scanner=lambda reader:_header_census(reader,census,candidate_layout_schema))
        raw_layout=archive._canonical(layout)
        layout_sha=archive._digest(raw_layout)
        layout=archive._layout(raw_layout,layout_sha)
        result.update({"asset_sha256":expected_asset_sha256,"asset_size":expected_asset_size,
                       "layout":layout,"layout_sha256":layout_sha,"stage":"STRICT_INVENTORY"})
        executable=bytearray()
        @contextmanager
        def sink(name,row):
            if name!="bin/python3.11":
                yield None
                return
            require(row["type"]=="file" and 0<row["size"]<=MAX_MAIN_ELF,"ELF_MEMBER_BOUND")
            def append(raw):
                require(len(executable)+len(raw)<=MAX_MAIN_ELF,"ELF_MEMBER_BOUND")
                executable.extend(raw)
                return len(raw)
            yield append
        entries,excluded,expanded2=archive._read_pinned_archive(**args,layout=layout,member_sink=sink)
        require(expanded==expanded2,"ARCHIVE_SCAN_DRIFT")
        inventory,inventory_sha=archive._candidate_inventory(entries,expected_asset_sha256)
        result.update({"inventory_sha256":inventory_sha,"inventory_bytes_count":len(inventory),
                       "runtime_entries":len(entries),"excluded_entries":len(excluded),
                       "excluded_inventory_sha256":archive._digest(archive._canonical(excluded)),
                       "expanded_tar_bytes":expanded2,"stage":"ELF_DYNAMIC_PROFILE"})
        binary=bytes(executable)
        executable.clear()
        row=entries["bin/python3.11"]
        require(len(binary)==row["size"] and archive._digest(binary)==row["sha256"],"ELF_MEMBER_PIN")
        result["elf_dynamic_profile"]={**_dynamic_profile(binary),"binary_sha256":row["sha256"]}
        result.update({"status":SUCCESS,"stage":"COMPLETE"})
    except CandidateHold as exc:
        # All CandidateHold reasons above are fixed literals.
        result["reason"]=str(exc)
    except (archive.ArchiveHold,root.RootHold) as exc:
        # Existing parsers emit stable categories, never untrusted paths.
        value=str(exc)
        result["reason"]=value if re.fullmatch(r"CONTROL_(?:CP311_ARCHIVE|PYTHON_ROOT)_[A-Z0-9_]{1,80}",value) else "STRICT_VALIDATION"
    except Exception:
        result["reason"]="OBSERVATION_UNAVAILABLE"
    return result

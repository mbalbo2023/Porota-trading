"""Bounded read-only inventory of an independently pinned CP311 tar.gz.

No actual upstream asset or layout is embedded. The exact asset digest/size
and independently expected canonical layout digest must be supplied. A
reviewed layout names the literal runtime prefix, path style, basic tar
format and exact excluded members. V1 remains strict; separately pinned
V2 accepts only the observed flat GNU long-name and mode-normalization
contract. No inferred prefix, general extended metadata, extraction,
installation or execution.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tarfile
import time
import zlib

from scripts import rc6_control_python_root as private_python
from scripts import rc6_cp311_release_asset_metadata as metadata

LAYOUT_SCHEMA = "rc6.cp311-archive-layout.v1"
LAYOUT_SCHEMA_V2 = "rc6.cp311-archive-layout.v2"
# 512-byte safe relative name, './', optional directory slash, and NUL.
MAX_GNU_LONGNAME = 516
MAX_LAYOUT = 64 * 1024
MAX_EXCLUDED = 128
MAX_EXPANDED_TAR = private_python.MAX_RUNTIME_BYTES + 128 * 1024 * 1024
MAX_MEMBERS = private_python.MAX_ENTRIES + MAX_EXCLUDED
WALL_SECONDS = 240
CHUNK = 64 * 1024
BLOCK = 512
ZERO = b"\0" * BLOCK
LAYOUT_KEYS = {"schema","asset_filename","tar_format","member_path_style","runtime_prefix","excluded_entries"}
# Exact top-level sidecars from reviewed official tag builder 9834b4e4911ca2950ff6c3b7547f09eacc006848.
# Source demonstrates names/flat workfolder, not actual archive bytes or layout.
FLAT_SIDECARS = {"setup.sh","build_output.txt","tools_structure.txt"}


class ArchiveHold(ValueError):
    """Fixed local error only; neither archive names nor payloads are echoed."""


def require(ok, reason):
    if not ok:
        raise ArchiveHold("CONTROL_CP311_ARCHIVE_" + reason)


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _layout(raw, expected_sha):
    require(type(raw) is bytes and 0 < len(raw) <= MAX_LAYOUT and private_python._sha(expected_sha)
            and _digest(raw) == expected_sha, "LAYOUT_PIN")
    value = json.loads(raw,object_pairs_hook=private_python._json_object,parse_constant=private_python._json_constant)
    require(type(value) is dict and set(value)==LAYOUT_KEYS and _canonical(value)==raw
            and value["schema"] in {LAYOUT_SCHEMA,LAYOUT_SCHEMA_V2} and value["asset_filename"]==metadata.FILENAME
            and value["tar_format"] in {"USTAR","GNU_BASIC"}
            and value["member_path_style"] in {"CANONICAL","DOT_PREFIXED"}, "LAYOUT_SCOPE")
    prefix, excluded = value["runtime_prefix"], value["excluded_entries"]
    require(type(prefix) is str and (prefix=="" or private_python._path(prefix))
            and type(excluded) is dict and len(excluded)<=MAX_EXCLUDED, "LAYOUT_ENTRIES")
    if value["schema"]==LAYOUT_SCHEMA_V2:
        require(value["tar_format"]=="GNU_BASIC" and value["member_path_style"]=="DOT_PREFIXED"
                and prefix=="", "LAYOUT_V2_SCOPE")
    for name,row in excluded.items():
        require((private_python._path(name) or name=="" and value["member_path_style"]=="DOT_PREFIXED")
                and type(row) is dict and set(row)=={"type","mode"} and row["type"] in {"dir","file"}
                and (name!="" or row["type"]=="dir")
                and private_python._mode(row["mode"],row["type"]=="dir"), "LAYOUT_EXCLUSION")
        # Do not let a layout redact individual stdlib paths or a runtime
        # subtree. A flat archive must explicitly list the reviewed sidecars;
        # non-flat runtime prefixes are complete, with sidecars outside.
        if prefix:
            require(not name.startswith(prefix+"/"), "LAYOUT_RUNTIME_EXCLUSION")
        elif name:
            require(name in FLAT_SIDECARS and row["type"]=="file", "LAYOUT_RUNTIME_EXCLUSION")
    if prefix:
        # Explicit wrapper/root headers, not directories guessed from paths.
        require(all(name in excluded and excluded[name]["type"]=="dir"
                    for name in [*private_python._parents(prefix),prefix]), "LAYOUT_PREFIX_HEADERS")
    else:
        require(set(excluded)-{""}==FLAT_SIDECARS,"LAYOUT_FLAT_SIDECARS")
    return value


class _GzipReader:
    """Single-member gzip inflater with bounded live output and a second raw hash."""

    def __init__(self, source, size, digest, deadline):
        self.source=source
        self.size=size
        self.digest=digest
        self.deadline=deadline
        self.inflater=zlib.decompressobj(16+zlib.MAX_WBITS)
        self.pending=b""
        self.out=bytearray()
        self.compressed=0
        self.expanded=0
        self.hasher=hashlib.sha256()
        self.done=False

    def _pump(self):
        require(time.monotonic()<=self.deadline, "DEADLINE")
        if self.inflater.eof:
            require(not self.pending and not self.inflater.unused_data
                    and self.source.read(1)==b"" and self.compressed==self.size
                    and self.hasher.hexdigest()==self.digest, "GZIP_TRAILING_OR_DRIFT")
            self.done=True
            return
        if self.pending:
            data=self.pending
        else:
            data=self.source.read(CHUNK)
            require(bool(data), "GZIP_TRUNCATED")
            self.compressed+=len(data)
            require(self.compressed<=self.size, "GZIP_SIZE")
            self.hasher.update(data)
        raw=self.inflater.decompress(data,CHUNK)
        self.pending=self.inflater.unconsumed_tail
        require(not self.inflater.unused_data and (raw or len(self.pending)<len(data) or self.inflater.eof),
                "GZIP_FRAMING")
        self.expanded+=len(raw)
        require(self.expanded<=MAX_EXPANDED_TAR, "EXPANDED_BOUND")
        self.out.extend(raw)

    def read(self, count):
        require(type(count) is int and 0<=count<=CHUNK, "READ_BOUND")
        while len(self.out)<count and not self.done:
            self._pump()
        raw=bytes(self.out[:count])
        del self.out[:len(raw)]
        return raw


def _field(raw):
    name,sep,tail=raw.partition(b"\0")
    require(not sep or not any(tail), "TAR_HIDDEN_FIELD")
    return name.decode("ascii","strict")


def _normalized_mode(value, directory, layout):
    # Only the three observed permissive source modes are normalized for V2;
    # the independently pinned inventory and the physical root retain V1's
    # strict mode guard. Never mask arbitrary high bits or other permissions.
    if layout["schema"]==LAYOUT_SCHEMA_V2:
        value=({0o777:0o755} if directory else {0o666:0o644,0o777:0o755}).get(value,value)
    return value


def _member(header, layout, longname=None):
    require(len(header)==BLOCK and header!=ZERO, "TAR_HEADER")
    magic=tarfile.POSIX_MAGIC if layout["tar_format"]=="USTAR" else tarfile.GNU_MAGIC
    require(header[257:265]==magic and not any(header[500:512]), "TAR_FORMAT")
    require(header[156:157] in {tarfile.REGTYPE,tarfile.DIRTYPE,tarfile.SYMTYPE}, "TAR_TYPE")
    # Refuse binary numeric extensions. TarInfo performs actual checksum and
    # numeric decoding, but frombuf cannot auto-process PAX/longname/sparse.
    for start,end in ((100,108),(108,116),(116,124),(124,136),(136,148),(148,156),(329,337),(337,345)):
        require(re.fullmatch(rb"[0-7]*[\0 ]*",header[start:end]) is not None, "TAR_NUMERIC")
    name=_field(header[:100])
    link=_field(header[157:257])
    if layout["tar_format"]=="USTAR":
        prefix=_field(header[345:500])
        if prefix:
            name=prefix+"/"+name
    else:
        require(not any(header[345:500]), "TAR_GNU_EXTENDED")
    item=tarfile.TarInfo.frombuf(header,"ascii","strict")
    require(item.type==header[156:157] and item.linkname==link
            and item.uid>=0 and item.gid>=0 and item.uid<2**31 and item.gid<2**31
            and item.mtime>=0 and item.devmajor==item.devminor==0, "TAR_METADATA")
    directory=item.isdir()
    if directory and name.endswith("/"):
        name=name[:-1]
    require(name==item.name, "TAR_NAME")
    if longname is not None:
        require(layout["schema"]==LAYOUT_SCHEMA_V2 and item.type in {tarfile.REGTYPE,tarfile.DIRTYPE}
                and header[:100]==longname[:100], "GNU_LONGNAME_NEXT")
        name=longname.decode("ascii","strict")
        if directory and name.endswith("/"):
            name=name[:-1]
    style=layout["member_path_style"]
    if style=="DOT_PREFIXED":
        if name=="." and directory:
            name=""
        else:
            require(name.startswith("./"), "TAR_PATH_STYLE")
            name=name[2:]
    require((name=="" and directory and style=="DOT_PREFIXED") or private_python._path(name), "TAR_PATH")
    if item.isfile():
        mode=_normalized_mode(item.mode,False,layout)
        require(private_python._mode(mode) and 0<=item.size<=private_python.MAX_RUNTIME_FILE
                and link=="", "TAR_FILE")
        row={"type":"file","mode":mode,"size":item.size}
    elif directory:
        mode=_normalized_mode(item.mode,True,layout)
        require(private_python._mode(mode,True) and item.size==0 and link=="", "TAR_DIR")
        row={"type":"dir","mode":mode}
    else:
        require(item.issym() and item.mode==0o777 and item.size==0 and bool(link), "TAR_LINK")
        row={"type":"link","target":link}
    return name,row


def _payload(reader,size,write=None):
    remaining=size
    digest=hashlib.sha256()
    while remaining:
        count=min(CHUNK,remaining)
        raw=reader.read(count)
        require(len(raw)==count, "TAR_TRUNCATED_PAYLOAD")
        digest.update(raw)
        if write is not None:
            require(write(raw)==len(raw),"PAYLOAD_WRITE")
        remaining-=count
    padding=(-size)%BLOCK
    require(reader.read(padding)==b"\0"*padding, "TAR_PADDING")
    return digest.hexdigest()


def _logical_member(reader, raw, layout, read_header):
    """One basic member, or one V2 GNU L record plus its exact next header.

    The same bounded parser is used by census, inventory and materialization.
    No GNU K/PAX/sparse/general extension processing or path guessing.
    """
    if raw[156:157]!=tarfile.GNUTYPE_LONGNAME or layout["schema"]!=LAYOUT_SCHEMA_V2:
        return _member(raw,layout)
    require(layout["tar_format"]=="GNU_BASIC" and layout["member_path_style"]=="DOT_PREFIXED"
            and layout["runtime_prefix"]=="", "GNU_LONGNAME_SCOPE")
    require(len(raw)==BLOCK and raw[257:265]==tarfile.GNU_MAGIC
            and not any(raw[345:512]), "GNU_LONGNAME_FORMAT")
    for start,end in ((100,108),(108,116),(116,124),(124,136),(136,148),(148,156),(329,337),(337,345)):
        require(re.fullmatch(rb"[0-7]*[\0 ]*",raw[start:end]) is not None, "GNU_LONGNAME_NUMERIC")
    item=tarfile.TarInfo.frombuf(raw,"ascii","strict")
    require(_field(raw[:100])==item.name=="././@LongLink" and item.type==tarfile.GNUTYPE_LONGNAME
            and _field(raw[157:257])==item.linkname=="" and item.mode==0o644
            and item.uid==item.gid==item.devmajor==item.devminor==0 and item.mtime>=0,
            "GNU_LONGNAME_METADATA")
    require(102<=item.size<=MAX_GNU_LONGNAME, "GNU_LONGNAME_SIZE")
    payload=bytearray()
    def append(block):
        payload.extend(block)
        return len(block)
    _payload(reader,item.size,append)
    require(payload[-1:]==b"\0" and b"\0" not in payload[:-1]
            and payload[:-1].isascii() and payload.startswith(b"./"), "GNU_LONGNAME_PAYLOAD")
    literal=bytes(payload[:-1])
    following=read_header()
    require(following!=ZERO and following[156:157] in {tarfile.REGTYPE,tarfile.DIRTYPE}, "GNU_LONGNAME_NEXT")
    return _member(following,layout,longname=literal)


def _finish_tar(reader):
    require(reader.read(BLOCK)==ZERO, "TAR_END_MISSING")
    # GNU blocking padding only, through the authenticated gzip member's end.
    while True:
        block=reader.read(BLOCK)
        if not block:
            break
        require(block==ZERO, "TAR_TRAILING_DATA")
    require(reader.done, "GZIP_END_MISSING")


def _inventory_members(reader,layout,member_sink=None):
    prefix = layout["runtime_prefix"]
    exclusions = layout["excluded_entries"]
    entries,excluded,seen = {},{},{}
    headers=0
    def read_header():
        nonlocal headers
        raw=reader.read(BLOCK)
        require(len(raw)==BLOCK, "TAR_END_MISSING")
        if raw!=ZERO:
            headers+=1
            if layout["schema"]==LAYOUT_SCHEMA_V2:
                require(headers<=MAX_MEMBERS,"TAR_HEADER_BOUND")
        return raw
    while True:
        raw=read_header()
        if raw==ZERO:
            _finish_tar(reader)
            break
        name,row=_logical_member(reader,raw,layout,read_header)
        require(name not in seen and len(seen)<MAX_MEMBERS, "TAR_DUPLICATE_OR_BOUND")
        seen[name]=row["type"]
        if name in exclusions:
            require(row["type"]==exclusions[name]["type"] and row["mode"]==exclusions[name]["mode"],
                    "EXCLUDED_MEMBER")
            if row["type"]=="file":
                row["sha256"]=_payload(reader,row["size"])
            excluded[name]=row
            continue
        require(name!="" and (not prefix or name.startswith(prefix+"/")), "TAR_OUTSIDE_LAYOUT")
        relative=name[len(prefix)+1:] if prefix else name
        require(private_python._path(relative) and relative not in entries, "RUNTIME_MEMBER")
        if member_sink is not None:
            # A private materializer may receive only actual runtime members,
            # never excluded setup/output sidecars. The same parser still
            # computes every member digest and exact final inventory.
            with member_sink(relative,row) as write:
                if row["type"]=="file":
                    row["sha256"]=_payload(reader,row["size"],write)
        elif row["type"]=="file":
            row["sha256"]=_payload(reader,row["size"])
        entries[relative]=row
        require(len(entries)<=private_python.MAX_ENTRIES, "RUNTIME_MEMBERS_BOUND")
    require(set(excluded)==set(exclusions), "EXCLUDED_MEMBERSHIP")
    # No implicit directories, no archive member path passing through a
    # symlink, and no omitted ancestors even for reviewed sidecars.
    require(all(all(seen.get(parent)=="dir" for parent in private_python._parents(name))
                for name in seen if name), "TAR_ANCESTOR")
    return entries,excluded


def _scan_pinned_archive(*,asset_path,expected_asset_sha256,expected_asset_size,scanner):
    """Shared authenticated bounded scan; no parser before raw bytes match."""
    require(private_python._sha(expected_asset_sha256) and type(expected_asset_size) is int
            and 0<expected_asset_size<=metadata.MAX_ASSET_BYTES, "ASSET_PIN")
    path=Path(asset_path).absolute()
    require(path.name==metadata.FILENAME and path.resolve(strict=True)==path, "ASSET_PATH")
    deadline=time.monotonic()+WALL_SECONDS
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    with os.fdopen(fd,"rb") as source:
        before=os.fstat(source.fileno())
        fingerprint=private_python.wheelhouse._fingerprint(before)
        require(stat.S_ISREG(before.st_mode) and before.st_size==expected_asset_size
                and before.st_uid==os.geteuid() and before.st_nlink==1 and not before.st_mode&0o022,
                "ASSET_FILE")
        # Authenticate all compressed bytes before any decompression.
        first,_=private_python._read_stream(source,expected_asset_size,metadata.MAX_ASSET_BYTES)
        require(first==expected_asset_sha256 and time.monotonic()<=deadline
                and private_python.wheelhouse._fingerprint(os.fstat(source.fileno()))==fingerprint,
                "ASSET_DIGEST")
        source.seek(0)
        reader=_GzipReader(source,expected_asset_size,expected_asset_sha256,deadline)
        result=scanner(reader)
        require(reader.done, "GZIP_END_MISSING")
        require(time.monotonic()<=deadline and private_python.wheelhouse._fingerprint(os.fstat(source.fileno()))
                ==fingerprint==private_python.wheelhouse._fingerprint(path.lstat()), "ASSET_DRIFT")
    return result,reader.expanded


def _read_pinned_archive(*,asset_path,expected_asset_sha256,expected_asset_size,layout,member_sink=None):
    """Shared strict inventory scan; optional private member sink."""
    (entries,excluded),expanded=_scan_pinned_archive(asset_path=asset_path,
        expected_asset_sha256=expected_asset_sha256,expected_asset_size=expected_asset_size,
        scanner=lambda reader:_inventory_members(reader,layout,member_sink))
    return entries,excluded,expanded


def _candidate_inventory(entries,expected_asset_sha256):
    value={"schema":private_python.SCHEMA,"python":private_python.wheelhouse.TARGET_PYTHON,
           "platform":"linux-x86_64","abi":private_python.ABI,"asset_sha256":expected_asset_sha256,
           "entries":entries}
    inventory=_canonical(value)
    digest=_digest(inventory)
    # The computed candidate digest is never independently approved.
    private_python._inventory(inventory,digest,expected_asset_sha256)
    return inventory,digest


def produce_archive_inventory(*,asset_path,expected_asset_sha256,expected_asset_size,
                              layout_json,expected_layout_sha256):
    """Return candidate inventory bytes to a private caller; no independent approval.

    The digest of the computed inventory is an output, never an independently
    expected input or automatic authorization of a later installed tree.
    """
    try:
        require(private_python._sha(expected_asset_sha256) and type(expected_asset_size) is int
                and 0<expected_asset_size<=metadata.MAX_ASSET_BYTES, "ASSET_PIN")
        layout=_layout(layout_json,expected_layout_sha256)
        entries,excluded,expanded_bytes=_read_pinned_archive(asset_path=asset_path,
            expected_asset_sha256=expected_asset_sha256,expected_asset_size=expected_asset_size,layout=layout)
        inventory,digest=_candidate_inventory(entries,expected_asset_sha256)
        return {"schema":"rc6.cp311-archive-inventory-comparison.v1",
                "status":"LOCAL_PINNED_ARCHIVE_INVENTORY_MATCH_ONLY","asset_sha256":expected_asset_sha256,
                "asset_size":expected_asset_size,"layout_sha256":expected_layout_sha256,
                "inventory_bytes":inventory,"inventory_sha256":digest,"runtime_entries":len(entries),
                "excluded_entries":len(excluded),"excluded_inventory_sha256":_digest(_canonical(excluded)),
                "expanded_tar_bytes":expanded_bytes,"local_asset_bytes_match":True,
                "trusted_asset_provenance":"NO_VERIFICADO","inventory_independently_approved":False,
                "extraction_performed":False,"execution_performed":False,"runtime_verified":False,
                "physical_custody_certified":False,"release_authority":False,"automatic_go":False}
    except ArchiveHold:
        raise
    except Exception:
        raise ArchiveHold("CONTROL_CP311_ARCHIVE_UNAVAILABLE") from None

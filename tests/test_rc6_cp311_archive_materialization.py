"""Tiny synthetic pinned archives only; no acquisition or interpreter execution."""
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import tarfile

import pytest

from scripts import rc6_control_python_root as root
from scripts import rc6_cp311_release_asset_metadata as metadata


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()


def _gnu_record(name,kind,mode,raw=b"",link="",uid=0):
    # Literal GNU basic header. Construct the exact first 100 bytes ourselves
    # so the fixture never delegates long-name interpretation to tarfile.
    info=tarfile.TarInfo("fixture")
    info.type=kind;info.mode=mode;info.size=len(raw);info.linkname=link;info.uid=uid
    header=bytearray(info.tobuf(format=tarfile.GNU_FORMAT))
    assert len(header)==512 and len(name)<=100
    header[:100]=name.ljust(100,b"\0")
    header[148:156]=b" "*8
    header[148:156]=f"{sum(header):06o}\0 ".encode("ascii")
    return bytes(header)+raw+b"\0"*((-len(raw))%512)


def fixture(tmp_path, defect=None, *, v2=False, raw_permissions=True):
    elf=bytearray(120)
    elf[:16]=b"\x7fELF\x02\x01\x01"+b"\0"*9
    struct.pack_into("<HHI",elf,16,3,62,1)
    struct.pack_into("<Q",elf,32,64)
    struct.pack_into("<HHH",elf,52,64,56,1)
    body={name:(bytes(elf) if name=="bin/python3.11" or name.endswith(".so") else b"# synthetic\n")
          for name in root.REQUIRED_RUNTIME}
    body["include/python3.11/patchlevel.h"]=b'#define PY_VERSION "3.11.18"\n'
    long_file="lib/python3.11/"+"x"*110+"/data.py"
    if v2:
        body[long_file]=b"# synthetic long path, never execute\n"
    if defect=="bad_runtime_version":
        body["include/python3.11/patchlevel.h"]=b'#define PY_VERSION "3.11.17"\n'
    if defect=="bad_runtime_elf":
        body["bin/python3.11"]=b"synthetic invalid elf"
    dirs={p for name in body for p in root._parents(name)}
    entries={name:{"type":"dir","mode":0o755} for name in dirs}
    entries.update({name:{"type":"file","mode":0o755 if name=="bin/python3.11" else 0o644,
                          "size":len(raw),"sha256":digest(raw)} for name,raw in body.items()})
    entries["bin/python3"]={"type":"link","target":"python3.11"}
    if defect=="invalid_inventory_link":
        entries["bin/python3"]["target"]="../../outside"
    excluded={"":{"type":"dir","mode":0o755},
              "setup.sh":{"type":"file","mode":0o755},
              "build_output.txt":{"type":"file","mode":0o644},
              "tools_structure.txt":{"type":"file","mode":0o644}}
    layout=canonical({"schema":"rc6.cp311-archive-layout.v2" if v2 else "rc6.cp311-archive-layout.v1","asset_filename":metadata.FILENAME,
                      "tar_format":"GNU_BASIC","member_path_style":"DOT_PREFIXED",
                      "runtime_prefix":"","excluded_entries":excluded})
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode="w",format=tarfile.GNU_FORMAT) as archive:
        def add(name,kind,mode,raw=b"",link=""):
            info=tarfile.TarInfo("./"+name)
            info.type=kind;info.mode=mode;info.size=len(raw);info.linkname=link
            archive.addfile(info,io.BytesIO(raw) if raw else None)
        add("",tarfile.DIRTYPE,0o755)
        for name in sorted(dirs):add(name,tarfile.DIRTYPE,0o755)
        for name,row in excluded.items():
            if name:add(name,tarfile.REGTYPE,row["mode"],b"synthetic sidecar, never execute")
        for name,raw in body.items():
            if defect=="asset_payload_changes" and name=="lib/python3.11/os.py":raw=b"# changed!!\n"
            mode=entries[name]["mode"]
            if defect=="asset_mode_changes" and name=="lib/python3.11/os.py":mode=0o600
            add(name,tarfile.REGTYPE,mode,raw)
        add("bin/python3",tarfile.SYMTYPE,0o777,link="../../outside" if defect=="asset_link_changes" else "python3.11")
        if defect=="extra_runtime_member":add("unexpected.py",tarfile.REGTYPE,0o644,b"not reviewed")
    if v2:
        buffer=io.BytesIO()
        def add_v2(name,kind,mode,raw=b"",link=""):
            literal=("./"+name+("/" if kind==tarfile.DIRTYPE and name else "")).encode("ascii")
            if raw_permissions and kind in {tarfile.REGTYPE,tarfile.DIRTYPE}:
                mode={0o644:0o666,0o755:0o777}.get(mode,mode)
            if len(literal)<=100:
                buffer.write(_gnu_record(literal,kind,mode,raw,link));return
            payload=literal+b"\0";sentinel=b"././@LongLink";header_mode=0o644;uid=0;extension_kind=tarfile.GNUTYPE_LONGNAME
            prefix=literal[:100];follow_kind=kind;follow_link=link
            if name==long_file:
                if defect=="traversal":
                    payload=b"./lib/../"+b"x"*120+b"\0";prefix=payload[:100]
                elif defect=="noncanonical":
                    payload=b"./lib//"+b"x"*120+b"\0";prefix=payload[:100]
                elif defect=="absolute":payload=b"/"+b"x"*120+b"\0"
                elif defect=="short":payload=b"./short\0"
                elif defect=="oversized":payload=b"./"+b"x"*516+b"\0"
                elif defect=="embedded_nul":payload=literal+b"\0extra\0"
                elif defect=="missing_nul":payload=literal
                elif defect=="sentinel":sentinel=b"./other"
                elif defect=="header_mode":header_mode=0o777
                elif defect=="header_uid":uid=1001
                elif defect=="prefix_mismatch":prefix=b"./different"
                elif defect=="symlink_next":follow_kind=tarfile.SYMTYPE;follow_link="python3.11"
                elif defect=="unsafe_mode":mode=0o4777
                elif defect=="unreviewed_mode":mode=0o775
                elif defect=="pax":extension_kind=tarfile.XHDTYPE
            extension=_gnu_record(sentinel,extension_kind,header_mode,payload,uid=uid)
            if name==long_file and defect=="padding":
                mutated=bytearray(extension);mutated[512+len(payload)]=1;extension=bytes(mutated)
            buffer.write(extension)
            if name==long_file and defect=="consecutive":buffer.write(extension)
            buffer.write(_gnu_record(prefix,follow_kind,mode,raw,follow_link))
        add_v2("",tarfile.DIRTYPE,0o755)
        for name in sorted(dirs):add_v2(name,tarfile.DIRTYPE,0o755)
        for name,row in excluded.items():
            if name:add_v2(name,tarfile.REGTYPE,row["mode"],b"synthetic sidecar, never execute")
        for name,raw in body.items():add_v2(name,tarfile.REGTYPE,entries[name]["mode"],raw)
        add_v2("bin/python3",tarfile.SYMTYPE,0o777,link="python3.11")
        if defect=="duplicate":add_v2(long_file,tarfile.REGTYPE,0o644,body[long_file])
        if defect=="dangling":
            literal=("./"+long_file).encode("ascii")
            buffer.write(_gnu_record(b"././@LongLink",tarfile.GNUTYPE_LONGNAME,0o644,literal+b"\0"))
        buffer.write(b"\0"*1024)
    compressed=gzip.compress(buffer.getvalue(),mtime=0)
    asset=tmp_path/metadata.FILENAME
    asset.write_bytes(compressed)
    asset_hash=digest(compressed)
    inventory=canonical({"schema":root.SCHEMA,"python":"3.11.18","platform":"linux-x86_64",
                         "abi":root.ABI,"asset_sha256":asset_hash,"entries":entries})
    parent=tmp_path/"private"
    parent.mkdir(mode=0o700)
    args={"asset_path":asset,"expected_asset_sha256":asset_hash,"expected_asset_size":len(compressed),
          "layout_json":layout,"expected_layout_sha256":digest(layout),
          "approved_inventory_bytes":inventory,"expected_inventory_sha256":digest(inventory),
          "destination_root":parent/"runtime"}
    return args,entries


def test_cp311_materialization_matches_independently_pinned_runtime_tree(tmp_path):
    from scripts import rc6_cp311_archive_materialization as materialize
    args,entries=fixture(tmp_path)
    result=materialize.materialize_private_runtime(**args)
    dest=args["destination_root"]
    assert result["status"]=="LOCAL_PINNED_RUNTIME_MATERIALIZATION_MATCH_ONLY"
    assert result["runtime_inventory_content_match"] is True
    assert result["inventory_sha256"]==args["expected_inventory_sha256"]
    assert result["local_private_root"]==str(dest)
    assert set(p.name for p in dest.iterdir())=={"python"}
    assert not os.path.lexists(dest/"site")
    assert os.readlink(dest/"python/bin/python3")=="python3.11"
    assert (dest/"python/bin/python3.11").stat().st_mode&0o777==0o755
    assert not (dest/"python/setup.sh").exists()
    assert not (dest/"python/build_output.txt").exists()
    assert not (dest/"python/tools_structure.txt").exists()
    for name,row in entries.items():
        if row["type"]=="file":
            assert digest((dest/"python"/name).read_bytes())==row["sha256"]
    for flag in ("wheel_overlay_materialized","full_private_root_verified","runtime_verified","installation_verified",
                 "execution_performed","physical_custody_certified","release_authority"):
        assert result[flag] is False


@pytest.mark.parametrize("defect",["asset_payload_changes","asset_mode_changes","asset_link_changes","extra_runtime_member",
                                    "invalid_inventory_link","bad_runtime_version","bad_runtime_elf"])
def test_cp311_materialization_refuses_drift_and_cleans_only_owned_stage(tmp_path,defect):
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path,defect)
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**args)
    assert not list(args["destination_root"].parent.iterdir())


def test_cp311_materialization_requires_independent_pins_and_never_overwrites(tmp_path):
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path)
    for delta in ({"expected_inventory_sha256":"3"*64},{"expected_asset_sha256":"4"*64},
                  {"expected_layout_sha256":"5"*64},{"expected_asset_size":args["expected_asset_size"]+1}):
        with pytest.raises(materialize.MaterializationHold):
            materialize.materialize_private_runtime(**{**args,**delta})
        assert not list(args["destination_root"].parent.iterdir())
    dest=args["destination_root"]
    dest.mkdir(mode=0o700)
    sentinel=dest/"sentinel";sentinel.write_text("do not touch")
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**args)
    assert sentinel.read_text()=="do not touch"
    sentinel.unlink();dest.rmdir()
    outside=tmp_path/"outside";outside.mkdir()
    (outside/"sentinel").write_text("do not follow")
    dest.symlink_to(outside,target_is_directory=True)
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**args)
    assert (outside/"sentinel").read_text()=="do not follow"


def test_cp311_materialization_refuses_cleanup_of_untracked_content(tmp_path,monkeypatch):
    from scripts import rc6_cp311_archive_materialization as materialize
    from scripts import rc6_cp311_archive_inventory as archive
    args,_=fixture(tmp_path)
    actual=archive._payload
    def inject(reader,size,write=None):
        if write is not None:
            unexpected=args["destination_root"]/"untracked"
            unexpected.write_text("not owned by materializer")
            raise archive.ArchiveHold("synthetic interruption")
        return actual(reader,size,write)
    monkeypatch.setattr(archive,"_payload",inject)
    with pytest.raises(materialize.MaterializationHold,match="DISPOSAL_REQUIRED"):
        materialize.materialize_private_runtime(**args)
    assert (args["destination_root"]/"untracked").read_text()=="not owned by materializer"
    assert set(path.name for path in args["destination_root"].iterdir())=={"untracked"}


def test_cp311_materialization_rejects_noncanonical_inventory_and_unreviewed_sidecar_layout(tmp_path):
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path)
    raw=json.dumps(json.loads(args["approved_inventory_bytes"]),indent=2).encode()
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**{**args,"approved_inventory_bytes":raw,"expected_inventory_sha256":digest(raw)})
    for name in ("unknown.log","tools_structure.txt"):
        layout=json.loads(args["layout_json"])
        if name=="unknown.log":
            layout["excluded_entries"][name]={"type":"file","mode":0o644}
        else:
            del layout["excluded_entries"][name]
        raw=canonical(layout)
        with pytest.raises(materialize.MaterializationHold):
            materialize.materialize_private_runtime(**{**args,"layout_json":raw,"expected_layout_sha256":digest(raw)})
    assert not list(args["destination_root"].parent.iterdir())


def test_cp311_materialization_does_not_follow_substituted_stage_on_cleanup(tmp_path,monkeypatch):
    from scripts import rc6_cp311_archive_materialization as materialize
    from scripts import rc6_cp311_archive_inventory as archive
    args,_=fixture(tmp_path)
    actual=archive._payload
    dest=args["destination_root"]
    moved=dest.with_name("detached")
    outside=tmp_path/"outside"
    outside.mkdir()
    (outside/"sentinel").write_text("untouched")
    def substitute(reader,size,write=None):
        if write is not None:
            dest.rename(moved)
            dest.symlink_to(outside,target_is_directory=True)
            raise archive.ArchiveHold("synthetic interruption")
        return actual(reader,size,write)
    monkeypatch.setattr(archive,"_payload",substitute)
    with pytest.raises(materialize.MaterializationHold,match="DISPOSAL_REQUIRED"):
        materialize.materialize_private_runtime(**args)
    assert dest.is_symlink() and moved.is_dir()
    assert (outside/"sentinel").read_text()=="untouched"


def test_cp311_runtime_handoff_leaves_wheel_overlay_exclusive_site_creation(tmp_path):
    """The wheel materializer owns the first mkdir(site); empty is not absent."""
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path)
    materialize.materialize_private_runtime(**args)
    with root.wheelhouse._directory(args["destination_root"]) as fd:
        root.wheelhouse._exact_entries(fd,{"python"})
        with pytest.raises(FileNotFoundError):
            os.stat("site",dir_fd=fd,follow_symlinks=False)
        # Same exclusive first operation used by the overlay materializer.
        os.mkdir("site",0o700,dir_fd=fd)
        with pytest.raises(FileExistsError):
            os.mkdir("site",0o700,dir_fd=fd)


def _inventory_args(args):
    return {key:args[key] for key in ("asset_path","expected_asset_sha256","expected_asset_size",
                                        "layout_json","expected_layout_sha256")}


def test_v2_shared_parser_exact_independent_inventory_and_normalized_materialization(tmp_path):
    from scripts import rc6_cp311_archive_inventory as archive
    from scripts import rc6_cp311_archive_observation as observe
    from scripts import rc6_cp311_archive_materialization as materialize
    args,entries=fixture(tmp_path,v2=True)
    census={"headers_seen":0,"complete":False,"observed_sidecars":{}}
    layout,_=archive._scan_pinned_archive(asset_path=args["asset_path"],expected_asset_sha256=args["expected_asset_sha256"],
        expected_asset_size=args["expected_asset_size"],scanner=lambda reader:observe._header_census(reader,census,archive.LAYOUT_SCHEMA_V2))
    assert archive._canonical(layout)==args["layout_json"]
    assert census["complete"] and census["gnu_longname_records"]==2
    result=archive.produce_archive_inventory(**_inventory_args(args))
    assert result["inventory_bytes"]==args["approved_inventory_bytes"]
    assert result["inventory_sha256"]==args["expected_inventory_sha256"]
    assert result["inventory_independently_approved"] is result["release_authority"] is False
    physical=materialize.materialize_private_runtime(**args)
    assert physical["runtime_inventory_content_match"] is True
    assert physical["execution_performed"] is physical["release_authority"] is False
    dest=args["destination_root"]/"python"
    for name,row in entries.items():
        path=dest/name
        if row["type"]=="link":
            assert os.readlink(path)==row["target"]
        else:
            assert path.stat().st_mode&0o7777==row["mode"]
            assert not path.stat().st_mode&0o022
            if row["type"]=="file":assert digest(path.read_bytes())==row["sha256"]
    assert not os.path.lexists(args["destination_root"]/"site")


@pytest.mark.parametrize("defect,reason",[
    ("traversal","TAR_PATH"),("noncanonical","TAR_PATH"),("absolute","GNU_LONGNAME_PAYLOAD"),
    ("short","GNU_LONGNAME_SIZE"),("oversized","GNU_LONGNAME_SIZE"),
    ("embedded_nul","GNU_LONGNAME_PAYLOAD"),("missing_nul","GNU_LONGNAME_PAYLOAD"),
    ("sentinel","GNU_LONGNAME_METADATA"),("header_mode","GNU_LONGNAME_METADATA"),
    ("header_uid","GNU_LONGNAME_METADATA"),("prefix_mismatch","GNU_LONGNAME_NEXT"),
    ("symlink_next","GNU_LONGNAME_NEXT"),("consecutive","GNU_LONGNAME_NEXT"),
    ("dangling","GNU_LONGNAME_NEXT"),("duplicate","TAR_DUPLICATE_OR_BOUND"),
    ("padding","TAR_PADDING"),("unsafe_mode","TAR_FILE"),("unreviewed_mode","TAR_FILE"),
    ("pax","TAR_TYPE")])
def test_v2_rejects_unreviewed_gnu_shapes_and_permissions(tmp_path,defect,reason):
    from scripts import rc6_cp311_archive_inventory as archive
    args,_=fixture(tmp_path,defect,v2=True)
    with pytest.raises(archive.ArchiveHold,match="CONTROL_CP311_ARCHIVE_"+reason):
        archive.produce_archive_inventory(**_inventory_args(args))
    assert not list(args["destination_root"].parent.iterdir())


@pytest.mark.parametrize("raw_permissions,reason",[(True,"TAR_DIR"),(False,"TAR_TYPE")])
def test_v1_remains_strict_even_with_valid_v2_archive(tmp_path,raw_permissions,reason):
    from scripts import rc6_cp311_archive_inventory as archive
    args,_=fixture(tmp_path,v2=True,raw_permissions=raw_permissions)
    layout=json.loads(args["layout_json"]);layout["schema"]=archive.LAYOUT_SCHEMA
    raw=canonical(layout)
    with pytest.raises(archive.ArchiveHold,match="CONTROL_CP311_ARCHIVE_"+reason):
        archive.produce_archive_inventory(**{**_inventory_args(args),"layout_json":raw,"expected_layout_sha256":digest(raw)})


@pytest.mark.parametrize("v2,reason",[(False,"TAR_DUPLICATE_OR_BOUND"),(True,"TAR_HEADER_BOUND")])
def test_raw_header_bound_is_v2_only_and_preserves_v1_reason(tmp_path,monkeypatch,v2,reason):
    from scripts import rc6_cp311_archive_inventory as archive
    args,_=fixture(tmp_path,v2=v2)
    monkeypatch.setattr(archive,"MAX_MEMBERS",1)
    with pytest.raises(archive.ArchiveHold,match="CONTROL_CP311_ARCHIVE_"+reason):
        archive.produce_archive_inventory(**_inventory_args(args))


def test_v2_requires_independent_layout_pin_and_flat_exact_contract(tmp_path):
    from scripts import rc6_cp311_archive_inventory as archive
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path,v2=True)
    with pytest.raises(archive.ArchiveHold,match="LAYOUT_PIN"):
        archive.produce_archive_inventory(**{**_inventory_args(args),"expected_layout_sha256":"a"*64})
    for changes in ({"tar_format":"USTAR"},{"member_path_style":"CANONICAL"},{"runtime_prefix":"python"}):
        raw=canonical({**json.loads(args["layout_json"]),**changes})
        with pytest.raises(archive.ArchiveHold,match="LAYOUT_V2_SCOPE"):
            archive.produce_archive_inventory(**{**_inventory_args(args),"layout_json":raw,"expected_layout_sha256":digest(raw)})
    inventory=json.loads(args["approved_inventory_bytes"])
    inventory["entries"]["bin/python3.11"]["mode"]=0o777
    raw=canonical(inventory)
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**{**args,"approved_inventory_bytes":raw,"expected_inventory_sha256":digest(raw)})
    assert not list(args["destination_root"].parent.iterdir())


def test_v2_materializer_rejects_traversal_and_cleans_only_owned_stage(tmp_path):
    from scripts import rc6_cp311_archive_materialization as materialize
    args,_=fixture(tmp_path,"traversal",v2=True)
    outside=tmp_path/"external";outside.mkdir();sentinel=outside/"unchanged";sentinel.write_bytes(b"untouched")
    with pytest.raises(materialize.MaterializationHold):
        materialize.materialize_private_runtime(**args)
    assert sentinel.read_bytes()==b"untouched"
    assert not list(args["destination_root"].parent.iterdir())

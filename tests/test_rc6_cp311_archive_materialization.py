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


def fixture(tmp_path, defect=None):
    elf=bytearray(120)
    elf[:16]=b"\x7fELF\x02\x01\x01"+b"\0"*9
    struct.pack_into("<HHI",elf,16,3,62,1)
    struct.pack_into("<Q",elf,32,64)
    struct.pack_into("<HHH",elf,52,64,56,1)
    body={name:(bytes(elf) if name=="bin/python3.11" or name.endswith(".so") else b"# synthetic\n")
          for name in root.REQUIRED_RUNTIME}
    body["include/python3.11/patchlevel.h"]=b'#define PY_VERSION "3.11.18"\n'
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
    layout=canonical({"schema":"rc6.cp311-archive-layout.v1","asset_filename":metadata.FILENAME,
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

"""Synthetic ELF files in an isolated stock-layout tree, never actual host libs."""
import hashlib
import json
import os
from pathlib import Path
import struct

import pytest

from scripts import rc6_cp311_provider_elf_observation as observer
from scripts.rc6_control_ci_wheel_acquisition import _elf_hash

DIR="usr/lib/x86_64-linux-gnu"
LOADER="ld-linux-x86-64.so.2"


def elf(soname, *, needed=None, definitions=(), unsupported=False, interpreter=False, extra_tags=()):
    needed=needed or {}
    raw=bytearray(8192)
    raw[:16]=bytes.fromhex("7f454c46020101")+bytes(9)
    struct.pack_into("<HHI",raw,16,3,62,1)
    struct.pack_into("<Q",raw,32,64)
    struct.pack_into("<HHH",raw,52,64,56,3 if interpreter else 2)
    strings=bytearray(1)
    offsets={}
    for name in [soname,*needed,*[v for versions in needed.values() for v in versions],*definitions]:
        if name not in offsets:
            offsets[name]=len(strings)
            strings.extend(name.encode()+b"\0")
    raw[0x600:0x600+len(strings)]=strings
    tags=[(5,0x1600),(10,len(strings)),(14,offsets[soname])]
    tags.extend((1,offsets[name]) for name in needed)
    groups=[(name,versions) for name,versions in needed.items() if versions]
    if groups:
        tags.extend(((0x6ffffffe,0x1800),(0x6fffffff,len(groups))))
    if definitions:
        tags.extend(((0x6ffffffc,0x1c00),(0x6ffffffd,len(definitions))))
    if unsupported:
        tags.append((0x7ffffffd,1))
    tags.extend(extra_tags)
    tags.append((0,0))
    struct.pack_into("<IIQQQQQQ",raw,64,1,4,0,0x1000,0,len(raw),len(raw),0x1000)
    struct.pack_into("<IIQQQQQQ",raw,120,2,4,0x200,0x1200,0,len(tags)*16,len(tags)*16,8)
    if interpreter:
        interp=(interpreter if isinstance(interpreter,str) else "/lib64/ld-linux-x86-64.so.2").encode()+b"\0"
        raw[0x500:0x500+len(interp)]=interp
        struct.pack_into("<IIQQQQQQ",raw,176,3,4,0x500,0x1500,0,len(interp),len(interp),1)
    for i,(tag,value) in enumerate(tags):
        struct.pack_into("<qQ",raw,0x200+i*16,tag,value)
    cursor=0x800
    index=2
    for i,(name,versions) in enumerate(groups):
        step=16+16*len(versions)
        struct.pack_into("<HHIII",raw,cursor,1,len(versions),offsets[name],16,step if i<len(groups)-1 else 0)
        for j,v in enumerate(versions):
            struct.pack_into("<IHHII",raw,cursor+16+j*16,_elf_hash(v.encode()),0,index,offsets[v],16 if j<len(versions)-1 else 0)
            index+=1
        cursor+=step
    cursor=0xc00
    for i,v in enumerate(definitions):
        struct.pack_into("<HHHHIII",raw,cursor,1,0,index+i,1,_elf_hash(v.encode()),20,28 if i<len(definitions)-1 else 0)
        struct.pack_into("<II",raw,cursor+20,offsets[v],0)
        cursor+=28
    return bytes(raw)


def union(requirements):
    value={"schema":"rc6.cp311-static-requirements-union-observation.v1","decision":"HOLD",
           "source_sha":"a"*40,"source_tree":"b"*40,"run_id":7,"run_attempt":1,
           "automatic_go":False,"release_authority":False,"payload_executed":False,
           "direct_requirement_union":requirements,"combined_external_direct_soname_count":len(requirements),
           "combined_distinct_version_requirements":sum(map(len,requirements.values()))}
    raw=json.dumps(value,sort_keys=True).encode()
    return raw,hashlib.sha256(raw).hexdigest()


@pytest.fixture
def fake(tmp_path):
    root=tmp_path/"target"
    library=root/DIR
    library.mkdir(parents=True)
    (root/"usr/lib64").mkdir()
    (root/"lib64").symlink_to("usr/lib64",target_is_directory=True)
    (root/"lib").symlink_to("usr/lib",target_is_directory=True)
    (root/"usr/lib64"/LOADER).symlink_to("/lib/x86_64-linux-gnu/"+LOADER)
    (library/LOADER).write_bytes(elf(LOADER,definitions=["GLIBC_2.3"]))
    (library/"libA.so.1.2").write_bytes(elf("libA.so.1",needed={"libB.so.1":["B_1"]},definitions=["A_1"]))
    (library/"libA.so.1").symlink_to("libA.so.1.2")
    (library/"libB.so.1").write_bytes(elf("libB.so.1",needed={"libA.so.1":["A_1"]},definitions=["B_1"]))
    return root


def observe(fake,requirements=None,**kw):
    raw,digest=union(requirements or {LOADER:["GLIBC_2.3"],"libA.so.1":["A_1"]})
    return observer.observe_providers(fake,raw,expected_union_sha256=digest,**kw)


def test_recursive_exact_alias_and_declarations_hold_not_release(fake):
    result=observe(fake)
    assert result["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert result["decision"]=="HOLD" and not result["automatic_go"] and not result["release_authority"]
    assert result["provider_resolution"]==result["transitive_closure"]==result["symbol_binding"]=="NO_VERIFICADO"
    assert result["provider_count"]==3 and result["direct_soname_count"]==2
    assert result["loader_alias"]["state"]=="OBSERVED_SAME_FILE"
    assert result["providers"]["libA.so.1"]["canonical_path"]=="/"+DIR+"/libA.so.1.2"
    assert result["providers"]["libA.so.1"]["sha256"]==hashlib.sha256((fake/DIR/"libA.so.1.2").read_bytes()).hexdigest()
    assert result["providers"]["libB.so.1"]["needed"]=={"libA.so.1":{"versions":["A_1"]}}
    assert result["providers"]["libB.so.1"]["defined_versions"]==["B_1"]


@pytest.mark.parametrize("defect",["missing","wrong-soname","wrong-version","dangling","loop","escape","wrong-machine","unsupported","interp","non-regular"])
def test_invalid_provider_is_never_complete(fake,defect):
    lib=fake/DIR
    a=lib/"libA.so.1"
    if defect=="missing": (lib/"libB.so.1").unlink()
    elif defect=="wrong-soname": (lib/"libB.so.1").write_bytes(elf("libC.so.1",definitions=["B_1"]))
    elif defect=="wrong-version": (lib/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["OTHER"]))
    elif defect in {"dangling","loop","escape"}:
        a.unlink()
        target={"dangling":"absent.so","loop":"libA.so.1","escape":"../../../outside.so"}[defect]
        a.symlink_to(target)
    elif defect=="wrong-machine":
        raw=bytearray((lib/"libB.so.1").read_bytes())
        struct.pack_into("<H",raw,18,183)
        (lib/"libB.so.1").write_bytes(raw)
    elif defect=="unsupported": (lib/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["B_1"],unsupported=True))
    elif defect=="interp": (lib/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["B_1"],interpreter=True))
    else:
        a.unlink(); os.mkfifo(a)
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE" and result["decision"]=="HOLD"
    assert result["provider_resolution"]=="NO_VERIFICADO" and result["holds"]


def test_loader_alias_must_match_exact_provider(fake):
    path=fake/"usr/lib64"/LOADER
    path.unlink()
    path.symlink_to("/"+DIR+"/libA.so.1.2")
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert result["loader_alias"]["state"]!="OBSERVED_SAME_FILE"


def test_provider_directory_symlink_not_trusted(fake):
    original=fake/DIR
    moved=fake/"usr/lib/alternate"
    original.rename(moved)
    original.symlink_to("alternate",target_is_directory=True)
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"


@pytest.mark.parametrize("bad",["../libX.so.1","/usr/lib/libX.so.1","","..","a/b"])
def test_invalid_requirements_paths_never_traverse(fake,bad):
    result=observe(fake,{LOADER:[],bad:[]})
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert result["provider_count"]==0


def test_wrong_union_pin_rejected_before_reads(fake,monkeypatch):
    raw,_=union({LOADER:[]})
    def no(*a,**kw): raise AssertionError("untrusted union must not reach path resolver")
    monkeypatch.setattr(observer,"_snapshot_file",no)
    result=observer.observe_providers(fake,raw,expected_union_sha256="0"*64)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE" and result["provider_count"]==0


def test_alias_change_during_parse_discards_positive_proofs(fake,monkeypatch):
    real=observer._static_wheel_elf
    changed=False
    def tamper(raw):
        nonlocal changed
        out=real(raw)
        if out["soname"]=="libA.so.1" and not changed:
            changed=True
            path=fake/DIR/"libA.so.1"
            path.unlink()
            (fake/DIR/"copy.so").write_bytes(raw)
            path.symlink_to("copy.so")
        return out
    monkeypatch.setattr(observer,"_static_wheel_elf",tamper)
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE" and result["provider_count"]==0


def test_no_follow_absolute_escape_outside_root(fake):
    outside=fake.parent/"outside.so"
    outside.write_bytes(elf("libA.so.1",definitions=["A_1"]))
    path=fake/DIR/"libA.so.1"
    path.unlink()
    path.symlink_to(str(outside))
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert "libA.so.1" not in result["providers"]


def test_exact_input_receipt_counts_and_duplicate_json_keys(fake):
    raw,digest=union({LOADER:[]})
    value=json.loads(raw); value["combined_distinct_version_requirements"]=5
    malformed=json.dumps(value).encode()
    result=observer.observe_providers(fake,malformed,expected_union_sha256=hashlib.sha256(malformed).hexdigest())
    assert result["provider_count"]==0
    duplicate=raw[:-1]+b',"schema":"rc6.cp311-static-requirements-union-observation.v1"}'
    result=observer.observe_providers(fake,duplicate,expected_union_sha256=hashlib.sha256(duplicate).hexdigest())
    assert result["provider_count"]==0


def test_nonleading_parent_component_never_lexically_collapsed(fake):
    path=fake/DIR/"libA.so.1"
    path.unlink()
    # The intermediate component might itself be a symlink. Reject instead
    # of claiming that foo/../x names the same file as x.
    path.symlink_to("foo/../libA.so.1.2")
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert "libA.so.1" not in result["providers"]


def test_relative_parent_loader_alias_is_anchored(fake):
    path=fake/"usr/lib64"/LOADER
    path.unlink()
    path.symlink_to("../lib/x86_64-linux-gnu/"+LOADER)
    result=observe(fake)
    assert result["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert result["loader_alias"]["state"]=="OBSERVED_SAME_FILE"


def test_same_inode_same_size_byte_change_discards_all(fake,monkeypatch):
    real=observer._static_wheel_elf
    def tamper(raw):
        out=real(raw)
        if out["soname"]=="libA.so.1":
            path=fake/DIR/"libA.so.1.2"
            initial=path.stat()
            changed=bytearray(raw)
            changed[-1]=1
            path.write_bytes(changed)
            os.utime(path,ns=(initial.st_atime_ns,initial.st_mtime_ns))
        return out
    monkeypatch.setattr(observer,"_static_wheel_elf",tamper)
    result=observe(fake)
    assert result["state"]=="NO_VERIFICADO" and result["provider_count"]==0
    assert result["holds"][0]["reason"]=="PROVIDER_IDENTITY_CHANGED"


def test_recursion_limit_discards_provisional_positive(fake,monkeypatch):
    monkeypatch.setattr(observer,"MAX_PROVIDERS",2)
    result=observe(fake)
    assert result["state"]=="NO_VERIFICADO" and result["provider_count"]==0
    assert result["holds"][0]["reason"]=="PROVIDER_GRAPH_BOUND"


def test_read_byte_budget_no_truncated_success(fake,monkeypatch):
    monkeypatch.setattr(observer,"MAX_TOTAL_BYTES",4096)
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert result["provider_count"]==0 and result["observed_byte_count"]==0
    assert any(h["reason"]=="PROVIDER_FILE_BYTE_BOUND" for h in result["holds"])


def test_malformed_version_chain_has_bounded_parser_diagnostic(fake):
    path=fake/DIR/"libB.so.1"
    binary=bytearray(path.read_bytes())
    struct.pack_into("<I",binary,0xc00+16,28) # final Verdef next must be zero
    path.write_bytes(binary)
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    hold=next(h for h in result["holds"] if h["reason"]=="PROVIDER_VERSION_TABLE_UNSUPPORTED")
    assert hold["parser_diagnostic"]=={"phase":"VERDEF","invariant":"FINAL_NEXT_NONZERO"}


def test_transitive_version_union_checked_after_later_dependency(fake):
    # libA is read before libB on lexical order, but B adds an unsatisfied
    # requirement on A. Checking only at first provider visit is wrong.
    (fake/DIR/"libB.so.1").write_bytes(elf("libB.so.1",needed={"libA.so.1":["A_2"]},definitions=["B_1"]))
    result=observe(fake)
    assert result["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert {"reason":"PROVIDER_VERSION_DECLARATION_MISSING","soname":"libA.so.1","version":"A_2"} in result["holds"]


def test_root_link_never_followed(fake):
    linked=fake.parent/"linked"
    linked.symlink_to(fake,target_is_directory=True)
    result=observe(linked)
    assert result["state"]=="NO_VERIFICADO" and result["provider_count"]==0


# CLI tests call only synthetic context/platform adapters and mock the
# provider reader; never inspect the actual system provider tree.
CLI_ENV={
    "GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_OS":"Linux","RUNNER_ARCH":"X64",
    "GITHUB_REPOSITORY":"mbalbo2023/Porota-trading","GITHUB_REPOSITORY_ID":"1338680554",
    "GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"push",
    "GITHUB_RUN_ATTEMPT":"1","GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":"123456",
    "ImageOS":"ubuntu26","ImageVersion":"20261214.36.1","LC_ALL":"C.UTF-8"
}
PIN="f2e769182d47e85f37e6676c9b08acc8796237783943996be52575f5abbc85e3"


@pytest.fixture
def cli(monkeypatch):
    from scripts import rc6_runner_resolute_observation as runner
    from types import SimpleNamespace
    monkeypatch.setattr(observer.os,"environ",dict(CLI_ENV))
    monkeypatch.setattr(observer.os,"getuid",lambda:1001)
    monkeypatch.setattr(observer.os,"geteuid",lambda:1001)
    monkeypatch.setattr(observer.os,"getgid",lambda:1001)
    monkeypatch.setattr(observer.os,"getegid",lambda:1001)
    monkeypatch.setattr(observer.os,"getgroups",lambda:[1001])
    monkeypatch.setattr(observer,"_sterile_python_flags",lambda:True,raising=False)
    monkeypatch.setattr(runner,"_system_python",lambda:{"state":"SYSTEM_PYTHON_OBSERVED_ONLY","version":"3.14.4"})
    monkeypatch.setattr(runner,"_fixed_file",lambda path:({"state":"FILESYSTEM_OBSERVED_ONLY"},
        b'ID=ubuntu\nVERSION_ID="26.04"\nVERSION_CODENAME=resolute\n'))
    monkeypatch.setattr(observer.os,"uname",lambda:SimpleNamespace(sysname="Linux",machine="x86_64"))
    # If the CLI invokes the real observation despite fixture gating, fail
    # immediately; tests explicitly install a fake reader only on positive case.
    def forbidden(*a,**kw):
        pytest.fail("real root inspection forbidden in local tests")
    monkeypatch.setattr(observer,"observe_providers",forbidden)
    return runner


def invoke(capsys,args=()):
    # pytest sets this marker after fixture setup; the real workflow uses env -i.
    observer.os.environ.pop("PYTEST_CURRENT_TEST",None)
    assert observer.main(args)==79
    stream=capsys.readouterr()
    assert stream.err==""
    evidence=json.loads(stream.out)
    assert len(stream.out.encode())<=2*1024*1024
    assert evidence["decision"]=="HOLD" and evidence["automatic_go"] is False and evidence["release_authority"] is False
    assert evidence["hosted_identity_verified"] is False and evidence["payload_executed"] is False
    return evidence


def test_cli_fixed_pinned_union_and_root_only_after_context(cli,monkeypatch,capsys):
    seen=[]
    def inspect(root,raw,*,expected_union_sha256,strict_root_owned):
        seen.append((root,hashlib.sha256(raw).hexdigest(),expected_union_sha256,strict_root_owned))
        union_value,requirements=observer._union(raw,PIN)
        assert len(requirements)==22 and sum(map(len,requirements.values()))==52
        assert union_value["run_id"]==52316761446
        return {**observer._base(),"state":"STATIC_DIRECTORY_OBSERVATION_COMPLETE","union_sha256":PIN,
                "stock_ownership_guard_required":True}
    monkeypatch.setattr(observer,"observe_providers",inspect)
    proof=invoke(capsys)
    assert seen==[(Path("/"),PIN,PIN,True)]
    assert proof["protected_main_context_gate_passed"] is True
    assert (proof["source_sha"],proof["run_id"],proof["run_attempt"])==("a"*40,123456,1)
    assert proof["runner_image"]["image_version"]=="20261214.36.1"
    assert proof["system_python"]["version"]=="3.14.4"


@pytest.mark.parametrize("change",[
    {"GITHUB_REF":"refs/heads/topic"},{"GITHUB_REF_PROTECTED":"false"},{"GITHUB_EVENT_NAME":"pull_request"},
    {"GITHUB_RUN_ATTEMPT":"2"},{"GITHUB_WORKFLOW_SHA":"b"*40},{"ImageOS":"ubuntu24"},
    {"ImageVersion":"20261214.36.2"},{"PYTHONPATH":"/private/path"},{"GITHUB_TOKEN":"SECRET"},
])
def test_cli_negative_context_does_not_read_union_or_provider(cli,monkeypatch,capsys,change):
    monkeypatch.setattr(observer.os,"environ",{**CLI_ENV,**change})
    monkeypatch.setattr(cli,"_fixed_file",lambda *a:pytest.fail("OS release reader on invalid context"))
    monkeypatch.setattr(observer,"_read_pinned_union",lambda:pytest.fail("union reader on invalid context"),raising=False)
    proof=invoke(capsys)
    assert proof["protected_main_context_gate_passed"] is False and proof["state"]=="NO_VERIFICADO"
    assert "SECRET" not in json.dumps(proof) and "/private/path" not in json.dumps(proof)


@pytest.mark.parametrize("defect",["root-user","root-group","supplementary-root","python","flags","os-release"])
def test_cli_bad_platform_does_not_read_union(cli,monkeypatch,capsys,defect):
    if defect=="root-user": monkeypatch.setattr(observer.os,"geteuid",lambda:0)
    elif defect=="root-group": monkeypatch.setattr(observer.os,"getegid",lambda:0)
    elif defect=="supplementary-root": monkeypatch.setattr(observer.os,"getgroups",lambda:[0,1001])
    elif defect=="python": monkeypatch.setattr(cli,"_system_python",lambda:{"state":"UNVERIFIED","version":None})
    elif defect=="flags": monkeypatch.setattr(observer,"_sterile_python_flags",lambda:False,raising=False)
    else: monkeypatch.setattr(cli,"_fixed_file",lambda path:({"state":"FILESYSTEM_OBSERVED_ONLY"},b"ID=debian\n"))
    monkeypatch.setattr(observer,"_read_pinned_union",lambda:pytest.fail("union reader on invalid platform"),raising=False)
    proof=invoke(capsys)
    assert proof["protected_main_context_gate_passed"] is False and proof["state"]=="NO_VERIFICADO"


@pytest.mark.parametrize("args",[("--root","/tmp/other"),("--union","/private/path"),("--help",),("arbitrary",)])
def test_cli_no_path_options_or_context_attempt(cli,monkeypatch,capsys,args):
    monkeypatch.setattr(observer,"_cli_context",lambda *a:pytest.fail("context attempted with arguments"),raising=False)
    monkeypatch.setattr(observer,"_read_pinned_union",lambda:pytest.fail("reader called with arguments"),raising=False)
    proof=invoke(capsys,args)
    assert proof["holds"]==[{"reason":"INVALID_ARGUMENTS"}]


def test_cli_wrong_pin_never_reads_providers(cli,monkeypatch,capsys):
    monkeypatch.setattr(observer,"_read_pinned_union",lambda:b"{}")
    proof=invoke(capsys)
    assert proof["state"]=="NO_VERIFICADO" and proof["protected_main_context_gate_passed"] is True
    assert "UNION" in proof["holds"][0]["reason"]


def test_cli_overlarge_proof_discarded_and_no_promotion(cli,monkeypatch,capsys):
    def inspect(*a,**kw):
        return {**observer._base(),"state":"STATIC_DIRECTORY_OBSERVATION_COMPLETE","union_sha256":PIN,
                "providers":{"large":"x"*(2*1024*1024)},"stock_ownership_guard_required":True}
    monkeypatch.setattr(observer,"observe_providers",inspect)
    proof=invoke(capsys)
    assert proof["state"]=="NO_VERIFICADO" and proof["provider_count"]==0
    assert proof["holds"]==[{"reason":"CLI_OUTPUT_BOUND"}]


def test_cli_redacts_unexpected_errors(cli,monkeypatch,capsys):
    def failed(*a,**kw):
        raise RuntimeError("PRIVATE_PATH_OR_SECRET")
    monkeypatch.setattr(observer,"observe_providers",failed)
    proof=invoke(capsys)
    assert proof["state"]=="NO_VERIFICADO" and "PRIVATE_PATH_OR_SECRET" not in json.dumps(proof)


@pytest.mark.parametrize("field,value",[("decision","GO"),("automatic_go",True),("release_authority",True),
                                       ("provider_resolution","VERIFIED"),("payload_executed",True),
                                       ("union_sha256","f"*64)])
def test_cli_rejects_any_result_promotion(cli,monkeypatch,capsys,field,value):
    mock={**observer._base(),"state":"STATIC_DIRECTORY_OBSERVATION_COMPLETE","union_sha256":PIN,
          "stock_ownership_guard_required":True}
    mock[field]=value
    monkeypatch.setattr(observer,"observe_providers",lambda *a,**kw:mock)
    proof=invoke(capsys)
    assert proof["state"]=="NO_VERIFICADO" and proof["holds"]==[{"reason":"CLI_STATIC_OBSERVATION_UNVERIFIED"}]


@pytest.mark.parametrize("defect",["file-link","dir-link","same-size-drift"])
def test_fixed_union_reader_rejects_noncanonical_or_changed_bytes(tmp_path,monkeypatch,defect):
    canonical=Path(observer.__file__).absolute().parents[1].joinpath(*observer.PINNED_UNION_PATH)
    raw=canonical.read_bytes()
    root=tmp_path/"checkout"
    location=root.joinpath(*observer.PINNED_UNION_PATH)
    location.parent.mkdir(parents=True)
    if defect=="file-link":
        other=root/"other.json"
        other.write_bytes(raw)
        location.symlink_to(other)
    elif defect=="dir-link":
        other=root/"other"
        location.parent.rename(other)
        (other/location.name).write_bytes(raw)
        location.parent.symlink_to(other,target_is_directory=True)
    else:
        location.write_bytes(bytes([raw[0]^1])+raw[1:])
    monkeypatch.setattr(observer,"__file__",str(root/"scripts"/"rc6_cp311_provider_elf_observation.py"))
    with pytest.raises((observer.ProviderHold,OSError)):
        observer._read_pinned_union()


# Model a root-owned stock tree without chown, privilege, or real provider
# tree access. Only temporary fixture inodes are affected by this stat adapter.
@pytest.fixture
def stock(fake,monkeypatch):
    known={}
    for path in [fake,*fake.rglob("*")]:
        st=path.lstat()
        known[(st.st_dev,st.st_ino)]={"st_uid":0,"st_gid":0}
    real_stat,real_fstat=os.stat,os.fstat
    class Metadata:
        def __init__(self,actual,overrides):
            self.actual=actual
            self.overrides=dict(overrides)
        def __getattr__(self,name):
            return self.overrides.get(name,getattr(self.actual,name))
    def wrapped(st):
        overrides=known.get((st.st_dev,st.st_ino))
        return Metadata(st,overrides) if overrides is not None else st
    monkeypatch.setattr(observer.os,"stat",lambda *a,**kw:wrapped(real_stat(*a,**kw)))
    monkeypatch.setattr(observer.os,"fstat",lambda *a,**kw:wrapped(real_fstat(*a,**kw)))
    def change(path,**kw):
        info=real_stat(path,follow_symlinks=False)
        known.setdefault((info.st_dev,info.st_ino),{"st_uid":0,"st_gid":0}).update(kw)
    return fake,change


def test_strict_stock_ownership_success_and_fixture_scope(stock):
    root,_=stock
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert proof["stock_ownership_guard_required"] is True and proof["decision"]=="HOLD"
    fixture_proof=observe(root)
    assert fixture_proof["stock_ownership_guard_required"] is False and not fixture_proof["release_authority"]


@pytest.mark.parametrize("target,change",[
    ("root",{"st_uid":1001}),("directory",{"st_uid":1001}),
    ("directory",{"st_mode":0o40775}),("directory",{"st_mode":0o42755}),
    ("file",{"st_uid":1001}),("file",{"st_mode":0o100664}),("file",{"st_mode":0o104644}),
])
def test_strict_bad_owner_or_mode_rejected_before_open(stock,monkeypatch,target,change):
    root,alter=stock
    path={"root":root,"directory":root/DIR,"file":root/DIR/"libA.so.1.2"}[target]
    alter(path,**change)
    real_open=os.open
    def checked_open(name,*a,**kw):
        if target=="root":
            assert Path(name)!=root,"unsafe root opened"
        else:
            assert name!=path.name,"unsafe directory or regular file opened"
        return real_open(name,*a,**kw)
    monkeypatch.setattr(observer.os,"open",checked_open)
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE" and proof["holds"]
    assert "libA.so.1" not in proof["providers"]


def test_strict_nonroot_symlink_rejected_before_readlink(stock,monkeypatch):
    root,alter=stock
    alter(root/DIR/"libA.so.1",st_uid=1001)
    real=os.readlink
    def checked(name,*a,**kw):
        assert name!="libA.so.1","unowned symlink followed"
        return real(name,*a,**kw)
    monkeypatch.setattr(observer.os,"readlink",checked)
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert "libA.so.1" not in proof["providers"]


def test_strict_symlink_mode_ignored_and_gid_drift_invalidates(stock,monkeypatch):
    root,alter=stock
    # Stock symlinks report 0777; this is not a writable regular file.
    alter(root/DIR/"libA.so.1",st_mode=0o120777)
    assert observe(root,strict_root_owned=True)["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    real=observer._static_wheel_elf
    def tamper(raw):
        out=real(raw)
        if out["soname"]=="libA.so.1":
            alter(root/DIR/"libA.so.1.2",st_gid=1001)
        return out
    monkeypatch.setattr(observer,"_static_wheel_elf",tamper)
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]=="NO_VERIFICADO" and proof["provider_count"]==0
    assert proof["holds"][0]["reason"]=="PROVIDER_IDENTITY_CHANGED"


def test_strict_owner_race_between_stat_open_and_fstat_discards_cut(stock,monkeypatch):
    root,alter=stock
    real_open=os.open
    def changed_open(name,*a,**kw):
        fd=real_open(name,*a,**kw)
        if name=="libA.so.1.2":
            alter(root/DIR/"libA.so.1.2",st_uid=1001)
        return fd
    monkeypatch.setattr(observer.os,"open",changed_open)
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]=="NO_VERIFICADO" and proof["provider_count"]==0


def test_strict_root_owned_hardlinks_not_rejected(stock):
    root,_=stock
    (root/DIR/"libA-hardlink").hardlink_to(root/DIR/"libA.so.1.2")
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE"


def test_cli_cannot_accept_synthetic_ownership_guard_result(cli,monkeypatch,capsys):
    mock={**observer._base(),"state":"STATIC_DIRECTORY_OBSERVATION_COMPLETE","union_sha256":PIN,
          "stock_ownership_guard_required":False}
    monkeypatch.setattr(observer,"observe_providers",lambda *a,**kw:mock)
    proof=invoke(capsys)
    assert proof["state"]=="NO_VERIFICADO" and proof["holds"]==[{"reason":"CLI_STATIC_OBSERVATION_UNVERIFIED"}]


def test_strict_root_owned_special_file_still_rejected_before_open(stock,monkeypatch):
    root,alter=stock
    path=root/DIR/"libA.so.1.2"
    path.unlink()
    os.mkfifo(path)
    alter(path,st_uid=0,st_gid=0)
    real_open=os.open
    def reject_open(name,*a,**kw):
        assert name!="libA.so.1.2","root-owned FIFO must never be opened"
        return real_open(name,*a,**kw)
    monkeypatch.setattr(observer.os,"open",reject_open)
    proof=observe(root,strict_root_owned=True)
    assert proof["state"]!="STATIC_DIRECTORY_OBSERVATION_COMPLETE"
    assert "libA.so.1" not in proof["providers"]
    assert any(h.get("reason")=="PROVIDER_CANONICAL_FILE_UNVERIFIED" for h in proof["holds"])


def test_strict_policy_requires_literal_boolean(fake):
    proof=observe(fake,strict_root_owned=1)
    assert proof["state"]=="NO_VERIFICADO" and proof["provider_count"]==0


def test_provider_raw_feature_observation_keeps_wheel_holds(fake):
    # Deliberately synthetic numbers, not inferred from any stock runner.
    tags=((30,0x8000000000000002),(0x6ffffffb,0x8000000000000000),
          (0x70000000,0x2222),(0x70000001,0x3333),(0x70000003,0x4444))
    raw=elf("libB.so.1",definitions=["B_1"],interpreter=True,extra_tags=tags)
    (fake/DIR/"libB.so.1").write_bytes(raw)
    wheel=observer._static_wheel_elf(raw)
    receipt=observe(fake)
    provider=receipt["providers"]["libB.so.1"]
    proof=provider["loader_tag_observation"]
    assert proof=={
        "state":"OBSERVED_RAW_VALUES_ONLY","provider_sha256":hashlib.sha256(raw).hexdigest(),
        "pt_interp":"EXPECTED_FIXED_ALIAS",
        "dynamic_value_hex":{
            "DT_FLAGS":"0x8000000000000002","DT_FLAGS_1":"0x8000000000000000",
            "DT_0x70000000":"0x0000000000002222","DT_0x70000001":"0x0000000000003333",
            "DT_0x70000003":"0x0000000000004444"},
        "loader_feature_compatibility":"NO_VERIFICADO"}
    assert provider["sha256"]==proof["provider_sha256"]
    assert set(provider["unsupported_loader_features"])==set(wheel["unsupported_loader_features"])=={
        "DT_0x70000000","DT_0x70000001","DT_0x70000003","DT_FLAGS_UNSUPPORTED",
        "DT_FLAGS_1_UNSUPPORTED","WHEEL_INTERPRETER_OR_EXECUTABLE"}
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL"
    assert {"reason":"PROVIDER_LOADER_FEATURE_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]
    assert receipt["decision"]=="HOLD" and receipt["provider_resolution"]==receipt["transitive_closure"]==receipt["symbol_binding"]=="NO_VERIFICADO"
    assert not receipt["physical_custody_certified"] and not receipt["release_authority"]


def test_provider_raw_tag_zero_is_distinct_from_absence(fake):
    (fake/DIR/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["B_1"],extra_tags=((30,0),)))
    receipt=observe(fake)
    proof=receipt["providers"]["libB.so.1"]["loader_tag_observation"]
    assert proof["dynamic_value_hex"]=={"DT_FLAGS":"0x0000000000000000","DT_FLAGS_1":None,
        "DT_0x70000000":None,"DT_0x70000001":None,"DT_0x70000003":None}
    assert proof["pt_interp"]=="ABSENT" and proof["loader_feature_compatibility"]=="NO_VERIFICADO"
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_COMPLETE" and receipt["decision"]=="HOLD"


@pytest.mark.parametrize("tag",[0x70000000,0x70000001,0x70000003])
def test_provider_duplicate_processor_tag_never_reports_a_raw_value(fake,tag):
    (fake/DIR/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["B_1"],extra_tags=((tag,1),(tag,2))))
    receipt=observe(fake)
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL" and receipt["decision"]=="HOLD"
    assert receipt["providers"]["libB.so.1"]["loader_tag_observation"]=={
        "state":"NO_VERIFICADO","loader_feature_compatibility":"NO_VERIFICADO"}
    assert {"reason":"PROVIDER_RAW_LOADER_TAG_DUPLICATE","soname":"libB.so.1"} in receipt["holds"]
    assert {"reason":"PROVIDER_LOADER_FEATURE_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]


@pytest.mark.parametrize("tag",[30,0x6ffffffb])
def test_duplicate_flags_still_rejected_by_strict_wheel_parser(fake,tag):
    (fake/DIR/"libB.so.1").write_bytes(elf("libB.so.1",definitions=["B_1"],extra_tags=((tag,0),(tag,0))))
    receipt=observe(fake)
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL"
    assert "libB.so.1" not in receipt["providers"]
    assert {"reason":"PROVIDER_ELF_PARSER_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]


def test_other_interpreter_is_not_disclosed_or_accepted(fake):
    raw=elf("libB.so.1",definitions=["B_1"],interpreter="/PRIVATE_INTERPRETER_UNKNOWN")
    (fake/DIR/"libB.so.1").write_bytes(raw)
    receipt=observe(fake)
    proof=receipt["providers"]["libB.so.1"]["loader_tag_observation"]
    assert proof["pt_interp"]=="OTHER_ABSOLUTE_PATH"
    assert "PRIVATE_INTERPRETER_UNKNOWN" not in json.dumps(receipt)
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL" and receipt["decision"]=="HOLD"
    assert {"reason":"PROVIDER_LOADER_FEATURE_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]


def test_provider_raw_diagnostic_same_snapshot_drift_discards_all(fake,monkeypatch):
    path=fake/DIR/"libB.so.1"
    real=observer._provider_loader_tags
    def tamper(raw,elf):
        out=real(raw,elf)
        if elf["soname"]=="libB.so.1":
            assert out["provider_sha256"]==hashlib.sha256(raw).hexdigest()
            mutated=bytearray(raw);mutated[-1]=1
            path.write_bytes(mutated)
        return out
    monkeypatch.setattr(observer,"_provider_loader_tags",tamper)
    receipt=observe(fake)
    assert receipt["state"]=="NO_VERIFICADO" and receipt["provider_count"]==0 and receipt["providers"]=={}
    assert receipt["holds"]==[{"reason":"PROVIDER_IDENTITY_CHANGED"}]


def plt_elf(*, address=0x3100, size=0x3b0, entry=0x10, flags=5, filesz=0x1000,
            memsz=0x1000, partial=False, overlap=False, duplicate=False):
    """A synthetic separate executable PT_LOAD, not a stock libc image."""
    tags=[(0x70000000,address),(0x70000001,size)]
    if not partial:
        tags.append((0x70000003,entry))
    if duplicate:
        tags.append((0x70000000,address))
    raw=bytearray(elf("libB.so.1",definitions=["B_1"],extra_tags=tuple(tags)))
    # Retain all dynamic/string/version structures in the first nonexec load.
    struct.pack_into("<IIQQQQQQ",raw,64,1,4,0,0x1000,0,0x1000,0x1000,0x1000)
    struct.pack_into("<H",raw,56,4 if overlap else 3)
    struct.pack_into("<IIQQQQQQ",raw,176,1,flags,0x1000,0x3000,0,filesz,memsz,0x1000)
    if overlap:
        # Distinct BSS-only segment partially intersects PLT coordinates;
        # a complete mapping beside it is not unique.
        struct.pack_into("<IIQQQQQQ",raw,232,1,4,0,0x3120,0,0,0x10,1)
    return bytes(raw)


@pytest.mark.parametrize("size,entries",[(0x3b0,59),(0xb0,11)])
def test_provider_plt_exact_unique_exec_file_mapping_is_diagnostic_only(fake,size,entries):
    raw=plt_elf(size=size)
    (fake/DIR/"libB.so.1").write_bytes(raw)
    receipt=observe(fake)
    provider=receipt["providers"]["libB.so.1"]
    diagnostic=provider["plt_coordinate_observation"]
    assert diagnostic=={
        "state":"OBSERVED_FILE_BACKED_EXECUTABLE_COORDINATES_ONLY",
        "provider_sha256":hashlib.sha256(raw).hexdigest(),
        "file_offset_hex":"0x0000000000001100",
        "region_sha256":hashlib.sha256(raw[0x1100:0x1100+size]).hexdigest(),
        "declared_entry_count":entries,
        "loader_feature_compatibility":"NO_VERIFICADO",
        "plt_contents_semantics":"NO_VERIFICADO",
        "relocation_binding":"NO_VERIFICADO"}
    assert provider["loader_tag_observation"]["dynamic_value_hex"]["DT_0x70000001"]==f"0x{size:016x}"
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL" and receipt["decision"]=="HOLD"
    assert {"reason":"PROVIDER_LOADER_FEATURE_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]
    assert receipt["provider_resolution"]==receipt["transitive_closure"]==receipt["symbol_binding"]=="NO_VERIFICADO"
    assert not receipt["provider_loaded"] and not receipt["physical_custody_certified"] and not receipt["release_authority"]


@pytest.mark.parametrize("kw,reason",[
    ({"partial":True},"PROVIDER_PLT_TAG_SET_UNVERIFIED"),
    ({"size":0},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"address":0},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"entry":8},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"entry":24,"size":72,"address":0x3120},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"size":8},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"size":49},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"address":0x3101},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"address":2**64-16,"size":32},"PROVIDER_PLT_GEOMETRY_UNVERIFIED"),
    ({"address":0x3ff0,"size":32},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
    ({"address":0x5000},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
    ({"address":0x1800},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
    ({"flags":4},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
    ({"filesz":0x100},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
    ({"overlap":True},"PROVIDER_PLT_MAPPING_UNVERIFIED"),
])
def test_provider_plt_malformed_or_ambiguous_coordinates_never_get_mapping_proof(fake,kw,reason):
    raw=plt_elf(**kw)
    (fake/DIR/"libB.so.1").write_bytes(raw)
    receipt=observe(fake)
    provider=receipt["providers"]["libB.so.1"]
    assert provider["loader_tag_observation"]["state"]=="OBSERVED_RAW_VALUES_ONLY"
    proof=provider["plt_coordinate_observation"]
    assert proof=={"state":"NO_VERIFICADO","loader_feature_compatibility":"NO_VERIFICADO",
                   "plt_contents_semantics":"NO_VERIFICADO","relocation_binding":"NO_VERIFICADO"}
    assert receipt["state"]=="STATIC_DIRECTORY_OBSERVATION_PARTIAL" and receipt["decision"]=="HOLD"
    assert {"reason":reason,"soname":"libB.so.1"} in receipt["holds"]
    assert {"reason":"PROVIDER_LOADER_FEATURE_UNSUPPORTED","soname":"libB.so.1"} in receipt["holds"]


def test_provider_plt_absence_is_not_mapping_or_compatibility(fake):
    receipt=observe(fake)
    proof=receipt["providers"]["libB.so.1"]["plt_coordinate_observation"]
    assert proof["state"]=="OBSERVED_ALL_THREE_TAGS_ABSENT"
    assert proof["loader_feature_compatibility"]=="NO_VERIFICADO"
    assert "region_sha256" not in proof and receipt["decision"]=="HOLD"


def test_provider_plt_duplicate_raw_tag_never_gets_absent_or_mapping_result(fake):
    (fake/DIR/"libB.so.1").write_bytes(plt_elf(duplicate=True))
    receipt=observe(fake)
    assert receipt["providers"]["libB.so.1"]["plt_coordinate_observation"]["state"]=="NO_VERIFICADO"
    assert {"reason":"PROVIDER_RAW_LOADER_TAG_DUPLICATE","soname":"libB.so.1"} in receipt["holds"]


def test_provider_plt_mapping_same_snapshot_drift_discards_all(fake,monkeypatch):
    path=fake/DIR/"libB.so.1"
    path.write_bytes(plt_elf())
    real=observer._provider_plt_coordinates
    def tamper(raw,elf,tags):
        out=real(raw,elf,tags)
        if elf["soname"]=="libB.so.1":
            assert out["state"]=="OBSERVED_FILE_BACKED_EXECUTABLE_COORDINATES_ONLY"
            changed=bytearray(raw);changed[0x1100]=1
            path.write_bytes(changed)
        return out
    monkeypatch.setattr(observer,"_provider_plt_coordinates",tamper)
    receipt=observe(fake)
    assert receipt["state"]=="NO_VERIFICADO" and receipt["provider_count"]==0
    assert receipt["holds"]==[{"reason":"PROVIDER_IDENTITY_CHANGED"}]


def test_provider_plt_declared_range_cannot_overlap_dynamic_metadata_even_if_exec(fake):
    raw=bytearray(plt_elf(address=0x1200,size=0x40))
    # Give first load PF_X as well, so mapping alone would succeed, but the
    # declaration collides with the independently validated PT_DYNAMIC table.
    struct.pack_into("<I",raw,68,5)
    (fake/DIR/"libB.so.1").write_bytes(raw)
    receipt=observe(fake)
    assert receipt["providers"]["libB.so.1"]["plt_coordinate_observation"]["state"]=="NO_VERIFICADO"
    assert {"reason":"PROVIDER_PLT_MAPPING_UNVERIFIED","soname":"libB.so.1"} in receipt["holds"]


def test_provider_plt_never_trusts_conflicting_previous_diagnostic_value(fake,monkeypatch):
    raw=plt_elf()
    (fake/DIR/"libB.so.1").write_bytes(raw)
    real=observer._provider_loader_tags
    def corrupt(raw,elf):
        out=real(raw,elf)
        if elf["soname"]=="libB.so.1":
            out["dynamic_value_hex"]["DT_0x70000000"]="0x0000000000003110"
        return out
    monkeypatch.setattr(observer,"_provider_loader_tags",corrupt)
    receipt=observe(fake)
    assert receipt["providers"]["libB.so.1"]["plt_coordinate_observation"]["state"]=="NO_VERIFICADO"
    assert {"reason":"PROVIDER_PLT_COORDINATE_PIN_UNVERIFIED","soname":"libB.so.1"} in receipt["holds"]
    assert receipt["decision"]=="HOLD"

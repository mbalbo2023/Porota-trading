"""Held signed Resolute package/member census; no installation or namespace.

Fixed timestamp follows the latest independent publication (USN-9444-1,
2026-12-02); actual signed membership must still be observed. APT's original
signature/date checks use the independently pinned keyring, never the
runner keyring. Only fixed regular data.tar members are read, not extracted
to the filesystem or run. Prior runner hashes are observations, not approval.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import select
import signal
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

from scripts import rc6_hosted_toolchain_measurement as measurement
from scripts import rc6_runner_resolute_observation as capability

SCHEMA="rc6.resolute-signed-toolchain-observation.v1"
SNAPSHOT_ID="20261204T000000Z"
SNAPSHOT_URL="https://snapshot.ubuntu.com/ubuntu/"+SNAPSHOT_ID
POCKETS=("resolute-updates","resolute-security")
# Official publication sources independent of the earlier runner receipt.
PINS={
    "apparmor":{"version":"5.0.2-0ubuntu1~26.04.1","pocket":"resolute-updates",
        "filename":"pool/main/a/apparmor/apparmor_5.0.2-0ubuntu1~26.04.1_amd64.deb",
        "published_size":379516,"published_sha256":"8621170a44534ef32ab4f7e26a5cacabb2077a5a95bcb5236c0652f118032820",
        "published_url":"https://packages.ubuntu.com/fi/resolute-updates/amd64/apparmor/download"},
    "bubblewrap":{"version":"0.11.1-1ubuntu0.3","pocket":"resolute-security",
        "filename":"pool/main/b/bubblewrap/bubblewrap_0.11.1-1ubuntu0.3_amd64.deb",
        "published_size":51032,"published_sha256":"d3a6c1b6b0e0474eaed6dbd055c0d601fd875af153976a0dc4aae75f4ea10868",
        "published_url":"https://packages.ubuntu.com/resolute/amd64/bubblewrap/download"},
    "python3.14-minimal":{"version":"3.14.4-1ubuntu0.2","pocket":"resolute-security",
        "filename":"pool/main/p/python3.14/python3.14-minimal_3.14.4-1ubuntu0.2_amd64.deb",
        "published_size":2579044,"published_sha256":"0a7ea8a52834f9b3de0f11758924f80f7a6ebcbb4b02a55ba4f457503569f55f",
        "published_url":"https://packages.ubuntu.com/resolute/amd64/python3.14-minimal/download"},
    "util-linux":{"version":"2.41.3-3ubuntu2.4","pocket":"resolute-security",
        "filename":"pool/main/u/util-linux/util-linux_2.41.3-3ubuntu2.4_amd64.deb",
        "published_size":None,"published_sha256":None,
        "published_url":"https://ubuntu.com/security/notices/USN-9444-1"},
}
PRIOR={"run_id":52237948796,"artifact_id":18026646839,"image_version":"20261214.36.1",
       "zip_sha256":"bc598b6f85a8c7e494a4d775585e940858acaa9124589406653c65aeb809a56b",
       "receipt_sha256":"64eb3626cf3840cdf7787a869b55b83e912b436b4c2e76903c837d97c312056f"}
MEMBERS={
    "apparmor":{"/etc/apparmor.d/bwrap-userns-restrict":{"mode":"0644","size":3028,
        "sha256":"d61facde27707b9c47ffe47921b7273e788784484cb5530eb819e6daac1f1990"}},
    "bubblewrap":{"/usr/bin/bwrap":{"mode":"0755","size":80424,
        "sha256":"a85b0ff8664c52ab923e0daf7e20cbc394272cd3831cc492ab144105d8091361"}},
    "python3.14-minimal":{"/usr/bin/python3.14":{"mode":"0755","size":7468968,
        "sha256":"be9a2a5eada8c89c1c399fdfb8397179e877c20d8db0739c802f726d4d0e69fd"}},
    "util-linux":{"/usr/bin/setpriv":{"mode":"0755","size":47576,
        "sha256":"7c38c9cb41cb70e03347c8eba5ed61e5faf827bded38ca6cd8bf9c2236949d5d"},
        "/usr/bin/unshare":{"mode":"0755","size":47800,
        "sha256":"194f09dea4d231f6a30b9b50ec486f3e7ad50cc64525cac22f01050ed7255061"}},
}
MAX_DATA_TAR=32*1024*1024
MAX_MEMBERS=20000
MAX_RECEIPT=32*1024
MAX_MEMBER=16*1024*1024
# The differential is purposely a small ELF64 little-endian x86-64 census,
# not a loader/emulator or an executable/policy admission check.
MAX_ELF_PROGRAMS=128
MAX_ELF_SECTIONS=256
MAX_ELF_NAME_TABLE=64*1024
MAX_ELF_NAME=128
MAX_ELF_SEGMENT_HASH_BYTES=4*MAX_MEMBER
FIXED_ELF_SECTIONS=frozenset({".note.gnu.build-id",".text",".rodata",".data",".dynamic",".dynsym",".dynstr"})
# Only fixed internal reason labels; subprocess output and arbitrary errors
# never appear in a receipt.
SAFE_REASONS=frozenset("HOSTED_TOOLCHAIN_"+code for code in (
    "COMMAND_FAILED","COMMAND_TIMEOUT","COMMAND_OUTPUT_BOUND","METADATA_BOUND","METADATA_DUPLICATE_FIELD",
    "METADATA_FIELDS","METADATA_MISSING","METADATA_INVALID","METADATA_CONFLICT","SNAPSHOT_EXACT_VERSION_MISSING",
    "SNAPSHOT_PACKAGE_PATH","SNAPSHOT_PUBLISHED_PIN_MISMATCH","SNAPSHOT_RELEASE_DRIFT","SNAPSHOT_RELEASE_SHAPE",
    "SNAPSHOT_RELEASE_IDENTITY","SNAPSHOT_RELEASE_DATE","DOWNLOADED_DEB","ARCHIVE_DIGEST","DEB_IDENTITY",
    "DATA_TAR_TIMEOUT","DATA_TAR_BOUND","DATA_TAR_UNAVAILABLE","DATA_TAR_MEMBER_BOUND","DATA_TAR_MEMBER_IDENTITY",
    "DATA_TAR_MEMBER_READ","DATA_TAR_MEMBER_SET","ARCHIVE_DRIFT","PRIOR_MEMBER_MISMATCH","ANCHOR_MEMBER_DRIFT",
))


def _reason(error):
    code=str(error) if isinstance(error,measurement.MeasurementHold) else ""
    return code if code in SAFE_REASONS else "OBSERVATION_UNAVAILABLE"


def _base():
    return {"schema":SCHEMA,"state":"BLOQUEADO","snapshot_id":SNAPSHOT_ID,"prior_observation":dict(PRIOR),
        "all_signed_catalog_records_observed":False,"all_signed_package_bytes_match":False,
        "all_prior_member_bytes_match":False,"loaded_policy_byte_identity":"NO_VERIFICADO",
        "loaded_enforcing_transition":"NO_VERIFICADO","namespace_capability":"NO_VERIFICADO",
        "runner_custody":"NO_VERIFICADO","namespace_execution_attempted":False,
        "installation_performed":False,"runtime_verified":False,"release_authority":False,"automatic_go":False}


def checked_context(env):
    measurement.require(not set(env)-capability.ENV_KEYS and os.geteuid()!=0
        and env.get("ImageOS")=="ubuntu26"
        and re.fullmatch(r"[0-9]{8}\.[0-9]{1,5}\.[0-9]{1,5}",env.get("ImageVersion","")) is not None,"CONTEXT")
    return measurement.context(env)


def _catalog(raw,name,pin,row):
    records=measurement._records(raw,measurement.METADATA_KEYS,allow_empty=True)
    row["catalog_record_count"]=len(records)
    for record in records:
        measurement._metadata_identity(record,name,record["Version"])
    exact=[record for record in records if record["Version"]==pin["version"]]
    measurement.require(bool(exact),"SNAPSHOT_EXACT_VERSION_MISSING")
    digest,size=measurement._exact_record(exact,name,pin["version"])
    measurement.require(exact[0]["Filename"]==pin["filename"],"SNAPSHOT_PACKAGE_PATH")
    row["signed_catalog"]={"filename":pin["filename"],"sha256":digest,"size":size}
    if pin["published_sha256"] is not None:
        row["published_digest_state"]="MATCH" if (digest,size)==(pin["published_sha256"],pin["published_size"]) else "MISMATCH"
        measurement.require(row["published_digest_state"]=="MATCH","SNAPSHOT_PUBLISHED_PIN_MISMATCH")
    return digest,size


def _bounded_data_tar(deb,*,cwd,env,timeout):
    """Stream a trusted dpkg-deb data.tar reader with hard wall/byte limits."""
    proc=subprocess.Popen(["/usr/bin/dpkg-deb","--fsys-tarfile",str(deb)],cwd=cwd,env=env,
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True,close_fds=True)
    deadline=time.monotonic()+timeout
    data=bytearray()
    try:
        while True:
            remaining=deadline-time.monotonic()
            measurement.require(remaining>0,"DATA_TAR_TIMEOUT")
            ready,_,_=select.select([proc.stdout],[],[],remaining)
            measurement.require(bool(ready),"DATA_TAR_TIMEOUT")
            block=os.read(proc.stdout.fileno(),65536)
            if not block:
                break
            measurement.require(len(data)+len(block)<=MAX_DATA_TAR,"DATA_TAR_BOUND")
            data.extend(block)
        measurement.require(proc.wait(timeout=max(0,deadline-time.monotonic()))==0,"DATA_TAR_UNAVAILABLE")
        measurement.require(bool(data),"DATA_TAR_UNAVAILABLE")
        return bytes(data)
    except BaseException:
        try:
            os.killpg(proc.pid,signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=10)
        raise
    finally:
        proc.stdout.close()


def _elf_require(ok):
    measurement.require(ok,"ELF_STATIC_SHAPE")


def _elf_digest(value):
    return hashlib.sha256(json.dumps(value,separators=(",",":"),ensure_ascii=True).encode("ascii")).hexdigest()


def _static_tool_elf(raw):
    """Fixed-header static digest census. No loader, raw output or trust claim.

    Unsupported or ambiguous shapes remain HOLD. Program segments may overlap
    by design; total hashed bytes are bounded independently. Names and ELF
    metadata contribute to aggregates; only fixed section names, hashes and the
    GNU Build-ID leave this function. These are byte observations, not signatures.
    """
    _elf_require(type(raw) is bytes and 64<=len(raw)<=MAX_MEMBER)
    ident,kind,machine,version,_entry,phoff,shoff,_flags,ehsize,phsize,phnum,shsize,shnum,shstr=struct.unpack_from("<16sHHIQQQIHHHHHH",raw)
    _elf_require(ident[:7]==b"\x7fELF\x02\x01\x01" and kind in (2,3) and machine==62 and version==1
        and ehsize==64 and phsize==56 and shsize==64 and 1<=phnum<=MAX_ELF_PROGRAMS
        and 2<=shnum<=MAX_ELF_SECTIONS and 1<=shstr<shnum
        and 64<=phoff<=len(raw)-phnum*phsize and 64<=shoff<=len(raw)-shnum*shsize
        and (phoff+phnum*phsize<=shoff or shoff+shnum*shsize<=phoff))
    programs=[];program_payload=[];load_payload=[];load_layout=[];budget=0
    for index in range(phnum):
        row=struct.unpack_from("<IIQQQQQQ",raw,phoff+index*phsize)
        ptype,flags,offset,vaddr,_paddr,filesz,memsz,align=row
        _elf_require(offset<=len(raw) and filesz<=len(raw)-offset)
        budget+=filesz
        _elf_require(budget<=MAX_ELF_SEGMENT_HASH_BYTES)
        payload=(ptype,flags,filesz,hashlib.sha256(raw[offset:offset+filesz]).hexdigest())
        programs.append(row);program_payload.append(payload)
        if ptype==1:  # PT_LOAD only; data may differ despite equal Build-ID.
            _elf_require(filesz<=memsz and (align in (0,1) or (align&(align-1)==0 and offset%align==vaddr%align)))
            load_payload.append(payload);load_layout.append(row)
    _elf_require(bool(load_layout) and any(p[2]>0 for p in load_payload))
    sections=[struct.unpack_from("<IIQQQQIIQQ",raw,shoff+i*shsize) for i in range(shnum)]
    _elf_require(not any(sections[0]))
    _,strtype,_,_,nameoff,namesize,_,_,_,_=sections[shstr]
    _elf_require(strtype==3 and 0<namesize<=MAX_ELF_NAME_TABLE and nameoff<=len(raw)-namesize)
    names=raw[nameoff:nameoff+namesize]
    _elf_require(names[0]==names[-1]==0)
    seen=set();intervals=[];section_payload=[];section_layout=[];fixed={};build_id=None;section_budget=0
    for row in sections[1:]:
        nameindex,stype,flags,addr,offset,size,_,_,_,_=row
        _elf_require(0<nameindex<len(names))
        end=names.find(b"\0",nameindex,min(len(names),nameindex+MAX_ELF_NAME+1))
        _elf_require(end>nameindex)
        name=names[nameindex:end]
        _elf_require(all(33<=c<=126 for c in name) and name not in seen)
        seen.add(name);name_sha=hashlib.sha256(name).hexdigest()
        section_layout.append((name_sha,*row[1:]))
        _elf_require(offset<=len(raw))
        if stype==8:  # SHT_NOBITS has no file bytes; never hash synthetic zeros.
            section_payload.append((name_sha,stype,size,None));continue
        _elf_require(size<=len(raw)-offset)
        section_budget+=size
        _elf_require(section_budget<=len(raw))
        if size:
            end=offset+size
            _elf_require(64<=offset and (end<=phoff or offset>=phoff+phnum*phsize)
                and (end<=shoff or offset>=shoff+shnum*shsize))
            intervals.append((offset,end))
        digest=hashlib.sha256(raw[offset:offset+size]).hexdigest()
        section_payload.append((name_sha,stype,size,digest))
        text=name.decode("ascii")
        if text in FIXED_ELF_SECTIONS:
            fixed[text]=digest
        if text==".note.gnu.build-id":
            _elf_require(stype==7 and flags&2 and 20<=size<=80
                and sum(p[0]==4 and p[2]<=offset and offset+size<=p[2]+p[5]
                        and addr==p[3]+offset-p[2] for p in programs)==1)
            nlen,dlen,ntype=struct.unpack_from("<III",raw,offset)
            end_descriptor=16+dlen;note=raw[offset:offset+size]
            _elf_require(nlen==4 and 4<=dlen<=64 and ntype==3 and note[12:16]==b"GNU\0"
                and size==((end_descriptor+3)&~3) and not any(note[end_descriptor:]))
            build_id=note[16:end_descriptor].hex()
    intervals.sort()
    # Section ranges must be disjoint. The cumulative budget above also
    # bounds hashing of malformed overlapping ranges *before* this check.
    _elf_require(all(a[1]<=b[0] for a,b in zip(intervals,intervals[1:]))
        and build_id is not None and ".text" in fixed)
    return {"file_sha256":hashlib.sha256(raw).hexdigest(),"size":len(raw),"gnu_build_id":build_id,
        "gnu_build_id_scope":"NAMED_SECTION_CONTAINED_IN_ONE_PT_NOTE",
        "fixed_section_sha256":fixed,"section_count":shnum-1,"program_count":phnum,"load_count":len(load_layout),
        "section_payload_sha256":_elf_digest(section_payload),"section_layout_sha256":_elf_digest(section_layout),
        "all_segment_payload_sha256":_elf_digest(program_payload),"load_payload_sha256":_elf_digest(load_payload),
        "load_layout_sha256":_elf_digest(load_layout)}


def _elf_differential_base():
    return {"state":"BLOQUEADO","all_fixed_elf_pairs_observed":False,"members":{
        path:{"state":"BLOQUEADO","reason":"SIGNED_MEMBER_UNAVAILABLE"} for path in capability.TOOL_PACKAGES},
        "binary_transformation_cause":"NO_VERIFICADO","loaded_policy_byte_identity":"NO_VERIFICADO",
        "runner_custody":"NO_VERIFICADO","receipt_authentication":"NO_VERIFICADO",
        "provider_distribution_custody":"NO_VERIFICADO","image_identity":"NO_VERIFICADO",
        "loaded_enforcing_transition":"NO_VERIFICADO","namespace_capability":"NO_VERIFICADO",
        "release_authority":False,"automatic_go":False}


def _elf_pair(path,signed_member,snapshot,read_installed_elf):
    """Compare the signed byte snapshot against the prior observed exact bytes.

    Prior observations constrain diagnostic continuity, not trust. The archive
    caller must have independently rechecked its signed catalog digest first.
    """
    held={"state":"BLOQUEADO","reason":"ELF_STATIC_UNAVAILABLE"}
    try:
        _elf_require(type(snapshot) is dict and snapshot["file_sha256"]==signed_member["sha256"]
                     and snapshot["size"]==signed_member["size"])
        observed,raw=read_installed_elf(path)
        _elf_require(type(raw) is bytes and 0<len(raw)<=MAX_MEMBER and type(observed) is dict
            and observed["state"]=="FILESYSTEM_OBSERVED_ONLY" and type(observed["owner_uid"]) is int
            and observed["owner_uid"]==0 and observed["mode"]==signed_member["mode"]
            and type(observed["size"]) is int and observed["size"]==len(raw)==signed_member["prior_observed_size"]
            and observed["sha256"]==hashlib.sha256(raw).hexdigest()==signed_member["prior_observed_sha256"])
        installed=_static_tool_elf(raw)
        return {"state":"STATIC_DIFFERENTIAL_OBSERVED_ONLY","installed":installed,"signed_member":snapshot,
            "same_gnu_build_id":installed["gnu_build_id"]==snapshot["gnu_build_id"],
            "same_section_payload":installed["section_payload_sha256"]==snapshot["section_payload_sha256"],
            "same_section_layout":installed["section_layout_sha256"]==snapshot["section_layout_sha256"],
            "same_load_payload":installed["load_payload_sha256"]==snapshot["load_payload_sha256"],
            "same_load_layout":installed["load_layout_sha256"]==snapshot["load_layout_sha256"],
            "same_all_segment_payload":installed["all_segment_payload_sha256"]==snapshot["all_segment_payload_sha256"]}
    except Exception:
        return held


def _members(raw,name,*,elf_snapshots=None):
    measurement.require(type(raw) is bytes and 0<len(raw)<=MAX_DATA_TAR,"DATA_TAR_BOUND")
    expected=MEMBERS[name]
    result={}
    with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as archive:
        for count,member in enumerate(archive,1):
            measurement.require(count<=MAX_MEMBERS,"DATA_TAR_MEMBER_BOUND")
            target=posixpath.normpath("/"+member.name.lstrip("/"))
            if target not in expected:
                continue
            pin=expected[target]
            measurement.require(member.name=="."+target and target not in result and member.type==tarfile.REGTYPE
                and member.uid==member.gid==0 and member.mode==int(pin["mode"],8)
                and 0<member.size<=MAX_MEMBER,"DATA_TAR_MEMBER_IDENTITY")
            stream=archive.extractfile(member)
            measurement.require(stream is not None,"DATA_TAR_MEMBER_READ")
            with stream:
                body=stream.read(member.size+1)
            measurement.require(len(body)==member.size,"DATA_TAR_MEMBER_READ")
            digest=hashlib.sha256(body).hexdigest()
            result[target]={"sha256":digest,"size":member.size,"mode":pin["mode"],"uid":0,"gid":0,
                "prior_observed_sha256":pin["sha256"],"prior_observed_size":pin["size"],
                "prior_member_bytes_match":(digest,member.size)==(pin["sha256"],pin["size"])}
            if elf_snapshots is not None and target in capability.TOOL_PACKAGES:
                try:
                    elf_snapshots[target]=_static_tool_elf(body)
                except measurement.MeasurementHold:
                    elf_snapshots[target]=None
    measurement.require(set(result)==set(expected),"DATA_TAR_MEMBER_SET")
    return result


def _private_directory(work):
    info=work.lstat()
    measurement.require(os.geteuid()!=0 and work.resolve(strict=True)==work and stat.S_ISDIR(info.st_mode)
        and info.st_uid==os.geteuid() and info.st_gid==os.getegid() and stat.S_IMODE(info.st_mode)==0o700,"PRIVATE_WORK")


def _verify_anchor(work,keyring):
    _private_directory(work)
    info=keyring.lstat()
    measurement.require(keyring.parent==work and keyring.resolve(strict=True)==keyring
        and stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and info.st_gid==os.getegid()
        and info.st_nlink==1 and stat.S_IMODE(info.st_mode)==0o400
        and measurement.digest_file(keyring,maximum=measurement.MAX_OUTPUT)==
        (measurement.ANCHOR_KEY_SHA256,measurement.ANCHOR_KEY_SIZE),"ANCHOR_MEMBER_DRIFT")


def measure(work,*,run=measurement._run,prepare_anchor=measurement.prepare_pinned_anchor,read_data_tar=_bounded_data_tar,
            read_installed_elf=None):
    """Private temporary observation; test injection is not trusted authority."""
    report=_base()
    differential=_elf_differential_base() if read_installed_elf is not None else None
    if differential is not None:
        report["elf_differential"]=differential
    rows={name:{"state":"BLOQUEADO","version":pin["version"],"pocket":pin["pocket"],
                "published_url":pin["published_url"],"published_digest_state":"NO_VERIFICADO"}
          for name,pin in PINS.items()}
    report["packages"]=rows
    report["snapshot_pockets"]={}
    try:
        work=Path(work).absolute();_private_directory(work)
        keyring,anchor=prepare_anchor(work)
        _verify_anchor(work,keyring)
        measurement.require(anchor.get("runner_keyring_used") is False,"ANCHOR_RUNTIME_KEYRING")
        report["anchor"]={"package_sha256":measurement.ANCHOR_DEB_SHA256,"member_sha256":measurement.ANCHOR_KEY_SHA256,
                          "runner_keyring_used":False}
    except Exception:
        return {**report,"reason":"INDEPENDENT_KEYRING_UNAVAILABLE"}
    for pocket in POCKETS:
        pocket_work=work/pocket
        pocket_rows={name:pin for name,pin in PINS.items() if pin["pocket"]==pocket}
        try:
            _verify_anchor(work,keyring)
            pocket_work.mkdir(mode=0o700)
            measurement._isolated_apt_config(pocket_work,keyring,((SNAPSHOT_URL,pocket),),"main")
            env=measurement.clean_env(pocket_work)
            run(["/usr/bin/apt-get","update"],cwd=pocket_work,env=env,timeout=180)
            release=measurement._snapshot_header(pocket_work,SNAPSHOT_ID,pocket,"resolute")
            _verify_anchor(work,keyring)
            report["snapshot_pockets"][pocket]={"state":"SIGNED_RELEASE_OBSERVED",**release}
        except Exception as error:
            report["snapshot_pockets"][pocket]={"state":"BLOQUEADO","reason":_reason(error)}
            for name in pocket_rows:
                rows[name]["failure_stage"]="SIGNED_RELEASE"
            continue
        for name,pin in pocket_rows.items():
            row=rows[name];stage="SIGNED_CATALOG"
            try:
                raw=run(["/usr/bin/apt-cache","-o","APT::Cache::AllVersions=true","show",f"{name}:amd64"],
                        cwd=pocket_work,env=env,timeout=30)
                digest,size=_catalog(raw,name,pin,row)
                stage="ARCHIVE_DOWNLOAD"
                package_dir=pocket_work/name;package_dir.mkdir(mode=0o700)
                run(["/usr/bin/apt-get","download",f"{name}:amd64={pin['version']}"],
                    cwd=package_dir,env=env,timeout=60)
                deb=package_dir/Path(pin["filename"]).name
                measurement.require(set(package_dir.iterdir())=={deb} and not deb.is_symlink(),"DOWNLOADED_DEB")
                stage="ARCHIVE_DIGEST"
                measurement.require(measurement.digest_file(deb)==(digest,size),"ARCHIVE_DIGEST")
                stage="DEB_IDENTITY"
                raw=run(["/usr/bin/dpkg-deb","-f",str(deb),"Package","Version","Architecture"],
                        cwd=package_dir,env=env,timeout=15)
                metadata=measurement._records(raw,("Package","Version","Architecture"))
                measurement.require(metadata==[{"Package":name,"Version":pin["version"],"Architecture":"amd64"}],"DEB_IDENTITY")
                stage="FIXED_MEMBERS"
                elf_snapshots={} if differential is not None else None
                row["members"]=_members(read_data_tar(deb,cwd=package_dir,env=env,timeout=40),name,elf_snapshots=elf_snapshots)
                measurement.require(measurement.digest_file(deb)==(digest,size),"ARCHIVE_DRIFT")
                row["archive_bytes_match_signed_catalog"]=True
                if differential is not None:
                    for path,snapshot in elf_snapshots.items():
                        differential["members"][path]=_elf_pair(path,row["members"][path],snapshot,read_installed_elf)
                measurement.require(all(item["prior_member_bytes_match"] for item in row["members"].values()),"PRIOR_MEMBER_MISMATCH")
                row["state"]="PRIOR_MEMBER_BYTES_MATCH_ONLY"
            except Exception as error:
                row.update(state="BLOQUEADO",failure_stage=stage,reason=_reason(error))
    if differential is not None:
        differential["all_fixed_elf_pairs_observed"]=all(
            row["state"]=="STATIC_DIFFERENTIAL_OBSERVED_ONLY" for row in differential["members"].values())
        if differential["all_fixed_elf_pairs_observed"]:
            differential["state"]="STATIC_DIFFERENTIAL_OBSERVED_ONLY_HOLD"
    report["all_signed_catalog_records_observed"]=all("signed_catalog" in row for row in rows.values())
    report["all_signed_package_bytes_match"]=all(row.get("archive_bytes_match_signed_catalog") is True for row in rows.values())
    report["all_prior_member_bytes_match"]=all(row["state"]=="PRIOR_MEMBER_BYTES_MATCH_ONLY" for row in rows.values())
    if report["all_prior_member_bytes_match"]:
        report["state"]="SIGNED_ARCHIVE_MEMBER_PRIOR_OBSERVATION_MATCH_ONLY"
    return report


# Independent provider publication (not inferred from either runner receipt):
# https://github.com/actions/runner-images/releases/tag/ubuntu26/20261214.36
# Signed Ubuntu package bytes are still the separate comparison domain.
PROVIDER_SBOM_ZIP_SHA256 = "c43cc5031dc9d5f5e3e69f3755e50eb41808a0f3a56819c18d5855039c23235c"
PROVIDER_SBOM_ZIP_SIZE = 30052810
PROVIDER_SBOM_JSON_SIZE = 265272768
PROVIDER_IMAGE_VERSION = "20261214.36.1"
PROVIDER_RELEASE = {
    "repo": "actions/runner-images", "tag": "ubuntu26/20261214.36",
    "commit": "8faf3b715938201a1f0c4dbacac8f4d5a848b875",
    "release_id": 483113529, "asset_id": 900969066,
    "asset_name": "sbom.ubuntu-26.04.json.zip",
    "image_version": PROVIDER_IMAGE_VERSION,
}
PROVIDER_PACKAGE_IDS = {
    "apparmor": "SPDXRef-Package-deb-apparmor-0fd451d947f467c1",
    "bubblewrap": "SPDXRef-Package-deb-bubblewrap-b51d7d008f453f04",
    "python3.14-minimal": "SPDXRef-Package-deb-python3.14-minimal-da8dde7293c4d1dc",
    "util-linux": "SPDXRef-Package-deb-util-linux-f2dc2f74d61af390",
}
PROVIDER_FILE_IDS = {
    "/etc/apparmor.d/bwrap-userns-restrict": "SPDXRef-File-etc-apparmor.d-bwrap-userns-restrict-0b124042991a6f95",
    "/usr/bin/bwrap": "SPDXRef-File-usr-bin-bwrap-53239e3d1d194775",
    "/usr/bin/python3.14": "SPDXRef-File-usr-bin-python3.14-b22a8935aab61e85",
    "/usr/bin/setpriv": "SPDXRef-File-usr-bin-setpriv-bfc394e1df07c101",
    "/usr/bin/unshare": "SPDXRef-File-usr-bin-unshare-99cf9f7946362abc",
}
PROVIDER_SCAN_CHUNK = 1024 * 1024
PROVIDER_ROW_BOUND = 16384


def _provider_hold():
    return {
        "schema": "rc6.resolute-provider-sbom-comparison.v1", "state": "BLOQUEADO",
        "provider_release": dict(PROVIDER_RELEASE),
        "provider_zip_identity_match": False, "all_provider_rows_observed": False,
        "all_installed_match_provider": False, "all_installed_match_ubuntu": False,
        "receipt_authentication": "NO_VERIFICADO", "loaded_policy_byte_identity": "NO_VERIFICADO",
        "loaded_enforcing_transition": "NO_VERIFICADO", "namespace_capability": "NO_VERIFICADO",
        "runtime": "NO_VERIFICADO", "binary_transformation_cause": "NO_VERIFICADO",
        "provider_distribution_custody": "NO_VERIFICADO",
        "namespace_execution_attempted": False, "release_authority": False, "automatic_go": False,
    }


def _provider_require(ok):
    if not ok:
        raise ValueError("PROVIDER_OBSERVATION_HOLD")


def _provider_sha(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None and value != "0" * 64


def _provider_unique_json(pairs):
    result = {}
    for key, value in pairs:
        _provider_require(key not in result)
        result[key] = value
    return result


def _provider_pattern_options(values):
    return b"(?:" + b"|".join(re.escape(value.encode("ascii")) for value in values) + b")"


def _provider_scan(stream):
    """Scan just the fixed published records, after verifying the exact ZIP.

    The pinned SPDX serialization uses object-first field markers. This is
    intentionally not a generic SBOM parser or a trust source for another
    asset. Scan the entire decompressed member with bounded chunks/overlap,
    parse each selected bounded JSON object with duplicate-key rejection, and
    require one exact row and one owner per target. No extraction or subprocess.
    """
    package_of = {path: name for name, rows in MEMBERS.items() for path in rows}
    _provider_require(set(package_of) == set(PROVIDER_FILE_IDS))
    relative_paths = {path[1:] for path in PROVIDER_FILE_IDS}
    # Reject a second canonical/absolute/dot alias, even if all expected rows
    # are present. Exact archive pin also rejects any alternative encoding.
    file_options = _provider_pattern_options(sorted(relative_paths |
        {"/" + path for path in relative_paths} | {"./" + path for path in relative_paths}))
    package_options = _provider_pattern_options(sorted(PROVIDER_PACKAGE_IDS))
    file_id_options = _provider_pattern_options(sorted(PROVIDER_FILE_IDS.values()))
    all_id_options = _provider_pattern_options(sorted(set(PROVIDER_FILE_IDS.values())
                                                       | set(PROVIDER_PACKAGE_IDS.values())))
    # Match target field tokens even if an unexpected object reorders them:
    # such a record must cause HOLD, not escape duplicate detection.
    pattern = re.compile(rb'"fileName":"' + file_options + rb'"|"name":"' + package_options
        + rb'"|"relatedSpdxElement":"' + file_id_options + rb'"|"SPDXID":"' + all_id_options + rb'"')
    decoder = json.JSONDecoder(object_pairs_hook=_provider_unique_json)
    files, packages, owners, id_counts = {}, {}, {}, {}
    ids = {value: path for path, value in PROVIDER_FILE_IDS.items()}
    hasher = hashlib.sha256()
    tail = b""
    total = 0
    processed_until = 0
    head = b""
    while True:
        chunk = stream.read(PROVIDER_SCAN_CHUNK)
        offset = total - len(tail)
        total += len(chunk)
        _provider_require(total <= PROVIDER_SBOM_JSON_SIZE)
        hasher.update(chunk)
        if len(head) < 4096:
            head += chunk[:4096 - len(head)]
        data = tail + chunk
        # Leave enough bytes for the entire target object before parsing it.
        cutoff = len(data) if not chunk else max(0, len(data) - PROVIDER_ROW_BOUND)
        for match in pattern.finditer(data):
            start = match.start()
            if offset + start < processed_until or start >= cutoff:
                continue
            token = match.group()
            if token.startswith(b'"SPDXID":'):
                identity = token[len(b'"SPDXID":"'):-1].decode("ascii")
                id_counts[identity] = id_counts.get(identity, 0) + 1
                _provider_require(id_counts[identity] == 1)
                continue
            if token.startswith(b'"relatedSpdxElement":'):
                object_start = data.rfind(b"{", max(0,start-1024), start)
                _provider_require(object_start >= 0 and re.fullmatch(
                    rb'\{"spdxElementId":"[^"\\]{1,512}",', data[object_start:start]))
            else:
                _provider_require(start > 0 and data[start-1] == ord("{"))
                object_start = start - 1
            text = data[object_start:object_start + PROVIDER_ROW_BOUND].decode("utf-8", errors="surrogateescape")
            row, end = decoder.raw_decode(text)
            _provider_require(type(row) is dict)
            # Reject an invalid UTF-8 sequence in the parsed object, rather
            # than in unrelated trailing bytes of the bounded window.
            text[:end].encode("utf-8", errors="strict")
            if "fileName" in row:
                name = row["fileName"]
                _provider_require(name in relative_paths)
                path = "/" + name
                _provider_require(path not in files and row["SPDXID"] == PROVIDER_FILE_IDS[path])
                checksums = row["checksums"]
                _provider_require(type(checksums) is list and all(type(item) is dict for item in checksums))
                _provider_require(len({item.get("algorithm") for item in checksums}) == len(checksums))
                hashes = [item.get("checksumValue") for item in checksums if item.get("algorithm") == "SHA256"]
                _provider_require(len(hashes) == 1 and _provider_sha(hashes[0]))
                files[path] = hashes[0]
            elif "name" in row:
                name = row["name"]
                _provider_require(name not in packages and row["SPDXID"] == PROVIDER_PACKAGE_IDS[name]
                    and row["versionInfo"] == PINS[name]["version"] and row.get("filesAnalyzed") is True)
                packages[name] = row["versionInfo"]
            else:
                path = ids[row["relatedSpdxElement"]]
                _provider_require(path not in owners and row["relationshipType"] == "CONTAINS"
                    and row["spdxElementId"] == PROVIDER_PACKAGE_IDS[package_of[path]])
                owners[path] = package_of[path]
        processed_until = offset + cutoff
        if not chunk:
            break
        tail = data[-2*PROVIDER_ROW_BOUND:]
    _provider_require(total == PROVIDER_SBOM_JSON_SIZE and head.startswith(b'{"spdxVersion":"SPDX-2.3"')
        and b'"created":"2026-12-18T12:18:50Z"' in head
        and set(files) == set(package_of) == set(owners)
        and set(packages) == set(PROVIDER_PACKAGE_IDS)
        and set(id_counts) == set(PROVIDER_FILE_IDS.values()) | set(PROVIDER_PACKAGE_IDS.values()))
    return files, packages, owners, hasher.hexdigest()


def _provider_archive(path):
    """Verify the complete public release ZIP and inspect its one regular member."""
    archive_path = Path(path)
    fd = os.open(archive_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        initial = os.fstat(stream.fileno())
        _provider_require(stat.S_ISREG(initial.st_mode) and initial.st_nlink == 1
            and not initial.st_mode & 0o022 and initial.st_size == PROVIDER_SBOM_ZIP_SIZE)
        digest = hashlib.sha256()
        total = 0
        while chunk := stream.read(PROVIDER_SCAN_CHUNK):
            total += len(chunk)
            _provider_require(total <= PROVIDER_SBOM_ZIP_SIZE)
            digest.update(chunk)
        _provider_require(total == PROVIDER_SBOM_ZIP_SIZE and digest.hexdigest() == PROVIDER_SBOM_ZIP_SHA256)
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            members = archive.infolist()
            _provider_require(len(members) == 1 and not archive.comment)
            member = members[0]
            _provider_require(member.filename == "sbom.json" and not member.is_dir()
                and member.create_system == 3 and stat.S_ISREG(member.external_attr >> 16)
                and not member.flag_bits & 1 and member.compress_type == zipfile.ZIP_DEFLATED
                and member.file_size == PROVIDER_SBOM_JSON_SIZE and 0 < member.compress_size <= total)
            with archive.open(member, "r") as body:
                result = _provider_scan(body)
        _provider_require(capability._fingerprint(initial) == capability._fingerprint(os.fstat(stream.fileno()))
            == capability._fingerprint(archive_path.lstat()))
    return result


def _provider_compare(files, packages, owners, cap, signed):
    _provider_require(type(cap) is dict and type(signed) is dict
        and cap.get("schema") == capability.SCHEMA and signed.get("schema") == SCHEMA
        and cap.get("state") == "RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD"
        and type(cap.get("run_id")) is int and cap["run_id"] > 0
        and type(signed.get("run_id")) is int and signed["run_id"] == cap["run_id"]
        and type(cap.get("run_attempt")) is int and type(signed.get("run_attempt")) is int
        and cap["run_attempt"] == signed["run_attempt"] == 1
        and type(cap.get("source_sha")) is str and re.fullmatch("[a-f0-9]{40}", cap["source_sha"])
        and cap["source_sha"] != "0"*40 and signed.get("source_sha") == cap["source_sha"]
        and cap["image"] == {"image_os": "UBUNTU26", "image_version": PROVIDER_IMAGE_VERSION,
                              "os_release": "UBUNTU_26_04_RESOLUTE"}
        and all(receipt.get(key) is False for receipt in (cap,signed)
                for key in ("automatic_go","release_authority","namespace_execution_attempted"))
        and signed.get("installation_performed") is False
        and signed.get("all_signed_catalog_records_observed") is True
        and signed.get("all_signed_package_bytes_match") is True)
    rows = {}
    for path, provider_sha in files.items():
        name = owners[path]
        package = signed["packages"][name]
        installed_pkg = cap["packages"][name]
        _provider_require(package["version"] == installed_pkg["version"] == packages[name]
            and installed_pkg["state"] == "INSTALLED_DB_OBSERVED_ONLY"
            and installed_pkg["architecture"] == "amd64"
            and cap["package_membership"][path] == "LISTED"
            and package["archive_bytes_match_signed_catalog"] is True)
        installed = cap["files"][path]
        ubuntu = package["members"][path]
        mode = MEMBERS[name][path]["mode"]
        _provider_require(installed["state"] == "FILESYSTEM_OBSERVED_ONLY"
            and installed["mode"] == ubuntu["mode"] == mode
            and type(installed["owner_uid"]) is int and installed["owner_uid"] == 0
            and type(ubuntu["uid"]) is int and type(ubuntu["gid"]) is int
            and ubuntu["uid"] == ubuntu["gid"] == 0
            and type(installed["size"]) is int and type(ubuntu["size"]) is int
            and 0 < installed["size"] <= MAX_MEMBER and 0 < ubuntu["size"] <= MAX_MEMBER
            and _provider_sha(installed["sha256"]) and _provider_sha(ubuntu["sha256"])
            and ubuntu["prior_observed_sha256"] == provider_sha)
        rows[path] = {
            "package": name, "version": packages[name],
            "provider_sha256": provider_sha, "installed_sha256": installed["sha256"],
            "signed_ubuntu_member_sha256": ubuntu["sha256"],
            "provider_matches_installed": provider_sha == installed["sha256"],
            "provider_matches_ubuntu": provider_sha == ubuntu["sha256"],
            "ubuntu_matches_installed": (ubuntu["sha256"],ubuntu["size"]) ==
                (installed["sha256"],installed["size"]),
        }
    return rows


def compare_provider_sbom(archive_path, capability_receipt, signed_receipt):
    """Offhost comparison of the exact independently published provider SBOM.

    The caller must separately authenticate receipt custody and the remote
    publication coordinate. Even exact provider bytes matching observations do
    not prove Ubuntu archive identity, loaded enforcement, transformation cause,
    execution or authority. No executable launches, network, installation,
    namespace setup, or workflow changes.
    """
    report = _provider_hold()
    try:
        files, packages, owners, json_sha = _provider_archive(archive_path)
        rows = _provider_compare(files, packages, owners, capability_receipt, signed_receipt)
        count = len(PROVIDER_FILE_IDS)
        provider_matches = sum(row["provider_matches_installed"] for row in rows.values())
        ubuntu_matches = sum(row["ubuntu_matches_installed"] for row in rows.values())
        provider_differs = sum(not row["provider_matches_ubuntu"] for row in rows.values())
        return {**report, "reason": "PROVIDER_PIN_RECONCILED_HOLD",
            "provider_zip_identity_match": True, "all_provider_rows_observed": True,
            "provider_zip_sha256": PROVIDER_SBOM_ZIP_SHA256, "provider_json_sha256": json_sha,
            "run_id": capability_receipt["run_id"], "run_attempt": capability_receipt["run_attempt"],
            "source_sha": capability_receipt["source_sha"], "members": rows,
            "provider_rows_matching_installed": provider_matches,
            "ubuntu_rows_matching_installed": ubuntu_matches,
            "provider_rows_differing_from_ubuntu": provider_differs,
            "all_installed_match_provider": provider_matches == count,
            "all_installed_match_ubuntu": ubuntu_matches == count}
    except Exception:
        return {**report, "reason": "PROVIDER_SBOM_OR_RECEIPT_UNAVAILABLE"}


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    result=_base()
    try:
        measurement.require(not args,"ARGUMENTS")
        identity=checked_context(dict(os.environ))
        with tempfile.TemporaryDirectory(prefix="rc6-resolute-signed-",dir="/tmp") as temporary:
            # No new network or package reads: reuse the existing fixed tar pass.
            # Comparison applies only to the exact image previously observed.
            reader=capability._fixed_file if os.environ.get("ImageVersion")==PROVIDER_IMAGE_VERSION else None
            result={**measure(Path(temporary),read_installed_elf=reader),**identity}
            if reader is None:
                result["elf_differential"]={**_elf_differential_base(),"reason":"EXACT_IMAGE_NOT_OBSERVED"}
    except Exception:
        result["reason"]="CONTEXT_OR_OBSERVATION_UNAVAILABLE"
    encoded=json.dumps(result,sort_keys=True,separators=(",",":"))
    if len(encoded)>MAX_RECEIPT:
        encoded=json.dumps({**_base(),"reason":"RECEIPT_BOUND"},sort_keys=True,separators=(",",":"))
    print(encoded)
    return 79


if __name__=="__main__":
    raise SystemExit(main())

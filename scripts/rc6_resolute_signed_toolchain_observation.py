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
import subprocess
import sys
import tarfile
import tempfile
import time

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


def _members(raw,name):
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


def measure(work,*,run=measurement._run,prepare_anchor=measurement.prepare_pinned_anchor,read_data_tar=_bounded_data_tar):
    """Private temporary observation; test injection is not trusted authority."""
    report=_base()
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
                row["members"]=_members(read_data_tar(deb,cwd=package_dir,env=env,timeout=40),name)
                measurement.require(measurement.digest_file(deb)==(digest,size),"ARCHIVE_DRIFT")
                row["archive_bytes_match_signed_catalog"]=True
                measurement.require(all(item["prior_member_bytes_match"] for item in row["members"].values()),"PRIOR_MEMBER_MISMATCH")
                row["state"]="PRIOR_MEMBER_BYTES_MATCH_ONLY"
            except Exception as error:
                row.update(state="BLOQUEADO",failure_stage=stage,reason=_reason(error))
    report["all_signed_catalog_records_observed"]=all("signed_catalog" in row for row in rows.values())
    report["all_signed_package_bytes_match"]=all(row.get("archive_bytes_match_signed_catalog") is True for row in rows.values())
    report["all_prior_member_bytes_match"]=all(row["state"]=="PRIOR_MEMBER_BYTES_MATCH_ONLY" for row in rows.values())
    if report["all_prior_member_bytes_match"]:
        report["state"]="SIGNED_ARCHIVE_MEMBER_PRIOR_OBSERVATION_MATCH_ONLY"
    return report


def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    result=_base()
    try:
        measurement.require(not args,"ARGUMENTS")
        identity=checked_context(dict(os.environ))
        with tempfile.TemporaryDirectory(prefix="rc6-resolute-signed-",dir="/tmp") as temporary:
            result={**measure(Path(temporary)),**identity}
    except Exception:
        result["reason"]="CONTEXT_OR_OBSERVATION_UNAVAILABLE"
    encoded=json.dumps(result,sort_keys=True,separators=(",",":"))
    if len(encoded)>MAX_RECEIPT:
        encoded=json.dumps({**_base(),"reason":"RECEIPT_BOUND"},sort_keys=True,separators=(",",":"))
    print(encoded)
    return 79


if __name__=="__main__":
    raise SystemExit(main())

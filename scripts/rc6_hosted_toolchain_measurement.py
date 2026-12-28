"""Observe signed Ubuntu packages and installed tool bytes; never install or authorize."""
import argparse
import errno
import io
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import signal
import stat
import ssl
import subprocess
import tempfile
import tarfile
import urllib.request

SCHEMA = "rc6.hosted-toolchain-measurement.v1"
KEYRING = Path("/usr/share/keyrings/ubuntu-archive-keyring.gpg")
# Independently verified exact .deb (Ubuntu published package digest and HTTPS archive
# bytes) and exact regular data.tar member; this is metadata trust, not runner trust.
ANCHOR_VERSION = "2023.11.28.1"
ANCHOR_URL = "https://archive.ubuntu.com/ubuntu/pool/main/u/ubuntu-keyring/ubuntu-keyring_2023.11.28.1_all.deb"
ANCHOR_DIGEST_URL = "https://packages.ubuntu.com/noble/all/ubuntu-keyring/download"
ANCHOR_DEB_SIZE = 11124
ANCHOR_DEB_SHA256 = "36de43b15853ccae0028e9a767613770c704833f82586f28eb262f0311adb8a8"
ANCHOR_MEMBER = "./usr/share/keyrings/ubuntu-archive-keyring.gpg"
ANCHOR_KEY_SIZE = 3607
ANCHOR_KEY_SHA256 = "80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31"
METADATA_SCOPE = "PINNED_UBUNTU_ARCHIVE_METADATA_TOOLCHAIN_ONLY"
ARCHIVES = (("https://archive.ubuntu.com/ubuntu", "noble"),
            ("https://archive.ubuntu.com/ubuntu", "noble-updates"),
            ("https://security.ubuntu.com/ubuntu", "noble-security"))
TARGETS = {"util-linux": ("unshare", "setpriv"), "python3.12-minimal": ("python3.12",),
           "openssh-client": ("ssh-keygen",), "bubblewrap": ("bwrap",)}
HEX = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9][A-Za-z0-9.+:~_-]{0,127}\Z")
MAX_DEB = 64 * 1024 * 1024
MAX_OUTPUT = 1024 * 1024


class MeasurementHold(ValueError):
    pass


def require(ok, code):
    if not ok:
        raise MeasurementHold("HOSTED_TOOLCHAIN_" + code)


def context(env):
    expected = {"GITHUB_ACTIONS":"true", "RUNNER_ENVIRONMENT":"github-hosted",
                "RUNNER_OS":"Linux","RUNNER_ARCH":"X64","GITHUB_REPOSITORY":"mbalbo2023/Porota-trading",
                "GITHUB_REPOSITORY_ID":"1338680554","GITHUB_REF":"refs/heads/main",
                "GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"push","GITHUB_RUN_ATTEMPT":"1"}
    require(all(env.get(k)==v for k,v in expected.items()),"CONTEXT")
    sha=env.get("GITHUB_SHA","")
    run=env.get("GITHUB_RUN_ID","")
    require(re.fullmatch(r"[0-9a-f]{40}",sha) is not None and sha!="0"*40
            and env.get("GITHUB_WORKFLOW_SHA")==sha
            and re.fullmatch(r"[1-9][0-9]{0,18}",run) is not None,"COORDINATES")
    return {"source_sha":sha,"run_id":int(run),"run_attempt":1}


def clean_env(work):
    return {"PATH":"/usr/bin:/bin","LANG":"C","LC_ALL":"C","HOME":str(work),
            "TMPDIR":str(work),"APT_CONFIG":str(work/"apt.conf"),"GIT_OPTIONAL_LOCKS":"0"}


def _run_raw(argv, *, cwd, env, timeout):
    # Do not export package manager stdout/stderr. Terminate the command's
    # process group on timeout, including apt's fetch workers.
    with tempfile.TemporaryFile(dir=cwd) as output:
        proc=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,
                              stdout=output,stderr=subprocess.DEVNULL,start_new_session=True)
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            raise MeasurementHold("HOSTED_TOOLCHAIN_COMMAND_TIMEOUT") from None
        require(proc.returncode==0,"COMMAND_FAILED")
        require(output.tell()<=MAX_OUTPUT,"COMMAND_OUTPUT_BOUND")
        output.seek(0)
        return output.read(MAX_OUTPUT+1)


def _run(argv, *, cwd, env, timeout):
    return _run_raw(argv,cwd=cwd,env=env,timeout=timeout).decode("utf-8",errors="strict")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _download_anchor():
    # No ambient proxy/redirect choices. HTTPS authenticates the origin of the
    # small download; the independently fixed digest authenticates its bytes.
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls.load_verify_locations(cafile="/etc/ssl/certs/ca-certificates.crt")
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),_NoRedirect(),
        urllib.request.HTTPSHandler(context=tls))
    def timed_out(signum, frame):
        raise MeasurementHold("HOSTED_TOOLCHAIN_ANCHOR_TIMEOUT")
    # This CLI calls the downloader synchronously on its main thread. Bound
    # wall clock as well as per-socket time; the request cannot slow-drip forever.
    prior=signal.signal(signal.SIGALRM,timed_out)
    try:
        signal.setitimer(signal.ITIMER_REAL,30)
        with opener.open(ANCHOR_URL,timeout=20) as response:
            require(response.status==200 and response.geturl()==ANCHOR_URL,"ANCHOR_ORIGIN")
            return response.read(ANCHOR_DEB_SIZE+1)
    finally:
        signal.setitimer(signal.ITIMER_REAL,0)
        signal.signal(signal.SIGALRM,prior)


def _anchor_data_tar(path, *, cwd, env, timeout):
    return _run_raw(["/usr/bin/dpkg-deb","--fsys-tarfile",str(path)],cwd=cwd,env=env,timeout=timeout)


def prepare_pinned_anchor(work, *, download=_download_anchor, extract=_anchor_data_tar):
    """Materialize only the independently pinned regular member in a private temp directory."""
    try:
        work=work.resolve(strict=True)
        blob=download()
        require(isinstance(blob,bytes) and len(blob)==ANCHOR_DEB_SIZE and
                hashlib.sha256(blob).hexdigest()==ANCHOR_DEB_SHA256,"ANCHOR_PACKAGE_DIGEST")
        deb=work/"ubuntu-pinned-keyring.deb"
        with os.fdopen(os.open(deb,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400),"wb") as file:
            file.write(blob)
        require(digest_file(deb)==(ANCHOR_DEB_SHA256,ANCHOR_DEB_SIZE),"ANCHOR_PACKAGE_DRIFT")
        raw=extract(deb,cwd=work,env=clean_env(work),timeout=10)
        require(isinstance(raw,bytes) and 0<len(raw)<=MAX_OUTPUT,"ANCHOR_TAR_BOUND")
        with tarfile.open(fileobj=io.BytesIO(raw),mode="r:") as archive:
            members=[member for member in archive.getmembers() if member.name==ANCHOR_MEMBER]
            require(len(members)==1,"ANCHOR_MEMBER_COUNT")
            member=members[0]
            require(member.type==tarfile.REGTYPE and member.uid==member.gid==0 and
                    member.mode==0o644 and member.size==ANCHOR_KEY_SIZE,"ANCHOR_MEMBER_METADATA")
            file=archive.extractfile(member)
            require(file is not None,"ANCHOR_MEMBER_READ")
            with file:
                key=file.read(ANCHOR_KEY_SIZE+1)
            require(len(key)==ANCHOR_KEY_SIZE and hashlib.sha256(key).hexdigest()==ANCHOR_KEY_SHA256,
                    "ANCHOR_MEMBER_DIGEST")
        path=work/"ubuntu-pinned-archive-keyring.gpg"
        with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o400),"wb") as file:
            file.write(key)
        require(digest_file(path)==(ANCHOR_KEY_SHA256,ANCHOR_KEY_SIZE),"ANCHOR_MEMBER_DRIFT")
        return path,{"package":{"name":"ubuntu-keyring","version":ANCHOR_VERSION,"architecture":"all",
                  "url":ANCHOR_URL,"published_digest_url":ANCHOR_DIGEST_URL,"size":ANCHOR_DEB_SIZE,
                  "sha256":ANCHOR_DEB_SHA256},
                "member":{"name":ANCHOR_MEMBER,"type":"REGULAR","uid":0,"gid":0,"mode_octal":"0644",
                          "size":ANCHOR_KEY_SIZE,"sha256":ANCHOR_KEY_SHA256},
                "runner_keyring_used":False}
    except MeasurementHold:
        raise
    except (OSError,ValueError,TypeError,tarfile.TarError,http.client.HTTPException,subprocess.SubprocessError):
        raise MeasurementHold("HOSTED_TOOLCHAIN_ANCHOR_UNAVAILABLE") from None


def observe_runner_keyring_permissions(*, lstat=lambda path:path.lstat()):
    # Fixed lexical paths only; do not resolve symlink targets or expose errors.
    paths=(Path("/"),Path("/usr"),Path("/usr/share"),Path("/usr/share/keyrings"),KEYRING)
    observations=[]
    parent_inspected=True
    for path in paths:
        row={"path":str(path)}
        if not parent_inspected:
            row["error"]="PARENT_NOT_INSPECTED"
            observations.append(row)
            continue
        try:
            info=lstat(path)
        except OSError as exc:
            code=errno.errorcode.get(exc.errno,"OTHER")
            row.update(error=code if code in {"ENOENT","EACCES","EPERM","ENOTDIR","ELOOP","EIO"} else "OTHER")
            parent_inspected=False
        else:
            mode=info.st_mode
            kind=("REGULAR" if stat.S_ISREG(mode) else "DIRECTORY" if stat.S_ISDIR(mode) else
                  "SYMLINK" if stat.S_ISLNK(mode) else "OTHER")
            violations=[]
            if path==KEYRING and kind!="REGULAR":
                violations.append("EXPECTED_REGULAR")
            elif path!=KEYRING and kind!="DIRECTORY":
                violations.append("EXPECTED_DIRECTORY")
            if info.st_uid!=0:
                violations.append("OWNER_NOT_ROOT")
            if mode&0o022:
                violations.append("GROUP_OR_OTHER_WRITABLE")
            row.update(type=kind,uid=info.st_uid,gid=info.st_gid,mode_octal=f"{stat.S_IMODE(mode):04o}",
                       violations=violations)
            parent_inspected=(kind=="DIRECTORY" and not violations)
        observations.append(row)
    state=("BLOQUEADO" if any(row.get("violations") for row in observations) else
           "NO_VERIFICADO" if any("error" in row for row in observations) else "OBSERVED")
    return {"state":state,"paths":observations,"runtime_trust":"NO_VERIFICADO","used_for_metadata":False}



def digest_file(path, *, maximum=MAX_DEB):
    # Reject symlinks, device files and changes during read.
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as file:
        before=os.fstat(file.fileno())
        require(stat.S_ISREG(before.st_mode) and 0<before.st_size<=maximum,"FILE_TYPE_OR_SIZE")
        digest=hashlib.sha256()
        remaining=before.st_size
        while remaining:
            block=file.read(min(1024*1024,remaining))
            require(bool(block),"FILE_CHANGED")
            remaining-=len(block)
            digest.update(block)
        require(not file.read(1),"FILE_CHANGED")
        after=os.fstat(file.fileno())
        require((before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)
                ==(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns),"FILE_CHANGED")
        return digest.hexdigest(),before.st_size


def _path_literal(path):
    value=str(path)
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+",value) is not None,"TEMP_PATH")
    return value


def isolated_apt(work,keyring):
    work=work.resolve(strict=True)
    keyring=_path_literal(keyring)
    root=_path_literal(work)
    for directory in ("empty","lists","lists/partial","cache","cache/archives","cache/archives/partial"):
        (work/directory).mkdir(mode=0o700)
    (work/"status").touch(mode=0o600)
    (work/"sources.list").write_text("".join(f"deb [arch=amd64 signed-by={keyring}] {url} {suite} main universe\n"
                                             for url,suite in ARCHIVES))
    # APT_CONFIG is read before system fragments. Disable those fragments and
    # status/cache/sources from the host; only the signed-by archive is trusted.
    config=f"""
Dir::Etc::main "/dev/null";
Dir::Etc::parts "{root}/empty";
Dir::Etc::sourcelist "{root}/sources.list";
Dir::Etc::sourceparts "{root}/empty";
Dir::Etc::trusted "/dev/null";
Dir::Etc::trustedparts "{root}/empty";
Dir::Etc::preferences "/dev/null";
Dir::Etc::preferencesparts "{root}/empty";
Dir::State "{root}";
Dir::State::status "{root}/status";
Dir::State::lists "{root}/lists";
Dir::Cache "{root}/cache";
Dir::Cache::archives "{root}/cache/archives";
Dir::Cache::pkgcache "";
Dir::Cache::srcpkgcache "";
Dir::Log "{root}";
APT::Architecture "amd64";
APT::Architectures {{ "amd64"; }};
APT::Update::Error-Mode "any";
APT::Get::AllowUnauthenticated "false";
Acquire::AllowInsecureRepositories "false";
Acquire::AllowDowngradeToInsecureRepositories "false";
Acquire::Check-Valid-Until "true";
Acquire::Check-Date "true";
Acquire::Languages "none";
Acquire::Retries "0";
Acquire::http::Timeout "20";
Acquire::https::Timeout "20";
Acquire::http::AllowRedirect "false";
Acquire::https::AllowRedirect "false";
Acquire::https::Verify-Peer "true";
Acquire::https::Verify-Host "true";
Acquire::IndexTargets::deb::DEP-11::DefaultEnabled "false";
Acquire::IndexTargets::deb::CNF::DefaultEnabled "false";
"""
    (work/"apt.conf").write_text(config)


def _records(raw, keys, *, allow_empty=False):
    require(isinstance(raw,str) and len(raw)<=MAX_OUTPUT,"METADATA_BOUND")
    records=[]
    for stanza in re.split(r"\n\s*\n",raw.strip()):
        record={}
        for line in stanza.splitlines():
            if line.startswith((" ","\t")):
                continue
            field,sep,value=line.partition(":")
            if sep and field in keys:
                require(field not in record,"METADATA_DUPLICATE_FIELD")
                record[field]=value.strip()
        if record:
            require(set(record)==set(keys),"METADATA_FIELDS")
            records.append(record)
    require(bool(records) or (allow_empty and not raw.strip()),"METADATA_MISSING")
    return records


METADATA_KEYS=("Package","Architecture","Version","Filename","Size","SHA256")


def _metadata_identity(record,name,version):
    require((record["Package"],record["Architecture"],record["Version"])==(name,"amd64",version)
            and VERSION.fullmatch(version) is not None and HEX.fullmatch(record["SHA256"]) and record["SHA256"]!="0"*64
            and re.fullmatch(r"pool/[A-Za-z0-9_./+~-]+\.deb",record["Filename"]) is not None
            and ".." not in Path(record["Filename"]).parts and re.fullmatch(r"[1-9][0-9]{0,8}",record["Size"])
            and int(record["Size"])<=MAX_DEB,"METADATA_INVALID")


def _exact_record(records,name,version):
    first=records[0]
    for record in records:
        require(record==first,"METADATA_CONFLICT")
    _metadata_identity(first,name,version)
    return first["SHA256"],int(first["Size"])


def package_metadata(raw,name,version):
    # Exact-selector consumer API is unchanged for local binding.
    return _exact_record(_records(raw,METADATA_KEYS),name,version)


def catalog_metadata(raw,name,version,row):
    # Enumerate authenticated archive stanzas, then select only the exact
    # installed version (or bubblewrap candidate). No fallback to other versions.
    records=_records(raw,METADATA_KEYS,allow_empty=True)
    row["catalog_record_count"]=len(records)
    for record in records:
        _metadata_identity(record,name,record["Version"])
    candidates=[record for record in records if record["Version"]==row["candidate_version"]]
    row["candidate_metadata_count"]=len(candidates)
    exact=[record for record in records if record["Version"]==version]
    row["exact_metadata_count"]=len(exact)
    require(bool(exact),"ARCHIVE_EXACT_VERSION_MISSING")
    return _exact_record(exact,name,version)


def _new_diagnostics():
    return {"stage":"NOT_STARTED","package":None,"binary":None,"failed_packages":[],
            "packages":{name:{"installed_version":None,"candidate_version":None,"candidate_count":None,
                    "selected_version":None,"catalog_record_count":None,"exact_metadata_count":None,
                    "candidate_metadata_count":None,
                    "deb_metadata_count":None,"state":"NO_VERIFICADO"} for name in TARGETS}}


def _extracted_binary(root,name):
    for directory in (root, root/"usr",root/"usr"/"bin"):
        require(directory.is_dir() and not directory.is_symlink(),"EXTRACTION_PATH")
    path=root/"usr"/"bin"/name
    require(not path.is_symlink(),"EXTRACTION_SYMLINK")
    return path


def measure(work, *, keyring, expected_keyring_sha256=ANCHOR_KEY_SHA256, installed_bin=Path("/usr/bin"), run=_run,
            diagnostics=None):
    """No install, no sudo, no execution of the candidate package binaries."""
    diagnostics=diagnostics if diagnostics is not None else {}
    diagnostics.update(_new_diagnostics())
    rows=diagnostics["packages"]
    def stage(value,package=None,binary=None):
        diagnostics.update(stage=value,package=package,binary=binary)
    try:
        stage("ANCHOR_CHECK")
        work=work.resolve(strict=True)
        keyring_sha,_=digest_file(keyring,maximum=4*1024*1024)
        require(keyring_sha==expected_keyring_sha256,"ANCHOR_MEMBER_DRIFT")
        stage("APT_SETUP")
        isolated_apt(work,keyring)
        env=clean_env(work)
        def cmd(argv,timeout=30,cwd=work):
            return run(argv,cwd=cwd,env=env,timeout=timeout)
        stage("APT_UPDATE")
        cmd(["/usr/bin/apt-get","update"],timeout=180)
        packages={}
        def installed_version(name):
            fields=cmd(["/usr/bin/dpkg-query","-W","-f=${Status}\t${Architecture}\t${Version}",name]).strip().split("\t")
            require(len(fields)==3 and fields[:2]==["install ok installed","amd64"],"INSTALLED_PACKAGE")
            require(VERSION.fullmatch(fields[2]) is not None,"PACKAGE_VERSION")
            return fields[2]
        # Complete the census on the one authenticated index before downloading
        # any target. This exposes the whole exact-version denominator in one run.
        selected={}
        first_failure=None
        for name in TARGETS:
            row=rows[name]
            try:
                if name!="bubblewrap":
                    stage("INSTALLED_VERSION",name)
                    row["installed_version"]=installed_version(name)
                stage("CANDIDATE_VERSION",name)
                policy=cmd(["/usr/bin/apt-cache","policy",f"{name}:amd64"])
                candidates=re.findall(r"^\s+Candidate:\s+(\S+)\s*$",policy,re.M)
                row["candidate_count"]=len(candidates)
                require(len(candidates)==1 and VERSION.fullmatch(candidates[0]) is not None,"PACKAGE_CANDIDATE")
                row["candidate_version"]=candidates[0]
                version=row["candidate_version"] if name=="bubblewrap" else row["installed_version"]
                row["selected_version"]=version
                stage("ARCHIVE_METADATA_CATALOG",name)
                raw=cmd(["/usr/bin/apt-cache","-o","APT::Cache::AllVersions=true","show",f"{name}:amd64"])
                expected,size=catalog_metadata(raw,name,version,row)
                selected[name]=(version,expected,size)
                row["state"]="CATALOG_OBSERVED"
            except MeasurementHold as exc:
                row.update(state="BLOQUEADO",failure_stage=diagnostics["stage"],reason=str(exc))
                diagnostics["failed_packages"].append(name)
                if first_failure is None:
                    first_failure=exc
            except (OSError,ValueError,TypeError,subprocess.SubprocessError):
                reason="HOSTED_TOOLCHAIN_MEASUREMENT_UNAVAILABLE"
                row.update(state="BLOQUEADO",failure_stage=diagnostics["stage"],reason=reason)
                diagnostics["failed_packages"].append(name)
                if first_failure is None:
                    first_failure=MeasurementHold(reason)
        stage("ARCHIVE_CENSUS")
        if first_failure is not None:
            raise first_failure
        for name,binaries in TARGETS.items():
            version,expected,size=selected[name]
            selector=f"{name}:amd64={version}"
            stage("ARCHIVE_DOWNLOAD",name)
            package_dir=work/name;package_dir.mkdir(mode=0o700)
            cmd(["/usr/bin/apt-get","download",selector],timeout=60,cwd=package_dir)
            members=list(package_dir.iterdir())
            require(len(members)==1 and members[0].suffix==".deb" and not members[0].is_symlink(),"DOWNLOADED_DEB")
            deb=members[0]
            stage("ARCHIVE_DIGEST",name)
            require(digest_file(deb)==(expected,size),"ARCHIVE_DIGEST")
            stage("DEB_IDENTITY",name)
            metadata=_records(cmd(["/usr/bin/dpkg-deb","-f",str(deb),"Package","Version","Architecture"]),
                              ("Package","Version","Architecture"),allow_empty=True)
            rows[name]["deb_metadata_count"]=len(metadata)
            require(bool(metadata),"DEB_METADATA_MISSING")
            require(metadata==[{"Package":name,"Version":version,"Architecture":"amd64"}],"DEB_IDENTITY")
            stage("ARCHIVE_EXTRACTION",name)
            extracted=package_dir/"extracted"
            extracted.mkdir(mode=0o700)
            cmd(["/usr/bin/dpkg-deb","-x",str(deb),str(extracted)],timeout=60)
            measured={}
            for binary in binaries:
                stage("BINARY_MATCH",name,binary)
                archive_hash,_=digest_file(_extracted_binary(extracted,binary))
                installed_hash=None
                if name!="bubblewrap":
                    installed_hash,_=digest_file(installed_bin/binary)
                    require(installed_hash==archive_hash,"INSTALLED_BINARY_DRIFT")
                measured[binary]={"archive_sha256":archive_hash,"installed_sha256":installed_hash}
            packages[name]={"version":version,"architecture":"amd64","deb_sha256":expected,
                            "deb_size":size,"binaries":measured}
            rows[name]["state"]="BYTES_OBSERVED"
        stage("ANCHOR_RECHECK")
        require(digest_file(keyring,maximum=4*1024*1024)[0]==keyring_sha,"KEYRING_DRIFT")
        for name in (name for name in TARGETS if name!="bubblewrap"):
            stage("INSTALLED_VERSION_RECHECK",name)
            observed_version=installed_version(name)
            rows[name]["installed_version_recheck"]=observed_version
            require(observed_version==packages[name]["version"],"INSTALLED_PACKAGE_DRIFT")
            for binary, measured in packages[name]["binaries"].items():
                stage("INSTALLED_BINARY_RECHECK",name,binary)
                require(digest_file(installed_bin/binary)[0]==measured["installed_sha256"],"INSTALLED_BINARY_DRIFT")
        for row in rows.values():
            row["state"]="OBSERVED"
        stage("COMPLETE")
        return {"schema":SCHEMA,"state":"OBSERVED","automatic_go":False,"release_authority":False,
                "ubuntu_keyring_sha256":keyring_sha,"archives":[list(item) for item in ARCHIVES],
                "packages":packages}
    except MeasurementHold as exc:
        name=diagnostics["package"]
        if name is not None and name not in diagnostics["failed_packages"]:
            rows[name].update(state="BLOQUEADO",failure_stage=diagnostics["stage"],reason=str(exc))
            diagnostics["failed_packages"].append(name)
        raise
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        name=diagnostics["package"]
        reason="HOSTED_TOOLCHAIN_MEASUREMENT_UNAVAILABLE"
        if name is not None and name not in diagnostics["failed_packages"]:
            rows[name].update(state="BLOQUEADO",failure_stage=diagnostics["stage"],reason=reason)
            diagnostics["failed_packages"].append(name)
        raise MeasurementHold(reason) from None


def gate_host(work,coordinates):
    os_release=Path("/etc/os-release").read_text()
    require(re.search(r'^ID="?ubuntu"?$',os_release,re.M) is not None
            and re.search(r'^VERSION_ID="?24\.04"?$',os_release,re.M) is not None
            and platform.machine()=="x86_64" and os.getuid()==os.geteuid()!=0
            and os.getgid()==os.getegid()!=0 and 0 not in os.getgroups(),"RUNNER_PLATFORM")
    env=clean_env(work)
    require(_run(["/usr/bin/dpkg","--print-architecture"],cwd=work,env=env,timeout=10).strip()=="amd64","ARCH")
    root=Path(__file__).resolve().parents[1]
    require(_run(["/usr/bin/git","-C",str(root),"rev-parse","HEAD"],cwd=work,env=env,timeout=10).strip()
            ==coordinates["source_sha"],"CHECKOUT_SHA")
    _run(["/usr/bin/git","-C",str(root),"diff","--quiet","HEAD","--"],cwd=work,env=env,timeout=10)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    coordinates={}
    diagnostics=_new_diagnostics()
    evidence={"measurement_scope":METADATA_SCOPE,"runner_keyring_permissions":{"state":"NO_VERIFICADO","runtime_trust":"NO_VERIFICADO","used_for_metadata":False}}
    try:
        diagnostics["stage"]="CONTEXT"
        coordinates=context(os.environ)
        with tempfile.TemporaryDirectory(prefix="rc6-toolchain-") as directory:
            work=Path(directory)
            diagnostics["stage"]="RUNNER_CONTEXT"
            gate_host(work,coordinates)
            diagnostics["stage"]="RUNNER_KEYRING_DIAGNOSTIC"
            evidence["runner_keyring_permissions"]=observe_runner_keyring_permissions()
            diagnostics["stage"]="PINNED_ANCHOR_PREPARE"
            keyring,receipt=prepare_pinned_anchor(work)
            evidence["metadata_anchor"]=receipt
            result=measure(work,keyring=keyring,diagnostics=diagnostics)
            require(result["ubuntu_keyring_sha256"]==ANCHOR_KEY_SHA256,"ANCHOR_MEMBER_DRIFT")
        code=0
    except (MeasurementHold,OSError,ValueError,subprocess.SubprocessError) as exc:
        reason=str(exc) if isinstance(exc,MeasurementHold) else "HOSTED_TOOLCHAIN_MEASUREMENT_UNAVAILABLE"
        result={"schema":SCHEMA,"state":"BLOQUEADO","reason":reason,"automatic_go":False,"release_authority":False}
        code=2
    result["toolchain_diagnostics"]=diagnostics
    result.update(evidence)
    result.update(coordinates)
    try:
        with args.output.open("x",encoding="utf-8") as file:
            json.dump(result,file,sort_keys=True,separators=(",",":"));file.write("\n")
    except OSError:
        raise SystemExit(2) from None
    raise SystemExit(code)


if __name__=="__main__":
    main()

"""Synthetic package-index/archive measurement; never use the real apt or dpkg."""
import hashlib
from pathlib import Path

import pytest

from scripts import rc6_hosted_toolchain_measurement as m


def h(raw):
    return hashlib.sha256(raw).hexdigest()


class FakeRunner:
    versions={"util-linux":"2.39.3-9ubuntu6.3", "python3.12-minimal":"3.12.3-1ubuntu0.8",
              "bubblewrap":"0.9.0-1ubuntu0.1","openssh-client":"1:9.6p1-3ubuntu13.8"}
    tools={"util-linux":{"unshare":b"unshare-fixture","setpriv":b"setpriv-fixture"},
           "python3.12-minimal":{"python3.12":b"python-fixture"},"bubblewrap":{"bwrap":b"bwrap-fixture"},"openssh-client":{"ssh-keygen":b"ssh-keygen-fixture"}}

    def __init__(self, defect=None):
        self.calls=[]
        self.defect=defect

    def __call__(self, argv, *, cwd, env, timeout):
        self.calls.append(argv)
        assert "GITHUB_TOKEN" not in env and "DO_SSH_KEY" not in env and "APT_CONFIG" in env
        command=Path(argv[0]).name
        if command=="dpkg-query":
            name=argv[-1]
            version=self.versions[name]
            if self.defect=="version-drift" and sum(a[0]==argv[0] and a[-1]==name for a in self.calls)>1:
                version="9.9"
            return f"install ok installed\tamd64\t{version}\n"
        if command=="apt-get" and argv[-1]=="update":
            return ""
        if command=="apt-cache" and argv[-2]=="policy":
            name=argv[-1].split(":")[0]
            return f"{name}:\n  Candidate: {self.versions[name]}\n"
        if command=="apt-cache" and argv[-2]=="show":
            name=argv[-1].split(":")[0]
            blob=name.encode()
            record=f"Package: {name}\nArchitecture: amd64\nVersion: {self.versions[name]}\nFilename: pool/main/f/file.deb\nSize: {len(blob)}\nSHA256: {h(blob)}\n"
            return record+("\n"+record.replace(h(blob),"0"*64) if self.defect=="metadata" else "")
        if command=="apt-get" and argv[-2]=="download":
            name=argv[-1].split(":")[0]
            (cwd/(name+".deb")).write_bytes(b"mismatch" if self.defect=="download" else name.encode())
            return ""
        if command=="dpkg-deb" and argv[1]=="-f":
            name=Path(argv[2]).stem
            arch="arm64" if self.defect=="deb-arch" else "amd64"
            return f"Package: {name}\nVersion: {self.versions[name]}\nArchitecture: {arch}\n"
        if command=="dpkg-deb" and argv[1]=="-x":
            name=Path(argv[2]).stem
            for tool,bytes_ in self.tools[name].items():
                binary=Path(argv[3])/"usr"/"bin"/tool
                binary.parent.mkdir(parents=True,exist_ok=True)
                if self.defect=="symlink":
                    binary.symlink_to("/usr/bin/true")
                else:
                    binary.write_bytes(bytes_)
            return ""
        raise AssertionError(argv)


def setup(tmp_path):
    work=tmp_path/"work";work.mkdir()
    keyring=tmp_path/"keyring.gpg";keyring.write_bytes(b"keyring fixture")
    installed=tmp_path/"installed";installed.mkdir()
    for name in ("util-linux","python3.12-minimal","openssh-client"):
        for tool,bytes_ in FakeRunner.tools[name].items():
            (installed/tool).write_bytes(bytes_)
    return work,keyring,installed


def test_authenticated_metadata_archive_bytes_and_extracted_installed_match(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=FakeRunner()
    result=m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),installed_bin=installed,run=fake)
    assert result["state"]=="OBSERVED" and result["automatic_go"] is False
    assert result["release_authority"] is False and result["ubuntu_keyring_sha256"]==h(keyring.read_bytes())
    assert set(result["packages"])==set(fake.versions)
    assert result["packages"]["util-linux"]["binaries"]["unshare"]["installed_sha256"]==h(b"unshare-fixture")
    assert result["packages"]["openssh-client"]["binaries"]["ssh-keygen"]["installed_sha256"]==h(b"ssh-keygen-fixture")
    assert result["packages"]["openssh-client"]["deb_size"]==len(b"openssh-client")
    assert result["packages"]["bubblewrap"]["binaries"]["bwrap"]["installed_sha256"] is None
    for call in fake.calls:
        assert "install" not in call and "sudo" not in call
        assert Path(call[0]).name in {"apt-get","apt-cache","dpkg-query","dpkg-deb"}
    sources=(work/"sources.list").read_text()
    assert sources.count("signed-by=")==3 and "archive.ubuntu.com/ubuntu" in sources and "security.ubuntu.com/ubuntu" in sources
    config=(work/"apt.conf").read_text()
    assert 'APT::Update::Error-Mode "any";' in config and 'Acquire::AllowInsecureRepositories "false";' in config
    assert "apt.conf.d" not in config


@pytest.mark.parametrize("defect",["metadata","download","symlink","installed","version-drift","deb-arch"])
def test_drift_and_untrusted_archive_fail_closed(tmp_path,defect):
    work,keyring,installed=setup(tmp_path)
    if defect=="installed":
        (installed/"setpriv").write_bytes(b"wrong")
    with pytest.raises(m.MeasurementHold):
        m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),installed_bin=installed,run=FakeRunner(defect))


def test_exact_context_rejects_unprotected_or_retry():
    context={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_OS":"Linux","RUNNER_ARCH":"X64",
             "GITHUB_REPOSITORY_ID":"1338680554","GITHUB_REPOSITORY":"mbalbo2023/Porota-trading",
             "GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"push",
             "GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":"10","GITHUB_RUN_ATTEMPT":"1"}
    assert m.context(context)["source_sha"]=="a"*40
    for key,value in (("GITHUB_RUN_ATTEMPT","2"),("GITHUB_REF_PROTECTED","false"),("GITHUB_WORKFLOW_SHA","b"*40)):
        with pytest.raises(m.MeasurementHold):
            m.context({**context,key:value})


def test_package_metadata_rejects_size_arch_and_missing_hash():
    base="Package: bubblewrap\nVersion: 1.0\nArchitecture: amd64\nFilename: pool/a/b.deb\nSize: 3\nSHA256: "+"a"*64+"\n"
    assert m.package_metadata(base,"bubblewrap","1.0")==("a"*64,3)
    for altered in (base.replace("amd64","arm64"),base.replace("Size: 3","Size: 999999999"),
                    base.replace("SHA256: ","Missing: "),base.replace("pool/a/b.deb","pool/../b.deb")):
        with pytest.raises(m.MeasurementHold):
            m.package_metadata(altered,"bubblewrap","1.0")


def anchor_fixture(monkeypatch, defect=None):
    import io
    import tarfile
    blob=b"official-package-fixture"
    key=b"archive-key-fixture"
    monkeypatch.setattr(m,"ANCHOR_DEB_SIZE",len(blob))
    monkeypatch.setattr(m,"ANCHOR_DEB_SHA256",h(blob))
    monkeypatch.setattr(m,"ANCHOR_KEY_SIZE",len(key))
    monkeypatch.setattr(m,"ANCHOR_KEY_SHA256",h(key))
    buffer=io.BytesIO()
    with tarfile.open(fileobj=buffer,mode="w") as archive:
        entry=tarfile.TarInfo(m.ANCHOR_MEMBER)
        entry.uid=1 if defect=="owner" else 0
        entry.gid=0
        entry.mode=0o666 if defect=="mode" else 0o644
        payload=key if defect!="member-hash" else b"X"*len(key)
        entry.size=len(payload)
        if defect=="symlink":
            entry.type=tarfile.SYMTYPE
            entry.linkname="/usr/share/keyrings/ubuntu-archive-keyring.gpg"
            entry.size=0
        archive.addfile(entry,io.BytesIO(payload) if entry.isfile() else None)
        if defect=="duplicate":
            archive.addfile(entry,io.BytesIO(payload))
    def download():
        return b"X"*len(blob) if defect=="package-hash" else blob
    def extract(path,*,cwd,env,timeout):
        assert path.read_bytes()==blob
        assert cwd==path.parent and timeout<=30 and "GITHUB_TOKEN" not in env
        return buffer.getvalue()
    return key,download,extract


def test_anchor_is_exact_private_member_not_runner_keyring(tmp_path,monkeypatch):
    key,download,extract=anchor_fixture(monkeypatch)
    path,receipt=m.prepare_pinned_anchor(tmp_path,download=download,extract=extract)
    assert path.parent==tmp_path and path!=m.KEYRING and not path.is_symlink()
    assert path.read_bytes()==key and path.stat().st_mode&0o777==0o400
    assert receipt["member"]["sha256"]==h(key)
    assert receipt["package"]["sha256"]==h(download())
    assert receipt["runner_keyring_used"] is False
    assert receipt["package"]["published_digest_url"].startswith("https://packages.ubuntu.com/")


@pytest.mark.parametrize("defect",["package-hash","member-hash","owner","mode","symlink","duplicate"])
def test_anchor_rejects_tampered_package_or_member(tmp_path,monkeypatch,defect):
    _,download,extract=anchor_fixture(monkeypatch,defect=defect)
    with pytest.raises(m.MeasurementHold):
        m.prepare_pinned_anchor(tmp_path,download=download,extract=extract)
    assert not (tmp_path/"ubuntu-pinned-archive-keyring.gpg").exists()


def test_runner_diagnostic_is_bounded_without_following_links():
    import stat
    from types import SimpleNamespace
    def fake_lstat(path):
        if path==m.KEYRING:
            return SimpleNamespace(st_mode=stat.S_IFLNK|0o777,st_uid=0,st_gid=0)
        return SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0,st_gid=0)
    result=m.observe_runner_keyring_permissions(lstat=fake_lstat)
    assert result["state"]=="BLOQUEADO"
    assert result["used_for_metadata"] is False
    assert result["runtime_trust"]=="NO_VERIFICADO"
    assert result["paths"][-1]=={"path":str(m.KEYRING),"type":"SYMLINK","uid":0,"gid":0,"mode_octal":"0777",
                                "violations":["EXPECTED_REGULAR","GROUP_OR_OTHER_WRITABLE"]}
    assert len(result["paths"])==5


def test_runner_diagnostic_missing_does_not_guess_or_expose_error():
    import errno
    def fake_lstat(path):
        raise OSError(errno.ENOENT, "private detail")
    result=m.observe_runner_keyring_permissions(lstat=fake_lstat)
    assert result["state"]=="NO_VERIFICADO"
    assert result["runtime_trust"]=="NO_VERIFICADO"
    assert "private detail" not in str(result)
    assert result["paths"][0]["error"]=="ENOENT"
    assert all(p["error"]=="PARENT_NOT_INSPECTED" for p in result["paths"][1:])


def test_anchor_production_pins_exact():
    assert m.ANCHOR_DEB_SIZE==11124
    assert m.ANCHOR_DEB_SHA256=="36de43b15853ccae0028e9a767613770c704833f82586f28eb262f0311adb8a8"
    assert m.ANCHOR_KEY_SIZE==3607
    assert m.ANCHOR_KEY_SHA256=="80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31"


def test_ssh_keygen_is_in_exact_installed_target_set():
    assert m.TARGETS["openssh-client"]==("ssh-keygen",)


@pytest.mark.parametrize("failure",[False,True])
def test_cli_uses_only_pinned_anchor_preserves_host_diagnostic(tmp_path,monkeypatch,failure):
    import json
    import sys
    output=tmp_path/"receipt.json"
    observed={"state":"BLOQUEADO","paths":[],"runtime_trust":"NO_VERIFICADO","used_for_metadata":False}
    marker={"runner_keyring_used":False,"package":{"sha256":m.ANCHOR_DEB_SHA256}}
    monkeypatch.setattr(sys,"argv",["measure","--output",str(output)])
    monkeypatch.setattr(m,"context",lambda env:{"source_sha":"a"*40,"run_id":10,"run_attempt":1})
    monkeypatch.setattr(m,"gate_host",lambda work,coordinates:None)
    monkeypatch.setattr(m,"observe_runner_keyring_permissions",lambda:observed)
    monkeypatch.setattr(m,"prepare_pinned_anchor",lambda work:(work/"private.gpg",marker))
    def fake_measure(work,*,keyring,diagnostics):
        diagnostics["stage"]="APT_UPDATE" if failure else "COMPLETE"
        assert keyring==work/"private.gpg" and keyring!=m.KEYRING
        if failure:
            raise m.MeasurementHold("HOSTED_TOOLCHAIN_COMMAND_FAILED")
        return {"schema":m.SCHEMA,"state":"OBSERVED","automatic_go":False,
                "release_authority":False,"ubuntu_keyring_sha256":m.ANCHOR_KEY_SHA256}
    monkeypatch.setattr(m,"measure",fake_measure)
    with pytest.raises(SystemExit) as exc:
        m.main()
    result=json.loads(output.read_bytes())
    assert exc.value.code==(2 if failure else 0)
    assert result["state"]==("BLOQUEADO" if failure else "OBSERVED")
    assert result["runner_keyring_permissions"]==observed
    assert result["metadata_anchor"]==marker
    assert result["measurement_scope"]==m.METADATA_SCOPE
    assert result["toolchain_diagnostics"]["stage"]==("APT_UPDATE" if failure else "COMPLETE")
    assert result["automatic_go"] is False and result["release_authority"] is False


def test_runner_diagnostic_never_traverses_rejected_parent():
    import stat
    from types import SimpleNamespace
    calls=[]
    def fake_lstat(path):
        calls.append(path)
        if path==Path("/usr"):
            return SimpleNamespace(st_mode=stat.S_IFLNK|0o777,st_uid=0,st_gid=0)
        return SimpleNamespace(st_mode=stat.S_IFDIR|0o755,st_uid=0,st_gid=0)
    result=m.observe_runner_keyring_permissions(lstat=fake_lstat)
    assert calls==[Path("/"),Path("/usr")]
    assert result["state"]=="BLOQUEADO"
    assert all(p["error"]=="PARENT_NOT_INSPECTED" for p in result["paths"][2:])


def test_measure_refuses_unpinned_key_before_apt(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=FakeRunner()
    with pytest.raises(m.MeasurementHold,match="HOSTED_TOOLCHAIN_ANCHOR_MEMBER_DRIFT"):
        m.measure(work,keyring=keyring,installed_bin=installed,run=fake)
    assert not fake.calls and not (work/"sources.list").exists()


@pytest.mark.parametrize("defect",["ssh-bytes","ssh-version"])
def test_ssh_keygen_installed_bytes_and_version_fail_closed(tmp_path,defect):
    work,keyring,installed=setup(tmp_path)
    fake=FakeRunner()
    if defect=="ssh-bytes":
        (installed/"ssh-keygen").write_bytes(b"tampered")
        runner=fake
    else:
        def runner(argv, *, cwd, env, timeout):
            out=fake(argv,cwd=cwd,env=env,timeout=timeout)
            if Path(argv[0]).name=="dpkg-query" and argv[-1]=="openssh-client" and sum(
                    a[0]==argv[0] and a[-1]=="openssh-client" for a in fake.calls)>1:
                return "install ok installed\tamd64\t9.9\n"
            return out
    with pytest.raises(m.MeasurementHold,match="HOSTED_TOOLCHAIN_INSTALLED_(BINARY|PACKAGE)_DRIFT"):
        m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),installed_bin=installed,run=runner)


class CatalogRunner(FakeRunner):
    """A catalog may contain other signed versions; exact selector output can be absent."""
    def __init__(self, missing=(), deb_empty=False):
        super().__init__()
        self.missing=set(missing)
        self.deb_empty=deb_empty

    def __call__(self, argv, *, cwd, env, timeout):
        if Path(argv[0]).name=="apt-cache" and argv[-2] in {"show","policy"}:
            self.calls.append(argv)
            name=argv[-1].split(":")[0]
            candidate=self.versions[name] if name=="bubblewrap" else "9.9"
            if argv[-2]=="policy":
                return f"{name}:\n  Candidate: {candidate}\n"
            if "=" in argv[-1]:
                return ""
            blob=name.encode()
            def record(version):
                return f"Package: {name}\nArchitecture: amd64\nVersion: {version}\nFilename: pool/main/f/file.deb\nSize: {len(blob)}\nSHA256: {h(blob)}\n"
            return record(candidate)+(("\n"+record(self.versions[name])) if name not in self.missing and candidate!=self.versions[name] else "")
        if Path(argv[0]).name=="dpkg-deb" and argv[1]=="-f" and self.deb_empty:
            self.calls.append(argv)
            return ""
        return super().__call__(argv,cwd=cwd,env=env,timeout=timeout)


def test_catalog_matches_exact_version_not_newer_candidate(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=CatalogRunner()
    diagnostics={}
    result=m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
                     installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert result["state"]=="OBSERVED"
    assert diagnostics["stage"]=="COMPLETE"
    for name in m.TARGETS:
        row=diagnostics["packages"][name]
        assert row["selected_version"]==fake.versions[name] and row["exact_metadata_count"]==1
        assert row["catalog_record_count"]==(1 if name=="bubblewrap" else 2)
        assert row["candidate_metadata_count"]==1
        if name!="bubblewrap":
            assert row["installed_version"]==fake.versions[name] and row["candidate_version"]=="9.9"
    assert all("=" in a[-1] for a in fake.calls if Path(a[0]).name=="apt-get" and "download" in a)
    assert all(f"={fake.versions[a[-1].split(':')[0]]}" in a[-1] for a in fake.calls if Path(a[0]).name=="apt-get" and "download" in a)


def test_census_reports_all_targets_and_never_downloads_if_exact_missing(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=CatalogRunner(missing=("util-linux","openssh-client"))
    diagnostics={}
    with pytest.raises(m.MeasurementHold,match="HOSTED_TOOLCHAIN_ARCHIVE_EXACT_VERSION_MISSING"):
        m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
                  installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert diagnostics["stage"]=="ARCHIVE_CENSUS"
    assert set(diagnostics["packages"])==set(m.TARGETS)
    assert set(diagnostics["failed_packages"])=={"util-linux","openssh-client"}
    for name,row in diagnostics["packages"].items():
        assert row["exact_metadata_count"]==(0 if name in fake.missing else 1)
        assert row["catalog_record_count"]>=1
        if name in fake.missing:
            assert row["failure_stage"]=="ARCHIVE_METADATA_CATALOG" and row["candidate_version"]=="9.9"
    assert not any("download" in a for a in fake.calls)


def test_deb_missing_is_separate_stage_from_authenticated_catalog(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=CatalogRunner(deb_empty=True)
    diagnostics={}
    with pytest.raises(m.MeasurementHold,match="HOSTED_TOOLCHAIN_DEB_METADATA_MISSING"):
        m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
                  installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert diagnostics["stage"]=="DEB_IDENTITY" and diagnostics["package"]=="util-linux"
    assert diagnostics["packages"]["util-linux"]["deb_metadata_count"]==0
    assert all(p["exact_metadata_count"]==1 for p in diagnostics["packages"].values())


class SnapshotRunner(CatalogRunner):
    """Synthetic transports only: current catalog misses the reviewed tuples."""
    versions={**FakeRunner.versions,"util-linux":"2.39.3-9ubuntu6.6",
              "python3.12-minimal":"3.12.3-1ubuntu0.17"}
    successors={"util-linux":"2.39.3-9ubuntu6.7","python3.12-minimal":"3.12.3-1ubuntu0.19"}

    def __init__(self,missing=("util-linux","python3.12-minimal"),defect=None):
        super().__init__(missing=missing)
        self.defect=defect
        self.context_calls=[]
        self.pins={name:{"version":self.versions[name],"candidate":candidate,
            "filename":f"pool/main/{'u/util-linux' if name=='util-linux' else 'p/python3.12'}/{name}_{self.versions[name]}_amd64.deb",
            "deb_sha256":h(name.encode()),"deb_size":len(name.encode()),
            "published_digest_url":f"https://packages.ubuntu.com/noble/amd64/{name}/download"}
            for name,candidate in self.successors.items()}

    def __call__(self,argv,*,cwd,env,timeout):
        archive=Path(env["APT_CONFIG"]).parent
        snap=archive.name=="approved-snapshot"
        self.context_calls.append((snap,argv))
        command=Path(argv[0]).name
        if command=="apt-get" and argv[-1]=="update" and snap:
            if self.defect=="snapshot-update":
                raise m.MeasurementHold("HOSTED_TOOLCHAIN_COMMAND_FAILED")
            assert (archive/"sources.list").read_text().count("signed-by=")==1
            assert "https://snapshot.ubuntu.com/ubuntu/20261001T000000Z noble-security main\n" in (archive/"sources.list").read_text()
            for strict in ('Acquire::Check-Valid-Until "true";','Acquire::Check-Date "true";','Acquire::https::AllowRedirect "false";','Acquire::AllowInsecureRepositories "false";'):
                assert strict in (archive/"apt.conf").read_text()
            # Synthetic header only; actual signature validation remains APT's responsibility.
            (archive/"lists"/"snapshot.ubuntu.com_ubuntu_20261001T000000Z_dists_noble-security_InRelease").write_text(
                "-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\nOrigin: Ubuntu\nLabel: Ubuntu\nSuite: noble-security\nCodename: noble\nDate: Wed, 30 Sep 2026 20:00:00 UTC\nSHA256:\n  abc fixture\n-----BEGIN PGP SIGNATURE-----\nfixture\n")
            return ""
        if command=="apt-cache" and argv[-2] in {"show","policy"}:
            name=argv[-1].split(":")[0]
            if name not in self.pins:
                assert not snap
                return super().__call__(argv,cwd=cwd,env=env,timeout=timeout)
            pin=self.pins[name]
            candidate=self.successors[name] if self.defect!="candidate-drift" else "9.9"
            if argv[-2]=="policy":
                assert not snap
                return f"{name}:\n  Candidate: {candidate}\n"
            def record(version,filename,sha,size):
                return f"Package: {name}\nArchitecture: amd64\nVersion: {version}\nFilename: {filename}\nSize: {size}\nSHA256: {sha}\n"
            exact=record(pin["version"],pin["filename"],pin["deb_sha256"],pin["deb_size"])
            if snap:
                if self.defect=="snapshot-missing":return ""
                if self.defect=="snapshot-digest":return exact.replace(pin["deb_sha256"],"f"*64)
                if self.defect=="snapshot-filename":return exact.replace(pin["filename"],"pool/main/f/foreign.deb")
                if self.defect=="snapshot-conflict":return exact+"\n"+exact.replace(pin["deb_sha256"],"f"*64)
                return exact
            current=record(candidate,"pool/main/f/current.deb",h(name.encode()),len(name.encode()))
            if self.defect=="current-malformed":return current.replace("amd64","arm64")
            return current if name in self.missing else current+"\n"+exact
        if command=="apt-get" and argv[-2]=="download" and snap:
            name=argv[-1].split(":")[0]; pin=self.pins[name]
            assert argv[-1]==f"{name}:amd64={pin['version']}" and cwd.parent==archive
            (cwd/Path(pin["filename"]).name).write_bytes(b"wrong" if self.defect=="snapshot-bytes" else name.encode())
            return ""
        if command=="dpkg-deb" and snap:
            name=next(name for name,pin in self.pins.items() if Path(argv[2]).name==Path(pin["filename"]).name)
            if argv[1]=="-f":return f"Package: {name}\nVersion: {self.versions[name]}\nArchitecture: amd64\n"
            if argv[1]=="-x":
                for tool,body in self.tools[name].items():
                    binary=Path(argv[3])/"usr"/"bin"/tool
                    binary.parent.mkdir(parents=True,exist_ok=True);binary.write_bytes(body)
                return ""
        return super().__call__(argv,cwd=cwd,env=env,timeout=timeout)


def test_snapshot_exact_pinned_missing_rows_use_separate_catalog_and_download(tmp_path,monkeypatch):
    work,keyring,installed=setup(tmp_path); fake=SnapshotRunner(); diagnostics={}
    monkeypatch.setattr(m,"SNAPSHOT_PINS",fake.pins,raising=False)
    result=m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
        installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert result["state"]=="OBSERVED" and result["automatic_go"] is False and result["release_authority"] is False
    assert diagnostics["snapshot"]["snapshot_id"]=="20261001T000000Z"
    assert diagnostics["snapshot"]["state"]=="BYTES_OBSERVED"
    assert diagnostics["snapshot"]["release"]["date_utc"]=="2026-09-30T20:00:00+00:00"
    assert diagnostics["snapshot"]["release"]["valid_until_utc"] is None
    assert diagnostics["snapshot"]["release"]["freshness_override"] is False
    assert result["archives"][-1]==[m.SNAPSHOT_URL,m.SNAPSHOT_SUITE]
    for name in fake.pins:
        row=diagnostics["packages"][name]
        assert row["exact_metadata_count"]==0 and row["snapshot_exact_metadata_count"]==1
        assert row["catalog_source"]=="DATED_SNAPSHOT"
        assert result["packages"][name]["deb_sha256"]==fake.pins[name]["deb_sha256"]
    for name in ("openssh-client","bubblewrap"):
        assert diagnostics["packages"][name]["catalog_source"]=="CURRENT_ARCHIVE"
    assert sorted(argv[-1].split(":")[0] for snap,argv in fake.context_calls if snap and "download" in argv)==sorted(fake.pins)
    assert sum(snap and argv[-1]=="update" for snap,argv in fake.context_calls)==1
    assert all("sudo" not in argv and "install" not in argv for _,argv in fake.context_calls)


@pytest.mark.parametrize("defect,reason,attempt",[
    ("candidate-drift","ARCHIVE_EXACT_VERSION_MISSING",False),
    ("current-malformed","METADATA_INVALID",False),
    ("snapshot-update","COMMAND_FAILED",True),
    ("snapshot-missing","SNAPSHOT_EXACT_VERSION_MISSING",True),
    ("snapshot-digest","SNAPSHOT_PUBLISHED_PIN_MISMATCH",True),
    ("snapshot-filename","SNAPSHOT_PUBLISHED_PIN_MISMATCH",True),
    ("snapshot-conflict","METADATA_CONFLICT",True),
    ("snapshot-bytes","ARCHIVE_DIGEST",True),
])
def test_snapshot_rejects_unsupported_or_unverified_source_without_other_fallback(tmp_path,monkeypatch,defect,reason,attempt):
    work,keyring,installed=setup(tmp_path); fake=SnapshotRunner(defect=defect); diagnostics={}
    monkeypatch.setattr(m,"SNAPSHOT_PINS",fake.pins)
    with pytest.raises(m.MeasurementHold,match="HOSTED_TOOLCHAIN_"+reason):
        m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
            installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert diagnostics["snapshot"]["state"]==("BLOQUEADO" if attempt else "NOT_ATTEMPTED")
    assert sum(snap and argv[-1]=="update" for snap,argv in fake.context_calls)==int(attempt)
    if defect!="snapshot-bytes":
        assert not any("download" in argv for _,argv in fake.context_calls)


def test_snapshot_never_used_when_exact_current_metadata_exists(tmp_path,monkeypatch):
    work,keyring,installed=setup(tmp_path); fake=SnapshotRunner(missing=()); diagnostics={}
    monkeypatch.setattr(m,"SNAPSHOT_PINS",fake.pins)
    result=m.measure(work,keyring=keyring,expected_keyring_sha256=h(keyring.read_bytes()),
        installed_bin=installed,run=fake,diagnostics=diagnostics)
    assert result["state"]=="OBSERVED"
    assert diagnostics["snapshot"]["state"]=="NOT_ATTEMPTED"
    assert not any(snap for snap,_ in fake.context_calls)
    assert result["archives"]==[list(item) for item in m.ARCHIVES]


def test_snapshot_production_pins_match_reviewed_exact_publication_metadata():
    assert m.SNAPSHOT_ID=="20261001T000000Z" and m.SNAPSHOT_SUITE=="noble-security"
    assert set(m.SNAPSHOT_PINS)=={"util-linux","python3.12-minimal"}
    assert m.SNAPSHOT_PINS["util-linux"]=={
        "version":"2.39.3-9ubuntu6.6","candidate":"2.39.3-9ubuntu6.7",
        "filename":"pool/main/u/util-linux/util-linux_2.39.3-9ubuntu6.6_amd64.deb",
        "deb_sha256":"08eb17ba3b83378ed1e73d8335d0ce03b429c0bbeb07e374f536234edab02465",
        "deb_size":1128326,"published_digest_url":"https://packages.ubuntu.com/en/noble/amd64/util-linux/download"}
    assert m.SNAPSHOT_PINS["python3.12-minimal"]=={
        "version":"3.12.3-1ubuntu0.17","candidate":"3.12.3-1ubuntu0.19",
        "filename":"pool/main/p/python3.12/python3.12-minimal_3.12.3-1ubuntu0.17_amd64.deb",
        "deb_sha256":"d452689b9660845345a4c3e05e4ad82c082d5474e04031b7aa47f1a6d5610a6e",
        "deb_size":2334634,"published_digest_url":"https://packages.ubuntu.com/noble/amd64/python3.12-minimal/download"}


@pytest.mark.parametrize("mutation",["future","expired","wrong-suite","missing-date","duplicate-date"])
def test_snapshot_header_fails_closed_without_date_override(tmp_path,mutation):
    lists=tmp_path/"lists";lists.mkdir()
    path=lists/"snapshot.ubuntu.com_ubuntu_20261001T000000Z_dists_noble-security_InRelease"
    date="Wed, 30 Sep 2026 20:00:00 UTC"
    header=f"Origin: Ubuntu\nLabel: Ubuntu\nSuite: noble-security\nCodename: noble\nDate: {date}\n"
    if mutation=="future":header=header.replace(date,"Fri, 2 Oct 2026 00:00:00 UTC")
    elif mutation=="expired":header+="Valid-Until: Tue, 29 Sep 2026 00:00:00 UTC\n"
    elif mutation=="wrong-suite":header=header.replace("noble-security","noble-updates")
    elif mutation=="missing-date":header=header.replace(f"Date: {date}\n","")
    else:header+=f"Date: {date}\n"
    path.write_text("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\n"+header+"-----BEGIN PGP SIGNATURE-----\nfixture\n")
    with pytest.raises(m.MeasurementHold):m.snapshot_header(tmp_path)

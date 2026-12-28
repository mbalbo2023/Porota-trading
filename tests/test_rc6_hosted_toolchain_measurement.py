"""Synthetic package-index/archive measurement; never use the real apt or dpkg."""
import hashlib
from pathlib import Path

import pytest

from scripts import rc6_hosted_toolchain_measurement as m


def h(raw):
    return hashlib.sha256(raw).hexdigest()


class FakeRunner:
    versions={"util-linux":"2.39.3-9ubuntu6.3", "python3.12-minimal":"3.12.3-1ubuntu0.8",
              "bubblewrap":"0.9.0-1ubuntu0.1"}
    tools={"util-linux":{"unshare":b"unshare-fixture","setpriv":b"setpriv-fixture"},
           "python3.12-minimal":{"python3.12":b"python-fixture"},"bubblewrap":{"bwrap":b"bwrap-fixture"}}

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
            return f"bubblewrap:\n  Candidate: {self.versions['bubblewrap']}\n"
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
    for name in ("util-linux","python3.12-minimal"):
        for tool,bytes_ in FakeRunner.tools[name].items():
            (installed/tool).write_bytes(bytes_)
    return work,keyring,installed


def test_authenticated_metadata_archive_bytes_and_extracted_installed_match(tmp_path):
    work,keyring,installed=setup(tmp_path)
    fake=FakeRunner()
    result=m.measure(work,keyring=keyring,installed_bin=installed,run=fake)
    assert result["state"]=="OBSERVED" and result["automatic_go"] is False
    assert result["release_authority"] is False and result["ubuntu_keyring_sha256"]==h(keyring.read_bytes())
    assert set(result["packages"])==set(fake.versions)
    assert result["packages"]["util-linux"]["binaries"]["unshare"]["installed_sha256"]==h(b"unshare-fixture")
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
        m.measure(work,keyring=keyring,installed_bin=installed,run=FakeRunner(defect))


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

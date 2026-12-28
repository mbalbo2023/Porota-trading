"""Synthetic catalog/package bytes only; no real signature or namespace claim."""
import hashlib
import io
from pathlib import Path
import tarfile

import pytest

from scripts import rc6_resolute_signed_toolchain_observation as r


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def inputs(tmp_path,monkeypatch):
    work=tmp_path/"private";work.mkdir(mode=0o700)
    blobs={name:("fixture-"+name).encode() for name in r.PINS}
    values={path:("fixture-"+path).encode() for members in r.MEMBERS.values() for path in members}
    pins={name:{**row,"published_sha256":sha(blobs[name]) if row["published_sha256"] else None,
                "published_size":len(blobs[name]) if row["published_sha256"] else None} for name,row in r.PINS.items()}
    members={name:{path:{**row,"sha256":sha(values[path]),"size":len(values[path])}
                   for path,row in rows.items()} for name,rows in r.MEMBERS.items()}
    monkeypatch.setattr(r,"PINS",pins);monkeypatch.setattr(r,"MEMBERS",members)
    monkeypatch.setattr(r.measurement,"ANCHOR_KEY_SHA256",sha(b"synthetic"))
    monkeypatch.setattr(r.measurement,"ANCHOR_KEY_SIZE",len(b"synthetic"))
    return work,blobs,values


class Fake:
    def __init__(self,blobs,values,defect=None):
        self.blobs=blobs;self.values=values;self.defect=defect;self.calls=[]
    def anchor(self,work):
        path=work/"independent-keyring.gpg";path.write_bytes(b"synthetic");path.chmod(0o400)
        return path,{"runner_keyring_used":False}
    def run(self,argv,*,cwd,env,timeout):
        self.calls.append(argv);command=Path(argv[0]).name
        if command=="apt-get" and argv[-1]=="update":
            pocket=cwd.name
            if self.defect=="pocket" and pocket=="resolute-updates":
                raise r.measurement.MeasurementHold("HOSTED_TOOLCHAIN_COMMAND_FAILED")
            signed=("-----BEGIN PGP SIGNED MESSAGE-----\nHash: SHA256\n\nOrigin: Ubuntu\nLabel: Ubuntu\n"
                    f"Suite: {pocket}\nCodename: resolute\nDate: Thu, 03 Dec 2026 12:00:00 UTC\n"
                    "-----BEGIN PGP SIGNATURE-----\nsynthetic\n")
            (cwd/"lists"/f"snapshot.ubuntu.com_ubuntu_{r.SNAPSHOT_ID}_dists_{pocket}_InRelease").write_text(signed)
            return ""
        if command=="apt-cache":
            name=argv[-1].split(":")[0];pin=r.PINS[name];body=self.blobs[name]
            defect=self.defect if name=="apparmor" else None
            version="0.0" if defect=="version" else pin["version"]
            filename="pool/main/a/other.deb" if defect=="path" else pin["filename"]
            digest="f"*64 if defect=="published" else sha(body)
            return (f"Package: {name}\nArchitecture: amd64\nVersion: {version}\n"
                    f"Filename: {filename}\nSize: {len(body)}\nSHA256: {digest}\n")
        if command=="apt-get" and argv[1]=="download":
            name=argv[-1].split(":")[0];pin=r.PINS[name]
            (cwd/Path(pin["filename"]).name).write_bytes(b"drift" if self.defect=="deb" and name=="apparmor" else self.blobs[name])
            return ""
        if command=="dpkg-deb" and argv[1]=="-f":
            name=Path(argv[2]).parent.name;pin=r.PINS[name]
            return f"Package: {name}\nVersion: {pin['version']}\nArchitecture: amd64\n"
        raise AssertionError(argv)
    def data(self,deb,*,cwd,env,timeout):
        name=deb.parent.name;defect=self.defect if name=="apparmor" else None
        output=io.BytesIO()
        with tarfile.open(fileobj=output,mode="w") as archive:
            for path,row in r.MEMBERS[name].items():
                body=b"wrong member" if defect=="member" else self.values[path]
                member=tarfile.TarInfo("."+path);member.mode=int(row["mode"],8);member.size=len(body)
                if defect=="mode":member.mode=0o777
                if defect=="symlink":member.type=tarfile.SYMTYPE;member.linkname="/outside";member.size=0
                archive.addfile(member,io.BytesIO(body) if member.isreg() else None)
                if defect=="duplicate":archive.addfile(member,io.BytesIO(body))
                if defect=="alias":
                    member.name=path
                    archive.addfile(member,io.BytesIO(body))
        return output.getvalue()


def test_exact_signed_pocket_and_prior_member_comparison(inputs):
    work,blobs,values=inputs;fake=Fake(blobs,values)
    result=r.measure(work,run=fake.run,prepare_anchor=fake.anchor,read_data_tar=fake.data)
    assert result["state"]=="SIGNED_ARCHIVE_MEMBER_PRIOR_OBSERVATION_MATCH_ONLY"
    assert result["all_signed_catalog_records_observed"] and result["all_prior_member_bytes_match"]
    assert result["packages"]["util-linux"]["published_digest_state"]=="NO_VERIFICADO"
    assert result["packages"]["util-linux"]["signed_catalog"]["sha256"]==sha(blobs["util-linux"])
    assert result["packages"]["apparmor"]["published_digest_state"]=="MATCH"
    assert result["loaded_policy_byte_identity"]==result["loaded_enforcing_transition"]=="NO_VERIFICADO"
    assert not result["namespace_execution_attempted"] and not result["release_authority"] and not result["automatic_go"]
    for pocket in r.POCKETS:
        config=(work/pocket/"apt.conf").read_text()
        assert 'Acquire::Check-Valid-Until "true";' in config and 'Acquire::Check-Date "true";' in config
        assert 'Acquire::https::AllowRedirect "false";' in config
        sources=(work/pocket/"sources.list").read_text()
        assert sources.count("signed-by=")==1 and r.SNAPSHOT_URL+" "+pocket+" main" in sources
    assert all(argv[0] in {"/usr/bin/apt-get","/usr/bin/apt-cache","/usr/bin/dpkg-deb"} and "install" not in argv for argv in fake.calls)


@pytest.mark.parametrize("defect",["version","path","published","deb","mode","duplicate","alias","symlink","member","pocket"])
def test_exact_archive_fail_closed_keeps_other_pocket_evidence(inputs,defect):
    work,blobs,values=inputs;fake=Fake(blobs,values,defect)
    result=r.measure(work,run=fake.run,prepare_anchor=fake.anchor,read_data_tar=fake.data)
    assert result["state"]=="BLOQUEADO" and not result["all_prior_member_bytes_match"]
    assert not result["automatic_go"] and result["packages"]["apparmor"]["state"]=="BLOQUEADO"
    assert result["packages"]["bubblewrap"]["state"]=="PRIOR_MEMBER_BYTES_MATCH_ONLY"
    assert "/outside" not in str(result) and "wrong member" not in str(result)


def test_context_rejects_token_or_wrong_image(capsys):
    good={"GITHUB_ACTIONS":"true","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_OS":"Linux","RUNNER_ARCH":"X64",
          "GITHUB_REPOSITORY":"mbalbo2023/Porota-trading","GITHUB_REPOSITORY_ID":"1338680554",
          "GITHUB_REF":"refs/heads/main","GITHUB_REF_PROTECTED":"true","GITHUB_EVENT_NAME":"push",
          "GITHUB_RUN_ATTEMPT":"1","GITHUB_SHA":"a"*40,"GITHUB_WORKFLOW_SHA":"a"*40,"GITHUB_RUN_ID":"123",
          "ImageOS":"ubuntu26","ImageVersion":"20261214.36.1"}
    assert r.checked_context(good)["source_sha"]=="a"*40
    for delta in ({"GITHUB_TOKEN":"secret-fixture"},{"ImageOS":"ubuntu24"},{"GITHUB_REF_PROTECTED":"false"}):
        with pytest.raises(r.measurement.MeasurementHold):r.checked_context({**good,**delta})
    assert r.main(["--unexpected","secret-fixture"])==79
    assert "secret-fixture" not in capsys.readouterr().out


def test_data_tar_reader_hard_bound_and_timeout_without_launch(tmp_path,monkeypatch):
    import os
    from types import SimpleNamespace
    for case in ("bound","timeout"):
        readfd,writefd=os.pipe()
        os.write(writefd,b"abcd");os.close(writefd)
        killed=[];waited=[]
        stdout=os.fdopen(readfd,"rb")
        fake=SimpleNamespace(stdout=stdout,pid=4321,wait=lambda timeout:waited.append(timeout) or 0)
        monkeypatch.setattr(r.subprocess,"Popen",lambda *a,**kw:fake)
        monkeypatch.setattr(r.os,"killpg",lambda *args:killed.append(args))
        monkeypatch.setattr(r,"MAX_DATA_TAR",3)
        if case=="timeout":
            monkeypatch.setattr(r.select,"select",lambda *args:([],[],[]))
        with pytest.raises(r.measurement.MeasurementHold,match="DATA_TAR_"+case.upper()):
            r._bounded_data_tar(tmp_path/"fixture.deb",cwd=tmp_path,env={},timeout=1)
        assert killed==[(4321,r.signal.SIGKILL)] and waited and stdout.closed

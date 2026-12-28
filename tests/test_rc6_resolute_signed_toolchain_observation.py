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


# Provider SBOM fixtures are synthetic. Production pins are independently
# acquired from the fixed public GitHub Runner Images release, not these rows.
_PROVIDER_IDS = {
    "apparmor": "SPDXRef-Package-deb-apparmor-0fd451d947f467c1",
    "bubblewrap": "SPDXRef-Package-deb-bubblewrap-b51d7d008f453f04",
    "python3.14-minimal": "SPDXRef-Package-deb-python3.14-minimal-da8dde7293c4d1dc",
    "util-linux": "SPDXRef-Package-deb-util-linux-f2dc2f74d61af390",
}
_PROVIDER_ROWS = {
    "/etc/apparmor.d/bwrap-userns-restrict": ("apparmor", "SPDXRef-File-etc-apparmor.d-bwrap-userns-restrict-0b124042991a6f95"),
    "/usr/bin/bwrap": ("bubblewrap", "SPDXRef-File-usr-bin-bwrap-53239e3d1d194775"),
    "/usr/bin/python3.14": ("python3.14-minimal", "SPDXRef-File-usr-bin-python3.14-b22a8935aab61e85"),
    "/usr/bin/setpriv": ("util-linux", "SPDXRef-File-usr-bin-setpriv-bfc394e1df07c101"),
    "/usr/bin/unshare": ("util-linux", "SPDXRef-File-usr-bin-unshare-99cf9f7946362abc"),
}


def _provider_fixture(tmp_path, monkeypatch, defect=None):
    import json
    import stat
    import zipfile

    context = {"run_id": 52242832684, "run_attempt": 1, "source_sha": "d" * 40}
    cap = {
        **context, "schema": r.capability.SCHEMA,
        "state": "RUNNER_CAPABILITY_OBSERVATION_ONLY_HOLD",
        "image": {"image_os": "UBUNTU26", "image_version": "20261214.36.1",
                  "os_release": "UBUNTU_26_04_RESOLUTE"},
        "files": {}, "packages": {}, "package_membership": {},
        "apparmor_enabled": "YES", "restrict_unprivileged_userns": "YES",
        "loaded_enforcing_transition": "NO_VERIFICADO", "automatic_go": False,
        "release_authority": False, "namespace_execution_attempted": False,
    }
    signed = {
        **context, "schema": r.SCHEMA, "state": "BLOQUEADO",
        "all_signed_catalog_records_observed": True,
        "all_signed_package_bytes_match": True,
        "all_prior_member_bytes_match": False,
        "packages": {}, "automatic_go": False, "release_authority": False,
        "namespace_execution_attempted": False, "installation_performed": False,
    }
    doc = {"spdxVersion": "SPDX-2.3", "SPDXID": "SPDXRef-DOCUMENT",
           "creationInfo": {"created": "2026-12-18T12:18:50Z"},
           "packages": [], "files": [], "relationships": []}
    # Large enough to straddle the scanner's bounded read windows. The fixture
    # does not require a complete parse of unrelated SBOM package records.
    for n in range(500):
        doc["packages"].append({"name": f"unrelated-{n}", "padding": "x" * 130})
    for package, spdx in _PROVIDER_IDS.items():
        version = r.PINS[package]["version"]
        doc["packages"].append({"name": package, "SPDXID": spdx,
                                "versionInfo": version, "filesAnalyzed": True})
        cap["packages"][package] = {"state": "INSTALLED_DB_OBSERVED_ONLY",
                                    "version": version, "architecture": "amd64"}
        signed["packages"][package] = {"state": "BLOQUEADO", "version": version,
            "archive_bytes_match_signed_catalog": True, "members": {}}
    for path, (package, spdx) in _PROVIDER_ROWS.items():
        provider_sha = sha(("provider-" + path).encode())
        ubuntu_sha = provider_sha if package == "apparmor" else sha(("ubuntu-" + path).encode())
        mode = r.MEMBERS[package][path]["mode"]
        doc["files"].append({"fileName": path[1:], "SPDXID": spdx,
                              "checksums": [{"algorithm": "SHA256", "checksumValue": provider_sha}]})
        doc["relationships"].append({"spdxElementId": _PROVIDER_IDS[package],
            "relatedSpdxElement": spdx, "relationshipType": "CONTAINS"})
        cap["files"][path] = {"state": "FILESYSTEM_OBSERVED_ONLY", "sha256": provider_sha,
                               "mode": mode, "owner_uid": 0, "size": 100}
        cap["package_membership"][path] = "LISTED"
        signed["packages"][package]["members"][path] = {
            "sha256": ubuntu_sha, "mode": mode, "uid": 0, "gid": 0, "size": 100,
            "prior_observed_sha256": provider_sha, "prior_observed_size": 100,
            "prior_member_bytes_match": package == "apparmor",
        }
    if defect == "duplicate":
        doc["files"].append(dict(doc["files"][0]))
    elif defect == "alias":
        doc["files"].append({**doc["files"][0], "fileName": "/" + doc["files"][0]["fileName"]})
    elif defect == "duplicate_id":
        doc["files"].append({**doc["files"][0], "fileName": "another/path"})
    elif defect == "reordered":
        doc["files"].append({"extra": "prefix", **doc["files"][0], "SPDXID": "Another-ID"})
    elif defect == "checksum":
        doc["files"][0]["checksums"] *= 2
    elif defect == "package_version":
        doc["packages"][-1]["versionInfo"] = "0.0"
    elif defect == "relationship":
        doc["relationships"][0]["spdxElementId"] = _PROVIDER_IDS["bubblewrap"]
    elif defect == "duplicate_relationship":
        doc["relationships"].append(dict(doc["relationships"][0]))
    elif defect == "missing":
        doc["files"].pop()
    elif defect == "run":
        signed["run_id"] += 1
    elif defect == "image":
        cap["image"]["image_version"] = "20261215.36.1"
    elif defect == "signed_missing":
        signed["packages"]["bubblewrap"]["archive_bytes_match_signed_catalog"] = False
    elif defect == "installed_drift":
        cap["files"]["/usr/bin/bwrap"]["sha256"] = "a" * 64
    elif defect == "prior_drift":
        signed["packages"]["bubblewrap"]["members"]["/usr/bin/bwrap"]["prior_observed_sha256"] = "b" * 64
    raw = json.dumps(doc, separators=(",", ":")).encode()
    if defect == "duplicate_key":
        raw = raw.replace(b'"fileName":"usr/bin/bwrap"', b'"fileName":"usr/bin/bwrap","fileName":"usr/bin/bwrap"', 1)
    path = tmp_path / "provider.zip"
    member = zipfile.ZipInfo("sbom.json" if defect != "wrong_zip_member" else "other.json")
    member.create_system = 3
    member.external_attr = (stat.S_IFREG | 0o644) << 16
    member.compress_type = zipfile.ZIP_DEFLATED
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(member, raw)
        if defect == "extra_zip_member":
            archive.writestr("extra", b"untrusted")
    digest = sha(path.read_bytes()) if defect != "wrong_digest" else "0" * 64
    monkeypatch.setattr(r, "PROVIDER_SBOM_ZIP_SHA256", digest, raising=False)
    monkeypatch.setattr(r, "PROVIDER_SBOM_ZIP_SIZE", path.stat().st_size, raising=False)
    monkeypatch.setattr(r, "PROVIDER_SBOM_JSON_SIZE", len(raw), raising=False)
    # Make chunk boundaries small without touching the per-row bound.
    monkeypatch.setattr(r, "PROVIDER_SCAN_CHUNK", 137, raising=False)
    return path, cap, signed


def test_provider_sbom_three_way_reconciles_but_never_authorizes(tmp_path, monkeypatch):
    path, cap, signed = _provider_fixture(tmp_path, monkeypatch)
    result = r.compare_provider_sbom(path, cap, signed)
    assert result["state"] == "BLOQUEADO"
    assert result["reason"] == "PROVIDER_PIN_RECONCILED_HOLD"
    assert result["provider_zip_identity_match"] is True
    assert result["all_provider_rows_observed"] is True
    assert result["all_installed_match_provider"] is True
    assert result["all_installed_match_ubuntu"] is False
    assert result["provider_rows_matching_installed"] == 5
    assert result["ubuntu_rows_matching_installed"] == 1
    assert result["provider_rows_differing_from_ubuntu"] == 4
    assert set(result["members"]) == set(_PROVIDER_ROWS)
    assert result["members"]["/usr/bin/bwrap"]["provider_matches_installed"] is True
    assert result["members"]["/usr/bin/bwrap"]["provider_matches_ubuntu"] is False
    assert result["receipt_authentication"] == result["loaded_enforcing_transition"] == "NO_VERIFICADO"
    assert result["namespace_capability"] == result["runtime"] == "NO_VERIFICADO"
    assert not result["namespace_execution_attempted"] and not result["release_authority"] and not result["automatic_go"]


@pytest.mark.parametrize("defect", ["duplicate", "alias", "duplicate_id", "reordered", "checksum", "package_version",
    "relationship", "duplicate_relationship", "missing", "duplicate_key", "run", "image",
    "signed_missing", "prior_drift", "wrong_zip_member", "extra_zip_member", "wrong_digest"])
def test_provider_sbom_failclosed_never_reports_partial_match_as_full(tmp_path, monkeypatch, defect):
    path, cap, signed = _provider_fixture(tmp_path, monkeypatch, defect)
    result = r.compare_provider_sbom(path, cap, signed)
    assert result["state"] == "BLOQUEADO" and result["reason"] != "PROVIDER_PIN_RECONCILED_HOLD"
    assert not result["all_installed_match_provider"] and not result["automatic_go"]
    assert not result["release_authority"] and not result["namespace_execution_attempted"]
    assert result["loaded_enforcing_transition"] == "NO_VERIFICADO"
    assert "untrusted" not in str(result)


def test_provider_installed_drift_is_observed_and_still_hold(tmp_path, monkeypatch):
    path, cap, signed = _provider_fixture(tmp_path, monkeypatch, "installed_drift")
    result = r.compare_provider_sbom(path, cap, signed)
    assert result["state"] == "BLOQUEADO" and result["all_provider_rows_observed"]
    assert not result["all_installed_match_provider"] and result["provider_rows_matching_installed"] == 4
    assert result["members"]["/usr/bin/bwrap"]["provider_matches_installed"] is False
    assert result["automatic_go"] is False and result["release_authority"] is False

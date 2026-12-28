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


# Static ELF fixtures: never launch, rely on ELF declarations, or read real tools.
def _elf_fixture(*, text=b'ABCD', debug=b'DEBUG', build=b'B'*20):
    import struct
    names=b'\0.note.gnu.build-id\0.text\0.debug_info\0.shstrtab\0.bss\0'
    raw=bytearray(0x200+6*64)
    ident=b'\x7fELF\x02\x01\x01'+b'\0'*9
    struct.pack_into('<16sHHIQQQIHHHHHH',raw,0,ident,3,62,1,0x140,64,0x200,0,64,56,2,64,6,4)
    struct.pack_into('<IIQQQQQQ',raw,64,1,5,0,0,0,0x160,0x180,0x1000)
    note=struct.pack('<III',4,len(build),3)+b'GNU\0'+build
    struct.pack_into('<IIQQQQQQ',raw,120,4,4,0x100,0x100,0x100,len(note),len(note),4)
    raw[0x100:0x100+len(note)]=note
    raw[0x140:0x140+len(text)]=text
    raw[0x180:0x180+len(names)]=names
    raw[0x1c0:0x1c0+len(debug)]=debug
    sections=[(b'.note.gnu.build-id',7,2,0x100,0x100,len(note),4),
              (b'.text',1,6,0x140,0x140,len(text),4),
              (b'.debug_info',1,0,0,0x1c0,len(debug),1),
              (b'.shstrtab',3,0,0,0x180,len(names),1),
              (b'.bss',8,3,0x160,0x160,0x20,8)]
    for index,(name,kind,flags,addr,offset,size,align) in enumerate(sections,1):
        struct.pack_into('<IIQQQQIIQQ',raw,0x200+index*64,names.index(name),kind,flags,addr,offset,size,0,0,align,0)
    return bytes(raw)


def test_static_elf_discriminates_load_and_nonload_bytes_without_execution():
    orig=r._static_tool_elf(_elf_fixture())
    debug=r._static_tool_elf(_elf_fixture(debug=b'OTHER'))
    code=r._static_tool_elf(_elf_fixture(text=b'WXYZ'))
    note=r._static_tool_elf(_elf_fixture(build=b'C'*20))
    assert orig['gnu_build_id']=='42'*20 and note['gnu_build_id']=='43'*20
    assert orig['fixed_section_sha256']['.text']==sha(b'ABCD')
    assert orig['load_payload_sha256']==debug['load_payload_sha256']
    assert orig['section_payload_sha256']!=debug['section_payload_sha256']
    assert orig['load_layout_sha256']==code['load_layout_sha256']
    assert orig['load_payload_sha256']!=code['load_payload_sha256']
    assert orig['all_segment_payload_sha256']!=note['all_segment_payload_sha256']
    assert orig['file_sha256']==sha(_elf_fixture())
    assert 'DEBUG' not in str(orig) and 'ABCD' not in str(orig)


@pytest.mark.parametrize('defect', ['class','phnum','shnum','shoff','overlap','name_offset','note_type',
                                    'note_duplicate','note_outside_segment','load_bounds','missing_load'])
def test_static_elf_rejects_ambiguous_or_unbounded_shapes(defect):
    import struct
    raw=bytearray(_elf_fixture())
    changes={'class':(4,'<B',1),'phnum':(56,'<H',0xffff),'shnum':(60,'<H',0xffff),
             'shoff':(40,'<Q',len(raw)-10),'overlap':(0x200+3*64+24,'<Q',0x140),
             'name_offset':(0x200+3*64,'<I',0xffffffff),'note_type':(0x108,'<I',2),
             'note_duplicate':(0x200+3*64,'<I',1),'note_outside_segment':(120+8,'<Q',0x140),
             'load_bounds':(64+32,'<Q',len(raw)+1),'missing_load':(64,'<I',6)}
    offset,fmt,value=changes[defect]
    struct.pack_into(fmt,raw,offset,value)
    with pytest.raises(r.measurement.MeasurementHold):
        r._static_tool_elf(bytes(raw))


def _elf_inputs(inputs):
    work,blobs,values=inputs
    installed={}
    for package,paths in r.MEMBERS.items():
        for path,pin in paths.items():
            if path not in r.capability.TOOL_PACKAGES:
                continue
            values[path]=_elf_fixture()
            installed[path]=_elf_fixture(debug=b'OTHER')
            # Prior observation is not an approval and deliberately differs from the signed member.
            pin.update(sha256=sha(installed[path]),size=len(installed[path]))
    def read(path):
        raw=installed[path]
        return {'state':'FILESYSTEM_OBSERVED_ONLY','owner_uid':0,'mode':'0755',
                'sha256':sha(raw),'size':len(raw)},raw
    return work,blobs,values,installed,read


def test_signed_elf_differential_reuses_one_archive_pass_preserving_hold(inputs):
    work,blobs,values,installed,read=_elf_inputs(inputs)
    fake=Fake(blobs,values)
    seen=[];archives=[]
    def archive(deb,**kw):
        archives.append(deb.parent.name)
        return fake.data(deb,**kw)
    def fixed(path):
        seen.append(path)
        return read(path)
    result=r.measure(work,run=fake.run,prepare_anchor=fake.anchor,read_data_tar=archive,read_installed_elf=fixed)
    assert sorted(archives)==sorted(r.PINS)
    assert result['all_signed_package_bytes_match'] and not result['all_prior_member_bytes_match']
    assert result['state']=='BLOQUEADO'
    diff=result['elf_differential']
    assert diff['all_fixed_elf_pairs_observed'] and diff['state']=='STATIC_DIFFERENTIAL_OBSERVED_ONLY_HOLD'
    assert set(diff['members'])==set(r.capability.TOOL_PACKAGES)==set(seen) and len(seen)==4
    for path,row in diff['members'].items():
        assert row['state']=='STATIC_DIFFERENTIAL_OBSERVED_ONLY'
        assert row['installed']['file_sha256']==sha(installed[path])
        assert row['signed_member']['file_sha256']==sha(values[path])
        assert row['same_gnu_build_id'] and row['same_load_payload'] and not row['same_section_payload']
    assert diff['binary_transformation_cause']==diff['loaded_policy_byte_identity']==diff['runner_custody']=='NO_VERIFICADO'
    assert not result['namespace_execution_attempted'] and not result['automatic_go'] and not result['release_authority']
    assert sum(argv[:2]==['/usr/bin/apt-get','download'] for argv in fake.calls)==len(r.PINS)
    assert len(str(result))<r.MAX_RECEIPT


@pytest.mark.parametrize('defect',['installed_drift','installed_metadata','installed_bad_elf','signed_bad_elf','archive_drift'])
def test_differential_no_pair_on_drift_or_malformed_elf(inputs,defect):
    work,blobs,values,installed,read=_elf_inputs(inputs)
    path='/usr/bin/bwrap'
    if defect=='installed_bad_elf':
        installed[path]=b'not ELF';r.MEMBERS['bubblewrap'][path].update(sha256=sha(installed[path]),size=len(installed[path]))
    elif defect=='signed_bad_elf':
        values[path]=b'not ELF'
    fake=Fake(blobs,values);seen=[]
    def fixed(target):
        seen.append(target)
        row,body=read(target)
        if target==path and defect=='installed_drift':
            body=_elf_fixture(text=b'WXYZ');row.update(sha256=sha(body),size=len(body))
        elif target==path and defect=='installed_metadata':
            row['sha256']='a'*64
        return row,body
    def archive(deb,**kw):
        data=fake.data(deb,**kw)
        if defect=='archive_drift' and deb.parent.name=='bubblewrap':
            deb.write_bytes(b'changed')
        return data
    result=r.measure(work,run=fake.run,prepare_anchor=fake.anchor,read_data_tar=archive,read_installed_elf=fixed)
    diff=result['elf_differential']
    assert not diff['all_fixed_elf_pairs_observed'] and diff['state']=='BLOQUEADO'
    assert diff['members'][path]['state']=='BLOQUEADO' and 'signed_member' not in diff['members'][path]
    assert not result['release_authority'] and not result['automatic_go']
    assert diff['binary_transformation_cause']=='NO_VERIFICADO'
    if defect=='archive_drift':
        assert not result['all_signed_package_bytes_match']
        assert path not in seen
    else:
        assert result['all_signed_package_bytes_match']


def test_static_elf_prohibits_overlapping_hash_amplification_before_hashing(monkeypatch):
    import struct
    original=_elf_fixture()
    # Enlarge the file and give .text/.debug_info the same large in-file bytes.
    # The second declared payload exceeds the cumulative file-size budget.
    shoff=0x2000;payload_size=shoff-0x200
    raw=bytearray(original[:0x200]+b'x'*payload_size+original[0x200:])
    struct.pack_into('<Q',raw,40,shoff)
    for section in (2,3):
        struct.pack_into('<QQ',raw,shoff+section*64+24,0x200,payload_size)
    seen=[];real_sha=hashlib.sha256
    def spy(data=b''):
        if len(data)>=payload_size:
            seen.append(len(data))
        return real_sha(data)
    monkeypatch.setattr(r.hashlib,'sha256',spy)
    with pytest.raises(r.measurement.MeasurementHold):
        r._static_tool_elf(bytes(raw))
    assert seen==[payload_size]


def test_static_elf_segment_hash_budget_rejected_before_second_segment(monkeypatch):
    seen=[];real_sha=hashlib.sha256
    def spy(data=b''):
        seen.append(len(data))
        return real_sha(data)
    monkeypatch.setattr(r.hashlib,'sha256',spy)
    monkeypatch.setattr(r,'MAX_ELF_SEGMENT_HASH_BYTES',0x160)
    with pytest.raises(r.measurement.MeasurementHold):
        r._static_tool_elf(_elf_fixture())
    assert seen==[0x160]


def test_main_only_exact_image_uses_fixed_reader_without_new_acquisition(monkeypatch,capsys):
    import json
    observed=[]
    def fake_measure(work,**kw):
        observed.append(kw)
        return r._base()
    monkeypatch.setattr(r,'checked_context',lambda env:{'run_id':1,'run_attempt':1})
    monkeypatch.setattr(r,'measure',fake_measure)
    monkeypatch.setenv('ImageVersion','20261214.36.1')
    assert r.main([])==79
    assert observed[-1]=={'read_installed_elf':r.capability._fixed_file}
    assert not json.loads(capsys.readouterr().out)['release_authority']
    monkeypatch.setenv('ImageVersion','20261215.36.1')
    assert r.main([])==79
    report=json.loads(capsys.readouterr().out)
    assert observed[-1]=={'read_installed_elf':None}
    assert report['elf_differential']['reason']=='EXACT_IMAGE_NOT_OBSERVED'
    assert not report['elf_differential']['all_fixed_elf_pairs_observed']

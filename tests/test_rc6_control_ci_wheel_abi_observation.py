"""Synthetic ELF and exact wheel transactions; never execute payload."""
import hashlib
import base64
import io
import json
from contextlib import contextmanager
from pathlib import Path
import struct
import sys
import zipfile

import pytest

from scripts import rc6_control_ci_wheel_acquisition as acquisition
from scripts import rc6_control_ci_wheelhouse as wheelhouse


def elf_hash(raw):
    value = 0
    for char in raw:
        value = (value << 4) + char
        high = value & 0xf0000000
        if high:
            value ^= high >> 24
        value &= ~high
    return value


def payload(soname="libfixture.so.1", defect=None):
    data = bytearray(2048)
    data[:16] = bytes.fromhex("7f454c46020101") + bytes(9)
    struct.pack_into("<HHI", data, 16, 3, 62, 1)
    struct.pack_into("<Q", data, 32, 64)
    struct.pack_into("<HHH", data, 52, 64, 56, 2)
    dynstr = bytearray(1)
    names = {}
    for name in ("libc.so.6", soname, "$ORIGIN/../lib", "GLIBC_2.34", "FIXTURE_1.0"):
        names[name] = len(dynstr)
        dynstr.extend(name.encode() + bytes(1))
    data[0x400:0x400 + len(dynstr)] = dynstr
    tags = [(1, names["libc.so.6"]), (5, 0x1400), (10, len(dynstr)),
            (14, names[soname]), (29, names["$ORIGIN/../lib"]),
            (0x6ffffffe, 0x1500), (0x6fffffff, 1), (0x6ffffffc, 0x1580),
            (0x6ffffffd, 1)]
    if defect == "need-count":
        tags[-3] = (0x6fffffff, 255)
    if defect == "missing-need-address":
        tags = [(tag, value) for tag, value in tags if tag != 0x6ffffffe]
    if defect == "duplicate-soname":
        tags.append((14, names[soname]))
    if defect == "unknown-loader-tag":
        tags.append((0x7ffffffd, 1))
    tags.append((0, 0))
    struct.pack_into("<IIQQQQQQ", data, 64, 1, 4, 0, 0x1000, 0, len(data), len(data), 0x1000)
    struct.pack_into("<IIQQQQQQ", data, 120, 2, 4, 0x200, 0x1200, 0,
                     len(tags)*16, len(tags)*16, 8)
    for index, (tag, value) in enumerate(tags):
        struct.pack_into("<qQ", data, 0x200 + index*16, tag, value)
    struct.pack_into("<HHIII", data, 0x500, 1, 1,
                     names[soname] if defect == "foreign-provider" else names["libc.so.6"],
                     16, 0 if defect != "need-next" else 32)
    struct.pack_into("<IHHII", data, 0x510,
                     0 if defect == "version-hash" else elf_hash(b"GLIBC_2.34"), 0, 2,
                     names["GLIBC_2.34"], 0 if defect != "aux-next" else 16)
    struct.pack_into("<HHHHIII", data, 0x580, 1, 0, 3, 1,
                     elf_hash(b"FIXTURE_1.0"), 20, 0)
    struct.pack_into("<II", data, 0x594, names["FIXTURE_1.0"], 0)
    if defect == "machine":
        struct.pack_into("<H", data, 18, 183)
    return bytes(data)


def test_static_elf_soname_and_gnu_version_requirements_and_definitions():
    raw = payload()
    out = acquisition._static_wheel_elf(raw)
    assert out["format"] == "ELF64_LE_X86_64"
    assert out["kind"] == "ET_DYN"
    assert out["soname"] == "libfixture.so.1"
    assert out["needed"] == {"libc.so.6": {"versions": ["GLIBC_2.34"]}}
    assert out["defined_versions"] == ["FIXTURE_1.0"]
    assert out["version_need_rows"] == [{"soname":"libc.so.6","version":"GLIBC_2.34","index":2,"weak":False}]
    assert out["runpath"] == ["$ORIGIN/../lib"]
    assert out["interpreter"] is None
    assert out["unsupported_loader_features"] == []
    assert out["sha256"] == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize("defect", ["need-count", "missing-need-address", "duplicate-soname",
                                    "foreign-provider", "need-next", "version-hash", "aux-next", "machine"])
def test_malformed_extended_elf_tables_fail_closed(defect):
    with pytest.raises(wheelhouse.WheelhouseHold):
        acquisition._static_wheel_elf(payload(defect=defect))


def test_loader_alteration_is_observed_but_never_approved():
    out = acquisition._static_wheel_elf(payload(defect="unknown-loader-tag"))
    assert out["unsupported_loader_features"]


def wheels(tmp_path, monkeypatch, defect=None):
    published = (Path(__file__).resolve().parents[1] / wheelhouse.LOCK).read_text()
    originals = wheelhouse.load_proposed_lock()
    contents = {}
    for filename, pin in originals.items():
        name, version = pin["name"], pin["version"]
        dist = f"{name.replace('-', '_')}-{version}.dist-info"
        pure = pin["tags"] == ["py3-none-any"]
        members = {f"{dist}/METADATA": f"Metadata-Version: 2.3\nName: {name}\nVersion: {version}\n\n".encode(),
                   f"{dist}/WHEEL": ("Wheel-Version: 1.0\nRoot-Is-Purelib: " +
                                    ("true" if pure else "false") + "\n" +
                                    "".join(f"Tag: {t}\n" for t in pin["tags"])).encode()}
        if pure:
            members[f"{name}/__init__.py"] = b"# synthetic only"
        elif not (name == "cffi" and defect == "native-missing"):
            body = payload("libduplicate.so.1" if defect == "duplicate-soname" else "lib"+name+".so.1")
            if name == "cffi" and defect == "native-not-elf":
                body = b"not an ELF"
            members[f"{name}/_native.so"] = body
        if name == "pytest" and defect == "pure-elf-hidden":
            members["pytest/hidden.dat"] = payload()
        if name == "cffi" and defect == "hidden-elf":
            members["cffi/extra.dat"] = payload("libextra.so.1")
        records = []
        for path, body in members.items():
            d = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode().rstrip("=")
            if name == "cffi" and defect == "record-elf-drift" and path.endswith(".so"):
                d = "a"*43
            records.append(f"{path},sha256={d},{len(body)}\n")
        records.append(f"{dist}/RECORD,,\n")
        members[f"{dist}/RECORD"] = "".join(records).encode()
        stream = io.BytesIO()
        with zipfile.ZipFile(stream,"w",compression=zipfile.ZIP_DEFLATED) as archive:
            for path, body in members.items():
                archive.writestr(path,body)
        raw = stream.getvalue()
        contents[filename] = raw
        published = published.replace(pin["sha256"], hashlib.sha256(raw).hexdigest())
    lock = tmp_path / wheelhouse.LOCK
    lock.parent.mkdir()
    lock.write_text(published)
    monkeypatch.setattr(wheelhouse, "LOCK_SHA256", hashlib.sha256(lock.read_bytes()).hexdigest())
    rows = wheelhouse.load_proposed_lock(tmp_path)
    calls = []
    paths = {filename: "/packages/ab/cd/" + "e"*60 + "/" + filename for filename in rows}
    class Response:
        status = 200
        def __init__(self, raw):
            self.stream = io.BytesIO(raw)
            self.headers = {"Content-Length": str(len(raw))}
        def read1(self, amount):
            return self.stream.read(amount)
    @contextmanager
    def get(host,path,accept):
        calls.append((host,path))
        if host == acquisition.METADATA_HOST:
            filename,pin=next((name,row) for name,row in rows.items()
                              if path == f"/pypi/{row['name']}/{row['version']}/json")
            body = json.dumps({"info":{"name":pin["name"],"version":pin["version"]},
                               "urls":[{"filename":filename,"size":len(contents[filename]),
                                        "packagetype":"bdist_wheel","yanked":False,
                                        "digests":{"sha256":pin["sha256"]},
                                        "url":"https://"+acquisition.FILE_HOST+paths[filename]}]}).encode()
        else:
            filename=next(name for name,p in paths.items() if p==path)
            body=contents[filename]
        yield Response(body)
    monkeypatch.setattr(acquisition, "_get", get)
    return calls


def test_optional_same_verified_transaction_observes_members_without_new_get(tmp_path, monkeypatch):
    calls = wheels(tmp_path, monkeypatch, "hidden-elf")
    out = acquisition.acquire_proposed_control_wheels(tmp_path / "stage", policy_root=tmp_path, observe_abi=True)
    assert out["status"] == "ACQUIRED_WHEEL_CONTENT_MATCH_ONLY"
    assert len(calls) == 18
    abi = out["wheel_abi_observation"]
    assert abi["state"] == "STATIC_CANDIDATE_ONLY"
    assert abi["wheel_count"] == 9
    assert abi["elf_count"] == 4
    assert abi["lock_sha256"] == out["lock_sha256"]
    assert abi["external_requirements"] == {"libc.so.6": ["GLIBC_2.34"]}
    assert abi["decision"] == "HOLD"
    assert abi["dynamic_linkage"] == "NO_VERIFICADO"
    assert abi["provider_resolution"] == "NO_VERIFICADO"
    for key in ("runtime_verified","release_authority","physical_custody_certified","artifact_admission",
                "automatic_go","independent_approval","payload_execution_performed"):
        assert abi[key] is False
    assert any(m["path"] == "cffi/extra.dat" for w in abi["wheels"] for m in w["elf_members"])
    assert all(m["record_content_match"] for w in abi["wheels"] for m in w["elf_members"])


@pytest.mark.parametrize("defect", ["native-missing","native-not-elf","pure-elf-hidden","record-elf-drift",
                                    "duplicate-soname"])
def test_optional_observer_rejects_bad_member_and_cleanup_occurs(tmp_path, monkeypatch, defect):
    calls = wheels(tmp_path, monkeypatch, defect)
    target = tmp_path / "stage"
    with pytest.raises(wheelhouse.WheelhouseHold):
        acquisition.acquire_proposed_control_wheels(target, policy_root=tmp_path, observe_abi=True)
    assert len(calls) == 18
    assert not target.exists()


def test_default_does_not_observe_or_change_existing_receipt(tmp_path, monkeypatch):
    calls = wheels(tmp_path, monkeypatch, "native-missing")
    out = acquisition.acquire_proposed_control_wheels(tmp_path/"stage", policy_root=tmp_path)
    assert out["status"] == "ACQUIRED_WHEEL_CONTENT_MATCH_ONLY"
    assert "wheel_abi_observation" not in out
    assert len(calls) == 18


def test_cli_opt_in_emits_actual_observation_then_discards_private_stage(tmp_path, monkeypatch):
    from scripts import rc6_hosted_toolchain_measurement as measurement
    calls = wheels(tmp_path, monkeypatch)
    stages = []
    real_acquire = acquisition.acquire_proposed_control_wheels
    def acquire(stage, *, observe_abi=False):
        assert observe_abi is True
        stages.append(stage)
        return real_acquire(stage, policy_root=tmp_path, observe_abi=observe_abi)
    monkeypatch.setattr(acquisition, "acquire_proposed_control_wheels", acquire)
    monkeypatch.setattr(measurement, "context", lambda env: {"run_id":42})
    monkeypatch.setattr(measurement, "gate_host", lambda stage, coords: None)
    out = tmp_path / "receipt.json"
    monkeypatch.setattr(sys, "argv", ["observe", "--observe-abi", "--output", str(out)])
    assert acquisition.main() == 0
    assert len(calls)==18 and len(stages)==1 and not stages[0].parent.exists()
    receipt = json.loads(out.read_text())
    assert receipt["stage_discarded"] is True
    assert receipt["wheel_abi_observation"]["elf_count"] == 3
    assert receipt["wheel_abi_observation"]["decision"] == "HOLD"


def test_non_boolean_opt_in_fails_before_network(tmp_path, monkeypatch):
    calls=[]
    monkeypatch.setattr(acquisition,"_get",lambda *a: calls.append(a))
    with pytest.raises(wheelhouse.WheelhouseHold,match="ABI_OPTION"):
        acquisition.acquire_proposed_control_wheels(tmp_path/"stage",observe_abi="false")
    assert not calls and not (tmp_path/"stage").exists()


@pytest.mark.parametrize("bound", ["ABI_MAX_TOTAL_EXPANDED","ABI_MAX_TOTAL_MEMBERS","ABI_MAX_ELF",
                                   "ABI_MAX_ELF_BYTES","ABI_MAX_RECEIPT"])
def test_observation_bounds_cannot_be_bypassed_and_failure_discards_stage(tmp_path, monkeypatch, bound):
    calls = wheels(tmp_path, monkeypatch)
    monkeypatch.setattr(acquisition,bound,1)
    target=tmp_path/"stage"
    with pytest.raises(wheelhouse.WheelhouseHold):
        acquisition.acquire_proposed_control_wheels(target,policy_root=tmp_path,observe_abi=True)
    assert len(calls)==18 and not target.exists()

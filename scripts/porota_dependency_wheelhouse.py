#!/usr/bin/env python3
"""Frozen offhost RC6 input artifact manifest; source builds only offline."""
from __future__ import annotations
import argparse
import concurrent.futures
import hashlib
import importlib.metadata
import importlib.util
from importlib.machinery import PathFinder
import json
import os
import stat
import time
import pathlib
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from urllib.parse import urlparse
from urllib.request import Request, HTTPRedirectHandler, build_opener
import zipfile

from pip._vendor.packaging.tags import sys_tags
from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
from pip._vendor.packaging.version import Version

SHA = re.compile(r"[a-f0-9]{64}\Z")
NAME = re.compile(r"[A-Za-z0-9_.-]+==[^\s;,=]+\Z")
FILE = re.compile(r"[A-Za-z0-9_+.!-]+\.(?:whl|tar\.gz)\Z")
SOURCE = {
    ("ta", "0.11.0"): ("reviewed_pure_sdist", "de86af43418420bd6b088a2ea9b95483071bf453c522a8441bc2f12bcf8493fd"),
    ("msgpack", "1.0.2"): ("reviewed_native_sdist", "fae04496f5bc150eefad4e9571d1a76c55d021325dcd484ce45065ebbdd00984"),
}
# This is not a runtime dependency set: archive sources are admitted only
# for the explicit offhost fixture profile and never enter its runtime lock.
ARCHIVE_SOURCE = {
    ("ppi-client", "1.3.0"): ("reviewed_pure_sdist", "a930f7f4cc2531515c4e101c467126bf78d905880475b558ab1444461025d3eb"),
    ("signalrcoreppi", "0.9.2"): ("reviewed_pure_sdist", "d3968eefac13f1c55313987cd77d4633cd2518efe8b341349e8ae8becc6bd091"),
}
# Exclusive of retained runtime roots, but required by the pinned PPI fixture SDK.
ARCHIVE_WHEELS = {
    "requests-toolbelt": ("1.0.0", "cccfdd665f0a24fcf4726e690f65639d272bb0637b9b92dfd91a5568ccf6bd06"),
}
ARCHIVE_PINS = {**dict(ARCHIVE_SOURCE.keys()), **{n: v for n, (v, _) in ARCHIVE_WHEELS.items()}}
ARCHIVE_NAMES = frozenset(ARCHIVE_PINS)
ARCHIVE_BUILD_SUPPORT = {
    "packaging": ("26.3", "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c"),
    "setuptools": ("84.2.1", "ca140b45d5325a9478f880e351484f62fef15f336462e449ca0c03c873d589c2"),
}
QUALIFICATION_ANCESTOR = {
    "artifact_id": 17481514403,
    "artifact_sha256": "16475f93be1fbc48a27dc47dc0deef1212740c2d0be920009297ac41a7dfabd5",
    "manifest_sha256": "24824e5197db374970f3d18346dc36dbd4a7a90ce7ab54f5089468986e42dd83",
    "lock_sha256": "a1c8759f5160b8b2c1bb2afd48e5aa92fa89c650dc5555b718c0367eef258605",
    "runtime_count": 155,
}
BUILD = ("wheel", "0.48.0", "3217dcc807155e45db462d7ef2431f5ddda0d7273b700d05a67b271ceb1287ab")
TARGET = "3.12.16"
# Exact exclusive closure of the retired graph, calculated from verified
# CP312 wheel METADATA. A mutated equal-count lock must not reintroduce it.
RETIRED_GRAPH_NAMES = frozenset({
    "jsonpatch", "jsonpointer", "langchain-core", "langchain-protocol",
    "langgraph", "langgraph-checkpoint", "langgraph-prebuilt", "langgraph-sdk",
    "langsmith", "ormsgpack", "requests-toolbelt", "uuid-utils", "xxhash", "zstandard",
})
RUNTIME_COUNT = 139
PROFILES = {"runtime": ("runtime-no-retired-sdk", RUNTIME_COUNT),
            "archive": ("archive-sdk-fixtures", len(ARCHIVE_NAMES))}
ARCHIVE_DIR = pathlib.Path("tests/fixtures/archive")
SDK_MODULES = ("ppi_client", "signalrcore", "signalrcoreppi", "requests_toolbelt")

def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def pins(path):
    result = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        assert NAME.fullmatch(line), f"NONEXACT_LOCK:{line}"
        n, v = line.split("==")
        n = canonicalize_name(n)
        assert n not in result
        Version(v)
        result[n] = v
    return result

def check_url(url, filename):
    p = urlparse(url)
    assert p.scheme == "https" and p.netloc == "files.pythonhosted.org"
    assert not p.params and not p.query and not p.fragment
    assert p.path.startswith("/packages/") and p.path.rsplit("/", 1)[-1] == filename

def _profile_records(d, profile):
    assert profile in PROFILES, "UNKNOWN_DEPENDENCY_PROFILE"
    if profile == "runtime":
        assert "archive" not in d and "build_support" not in d, "ARCHIVE_INPUT_IN_RUNTIME"
        return d["runtime"], {}
    assert "runtime" not in d, "RUNTIME_INPUT_IN_ARCHIVE"
    return d["archive"], d["build_support"]

def _input_records(d, profile):
    records, support = _profile_records(d, profile)
    return [*records.values(), *support.values(), d["build_tool"]]

def _runtime_pins(lock):
    expected = pins(lock)
    assert len(expected) == RUNTIME_COUNT and (ARCHIVE_NAMES | RETIRED_GRAPH_NAMES).isdisjoint(expected), "RUNTIME_LOCK_PROFILE_MISMATCH"
    return expected

def _archive_pins(lock):
    expected = pins(lock)
    assert expected == ARCHIVE_PINS, "ARCHIVE_LOCK_PROFILE_MISMATCH"
    return expected

def manifest(lock, record_path, profile="runtime"):
    d = json.loads(record_path.read_text())
    assert d["schema"] == 1 and d["target"] == "linux-amd64-cp312" and d["python"] == TARGET
    assert profile in PROFILES and d["profile"] == PROFILES[profile][0], "DEPENDENCY_PROFILE_MISMATCH"
    assert d["qualification_ancestor"] == QUALIFICATION_ANCESTOR, "QUALIFICATION_ANCESTOR_MISMATCH"
    assert "qualification_artifact_id" not in d and "qualification_artifact_sha256" not in d
    expected_qualification = ("DERIVED_FROM_QUALIFIED_INPUTS_REQUIRES_EXACT_IMAGE_GATE" if profile == "runtime"
                              else "ARCHIVAL_FIXTURE_OVERLAY_FROM_QUALIFIED_INPUTS")
    assert d["qualification"] == expected_qualification
    records, support = _profile_records(d, profile)
    expected = _runtime_pins(lock) if profile == "runtime" else _archive_pins(lock)
    sources = SOURCE if profile == "runtime" else ARCHIVE_SOURCE
    assert d["status"] == "SHA256_VERIFIED" and len(records) == PROFILES[profile][1]
    assert {n:r["version"] for n,r in records.items()} == expected
    assert d["msgpack_backend"] == "msgpack.fallback"
    tool = d["build_tool"]
    assert (tool["name"], tool["version"], tool["sha256"]) == BUILD and tool["kind"] == "wheel"
    assert "wheel" not in records and "wheel" not in support
    if profile == "archive":
        assert {n: (records[n]["version"], records[n]["sha256"]) for n in ARCHIVE_WHEELS} == ARCHIVE_WHEELS
        assert all(records[n]["kind"] == "wheel" for n in ARCHIVE_WHEELS)
        assert set(support) == set(ARCHIVE_BUILD_SUPPORT)
        assert {n:(r["version"],r["sha256"]) for n,r in support.items()} == ARCHIVE_BUILD_SUPPORT
        assert all(r["kind"] == "wheel" for r in support.values())
    seen = set()
    tags = set(sys_tags())
    for n,r in [*records.items(),*support.items(),(tool["name"],tool)]:
        f, v, h, size = r["file"], r["version"], r["sha256"], r["size"]
        assert n == r["name"] and n == canonicalize_name(n)
        assert FILE.fullmatch(f) and SHA.fullmatch(h) and f not in seen
        assert type(size) is int and 0 < size <= 320*1024**2
        seen.add(f)
        check_url(r["url"], f)
        if r["kind"] == "wheel":
            wn,wv,_,wt = parse_wheel_filename(f)
            assert wn == n and wv == Version(v)
            assert tags.intersection(wt), f"INCOMPATIBLE_WHEEL:{f}"
        else:
            assert f.endswith(".tar.gz") and sources[(n,v)] == (r["kind"],h)
    assert {n for n,r in records.items() if r["kind"] != "wheel"} == {n for n,_ in sources}
    assert sum(r["size"] for r in _input_records(d, profile)) == d["bytes"] <= 2*1024**3
    return d

class ExactRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl, path_filename(req.full_url))
        return super().redirect_request(req, fp, code, msg, headers, newurl)

def path_filename(url):
    return urlparse(url).path.rsplit("/", 1)[-1]

def acquire(r, root):
    target = root/r["file"]
    h=hashlib.sha256(); total=0
    with build_opener(ExactRedirect()).open(Request(r["url"],headers={"User-Agent":"Porota-frozen-wheelhouse/1"}),timeout=45) as source, target.open("xb") as dest:
        check_url(source.geturl(),r["file"])
        while data:=source.read(1024*1024):
            total += len(data); assert total <= r["size"]
            dest.write(data); h.update(data)
    assert total == r["size"] and h.hexdigest() == r["sha256"]

def acquire_input(record, downloads, cache=None):
    """Restore only exact manifest-pinned input bytes into fresh scratch.

    The optional restored cache is untrusted and read-only. Never execute cached
    content, reuse a venv, or treat a cache hit as a release receipt. Generated
    wheels are still built offline by build(), which rechecks every input hash.
    The caller supplies a private downloads directory and a separate cache root.
    """
    filename = record["file"]
    if (not isinstance(filename, str) or not FILE.fullmatch(filename)
            or not isinstance(record["sha256"], str) or not SHA.fullmatch(record["sha256"])
            or type(record["size"]) is not int or not 0 < record["size"] <= 320 * 1024**2):
        raise ValueError("DEPENDENCY_CACHE_INPUT_INVALID")
    target = pathlib.Path(downloads) / filename
    # Never overwrite a previous download (even if its name is valid).
    if os.path.lexists(target):
        raise FileExistsError(target)
    if cache is not None:
        directory_fd = source_fd = None
        created = False
        verified = False
        try:
            directory_fd = os.open(cache, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            source_fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                                dir_fd=directory_fd)
            meta = os.fstat(source_fd)
            if (stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1
                    and meta.st_size == record["size"]):
                digest = hashlib.sha256()
                size = 0
                with target.open("xb") as out:
                    created = True
                    while data := os.read(source_fd, 1024 * 1024):
                        size += len(data)
                        if size > record["size"]:
                            break
                        digest.update(data)
                        out.write(data)
                verified = size == record["size"] and digest.hexdigest() == record["sha256"]
        except FileExistsError:
            raise
        except OSError:
            # A broken cache is a miss, not authority to accept other bytes.
            pass
        finally:
            if source_fd is not None:
                os.close(source_fd)
            if directory_fd is not None:
                os.close(directory_fd)
            if created and not verified:
                target.unlink()
        if verified:
            return "HIT"
    acquire(record, downloads)
    return "MISS"


def check_tar(path, kind):
    with tarfile.open(path, "r:gz") as archive:
        total=0; roots=set()
        for i,m in enumerate(archive):
            p=pathlib.PurePosixPath(m.name)
            assert i<8000 and p.parts and not p.is_absolute() and ".." not in p.parts
            assert m.isfile() or m.isdir()
            total += m.size; assert total < 64*1024**2
            roots.add(p.parts[0])
            if m.isfile():
                assert p.suffix.lower() not in {".so",".dll",".dylib",".exe",".pyd",".a",".o"}
                if kind=="reviewed_pure_sdist":
                    assert p.suffix.lower() not in {".pyx",".c",".cpp",".cc",".rs"}
        assert len(roots)==1

def run(args):
    subprocess.run(args,check=True,timeout=300)

def build(d, root, profile="runtime"):
    downloads=root/"downloads"; wheelhouse=root/"wheels"; wheelhouse.mkdir()
    records, support = _profile_records(d, profile)
    all_files=_input_records(d, profile)
    for r in all_files:
        assert sha(downloads/r["file"])==r["sha256"]
    builder=root/"builder"
    run([sys.executable,"-m","venv",str(builder)])
    pip=[str(builder/"bin/python"),"-m","pip","--disable-pip-version-check","--no-cache-dir"]
    for n in ("setuptools","packaging"):
        r=(records if profile == "runtime" else support)[n]
        assert r["kind"]=="wheel"
        run([*pip,"install","--no-index","--no-deps",str(downloads/r["file"])])
    run([*pip,"install","--no-index","--no-deps",str(downloads/d["build_tool"]["file"])])
    locked=[]
    for n,r in sorted(records.items()):
        src=downloads/r["file"]
        if r["kind"]=="wheel":
            wheel=wheelhouse/src.name
            shutil.copyfile(src,wheel)
            assert sha(wheel)==r["sha256"]
        else:
            check_tar(src,r["kind"])
            run([*pip,"wheel","--no-index","--no-deps","--no-build-isolation","--wheel-dir",str(wheelhouse),str(src)])
            matches=[p for p in wheelhouse.glob("*.whl")
                     if parse_wheel_filename(p.name)[0:2]==(n,Version(r["version"]))]
            assert len(matches)==1
            wheel=matches[0]
            wn,wv,_,tags=parse_wheel_filename(wheel.name)
            assert set(sys_tags()).intersection(tags)
            if r["kind"]=="reviewed_pure_sdist":
                assert all(t.abi=="none" and t.platform=="any" for t in tags)
            # The exact qualified legacy msgpack backend is pure Python. An
            # ABI-dependent silent change is forbidden pending an isolated test.
            with zipfile.ZipFile(wheel) as archive:
                assert not [f for f in archive.namelist() if f.endswith((".so",".pyd",".dll",".dylib"))]
        locked.append(f"{wheel} --hash=sha256:{sha(wheel)}\n")
    assert len(list(wheelhouse.glob("*.whl")))==len(locked)==PROFILES[profile][1]
    (root/"hashed.lock").write_text("".join(locked))

def _installed_distributions(distributions):
    actual={}
    for m in distributions:
        n=canonicalize_name(m.metadata["Name"])
        assert n not in actual, f"DUPLICATE_INSTALLED_DISTRIBUTION:{n}"
        actual[n]=m.version
    return actual

def verify_runtime(lock):
    expected=_runtime_pins(lock)
    actual=_installed_distributions(importlib.metadata.distributions())
    assert ARCHIVE_NAMES.isdisjoint(actual), "ARCHIVAL_SDK_INSTALLED_IN_RUNTIME"
    assert RETIRED_GRAPH_NAMES.isdisjoint(actual), "RETIRED_GRAPH_DEPENDENCY_INSTALLED_IN_RUNTIME"
    assert set(actual)-set(expected)<={"pip"}
    assert {n:actual.get(n) for n in expected}==expected
    for module in SDK_MODULES:
        assert importlib.util.find_spec(module) is None, f"ARCHIVAL_SDK_IMPORTABLE_IN_RUNTIME:{module}"
    import msgpack
    assert msgpack.Packer.__module__=="msgpack.fallback"
    assert msgpack.unpackb(msgpack.packb({"a":[1,2],"b":True},use_bin_type=True),raw=False)=={"a":[1,2],"b":True}

def verify_archive_transitives(distributions, runtime, archive):
    """Require each core archive dependency in the exact combined pins."""
    assert set(runtime).isdisjoint(archive), "ARCHIVE_RUNTIME_LOCK_OVERLAP"
    combined = {**runtime, **archive}
    for dist in distributions:
        for raw in dist.requires or ():
            requirement = Requirement(raw)
            if requirement.marker and not requirement.marker.evaluate({"extra": ""}):
                continue
            name = canonicalize_name(requirement.name)
            assert name in combined, "ARCHIVE_TRANSITIVE_PIN_MISSING:" + name
            assert not requirement.url and requirement.specifier.contains(combined[name], prereleases=True), (
                "ARCHIVE_TRANSITIVE_PIN_INCOMPATIBLE:" + name)


def verify_archive(lock, overlay):
    expected=_archive_pins(lock)
    assert overlay.is_dir() and not overlay.is_symlink(), "INVALID_ARCHIVE_OVERLAY"
    overlay = overlay.resolve(strict=True)
    # Inspect only the explicit isolated target directory. Do not install,
    # activate or import the historical packages in the runtime interpreter.
    distributions = list(importlib.metadata.distributions(path=[str(overlay)]))
    actual = _installed_distributions(distributions)
    assert actual==expected, "ARCHIVE_OVERLAY_DISTRIBUTIONS_MISMATCH"
    runtime = _runtime_pins(pathlib.Path(__file__).resolve().parents[1] / "requirements.lock.txt")
    verify_archive_transitives(distributions, runtime, expected)
    assert not list(overlay.glob("*.pth")), "ARCHIVE_OVERLAY_PATH_INJECTION"
    assert PathFinder.find_spec("ppi_client",[str(overlay)]) is not None, "ARCHIVE_PPI_SDK_NOT_FOUND"
    assert PathFinder.find_spec("requests_toolbelt",[str(overlay)]) is not None, "ARCHIVE_SDK_TRANSITIVE_NOT_FOUND"
    assert any(PathFinder.find_spec(module,[str(overlay)]) is not None
               for module in ("signalrcore","signalrcoreppi")), "ARCHIVE_SIGNALR_SDK_NOT_FOUND"

def main():
    a=argparse.ArgumentParser()
    a.add_argument("stage",choices=["download","build","verify"])
    a.add_argument("--profile",choices=PROFILES,default="runtime")
    a.add_argument("--lock",type=pathlib.Path)
    a.add_argument("--manifest",type=pathlib.Path)
    a.add_argument("--root",type=pathlib.Path)
    a.add_argument("--overlay",type=pathlib.Path,help="isolate archive verification to this pip --target directory")
    a.add_argument("--input-cache",type=pathlib.Path,help="untrusted restored manifest-pinned downloads, read-only; only for download")
    args=a.parse_args()
    if args.input_cache is not None and args.stage != "download":
        a.error("--input-cache is only valid during download")
    assert platform.machine()=="x86_64" and platform.system()=="Linux"
    assert platform.python_version()==TARGET
    if args.profile=="runtime":
        assert args.overlay is None, "ARCHIVE_OVERLAY_FORBIDDEN_IN_RUNTIME"
        lock=args.lock or pathlib.Path("requirements.lock.txt")
        record=args.manifest or pathlib.Path("requirements.lock.cp312-linux-amd64.json")
        root=args.root or pathlib.Path("/tmp/rc6-wheelhouse")
        if args.stage=="verify":
            verify_runtime(lock); return
    else:
        lock=args.lock or ARCHIVE_DIR/"requirements.archive.lock.txt"
        record=args.manifest or ARCHIVE_DIR/"requirements.archive.cp312-linux-amd64.json"
        root=args.root or pathlib.Path("/tmp/rc6-archive-wheelhouse")
        if args.stage=="verify":
            assert args.overlay is not None, "ARCHIVE_OVERLAY_REQUIRED"
            manifest(lock,record,args.profile)
            verify_archive(lock,args.overlay); return
        assert args.overlay is None, "ARCHIVE_OVERLAY_ONLY_FOR_VERIFY"
    d=manifest(lock,record,args.profile)
    if args.stage=="download":
        downloads=root/"downloads"; downloads.mkdir(parents=True)
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda r:acquire_input(r,downloads,args.input_cache),
                                    _input_records(d,args.profile)))
        print("DEPENDENCY_INPUT_CACHE|" + json.dumps({
            "profile": args.profile, "hits": results.count("HIT"),
            "misses": results.count("MISS"), "elapsed_ms": round((time.monotonic()-started)*1000),
            "automatic_go": False}, sort_keys=True))
    else: build(d,root,args.profile)

if __name__=="__main__": main()

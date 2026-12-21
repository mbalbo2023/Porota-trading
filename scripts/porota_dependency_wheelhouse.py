#!/usr/bin/env python3
"""Frozen offhost RC6 input artifact manifest; source builds only offline."""
from __future__ import annotations
import argparse
import concurrent.futures
import hashlib
import importlib.metadata
import json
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
from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
from pip._vendor.packaging.version import Version

SHA = re.compile(r"[a-f0-9]{64}\Z")
NAME = re.compile(r"[A-Za-z0-9_.-]+==[^\s;,=]+\Z")
FILE = re.compile(r"[A-Za-z0-9_+.!-]+\.(?:whl|tar\.gz)\Z")
SOURCE = {
    ("ta", "0.11.0"): ("reviewed_pure_sdist", "de86af43418420bd6b088a2ea9b95483071bf453c522a8441bc2f12bcf8493fd"),
    ("ppi-client", "1.3.0"): ("reviewed_pure_sdist", "a930f7f4cc2531515c4e101c467126bf78d905880475b558ab1444461025d3eb"),
    ("signalrcoreppi", "0.9.2"): ("reviewed_pure_sdist", "d3968eefac13f1c55313987cd77d4633cd2518efe8b341349e8ae8becc6bd091"),
    ("msgpack", "1.0.2"): ("reviewed_native_sdist", "fae04496f5bc150eefad4e9571d1a76c55d021325dcd484ce45065ebbdd00984"),
}
BUILD = ("wheel", "0.48.0", "3217dcc807155e45db462d7ef2431f5ddda0d7273b700d05a67b271ceb1287ab")
TARGET = "3.12.16"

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

def manifest(lock, record_path):
    d = json.loads(record_path.read_text())
    assert d["schema"] == 1 and d["target"] == "linux-amd64-cp312" and d["python"] == TARGET
    records = d["runtime"]
    assert d["status"] == "SHA256_VERIFIED" and len(records) == 155
    assert {n:r["version"] for n,r in records.items()} == pins(lock)
    assert d["msgpack_backend"] == "msgpack.fallback"
    tool = d["build_tool"]
    assert (tool["name"], tool["version"], tool["sha256"]) == BUILD and tool["kind"] == "wheel"
    assert "wheel" not in records
    seen = set()
    tags = set(sys_tags())
    for n,r in [*records.items(),(tool["name"],tool)]:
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
            assert f.endswith(".tar.gz") and SOURCE[(n,v)] == (r["kind"],h)
    assert {n for n,r in records.items() if r["kind"] != "wheel"} == {n for n,_ in SOURCE}
    assert sum(r["size"] for r in [*records.values(),tool]) == d["bytes"] <= 2*1024**3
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

def build(d, root):
    downloads=root/"downloads"; wheelhouse=root/"wheels"; wheelhouse.mkdir()
    all_files=[*d["runtime"].values(),d["build_tool"]]
    for r in all_files:
        assert sha(downloads/r["file"])==r["sha256"]
    builder=root/"builder"
    run([sys.executable,"-m","venv",str(builder)])
    pip=[str(builder/"bin/python"),"-m","pip","--disable-pip-version-check","--no-cache-dir"]
    for n in ("setuptools","packaging"):
        r=d["runtime"][n]
        assert r["kind"]=="wheel"
        run([*pip,"install","--no-index","--no-deps",str(downloads/r["file"])])
    run([*pip,"install","--no-index","--no-deps",str(downloads/d["build_tool"]["file"])])
    locked=[]
    for n,r in sorted(d["runtime"].items()):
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
    assert len(list(wheelhouse.glob("*.whl")))==len(locked)==155
    (root/"hashed.lock").write_text("".join(locked))

def verify_runtime(lock):
    expected=pins(lock)
    actual={}
    for m in importlib.metadata.distributions():
        n=canonicalize_name(m.metadata["Name"])
        assert n not in actual, f"DUPLICATE_INSTALLED_DISTRIBUTION:{n}"
        actual[n]=m.version
    assert set(actual)-set(expected)<={"pip"}
    assert {n:actual.get(n) for n in expected}==expected
    import msgpack
    assert msgpack.Packer.__module__=="msgpack.fallback"
    assert msgpack.unpackb(msgpack.packb({"a":[1,2],"b":True},use_bin_type=True),raw=False)=={"a":[1,2],"b":True}

def main():
    a=argparse.ArgumentParser()
    a.add_argument("stage",choices=["download","build","verify"])
    a.add_argument("--lock",type=pathlib.Path,default=pathlib.Path("requirements.lock.txt"))
    a.add_argument("--manifest",type=pathlib.Path,default=pathlib.Path("requirements.lock.cp312-linux-amd64.json"))
    a.add_argument("--root",type=pathlib.Path,default=pathlib.Path("/tmp/rc6-wheelhouse"))
    args=a.parse_args()
    assert platform.machine()=="x86_64" and platform.system()=="Linux"
    assert platform.python_version()==TARGET
    if args.stage=="verify":
        verify_runtime(args.lock); return
    d=manifest(args.lock,args.manifest)
    if args.stage=="download":
        root=args.root/"downloads";root.mkdir(parents=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda r:acquire(r,root),[*d["runtime"].values(),d["build_tool"]]))
    else: build(d,args.root)

if __name__=="__main__":
    main()

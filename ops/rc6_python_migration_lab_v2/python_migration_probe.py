"""Off-host lock qualification only. Never writes to product, runs providers or deploys."""
from __future__ import annotations
import argparse, concurrent.futures, hashlib, importlib.metadata, json, os, pathlib, re, resource, statistics, subprocess, sys, tarfile, time, zipfile
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen
# The only bootstrap is pip embedded in the immutable target base.
try:
    from pip._vendor.packaging.tags import sys_tags
    from pip._vendor.packaging.utils import canonicalize_name, parse_wheel_filename
    from pip._vendor.packaging.specifiers import SpecifierSet
    from pip._vendor.packaging.requirements import Requirement
    from pip._vendor.packaging.markers import default_environment
    from pip._vendor.packaging.version import Version
except ImportError:
    from packaging.tags import sys_tags
    from packaging.utils import canonicalize_name, parse_wheel_filename
    from packaging.specifiers import SpecifierSet
    from packaging.requirements import Requirement
    from packaging.markers import default_environment
    from packaging.version import Version
ROOT=pathlib.Path("/source")
OUT=pathlib.Path("/evidence")
PURE_SDISTS={
    ("ta","0.11.0"):"de86af43418420bd6b088a2ea9b95483071bf453c522a8441bc2f12bcf8493fd",
    ("ppi-client","1.3.0"):"a930f7f4cc2531515c4e101c467126bf78d905880475b558ab1444461025d3eb",
    ("signalrcoreppi","0.9.2"):"d3968eefac13f1c55313987cd77d4633cd2518efe8b341349e8ae8becc6bd091",
}
NATIVE_SDISTS={
    ("msgpack","1.0.2"):"fae04496f5bc150eefad4e9571d1a76c55d021325dcd484ce45065ebbdd00984",
}
# A later profile is a separate explicit experiment, never automatic latest.
PROFILES={
    "locked":{},
    "numeric-modern":{"numpy":"2.5.5","scipy":"1.18.1","scikit-learn":"1.10.0"},
}
PROFILE=os.environ.get("RC6_DEP_LAB_PROFILE","locked")
assert PROFILE in PROFILES
BUILD_WHEEL=("wheel","0.48.0","3217dcc807155e45db462d7ef2431f5ddda0d7273b700d05a67b271ceb1287ab")
NO_AUTO_CHANGE={"ppi-client","websocket-client","chromadb","chroma-hnswlib","langgraph","signalrcoreppi","msgpack"}
SHA=re.compile("[a-f0-9]{64}")
SAFE_FILE=re.compile(r"[A-Za-z0-9_+.!-]+\.(?:whl|gz|zip)")
TAG_RANK={v:i for i,v in enumerate(sys_tags())}
ENV={**default_environment(),"extra":""}
PYV=Version(ENV["python_full_version"])
MAX_META=8*1024*1024
MAX_WHEEL=320*1024*1024
MAX_DOWNLOAD=2*1024**3

def output(path, data):
    path.write_text(json.dumps(data,sort_keys=True,indent=2,allow_nan=False)+"\n",encoding="utf-8")

def pins(path):
    src=path.read_text().splitlines()
    req=[Requirement(l.strip()) for l in src if l.strip() and not l.strip().startswith("#")]
    assert all(r.url is None and not r.extras for r in req)
    return req

def versions(reqs):
    result={}
    for r in reqs:
        assert not r.marker or r.marker.evaluate(ENV)
        s=list(r.specifier)
        assert len(s)==1 and s[0].operator=="==" and "*" not in s[0].version
        k=canonicalize_name(r.name)
        assert k not in result
        Version(s[0].version)
        result[k]=s[0].version
    return result

def official(url, host):
    p=urlparse(url)
    assert p.scheme=="https" and p.hostname==host and p.port is None
    assert p.username is None and p.password is None and not p.fragment

def get_json(name,version=None):
    url=f"https://pypi.org/pypi/{quote(name,safe='')}/"+(quote(version,safe='')+"/" if version else "")+"json"
    official(url,"pypi.org")
    with urlopen(Request(url,headers={"User-Agent":"Porota-offhost-dependency-qualification/1"}),timeout=25) as r:
        official(r.geturl(),"pypi.org")
        raw=r.read(MAX_META+1)
    assert len(raw)<=MAX_META
    data=json.loads(raw)
    assert canonicalize_name(data["info"]["name"])==name
    if version:
        assert Version(data["info"]["version"])==Version(version)
    return data

def python_ok(req):
    return not req or SpecifierSet(req).contains(PYV,prereleases=True)

def pick(files,name,version,allow_sdist=True):
    wheels=[]
    sdists=[]
    for f in files:
        filename=f.get("filename","")
        digest=f.get("digests",{}).get("sha256","")
        if (f.get("yanked") is not False or not SAFE_FILE.fullmatch(filename)
            or not SHA.fullmatch(digest) or not python_ok(f.get("requires_python"))
            or type(f.get("size")) is not int or not 0<f["size"]<=MAX_WHEEL):
            continue
        official(f["url"],"files.pythonhosted.org")
        rec={"name":name,"version":version,"file":filename,"sha256":digest,"size":f["size"],"url":f["url"],"kind":"wheel"}
        if f.get("packagetype")=="bdist_wheel":
            n,v,_,tags=parse_wheel_filename(filename)
            if n!=name or v!=Version(version): continue
            ranks=[TAG_RANK[t] for t in tags if t in TAG_RANK]
            if ranks: wheels.append((min(ranks),filename,rec))
        elif (allow_sdist and f.get("packagetype")=="sdist"
              and (PURE_SDISTS.get((name,version))==digest or NATIVE_SDISTS.get((name,version))==digest)):
            kind="reviewed_native_sdist" if (name,version) in NATIVE_SDISTS else "reviewed_pure_sdist"
            sdists.append({**rec,"kind":kind})
    if wheels:
        return min(wheels,key=lambda row:(row[0],row[1]))[2]
    if len(sdists)==1:
        return sdists[0]
    return None

def compatible_constraints(requirement, name, version):
    return (canonicalize_name(requirement.name)!=name or
            requirement.marker and not requirement.marker.evaluate(ENV) or
            requirement.specifier.contains(version,prereleases=False))

def acquire(rec,where):
    path=where/rec["file"]
    official(rec["url"],"files.pythonhosted.org")
    digest=hashlib.sha256()
    count=0
    with urlopen(Request(rec["url"],headers={"User-Agent":"Porota-offhost-dependency-qualification/1"}),timeout=45) as r,path.open("xb") as out:
        official(r.geturl(),"files.pythonhosted.org")
        while True:
            buf=r.read(1024*1024)
            if not buf: break
            count+=len(buf)
            assert count<=rec["size"]
            digest.update(buf)
            out.write(buf)
    assert count==rec["size"] and digest.hexdigest()==rec["sha256"]

def inventory():
    locked=versions(pins(ROOT/"requirements.lock.txt"))
    direct=pins(ROOT/"requirements.txt")
    assert len(locked)==155 and all(n in locked for n in NO_AUTO_CHANGE)
    def lookup(pair):
        name,version=pair
        try:
            d=get_json(name,version)
            f=pick(d["urls"],name,version) if python_ok(d["info"].get("requires_python")) else None
            return name,(d["info"],f,None)
        except (OSError,ValueError,KeyError,TypeError,AssertionError) as exc:
            return name,({},None,type(exc).__name__)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        data=dict(pool.map(lookup,sorted(locked.items())))
    constraints=direct[:]
    for info,rec,err in data.values():
        for line in info.get("requires_dist") or []:
            req=Requirement(line)
            if req.url is not None:
                raise ValueError("direct URL in metadata; manual review required")
            constraints.append(req)
    selected={}
    issues={}
    changes={}
    # Exact closure only: no generic transitive updates. Validate a candidate
    # against exact wheel METADATA later; never allow pip to re-resolve.
    for name,target in PROFILES[PROFILE].items():
        assert name in locked and name not in NO_AUTO_CHANGE
        assert Version(target)>Version(locked[name]) and not Version(target).is_prerelease
        try:
            d=get_json(name,target)
            f=pick(d["urls"],name,target,allow_sdist=False) if python_ok(d["info"].get("requires_python")) else None
            if f and all(compatible_constraints(r,name,Version(target)) for r in direct):
                data[name]=(d["info"],f,None)
                changes[name]={"old":locked[name],"new":target,"reason":"EXPLICIT_LATEST_STABLE_NUMERIC_TRIAL"}
            else: issues[name]={"reason":"EXPLICIT_PROFILE_PIN_INCOMPATIBLE","version":target}
        except (OSError,ValueError,KeyError,TypeError,AssertionError) as exc:
            issues[name]={"reason":"EXPLICIT_PROFILE_METADATA_UNAVAILABLE","kind":type(exc).__name__}
    for name,old in locked.items():
        if name in issues: continue
        info,rec,err=data[name]
        if rec is not None:
            selected[name]=rec
            continue
        if err:
            issues[name]={"reason":"PYPI_METADATA_UNAVAILABLE","kind":err}
            continue
        if name in NO_AUTO_CHANGE:
            issues[name]={"reason":"PROTECTED_PIN_INCOMPATIBLE","version":old}
            continue
        issues[name]={"reason":"EXACT_PIN_HAS_NO_COMPATIBLE_ARTIFACT","version":old}
    # Metadata is supplementary; pip check from the exact installed files is
    # authoritative, since sdists may supply fields only upon wheel build.
    report={"schema":2,"profile":PROFILE,"python":str(PYV),"machine":ENV["platform_machine"],
            "lock_sha256":hashlib.sha256((ROOT/"requirements.lock.txt").read_bytes()).hexdigest(),
            "package_count":len(locked),"selected":selected,"changes":changes,"issues":issues,
            "status":"CANDIDATE_RESOLUTION_ONLY" if not issues else "BLOCKED"}
    # Always persist metadata even when blocked. No packages installed if any pin is missing.
    output(OUT/"wheel-matrix.json",report)
    if issues: return 2
    assert len(selected)==len(locked) and all(selected[k]["version"]==locked[k] for k in NO_AUTO_CHANGE)
    # Build-only wheel (runtime will not contain it).
    n,v,h=BUILD_WHEEL
    tool=pick(get_json(n,v)["urls"],n,v,allow_sdist=False)
    assert tool and tool["sha256"]==h
    total=sum(r["size"] for r in selected.values())+tool["size"]
    assert total<=MAX_DOWNLOAD
    downloads=OUT/"downloads";downloads.mkdir()
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda r:acquire(r,downloads),list(selected.values())+[tool]))
    text="".join(f"{n}=={selected[n]['version']}\n" for n in sorted(selected))
    (OUT/"candidate.lock.txt").write_text(text)
    output(OUT/"downloads.json",{"status":"SHA256_VERIFIED","runtime":selected,"build_tool":tool,"bytes":total})
    return 0

def run(args,timeout=180,**kw):
    return subprocess.run(args,check=True,timeout=timeout,**kw)

def digest(path):
    with path.open("rb") as file: return hashlib.file_digest(file,"sha256").hexdigest()

def validate_sdist(path, record):
    # Hash pinned independently before any build. Refuse traversals, symlinks,
    # special files, archive bombs and unexpected source binaries.
    pair=(record["name"],record["version"])
    expect=(NATIVE_SDISTS if record["kind"]=="reviewed_native_sdist" else PURE_SDISTS)[pair]
    assert digest(path)==expect==record["sha256"]
    with tarfile.open(path,"r:gz") as tar:
        total=0;roots=set()
        for i,m in enumerate(tar):
            assert i<8000
            p=pathlib.PurePosixPath(m.name)
            assert not p.is_absolute() and ".." not in p.parts and p.parts
            assert m.isfile() or m.isdir()
            total+=m.size;assert total<64*1024*1024
            roots.add(p.parts[0])
            if m.isfile():
                assert p.suffix.lower() not in {".so",".dll",".dylib",".exe",".pyd",".a",".o"}
                if record["kind"]=="reviewed_pure_sdist":
                    assert p.suffix.lower() not in {".pyx",".c",".cpp",".cc",".rs"}
        assert len(roots)==1

def offline_build():
    assert os.environ.get("RC6_COMPILER_BUILD")=="1"
    record=json.loads((OUT/"downloads.json").read_text())
    assert record["status"]=="SHA256_VERIFIED"
    records=record["runtime"];downloads=OUT/"downloads"
    for rec in list(records.values())+[record["build_tool"]]:
        assert digest(downloads/rec["file"])==rec["sha256"]
    # Native build compiler is a separate exact-pinned image, no network and
    # no Cython. Only already locked official sdists may execute setup code.
    venv=OUT/"build-venv"
    run([sys.executable,"-m","venv",str(venv)])
    pip=[str(venv/"bin/python"),"-m","pip","--disable-pip-version-check"]
    for key in ("setuptools","packaging"):
        rec=records[key];assert rec["kind"]=="wheel"
        run(pip+["install","--no-index","--no-deps",str(downloads/rec["file"])])
    run(pip+["install","--no-index","--no-deps",str(downloads/record["build_tool"]["file"])])
    built=OUT/"built";built.mkdir()
    installed={}
    for name,rec in sorted(records.items()):
        source=downloads/rec["file"]
        if rec["kind"] in {"reviewed_pure_sdist","reviewed_native_sdist"}:
            validate_sdist(source,rec)
            run(pip+["wheel","--verbose","--no-index","--no-deps","--no-build-isolation","--wheel-dir",str(built),str(source)],timeout=180)
            matches=[]
            for path in built.glob("*.whl"):
                n,v,_,tags=parse_wheel_filename(path.name)
                if n==name and v==Version(rec["version"]):
                    assert any(t in TAG_RANK for t in tags)
                    with zipfile.ZipFile(path) as archive:
                        binaries=[f for f in archive.namelist() if f.endswith((".so",".pyd",".dll",".dylib"))]
                    if rec["kind"]=="reviewed_pure_sdist":
                        assert not binaries and all(t.abi=="none" and t.platform=="any" for t in tags)
                    matches.append((path,binaries))
            assert len(matches)==1
            source,binaries=matches[0]
        else:
            assert rec["kind"]=="wheel"
            binaries=None
        installed[name]={"version":rec["version"],"wheel":str(source),"wheel_sha256":digest(source),
                        "source_sha256":rec["sha256"],"kind":rec["kind"],"built_extensions":binaries}
    output(OUT/"build-receipt.json",{"status":"OFFHOST_PINNED_SOURCE_BUILD_PASS","compiler_python":str(PYV),"packages":installed})
    return 0

def offline_install():
    record=json.loads((OUT/"build-receipt.json").read_text())
    assert record["status"]=="OFFHOST_PINNED_SOURCE_BUILD_PASS"
    installed=record["packages"]
    source=json.loads((OUT/"downloads.json").read_text())["runtime"]
    assert set(installed)==set(source)
    for name,r in installed.items():
        wheel=pathlib.Path(r["wheel"]);rec=source[name]
        assert wheel.parent in {OUT/"downloads",OUT/"built"}
        assert r["version"]==rec["version"] and r["source_sha256"]==rec["sha256"]
        assert digest(wheel)==r["wheel_sha256"]
        n,v,_,tags=parse_wheel_filename(wheel.name)
        assert n==name and v==Version(rec["version"]) and any(t in TAG_RANK for t in tags)
    lock=OUT/"candidate-hashed.lock.txt"
    lock.write_text("".join(f"{r['wheel']} --hash=sha256:{r['wheel_sha256']}\n" for r in installed.values()))
    runtime=OUT/"runtime-venv"
    run([sys.executable,"-m","venv",str(runtime)])
    py=str(runtime/"bin/python")
    run([py,"-m","pip","--disable-pip-version-check","install","--no-index","--no-deps","--require-hashes","-r",str(lock)],timeout=300)
    run([py,"-m","pip","--disable-pip-version-check","check"],timeout=90)
    output(OUT/"install-receipt.json",{"status":"OFFHOST_HASHED_INSTALL_AND_PIP_CHECK_PASS","packages":installed})
    run([py,"/lab/python_migration_probe.py","verify"],timeout=90)
    return 0

def verify():
    expected=versions(pins(OUT/"candidate.lock.txt"))
    current={canonicalize_name(d.metadata["Name"]):d.version for d in importlib.metadata.distributions()}
    assert {n:current.get(n) for n in expected}==expected
    assert set(current)-set(expected)<={"pip"}
    direct=pins(ROOT/"requirements.txt")
    assert all(not r.marker or r.marker.evaluate(ENV) is False or r.specifier.contains(current[canonicalize_name(r.name)],prereleases=True) for r in direct if r.marker)
    assert all(r.specifier.contains(current[canonicalize_name(r.name)],prereleases=True) for r in direct if not r.marker)
    output(OUT/"installed-closure.json",{"status":"OFFHOST_CLOSURE_PASS","python":str(PYV),"locked_verified":len(expected),
       "baseline_tool":{n:v for n,v in current.items() if n not in expected}})
    return 0

def abi_smoke():
    import importlib.util
    file=OUT/"_rc6_json_bound.so"
    spec=importlib.util.spec_from_file_location("_rc6_json_bound",file)
    native=importlib.util.module_from_spec(spec);spec.loader.exec_module(native)
    values=[{"actual":1},{"a":"ññ","b":[-10**100,0.0,1.25,True,None,"😀"]},{"nested":[{"x":"same","y":"same"}]*10},[1,2]]
    for v in values:
        assert native.snapshot_decode(native.snapshot_encode(v,native.snapshot_context()),native.snapshot_context())==v
    b=native.snapshot_batch([1,2],native.snapshot_context())
    assert b[1]==2 and native.snapshot_decode(b[0],native.snapshot_context())==[1,2]
    q=native.snapshot_context(dict,list,True);native.snapshot_encode([1],q)
    assert native._snapshot_capture_counts(q)==(0,2)
    output(OUT/"abi.json",{"status":"NATIVE_ABI_SMOKE_PASS","checks":6,"python":str(PYV),
                          "binary_sha256":hashlib.sha256(file.read_bytes()).hexdigest()})
    return 0

def exercise():
    import importlib.util
    import numpy as np
    import pandas as pd
    import scipy
    from scipy.special import ndtr
    import sklearn
    import ta
    import chromadb
    import fastapi
    import pydantic
    import uvicorn
    import requests
    import websocket
    import tokenizers
    import onnxruntime
    import sqlite3
    import msgpack
    from signalrcore.protocol.messagepack_protocol import MessagePackHubProtocol
    from ppi_client.ppi import PPI
    import d_economics as economics
    from sklearn.ensemble import IsolationForest
    import e_technical_engine as tech
    import q_backtest as backtest
    msgpack_backend=msgpack.Packer.__module__
    assert msgpack_backend in {"msgpack._cmsgpack","msgpack.fallback"}
    # No connection, login, provider calls, or client constructor.
    sample={"instrument":"AAPL","book":[[10.2,2],[10.3,5]],"value":None,"nested":{"x":True}}
    wire=msgpack.packb(sample,use_bin_type=True)
    assert msgpack.unpackb(wire,raw=False)==sample
    assert MessagePackHubProtocol is not None and PPI is not None
    broker_wire=hashlib.sha256(wire).hexdigest()
    # Fixed isolated workload for actual technical indicators and AIOps
    # output, not merely library import.
    training=np.array([[100+i%13,150+i%7,0.2+(i%5)*0.01] for i in range(100)],dtype=float)
    forest=IsolationForest(contamination=0.1,random_state=42,n_jobs=1).fit(training)
    aiops_labels=forest.predict(np.array([[100,150,0.21],[300,650,3.2],[111,156,.23]])).tolist()

    from ta.momentum import RSIIndicator
    from ta.trend import EMAIndicator
    spec=importlib.util.spec_from_file_location("_rc6_json_bound",OUT/"_rc6_json_bound.so")
    n=importlib.util.module_from_spec(spec);spec.loader.exec_module(n)
    # Separate native tested binary with exact source; avoid silently falling
    # back to Python codec because the product copy is intentionally read-only.
    values=[{"actual":1},{"a":"ññ","b":[-10**100,0.0,1.25,True,None,"😀"]},{"nested":[{"x":"same","y":"same"}]*10},[1,2]]
    native=[]
    for v in values:
        e=n.snapshot_encode(v,n.snapshot_context());assert n.snapshot_decode(e,n.snapshot_context())==v
        native.append(hashlib.sha256(e).hexdigest())
    b=n.snapshot_batch([1,2],n.snapshot_context());assert b[1]==2 and n.snapshot_decode(b[0],n.snapshot_context())==[1,2]
    q=n.snapshot_context(dict,list,True);n.snapshot_encode([1],q);assert n._snapshot_capture_counts(q)==(0,2)
    f=lambda x:float(x).hex()
    def calc():
        finance=[]
        for family,currency in [(f,"ARS") for f in ("ACCIONES","CEDEARS","BONOS","LETRAS","OBLIGACIONES","ETFS","OPCIONES","FUTUROS")]+[("LETRAS","USD")]:
            cost=economics.calculate_trade_costs_fraction(0.25,family,currency=currency)
            pct=economics.calculate_trade_costs_pct(0.25,family,currency=currency)
            assert abs(pct-cost*100)<1e-8
            for gross in (-4,0,1,1.999,2,10):
                net=economics.calculate_net_return_pct(gross,spread_pct=0.25,asset_class=family,currency=currency)
                decision=economics.passes_hurdle(net,days_held_estimate=5,hurdle_monthly_pct=3.0)
                finance.append([family,currency,gross,f(cost),f(pct),f(net),decision["approved"],f(decision["hurdle_prorated_pct"])])
        for s in (90,95,99.9,100,101):
            finance.append(["position",s,economics.calculate_position_size(1_000_000,100.0,s,1.0)])
        assert economics.passes_hurdle(float("inf"),1,3)["approved"] is False
        series=pd.Series([(100_000+i*17+(i%13)*81)/1000 for i in range(2048)],dtype=float)
        ema=EMAIndicator(series,window=14).ema_indicator().iloc[-16:]
        rsi=RSIIndicator(series,window=14).rsi().iloc[-16:]
        res=[float(x) for x in list(ema)+list(rsi)+list(ndtr(np.linspace(-5,5,32)))+list(np.percentile(series,[5,25,50,75,95]))]
        # Compare actual app formulas on upward, downward, flat, alternating
        # and missing observations; score/flags exact and floats tolerant.
        flags=[]
        for case,values in [
          ("up",list(range(100,196))),("down",list(range(200,104,-1))),
          ("flat",[100]*96),("alternating",[100+(i%9) for i in range(96)]),
          ("missing",[100+i%11 if i not in (0,7,95) else float("nan") for i in range(96)])]:
            close=pd.Series(values,dtype=float)
            df=pd.DataFrame({"Close":close,"High":close+2,"Low":close-2})
            result=backtest._compute_daily_scores(df)
            assert df.columns.tolist()==["Close","High","Low"]
            cols=("ema_fast","ema_slow","rsi","atr")
            for col in cols:
                for v in result[col]:
                    if pd.isna(v): flags.append([case,col,"nan"])
                    else: res.append(float(v))
            flags.append([case,result["trend_up"].astype(bool).tolist(),result["score_tech"].tolist()])
        return {"finance":finance,"numeric_values":res,"native":native,"broker_wire":broker_wire,"aiops_labels":aiops_labels,"technical_flags":flags}
    first=calc()
    encoded=lambda data:json.dumps(data,sort_keys=True,allow_nan=False,separators=(",",":")).encode()
    wall=[];cpu=[]
    for _ in range(5):
        w=time.perf_counter();c=time.process_time()
        for i in range(20): assert calc()==first
        wall.append(time.perf_counter()-w);cpu.append(time.process_time()-c)
    output(OUT/"parity.json",{"status":"OFFHOST_SYNTHETIC_VECTOR_PASS","vector":first,
      "strict_finance_sha256":hashlib.sha256(encoded(first["finance"])).hexdigest(),
      "native_sha256":hashlib.sha256(encoded(first["native"])).hexdigest(),
      "synthetic_numerical_sha256":hashlib.sha256(encoded(first["numeric_values"])).hexdigest(),
      "wall_median_20_iterations_seconds":statistics.median(wall),"cpu_median_20_iterations_seconds":statistics.median(cpu),
      "peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,"msgpack_backend":msgpack_backend,"profile":PROFILE,
      "sqlite":sqlite3.sqlite_version,"python":sys.version.split()[0],"numpy":np.__version__,"pandas":pd.__version__,
      "scipy":scipy.__version__,"sklearn":sklearn.__version__})
    return 0

if __name__=="__main__":
    import sys
    actions={"inventory":inventory,"build":offline_build,"install":offline_install,"verify":verify,"exercise":exercise,"abi":abi_smoke}
    assert len(sys.argv)==2 and sys.argv[1] in actions
    sys.exit(actions[sys.argv[1]]())

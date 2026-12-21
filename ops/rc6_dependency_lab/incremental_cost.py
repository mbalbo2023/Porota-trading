"""Compare exact hash-locked isolated scientific environments; never production.

Control is closure of NumPy/pandas/SciPy/scikit-learn versions in lab run
50721802957, not the whole Porota requirement graph. Its transitive pins can
be different to Porota's. Candidate adds QuantLib/vollib/arch from that lab.
All package execution occurs in a network-none unprivileged container.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOTS = ("numpy", "pandas", "scipy", "scikit-learn")
ADDITIONS = ("quantlib", "vollib", "arch")
LOCK_SHA256 = "a6366f3c2741669cd12c1c0bae4c3b68998e8ac4552691bb9c27017674fbbd05"
REPEAT_IMPORTS = 3  # empirical fixture repetitions, not a trading limit


def normalized(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def exact_lock(path: Path) -> dict:
    if hashlib.sha256(path.read_bytes()).hexdigest() != LOCK_SHA256:
        raise ValueError("hash lock differs from attested laboratory")
    rows = {}
    for line in path.read_text().splitlines():
        m = re.fullmatch(r"([\w.-]+)==(\S+) --hash=sha256:([0-9a-f]{64})", line)
        if m is None:
            raise ValueError("invalid exact lock row")
        name, version, digest = m.groups()
        key = normalized(name)
        if key in rows:
            raise ValueError("duplicate normalized package name")
        rows[key] = {"version": version, "sha256": digest, "requirement": line}
    if len(rows) != 25 or not set(ROOTS + ADDITIONS) <= rows.keys():
        raise ValueError("expected exactly 25 attested wheels including selected roots")
    return rows


def verified_wheels(folder: Path, lock: dict) -> dict:
    by_hash = {row["sha256"]: name for name, row in lock.items()}
    if len(by_hash) != len(lock):
        raise ValueError("duplicate hashes")
    found = {}
    for wheel in sorted(folder.iterdir()):
        if not wheel.is_file() or wheel.is_symlink() or wheel.suffix != ".whl":
            raise ValueError("wheel-only input required")
        with wheel.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        key = by_hash.get(digest)
        if key is None or key in found:
            raise ValueError("wheel mismatch/duplicate")
        found[key] = {"filename": wheel.name, "bytes": wheel.stat().st_size, "sha256": digest}
    if set(found) != set(lock):
        raise ValueError("exact wheel set incomplete")
    return found


def run_checked(argv, *, stdout=None, capture=False):
    return subprocess.run(argv, check=True, text=True, stdout=subprocess.PIPE if capture else stdout,
                          stderr=sys.stderr, cwd="/tmp").stdout


def ms_since(start: int) -> float:
    return (time.perf_counter_ns() - start) / 1e6


def subset_dry_run(py: Path, wheels: Path, lock: dict, roots: tuple, report: Path) -> set[str]:
    # Resolve solely among the already hash-verified immutable wheels. No imports
    # or source builds: --only-binary and offline Docker network-none.
    run_checked([str(py), "-m", "pip", "--disable-pip-version-check", "--isolated", "install",
                 "--dry-run", "--ignore-installed", "--only-binary=:all:", "--no-index",
                 "--find-links", str(wheels), "--report", str(report),
                 *(f"{root}=={lock[root]['version']}" for root in roots)], stdout=sys.stderr)
    resolved = {}
    for entry in json.loads(report.read_text())["install"]:
        meta = entry["metadata"]
        key = normalized(meta["name"])
        if key in resolved or key not in lock or meta["version"] != lock[key]["version"]:
            raise ValueError("resolution not congruent with exact lock")
        resolved[key] = meta["version"]
    if not set(roots) <= resolved.keys():
        raise ValueError("missing root from local wheel resolution")
    return set(resolved)


def footprint(root: Path) -> dict:
    files = [p for p in root.rglob("*") if p.is_file() and not p.is_symlink()]
    return {"regular_files": len(files), "apparent_file_bytes": sum(p.stat().st_size for p in files)}


PROBE = r'''
import importlib, json, os, resource, sys, time
from pathlib import Path
mode=sys.argv[1]
expanded=sys.argv[2]=="candidate"
# Shared import cohort plus candidate extras; every invocation is a fresh interpreter.
roots=["numpy","pandas","scipy","sklearn"]
if expanded: roots += ["QuantLib","vollib","arch"]
start=time.perf_counter_ns()
for name in roots: importlib.import_module(name)
load_ms=(time.perf_counter_ns()-start)/1e6
result={"import_wall_ms":load_ms,"peak_rss_kib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "fixture_scope":"GENERATED_INPUTS_ONLY"}
if mode=="fixtures":
    import numpy as np
    import pandas as pd
    sys.path.insert(0,"/lab")
    import lab_finance as lab
    from scipy.special import ndtr
    from sklearn.linear_model import LinearRegression
    start=time.perf_counter_ns()
    returns=lab.synthetic_returns()
    closes=np.exp(np.cumsum(returns/100))
    avg=pd.Series(closes).rolling(20).mean().iloc[-1]
    probabilities=ndtr(returns[:8])
    X=returns[:250].reshape(-1,1); y=returns[1:251]
    p=LinearRegression().fit(X,y).predict(returns[300:305].reshape(-1,1))
    result["shared"]={"rolling_mean":float(avg),"probability_sum":float(probabilities.sum()),
                      "prediction_sum":float(p.sum()),"constant_variance":float(np.var(returns[:300])),
                      "generated_rows":len(returns),"wall_ms":(time.perf_counter_ns()-start)/1e6}
    if expanded:
        for name,fn in (("quantlib",lab.quantlib_checks),("vollib",lab.vollib_checks),("arch",lab.arch_checks)):
            result[name]=lab.measured(fn)
    result["peak_rss_after_fixtures_kib"]=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(json.dumps(result,sort_keys=True,allow_nan=False))
'''


def environment(role, folder, wheels, lock, measured, roots):
    venv = folder / role
    run_checked([sys.executable, "-m", "venv", str(venv)], stdout=sys.stderr)
    py = venv / "bin" / "python"
    report = folder / f"{role}-resolver.json"
    selected = subset_dry_run(py, wheels, lock, roots, report)
    req = folder / f"{role}-requirements.txt"
    req.write_text("\n".join(lock[p]["requirement"] for p in sorted(selected)) + "\n")
    baseline_venv = footprint(venv)
    start = time.perf_counter_ns()
    run_checked([str(py), "-m", "pip", "--disable-pip-version-check", "--isolated", "install",
                 "--no-index", "--only-binary=:all:", "--find-links", str(wheels),
                 "--no-cache-dir", "--require-hashes", "-r", str(req)], stdout=sys.stderr)
    install_ms = ms_since(start)
    run_checked([str(py), "-m", "pip", "--disable-pip-version-check", "--isolated", "check"], stdout=sys.stderr)
    actual = json.loads(run_checked([str(py), "-B", "-c", "import importlib.metadata as m,json;print(json.dumps({d.metadata['Name']:d.version for d in m.distributions()}))"], capture=True))
    actual = {normalized(k): v for k, v in actual.items()}
    if any(actual.get(k) != lock[k]["version"] for k in selected):
        raise ValueError("installed versions don't match locked closure")
    unexpected = set(actual) - selected - {"pip", "setuptools"}
    if unexpected:
        raise ValueError("unexpected packages present in fresh environment")
    installed = footprint(venv)
    import_trials = [json.loads(run_checked([str(py), "-B", "-c", PROBE, "imports", role], capture=True))
                     for _ in range(REPEAT_IMPORTS)]
    fixture_trial = json.loads(run_checked([str(py), "-B", "-c", PROBE, "fixtures", role], capture=True))
    result = {"packages": {k: {"version": lock[k]["version"], **measured[k]} for k in sorted(selected)},
              "wheel_bytes": sum(measured[k]["bytes"] for k in selected),
              "install_wall_ms": install_ms,
              "bare_venv": baseline_venv,
              "installed_venv": installed,
              "increment_over_bare_apparent_bytes": installed["apparent_file_bytes"] - baseline_venv["apparent_file_bytes"],
              "import_trials": import_trials,
              "import_median_ms": statistics.median(p["import_wall_ms"] for p in import_trials),
              "import_median_peak_rss_kib": statistics.median(p["peak_rss_kib"] for p in import_trials),
              "fixtures": fixture_trial}
    shutil.rmtree(venv)
    return result


def main():
    if sys.version_info[:2] != (3, 11):
        raise RuntimeError("requires same Python 3.11 ABI as attested lock")
    if len(sys.argv) != 3:
        raise SystemExit("incremental_cost.py WHEELS LOCK")
    wheels, lockpath = map(Path, sys.argv[1:])
    lock = exact_lock(lockpath)
    measured = verified_wheels(wheels, lock)
    with tempfile.TemporaryDirectory(prefix="rc6-cost-", dir="/tmp") as t:
        folder = Path(t)
        control = environment("control", folder, wheels, lock, measured, ROOTS)
        candidate = environment("candidate", folder, wheels, lock, measured, ROOTS + ADDITIONS)
    control_set, candidate_set = set(control["packages"]), set(candidate["packages"])
    if not control_set < candidate_set:
        raise ValueError("not a strictly additive comparison")
    for k in control_set:
        if control["packages"][k] != candidate["packages"][k]:
            raise ValueError("control dependency changed")
    for k, v in control["fixtures"]["shared"].items():
        if k != "wall_ms" and candidate["fixtures"]["shared"][k] != v:
            raise ValueError(f"common generated-input fixture differs: {k}")
    extra = candidate_set - control_set
    receipt = {"status": "PASS", "scope": "OFFHOST_SCIENTIFIC_LAB_ONLY_NOT_POROTA_OCI_OR_RUNTIME",
               "python": sys.version.split()[0], "lock_sha256": LOCK_SHA256,
               "reference_run": 50721802957, "control": control, "candidate": candidate,
               "additive": {"package_count": len(extra), "packages": sorted(extra),
                            "wheel_bytes": candidate["wheel_bytes"] - control["wheel_bytes"],
                            "installed_apparent_bytes": candidate["increment_over_bare_apparent_bytes"] - control["increment_over_bare_apparent_bytes"],
                            "install_wall_ms_difference": candidate["install_wall_ms"] - control["install_wall_ms"],
                            "import_median_ms_difference": candidate["import_median_ms"] - control["import_median_ms"],
                            "import_median_peak_rss_kib_difference": candidate["import_median_peak_rss_kib"] - control["import_median_peak_rss_kib"]},
               "limitations": ["same ABI/hash-lock with identical common package versions; scientific subset, not full production graph",
                               "compressed wheel sizes are not OCI compressed layers or measured provider network traffic",
                               "installed regular-file bytes are apparent, not filesystem allocation",
                               "single ordered environment build; cold process import repeats not cold host page cache",
                               "no source of market authority, no ledger, no actual trades, no migration authorization"]}
    print(json.dumps(receipt, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

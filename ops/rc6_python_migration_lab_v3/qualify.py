"""Compare off-host exact test/lab artifacts, never assertion of production readiness."""
from pathlib import Path
import json, math, sys
root=Path(sys.argv[1]);dest=Path(sys.argv[2]);versions=["3.11","3.12.16"]+(["3.12.16-numeric-modern"] if (root/"python-lab-3.12.16-numeric-modern").is_dir() else [])
records={}
for version in versions:
  path=root/f"python-lab-{version}"
  if not path.is_dir():
    records[version]={"status":"NO_VERIFICADO","reason":"ARTIFACT_MISSING"}
    continue
  try:
    codes={stage:int((path/f"{stage}-rc.txt").read_text()) for stage in ("abi","wheel","build","install","test","parity")}
    record={"status":"CANDIDATE_EXACT_OFFHOST" if not any(codes.values()) else "BLOCKED","stage_codes":codes,
            "actual_version":(path/"python-version.txt").read_text().strip(),"base":(path/"base-image-id.txt").read_text().strip()}
    if (path/"wheel-matrix.json").is_file():
      wheel=json.loads((path/"wheel-matrix.json").read_text())
      record["package_changes"]=wheel["changes"]; record["package_issues"]=wheel["issues"]
    if (path/"parity.json").is_file():
      record["parity"]=json.loads((path/"parity.json").read_text())
    records[version]=record
  except (OSError,ValueError,KeyError,TypeError):
    records[version]={"status":"NO_VERIFICADO","reason":"ARTIFACT_SCHEMA_MISMATCH"}
baseline=records["3.11"]
baseline_pass=baseline.get("status")=="CANDIDATE_EXACT_OFFHOST" and "parity" in baseline
for version,record in records.items():
  if version=="3.11" or record.get("status")!="CANDIDATE_EXACT_OFFHOST":
    continue
  if not baseline_pass:
    record["status"]="NO_VERIFICADO"; record["reason"]="BASELINE_PARITY_UNAVAILABLE";continue
  try:
    a=baseline["parity"];b=record["parity"]
    aa=a["vector"];bb=b["vector"]
    exact_finance=aa["finance"]==bb["finance"] and a["strict_finance_sha256"]==b["strict_finance_sha256"]
    exact_native=aa["native"]==bb["native"] and a["native_sha256"]==b["native_sha256"]
    av=aa["numeric_values"];bv=bb["numeric_values"]
    broker_exact=aa["broker_wire"]==bb["broker_wire"]
    backend_exact=a["msgpack_backend"]==b["msgpack_backend"]
    flags_exact=aa["technical_flags"]==bb["technical_flags"] and aa["aiops_labels"]==bb["aiops_labels"]
    numeric=len(av)==len(bv) and all(math.isclose(x,y,rel_tol=1e-12,abs_tol=1e-10) for x,y in zip(av,bv))
    max_delta=max((abs(x-y) for x,y in zip(av,bv)),default=0.0)
    record["comparison"]={"exact_finance":exact_finance,"exact_native":exact_native,"numeric_tolerance_pass":numeric,
      "max_abs_numeric_delta":max_delta,"broker_wire_exact":broker_exact,"msgpack_backend_exact":backend_exact,"technical_aiops_flags_exact":flags_exact,"cpu_ratio":b["cpu_median_20_iterations_seconds"]/a["cpu_median_20_iterations_seconds"],
      "wall_ratio":b["wall_median_20_iterations_seconds"]/a["wall_median_20_iterations_seconds"],
      "rss_ratio":b["peak_rss_kib"]/a["peak_rss_kib"]}
    # These are small synthetic probes rather than native long-running process
    # performance evidence. No sizing or production performance conclusion.
    # Synthetic regression budgets with generous runner-variance tolerance;
    # do not size or assert production performance from this measurement.
    ratios=record["comparison"]
    within_budget=ratios["cpu_ratio"]<=1.25 and ratios["wall_ratio"]<=1.5 and ratios["rss_ratio"]<=1.15
    record["comparison"]["within_synthetic_regression_budgets"]=within_budget
    record["status"]="QUALIFIED_OFFHOST_ONLY" if exact_finance and exact_native and numeric and broker_exact and backend_exact and flags_exact and within_budget else "BLOCKED"
  except (ValueError,ZeroDivisionError,TypeError,KeyError):
    record["status"]="NO_VERIFICADO";record["reason"]="PARITY_SCHEMA_OR_TIMING_UNAVAILABLE"
qualified=[v for v,x in records.items() if x["status"]=="QUALIFIED_OFFHOST_ONLY"]
summary={"schema":1,"exact_source":"130c0466bf11fbbcb1eb281c1dc8a144b5f89646",
         "exact_tree":"48cdd90ef2b0688b22ae21eb9580ea2dbd683743","baseline_available":baseline_pass,
         "highest_qualified_offhost_only":"3.12.16" if "3.12.16" in qualified else None,
         "modern_numeric_qualified_offhost_only":"3.12.16-numeric-modern" in qualified,
         "status":"OFFHOST_COMPATIBILITY_ONLY" if "3.12.16" in qualified else "NO_MIGRATION_AUTHENTICATED",
         "records":records}
dest.write_text(json.dumps(summary,sort_keys=True,indent=2,allow_nan=False)+"\n")
print(json.dumps({k:v.get("status") for k,v in records.items()}))

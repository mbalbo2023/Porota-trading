"""Bind the new install to its own NAV prefix and the untouched historical opening and execution stream."""
import json
import hashlib
from datetime import datetime
from pathlib import Path
import sys

def validate(x,run):
    assert __debug__ and x["state"]=="OBSERVED" and x["read_only"] is True and x["orders_guard"]=="BLOCKED"
    assert x["execution_mode"]=="SIMULATION" and x["operating_mode"]=="PRODUCTION_PAPER"
    assert x["shadow_isolated"] and x["roles_running"] and run["state"]=="VALIDADO_RUNTIME"
    assert all(x[k]==run[k] for k in ("deployment_sha","image_id","source_sha","source_tree"))
    c,=x["chunks"]
    assert x["provider_requests"]==x["postflight"]["orders"]==c["real_orders_sent"]==run["real_orders_sent"]==0
    assert c["query_only"] and datetime.fromisoformat(c['observed_at_utc'])>datetime.fromisoformat(run["deployment_phases"]["physical_installation"]["observed_at"])
    r=c["report"]
    nav=r["fund_dates"]
    f=run["paper_exit_continuity"]
    assert nav["runtime_receipt_match"] and nav["sha256"]==f["native_ledger_sha256"]
    assert f["native_prefixes_verified_after_start"] is True and f["writer_reserved_through_retire"] is True
    g=r["gate_ten"]
    assert f["predecessor_source_sha"]=="db75e9d5721b9788bffb7c8568c47d098a664d0e" and run["source_sha"]=="08f9a136deb51a80b087960865fd1d7a6cb4c71b"
    assert g["historical_source"] is True and g["source_match"] is True and g["sha256"]=="498c703363b0cbb7532b097765b364641df350f59c5f63fed987d9fd8463ece3"
    assert g["date"]=="2026-12-16" and g["classification"]=="T10_CURRENT" and g["phase"]=="T_MINUS_10"
    assert g["in_window"] is False and g["admission_allowed"] is False
    assert g["admission_reason"]=="PAPER_RELEASE_REVALIDATION_OUTSIDE_SESSION" and r["spot"]!="OPEN"
    assert r["exposure_now"]["open_by_family"]=={"spot":0,"caucion":0,"future":0} and not r["exposure_now"]["active"]
    assert r["exit_check"]["active"]==0
    entries=r["decisions_today"]["fills"]
    h=hashlib.sha256(json.dumps(entries,allow_nan=False,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    assert h=="6006d2cb1ba639e4cb160bcfa5f1ac989bc1275990fa6a3e3ff7791700f437d4" and len(entries)==78
    assert r["review_clocks"]["changes"]==0
    print("HISTORICAL_GATE_AND_FILLS_VERIFIED",len(entries),h,nav["prior_events"],g["classification"],g["admission_reason"])

def regression(x,run):
    import contextlib
    import io
    from copy import deepcopy
    for k,v in (("source_match",False),("historical_source",False),("sha256","0"*64),("admission_allowed",True),("in_window",True)):
        altered=deepcopy(x)
        altered["chunks"][0]["report"]["gate_ten"][k]=v
        try:
            with contextlib.redirect_stdout(io.StringIO()):validate(altered,run)
        except AssertionError:continue
        raise AssertionError("accepts changed opening")
    changed=deepcopy(x)
    changed["chunks"][0]["report"]["decisions_today"]["fills"][0]["quantity"]="CORRUPT"
    try:
        with contextlib.redirect_stdout(io.StringIO()):validate(changed,run)
    except AssertionError:return
    raise AssertionError("accepts changed executions")


if __name__=="__main__":
    x,run=json.loads(Path(sys.argv[2]).read_bytes()),json.loads(Path(sys.argv[1]).read_bytes())
    validate(x,run)
    regression(x,run)
    print("NEGATIVE_CONTINUITY_CHECKS",6)

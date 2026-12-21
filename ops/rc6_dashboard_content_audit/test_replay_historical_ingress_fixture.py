"""Fail-closed tests for EXIT prefix replay. No live data, network or DB."""
from pathlib import Path
import json, tempfile, zipfile
from replay_historical_ingress import artifact, sha, run_worker, TREES, DAYS

ROOT=Path(__file__).resolve().parents[1]
AT="2026-12-16T14:00:30+00:00"
def row(ref,why,supervisor="RUNNING",reader="READY",sat="2026-12-16T14:00:20+00:00",rat="2026-12-16T14:00:20+00:00"):
    return {"ref":ref,"day":DAYS[0],"family":"BONOS","exit_at":AT,"exit_reason":why,"locked":True,
        "supervisor_state":supervisor,"supervisor_at":sat,"supervisor_age_us":None,
        "reader_state":reader,"reader_at":rat,"reader_age_us":None}

def main():
    rows=[row("degraded","EXIT_READER_UNAVAILABLE",reader="DEGRADED"),
          row("stale","EXIT_SUPERVISOR_STALE",sat="2026-12-16T14:00:00+00:00"),
          row("unobserved","READY"),row("no-reader","EXIT_READER_UNAVAILABLE",reader=None,rat=None)]
    old=run_worker(ROOT/"capacity_baseline",TREES[0],rows)
    new=run_worker(ROOT/"repo_rc6",TREES[1],rows)
    assert old==new
    assert [r["verdict"] for r in new["results"]]==["EXACT_PREFIX_VETO","EXACT_PREFIX_VETO","PREFIX_PASSED_NOT_FULL_READY","EXACT_PREFIX_VETO"]
    corrupt=[dict(rows[0],exit_reason="READY")]
    try:run_worker(ROOT/"repo_rc6",TREES[1],corrupt)
    except RuntimeError:pass
    else:raise AssertionError("inconsistent historical result accepted")
    with tempfile.TemporaryDirectory() as directory:
        base=Path(directory);p=base/"x.zip"
        fake={"status":"OBSERVED","real_orders_sent":0,"query_only":True,"read_only":True,
              "provider_requests":0,"host_mutations":0,"days":[{"session_date_art":d} for d in DAYS]}
        with zipfile.ZipFile(p,"w") as z:z.writestr("one.json",json.dumps(fake))
        assert artifact(base,("x.zip",sha(p.read_bytes())))==fake
        try:artifact(base,("x.zip","0"*64))
        except AssertionError:pass
        else:raise AssertionError("wrong evidence hash accepted")
        fake["provider_requests"]=1
        with zipfile.ZipFile(p,"w") as z:z.writestr("one.json",json.dumps(fake))
        try:artifact(base,("x.zip",sha(p.read_bytes())))
        except AssertionError:pass
        else:raise AssertionError("provider requests accepted")
    print("HISTORICAL_INGRESS_FIXTURE_PASS")
if __name__=="__main__":main()

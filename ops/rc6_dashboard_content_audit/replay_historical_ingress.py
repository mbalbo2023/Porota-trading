"""Offline differential replay of persisted EXIT admission prefixes, no fake portfolio.
Artifacts are prior READ_ONLY SQL projections; close ledger and scanner counts are
factual comparisons, not an alternative market path or synthetic replay of P&L.
"""
import argparse, collections, hashlib, io, json, os, sqlite3, subprocess, sys, tarfile, tempfile, zipfile
from pathlib import Path
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

TREES=("204c027bd786e73fc5e731e6986faabb714eb625","2fa2063cb50e7cb136d8e49cc9540fa6faea6943")
SOURCES=("23486e72e88ebe9182b804ea34ae7ab7a9b3ce4b","6af4a539b8df53817db452694de5f6569f4e4c88")
ZIPS={
 "old":("fine-rca-50712237114.zip","6b035924835b034f3451a7a7425dd59a19cc359414abd9b02f216326d9c1300f"),
 "new":("reconcile-caucion-50718777293.zip","c61c5a00fdb4bd757805b28287181fd7a4d72d32e89a289894af14edd1b8984d"),
 "latency":("exit-rca-50713766769.zip","7f61cc1f0ef3d06b86057f6b39abefc36afb9bbe830b994d8bf9075b13e68694"),
 "scanner":("wheel-complement-50707414980.zip","d75ebcd29665e67a346fbe608f8aa421bf32add72b8e932c8078547271dad3fa"),
 "ledger":("wheel-audit-50706805711.zip","791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"),
}
FAMILIES=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES","FUTUROS","CAUCIONES","FCI")
DAYS=tuple(f"2026-12-{n}" for n in (16,17,18))
PREFIX_REASONS={f"EXIT_{role}_{kind}" for role in ("READER","SUPERVISOR") for kind in ("UNAVAILABLE","STALE","FUTURE","INVALID_CLOCK")}

def sha(raw): return hashlib.sha256(raw).hexdigest()

def artifact(base, item):
    name,digest=item
    path=base/name; assert path.stat().st_size<=4*1024*1024
    assert sha(path.read_bytes())==digest
    with zipfile.ZipFile(path) as z:
        entries=z.infolist();assert len(entries)==1 and 0<entries[0].file_size<=4*1024*1024
        value=json.loads(z.read(entries[0]))
    assert value["status"]=="OBSERVED" and value["real_orders_sent"]==0
    assert value["query_only"] is True and value["read_only"] is True
    assert value["provider_requests"]==0 and value["host_mutations"]==0
    assert tuple(d["session_date_art"] for d in value["days"])==DAYS
    return value

class UnobservedBoundary(Exception):pass

def worker(root, rows):
    # Fresh interpreter and no operational filesystem paths. Replay just the
    # historical state/clock prefix actual admission checks before live proof.
    def forbid(event,args):
        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
            raise RuntimeError("REPLAY_NETWORK_OR_PROCESS_DENIED")
    sys.addaudithook(forbid)
    sys.path.insert(0,str(root))
    os.environ["POROTA_RC6_MARKET_PROVIDER"]="IOL_REST"
    os.environ["POROTA_RUNTIME_SCHEMA_READY"]="1"
    import bm_exit_supervisor as actual
    assert Path(actual.__file__).resolve()==root/"bm_exit_supervisor.py"
    def boundary(*args,**kwargs):
        raise UnobservedBoundary("LIVE_OWNER_AND_PORTFOLIO_PROOF_NOT_CAPTURED")
    # Never replace missing proof with PASS; stop exactly at unavailable data.
    actual._iol_reader_proof_error=boundary
    results=[]
    with sqlite3.connect(":memory:") as db:
        db.row_factory=sqlite3.Row
        for name in ("paper_supervisor_state","paper_exit_reader_state"):
            db.execute(f"CREATE TABLE {name}(id INTEGER PRIMARY KEY,heartbeat_at TEXT,state TEXT,detail TEXT)")
        for r in rows:
            for name,role in (("paper_supervisor_state","supervisor"),("paper_exit_reader_state","reader")):
                db.execute(f"DELETE FROM {name}")
                state,ts=r[role+"_state"],r[role+"_at"]
                if state is not None:
                    db.execute(f"INSERT INTO {name} VALUES(1,?,?,?)",(ts,state,"NOT_CAPTURED_DO_NOT_USE"))
            at=datetime.fromisoformat(r["exit_at"]);assert at.tzinfo is not None
            evidence={}
            try:
                t,reason=actual.admission_at_snapshot(SimpleNamespace(),lambda:at,connection=db,evidence=evidence)
                assert t==at and reason in PREFIX_REASONS
                verdict="EXACT_PREFIX_VETO"
                for role in ("supervisor","reader"):
                    if role+"_age_us" in evidence and r[role+"_age_us"] is not None:
                        assert r[role+"_age_us"]==evidence[role+"_age_us"]
                assert reason==r["exit_reason"],(r["exit_reason"],reason)
            except UnobservedBoundary:
                assert r["exit_reason"] not in PREFIX_REASONS
                reason="UNOBSERVED_PORTFOLIO_OWNER_PROOF";verdict="PREFIX_PASSED_NOT_FULL_READY"
            results.append({"ref":r["ref"],"day":r["day"],"family":r["family"],"historical_reason":r["exit_reason"],
                            "verdict":verdict,"replayed_reason":reason,"locked_at_historical_cut":r["locked"]})
            db.rollback()
    return {"results":results,"module_sha256":sha(Path(actual.__file__).read_bytes())}

def run_worker(root, expected_tree, rows):
    root=root.resolve()
    def git(*args):
        return subprocess.check_output(["git","-C",str(root),*args],text=True).strip()
    assert git("rev-parse","HEAD^{tree}")==expected_tree
    # Freeze exactly the tracked tree, not a dirty shared worktree.
    raw=json.dumps(rows,allow_nan=False,separators=(",",":")).encode()
    with tempfile.TemporaryDirectory(prefix="rc6-historical-replay-") as tmp:
        frozen=Path(tmp)/"source";frozen.mkdir()
        tar=subprocess.check_output(["git","-C",str(root),"archive","--format=tar",expected_tree],timeout=20)
        assert len(tar)<=64*1024*1024
        with tarfile.open(fileobj=io.BytesIO(tar)) as archive:
            archive.extractall(frozen,filter="data")
        completed=subprocess.run([sys.executable,"-I","-B",str(Path(__file__).resolve()),"--worker",str(frozen)],
                  cwd=tmp,input=raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=30,
                  env={"PATH":os.defpath})
        if completed.returncode:raise RuntimeError("REPLAY_WORKER_FAILED "+completed.stderr.decode()[-800:])
    assert len(completed.stdout)<=2*1024*1024
    return json.loads(completed.stdout)

def per_family(day_old,day_new,day_scanner,day_latency,oldrows,newrows):
    assert day_old["baseline_match"] and day_new["baseline_match"]
    assert day_old["ledger"]["census"]==day_new["ledger"]["census"]
    assert day_old["ledger"]["summary"]==day_new["ledger"]["summary"]
    assert day_old["causal_buy_gate"]==day_new["causal_buy_gate"]
    assert day_old["family_scanner_rca"]==day_new["family_scanner_rca"]
    assert day_old["independent_family_rca"]==day_new["independent_family_rca"]
    scanner=day_scanner["scanner"]["by_recorded_release"]
    assert len(scanner)==1
    scanner=scanner[0]
    summary={s["family"]:s for s in day_old["ledger"]["summary"]}
    gates=collections.defaultdict(collections.Counter)
    for item in day_old["causal_buy_gate"]["gate_counts"]:
        family,result,reason=item["key"];gates[family][(result,reason)]+=item["count"]
    families={}
    by_family=day_old["family_scanner_rca"]["releases"][0]["families"]
    for family in FAMILIES:
        record={"factual_spot_ledger":summary.get(family),
                "factual_buy_intent_gate_counts":[{"result":r,"reason":why,"count":n} for (r,why),n in sorted(gates[family].items())],
                "factual_scanner":scanner["families"].get(family),
                "factual_scanner_clock_receipts":by_family.get(family,{}).get("clock_receipts"),
                "candidate_replay_new_fills":None,"candidate_pnl":None}
        for label,rows in (("baseline_engine",oldrows),("candidate_engine",newrows)):
            record[label]={"EXIT_prefix":dict(collections.Counter(r["verdict"] for r in rows if r["family"]==family)),
                          "exact_prefix_reasons":dict(collections.Counter(r["historical_reason"] for r in rows if r["family"]==family and r["verdict"]=="EXACT_PREFIX_VETO"))}
        if family in ("FUTUROS","FCI","CAUCIONES"):
            record["independent_factual_lifecycle"]=day_old["independent_family_rca"][{"FUTUROS":"futures","FCI":"fci","CAUCIONES":"caucion"}[family]]
        families[family]=record
    return {"session_date_art":day_old["session_date_art"],"historical_release": {"sha":scanner["sha"],"tree":scanner["tree"]},
            "historical_ledger":day_old["ledger"]["census"],"families":families,
            "factual_EXIT_round_groups":day_latency["exit_decisions"]["groups"],
            "factual_gateway_latency_rolling_windows":day_latency["trade_latency"]["day_distribution_of_rolling_windows"],
            "new_gateway_latency":"NO_VERIFICADO_WITHOUT_IDENTICAL_RAW_STREAM_AND_REST_TIMING",
            "gateway_match_effect":"DIAGNOSTIC_ONLY; SAME_MATCH_PREDICATE; HISTORICAL_PRICE_SIZE_SESSION_AND_INTERMEDIATE_REVISIONS_MISSING"}

def main():
    if len(sys.argv)==3 and sys.argv[1]=="--worker":
        print(json.dumps(worker(Path(sys.argv[2]),json.load(sys.stdin)),allow_nan=False))
        return 0
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--artifacts",required=True,type=Path);p.add_argument("--baseline",required=True,type=Path)
    p.add_argument("--candidate",required=True,type=Path);p.add_argument("--out",required=True,type=Path)
    a=p.parse_args()
    data={k:artifact(a.artifacts,v) for k,v in ZIPS.items()}
    assert (data["old"]["source_sha"],data["old"]["source_tree"])==(SOURCES[0],TREES[0])
    assert (data["new"]["source_sha"],data["new"]["source_tree"])==(SOURCES[1],TREES[1])
    rows=[dict(r,day=d["session_date_art"]) for d in data["old"]["days"] for r in d["causal_buy_gate"]["clock_receipts"]]
    assert len(rows)==177 and len({r["ref"] for r in rows})==177
    old=run_worker(a.baseline,TREES[0],rows);new=run_worker(a.candidate,TREES[1],rows)
    assert old["results"]==new["results"] and old["module_sha256"]==new["module_sha256"]
    days=[]
    for i,day in enumerate(DAYS):
        args=[data[key]["days"][i] for key in ("old","new","scanner","latency")]
        days.append(per_family(*args,*[[r for r in rev["results"] if r["day"]==day] for rev in (old,new)]))
    assert sum(d["historical_ledger"]["fills"] for d in days)==264 and sum(d["historical_ledger"]["closed"] for d in days)==129
    report={"status":"PASS_EXACT_PREFIX_ONLY","input_zip_sha256":{k:v[1] for k,v in ZIPS.items()},
        "baseline_source":SOURCES[0],"candidate_source":SOURCES[1],"source_tree":TREES[1],
        "exit_code_sha256":old["module_sha256"],"network":"DENIED","operational_db_access":False,"real_orders_sent":0,
        "scope":"OFFHOST_SQLITE_MEMORY_REPLAY_OF_HISTORIC_STATE_AND_CLOCKS_ONLY",
        "receipt_coverage":{"replayed":len(rows),"by_result":dict(collections.Counter(r["verdict"] for r in old["results"]))},
        "pnl_counterfactual":"NO_VERIFICADO_NO_COMPLETE_RAW_MARKET_OR_ALTERNATIVE_FILLS",
        "days":days}
    a.out.write_text(json.dumps(report,indent=2,allow_nan=False,sort_keys=True)+"\n")
    print("REPLAY",report["status"],report["receipt_coverage"])
    return 0
if __name__=="__main__":raise SystemExit(main())

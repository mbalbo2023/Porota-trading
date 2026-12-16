"""Check that byte-bounded projection and the installed validator see the same universe."""
import ast,hashlib,json,os,sqlite3,tempfile,time
from pathlib import Path
from datetime import datetime,timezone,timedelta
from collections import Counter,defaultdict
from zoneinfo import ZoneInfo
from rc6_dynamic_universe.common import digest
from rc6_validation_runtime import read_object
import rc6_validation_dynamic as v

TZ=ZoneInfo("America/Argentina/Buenos_Aires")
def safe(x):return x
def stamp(x):return datetime.fromisoformat(x).isoformat() if x else None
def load():
    tree=ast.parse(Path(__file__).with_name('read_wheel_now.py').read_bytes())
    body,=[ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and getattr(n.targets[0],"id","")=="OBSERVER"]
    method,=[n for n in ast.walk(ast.parse(body)) if isinstance(n,ast.FunctionDef) and n.name=="source_matrix"]
    exec(compile(ast.Module(body=[method],type_ignores=[]),"<post-snapshot>","exec"),globals())

if __name__=="__main__":
    load()
    with tempfile.TemporaryDirectory() as tmp:
        base=Path(tmp)
        path=base/'db'/'test.db'
        os.environ["POROTA_VALIDATION_ROOT"]=str(base/"validation")
        os.environ["POROTA_IOL_SHADOW_CACHE_PATH"]=str(base/"test.json")
        cache=v.iol_cache_path(base)
        now=datetime.now(timezone.utc)
        at=(now-timedelta(seconds=1)).isoformat()
        mark=(now-timedelta(seconds=2)).isoformat()
        prev=(now-timedelta(days=1)).isoformat()
        marker={k:"a"*40 for k in v.IDENTITY}
        marker.update(recorded_at=mark,market_provider="IOL_REST")
        universe=[f"T{n}" for n in range(4500)]
        p=dict(scheduled_symbols=universe,scheduled=len(universe),generation_started_at=mark,cycle_id=118,release={k:marker[k] for k in v.IDENTITY},
               universe_fingerprint=hashlib.sha256(",".join(universe).encode()).hexdigest()[:16])
        rows=[dict(symbol=sym,instrument_type="ACCIONES",currency="ARS",market="BCBA",term="t1",state="READY",source=v.IOL_REST,
                   captured_at=at,quote=dict(last=900.,provider_observed_at=at),unrelated="ajeno"*850+"á") for sym in universe[:-1]]
        rows[0]["currency"]="OTHER"
        rows[1]["quote"]["last"]=0
        rows[2]["captured_at"]=prev
        rows[2].update(last_refresh_failed_at=at,state="CACHE_STALE",source_state="SOURCE_UNAVAILABLE")
        rows[3]["state"]="UNAVAILABLE"
        rows.append(rows[4])
        data=dict(progress=p,symbols=rows,refreshed_at=at,market="BCBA",term="t1",mode="SHADOW",source=v.IOL_REST,decision_effect="OBSERVE_ONLY")
        with cache.open("w") as out:json.dump(data,out,ensure_ascii=False)
        assert 16*1024**2<cache.stat().st_size<=v._SIZE_LIMIT
        c=v.iol_coverage_from_payload(data,now=now,release=marker)
        assert c["observed"]==4494 and c["missing_keys"]==6, c.get("missing_by_reason")
        expected=source_matrix()
        assert expected["retried"]==[[universe[2],at,"SOURCE_UNAVAILABLE","CACHE_STALE"]]
        assert expected["coverage"]["missing_by_reason"]==c["missing_by_reason"]
        assert len(expected["rows"])==4500 and [r[1] for r in expected["rows"][:5]]==["IDENTITY","PRICE","PREVIOUS","UNAVAILABLE","DUPLICATE"]
        assert expected["rows"][-1][1]=="ABSENT" and not expected["view_receipt"]
        rec=dict(schema=v.IOL_REVIEW_SCHEMA,evaluated_at=now.isoformat(),release=p["release"],publication=v.iol_cache_identity(cache),
                entry_authority=False,coverage=c,safety={})
        cache.with_name(v.IOL_REVIEW).write_text(json.dumps(dict(rec,sha256=digest(rec))))
        result=source_matrix()
        assert result["coverage_matches"] and result["view_receipt"]
        os.utime(cache,None)
        assert not source_matrix()["view_receipt"]
        print("PASS streamed receipt",cache.stat().st_size,len(result["rows"]),result["coverage"]["observed"])

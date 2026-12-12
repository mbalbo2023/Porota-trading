"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'import json,traceback\ntry:\n    exec(compile(\'from datetime import datetime, timezone\\nfrom hashlib import sha256\\nimport json\\nimport os\\nimport re\\nimport sqlite3\\nimport sys\\nimport time\\n\\nfrom cg_paper_workspace import database_path\\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\\nfrom rc6_trader_dashboard.projection import Projection, Store\\n\\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\\nnow = datetime.now(timezone.utc)\\ncutoff = datetime.fromisoformat("2026-12-11T18:41:34.599435+00:00")\\nfrom_at, to_at = "2026-12-11T18:40:00", "2026-12-11T18:42:05"\\n\\ndef object_detail(raw):\\n    try:\\n        x = json.loads(raw[raw.index("{"):])\\n        return x if isinstance(x, dict) else {}\\n    except (AttributeError, TypeError, ValueError):\\n        return {}\\n\\ndef bounded_int(value):\\n    return value if type(value) is int and 0 <= value < 10**12 else None\\n\\ndef named_keys(row, keys):\\n    if not isinstance(row, dict):\\n        return None\\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\\n\\ndef reason(value):\\n    return value if isinstance(value,str) and re.fullmatch("[A-Z0-9_]{1,100}",value) else None\\n\\n\\nimport base64,gzip,traceback\\nfrom datetime import timedelta\\nfrom decimal import Decimal as D\\nfrom types import SimpleNamespace\\nfrom co_market_sessions_hf6 import TZ\\n\\ndef historical_eod():\\n    from rc6_spot_carry import _bid_history\\n    from be_paper_engine import PaperStore\\n    from bq_exit_policy import PaperSessionPolicy\\n    policy=PaperSessionPolicy()\\n    broker=SimpleNamespace(signal_min_samples=max(3,int(os.getenv("PAPER_SIGNAL_MIN_SAMPLES","6"))),\\n        signal_window_minutes=max(15,int(os.getenv("PAPER_SIGNAL_WINDOW_MINUTES","90"))),\\n        quote_max_age_seconds=int(os.getenv("PAPER_BOOK_MAX_AGE_SECONDS","120")),\\n        trade_max_age_seconds=int(os.getenv("PAPER_TRADE_MAX_AGE_SECONDS","900")),\\n        score_threshold=D(os.getenv("PAPER_SCORE_THRESHOLD","0.62")),participation=D("0.10"))\\n    results=[]\\n    for p in db.execute("""SELECT p.*,i.due_at AS first_intent FROM paper_positions p JOIN paper_exit_intents i USING(paper_id)\\n        WHERE p.asset_class IN (\\\'ACCIONES\\\',\\\'CEDEARS\\\') AND p.source=\\\'PRODUCTION_PAPER\\\' AND p.status=\\\'CLOSED\\\'\\n        AND julianday(p.opened_at)>=julianday(\\\'2026-12-11T03:00:00Z\\\') AND julianday(p.opened_at)<julianday(\\\'2026-12-12T03:00:00Z\\\')\\n        ORDER BY p.opened_at""").fetchall():\\n        rec=dict(symbol=p[\\\'symbol\\\'],at=p[\\\'first_intent\\\'],actual=p[\\\'close_reason\\\'])\\n        results.append(rec)\\n        if not str(p[\\\'close_reason\\\']).startswith(\\\'EOD\\\'):\\n            rec.update(reason=\\\'NOT_EOD\\\')\\n            continue\\n        at=datetime.fromisoformat(p[\\\'first_intent\\\']).astimezone(TZ)\\n        id5=tuple(p[k] for k in (\\\'symbol\\\',\\\'asset_class\\\',\\\'market\\\',\\\'currency\\\',\\\'settlement\\\'))\\n        row=db.execute("""SELECT * FROM market_snapshots WHERE source=\\\'PRODUCTION_PAPER\\\'\\n             AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?\\n             AND julianday(observed_at)<=julianday(?) AND julianday(observed_at)>=julianday(?) ORDER BY id DESC LIMIT 1""",\\n             (*id5,at.isoformat(),p[\\\'opened_at\\\'])).fetchone()\\n        if not row:\\n            rec.update(reason="NO_SNAPSHOT_AS_OF_INTENT")\\n            continue\\n        try:\\n            q=PaperStore.quote_from_snapshot(row)\\n            rec.update(id=row[\\\'id\\\'],bid=str(q.bid),book_at=q.book_at,quantity=p[\\\'quantity\\\'],\\n                       available=str(broker.participation*q.bid_size),quote_error=q.time_error(at.isoformat(),max_age_seconds=broker.quote_max_age_seconds))\\n            lower=max(at-timedelta(minutes=broker.signal_window_minutes),policy.bounds(at,p)[0])\\n            recent=db.execute("""SELECT id,observed_at,book_at,bid,ask,bid_size FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd\\n                  WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<=julianday(?)\\n                  AND source=\\\'PRODUCTION_PAPER\\\' AND symbol=? AND asset_class=? AND market=? AND currency=? AND settlement=?\\n                  AND metadata_source IS ? ORDER BY id DESC""",(lower.isoformat(),at.isoformat(),*id5,q.metadata_source)).fetchall()\\n            from rc6_signal_contracts import spaced_event_indices\\n            ok={}\\n            for t in recent:\\n                if not t["book_at"]:continue\\n                bt=datetime.fromisoformat(t["book_at"])\\n                obs=datetime.fromisoformat(t["observed_at"])\\n                if (lower<=bt<=obs<=at and (obs-bt).total_seconds()<=broker.quote_max_age_seconds\\n                    and D(t[\\\'bid_size\\\'])*broker.participation>=D(p["quantity"]) and 0<D(t["bid"])<=D(t["ask"])):\\n                    ok.setdefault(bt,str(t["bid"]))\\n            clocks=sorted(ok)\\n            idx=spaced_event_indices(clocks,broker.signal_min_samples,minimum_gap_seconds=60,maximum_gap_seconds=broker.trade_max_age_seconds)\\n            rec.update(qualifying=len(ok),seen=len(recent),required=broker.signal_min_samples,\\n                 chain=[(clocks[i].isoformat(),ok[clocks[i]])for i in idx],\\n                 book_matches=bool(clocks and clocks[-1]==datetime.fromisoformat(q.book_at)),\\n                 book_source=q.metadata_source)\\n            class Plan:\\n                def execute(self,statement,params):\\n                    rec["plan"]=[r[3] for r in db.execute("EXPLAIN QUERY PLAN "+statement,params)]\\n                    return db.execute(statement,params)\\n            t0=time.monotonic()\\n            try:\\n                pts,pairs=_bid_history(Plan(),broker,p,q,at,policy)\\n            finally:\\n                rec["read_ms"]=round((time.monotonic()-t0)*1000,1)\\n\\n            bids=[price for _,price in pts]\\n            momentum=(sum(bids[-3:])/3)/(sum(bids[-8:])/len(bids[-8:]))-1\\n            spread=q.ask/q.bid-1\\n            score=min(D(1),max(D(0),D("0.5")+momentum*40-spread*10))\\n            rec.update(points=len(pts),gaps=len(pairs),momentum=str(momentum),spread=str(spread),score=str(score),threshold=str(broker.score_threshold),\\n                       passes_signal=score>=broker.score_threshold and momentum>0 and spread<=D(".02"))\\n        except sqlite3.Error as exc:\\n            rec[\\\'reason\\\']=getattr(exc,\\\'sqlite_errorname\\\',\\\'SQLITE_UNKNOWN\\\')\\n        except (TypeError,ValueError,ArithmeticError,AttributeError,KeyError) as exc:\\n            rec[\\\'reason\\\']=str(exc)[:90] if isinstance(exc,ValueError) else type(exc).__name__\\n    return {"hypothesis":"AS_OF_LAST_RETAINED_SNAPSHOT_BEFORE_INTENT_NO_AUTHORITY","rows":results}\\n\\nwith Store(database_path(),now=now) as store:\\n    db=store.connection\\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\\n    runtime=Projection(store).runtime\\n    assert runtime[\\\'mode\\\']=="PRODUCTION_PAPER" and runtime[\\\'real_orders_sent\\\']==0\\n    records={"historical_eod":{"state":"OBSERVED","items":historical_eod()}}\\n    raw=base64.b64encode(gzip.compress(json.dumps(records,separators=(",",":"),allow_nan=False).encode())).decode()\\n    print(json.dumps(dict(page=0,compressed=raw,mode=runtime[\\\'mode\\\'],real_orders_sent=0,observed_at_utc=now.isoformat(),query_only=True)))\\n\', \'EOD_REVIEW\',\'exec\'))\nexcept Exception as problem:\n    frames=[(x.name,x.lineno) for x in traceback.extract_tb(problem.__traceback__)[-4:]]\n    print(json.dumps(dict(probe_error=type(problem).__name__,frames=frames)))\n'

def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, paper_exit_handoff, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        carried = {}
        if check_continuity:
            with paper_exit_handoff(ROOT / DB_RELATIVE, current["database"], allow_native_fund_handoff=True,
                                    carried_by_state=carried, read_only=True):
                pass
        import base64,gzip
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=65)
            if result.returncode:
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",exit_continuity=carried if check_continuity else None)


def main():
    from scripts.porota_actions_host import connection, ssh_run
    check_continuity = sys.argv[3] == "before"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["real_orders_sent"] == 0
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>12582912:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    return int(sys.argv[3] == "after" and any(not item.get("applied_nav") for item in receipt["funds"].values()))


if __name__=="__main__":
    raise SystemExit(main())

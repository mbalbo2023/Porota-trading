"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'from datetime import datetime, timezone\nfrom hashlib import sha256\nimport json\nimport os\nimport re\nimport sqlite3\nimport sys\nimport time\n\nfrom cg_paper_workspace import database_path\nfrom rc6_dynamic_universe.iol_capacity import read_cycles\nfrom rc6_trader_dashboard.projection import Projection, Store\n\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\nnow = datetime.now(timezone.utc)\ncutoff = datetime.fromisoformat("2026-12-11T18:41:34.599435+00:00")\nfrom_at, to_at = "2026-12-11T18:40:00", "2026-12-11T18:42:05"\n\ndef object_detail(raw):\n    try:\n        x = json.loads(raw[raw.index("{"):])\n        return x if isinstance(x, dict) else {}\n    except (AttributeError, TypeError, ValueError):\n        return {}\n\ndef bounded_int(value):\n    return value if type(value) is int and 0 <= value < 10**12 else None\n\ndef named_keys(row, keys):\n    if not isinstance(row, dict):\n        return None\n    return {k:v for k in keys if (v := bounded_int(row.get(k))) is not None}\n\ndef reason(value):\n    return value if isinstance(value,str) and re.fullmatch("[A-Z0-9_]{1,100}",value) else None\n\ndef section(fn):\n    deadline = time.monotonic() + 3\n    db.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)\n    try:\n        return {"state":"OBSERVED", "items":fn()}\n    except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:\n        return {"state":"BLOQUEADO", "reason":type(exc).__name__}\n    finally:\n        db.set_progress_handler(None, 0)\n\n\nimport base64,gzip\nstart,end="2026-12-11T03:00:00","2026-12-12T03:00:00"\n\nfrom decimal import Decimal as D\nfrom datetime import timedelta\nfrom co_market_sessions_hf6 import TZ,BYMA_PAPER_SPOT\nfrom ak_byma_calendar import es_dia_habil_operativo\nfrom collections import Counter\ndef allrows(sql,args=()):\n    return [list(z) for z in db.execute(sql,args)]\ndef cat():\n    return allrows("""SELECT f.instrument_type,f.market,f.currency,f.settlement,f.status,f.capability,\n        f.settlement_source,p.can_simulate,p.status,COUNT(*),MAX(f.last_seen_at)\n        FROM financial_instrument_catalog f LEFT JOIN candidate_identity_v2 p\n        USING(ticker,instrument_type,market,currency,settlement)\n        WHERE f.market=\'BYMA\' AND f.instrument_type IN (\'ACCIONES\',\'CEDEARS\',\'ETFS\',\'BONOS\',\'LETRAS\',\'OBLIGACIONES\')\n        GROUP BY 1,2,3,4,5,6,7,8,9""")\ndef usd():\n    return allrows("""SELECT f.ticker,f.instrument_type,f.market,f.currency,f.settlement,f.status,f.capability,\n        f.settlement_source,p.can_simulate,p.status,i.asset_received_at,i.rejected_at\n        FROM financial_instrument_catalog f LEFT JOIN candidate_identity_v2 p\n        USING(ticker,instrument_type,market,currency,settlement)\n        LEFT JOIN iol_catalog_receipts i USING(ticker,instrument_type,market,currency,settlement)\n        WHERE f.market=\'BYMA\' AND (f.currency IN (\'USD\',\'USD_MEP\',\'USD_CCL\') OR f.ticker IN (\'AAPL\',\'AAPLD\',\'AAPLC\',\'AL30D\',\'AL30C\'))\n        AND f.instrument_type IN (\'ACCIONES\',\'CEDEARS\',\'ETFS\',\'BONOS\',\'LETRAS\',\'OBLIGACIONES\') ORDER BY 2,1,4,5""")\ndef quotes():\n    return allrows("""SELECT currency,asset_class,MIN(observed_at),MAX(observed_at),COUNT(*),COUNT(DISTINCT symbol)\n     FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd\n     WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?) AND source=\'PRODUCTION_PAPER\' GROUP BY 1,2""",(start,end))\ndef nxt():\n    results=[]\n    for p in db.execute("""SELECT opened_at,closed_at,close_reason,symbol,asset_class,settlement,currency,market,quantity,exit_price,exit_cost\n             FROM paper_positions WHERE status=\'CLOSED\' AND asset_class IN (\'ACCIONES\',\'CEDEARS\') AND source=\'PRODUCTION_PAPER\'\n             ORDER BY closed_at"""):\n        day=datetime.fromisoformat(p[\'closed_at\']).astimezone(TZ).date()\n        d=next((day+timedelta(days=n) for n in range(1,15) if es_dia_habil_operativo(day+timedelta(days=n))),None)\n        if d is None:continue\n        op=datetime.combine(d,BYMA_PAPER_SPOT.regular_open,TZ)\n        qs=allrows("""SELECT observed_at,book_at,bid,bid_size,ask,trade_at FROM market_snapshots INDEXED BY idx_snapshot_trade_window\n          WHERE symbol=? AND asset_class=? AND settlement=? AND currency=? AND market=? AND trade_at IS NOT NULL\n          AND julianday(trade_at)>=julianday(?) AND julianday(trade_at)<julianday(?) AND source=\'PRODUCTION_PAPER\'\n          AND julianday(book_at)>=julianday(?) AND julianday(book_at)<=julianday(observed_at)\n          AND julianday(observed_at)<julianday(?) AND CAST(bid AS REAL)>0 AND CAST(bid AS REAL)<=CAST(ask AS REAL)\n          AND CAST(bid_size AS REAL)>=CAST(? AS REAL) ORDER BY julianday(observed_at),id LIMIT 1""",\n          (*tuple(p)[3:8],op.isoformat(),(op+timedelta(hours=6)).isoformat(),op.isoformat(),(op+timedelta(hours=6)).isoformat(),p[\'quantity\']))\n        results.append([*list(p),op.isoformat(),qs])\n    return results\ndef cfg():\n    return dict(funded={ccy:D(os.getenv("PAPER_INITIAL_CAPITAL_"+ccy,"0"))>0 for ccy in ("ARS","USD","USD_MEP","USD_CCL")},\n                eod=os.getenv("PAPER_EOD_POLICY","FORCE_CLOSE"),minutes=os.getenv("PAPER_MAX_HOLD_MINUTES","360"),\n                carry=os.getenv("PAPER_SPOT_CARRY_POLICY","UNSET"))\n\nwith Store(database_path(),now=now) as store:\n    db=store.connection\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\n    runtime=Projection(store).runtime\n    assert runtime["mode"]=="PRODUCTION_PAPER" and runtime["real_orders_sent"]==0\n    records={fn.__name__:section(fn) for fn in (cfg,cat,usd,quotes,nxt)}\n    data=json.dumps(records,separators=(",",":"),allow_nan=False).encode()\n    raw=base64.b64encode(gzip.compress(data,compresslevel=5)).decode()\n    if len(raw)>1000000: print(json.dumps(dict(probe_error="PAGE_SIZE",size=len(raw))))\n    else: print(json.dumps(dict(page=0,compressed=raw,mode=runtime["mode"],real_orders_sent=0,\n          observed_at_utc=now.isoformat(),query_only=True)))\n'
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
                   "python","-B","-c",OBSERVER,SOURCE,TREE,str(top),timeout=12)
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

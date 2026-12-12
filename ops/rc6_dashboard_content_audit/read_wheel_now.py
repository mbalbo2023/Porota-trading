"""Read today's exact installed RC6 PAPER ledger, admission and source clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'import json,traceback\ntry:\n    exec(compile(\'import os, json, sys, time, sqlite3, base64, gzip\\nfrom datetime import datetime, timezone\\nfrom cg_paper_workspace import database_path\\nfrom bu_instrument_catalog import ppi_full_key_evidence_reason, capability\\nfrom rc6_trader_dashboard.projection import Store, Projection\\n\\nassert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),\\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\\nkeys = [["CEPUC","ACCIONES","BYMA","USD_CCL","A-24HS"],["COMEC","ACCIONES","BYMA","USD_CCL","A-24HS"],["CRESC","ACCIONES","BYMA","USD_CCL","A-24HS"],["GGALC","ACCIONES","BYMA","USD_CCL","A-24HS"],["IRSAC","ACCIONES","BYMA","USD_CCL","A-24HS"],["BUE7C","BONOS","BYMA","USD_CCL","A-24HS"],["BUE7D","BONOS","BYMA","USD_MEP","A-24HS"],["LBE7C","BONOS","BYMA","USD_CCL","A-24HS"],["LBE7D","BONOS","BYMA","USD_MEP","A-24HS"],["P2N7C","BONOS","BYMA","USD_CCL","A-24HS"],["P2N7D","BONOS","BYMA","USD_MEP","A-24HS"],["PBG7C","BONOS","BYMA","USD_CCL","A-24HS"],["PBG7D","BONOS","BYMA","USD_MEP","A-24HS"],["TFC1C","BONOS","BYMA","USD_CCL","A-24HS"],["TFC1D","BONOS","BYMA","USD_MEP","A-24HS"],["BXC","CEDEARS","BYMA","USD_CCL","A-24HS"],["SG6C","LETRAS","BYMA","USD_CCL","A-24HS"],["SG6D","LETRAS","BYMA","USD_MEP","A-24HS"],["SS6C","LETRAS","BYMA","USD_CCL","A-24HS"],["XS6C","LETRAS","BYMA","USD_MEP","A-24HS"],["AA2000 144A","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["AD1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["AD1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["AERDC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["AERDD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["AM1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["AM1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["BDCLC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["BDCLD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["BF46D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["CACEC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["DT1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["DT1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["FK1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["FK1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["FS2LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["FS2LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["GN5D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["GP39C","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["GP39D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["HA2LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["HA2LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["HBCHC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["HBCHD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["HBCIC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["HBCID","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["JB1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["JB1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["JF1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["JF1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MGCVC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MGCVD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MQ1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MQ1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCEC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCED","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCGC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCGD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCHC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCHD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCKC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCKD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCLC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCLD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCMY","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCMZ","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCOC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCPC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCPD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCTC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCTD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCVY","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCVZ","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["MRCZY","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["MRCZZ","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["ON GN MEDI","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["ON PAMP 144A","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["RC8CD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["SE1LC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["SE1LD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["SOC3D","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["T673O","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["T681C","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["T682C","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["TLCMO 144","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["VIST 144A","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["YMCEY","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YMCEZ","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["YMCOY","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YMCOZ","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["YMCTC","OBLIGACIONES","BYMA","USD_CCL","A-24HS"],["YMCTD","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["YPF.XXXV","OBLIGACIONES","BYMA","USD_MEP","A-24HS"],["AE38","BONOS","BYMA","ARS","A-24HS"],["AL29","BONOS","BYMA","ARS","A-24HS"],["AL41","BONOS","BYMA","ARS","A-24HS"],["AN29","BONOS","BYMA","ARS","A-24HS"],["AO27","BONOS","BYMA","ARS","A-24HS"],["AO28","BONOS","BYMA","ARS","A-24HS"],["BA37D","BONOS","BYMA","ARS","A-24HS"],["BAF27","BONOS","BYMA","ARS","A-24HS"],["BAO27","BONOS","BYMA","ARS","A-24HS"],["BB37D","BONOS","BYMA","ARS","A-24HS"],["BC37D","BONOS","BYMA","ARS","A-24HS"],["BDC28","BONOS","BYMA","ARS","A-24HS"],["BDC33","BONOS","BYMA","ARS","A-24HS"],["BDC36","BONOS","BYMA","ARS","A-24HS"],["GD30","BONOS","BYMA","ARS","A-24HS"],["GD35","BONOS","BYMA","ARS","A-24HS"],["GD38","BONOS","BYMA","ARS","A-24HS"],["NDT25","BONOS","BYMA","ARS","A-24HS"],["T15E7","BONOS","BYMA","ARS","A-24HS"],["T30A7","BONOS","BYMA","ARS","A-24HS"],["T30J7","BONOS","BYMA","ARS","A-24HS"],["TML27","BONOS","BYMA","ARS","A-24HS"],["TMVE8","BONOS","BYMA","ARS","A-24HS"],["TXMD9","BONOS","BYMA","ARS","A-24HS"],["TXMJ9","BONOS","BYMA","ARS","A-24HS"],["TY30P","BONOS","BYMA","ARS","A-24HS"],["TZX28","BONOS","BYMA","ARS","A-24HS"],["TZXS7","BONOS","BYMA","ARS","A-24HS"],["S26F7","LETRAS","BYMA","ARS","A-24HS"],["AEC3O","OBLIGACIONES","BYMA","ARS","A-24HS"],["AERBO","OBLIGACIONES","BYMA","ARS","A-24HS"],["ARC1O","OBLIGACIONES","BYMA","ARS","A-24HS"],["BACGO","OBLIGACIONES","BYMA","ARS","A-24HS"],["BACHO","OBLIGACIONES","BYMA","ARS","A-24HS"],["DNC7O","OBLIGACIONES","BYMA","ARS","A-24HS"],["DNCBO","OBLIGACIONES","BYMA","ARS","A-24HS"],["IRCOO","OBLIGACIONES","BYMA","ARS","A-24HS"],["IRCPO","OBLIGACIONES","BYMA","ARS","A-24HS"],["MGCQO","OBLIGACIONES","BYMA","ARS","A-24HS"],["MGCTO","OBLIGACIONES","BYMA","ARS","A-24HS"],["MGCUO","OBLIGACIONES","BYMA","ARS","A-24HS"],["MR46O","OBLIGACIONES","BYMA","ARS","A-24HS"],["OZC3O","OBLIGACIONES","BYMA","ARS","A-24HS"],["PLC2O","OBLIGACIONES","BYMA","ARS","A-24HS"],["PLC4O","OBLIGACIONES","BYMA","ARS","A-24HS"],["PLC6O","OBLIGACIONES","BYMA","ARS","A-24HS"],["PN43O","OBLIGACIONES","BYMA","ARS","A-24HS"],["PQCSO","OBLIGACIONES","BYMA","ARS","A-24HS"],["RUCDO","OBLIGACIONES","BYMA","ARS","A-24HS"],["TLCOO","OBLIGACIONES","BYMA","ARS","A-24HS"],["TLCPO","OBLIGACIONES","BYMA","ARS","A-24HS"],["TLCTO","OBLIGACIONES","BYMA","ARS","A-24HS"],["TTCAO","OBLIGACIONES","BYMA","ARS","A-24HS"],["VSCXO","OBLIGACIONES","BYMA","ARS","A-24HS"],["YM39O","OBLIGACIONES","BYMA","ARS","A-24HS"],["YM42O","OBLIGACIONES","BYMA","ARS","A-24HS"],["YMCXO","OBLIGACIONES","BYMA","ARS","A-24HS"]]\\nnow = datetime.now(timezone.utc)\\nassert len(keys)==150 and len({tuple(k) for k in keys})==150\\n\\ndef lookup(db, key):\\n    s,f,m,c,t = key\\n    item = {"key":key}\\n    names="(ticker,instrument_type,market,currency,settlement)"\\n    match=names+"=(?,?,?,?,?)"\\n    source=db.execute("SELECT * FROM financial_instrument_catalog WHERE "+match,key).fetchone()\\n    if not source:\\n        return dict(item,missing=True)\\n    row = dict(source)\\n    raw = json.loads(row.pop("metadata_json"))\\n    row["raw"]=raw\\n    bridge=raw.get("_contract_bridge") or {}\\n    v17=raw.get("financial_contract_v17") or {}\\n    item.update({k:row.get(k) for k in ("status","capability","last_seen_at","settlement_source")})\\n    item.update(native_check=ppi_full_key_evidence_reason(row),today=capability(row),\\n                discovered_by=raw.get("_discovery_source"), nominal=raw.get("nominalInPrice"),\\n                source_ccy=raw.get("currency"), provider_type=raw.get("type"),\\n                has_v17=bool(v17), contract_source=v17.get("metadata_source"),\\n                contract_multiplier=v17.get("cash_multiplier"), contract_min=v17.get("minimum_quantity"),\\n                gaps=bridge.get("gaps"), bridge_at=bridge.get("observed_at"),bridge=bridge.get("status"),\\n                import_legacy=row["run_id"]=="LEGACY_CATALOG",\\n                catalog_id=str(row["run_id"])[:64], contract_fields=sorted((bridge.get("field_provenance") or {}).keys()))\\n    item[\\\'identity\\\']=[list(r) for r in db.execute("SELECT status,can_simulate,checked_at,substr(detail,1,400) FROM candidate_identity_v2 WHERE "+match,key)]\\n    item[\\\'retry\\\']=[list(r) for r in db.execute("SELECT source,state,substr(reason,1,190),last_attempt_at,attempts FROM complementary_contract_retry WHERE "+match,key)]\\n    item[\\\'aliases\\\']=[list(r) for r in db.execute("SELECT currency,settlement,settlement_source,status,last_seen_at FROM financial_instrument_catalog WHERE ticker=? AND instrument_type=? AND market=? AND currency<>? ORDER BY currency,settlement",(s,f,m,c))]\\n    if has_current:\\n        item["evidence"]=[list(r) for r in db.execute("""SELECT c.source_class, c.observed_at,\\n            CASE WHEN json_valid(z.evidence_json) THEN json_extract(z.evidence_json,\\\'$.ppi_nominal_in_price\\\') END,\\n            CASE WHEN json_valid(z.evidence_json) THEN json_extract(z.evidence_json,\\\'$.paper_cash_multiplier\\\') END\\n            FROM contract_evidence_v2_current c JOIN contract_evidence_v2_snapshots z ON z.snapshot_id=c.snapshot_id\\n            WHERE (c.family,c.ticker,c.market,c.currency,c.settlement)=(?,?,?,?,?)""",(f,s,m,c,t))]\\n    return item\\n\\nwith Store(database_path(),now=now) as store:\\n    db=store.connection\\n    assert db.execute("PRAGMA query_only").fetchone()[0]==1 and db.in_transaction\\n    runtime=Projection(store).runtime\\n    assert runtime[\\\'mode\\\']=="PRODUCTION_PAPER" and runtime[\\\'real_orders_sent\\\']==0\\n    deadline=time.monotonic()+5\\n    db.set_progress_handler(lambda: int(time.monotonic()>deadline),1500)\\n    has_current = db.execute("SELECT count(*) FROM sqlite_master WHERE type=\\\'table\\\' AND name IN (\\\'contract_evidence_v2_current\\\',\\\'contract_evidence_v2_snapshots\\\')").fetchone()[0]==2\\n    records=[]\\n    for k in keys:\\n        try:\\n            records.append(lookup(db,k))\\n        except (ValueError,TypeError,KeyError,AttributeError,sqlite3.Error) as e:\\n            records.append(dict(key=k,issue=type(e).__name__,line=e.__traceback__.tb_next.tb_lineno if e.__traceback__.tb_next else None))\\n            if time.monotonic()>deadline:\\n                break\\n    db.set_progress_handler(None,0)\\n    raw=base64.b64encode(gzip.compress(json.dumps(records,separators=(",",":"),allow_nan=False).encode())).decode()\\n    print(json.dumps(dict(page=0,compressed=raw,mode=runtime[\\\'mode\\\'],real_orders_sent=runtime[\\\'real_orders_sent\\\'],observed_at_utc=now.isoformat(),query_only=True)))\\n\', "CATALOG_REASON","exec"))\nexcept Exception as problem:\n    frames=[(x.name,x.lineno) for x in traceback.extract_tb(problem.__traceback__)[-4:]]\n    print(json.dumps(dict(probe_error=type(problem).__name__,frames=frames)))\n'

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


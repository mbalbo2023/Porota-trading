"""Read installed RC6 PAPER catalog, candidate, source and review clocks."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = 'import json,traceback\ntry:\n    exec(compile(\'from datetime import datetime, timezone\\nfrom collections import Counter\\nimport base64, gzip, json, os, re, sqlite3, sys, time\\nfrom cg_paper_workspace import database_path\\nfrom rc6_trader_dashboard.projection import (\\n    Projection, Store, PAPER_PPI_IDENTITY_LKG_SECONDS, CATALOG_KEY, freshness, utc_clock)\\nfrom rc6_trader_dashboard.views_trading import contract_readiness\\nfrom rc6_trader_dashboard.datasets import family_summary\\nfrom rc6_iol_catalog_receipt import clocks\\n\\nassert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),\\n        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")\\nnow = datetime.now(timezone.utc)\\nttl = PAPER_PPI_IDENTITY_LKG_SECONDS\\nfinish = time.monotonic() + 48\\n\\n\\ndef rows(sql, args=()):\\n    return [dict(r) for r in db.execute(sql, args)]\\n\\n\\ndef tag(value):\\n    return value if isinstance(value, str) and re.fullmatch("[A-Za-z0-9_.: -]{1,100}", value) else None\\n\\n\\ndef section(fn, seconds=3):\\n    until = min(finish, time.monotonic() + seconds)\\n    db.set_progress_handler(lambda: int(time.monotonic() > until), 2000)\\n    try:\\n        return {"state": "OBSERVED", "items": fn()}\\n    except Exception as exc:\\n        return {"state": "NO_VERIFICADO", "reason": type(exc).__name__}\\n    finally:\\n        db.set_progress_handler(None, 0)\\n\\n\\ndef candidates():\\n    return rows("""SELECT instrument_type,status,can_simulate,count(*) AS n,\\n        min(checked_at) AS min_checked_at,max(checked_at) AS max_checked_at,\\n        min(utc_clock(checked_at)) AS first_utc,max(utc_clock(checked_at)) AS last_utc,\\n        sum(utc_clock(checked_at) IS NULL) AS invalid_clock\\n        FROM candidate_identity_v2 GROUP BY 1,2,3 ORDER BY 1,2,3""")\\n\\n\\ndef inventory():\\n    return rows("""SELECT instrument_type,count(*) AS n,min(last_seen_at) AS min_last_seen_at,\\n        max(last_seen_at) AS max_last_seen_at,min(utc_clock(last_seen_at)) AS first_utc,\\n        max(utc_clock(last_seen_at)) AS last_utc,sum(utc_clock(last_seen_at) IS NULL) AS invalid_clock\\n        FROM financial_instrument_catalog GROUP BY 1 ORDER BY 1""")\\n\\n\\ndef coverage():\\n    return rows("""SELECT instrument_type,declared,queries,observed_count,ready_paper_count,\\n        discovery_status,checked_at FROM catalog_family_coverage ORDER BY 1""")\\n\\n\\ndef refresh():\\n    return rows("SELECT state,checked_at FROM candidate_refresh_state WHERE id=1")\\n\\n\\ndef contracts():\\n    return rows("""SELECT family,source_class,count(*) AS n,min(utc_clock(observed_at)) AS first_utc,\\n        max(utc_clock(observed_at)) AS last_utc FROM contract_evidence_v2_current GROUP BY 1,2 ORDER BY 1,2""")\\n\\n\\ndef changes():\\n    reviewed = db.execute("SELECT 1 FROM sqlite_master WHERE type=\\\'table\\\' AND name=\\\'contract_evidence_v2_reviews\\\'").fetchone()\\n    flag = "r.change_id IS NOT NULL" if reviewed else "NULL"\\n    join = "LEFT JOIN contract_evidence_v2_reviews r USING(change_id)" if reviewed else ""\\n    return rows(f"""SELECT family,source_class,status,{flag} AS has_review,count(*) AS n,\\n        min(utc_clock(detected_at)) AS first_utc,max(utc_clock(detected_at)) AS last_utc\\n        FROM contract_evidence_v2_changes {join} GROUP BY 1,2,3,4 ORDER BY 1,2,3,4""")\\n\\n\\ndef native():\\n    groups = Counter()\\n    items = []\\n    for r in db.execute("SELECT * FROM iol_catalog_receipts ORDER BY instrument_type,ticker,market,currency,settlement"):\\n        r = dict(r)\\n        key = [r[k] for k in CATALOG_KEY]\\n        times = clocks(r, now)\\n        rejected = r.get("rejected_at")\\n        state = "NO_VERIFICADO" if not times else freshness(r["asset_received_at"], now, ttl)\\n        if rejected and (not utc_clock(rejected) or utc_clock(rejected) > now.isoformat(timespec="microseconds")):\\n            state = "NO_VERIFICADO"\\n        elif rejected and (not times or utc_clock(rejected) >= utc_clock(r["asset_received_at"])):\\n            state = "BLOCKED"\\n        groups[key[1],state] += 1\\n        items.append(key+[r["asset_received_at"],r["settlement_received_at"],rejected,state])\\n    return {"scope":"NATIVE_CLOCKS_BEFORE_CATALOG_AMBIGUITY_AND_FALLBACK",\\n            "columns":[*CATALOG_KEY,"asset_received_at","settlement_received_at","rejected_at","clock_state"],\\n            "counts":[[*k,n] for k,n in groups.items()],"rows":items}\\n\\n\\ndef profile_results():\\n    from rc6_counterfactual_results import read_page\\n    kwargs = dict(as_of=now,db_path=store.path,source_connection=db)\\n    head = read_page(**kwargs)\\n    if head["state"] != "HISTORICAL_OBSERVABLE":\\n        return head\\n    fields = ("decision_key","source_hash","symbol","family","engine","decision_at","currency","market",\\n              "settlement","origin","net_pnl","factual_result","veto","aggressive","balanced","conservative",\\n              "close_reason","followup","paper_id","entry_authority")\\n    result = {k: v for k, v in head.items() if k not in {"rows","dataset"}}\\n    result["rows"]=[]\\n    for offset in range(0,head["total"],10):\\n        if time.monotonic() > finish-8:\\n            break\\n        page = head if not offset else read_page(**kwargs,offset=offset,session=head["session"],\\n                                                 revision=head["revision"],manifest=head["manifest"])\\n        if page.get("manifest") != head["manifest"] or page.get("total") != head["total"]:\\n            break\\n        result["rows"].extend({k:r.get(k) for k in fields} for r in page["rows"])\\n    result["complete"] = len(set(r["decision_key"] for r in result["rows"]))==len(result["rows"])==head["total"]\\n    return result\\n\\n\\ndef installed_readings():\\n    from rc6_iol_reference_inventory import family_catalog_assessments\\n    return family_catalog_assessments(store.path,now)\\n\\n\\ndef trading_readings():\\n    from rc6_portfolio import attribution\\n    from rc6_portfolio_sessions import session_diagnostics\\n    values = {"attribution":attribution(store), "by_session":session_diagnostics(store)}\\n    return json.loads(json.dumps(values,allow_nan=False,default=str))\\n\\n\\ndef observed_debt_terms():\\n    from rc6_shadow_runtime import debt_execution as debt\\n    scope = debt._coverage(debt.SUPPLEMENT_FILE,debt.SUPPLEMENT_SHA256)\\n    result=[]\\n    for case in debt.evaluate({}, now):\\n        data=case.get("detail",{})\\n        key=tuple(data.get("identity") or ())\\n        if key not in scope or case["basis"]!=debt.OBSERVED:\\n            continue\\n        review=data["investment_review"]\\n        result.append([*key,case["state"],case["reason"],review["status"],review.get("comparison"),\\n                       review.get("next_payment_per_vn"),bool(case["events"]),\\n                       review["entry_authority"],review["coupon_cash_booked"]])\\n    return {"offline_review":True,"n":len(scope),"rows":result}\\n\\n\\ndef usd_rules():\\n    from rc6_iol_catalog_review import _excluded,reviewed_candidates\\n    excluded = _excluded(db)\\n    passed = reviewed_candidates(db,store,now,None)\\n    return {"excluded_pool":excluded, "received":list(passed)}\\n\\n\\ndef spot_rules():\\n    return {"hold_policy":os.getenv("PAPER_SPOT_CARRY_POLICY"),\\n            "carry":rows("SELECT decision,count(*) n FROM paper_spot_carry GROUP BY decision"),\\n            "open":rows("SELECT asset_class,currency,count(*) n FROM paper_positions WHERE status=\\\'OPEN\\\' GROUP BY 1,2"),\\n            "closures":rows("""SELECT asset_class,currency,close_reason,count(*) n\\n                               FROM paper_positions WHERE status=\\\'CLOSED\\\' GROUP BY 1,2,3""")}\\n\\n\\n\\ndef family_panel():\\n    page = family_summary(Projection(store))\\n    if page.reason or page.total != len(page.rows):\\n        raise ValueError("PANEL_INCOMPLETE")\\n    return [{k:r.get(k) for k in ("family","catalog_variants","ready","ledger_rows","paused","catalog_as_of",\\n                                 "readiness_as_of","catalog_check","identity_controls","inventory_labels")} for r in page.rows]\\n\\n\\ndef catalog():\\n    # Apply the installed dashboard\\\'s actual joins, witness checks and labels.\\n    # No receipt substitution and no simulated new provider calls.\\n    total = db.execute("SELECT count(*) FROM financial_instrument_catalog").fetchone()[0]\\n    points, groups, seen = [], Counter(), set()\\n    fields = ("identity_source","settlement_source","status","capability","last_seen_at","freshness",\\n              "readiness","readiness_as_of","iol_catalog_freshness","iol_asset_received_at",\\n              "iol_settlement_received_at","iol_catalog_rejected_at","identity_check","reviewed_at","review_reason")\\n    errors = len(store.errors)\\n    reason = ""\\n    for offset in range(0,total,10):\\n        if time.monotonic() > finish - 2 or offset > 100000:\\n            reason = "READ_BUDGET"\\n            break\\n        page = Projection(store, {"offset":offset}).catalog()\\n        if (len(store.errors) != errors or page.total != total or len(page.rows) != min(10,total-offset)):\\n            reason = "PROJECTION_UNVERIFIED"\\n            break\\n        for row in page.rows:\\n            key = tuple(row[k] for k in CATALOG_KEY)\\n            if key in seen:\\n                raise ValueError("DUPLICATE_CATALOG_KEY")\\n            seen.add(key)\\n            label = contract_readiness(row)\\n            source = tag(row.get("identity_source"))\\n            points.append([*key,source,*[row.get(k) for k in fields[1:]],label])\\n            groups[key[1],source,row.get("status"),row.get("freshness"),row.get("readiness"),\\n                   row.get("iol_catalog_freshness"),label] += 1\\n    return {"coverage":"PARTIAL" if reason else "COMPLETE","reason":reason,"total":total,"read":len(points),\\n            "columns":[*CATALOG_KEY,*fields,"rendered_label"],"rows":points,\\n            "group_columns":["family","source","status","freshness","candidate","iol","rendered_label","n"],\\n            "groups":[[*k,n] for k,n in groups.items()]}\\n\\n\\nwith Store(database_path(),now=now) as store:\\n    db = store.connection\\n    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction\\n    runtime = Projection(store).runtime\\n    assert runtime["mode"] == "PRODUCTION_PAPER" and runtime["real_orders_sent"] == 0\\n    records = {fn.__name__: section(fn) for fn in (candidates,inventory,coverage,refresh,contracts,changes,native,family_panel)}\\n    records["installed"] = section(installed_readings,3)\\n    records["profiles"] = section(profile_results,6)\\n    records["trading"] = section(trading_readings,5)\\n    records["spot"] = section(spot_rules,3)\\n    records["debt"] = section(observed_debt_terms,3)\\n    records["usd"] = section(usd_rules,4)\\n    records["catalog"] = section(catalog,48)\\n    assert db.execute("PRAGMA query_only").fetchone()[0] == 1 and db.in_transaction\\n    packed = base64.b64encode(gzip.compress(json.dumps(records,separators=(",",":"),allow_nan=False).encode(),5)).decode()\\n    if len(packed)>11000000:\\n        print(json.dumps(dict(probe_error="PAGE_SIZE",size=len(packed))))\\n    else:\\n        print(json.dumps(dict(page=0,compressed=packed,mode=runtime["mode"],real_orders_sent=0,\\n                identity_ttl_seconds=ttl,observed_at_utc=now.isoformat(),query_only=True)))\\n\', \'CATALOG_SQL\',\'exec\'))\nexcept Exception as error:\n    print(json.dumps(dict(probe_error=type(error).__name__,line=traceback.extract_tb(error.__traceback__)[-1].lineno)))\n'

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
    assert coordinates["deployment_sha"] == "3fbbf0b2f9db831f33cef9ed69b4711262acfde8" and coordinates["source_tree"] == "e601e007fa1c72f161d256005431649e9891b301"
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
    return 0


if __name__=="__main__":
    raise SystemExit(main())

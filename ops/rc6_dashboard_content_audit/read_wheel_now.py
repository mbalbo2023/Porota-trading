"""Read only the installed PAPER scenario and closed-market evidence for issue 1093."""

import json
import os
from pathlib import Path
import pwd
import re
import sys

ROOT = Path("/opt/porota-trading")

OBSERVER = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-13"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    from collections import Counter, defaultdict
    from rc6_iol_eod_catalog import _Reader
    from bu_instrument_catalog import iol_spot_catalog, contract_for
    from rc6_iol_market_gateway import iol_gateway_identities
    from es_policy_context_rc6 import _explicit_sector_map, _candidate_mapping
    import ck_policy_gate_hf6 as gate
    import time
    until=time.monotonic()+36
    db.set_progress_handler(lambda: int(time.monotonic()>until),10000)
    db.execute("PRAGMA temp_store=MEMORY")
    raw=_read(receipt_path(path))
    info=read_receipt(path,now)
    assert info["receipt_sha256"]==raw["receipt_sha256"] and info["source_sha"]==sys.argv[1]
    assert raw["session"]=="2026-12-11" and not raw["paper_entry_authority"]
    def code(x):
        if not x:return "NONE"
        return x if isinstance(x,str) and re.fullmatch("[A-Z][A-Z0-9_]{0,94}",x) else "OTHER"
    assert os.getenv("POROTA_SECTOR_MAP_PATH", "/app/POROTA_SECTOR_MAP_V1.csv")=="/app/POROTA_SECTOR_MAP_V1.csv"
    reader=_Reader(path)
    inventory=iol_spot_catalog(reader,now=now,include_contracts=True)
    allkeys=iol_gateway_identities(inventory)
    mode=gate.active_policies()["sector_concentration"]
    assert mode=="BINDING"
    mapping=_explicit_sector_map(db,at=now)
    sector,contracts,by_currency=Counter(),Counter(),Counter()
    mapped=set()
    for k in allkeys:
        cand=dict(zip(("symbol","family","market","currency","settlement"),k))
        if k[1]=="OPCIONES":
            try:
                cand["underlying"]=contract_for(inventory[k]).underlying
                contracts["UNDERLYING_PRESENT" if cand["underlying"] else "UNDERLYING_ABSENT"]+=1
            except (AttributeError,KeyError,TypeError,ValueError):
                contracts["NO_CONTRACT"]+=1
        row=_candidate_mapping(mapping,cand)
        check=gate.evaluate(sectors={"groups":[]},candidate_sector=(row or {}).get("sector"))["gates"]["sector"]
        if row:
            assert check["state"]=="PASS" and not check["execute_block"]
            outcome=code(row["resolution"])
            mapped.add(k)
        else:
            assert check["execute_block"] and check["execute_reason"]=="SECTOR_UNMAPPED_BINDING"
            outcome="UNMAPPED"
        sector[code(k[1])+"|"+outcome]+=1
        by_currency[code(k[3])+"|"+outcome]+=1
    assert sum(sector.values())==len(allkeys)
    report=dict(mode=mode,sector_rows=len(mapping),keys=len(allkeys),sector=sector,options=contracts,
        by_currency=by_currency,matched=len(mapped),missing=len(allkeys-mapped),
        test_only=True,empty_sector_portfolio=True,entry_authority=False)
    start,end="2026-12-11T03:00:00+00:00","2026-12-12T03:00:00+00:00"
    def window(c):return "julianday("+c+")>=julianday(?) AND julianday("+c+")<julianday(?)"
    breakdown,observed,causes,coverage=Counter(),Counter(),Counter(),Counter()
    action_counts=defaultdict(Counter)
    groups=defaultdict(set)
    for symbol,key,action,reason,why,obs,veto,trace in db.execute("""
        SELECT d.symbol,d.decision_key,d.action,d.reason,
        json_extract(d.features_json,'$.reason_code'),json_extract(d.features_json,'$.observed_signal.action'),
        g.reason,json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto')
        FROM paper_decisions d LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND """+window("d.decided_at"),(start,end)):
        parts=key.split(":")
        assert len(parts)>=7 and parts[1]==symbol
        k=(symbol,parts[2],parts[5],parts[4],parts[3])
        f=code(k[1])
        classification="YES" if k in mapped else ("NO" if k in allkeys else "OUT")
        groups["ALL"].add(k)
        action_counts[k][code(action)]+=1
        if obs=="BUY":action_counts[k]["OBSERVED_BUY"]+=1
        reason=reason.removeprefix("STRATEGY_NOT_VALIDATED: ")
        primary=code(reason) if code(reason)!="OTHER" else code(why)
        breakdown[f+"|"+code(action)+"|"+primary]+=1
        if veto=="SECTOR_UNMAPPED_BINDING":
            groups["HISTORICAL_SECTOR_VETO"].add(k)
            coverage["HISTORICAL_SECTOR_VETO|"+classification]+=1
        if action=="BUY":
            groups["BUY"].add(k)
            coverage["BUY|"+classification]+=1
        if reason=="IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY":
            observed[f+"|"+code(obs)]+=1
            causes[code(obs)+"|"+code(trace)]+=1
            if obs=="BUY":
                groups["OBSERVED_BUY"].add(k)
                coverage["OBSERVED_BUY|"+classification]+=1
    def count_keys(pool):return Counter(code(k[1])+"|"+("YES" if k in mapped else ("NO" if k in allkeys else "OUT")) for k in pool)
    report.update(decisions=breakdown,observed=observed,trace=causes,coverage=coverage,
        groups={k:count_keys(g) for k,g in groups.items()},outside_map_cohorts=count_keys(groups["OBSERVED_BUY"]-groups["BUY"]))
    report["other_family_events"]={code(f)+"|"+code(s):n for f,s,n in db.execute(
        "SELECT family,to_state,count(*) FROM paper_family_lifecycle_events WHERE "+window("occurred_at")+" GROUP BY 1,2",(start,end))}
    report["current_family"]={code(f)+"|"+code(s):n for f,s,n in db.execute(
        "SELECT family,state,count(*) FROM paper_family_lifecycle GROUP BY 1,2")}
    report["outside_hours"]=True
    import rc6_sector_coverage as coverage_census
    from rc6_sector_identity import validate_registry
    from rc6_iol_market_data import MARKETS, SPOT
    from bv_paper_runtime import iol_reference_inventory
    routes,identity_causes,extras,physical=Counter(),Counter(),set(),{}
    scan,refs,_=iol_reference_inventory(_Reader(path),now=now,spot_catalog=inventory,routes=routes,
        identity_counts=identity_causes,daily_only=extras,row_causes=physical)
    refs=refs|extras
    assert scan==allkeys and scan<=refs
    report["identity_keys"]=dict(scanner=len(scan),references=len(refs),
        scanner_sha256=hashlib.sha256(json.dumps(sorted(scan),separators=(",",":")).encode()).hexdigest(),
        reference_sha256=hashlib.sha256(json.dumps(sorted(refs),separators=(",",":")).encode()).hexdigest())
    report["focus_terms"]={k[0]+"|"+k[3]+"|"+k[4]:(k in mapped)
        for k in allkeys if k[0] in ("TXMJ0","TXJ0C","TXJ0D","REIT") and k[1] in ("BONOS","ACCIONES")}
    from rc6_fixed_income_paper_model import reference_snapshot
    try:debt_input=reference_snapshot(_Reader(path))
    except ValueError:debt_input=None
    census=coverage_census._census(now,inventory,scan,refs,mapping,physical,routes,identity_causes,debt_input=debt_input)
    assert census['totals']['mapped']==report['matched']
    assert census['totals']['physical']==db.execute("select count(*) from financial_instrument_catalog").fetchone()[0]
    reason_family=Counter()
    gap_family=Counter()
    outside=Counter()
    live_terms={}
    gap_codes={}
    underlying_gaps=Counter()
    for row in census.pop("rows"):
        f=code(row["family"])
        if not row["scanner"]:
            outside[f+"|"+code(row["data_route"])+"|"+code(row["reason"])]+=1
            continue
        k=tuple(row[a] for a in coverage_census.FIELDS)
        assert k in allkeys and bool(row["sector"])==(k in mapped)
        assert row["entry"] in ("HOLD","REQUIRES_LIVE_GATES")
        reason_family[f+"|"+code(row["reason"])]+=1
        if not row["sector"]:gap_family[f+"|"+code(row["missing"])]+=1
        live_terms[k]=row["reason"]
        gap_codes[k]=row["missing"]
        if row["reason"]=="OPTION_PARENT_UNVERIFIED":
            try:
                symbol=contract_for(inventory[k]).underlying
                key=code(symbol)
                matches=[a for a in scan if a[0]==symbol and a[1] in {"ACCIONES","CEDEARS"} and a[2:4]==("BYMA","ARS")]
                underlying_gaps[key+"|"+str(len(matches))]+=1
            except (TypeError,ValueError,KeyError,AttributeError):
                underlying_gaps["NO_CONTRACT"]+=1
    assert sum(reason_family.values())==len(allkeys)==len(live_terms)
    assert sum(gap_family.values())==census['totals']['unmapped']
    report.update(first_by_family=reason_family,gaps_by_family=gap_family,others_by_family=outside)
    cohorts=Counter()
    for label,grp in groups.items():
        for k in grp:
            cohorts[label+"|"+code(live_terms.get(k,"OUTSIDE"))]+=1
    report["current_first_by_cohort"]=cohorts
    report["census"]=census
    def families(keys):return Counter(code(k[1]) for k in keys)
    grouped=defaultdict(set)
    for k in refs:grouped[k[0],MARKETS[k[2]]].add(k)
    collisions={s for s,v in grouped.items() if len({(k[1],k[3]) for k in v})>1}
    unique={k for s,v in grouped.items() if s not in collisions for k in v}
    assert len(grouped)-len(collisions)==census["daily_series"]
    report.update(ambiguous_scan=families(scan-unique),ambiguous_rows=families(refs-unique),
        scan=families(scan), daily_contracts=families(unique),daily_only=families(unique-scan),
        ledger={code(s)+"|"+str(int(v)):n for s,v,n in db.execute(
           "SELECT status,can_simulate,count(*) FROM candidate_identity_v2 GROUP BY 1,2")})
    # Compare the candidate mount (only the DB) against the complete read-only context.
    shadow_free=coverage_census._census(now,inventory,scan,refs,mapping,physical,routes,identity_causes,debt_input={})
    diffs=Counter()
    for row in shadow_free.pop("rows"):
        if not row["scanner"]:continue
        k=tuple(row[a] for a in coverage_census.FIELDS)
        if row["reason"]!=live_terms[k]:
            diffs[code(k[1])+"|"+code(row["reason"])+"|"+code(live_terms[k])]+=1
    report["without_collector"]=dict(totals=shadow_free["totals"],structural_holds=shadow_free["structural_holds"],
        transitions=diffs,collector_present=bool(debt_input),fingerprint=shadow_free['scanner_sha256'])
    expected_detail="Gateway local verificado; sesión IOL se comprueba al leer."
    report["auth_is_local_attach"]=db.execute(
        "SELECT COUNT(*) FROM api_health WHERE component='IOL_REST_AUTH' AND state='AMARILLO' AND detail=?",
        (expected_detail,)).fetchone()[0]==1
    report["incident_count"]=db.execute("SELECT count(*) FROM paper_iol_health_incident WHERE incident_key IS NOT NULL").fetchone()[0]
    report["registry"]=validate_registry()
    def coords(k):
        if len(k)!=5 or not all(re.fullmatch(r"[A-Z0-9._-]{1,32}",str(a)) for a in k):return "WITHHELD"
        return "|".join(k)
    report["decided_unmapped"]={coords(k):dict(first=code(live_terms.get(k)),
         sector=code(gap_codes.get(k)),physical_reason=code(physical[k][1]) if k in physical else "NO_PHYSICAL",
         counts=action_counts[k]) for k in groups["ALL"] if k not in mapped}
    report["focus_signal"]={coords(k):dict(first=code(live_terms.get(k)),sector=k in mapped,
         actions=action_counts[k]) for k in groups["OBSERVED_BUY"] if k[0] in ("ALAB","AMZN","ASTS","BBD","BKNG")}
    report["option_parents"]=underlying_gaps
    report["daily_ambiguous_scanner"]={coords(k):sorted(set(code(a[1])+"|"+code(a[3]) for a in grouped.get((k[0],MARKETS[k[2]]),()))) for k in scan-unique}
    bad_funds=Counter()
    from iol_rest_readonly_rc6 import SYMBOL,CURRENCIES
    for ticker,currency in db.execute("SELECT ticker,currency FROM financial_instrument_catalog WHERE market='BYMA' AND instrument_type='FCI'"):
        valid=bool(isinstance(ticker,str) and SYMBOL.fullmatch(ticker))
        bad_funds[("SYMBOL_OK" if valid else "SYMBOL_FORMAT")+"|"+("CURRENCY_OK" if currency in CURRENCIES else "CURRENCY_MISSING")]+=1
    report["fund_contracts"]=bad_funds
    exposure=Counter()
    for label,t in raw["targets"].items():
        entry=raw["entries"].get(label,{})
        symbol=t["symbol"]
        if entry.get("capture") or not re.fullmatch(r"[A-Z0-9._-]{1,32}",symbol):continue
        exposure[symbol]=dict(state=code(entry.get("state","NOT_QUERIED")),
           cause=code(entry.get("reason","NOT_QUERIED")),
           http=entry.get("http_status") if type(entry.get("http_status"))==int else None,
           keys=[coords(k) for k in t["keys"][:4]],rate=code(entry.get("rate_cause")))
    report["unverified_eod"]=exposure

    from rc6_iol_daily_eod import _cohort
    _,base,_,_= _cohort(path,raw["session"])
    queue=Counter()
    for label,target in raw["targets"].items():
        e=raw["entries"].get(label,{})
        bucket="REQUIRED" if target["required"] else ("FIXED" if label in base else "ROTATING")
        queue[bucket+"|"+code(e.get("state","NOT_QUERIED"))+"|"+code(e.get("reason"))]+=1
    report["daily"]=dict(queue=queue,digest=raw["receipt_sha256"],session=raw["session"],
        batch=raw.get("batch_diagnostic"),rollover=raw.get("catalog_rollover"),
        state=raw["catalog_extension"]["state"],attempted=raw["attempted_this_run"])
    report["alert_bridge"]=dict(
        table=bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_iol_health_incident'").fetchone()),
        errors_since_install=db.execute("SELECT count(*) FROM paper_events WHERE event_type='OPERATIONAL_ALERT_ERROR' AND julianday(event_at)>=julianday(?)",(sys.argv[4],)).fetchone()[0])
    from rc6_fixed_income_paper_model import nominal_terms
    terms=defaultdict(set)
    for sym,fam,market,ccy,term in allkeys:
        if market=="BYMA" and ccy=="ARS" and fam in ("CEDEARS","ACCIONES"):terms[sym].add(term)
    groups=Counter()
    reasons=Counter()
    options=Counter()
    current=Counter()
    for symbol,key,reason,why,trace,status,term in db.execute("""
        SELECT d.symbol,d.decision_key,d.reason,
        json_extract(d.features_json,'$.reason_code'),
        json_extract(d.features_json,'$.observed_signal.entry_gate_trace.first_veto'),
        json_extract(d.features_json,'$.underlying_receipt.status'),
        json_extract(d.features_json,'$.underlying_receipt.required_settlement')
        FROM paper_decisions d WHERE d.source='PRODUCTION_PAPER'
        AND julianday(d.decided_at)>=julianday('2026-12-11T03:00:00Z')
        AND julianday(d.decided_at)<julianday('2026-12-12T03:00:00Z')"""):
        parts=key.split(":")
        assert len(parts)>=7 and parts[1]==symbol
        k=(symbol,parts[2],parts[5],parts[4],parts[3])
        reason=reason.removeprefix("STRATEGY_NOT_VALIDATED: ")
        primary=code(reason) if code(reason)!="OTHER" else code(why)
        if "FI_SHADOW_CASHFLOW_SCHEDULE_REQUIRED" in (primary,trace):
            if all(re.fullmatch("[A-Z0-9_.-]{1,32}",str(a)) for a in k):groups[k]+=1
            else:reasons["UNCLASSIFIED"]+=1
        if primary=="OPTION_UNDERLYING_EVIDENCE_MISSING":
            u=None
            try:u=contract_for(inventory[k]).underlying
            except (KeyError,TypeError,AttributeError,ValueError):pass
            bucket="BOTH" if {"INMEDIATA","A-24HS"}<=terms[u] else "T0" if "INMEDIATA" in terms[u] else "T1" if "A-24HS" in terms[u] else "MISSING"
            options[code(status)+"|"+code(term)+"|"+bucket]+=1
    actual_terms=Counter()
    actual_hits=Counter()
    for k,n in groups.items():
        cause="OUTSIDE"
        if k in inventory:
            try:
                nominal_terms(k,contract_for(inventory[k]),now,snapshot={})
                cause="TERMS_AVAILABLE"
            except ValueError as exc:cause=code(str(exc))
            except (AttributeError,KeyError,TypeError):cause="NO_CONTRACT"
        current["|".join(k)+"|"+cause]=n
        reasons[cause]+=n
        current_cause=cause
        if k in inventory:
            if debt_input is None:current_cause="FI_MODEL_REFERENCE_UNAVAILABLE"
            else:
                try:
                    nominal_terms(k,contract_for(inventory[k]),now,snapshot=debt_input)
                    current_cause="TERMS_AVAILABLE"
                except ValueError as exc:current_cause=code(str(exc))
                except (AttributeError,KeyError,TypeError):current_cause="NO_CONTRACT"
        actual_terms[k[1]+"|"+current_cause]+=n
        actual_hits[k[1]+"|"+current_cause]+=1
    report.update(current_terms=actual_terms,current_terms_keys=actual_hits)
    report["terms"]=dict(causes=reasons,options=options,keys=len(groups),totals=sum(groups.values()))
    def date_window(c):return "julianday("+c+")>=julianday(?) AND julianday("+c+")<julianday(?)"
    totals,breakdown,underlying,outcome,gate=Counter(),Counter(),Counter(),Counter(),Counter()
    decided,hold,buy,other,scalp=set(),set(),set(),set(),set()
    missing=0
    snapshot={tuple(r) for r in db.execute("""SELECT DISTINCT symbol,asset_class,market,currency,settlement
                FROM market_snapshots WHERE last_kind='TRADE' AND """+date_window("observed_at"),(start,end))}
    for symbol,key,action,reason,detail,result,veto in db.execute("""
        SELECT d.symbol,d.decision_key,d.action,d.reason,
        CASE WHEN d.reason='IOL_CONFIRMED_SIGNAL_OBSERVATION_ONLY' THEN d.features_json END,
        g.final_result,g.reason FROM paper_decisions d
        LEFT JOIN trade_gate_evaluations g ON g.decision_key=d.decision_key
        WHERE d.source='PRODUCTION_PAPER' AND """+date_window("d.decided_at"),(start,end)):
        parts=key.split(":")
        if len(parts)<7 or parts[1]!=symbol or parts[2] not in SPOT:
            missing+=1
            continue
        k=(parts[1],parts[2],parts[5],parts[4],parts[3])
        f=code(k[1])
        decided.add(k)
        if action=="HOLD":hold.add(k)
        elif action=="BUY":buy.add(k)
        else:other.add(k)
        totals[code(action)]+=1
        breakdown[f+"|"+code(action)+"|"+code(reason)]+=1
        if result:gate[f+"|"+code(action)+"|"+code(result)+"|"+code(veto)]+=1
        if detail:
            d=json.loads(detail)
            obs=d.get("observed_signal") or {}
            underlying[f+"|"+code(d.get("scanner_opening_block_reason"))]+=1
            outcome[code(obs.get("action"))+"|"+code(obs.get("reason"))]+=1
    scalping=Counter()
    for sym,f,m,c,t,action,reason in db.execute("""SELECT symbol,asset_class,market,currency,settlement,
        action,reason FROM scalping_candidates WHERE """+date_window("evaluated_at"),(start,end)):
        scalp.add((sym,f,m,c,t))
        scalping[code(f)+"|"+code(action)+"|"+code(reason)]+=1
    report["friday"]=dict(actions=totals,by_family=breakdown,trigger=underlying,
        embedded_signal=outcome,gates=gate,unparsed=missing,unique_decided=families(decided),
        keys_with_hold=families(hold),only_hold=families(hold-buy-other),keys_with_buy=families(buy),
        keys_hold_and_buy=families(hold&buy),observed_trades=families(snapshot),
        decisions_without_trade=families(decided-snapshot),trades_without_decision=families(snapshot-decided),
        friday_keys_outside_sunday_scan=families(decided-scan),scalping=scalping,
        scalping_distinct=families(scalp),scalping_without_spot=families(scalp-decided))
    report["health"]={code(comp):[code(state),datetime.fromisoformat(ts).isoformat()] for comp,state,ts in
        db.execute("SELECT component,state,checked_at FROM api_health WHERE component IN ('IOL_REST_AUTH','IOL_REST_MARKETDATA')")}
    event_counts=Counter()
    for kind,n in db.execute("SELECT event_type, COUNT(*) FROM paper_events WHERE julianday(event_at)>=julianday(?) GROUP BY event_type",(sys.argv[4],)):
        event_counts[code(kind)]+=n
    report["runtime_events"]=dict(total=sum(event_counts.values()),by_type=dict(event_counts.most_common(40)),
        anomalies={k:n for k,n in event_counts.items() if re.search(r"ERROR|FAILED|CRASH|ABORT|EXCEPTION",k)})
    report["position_totals"]={code(status):n for status,n in db.execute(
        "SELECT status,count(*) FROM paper_positions GROUP BY status")}
    report["fill_total"]=db.execute("SELECT count(*) FROM paper_fills").fetchone()[0]
    report["candle"]=db.execute("""SELECT state,(select count(*) from candle_dirty),
        (select count(*) from market_snapshots where id>cursor) FROM candle_worker_state WHERE id=1""").fetchone()
    assert report["candle"][0] in ("RUNNING","ERROR","STOPPED","BACKLOG")
    assert raw["receipt_sha256"]==_read(receipt_path(path))["receipt_sha256"]
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(page=0,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,
         report=report,receipt_unchanged=True),allow_nan=False))
'''
BARS = r'''from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sys, sqlite3
from cg_paper_workspace import database_path
from rc6_iol_daily_eod import read_receipt, receipt_path, _read, digest
from rc6_iol_daily_bar import valid_normalization_diagnostic
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
now = datetime.now(timezone.utc)
path = database_path()
from zoneinfo import ZoneInfo
assert now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).date().isoformat()=="2026-12-13"
with sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=.25) as db:
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
    from collections import Counter
    from rc6_iol_market_gateway import iol_gateway_identities
    inventory={}
    for table in ("financial_instrument_catalog","candidate_identity_v2"):
        if not db.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]:
            continue
        items=db.execute("SELECT ticker,instrument_type,market,currency,settlement FROM "+table+"").fetchall()
        identities=iol_gateway_identities(items,daily_reference=True)
        def families(pool):
            return dict(Counter(market+"|"+family for symbol,family,market in set(row[:3] for row in pool)
              if all(type(s)==str and re.fullmatch("[A-Z0-9_]{1,25}",s) for s in (market,family))))
        inventory[table]={"rows":len(items),"distinct":families(items),"gateway":families(identities)}
info = read_receipt(path, now)
raw = _read(receipt_path(path))
assert info["source_sha"] == sys.argv[1] and info["receipt_sha256"] == raw["receipt_sha256"]
assert raw["session"] == "2026-12-11" and not info["paper_entry_authority"]
def exercise_catalog():
    from rc6_iol_eod_catalog import Catalog
    from rc6_iol_daily_eod import market_capture
    from iol_rest_readonly_rc6 import IOLRestError
    # Real catalog keys, synthetic prices in a different session. No I/O to any provider.
    at=datetime.fromisoformat("2026-12-10T21:05:33-03:00")
    import time
    import rc6_iol_eod_catalog as native
    started=time.monotonic()
    catalog=Catalog(path,now,{}, {},30000)
    trial=dict(state=catalog.state,elapsed_ms=round((time.monotonic()-started)*1000),
               series=len(catalog.series),batch=len(catalog.batch),audit_only_retry=False)
    trial["inventory_failure"]=getattr(catalog,"inventory_reason",None)
    trial["limits"]={"read":native.READ_SECONDS,"wall":native.WALL_SECONDS}
    if catalog.state!="OBSERVED" or len(catalog.series)!=len(catalog.batch):
        return dict(state="NO_VERIFICADO",trial=trial,series=len(catalog.series),batch=len(catalog.batch))
    def candle(hour,**overrides):
        return dict(dict(date=str(at.date()),time=int(at.replace(hour=hour).timestamp()),
                         open=100,high=104,low=95,close=102,volume=1604),**overrides)
    # Deliberately put the native total before the final print, same clock and OHLC.
    points=[candle(19),candle(12,open=0,high=0,low=0,close=99,volume=60),
            candle(19,volume=1603),candle(13,close=100,volume=100)]
    counts,failures=Counter(),Counter()
    for label,row in catalog.batch.items():
        key=row["keys"][0]
        symbol,family,market,currency,settlement=key
        asset=dict(symbol=symbol,type=family,market=row["market"],currency=currency,
                   observed_at=at.isoformat(),units_per_lot=1)
        if currency in ("USD_MEP","USD_CCL"):
            asset.update(currency="USD",related_symbols={"dollar" if currency=="USD_MEP" else "cable":symbol})
        data=dict(symbol=symbol,market=row["market"],bars=points,total_bars=len(points))
        pair=row["market"]+"|"+family
        try:
            test=market_capture(asset,data,at.date(),received_at=at,identity=tuple(key))
            assert test["bar"]["volume"]=="1604" and test["bar"]["close"]=="102"
            assert test["symbol"]==symbol and test["currency"]==currency and test["type"]==family
            assert test["market"]==row["market"] and test["session_selection"]["method"]=="SESSION_VOLUME_SNAPSHOT"
            assert test["session_selection"]["excluded_session_rows"]==3
            assert not test["density_authority"] and test["readiness"]=="NONE"
            counts[pair]+=1
        except (ValueError,IOLRestError,AssertionError) as failure:
            why=str(failure)
            failures[pair+"|"+(why if re.fullmatch("[A-Z_0-9]{1,100}",why) else type(failure).__name__)]+=1
    return dict(trial=trial,real_catalog_rows=sum(catalog.routes.values()),synthetic_prices=True,provider_reads=0,
          scenario="SESSION_VOLUME_SNAPSHOT",attempted=len(catalog.batch),matched=sum(counts.values()),by_family=dict(counts),
          failures=dict(failures),ambiguous=catalog.conflicts,unsupported=catalog.unsupported,
          classifications=dict(catalog.routes),used_as_market_evidence=False)


def replay_friday():
    from contextlib import closing
    import time
    from bl_candle_engine import SampleMaterializer,init_schema,stamp as clock,_insert_sampled_trade
    from bs_instrument_contracts import cash_currency
    from collections import defaultdict
    begin="2026-12-11T03:00:00+00:00"
    end="2026-12-12T03:00:00+00:00"
    columns="id,source,symbol,asset_class,market,currency,settlement,metadata_source,last_kind,trade_at,observed_at,last,contract_json"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25)) as read:
        read.execute("PRAGMA query_only=ON")
        assert read.execute("PRAGMA query_only").fetchone()==(1,)
        read.execute("PRAGMA temp_store=MEMORY")
        limit=time.monotonic()+6
        read.set_progress_handler(lambda: int(time.monotonic()>limit),1000)
        read.execute("BEGIN")
        assert read.execute("select mode,real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
        rows=read.execute("SELECT "+columns+" FROM market_snapshots WHERE julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?) ORDER BY id LIMIT 20001",(begin,end)).fetchall()
        late={x[0] for x in read.execute("""SELECT snapshot_id FROM candle_rejections
            WHERE reason='SOURCE_OR_RECEIPT_IN_FUTURE' AND processed_at>=? AND processed_at<? LIMIT 20001""",(begin,end))}
    if not 0<len(rows)<=20000:
        return {"state":"NO_VERIFICADO","rows":len(rows)}
    # Source connection is closed. Replay only within an independent anonymous database.
    with closing(sqlite3.connect(":memory:")) as scratch:
        scratch.execute("PRAGMA temp_store=MEMORY")
        assert scratch.execute("PRAGMA database_list").fetchall()==[(0,"main","")]
        scratch.row_factory=sqlite3.Row
        class Store:
            path=":memory:"
            def connect(self):
                return scratch
        init_schema(Store())
        scratch.execute("CREATE TABLE observer_state(id,mode,real_orders_sent)")
        scratch.execute("INSERT INTO observer_state VALUES(1,'PRODUCTION_PAPER',0)")
        scratch.execute("CREATE TABLE market_snapshots("+columns+")")
        scratch.executemany("INSERT INTO market_snapshots VALUES("+",".join(["?"]*13)+")",rows)
        wanted=defaultdict(dict)
        trades,references=Counter(),0
        late_seen=set()
        for row in scratch.execute("SELECT * FROM market_snapshots ORDER BY id"):
            assert row["source"]=="PRODUCTION_PAPER" and row["metadata_source"]=="IOL_REST"
            if row["last_kind"]!="TRADE":
                references+=1
                continue
            key=(row["symbol"],row["asset_class"],row["market"],cash_currency(row["currency"]),row["settlement"])
            trades[key[1]]+=1
            event=clock(row["trade_at"])
            received=clock(row["observed_at"])
            assert event<=received<clock(end)
            factor=str(json.loads(row["contract_json"] or "{}").get("cash_multiplier","UNKNOWN"))
            price=Decimal(str(row["last"]))
            assert price.is_finite() and price>0
            # Only replay bindings are simulated. No raw receipt, price or volume is claimed as newly observed.
            replay_id="REPLAY-"+str(row["id"])
            _insert_sampled_trade(scratch,key,source="IOL_REST_TRADE_SAMPLE",event=event,
                received=received,price=format(price.normalize(),"f"),receipt_id=replay_id,
                wire_sha256=replay_id,cash_multiplier=factor)
            if row["id"] in late:
                late_seen.add(row["id"])
            instant=datetime.fromisoformat(event)
            for minutes in (1,5):
                bucket=instant.replace(minute=instant.minute//minutes*minutes,second=0,microsecond=0)
                group=(*key,str(minutes)+"m",clock(bucket))
                wanted[group].setdefault((event,price),(event,received,row["id"],price))
        scratch.commit()
        worker=SampleMaterializer(Store())
        accepted=rejected=0
        for _ in range(90):
            # The replay cuts only simulate time before/after acquiring the lock.
            output=worker.tick("2026-12-11T13:45:00+00:00",batch_size=500,clock_fn=lambda:end)
            accepted+=output["accepted"]
            rejected+=output["rejected"]
            if output["state"]=="RUNNING":
                break
        assert output["state"]=="RUNNING" and not scratch.execute("SELECT 1 FROM candle_dirty LIMIT 1").fetchone()
        rejected_ids={r[0] for r in scratch.execute("SELECT snapshot_id FROM candle_rejections")}
        reasons=dict(scratch.execute("SELECT reason,count(*) FROM candle_rejections GROUP BY reason"))
        seen=set()
        mismatches=conflicts=duplicates=0
        counts=Counter()
        for item in scratch.execute("SELECT identity_json,body_json,bar_start FROM candle_versions JOIN candle_series USING(series_id)"):
            identity,bar=json.loads(item[0]),json.loads(item[1])
            group=tuple(identity[x] for x in ("symbol","asset_class","market","currency","settlement","resolution"))+(item[2],)
            if group in seen:
                duplicates+=1
                continue
            seen.add(group)
            events=sorted(wanted.get(group,{}).values())
            values=[v[-1] for v in events]
            counts[group[1]+"|"+group[5]]+=1
            conflict=len({v[0] for v in events})!=len(events)
            conflicts+=int(conflict)
            if (not values or tuple(Decimal(bar[x]) for x in ("open","high","low","close"))!=
                    (values[0],max(values),min(values),values[-1]) or bar["samples"]!=len(values)
                    or bar["synthetic"] or bar["volume"] is not None
                    or bar["quality"]!=("CONFLICT" if conflict else "SAMPLED")):
                mismatches+=1
        assert not scratch.execute("SELECT 1 FROM observer_state WHERE real_orders_sent<>0").fetchone()
        return dict(state="REPLAY",source_session="2026-12-11",source_db_read_only=True,simulation="MEMORY_ONLY",
            provider_calls=0,rows=len(rows),trades=sum(trades.values()),by_family=dict(trades),
            prior_clock_rejections=len(late),replayed_clock_rejections_accepted=len(late_seen-rejected_ids),
            accepted=accepted,rejected=rejected,book_rows=references,reasons=reasons,bar_counts=dict(counts),
            duplicates=duplicates,expected=len(wanted),observed=len(seen),missing=len(set(wanted)-seen),
            extra=len(seen-set(wanted)),ohlc_or_quality_mismatches=mismatches,conflicts=conflicts)


def specialized_checks():
    from types import SimpleNamespace
    from contextlib import closing
    from rc6_cauciones_contract import parse_ticker
    from rc6_fund_nav_history import market_capture as nav
    from rc6_iol_market_gateway import _reference_arguments
    from rc6_iol_market_data import MARKETS,TERMS
    from iol_rest_readonly_rc6 import SYMBOL,CURRENCIES,IOLRestError
    from rc6_multisource_discovery import canonical_family
    from ew_a3_history_rc6 import _distinct_closes
    at=datetime.fromisoformat("2026-12-10T21:05:33-03:00")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.2)) as read:
        read.execute("PRAGMA query_only=ON")
        assert read.execute("PRAGMA query_only").fetchone()==(1,)
        catalog=read.execute("""SELECT ticker,instrument_type,market,currency,settlement,status
            FROM financial_instrument_catalog LIMIT 30001""").fetchall()
        assert len(catalog)<=30000
    complete=Counter()
    for ticker,family,market,currency,term,status in catalog:
        if (market in MARKETS and currency in CURRENCIES and term in TERMS and isinstance(ticker,str)
                and SYMBOL.fullmatch(ticker) and status in ("AVAILABLE","STALE")):
            complete[ticker,canonical_family(family)]+=1
    pairs=Counter()
    outcome=Counter()
    def mark(h,px,kind):
        return {"date":str(at.date()),"time":int(at.replace(hour=h).timestamp()),"interval":kind,"close":px}
    marks=[mark(20,"8","1m"),mark(19,"8.1","1d")]
    for ticker,family,market,currency,term,status in catalog:
        if family=="OPCIONES" and market=="UNKNOWN":
            n=complete[ticker,family]
            pairs["none" if not n else "one" if n==1 else "many"]+=1
        if market=="BYMA" and family=="FCI":
            if not isinstance(ticker,str) or not SYMBOL.fullmatch(ticker) or currency not in CURRENCIES:
                outcome["fund_invalid_native_key"]+=1
                continue
            asset={"symbol":ticker,"type":"FCI","currency":currency,"market":"BCBA"}
            raw={"symbol":ticker,"market":"BCBA","bars":marks,"total_bars":2}
            try:
                selected=nav(asset,raw,at.date(),at.date(),received_at=at)
                assert selected["marks"][str(at.date())]["nav"]=="8.1"
                outcome["fund_nav_ok"]+=1
            except (ValueError,IOLRestError,AssertionError):
                outcome["fund_nav_unverified"]+=1
        elif family=="CAUCIONES" and market=="BYMA":
            try:
                ident=parse_ticker(ticker)
                unit={"PESOS":"ARS","DOLAR":"USD"}[ident.currency_prefix]
                assert (currency=="ARS" and unit=="ARS") or (currency in ("USD_MEP","USD") and unit=="USD")
                rate=dict(currency=unit,caucion_type="colocadora",term_days=str(ident.term_days))
                assert _reference_arguments("collector","get_caucion_rate",rate)==rate
                outcome["caucion_reference_terms_ok"]+=1
            except (ValueError,IOLRestError,AssertionError,KeyError):
                outcome["caucion_unverified"]+=1
        elif family in ("FUTUROS","OPCIONES") and market in ("A3","ROFEX"):
            try:
                c=SimpleNamespace(symbol=ticker,date=str(at.date()),open=104,high=108,low=96,close=99,
                   volume=16,volume_kind="CONTRACTS",metadata={"cem_settlement_price":100},provider_at=None)
                assert len(_distinct_closes([c,c],at))==1
                assert not _distinct_closes([c],at.replace(hour=8))
                outcome["cem_duplicate_and_early_guard_ok"]+=1
            except (ValueError,AssertionError,AttributeError):
                outcome["cem_unverified"]+=1
    return dict(synthetic_prices=True,provider_reads=0,market_evidence=False,scanned=len(catalog),
        unknown_options_with_same_ticker_and_family=dict(pairs),assumed_identities=0,contracts=dict(outcome))


def observed_cash_references():
    DEFAULT_ROOT = Path("/app/data/market")
    from rc6_fund_nav_history import observed_history
    p=DEFAULT_ROOT/"iol_family_reference_latest.json"
    if not p.is_file() or p.is_symlink() or p.stat().st_size>4*1024**2:
        return dict(state="NO_VERIFICADO")
    data=_read(p)
    assert data.get("real_money_authorized") is False and data.get("decision_effect")=="OBSERVE_ONLY"
    funds=data.get("fci_nav_histories",{})
    counts=Counter()
    for symbol,history in funds.items():
        try:
            output=observed_history(history,symbol,history["currency"],now)
            counts["history_read"]+=1
            counts["marked_friday"]+=int("2026-12-11" in output)
        except (ValueError,TypeError,KeyError,AttributeError):
            counts["history_unverified"]+=1
    books=data.get("cauciones",{})
    return dict(state="OBSERVED",asof=data.get("refreshed_at"),histories=len(funds),nav=dict(counts),
        repo_reference_rows={k:len(books.get(k) or []) for k in ("ARS","USD")},
        trading_authority=False)

def in_memory_checks():
    from types import SimpleNamespace
    import rc6_iol_daily_eod as daily
    import rc6_fund_nav_history as funds
    from rc6_iol_market_gateway import _reference_arguments, iol_gateway_identities
    from ew_a3_history_rc6 import _distinct_closes
    from iol_rest_readonly_rc6 import IOLRestError
    tested = []
    rejected = 0
    at = datetime.fromisoformat("2026-12-10T21:05:33-03:00")
    day = at.date()

    def point(hour, **values):
        return dict(dict(date=str(day), time=int(at.replace(hour=hour).timestamp()),
                         open=110,high=111,low=101,close=104,volume=2003), **values)

    def must_reject(function, *args, **kwargs):
        nonlocal rejected
        try:
            function(*args, **kwargs)
        except (ValueError, IOLRestError):
            rejected += 1
        else:
            raise ValueError("NEGATIVE_GUARD_NOT_ENFORCED")

    venues = [("BCBA",family) for family in sorted(daily.REFERENCE_FAMILIES)]
    venues += [(m,f) for m in ("NYSE","NASDAQ") for f in ("ACCIONES","ETFS")]
    for n,(market,family) in enumerate(venues):
        symbol = "READTEST"+str(n)
        asset=dict(symbol=symbol,type=family,market=market,currency="ARS" if market=="BCBA" else "USD",
                   observed_at=at.isoformat())
        def select(rows):
            raw=dict(symbol=symbol,market=market,total_bars=len(rows),bars=rows)
            return daily.market_capture(asset,raw,day,received_at=at)
        if (market,family)==("BCBA","ETFS"):
            stamp=int(at.replace(hour=18,minute=0,second=0).timestamp())
            must_reject(select,[point(17,time=stamp-1)])
            final=select([point(18,time=stamp)])
            assert final["session_selection"]["method"]=="NATIVE_SESSION_CLOSE"
            assert final["settlement"]=="UNREPORTED" and final["readiness"]=="NONE"
        end=point(19)
        late=point(19,open=104,high=104,low=104,volume=2002)
        update=point(12,open=0,high=0,low=0,close=108,volume=19)
        for rows in ([update,end,late],[late,end,update]):
            cap=select(rows)
            assert cap["session_selection"]["method"]=="SESSION_SUMMARY" and cap["bar"]["volume"]=="2003"
            assert cap["bar"]["close"]=="104" and cap["readiness"]=="NONE" and cap["settlement"]=="UNREPORTED"
        # Repeated full OHLC at the same second, and a print one second earlier.
        for gap in (0,1):
            last=dict(end,volume=2002,time=end["time"]-gap)
            varied=point(13,close=103,volume=401)
            for rows in ([update,varied,last,end],[end,last,varied,update]):
                cap=select(rows)
                assert cap["session_selection"]["method"]=="SESSION_VOLUME_SNAPSHOT"
                assert cap["bar"]["volume"]=="2003" and cap["bar"]["close"]=="104"
                assert cap["readiness"]=="NONE" and not cap["density_authority"]
        must_reject(select,[end,dict(end,volume=2002)])
        must_reject(select,[update,varied,last,dict(end,high=112)])
        must_reject(select,[update,varied,dict(last,interval="1d"),dict(end,interval="1d")])
        must_reject(select,[update,varied,dict(last,time=end["time"]+1),end])
        must_reject(select,[update])
        must_reject(select,[dict(end,symbol="OTHER")])
        assert select([])["state"]=="NO_BARS_RETURNED"
        tested.append(market+"|"+family)

    asset=dict(symbol="READFUND",market="BCBA",currency="ARS",type="FCI")
    raw=dict(symbol="READFUND",market="BCBA",bars=[point(20,interval="1m",close="8"),point(19,close="8.1")],total_bars=2)
    nav=funds.market_capture(asset,raw,day,day,received_at=at)
    assert nav["marks"][str(day)]["nav"]=="8.1"
    must_reject(funds.market_capture,asset,dict(raw,asset_type="ACCIONES"),day,day,received_at=at)
    def contract(price):
        return SimpleNamespace(symbol="DLR/DIC26",date=str(day),open=99,high=105,low=98,close=104,
            volume=13,volume_kind="CONTRACTS",metadata={"cem_settlement_price":price},provider_at=None)
    assert len(_distinct_closes([contract(102),contract(102)],at))==1
    assert not _distinct_closes([contract(102)],at.replace(hour=10))
    must_reject(_distinct_closes,[contract(102),contract(103)],at)
    key=("READIDX","INDICES","BYMA","ARS","A-24HS")
    assert iol_gateway_identities([key],daily_reference=True) and not iol_gateway_identities([key])
    rate={"currency":"ARS","caucion_type":"colocadora","term_days":"1"}
    assert _reference_arguments("collector","get_caucion_rate",rate)==rate
    must_reject(_reference_arguments,"collector","get_caucion_rate",dict(rate,term_days="0"))
    must_reject(select,[dict(end,type="CAUCIONES")])
    assert "BCBA|ETFS" in tested
    return {"etf_boundary":True, "market_family_pairs":tested, "row_permutations_per_pair":2, "expected_rejections":rejected,
            "volume_variants_per_pair":4,
            "index_reference_only":True, "fund_nav":True, "a3_snapshot":True, "caucion_term":True,
            "calls_to_provider":0, "used_as_market_evidence":False}

from pathlib import Path
from rc6_iol_daily_eod import _selection_digest, EOD_QUERY_POLICY
assert not Path("/app/ops/policy/rc6-iol-daily-reconciliation-v1.json").exists()
assert raw["query_policy"] == EOD_QUERY_POLICY
assert info["all_families_approved"] is False and info["density_authority"] is False
assert info["settlement"] == "UNREPORTED" and sum(info["reason_counts"].values()) == info["pending_series"]
series, additional, hashes = {}, {}, {}
focus=("BMA","BBAR","AL30","AL35","AO29")
records=receipt_path(path).parent/"iol_daily_eod_records"
for label,target in sorted(raw["targets"].items()):
    symbol=target["symbol"]
    assert re.fullmatch("[A-Z0-9][A-Z0-9._-]{0,39}",symbol) and label==symbol+"|"+target["market"]
    entry=raw["entries"].get(label,{})
    reason=entry.get("reason","NOT_QUERIED")
    if not re.fullmatch("[A-Z0-9_]{1,120}",reason):
        reason="UNCLASSIFIED"
    item={"state":entry.get("state","NOT_QUERIED"), "required":target["required"], "family":target["keys"][0][1]}
    if symbol in focus and target["market"]=="BCBA":
        series[symbol]=item
    elif len(additional)<24:
        additional[label]=item
    cap=entry.get("capture") or {}
    if not cap.get("bar"):
        item["reason"]=reason
        diag=entry.get("normalization_diagnostic")
        if valid_normalization_diagnostic(diag):
            item.update(rows=diag["row_count"],validation=diag["specific_validation_reason"],
                        fields=diag["first_bar_field_types"],flags=diag["clock_flags"])
        continue
    row=cap["bar"]
    stamp=datetime.fromisoformat(row["provider_bar_at"])
    proof=cap["session_selection"]
    assert stamp.tzinfo and proof["policy"]==EOD_QUERY_POLICY
    assert proof["method"] in ("EXPLICIT_DAILY","NATIVE_SESSION_CLOSE","SESSION_SUMMARY","SESSION_VOLUME_SNAPSHOT")
    assert _selection_digest(cap)==proof["result_sha256"]
    assert cap["readiness"]=="NONE" and cap["density_authority"] is False
    assert entry["capture_sha256"]==digest(cap) and _read(records/(digest(cap)+".json"))==cap
    assert (cap["symbol"],cap["market"])==(symbol,target["market"])
    assert (datetime.fromisoformat(entry["first_known_at"])<=datetime.fromisoformat(cap["known_at"])
            <=datetime.fromisoformat(entry["last_query_at"])<=now)
    item.update(record_valid=True,session=cap["session"],method=proof["method"],
                wire_rows=proof["wire_rows"],excluded_session_rows=proof["excluded_session_rows"],
                outside_session_rows=proof["outside_session_rows"],known_at=cap["known_at"],
                first_known_at=entry["first_known_at"],provider_bar_at=stamp.isoformat(),
                bar_sha256=digest([symbol,cap["market"],cap["session"],int(stamp.timestamp()),
                    *[format(Decimal(row[f]).normalize(),'f') for f in ("open","high","low","close","volume")]]))
    hashes[label]=item["bar_sha256"]
    first=entry.get("first_capture_sha256")
    if first:
        old=_read(records/(first+".json"))
        assert digest(old)==first and old["known_at"]==entry["first_known_at"]
        item["prior_record_retained"]=first!=digest(cap)
extension=raw["catalog_extension"]
# Verify every successful rotating reference, including prior batches not present in targets.
archived={}
for label,progress in raw["catalog_progress"].items():
    if progress[1]!="OK":continue
    fingerprint,status,capture_sha256=progress
    assert re.fullmatch(r"[0-9a-f]{64}",capture_sha256)
    assert re.fullmatch(r"[A-Z0-9][A-Z0-9._-]{0,39}\|(BCBA|NYSE|NASDAQ)",label)
    stored=_read(records/(capture_sha256+".json"))
    symbol,market=label.split("|")
    assert digest(stored)==capture_sha256 and stored["session"]==extension["sessions"][market]
    assert (stored["symbol"],stored["market"])==(symbol,market)
    assert stored["readiness"]=="NONE" and stored["density_authority"] is False
    assert stored["session_selection"]["policy"]==EOD_QUERY_POLICY
    assert _selection_digest(stored)==stored["session_selection"]["result_sha256"]
    bar=stored["bar"]
    stamp=datetime.fromisoformat(bar["provider_bar_at"])
    assert stamp.tzinfo and stamp<=datetime.fromisoformat(stored["known_at"])<=now
    archived[label]=digest([symbol,market,stored["session"],int(stamp.timestamp()),
                     *[format(Decimal(bar[f]).normalize(),'f') for f in ("open","high","low","close","volume")]])
    assert hashes.get(label,archived[label])==archived[label]
assert len(archived)==extension["observed"]

for totals in [extension,*extension["by_family"].values()]:
    assert totals["series"]==totals["observed"]+totals["unqueried"]+totals["held"]+totals["deferred"]
assert sum(g["series"] for g in extension["by_family"].values())==extension["series"]
assert info["reference_verified_native_series"]+sum(info["reference_reason_counts"].values())==info["reference_required_native_series"]
try:
    simulated=in_memory_checks()
except Exception as exc:
    simulated=dict(state="NO_VERIFICADO",failure_class=type(exc).__name__)
def running_services():
    from contextlib import closing
    from rc6_futures_visor import CONTRACTS
    import time
    # Only aggregate the current worker state and sanitized A3 event.
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25)) as c:
        c.execute("PRAGMA query_only=ON")
        assert c.execute("PRAGMA query_only").fetchone()==(1,)
        deadline=time.monotonic()+2.0
        c.set_progress_handler(lambda:int(time.monotonic()>deadline),2000)
        row=c.execute("""SELECT state,heartbeat_at,(select count(*) from candle_dirty),
                (select count(*) from market_snapshots where id>cursor) FROM candle_worker_state WHERE id=1""").fetchone()
        assert row and row[0] in ("RUNNING","BACKLOG","ERROR","STOPPED")
        state=dict(candles=row[0],heartbeat=datetime.fromisoformat(row[1]).isoformat(),
            intervals=row[2],snapshots=row[3],visor_contracts=sorted(CONTRACTS))
        last=c.execute("""SELECT event_at,detail FROM paper_events INDEXED BY idx_shadow_event_type_at_jd
            WHERE event_type='A3_FUTURES_PAPER_SOURCE' ORDER BY julianday(event_at) DESC,id DESC LIMIT 1""").fetchone()
        if last:
            v=json.loads(last[1])
            if re.fullmatch("[A-Z_0-9]{3,64}",v.get("state","")) and set(v["observed_contracts"])<=set(CONTRACTS):
                state.update(visor_event_at=datetime.fromisoformat(last[0]).isoformat(),
                    visor_state=v["state"],visor_observed=len(set(v["observed_contracts"])))
        assert c.execute("select mode, real_orders_sent from observer_state where id=1").fetchone()==("PRODUCTION_PAPER",0)
        return state
def integrated_checks():
    from datetime import timedelta
    from contextlib import closing
    from types import SimpleNamespace
    import es_policy_context_rc6 as policy
    import rc6_iol_daily_eod as daily
    from bf_production_paper_observer import _iol_market_health
    from scripts.rc6_candle_inmarket_evidence import build_summary, confirm_boundary, IOL_SAMPLE_SOURCE, DELEGATED_CHECK, REQUIRED_CANDLE_TABLES
    from cx_a3_primary_readonly_hf6 import A3Config,A3ReadOnlyError
    at=datetime.fromisoformat("2026-12-11T19:50:02+00:00")
    paused={"targets":{"A":{}},"entries":{"A":{"state":"NATIVE_BAR_OBSERVED"}},
            "catalog_extension":{"state":"UNVERIFIED"},"batch_diagnostic":{"resume_after":(at+timedelta(seconds=300)).isoformat()}}
    assert not daily._resume_pending(paused,at)
    assert daily._resume_pending(paused,at+timedelta(seconds=300))
    paused["catalog_extension"]={"state":"OBSERVED"}
    assert not daily._resume_pending(paused,at+timedelta(seconds=300))
    base=dict(session_generation="1"*64,rate_limited_attempts=0,authenticated=True,wire_budget=dict(cooldown_seconds=0))
    def health(after,interruption=None,samples=()):
        return _iol_market_health(base,after,requested=1,samples=samples,at=at,broker=None,interruption=interruption)[0]
    assert health(base,"LOCAL_PAUSE")=="AMARILLO"
    assert health(dict(base,rate_limited_attempts=1))=="ROJO"
    assert health(dict(base,rate_limited_attempts=1),samples=[(None,None)])=="AMARILLO"
    assert health(dict(base,wire_budget=dict(cooldown_seconds=12)))=="AMARILLO"
    for bad in (float("inf"),float("nan"),0,-1):
        try:A3Config("example","example",base_url="https://example.invalid",timeout_seconds=bad).validate()
        except A3ReadOnlyError as exc:assert str(exc)=="A3_TIMEOUT_INVALID"
        else:raise ValueError("A3_TIMEOUT")
    def sample(n,due,state,heartbeat=None):
        return build_summary(sample_source=IOL_SAMPLE_SOURCE,baseline_cursor=None,current_cursor=100,
            worker_state=state,observed_at=(at+timedelta(seconds=n)).isoformat(),quick_check=DELEGATED_CHECK,
            table_quick_checks=dict.fromkeys(REQUIRED_CANDLE_TABLES,"ok"),
            heartbeat_at=(at+timedelta(seconds=n if heartbeat is None else heartbeat)).isoformat(),
            dirty_due_bars=due,dirty_open_bars=0,invalid_dirty_timestamp_count=0,
            oldest_due_age_s=2+n if due else None,iol_sampled_progress={"identity":["TEST"]})
    first=sample(0,137,"RUNNING")
    checks=iter((sample(2,37,"BACKLOG"),sample(4,0,"RUNNING")))
    observed=confirm_boundary(first,checks.__next__,sleep=lambda _:None)
    assert observed["status"]=="GREEN" and all(observed["checks"].values())
    stuck=confirm_boundary(first,iter([sample(2,0,"RUNNING",0)]).__next__,sleep=lambda _:None)
    assert stuck["status"]=="RED"
    with closing(sqlite3.connect(":memory:")) as c:
        c.row_factory=sqlite3.Row
        c.execute("CREATE TABLE paper_positions(symbol,asset_class,market,currency,settlement,features_json,status,paper_id,net_pnl,closed_at)")
        c.execute("CREATE TABLE market_snapshots(id INTEGER PRIMARY KEY,symbol,currency,last,last_kind,trade_at,observed_at)")
        before,cut,after="2026-12-11T16:00:00Z","2026-12-11T17:00:00Z","2026-12-11T14:00:00.000001-03:00"
        c.executemany("INSERT INTO paper_positions(status,paper_id,currency,net_pnl,closed_at) VALUES('CLOSED',?,'ARS',?,?)",[(1,1,cut),(2,3,after),(3,10,at.isoformat())])
        c.executemany("INSERT INTO market_snapshots(symbol,currency,last,last_kind,trade_at,observed_at) VALUES(?,'ARS',?,'TRADE',?,?)",
            [("TEST",100,before,before),("TEST",99,cut,cut),("TEST",110,after,after),("LATE",100,before,after),("NEXT",120,after,cut)])
        result=policy.collect(SimpleNamespace(connect=lambda:c),at=cut)
        assert result["expectancy_samples"][0]["net_total"]=="1.0000"
        assert result["breadth"]["symbols"]==result["breadth"]["falling"]==1
        asset=dict(symbol="A3",family="ACCIONES",market="BYMA",currency="ARS",settlement="A-24HS")
        assert policy._candidate_mapping(policy._explicit_sector_map(at="2026-12-11T19:37:03Z"),asset) is None
        assert policy._candidate_mapping(policy._explicit_sector_map(at="2026-12-11T19:37:04Z"),asset)["sector"]=="FINANCIERO"
    return dict(state="PASS",provider_requests=0,storage="MEMORY_ONLY",time_cutoff=True,sector_clock=True,
        alert_interruption=True,a3_timeout=True,retry=True,cooldown=True,queue=[137,37,0],stalled="RED")

extra_checks={}
for name,check in [("installed_fixes",integrated_checks),("catalog_simulation",exercise_catalog),("intraday_replay",replay_friday),("contract_tests",specialized_checks),("cash_references",observed_cash_references),("installed_services",running_services)]:
    try:
        extra_checks[name]=check()
    except Exception as exc:
        import traceback
        extra_checks[name]=dict(state="NO_VERIFICADO",failure_class=type(exc).__name__,line=traceback.extract_tb(exc.__traceback__)[-1].lineno)
assert _read(receipt_path(path))["receipt_sha256"]==info["receipt_sha256"]
print(json.dumps(dict(page=0,checks=extra_checks,inventory=inventory,observed_at_utc=now.isoformat(),real_orders_sent=0,query_only=True,
    receipt=info["receipt_sha256"],required=info["verified_native_series"],references=info["reference_verified_native_series"],
    series=series,attempted=info["attempted_this_run"],pending=info["pending_series"],reference_pending=info["reference_reason_counts"],
    additional=additional,catalog=extension,simulated=simulated,
    periodic_archive=raw["periodic_archive"],archive_hashes=dict(records=len(archived),sha256=digest(archived),first=dict(sorted(archived.items())[:32])),native_hashes=dict(records=len(hashes),sha256=digest(hashes),first=dict(sorted(hashes.items())[:32])),query_policy=EOD_QUERY_POLICY,legacy_file_absent=True,
    paper_entry_authority=info["paper_entry_authority"],ready_for_all=info["all_families_approved"]),allow_nan=False))
'''
PROBE = r'''import json,sys,traceback
try:
    exec(compile(sys.argv[5],"<read-only-probe>","exec"))
except Exception as e:
    lines=[x.lineno for x in traceback.extract_tb(e.__traceback__) if x.filename=="<read-only-probe>"]
    print(json.dumps(dict(probe_error=type(e).__name__,line=lines[-1] if lines else 0)))
'''


def on_host(check_continuity):
    identity = pwd.getpwuid(os.getuid())
    if identity.pw_name != "porotaadmin" or os.getuid() != os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source = Path(identity.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if (source/"ops/policy/rc6-iol-daily-reconciliation-v1.json").exists():
        raise ValueError("OLD_POLICY_PRESENT")
    if not source.is_dir() or any(x.is_symlink() for x in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host
    user=Identity.current()
    with scheduler_lock(user):
        manager,current,_=verified_host(ROOT,user)
        if (current["deployment_sha"],current["source_sha"],current["source_tree"],
            current["image_id"],current["health"]["orders_guard"]) != (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED"):
            raise ValueError("INSTALLED_RELEASE_OR_PAPER_GUARD_UNVERIFIED")
        if (current["operating_mode"],current["execution_mode"],current["shadow_isolated"],
                current["real_orders_sent"])!=("PRODUCTION_PAPER","SIMULATION",True,0):
            raise ValueError("PAPER_GUARD_MISMATCH")
        for role in ("observer","dashboard","shadow"):
            if manager.check_role(current, role)["State"].get("Running") is not True:
                raise ValueError("ROLE_NOT_RUNNING")
        payload={"chunks":[]}
        for top in [0]:
            result=manager.docker.command_result("container","exec",current["roles"]["observer"],
                   "python","-B","-c",PROBE,SOURCE,TREE,str(top),INSTALLED,BARS if check_continuity else OBSERVER,timeout=50)
            if result.returncode:
                import re as pattern
                positions=pattern.findall(r'File "<string>", line ([0-9]{1,4})',str(result.stderr))
                if positions:
                    return dict(state="BLOQUEADO",read_only=True,line=int(positions[-1]))
                raise ValueError("OBSERVER_READ_UNVERIFIED")
            page=json.loads(result.stdout)
            if page.get("probe_error"):
                return dict(page,state="BLOQUEADO",read_only=True)
            assert page["page"]==top and page["real_orders_sent"]==0 and page["query_only"]
            payload["chunks"].append(page)
        if not check_continuity:
            from scripts.rc6_installed_runtime_metrics import observe_runtime_metrics
            pulse=observe_runtime_metrics(manager,current)
            assert pulse["state"]=="OBSERVED" and pulse["real_orders_sent"]==0
            assert pulse["provider_traffic_generated"]==0 and pulse["read_only"] is True
            obs=pulse["containers"]["observer"]
            shadow=pulse["containers"]["shadow"]
            ctr=obs["controller"]
            workers=ctr["workers"]
            status=shadow["dynamic_shadow"]
            payload["postflight"]=dict(
                observed_at=pulse["observed_at"],source_sha=pulse["source_sha"],
                controller=ctr["state"],roles_match=ctr["roles_match"],fresh=ctr["fresh_within_120s"],
                workers={k:dict(alive=v["pid_alive"],state=v["state"]) for k,v in workers.items()},
                shadow_worker=shadow["worker"]["state"],shadow_alive=shadow["worker"]["pid_alive"],
                shadow_idle=status["idle"],shadow_status=status["status"],cold_queue=status["cold_queue"],
                gateway=obs["gateway_control"],candles=obs["hot"]["candles"],catalog=obs["hot"]["catalog_refresh"],
                hot=obs["hot"]["state"],cold=obs["cold"]["state"],orders=obs["hot"]["real_orders_sent"],
                containers={k:dict(state=v["state"],oom=v["cgroup"]["memory_events"]["oom"],
                    killed=v["cgroup"]["memory_events"]["oom_kill"]) for k,v in pulse["containers"].items()})
            # Keep raw logs on the host. Emit counts of exceptions and HTTP failures only.
            import subprocess
            from datetime import datetime,timezone
            cutoff=datetime.fromisoformat(INSTALLED).astimezone(timezone.utc).isoformat().replace("+00:00","Z")
            payload["postflight"]["logs"]={}
            for role in ("observer","dashboard","shadow"):
                unit=current["roles"][role]
                assert re.fullmatch("[0-9a-f]{64}",unit)
                command=("/usr/bin/docker","--host",f"unix://{user.socket}","logs","--since",cutoff,
                         "--tail","10000",unit)
                try:
                    output=subprocess.run(command,cwd="/",env=user.environment(),capture_output=True,timeout=5)
                    if output.returncode or len(output.stdout)+len(output.stderr)>8*1024*1024:
                        raise ValueError("LOG_READ_LIMIT")
                    lines=(output.stdout+b"\n"+output.stderr).decode("utf-8","replace").splitlines()
                    counts={"traceback":r"Traceback \(most recent call last\)",
                        "critical":r"(?i)(?:^|\s)(?:FATAL|CRITICAL|ERROR)(?:\s|:|$)",
                        "http5xx":r'HTTP/[0-9.]+[" ]+5[0-9]{2}(?: |$)',
                        "sqlite":r"sqlite3\.(?:Database|Operational|Integrity|Programming)Error",
                        "memory":r"MemoryError|out of memory|no space left on device"}
                    payload["postflight"]["logs"][role]=dict(state="OBSERVED",since=cutoff,
                        lines=sum(bool(line) for line in lines),may_be_truncated=sum(bool(x) for x in lines)>=10000,
                        counts={k:sum(bool(re.search(rx,line)) for line in lines) for k,rx in counts.items()})
                except (ValueError,OSError,subprocess.TimeoutExpired):
                    payload["postflight"]["logs"][role]=dict(state="READ_FAILED")
        latest,_=read_release_state(user)
        if current != latest or database_snapshot(ROOT / DB_RELATIVE) != current["database"]:
            raise ValueError("INSTALLED_RELEASE_CHANGED")
    return dict(payload,state="OBSERVED",read_only=True,provider_requests=0,
                deployment_sha=PRODUCT,source_sha=SOURCE,source_tree=TREE,image_id=IMAGE,orders_guard="BLOCKED",operating_mode=current["operating_mode"],execution_mode=current["execution_mode"],shadow_isolated=current["shadow_isolated"],roles_running=True)


def check_panel(runtime):
    from scripts.rc6_dashboard_playwright_postdeploy import coordinates,dashboard_tunnel
    from scripts.porota_actions_host import validate_runtime_receipt
    from http.client import HTTPConnection
    from urllib.parse import urlsplit
    from datetime import datetime, timezone
    from time import sleep
    expected=coordinates(runtime)
    validate_runtime_receipt(runtime,expected,0)
    cases={
        "summary":("",["Universo de claves de mercado","Sector acreditado","Velas diarias IOL"]),
        "sectors":("?channel=sectores",["Cobertura sectorial por familia","Con sector","Ambiguas"]),
        "keys":("?channel=claves",["Acceso y admisión por clave de mercado","Ruta de datos","Entrada PAPER"]),
        "next":("?channel=claves&offset=10",["Acceso y admisión por clave de mercado","Primer motivo excluyente"]),
        "option":("?channel=claves&family=OPCIONES",["OPCIONES","Acceso y admisión por clave de mercado"]),
        "daily":("?channel=diarias",["Faltantes diarios por mercado y familia","Referencias del lote","Universo diario adicional"])}
    for symbol in ("ALAB","AMZN","ASTS","BBD","BKNG"):
        cases[symbol]=("?channel=claves&family=CEDEARS&q="+symbol,
                       ["Acceso y admisión por clave de mercado","Primer motivo excluyente"])
    out={}
    metrics={}
    seen_page=None
    with dashboard_tunnel(expected, os.environ) as base:
        url=urlsplit(base)
        assert url.hostname=="127.0.0.1"
        for name,(query,titles) in cases.items():
            for trial in range(6):
                conn=HTTPConnection(url.hostname,url.port,timeout=10)
                try:
                    conn.request('GET','/universo/coverage'+query)
                    response=conn.getresponse()
                    text=response.read(4194305)
                    assert len(text)<=4194304
                    text=text.decode()
                finally:conn.close()
                if "se está calculando en segundo plano" not in text:break
                sleep(1)
            items=re.findall(r"<tr [^>]*data-row=['\"]true['\"]>([\s\S]*?)</tr>",text)
            if name in ("summary","daily"):
                visible={"Claves de mercado","Sector acreditado","Solo diarias","Bloqueo estructural",
                         "Otras rutas","Ambigüedad diaria","Obligatorias","Referencias del lote","Universo diario adicional"}
                for label,value in re.findall(r"<h2>([^<>]*)</h2><div class='metric-value'>([0-9. /]+)</div>",text):
                    if label in visible and re.fullmatch(r"[0-9.]+(?: / [0-9.]+)?",value):
                        metrics[label]=[int(v.replace(".","")) for v in value.split(" / ")]
            exact=True
            if name=="keys":
                seen_page=items
            if name=="next":
                exact=bool(seen_page) and seen_page!=items
            if name in ("ALAB","AMZN","ASTS","BBD","BKNG"):
                exact=bool(items) and all(name+" · " in item and "CEDEARS" in item for item in items)
                exact=exact and any("ARS" in item and "A-24HS" in item and
                                     "Sin sector acreditado" not in item for item in items)
            if name=="option":
                exact=bool(items) and all("OPCIONES" in item for item in items)
            if name!="summary":
                exact=exact and 0<len(items)<=10 and all("data-detail-dialog=" in item for item in items)
            if name in ("keys","next","option") and "[REDACTED] sensitive detail" in text:exact=False
            out[name]=dict(http=response.status,labels=[t in text for t in titles],rows=len(items),
                           content_valid=exact,
                           verified=response.status==200 and exact and all(t in text for t in titles))
    return dict(state="OBSERVED",read_only=True,dashboard=out,metrics=metrics,source_sha=expected["source_sha"],
        observed_at_utc=datetime.now(timezone.utc).isoformat())

def main():
    sys.path.insert(0,str(Path("installed-code").resolve()))
    from scripts.porota_actions_host import connection, ssh_run
    assert sys.argv[3] in ("inspect","bars","panel")
    check_continuity = sys.argv[3]=="bars"
    coordinates = json.loads(Path(sys.argv[2]).read_bytes())
    source = Path(__file__).read_text().split("def main():",1)[0]
    for label, key, pattern in [
        ("PRODUCT", "deployment_sha", "[0-9a-f]{40}"), ("SOURCE", "source_sha", "[0-9a-f]{40}"),
        ("TREE", "source_tree", "[0-9a-f]{40}"), ("IMAGE", "image_id", "sha256:[0-9a-f]{64}"),
    ]:
        value = coordinates[key]
        assert re.fullmatch(pattern, value) is not None
        source += f"\n{label}={value!r}\n"
    assert coordinates["deployment_sha"] == "34c75ccf6c31b198720ec7c2f322747742ca6f27" and coordinates["source_tree"] == "a427b96ffbb91a970fe7a264b0aeb8d69993f128"
    assert coordinates["source_sha"] == "4493a25eff8773909cc120e8f25e9a46e2357857" and coordinates["real_orders_sent"] == 0
    from datetime import datetime
    installed=datetime.fromisoformat(coordinates["deployment_phases"]["physical_installation"]["observed_at"]).isoformat()
    source += f"\nINSTALLED={installed!r}\n"
    source += "\ntry:\n print(json.dumps(on_host(" + repr(check_continuity) + "), allow_nan=False))\n" \
              "except Exception as error:\n reason=str(error)\n" \
              " print(json.dumps({'state':'BLOQUEADO','reason':reason if re.fullmatch('[A-Z_]{3,100}', reason) else type(error).__name__}))\n"
    if sys.argv[3]=="panel":
        output=check_panel(coordinates)
        Path(sys.argv[1]).write_text(json.dumps(output,allow_nan=False))
        return 0 if len(output["metrics"])==9 and all(row["verified"] for row in output["dashboard"].values()) else 1
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=85)
        if received.returncode or len(received.stdout)>65536:
            raise ValueError("REMOTE_OBSERVATION_UNAVAILABLE")
        receipt=json.loads(received.stdout)
    except (OSError, ValueError):
        receipt={"state":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    if receipt.get("state")!="OBSERVED":
        print("Read-only audit incomplete",sys.argv[3],receipt.get("state"),receipt.get("line"), receipt.get("probe_error"),receipt.get("reason"))
    body=json.dumps(receipt,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n"
    Path(sys.argv[1]).write_text(body)
    if receipt.get("state") != "OBSERVED" or receipt.get("read_only") is not True:
        return 1
    if check_continuity:
        data=receipt["chunks"][0]
        checks=data["checks"]
        if any(x.get("state")=="NO_VERIFICADO" for x in checks.values()):return 1
        test=checks["catalog_simulation"]
        if test["trial"]["state"]!="OBSERVED" or test["matched"]!=test["attempted"] or test["failures"]:return 1
        if checks["installed_fixes"]["state"]!="PASS" or not data["simulated"].get("etf_boundary"):return 1
    return 0


if __name__=="__main__":
    raise SystemExit(main())

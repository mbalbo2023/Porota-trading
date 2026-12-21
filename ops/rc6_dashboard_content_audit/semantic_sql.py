"""Bounded SQL witnesses for a live installed dashboard, not a trading job.

Raw values never leave the runner as a published artifact. This transport uses
the existing rootless release verification and Actions SSH client.
"""
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path

CAPACITY_WITNESS = r'''
def current_capacity_facts(db, now, opened, active_funds, settings):
    """Independent current inventory/config and bounded same-ART-date gate facts.

    Keep the observation clock outside this snapshot so before/after equality
    detects changes in business facts rather than the passing clock itself.
    Never invoke the dashboard projection or broker admission code.
    """
    out={"state":"NO_VERIFICADO"}
    try:
        soft=value(settings["PAPER_DAILY_SOFT_STOP_PCT"])
        hard=value(settings["MAX_DAILY_LOSS_PCT"])
        risk=value(settings["PAPER_RISK_PER_TRADE"])
        assert 0 < soft <= hard <= 100 and 0 < risk <= 1
        raw=settings["PAPER_EMERGENCY_MAX_OPEN_POSITIONS"].strip().upper()
        if raw in ("", "AUTO", "DERIVED"):
            cap=max(1,int((soft/Decimal(100)/risk).to_integral_value(rounding="ROUND_CEILING")))
            basis="DERIVED"
        else:
            cap=int(raw)
            assert cap>0
            basis="OVERRIDE"
        authority=settings["PAPER_SECTOR_CONCENTRATION_POLICY"].strip().upper()
        limit=int(settings["PAPER_MAX_POSITIONS_PER_SECTOR"])
        assert authority in ("BINDING","OBSERVATION_ONLY","ALERT_ONLY","SHADOW") and limit>0
        cut=utc_clock(now)
        at=now.astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
        start=utc_clock(datetime.combine(at.date(),datetime.min.time(),at.tzinfo))
        # Active parent counts only; require coherent parent clocks. The FCI
        # count independently reuses the already event-reconciled active BOOK
        # from this SQL witness, then verifies its exact parent-state count.
        assert not db.execute("SELECT 1 FROM paper_positions WHERE source IS NOT 'PRODUCTION_PAPER' AND status='OPEN' LIMIT 1").fetchone()
        for table,active,where in (("paper_positions","OPEN","WHERE source='PRODUCTION_PAPER'"),
                                    ("paper_future_positions","ACTIVE","")):
            n,invalid=db.execute(f"""SELECT COUNT(CASE WHEN status=? THEN 1 END),
                COUNT(CASE WHEN utc_clock(opened_at) IS NULL OR utc_clock(opened_at)>?
                OR (closed_at IS NOT NULL AND (utc_clock(closed_at) IS NULL OR utc_clock(closed_at)>?))
                OR (status=? AND closed_at IS NOT NULL) OR (status='CLOSED' AND closed_at IS NULL)
                THEN 1 END) FROM {table} {where}""",(active,cut,cut,active)).fetchone()
            assert invalid==0
            if active=="OPEN": assert n==opened
            else: future=n
        funds,invalid=db.execute("""SELECT COUNT(CASE WHEN state<>'REDEEMED' THEN 1 END),
            COUNT(CASE WHEN utc_clock(updated_at) IS NULL OR utc_clock(updated_at)>? THEN 1 END)
            FROM paper_family_lifecycle WHERE family='FCI'""",(cut,)).fetchone()
        assert invalid==0 and funds==len(active_funds)
        assert not db.execute("""SELECT 1 FROM paper_family_lifecycle l WHERE l.family='FCI' AND NOT EXISTS
            (SELECT 1 FROM paper_family_lifecycle_events e WHERE e.family='FCI' AND e.lifecycle_id=l.lifecycle_id
             AND e.from_state IS NULL AND e.to_state IN ('SUBSCRIBE_REQUESTED','SUBSCRIBE')) LIMIT 1""").fetchone()
        event_funds=db.execute("""SELECT COUNT(*) FROM (SELECT lifecycle_id FROM paper_family_lifecycle_events
            WHERE family='FCI' AND utc_clock(occurred_at)<=? GROUP BY lifecycle_id HAVING MAX(to_state='REDEEMED')=0)""",(cut,)).fetchone()[0]
        assert event_funds==funds
        total=opened+future+funds
        # Existing partial index bounds the gate scan to the session. Unique
        # decision identity prevents an inflated count; exact clock check is
        # necessary because Julian dates round to milliseconds.
        sql="""SELECT g.reason,COUNT(*) FROM trade_gate_evaluations g INDEXED BY idx_gate_hold_session
             JOIN paper_decisions d ON d.decision_key=g.decision_key
             WHERE g.final_result IN ('HOLD','BLOCKED') AND g.final_result='BLOCKED'
             AND julianday(g.evaluated_at) BETWEEN julianday(?) AND julianday(?)
             AND utc_clock(g.evaluated_at) BETWEEN ? AND ?
             AND d.source='PRODUCTION_PAPER' AND d.action='BUY'
             AND substr(g.reason,1,length('SECTOR_CONCENTRATION_LIMIT_'))='SECTOR_CONCENTRATION_LIMIT_'
             GROUP BY g.reason"""
        groups={}
        for code,n in db.execute(sql,(start,cut,start,cut)):
            assert re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}",code) and type(n) is int and n>0
            sector=code.removeprefix("SECTOR_CONCENTRATION_LIMIT_").removesuffix("_BINDING")
            assert sector
            groups[sector]=groups.get(sector,0)+n
        out=dict(state="OBSERVED",spot=opened,futures=future,funds=funds,total=total,cap=cap,
                 remaining=max(0,cap-total),basis=basis,soft_stop_pct=str(soft),reference_risk_pct=str(risk*100),
                 authority=authority,sector_limit=limit,day=at.date().isoformat(),blocks=groups,total_blocks=sum(groups.values()))
    except (AssertionError,ArithmeticError,ValueError,TypeError,KeyError,sqlite3.Error):
        pass
    return out
'''

OBSERVER = r'''
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib, json, os, re, sqlite3, sys, time
from zoneinfo import ZoneInfo
from cg_paper_workspace import database_path
from bs_instrument_contracts import CASH_CURRENCIES
from rc6_trader_dashboard.projection import utc_clock

if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
assert (os.getenv("POROTA_BUILD_SHA"), os.getenv("POROTA_CANDIDATE_TREE_SHA"),
        os.getenv("POROTA_RC6_MARKET_PROVIDER")) == (*sys.argv[1:3], "IOL_REST")
assert os.getenv("EXECUTION_MODE") == "SIMULATION"
assert os.getenv("REAL_ORDER_CAPABILITY") == "BLOCKED"
os.nice(8)
def value(v):
    d=Decimal(str(v))
    assert d.is_finite()
    return d
def clock(v):
    t=datetime.fromisoformat(str(v).replace("Z","+00:00"))
    assert t.utcoffset() is not None
    return t.astimezone(timezone.utc)
def key_version(v):
    assert isinstance(v,str) and 0 < len(v) <= 512
    return hashlib.sha256(v.encode()).hexdigest()
''' + CAPACITY_WITNESS + r'''

path=database_path()
art=ZoneInfo("America/Argentina/Buenos_Aires")
with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.create_function("utc_clock",1,utc_clock,deterministic=True)
    db.execute("PRAGMA query_only=ON")
    assert db.execute("PRAGMA query_only").fetchone()==(1,)
    deadline=time.monotonic()+3
    db.set_progress_handler(lambda: int(time.monotonic()>deadline),4000)
    db.execute("BEGIN")
    assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()==("PRODUCTION_PAPER",0)
    now=datetime.now(timezone.utc)
    asof=utc_clock(now)
    day=now.astimezone(art).date().isoformat()
    def moneyrows(session):
        # Dashboard groups by currency/family/strategy, not just ticker.
        start=datetime.fromisoformat(session).replace(tzinfo=art)
        from datetime import timedelta
        end=start+timedelta(days=1)
        rows=db.execute("""SELECT currency,asset_class,strategy_version,net_pnl,entry_cost,exit_cost,closed_at
          FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED'
          AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?)
          AND julianday(closed_at)<=julianday(?) LIMIT 5001""",(start.isoformat(),end.isoformat(),asof)).fetchall()
        assert len(rows)<=5000
        groups=defaultdict(list)
        by_currency=defaultdict(list)
        for cur,family,version,pnl,fee1,fee2,ended in rows:
            assert cur in CASH_CURRENCIES
            amount,fees=value(pnl),value(fee1)+value(fee2)
            assert fees>=0 and clock(ended)<=now
            groups[cur,family,version].append((amount,fees,clock(ended)))
            by_currency[cur].append((amount,fees,clock(ended)))
        def stats(items):
            return {"n":len(items),"net":str(sum(x[0] for x in items)),
                    "fees":str(sum(x[1] for x in items)),
                    "wins":sum(x[0]>0 for x in items),"last":max(x[2] for x in items).isoformat()}
        return {
            "groups":[dict(currency=c,family=f,strategy=key_version(s),**stats(items))
                      for (c,f,s),items in sorted(groups.items())],
            "currencies":{c:stats(items) for c,items in sorted(by_currency.items())},
            "count":len(rows)
        }
    balances={}
    for currency in sorted(CASH_CURRENCIES):
        row=db.execute("""SELECT measured_at,cash,exposure,equity FROM paper_equity_by_currency
                          WHERE currency=? ORDER BY id DESC LIMIT 1""",(currency,)).fetchone()
        if row:
            assert clock(row[0])<=now
            balances[currency]={k:str(value(v)) for k,v in zip(("cash","exposure","equity"),row[1:])}
    assert balances
    opened=db.execute("SELECT COUNT(*) FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN'").fetchone()[0]
    latest=db.execute("""SELECT MAX(utc_clock(closed_at)) FROM paper_positions WHERE source='PRODUCTION_PAPER'
      AND status='CLOSED' AND utc_clock(closed_at)<=?""",(asof,)).fetchone()[0]
    latest_day=clock(latest).astimezone(art).date().isoformat() if latest else day
    book={}
    for label,op in (("active","<>"),("redeemed","=")):
        records=db.execute("""SELECT instrument,state,lifecycle_id,ledger_total FROM paper_family_lifecycle
            WHERE family='FCI' AND state"""+op+"""'REDEEMED' AND utc_clock(updated_at)<=?
            ORDER BY utc_clock(updated_at) DESC,lifecycle_id LIMIT 65""",(asof,)).fetchall()
        assert len(records)<=64
        book[label]=[]
        for symbol,state,lifecycle,total in records:
            parts=db.execute("""SELECT to_state,amount,occurred_at FROM paper_family_lifecycle_events
                WHERE lifecycle_id=? AND family='FCI' AND utc_clock(occurred_at)<=?
                ORDER BY rowid LIMIT 65""",(lifecycle,asof)).fetchall()
            assert 0<len(parts)<=64 and parts[0][0]=="SUBSCRIBE_REQUESTED" and parts[-1][0]==state
            amounts=[value(p[1]) for p in parts]
            closed=state=="REDEEMED"
            assert amounts[0]<0 and sum(amounts)==value(total)
            assert all(v==0 for v in (amounts[1:-1] if closed else amounts[1:]))
            assert sum(p[0]=="REDEEMED" for p in parts)==int(closed)
            book[label].append(dict(symbol=symbol,state=state,principal=str(-amounts[0]),
                opened=clock(parts[0][2]).isoformat(),realized=str(sum(amounts)) if closed else None,
                credit=str(amounts[-1]) if closed else None,credited=clock(parts[-1][2]).isoformat() if closed else None))
    # Independent reading of the latest 24 admission gates, same published
    # historical scope as the panel but no invocation of its renderer.
    cap={"state":"ABSENT"}
    for (raw,) in db.execute("""SELECT CASE WHEN length(CAST(detail_json AS BLOB))<=32768 THEN detail_json END
                  FROM trade_gate_evaluations ORDER BY id DESC LIMIT 24"""):
        try:
            detail=json.loads(raw)
        except (TypeError,ValueError):
            continue
        if not isinstance(detail,dict):
            continue
        name=next((k for k in ("emergency_position_locked","emergency_position_preview") if k in detail),None)
        if not name: continue
        lineage=detail.get("performance_lineage")
        if not isinstance(lineage,dict) or (lineage.get("git_sha"),lineage.get("candidate_tree_sha"),
                    lineage.get("source_status"))!=(*sys.argv[1:3],"FROZEN_CANDIDATE_PYTHON_CLOSURE_VERIFIED"):
            cap={"state":"RELEASE_MISMATCH"}
            break
        fact=detail[name]
        if not isinstance(fact,dict):
            cap={"state":"INVALID_FORMAT"}
            break
        try:
            counts={k:fact[k] for k in ("spot","futures","funds","total","cap")}
            assert all(type(v) is int and v>=0 for v in counts.values()) and counts["cap"]>=1
            assert counts["spot"]+counts["futures"]+counts["funds"]==counts["total"] and clock(fact["as_of"])<=now
            cap=dict(state="OBSERVED",control="LOCKED" if name.endswith("locked") else "PREVIEW",
                     as_of=clock(fact["as_of"]).isoformat(),**counts)
        except (AssertionError,KeyError,ValueError,TypeError,OverflowError):
            cap={"state":"INVALID_FACT"}
        break
    # Separate scope from execution alias shortcuts. Read aggregate labels, never
    # individual catalog records. The same SQL transaction brackets all panels.
    paper_families=("ACCIONES","CEDEARS","ETFS","BONOS","LETRAS","OBLIGACIONES","OPCIONES","FUTUROS","CAUCIONES","FCI")
    references={"ACCIONESUSA":"ACCIONES_USA","FCIEXTERIOR":"FCI_EXTERIOR","INDICES":"INDICES"}
    aliases={"ACCION":"ACCIONES","EQUITY":"ACCIONES","STOCKS":"ACCIONES","CEDEAR":"CEDEARS","ETF":"ETFS",
             "BONO":"BONOS","TITULOSPUBLICOS":"BONOS","LETRA":"LETRAS","ON":"OBLIGACIONES",
             "OBLIGACIONESNEGOCIABLES":"OBLIGACIONES","OPCION":"OPCIONES","OPTIONS":"OPCIONES",
             "FUTURO":"FUTUROS","FUTURES":"FUTUROS","CAUCION":"CAUCIONES","LEBAC":"LETRAS",
             "NOBAC":"LETRAS","FCILOCAL":"FCI","FONDOSCOMUNES":"FCI"}
    catalog={"paper":{f:{"n":0,"ledger":0,"ready":0} for f in paper_families},
             "reference":{f:{"n":0,"labels":[]} for f in references.values()}}
    def grouped_label(raw):
        if not isinstance(raw,str): return None,None
        compact=raw.strip().upper().replace("_","").replace("-","").replace(" ","")
        return ("reference",references[compact]) if compact in references else ("paper",aliases.get(compact,compact))
    inventories=db.execute("SELECT instrument_type,COUNT(*) FROM financial_instrument_catalog GROUP BY instrument_type LIMIT 129").fetchall()
    candidates=db.execute("""SELECT instrument_type,COUNT(*),
             SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END)
             FROM candidate_identity_v2 GROUP BY instrument_type LIMIT 129""").fetchall()
    assert len(inventories)<=128 and len(candidates)<=128
    for raw,n in inventories:
        scope,family=grouped_label(raw)
        if family not in catalog.get(scope,{}): continue
        assert 0<len(raw)<=64 and raw.isprintable() and type(n) is int and n>=0
        catalog[scope][family]["n"]+=n
        if scope=="reference": catalog[scope][family]["labels"].append(raw)
    for raw,n,ready in candidates:
        scope,family=grouped_label(raw)
        if scope=="paper" and family in catalog["paper"]:
            assert type(n) is int and type(ready) is int and 0<=ready<=n
            catalog["paper"][family]["ledger"]+=n
            catalog["paper"][family]["ready"]+=ready
    for family,row in catalog["reference"].items():
        row["labels"]=sorted(row["labels"]) or [family]
    # First-page rows for the ledger and decision tables. Same transaction;
    # no individual raw identifiers in the published semantic artifact.
    # The runner only hashes exact row text for matching, never prints values.
    def positions(scope):
        from datetime import timedelta
        start=datetime.fromisoformat(day).replace(tzinfo=art)
        states={"open":("status='OPEN'","opened_at,paper_id",()),
                "today":("status='CLOSED' AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?)",
                         "closed_at DESC,paper_id",(start.isoformat(),(start+timedelta(days=1)).isoformat())),
                "all":("status='CLOSED'","closed_at DESC,paper_id",())}
        where,order,args=states[scope]
        rows=db.execute("""SELECT symbol,asset_class,market,currency,settlement,strategy_version,opened_at,closed_at,
                       quantity,entry_price,gross_pnl,net_pnl,entry_cost,exit_cost,close_reason FROM paper_positions
                       WHERE source='PRODUCTION_PAPER' AND """+where+" ORDER BY "+order+" LIMIT 10",args).fetchall()
        facts=[]
        for symbol,family,market,cur,term,version,opened_at,closed_at,qty,price,gross,net,fee1,fee2,reason in rows:
            assert cur in CASH_CURRENCIES and all(isinstance(t,str) and t for t in (family,market,term))
            fact=dict(symbol=key_version(symbol),family=family,market=market,currency=cur,settlement=term,
                      strategy=key_version(version),opened=clock(opened_at).isoformat())
            assert clock(opened_at)<=now
            if scope=="open":
                fact.update(quantity=str(value(qty)),entry_price=str(value(price)),entry_cost=str(value(fee1)))
            else:
                assert clock(closed_at)<=now
                fact.update(closed=clock(closed_at).isoformat(),gross=str(value(gross)),net=str(value(net)),
                            entry_cost=str(value(fee1)),exit_cost=str(value(fee2)),reason=key_version(reason))
            facts.append(fact)
        return facts
    decisions=[]
    for k,sym,version,at,action,source,why in db.execute("""SELECT d.decision_key,d.symbol,d.strategy_version,d.decided_at,
        d.action,d.source,COALESCE(NULLIF(g.reason,''),d.reason) FROM paper_decisions d LEFT JOIN trade_gate_evaluations g
        ON g.decision_key=d.decision_key ORDER BY d.id DESC LIMIT 10"""):
        assert clock(at)<=now
        reason=key_version(why) if isinstance(why,str) and 0<len(why)<=96 and re.fullmatch(r"[A-Z][A-Z0-9_]+",why) and not any(c in why for c in ("NO_VERIFICADO","NO_VERIFICADA","NOT_EVALUATED","PENDING_QUANTITY","EXIT_READER_UNAVAILABLE","SIGNAL_EVENT_SPAN_INSUFFICIENT")) else None
        decisions.append(dict(key=key_version(k),symbol=key_version(sym),strategy=key_version(version),
                              at=clock(at).isoformat(),action=action,record_origin=source,reason=reason))
    current_cap=current_capacity_facts(db,now,opened,book["active"],os.environ)
    snapshot=dict(day=day,latest_day=latest_day,balances=balances,open=opened,today=moneyrows(day),
                  latest=moneyrows(latest_day),book=book,capacity=cap,current_capacity=current_cap,catalog=catalog,
                  position_rows={scope:positions(scope) for scope in ("open","today","all")},decision_rows=decisions)
    assert db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()==(1,)
    assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()==("PRODUCTION_PAPER",0)
    print(json.dumps(dict(observed_at=now.isoformat(),query_only=True,real_orders_sent=0,snapshot=snapshot),
                     ensure_ascii=False,sort_keys=True,allow_nan=False))
'''

HOST = r'''
import json, os, pwd, re, sys
from pathlib import Path
expected=json.loads(sys.argv[1]) if len(sys.argv)>1 else EXPECTED
identity=pwd.getpwuid(os.getuid())
assert identity.pw_name=="porotaadmin" and os.getuid()==os.geteuid()>0
root=Path("/opt/porota-trading")
source=Path(identity.pw_dir)/".local/state/porota-rc6/releases"/expected["source_sha"]/"source"
assert source.is_dir() and not any(x.is_symlink() for x in (source,*source.parents))
sys.path.insert(0,str(source))
from scripts.porota_rootless_host import Identity, read_release_state, DB_RELATIVE, database_snapshot
from scripts.porota_rootless_jobs import verified_host,scheduler_lock
user=Identity.current()
def bound(state):
    return (all(state.get(k)==expected[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt"))
        and state.get("roles")==expected["roles"] and state.get("operating_mode")=="PRODUCTION_PAPER"
        and state.get("execution_mode")=="SIMULATION" and state.get("shadow_isolated") is True
        and type(state.get("real_orders_sent")) is int and state["real_orders_sent"]==0
        and state.get("health",{}).get("orders_guard")=="BLOCKED")
with scheduler_lock(user):
    initial,_=read_release_state(user)
    assert bound(initial)
manager,current,_=verified_host(root,user)
assert current==initial and bound(current)
for role in ("observer","dashboard","shadow"):
    container=manager.check_role(current,role)
    assert container["State"]["Running"] and container["Image"]==expected["image_id"]
probe=manager.docker.command_result("container","exec",current["roles"]["observer"],
    "python","-B","-c",OBSERVER,expected["source_sha"],expected["source_tree"],timeout=16)
assert not probe.returncode and len(probe.stdout)<=524288
receipt=json.loads(probe.stdout)
assert receipt["query_only"] and receipt["real_orders_sent"]==0
assert database_snapshot(root/DB_RELATIVE)==current["database"]
with scheduler_lock(user):
    after,_=read_release_state(user)
    assert after==current and bound(after)
print(json.dumps(receipt,ensure_ascii=False,allow_nan=False))
'''

def sql_cut(runtime):
    """Read one short physical cut. No raw SQL values printed to Actions logs."""
    from scripts.porota_actions_host import connection, ssh_run
    expected={k:runtime[k] for k in ("deployment_sha","source_sha","source_tree","image_id","attempt","roles")}
    for key in ("deployment_sha","source_sha","source_tree"):
        if not re.fullmatch(r"[a-f0-9]{40}",expected[key]):
            raise ValueError("SQL_RELEASE_IDENTITY")
    source="EXPECTED="+repr(expected)+"\nOBSERVER="+repr(OBSERVER)+"\n"+HOST
    with connection(os.environ) as (ssh,_,_target):
        received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=source.encode(),timeout=40)
    if received.returncode or len(received.stdout)>524288:
        raise ValueError("SQL_CUT_READ_UNVERIFIED")
    result=json.loads(received.stdout)
    stamp=datetime.fromisoformat(result["observed_at"])
    if not result["query_only"] or type(result["real_orders_sent"]) is not int or result["real_orders_sent"]!=0:
        raise ValueError("SQL_CUT_PAPER_GUARD")
    if not 0 <= (datetime.now(timezone.utc)-stamp).total_seconds() <= 60:
        raise ValueError("SQL_CUT_CLOCK")
    return result

if __name__ == "__main__":
    # Syntax-only, no remote action.
    compile(OBSERVER,"<observer>","exec")
    compile(HOST,"<host>","exec")

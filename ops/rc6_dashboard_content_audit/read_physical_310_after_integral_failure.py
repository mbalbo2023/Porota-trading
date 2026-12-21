"""Physical-only #310 verification after blocked integral audit; no aggregate certification."""
from datetime import date,datetime,timezone
from pathlib import Path
import argparse,json,re
ROOT=Path("/opt/porota-trading")
BASELINE_ZIP_SHA256="791db26dd438beecf593ad52692eb09699148b1ef976f4dd0f9c053f47fd5fda"
BASELINE_RUN=50706805711
BASELINE_ARTIFACT=17398543403
BASELINE={'2026-12-16': {'closed': 39, 'fees': '1430.74', 'fills': 78, 'fills_digest': '8ca0efb309900b8e6d9e2ebc5ed634db9424b16e6f14f0323ef03dd9573563a7', 'net': '-2380.602940', 'positions': 39, 'positions_digest': '1a1c1e667417eb6b04c03ca4339b8e27d713158e1a7e8a7fd711346c702cc79f', 'summary_digest': 'e6a9a16005f09ae0a8a6cccbd756e7575e9c8aa50429e8dd4981793c834fe0ee', 'wins': 1}, '2026-12-17': {'closed': 44, 'fees': '1488.81', 'fills': 91, 'fills_digest': '4e4c8f4f00f7e12900ab22aa40b8c9d0af470c07b6ccc4b6f9247e6529704c7c', 'net': '-1144.487060', 'positions': 44, 'positions_digest': '8b3fa56c523831d77ca6d61ea59b64ce6489c42f134926b357100d83cf93bdbc', 'summary_digest': '05f590673543542b5f3365262bfe3f4e5f1d550856557fe91a4b0c341e090760', 'wins': 1}, '2026-12-18': {'closed': 46, 'fees': '1418.09', 'fills': 95, 'fills_digest': '83e04fa8835b6ecbbf62478d6ff8654c215f50b8670e9ad304f323d85f704239', 'net': '-394.669010', 'positions': 46, 'positions_digest': '04238345fc852771f1a5092750f7806f9e0beaa20410c9e4254e914c0b8aa34e', 'summary_digest': '9dadb8b43145eede2b20e422978c9cf9248171c03da6894e1b371465a8aa5fb4', 'wins': 1}}
OBSERVER = r'''
from collections import Counter,defaultdict
from datetime import date,datetime,time,timedelta,timezone
from decimal import Decimal
import hashlib,json,os,re,sqlite3,stat,sys,time as clock
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo
from cg_paper_workspace import database_path
if not __debug__:raise RuntimeError("ASSERTIONS_DISABLED")
def tag(v):
    if v is None:return None
    return v if isinstance(v,str) and re.fullmatch(r'[A-Z0-9_./+$()&%-]{1,96}',v) else "UNCLASSIFIED"
def iso(v):
    if not v:return None
    t=datetime.fromisoformat(v)
    assert t.tzinfo is not None
    return t.astimezone(timezone.utc).isoformat()
def num(v):
    if v is None:return None
    n=Decimal(str(v))
    assert n.is_finite() and len(str(n))<=64 and abs(n.adjusted())<=32
    return str(n)
def ident(v):return hashlib.sha256(str(v).encode()).hexdigest()[:24]
def canonical(v):return json.dumps(v,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False)
def digest(rows):return hashlib.sha256(canonical(sorted(rows,key=canonical)).encode()).hexdigest()
def limited(rows,limit):
    result=list(rows)
    assert len(result)<=limit
    return result
def sha(v):return v if isinstance(v,str) and re.fullmatch("[a-f0-9]{40}",v) else None
def project(column,paths):
    return ",".join("CASE WHEN length("+column+")<=65536 AND json_valid("+column+") THEN json_extract("+column+",'"+p+"') END" for p in paths)
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"),os.getenv("POROTA_RC6_MARKET_PROVIDER"))==(*sys.argv[1:3],"IOL_REST")
os.nice(8)
tz=ZoneInfo("America/Argentina/Buenos_Aires")
mode=sys.argv[4];assert mode in ("postdeploy","baseline_diagnostic")
installed=datetime.fromisoformat(sys.argv[3]);now=datetime.now(timezone.utc)
assert installed.tzinfo is not None and now>=installed
out={"scope":"PHYSICAL_310_READ_ONLY_INTEGRAL_STILL_BLOCKED","phase":mode,"source_sha":sys.argv[1],"source_tree":sys.argv[2],
     "new_install_at_utc":iso(sys.argv[3]),"cut_at_utc":now.isoformat(),"days":[],"query_only":True,"real_orders_sent":0}
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.25) as db:
    db.row_factory=sqlite3.Row
    db.execute("PRAGMA query_only=ON");assert db.execute("PRAGMA query_only").fetchone()[0]==1
    db.execute("BEGIN")
    assert tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    now=datetime.now(timezone.utc); out["cut_at_utc"]=now.isoformat()  # pin cut after first snapshot read
    end=clock.monotonic()+16;deadline=end
    db.set_progress_handler(lambda:int(clock.monotonic()>deadline),4000)
    def part(target,name,fn,seconds):
        global deadline
        deadline=min(end,clock.monotonic()+seconds)
        try:
            assert clock.monotonic()<deadline
            target[name]=fn()
        except Exception as ex:target[name]={"status":"NO_VERIFICADO","error":type(ex).__name__,"sqlite_error":getattr(ex,"sqlite_errorname",None)}
    out["days"]=[{"session_date_art":now.astimezone(tz).date().isoformat()}]
    def shadow_capacity():
        from collections import Counter
        from cg_paper_workspace import artifact_root
        from rc6_shadow_runtime.persistence import read_live_selection, EvidenceFiles
        from rc6_shadow_runtime.selection_trace import read as trace_read
        from rc6_dynamic_universe.common import digest,stamp
        from rc6_dynamic_universe.tradeability import DEFAULT_CONFIG
        from datetime import timedelta
        root=Path(os.getenv("POROTA_SHADOW_RUNTIME_ROOT",str(artifact_root(database_path())/"dynamic-shadow")))
        sel=read_live_selection(root,as_of=now)
        report=sel.get("report",{})
        cut=report.get("as_of")
        trace=trace_read(root,as_of=now,selection_digest=sel.get("pointer",{}).get("generation_id")) if cut else {}
        checkpoint=EvidenceFiles(root,payload_limit=4*1024**2).read("live-selection-checkpoint.json.gz") if cut and (root/"live-selection-checkpoint.json.gz").is_file() and (root/"live-selection-checkpoint.json.gz").stat().st_size<=4*1024**2 else {}
        checkpoint_matches=bool(checkpoint and checkpoint.get("as_of")==cut)
        result={"status":tag(sel.get("state")),"as_of":iso(cut),"trace":tag(trace.get("status")),"trace_reason":tag(trace.get("reason")),"checkpoint_matches":checkpoint_matches,"engines":{}}
        for engine,plan in report.get("engines",{}).items():
            capacity=plan.get("capacity",{})
            measured=set(map(tuple,capacity.get("measured_identities",[])))
            measurements=report.get("selection_measurements",{}).get("plans",{}).get(engine,{})
            st,why,samples=Counter(),Counter(),Counter()
            for row in trace.get("plans",{}).get(engine,[]):
                if tuple(row.get("identity",[])) in measured:
                    st[row["state"]]+=1
                    why.update(row.get("rejection_reason",[]))
            if checkpoint_matches:
                instruments=checkpoint.get("engines",{}).get(engine,{}).get("instruments",{})
                for key in measured:
                    state=instruments.get(digest(key))
                    if state is None:
                        samples["not_in_eligible_checkpoint"]+=1
                        continue
                    clocks=capacity["measured_clocks"][digest(key)]
                    at=stamp(cut)
                    since=at-timedelta(minutes=DEFAULT_CONFIG["anomaly_window_minutes"])
                    count=len({t for t in state.get("samples",[]) if since<=stamp(t)<=stamp(clocks[0])})
                    samples["eligible_measured"]+=1
                    samples["activity_sample_threshold_met"]+=int(count>=DEFAULT_CONFIG["min_observations"])
                    samples["book_clock_matches"]+=int(state.get("book_at")==clocks[1])
                    samples["trade_clock_matches"]+=int(state.get("last_useful_observation_at")==clocks[0])
                    samples["source_failures"]+=int(bool(state.get("source_failures")))
                    samples["promotion_event"]+=int(bool(state.get("event_at")))
                    samples["selected_before"]+=int(bool(state.get("selected_at")))
            result["engines"][engine]={"status":tag(capacity.get("status")),"safe_limit":capacity.get("safe_limit"),"measured_count":len(measured),"by_state":dict(st) if trace.get("status")=="VERIFICADO" else None,"measured_reason_counts":dict(why) if trace.get("status")=="VERIFICADO" else None,"sample_checkpoint_counts":dict(samples) if checkpoint_matches else None,"all_reason_counts":measurements.get("reason_counts"),"evaluated":measurements.get("evaluated"),"selected":len(plan.get("selected",[])),"opened_priority":len(plan.get("opened_priority",[]))}
        return result
    def fci_nav_proof():
        from rc6_fund_paper_runtime import _reference
        from rc6_fund_nav_history import same_day_nav_conflict, observed_history
        ref,_,_=_reference(SimpleNamespace(path=database_path()))
        counts=Counter()
        for row in limited(db.execute("SELECT instrument,currency,state FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED'"),1000):
            symbol,currency,state=tuple(row)
            read=ref.get("fci_nav_reads",{}).get(symbol,{})
            history=ref.get("fci_nav_histories",{}).get(symbol,{})
            day=read.get("requested_valuation_date")
            counts["active_lifecycle"]+=1
            if not same_day_nav_conflict(read,symbol,currency,now):
                counts["no_current_same_day_conflict"]+=1
                continue
            counts["current_same_day_conflict"]+=1
            if not isinstance(day,str):
                counts["exact_day_absent"]+=1
                continue
            try:
                exact=day in observed_history(history,symbol,currency,now)
            except (ValueError,TypeError,KeyError):
                counts["history_unverified"]+=1
            else:
                counts["old_valid_mark_but_conflict" if exact else "exact_mark_missing"]+=1
        return {"status":"OBSERVED","counts":dict(counts),"reference_refreshed_at":iso(ref.get("refreshed_at"))}
    def historical_census():
        expected={'2026-12-16':(39,1,78,Decimal("-2380.602940"),Decimal("1430.74")),
                  '2026-12-17':(44,1,91,Decimal("-1144.487060"),Decimal("1488.81")),
                  '2026-12-18':(46,1,95,Decimal("-394.669010"),Decimal("1418.09"))}
        records={}
        for day,wanted in expected.items():
            start=datetime.combine(date.fromisoformat(day),time.min,tzinfo=tz).isoformat()
            finish=(datetime.fromisoformat(start)+timedelta(days=1)).isoformat()
            rows=limited(db.execute("SELECT currency,closed_at,net_pnl,entry_cost,exit_cost FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED' AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<julianday(?) LIMIT 5001",(start,finish)),5000)
            assert all(r[0]=="ARS" and datetime.fromisoformat(r[1]).astimezone(tz).date().isoformat()==day for r in rows)
            fills=limited(db.execute("SELECT filled_at FROM paper_fills WHERE source='PRODUCTION_PAPER' AND julianday(filled_at)>=julianday(?) AND julianday(filled_at)<julianday(?) LIMIT 10001",(start,finish)),10000)
            assert all(datetime.fromisoformat(r[0]).astimezone(tz).date().isoformat()==day for r in fills)
            net=sum(Decimal(num(r[2])) for r in rows)
            fees=sum(Decimal(num(r[3]))+Decimal(num(r[4])) for r in rows)
            actual=(len(rows),sum(Decimal(num(r[2]))>0 for r in rows),len(fills),net,fees)
            records[day]={"closed":actual[0],"wins":actual[1],"fills":actual[2],"net_ars":str(net),"fees_ars":str(fees),"matches_original_census":actual==wanted}
        return {"status":"OBSERVED","days":records,"all_match":all(r["matches_original_census"] for r in records.values()),"scope":"HISTORICAL_ACCOUNTING_RECONCILIATION_NOT_ALTERNATIVE_TRADE_REPLAY","baseline_run":50706805711}
    def deployment_exposure():
        from scripts.rc6_paper_deploy_preflight import EXPOSURES
        values={}
        for family,table,status in EXPOSURES:
            values[family]=db.execute(f"SELECT COUNT(*) FROM {table} WHERE status=?",(status,)).fetchone()[0]
        funds=dict(db.execute("SELECT state,COUNT(*) FROM paper_family_lifecycle WHERE family='FCI' AND state<>'REDEEMED' GROUP BY state"))
        return {"status":"OBSERVED","active_nonfund":values,"fund_states":funds,
                "nonfund_flat":all(x==0 for x in values.values()),
                "note":"READ_ONLY_PRECHECK_NOT_LOCKED_HANDOFF"}
    part(out,"deployment_exposure",deployment_exposure,3)
    def observer_health():
        row=db.execute("SELECT process_state,session_state,heartbeat_at,last_market_data_at FROM observer_state WHERE id=1").fetchone()
        assert row and row[2] is not None
        hb=datetime.fromisoformat(row[2]);assert hb.tzinfo is not None and hb<=now
        return {"status":"OBSERVED","process_state":tag(row[0]),"session_state":tag(row[1]),
                "heartbeat_at":iso(row[2]),"heartbeat_age_seconds":round((now-hb).total_seconds(),3),
                "market_data_at":iso(row[3]) if row[3] else None}
    part(out,"observer_health",observer_health,2)
    def exit_deadlines():
        values=[]
        rows=limited(db.execute("SELECT asset_class,opened_at,CASE WHEN json_valid(features_json) AND length(features_json)<=65536 THEN json_extract(features_json,'$.fixed_income_exit_plan.exit_at') END FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN' LIMIT 101"),100)
        for family,opened,plan_cut in rows:
            entry=datetime.fromisoformat(opened)
            assert entry.tzinfo is not None and entry<=now
            deadline=None
            if plan_cut:
                deadline=datetime.fromisoformat(plan_cut)
                assert deadline.tzinfo is not None and deadline>entry
            values.append({"family":tag(family),"opened_at":iso(opened),"planned_deadline":iso(plan_cut),"deadline_elapsed":None if deadline is None else deadline<=now})
        return {"status":"OBSERVED","open_count":len(values),"deadlines":values,"scope":"PLANNED_EXIT_NOT_GUARANTEE_OF_CLOSE"}
    part(out,"active_exit_deadlines",exit_deadlines,3)
    def verified_operator_pause():
        from scripts.rc6_operator_paper_rearm import trusted_operator_pause
        from rc6_paper_admission_gate import operator_pause_reason
        proof=trusted_operator_pause(now=now,context="runtime")
        reason=operator_pause_reason(now,context="runtime")
        if not proof or proof.get("operator_comment_id")!=7919459653 or proof.get("rearm_run_id")!=50849859006 or proof.get("status")!="PAPER_PAUSED_BY_OPERATOR" or reason!="OPERATOR_NO_GO_PENDING_EXPLICIT_REARM":
            return {"status":"NO_VERIFICADO","gate_reason":tag(reason)}
        assert proof.get("candidate_sha")=="1f3b52e5efe7a2b2e5ec67fc33f143fb891fb40e" and proof.get("candidate_tree_sha")=="dfd110a22afa3f08a878d842d648bec0a3196e2b"
        issued=datetime.fromisoformat(proof["issued_at_ar"])
        assert issued.tzinfo is not None and issued<=now
        post=db.execute("SELECT COUNT(*) FROM paper_positions WHERE source='PRODUCTION_PAPER' AND julianday(opened_at)>julianday(?)",(issued.isoformat(),)).fetchone()[0]
        return {"status":"OBSERVED","intent_status":proof["status"],"pause_comment_id":proof["operator_comment_id"],"pause_run":proof["rearm_run_id"],"issued_at":iso(proof["issued_at_ar"]),"gate_reason":reason,"provenance_source_sha":proof["candidate_sha"],"provenance_source_tree":proof["candidate_tree_sha"],"reverified_for_runtime_source_sha":sys.argv[1],"spot_opens_after_recorded_issuance_second":post}
    part(out,"operator_pause",verified_operator_pause,3)
    def active_exit_clock():
        rows={}
        for table in ("paper_supervisor_state","paper_exit_reader_state"):
            row=db.execute(f"SELECT heartbeat_at,state,detail FROM {table} WHERE id=1").fetchone()
            if row:
                instant=datetime.fromisoformat(row[0])
                assert instant.tzinfo is not None
                rows[table]={"heartbeat_at":iso(row[0]),"age_seconds":round((now-instant).total_seconds(),3),"state":tag(row[1])}
                if table=="paper_exit_reader_state":
                    m=re.fullmatch(r"(\d+) errores de lectura de abiertas; round_seconds=(\d+\.\d+); critical_cadence_seconds=(\d+(?:\.\d+)?); provider=IOL_REST; open_positions=(\d+); verified_books=(\d+); budget_round=([A-Z_]+)(?:; iol_exit_proof=[0-9a-f]+:[0-9a-f]+:\d+)?",row[2])
                    if m:
                        rows[table]["round"]={"failures":int(m[1]),"round_seconds":float(m[2]),"critical_cadence_seconds":float(m[3]),"open_positions":int(m[4]),"verified_books":int(m[5]),"budget_round":tag(m[6])}
                    else:
                        rows[table]["round"]={"status":"NO_VERIFICADO","sqlite_contention":row[2]=="SQLite contention; reintento acotado, sin fill ni orden"}
            else:
                rows[table]={"status":"NO_VERIFICADO"}
        details=[]
        for family,opened,intent,reason,supervised,evaluated,attempts in limited(db.execute("SELECT p.asset_class,p.opened_at,i.state,i.blocked_reason,i.supervised_at,a.evaluated_at,i.attempts FROM paper_positions p LEFT JOIN paper_exit_intents i ON i.paper_id=p.paper_id LEFT JOIN paper_exit_assessments a ON a.paper_id=p.paper_id AND a.phase='LATEST' WHERE p.source='PRODUCTION_PAPER' AND p.status='OPEN' LIMIT 101"),100):
            details.append({"family":tag(family),"opened_at":iso(opened),"intent_state":tag(intent),"blocked_reason":tag(reason),"supervised_at":iso(supervised) if supervised else None,"latest_assessment":iso(evaluated) if evaluated else None,"attempts":attempts})
        err=Counter()
        for event in limited(db.execute("SELECT e.detail FROM paper_events e JOIN paper_positions p ON p.paper_id=e.paper_id WHERE p.source='PRODUCTION_PAPER' AND p.status='OPEN' AND e.event_type='EXIT_BOOK_ERROR' AND julianday(e.event_at)>=julianday(?) LIMIT 2001",((now-timedelta(minutes=15)).isoformat(),)),2000):
            detail=event[0]
            m=re.search(r": ([A-Za-z][A-Za-z0-9_]{0,80});stage=([A-Z_]+)(?:;sqlite=([A-Z_]+))?(?:;iol_reason=([A-Z0-9_]+))?;elapsed_ms=",detail)
            err[(m[1],m[2],m[3],m[4]) if m else ("UNCLASSIFIED",None,None,None)]+=1
        handoff=[]
        for family,opened,state,reason,ack,witness in limited(db.execute("SELECT p.asset_class,p.opened_at,h.state,h.reason,CASE WHEN a.decision_key IS NOT NULL THEN 1 ELSE 0 END,CASE WHEN h.witness_json IS NOT NULL THEN 1 ELSE 0 END FROM paper_positions p JOIN paper_fi_sale_witness_handoff h ON p.paper_id=h.paper_id LEFT JOIN paper_causal_decision_receipts a ON a.decision_key=h.decision_key WHERE p.source='PRODUCTION_PAPER' AND p.status='OPEN' LIMIT 101"),100):
            handoff.append({"family":tag(family),"opened_at":iso(opened),"handoff_state":tag(state),"reason":tag(reason),"ack_exists":bool(ack),"witness_exists":bool(witness)})
        return {"status":"OBSERVED","clocks":rows,"active_spot":details,"native_fi_handoff":handoff,"last_15m_exit_errors":[{"exception":k[0],"stage":k[1],"sqlite":k[2],"iol_reason":k[3],"count":v} for k,v in err.items()]}
    part(out,"active_exit_clock",active_exit_clock,3)
    def current_wheel_accounting():
        day=now.astimezone(tz).date()
        start=datetime.combine(day,time.min,tzinfo=tz).isoformat()
        cut=now.isoformat()
        opened=limited(db.execute("SELECT asset_class,currency,opened_at FROM paper_positions WHERE source='PRODUCTION_PAPER' AND julianday(opened_at)>=julianday(?) AND julianday(opened_at)<=julianday(?) LIMIT 5001",(start,cut)),5000)
        closed=limited(db.execute("SELECT asset_class,currency,closed_at,net_pnl,entry_cost,exit_cost,close_reason FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='CLOSED' AND julianday(closed_at)>=julianday(?) AND julianday(closed_at)<=julianday(?) LIMIT 5001",(start,cut)),5000)
        groups=defaultdict(lambda:{"opens":0,"closes":0,"wins":0,"net":Decimal(0),"fees":Decimal(0)})
        causes=Counter()
        for family,cur,opened_at in opened:
            assert datetime.fromisoformat(opened_at).astimezone(tz).date()==day and datetime.fromisoformat(opened_at)<=now
            groups[tag(family),tag(cur)]["opens"]+=1
        for family,cur,ended,net,entry_fee,exit_fee,reason in closed:
            assert datetime.fromisoformat(ended).astimezone(tz).date()==day and datetime.fromisoformat(ended)<=now
            net=Decimal(num(net))
            g=groups[tag(family),tag(cur)]
            g["closes"]+=1;g["wins"]+=int(net>0);g["net"]+=net;g["fees"]+=Decimal(num(entry_fee))+Decimal(num(exit_fee))
            causes[tag(reason)]+=1
        return {"status":"OBSERVED","session_art":day.isoformat(),"spot_ledger_only":True,
                "opens":len(opened),"closes":len(closed),"close_causes":dict(causes),
                "by_family_currency":[{"family":k[0],"currency":k[1],**{f:str(v) if isinstance(v,Decimal) else v for f,v in g.items()}} for k,g in sorted(groups.items())]}
    deadline=clock.monotonic()+1
    assert db.total_changes==0 and db.in_transaction and tuple(db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone())==("PRODUCTION_PAPER",0)
    print(json.dumps(out,allow_nan=False,separators=(",",":")))
'''
def host():
    """This function runs streamed under rootless host identity; no host write."""
    import os, pwd, sys
    from datetime import datetime,timezone
    from zoneinfo import ZoneInfo
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    u=pwd.getpwuid(os.getuid())
    if u.pw_name!="porotaadmin" or os.getuid()!=os.geteuid():
        raise ValueError("ROOTLESS_IDENTITY_UNVERIFIED")
    source=Path(u.pw_dir)/".local/state/porota-rc6/releases"/SOURCE/"source"
    if not source.is_dir() or any(p.is_symlink() for p in (source,*source.parents)):
        raise ValueError("INSTALLED_SOURCE_UNVERIFIED")
    sys.path.insert(0,str(source))
    from scripts.porota_rootless_host import DB_RELATIVE,Identity,database_snapshot,read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock,verified_host
    user=Identity.current()
    with scheduler_lock(user):
        state,_=read_release_state(user)
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED")
        assert state["attempt"]==ATTEMPT and state["roles"]==EXPECTED_ROLES
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    result=manager.docker.command_result("container","exec",state["roles"]["observer"],"python","-B","-c",OBSERVER,SOURCE,TREE,INSTALLED,MODE,timeout=28)
    if result.returncode: raise ValueError("OBSERVER_READ_UNVERIFIED")
    output=json.loads(result.stdout)
    assert output["source_sha"]==SOURCE and output["source_tree"]==TREE and output["real_orders_sent"]==0 and output["query_only"] is True and output["phase"]==MODE
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
    output.update(status="OBSERVED",deployment_sha=PRODUCT,image_id=IMAGE,attempt=ATTEMPT,host_mutations=0,provider_requests=0,read_only=True,roles=roles,physical_scope_only=True,integral_audit="BLOQUEADO")
    return output

def compare_baseline(result,expected=BASELINE,phase="postdeploy"):
    if result.get("status")!="OBSERVED" or result.get("real_orders_sent")!=0:return False
    days=result.get("days",[])
    if len(days)!=3 or set(d.get("session_date_art") for d in days)!=set(expected):return False
    checks=[]
    for d in days:
        key=d["session_date_art"];data=d["ledger"]
        same=data.get("status")=="OBSERVED" and data.get("census")==expected[key]
        d["baseline_match"]=same
        checks.append(same and all(d.get(k,{}).get("status")=="OBSERVED" for k in ("causal_buy_gate","family_scanner_rca","independent_family_rca")))
    result["baseline"]={"run_id":BASELINE_RUN,"artifact_id":BASELINE_ARTIFACT,"zip_sha256":BASELINE_ZIP_SHA256,
         "expected":expected,"all_ledger_days_match":all(d["baseline_match"] for d in days),"scope":"UNCHANGED_HISTORICAL_LEDGER_NOT_NEW_HISTORICAL_TRADES"}
    expected_cap_status="OBSERVED" if phase=="postdeploy" else "NOT_REQUESTED_BASELINE_DIAGNOSTIC"
    return all(checks) and result.get("phase")==phase and result.get("installed_cap_guard",{}).get("status")==expected_cap_status and result.get("fci_current_accounting",{}).get("status")=="OBSERVED"

def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("baseline_diagnostic","postdeploy"),required=True)
    for field in ("deployment-sha","source-sha","source-tree","image-id","attempt"):
        parser.add_argument("--"+field,required=True)
    args=parser.parse_args()
    source_root=Path("installed-code").resolve()
    sys.path.insert(0,str(source_root))
    from scripts.porota_actions_host import connection,ssh_run
    receipt=json.loads(args.receipt.read_bytes())
    expected={k:getattr(args,k) for k in ("deployment_sha","source_sha","source_tree","image_id","attempt")}
    assert all(re.fullmatch("[a-f0-9]{40}",expected[k]) for k in ("deployment_sha","source_sha","source_tree"))
    assert re.fullmatch("sha256:[a-f0-9]{64}",expected["image_id"]) and re.fullmatch("[0-9]+-[0-9]+",expected["attempt"])
    physical=receipt["deployment_phases"]["physical_installation"]
    installed=datetime.fromisoformat(physical["containers_started_at"]).astimezone(timezone.utc).isoformat()
    assert physical["state"]=="DESPLEGADO" and receipt["health"]["orders_guard"]=="BLOCKED"
    assert receipt["state"]=="BLOQUEADO" and receipt["phase"]=="COMPLETE" and receipt["deployment_phases"]["initial_health"]["state"]=="VALIDADO_RUNTIME" and receipt["deployment_phases"]["integral_audit"]["state"]=="BLOQUEADO" and receipt["deployment_phases"]["integral_audit"]["reason"]=="HOST_PROCEDURE_INCOMPLETE"
    assert receipt["health"]["dashboard"]=="healthy" and receipt["health"]["observer"]=="running" and receipt["cleanup"]["state"]=="COMPLETE"
    assert set(receipt["roles"])=={"observer","dashboard","shadow"} and all(re.fullmatch("[0-9a-f]{64}",v) for v in receipt["roles"].values())
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\nEXPECTED_ROLES={receipt['roles']!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=52)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1 and result.get("active_exit_deadlines",{}).get("status")=="OBSERVED" and result.get("deployment_exposure",{}).get("status")=="OBSERVED" and result.get("operator_pause",{}).get("status")=="OBSERVED" and result.get("observer_health",{}).get("status")=="OBSERVED" and result.get("active_exit_clock",{}).get("status")=="OBSERVED" and result.get("roles",{}).get("dashboard",{}).get("health")=="healthy"
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("PHYSICAL_ONLY_READ_ONLY",result.get("status"),"PHYSICAL_WITNESS",matches,"integral_audit_remains_BLOCKED","real_orders_sent",result.get("real_orders_sent"))
    for d in result.get("days",[]):print("DAY",d["session_date_art"],"baseline_match",d.get("baseline_match"),"causal",d.get("causal_buy_gate",{}).get("status"))
    latest=result.get("caucion_latest_per_tenor",{}).get("status")
    print("CAUCION_LATEST_CACHE",latest)
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())


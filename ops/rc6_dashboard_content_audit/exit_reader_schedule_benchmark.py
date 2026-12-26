"""Offhost deterministic EXIT scheduling proof from exact packaged function body.

No provider/module loading, database, sockets, child processes, real clock sleeps
or daemon. Phase, dependency factories and receipt IO are explicit test seams.
The virtual phase schedule makes invocation counts comparable and exact; Python
RSS and provider/SQLite latency are intentionally NOT inferred.
"""
import argparse
import ast
import builtins
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha1, sha256
import json
from pathlib import Path
from types import SimpleNamespace
import weakref


def _literal_exit_cadence(app_root):
    rp=Path(app_root)/"rc6_dynamic_universe/promotion.py"
    gp=Path(app_root)/"rc6_iol_market_gateway.py"
    tree=ast.parse(rp.read_bytes(),filename=str(rp))
    policy=[n.value for n in tree.body if isinstance(n,ast.Assign)
            and any(isinstance(t,ast.Name) and t.id=="DEFAULT_POLICY" for t in n.targets)]
    if len(policy)!=1 or not isinstance(policy[0],ast.Dict):
        raise ValueError("EXIT_AUDIT_POLICY_LITERAL_MISSING")
    budget=[v for k,v in zip(policy[0].keys,policy[0].values)
            if isinstance(k,ast.Constant) and k.value=="budget"]
    if len(budget)!=1 or not isinstance(budget[0],ast.Dict):
        raise ValueError("EXIT_AUDIT_BUDGET_LITERAL_MISSING")
    values=[v for k,v in zip(budget[0].keys,budget[0].values)
            if isinstance(k,ast.Constant) and k.value=="critical_book_seconds"]
    if len(values)!=1 or not isinstance(values[0],ast.Constant) or type(values[0].value) is not int:
        raise ValueError("EXIT_AUDIT_CADENCE_LITERAL_MISSING")
    cadence=values[0].value
    if not 1<=cadence<=60:
        raise ValueError("EXIT_AUDIT_CADENCE_OUT_OF_SCOPE")
    ast_gateway=ast.parse(gp.read_bytes(),filename=str(gp))
    declared=[ast.unparse(n.value) for n in ast_gateway.body if isinstance(n,ast.Assign)
              and any(isinstance(t,ast.Name) and t.id=="EXIT_POLL_SECONDS" for t in n.targets)]
    if declared != ["DEFAULT_POLICY['budget']['critical_book_seconds']"]:
        raise ValueError("EXIT_AUDIT_CADENCE_AUTHORITY_CHANGED")
    return cadence


def audit_exit_reader_source(app_root):
    app_root=Path(app_root)
    raw=(app_root/"bv_paper_runtime.py").read_bytes()
    source_ast=ast.parse(raw,filename="bv_paper_runtime.py")
    funcs=[n for n in source_ast.body if isinstance(n,ast.FunctionDef) and n.name=="run_reader"]
    if len(funcs)!=1:
        raise ValueError("EXIT_AUDIT_FUNCTION_SCOPE")
    fn=funcs[0]
    modern={a.arg for a in fn.args.kwonlyargs}=={"phase_fn","store_factory"}
    if not modern and (fn.args.kwonlyargs or [a.arg for a in fn.args.args]!=["store","stop"]):
        raise ValueError("EXIT_AUDIT_UNSUPPORTED_CALL_SIGNATURE")
    cadence=_literal_exit_cadence(app_root)
    # A two-open sequence proves no accidental suppression of read rounds after
    # an idle transition. All phase boundaries align with both test cadences.
    phases=[("CLOSED",3600),("PREOPEN",900),("OPEN",60),
            ("CLOSED",3600),("PREOPEN",900),("OPEN",60),("CLOSED",3600)]
    boundaries=[]
    total=0
    for name,duration in phases:
        boundaries.append((total,total+duration,name))
        total+=duration
    tick=0.0

    def phase():
        return next((p for start,end,p in boundaries if start<=tick<end),"STOPPED")

    def cycle():
        return next((i for i,(start,end,p) in enumerate(boundaries) if start<=tick<end),-1)

    writes=Counter()
    waits=Counter()
    reads=Counter()
    poll_seconds=defaultdict(set)
    windows=defaultdict(Counter)
    imports=defaultdict(set)
    refs=defaultdict(list)
    actions=Counter()
    live=defaultdict(dict)
    readers=[]
    all_reads=[]

    def mark(event):
        actions[event]+=1
        windows[cycle()][event]+=1

    def sample_live():
        # Count mere reachability of seam-created instances, not bytes/RSS.
        for name,objects in refs.items():
            n=sum(x() is not None for x in objects)
            live[cycle()][name]=max(n,live[cycle()].get(name,0))
        active=sum(not obj.closed for obj in readers if obj is not None)
        live[cycle()]["gateway_attached"]=max(active,live[cycle()].get("gateway_attached",0))

    class Object:
        pass

    class Store:
        path="/synthetic-only/no-actual-db"
        def event(self,*args,**kwargs):
            mark("local_event")

    def tracked(name,obj):
        refs[name].append(weakref.ref(obj))
        mark(name+"_created")
        return obj

    class Reader:
        closed=False
        def close(self):
            if self.closed:
                raise AssertionError("EXIT_AUDIT_DOUBLE_CLOSE")
            self.closed=True
            mark("gateway_close")

    class Stop:
        def is_set(self):
            return tick>=total
        def wait(self,value):
            nonlocal tick
            if not isinstance(value,(int,float)) or value<=0:
                raise AssertionError("EXIT_AUDIT_INVALID_WAIT")
            sample_live()
            waits[phase()]+=1
            poll_seconds[phase()].add(value)
            tick+=value
            if sum(waits.values())>10000:
                raise AssertionError("EXIT_AUDIT_UNBOUNDED_LOOP")
            return self.is_set()

    def status(store,state,detail=""):
        writes[state]+=1
        mark("status_write")
        if state=="WAITING_MARKET" and phase()=="OPEN":
            raise AssertionError("EXIT_AUDIT_OPEN_STATUS_MISMATCH")
        return True

    def open_reader(path,consumer):
        if phase()!="OPEN" or consumer!="exit_reader":
            raise AssertionError("EXIT_AUDIT_WRONG_GATEWAY_ATTACH")
        r=Reader()
        readers.append(r)  # synthetic test recorder; reader.close state matters
        mark("gateway_connect")
        return r

    def collect(reader,store,policy,at,stop,**kwargs):
        if phase()!="OPEN" or reader.closed or kwargs.get("deadline_seconds")!=cadence:
            raise AssertionError("EXIT_AUDIT_WRONG_ROUND")
        if kwargs.get("sale_witness") is None or policy is None:
            raise AssertionError("EXIT_AUDIT_REQUIRED_DEPENDENCY_MISSING")
        reads[cycle()]+=1
        all_reads.append(tick)
        mark("exit_round")
        return "READY","SYNTHETIC_ROUND_NO_BOOKS",0

    def factory():
        if phase()!="OPEN":
            raise AssertionError("EXIT_AUDIT_STORE_CONSTRUCTED_WHILE_IDLE")
        return tracked("store",Store())

    def forbid(*args,**kwargs):
        raise AssertionError("EXIT_AUDIT_UNEXPECTED_DEPENDENCY_CALL")

    def witness(store):
        return tracked("witness",Object())

    class StatusUnavailable(Exception):
        pass

    modules={
       "bd_ppi_readonly_guard": SimpleNamespace(session_invalid=lambda exc:False),
       "bf_production_paper_observer": SimpleNamespace(_market_phase=phase,_support_schema=forbid),
       "rc6_iol_market_gateway": SimpleNamespace(
          EXIT_POLL_SECONDS=cadence, IOLExitStatusUnavailable=StatusUnavailable,
          connect_iol_gateway_reader=open_reader, iol_gateway_reader_needs_reattach=lambda exc:False,
          iol_primary_enabled=lambda:True),
       "rc6_ppi_gateway_reader_adapter": SimpleNamespace(
          connect_paper_gateway_reader=forbid,gateway_reader_needs_reattach=lambda exc:False),
       "rc6_dynamic_universe.promotion": SimpleNamespace(DEFAULT_POLICY={"budget":{"critical_book_seconds":cadence}}),
       "rc6_fixed_income_sale_witness": SimpleNamespace(exit_reader_witness_from_environment=witness),
    }

    def seam_import(name,globals=None,locals=None,fromlist=(),level=0):
        if level or name not in modules or not fromlist:
            raise AssertionError("EXIT_AUDIT_UNREVIEWED_IMPORT:"+name)
        imports[cycle()].add(name)
        return modules[name]

    def role(name):
        if name!="PaperSessionPolicy":
            raise AssertionError("EXIT_AUDIT_UNREVIEWED_ROLE:"+name)
        return lambda:tracked("policy",Object())

    namespace={
       "__builtins__":dict(vars(builtins),__import__=seam_import),
       "os":SimpleNamespace(getenv=lambda *a:"1"),
       "time":SimpleNamespace(monotonic=lambda:tick),
       "_startup_iol_enabled":lambda:True, "_exit_reader_market_phase":phase,
       "_reader_status_write":status,"_role_component":role,
       "_release_quiet_heap":lambda:mark("release_quiet_heap"),
       "_collect_iol_exit_round":collect,"_iol_auth_invalid":lambda exc:False,
       "now_iso":lambda:(datetime(2026,12,28,12,tzinfo=timezone.utc)+timedelta(seconds=tick)).isoformat(),
       "sqlite3":SimpleNamespace(OperationalError=type("OperationalError",(Exception,),{})),
       "_best_effort_runtime_event":forbid,"LOG":SimpleNamespace(warning=forbid),
    }
    # This is the unmodified function AST from the package, not a copied loop.
    # All referenced helpers are reviewed explicit virtual IO seams above.
    exec(compile(ast.Module(body=[fn],type_ignores=[]),"<exact packaged run_reader>","exec"),namespace)
    store=SimpleNamespace(path=Store.path) if modern else tracked("store",Store())
    kwargs={"phase_fn":phase,"store_factory":factory} if modern else {}
    namespace["run_reader"](store,Stop(),**kwargs)

    per_phase=[]
    for index,(start,end,name) in enumerate(boundaries):
        expected_rounds=(end-start)//cadence if name=="OPEN" else 0
        if reads[index]!=expected_rounds:
            raise AssertionError("EXIT_AUDIT_OPEN_ROUND_PARITY:"+str(index))
        per_phase.append({
            "phase":name,"virtual_seconds":end-start,
            "observed":dict(windows[index]),
            "imports_attempted":sorted(imports[index]),
            "max_live_seam_objects":live[index],
            "exit_rounds":reads[index],
        })
    if any(not obj.closed for obj in readers):
        raise AssertionError("EXIT_AUDIT_FINAL_READER_NOT_CLOSED")
    if modern:
        for index,window in enumerate(per_phase):
            if window["phase"]!="OPEN":
                if window["observed"].get("status_write",0)!=1:
                    raise AssertionError("EXIT_AUDIT_IDLE_HEARTBEAT_AMPLIFICATION")
                if any(window["max_live_seam_objects"].get(name,0)
                       for name in ("store","policy","witness","gateway_attached")):
                    raise AssertionError("EXIT_AUDIT_IDLE_OBJECT_RETENTION")
        if actions["gateway_connect"]!=2 or actions["release_quiet_heap"]!=2:
            raise AssertionError("EXIT_AUDIT_TRANSITION_RELEASE_OR_REATTACH")
    return {
       "schema":"porota.exit-reader-schedule-benchmark.v1",
       "status":"PASS",
       "source_git_blob":sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest(),
       "source_sha256":sha256(raw).hexdigest(),
       "scope":"EXACT_PACKAGED_RUN_READER_AST_WITH_REVIEWED_VIRTUAL_IO_PHASE_AND_FACTORIES",
       "phase_source":"SYNTHETIC_DETERMINISTIC_NO_CALENDAR_AUTHORITY",
       "status_write_scope":"CALL_COUNT_NOT_ACTUAL_SQLITE_WRITES_OR_PID_LIVE_PROOF",
       "residency_scope":"SEAM_OBJECT_REACHABILITY_AND_CONNECTION_STATE_NOT_PROCESS_RSS",
       "do_not_infer":["actual RSS or PSS","actual heap released bytes","SQLite locking or disk IO",
                       "actual market time","gateway latency","real EXIT readiness"],
       "deferred_idle_store_supported":modern,
       "virtual_seconds":total,"source_exit_poll_seconds":cadence,
       "wait_calls_by_phase":dict(waits),
       "wait_seconds_by_phase":{k:sorted(v) for k,v in poll_seconds.items()},
       "status_write_calls":dict(writes),
       "action_counts":dict(actions),
       "open_rounds_total":len(all_reads),
       "per_phase":per_phase,
       "provider_wire_calls":0,"real_orders_sent":0,
    }


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--app-root",required=True)
    args=parser.parse_args()
    print(json.dumps(audit_exit_reader_source(args.app_root),sort_keys=True))

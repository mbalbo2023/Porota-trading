"""Exact-installed READ_ONLY observer writer timing journal follow-up.

Read the rootless observer container only, with bounded Docker log tail/time/
bytes, no raw log export, no provider traffic, no workload or DB mutation.
"""
from datetime import datetime, timezone, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from collections import defaultdict
import argparse
import json
import math
import re

ROOT = Path("/opt/porota-trading")
ART = ZoneInfo("America/Argentina/Buenos_Aires")
STAGES = frozenset(("EQUITY_MARK", "DAILY_RISK", "PORTFOLIO_CAPACITY_PREVIEW", "SPOT_BUY_LOCKED"))
EVENT = "PAPER_SQLITE_WRITER_SCOPE_SLOW_V1"
FIELDS = frozenset(("event", "stage", "begin_utc", "acquired_utc", "scope_end_utc",
                    "begin_wait_us", "post_acquire_scope_us", "scope_returned"))
THRESHOLD_US = 500_000
TAIL = 2000
WINDOW_SECONDS = 900
MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 15
MAX_SCOPE_US = 3600 * 1_000_000
MAX_ROW_BYTES = 2048
MAX_TIMELINE = 40
UTC_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})\Z")


class ReadHold(ValueError):
    pass


def stamp(raw):
    if not isinstance(raw, str) or not UTC_PATTERN.fullmatch(raw):
        raise ValueError("CLOCK_INVALID")
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)


def stat_us(values):
    if not values:
        return {"n": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}
    values = sorted(values)
    def pct(q):
        return round(values[max(0, math.ceil(len(values) * q) - 1)] / 1000, 3)
    return {"n": len(values), "p50_ms": pct(.50), "p95_ms": pct(.95),
            "max_ms": round(values[-1] / 1000, 3)}


def clock_bounds(env):
    # Directly matches the exact deployed scanner _market_phase defaults.
    defaults = {"MARKET_OPEN_HOUR": "10", "MARKET_OPEN_MINUTE": "30",
                "MARKET_CLOSE_HOUR": "17", "MARKET_CLOSE_MINUTE": "0",
                "PAPER_PREOPEN_MINUTES": "15"}
    seen = set()
    for line in env:
        if not isinstance(line, str):
            raise ReadHold("SESSION_CONFIG_UNVERIFIED")
        name, sep, value = line.partition("=")
        if sep and name in defaults:
            if name in seen:
                raise ReadHold("SESSION_CONFIG_UNVERIFIED")
            defaults[name] = value
            seen.add(name)
    if any(not re.fullmatch(r"[0-9]{1,3}", v) for v in defaults.values()):
        raise ReadHold("SESSION_CONFIG_UNVERIFIED")
    oh, om, ch, cm, pre = map(int, defaults.values())
    opening, closing = oh * 60 + om, ch * 60 + cm
    pre = max(5, pre)
    if not (0 <= oh <= 23 and 0 <= ch <= 23 and 0 <= om <= 59 and 0 <= cm <= 59
            and 0 <= opening-pre < opening < closing <= 1440):
        raise ReadHold("SESSION_CONFIG_UNVERIFIED")
    return opening, closing, pre


def phase_of(value, config, business_day, audited_years):
    local = value.astimezone(ART)
    if local.year not in audited_years:
        return "NO_VERIFICADO"
    if not business_day(local.date()):
        return "CLOSED"
    minute = local.hour * 60 + local.minute
    opening, closing, pre = config
    if opening-pre <= minute < opening:
        return "PREOPEN"
    return "OPEN" if opening <= minute < closing else "CLOSED"


def validate_line(raw, installed, start, end):
    """None for non-events; closed typed invalid reasons for marker events."""
    # Never parse or return unrelated payloads, and never retain malformed text.
    if EVENT.encode() not in raw:
        return None
    if len(raw) > MAX_ROW_BYTES:
        raise ReadHold("EVENT_ROW_BOUND")
    try:
        recorded_raw, encoded = raw.split(b" ", 1)
        recorded = stamp(recorded_raw.decode("ascii"))
        def unique(pairs):
            result = {}
            for k, v in pairs:
                if k in result:
                    raise ValueError("JSON_DUPLICATE")
                result[k] = v
            return result
        row = json.loads(encoded, object_pairs_hook=unique)
    except (ValueError, UnicodeError, RecursionError):
        raise ReadHold("EVENT_FORMAT_INVALID")
    if not isinstance(row, dict) or row.keys() != FIELDS or row["event"] != EVENT or not isinstance(row["stage"], str) or row["stage"] not in STAGES:
        raise ReadHold("EVENT_SCHEMA_INVALID")
    if type(row["scope_returned"]) is not bool:
        raise ReadHold("EVENT_SCHEMA_INVALID")
    waiting, held = row["begin_wait_us"], row["post_acquire_scope_us"]
    if type(waiting) is not int or not (0 <= waiting <= MAX_SCOPE_US):
        raise ReadHold("EVENT_DURATION_INVALID")
    if held is not None and (type(held) is not int or not 0 <= held <= MAX_SCOPE_US):
        raise ReadHold("EVENT_DURATION_INVALID")
    if max(waiting, held or 0) < THRESHOLD_US:
        raise ReadHold("EVENT_THRESHOLD_INVALID")
    try:
        began = stamp(row["begin_utc"])
        finished = stamp(row["scope_end_utc"])
        acquired = stamp(row["acquired_utc"]) if row["acquired_utc"] is not None else None
    except ValueError:
        raise ReadHold("EVENT_CLOCK_INVALID")
    if (acquired is None) != (held is None) or (acquired is None and row["scope_returned"]):
        raise ReadHold("EVENT_ACQUISITION_INVALID")
    if (not began <= finished <= recorded + timedelta(seconds=1)
            or acquired is not None and not began <= acquired <= finished):
        raise ReadHold("EVENT_CLOCK_INVALID")
    if not start <= recorded <= end:
        raise ReadHold("EVENT_LOG_WINDOW_INVALID")
    if began < installed:
        # Receipt emitted during installation/restart before the pinned cut.
        raise ReadHold("EVENT_PREINSTALL_SCOPE")
    # Scope may start before the requested recent log slice; record that
    # bounded event rather than misreport its timing window.
    return {"stage": row["stage"], "begin_utc": began.isoformat(),
            "acquired_utc": acquired.isoformat() if acquired is not None else None,
            "scope_end_utc": finished.isoformat(), "log_utc": recorded.isoformat(),
            "begin_wait_us": waiting, "post_acquire_scope_us": held,
            "scope_returned": row["scope_returned"]}


def aggregate(raw, installed, start, end, config, business_day, audited_years):
    if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
        raise ReadHold("LOG_BYTE_BOUND")
    lines = raw.splitlines()
    if len(lines) > TAIL:
        raise ReadHold("LOG_LINE_BOUND")
    groups = defaultdict(list)
    bad = defaultdict(int)
    receipts = []
    for line in lines:
        try:
            item = validate_line(line, installed, start, end)
        except ReadHold as exc:
            bad[exc.args[0]] += 1
            continue
        if item is None:
            continue
        # OPEN/CLOSED is a configured calendar-clock phase, not admission GO.
        a = phase_of(stamp(item["begin_utc"]), config, business_day, audited_years)
        b = phase_of(stamp(item["scope_end_utc"]), config, business_day, audited_years)
        item["calendar_phase"] = a if a == b else "CROSS_PHASE"
        if "NO_VERIFICADO" in (a, b):
            item["calendar_phase"] = "NO_VERIFICADO"
        groups[(item["stage"], item["calendar_phase"])].append(item)
        receipts.append(item)
    summary = []
    for (stage, phase), rows in sorted(groups.items()):
        waits = [r["begin_wait_us"] for r in rows]
        held = [r["post_acquire_scope_us"] for r in rows if r["post_acquire_scope_us"] is not None]
        summary.append({
            "stage": stage, "calendar_phase": phase, "slow_scope_receipts": len(rows),
            "acquired_count": len(held), "not_acquired_count": len(rows)-len(held),
            "returned_count": sum(r["scope_returned"] for r in rows),
            "slow_begin_count": sum(v >= THRESHOLD_US for v in waits),
            "slow_post_acquire_count": sum(v >= THRESHOLD_US for v in held),
            "both_slow_count": sum(r["begin_wait_us"] >= THRESHOLD_US
                                   and (r["post_acquire_scope_us"] or 0) >= THRESHOLD_US for r in rows),
            "begin_wait": stat_us(waits), "post_acquire_scope": stat_us(held),
            "first_scope_begin_utc": min(r["begin_utc"] for r in rows),
            "last_scope_end_utc": max(r["scope_end_utc"] for r in rows)})
    receipts.sort(key=lambda r: r["log_utc"])
    return {
        "status": "OBSERVED" if receipts and not bad else "NO_VERIFICADO",
        "reason": "VALID_SLOW_SCOPE_RECEIPTS" if receipts and not bad else
                  "REJECTED_MARKER_RECEIPTS" if bad else "NO_SLOW_RECEIPTS_IN_BOUNDED_LOG_SLICE",
        "tail_limit_lines": TAIL, "tail_may_be_capped": len(lines) >= TAIL,
        "window_limited_since_installation": start > installed,
        "valid_slow_receipts": len(receipts), "rejected_marker_receipts": sum(bad.values()),
        "rejection_counts": dict(sorted(bad.items())), "summary": summary,
        "timeline": receipts[-MAX_TIMELINE:], "timeline_omitted": max(0, len(receipts)-MAX_TIMELINE),
        "limitation": ("Only scopes with acquire or post-acquire >=500ms are logged. "
                       "Post-acquire scope through SQLite context exit is an upper bound after early release; "
                       "absence, truncation and historic log retention are not proof of no contention. "
                       "Calendar phase is not admission GO; role is the verified observer container, not individual process.")
    }


def read_docker_log(user, container_id, start, end):
    import os
    import selectors
    import subprocess
    import time
    if not isinstance(container_id, str) or not re.fullmatch(r"[0-9a-f]{64}", container_id):
        raise ReadHold("CONTAINER_ID_UNVERIFIED")
    # The repository's Docker.command_result discards stderr, where the
    # writer receipt lives. Use the same pinned rootless socket/env, merged
    # pipes and a hard byte/read/deadline bound; do not return CLI output on failure.
    command = ("/usr/bin/docker", "--host", f"unix://{user.socket}", "container", "logs",
               "--timestamps", "--since", start.isoformat(), "--until", end.isoformat(),
               "--tail", str(TAIL), container_id)
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, env=user.environment(), cwd="/")
    except OSError:
        raise ReadHold("LOG_COMMAND_UNAVAILABLE")
    deadline = time.monotonic() + TIMEOUT_SECONDS
    data = bytearray()
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ)
            while True:
                left = deadline-time.monotonic()
                if left <= 0 or not sel.select(left):
                    raise ReadHold("LOG_COMMAND_TIMEOUT")
                chunk = os.read(proc.stdout.fileno(), min(65536, MAX_BYTES+1-len(data)))
                if not chunk:
                    break
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise ReadHold("LOG_BYTE_BOUND")
        try:
            code = proc.wait(timeout=max(.001, deadline-time.monotonic()))
        except subprocess.TimeoutExpired:
            raise ReadHold("LOG_COMMAND_TIMEOUT")
        if code:
            raise ReadHold("LOG_COMMAND_FAILED")
        return bytes(data)
    except OSError:
        raise ReadHold("LOG_IO_FAILED")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=2)
        proc.stdout.close()


OBSERVER = """
import os,sqlite3,sys,json
from cg_paper_workspace import database_path
assert (os.getenv("POROTA_BUILD_SHA"),os.getenv("POROTA_CANDIDATE_TREE_SHA"))==tuple(sys.argv[1:3])
assert os.getenv("EXECUTION_MODE")=="SIMULATION" and os.getenv("REAL_ORDER_CAPABILITY")=="BLOCKED"
with sqlite3.connect(database_path().as_uri()+"?mode=ro",uri=True,timeout=.15) as db:
 db.execute("PRAGMA query_only=ON")
 db.execute("BEGIN")
 assert db.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()==("PRODUCTION_PAPER",0)
 assert db.total_changes==0 and db.execute("PRAGMA query_only").fetchone()==(1,)
print(json.dumps({"query_only":True,"real_orders_sent":0}))
"""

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
        assert (state["deployment_sha"],state["source_sha"],state["source_tree"],state["image_id"],state["health"]["orders_guard"],state["attempt"]) == (PRODUCT,SOURCE,TREE,IMAGE,"BLOCKED",ATTEMPT)
        assert (state["operating_mode"],state["execution_mode"],state["shadow_isolated"],state["real_orders_sent"])==("PRODUCTION_PAPER","SIMULATION",True,0)
    manager,verified,_=verified_host(ROOT,user)
    assert state==verified
    roles={}
    for role in ("observer","dashboard","shadow"):
        ctr=manager.check_role(state,role)
        assert ctr["State"]["Running"] and ctr["Image"]==IMAGE
        roles[role]={"running":True,"health":ctr["State"].get("Health",{}).get("Status"),"restart_count":ctr.get("RestartCount"),"oom_killed":ctr["State"].get("OOMKilled")}
    # Verify the exact host database identity before sampling. Never open a writable DB.
    dbpath=ROOT/DB_RELATIVE
    assert database_snapshot(dbpath)==state["database"]
    ctr=manager.check_role(state,"observer")
    cid=state["roles"]["observer"]
    started=ctr["State"]["StartedAt"]
    restart=ctr.get("RestartCount")
    assert ctr.get("Id")==cid and type(restart) is int and restart>=0
    installed=stamp(INSTALLED)
    cut=datetime.now(timezone.utc)
    assert installed<=cut and stamp(started)<=cut
    start=max(installed,cut-timedelta(seconds=WINDOW_SECONDS))
    from ak_byma_calendar import ANIOS_AUDITADOS,es_dia_habil_operativo
    config=clock_bounds(ctr["Config"]["Env"])
    try:
        journal=aggregate(read_docker_log(user,cid,start,cut),installed,start,cut,
                          config,es_dia_habil_operativo,ANIOS_AUDITADOS)
    except ReadHold as exc:
        journal={"status":"NO_VERIFICADO","reason":exc.args[0]}
    result=manager.docker.command_result("container","exec",cid,"python","-B","-c",OBSERVER,SOURCE,TREE,timeout=15)
    if result.returncode or len(result.stdout)>1024:raise ValueError("OBSERVER_READ_UNVERIFIED")
    proof=json.loads(result.stdout)
    assert proof=={"query_only":True,"real_orders_sent":0}
    with scheduler_lock(user):
        after,_=read_release_state(user)
        assert after==state and database_snapshot(ROOT/DB_RELATIVE)==state["database"]
        latest=manager.check_role(after,"observer")
        assert latest["State"]["Running"] is True and latest["State"]["StartedAt"]==started and latest.get("RestartCount")==restart
    output={"status":journal["status"],"deployment_sha":PRODUCT,"source_sha":SOURCE,
            "source_tree":TREE,"image_id":IMAGE,"phase":MODE,"new_install_at_utc":installed.isoformat(),
            "window_start_utc":start.isoformat(),"cut_at_utc":cut.isoformat(),
            "calendar_phase_at_cut":phase_of(cut,config,es_dia_habil_operativo,ANIOS_AUDITADOS),
            "host_mutations":0,"provider_requests":0,"read_only":True,"roles":roles,
            "query_only":True,"real_orders_sent":0,"writer_timing":journal,
            "days":[{"session_date_art":cut.astimezone(ART).date().isoformat()}]}
    return output


def main():
    import os,sys
    if not __debug__: raise RuntimeError("ASSERTIONS_DISABLED")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipt",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    parser.add_argument("--phase",choices=("postdeploy",),required=True)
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
    assert all(receipt[k]==v for k,v in expected.items()) and receipt["real_orders_sent"]==0
    assert receipt["operating_mode"]=="PRODUCTION_PAPER" and receipt["execution_mode"]=="SIMULATION" and receipt["shadow_isolated"] is True
    text=Path(__file__).read_text().split("def main():",1)[0]
    for label,key in (("PRODUCT","deployment_sha"),("SOURCE","source_sha"),("TREE","source_tree"),("IMAGE","image_id"),("ATTEMPT","attempt")):
        text+=f"\n{label}={expected[key]!r}\n"
    text+=f"\nINSTALLED={installed!r}\nMODE={args.phase!r}\n"
    text+="\ntry:\n print(json.dumps(host(),allow_nan=False))\nexcept Exception as e:\n print(json.dumps({'status':'NO_VERIFICADO','error':type(e).__name__}))\n"
    result={"status":"NO_VERIFICADO","reason":"REMOTE_OBSERVATION_UNAVAILABLE"}
    try:
        with connection(os.environ) as (ssh,_,_target):
            received=ssh_run(ssh,["/usr/bin/python3","-I","-B","-"],data=text.encode(),timeout=115)
        if not received.returncode and len(received.stdout)<=4*1024*1024:
            result=json.loads(received.stdout)
    except (ValueError,OSError):pass
    matches=result.get("status")=="OBSERVED" and result.get("real_orders_sent")==0 and len(result.get("days",[]))==1
    args.out.write_text(json.dumps(result,allow_nan=False,sort_keys=True,separators=(",",":"))+"\n")
    print("READ_ONLY",result.get("status"),"WRITER_TIMING",result.get("writer_timing",{}).get("reason"),
          "real_orders_sent",result.get("real_orders_sent"))
    return int(not matches)

if __name__=="__main__":
    raise SystemExit(main())

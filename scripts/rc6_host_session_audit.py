"""One-day, read-only RC6 service receipts. Safe to append to the census stdin."""
import json
import os
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import re
import selectors
import stat
import subprocess
from time import monotonic
from zoneinfo import ZoneInfo


_HA_ART = ZoneInfo("America/Argentina/Buenos_Aires")
_HA_UNIT = re.compile(r"(?:porota|rc6)[-_][A-Za-z0-9_@.-]{1,94}\.(?:service|timer)")
_HA_EXTERNAL = re.compile(r"ppi[-_ ]?watch|boca", re.I)
_HA_FIELDS = (
    "Id", "UnitFileState", "LoadState", "ActiveState", "SubState", "FragmentPath",
    "DropInPaths", "ExecStart", "Unit", "TimersCalendar", "TimersMonotonic", "Persistent",
    "AccuracyUSec", "RandomizedDelayUSec", "LastTriggerUSec", "NextElapseUSecRealtime",
    "NextElapseUSecMonotonic", "ExecMainStartTimestamp", "ExecMainExitTimestamp",
    "ExecMainStatus", "Result",
)
_HA_SYSTEMD = {"enabled", "enabled-runtime", "disabled", "static", "masked", "masked-runtime",
    "active", "inactive", "activating", "deactivating", "failed", "not-found", "loaded",
    "dead", "waiting", "running", "start", "exited", "success", "exit-code", "timeout",
    "condition", "generated", "indirect", "alias", "linked", "transient", "signal", "start-limit-hit"}
_HA_SOURCES = {"ef285c1d8f1dcfac76db8822fde3d459c1573916",
    "45503e63871f57e962dfc975a0764c9258ce3e71", "d74c046606fdd9f5b69294788d05851a08492c04",
    "4e13468c58e0b97994018ee4c17b7daceb3391cc"}
_HA_CODES = set(("EXECUTED SKIPPED BLOQUEADO COMPLETE NOT_DUE DEGRADED OK FAILED BLOCKED "
    "EXECUTION_UNVERIFIED NOT_DUE_TTL COLLECTOR_NOT_COMPLETED OUTPUT_NOT_REPUBLISHED OUTPUT_UNVERIFIED "
    "NOT_DUE_LATE_EXACT_CONTRACT NON_TRADING_DAY OUTSIDE_COLLECTOR_WINDOW PAPER_OBSERVE_ONLY "
    "COM19031_EXACT_LATE_T1_OBSERVE_ONLY DEPLOY_IN_PROGRESS REPORT_OUTSIDE_PAPER_WHEEL "
    "SCHEDULER_LAUNCHER_CUSTODY SCHEDULER_JOB_FAILED INMARKET_BASELINE_UNVERIFIED "
    "DOCKER_COMMAND_FAILED DOCKER_COMMAND_UNAVAILABLE UNCLASSIFIED_SCHEDULER_FAILURE "
    "PREOPEN_RED_CHECKS EXIT_ZERO CLASSIFIED_CRITICAL PREOPEN_FAILED "
    "AUTHENTICATED IOL_REST_AUTH_ON_HOLD IOL_GATEWAY_HEALTH_RECEIPT_UNVERIFIED "
    "REFERENCE_GD30_VERIFIED SCHEDULER_RUNTIME_STOPPED").split())
_HA_CHECKS = set(("schema_collected iol_receipts_both_resolutions guarded_current_both_resolutions "
    "cursor_strictly_advanced candle_worker_running candle_heartbeat_fresh candle_tables_quick_check_ok "
    "sqlite_quick_check_ok dirty_due_bars_zero dirty_timestamps_valid").split())
_HA_PHASES = ("before_1030", "spot_1030_1700", "late_1700_1800", "after_1800")
_HA_JOURNAL_IDS = {"7d4958e842da4a758f6c1cdc7b36dcc5": "STARTING",
                    "39f53479d3a045ac8e11786248231fbf": "STARTED",
                    "be02cf6855d2428ba40df7e9d022f03d": "FAILED",
                    "9d1aaa27d60140bd96365438aad20286": "FINISHED",
                    "98e322203f7a4ed290d09fe03c09fe15": "PROCESS_EXIT"}
_HA_EXEC = ("porota-rootless-job", "porota_rootless_jobs.py", "rc6_source_cycle_dispatch.py",
    "rc6_candle_inmarket_evidence.py", "rc6_preopen.py", "rc6_candle_integrity.py",
    "porota_export_scheduler_state_rc6.sh", "porota_publish_runtime_evidence_github_rc6.sh",
    "porota-rc6-candle-inmarket-verify", "rc6_iol_oauth_health.py", "rc6_iol_shadow_collect.py",
    "dockerd-rootless.sh", "porota-rootless-scheduler", "porota-rc6-scheduled-job",
    "porota-rc6-rootless-job", "scheduler-dispatch.py")


def _ha_safe_unit(value):
    return isinstance(value, str) and _HA_UNIT.fullmatch(value) and not _HA_EXTERNAL.search(value)


def _ha_code(value):
    return value if isinstance(value, str) and value in _HA_CODES else "OTHER"


def _ha_time(value):
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            value = datetime.strptime(value, "%a %Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return value.astimezone(timezone.utc).isoformat() if value.utcoffset() is not None else None


def _ha_read(path, limit):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise OSError("FILE_ALIAS")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        metadata = os.fstat(handle.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > limit:
            raise OSError("FILE_INELIGIBLE")
        value = handle.read(limit + 1)
    if len(value) > limit:
        raise OSError("FILE_TOO_LARGE")
    return value.decode("utf-8")


def _ha_command(argv, env, deadline, cap=256000):
    """Classify bounded stderr without exposing messages, arguments or host paths."""
    try:
        if monotonic() >= deadline:
            return None, "", "BUDGET"
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              stdin=subprocess.DEVNULL, env=env) as proc:
            limit = min(deadline, monotonic() + 5)
            raw, diagnostic = bytearray(), bytearray()
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ, "out")
                    selector.register(proc.stderr, selectors.EVENT_READ, "err")
                    while selector.get_map():
                        remaining = limit - monotonic()
                        ready = selector.select(remaining) if remaining>0 else []
                        if not ready:
                            return None, "", "TIMEOUT"
                        for key,_ in ready:
                            chunk = os.read(key.fd, 32768)
                            if not chunk:
                                selector.unregister(key.fd)
                            elif key.data == "out":
                                raw.extend(chunk)
                                if len(raw) > cap:
                                    return None, "", "BYTE_LIMIT"
                            elif len(diagnostic)<8192:
                                diagnostic.extend(chunk[:8192-len(diagnostic)])
                code = proc.wait(timeout=max(0.01, limit - monotonic()))
                message = diagnostic.decode("utf-8","replace").lower()
                error = None if code==0 else "EXIT_NONZERO"
                for needle,label in (("permission denied","PERMISSION_DENIED"),("no crontab for","NO_CRONTAB"),
                        ("no journal files","NO_VISIBLE_JOURNAL"),("failed to parse timestamp","INVALID_TIME"),
                        ("unrecognized option","UNSUPPORTED_OPTION"),("invalid option","UNSUPPORTED_OPTION"),
                        ("no such file","MISSING_RESOURCE")):
                    if needle in message and (code or not raw):
                        error = label
                        break
                return code, raw.decode("utf-8"), error
            finally:
                if proc.poll() is None:
                    proc.kill()
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return None, "", "UNAVAILABLE"


def _ha_props(block):
    p = {}
    for item in block.splitlines():
        field,equals,value = item.partition("=")
        if equals:
            p[field] = p.get(field,"")+" "+value if field in p and field in ("TimersCalendar","TimersMonotonic") else value
    if not _ha_safe_unit(p.get("Id")):
        return None
    summary = {f: p[f] for f in ("ActiveState","LoadState","SubState","UnitFileState","Result")
               if p.get(f) in _HA_SYSTEMD}
    for f in ("LastTriggerUSec","NextElapseUSecRealtime","ExecMainStartTimestamp","ExecMainExitTimestamp"):
        value = _ha_time(p.get(f))
        if value:
            summary[f] = value
    status = p.get("ExecMainStatus", "")
    if status.isdigit() and len(status) <= 3 and "ExecMainExitTimestamp" in summary:
        summary["ExecMainStatus"] = int(status)
    if _ha_safe_unit(p.get("Unit")):
        summary["Unit"] = p["Unit"]
    for f in ("AccuracyUSec", "RandomizedDelayUSec"):
        if re.fullmatch(r"[0-9 .a-zµ]{1,35}", p.get(f, "")):
            summary[f] = p[f]
    if p.get("Persistent") in ("yes", "no"):
        summary["Persistent"] = p["Persistent"]
    for f in ("TimersCalendar","TimersMonotonic"):
        def safe_expr(item):
            # Allow only calendar/time vocabulary after removing the trusted zone.
            item = item.strip()
            scrub = re.sub(r"America/Argentina/Buenos_Aires|UTC|Mon|Tue|Wed|Thu|Fri|Sat|Sun|"
                r"yearly|monthly|weekly|daily|hourly|hour|min|sec|day|[dhmsµ]", "", item)
            return item if len(item) < 128 and re.fullmatch(r"[0-9*,:./~+\-\s]*", scrub) else None
        options = []
        for key, val in re.findall(r"(OnCalendar|On(?:Boot|Startup|Active|UnitActive|UnitInactive)(?:USec|Sec))=([^;}]+)",p.get(f,"")):
            safe = safe_expr(val)
            if safe:
                options.append(key + "=" + safe)
        if options:
            summary[f] = options[:12]
    drops = p.get("DropInPaths","").split()
    summary["dropin_count"] = len(drops)
    fragment = p.get("FragmentPath", "")
    if fragment:
        summary["fragment_scope"] = ("ADMIN" if fragment.startswith("/etc/systemd/") else
            "VENDOR" if fragment.startswith(("/lib/systemd/","/usr/lib/systemd/")) else
            "USER" if "/.config/systemd/user/" in fragment or "/.local/share/systemd/user/" in fragment else
            "MASK" if fragment == "/dev/null" else "OTHER")
    if p.get("ExecStart"):
        summary["exec_classes"] = [v for v in _HA_EXEC if v in p["ExecStart"]] or ["UNCLASSIFIED"]
    return p["Id"], summary


def _ha_units(manager, env, deadline):
    cmd = ["/usr/bin/systemctl","--"+manager,"--no-pager","--no-legend","--plain"]
    units, errors = {}, {}
    for mode in ("list-unit-files","list-units"):
        args = cmd + [mode,"--type=timer,service","--all","porota*","rc6*"]
        rc, out, error = _ha_command(args,env,deadline)
        if error:
            errors[mode] = error
            continue
        for line in out.splitlines():
            fields = line.split()
            if fields and _ha_safe_unit(fields[0]):
                unit = units.setdefault(fields[0], {})
                if mode == "list-unit-files" and len(fields)>1 and fields[1] in _HA_SYSTEMD:
                    unit["file_state"] = fields[1]
                if mode == "list-units":
                    unit["listed_loaded"] = True
    names = sorted(name for name in units if not name.endswith("@.service"))
    if len(names)>128:
        errors["unit_count"] = "LIMIT"
    for start in range(0,min(len(names),128),24):
        chunk = names[start:start+24]
        rc,out,error = _ha_command(cmd+["show","--all","--property="+",".join(_HA_FIELDS),"--",*chunk],env,deadline)
        if error:
            errors["show_"+str(start)] = error
        for block in re.split(r"\n\s*\n",out.strip()):
            result = _ha_props(block)
            if result and result[0] in chunk:
                units[result[0]].update(result[1])
        for name in chunk:
            if "LoadState" not in units[name]:
                units[name]["details"] = "NO_VERIFICADO"
    return {"units":units, "errors":errors}


def _ha_journal(rows, names, start, end):
    output, focused = {}, []
    accepted = set(names)
    unknown_clock, unreadable = 0, 0
    for line in rows:
        try:
            row = json.loads(line)
            if not isinstance(row,dict):
                raise ValueError("NOT_OBJECT")
            stamp = datetime.fromtimestamp(int(row["__REALTIME_TIMESTAMP"])/1000000, timezone.utc)
        except (ValueError, KeyError, TypeError, OSError, OverflowError):
            unknown_clock += 1
            continue
        if not start <= stamp < end:
            continue
        unit = next((v for v in (row.get("USER_UNIT"),row.get("_SYSTEMD_USER_UNIT"),
                      row.get("UNIT"),row.get("_SYSTEMD_UNIT")) if isinstance(v,str) and v in accepted), None)
        # Per-UID journals may omit manager metadata for a service. In a query
        # constrained by exact -u names, accept only the typed RC6 unit field.
        message = row.get("MESSAGE")
        receipt = None
        if isinstance(message,str):
            try:
                receipt = json.loads(message)
            except ValueError:
                pass
        typed = isinstance(receipt,dict) and receipt.get("schema")=="porota.rootless.job.v1"
        claimed = (row.get("USER_UNIT"),row.get("_SYSTEMD_USER_UNIT"),row.get("UNIT"),row.get("_SYSTEMD_UNIT"))
        project_claim = any(isinstance(v,str) and (_HA_UNIT.fullmatch(v) or _HA_EXTERNAL.search(v)) for v in claimed)
        if not unit and not project_claim and typed and _ha_safe_unit(receipt.get("unit")) and receipt["unit"] in accepted:
            unit = receipt["unit"]
        if not unit:
            continue
        local = stamp.astimezone(_HA_ART)
        phase = _HA_PHASES[0] if local.time()<time(10,30) else (_HA_PHASES[1] if local.time()<time(17)
            else _HA_PHASES[2] if local.time()<time(18) else _HA_PHASES[3])
        at = stamp.isoformat()
        item = output.setdefault(unit, {"records":0, "lifecycle":{}, "receipts":{}, "phase_receipts":{},
            "source_cycles":{}, "failure_codes":{}, "first_utc":at, "last_utc":at})
        item["records"] += 1
        item["first_utc"], item["last_utc"] = min(at,item["first_utc"]), max(at,item["last_utc"])
        msg_id = row.get("MESSAGE_ID")
        event = _HA_JOURNAL_IDS.get(msg_id) if isinstance(msg_id,str) else None
        if event:
            item["lifecycle"][event] = item["lifecycle"].get(event,0)+1
        message = row.get("MESSAGE")
        if not isinstance(message,str):
            unreadable += 1
            continue
        if not typed:
            continue
        if receipt.get("unit",unit) != unit:
            continue
        state = _ha_code(receipt.get("state"))
        counts = item["receipts"]
        counts[state] = counts.get(state,0)+1
        counts = item["phase_receipts"].setdefault(phase,{})
        counts[state] = counts.get(state,0)+1
        details = {"at_utc":at,"state":state}
        if isinstance(receipt.get("source_sha"),str) and receipt["source_sha"] in _HA_SOURCES:
            details["source_sha"] = receipt["source_sha"]
        if receipt.get("failure_signature") or receipt.get("reason"):
            reason = _ha_code(receipt.get("failure_signature") or receipt["reason"])
            item["failure_codes"][reason] = item["failure_codes"].get(reason,0)+1
            details["reason"] = reason
        if type(receipt.get("exit_code")) is int and 0<=receipt["exit_code"]<=255:
            details["exit"] = receipt["exit_code"]
        for child in receipt.get("commands",[]) if isinstance(receipt.get("commands"),list) else []:
            if not isinstance(child,dict):
                continue
            cycle = child.get("source_cycle")
            if isinstance(cycle,dict):
                stages = cycle.get("stages") or {}
                if not isinstance(stages, dict):
                    continue
                outcome = {"status":_ha_code(cycle.get("status")), "reason":_ha_code(cycle.get("reason")),
                    "stages":{k:_ha_code(stages[k]) for k in ("iol","public","evidence") if k in stages}}
                counts = item["source_cycles"].setdefault(phase,{})
                key = ",".join([outcome["status"],outcome["reason"]]+[f"{k}={v}" for k,v in outcome["stages"].items()])
                counts[key] = counts.get(key,0)+1
                details["source_cycle"] = outcome
                # The running product discards the child CALLS count. Never default it to zero.
                details["provider_requests"] = None
            if isinstance(child.get("result"),str) and child["result"] in _HA_CODES:
                result = child["result"]
                counts = item.setdefault("command_results",{}).setdefault(phase,{})
                counts[result] = counts.get(result,0)+1
        item["first_receipt"] = min((item.get("first_receipt",details),details),key=lambda x:x["at_utc"])
        item["last_receipt"] = max((item.get("last_receipt",details),details),key=lambda x:x["at_utc"])
        if unit == "porota-iol-shadow-collector-rc6.service" and time(17,11)<=local.time()<time(17,12):
            if len(focused)<12:
                focused.append(details)
    return {"by_unit":output, "iol_1711":focused, "invalid_clock_records":unknown_clock,"messages_unreadable":unreadable}


def _ha_journals(manager, env, units, start, end, deadline):
    groups = {}
    services = sorted(n for n in units if n.endswith(".service") and not n.endswith("@.service"))
    collector = "porota-iol-shadow-collector-rc6.service"
    batches = [[collector]] if collector in services else []
    other = [n for n in services if n!=collector]
    batches.extend(other[i:i+20] for i in range(0,len(other),20))
    lookups = [(str(i),names,start,end) for i,names in enumerate(batches[:8])]
    if manager=="system" and collector in services:
        lo = start+timedelta(hours=17,minutes=10,seconds=50)
        lookups.insert(0,("focused_1711",[collector],lo,lo+timedelta(seconds=40)))
    for key, names, lo, hi in lookups:
        # For system jobs the installed census obtains real receipts from the
        # default journal view. --system excludes the accessible per-UID file.
        cmd = ["/usr/bin/journalctl","--no-pager","--since=@"+str(int(lo.timestamp())),
            "--until=@"+str(int(hi.timestamp())),"--lines=6001","--output=json",
            "--output-fields=MESSAGE,MESSAGE_ID,UNIT,USER_UNIT,_SYSTEMD_UNIT,_SYSTEMD_USER_UNIT"]
        if manager=="user":
            cmd.append("--user")
        for name in names:
            cmd.extend(["--unit" if manager=="system" else "--user-unit",name])
        rc,out,error = _ha_command(cmd,env,deadline,12*1024*1024)
        rows = out.splitlines()
        groups[key] = {"units":names,"view":"DEFAULT" if manager=="system" else "USER",
            "journal_error":error,"truncated":len(rows)>=6001,"lines_read":len(rows),**_ha_journal(rows,names,lo,hi)}
    return groups


def _ha_cron_lines(body, system):
    matches = []
    zone = "HOST_LOCAL"
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or _HA_EXTERNAL.search(stripped):
            continue
        if re.match(r"^CRON_TZ\s*=",stripped):
            value = stripped.split("=",1)[1].strip('"\' ')
            zone = value if value in ("UTC","America/Argentina/Buenos_Aires") else "OTHER_ZONE"
            continue
        if not re.search(r"(?:\bporota(?:[-_/]|\b)|\brc6[-_/])",stripped,re.I) or re.match(r"^[A-Za-z_][A-Za-z0-9_]*\s*=",stripped):
            continue
        fields = stripped.split()
        if fields[0] in ("@reboot","@hourly","@daily","@weekly","@monthly","@yearly","@annually","@midnight"):
            freq = fields[0]
        elif len(fields)>=(7 if system else 6) and all(re.fullmatch(r"(?:[-0-9*/?,]|SUN|MON|TUE|WED|THU|FRI|SAT|JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)+",f,re.I) for f in fields[:5]):
            freq = " ".join(fields[:5])
        else:
            freq = "UNPARSED"
        matches.append({"schedule":freq,"zone":zone,"ordinal":len(matches)+1})
    return matches


def _ha_cron(env,deadline):
    result = {}
    try:
        names = [p for p in sorted(Path("/etc/cron.d").iterdir()) if not _HA_EXTERNAL.search(p.name)]
        result["cron_d_files_seen"] = len(names)
    except OSError:
        names = [];result["cron_d_enumeration"] = "UNAVAILABLE"
    regions = [("/etc/crontab","system_crontab")] + [(str(p),"cron_d_"+str(i)) for i,p in enumerate(names[:64])]
    datasets = {}
    for p,key in regions:
        try:
            datasets[key] = {"matches":_ha_cron_lines(_ha_read(Path(p),65536),True)}
        except (OSError,UnicodeError):
            datasets[key] = {"error":"UNREADABLE_OR_ABSENT"}
    for period in ("hourly","daily","weekly","monthly"):
        try:
            paths = [p for p in sorted(Path("/etc/cron."+period).iterdir()) if not _HA_EXTERNAL.search(p.name) and not p.name.startswith(".")]
            unseen = 0
            matches = []
            for p in paths[:64]:
                try:
                    body = _ha_read(p,65536)
                    if (re.search(r"(?:\bporota(?:[-_/]|\b)|\brc6[-_/])",p.name+"\n"+body,re.I)
                            and not _HA_EXTERNAL.search(p.name+"\n"+body)):
                        matches.append({"ordinal":len(matches)+1,"executable":os.access(p,os.X_OK)})
                except (OSError,UnicodeError):
                    unseen += 1
            datasets["periodic_"+period] = {"files_seen":len(paths),"unreadable":unseen,"matches":matches,"truncated":len(paths)>64}
        except OSError:
            datasets["periodic_"+period] = {"error":"UNREADABLE_OR_ABSENT"}
    rc,out,error = _ha_command(["/usr/bin/crontab","-l"],env,deadline,65536)
    datasets["ssh_user_crontab"] = {"matches":_ha_cron_lines(out,False)} if not error else {"error":error}
    try:
        datasets["root_user_crontab"] = {"matches":_ha_cron_lines(_ha_read(Path("/var/spool/cron/crontabs/root"),65536),False)}
    except PermissionError:
        datasets["root_user_crontab"] = {"error":"PERMISSION_DENIED"}
    except FileNotFoundError:
        datasets["root_user_crontab"] = {"error":"NOT_FOUND"}
    except (OSError,UnicodeError):
        datasets["root_user_crontab"] = {"error":"UNREADABLE"}
    result["sources"] = datasets
    result["other_users"] = "OUTSIDE_AUTHORIZED_ACCOUNT"
    return result


def _ha_candles(root):
    try:
        data = json.loads(_ha_read(root/"data/validation/candle_inmarket_latest.json",65536))
        if not isinstance(data,dict) or not isinstance(data.get("checks"),dict) or data.get("source") not in (
                "porota-rc6-candle-inmarket-iol-evidence","porota-rc6-candle-inmarket-verify"):
            return {"status":"UNRECOGNIZED"}
        error = data.get("collection_error")
        category = error.partition(":")[0] if isinstance(error,str) else None
        return {"observed_at":_ha_time(data.get("observed_at")), "source":data["source"],
            "sample_source":data.get("sample_source") if data.get("sample_source") in ("IOL_REST_TRADE_SAMPLE","PPI_GUARDED_CURRENT") else None,
            "status":data.get("status") if data.get("status") in ("RED","GREEN") else None,
            "checks":{k:v for k,v in data["checks"].items() if k in _HA_CHECKS and type(v) is bool},
            "collection_error_class":category if category in
                ("OperationalError","ValueError","DatabaseError","TypeError","OSError","KeyError") else None,
            "current_cursor":data.get("current_cursor") if type(data.get("current_cursor")) is int else None}
    except (OSError,ValueError):
        return {"status":"UNREADABLE_OR_ABSENT"}


def _ha_market_cache(root):
    # Only the last publication and its predecessor are retained. The payload's
    # assembled universe and vendor rows must never leave the host.
    try:
        data = json.loads(_ha_read(root/"data/market/iol_shadow_latest.json", 12*1024*1024))
        if not isinstance(data,dict) or data.get("source") != "IOL_REST":
            return {"state":"UNKNOWN_SOURCE"}
        telemetry = data.get("telemetry") or {}
        if not isinstance(telemetry,dict):
            return {"state":"MISSING_TELEMETRY"}
        return {"state":"OBSERVED", "refreshed_at":_ha_time(data.get("refreshed_at")),
            "previous_publication_at":_ha_time(data.get("previous_publication_at")),
            "last_batch":{k:telemetry[k] for k in ("batch_symbols","attempted_in_batch","ready_in_batch",
                "unavailable_in_batch","calls_total","calls_429","errors_total") if type(telemetry.get(k)) is int
                and telemetry[k] >= 0}}
    except PermissionError:
        return {"state":"PERMISSION_DENIED"}
    except FileNotFoundError:
        return {"state":"NOT_FOUND"}
    except OSError as error:
        reason = str(error)
        return {"state":reason if reason in ("FILE_ALIAS","FILE_TOO_LARGE","FILE_INELIGIBLE") else "UNREADABLE"}
    except ValueError:
        return {"state":"INVALID_JSON"}


def host_session_audit(identity, root, session):
    """One historical local day. System and invoking user's manager only; no sudo."""
    day = date.fromisoformat(session)
    start = datetime.combine(day,time.min,_HA_ART).astimezone(timezone.utc)
    end = start + timedelta(days=1)
    env = {**identity.environment(),"TZ":"UTC","LC_ALL":"C","SYSTEMD_COLORS":"0","SYSTEMD_PAGER":"cat"}
    deadline = monotonic()+22
    result = {"session":day.isoformat(),"from_utc":start.isoformat(),"through_exclusive_utc":end.isoformat(),
        "observed_at_utc":datetime.now(timezone.utc).isoformat(),"candle_latest":_ha_candles(root),
        "last_market_cache_only":_ha_market_cache(root),
        "source":"installed unit and operator-visible historical journal","provider_requests_generated":0}
    for manager in ("system","user"):
        result[manager] = _ha_units(manager,env,deadline)
    result["cron"] = _ha_cron(env,deadline)
    for manager in ("system","user"):
        section = result[manager]
        section["journal"] = _ha_journals(manager,env,section["units"],start,end,deadline)
    return result

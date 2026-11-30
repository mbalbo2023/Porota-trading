"""Collect one bounded, provider-passive sample of the installed RC6 release."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import subprocess
import sys
from time import monotonic
from zoneinfo import ZoneInfo


SCHEMA = "porota.rc6.shadow.dashboard.readonly.v1"
REQUEST = "porota.rc6.supervision.request.v1"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
ROOT = Path("/opt/porota-trading")
REVISION = re.compile(r"[0-9a-f]{40}")
REQUEST_PATH = re.compile(r"ops/supervision/requests/(\d{4}-\d{2}-\d{2}T\d{2}-\d{2})\.json")
CODE = re.compile(r"[A-Z0-9_]{1,96}")
TAIL = 256
WHEEL_DETAIL = "WHEEL_INTROSPECTION"
FILL_SIDES = {"BUY": "BUY", "SELL": "SELL", "BUY_SIMULATED": "BUY", "SELL_SIMULATED": "SELL"}
CONTRACT_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ +/-]{0,39}")
TIMERS = (
    "porota-preopen-rc6.timer", "porota-fast-functional-health-rc6.timer",
    "porota-iol-shadow-collector-rc6.timer", "porota-rc6-candle-inmarket-verify.timer",
    "porota-market-watch-silence-rc6.timer",
)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def instant(value):
    try:
        at = datetime.fromisoformat(value)
        return at.astimezone(timezone.utc) if at.utcoffset() is not None else None
    except (TypeError, ValueError):
        return None


def clock(value):
    at = instant(value)
    return at.isoformat() if at else None


def code(value):
    return value if isinstance(value, str) and CODE.fullmatch(value) else None


def count(value):
    return value if type(value) is int and value >= 0 else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def payload(value):
    if not isinstance(value, str) or len(value) > 262144:
        return {}
    try:
        return mapping(json.loads(value[value.index("{"):]))
    except ValueError:
        return {}


def read_rows(connection, gaps, field, sql, parameters=()):
    try:
        return connection.execute(sql, parameters).fetchall()
    except sqlite3.Error:
        gaps[field] = "SQLITE_SAMPLE_UNAVAILABLE"
        return []


def scanner_metrics(rows):
    if not rows:
        return {"state": "NO_VERIFICADO", "reason": "SCANNER_RECEIPT_NOT_PUBLISHED"}
    started, finished, raw = rows[0]
    sample = payload(raw)
    cycle = mapping(sample.get("iol_capacity_cycle"))
    coverage = mapping(sample.get("iol_trade_coverage"))
    usage = mapping(sample.get("iol_wire_usage"))
    budget = mapping(sample.get("iol_wire_budget"))
    if cycle.get("provider") != "IOL_REST":
        return {"state": "NO_VERIFICADO", "reason": "IOL_SCANNER_RECEIPT_NOT_PUBLISHED"}
    generation = cycle.get("generation")
    return {
        "state": "OBSERVED", "started_at": clock(started), "finished_at": clock(finished),
        "authenticated": cycle.get("authenticated") is True,
        "subscribed": cycle.get("subscribed") is True,
        "generation": generation if isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation) else None,
        "wire_total": count(cycle.get("wire_attempts")), "wire_429_total": count(cycle.get("rate_limited_attempts")),
        "opening_hold_reason": code(sample.get("opening_hold_reason")),
        "wire_last_minute": count(usage.get("attempts_last_minute")),
        "exit_reserve": {k: v for k, v in budget.items() if "exit" in k.lower() and count(v) is not None},
        "websocket": {k: v for k, v in coverage.items()
                      if re.fullmatch(r"[a-zA-Z0-9_]{1,64}", k) and (count(v) is not None or code(v))},
    }


def scalping_metrics(rows):
    if not rows:
        return {"state": "NO_VERIFICADO", "reason": "SCALPING_HEARTBEAT_NOT_PUBLISHED"}
    state, heartbeat, selected, evaluated, confirmed, candidates, real_orders, detail = rows[0]
    fields = payload(detail)
    return {"state": code(state), "heartbeat_at": clock(heartbeat), "selected": count(selected),
            "successful_reads": count(evaluated), "confirmed": count(confirmed), "candidates": count(candidates),
            "evaluated": len(fields["evaluated"]) if isinstance(fields.get("evaluated"), list) else None,
            "priority_source": code(fields.get("priority_source")), "priority_reason": code(fields.get("priority_reason")),
            "reason": code(fields.get("reason")), "real_orders_sent": count(real_orders)}


def fills_metrics(rows, at, installed, gap):
    counters = Counter()
    for family, side, filled in rows:
        moment = instant(filled)
        side = FILL_SIDES.get(side)
        if (moment and installed <= moment <= at and moment.astimezone(ART).date() == at.astimezone(ART).date()
                and code(family) and side is not None):
            counters[f"{family}/{side}"] += 1
    return {"window": "CURRENT_ART_DAY_AND_INSTALLED_RELEASE", "rows_examined": len(rows),
            "tail_limit": TAIL, "tail_limit_reached": len(rows) == TAIL, "reason": gap,
            "observed_by_family_and_side": dict(counters) if not gap else None}


def exact_contract(parts):
    if (isinstance(parts, (list, tuple)) and len(parts) == 5
            and all(isinstance(part, str) and CONTRACT_PART.fullmatch(part) for part in parts)
            and "UNKNOWN" not in parts):
        return tuple(parts)
    return None


def session_ledger(connection, gaps, at, installed):
    midnight = at.astimezone(ART).replace(hour=0, minute=0, second=0, microsecond=0)
    start = max(midnight, installed)
    bounds = (start.isoformat(), at.isoformat())
    fills = read_rows(connection, gaps, "session_fills", """SELECT p.asset_class,f.side,COUNT(*),MAX(f.filled_at)
        FROM paper_fills f LEFT JOIN paper_positions p ON p.paper_id=f.paper_id
        WHERE f.source='PRODUCTION_PAPER'
          AND julianday(f.filled_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY p.asset_class,f.side""", bounds)
    by_family, unclassified = Counter(), 0
    for family, side, total, _ in fills:
        action = FILL_SIDES.get(side)
        if action and code(family):
            by_family[f"{family}/{action}"] += total
        else:
            unclassified += total
    events = read_rows(connection, gaps, "session_execution_events", """SELECT event_type,COUNT(*)
        FROM paper_events WHERE source='PRODUCTION_PAPER'
          AND event_type IN ('PAPER_FILLED_BUY','PAPER_FILLED_SELL','PAPER_CAUCION_PLACED',
                             'PAPER_CAUCION_MATURED','PAPER_FUTURE_OPEN','PAPER_FUTURE_CLOSE')
          AND julianday(event_at) BETWEEN julianday(?) AND julianday(?)
        GROUP BY event_type""", bounds)
    open_rows = read_rows(connection, gaps, "open_positions", """SELECT asset_class,COUNT(*)
        FROM paper_positions WHERE source='PRODUCTION_PAPER' AND status='OPEN'
        GROUP BY asset_class""")
    return {
        "from": start.isoformat(), "through": at.isoformat(), "paper_source": "PRODUCTION_PAPER",
        "fills_state": "NO_VERIFICADO" if "session_fills" in gaps else "OBSERVED",
        "spot_fills_total": sum(row[2] for row in fills) if "session_fills" not in gaps else None,
        "spot_fills_by_family_and_side": dict(by_family) if "session_fills" not in gaps else None,
        "spot_fills_unclassified": unclassified if "session_fills" not in gaps else None,
        "last_fill_at": max((clock(row[3]) for row in fills if clock(row[3])), default=None),
        "spot_open_by_family": {key: total for key, total in open_rows if code(key)}
            if "open_positions" not in gaps else None,
        "execution_events": dict(events) if "session_execution_events" not in gaps else None,
    }


def wheel_metrics(connection, gaps, at, gateway, scalping, observer_detail):
    from rc6_iol_intraday import inputs, read_windows
    from rc6_signal_contracts import event_window_contract

    cycles = []
    for started, finished, raw in gateway:
        record = payload(raw)
        cycle = mapping(record.get("iol_capacity_cycle"))
        if cycle.get("provider") != "IOL_REST":
            continue
        usage = mapping(record.get("iol_wire_usage"))
        consumers, statuses = Counter(), Counter()
        for key, total in mapping(usage.get("http_results")).items():
            parts = key.split("/")
            if len(parts) >= 3 and re.fullmatch(r"[a-zA-Z0-9_]{1,32}", parts[0]) and count(total) is not None:
                consumers[parts[0].upper()] += total
                if re.fullmatch(r"[1-5][0-9]{2}", parts[-1]):
                    statuses[parts[-1]] += total
        budget = mapping(record.get("iol_wire_budget"))
        pairs = []
        pair_rows = cycle.get("pairs")
        pair_rows = pair_rows if isinstance(pair_rows, list) else []
        for pair in pair_rows[:8]:
            if isinstance(pair, list) and len(pair) == 5 and exact_contract(pair[0]):
                pairs.append({"identity": exact_contract(pair[0]), "trade_at": clock(pair[1]),
                              "book_at": clock(pair[2]), "observed_at": clock(pair[3]),
                              "same_gateway_as_cycle": pair[4] == cycle.get("generation")})
        cycles.append({"started_at": clock(started), "finished_at": clock(finished),
                       "reason": code(record.get("opening_hold_reason")), "complete": cycle.get("complete") is True,
                       "pair_count": len(pair_rows), "pair_sample": pairs,
                       "counts": {key: value for key, value in mapping(record.get("observation_counts")).items()
                                  if re.fullmatch(r"[a-z_]{1,48}", key) and count(value) is not None},
                       "budget": {key: count(budget.get(key)) for key in ("capacity_per_minute", "used_last_minute",
                                  "reserved_exit", "reserved_auth", "available_non_exit")},
                       "wire_consumers_last_minute": dict(consumers), "wire_statuses_last_minute": dict(statuses),
                       "wire_last_second": count(usage.get("attempts_last_second"))})
    detail = payload(scalping[0][7]) if scalping else {}
    observed = detail.get("evaluated")
    observed = observed if isinstance(observed, list) else []
    identities = list(dict.fromkeys(key for raw in observed if (key := exact_contract(raw))))[:6]
    cut = instant(scalping[0][1]) if scalping else None
    windows = []
    if identities and cut and cut <= at:
        try:
            persisted = read_windows(connection, cut, identities=identities)
            for key in identities:
                window = persisted.get(key)
                points, _ = inputs(window)
                verdict = event_window_contract(points, cut)
                windows.append({"identity": key, "state": "OBSERVED" if window else "NO_VERIFICADO",
                                "source_events": count(verdict["samples"]),
                                "span_seconds": verdict["observed_span_seconds"],
                                "reason": code(verdict["reason_code"]) or ("CONFIRMED" if verdict["passed"] else None),
                                "passed": verdict["passed"],
                                "last_trade_at": window["fresh_trade_at"].isoformat() if window else None})
        except (sqlite3.Error, TypeError, ValueError):
            gaps["scalping_exact"] = "SCALPING_WINDOW_READ_UNAVAILABLE"
    bars = read_rows(connection, gaps, "candle_resolution_sample", """SELECT s.identity_json,v.bar_end,v.known_at,v.body_json
        FROM (SELECT series_id,bar_end,known_at,body_json FROM candle_versions ORDER BY id DESC LIMIT 256) v
        JOIN candle_series s ON s.series_id=v.series_id""")
    first = {}
    for series, end, known, raw in bars:
        key = payload(series)
        resolution = key.get("resolution")
        if resolution in {"1m", "5m"} and resolution not in first:
            first[resolution] = {"identity": exact_contract([key.get(k) for k in
                ("symbol","asset_class","market","currency","settlement")]), "bar_end": clock(end),
                "known_at": clock(known), "quality": code(payload(raw).get("quality")),
                "source": code(key.get("source")), "source_rows_examined": len(bars)}
    notifications = read_rows(connection, gaps, "iol_hold_alerts", """SELECT kind,state,created_at,sent_at,body
        FROM paper_notification_outbox ORDER BY id DESC LIMIT 64""")
    related = []
    for kind, state, created, sent, message in notifications:
        body = str(message).casefold()
        message_at = instant(created)
        if (message_at and message_at.astimezone(ART).date() == at.astimezone(ART).date()
                and "iol" in body and any(word in body for word in ("hold","pausa","suspend","bloque"))):
            related.append({"kind": code(kind), "delivery_state": code(state), "created_at": clock(created),
                            "sent_at": clock(sent), "mentions_verification": "verific" in body})
            if len(related) == 5:
                break
    return {"scanner_cycles": cycles, "observer_reason": code(str(observer_detail).split(":", 1)[0]),
            "scalping_exact_windows": windows, "scalping_heartbeat_cutoff": cut.isoformat() if cut else None,
            "scalping_identities_examined": len(identities), "latest_candle_by_resolution_in_tail": first,
            "iol_hold_notifications": related, "notification_rows_examined": len(notifications)}


ADMISSION_PROBE = """import json,os,sys
from datetime import datetime
sys.path.insert(0,'/app')
from rc6_paper_admission_gate import admission_status
moment, source = sys.argv[1:3]
identity = os.environ.get('POROTA_BUILD_SHA') == source
provider = os.environ.get('POROTA_RC6_MARKET_PROVIDER')
allowed, reason = admission_status(now=datetime.fromisoformat(moment), candidate_sha=source)
print(json.dumps({'source_bound':identity,'provider':provider,'allowed':allowed,'reason':reason}))
"""


def inspect_admission(manager, current, at):
    from scripts.porota_rootless_host import Hold

    try:
        cid = current["roles"]["observer"]
        if not re.fullmatch(r"[a-f0-9]{64}", cid):
            return {"state": "NO_VERIFICADO", "reason": "OBSERVER_ADMISSION_TARGET_UNVERIFIED"}
        output = manager.docker.call("container", "exec", cid, "python", "-I", "-B",
                                     "-c", ADMISSION_PROBE, at.isoformat(), current["source_sha"], timeout=6)
        gate = json.loads(output)
        if gate.get("source_bound") is True and gate.get("provider") == "IOL_REST" and type(gate.get("allowed")) is bool:
            return {"state": "GO" if gate["allowed"] else "HOLD", "reason": code(gate.get("reason"))}
    except (Hold, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return {"state": "NO_VERIFICADO", "reason": "ADMISSION_PROBE_UNAVAILABLE"}


def database_metrics(database, at, installed, *, wheel=False):
    gaps = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        deadline = monotonic() + 2.0
        connection.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        ready = connection.execute("PRAGMA query_only").fetchone() == (1,)
        require(ready and connection.execute("SELECT 1").fetchone() == (1,), "OBSERVER_SQLITE_READ_UNVERIFIED")
        observer = connection.execute("""SELECT mode,real_orders_sent,process_state,session_state,heartbeat_at,
            last_market_data_at,detail FROM observer_state WHERE id=1""").fetchone()
        require(observer and observer[0] == "PRODUCTION_PAPER" and type(observer[1]) is int and observer[1] == 0,
                "OBSERVER_PAPER_SAFETY_UNVERIFIED")
        scalping = read_rows(connection, gaps, "scalping", """SELECT state,heartbeat_at,selected,successful,
            confirmed_identities,candidates,real_orders_sent,detail FROM intraday_scalping_worker_state WHERE id=1""")
        candles = read_rows(connection, gaps, "candles", "SELECT state,heartbeat_at,cursor FROM candle_worker_state WHERE id=1")
        candle_last = read_rows(connection, gaps, "candle_tail", "SELECT id,bar_end,known_at FROM candle_versions ORDER BY id DESC LIMIT 1")
        gateway = read_rows(connection, gaps, "gateway", "SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 5" if wheel
                            else "SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1")
        quote = read_rows(connection, gaps, "market_snapshot", """SELECT metadata_source,observed_at,trade_at,book_at,symbol,asset_class,market,currency,settlement
            FROM market_snapshots ORDER BY id DESC LIMIT 1""")
        workers = {}
        for role, table in (("exit_reader", "paper_exit_reader_state"), ("cauciones", "paper_caucion_cash_sweep_state"),
                            ("notifications", "paper_notification_worker"), ("supervisor", "paper_supervisor_state")):
            row = read_rows(connection, gaps, role, f"SELECT state,heartbeat_at FROM {table} WHERE id=1")
            workers[role] = {"state": code(row[0][0]), "heartbeat_at": clock(row[0][1])} if row else None
        fills = read_rows(connection, gaps, "paper_fills", f"""SELECT p.asset_class,f.side,f.filled_at
            FROM (SELECT paper_id,side,filled_at FROM paper_fills WHERE source = 'PRODUCTION_PAPER'
                  ORDER BY id DESC LIMIT {TAIL}) f
            LEFT JOIN paper_positions p ON p.paper_id=f.paper_id""")
        ledger = session_ledger(connection, gaps, at, installed)
        introspection = wheel_metrics(connection, gaps, at, gateway, scalping, observer[6]) if wheel else None

    return {"query_only": ready, "mode": observer[0], "real_orders_sent": observer[1],
            "observer": {"state": code(observer[2]), "session": code(observer[3]), "heartbeat_at": clock(observer[4]),
                         "last_market_data_at": clock(observer[5])},
            "scalping": scalping_metrics(scalping), "gateway": scanner_metrics(gateway), "workers": workers,
            "candles": {"state": code(candles[0][0]) if candles else None, "heartbeat_at": clock(candles[0][1]) if candles else None,
                        "cursor": count(candles[0][2]) if candles else None,
                        "latest_revision": count(candle_last[0][0]) if candle_last else None,
                        "latest_bar_end": clock(candle_last[0][1]) if candle_last else None,
                        "latest_known_at": clock(candle_last[0][2]) if candle_last else None},
            "last_quote": {"source": code(quote[0][0]), "observed_at": clock(quote[0][1]), "trade_at": clock(quote[0][2]),
                           "book_at": clock(quote[0][3]), "identity": exact_contract(quote[0][4:])} if quote else None,
            "paper_fills": fills_metrics(fills, at, installed, gaps.get("paper_fills")),
            "session_ledger": ledger, "wheel_introspection": introspection, "query_gaps": gaps}


def locate_installed_source():
    uid = os.getuid()
    require(uid == os.geteuid() > 0, "SOURCE_CUSTODY_REQUIRED")
    state = Path(pwd.getpwuid(uid).pw_dir) / ".local/state/porota-rc6"
    marker = state / "current.json"
    require(not any(p.is_symlink() for p in (state, *state.parents)), "SOURCE_CUSTODY_REQUIRED")
    fd = os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == uid and info.st_nlink == 1
                and not info.st_mode & 0o077 and info.st_size <= 131072, "SOURCE_CUSTODY_REQUIRED")
        candidate = json.loads(stream.read(131073)).get("source_sha", "")
    require(isinstance(candidate, str) and REVISION.fullmatch(candidate), "SOURCE_CUSTODY_REQUIRED")
    source = state / "releases" / candidate / "source"
    for directory in (state, source.parent.parent, source.parent, source):
        require(not directory.is_symlink(), "SOURCE_CUSTODY_REQUIRED")
        info = directory.stat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == uid and not info.st_mode & 0o022,
                "SOURCE_CUSTODY_REQUIRED")
    return candidate, source


def shadow_screen_evidence(database, at):
    from rc6_shadow_runtime.cold_audit import Directory
    from rc6_shadow_runtime.persistence import EvidenceFiles, read_committed_generation
    from rc6_trader_dashboard.generation import PAYLOAD_LIMIT, read_shadow
    from scripts.porota_rootless_host import no_alias

    root = no_alias(database.parent / "artifacts" / database.name / "dynamic-shadow")
    files = EvidenceFiles(root, payload_limit=PAYLOAD_LIMIT)

    def read(call):
        try:
            return call(), None
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            return None, code(str(exc)) or type(exc).__name__

    before, pointer_error = read(lambda: files.read("CURRENT.json"))
    live, status_error = read(lambda: files.read("status.json"))
    view = read_shadow(root)
    strict, native_reason = read(lambda: read_committed_generation(root, payload_limit=PAYLOAD_LIMIT))
    historical, old_reason = (strict, None) if strict else read(lambda: read_committed_generation(
        root, payload_limit=PAYLOAD_LIMIT, require_current_status=False))
    after, _ = read(lambda: files.read("CURRENT.json"))
    h = mapping(historical)
    report = mapping(h.get("report"))
    capacity = mapping(mapping(mapping(report.get("engines")).get("SCALPING")).get("capacity"))
    live = mapping(live)
    diagnostics = mapping(live.get("runtime_sql_diagnostics"))
    live_scope = {k: code(live.get(k)) for k in ("status","runtime_read_stage","sqlite_errorname")}
    for field in ("error_class","error_module","evidence_file"):
        raw = live.get(field)
        if isinstance(raw, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", raw):
            live_scope[field] = raw
    for field in ("error_line","evidence_measured_bytes","evidence_limit_bytes","sqlite_errorcode"):
        live_scope[field] = count(live.get(field))
    live_scope["as_of"] = clock(live.get("as_of"))
    live_scope["runtime_deadline_expired"] = live.get("runtime_deadline_expired") is True
    live_scope["sqlite_diagnostics"] = {k: v for k,v in diagnostics.items()
        if isinstance(k,str) and re.fullmatch(r"[a-z_]{1,48}",k)
        and (count(v) is not None or code(v) or type(v) is bool)}
    old_status = mapping(h.get("status"))
    cold = {}
    try:
        with Directory(files) as folder:
            queue = mapping(folder.read("queue.json"))
            snapshot = queue.get("snapshot_id")
            receipt = (mapping(folder.read("receipt-" + snapshot + ".json"))
                if isinstance(snapshot,str) and re.fullmatch(r"[a-f0-9]{32}",snapshot) else {})
            cold = {"queue_state":code(queue.get("state")),"state":code(receipt.get("state")),
                    "error_code":code(receipt.get("error_code")), "phase":code(receipt.get("error_phase"))}
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        cold = {"read_error":code(str(exc)) or type(exc).__name__}
    return {
        "checked_at": at.isoformat(), "dashboard_state": code(view.get("state")),
        "dashboard_reason": code(view.get("reason")), "strict_reader_error": native_reason,
        "pointer_present": isinstance(before,dict), "pointer_stable": bool(before and before == after),
        "pointer_error": pointer_error, "status_read_error": status_error, "status": live_scope,
        "historical_cut_verified": bool(historical), "historical_reader_error": old_reason,
        "historical_as_of": clock(old_status.get("as_of")),
        "historical_capacity_generated_at": clock(capacity.get("generated_at")),
        "same_status_clock": bool(live and old_status and live.get("as_of") == old_status.get("as_of")),
        "same_status_code": bool(live and old_status and live.get("status") == old_status.get("status")),
        "same_report_digest": bool(live and old_status and live.get("report_digest") == old_status.get("report_digest")),
        "cold": cold,
    }


def shown_dashboard_rows(database, at):
    gaps = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.35)) as connection:
        connection.execute("PRAGMA query_only=ON")
        deadline = monotonic() + 1.0
        connection.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        probes = ("AAL","42986","55496","71090","71092","81153","81377","81662")
        rows = read_rows(connection, gaps, "shown_catalog", """SELECT c.ticker,c.instrument_type,c.market,c.currency,
            c.settlement,c.settlement_source,c.last_seen_at,c.metadata_json,r.can_simulate,r.status,r.detail
            FROM financial_instrument_catalog c LEFT JOIN candidate_identity_v2 r
              ON r.ticker=c.ticker AND r.instrument_type=c.instrument_type AND r.market=c.market
              AND r.currency=c.currency AND r.settlement=c.settlement
            WHERE c.ticker IN (?,?,?,?,?,?,?,?) AND c.market='BYMA'
              AND c.settlement='A-24HS' LIMIT 32""", probes)
        tags = []
        for *identity, settlement_source, seen, raw, ready, state, detail in rows:
            meta = payload(raw)
            symbol = next((x for x in (meta.get("simbolo"),meta.get("ticker"),meta.get("symbol"))
                           if isinstance(x,str) and CONTRACT_PART.fullmatch(x)), None)
            if all(isinstance(x,str) and CONTRACT_PART.fullmatch(x) for x in identity):
                tags.append({"identity":identity,"settlement_source":code(settlement_source),
                             "checked_at":clock(seen), "matching_source_symbol":symbol,
                             "source_marker":code(meta.get("_discovery_source") or meta.get("source")),
                             "can_simulate":ready if type(ready) is int and ready in (0,1) else None,
                             "candidate_status":code(state),"reason_code":code(detail)})
        counts = read_rows(connection, gaps, "catalog_ready_counts", """SELECT instrument_type,COUNT(*)
            FROM candidate_identity_v2 WHERE can_simulate=1 AND UPPER(status)='AVAILABLE'
            GROUP BY instrument_type""")
        state = read_rows(connection, gaps,"market_health_now","""SELECT component,state,checked_at
            FROM api_health WHERE component IN ('IOL_REST_MARKETDATA','IOL_REST_AUTH')""")
        local = at.astimezone(ART)
        start = local.replace(hour=11,minute=55,second=30,microsecond=0)
        end = local.replace(hour=11,minute=58,second=0,microsecond=0)
        cycles = read_rows(connection,gaps,"cycles_during_screenshots","""SELECT started_at,finished_at,detail FROM
            (SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 160)
            WHERE julianday(finished_at) BETWEEN julianday(?) AND julianday(?) ORDER BY finished_at""",
            (start.isoformat(),end.isoformat()))
        return {"catalog_exact_rows":{"rows":tags,"limit":32,"as_of":at.isoformat()},
                "catalog_ready_by_family":{family:total for family,total in counts if code(family)},
                "market_health_now":{name:{"state":code(state),"checked_at":clock(stamp)}
                                     for name,state,stamp in state if code(name)},
                "scanner_at_screenshot_time":scanner_metrics(cycles[-1:]) if cycles else None,
                "scanner_cycles_during_screenshots":[{"finished_at":clock(finished),
                    "reason":code(payload(detail).get("opening_hold_reason")),
                    "available_non_exit":count(mapping(payload(detail).get("iol_wire_budget")).get("available_non_exit"))}
                    for _,finished,detail in cycles if clock(finished)], "gaps":gaps}


def sample(product, tree, slot, wheel=False):
    candidate, source = locate_installed_source()
    sys.path.insert(0, str(source))
    from co_market_sessions_hf6 import byma_paper_spot_phase
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot
    from scripts.porota_rootless_jobs import PREOPEN, scheduler_lock, verified_host
    from scripts.rc6_installed_runtime_metrics import _host_capacity
    from scripts.rc6_iol_installed_inventory import _scheduled_t10, _service, _show_unit

    identity = Identity.current()
    with scheduler_lock(identity):
        manager, current, _ = verified_host(ROOT, identity)
        require(current["source_sha"] == candidate and current["source_tree"] == tree
                and current.get("market_provider") == "IOL_REST", "INSTALLED_RELEASE_OR_PRODUCT_TREE_MISMATCH")
        guard = current.get("health", {}).get("orders_guard")
        require(guard == "BLOCKED", "REAL_ORDER_GUARD_UNVERIFIED")
        at = datetime.now(timezone.utc)
        installation = current.get("deployment_phases", {}).get("physical_installation", {})
        installed = instant(installation.get("containers_started_at"))
        if not installed:
            installed = instant(current.get("controller", {}).get("recorded_at"))
        require(installed and installed <= at, "INSTALLED_RELEASE_CLOCK_UNVERIFIED")
        database = ROOT / DB_RELATIVE
        before = database_snapshot(database)
        require(before == current["database"], "DATABASE_IDENTITY_MISMATCH")
        metrics = database_metrics(database, at, installed, wheel=wheel)
        preopen, error = _show_unit(PREOPEN)
        t10 = _scheduled_t10(identity, current, {"service": _service(preopen, "PREOPEN") if not error else {}}, at)
        containers = {}
        for role in ("observer", "dashboard"):
            inspect = manager.check_role(current, role)
            state = inspect["State"]
            health = state.get("Health", {}).get("Status")
            containers[role] = {"running": state.get("Running") is True, "oom_killed": state.get("OOMKilled") is True,
                                "health": health if health in {"healthy", "unhealthy", "starting"} else None,
                                "restarts": count(inspect.get("RestartCount"))}
        timer_errors, timers = {}, {}
        for name in TIMERS:
            properties, error = _show_unit(name)
            status = _service(properties, "TIMER")
            timers[name] = {k: status[k] for k in ("load", "active", "enabled")}
            if error:
                timer_errors[name] = code(error)
        metrics["shadow_evidence"] = shadow_screen_evidence(database, at)
        metrics["dashboard_rows"] = shown_dashboard_rows(database, at)
        require(database_snapshot(database) == before, "DATABASE_IDENTITY_CHANGED_DURING_SAMPLE")
        return {"schema": SCHEMA, "state": "OBSERVED", "slot": slot, "observed_at": at.isoformat(),
                "phase": byma_paper_spot_phase(at), "product_sha": product, "source_sha": candidate,
                "source_tree": tree, "image_id": current["image_id"], "release_attempt": current["attempt"],
                "read_only": True, "provider_requests_generated": 0, "ppi_watch_queried": False,
                "orders_guard": guard, "real_orders_sent": metrics["real_orders_sent"],
                "host": _host_capacity(manager), "containers": containers,
                "scheduled_t10": {k: t10[k] for k in ("state", "reason", "session_date_ar", "matches_release",
                                                       "matches_session", "systemd_corroborated") if k in t10},
                "timers": timers, "timer_gaps": timer_errors, "runtime": metrics}


def request_slot(now):
    changed = subprocess.check_output(["git", "diff-tree", "--no-commit-id", "--name-status", "-r", "HEAD"], text=True)
    entries = changed.splitlines()
    require(len(entries) == 1 and entries[0].startswith("A\t"), "SINGLE_NEW_REQUEST_REQUIRED")
    path = entries[0][2:]
    match = REQUEST_PATH.fullmatch(path)
    require(match, "SUPERVISION_REQUEST_PATH_INVALID")
    slot = match[1]
    raw = Path(path).read_bytes()
    require(len(raw) < 512, "SUPERVISION_REQUEST_INVALID")
    request = json.loads(raw)
    standard = {"schema": REQUEST, "slot": slot}
    require(request in (standard, {**standard, "detail": WHEEL_DETAIL}), "SUPERVISION_REQUEST_INVALID")
    at = datetime.strptime(slot, "%Y-%m-%dT%H-%M").replace(tzinfo=ART)
    require(timedelta(0) <= now - at <= timedelta(minutes=90), "SUPERVISION_REQUEST_OUTSIDE_WINDOW")
    return slot, request.get("detail") == WHEEL_DETAIL


def main():
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    product, tree, output = sys.argv[1:]
    slot = None
    try:
        require(REVISION.fullmatch(product) and REVISION.fullmatch(tree), "SUPERVISION_PRODUCT_IDENTITY_INVALID")
        slot, wheel = request_slot(datetime.now(ART))
        with connection(os.environ) as (ssh, _scp, _target):
            proc = ssh_run(ssh, ("/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree, slot, "1" if wheel else "0"),
                           data=Path(__file__).read_bytes(), timeout=60)
        require(proc.returncode == 0, "SUPERVISION_HOST_READ_FAILED")
        receipt = decode_receipt(proc.stdout)
        require(receipt.get("schema") == SCHEMA and receipt.get("slot") == slot, "SUPERVISION_RECEIPT_INVALID")
        if receipt.get("state") != "OBSERVED":
            raise ValueError(code(receipt.get("reason")) or "SUPERVISION_HOST_READ_UNAVAILABLE")
        require(receipt.get("product_sha") == product and receipt.get("source_tree") == tree
                and receipt.get("read_only") is True and receipt.get("ppi_watch_queried") is False
                and receipt.get("orders_guard") == "BLOCKED"
                and type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0
                and type(receipt.get("provider_requests_generated")) is int and receipt["provider_requests_generated"] == 0,
                "SUPERVISION_RECEIPT_SAFETY_MISMATCH")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        receipt = {"schema": SCHEMA, "state": "NO_VERIFICADO", "slot": slot,
                   "checked_at": datetime.now(timezone.utc).isoformat(), "reason": code(str(exc)) or "SUPERVISION_SAMPLE_FAILED"}
    Path(output).write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    print("RC6_SUPERVISION_RECEIPT " + json.dumps(receipt, sort_keys=True), flush=True)
    return 0 if receipt["state"] == "OBSERVED" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        product, tree, slot, profile = sys.argv[2:]
        try:
            require(profile in {"0", "1"}, "SUPERVISION_PROFILE_INVALID")
            receipt = sample(product, tree, slot, wheel=profile == "1")
        except Exception as exc:
            receipt = {"schema": SCHEMA, "slot": slot, "state": "NO_VERIFICADO",
                       "reason": code(str(exc)) or "SUPERVISION_HOST_READ_UNAVAILABLE"}
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

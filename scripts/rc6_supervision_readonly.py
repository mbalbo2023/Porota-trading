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


SCHEMA = "porota.rc6.supervision.readonly.v1"
REQUEST = "porota.rc6.supervision.request.v1"
ART = ZoneInfo("America/Argentina/Buenos_Aires")
ROOT = Path("/opt/porota-trading")
REVISION = re.compile(r"[0-9a-f]{40}")
REQUEST_PATH = re.compile(r"ops/supervision/requests/(\d{4}-\d{2}-\d{2}T\d{2}-\d{2})\.json")
CODE = re.compile(r"[A-Z0-9_]{1,96}")
TAIL = 256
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


def read_rows(connection, gaps, field, sql):
    try:
        return connection.execute(sql).fetchall()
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
        if (moment and installed <= moment <= at and moment.astimezone(ART).date() == at.astimezone(ART).date()
                and code(family) and side in {"BUY", "SELL"}):
            counters[f"{family}/{side}"] += 1
    return {"window": "CURRENT_ART_DAY_AND_INSTALLED_RELEASE", "rows_examined": len(rows),
            "tail_limit": TAIL, "tail_limit_reached": len(rows) == TAIL, "reason": gap,
            "observed_by_family_and_side": dict(counters) if not gap else None}


def database_metrics(database, at, installed):
    gaps = {}
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=0.4)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        deadline = monotonic() + 2.0
        connection.set_progress_handler(lambda: int(monotonic() > deadline), 1000)
        ready = connection.execute("PRAGMA query_only").fetchone() == (1,)
        require(ready and connection.execute("SELECT 1").fetchone() == (1,), "OBSERVER_SQLITE_READ_UNVERIFIED")
        observer = connection.execute("""SELECT mode,real_orders_sent,process_state,session_state,heartbeat_at,
            last_market_data_at FROM observer_state WHERE id=1""").fetchone()
        require(observer and observer[0] == "PRODUCTION_PAPER" and type(observer[1]) is int and observer[1] == 0,
                "OBSERVER_PAPER_SAFETY_UNVERIFIED")
        scalping = read_rows(connection, gaps, "scalping", """SELECT state,heartbeat_at,selected,successful,
            confirmed_identities,candidates,real_orders_sent,detail FROM intraday_scalping_worker_state WHERE id=1""")
        candles = read_rows(connection, gaps, "candles", "SELECT state,heartbeat_at,cursor FROM candle_worker_state WHERE id=1")
        candle_last = read_rows(connection, gaps, "candle_tail", "SELECT id,bar_end,known_at FROM candle_versions ORDER BY id DESC LIMIT 1")
        gateway = read_rows(connection, gaps, "gateway", "SELECT started_at,finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1")
        quote = read_rows(connection, gaps, "market_snapshot", """SELECT metadata_source,observed_at,trade_at,book_at
            FROM market_snapshots ORDER BY id DESC LIMIT 1""")
        workers = {}
        for role, table in (("exit_reader", "paper_exit_reader_state"), ("cauciones", "paper_caucion_cash_sweep_state"),
                            ("notifications", "paper_notification_worker"), ("supervisor", "paper_supervisor_state")):
            row = read_rows(connection, gaps, role, f"SELECT state,heartbeat_at FROM {table} WHERE id=1")
            workers[role] = {"state": code(row[0][0]), "heartbeat_at": clock(row[0][1])} if row else None
        fills = read_rows(connection, gaps, "paper_fills", f"""SELECT p.asset_class,f.side,f.filled_at
            FROM (SELECT paper_id,side,filled_at FROM paper_fills ORDER BY id DESC LIMIT {TAIL}) f
            LEFT JOIN paper_positions p ON p.paper_id=f.paper_id""")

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
                           "book_at": clock(quote[0][3])} if quote else None,
            "paper_fills": fills_metrics(fills, at, installed, gaps.get("paper_fills")), "query_gaps": gaps}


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


def sample(product, tree, slot):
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
        metrics = database_metrics(database, at, installed)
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
    require(len(raw) < 512 and json.loads(raw) == {"schema": REQUEST, "slot": slot}, "SUPERVISION_REQUEST_INVALID")
    at = datetime.strptime(slot, "%Y-%m-%dT%H-%M").replace(tzinfo=ART)
    require(timedelta(0) <= now - at <= timedelta(minutes=90), "SUPERVISION_REQUEST_OUTSIDE_WINDOW")
    return slot


def main():
    from scripts.porota_actions_host import connection, decode_receipt, ssh_run

    product, tree, output = sys.argv[1:]
    slot = None
    try:
        require(REVISION.fullmatch(product) and REVISION.fullmatch(tree), "SUPERVISION_PRODUCT_IDENTITY_INVALID")
        slot = request_slot(datetime.now(ART))
        with connection(os.environ) as (ssh, _scp, _target):
            proc = ssh_run(ssh, ("/usr/bin/python3", "-I", "-B", "-", "--remote", product, tree, slot),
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
        product, tree, slot = sys.argv[2:]
        try:
            receipt = sample(product, tree, slot)
        except Exception as exc:
            receipt = {"schema": SCHEMA, "slot": slot, "state": "NO_VERIFICADO",
                       "reason": code(str(exc)) or "SUPERVISION_HOST_READ_UNAVAILABLE"}
        print(json.dumps(receipt, sort_keys=True))
    else:
        raise SystemExit(main())

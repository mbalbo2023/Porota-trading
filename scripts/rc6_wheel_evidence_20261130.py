"""Read the scheduled T-10 and the persisted PAPER opening window through Actions."""

from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, time as clock, timezone
import json
from math import ceil
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from zoneinfo import ZoneInfo

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DAY = "2026-11-30"
COORDS = ("source_sha", "source_tree", "image_id", "attempt")
FAMILIES = ("ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES", "OPCIONES", "FUTUROS", "CAUCIONES", "FCI")
ALIASES = {"CEDEAR": "CEDEARS", "ETF": "ETFS", "ON": "OBLIGACIONES", "CAUCION": "CAUCIONES",
           "OBLIGACIONES_NEGOCIABLES": "OBLIGACIONES", "OPCION": "OPCIONES", "FUTURO": "FUTUROS"}
STAGES = {
    "t10": clock(10, 21, 10),
    "opening": clock(10, 30, 15),
    "cut": clock(10, 45, 5),
    "spot_warmup": clock(11, 50, 5),
}
SOURCE = Path("/opt/porota-trading")
SCHEMA = "porota.rc6.wheel-window.v1"
OWNER_STATUS = """import json
from rc6_iol_market_gateway import IOLGatewayClient, iol_gateway_socket_path

client = IOLGatewayClient(socket_path=iol_gateway_socket_path('/app/data/paper_v17/observer_v17.db'),
                          timeout_seconds=1)
row = client.owner_status()
assert row.get('provider') == 'IOL_REST' and row.get('wire_budget_attached') is True
print(json.dumps({
    'websocket': {key: value for key, value in row.get('trade_coverage', {}).items()
                  if type(value) is int or key in ('pool_state', 'degradation_reason')},
    'authenticated': row.get('authenticated') is True,
    'wire_total': row.get('wire_attempts'), 'wire_429_total': row.get('rate_limited_attempts'),
}))
"""


def stamp(value):
    try:
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return value if value.tzinfo is not None else None
    except (TypeError, AttributeError, ValueError, OverflowError):
        return None


def family(value):
    return ALIASES.get(value, value) if isinstance(value, str) else None


def stats(values):
    if not values:
        return {"n": 0}
    values = sorted(values)
    return {"n": len(values), "p50": round(values[ceil(len(values) * .50) - 1], 3),
            "p95": round(values[ceil(len(values) * .95) - 1], 3), "max": round(values[-1], 3)}


def window_rows(connection, sql, since, until, limit):
    deadline = time.monotonic() + 2
    connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    try:
        result = connection.execute(sql, (since.isoformat(), until.isoformat(), limit + 1)).fetchall()
        return result[:limit], "ROW_BUDGET" if len(result) > limit else None
    except sqlite3.OperationalError:
        return [], "QUERY_BUDGET" if time.monotonic() >= deadline else "DATASET_OR_SCHEMA_UNAVAILABLE"
    finally:
        connection.set_progress_handler(None, 0)


def times_by_key(quotes):
    grouped = defaultdict(lambda: {"keys": defaultdict(list), "book_ms": [], "trade_to_book_ms": [], "receipt_ms": [],
                                   "fresh_pairs": 0, "invalid_clocks": 0})
    for raw_family, symbol, market, currency, settlement, observed, received, trade, book, valid_book in quotes:
        name = family(raw_family)
        if name not in FAMILIES:
            continue
        metrics = grouped[name]
        at, received_at, trade_at, book_at = map(stamp, (observed, received, trade, book))
        if at and all((symbol, market, currency, settlement)):
            metrics["keys"][(symbol, market, currency, settlement)].append(at)
        if not valid_book or not (received_at and book_at and trade_at
                                  and 0 <= (received_at - book_at).total_seconds() <= 120
                                  and 0 <= (received_at - trade_at).total_seconds() <= 120):
            metrics["invalid_clocks"] += 1
            continue
        metrics["fresh_pairs"] += 1
        metrics["book_ms"].append(1000 * (received_at - book_at).total_seconds())
        metrics["receipt_ms"].append(1000 * (received_at - trade_at).total_seconds())
        if book_at >= trade_at:
            metrics["trade_to_book_ms"].append(1000 * (book_at - trade_at).total_seconds())
    results = {}
    for name, values in grouped.items():
        keys = values["keys"]
        intervals = []
        for times in keys.values():
            ordered = sorted(set(times))
            intervals.extend((right - left).total_seconds() for left, right in zip(ordered, ordered[1:]))
        results[name] = {"observed_exact_variants": len(keys), "fresh_pairs": values["fresh_pairs"],
                         "invalid_or_stale_book_or_trade": values["invalid_clocks"],
                         "revisit_seconds": stats(intervals), "book_to_receipt_ms": stats(values["book_ms"]),
                         "trade_to_book_ms": stats(values["trade_to_book_ms"]), "trade_to_receipt_ms": stats(values["receipt_ms"])}
    return results


def paper_cycles(fills, events, placements):
    result = {name: {"buy": 0, "sell": 0, "closed_single_fill_cycle_seconds": {"n": 0},
                     "specialized_transitions": {}} for name in FAMILIES}
    by_id = defaultdict(list)
    for raw_family, position, side, created in fills:
        name = family(raw_family)
        at = stamp(created)
        if name in result and side in {"BUY_SIMULATED", "SELL_SIMULATED"} and at:
            result[name]["buy" if side == "BUY_SIMULATED" else "sell"] += 1
            by_id[(name, position)].append((side, at))
    closed = defaultdict(list)
    for (name, _), values in by_id.items():
        values.sort(key=lambda item: item[1])
        if [side for side, _ in values] == ["BUY_SIMULATED", "SELL_SIMULATED"] and values[0][1] < values[1][1]:
            closed[name].append((values[1][1] - values[0][1]).total_seconds())
    transitions = defaultdict(Counter)
    specialized = defaultdict(list)
    for raw_family, lifecycle, state, timestamp in events:
        name = family(raw_family)
        at = stamp(timestamp)
        if name in result and at and isinstance(state, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,39}", state):
            transitions[name][state] += 1
            specialized[(name, lifecycle)].append((at, state))
    proven = defaultdict(list)
    for (name, _), state_times in specialized.items():
        state_times.sort()
        first_at, initial = state_times[0]
        last_at, terminal = state_times[-1]
        if ((name == "FCI" and initial in {"SUBSCRIBE", "SUBSCRIBE_REQUESTED"} and terminal == "REDEEMED") or
                (name == "FUTUROS" and initial == "OPEN" and terminal in {"CLOSE", "EXPIRY"})):
            if last_at > first_at:
                proven[name].append((last_at - first_at).total_seconds())
    for opened, settled in placements:
        opened_at, settled_at = stamp(opened), stamp(settled)
        transitions["CAUCIONES"]["PLACED_IN_WINDOW"] += int(opened_at is not None)
        if opened_at and settled_at and settled_at > opened_at:
            proven["CAUCIONES"].append((settled_at - opened_at).total_seconds())
    for name in FAMILIES:
        result[name]["closed_single_fill_cycle_seconds"] = stats(closed[name])
        result[name]["specialized_transitions"] = dict(transitions[name])
        result[name]["specialized_cycle_seconds"] = stats(proven[name])
    return result


def persisted_window(database, since, until):
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=.3)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        quotes, quote_gap = window_rows(connection, """SELECT asset_class,symbol,market,currency,settlement,
            observed_at,received_at,trade_at,book_at,
            CAST(bid AS REAL)>0 AND CAST(ask AS REAL)>=CAST(bid AS REAL)
              AND CAST(bid_size AS REAL)>0 AND CAST(ask_size AS REAL)>0
            FROM market_snapshots WHERE metadata_source='IOL_REST' AND julianday(observed_at)>=julianday(?)
              AND julianday(observed_at)<julianday(?) ORDER BY id LIMIT ?""", since, until, 2400)
        fills, fills_gap = window_rows(connection, """SELECT p.asset_class,f.paper_id,f.side,f.filled_at
            FROM paper_fills f JOIN paper_positions p ON p.paper_id=f.paper_id
            WHERE julianday(f.filled_at)>=julianday(?) AND julianday(f.filled_at)<julianday(?) ORDER BY f.id LIMIT ?""",
            since, until, 1600)
        events, event_gap = window_rows(connection, """SELECT family,lifecycle_id,to_state,occurred_at FROM paper_family_lifecycle_events
            WHERE julianday(occurred_at)>=julianday(?) AND julianday(occurred_at)<julianday(?) ORDER BY occurred_at LIMIT ?""",
            since, until, 1600)
        placements, placement_gap = window_rows(connection, """SELECT opened_at,settled_at FROM paper_cauciones
            WHERE julianday(opened_at)>=julianday(?) AND julianday(opened_at)<julianday(?) ORDER BY opened_at LIMIT ?""",
            since, until, 300)
        verdicts, verdict_gap = window_rows(connection, """SELECT asset_class,reason FROM scalping_candidates
            WHERE julianday(evaluated_at)>=julianday(?) AND julianday(evaluated_at)<julianday(?) ORDER BY id LIMIT ?""",
            since, until, 1000)
        rounds, round_gap = window_rows(connection, """SELECT started_at,finished_at,detail FROM universe_cycle_metrics
            WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?) ORDER BY id LIMIT ?""",
            since, until, 120)
    starts, durations, holds = [], [], Counter()
    for start, finish, detail in rounds:
        a, b = stamp(start), stamp(finish)
        if not (a and b and a <= b):
            continue
        starts.append(a)
        durations.append((b - a).total_seconds())
        try:
            payload = json.loads(detail[detail.index("{"):])
            code = payload.get("opening_hold_reason")
            if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,96}", code):
                holds[code] += 1
        except (AttributeError, TypeError, ValueError):
            continue
    clocks, cycles = times_by_key(quotes), paper_cycles(fills, events, placements)
    reasons = defaultdict(Counter)
    for raw_family, reason in verdicts:
        name = family(raw_family)
        if name in FAMILIES and isinstance(reason, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,96}", reason):
            reasons[name][reason] += 1
    return {"query_gaps": {k: v for k, v in (("quotes", quote_gap), ("fills", fills_gap),
                                              ("lifecycle", event_gap), ("placements", placement_gap),
                                              ("motor_verdicts", verdict_gap), ("scanner_rounds", round_gap)) if v},
            "scanner_round_seconds": stats(durations),
            "scanner_start_gap_seconds": stats([(b-a).total_seconds() for a,b in zip(sorted(starts), sorted(starts)[1:])]),
            "opening_hold_reasons": dict(holds),
            "families": {name: {"clocks": clocks.get(name, {"reason": quote_gap or "NO_PERSISTED_IOL_BOOK_IN_WINDOW"}),
                                "paper": cycles[name],
                                "motor_reason_counts": dict(reasons[name].most_common(10)),
                                "paper_gap": (fills_gap or event_gap or placement_gap or "NO_PAPER_EVENT_IN_WINDOW")
                                    if not any(cycles[name][key] for key in ("buy", "sell", "specialized_transitions"))
                                    else None}
                         for name in FAMILIES}}


def _read_scanner_payload(raw):
    try:
        row = json.loads(raw[raw.index("{"):])
        return row if isinstance(row, dict) and "iol_capacity_cycle" in row else {}
    except (AttributeError, TypeError, ValueError):
        return {}


def gateway_snapshot(db, started):
    # owner_status() can reconcile pending WebSocket subscriptions on bearer rotation.
    # Use the counters persisted by the scanner's own reads.
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.3)) as connection:
        connection.execute("PRAGMA query_only=ON")
        try:
            row = connection.execute("SELECT finished_at,detail FROM universe_cycle_metrics ORDER BY id DESC LIMIT 1").fetchone()
            auth = connection.execute("SELECT state,checked_at FROM api_health WHERE component='IOL_REST_AUTH'").fetchone()
        except sqlite3.Error:
            row, auth = None, None
    clock_value = stamp(row[0]) if row else None
    data = _read_scanner_payload(row[1]) if row else {}
    if not data or clock_value is None or clock_value < started:
        return {"state": "NO_VERIFICADO", "reason": "SCANNER_HAS_NOT_PERSISTED_IOL_METRICS_IN_CURRENT_WINDOW"}
    usage, budget, coverage = (data.get(name) or {} for name in ("iol_wire_usage", "iol_wire_budget", "iol_trade_coverage"))
    ctr = data.get("iol_capacity_cycle") or {}
    http = {key: value for key, value in (usage.get("http_results") or {}).items()
            if re.fullmatch(r"[a-z_]+/[a-z_]+/[A-Z0-9_]{1,26}", key) and type(value) is int}
    auth_value = auth[0] if auth and auth[0] in {"VERDE", "AMARILLO", "ROJO"} else None
    return {"state": "OBSERVED", "scanner_at": clock_value.isoformat(),
            "auth_state": auth_value, "auth_at": stamp(auth[1]).isoformat() if auth and stamp(auth[1]) else None,
            "counter_generation": (ctr["generation"] if isinstance(ctr.get("generation"), str)
                                   and re.fullmatch(r"[a-f0-9]{64}", ctr["generation"]) else None),
            "wire_total": ctr.get("wire_attempts"), "wire_429_total": ctr.get("rate_limited_attempts"),
            "rest_last_minute": {key: usage.get(key) for key in ("attempts_last_minute", "attempts_last_second",
                                                               "latency_ms_p50", "latency_ms_p95", "scanner_asset_reuses_total")},
            "http_last_minute": http,
            "exit_reserve": {k: v for k, v in budget.items() if "exit" in k.lower() and type(v) is int},
            "websocket": {key: value for key, value in coverage.items()
                          if type(value) is int or isinstance(value, str) and re.fullmatch(r"[A-Z0-9_]{0,80}", value)},
            "websocket_gap": None if coverage else "SCANNER_RECEIPT_LACKS_WEBSOCKET_ACK_AND_FRAME_COUNTERS"}


def shadow_snapshot(db, since, until):
    from cg_paper_workspace import artifact_root
    from rc6_trader_dashboard.generation import read_shadow

    cut = read_shadow(artifact_root(db) / "dynamic-shadow")
    if cut["state"] != "COMMITTED_COHERENT_SHADOW":
        return {"state": "NO_VERIFICADO", "reason": cut["reason"]}
    report = cut["report"]
    published = stamp(report.get("as_of"))
    if not published or not since <= published <= until:
        return {"state": "NO_VERIFICADO", "reason": "SHADOW_GENERATION_OUTSIDE_RELEASE_WINDOW"}
    cohorts = []
    funnel = report.get("operational_funnel") or {}
    fields = {"CATALOG_READY", "STRATEGY_ELIGIBLE", "TRADEABLE", "DISCOVERY_TOUCHED", "WARM", "HOT",
              "SIGNAL_CANDIDATE", "ECONOMICS_PASS", "RISK_PASS", "PAPER_OPENED"}
    for item in funnel.get("by_currency_channel", [])[:16]:
        if not isinstance(item, dict) or not isinstance(item.get("stages"), dict):
            continue
        currency, channel = item.get("currency"), item.get("channel")
        if currency not in {"ARS", "USD", "USD_MEP", "USD_CCL", "USDT"} or channel not in {"UNIVERSE_SHADOW", "NATIVE_FACTUAL"}:
            continue
        counts = {key: value for key, value in item["stages"].items()
                  if key in fields and type(value) is int and value >= 0}
        cohorts.append({"currency": currency, "channel": channel, "stages": counts})
    return {"state": "OBSERVED" if cohorts else "NO_VERIFICADO", "as_of": published.isoformat(),
            "reason": None if cohorts else "SHADOW_GENERATION_WITHOUT_FUNNEL_COHORTS", "funnel": cohorts,
            "manifest_sha256": cut["pointer"]["manifest_sha256"]}


def worker_receipts(db):
    queries = {
        "scanner": "SELECT process_state,heartbeat_at,last_market_data_at FROM observer_state WHERE id=1",
        "exit": "SELECT state,heartbeat_at,NULL FROM paper_exit_reader_state WHERE id=1",
        "scalping": "SELECT state,heartbeat_at,NULL FROM intraday_scalping_worker_state WHERE id=1",
        "candles": "SELECT state,heartbeat_at,NULL FROM candle_worker_state WHERE id=1",
        "cauciones": "SELECT state,heartbeat_at,last_attempt_at FROM paper_caucion_cash_sweep_state WHERE id=1",
        "notifications": "SELECT state,heartbeat_at,last_success_at FROM paper_notification_worker WHERE id=1",
    }
    output = {}
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.3)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        for role, query in queries.items():
            try:
                row = connection.execute(query).fetchone()
            except sqlite3.Error:
                row = None
            heartbeat, last = (stamp(value) for value in row[1:]) if row else (None, None)
            code = row[0] if row and isinstance(row[0], str) and re.fullmatch(r"[A-Z_]{2,48}", row[0]) else None
            output[role] = {"state": code, "heartbeat_at": heartbeat.isoformat() if heartbeat else None,
                            "last_useful_at": last.isoformat() if last else None,
                            "reason": None if heartbeat else "WORKER_PULSE_NOT_PUBLISHED_OR_CLOCK_INVALID"}
    return output


def remote(expected, stage):
    if os.getuid() != os.geteuid() or os.getuid() <= 0 or not re.fullmatch(r"[0-9a-f]{40}", expected["source_sha"]):
        raise ValueError("SOURCE_CUSTODY_REQUIRED")
    source = Path.home() / ".local/state/porota-rc6/releases" / expected["source_sha"] / "source"
    if any(path.is_symlink() for path in (source, *source.parents)) or source.stat().st_uid != os.getuid():
        raise ValueError("SOURCE_CUSTODY_REQUIRED")
    sys.path.insert(0, str(source))
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, require, read_release_state
    from scripts.porota_rootless_jobs import scheduler_lock, verified_host, PREOPEN
    from scripts.rc6_iol_installed_inventory import _scheduled_t10, _service, _show_unit, run_host_inventory
    from scripts.rc6_installed_runtime_metrics import _host_capacity

    now = datetime.now(timezone.utc)
    local = now.astimezone(TZ)
    require(local.date().isoformat() == DAY and STAGES[stage] <= local.time() < clock(17, 0), "WHEEL_OBSERVATION_WINDOW")
    identity = Identity.current()
    db = SOURCE / DB_RELATIVE
    with scheduler_lock(identity):
        manager, current, _ = verified_host(SOURCE, identity)
        before = database_snapshot(db)
        require(all(current.get(key) == expected[key] for key in COORDS)
                and current.get("market_provider") == "IOL_REST" and before == current["database"],
                "INSTALLED_RELEASE_OR_DATABASE_MISMATCH")
        result = {"schema": SCHEMA, **expected, "stage": stage, "state": "OBSERVED",
                  "observed_at": now.isoformat(), "read_only": True, "provider_requests": 0,
                  "mode": before["paper_mode"], "real_orders_sent": before["real_orders_sent"], "ppi_watch_queried": False}
        properties, problem = _show_unit(PREOPEN)
        unit = _service(properties, "PREOPEN") if not problem else {}
        result["scheduled_t10"] = _scheduled_t10(identity, current, {"service": unit}, now)
        if stage != "t10":
            # The first cut covers the earlier windows. Avoid having older rows
            # fill the bounded query when testing the cash-market warm-up.
            window_start = clock(11, 0) if stage == "spot_warmup" else clock(10, 30)
            opening = datetime.combine(local.date(), window_start, TZ).astimezone(timezone.utc)
            phases = current.get("deployment_phases") or {}
            installed = stamp((phases.get("physical_installation") or {}).get("containers_started_at"))
            if installed is None:
                installed = stamp((current.get("controller") or {}).get("recorded_at"))
            require(installed is not None and installed <= now, "INSTALLED_RELEASE_START_UNAVAILABLE")
            window_from = max(opening, installed)
            result["gateway"] = gateway_snapshot(db, window_from)
            if not result["gateway"].get("websocket"):
                # Older releases retain ACKs in the owner only. One bounded
                # local control RPC, no market endpoint or new subscription request.
                try:
                    read = manager.docker.call("container", "exec", current["roles"]["observer"],
                                               "timeout", "3s", "python", "-B", "-c", OWNER_STATUS, timeout=5)
                    observed = json.loads(read)
                    result["gateway"]["owner_status_sample"] = observed if isinstance(observed, dict) else {
                        "reason": "IOL_OWNER_STATUS_RESPONSE_INVALID"}
                except (OSError, RuntimeError, TypeError, ValueError):
                    result["gateway"]["owner_status_sample"] = {"reason": "IOL_OWNER_STATUS_UNAVAILABLE"}
            result["host"] = _host_capacity(manager)
            result["worker_receipts"] = worker_receipts(db)
        if stage in ("cut", "spot_warmup"):
            result["window"] = {"from": window_from.isoformat(), "through": now.isoformat(),
                                "partial_release_window": window_from > opening,
                                **persisted_window(db, window_from, now)}
            inventory = run_host_inventory(manager, current)
            result["scheduler"] = inventory["scheduler"]
            result["database_inventory"] = inventory["runtime"]
            result["shadow"] = shadow_snapshot(db, window_from, datetime.now(timezone.utc))
            from scripts.rc6_candle_inmarket_evidence import IOL_SAMPLE_SOURCE, collect_inputs

            try:
                candles = collect_inputs(db_path=str(db), observed_at=now.isoformat(), sample_source=IOL_SAMPLE_SOURCE)
                sample = candles.pop("iol_sampled_progress")
                clocks = sample.get("known_at_by_resolution", {})
                candles["same_variant_1m_5m_after_open"] = (set(clocks) == {"1m", "5m"} and
                    all((found := stamp(value)) and window_from <= found <= now for value in clocks.values()))
                candles["known_at_by_resolution"] = clocks
                result["candle_evidence"] = candles
            except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
                code = str(error)
                result["candle_evidence"] = {"state": "NO_VERIFICADO",
                    "reason": code if re.fullmatch(r"[A-Z0-9_]{1,96}", code) else "CANDLE_EVIDENCE_READ_FAILED"}
        after, _ = read_release_state(identity)
        require(all(after.get(k) == expected[k] for k in COORDS) and database_snapshot(db) == before,
                "INSTALLED_RELEASE_CHANGED_DURING_READ")
    return result


def run_actions(args):
    from scripts.porota_actions_host import connection, decode_receipt, require, ssh_run, validate_runtime_receipt

    stage, reference, target = args
    marker = decode_receipt(Path(reference).read_bytes())
    expected = {key: marker[key] for key in COORDS}
    validate_runtime_receipt(marker, expected, 0)
    require(stage in STAGES, "WHEEL_STAGE_INVALID")
    local = datetime.now(TZ)
    require(local.date().isoformat() == DAY and local.time() >= clock(10, 19)
            and local.time() < clock(17, 0), "WHEEL_OBSERVATION_WINDOW")
    start = datetime.combine(local.date(), STAGES[stage], TZ)
    while (remaining := (start - datetime.now(TZ)).total_seconds()) > 0:
        time.sleep(min(remaining, 20))
    with connection(os.environ) as (ssh, _, _target):
        result = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-", "--remote", json.dumps(expected), stage],
                         data=Path(__file__).read_bytes(), timeout=85)
    require(result.returncode == 0, "WHEEL_HOST_READ_FAILED")
    receipt = decode_receipt(result.stdout)
    if receipt.get("state") == "BLOQUEADO":
        reason = receipt.get("reason")
        require(isinstance(reason, str) and re.fullmatch(r"[A-Z0-9_]{1,96}", reason), "WHEEL_RECEIPT_REJECTED")
        Path(target).write_text(json.dumps({"schema": SCHEMA, "stage": stage, "state": "BLOQUEADO",
                                           "reason": reason, "checked_at": datetime.now(timezone.utc).isoformat()}) + "\n")
        raise ValueError(reason)
    require(receipt.get("read_only") is True and receipt.get("schema") == SCHEMA
            and receipt.get("provider_requests") == 0 and receipt.get("mode") == "PRODUCTION_PAPER"
            and receipt.get("ppi_watch_queried") is False
            and type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0
            and all(receipt.get(key) == expected[key] for key in COORDS),
            "WHEEL_RECEIPT_REJECTED")
    Path(target).write_text(json.dumps(receipt, sort_keys=True, allow_nan=False) + "\n")
    print(json.dumps({"stage": stage, "observed_at": receipt["observed_at"], "scheduled_t10": receipt["scheduled_t10"].get("state"),
                      "source_sha": expected["source_sha"], "real_orders_sent": 0}))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--remote"]:
        try:
            print(json.dumps(remote(json.loads(sys.argv[2]), sys.argv[3]), sort_keys=True, allow_nan=False))
        except Exception as error:
            reason = str(error)
            print(json.dumps({"state": "BLOQUEADO", "reason": reason if re.fullmatch(r"[A-Z0-9_]{1,96}", reason)
                              else "WHEEL_HOST_READ_FAILED"}))
    else:
        run_actions(sys.argv[1:])

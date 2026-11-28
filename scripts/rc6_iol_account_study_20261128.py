"""Measure saved wheel clocks and sample IOL REST with the installed PAPER account."""

import argparse
from bisect import bisect_left
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from math import ceil
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode


SCHEMA = "porota.iol.account-capacity.v1"
EXPECTED = {
    "attempt": "46157467919-1",
    "source_sha": "50df21cc168b3a09a74fa38faec3f937ede02218",
    "source_tree": "dc6b1c0e9afd4d2998706c7a782bd43488f96659",
    "image_id": "sha256:8eaaacca235dc31917412a3051524d69a6a4f983353e20534f81621ffccf28db",
}
WINDOW = ("2026-11-27T13:30:00+00:00", "2026-11-27T20:00:00+00:00")
SYMBOLS = ("GD30", "GGAL", "PAMP", "AL30", "YPFD", "BMA", "CEPU", "ALUA")
STAGES = ((120, 0.495),)
STAGE_SECONDS = 65
SAMPLE_SIZE = sum(ceil(STAGE_SECONDS / spacing) for _, spacing in STAGES)
HEADER_NAMES = ("X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset",
                "RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset",
                "X-RateLimit-Limit-Minute", "X-RateLimit-Remaining-Minute", "Retry-After")


def stamp(value):
    try:
        result = datetime.fromisoformat(value)
        return result.timestamp() if result.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def summary(values):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {"n": len(ordered), "p50": round(ordered[ceil(len(ordered) * .50) - 1], 3),
            "p95": round(ordered[ceil(len(ordered) * .95) - 1], 3), "max": round(ordered[-1], 3)}


def bounded(connection, sql, limit):
    deadline = time.monotonic() + 5
    connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 3000)
    try:
        rows = connection.execute(sql, (*WINDOW, limit + 1)).fetchall()
        if len(rows) > limit:
            raise ValueError("AUDIT_ROW_LIMIT")
        return rows
    finally:
        connection.set_progress_handler(None, 0)


def historical(connection):
    quotes = bounded(connection, """SELECT asset_class, trade_at, book_at, observed_at
        FROM market_snapshots WHERE metadata_source='IOL_REST'
        AND julianday(observed_at)>=julianday(?) AND julianday(observed_at)<julianday(?)
        AND bid>0 AND ask>=bid AND bid_size>0 AND ask_size>0 LIMIT ?""", 18000)
    ages, trade_to_book, skipped = defaultdict(list), defaultdict(list), Counter()
    for family, trade, book, observed in quotes:
        trade_at, book_at, received = stamp(trade), stamp(book), stamp(observed)
        if book_at is None or received is None or not 0 <= received - book_at <= 120:
            skipped[family] += 1
            continue
        ages[family].append(1000 * (received - book_at))
        if trade_at is not None and 0 <= received - trade_at <= 120:
            trade_to_book[family].append(1000 * (received - trade_at))
    rows = bounded(connection, """SELECT started_at,finished_at,detail FROM universe_cycle_metrics
        WHERE julianday(started_at)>=julianday(?) AND julianday(started_at)<julianday(?)
        ORDER BY started_at,id LIMIT ?""", 1500)
    starts, durations = [], []
    generations = defaultdict(list)
    for start, end, detail in rows:
        try:
            parsed = json.loads(detail[detail.index("{"):])
            if "iol_rest_budget" not in parsed.get("active_plan", {}):
                continue
        except (AttributeError, ValueError, TypeError):
            continue
        a, b = stamp(start), stamp(end)
        if a is None or b is None or b < a:
            continue
        starts.append(a)
        durations.append(b - a)
        receipt = parsed.get("iol_capacity_cycle", {})
        generation = receipt.get("generation")
        wire, limited = receipt.get("wire_attempts"), receipt.get("rate_limited_attempts")
        if (receipt.get("schema") == "rc6.iol-scanner-capacity.v1"
                and receipt.get("provider") == "IOL_REST"
                and isinstance(generation, str) and re.fullmatch(r"[0-9a-f]{64}", generation)
                and type(wire) is int and type(limited) is int):
            generations[generation].append((b, wire, limited))
    spans = []
    for group in generations.values():
        group.sort()
        first, last = group[0], group[-1]
        if last[0] > first[0] and all(n[1] >= p[1] and n[2] >= p[2] for p, n in zip(group, group[1:])):
            spans.append({"windows": len(group), "seconds": round(last[0] - first[0], 3),
                          "wire_attempts_delta": last[1] - first[1], "http_429_delta": last[2] - first[2]})
    fills = bounded(connection, """SELECT p.asset_class, b.filled_at, s.filled_at
        FROM paper_positions p JOIN paper_fills b ON b.paper_id=p.paper_id
        JOIN paper_fills s ON s.paper_id=p.paper_id
        WHERE b.side='BUY_SIMULATED' AND s.side='SELL_SIMULATED'
        AND julianday(b.filled_at)>=julianday(?) AND julianday(s.filled_at)<julianday(?)
        GROUP BY p.paper_id HAVING COUNT(*)=1 LIMIT ?""", 1200)
    closed = defaultdict(list)
    for family, buy, sell in fills:
        a, b = stamp(buy), stamp(sell)
        if a is not None and b is not None and b > a:
            closed[family].append(b - a)
    return {"scanner_runtime_seconds": summary(durations),
            "scanner_start_gap_seconds": summary([b-a for a,b in zip(starts, starts[1:])]),
            "wire_counter_segments": sorted(spans, key=lambda x: -x["wire_attempts_delta"])[:12],
            "counter_generations_with_samples": len(generations),
            "native_book_to_receipt_ms": {k: summary(v) for k,v in ages.items()},
            "native_trade_to_book_receipt_ms": {k: summary(v) for k,v in trade_to_book.items()},
            "book_clock_missing_or_stale": dict(skipped),
            "closed_single_fill_pair_seconds": {k: summary(v) for k,v in closed.items()}}


class MeteredMarketGET:
    def __init__(self, opener, api):
        self.opener = opener
        self.attempts = []
        self.headers = {}
        self.authentication_hint = None
        self.allowed = set()
        for symbol in SYMBOLS:
            self.allowed.add(api + f"/broker/assets/{symbol}?market=BCBA")
            for endpoint in ("quote", "depth"):
                self.allowed.add(api + f"/broker/market-data/{symbol}/{endpoint}?"
                                 + urlencode({"market": "BCBA", "term": "T1"}))

    def open(self, request, *, timeout):
        if (request.get_method() != "GET" or request.full_url not in self.allowed
                or len(self.attempts) >= SAMPLE_SIZE):
            raise PermissionError("IOL_DIAGNOSTIC_ROUTE_DENIED")
        self.attempts.append(time.monotonic())
        try:
            response = self.opener.open(request, timeout=min(timeout, 4))
        except HTTPError as error:
            self.measure_headers(error.headers)
            if error.code == 401:
                challenge = error.headers.get("WWW-Authenticate", "")
                hint = re.search(r'\berror="?([a-z_]+)', challenge)
                if hint and hint[1] in {"invalid_token", "expired_token", "invalid_request"}:
                    self.authentication_hint = hint[1]
            raise
        self.measure_headers(response.headers)
        return response

    def measure_headers(self, headers):
        for name in HEADER_NAMES:
            value = headers.get(name, "").strip()
            if re.fullmatch(r"[0-9]{1,12}", value):
                self.headers[name] = int(value)


def sample_account(client, api, error_type):
    transport = MeteredMarketGET(client.opener, api)
    client.opener = transport
    measurements = []
    client.wire_observer = lambda endpoint, start, end, status, _: measurements.append((endpoint, end-start, status))
    outcome, results = "SAMPLE_COMPLETED", []
    for target_rate, spacing in STAGES:
        added = len(transport.attempts)
        start = time.monotonic()
        deadline = start + STAGE_SECONDS
        while True:
            if transport.attempts:
                time.sleep(max(0, transport.attempts[-1] + spacing - time.monotonic()))
            if time.monotonic() >= deadline or len(transport.attempts) >= SAMPLE_SIZE:
                break
            index = len(transport.attempts)
            symbol = SYMBOLS[(index // 3) % len(SYMBOLS)]
            endpoint = ("asset", "quote", "depth")[index % 3]
            try:
                if endpoint == "asset":
                    client.call("get_asset_info", {"symbol": symbol, "market": "BCBA"})
                else:
                    payload = client.read_market_data(endpoint, symbol, "BCBA", "T1")
                    if not isinstance(payload, dict) or (payload.get("symbol"), payload.get("market"),
                            payload.get("settlement_term")) != (symbol, "BCBA", "T1"):
                        outcome = "RESPONSE_IDENTITY_UNVERIFIED"
                        break
            except error_type as error:
                outcome = {"429": "PROVIDER_RATE_LIMIT", "401": "AUTH_HOLD", "403": "FORBIDDEN"}.get(
                    str(error.status_code), "PROVIDER_RESPONSE_UNVERIFIED")
                break
            remaining = [v for k,v in transport.headers.items() if "Remaining" in k]
            if remaining and min(remaining) == 0:
                outcome = "PROVIDER_REMAINING_ZERO"
                break
        times = transport.attempts[added:]
        observed = measurements[added:]
        confirmed = [t for t, (_, _, status) in zip(times, observed) if status == "200"]
        peak = max((i + 1 - bisect_left(confirmed, t - 60)
                    for i,t in enumerate(confirmed)), default=0)
        if outcome == "SAMPLE_COMPLETED" and peak < target_rate:
            outcome = "TARGET_PACING_NOT_SUSTAINED"
        results.append({"target_per_minute": target_rate, "state": outcome,
                        "peak_http_200_in_60s": peak, "attempts": len(times),
                        "elapsed_seconds": round(time.monotonic() - start, 3),
                        "offer_elapsed_seconds": round(times[-1]-times[0], 3) if times else 0,
                        "http_status": dict(Counter(r[2] for r in observed)),
                        "latency_ms": {kind: summary([1000*elapsed for endpoint,elapsed,status in observed
                                                     if endpoint == kind and status == "200"])
                                       for kind in ("asset","quote","depth")}})
        if outcome != "SAMPLE_COMPLETED":
            break
    return {"state": outcome, "attempts": len(transport.attempts),
            "peak_http_200_in_60s": max(r["peak_http_200_in_60s"] for r in results),
            "http_status": dict(Counter(r[2] for r in measurements)),
            "latest_numeric_quota_headers": transport.headers,
            "authentication_hint": transport.authentication_hint, "stages": results}


def observe():
    source = Path.home() / ".local/state/porota-rc6/releases" / EXPECTED["source_sha"] / "source"
    if (not 0 < os.getuid() == os.geteuid() or source.stat().st_uid != os.getuid()
            or not source.is_dir() or any(path.is_symlink() for path in (source, *source.parents))):
        raise ValueError("SOURCE_CUSTODY_REQUIRED")
    sys.path.insert(0, str(source))
    from co_market_sessions_hf6 import byma_paper_spot_open
    from iol_rest_readonly_rc6 import API, IOLRestError, IOLRestReadOnly
    from scripts.porota_rootless_host import DB_RELATIVE, Identity, database_snapshot, read_release_state, require
    from scripts.porota_rootless_jobs import verified_host

    root = Path("/opt/porota-trading")
    identity = Identity.current()
    _, current, _ = verified_host(root, identity)
    require(all(current.get(key) == value for key,value in EXPECTED.items())
            and current.get("market_provider") == "IOL_REST", "INSTALLED_RELEASE_MISMATCH")
    db = root / DB_RELATIVE
    before = database_snapshot(db)
    require(before == current["database"], "PAPER_DATABASE_IDENTITY")
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=.3)) as connection:
        connection.execute("PRAGMA query_only=ON")
        state = connection.execute("SELECT session_state FROM observer_state WHERE id=1").fetchone()
        archive = historical(connection)

    sample = {"state": "SKIPPED_SESSION_OPEN_OR_UNVERIFIED", "attempts": 0}
    if state == ("MARKET_CLOSED",) and not byma_paper_spot_open(datetime.now(timezone.utc)):
        config = identity.state / "attempts" / EXPECTED["attempt"] / "iol-rest.env"
        health = IOLRestReadOnly(identity.state / "iol-rest", config=root / ".env", allow_renew=False)
        mounted = IOLRestReadOnly(identity.state / "iol-rest", config=config, allow_renew=False)
        try:
            if health._credentials() != mounted._credentials():
                sample = {"state": "SKIPPED_ACCOUNT_BINDING", "attempts": 0}
            else:
                rejected_cache_renew_at = stamp("2026-11-28T22:49:53+00:00")
                wait_started = time.monotonic()
                cache_deadline = wait_started + 435
                cached = health._cached()
                while (not health._current(cached, time.time()) or cached["renew_at"] - time.time() < 75
                       or cached["renew_at"] <= rejected_cache_renew_at):
                    if time.monotonic() >= cache_deadline:
                        break
                    time.sleep(min(10, max(0, cache_deadline - time.monotonic())))
                    cached = health._cached()
                if (health._current(cached, time.time()) and cached["renew_at"] - time.time() >= 75
                        and cached["renew_at"] > rejected_cache_renew_at):
                    latest, _ = read_release_state(identity)
                    require(all(latest.get(key) == value for key,value in EXPECTED.items())
                            and database_snapshot(db) == before
                            and not byma_paper_spot_open(datetime.now(timezone.utc)), "RUNTIME_IDENTITY_CHANGED")
                    health.active = cached
                    initial_validity = round(cached["renew_at"] - time.time(), 3)
                    sample = sample_account(health, API, IOLRestError)
                    last_cache = health._cached()
                    sample["starting_local_bearer_validity_seconds"] = initial_validity
                    sample["ending_local_bearer_validity_seconds"] = round(cached["renew_at"] - time.time(), 3)
                    sample["cached_bearer_changed_during_sample"] = (
                        last_cache.get("access_token") != cached["access_token"] if last_cache else None)
                else:
                    sample = {"state": "SKIPPED_NO_ROTATED_BEARER", "attempts": 0}
                sample["account_config_matches_observer"] = True
                sample["elapsed_since_wait_started_seconds"] = round(time.monotonic() - wait_started, 3)
        except (IOLRestError, OSError):
            sample = {"state": "SKIPPED_CACHED_SESSION_UNAVAILABLE", "attempts": 0}
    after, _ = read_release_state(identity)
    require(all(after.get(key) == value for key,value in EXPECTED.items())
            and database_snapshot(db) == before, "RUNTIME_IDENTITY_CHANGED")
    return {"schema": SCHEMA, "state": "OBSERVED", **EXPECTED,
            "window": WINDOW, "observed_at": datetime.now(timezone.utc).isoformat(),
            "mode": before["paper_mode"], "real_orders_sent": before["real_orders_sent"],
            "read_only": True, "oauth_grants_sent": 0, "history": archive, "offhours_rest": sample}


def main():
    from scripts.porota_actions_host import connection, decode_receipt, require, ssh_run

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = {"schema": SCHEMA, "state": "NO_VERIFICADO"}
    try:
        source = Path(__file__).read_text(encoding="utf-8")
        payload = ("import json\nn={'__name__':'capacity_probe'}\n"
                   f"exec(compile({source!r},'capacity_probe.py','exec'),n)\n"
                   "try:\n print(json.dumps(n['observe'](), sort_keys=True))\n"
                   "except Exception as error:\n print(json.dumps({'state':'NO_VERIFICADO','error_type':type(error).__name__,'reason':str(error) if len(str(error)) < 100 and str(error).replace('_','').isupper() and str(error).replace('_','').isalnum() else 'HOST_READ_FAILED'}))\n")
        with connection(os.environ) as (ssh, _, _):
            process = ssh_run(ssh, ["/usr/bin/python3", "-I", "-B", "-"], data=payload.encode(), timeout=530)
        require(process.returncode == 0, "HOST_TRANSPORT_UNVERIFIED")
        observed = decode_receipt(process.stdout)
        if observed.get("state") == "NO_VERIFICADO":
            report["host_failure"] = observed
        require(observed.get("schema") == SCHEMA and observed.get("state") == "OBSERVED"
                and all(observed.get(key) == value for key,value in EXPECTED.items())
                and observed.get("read_only") is True and observed.get("mode") == "PRODUCTION_PAPER"
                and type(observed.get("real_orders_sent")) is int and observed["real_orders_sent"] == 0
                and type(observed.get("offhours_rest", {}).get("attempts")) is int
                and 0 <= observed["offhours_rest"]["attempts"] <= SAMPLE_SIZE, "RECEIPT_UNVERIFIED")
        report = observed
        return 0
    except (ValueError, OSError) as error:
        report["reason"] = "HOST_RECEIPT_UNVERIFIED"
        print("IOL capacity measurement incomplete")
        return 1
    finally:
        args.output.write_text(json.dumps(report, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())

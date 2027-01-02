#!/usr/bin/env python3
"""RC6 read-only operational snapshots for the private operations Site."""
from __future__ import annotations

import argparse
import json
from math import isfinite
import os
import subprocess
import sys
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import ak_byma_calendar as byma
from rc6_postclose_source_contract import (PENDING as EOD_PENDING,
                                          observe_close_source, postclose_eod_receipt,
                                          verified_current_source)
from co_market_sessions_hf6 import BYMA_PAPER_SPOT_OPEN
from rc6_report_numeric_contract import finite_report_number as _number
from bs_instrument_contracts import CASH_CURRENCIES

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
BASE_URL = os.getenv("RC6_SNAPSHOT_DASHBOARD_URL", "http://127.0.0.1:8000")
OUTPUT = Path(os.getenv("RC6_SNAPSHOT_OUTPUT", "data/paper_v17/snapshots/latest.json"))
MAX_OPERATIONS = 500
MAX_DECISIONS = 5000
COM19031_EFFECTIVE = datetime(2026, 11, 2).date()

def _request_state() -> dict:
    token = os.getenv("DASHBOARD_ACCESS_TOKEN", "")
    if not token:
        raise RuntimeError("DASHBOARD_ACCESS_TOKEN_NOT_AVAILABLE")
    request = urllib.request.Request(
        BASE_URL + "/api/observer/state",
        headers={"Authorization": "Bearer " + token, "Cache-Control": "no-cache"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise RuntimeError("OBSERVER_STATE_INVALID")
    return payload

def _local_day(value: object) -> str | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TZ)
        return parsed.astimezone(TZ).date().isoformat()
    except (TypeError, ValueError):
        return None

def _operation(row: dict) -> dict:
    currency = str(row.get("currency") or "").strip().upper()
    if currency not in CASH_CURRENCIES:
        currency = "NO_VERIFICADO"
    net_pnl = _number(row.get("net_pnl"))
    return {
        "symbol": row.get("symbol"),
        "type": "PAPER",
        "opened_at": row.get("opened_at"),
        "closed_at": row.get("closed_at"),
        "currency": currency,
        "net_pnl": net_pnl,
        # Backward-compatible field: it now means ARS only, never a mixed sum.
        "net_pnl_ars": net_pnl if currency == "ARS" else None,
        "decision_reason": row.get("close_reason") or "NO_CLOSE_REASON",
        "external_sources": [],
        "counterfactual": "INSUFFICIENT_EVIDENCE",
    }

def build_snapshot(phase: str, now: datetime, payload: dict,
                   *, eod_source: dict | None = None) -> dict:
    state = payload.get("state") if isinstance(payload.get("state"), dict) else {}
    closed = payload.get("closed") if isinstance(payload.get("closed"), list) else []
    decisions = payload.get("decisions") if isinstance(payload.get("decisions"), list) else []
    today = now.astimezone(TZ).date().isoformat()
    operations = [_operation(row) for row in closed if isinstance(row, dict) and _local_day(row.get("closed_at")) == today][:MAX_OPERATIONS]
    mode = state.get("mode")
    # A boolean, numeric-looking string or float is not a physical integer
    # counter. Do not normalize ambiguous API data into a false PAPER-safe 0.
    raw_real_orders = state.get("real_orders_sent")
    real_orders_sent = raw_real_orders if type(raw_real_orders) is int else None
    closed_pnl = [item["net_pnl"] for item in operations if item.get("net_pnl") is not None]
    pnl_by_currency = {}
    invalid_currencies = set()
    overflow_currencies = set()
    for item in operations:
        value = item.get("net_pnl")
        currency = str(item.get("currency") or "NO_VERIFICADO")
        if value is None:
            invalid_currencies.add(currency)
            continue
        if currency in overflow_currencies:
            continue
        total = pnl_by_currency.get(currency, 0.0) + value
        if not isfinite(total):
            overflow_currencies.add(currency)
        else:
            pnl_by_currency[currency] = total
    currency_unverified = any(item["currency"] == "NO_VERIFICADO" for item in operations)
    unverified_currencies = invalid_currencies | overflow_currencies
    if currency_unverified:
        # An unattributed amount may belong to any cash currency. A known
        # subtotal is not a verified total, even when its own values are valid.
        unverified_currencies |= set(pnl_by_currency) | {"NO_VERIFICADO"}
    pnl_by_currency = {
        currency: None if currency in unverified_currencies else round(pnl_by_currency[currency], 2)
        for currency in sorted(set(pnl_by_currency) | unverified_currencies)
    }
    complete_pnl = not invalid_currencies
    winners = sum(value > 0 for value in closed_pnl)
    losers = sum(value < 0 for value in closed_pnl)
    flat = sum(value == 0 for value in closed_pnl)
    metrics = {
        "closed_operations": len(operations),
        "net_pnl_by_currency": pnl_by_currency,
        "net_pnl_ars": None if currency_unverified else pnl_by_currency.get("ARS", 0.0),
        "winners": winners if complete_pnl else None,
        "losers": losers if complete_pnl else None,
        "breakeven": flat if complete_pnl else None,
        "win_rate_pct": round(winners * 100 / len(closed_pnl), 2) if complete_pnl and closed_pnl else None,
        "decisions_observed": min(len(decisions), MAX_DECISIONS),
    }
    alerts = []
    if invalid_currencies:
        alerts.append("CLOSED_OPERATION_PNL_UNVERIFIED")
    if overflow_currencies:
        alerts.append("CLOSED_PNL_AGGREGATE_UNVERIFIED")
    if mode != "PRODUCTION_PAPER":
        alerts.append("MODE_NOT_PRODUCTION_PAPER")
    if real_orders_sent != 0:
        alerts.append("REAL_ORDERS_NOT_ZERO_OR_UNVERIFIED")
    if currency_unverified:
        alerts.append("CLOSED_OPERATION_CURRENCY_MISSING")
    # EOD source evidence and PAPER ledger safety are independent assertions.
    # Postclose publication is provisional until exact-session PPI RAW proof;
    # this does not halt a healthy PAPER runtime or authorize any trade.
    eod_required = (phase == "postclose" and
                    now.astimezone(TZ).date() >= COM19031_EFFECTIVE)
    eod_observed = eod_source if isinstance(eod_source, dict) else {}
    eod_ready = verified_current_source(eod_observed, now) if eod_required else True
    status = ("INSUFFICIENT_EVIDENCE" if alerts else
              EOD_PENDING if not eod_ready else "VERIFIED")
    return {
        "schema_version": 2,
        "status": status,
        "phase": phase,
        "generated_at": now.astimezone(TZ).isoformat(),
        "source": "/api/observer/state",
        "mode": mode,
        "real_orders_sent": real_orders_sent,
        "paper_safety_status": "VERIFIED" if not alerts else "INSUFFICIENT_EVIDENCE",
        "postclose_eod_source": (eod_observed if eod_observed else {"state": EOD_PENDING})
        if eod_required else {"state": "NOT_APPLICABLE"},
        "summary": "Snapshot RC6 de solo lectura; métricas exclusivamente PAPER/SIMULATED.",
        "metrics": metrics,
        "operations": operations,
        "decision_count": metrics["decisions_observed"],
        "external_sources": [],
        "urgent_alerts": alerts,
    }

def write_snapshot(snapshot: dict, output: Path = OUTPUT) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".latest.", suffix=".json", dir=output.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            handle.write("\n")
        os.replace(temporary, output)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _run_read_only_worker(arguments, *, timeout):
    try:
        result = subprocess.run([sys.executable, "-B", *arguments],
                                capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return "NO_VERIFICADO"
    return "COMPLETED" if result.returncode == 0 else "NO_VERIFICADO"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("preopen", "postclose"), required=True)
    args = parser.parse_args()
    now = datetime.now(TZ)
    if not byma.es_dia_habil_operativo(now.date()):
        print(json.dumps({"schema_version": 1, "phase": args.phase, "status": "NOT_DUE", "read_only": True}, sort_keys=True))
        return 0
    try:
        preopen = args.phase == "preopen" and now.astimezone(TZ).time() < BYMA_PAPER_SPOT_OPEN
        preopen_freshness = (_run_read_only_worker(("-m", "rc6_preopen_freshness_audit"), timeout=15)
                             if preopen else "NOT_DUE")
        eod_receipt = None
        if args.phase == "postclose" and now.date() >= COM19031_EFFECTIVE:
            now, eod_receipt = observe_close_source(now, postclose_eod_receipt, lambda: datetime.now(TZ))
        snapshot = build_snapshot(args.phase, now, _request_state(), eod_source=eod_receipt)
        write_snapshot(snapshot)
        print(json.dumps({"schema_version": 1, "phase": args.phase, "status": snapshot["status"], "read_only": True,
                          "real_orders_sent": snapshot["real_orders_sent"],
                          "preopen_freshness_worker": preopen_freshness}, sort_keys=True))
        # Source AMBER degrades report truth, not operational PAPER health.
        return 0 if snapshot["status"] in {"VERIFIED", EOD_PENDING} else 2
    except Exception as exc:
        print(json.dumps({"schema_version": 1, "phase": args.phase, "status": "ERROR", "read_only": True, "error": type(exc).__name__}, sort_keys=True))
        return 2

if __name__ == "__main__":
    raise SystemExit(main())

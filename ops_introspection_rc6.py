#!/usr/bin/env python3
"""Introspección funcional horaria y bajo demanda de Porota RC6.

Lee el ledger y los estados del runtime; no cambia trading ni configuracion.
Puede encolar una alerta CRITICAL en el outbox PAPER mediante una opcion
explicita. Siempre conserva JSON/Markdown inmutables y un resumen ultimo.md.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sqlite3
import tempfile
from contextlib import nullcontext
from decimal import Decimal, DecimalException
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import ak_byma_calendar as calendar
from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_operational_market_profile import market_profile, UNKNOWN
from ch_empirical_learning import empirical_expectancy
from ci_operational_context import breadth_observation, sector_observation
from rc6_trader_dashboard.projection import decimal_amount
from _version import VERSION

TZ = ZoneInfo("America/Argentina/Buenos_Aires")
DB = os.getenv("PAPER_V17_DB_PATH", "/app/data/paper_v17/observer_v17.db")
OUT = Path(os.getenv("INTROSPECTION_DIR", "/app/data/introspection"))
MAX_HOLD = int(os.getenv("PAPER_MAX_HOLD_MINUTES", "360"))
# Same operational freshness window used by the Deploy V2 observer postflight.
MARKET_DATA_FRESHNESS_SECONDS = 300
HOTFIX_TAG = VERSION.rsplit("-", 1)[-1].upper()
FILE_TAG = HOTFIX_TAG.lower()


def non_negative_age_seconds(now: datetime, heartbeat_at: str | None) -> float | None:
    """Return a monotonic presentation age even during concurrent updates.

    A worker can commit a heartbeat a few milliseconds after this snapshot took
    its ``now`` value.  That clock race must not be exposed as a negative age.
    """
    if not heartbeat_at:
        return None
    try:
        observed = datetime.fromisoformat(str(heartbeat_at).replace("Z", "+00:00"))
        if observed.tzinfo is None:
            observed = observed.replace(tzinfo=TZ)
        return max(0.0, (now - observed.astimezone(TZ)).total_seconds())
    except (ValueError, TypeError):
        return None


def strict_age_seconds(now: datetime, heartbeat_at: str | None) -> float | None:
    """Safety gates must reject future and timezone-free heartbeat values."""
    try:
        observed=datetime.fromisoformat(str(heartbeat_at).replace('Z','+00:00'))
        if observed.tzinfo is None:
            return None
        age=(now-observed.astimezone(TZ)).total_seconds()
        return age if age>=0 else None
    except (ValueError, TypeError):
        return None


def should_warn_no_usd_operations(session_state: str | None, currencies: list[dict]) -> bool:
    """Only expect intraday USD activity while the market is actually open."""
    if str(session_state or "").upper() != "MARKET_OPEN":
        return False
    return not any(
        row.get("currency") in {"USD", "USD_MEP", "USD_CCL"}
        for row in (currencies or [])
    )


def open_market_findings(observer, *, now, decisions, rate_limited=False, iol_health=None):
    # Unknown source is critical even outside the wheel. A retired provider
    # cannot supply current health or conceal missing source configuration.
    if observer.get("market_provider") == UNKNOWN:
        return ["market_provider_unverified"], []
    # Use the audited calendar even during BOOT_CALENDAR or gateway recovery.
    if byma_paper_spot_phase(now) != "OPEN":
        return [], []
    data_age = strict_age_seconds(now, observer.get("last_market_data_at"))
    fresh = data_age is not None and data_age <= MARKET_DATA_FRESHNESS_SECONDS
    if iol_health is not None:
        auth = iol_health.get("IOL_REST_AUTH", {})
        auth_age = strict_age_seconds(now, auth.get("checked_at"))
        if auth_age is None or auth_age > MARKET_DATA_FRESHNESS_SECONDS:
            return ["iol_auth_unverified_during_open_market"], []
        if auth.get("state") == "ROJO":
            return ["iol_auth_unavailable_during_open_market"], []
        if auth.get("state") != "VERDE":
            return ["iol_auth_unverified_during_open_market"], []
        market = iol_health.get("IOL_REST_MARKETDATA", {})
        market_age = strict_age_seconds(now, market.get("last_success_at"))
        if not fresh or market_age is None or market_age > MARKET_DATA_FRESHNESS_SECONDS:
            reason = "iol_current_book_rate_limited" if rate_limited else "iol_current_book_stale"
            return [reason], []
    elif observer.get("ppi_auth") != "OK":
        return ["ppi_auth_unavailable_during_open_market"], []
    elif not fresh:
        reason = "ppi_current_book_rate_limited" if rate_limited else "ppi_current_book_stale"
        return [reason], []
    return [], ["no_decisions_during_open_market"] if decisions == 0 else []


def connect(readonly=True):
    target = f"file:{DB}?mode=ro" if readonly else DB
    c = sqlite3.connect(target, uri=readonly, timeout=10)
    c.row_factory = sqlite3.Row
    if readonly:
        c.execute("PRAGMA query_only=ON")
    return c


def table(c, name):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())


def one(c, sql, params=(), default=0):
    row = c.execute(sql, params).fetchone()
    return row[0] if row and row[0] is not None else default


def rows(c, sql, params=()):
    return [dict(r) for r in c.execute(sql, params)]


def _caucion_offer_evidence(connection, now, provider):
    # Use only the active, exact source. The historical PPI reader remains
    # available for pre-cutover replay but is not current IOL evidence.
    evidence = {"offer_checked_at": now.isoformat(), "complete_offers": None}
    if provider == UNKNOWN:
        return dict(evidence, state=UNKNOWN)
    if provider == "IOL_REST":
        from rc6_caucion_repo_book import iol_offers_from_store

        snapshot = SimpleNamespace(path=Path(DB), connect=lambda: nullcontext(connection))
        try:
            offers, errors = iol_offers_from_store(snapshot, at=now, connection=connection)
        except (sqlite3.Error, ValueError, OSError):
            return dict(evidence, state=UNKNOWN)
        if not offers and errors:
            return dict(evidence, offer_rejections=errors,
                        state=errors[0] if len(errors) == 1 else UNKNOWN)
    else:
        from di_caucion_cash_sweep_runtime_hf6 import offers_from_store

        # Historical read only; do not construct a PaperStore.
        snapshot = SimpleNamespace(connect=lambda: nullcontext(connection))
        try:
            offers, errors = offers_from_store(snapshot, now=now)
        except sqlite3.Error:
            return dict(evidence, state=UNKNOWN)
        if errors == ["CAUCION_LIVE_BOOK_MISSING"]:
            return dict(evidence, state="CAUCION_LIVE_BOOK_MISSING")
    return dict(evidence, complete_offers=len(offers), offer_rejections=errors, state=(
        "CURRENT_OFFERS_OBSERVED" if offers else "NO_CURRENT_VALID_OFFER"))


def _strict_pnl_sum(values):
    """Never manufacture a zero from corrupt or non-representable PAPER PnL."""
    total = Decimal(0)
    try:
        for value in values:
            amount = decimal_amount(value)
            if amount is None:
                return None
            as_float = float(amount)
            if not math.isfinite(as_float) or (as_float == 0 and amount != 0):
                return None
            total += amount
        projected = float(total)
        if not math.isfinite(projected) or (projected == 0 and total != 0):
            return None
        return projected
    except (DecimalException, OverflowError, ValueError):
        return None


def _closed_pnl_today(c, day):
    values = []
    currencies = set()
    for row in c.execute("""SELECT currency,net_pnl FROM paper_positions
      WHERE status='CLOSED' AND julianday(closed_at)>=julianday(?)""", (day,)):
        currency = row["currency"]
        if not isinstance(currency, str) or not currency.strip():
            return None, ["closed_pnl_unverified"]
        currencies.add(currency.strip().upper())
        values.append(row["net_pnl"])
    value = _strict_pnl_sum(values)
    if value is None:
        return None, ["closed_pnl_unverified"]
    if len(currencies) > 1:
        return None, ["closed_pnl_mixed_currency_unverified"]
    return value, []


def _currencies_today(c, day):
    grouped = {}
    for row in c.execute("""SELECT currency,status,net_pnl FROM paper_positions
      WHERE julianday(opened_at)>=julianday(?)""", (day,)):
        key = (row["currency"], row["status"])
        group = grouped.setdefault(key, {"values": [], "count": 0, "invalid": False})
        group["count"] += 1
        if not isinstance(row["currency"], str) or not row["currency"].strip():
            group["invalid"] = True
        if row["status"] not in {"OPEN", "CLOSED", "CANCELLED_ADMIN"}:
            group["invalid"] = True
        if row["status"] in {"OPEN", "CANCELLED_ADMIN"}:
            if row["net_pnl"] is not None:
                group["invalid"] = True
            group["values"].append("0")
        else:
            group["values"].append(row["net_pnl"])
    result = []
    invalid = False
    for (currency, status), group in sorted(
        grouped.items(), key=lambda item: (str(item[0][0] or ""), str(item[0][1] or ""))
    ):
        amount = None if group["invalid"] else _strict_pnl_sum(group["values"])
        invalid |= amount is None
        result.append({"currency": currency, "status": status,
                       "count": group["count"], "net_pnl": amount})
    return result, (["currency_pnl_unverified"] if invalid else [])


def pending_closed_eod_over_hold(c, now, observer):
    """Only an exact, supervised EOD carry can contextualize wall-clock hold.

    The raw count remains visible. Any missing clock, PAPER gate, intent or
    worker health leaves the excess CRITICAL instead of silently downgrading.
    """
    if (observer.get('mode') != 'PRODUCTION_PAPER' or
            type(observer.get('real_orders_sent')) is not int or
            observer['real_orders_sent'] != 0 or
            observer.get('session_state') not in {'CLOSED','MARKET_CLOSED'} or
            now.year not in calendar.ANIOS_AUDITADOS or
            strict_age_seconds(now, observer.get('heartbeat_at')) is None or
            strict_age_seconds(now, observer.get('heartbeat_at')) > 60):
        return 0
    try:
        if byma_paper_spot_phase(now) != 'CLOSED':
            return 0
        for name, valid_states in (('paper_supervisor_state', {'RUNNING'}),
                                   ('paper_exit_reader_state', {'WAITING_MARKET'})):
            row=c.execute(f'SELECT state,heartbeat_at FROM {name} WHERE id=1').fetchone()
            if (not row or row['state'] not in valid_states or
                    strict_age_seconds(now,row['heartbeat_at']) is None or
                    strict_age_seconds(now,row['heartbeat_at']) > 20):
                return 0
        return one(c, """SELECT COUNT(*) FROM paper_positions p
            JOIN paper_exit_intents x USING(paper_id)
            WHERE p.status='OPEN' AND (julianday(?) - julianday(p.opened_at))*1440>?
              AND x.state='EXIT_PENDING_MARKET_CLOSED' AND x.cause='EOD_PAPER'""",
                   (now.isoformat(),MAX_HOLD))
    except (sqlite3.Error, OSError, ValueError):
        return 0


def hold_excess_findings(raw, pending):
    pending=max(0,min(raw,pending))
    return ([f'open_over_max_hold={raw-pending}'] if raw>pending else [],
            [f'open_over_max_hold_pending_market_closed={pending}'] if pending else [])


def atomic_text(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _ingestion_counts(c):
    """Exact historical totals, one aggregate per table in the same snapshot."""
    history = {"last_market_date": None, "last_download": None,
               "instruments": 0, "rows": 0}
    if table(c, "production_history"):
        history = dict(c.execute("""SELECT MAX(date_to) last_market_date,
          MAX(downloaded_at) last_download,
          COUNT(*) FILTER (WHERE row_count>0) instruments,
          COALESCE(SUM(row_count),0) rows FROM production_history""").fetchone())
    candles = {"candle_versions": 0, "latest_candle_known_at": None}
    if table(c, "candle_versions"):
        candles = dict(c.execute("""SELECT COUNT(*) candle_versions,
          MAX(known_at) latest_candle_known_at FROM candle_versions""").fetchone())
    return {"sources": rows(c, "SELECT source,status,last_attempt_at,last_success_at,items,detail FROM source_sync ORDER BY source") if table(c,"source_sync") else [],
            **history,
            "raw": one(c, "SELECT COUNT(*) FROM historical_raw_archive") if table(c,"historical_raw_archive") else 0,
            **candles}


def _hourly_gate_counts(c, hour):
    return dict(c.execute("""SELECT COUNT(*) evaluated_1h,
      COUNT(*) FILTER (WHERE final_result='BLOCKED') blocked_1h,
      COUNT(*) FILTER (WHERE final_result='OPENED_SIMULATED') opened_1h
      FROM trade_gate_evaluations WHERE julianday(evaluated_at)>=julianday(?)
      """, (hour,)).fetchone())


def _hourly_scalping_counts(c, hour):
    if not table(c, "scalping_candidates"):
        return {"evaluated_1h": 0, "rejected_1h": 0, "approved_1h": 0}
    return dict(c.execute("""SELECT COUNT(*) evaluated_1h,
      COUNT(*) FILTER (WHERE action<>'BUY_CANDIDATE') rejected_1h,
      COUNT(*) FILTER (WHERE action='BUY_CANDIDATE') approved_1h
      FROM scalping_candidates WHERE julianday(evaluated_at)>=julianday(?)
      """, (hour,)).fetchone())


def _market_regime_rows(c, day):
    # A single ordered partition, with an explicit full frame, preserves the
    # first/last trade (including timestamp ties by id) without sorting the
    # entire qualifying tape twice and then grouping it a third time.
    return rows(c, """WITH ranked AS (
      SELECT symbol,currency,FIRST_VALUE(last) OVER tape first_price,
        LAST_VALUE(last) OVER tape last_price,ROW_NUMBER() OVER tape first_rank
      FROM market_snapshots WHERE last_kind='TRADE' AND CAST(last AS REAL)>0
        AND julianday(COALESCE(trade_at,observed_at))>=julianday(?)
      WINDOW tape AS (PARTITION BY symbol,currency
        ORDER BY julianday(COALESCE(trade_at,observed_at)),id
        ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING)
    ) SELECT symbol,currency,first_price,last_price FROM ranked
      WHERE first_rank=1 ORDER BY symbol,currency""", (day,))


def _sector_positions(c):
    open_positions = rows(c, """SELECT paper_id,symbol,asset_class,market,currency,settlement
      FROM paper_positions WHERE status='OPEN' ORDER BY opened_at""")
    # The catalog's five-column primary key supports these precise lookups.
    # A semi-join avoids duplicating metadata for multiple positions in the
    # same identity, and avoids parsing every instrument in the full catalog.
    catalog = rows(c, """SELECT ticker,instrument_type,market,currency,settlement,metadata_json
      FROM financial_instrument_catalog WHERE status='AVAILABLE'
        AND (ticker,instrument_type,market,currency,settlement) IN (
          SELECT symbol,asset_class,market,currency,settlement
          FROM paper_positions WHERE status='OPEN')""") if table(c, "financial_instrument_catalog") else []
    sector_by_identity = {}
    for item in catalog:
        try:
            raw = json.loads(item.get("metadata_json") or "{}")
        except (TypeError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        values = {str(raw.get(key)).strip() for key in
                  ("sector", "industry", "sectorName", "industryName")
                  if raw.get(key) not in (None, "")}
        key = (item.get("ticker"), item.get("instrument_type"), item.get("market"),
               item.get("currency"), item.get("settlement"))
        if len(values) == 1:
            sector_by_identity[key] = values.pop()
    positions = []
    for position in open_positions:
        key = (position.get("symbol"), position.get("asset_class"), position.get("market"),
               position.get("currency"), position.get("settlement"))
        positions.append(dict(position, sector=sector_by_identity.get(key)))
    return positions

def collect():
    now = datetime.now(TZ)
    market_open = byma_paper_spot_phase(now) == "OPEN"
    provider = market_profile(now)
    iol = provider == "IOL_REST"
    ppi = provider == "PPI"
    hour = (now-timedelta(hours=1)).isoformat()
    day = datetime.combine(now.date(), datetime.min.time(), TZ).isoformat()
    result = {"version": VERSION, "hotfix": HOTFIX_TAG,
              "timestamp": now.isoformat(timespec="seconds"), "warnings": [], "anomalies": [],
              "quick_check": "DELEGATED_TO_RC6_FULL_DB_INTEGRITY",
              "quick_check_executed": False}
    with connect() as c:
        c.execute("BEGIN")
        observer = dict(c.execute("SELECT * FROM observer_state WHERE id=1").fetchone() or {})
        result["observer"] = {k: observer.get(k) for k in (
            "mode", "process_state", "session_state", "ppi_auth", "heartbeat_at",
            "last_market_data_at", "real_orders_sent", "http_allowed", "http_blocked")}
        result["observer"]["market_provider"] = provider
        iol_health = {} if iol else None
        rate_limited = False
        if iol and market_open:
            if table(c, "api_health"):
                iol_health = {row["component"]: row for row in rows(c, """
                    SELECT component,state,checked_at,last_success_at FROM api_health
                    WHERE component IN ('IOL_REST_AUTH','IOL_REST_MARKETDATA') AND source='IOL REST'
                    """)}
            recent = (now - timedelta(seconds=MARKET_DATA_FRESHNESS_SECONDS)).isoformat()
            rate_limited = bool(one(c, """SELECT 1 FROM paper_events
                WHERE event_type='DATA_ERROR' AND detail GLOB '*: IOL_HTTP_429'
                  AND julianday(event_at) BETWEEN julianday(?) AND julianday(?) LIMIT 1
                """, (recent, now.isoformat())))
        elif ppi and market_open and table(c, "api_health"):
            probe = c.execute("""SELECT checked_at,detail FROM api_health
                WHERE component='PPI_DIRECT_REST_RECOVERY'""").fetchone()
            if probe:
                age = strict_age_seconds(now, probe[0])
                rate_limited = (age is not None and age <= MARKET_DATA_FRESHNESS_SECONDS
                    and str(probe[1]).rsplit(";reason=", 1)[-1] in {
                        "PPI_NATIVE_HTTP_429", "PPI_DIRECT_PROVIDER_429_BREAKER"})
        manifest_path=Path(DB).parents[1]/"operation_mode.json"
        try: result["manifest"]=json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError,ValueError,TypeError): result["manifest"]={}
        if result["manifest"].get("mode") != result["observer"].get("mode"):
            result["anomalies"].append("manifest_observer_mode_mismatch")
        if result["observer"].get("mode") != "PRODUCTION_PAPER":
            result["anomalies"].append("paper_mode_unverified")
        pnl_today, pnl_findings = _closed_pnl_today(c, day)
        result["anomalies"].extend(pnl_findings)
        result["trading"] = {
            "decisions_1h": one(c, "SELECT COUNT(*) FROM paper_decisions WHERE julianday(decided_at)>=julianday(?)", (hour,)),
            # _open registra PAPER_FILLED_BUY para toda apertura, incluida la
            # de scalping. SCALPING_PAPER_FILLED_BUY es una etiqueta adicional
            # del mismo fill y sumarla duplicaría la compra.
            "buys_1h": one(c, "SELECT COUNT(*) FROM paper_events WHERE event_type='PAPER_FILLED_BUY' AND julianday(event_at)>=julianday(?)", (hour,)),
            "sells_1h": one(c, "SELECT COUNT(*) FROM paper_events WHERE event_type='PAPER_FILLED_SELL' AND julianday(event_at)>=julianday(?)", (hour,)),
            "open": one(c, "SELECT COUNT(*) FROM paper_positions WHERE status='OPEN'"),
            "closed_today": one(c, "SELECT COUNT(*) FROM paper_positions WHERE status='CLOSED' AND julianday(closed_at)>=julianday(?)", (day,)),
            "net_pnl_today": pnl_today,
        }
        result["reasons_1h"] = rows(c, """SELECT reason,COUNT(*) count FROM paper_decisions
          WHERE julianday(decided_at)>=julianday(?) GROUP BY reason ORDER BY count DESC LIMIT 8""", (hour,))
        coherence = {
            "orphan_fills": one(c, """SELECT COUNT(*) FROM paper_fills f LEFT JOIN
              paper_positions p USING(paper_id) WHERE p.paper_id IS NULL"""),
            "open_without_buy": one(c, """SELECT COUNT(*) FROM paper_positions p
              WHERE p.status='OPEN' AND NOT EXISTS(SELECT 1 FROM paper_fills f
              WHERE f.paper_id=p.paper_id AND f.side='BUY_SIMULATED')"""),
            "closed_without_sell": one(c, """SELECT COUNT(*) FROM paper_positions p
              WHERE p.status='CLOSED' AND NOT EXISTS(SELECT 1 FROM paper_fills f
              WHERE f.paper_id=p.paper_id AND f.side='SELL_SIMULATED')"""),
            "open_without_exit_intent": one(c, """SELECT COUNT(*) FROM paper_positions p
              LEFT JOIN paper_exit_intents x USING(paper_id)
              WHERE p.status='OPEN' AND x.paper_id IS NULL""") if table(c,"paper_exit_intents") else 0,
            "open_over_max_hold": one(c, """SELECT COUNT(*) FROM paper_positions
              WHERE status='OPEN' AND (julianday('now')-julianday(opened_at))*1440>?""", (MAX_HOLD,)),
        }
        result["coherence"] = coherence
        for key, value in coherence.items():
            if value and key != 'open_over_max_hold':
                result["anomalies"].append(f"{key}={value}")
        if coherence['open_over_max_hold']:
            pending=min(coherence['open_over_max_hold'],
                        pending_closed_eod_over_hold(c,now,observer))
            coherence['open_over_max_hold_pending_market_closed']=pending
            anomalies,warnings=hold_excess_findings(coherence['open_over_max_hold'],pending)
            result['anomalies'].extend(anomalies)
            result['warnings'].extend(warnings)
        result["workers"] = {}
        for name, source in (("supervisor","paper_supervisor_state"),
                             ("exit_reader","paper_exit_reader_state"),
                             ("telegram","paper_notification_worker"),
                             ("candles","candle_worker_state"),
                             ("scalping","intraday_scalping_worker_state"),
                             ("caucion_cash_sweep","paper_caucion_cash_sweep_state")):
            if table(c, source):
                row = dict(c.execute(f"SELECT * FROM {source} WHERE id=1").fetchone() or {})
                selected={k: row.get(k) for k in ("state","heartbeat_at","detail")}
                if name == "caucion_cash_sweep":
                    selected["code"] = row.get("code")
                    selected["last_attempt_at"] = row.get("last_attempt_at")
                selected["heartbeat_age_seconds"] = non_negative_age_seconds(
                    now, row.get("heartbeat_at")
                )
                result["workers"][name] = selected
            else:
                result["workers"][name] = {"state":"NOT_INSTALLED","heartbeat_at":None,"detail":""}
        result["ingestion"] = _ingestion_counts(c)
        result["economics"] = {
            **_hourly_gate_counts(c, hour),
            "health": rows(c, "SELECT component,state,checked_at,last_success_at,detail FROM api_health WHERE component LIKE 'PAPER_ECONOMIC%' ORDER BY checked_at DESC") if table(c,"api_health") else [],
        }
        result["gate_contradictions_1h"] = rows(c, """SELECT decision_key,symbol,final_result,
          technical_gate,patrimonial_gate,detail_json FROM trade_gate_evaluations
          WHERE julianday(evaluated_at)>=julianday(?) AND final_result='OPENED_SIMULATED'
          AND (technical_gate<>'APPROVE' OR patrimonial_gate<>'APPROVE')""",(hour,))
        if result["gate_contradictions_1h"]:
            result["anomalies"].append("gate_contradiction_opened_simulated")
        result["currencies_today"], currency_findings = _currencies_today(c, day)
        result["anomalies"].extend(currency_findings)
        closed_sample = rows(c, """WITH ranked AS (
          SELECT status,currency,net_pnl,
            ROW_NUMBER() OVER (PARTITION BY currency ORDER BY julianday(closed_at) DESC,paper_id DESC) sample_rank
          FROM paper_positions WHERE status='CLOSED'
        ) SELECT status,currency,net_pnl FROM ranked WHERE sample_rank<=100
          ORDER BY currency,sample_rank""")
        try:
            result["learning_expectancy"] = empirical_expectancy(closed_sample, minimum_sample=30)
        except (ValueError, TypeError, DecimalException, OverflowError):
            result["learning_expectancy"] = []
            result["anomalies"].append("learning_expectancy_unverified")
        result["scalping"] = {
            **_hourly_scalping_counts(c, hour),
            "paper_positions_today": one(c,"SELECT COUNT(*) FROM paper_positions WHERE julianday(opened_at)>=julianday(?) AND features_json LIKE '%SCALPING_PAPER%'",(day,)),
        }
        result["currency_funnel"] = rows(c, """SELECT currency,
          COUNT(DISTINCT symbol) observed_symbols,
          MAX(observed_at) last_observed_at
          FROM market_snapshots WHERE julianday(observed_at)>=julianday(?)
          GROUP BY currency ORDER BY currency""", (day,))
        regime_rows = _market_regime_rows(c, day)
        result["market_regime_observation"] = breadth_observation(regime_rows, minimum_symbols=4)
        result["sector_concentration"] = sector_observation(_sector_positions(c))
        result["ppi_errors_1h"] = [] if not ppi else rows(c, """SELECT event_type,detail,COUNT(*) count FROM paper_events
          WHERE julianday(event_at)>=julianday(?) AND event_type IN ('DATA_ERROR','EXIT_BOOK_ERROR',
          'EXIT_READER_LOGIN_ERROR','EXIT_READER_SESSION_INVALID','PPI_SESSION_INVALID')
          GROUP BY event_type,detail ORDER BY count DESC LIMIT 20""", (hour,))
        result["ppi_logins_1h"] = rows(c, """SELECT detail,COUNT(*) count,
          MIN(event_at) first_at,MAX(event_at) last_at FROM paper_events
          WHERE julianday(event_at)>=julianday(?) AND event_type='PPI_LOGIN'
          GROUP BY detail ORDER BY detail""", (hour,))
        coverage = (dict(c.execute("""SELECT declared,queries,observed_count,discovery_status
          FROM catalog_family_coverage WHERE instrument_type='CAUCIONES'""").fetchone() or {})
          if table(c, "catalog_family_coverage") else {})
        observed_cauciones = one(c, """SELECT COUNT(*) FROM financial_instrument_catalog
          WHERE instrument_type='CAUCIONES' AND status='AVAILABLE'""") if table(c, "financial_instrument_catalog") else 0
        placed_today = one(c, """SELECT COUNT(*) FROM paper_cauciones
          WHERE julianday(opened_at)>=julianday(?)""", (day,)) if table(c, "paper_cauciones") else 0
        result["caucion_readiness"] = {
            "declared": coverage.get("declared"),
            "queries": coverage.get("queries", 0),
            "observed_contracts": observed_cauciones,
            "placed_today": placed_today,
            **_caucion_offer_evidence(c, now, provider),
        }
        coverage_rows = rows(c, """SELECT instrument_type,declared,queries,observed_count,
          ready_paper_count,discovery_status,checked_at FROM catalog_family_coverage
          ORDER BY instrument_type""") if table(c, "catalog_family_coverage") else []
        capability_rows = rows(c, """SELECT instrument_type,capability,COUNT(*) count
          FROM financial_instrument_catalog WHERE status='AVAILABLE'
          GROUP BY instrument_type,capability ORDER BY instrument_type,capability""") if table(c, "financial_instrument_catalog") else []
        capabilities = {}
        for item in capability_rows:
            capabilities.setdefault(item["instrument_type"], []).append(
                {"capability": item["capability"], "count": item["count"]})
        result["family_readiness"] = [
            dict(item, capabilities=capabilities.get(item["instrument_type"], []),
                 ready_paper_count_scope="CATALOG_CENSUS_AT_CHECKED_AT",
                 excluded_by_default=False)
            for item in coverage_rows
        ]
        result["telegram"] = ({r["state"]: r["count"] for r in rows(c,
          "SELECT state,COUNT(*) count FROM paper_notification_outbox GROUP BY state")}
          if table(c,"paper_notification_outbox") else {})
        db_path = Path(DB)
        usage = shutil.disk_usage(db_path.parent)
        result["storage"] = {
            "filesystem_total": usage.total, "filesystem_used": usage.used,
            "filesystem_free": usage.free,
            "filesystem_used_pct": round(usage.used / usage.total * 100, 2) if usage.total else None,
            "database_bytes": db_path.stat().st_size if db_path.exists() else None,
            "wal_bytes": Path(str(db_path)+"-wal").stat().st_size if Path(str(db_path)+"-wal").exists() else 0,
        }
        publication_path = Path(DB).parents[1] / "introspection_publish/publication_status.json"
        try:
            publication = json.loads(publication_path.read_text(encoding="utf-8"))
            if not isinstance(publication, dict):
                raise ValueError("INVALID_PUBLICATION_STATUS")
            result["github_publication"] = {key: publication.get(key) for key in (
                "status", "recorded_at", "branch", "day", "detail", "retention_days")}
        except (OSError, ValueError, TypeError):
            result["github_publication"] = {
                "status": "NOT_RECORDED", "recorded_at": None,
                "branch": "runtime-observability", "day": None,
                "detail": None, "retention_days": 90,
            }
    counter = result["observer"].get("real_orders_sent")
    if type(counter) is not int:
        result["anomalies"].append("real_orders_sent_unverified")
    elif counter != 0:
        result["anomalies"].append("real_orders_sent_nonzero")
    anomalies, warnings = open_market_findings(result["observer"], now=now,
        decisions=result["trading"]["decisions_1h"], rate_limited=rate_limited, iol_health=iol_health)
    result["anomalies"].extend(anomalies)
    result["warnings"].extend(warnings)
    if result["ppi_errors_1h"]:
        result["warnings"].append("ppi_errors_last_hour")
    if result["market_regime_observation"]["state"] == "BEARISH_BREADTH":
        result["warnings"].append("market_regime_alert_only")
    if result["github_publication"].get("status") in {"FAILED", "NOT_RECORDED"}:
        result["warnings"].append("github_introspection_publication_" +
                                  str(result["github_publication"].get("status")).lower())
    if market_open:
        for name,item in result["workers"].items():
            age=item.get("heartbeat_age_seconds")
            if age is None or age > (300 if name=="scalping" else 60):
                result["anomalies"].append(f"worker_stale:{name}")
    if should_warn_no_usd_operations(
        result["observer"].get("session_state"), result["currencies_today"]
    ):
        result["warnings"].append("no_usd_operations_today")
    return result


def previous():
    files = sorted(OUT.glob("porota_introspection_hf*_*.json")) if OUT.exists() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def compare(current, old):
    if not old:
        return [f"Primer snapshot {HOTFIX_TAG}; sin comparación anterior."]
    changes = []
    for key in ("open", "closed_today", "net_pnl_today"):
        before = old.get("trading", {}).get(key)
        after = current["trading"][key]
        if before != after:
            changes.append(f"trading.{key}: {before} -> {after}")
    if current["ingestion"]["rows"] != old.get("ingestion", {}).get("rows"):
        changes.append(f"ingestion.rows: {old.get('ingestion',{}).get('rows')} -> {current['ingestion']['rows']}")
    return changes or ["Sin cambios funcionales contra el snapshot anterior."]


def verdict(result):
    if result["anomalies"]:
        return "CRITICAL"
    if result["warnings"]:
        return "WARN"
    return "OK"


def enqueue_critical(result, stamp):
    if result["verdict"] != "CRITICAL":
        return False
    labels = {
        "market_provider_unverified": "No está verificada la fuente de mercado operativa.",
        "ppi_auth_unavailable_during_open_market": "PPI perdió la sesión durante la rueda.",
        "ppi_current_book_rate_limited": "PPI devolvió HTTP 429 y falta un par Current/Book fresco.",
        "ppi_current_book_stale": "Falta un par Current/Book fresco de PPI durante la rueda.",
        "iol_auth_unverified_during_open_market": "Falta evidencia reciente de la sesión IOL REST durante la rueda.",
        "iol_auth_unavailable_during_open_market": "El Gateway de IOL REST informó un problema de sesión o conexión durante la rueda.",
        "iol_current_book_rate_limited": "IOL REST devolvió HTTP 429 y falta un par Current/Book fresco.",
        "iol_current_book_stale": "Falta un par Current/Book fresco de IOL REST durante la rueda.",
    }
    body = "🔴 POROTA — INTROSPECCIÓN CRÍTICA\n" + "\n".join(
        labels.get(code, code) for code in result["anomalies"][:8])
    with connect(readonly=False) as c:
        if not table(c, "paper_notification_outbox"):
            return False
        event_key = f"introspection-{FILE_TAG}:{stamp}"
        # Retain distinct report stamps and exact body handling. An exact
        # replay must not allocate another AUTOINCREMENT id or dirty the WAL.
        return bool(c.execute("""INSERT OR IGNORE INTO paper_notification_outbox
          (event_key,kind,body,priority,created_at,next_attempt_at)
          SELECT ?,?,?,?,?,? WHERE NOT EXISTS (
            SELECT 1 FROM paper_notification_outbox WHERE event_key=?)""",
          (event_key, "INTROSPECTION", body[:3000], 0,
           result["timestamp"], result["timestamp"], event_key)).rowcount)


def render(result):
    t, i = result["trading"], result["ingestion"]
    publication = result.get("github_publication", {})
    lines = [f"# POROTA — INTROSPECCIÓN {HOTFIX_TAG} — {result['timestamp']}",
             f"## {result['verdict']}", "",
             f"- Motor: {result['observer'].get('process_state')} / {result['observer'].get('session_state')}",
             f"- Órdenes reales: {result['observer'].get('real_orders_sent')}",
             f"- SQLite: {result['quick_check']}",
             f"- Decisiones última hora: {t['decisions_1h']}",
             f"- Compras / ventas última hora: {t['buys_1h']} / {t['sells_1h']}",
             f"- Posiciones abiertas / cerradas hoy: {t['open']} / {t['closed_today']}",
             f"- PnL neto hoy: {t['net_pnl_today'] if t['net_pnl_today'] is not None else 'NO_VERIFICADO'}",
             f"- Histórico: {i['instruments']} instrumentos / {i['rows']} filas",
             f"- Último dato bursátil: {i['last_market_date']}",
             f"- Última descarga: {i['last_download']}", "",
             f"- Última versión de vela conocida: {i['latest_candle_known_at']}",
             ("- Scalping última hora: "
              f"evaluados {result['scalping']['evaluated_1h']} / "
              f"rechazados {result['scalping']['rejected_1h']} / "
              f"aprobados {result['scalping']['approved_1h']} / "
              f"fills PAPER hoy {result['scalping']['paper_positions_today']}"),
             f"- Disco usado: {result['storage']['filesystem_used_pct']}%", "",
             ("- GitHub observabilidad: "
              f"{publication.get('status')} / {publication.get('recorded_at')} / "
              f"retención {publication.get('retention_days',90)} días"), "",
             "## Cambios"] + [f"- {x}" for x in result["changes"]]
    if result["warnings"]:
        lines += ["", "## Advertencias"] + [f"- {x}" for x in result["warnings"]]
    if result["anomalies"]:
        lines += ["", "## Anomalías"] + [f"- {x}" for x in result["anomalies"]]
    return "\n".join(lines)+"\n"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--enqueue-critical", action="store_true")
    args = parser.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    result = collect()
    result["changes"] = compare(result, previous())
    result["verdict"] = verdict(result)
    stamp = datetime.now(TZ).strftime("%Y%m%d_%H%M%S_%f")
    if args.enqueue_critical:
        result["telegram_enqueued"] = enqueue_critical(result, stamp)
    json_path = OUT / f"porota_introspection_{FILE_TAG}_{stamp}.json"
    md_path = OUT / f"porota_introspection_{FILE_TAG}_{stamp}.md"
    atomic_text(json_path, json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    text = render(result)
    atomic_text(md_path, text)
    atomic_text(OUT / f"ultimo_{FILE_TAG}.md", text)
    print(text, end="")
    return 2 if result["verdict"] == "CRITICAL" else 0


if __name__ == "__main__":
    raise SystemExit(main())

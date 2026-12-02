"""Bounded aggregate readout for the ten RC6 families on installed release 236.

families(db, data_root) accepts the verified host wrapper's read-only SQLite
connection inside its existing read transaction. Only SELECT/PRAGMA reads and
the release's authenticated-by-digest local SHADOW reader are used.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from time import monotonic

_FAMILIES = ("ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES",
             "OPCIONES", "FUTUROS", "CAUCIONES", "FCI")
_ALIASES = {"ETF": "ETFS", "CEDEAR": "CEDEARS", "ON": "OBLIGACIONES",
            "OBLIGACIONES_NEGOCIABLES": "OBLIGACIONES", "CAUCION": "CAUCIONES", "FCI_LOCAL": "FCI"}
_SINCE = "2026-12-02T12:27:14.823008+00:00"
_SPOT = _FAMILIES[:7]
_FIXED = ("BONOS", "LETRAS", "OBLIGACIONES")
_TO_CHECK = {
    "ACCIONES": "Exact spot variant, fresh trade and book, strategy signal, economics, risk and PAPER transition.",
    "CEDEARS": "Exact CEDEAR and currency/settlement, current trade and book, applicable strategy and PAPER transition.",
    "ETFS": "Exact local or foreign ETF, current source and quote convention, strategy and PAPER transition.",
    "BONOS": "Issuer contract, nominal price/depth policy, authority and exit witness for same variant and release.",
    "LETRAS": "Exact maturity and redemption terms, price basis, provider timestamp and native redemption or exit receipt.",
    "OBLIGACIONES": "Resolve alias and five-part identity, current issuer terms, nominal units and authorized exit witness.",
    "OPCIONES": "Exact series, premium settlement, multiplier, adjustments, expiry and current option/underlying evidence.",
    "FUTUROS": "Exact authorized A3 market data, contractual multiplier and margin, native future opening and close.",
    "CAUCIONES": "Authorized lender-side native book with timestamp, term and fees; allocation, placement and settlement.",
    "FCI": "Exact fund class/channel, authenticated calendar, cutoffs and NAV, signed subscription/redemption/settlement.",
}


def _fam(value):
    value = str(value or "").upper()
    value = _ALIASES.get(value, value)
    return value if value in _FAMILIES else None


def _clock(value):
    if not isinstance(value, str) or len(value) > 48:
        return None
    try:
        obj = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return obj.astimezone(timezone.utc).isoformat() if obj.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _read(db, sql, args=()):
    until = monotonic() + 0.40
    db.set_progress_handler(lambda: int(monotonic() >= until), 500)
    try:
        cursor = db.execute(sql, args)
        columns = [name for name, *_ in cursor.description]
        return [dict(zip(columns, row)) for row in cursor], None
    except sqlite3.Error as exc:
        message = str(exc).lower()
        reason = ("TABLE_ABSENT" if "no such table" in message else
                  "COLUMN_ABSENT" if "no such column" in message else
                  "INDEX_ABSENT" if "no such index" in message else
                  "SQL_BUDGET_EXPIRED" if "interrupt" in message else "SQL_READ_FAILED")
        return [], reason
    finally:
        db.set_progress_handler(None, 0)


def _live(data_root, now):
    from rc6_shadow_runtime.persistence import read_live_selection
    path = Path(data_root) / "paper_v17/artifacts/observer_v17.db/dynamic-shadow"
    if not path.is_dir() or any(p.is_symlink() for p in (path, *path.parents)):
        return {"state": "SHADOW_ROOT_UNAVAILABLE"}, {}
    cut = read_live_selection(path, as_of=now)
    if cut.get("state") != "LIVE_SELECTION":
        return {"state": "LIVE_SELECTION_UNAVAILABLE"}, {}
    report = cut["report"]
    families = {}
    lanes = {}
    for engine in ("EQUITY_SPOT", "SCALPING"):
        plan = report.get("engines", {}).get(engine)
        if not isinstance(plan, dict) or not isinstance(plan.get("telemetry"), list):
            lanes[engine] = {"state": "PLAN_OR_TELEMETRY_MISSING"}
            continue
        rows = plan["telemetry"]
        entire = plan.get("telemetry_total")
        lanes[engine] = {"state": "LIVE_SELECTION", "published_rows": len(rows),
                         "evaluated_rows": entire if type(entire) is int and entire >= len(rows) else None}
        for row in rows:
            key = row.get("identity") if isinstance(row, dict) else None
            if not isinstance(key, (tuple, list)) or len(key) != 5:
                continue
            family = _fam(key[1])
            if not family:
                continue
            sample = families.setdefault(family, {}).setdefault(engine, {"retained": 0, "hot": 0, "warm": 0})
            sample["retained"] += 1
            sample["hot"] += int(row.get("state") == "HOT")
            sample["warm"] += int(row.get("state") == "WARM")
    routing = report.get("family_routing")
    groups = routing.get("families") if isinstance(routing, dict) else None
    if isinstance(groups, list):
        for row in groups:
            family = _fam(row.get("family")) if isinstance(row, dict) else None
            if family:
                families.setdefault(family, {})["family_route_present"] = True
    return {"state": "LIVE_SELECTION", "as_of": _clock(report.get("as_of")), "engines": lanes,
            "family_routing_published": isinstance(groups, list),
            "scope": "RETAINED_TELEMETRY_PER_ENGINE_NO_CROSS_ENGINE_SUM"}, families


def families(db, data_root):
    """No writes, network, raw records, instrument IDs, account data or amounts."""
    if db.execute("PRAGMA query_only").fetchone()[0] != 1 or not db.in_transaction:
        return {"state": "BLOQUEADO", "reason": "READ_ONLY_TRANSACTION_REQUIRED"}
    now = datetime.now(timezone.utc)
    # The historical ledger window closes at the end of the operator's ART day.
    # Mutable catalog and SHADOW remain explicitly current at the time of the read.
    end = min(now, datetime(2026, 12, 3, 3, tzinfo=timezone.utc)).isoformat()
    window = (_SINCE, end)
    result = {f: {} for f in _FAMILIES}
    sources = {}
    scope = "SINCE_236_INSTALLATION_UNTIL_READ"
    as_of = "CURRENT_SQLITE_SNAPSHOT"
    def metric(name, applies, fields, source, scope_name, sql, args=()):
        rows, error = _read(db, sql, args)
        groups = {f: dict.fromkeys(fields, 0) for f in applies}
        if error is None:
            for row in rows:
                family = _fam(row["fam"])
                if family in groups:
                    for field in fields:
                        groups[family][field] += row[field] or 0
        sources[name] = {"source": source, "scope": scope_name, "state": error or "READ"}
        for family in applies:
            result[family][name] = None if error else groups[family]

    metric("catalog", _FAMILIES, ("rows",), "financial_instrument_catalog", as_of,
           """SELECT instrument_type fam,COUNT(*) rows FROM financial_instrument_catalog GROUP BY instrument_type""")
    metric("catalog_ledger", _FAMILIES, ("rows", "catalog_allowed", "catalog_withheld", "paused_explicit"), "candidate_identity_v2", as_of,
           """SELECT instrument_type fam,COUNT(*) rows,
                     SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 1 ELSE 0 END) catalog_allowed,
                     SUM(CASE WHEN can_simulate=1 AND upper(status)='AVAILABLE' THEN 0 ELSE 1 END) catalog_withheld,
                     SUM(CASE WHEN upper(status)='PAUSED_EXPLICIT' THEN 1 ELSE 0 END) paused_explicit
              FROM candidate_identity_v2 GROUP BY instrument_type""")
    market_from = (now - timedelta(seconds=120)).isoformat()
    metric("iol_market", _FAMILIES, ("observations", "complete_keys", "keys_with_recent_trade_and_book_clocks"),
           "market_snapshots", "120_SECONDS_BEFORE_READ_IOL_OBSERVATION_ONLY",
           """WITH variants AS (
                 SELECT asset_class fam,symbol,market,currency,settlement,COUNT(*) n,
                        (coalesce(symbol,'') NOT IN ('','UNKNOWN','NO_VERIFICADO')
                         AND coalesce(market,'') NOT IN ('','UNKNOWN','NO_VERIFICADO')
                         AND coalesce(currency,'') NOT IN ('','UNKNOWN','NO_VERIFICADO')
                         AND coalesce(settlement,'') NOT IN ('','UNKNOWN','NO_VERIFICADO')) exact_key,
                        MAX(CASE WHEN julianday(trade_at) BETWEEN julianday(?) AND julianday(observed_at)
                                  AND julianday(book_at) BETWEEN julianday(?) AND julianday(observed_at)
                                 THEN 1 ELSE 0 END) recent_pair
                 FROM market_snapshots INDEXED BY idx_shadow_snapshot_observed_jd
                 WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?)
                   AND source='PRODUCTION_PAPER' AND metadata_source='IOL_REST'
                 GROUP BY asset_class,symbol,market,currency,settlement)
              SELECT fam,SUM(n) observations,SUM(exact_key) complete_keys,
                     SUM(exact_key*recent_pair) keys_with_recent_trade_and_book_clocks FROM variants GROUP BY fam""",
           (market_from, market_from, market_from, end))
    # Preserve the distinction between a position record and an actual fill.
    metric("position_ledger", _SPOT, ("opened", "closed"), "paper_positions", scope,
           """SELECT asset_class fam,
                SUM(CASE WHEN julianday(opened_at) BETWEEN julianday(?) AND julianday(?) THEN 1 ELSE 0 END) opened,
                SUM(CASE WHEN julianday(closed_at) BETWEEN julianday(?) AND julianday(?) THEN 1 ELSE 0 END) closed
              FROM paper_positions WHERE source='PRODUCTION_PAPER' GROUP BY asset_class""", window + window)
    metric("fills", _SPOT, ("buy", "sell"), "paper_fills + paper_positions", scope,
           """SELECT p.asset_class fam,SUM(f.side IN ('BUY','BUY_SIMULATED')) buy,
                     SUM(f.side IN ('SELL','SELL_SIMULATED')) sell
              FROM paper_fills f JOIN paper_positions p USING(paper_id)
              WHERE f.source='PRODUCTION_PAPER' AND p.source='PRODUCTION_PAPER'
                AND julianday(f.filled_at) BETWEEN julianday(?) AND julianday(?) GROUP BY p.asset_class""", window)
    metric("fixed_income_events", _FIXED, ("events",), "paper_fi_economic_events + paper_positions", scope,
           """SELECT p.asset_class fam,COUNT(*) events FROM paper_fi_economic_events e
              JOIN paper_positions p USING(paper_id) WHERE p.source='PRODUCTION_PAPER'
              AND julianday(e.booked_at) BETWEEN julianday(?) AND julianday(?) GROUP BY p.asset_class""", window)
    metric("native_future", ("FUTUROS",), ("opened","closed"), "paper_future_positions", scope,
           """SELECT 'FUTUROS' fam,SUM(julianday(opened_at) BETWEEN julianday(?) AND julianday(?)) opened,
                     SUM(julianday(closed_at) BETWEEN julianday(?) AND julianday(?)) closed
              FROM paper_future_positions""", window + window)
    metric("native_fund", ("FCI",), ("subscription_requested","nav_applied","settled","redeemed"),
           "paper_family_lifecycle_events", scope,
           """SELECT family fam,SUM(to_state IN ('SUBSCRIBE','SUBSCRIBE_REQUESTED')) subscription_requested,
                     SUM(to_state='NAV_APPLIED') nav_applied,SUM(to_state='SETTLED') settled,SUM(to_state='REDEEMED') redeemed
              FROM paper_family_lifecycle_events WHERE family='FCI'
                AND julianday(occurred_at) BETWEEN julianday(?) AND julianday(?) GROUP BY family""", window)
    metric("native_caucion", ("CAUCIONES",), ("placements","settled"), "paper_cauciones", scope,
           """SELECT 'CAUCIONES' fam,SUM(julianday(opened_at) BETWEEN julianday(?) AND julianday(?)) placements,
                     SUM(julianday(settled_at) BETWEEN julianday(?) AND julianday(?)) settled
              FROM paper_cauciones WHERE source='PRODUCTION_PAPER'""", window + window)
    metric("caucion_book_rows", ("CAUCIONES",), ("observations","rows_with_native_time"),
           "paper_caucion_live_book_history", "ROWS_IN_RELEASE_WINDOW_AUTHORITY_NOT_INFERRED",
           """SELECT 'CAUCIONES' fam,COUNT(*) observations,COUNT(julianday(quoted_at)) rows_with_native_time
              FROM paper_caucion_live_book_history
              WHERE julianday(observed_at) BETWEEN julianday(?) AND julianday(?)""", window)
    metric("caucion_evaluation", ("CAUCIONES",), ("evaluations",), "paper_caucion_allocations", scope,
           """SELECT 'CAUCIONES' fam,COUNT(*) evaluations FROM paper_caucion_allocations
              WHERE julianday(evaluated_at) BETWEEN julianday(?) AND julianday(?)""", window)
    # Limit JSON work to a fixed insertion-order tail; absence in a partial sample is not absence in the session.
    pit, pit_error = _read(db, """WITH tail AS MATERIALIZED (
            SELECT rowid,captured_at,CASE WHEN length(CAST(payload_json AS BLOB))<=65536
                 THEN payload_json END payload FROM decision_evidence_snapshots ORDER BY rowid DESC LIMIT 513)
        SELECT captured_at, CASE WHEN payload IS NOT NULL AND json_valid(payload)
                         THEN json_extract(payload,'$.quote_used.asset_class') END fam,
               CASE WHEN payload IS NOT NULL AND json_valid(payload)
                         THEN json_extract(payload,'$.capture_phase') END phase,
               CASE WHEN payload IS NOT NULL AND json_valid(payload)
                         THEN json_extract(payload,'$.decision.action') END action
        FROM tail ORDER BY rowid DESC""")
    pit_counts = {family: {"native": 0, "native_hold": 0, "native_buy": 0, "atomic_admission": 0}
                  for family in _FAMILIES}
    unidentified = in_period = 0
    begin = datetime.fromisoformat(_SINCE)
    for row in pit[:512]:
        stamp = _clock(row["captured_at"])
        if not stamp or not begin <= datetime.fromisoformat(stamp) <= datetime.fromisoformat(end):
            continue
        in_period += 1
        family = _fam(row["fam"])
        if not family:
            unidentified += 1
            continue
        if row["phase"] == "NATIVE_DECISION":
            pit_counts[family]["native"] += 1
            pit_counts[family]["native_hold"] += int(row["action"] == "HOLD")
            pit_counts[family]["native_buy"] += int(row["action"] == "BUY")
        elif row["phase"] == "ATOMIC_PAPER_ADMISSION":
            pit_counts[family]["atomic_admission"] += 1
    sources["strategy_pit_sample"] = {"source": "decision_evidence_snapshots", "scope": "LATEST_512_INSERTIONS_FILTERED_TO_RELEASE_WINDOW",
        "state": pit_error or "READ", "read_rows": None if pit_error else min(512, len(pit)),
        "tail_partial": None if pit_error else len(pit)>512, "in_window": None if pit_error else in_period,
        "in_window_unclassified": None if pit_error else unidentified}
    live, per_family = _live(data_root, now)
    for family in _FAMILIES:
        result[family]["required_evidence_if_held"] = _TO_CHECK[family]
        result[family]["strategy_pit_sample"] = None if pit_error else pit_counts[family]
        result[family]["shadow"] = per_family.get(family) or None
        result[family]["shadow_evidence"] = ("OBSERVED_IN_PUBLISHED_SELECTION_OR_FAMILY_ROUTING" if family in per_family else
                                             "NO_ROW_IN_PUBLISHED_SAMPLE" if live["state"]=="LIVE_SELECTION" else live["state"])
    return {"schema": "rc6.236.family-aggregate.audit.v1", "observed_at": now.isoformat(), "window_from_utc": _SINCE, "window_through_utc": end,
            "sources": sources, "shadow": live, "families": result,
            "interpretation": "Catalog and recent IOL clocks are observational. PIT is sampled. FCI, FUTUROS and CAUCIONES use native ledgers. Zero denotes zero rows in each separately labelled scope. Missing data is null. No READY or provider authority is inferred."}

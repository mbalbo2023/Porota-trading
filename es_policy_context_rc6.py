"""RC6 read-only provider for learning-policy observational inputs.

Builds expectancy, breadth/regime and reviewed sector observations from the same
ledger sources used by operational introspection. It never changes
configuration, never grants READY_PAPER, never self-promotes a policy and never
routes an order.
"""
from __future__ import annotations

import csv
import json
import os
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from bs_instrument_contracts import utc_microseconds
from ch_empirical_learning import empirical_expectancy
from ci_operational_context import breadth_observation, sector_observation
from rc6_sector_identity import SectorMap, add_sector_evidence, sector_clock

TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def _tables(connection):
    return {r[0] for r in connection.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}


def _local_day_start(at=None) -> str:
    if at is None:
        value = datetime.now(TZ)
    elif isinstance(at, datetime):
        value = at
    else:
        value = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    value = value.astimezone(TZ)
    return datetime.combine(value.date(), datetime.min.time(), TZ).isoformat()


def _observation_us(value):
    try:
        return utc_microseconds(value)
    except ValueError:
        return None


def _closed_expectancy(connection, cutoff_us) -> list[dict]:
    rows = [dict(r) for r in connection.execute(
        """WITH ranked AS (
          SELECT status,currency,net_pnl,
            ROW_NUMBER() OVER (PARTITION BY currency
              ORDER BY rc6_observation_us(closed_at) DESC,paper_id DESC) sample_rank
          FROM paper_positions WHERE status='CLOSED' AND rc6_observation_us(closed_at)<=?
        ) SELECT status,currency,net_pnl FROM ranked WHERE sample_rank<=100
          ORDER BY currency,sample_rank""", (cutoff_us,)
    )]
    return empirical_expectancy(rows, minimum_sample=30)


def _breadth(connection, day_start: str, when: datetime, cutoff_us: int) -> dict:
    # Use the observed_at index to limit the scan. SQLite's Julian dates
    # round to milliseconds, so compare both clocks exactly at the boundary.
    rows = [dict(r) for r in connection.execute(
        """WITH ranked AS (
          SELECT symbol,currency,last,
            ROW_NUMBER() OVER (PARTITION BY symbol,currency
              ORDER BY julianday(COALESCE(trade_at,observed_at)),id) first_rank,
            ROW_NUMBER() OVER (PARTITION BY symbol,currency
              ORDER BY julianday(COALESCE(trade_at,observed_at)) DESC,id DESC) last_rank
          FROM market_snapshots WHERE last_kind='TRADE' AND CAST(last AS REAL)>0
          AND julianday(observed_at) BETWEEN julianday(:start) AND julianday(:cut)
          AND julianday(COALESCE(trade_at,observed_at)) BETWEEN julianday(:start) AND julianday(:cut)
          AND (julianday(observed_at)<julianday(:cut) OR rc6_observation_us(observed_at)<=:end_us)
          AND (julianday(COALESCE(trade_at,observed_at))>julianday(:start)
               OR rc6_observation_us(COALESCE(trade_at,observed_at))>=:start_us)
          AND (julianday(COALESCE(trade_at,observed_at))<julianday(:cut)
               OR rc6_observation_us(COALESCE(trade_at,observed_at))<=:end_us)
        ) SELECT symbol,currency,
          MAX(CASE WHEN first_rank=1 THEN last END) first_price,
          MAX(CASE WHEN last_rank=1 THEN last END) last_price
          FROM ranked GROUP BY symbol,currency ORDER BY symbol,currency""",
        dict(start=day_start, cut=when.isoformat(), start_us=utc_microseconds(day_start), end_us=cutoff_us),
    )]
    return breadth_observation(rows, minimum_symbols=4)


def _sector_key(symbol, family, market, currency, settlement) -> tuple:
    return tuple(str(value or "").strip().upper() for value in
                 (symbol, family, market, currency, settlement))


def _explicit_sector_map(connection=None, *, symbols=None, at=None) -> dict[tuple, dict]:
    """Read the explicit map and, on a DB snapshot, reviewed product/issuer evidence."""
    reference = Path(__file__).with_name("POROTA_SECTOR_MAP_V1.csv")
    path = Path(os.getenv("POROTA_SECTOR_MAP_PATH", str(reference)))
    if not path.is_file():
        return {}
    canonical = path.resolve() == reference.resolve()
    when = sector_clock(at)
    result = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            reviewed = str(row.get("reviewed") or "").strip().lower() in {"1","true","yes","si","sí"}
            source = str(row.get("source") or "").strip()
            sector = str(row.get("sector") or "").strip().upper()
            if not (reviewed and source and sector):
                continue
            effective_at = str(row.get("effective_at") or "").strip()
            # Independently supplied legacy maps may omit the entire column.
            # A declared date must be valid and visible at the decision time.
            if canonical or "effective_at" in row:
                try:
                    if sector_clock(effective_at) > when:
                        continue
                except ValueError:
                    continue
            key = _sector_key(*(row.get(name) for name in
                               ("ticker", "family", "market", "currency", "settlement")))
            if not all(key):
                continue
            mapping = {
                "sector": sector,
                "source": source,
                "author": str(row.get("author") or "").strip(),
                "effective_at": effective_at,
            }
            existing = result.setdefault(key, mapping)
            if existing["sector"] != sector:
                result[key] = {"sector": None}
    # An explicitly selected, independently reviewed map can use another
    # taxonomy. Never mix, augment or silently override those group names.
    if connection is not None and canonical:
        add_sector_evidence(connection, result, symbols=symbols, at=when)
    return SectorMap(result)


def _contract_rows(sector_map, key):
    if isinstance(sector_map, SectorMap):
        return sector_map.by_contract.get(key[:4], {})
    return {other: row for other, row in sector_map.items() if other[:4] == key[:4]}


def _underlying_rows(sector_map, symbol, market):
    if isinstance(sector_map, SectorMap):
        return sector_map.by_underlying.get((symbol, market), {})
    return {key: row for key, row in sector_map.items() if key[0] == symbol and key[2] == market}


def _reviewed_sector_mapping(sector_map: dict[tuple, dict], key: tuple) -> dict | None:
    """Resolve sector across settlement only when reviewed identity is unambiguous."""
    if not all(key):
        return None
    matches = _contract_rows(sector_map, key)
    sectors = {row.get("sector") for row in matches.values()}
    if len(sectors) != 1 or None in sectors:
        return None
    if key in matches:
        return dict(matches[key], resolution=matches[key].get("basis", "REVIEWED_EXACT_SECTOR"),
                    source_identity=key)
    source_key = min(matches)
    return dict(matches[source_key], resolution="REVIEWED_UNAMBIGUOUS_SETTLEMENT_FALLBACK",
                source_identity=source_key)


def _reviewed_underlying_sector_mapping(sector_map: dict[tuple, dict], underlying: str,
                                        market: str = "BYMA") -> dict | None:
    """Resolve an option's sector from its reviewed underlying identity.

    The option ticker itself is not an issuer and therefore should not require
    a duplicate sector-map row.  We inherit only when all reviewed rows for
    the exact underlying/market agree on one sector; ambiguity remains blocked.
    """
    symbol = str(underlying or "").upper().strip()
    market = str(market or "").upper().strip()
    if not symbol or not market:
        return None
    matches = _underlying_rows(sector_map, symbol, market)
    sectors = {row.get("sector") for row in matches.values()}
    if len(sectors) != 1 or None in sectors or len({key[1] for key in matches}) != 1:
        return None
    source_key = min(matches)
    return dict(matches[source_key], resolution="REVIEWED_UNDERLYING_SECTOR", source_identity=source_key)


def _resolve(sector_map, candidate):
    key = _sector_key(candidate.get("symbol"), candidate.get("family") or candidate.get("asset_class"),
                      candidate.get("market"), candidate.get("currency"), candidate.get("settlement"))
    if any(value in {"", "UNKNOWN", "NO_VERIFICADO"} for value in key):
        return None, "SECTOR_IDENTITY_INCOMPLETE"
    mapped = _reviewed_sector_mapping(sector_map, key)
    if not mapped and _contract_rows(sector_map, key):
        return None, "SECTOR_IDENTITY_CONFLICT"
    if key[1] == "OPCIONES":
        symbol = str(candidate.get("underlying") or "").upper().strip()
        if not symbol and not mapped:
            return None, "SECTOR_UNDERLYING_MISSING"
        inherited = _reviewed_underlying_sector_mapping(sector_map, symbol, key[2])
        if (not inherited and _underlying_rows(sector_map, symbol, key[2])) or (
                mapped and inherited and inherited["sector"] != mapped["sector"]):
            return None, "SECTOR_IDENTITY_CONFLICT"
        mapped = mapped or inherited
        if not mapped:
            return None, "SECTOR_UNDERLYING_UNVERIFIED"
    return (mapped, mapped["resolution"]) if mapped else (None, "SECTOR_EVIDENCE_MISSING")


def _candidate_mapping(sector_map, candidate):
    return _resolve(sector_map, candidate)[0]


def sector_reason(sector_map, candidate):
    return _resolve(sector_map, candidate)[1]


def _open_positions(connection):
    for row in connection.execute(
        """SELECT symbol,asset_class,market,currency,settlement,features_json
           FROM paper_positions WHERE status='OPEN'"""
    ):
        item = dict(row)
        if str(item.get("asset_class") or "").strip().upper() == "OPCIONES":
            try:
                features = json.loads(item.get("features_json") or "{}")
                item["underlying"] = (features.get("financial_contract") or {}).get("underlying")
            except (AttributeError, TypeError, ValueError):
                pass
        yield item


def _sector_context(connection, candidate, *, at=None, have_positions=True):
    positions = list(_open_positions(connection)) if have_positions else []
    items = positions + ([candidate] if isinstance(candidate, dict) else [])
    symbols = {str(item[field]).strip().upper() for item in items
               for field in ("symbol", "underlying") if item.get(field)}
    sector_map = _explicit_sector_map(connection, symbols=symbols, at=at)
    observed = sector_observation([_candidate_mapping(sector_map, item) or {} for item in positions])
    mapping, reason = (_resolve(sector_map, candidate) if isinstance(candidate, dict)
                       else (None, "SECTOR_IDENTITY_INCOMPLETE"))
    # An unresolved OPEN lot cannot be silently counted as zero exposure.
    if observed["unmapped_positions"] and mapping:
        mapping, reason = None, "SECTOR_OPEN_EXPOSURE_UNVERIFIED"
    return {
        "sectors": observed,
        "candidate_sector": mapping["sector"] if mapping else None,
        "candidate_sector_mapping": mapping,
        "sector_reason": reason,
        "sector_mapping_rows": len(sector_map),
        "sector_mapping_source": "REVIEWED_IDENTITY_AND_ISSUER_REFERENCE",
    }


def collect(store, *, at=None, candidate=None) -> dict:
    """Return read-only observations; missing evidence stays explicit."""
    when = sector_clock(at)
    day_start = _local_day_start(when)
    cutoff_us = utc_microseconds(when)
    with store.connect() as c:
        tables = _tables(c)
        c.create_function("rc6_observation_us", 1, _observation_us, deterministic=True)
        expectancy = _closed_expectancy(c, cutoff_us) if "paper_positions" in tables else []
        breadth = (_breadth(c, day_start, when, cutoff_us) if "market_snapshots" in tables else
                   {"state":"INSUFFICIENT_SAMPLE","symbols":0,"policy":"ALERT_ONLY","binding":False})
        # Admission still counts OPEN exposure on the current database snapshot.
        context = _sector_context(c, candidate, at=when, have_positions="paper_positions" in tables)

    return {
        "expectancy_samples": expectancy,
        "breadth": breadth,
        **context,
        "source": "RC6_POLICY_CONTEXT_READONLY",
    }


def admission_modes():
    """Freeze the explicit PAPER authority before reading any policy inputs."""
    import ck_policy_gate_hf6 as policy

    modes = policy.active_policies()
    allowed = {"BINDING", "OBSERVATION_ONLY", "ALERT_ONLY", "SHADOW", "OFF"}
    if (any(modes.get(key) not in allowed for key in
            ("expectancy", "regime", "sector_concentration"))
            or type(modes.get("sector_limit")) is not int
            or modes["sector_limit"] < 1):
        raise ValueError("POLICY_AUTHORITY_CONFIG_INVALID")
    return modes


def admission_evaluation(store, *, at, candidate, modes):
    """Only BINDING policies may execute SQL or affect a native admission.

    Observations are typed requests, not PASS votes. No retrospective caller
    may claim exact PIT parity until its independent source cut is frozen.
    The original full ``collect`` remains available to off-wheel consumers.
    """
    import ck_policy_gate_hf6 as policy

    when = sector_clock(at)
    authorities = {"expectancy": modes["expectancy"], "regime": modes["regime"],
                   "sector": modes["sector_concentration"]}
    context = {"candidate_sector_mapping": None}
    gates = {}
    deferred = {}
    for key, authority in authorities.items():
        if authority == "BINDING":
            continue
        state = "OFF" if authority == "OFF" else "DEFERRED_POSTCLOSE"
        gates[key] = {"state": state, "authority": authority,
                      "reason": "POLICY_DISABLED" if state == "OFF" else "POLICY_OBSERVATION_NOT_EVALUATED_ONLINE",
                      "would_block": None, "execute_block": False,
                      "evidence_block": False, "execute_reason": ""}
        if state == "DEFERRED_POSTCLOSE":
            deferred[key] = authority
    if any(mode == "BINDING" for mode in authorities.values()):
        with closing(store.connect()) as c:
            tables = _tables(c)
            if authorities["expectancy"] == "BINDING" or authorities["regime"] == "BINDING":
                c.create_function("rc6_observation_us", 1, _observation_us, deterministic=True)
                cutoff_us = utc_microseconds(when)
            if authorities["expectancy"] == "BINDING":
                samples = _closed_expectancy(c, cutoff_us) if "paper_positions" in tables else []
                gates["expectancy"] = policy._authorized_gate(policy.expectancy_verdict(samples), "BINDING")
            if authorities["regime"] == "BINDING":
                breadth = (_breadth(c, _local_day_start(when), when, cutoff_us)
                           if "market_snapshots" in tables else None)
                gates["regime"] = policy._authorized_gate(policy.regime_verdict(breadth), "BINDING")
            if authorities["sector"] == "BINDING":
                context = _sector_context(c, candidate, at=when, have_positions="paper_positions" in tables)
                gates["sector"] = policy._authorized_gate(policy.sector_verdict(
                    context["sectors"], context["candidate_sector"], limit=modes["sector_limit"]), "BINDING")
    # Preserve the canonical precedence of native vetoes.
    gates = {key: gates[key] for key in ("expectancy", "regime", "sector")}
    reason = next((g["execute_reason"] for g in gates.values() if g["execute_block"]), "")
    # A known rejecting vote establishes a counterfactual disjunction. An
    # unevaluated observation cannot establish the opposite. OFF is not a vote.
    votes = [g["would_block"] for g in gates.values() if g["state"] != "OFF"]
    aggregate = (True if any(v is True for v in votes) else
                 None if not votes or any(v is None for v in votes) else False)
    evaluation = {"gates": gates,
                  "would_block": aggregate,
                  "evidence_block": any(g["evidence_block"] for g in gates.values()),
                  "execute_block": bool(reason), "verdict": reason or "PASS",
                  "verdict_scope": "BINDING_ONLY",
                  "observation_complete": not deferred}
    if deferred:
        evaluation["deferred_observations"] = {
            "schema": "rc6.policy-observation-request.v1", "as_of": when.isoformat(),
            "candidate": dict(candidate), "modes": deferred, "sector_limit": modes["sector_limit"],
            "source_cut_status": "NO_VERIFICADO", "source_cut_reason": "NATIVE_OBSERVATION_INPUTS_NOT_FROZEN",
            "entry_authority": False, "decision_effect": "NONE",
        }
    return {"policy_evaluation": evaluation,
            "candidate_sector_mapping": context.get("candidate_sector_mapping"),
            "source": "RC6_POLICY_CONTEXT_BINDING_ONLY"}


def locked_sector_context(connection, candidate: dict, *, at=None) -> dict:
    """Recount reviewed OPEN sectors on the admission transaction's snapshot."""
    return _sector_context(connection, candidate, at=at)

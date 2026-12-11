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
from pathlib import Path
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ch_empirical_learning import empirical_expectancy
from ci_operational_context import breadth_observation, sector_observation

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


def _closed_expectancy(connection) -> list[dict]:
    rows = [dict(r) for r in connection.execute(
        """WITH ranked AS (
          SELECT status,currency,net_pnl,
            ROW_NUMBER() OVER (PARTITION BY currency
              ORDER BY julianday(closed_at) DESC,paper_id DESC) sample_rank
          FROM paper_positions WHERE status='CLOSED'
        ) SELECT status,currency,net_pnl FROM ranked WHERE sample_rank<=100
          ORDER BY currency,sample_rank"""
    )]
    return empirical_expectancy(rows, minimum_sample=30)


def _breadth(connection, day_start: str) -> dict:
    rows = [dict(r) for r in connection.execute(
        """WITH ranked AS (
          SELECT symbol,currency,last,
            ROW_NUMBER() OVER (PARTITION BY symbol,currency
              ORDER BY julianday(COALESCE(trade_at,observed_at)),id) first_rank,
            ROW_NUMBER() OVER (PARTITION BY symbol,currency
              ORDER BY julianday(COALESCE(trade_at,observed_at)) DESC,id DESC) last_rank
          FROM market_snapshots WHERE last_kind='TRADE' AND CAST(last AS REAL)>0
            AND julianday(COALESCE(trade_at,observed_at))>=julianday(?)
        ) SELECT symbol,currency,
          MAX(CASE WHEN first_rank=1 THEN last END) first_price,
          MAX(CASE WHEN last_rank=1 THEN last END) last_price
          FROM ranked GROUP BY symbol,currency ORDER BY symbol,currency""",
        (day_start,),
    )]
    return breadth_observation(rows, minimum_symbols=4)


def _sector_key(symbol, family, market, currency, settlement) -> tuple:
    return tuple(str(value or "").strip().upper() for value in
                 (symbol, family, market, currency, settlement))


def _explicit_sector_map(connection=None) -> dict[tuple, dict]:
    """Load only reviewed, sourced sector mappings; never infer from ticker/catalog text."""
    del connection
    path = Path(os.getenv("POROTA_SECTOR_MAP_PATH",
                          str(Path(__file__).with_name("POROTA_SECTOR_MAP_V1.csv"))))
    if not path.is_file():
        return {}
    result = {}
    with path.open("r", encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            reviewed = str(row.get("reviewed") or "").strip().lower() in {"1","true","yes","si","sí"}
            source = str(row.get("source") or "").strip()
            sector = str(row.get("sector") or "").strip().upper()
            if not (reviewed and source and sector):
                continue
            key = _sector_key(*(row.get(name) for name in
                               ("ticker", "family", "market", "currency", "settlement")))
            if not all(key):
                continue
            mapping = {
                "sector": sector,
                "source": source,
                "author": str(row.get("author") or "").strip(),
                "effective_at": str(row.get("effective_at") or "").strip(),
            }
            existing = result.setdefault(key, mapping)
            if existing["sector"] != sector:
                result[key] = {"sector": None}
    return result


def _reviewed_sector_mapping(sector_map: dict[tuple, dict], key: tuple) -> dict | None:
    """Resolve sector across settlement only when reviewed identity is unambiguous."""
    if not all(key):
        return None
    matches = {candidate_key: row for candidate_key, row in sector_map.items()
               if candidate_key[:4] == key[:4]}
    sectors = {row.get("sector") for row in matches.values()}
    if len(sectors) != 1 or None in sectors:
        return None
    if key in matches:
        return dict(matches[key], resolution="REVIEWED_EXACT_SECTOR", source_identity=key)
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
    matches = {key: row for key, row in sector_map.items()
               if key[0] == symbol and key[2] == market}
    sectors = {row.get("sector") for row in matches.values()}
    if len(sectors) != 1 or None in sectors or len({key[1] for key in matches}) != 1:
        return None
    source_key = min(matches)
    return dict(matches[source_key], resolution="REVIEWED_UNDERLYING_SECTOR", source_identity=source_key)


def _candidate_mapping(sector_map, candidate):
    key = _sector_key(candidate.get("symbol"), candidate.get("family") or candidate.get("asset_class"),
                      candidate.get("market"), candidate.get("currency"), candidate.get("settlement"))
    mapped = _reviewed_sector_mapping(sector_map, key)
    if (not mapped and all(key) and key[1] == "OPCIONES"
            and not any(reviewed[:4] == key[:4] for reviewed in sector_map)):
        mapped = _reviewed_underlying_sector_mapping(sector_map, candidate.get("underlying"), key[2])
    return mapped


def _open_sectors(connection, sector_map):
    positions = []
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
        mapping = _candidate_mapping(sector_map, item)
        positions.append({"sector": mapping["sector"] if mapping else None})
    return sector_observation(positions)


def collect(store, *, at=None, candidate=None) -> dict:
    """Return read-only observations; missing evidence stays explicit."""
    day_start = _local_day_start(at)
    with store.connect() as c:
        tables = _tables(c)
        expectancy = _closed_expectancy(c) if "paper_positions" in tables else []
        breadth = (_breadth(c, day_start) if "market_snapshots" in tables else
                   {"state":"INSUFFICIENT_SAMPLE","symbols":0,"policy":"ALERT_ONLY","binding":False})
        sector_map = _explicit_sector_map()
        sectors = _open_sectors(c, sector_map) if "paper_positions" in tables else sector_observation([])

    mapping = _candidate_mapping(sector_map, candidate) if isinstance(candidate, dict) else None
    return {
        "expectancy_samples": expectancy,
        "breadth": breadth,
        "sectors": sectors,
        "candidate_sector": mapping["sector"] if mapping else None,
        "candidate_sector_mapping": mapping,
        "sector_mapping_rows": len(sector_map),
        "sector_mapping_source": "REVIEWED_VERSIONED_FILE_ONLY",
        "source": "RC6_POLICY_CONTEXT_READONLY",
    }


def locked_sector_context(connection, candidate: dict) -> dict:
    """Recount reviewed OPEN sectors on the admission transaction's snapshot."""
    sector_map = _explicit_sector_map()
    mapping = _candidate_mapping(sector_map, candidate)
    return {"sectors": _open_sectors(connection, sector_map),
            "candidate_sector": mapping["sector"] if mapping else None,
            "candidate_sector_mapping": mapping}

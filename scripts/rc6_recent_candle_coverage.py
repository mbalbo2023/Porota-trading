"""Advisory counts of recent stored samples/versions, never market readiness."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

ART = ZoneInfo("America/Argentina/Buenos_Aires")
SCHEMA = "rc6.recent-candle-coverage.v1"
DAYS = 8
MAX_GROUPS = 256
MAX_BYTES = 12_288
SOURCES = ("IOL_REST_TRADE_SAMPLE", "IOL_REST", "IOL_MCP", "PRODUCTION_PAPER_SNAPSHOTS",
           "PPI_PRODUCTION_HISTORY", "PPI_PRODUCTION_HISTORY_REPORTED", "PPI_GUARDED_CURRENT",
           "PPI_MARKETDATA_CURRENT", "DATA912", "BYMA_INTERVALORES", "A3_CEM_CLOSING")
RESOLUTIONS = ("1m", "5m", "1d")
FAMILIES = ("ACCIONES", "CEDEARS", "ETFS", "BONOS", "LETRAS", "OBLIGACIONES",
            "OPCIONES", "FUTUROS", "CAUCIONES", "FCI", "USA", "INDICES")


def _label(member, allowed):
    # json_valid avoids malformed stored identities; raw text never leaves SQL.
    raw = f"CASE WHEN json_valid(s.identity_json) THEN json_extract(s.identity_json, '$.{member}') END"
    placeholders = ",".join("?" for _ in allowed)
    return f"CASE WHEN ({raw}) IN ({placeholders}) THEN ({raw}) ELSE 'OTHER' END"


def _scope(connection, deadline, bounded_query, *, table, first, last):
    clock = {"candle_samples":"event_at", "candle_versions":"bar_start"}[table]
    d = f"date(c.{clock},'-3 hours')"
    rows = f"COUNT(*),COUNT(DISTINCT c.series_id)"
    if table == "candle_versions":
        # Version rows != distinct bars. Normalize clock offsets first; native
        # bar starts are minute/day aligned; SQL datetime normalizes to seconds.
        rows += ",COUNT(DISTINCT json_array(c.series_id,datetime(c.bar_start)))"
    sql = f"""SELECT {d},{_label('source',SOURCES)},{_label('resolution',RESOLUTIONS)},
                 {_label('asset_class',FAMILIES)},{rows}
              FROM {table} c LEFT JOIN candle_series s USING(series_id)
              WHERE {d} BETWEEN ? AND ?
              GROUP BY 1,2,3,4 ORDER BY 1,2,3,4 LIMIT ?"""
    data, reason = bounded_query(connection,deadline,sql,(*SOURCES,*RESOLUTIONS,*FAMILIES,
                    first,last,MAX_GROUPS+1),seconds=0.45)
    if data is None:
        return {"state":"NO_VERIFICADO","reason":reason if reason in
                ("INVENTORY_DB_QUERY_BUDGET","INVENTORY_DB_QUERY_UNAVAILABLE") else "COVERAGE_QUERY_UNAVAILABLE"}
    if len(data) > MAX_GROUPS:
        return {"state":"NO_VERIFICADO","reason":"COVERAGE_GROUP_LIMIT"}
    width = 7 if table == "candle_versions" else 6
    output = []
    for row in data:
        if (len(row) != width or type(row[0]) is not str or not first <= row[0] <= last
            or row[1] not in (*SOURCES,"OTHER") or row[2] not in (*RESOLUTIONS,"OTHER")
            or row[3] not in (*FAMILIES,"OTHER") or any(type(x) is not int or x <= 0 for x in row[4:])
            or row[5] > row[4] or (width == 7 and not row[5] <= row[6] <= row[4])):
            return {"state":"NO_VERIFICADO","reason":"COVERAGE_AGGREGATE_INVALID"}
        output.append(list(row))
    return {"state":"OBSERVED","groups":output,
            "columns":["date_art","source","resolution","family","stored_rows","distinct_series"]+
                      (["distinct_series_bars"] if width == 7 else [])}


def observe_recent_coverage(connection, deadline, bounded_query, *, snapshot_started_at, present):
    result = {"schema":SCHEMA,"read_only":True,"coverage_authority":False,
              "expected_market_sessions":"NO_VERIFICADO","invalid_clock_rows_excluded":True,
              "scope":"STORED_ART_DATE_GROUPS_NOT_EXPECTED_UNIVERSE"}
    try:
        cut=datetime.fromisoformat(snapshot_started_at)
        if cut.tzinfo is None or cut.utcoffset() is None:
            raise ValueError
        last=cut.astimezone(ART).date()
        dates=[last-timedelta(days=i) for i in reversed(range(DAYS))]
        # SQL ART projected via fixed -03 only inside this recent legal range.
        if any(datetime.combine(d,datetime.min.time(),ART).utcoffset()!=timedelta(hours=-3) for d in dates):
            raise ValueError
    except (TypeError,ValueError,OverflowError):
        return {**result,"state":"NO_VERIFICADO","reason":"COVERAGE_CLOCK_UNVERIFIED"}
    result["dates_art"]=[d.isoformat() for d in dates]
    for table in ("candle_samples","candle_versions"):
        if not {"candle_series",table} <= present:
            result[table]={"state":"NO_VERIFICADO","reason":"COVERAGE_TABLE_MISSING"}
        else:
            result[table]=_scope(connection,deadline,bounded_query,table=table,
                        first=result["dates_art"][0],last=result["dates_art"][-1])
        # Same parent output envelope: bounded compact rows. Never return
        # a truncated group set masquerading as complete.
        if len(json.dumps(result,separators=(",",":"),ensure_ascii=True).encode()) > MAX_BYTES-128:
            result[table]={"state":"NO_VERIFICADO","reason":"COVERAGE_OUTPUT_LIMIT"}
    result["state"]="OBSERVED" if all(result[t]["state"]=="OBSERVED" for t in
                                     ("candle_samples","candle_versions")) else "PARTIAL"
    return result

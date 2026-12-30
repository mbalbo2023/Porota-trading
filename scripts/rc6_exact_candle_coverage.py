"""Bounded, caller-selected HOT candle audit; no calendar, provider or write authority."""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import time

from bl_candle_engine import SERIES_FIELDS, Series, bounds
from rc6_receipt_primitives import canonical, stamp

SCHEMA = "rc6.exact-candle-coverage.v1"
MAX_SCOPES = 8
MAX_ROWS = 4096
MAX_SECONDS = 2.0
MAX_IDENTITY_BYTES = 4096
MAX_CANDIDATE_DETAIL = 64
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
# Explicit indexes are already supplied by bl_candle_engine.init_schema.
# Missing schema/index is unavailable evidence, never an invitation to scan.
IDENTITY = """SELECT CASE WHEN length(CAST(identity_json AS BLOB))<=?
                          THEN identity_json END
              FROM candle_series INDEXED BY sqlite_autoindex_candle_series_1
              WHERE series_id=? LIMIT 2"""
SAMPLES = """SELECT substr(event_at,1,33),substr(received_at,1,33)
             FROM candle_samples INDEXED BY sqlite_autoindex_candle_samples_1
             WHERE series_id=? AND event_at>=? AND event_at<? AND received_at<=?
             ORDER BY event_at,price LIMIT ?"""
VERSIONS = """SELECT id,substr(bar_start,1,33),substr(bar_end,1,33),
                     substr(known_at,1,33),substr(body_hash,1,65)
              FROM candle_versions INDEXED BY idx_candle_asof
              WHERE series_id=? AND bar_start>=? AND bar_start<? AND known_at<=?
              ORDER BY bar_start,known_at LIMIT ?"""
DIRTY = """SELECT substr(bar_start,1,33),substr(bar_end,1,33)
           FROM candle_dirty INDEXED BY sqlite_autoindex_candle_dirty_1
           WHERE series_id=? AND bar_start>=? AND bar_start<?
           ORDER BY bar_start LIMIT ?"""


@dataclass(frozen=True)
class Scope:
    series: Series
    start: str
    end: str


class _Unknown(ValueError):
    pass


def _need(ok, reason):
    if not ok:
        raise _Unknown(reason)


def _clock(value):
    _need(type(value) is str and len(value) == 32 and stamp(value) == value,
          "STORED_CLOCK_UNVERIFIED")
    return value


def _window(scope):
    _need(type(scope) is Scope and type(scope.series) is Series, "SCOPE_INVALID")
    series = scope.series
    # An explicitly unknown volume/adjustment basis remains part of the
    # identity, not authority to infer a value. The core instrument and source
    # must be named, and the full registered series bytes must match.
    _need(all(type(getattr(series, k)) is str and len(getattr(series, k)) <= 512
              for k in SERIES_FIELDS), "SCOPE_IDENTITY_UNVERIFIED")
    _need(all(getattr(series, k).upper() not in ("UNKNOWN", "NO_VERIFICADO", "UNREPORTED")
              for k in ("symbol", "asset_class", "market", "currency", "settlement", "source")),
          "SCOPE_IDENTITY_UNVERIFIED")
    identity = canonical(asdict(series))
    _need(len(identity.encode("utf-8")) <= MAX_IDENTITY_BYTES, "SCOPE_IDENTITY_UNVERIFIED")
    start, end = stamp(scope.start), stamp(scope.end)
    delta = datetime.fromisoformat(end) - datetime.fromisoformat(start)
    _need(timedelta(0) < delta <= timedelta(days=1) and
          bounds(start, series.resolution)[0] == start and
          bounds(end, series.resolution)[0] == end, "SCOPE_WINDOW_UNVERIFIED")
    return series, identity, start, end


def _query(connection, deadline, sql, parameters):
    _need(time.monotonic() < deadline, "QUERY_BUDGET")
    try:
        rows = connection.execute(sql, parameters).fetchall()
    except sqlite3.Error:
        raise _Unknown("QUERY_BUDGET" if time.monotonic() >= deadline else
                       "QUERY_UNAVAILABLE") from None
    _need(time.monotonic() < deadline, "QUERY_BUDGET")
    _need(len(rows) <= MAX_ROWS, "ROW_LIMIT_UNKNOWN")
    return rows


def _bucket(start, end, resolution, low, high):
    start, end = _clock(start), _clock(end)
    _need(low <= start < end <= high and bounds(start, resolution) == (start, end),
          "BUCKET_CLOCK_UNVERIFIED")
    return start, end


def _scope(connection, deadline, series, identity, start, end, cut):
    base = {"series_id": series.key, "start": start, "end": end}
    registered = _query(connection, deadline, IDENTITY, (MAX_IDENTITY_BYTES, series.key))
    if not registered:
        return {**base, "state": "GAP_NOT_PROVEN", "reason": "SERIES_NOT_OBSERVED"}
    _need(registered == [(identity,)], "SERIES_IDENTITY_MISMATCH")
    parameters = (series.key, start, end)
    sample_rows = _query(connection, deadline, SAMPLES, (*parameters, cut, MAX_ROWS+1))
    version_rows = _query(connection, deadline, VERSIONS, (*parameters, cut, MAX_ROWS+1))
    dirty_rows = _query(connection, deadline, DIRTY, (*parameters, MAX_ROWS+1))
    sampled, versions, dirty = {}, {}, set()
    open_samples = 0
    for event, received in sample_rows:
        event, received = _clock(event), _clock(received)
        _need(start <= event < end and event <= received <= cut, "SAMPLE_CLOCK_UNVERIFIED")
        left, right = bounds(event, series.resolution)
        _bucket(left, right, series.resolution, start, end)
        if right > cut:
            open_samples += 1
            continue
        sampled[left] = max(received, sampled.get(left, received))
    for row_id, left, right, known, digest in version_rows:
        _bucket(left, right, series.resolution, start, end)
        known = _clock(known)
        _need(type(row_id) is int and row_id > 0 and right <= known <= cut and
              isinstance(digest, str) and DIGEST.fullmatch(digest),
              "VERSION_METADATA_UNVERIFIED")
        _need(left not in versions or versions[left] < known, "VERSION_ORDER_UNVERIFIED")
        versions[left] = known
    for left, right in dirty_rows:
        _bucket(left, right, series.resolution, start, end)
        # This table is a CURRENT queue, not a historical as-of journal.
        dirty.add(left)
    result = {**base, "state": "OBSERVED" if sampled or versions else "GAP_NOT_PROVEN",
              "sample_rows_known_at_cut": len(sample_rows), "open_sample_rows_at_cut": open_samples,
              "matured_sample_buckets_at_cut": len(sampled), "version_rows_known_at_cut": len(version_rows),
              "distinct_version_buckets_at_cut": len(versions), "current_dirty_buckets": len(dirty),
              "sample_buckets_with_version_metadata": 0,
              "sample_buckets_version_precedes_latest_receipt": 0,
              "sample_buckets_no_version_at_cut_current_dirty": 0,
              "sample_buckets_no_version_at_cut_no_current_dirty": 0,
              "version_buckets_without_observed_sample_at_cut": len(versions.keys() - sampled.keys()),
              "market_gap_without_sample": "GAP_NOT_PROVEN"}
    gaps = []
    for left, last_receipt in sorted(sampled.items()):
        if left in versions:
            result["sample_buckets_with_version_metadata"] += 1
            if versions[left] < last_receipt:
                result["sample_buckets_version_precedes_latest_receipt"] += 1
                gaps.append([left, "VERSION_PRECEDES_RECEIPT_CANDIDATE"])
        elif left in dirty:
            result["sample_buckets_no_version_at_cut_current_dirty"] += 1
            gaps.append([left, "NO_VERSION_AT_CUT_CURRENT_DIRTY"])
        else:
            result["sample_buckets_no_version_at_cut_no_current_dirty"] += 1
            gaps.append([left, "MATERIALIZATION_GAP_CANDIDATE_AT_CUT"])
    # Distinct candidate clocks; no prices, payloads, raw provider values or
    # invented missing time buckets. Identical body revisions may be suppressed.
    if len(gaps) <= MAX_CANDIDATE_DETAIL:
        result["candidate_buckets"] = gaps
        result["candidate_detail_state"] = "OBSERVED"
    else:
        result["candidate_detail_state"] = "NO_VERIFICADO"
        result["candidate_detail_reason"] = "DETAIL_LIMIT"
    _need(time.monotonic() < deadline, "QUERY_BUDGET")
    return result


def audit_exact_candle_coverage(database, scopes, *, as_of):
    """Separate SQL read-only transaction, caller-supplied aligned windows only.

    Not a dispatch surface. URI mode=ro and query_only prohibit SQL mutations;
    WAL readers may still create/update auxiliary -shm/read marks or acquire
    locks. They do not prove a zero-write filesystem. Physical invocation
    requires separately authorized snapshot/sidecar policy from the caller;
    this function does not certify that policy. No actual market denominator
    is calculated; dirty is observed at snapshot-read time, not reconstructed
    historically. Version metadata existence is not payload/completeness proof.
    """
    base = {"schema": SCHEMA, "sql_access_scope": "MODE_RO_QUERY_ONLY",
            "sql_query_only_verified": False, "filesystem_side_effects": "NO_VERIFICADO",
            "coverage_authority": False,
            "paper_authority": False, "expected_market_sessions": "NO_VERIFICADO",
            "dirty_clock": "CURRENT_SNAPSHOT_NOT_AS_OF", "body_digest_verified": False,
            "scope": "EXACT_STORED_CANONICAL_CLOCK_METADATA_ONLY"}
    deadline = time.monotonic() + MAX_SECONDS
    try:
        _need(type(scopes) in (tuple, list) and 0 < len(scopes) <= MAX_SCOPES, "SCOPE_LIMIT")
        windows = [_window(item) for item in scopes]
        _need(len({(s.key, start, end) for s, _, start, end in windows}) == len(windows),
              "DUPLICATE_SCOPE")
        cut = stamp(as_of)
        now = stamp(datetime.now(timezone.utc))
        _need(cut <= now, "FUTURE_CUTOFF")
        _need(all(start <= cut for _, _, start, _ in windows), "SCOPE_AFTER_CUTOFF")
        uri = Path(database).absolute().as_uri() + "?mode=ro"
        _need(time.monotonic() < deadline, "QUERY_BUDGET")
    except _Unknown as exc:
        return {**base, "state": "NO_VERIFICADO", "reason": str(exc)}
    except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
        return {**base, "state": "NO_VERIFICADO", "reason": "SCOPE_OR_CLOCK_UNVERIFIED"}
    connection = None
    try:
        connection = sqlite3.connect(uri, uri=True, timeout=0.05, isolation_level=None)
        connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        connection.execute("PRAGMA query_only=ON")
        _need(connection.execute("PRAGMA query_only").fetchone() == (1,), "QUERY_ONLY_UNVERIFIED")
        base["sql_query_only_verified"] = True
        connection.execute("BEGIN")
        rows = []
        for series, identity, start, end in windows:
            try:
                rows.append(_scope(connection, deadline, series, identity, start, end, cut))
            except _Unknown as exc:
                rows.append({"series_id": series.key, "start": start, "end": end,
                             "state": "NO_VERIFICADO", "reason": str(exc)})
            except (TypeError, ValueError, OverflowError, UnicodeError, RecursionError):
                rows.append({"series_id": series.key, "start": start, "end": end,
                             "state": "NO_VERIFICADO", "reason": "STORED_METADATA_UNVERIFIED"})
        return {**base, "as_of": cut, "read_started_at": now, "series": rows,
                "state": ("PARTIAL" if any(r["state"] == "NO_VERIFICADO" for r in rows) else
                          "OBSERVED" if any(r["state"] == "OBSERVED" for r in rows) else "GAP_NOT_PROVEN")}
    except _Unknown as exc:
        return {**base, "state": "NO_VERIFICADO", "reason": str(exc)}
    except sqlite3.Error:
        return {**base, "state": "NO_VERIFICADO", "reason": "QUERY_UNAVAILABLE"}
    finally:
        if connection is not None:
            connection.close()

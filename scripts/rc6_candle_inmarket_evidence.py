#!/usr/bin/env python3
"""Read-only, durable intramarket-candle evidence for RC6.

The only write is an atomic JSON publication under the supplied evidence path.
SQLite is always opened mode=ro/query_only; no PPI route, order route, history
backfill, or PPI Watch resource is accessed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Direct CLI execution starts in scripts/, while scheduler imports use the root.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from rc6_operational_market_profile import current_source_scope

SCHEMA_VERSION = 3
FRESHNESS_TTL_SECONDS = 900
DEFAULT_DB_PATH = "/app/data/paper_v17/observer_v17.db"
REQUIRED_CANDLE_TABLES = ("candle_dirty", "candle_worker_state")
DELEGATED_CHECK = "DELEGATED_TO_RC6_FULL_DB_INTEGRITY"
GLOBAL_INTEGRITY_OWNER = "porota-full-db-integrity-rc6.service"
QUERY_BUDGET_SECONDS = 2.0
RECENT_VERSION_LIMIT = 256
PPI_SAMPLE_SOURCE = "PPI_GUARDED_CURRENT"
IOL_SAMPLE_SOURCE = "IOL_REST_TRADE_SAMPLE"
SAMPLE_SOURCE_BY_PROVIDER = {"PPI": PPI_SAMPLE_SOURCE, "IOL_REST": IOL_SAMPLE_SOURCE}
SAMPLE_SOURCES = tuple(SAMPLE_SOURCE_BY_PROVIDER.values())
JOURNAL_SCHEMA = "porota.candle.inmarket.journal.v1"
JOURNAL_CHECKS = {"schema_collected", "candle_worker_running", "candle_heartbeat_fresh",
                  "dirty_due_bars_zero", "dirty_timestamps_valid"}
COLLECTION_FAILURES = {"MISSING_REQUIRED_TABLES", "CANDLE_WORKER_STATE_MISSING",
                       "CANDLE_TABLE_INTEGRITY_UNVERIFIED", "SQLITE_BUSY", "SQLITE_LOCKED",
                       "SQLITE_INTERRUPT", "SQLITE_CANTOPEN", "SQLITE_CORRUPT", "SQLITE_NOTADB", "SQLITE_IOERR"}


def _selected_sample_source(sample_source: str | None, *, observed_at: str) -> str:
    if sample_source is None:
        provider = os.getenv("POROTA_RC6_MARKET_PROVIDER")
        if provider not in SAMPLE_SOURCE_BY_PROVIDER:
            raise ValueError("CANDLE_EVIDENCE_MARKET_PROVIDER_UNVERIFIED")
        sample_source = SAMPLE_SOURCE_BY_PROVIDER[provider]
    if sample_source not in SAMPLE_SOURCES:
        raise ValueError("CANDLE_EVIDENCE_SAMPLE_SOURCE_INVALID")
    if sample_source == PPI_SAMPLE_SOURCE and current_source_scope(_parse_iso(observed_at)):
        raise ValueError("CANDLE_EVIDENCE_PPI_SOURCE_RETIRED")
    return sample_source


def _as_nonnegative_int(value: Any, field: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if parsed < 0:
        raise ValueError(f"{field} must be non-negative")
    return parsed


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must carry timezone")
    return parsed.astimezone(timezone.utc)


def is_fresh(summary: dict[str, Any], *, now: datetime | None = None) -> bool:
    """Consumers must recompute freshness; a previous GREEN never stays current."""
    now = now or datetime.now(timezone.utc)
    try:
        observed = _parse_iso(str(summary["observed_at"]))
        ttl = _as_nonnegative_int(summary["freshness_ttl_seconds"], "freshness_ttl_seconds")
    except (KeyError, ValueError):
        return False
    age = (now.astimezone(timezone.utc) - observed).total_seconds()
    return 0 <= age <= ttl


def _iol_samples_match_receipts(conn, series_id, identity, candle, known_at):
    rows = conn.execute("""
        SELECT s.event_at,s.price,s.received_at,r.row_key,r.body_json,r.body_hash
        FROM candle_samples s JOIN historical_raw_archive r ON r.id=s.snapshot_id
        WHERE s.series_id=? AND s.event_at>=? AND s.event_at<? AND s.received_at<=?
          AND r.origin=? AND r.quality='SAMPLED' AND r.recorded_at=s.received_at
        ORDER BY s.event_at
    """, (series_id, candle["start"], candle["end"], known_at, IOL_SAMPLE_SOURCE)).fetchall()
    if len(rows) != candle["samples"]:
        return False
    for event, price, received, digest, body, body_hash in rows:
        if (not _parse_iso(event) <= _parse_iso(received) <= _parse_iso(known_at)
                or len(digest) != 64 or any(digit not in "0123456789abcdef" for digit in digest)
                or hashlib.sha256(body.encode("utf-8")).hexdigest() != body_hash):
            return False
        receipt = json.loads(body)
        if not isinstance(receipt, dict):
            return False
        # The full hash covers the optional cumulative counter. A sampled
        # price candle uses the trade facts and has no interval-volume claim.
        receipt.pop("iol_day_counter", None)
        if receipt != {"identity": list(identity), "trade_at": event, "price": price, "wire_sha256": digest}:
            return False
    return True


def _materialized_guarded_samples(conn, observed_at, sample_source):
    """Source samples bypass the snapshot cursor; prove closed bars instead."""
    frames = {}
    seen = set()
    for series_id, bar_start, known_at, bar_end, body, body_hash, identity in conn.execute("""
        SELECT v.series_id,v.bar_start,v.known_at,v.bar_end,v.body_json,v.body_hash,s.identity_json
        FROM (SELECT * FROM candle_versions ORDER BY id DESC LIMIT ?) v
        JOIN candle_series s USING(series_id) ORDER BY v.id DESC
    """, (RECENT_VERSION_LIMIT,)):
        known, end = _parse_iso(known_at), _parse_iso(bar_end)
        if not end <= known <= observed_at or (
                observed_at - end).total_seconds() > FRESHNESS_TTL_SECONDS:
            continue
        version_key = (series_id, bar_start)
        if version_key in seen:
            continue
        seen.add(version_key)
        series = json.loads(identity)
        resolution = series.get("resolution")
        if (series.get("source") != sample_source or
                series.get("price_kind") != "TRADE_SAMPLES" or resolution not in ("1m", "5m")):
            continue
        if hashlib.sha256(body.encode("utf-8")).hexdigest() != body_hash:
            raise ValueError("GUARDED_CANDLE_BODY_HASH_MISMATCH")
        candle = json.loads(body)
        if (candle.get("quality") != "SAMPLED" or candle.get("start") != bar_start
                or candle.get("end") != bar_end
                or candle.get("synthetic") is not False or candle.get("volume") is not None
                or type(candle.get("samples")) is not int or candle["samples"] < 1):
            continue
        key = tuple(series[name] for name in ("symbol", "asset_class", "market", "currency", "settlement"))
        if sample_source == IOL_SAMPLE_SOURCE and not _iol_samples_match_receipts(
                conn, series_id, key, candle, known_at):
            continue
        basis = tuple(series[name] for name in ("adjustment", "adjustment_basis", "cash_multiplier"))
        group = frames.setdefault((key, basis), {})
        group.setdefault(resolution, known.isoformat())
        if set(group) == {"1m", "5m"}:
            return {"identity": list(key), "known_at_by_resolution": group}
    return {}


def collect_inputs(*, db_path: str, observed_at: str, sample_source: str | None = None,
                   query_budget_seconds: float = QUERY_BUDGET_SECONDS) -> dict[str, Any]:
    """Check the owned candle btrees and inputs in one bounded RO snapshot.

    Global physical integrity belongs to the existing full-db audit. Repeating
    that unrelated multi-GB scan in this ten-minute evidence producer evicts
    the live PAPER working set; a candle proof must not claim global integrity.
    """
    sample_source = _selected_sample_source(sample_source, observed_at=observed_at)
    if (type(query_budget_seconds) not in (int, float)
            or not 0 < query_budget_seconds <= QUERY_BUDGET_SECONDS):
        raise ValueError("CANDLE_EVIDENCE_QUERY_BUDGET_INVALID")
    observed = _parse_iso(observed_at).isoformat()
    deadline = time.monotonic() + query_budget_seconds
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True,
                           timeout=min(query_budget_seconds, .25))
    try:
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        required = set(REQUIRED_CANDLE_TABLES)
        missing = sorted(required - tables)
        if missing:
            raise RuntimeError("MISSING_REQUIRED_TABLES:" + ",".join(missing))
        table_checks = {}
        for table in REQUIRED_CANDLE_TABLES:
            # Names are fixed code-owned identifiers, never SQL/user input.
            rows = conn.execute(f"PRAGMA quick_check('{table}')").fetchall()
            table_checks[table] = "ok" if rows == [("ok",)] else "FAILED"
        if any(value != "ok" for value in table_checks.values()):
            raise sqlite3.DatabaseError("CANDLE_TABLE_INTEGRITY_UNVERIFIED")
        worker = conn.execute(
            "SELECT cursor,heartbeat_at,state FROM candle_worker_state WHERE id=1"
        ).fetchone()
        if worker is None:
            raise RuntimeError("CANDLE_WORKER_STATE_MISSING")
        # candle_dirty is a queue: rows whose bar_end is in the future are normal
        # open bars, not an integrity defect. Only overdue rows block GREEN.
        invalid_dirty_timestamp_count = conn.execute(
            "SELECT COUNT(*) FROM candle_dirty WHERE julianday(bar_end) IS NULL"
        ).fetchone()[0]
        dirty_due_bars, oldest = conn.execute(
            "SELECT COUNT(*), MIN(julianday(bar_end)) FROM candle_dirty "
            "WHERE julianday(bar_end) <= julianday(?)", (observed,)
        ).fetchone()
        oldest_age = None if oldest is None else max(0.0, round(
            (conn.execute("SELECT julianday(?)", (observed,)).fetchone()[0] - oldest) * 86400, 3))
        dirty_open_bars = conn.execute(
            "SELECT COUNT(*) FROM candle_dirty "
            "WHERE julianday(bar_end) > julianday(?)", (observed,)
        ).fetchone()[0]
        sample_tables = {"candle_versions", "candle_series"}
        if sample_source == IOL_SAMPLE_SOURCE:
            sample_tables.update(("candle_samples", "historical_raw_archive"))
        sampled_progress = (_materialized_guarded_samples(conn, _parse_iso(observed), sample_source)
                            if sample_tables <= tables else {})
        return {
            "current_cursor": worker[0],
            "heartbeat_at": worker[1],
            "worker_state": worker[2],
            "quick_check": DELEGATED_CHECK,
            "table_quick_checks": table_checks,
            "dirty_due_bars": dirty_due_bars, "oldest_due_age_s": oldest_age,
            "dirty_open_bars": dirty_open_bars,
            "invalid_dirty_timestamp_count": invalid_dirty_timestamp_count,
            "sample_source": sample_source,
            "guarded_current_sampled_progress": sampled_progress if sample_source == PPI_SAMPLE_SOURCE else {},
            "iol_sampled_progress": sampled_progress if sample_source == IOL_SAMPLE_SOURCE else {},
            "required_tables": sorted(required),
        }
    finally:
        conn.close()


def build_summary(
    *, baseline_cursor: Any, current_cursor: Any, worker_state: str,
    heartbeat_at: str, quick_check: str, dirty_due_bars: Any,
    dirty_open_bars: Any, invalid_dirty_timestamp_count: Any,
    observed_at: str, collection_error: str | None = None, oldest_due_age_s: float | None = None,
    required_tables: list[str] | None = None,
    table_quick_checks: dict[str, str] | None = None,
    guarded_current_sampled_progress: dict[str, Any] | None = None,
    sample_source: str | None = None,
    iol_sampled_progress: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build fail-closed proof. Open bars are reported but never treated as dirty."""
    sample_source = _selected_sample_source(sample_source, observed_at=observed_at)
    iol_selected = sample_source == IOL_SAMPLE_SOURCE
    baseline = (None if iol_selected and baseline_cursor is None
                else _as_nonnegative_int(baseline_cursor, "baseline_cursor"))
    current = _as_nonnegative_int(current_cursor, "current_cursor")
    due = _as_nonnegative_int(dirty_due_bars, "dirty_due_bars")
    open_bars = _as_nonnegative_int(dirty_open_bars, "dirty_open_bars")
    invalid = _as_nonnegative_int(invalid_dirty_timestamp_count, "invalid_dirty_timestamp_count")
    observed = _parse_iso(observed_at)
    scoped = table_quick_checks is not None
    integrity_ok = (
        quick_check == DELEGATED_CHECK
        and type(table_quick_checks) is dict
        and set(table_quick_checks) == set(REQUIRED_CANDLE_TABLES)
        and all(value == "ok" for value in table_quick_checks.values())
    ) if scoped else quick_check == "ok"
    try:
        heartbeat_age = (observed - _parse_iso(heartbeat_at)).total_seconds()
        fresh_heartbeat = 0 <= heartbeat_age <= FRESHNESS_TTL_SECONDS
    except ValueError:
        fresh_heartbeat = False
    if iol_selected:
        progress_check = {"iol_receipts_both_resolutions": bool(iol_sampled_progress)}
    elif guarded_current_sampled_progress:
        progress_check = {"guarded_current_both_resolutions": True}
    else:
        progress_check = {"cursor_strictly_advanced": current > baseline}
    checks = {
        "schema_collected": not collection_error,
        **progress_check,
        "candle_worker_running": worker_state == "RUNNING",
        "candle_heartbeat_fresh": fresh_heartbeat,
        ("candle_tables_quick_check_ok" if scoped else "sqlite_quick_check_ok"): integrity_ok,
        "dirty_due_bars_zero": due == 0,
        "dirty_timestamps_valid": invalid == 0,
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "source": ("porota-rc6-candle-inmarket-iol-evidence" if iol_selected
                   else "porota-rc6-candle-inmarket-verify"),
        "mode": "READ_ONLY_EVIDENCE",
        "observed_at": observed.isoformat(),
        "expires_at": (observed + timedelta(seconds=FRESHNESS_TTL_SECONDS)).isoformat(),
        "freshness_ttl_seconds": FRESHNESS_TTL_SECONDS,
        "status": "GREEN" if all(checks.values()) else "RED",
        "baseline_cursor": baseline,
        "current_cursor": current,
        "guarded_current_sampled_progress": ({} if iol_selected else guarded_current_sampled_progress or {}),
        **({"sample_source": sample_source, "iol_sampled_progress": iol_sampled_progress or {}}
           if iol_selected else {}),
        "worker_state": worker_state,
        "heartbeat_at": heartbeat_at,
        "sqlite_quick_check": quick_check,
        "integrity_scope": "CANDLE_EVIDENCE_TABLES" if scoped else "FULL_DATABASE_LEGACY_CALLER",
        "table_quick_checks": dict(table_quick_checks) if type(table_quick_checks) is dict else None,
        "global_database_integrity_owner": GLOBAL_INTEGRITY_OWNER,
        "global_database_integrity_status": "NOT_ASSERTED_BY_THIS_EVIDENCE",
        "dirty_due_bars": due, "oldest_due_age_s": oldest_due_age_s,
        "dirty_open_bars": open_bars,
        "invalid_dirty_timestamp_count": invalid,
        "required_tables": required_tables or [],
        "checks": checks,
        "collection_error": collection_error,
        "data_mutation": "EVIDENCE_JSON_ONLY",
        "orders": "NOT_CALLED",
    }


def journal_evidence(summary: dict[str, Any], sample_source: str) -> dict[str, Any] | None:
    """Project only the verifier's check codes, counts and normalized observation time."""
    if (not isinstance(summary, dict) or sample_source not in SAMPLE_SOURCES
            or summary.get("sample_source") != sample_source):
        return None
    checks = summary.get("checks")
    if not isinstance(checks, dict):
        return None
    if sample_source == IOL_SAMPLE_SOURCE:
        progress = "iol_receipts_both_resolutions"
    else:
        progress = "guarded_current_both_resolutions" if "guarded_current_both_resolutions" in checks else "cursor_strictly_advanced"
    if (set(checks) != JOURNAL_CHECKS | {progress, "candle_tables_quick_check_ok"}
            or any(type(value) is not bool for value in checks.values())):
        return None
    status = "GREEN" if all(checks.values()) else "RED"
    if summary.get("status") != status:
        return None
    try:
        observed = _parse_iso(summary["observed_at"]).isoformat()
    except (KeyError, ValueError, OverflowError):
        return None
    receipt = {"schema": JOURNAL_SCHEMA, "status": status, "sample_source": sample_source,
               "observed_at": observed, "checks": checks}
    if checks["schema_collected"]:
        state = summary.get("worker_state")
        receipt["worker_state"] = state if state in ("RUNNING", "BACKLOG") else "UNKNOWN"
        for key in ("current_cursor", "dirty_due_bars", "dirty_open_bars", "invalid_dirty_timestamp_count"):
            count = summary.get(key)
            if type(count) is not int or not 0 <= count < 2**63:
                return None
            receipt[key] = count
        # The host validates the public receipt a second time. Preserve only
        # bounded numeric diagnostics, never raw worker or DB output.
        age = summary.get("oldest_due_age_s")
        age_ms = summary.get("oldest_due_ms")
        if type(age) in (int, float) and 0 <= age < 2**52:
            age_ms = round(age * 1000)
        if (receipt["dirty_due_bars"] and type(age_ms) is int and 0 <= age_ms < 2**63):
            receipt["oldest_due_ms"] = age_ms
        observations = summary.get("boundary_observations")
        rounds = len(observations) if isinstance(observations, list) else summary.get("boundary_rechecks")
        if type(rounds) is int and 1 <= rounds <= 6:
            receipt["boundary_rechecks"] = rounds
    else:
        # The CLI builds a fallback RED on a collection exception. Its zeros are unmeasured.
        reason = summary.get("collection_failure")
        receipt["collection_failure"] = reason if isinstance(reason, str) and reason in COLLECTION_FAILURES else "COLLECTION_FAILED"
    return receipt


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Publish complete JSON or retain the previous file; never a partial file."""
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    encoded = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o640)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def _pending_boundary(summary, max_age):
    # A worker tick commits at most 100 due bars. If any remain, it writes
    # BACKLOG and the new heartbeat in that same transaction.
    failures = {k for k, v in summary["checks"].items() if not v}
    expected = {"dirty_due_bars_zero"}
    if summary.get("worker_state") == "BACKLOG":
        expected.add("candle_worker_running")
    age = summary.get("oldest_due_age_s")
    return (summary.get("sample_source") == IOL_SAMPLE_SOURCE and summary["status"] == "RED"
            and failures == expected and summary["dirty_due_bars"] > 0
            and age is not None and 0 <= age <= max_age)


def confirm_boundary(first, collect, *, sleep=time.sleep):
    """Re-read only an IOL boundary race in the existing verification process.

    Five 2s worker ticks cover the observed 9.4s fan-out, plus one tick.
    A stalled heartbeat, backlog beyond that interval or any other defect
    remains red. Never move the clock for a requested historical cut.
    """
    if not _pending_boundary(first, 4):
        return first
    samples = []
    current = first
    repeated_snapshot = False
    for _ in range(6):
        samples.append({k: current.get(k) for k in ("observed_at", "heartbeat_at", "dirty_due_bars",
                                                    "oldest_due_age_s", "worker_state", "status")})
        sleep(2)
        later = collect()
        elapsed = (_parse_iso(later["observed_at"]) - _parse_iso(first["observed_at"])).total_seconds()
        if (later.get("sample_source") != IOL_SAMPLE_SOURCE or not 0 < elapsed <= 14
                or _parse_iso(later["observed_at"]) <= _parse_iso(current["observed_at"])):
            break
        if not later["checks"]["candle_heartbeat_fresh"]:
            current = later
            break
        heartbeat = _parse_iso(later["heartbeat_at"])
        previous = _parse_iso(current["heartbeat_at"])
        if later["status"] == "GREEN":
            if heartbeat > previous and later["dirty_due_bars"] == 0 and all(later["checks"].values()):
                current = later
            break
        prior, current = current, later
        # A newly arrived, older interval is a different failure. Allow for
        # the two ages rounded to milliseconds in collect_inputs.
        if not _pending_boundary(later, first["oldest_due_age_s"] + elapsed + .002):
            break
        # The read and worker both poll every two seconds. One read can
        # precede the commit. It consumes a poll and proves no progress.
        if heartbeat == previous:
            if repeated_snapshot or any(later.get(k) != prior.get(k)
                                        for k in ("dirty_due_bars", "worker_state", "current_cursor")):
                break
            repeated_snapshot = True
        elif heartbeat < previous or later["dirty_due_bars"] >= prior["dirty_due_bars"]:
            break
    return {**current, "boundary_observations": samples}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-cursor", help="Snapshot baseline required for PPI evidence")
    parser.add_argument("--db-path", default=DEFAULT_DB_PATH)
    parser.add_argument("--observed-at")
    parser.add_argument("--summary-path", required=True, type=Path)
    parser.add_argument("--sample-source", choices=SAMPLE_SOURCES)
    parser.add_argument("--journal-receipt", action="store_true",
                        help="Emit the public check codes for this invocation as one JSON object")
    args = parser.parse_args()
    try:
        sample_source = _selected_sample_source(
            args.sample_source, observed_at=args.observed_at or datetime.now(timezone.utc).isoformat())
    except ValueError as exc:
        parser.error(str(exc))
    if sample_source == PPI_SAMPLE_SOURCE:
        # Historical replay requires an explicit date and archival output.
        # Backdating must not publish live scheduler receipts or replace latest.
        if (not args.observed_at or args.journal_receipt
                or args.summary_path.name == "candle_inmarket_latest.json"
                or args.summary_path.resolve().name == "candle_inmarket_latest.json"):
            parser.error("CANDLE_EVIDENCE_PPI_ARCHIVE_ONLY")
        if args.baseline_cursor is None:
            parser.error("--baseline-cursor is required for PPI evidence")
    collection_failure = None
    try:
        def collect():
            observed = args.observed_at or datetime.now(timezone.utc).isoformat()
            collected = collect_inputs(db_path=args.db_path, observed_at=observed, sample_source=sample_source)
            return build_summary(baseline_cursor=args.baseline_cursor, observed_at=observed, **collected)
        summary = collect()
        if not args.observed_at:
            summary = confirm_boundary(summary, collect)
    except Exception as exc:
        collection_failure = getattr(exc, "sqlite_errorname", None) or str(exc).partition(":")[0]
        summary = build_summary(
            baseline_cursor=args.baseline_cursor, current_cursor=0, worker_state="UNKNOWN",
            heartbeat_at="", quick_check="UNKNOWN", dirty_due_bars=0, dirty_open_bars=0,
            invalid_dirty_timestamp_count=0, observed_at=args.observed_at or datetime.now(timezone.utc).isoformat(),
            collection_error=f"{type(exc).__name__}:{exc}",
            table_quick_checks={}, sample_source=sample_source,
        )
    atomic_write_json(args.summary_path, summary)
    if args.journal_receipt:
        print(json.dumps(journal_evidence({**summary, "sample_source": sample_source,
                                           "collection_failure": collection_failure}, sample_source), sort_keys=True))
    else:
        print(f"INMARKET_CANDLE_EVIDENCE={summary['status']}|SUMMARY:{args.summary_path}")
    return 0 if summary["status"] == "GREEN" else 1


if __name__ == "__main__":
    raise SystemExit(main())

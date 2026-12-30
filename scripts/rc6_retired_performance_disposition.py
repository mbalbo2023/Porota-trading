"""One-shot, read-only content classifier for retirement of obsolete V1 copies.

Not a collector, report, host command, or deletion authority.  A future reviewed
disposition launcher must verify manifest, exact predecessor/source identity,
PAUSE/fence, paths/sidecars/custody and stable source snapshots before/after.
It may delete only independently approved obsolete bytes.  This function
never emits raw payloads, symbols, paths, identifiers or SQL error messages.
"""
from hashlib import sha256
import json
import math
import re
import sqlite3
import time

from rc6_performance.common import canonical, digest, stamp

SCHEMA = "rc6.retired-performance-disposition-content.v1"
ALLOWED = frozenset(("decision_evidence_snapshots", "market_snapshots", "paper_fills",
                     "paper_events", "universe_cycle_metrics"))
COLUMNS = {
    "events": ("id", "event_key", "source_table", "source_rowid", "recorded_at",
               "payload_sha256", "payload_json"),
    "cursors": ("source_key", "source_table", "last_rowid"),
    "state": ("key", "value_json"),
    "exit_probes": ("paper_id", "stage", "at", "detail_json"),
}
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_ROWS = 100_000
MAX_SECONDS = 30
MAX_PAYLOAD_BYTES = 1024 * 1024

# Exact V1 snapshot query; a changed joined position makes a fill copy
# unproven rather than allowing an approximate match to authorize disposal.
FILL = """SELECT f.rowid AS _rowid,f.*,p.symbol,p.asset_class,p.settlement,p.currency,p.market,
    p.quantity AS position_quantity,p.strategy_version,p.entry_price,p.entry_cost,p.features_json,
    p.status AS position_status,p.closed_at,p.exit_cost,p.gross_pnl,p.net_pnl,p.close_reason
    FROM paper_fills f JOIN paper_positions p USING(paper_id) WHERE f.rowid=?"""


def _hex(value):
    return type(value) is str and HEX.fullmatch(value) is not None


def _capture_metadata_valid(parsed):
    # Exact V1 report-only metadata shape. Unknown historical variants retain
    # the file, rather than assuming arbitrary metadata contains no custody.
    keys = {"status", "rows", "oversize_rows_not_captured", "started_at_tail",
            "source_key", "projected_scanner_rows", "evidence_cursor_seconds",
            "source_read_seconds", "source_deadline_stage", "context"}
    if type(parsed) is not dict or set(parsed) != keys or parsed["status"] != "CAPTURED":
        return False
    if not _hex(parsed["source_key"]):
        return False
    for key in ("rows", "oversize_rows_not_captured", "projected_scanner_rows"):
        if type(parsed[key]) is not int or parsed[key] < 0:
            return False
    for key in ("evidence_cursor_seconds", "source_read_seconds"):
        v = parsed[key]
        if type(v) not in (int, float) or not math.isfinite(v) or v < 0:
            return False
    stages = {"SOURCE_" + name.upper() for name in ALLOWED} | {"SOURCE_CONNECT", "SOURCE_SAFETY", "SOURCE_SCHEMA", "SOURCE_READ"}
    if parsed["source_deadline_stage"] is not None and parsed["source_deadline_stage"] not in stages:
        return False
    tails = parsed["started_at_tail"]
    if type(tails) is not dict or set(tails) - ALLOWED:
        return False
    for record in tails.values():
        if (type(record) is not dict or set(record) != {"status", "rowid"}
                or record["status"] != "START_AT_CURRENT_TAIL"
                or type(record["rowid"]) is not int or record["rowid"] < 0):
            return False
    ctx = parsed["context"]
    if type(ctx) is not dict or set(ctx) != {"mode", "decision_effect", "real_order_routes",
            "capture_git_sha", "configured_inputs_sha256", "configuration_fingerprint", "note"}:
        return False
    git_sha = ctx["capture_git_sha"]
    return (ctx["mode"] == "SHADOW" and ctx["decision_effect"] == "NONE"
            and ctx["real_order_routes"] == [] and type(git_sha) is str
            and (git_sha == "NO_VERIFICADO" or re.fullmatch("[0-9a-f]{40}", git_sha) is not None)
            and _hex(ctx["configured_inputs_sha256"]) and ctx["configuration_fingerprint"] == "NO_VERIFICADO"
            and ctx["note"] == "capture provenance does not rewrite historical decision provenance")


def classify_segment(archive, source, *, max_rows=MAX_ROWS, seconds=MAX_SECONDS,
                     clock=time.monotonic):
    """Prove exact duplicated content, or conservatively retain the segment.

    Both supplied connections must be dedicated and already in explicit read-only
    transactions.  No writes, caller-controlled SQL or row data is returned.
    Even a positive content result is NOT authorization to delete a file.
    """
    checked = 0

    def result(reason, proven=False):
        return {"schema": SCHEMA, "state": "DUPLICATE_CONTENT_ONLY" if proven else "RETAIN",
                "reason": reason, "checked_events": checked,
                "deletion_authority": False, "requires_physical_custody_attestation": True}

    if type(max_rows) is not int or not 1 <= max_rows <= MAX_ROWS or (
            type(seconds) not in (int, float) or not 0 < seconds <= MAX_SECONDS):
        return result("INVALID_DIAGNOSTIC_BOUND")
    deadline = clock() + seconds
    conns = (archive, source)
    if archive is source or any(not isinstance(c, sqlite3.Connection) for c in conns):
        return result("DISTINCT_CONNECTIONS_REQUIRED")

    def expired():
        return clock() >= deadline

    def guard():
        if expired():
            raise TimeoutError

    active_handlers = []
    try:
        for c in conns:
            if not c.in_transaction or c.execute("PRAGMA query_only").fetchone()[0] != 1:
                return result("READ_ONLY_SNAPSHOT_REQUIRED")
            if c.row_factory is not sqlite3.Row:
                return result("ROW_IDENTITY_REQUIRED")
            c.set_progress_handler(expired, 1000)
            active_handlers.append(c)
        definitions = archive.execute(
            "SELECT type,name FROM sqlite_master WHERE type IN ('table','view','trigger')").fetchall()
        if {tuple(r) for r in definitions} != {("table", t) for t in COLUMNS}:
            return result("UNKNOWN_ARCHIVE_SCHEMA")
        for table, expected in COLUMNS.items():
            guard()
            cols = tuple(row["name"] for row in archive.execute(f'PRAGMA table_info("{table}")'))
            if cols != expected:
                return result("UNKNOWN_ARCHIVE_COLUMNS")
        # An EXIT timing/cause probe may be unique evidence.  Do not assume
        # the operational ledger records the same time/cause or discard it.
        if archive.execute("SELECT 1 FROM exit_probes LIMIT 1").fetchone():
            return result("EXIT_PROBE_CUSTODY_REQUIRED")
        guard()
        source_state = source.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchmany(2)
        if len(source_state) != 1 or tuple(source_state[0]) != ("PRODUCTION_PAPER", 0):
            return result("PAPER_SOURCE_UNVERIFIED")
        # The only admitted collector metadata is the V1 cursor and last
        # capture record.  Unknown state or unknown cursor source is retained.
        metadata_seen = set()
        for row in archive.execute("SELECT key,CASE WHEN length(CAST(value_json AS BLOB)) <= 1048576 THEN value_json ELSE NULL END AS value_json FROM state LIMIT 2"):
            guard()
            if row["key"] != "last_capture" or row["key"] in metadata_seen:
                return result("UNKNOWN_COLLECTOR_STATE")
            metadata_seen.add(row["key"])
            v = row["value_json"]
            if type(v) is not str or len(v.encode()) > MAX_PAYLOAD_BYTES:
                return result("COLLECTOR_STATE_INVALID")
            parsed = json.loads(v)
            if not _capture_metadata_valid(parsed) or canonical(parsed) != v:
                return result("COLLECTOR_STATE_INVALID")
        cursor_rows = archive.execute("SELECT source_key,source_table,last_rowid FROM cursors LIMIT 1025").fetchall()
        if len(cursor_rows) > 1024:
            return result("CURSOR_CENSUS_BOUND")
        cursor_keys = {}
        for row in cursor_rows:
            if not _hex(row["source_key"]) or row["source_table"] not in ALLOWED or (
                    type(row["last_rowid"]) is not int or row["last_rowid"] < 0):
                return result("UNKNOWN_COLLECTOR_CURSOR")
            cursor_keys.setdefault(row["source_table"], []).append((row["source_key"], row["last_rowid"]))
        for row in archive.execute(
                "SELECT event_key,source_table,source_rowid,recorded_at,payload_sha256,"
                "CASE WHEN length(CAST(payload_json AS BLOB)) <= 1048576 THEN payload_json ELSE NULL END AS payload_json "
                "FROM events ORDER BY id LIMIT ?", (max_rows + 1,)):
            guard()
            if checked == max_rows:
                return result("EVENT_CENSUS_BOUND")
            table, rid, payload = row["source_table"], row["source_rowid"], row["payload_json"]
            if table not in ALLOWED or type(rid) is not int or rid <= 0 or not _hex(row["event_key"]):
                return result("UNKNOWN_EVENT_SOURCE")
            if type(payload) is not str or len(payload.encode()) > MAX_PAYLOAD_BYTES or (
                    sha256(payload.encode()).hexdigest() != row["payload_sha256"]):
                return result("ARCHIVE_PAYLOAD_UNVERIFIED")
            decoded = json.loads(payload)
            if not isinstance(decoded, dict) or decoded.get("_rowid") != rid or canonical(decoded) != payload:
                return result("ARCHIVE_PAYLOAD_UNVERIFIED")
            if "scanner_projection" in decoded:
                # A lossy/compacted payload is not an exact duplicate without
                # independently verified projection custody.  Do not guess.
                return result("PROJECTED_EVENT_CUSTODY_REQUIRED")
            if table == "decision_evidence_snapshots":
                nested = decoded.get("payload_json")
                if type(nested) is not str or sha256(nested.encode()).hexdigest() != decoded.get("payload_sha256"):
                    return result("DECISION_EVIDENCE_UNVERIFIED")
            query = FILL if table == "paper_fills" else f'SELECT rowid AS _rowid,* FROM "{table}" WHERE rowid=?'
            live = source.execute(query, (rid,)).fetchmany(2)
            if len(live) != 1 or canonical(dict(live[0])) != payload:
                return result("NATIVE_COPY_NOT_PROVEN")
            if not any(last >= rid and digest([key, table, rid]) == row["event_key"]
                       for key, last in cursor_keys.get(table, ())):
                return result("ARCHIVE_EVENT_PROVENANCE_UNVERIFIED")
            if type(row["recorded_at"]) is not str or len(row["recorded_at"]) > 64:
                return result("ARCHIVE_EVENT_CLOCK_UNVERIFIED")
            try:
                stamp(row["recorded_at"])
            except (ValueError, TypeError, OverflowError):
                return result("ARCHIVE_EVENT_CLOCK_UNVERIFIED")
            checked += 1
        guard()
        return result("EXACT_NATIVE_DUPLICATES_PROVEN", True)
    except TimeoutError:
        return result("DIAGNOSTIC_DEADLINE")
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError, RecursionError):
        return result("DIAGNOSTIC_DEADLINE" if expired() else "READ_ONLY_EVIDENCE_UNVERIFIED")
    finally:
        for c in active_handlers:
            c.set_progress_handler(None, 0)

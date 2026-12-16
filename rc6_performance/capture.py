"""Bounded read-only source capture; evidence has its own database and writer lock.

Starts at the current tail, never reimports production history. Source reads
require WAL, query_only, a statement deadline, row/byte limits and PAPER safety.
"""
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .common import canonical, digest, stamp
from .segments import (CREATE_TABLES, SEGMENT_LIMIT_BYTES, TABLES as EVIDENCE_TABLES,
                       capture_write_guard, evidence_bytes,
                       evidence_paths, rollover_when_full)

LOG = logging.getLogger("rc6_performance")
TABLES = ("decision_evidence_snapshots", "market_snapshots", "paper_fills", "paper_events", "universe_cycle_metrics")
# Only these tables feed the evidence report. Give executed fills first access
# to the batch byte budget when the decision stream is busy.
REPORT_TABLES = ("paper_fills", "universe_cycle_metrics", "decision_evidence_snapshots")
CAPTURE_ENV = "POROTA_RC6_PERFORMANCE_SHADOW_CAPTURE"
CONFIG_KEYS = ("PAPER_SIGNAL_MIN_SAMPLES", "PAPER_SIGNAL_WINDOW_MINUTES", "PAPER_BOOK_MAX_AGE_SECONDS",
               "PAPER_SCORE_THRESHOLD", "PAPER_STOP_LOSS_PCT", "PAPER_TARGET_GAIN_PCT", "PAPER_MAX_HOLD_MINUTES",
               "PAPER_ECONOMIC_GATE_MODE", "PAPER_AI_GATE_MODE", "PAPER_EOD_POLICY", "PAPER_SPOT_CARRY_POLICY",
               "PAPER_INTRADAY_FEE_REBATE")


def _scanner_projection(payload, original):
    """Keep only the report inputs of a large cycle, bound to the original bytes."""
    if len(original) > 1024 * 1024:
        return None
    detail = payload.get("detail")
    if not isinstance(detail, str):
        return None
    try:
        budget = json.loads(detail[detail.index("{"):])
        fields = {k: budget[k] for k in ("rotation_pool", "rotation_slots", "estimated_cycle_seconds",
                                         "required_samples", "window_minutes")}
        if budget.get("active_plan"):
            fields["feasible"] = budget["feasible"]
            fields["active_plan"] = {k: budget["active_plan"][k]
                                     for k in ("active_budget", "full_catalog_budget")}
        # A later worker can publish the same cursor. Keep the scanner's own
        # coordinates, never the release of the process compacting the row.
        if "paper_family_scan" in budget:
            scan = budget["paper_family_scan"]
            fields["paper_family_scan"] = {
                key: scan[key] for key in ("source_sha", "source_tree")
                if isinstance(scan, dict) and isinstance(scan.get(key), str) and len(scan[key]) == 40
            }
        kept = {k: payload[k] for k in ("_rowid", "id", "started_at", "finished_at") if k in payload}
        kept["detail"] = canonical(fields)
        kept["scanner_projection"] = {"schema": "scanner-budget.v1", "source_bytes": len(original),
                                      "source_sha256": hashlib.sha256(original).hexdigest()}
        # Also reject an escaped unpaired surrogate in a nested budget.
        return canonical(kept).encode()
    except (KeyError, TypeError, ValueError, RecursionError, OverflowError):
        return None


def capture_context():
    inputs = {key: os.environ.get(key) for key in CONFIG_KEYS}
    sha = os.environ.get("POROTA_BUILD_SHA")
    if not sha or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        sha = "NO_VERIFICADO"
    return {"mode": "SHADOW", "decision_effect": "NONE", "real_order_routes": [],
            "capture_git_sha": sha, "configured_inputs_sha256": digest(inputs),
            "configuration_fingerprint": "NO_VERIFICADO",
            "note": "capture provenance does not rewrite historical decision provenance"}


class EvidenceStore:
    def __init__(self, path, *, maximum_bytes=SEGMENT_LIMIT_BYTES, minimum_free_bytes=0):
        self.path = Path(path).resolve()
        self.maximum_bytes = maximum_bytes
        self.minimum_free_bytes = minimum_free_bytes
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # The historical base remains present; a manifest never rewrites it.
        active = evidence_paths(self.path)[-1]
        if active.exists():
            with closing(sqlite3.connect(active.as_uri()+"?mode=ro", uri=True, timeout=.005)) as existing:
                tables = {r[0] for r in existing.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables - EVIDENCE_TABLES:
                    raise ValueError("SEPARATE_EVIDENCE_DATABASE_REQUIRED")
                if tables == EVIDENCE_TABLES and existing.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
                    return
        with closing(self.connect()) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(CREATE_TABLES)

    def connect(self):
        # Other processes may have published a successor after construction.
        c = sqlite3.connect(evidence_paths(self.path)[-1], timeout=.005)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=5")
        return c

    def at_capacity(self):
        return evidence_bytes(evidence_paths(self.path)[-1]) >= self.maximum_bytes

    def ensure_writable(self):
        # Serializes rollover without acquiring a lock on the trading DB.
        return rollover_when_full(self.path, self.maximum_bytes, minimum_free_bytes=self.minimum_free_bytes)

    def probe(self, paper_id, stage, at, detail):
        try:
            if not self.ensure_writable():
                return False
            stamp(at)
            with closing(self.connect()) as c, c:
                c.execute("INSERT OR IGNORE INTO exit_probes VALUES(?,?,?,?)",
                          (paper_id, stage, at, canonical(detail)))
            return True
        except (OSError, ValueError, sqlite3.Error):
            return False


class ExitTelemetry:
    """Optional diagnostics; failure has no authority over the exit executor."""
    def __init__(self, path):
        self.store = EvidenceStore(path)

    def record(self, paper_id, stage, at, cause=None):
        if not self.store.probe(paper_id, stage, at, {"cause": cause, "mode": "SHADOW", "real_order_routes": []}):
            LOG.warning("EXIT_TELEMETRY_DROPPED:stage=%s", stage)


class BoundedCapture:
    def __init__(self, source, evidence, *, rows_per_table=100, seconds=.15, maximum_payload_bytes=65536,
                 report_only=False):
        self.source = Path(source).resolve()
        self.evidence = evidence
        if self.source == evidence.path:
            raise ValueError("SEPARATE_EVIDENCE_DATABASE_REQUIRED")
        if not 1 <= rows_per_table <= 500 or not 0 < seconds <= 1:
            raise ValueError("BOUNDED_SOURCE_BUDGET_REQUIRED")
        self.rows, self.seconds, self.max_payload = rows_per_table, seconds, maximum_payload_bytes
        stat = self.source.stat()
        self.source_identity = stat.st_dev, stat.st_ino
        self._schema_version = None
        self._known_tables = frozenset()
        source_identity = [str(self.source), stat.st_dev, stat.st_ino]
        if report_only:
            # Establish a tail cursor on reactivation. Subsequent starts
            # resume this cursor. The pre-pause cursors remain in the archive.
            source_identity.append("REPORT_SOURCES_V1")
        self.source_key = digest(source_identity)
        self.tables = REPORT_TABLES if report_only else TABLES
        self.stage = "INIT"
        self.source_deadline_hit = False

    def read_batch(self):
        self.stage = "EVIDENCE_CURSOR"
        self.source_deadline_hit = False
        started = time.monotonic()
        deadline = started + self.seconds
        self.source_deadline_stage = None

        def expired(now=None):
            if not self.source_deadline_hit and (time.monotonic() if now is None else now) > deadline:
                self.source_deadline_hit = True
                self.source_deadline_stage = self.stage
            return self.source_deadline_hit

        def require_time():
            # Before any rows can be retained, charge a timeout to the
            # operation just completed, even for statements below 200 VM ops.
            now = time.monotonic()
            if expired(now):
                raise TimeoutError("SOURCE_DEADLINE")
            return now

        data, cursors, starts, dropped, serialized_bytes = [], {}, {}, 0, 0
        projected = 0
        with closing(self.evidence.connect()) as target:
            prior = {r["source_table"]: r["last_rowid"] for r in target.execute(
                "SELECT * FROM cursors WHERE source_key=?", (self.source_key,))}
        source_started = require_time()  # Cursor lookup consumes the same deadline.
        self.stage = "SOURCE_OPEN"
        before = self.source.stat()
        if (before.st_dev, before.st_ino) != self.source_identity:
            raise ValueError("CAPTURE_SOURCE_CHANGED")
        require_time()
        with closing(sqlite3.connect(self.source.as_uri()+"?mode=ro", uri=True, timeout=.005)) as source:
            require_time()
            source.row_factory = sqlite3.Row
            source.execute("PRAGMA query_only=ON")
            source.execute("PRAGMA busy_timeout=5")
            source.set_progress_handler(expired, 200)
            if source.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise ValueError("SOURCE_WAL_REQUIRED")
            require_time()
            source.execute("BEGIN")
            require_time()
            self.stage = "SOURCE_SAFETY"
            state = source.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if not state or tuple(state) != ("PRODUCTION_PAPER", 0):
                raise ValueError("PAPER_SOURCE_SAFETY_REQUIRED")
            require_time()
            self.stage = "SOURCE_CATALOG"
            # Only reuse table presence for the same DB and schema. The safety
            # row, cursors and all data are read again on every poll.
            version = source.execute("PRAGMA main.schema_version").fetchone()[0]
            if version != self._schema_version:
                require_time()
                names = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self._known_tables = frozenset(names.intersection(self.tables))
                self._schema_version = version
            for table in self.tables:
                if expired():
                    break
                if table not in self._known_tables:
                    continue
                self.stage = "SOURCE_" + table.upper()
                if table not in prior:
                    tail = source.execute(f'SELECT COALESCE(MAX(rowid),0) FROM "{table}"').fetchone()[0]
                    cursors[table] = tail
                    starts[table] = {"status": "START_AT_CURRENT_TAIL", "rowid": tail}
                    continue
                if table == "paper_fills":
                    query = """SELECT f.rowid AS _rowid,f.*,p.symbol,p.asset_class,p.settlement,p.currency,p.market,
                        p.quantity AS position_quantity,p.strategy_version,p.entry_price,p.entry_cost,p.features_json,
                        p.status AS position_status,p.closed_at,p.exit_cost,p.gross_pnl,p.net_pnl,p.close_reason
                        FROM paper_fills f JOIN paper_positions p USING(paper_id)
                        WHERE f.rowid>? ORDER BY f.rowid LIMIT ?"""
                else:
                    query = f'SELECT rowid AS _rowid,* FROM "{table}" WHERE rowid>? ORDER BY rowid LIMIT ?'
                cursors[table] = prior[table]
                with closing(source.execute(query, (prior[table], self.rows))) as rows:
                    for row in rows:
                        if expired():
                            break
                        payload = dict(row)
                        if table == "decision_evidence_snapshots":
                            actual = hashlib.sha256(payload["payload_json"].encode()).hexdigest()
                            if actual != payload["payload_sha256"]:
                                raise ValueError("IMMUTABLE_DECISION_HASH_MISMATCH")
                        text = canonical(payload)
                        original = text.encode()
                        size = len(original)
                        compact = table == "universe_cycle_metrics" and size > self.max_payload
                        if compact:
                            reduced = _scanner_projection(payload, original)
                            if reduced is not None:
                                text = reduced.decode()
                                size = len(reduced)
                        if size > self.max_payload:
                            dropped += 1
                            cursors[table] = row["_rowid"]
                            continue
                        if serialized_bytes + size > 1024*1024:
                            break
                        serialized_bytes += size
                        projected += int(compact)
                        cursors[table] = row["_rowid"]
                        data.append((digest([self.source_key, table, row["_rowid"]]), table, row["_rowid"], text))
                if self.source_deadline_hit:
                    break
            # There may be no next row or table to check the last operation.
            if not expired():
                self.stage = "SOURCE_CLOSE"
            source.set_progress_handler(None, 0)
            source.rollback()
        after = self.source.stat()
        if (after.st_dev, after.st_ino) != self.source_identity:
            raise ValueError("CAPTURE_SOURCE_CHANGED")
        finished = time.monotonic()
        expired(finished)
        # Preserve completed rows. If the budget expired before *any* progress,
        # do not publish a fresh empty success or advance a capture cursor.
        if self.source_deadline_hit and all(prior.get(t) == row for t, row in cursors.items()):
            raise TimeoutError("SOURCE_DEADLINE")
        self.stage = "EVIDENCE_ROLLOVER"
        try:
            writable = self.evidence.ensure_writable()
        except ValueError as exc:
            if str(exc) == "EVIDENCE_DISK_RESERVE_REQUIRED":
                return {"status": "EVIDENCE_DISK_RESERVE_REQUIRED", "rows": 0}
            raise
        if not writable:
            return {"status": "EVIDENCE_CAPACITY_REACHED", "rows": 0}
        at = datetime.now(timezone.utc).isoformat()
        report = {"status": "CAPTURED", "rows": len(data), "oversize_rows_not_captured": dropped,
                  "started_at_tail": starts, "source_key": self.source_key, "projected_scanner_rows": projected,
                  "evidence_cursor_seconds": source_started - started,
                  "source_read_seconds": finished - source_started, "source_deadline_stage": self.source_deadline_stage,
                  "context": capture_context()}
        if not data and all(prior.get(table) == cursor for table, cursor in cursors.items()):
            return report
        # Rollover and capture commits share one narrow lock.  A probe that was
        # already open may finish on the old shard; it cannot advance cursors.
        self.stage = "EVIDENCE_COMMIT"
        with capture_write_guard(self.evidence.path):
            active = evidence_paths(self.evidence.path)[-1]
            with closing(self.evidence.connect()) as target, target:
                connected = Path(target.execute("PRAGMA database_list").fetchone()[2]).resolve()
                if connected != active:
                    raise ValueError("EVIDENCE_CAPTURE_STALE_SEGMENT")
                current = {r["source_table"]: r["last_rowid"] for r in target.execute(
                    "SELECT * FROM cursors WHERE source_key=?", (self.source_key,))}
                if current != prior:
                    # No partial event/cursor commit and no silent replay.
                    raise ValueError("EVIDENCE_CAPTURE_CURSOR_CHANGED_RETRY")
                for event_key, table, rowid, payload in data:
                    target.execute("INSERT OR IGNORE INTO events VALUES(NULL,?,?,?,?,?,?)",
                                   (event_key, table, rowid, at,
                                    hashlib.sha256(payload.encode()).hexdigest(), payload))
                for table, cursor in cursors.items():
                    target.execute("INSERT OR REPLACE INTO cursors VALUES(?,?,?)",
                                   (self.source_key, table, cursor))
                target.execute("INSERT OR REPLACE INTO state VALUES('last_capture',?)",
                               (canonical(report),))
        return report


def _capture_failure(capture, exc):
    """Report a bounded diagnostic without SQL, paths or exception messages."""
    code = getattr(exc, "sqlite_errorcode", None)
    if type(code) is not int or not 0 <= code <= 0xffff:
        code = -1
    reason = {sqlite3.SQLITE_BUSY: "SQLITE_BUSY", sqlite3.SQLITE_LOCKED: "SQLITE_LOCKED",
              sqlite3.SQLITE_INTERRUPT: "SQLITE_INTERRUPT"}.get(
                  code & 255, "SQLITE_OTHER" if isinstance(exc, sqlite3.Error) else "OTHER")
    if ((capture.stage == "EVIDENCE_CURSOR" or capture.stage.startswith("SOURCE_")) and capture.source_deadline_hit
            and (reason == "SQLITE_INTERRUPT" or isinstance(exc, TimeoutError))):
        reason = "SOURCE_DEADLINE"
    return type(exc).__name__, capture.stage, code, reason


def publish_report(store, cycle):
    from .report import worker_report_bytes

    target = Path(str(store.path) + ".latest.json")
    published = worker_report_bytes(store.path, cycle, segment_limit=store.maximum_bytes,
                                    disk_reserve=store.minimum_free_bytes)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp",
                                     delete=False) as stream:
        staged = Path(stream.name)
        try:
            stream.write(published)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)


def _poll_window(seconds):
    """Counts since the previous successful publication, local to this worker."""
    return {"started_at": datetime.now(timezone.utc).isoformat(), "source_budget_ms": round(seconds * 1000),
            "attempts": 0, "completed": 0, "partial": 0, "failed": 0, "paused": 0,
            "publication_failures": 0, "deadlines": {}, "first_deadline_at": None,
            "last_deadline_at": None, "projected_scanner_rows": 0, "oversize_rows_not_captured": 0}


def _deadline(window, stage):
    at = datetime.now(timezone.utc).isoformat()
    window["first_deadline_at"] = window["first_deadline_at"] or at
    window["last_deadline_at"] = at
    counts = window["deadlines"]
    counts[stage] = counts.get(stage, 0) + 1


def run_worker(source, stop, *, minimum_free_bytes=0):
    import fcntl
    os.nice(10)
    evidence_path = str(source)+".performance.sqlite"
    # Locks only this new evidence writer, never the trading DB or PPI Watch.
    lock_path = evidence_path + ".writer.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        store = EvidenceStore(evidence_path, minimum_free_bytes=minimum_free_bytes)
        capture = BoundedCapture(source, store, report_only=True)
        next_report = 0.0
        retry_report = False
        last_status = last_warning = None
        window = _poll_window(capture.seconds)
        while not stop.is_set():
            window["attempts"] += 1
            try:
                report = capture.read_batch()
                if report["status"] != "CAPTURED":
                    window["paused"] += 1
                elif report.get("source_deadline_stage"):
                    window["partial"] += 1
                    _deadline(window, report["source_deadline_stage"])
                else:
                    window["completed"] += 1
                for key in ("projected_scanner_rows", "oversize_rows_not_captured"):
                    window[key] += report.get(key, 0)
                now = time.monotonic()
                changed = report["status"] != last_status
                if changed and report["status"] != "CAPTURED":
                    LOG.warning("PERFORMANCE_CAPTURE:%s", report["status"])
                last_status = report["status"]
                if now >= next_report or changed or retry_report:
                    retrying = retry_report and now < next_report and not changed
                    retry_report = False
                    if not retrying:
                        next_report = now + 300
                    capture.stage = "REPORT"
                    publish_report(store, {**report, "polls": {**window, "deadlines": dict(window["deadlines"])}})
                    window = _poll_window(capture.seconds)
                last_warning = None
            except (sqlite3.Error, ValueError, OSError) as exc:
                failure = _capture_failure(capture, exc)
                if capture.stage == "REPORT":
                    window["publication_failures"] += 1
                else:
                    window["failed"] += 1
                    if failure[-1] == "SOURCE_DEADLINE":
                        _deadline(window, capture.stage)
                # Retry publication once on a normal poll after transient contention.
                # No trading write, extra capture loop or source timeout extension.
                if capture.stage == "REPORT" and failure[-1] in ("SQLITE_BUSY", "SQLITE_LOCKED"):
                    retry_report = not retrying
                if failure != last_warning:
                    LOG.warning("PERFORMANCE_CAPTURE_UNVERIFIED:%s stage=%s sqlite_code=%d reason=%s", *failure)
                last_warning = failure
            stop.wait(5)

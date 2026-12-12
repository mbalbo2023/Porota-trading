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
        source_identity = [str(self.source), stat.st_dev, stat.st_ino]
        if report_only:
            # Establish a tail cursor on reactivation. Subsequent starts
            # resume this cursor. The pre-pause cursors remain in the archive.
            source_identity.append("REPORT_SOURCES_V1")
        self.source_key = digest(source_identity)
        self.tables = REPORT_TABLES if report_only else TABLES

    def read_batch(self):
        deadline = time.monotonic() + self.seconds
        data, cursors, starts, dropped, serialized_bytes = [], {}, {}, 0, 0
        with closing(self.evidence.connect()) as target:
            prior = {r["source_table"]: r["last_rowid"] for r in target.execute(
                "SELECT * FROM cursors WHERE source_key=?", (self.source_key,))}
        with closing(sqlite3.connect(self.source.as_uri()+"?mode=ro", uri=True, timeout=.005)) as source:
            source.row_factory = sqlite3.Row
            source.execute("PRAGMA query_only=ON")
            source.execute("PRAGMA busy_timeout=5")
            source.set_progress_handler(lambda: int(time.monotonic() > deadline), 200)
            if source.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                raise ValueError("SOURCE_WAL_REQUIRED")
            source.execute("BEGIN")
            state = source.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
            if not state or tuple(state) != ("PRODUCTION_PAPER", 0):
                raise ValueError("PAPER_SOURCE_SAFETY_REQUIRED")
            tables = {r[0] for r in source.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in self.tables:
                if time.monotonic() > deadline:
                    break
                if table not in tables:
                    continue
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
                        if time.monotonic() > deadline:
                            break
                        payload = dict(row)
                        if table == "decision_evidence_snapshots":
                            actual = hashlib.sha256(payload["payload_json"].encode()).hexdigest()
                            if actual != payload["payload_sha256"]:
                                raise ValueError("IMMUTABLE_DECISION_HASH_MISMATCH")
                        text = canonical(payload)
                        size = len(text.encode())
                        if size > self.max_payload:
                            dropped += 1
                            cursors[table] = row["_rowid"]
                            continue
                        if serialized_bytes + size > 1024*1024:
                            break
                        serialized_bytes += size
                        cursors[table] = row["_rowid"]
                        data.append((digest([self.source_key, table, row["_rowid"]]), table, row["_rowid"], text))
            source.rollback()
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
                  "started_at_tail": starts, "source_key": self.source_key,
                  "source_read_seconds": self.seconds-(deadline-time.monotonic()), "context": capture_context()}
        if not data and all(prior.get(table) == cursor for table, cursor in cursors.items()):
            return report
        # Rollover and capture commits share one narrow lock.  A probe that was
        # already open may finish on the old shard; it cannot advance cursors.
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
        last_status = last_warning = None
        while not stop.is_set():
            try:
                report = capture.read_batch()
                now = time.monotonic()
                changed = report["status"] != last_status
                if changed and report["status"] != "CAPTURED":
                    LOG.warning("PERFORMANCE_CAPTURE:%s", report["status"])
                last_status = report["status"]
                if now >= next_report or changed:
                    next_report = now + 300
                    publish_report(store, report)
                last_warning = None
            except (sqlite3.Error, ValueError, OSError) as exc:
                failure = type(exc).__name__
                if failure != last_warning:
                    LOG.warning("PERFORMANCE_CAPTURE_UNVERIFIED:%s", failure)
                last_warning = failure
            stop.wait(5)

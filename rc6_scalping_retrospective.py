"""Read-only reconciliation of retained scalping evaluations and cycle receipts.

The recorded visible-lot fee comparison is a candidate screen. It supplies
neither a fill, a counterfactual price path, nor realized trading performance.
"""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
import fcntl
from heapq import heapify, heappush, heapreplace
from functools import lru_cache
import sqlite3
import stat
from datetime import timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
import time

from bs_instrument_contracts import aware_datetime
from cg_paper_workspace import artifact_root, checked_path, database_path, identity_from_connection
from co_market_sessions_hf6 import TZ
from rc6_learning_storage import DB_NAME, writer, source_reader


SCHEMA = "rc6.scalping-retrospective.v1"
FILENAME = "scalping_retrospective_latest.json"
MAX_ROWS = 50000
MAX_SECONDS = 5
MAX_DETAIL = 5000
MAX_CELL = 32768
MAX_INPUT_BYTES = 32 * 1024 * 1024
_CONTRACT_PART = re.compile(r"[A-Z0-9][A-Z0-9./_-]{0,79}")
_RECEIPT_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,127}")


def _clock(value):
    return aware_datetime(value).astimezone(timezone.utc).isoformat(timespec="microseconds")


def _identity(values):
    key = tuple(values)
    if len(key) != 5 or any(not isinstance(value, str) or not 0 < len(value) <= 80 for value in key):
        raise ValueError("SCALPING_RETROSPECTIVE_IDENTITY_INVALID")
    return key


def _number(value, *, positive=False):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("SCALPING_RECORDED_COMPARISON_INVALID") from None
    if not result.is_finite() or result < 0 or positive and result <= 0 or abs(result.adjusted()) > 100:
        raise ValueError("SCALPING_RECORDED_COMPARISON_INVALID")
    return result


def _comparison(encoded, evaluated, currency):
    economics = json.loads(encoded)
    row = economics.get("intraday_cost_comparison")
    if not isinstance(row, dict) or row.get("state") != "SHADOW_COMPARISON":
        return None
    if (row.get("scope") != "SAME_VISIBLE_LOT_AT_CURRENT_BOOK" or row.get("entry_authority") is not False
            or row.get("currency") != currency or _clock(row["observed_at"]) != evaluated):
        raise ValueError("SCALPING_RECORDED_COMPARISON_SCOPE_MISMATCH")
    fields = ("quantity", "buy_notional", "sell_notional", "full_fees", "intraday_fees", "modeled_rebate",
              "full_required_move_fraction", "intraday_required_move_fraction", "observed_range_fraction")
    values = {name: _number(row[name], positive=name in {"quantity", "buy_notional", "sell_notional"})
              for name in fields}
    full, intraday, observed = (values[name] for name in
        ("full_required_move_fraction", "intraday_required_move_fraction", "observed_range_fraction"))
    if (values["full_fees"] < values["intraday_fees"] or full < intraday
            or values["full_fees"] - values["intraday_fees"] != values["modeled_rebate"]
            or row.get("full_range_above_cost") is not (observed > full)
            or row.get("intraday_range_above_cost") is not (observed > intraday)):
        raise ValueError("SCALPING_RECORDED_COMPARISON_INCONSISTENT")
    return {"scope": "RECORDED_CANDIDATE_VISIBLE_LOT", "actual_fill_attribution": "NOT_ASSESSED",
            **{name: str(value) for name, value in values.items()},
            "full_range_above_cost": observed > full, "intraday_range_above_cost": observed > intraday,
            "rebate_changes_range_screen": observed > intraday and observed <= full,
            "realized_pnl": None}


ALGORITHM = "rc6.scalping-stream-reconciliation.v3"
PROCESSING_SHA256 = sha256(Path(__file__).read_bytes()).hexdigest()
# Earlier publisher changes admit only completed cohorts. One separately
# reviewed, exact #310 predecessor also permits its CANDIDATES checkpoint
# because this successor changes only the roster read plan and diagnostics.
_COMPATIBLE_COMPLETED_PROJECTION = "707b023f865c62b53d9b630a78f5beefe381000ad3aab068632e17c1cbc0f4ee"
_COMPLETED_PROJECTION_289 = "5faa1d113350329400431b9e5be6e75a0f9e2ec48da21103a9c54f128978d9c6"
_COMPLETED_PROJECTION_299 = "621a62c3a41302537d1a1937ace9a5d60c008b44d36c5cfe6db324a60adcf6af"
_COMPLETED_PROJECTION_302 = "722c9ea6655d495326e71590247a2e964b79a913b3e39cefacb926533a10baac"
# This exact #310 source hash permits only its CANDIDATES checkpoint. Keep
# captured cycle claims, source coordinates, cutoff, cursor and processing hash.
_COMPATIBLE_PROJECTION_310 = "91476b06ba06f0a144754bfa3886fc63702f8fd76b88b852a3d6f17892c615b9"
# #319 exact predecessor: capture, accounting and checkpoint code unchanged.
# Only avoid repeating cycle JSON reads/decodes within publication.
_COMPATIBLE_REPORT_319 = "187714eb4537d2f5014e197ba22b3d923278fe9c61d52113f617563789894485"
# Exact predecessor: only the shared artifact opener/schema ownership changed;
# capture, roster, checkpoint transitions and accounting remain identical.
_COMPATIBLE_STORAGE_PREDECESSOR = "a16c0a8d639e32a4c2d0eb0d2a6176d0e9c001fd57be791ee8175da47ec0c3ca"
# At most the two chunks already earmarked for publication in the drain loop.
MAX_PUBLICATION_RESERVE = 2 * MAX_SECONDS
BATCH = 128
DETAIL_BYTES = 4 * 1024 * 1024
MAX_CYCLE_LINK_DETAIL = 32
_SCHEMA = """
CREATE TABLE IF NOT EXISTS scalping_audit_runs(
 id INTEGER PRIMARY KEY, dataset TEXT NOT NULL, source_dev INTEGER NOT NULL,
 source_inode INTEGER NOT NULL, algorithm TEXT NOT NULL, release_sha TEXT,
 cutoff TEXT NOT NULL, candidate_upper INTEGER NOT NULL, candidate_expected INTEGER NOT NULL,
 cycle_upper INTEGER NOT NULL, cycle_expected INTEGER NOT NULL,
 candidate_cursor INTEGER NOT NULL DEFAULT 0, cycle_cursor INTEGER NOT NULL DEFAULT 0,
 candidate_scanned INTEGER NOT NULL DEFAULT 0, cycle_scanned INTEGER NOT NULL DEFAULT 0,
 stage TEXT NOT NULL, aggregates TEXT NOT NULL, manifest TEXT NOT NULL DEFAULT '',
 cycle_table INTEGER NOT NULL, candidate_table INTEGER NOT NULL, processing_sha256 TEXT);
CREATE INDEX IF NOT EXISTS scalping_audit_current
 ON scalping_audit_runs(dataset,source_dev,source_inode,algorithm,id DESC);
CREATE TABLE IF NOT EXISTS scalping_audit_cycles(
 run_id INTEGER NOT NULL, source_id INTEGER NOT NULL, attempted_at TEXT NOT NULL,
 record TEXT NOT NULL, source_sha256 TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scalping_audit_evaluations(
 run_id INTEGER NOT NULL, k TEXT NOT NULL, day TEXT NOT NULL,
 claim_count INTEGER NOT NULL, candidate_count INTEGER NOT NULL DEFAULT 0,
 invalid_claim_count INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(run_id,k)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scalping_audit_claims(
 run_id INTEGER NOT NULL, k TEXT NOT NULL, cycle_id INTEGER NOT NULL,
 PRIMARY KEY(run_id,k,cycle_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scalping_audit_cycle_links(
 dataset TEXT NOT NULL, source_dev INTEGER NOT NULL, source_inode INTEGER NOT NULL,
 k TEXT NOT NULL, source_sha256 TEXT NOT NULL, source_rowid INTEGER NOT NULL,
 attempted_at TEXT NOT NULL, completed_at TEXT NOT NULL, run_id INTEGER NOT NULL,
 PRIMARY KEY(dataset,source_dev,source_inode,k,source_sha256)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scalping_audit_details(
 run_id INTEGER NOT NULL, source_id INTEGER NOT NULL, evaluated_at TEXT NOT NULL,
 k TEXT NOT NULL, record TEXT NOT NULL,
 PRIMARY KEY(run_id,source_id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS scalping_audit_recent
 ON scalping_audit_details(run_id,evaluated_at DESC,source_id DESC);
CREATE TABLE IF NOT EXISTS scalping_audit_publications(
 run_id INTEGER PRIMARY KEY, prepared_sha256 TEXT, prepared_summary TEXT NOT NULL,
 prepared_at TEXT NOT NULL, published_sha256 TEXT, published_summary TEXT,
 published_at TEXT, working_state TEXT NOT NULL DEFAULT 'RETAINED');
"""


def _key(identity, evaluated):
    return json.dumps([*identity, evaluated], separators=(",", ":"), ensure_ascii=False)


def _aggregate(raw=None):
    raw = json.loads(raw) if raw else {}
    return {"counts": Counter(raw.get("counts", {})), "issues": Counter(raw.get("issues", {})),
            "days": defaultdict(Counter, {k: Counter(v) for k, v in raw.get("days", {}).items()}),
            "comparisons": defaultdict(Counter, {k: Counter(v) for k, v in raw.get("comparisons", {}).items()}),
            "census_reasons": defaultdict(Counter, {k: Counter(v) for k, v in raw.get("census_reasons", {}).items()}),
            "census_gaps": defaultdict(Counter, {k: Counter(v) for k, v in raw.get("census_gaps", {}).items()})}


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


SCALPING_FAILURE_PHASES = frozenset({
    "SOURCE_IDENTITY_INITIAL", "CHECKPOINT_OPEN", "SOURCE_SNAPSHOT",
    "SOURCE_IDENTITY_SNAPSHOT", "SOURCE_SCHEMA", "CHECKPOINT_LOOKUP",
    "SOURCE_CANDIDATE_ROSTER", "SOURCE_CANDIDATE_PREFIX", "SOURCE_CYCLE_ROSTER",
    "CHECKPOINT_CREATE", "SOURCE_CHUNK", "CHECKPOINT_SAVE", "SOURCE_IDENTITY_RECHECK",
    "CHECKPOINT_COMMIT", "REPORT_BUILD", "REPORT_ENCODE", "PUBLICATION_PREPARE",
    "PUBLICATION_REPLACE", "PUBLICATION_CONFIRM",
})


@contextmanager
def _phase(name):
    try:
        yield
    except (OSError, ValueError, sqlite3.Error) as exc:
        if getattr(exc, "failure_phase", None) not in SCALPING_FAILURE_PHASES:
            exc.failure_phase = name
        raise


def _check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")


def _roster(read, table, exists, deadline=None):
    if not exists:
        return 0, 0
    phase = "SOURCE_CANDIDATE_ROSTER" if table == "scalping_candidates" else "SOURCE_CYCLE_ROSTER"
    with _phase(phase):
        key = "id" if table == "scalping_candidates" else "rowid"
        # Independent scalar subqueries permit SQLite's MAX fast path and
        # exact b-tree COUNT operation. MAX+COUNT in one aggregate visits every
        # entry even if this is an unchanged checkpoint. Same read transaction.
        row = read.execute(f"SELECT COALESCE((SELECT MAX({key}) FROM {table}),0),"
                           f"(SELECT COUNT(*) FROM {table})").fetchone()
        # The fast COUNT opcode can run without calling the progress callback.
        _check_deadline(deadline)
        return row[0], row[1]


def _candidate_prefix_count(read, upper, roster, deadline=None):
    """Exact count under the frozen upper bound, including every row and gap."""
    with _phase("SOURCE_CANDIDATE_PREFIX"):
        latest, total = roster
        if latest <= upper:
            return total
        # Most resumes have a small right tail of appended candidate ids.
        # Count that short primary-key range rather than walking the old table
        # pages (which contain full economics JSON). Holes are still counted
        # exactly; the id difference only selects a query plan, never a count.
        if latest - upper <= 1024:
            tail = read.execute("SELECT COUNT(*) FROM scalping_candidates WHERE id>?", (upper,)).fetchone()[0]
            retained = total - tail
        else:
            # The normal native schema already creates this unconditional
            # covering index (evaluated_at,id). A historical fixture without
            # it retains the original bounded exact plan; never create an
            # index or otherwise mutate the source from the learning reader.
            covered = any(row[1] == "idx_scalping_candidates_at" and row[4] == 0
                          for row in read.execute("PRAGMA index_list(scalping_candidates)"))
            hint = " INDEXED BY idx_scalping_candidates_at" if covered else ""
            retained = read.execute("SELECT COUNT(*) FROM scalping_candidates" + hint + " WHERE id<=?", (upper,)).fetchone()[0]
        _check_deadline(deadline)
        return retained


def _guard(read):
    dataset = identity_from_connection(read)["dataset_id"]
    value = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
    if value is None or tuple(value) != ("PRODUCTION_PAPER", 0) or type(value[1]) is not int:
        raise ValueError("SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED")
    return dataset


@contextmanager
def _checkpoint_writer(directory, source):
    # checked_path's one-link condition belongs to regular files, not to an
    # existing directory (which normally has two or more links).
    directory = checked_path(Path(directory) / ".scalping-retrospective.lock").parent
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(directory / ".scalping-retrospective.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_uid != os.getuid()
                or stat.S_IMODE(meta.st_mode) != 0o600):
            raise ValueError("SCALPING_RETROSPECTIVE_LOCK_UNSAFE")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("SCALPING_RETROSPECTIVE_BUSY") from None
        target = checked_path(directory / DB_NAME)
        if target.exists() and (target.stat().st_dev, target.stat().st_ino) == (source.stat().st_dev, source.stat().st_ino):
            raise ValueError("SCALPING_RETROSPECTIVE_LEARNING_SOURCE_ALIAS")
        with closing(writer(target, schema=_SCHEMA)) as out:
            if "processing_sha256" not in {row["name"] for row in out.execute("PRAGMA table_info(scalping_audit_runs)")}:
                out.execute("ALTER TABLE scalping_audit_runs ADD COLUMN processing_sha256 TEXT")
                out.commit()
            with out:
                yield out
    finally:
        os.close(fd)


def _save(out, run, aggregate):
    out.execute("""UPDATE scalping_audit_runs SET candidate_cursor=?,cycle_cursor=?,candidate_scanned=?,
        cycle_scanned=?,stage=?,aggregates=?,manifest=? WHERE id=?""",
        (run["candidate_cursor"], run["cycle_cursor"], run["candidate_scanned"], run["cycle_scanned"],
         run["stage"], _encode(aggregate), run["manifest"], run["id"]))


def _run(out, read, source_meta, dataset, at, deadline=None):
    with _phase("SOURCE_SCHEMA"):
        tables = {row[0] for row in read.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        _check_deadline(deadline)
    found = {"candidate_table": int("scalping_candidates" in tables),
             "cycle_table": int("intraday_scalping_iol_cycles" in tables)}
    candidate_roster = cycle_roster = None
    with _phase("CHECKPOINT_LOOKUP"):
        previous = out.execute("""SELECT r.* FROM scalping_audit_runs r WHERE dataset=? AND source_dev=?
            AND source_inode=? AND algorithm=?
            AND (processing_sha256=? OR (processing_sha256 IN (?,?,?,?) AND stage='DONE')
                OR (processing_sha256=? AND stage IN ('DONE','CANDIDATES'))
                OR processing_sha256 IN (?,?)) AND NOT EXISTS
            (SELECT 1 FROM scalping_audit_publications p WHERE p.run_id=r.id AND p.working_state='COMPACTED')
            ORDER BY id DESC LIMIT 1""",
            (dataset, source_meta.st_dev, source_meta.st_ino, ALGORITHM, PROCESSING_SHA256,
             _COMPATIBLE_COMPLETED_PROJECTION, _COMPLETED_PROJECTION_289, _COMPLETED_PROJECTION_299,
             _COMPLETED_PROJECTION_302, _COMPATIBLE_PROJECTION_310, _COMPATIBLE_REPORT_319, _COMPATIBLE_STORAGE_PREDECESSOR)).fetchone()
    if previous is not None:
        run = dict(previous)
        if aware_datetime(run["cutoff"]) > at:
            raise ValueError("SCALPING_RETROSPECTIVE_CAPTURE_REWIND")
        if any(found[k] != run[k] for k in found):
            raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED")
        if run["processing_sha256"] == _COMPATIBLE_PROJECTION_310 and run["stage"] == "CANDIDATES":
            # The reviewed predecessor has frozen the complete cycle side.
            # Do not adopt incomplete cycle capture, corrupt cursors or a
            # different processing source as if it were the same cohort.
            if not (run["cycle_table"] == run["candidate_table"] == 1
                    and 0 <= run["cycle_scanned"] == run["cycle_expected"]
                    and 0 <= run["cycle_cursor"] == run["cycle_upper"]
                    and 0 <= run["candidate_scanned"] < run["candidate_expected"]
                    and 0 <= run["candidate_cursor"] < run["candidate_upper"]
                    and (run["candidate_scanned"] == 0) == (run["candidate_cursor"] == 0)):
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED")
        # A normal cycle replacement/retention after capture cannot erase the
        # already frozen claim receipt. Candidate rows are append-only in the
        # native producer; deletion of unread source rows is never completion.
        if run["candidate_table"]:
            candidate_roster = _roster(read, "scalping_candidates", True, deadline)
            retained = _candidate_prefix_count(read, run["candidate_upper"], candidate_roster, deadline)
            if retained != run["candidate_expected"]:
                raise ValueError("SCALPING_RETROSPECTIVE_CANDIDATE_COHORT_CHANGED")
        if run["stage"] not in {"DONE", "MISSING"}:
            return run
        with _phase("CHECKPOINT_LOOKUP"):
            prepared = out.execute("SELECT prepared_sha256,published_sha256,published_summary "
                                   "FROM scalping_audit_publications WHERE run_id=?",
                                   (run["id"],)).fetchone()
        if run["stage"] == "DONE":
            if any(run[k + "_scanned"] != run[k + "_expected"] for k in ("candidate", "cycle")):
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED")
            # DONE is committed before _report. An interruption there leaves
            # no publication row or a previously published PARTIAL summary.
            # Publish that frozen census first, even if the source grew.
            if (not prepared or not prepared[1] or not prepared[2]
                    or json.loads(prepared[2]).get("state") != "OBSERVED"):
                return run
        if prepared is not None and prepared[0] != prepared[1]:
            # Finish publication/compaction before allocating another full
            # working cohort, including after a crash just after replace().
            return run
        if candidate_roster is None:
            candidate_roster = _roster(read, "scalping_candidates", found["candidate_table"], deadline)
        cycle_roster = _roster(read, "intraday_scalping_iol_cycles", found["cycle_table"], deadline)
        upper, count = candidate_roster
        cycle_upper, cycle_count = cycle_roster
        if (upper, count, cycle_upper, cycle_count, found) == (run["candidate_upper"], run["candidate_expected"],
                run["cycle_upper"], run["cycle_expected"], {k: run[k] for k in found}):
            return run
    if candidate_roster is None:
        candidate_roster = _roster(read, "scalping_candidates", found["candidate_table"], deadline)
    if cycle_roster is None:
        cycle_roster = _roster(read, "intraday_scalping_iol_cycles", found["cycle_table"], deadline)
    candidate_upper, candidate_expected = candidate_roster
    cycle_upper, cycle_expected = cycle_roster
    aggregate = _aggregate()
    for field, table in (("candidate_table", "SCALPING_CANDIDATES"), ("cycle_table", "INTRADAY_SCALPING_IOL_CYCLES")):
        if not found[field]:
            aggregate["issues"]["MISSING_" + table] += 1
    stage = "CYCLES" if found["cycle_table"] else "CANDIDATES"
    with _phase("CHECKPOINT_CREATE"):
        cursor = out.execute("""INSERT INTO scalping_audit_runs(dataset,source_dev,source_inode,algorithm,release_sha,
            cutoff,candidate_upper,candidate_expected,cycle_upper,cycle_expected,stage,aggregates,cycle_table,candidate_table,processing_sha256)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (dataset, source_meta.st_dev, source_meta.st_ino, ALGORITHM,
            os.getenv("POROTA_BUILD_SHA"), _clock(at), candidate_upper, candidate_expected, cycle_upper, cycle_expected,
            stage, _encode(aggregate), found["cycle_table"], found["candidate_table"], PROCESSING_SHA256))
        return dict(out.execute("SELECT * FROM scalping_audit_runs WHERE id=?", (cursor.lastrowid,)).fetchone())


def _receipt_identity(value):
    key = _identity(value) if isinstance(value, list) else ()
    if (not key or not all(_CONTRACT_PART.fullmatch(part) for part in key) or "UNKNOWN" in key
            or not _RECEIPT_CODE.fullmatch(key[1])):
        raise ValueError("VARIANT_IDENTITY_INVALID")
    return key


def _variant_exclusions(detail, record, payload_bytes):
    """Reconcile the native assessed cohort before counting any of its exclusions."""
    if payload_bytes > MAX_CELL:
        raise ValueError("CYCLE_PAYLOAD_OVERSIZE")
    if detail.get("incomplete") is True:
        raise ValueError("CYCLE_INCOMPLETE")
    cases = detail.get("variant_results")
    if not isinstance(cases, list):
        raise ValueError("VARIANT_RESULTS_MISSING" if cases is None else "VARIANT_RESULTS_INVALID")
    if detail.get("incomplete") is not False:
        raise ValueError("CYCLE_COMPLETION_UNRECORDED")
    try:
        evaluated_at = _clock(detail.get("evaluated_at"))
    except (ValueError, OverflowError):
        raise ValueError("VARIANT_CLOCK_INVALID") from None
    if not record["attempted_at"] <= evaluated_at <= record["completed_at"]:
        raise ValueError("VARIANT_CLOCK_INVALID")
    roster, evaluated, exclusions = set(), set(), []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("VARIANT_RESULTS_INVALID")
        key, reason = _receipt_identity(case.get("identity")), case.get("result")
        if key in roster:
            raise ValueError("VARIANT_IDENTITY_DUPLICATE")
        if not isinstance(reason, str) or not _RECEIPT_CODE.fullmatch(reason):
            raise ValueError("VARIANT_RESULT_INVALID")
        roster.add(key)
        if reason == "EVALUATED":
            evaluated.add(key)
            continue
        source, trade_at = case.get("source"), case.get("local_trade_at")
        if source is not None and (not isinstance(source, str) or not _RECEIPT_CODE.fullmatch(source)):
            raise ValueError("VARIANT_DATA_SOURCE_INVALID")
        try:
            trade_at = _clock(trade_at) if trade_at is not None else None
        except (ValueError, OverflowError):
            raise ValueError("VARIANT_TRADE_CLOCK_INVALID") from None
        exclusions.append({"identity": key, "at": evaluated_at, "stage": "PRE_EVALUATION",
                           "reason": reason, "data_source": source, "local_trade_at": trade_at})
    expected = detail.get("evaluated_count")
    recorded_keys = detail.get("evaluated")
    if (type(expected) is not int or expected != len(evaluated) or expected != record["evaluated_count"]
            or not isinstance(recorded_keys, list) or len(recorded_keys) != expected
            or sorted(evaluated) != record["evaluated"]):
        raise ValueError("VARIANT_EVALUATIONS_MISMATCH")
    prioritized = detail.get("prioritized_count")
    if prioritized is None:
        observed = detail.get("observed")
        if not isinstance(observed, list) or len(observed) != len(roster) or {_receipt_identity(key) for key in observed} != roster:
            raise ValueError("VARIANT_ASSESSED_ROSTER_MISMATCH")
    elif type(prioritized) is not int or prioritized != len(roster):
        raise ValueError("VARIANT_ASSESSED_ROSTER_MISMATCH")
    return exclusions


def _record_variant_census(aggregate, payload_bytes, detail, record):
    day = record["day"]
    try:
        exclusions = _variant_exclusions(detail, record, payload_bytes)
    except ValueError as exc:
        gap = str(exc)
        aggregate["census_gaps"][day][gap] += 1
        record["pre_evaluation_census_gap"] = gap
        return
    record["pre_evaluation_exclusions"] = exclusions
    for counts in (aggregate["counts"], aggregate["days"][day]):
        counts["census_reconciled_cycles"] += 1
        counts["census_evaluation_claims"] += record["evaluated_count"]
        counts["census_pre_evaluation_exclusions"] += len(exclusions)
    for row in exclusions:
        aggregate["census_reasons"][day][f"{row['identity'][1]}/{row['reason']}"] += 1


def _cycle(out, run, row, aggregate):
    counts, issues, days = (aggregate[k] for k in ("counts", "issues", "days"))
    instant, completed = aware_datetime(row["attempted_at"]), aware_datetime(row["completed_at"])
    if instant > aware_datetime(run["cutoff"]) or completed > aware_datetime(run["cutoff"]):
        counts["future_cycle_rows_excluded"] += 1
        issues["FUTURE_ROWS_EXCLUDED"] += 1
        return
    if completed < instant:
        raise ValueError("SCALPING_CYCLE_CLOCK_INVALID")
    day = instant.astimezone(TZ).date().isoformat()
    stored = row["evaluated_count"]
    if type(stored) is not int or stored < 0:
        raise ValueError("SCALPING_RECORDED_COUNT_INVALID")
    encoded = row["payload"]
    detail = json.loads(encoded) if encoded is not None else {}
    if not isinstance(detail, dict):
        raise ValueError("SCALPING_CYCLE_DETAIL_INVALID")
    counts["cycle_rows"] += 1
    days[day]["cycle_rows"] += 1
    counts["reported_cycle_evaluations"] += stored
    days[day]["reported_cycle_evaluations"] += stored
    record = {"attempted_at": _clock(instant), "completed_at": _clock(completed), "day": day,
              "evaluated_count": stored, "evaluated_at": detail.get("evaluated_at"),
              "incomplete": detail.get("incomplete") if type(detail.get("incomplete")) is bool else None,
              "reason": detail.get("reason") if isinstance(detail.get("reason"), str) and len(detail["reason"]) <= 256 else None,
              "evaluated": []}
    if record["reason"] == "IOL_SCALPING_SAMPLE_READ_UNAVAILABLE":
        issues["LEGACY_FAILURE_CYCLES_UNRESOLVED"] += 1
        days[day]["legacy_failure_cycles_unresolved"] += 1
    keys, evaluated = detail.get("evaluated"), detail.get("evaluated_at")
    if not evaluated or not isinstance(keys, list):
        issues["CYCLE_EVALUATION_CLOCK_OR_KEYS_UNRECORDED"] += 1
        days[day]["cycle_evaluation_clock_or_keys_unrecorded"] += 1
    else:
        try:
            evaluated = _clock(evaluated)
            if not record["attempted_at"] <= evaluated <= record["completed_at"]:
                raise ValueError("SCALPING_CYCLE_EVALUATION_CLOCK_INVALID")
            exact = {_identity(key) for key in keys}
            invalid = int(len(exact) != len(keys) or len(exact) != stored or detail.get("evaluated_count", stored) != stored)
            if invalid:
                issues["CYCLE_COUNT_KEY_MISMATCH"] += 1
            record.update(evaluated_at=evaluated, evaluated=sorted(exact))
            evaluated_day = aware_datetime(evaluated).astimezone(TZ).date().isoformat()
            for key in exact:
                out.execute("INSERT INTO scalping_audit_claims VALUES(?,?,?)", (run["id"], _key(key, evaluated), row["source_id"]))
                out.execute("""INSERT INTO scalping_audit_evaluations(run_id,k,day,claim_count,invalid_claim_count)
                    VALUES(?,?,?,1,?) ON CONFLICT(run_id,k) DO UPDATE SET
                    claim_count=claim_count+1,invalid_claim_count=invalid_claim_count+excluded.invalid_claim_count""",
                    (run["id"], _key(key, evaluated), evaluated_day, invalid))
        except (ValueError, TypeError):
            issues["CYCLE_EXACT_JOIN_INVALID"] += 1
    _record_variant_census(aggregate, row["payload_bytes"] or 0, detail, record)
    fingerprint = sha256(_encode([row["source_id"], row["attempted_at"], row["completed_at"], stored, encoded]).encode()).hexdigest()
    out.execute("INSERT INTO scalping_audit_cycles VALUES(?,?,?,?,?)",
                (run["id"], row["source_id"], record["attempted_at"], _encode(record), fingerprint))


def _candidate(out, run, row, aggregate):
    counts, issues, days = (aggregate[k] for k in ("counts", "issues", "days"))
    instant = aware_datetime(row["evaluated_at"])
    if instant > run["_candidate_cutoff"]:
        counts["future_candidate_rows_excluded"] += 1
        issues["FUTURE_ROWS_EXCLUDED"] += 1
        return
    day = instant.astimezone(TZ).date().isoformat()
    counts["candidate_rows"] += 1
    days[day]["candidate_rows"] += 1
    try:
        identity = _identity(row[name] for name in ("symbol", "asset_class", "market", "currency", "settlement"))
    except ValueError:
        counts["invalid_candidate_identity_rows"] += 1
        days[day]["invalid_candidate_identity_rows"] += 1
        issues["INVALID_RECORDED_ROW"] += 1
        return
    evaluated = _clock(instant)
    k = _key(identity, evaluated)
    try:
        comparison = (None if row["payload"] in (None, "{}") else
                      _comparison(row["payload"], evaluated, identity[3]))
    except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
        comparison = None
        issues["COMPARISON_INVALID_OR_OVERSIZE"] += 1
    if comparison:
        counts["comparable_candidate_rows"] += 1
        days[day]["comparable_candidate_rows"] += 1
        days[day]["rebate_changes_range_screen"] += int(comparison["rebate_changes_range_screen"])
        totals = aggregate["comparisons"][_encode([day, identity[3]])]
        totals["comparable_candidates"] += 1
        for flag in ("full_range_above_cost", "intraday_range_above_cost", "rebate_changes_range_screen"):
            totals[flag] += int(comparison[flag])
    else:
        counts["candidate_comparison_unavailable"] += 1
    out.execute("""INSERT INTO scalping_audit_evaluations(run_id,k,day,claim_count,candidate_count)
        VALUES(?,?,?,0,1) ON CONFLICT(run_id,k) DO UPDATE SET candidate_count=candidate_count+1""",
        (run["id"], k, day))
    # All candidates above contribute to the census, costs and exact joins.
    # Only materialize records that survive the same (time, id) top K used
    # by the reader. Source ids need not be in chronological order.
    rank = (evaluated, row["source_id"])
    recent, pending = run["_recent"], run["_pending"]
    if len(recent) == MAX_DETAIL:
        if not recent or rank <= recent[0]:
            return
        pending.pop(heapreplace(recent, rank)[1], None)
    else:
        heappush(recent, rank)
    item = {"id": row["source_id"], "identity": identity, "evaluated_at": evaluated,
            "day": day, "action": row["action"], "reason": row["reason"], "cycle_attempts": [],
            "cost_comparison": comparison}
    pending[row["source_id"]] = (run["id"], row["source_id"], evaluated, k, item)


def _trim_details(out, run):
    boundary = out.execute("""SELECT evaluated_at,source_id FROM scalping_audit_details
        WHERE run_id=? ORDER BY evaluated_at DESC,source_id DESC LIMIT 1 OFFSET ?""", (run["id"], MAX_DETAIL - 1)).fetchone()
    if boundary is not None:
        out.execute("""DELETE FROM scalping_audit_details WHERE run_id=? AND
            (evaluated_at<? OR (evaluated_at=? AND source_id<?))""", (run["id"], boundary[0], boundary[0], boundary[1]))


def _chunk(out, read, run, aggregate, deadline):
    # Rebuild a bounded window from the previous durable checkpoint. Persist
    # it in the same transaction as the cursor, including on a read timeout.
    recent = [tuple(row) for row in out.execute("""SELECT evaluated_at,source_id
        FROM scalping_audit_details WHERE run_id=? ORDER BY evaluated_at DESC,source_id DESC LIMIT ?""",
        (run["id"], MAX_DETAIL))]
    heapify(recent)
    run.update(_recent=recent, _pending={}, _candidate_cutoff=aware_datetime(run["cutoff"]))
    try:
        return _scan_chunk(out, read, run, aggregate, deadline)
    finally:
        pending = run.pop("_pending")
        run.pop("_recent")
        run.pop("_candidate_cutoff")
        if pending:
            try:
                out.executemany("INSERT INTO scalping_audit_details VALUES(?,?,?,?,?)",
                                ((*fields, _encode(item)) for *fields, item in pending.values()))
                _trim_details(out, run)
            except sqlite3.OperationalError as exc:
                # A failed write must roll back the cursor as well. Only a
                # source read interrupted by the scan budget can be resumed.
                if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
                    raise ValueError("SCALPING_RETROSPECTIVE_DETAIL_COMMIT_FAILED") from exc
                raise


def _scan_chunk(out, read, run, aggregate, deadline):
    scanned = consumed = 0
    while run["stage"] in {"CYCLES", "CANDIDATES"} and scanned < MAX_ROWS and time.monotonic() < deadline:
        cycles = run["stage"] == "CYCLES"
        label = "cycle" if cycles else "candidate"
        exists = run[label + "_table"]
        if not exists:
            run["stage"] = "CANDIDATES" if cycles else "MISSING"
            continue
        key = "rowid" if cycles else "id"
        table = "intraday_scalping_iol_cycles" if cycles else "scalping_candidates"
        names = ("attempted_at", "completed_at") if cycles else ("evaluated_at", "symbol", "asset_class", "market", "currency", "settlement", "action", "reason")
        columns = ",".join(f"CASE WHEN typeof({name})='text' AND length(CAST({name} AS BLOB))<={256 if name == 'reason' else 80} THEN {name} END AS {name}" for name in names)
        if cycles:
            columns += ",CASE WHEN typeof(evaluated_count)='integer' AND evaluated_count>=0 THEN evaluated_count END AS evaluated_count"
        cell = "detail" if cycles else "economics_json"
        limit = min(BATCH, MAX_ROWS - scanned)
        rows = read.execute(f"""SELECT {key} AS source_id,{columns},
            length(CAST({cell} AS BLOB)) AS payload_bytes,
            CASE WHEN length(CAST({cell} AS BLOB))<=? THEN {cell} END AS payload FROM {table}
            WHERE {key}>? AND {key}<=? ORDER BY {key} LIMIT ?""",
            (MAX_CELL, run[label + "_cursor"], run[label + "_upper"], limit)).fetchall()
        if not rows:
            if run[label + "_scanned"] != run[label + "_expected"]:
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED")
            run["stage"] = "CANDIDATES" if cycles else "DONE" if run["cycle_table"] else "MISSING"
            continue
        for row in rows:
            encoded = row["payload"]
            consumed += len(encoded.encode()) if isinstance(encoded, str) else 0
            if consumed > MAX_INPUT_BYTES or time.monotonic() >= deadline:
                return scanned, "INPUT_BYTE_BUDGET" if consumed > MAX_INPUT_BYTES else "TIME_BUDGET"
            if row["payload_bytes"] > MAX_CELL:
                aggregate["issues"]["CYCLE_PAYLOAD_OVERSIZE" if cycles else "COMPARISON_INVALID_OR_OVERSIZE"] += 1
            if cycles:
                fingerprint = sha256(_encode([row["source_id"], row["attempted_at"], row["completed_at"],
                    row["evaluated_count"], row["payload_bytes"], encoded]).encode()).hexdigest()
                run["manifest"] = sha256((run["manifest"] + fingerprint).encode()).hexdigest()
            try:
                (_cycle if cycles else _candidate)(out, run, row, aggregate)
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                aggregate["issues"]["INVALID_RECORDED_ROW"] += 1
                aggregate["counts"]["invalid_cycle_rows" if cycles else "invalid_candidate_clock_rows"] += 1
                if cycles:
                    try:
                        day = aware_datetime(row["attempted_at"]).astimezone(TZ).date().isoformat()
                    except (ValueError, OverflowError):
                        day = "UNASSIGNED"
                    aggregate["census_gaps"][day]["INVALID_CYCLE_RECEIPT"] += 1
            run[label + "_cursor"] = row["source_id"]
            run[label + "_scanned"] += 1
            scanned += 1
        if run[label + "_cursor"] == run[label + "_upper"]:
            if run[label + "_scanned"] != run[label + "_expected"]:
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_ROSTER_CHANGED")
            run["stage"] = "CANDIDATES" if cycles else "DONE" if run["cycle_table"] else "MISSING"
    return scanned, "ROW_OR_TIME_BUDGET" if run["stage"] in {"CYCLES", "CANDIDATES"} else None


def _archive_cycle_links(out, run):
    """Keep compact witnesses in the learning DB, never copies of native payloads."""
    # Only a complete, published cohort may attest a unique, reconciled cycle.
    # The same source row can be present at many closes. Keep one witness per
    # hash and preserve conflicting attestations instead of overwriting them.
    out.execute("""INSERT INTO scalping_audit_cycle_links
        SELECT ?,?,?,j.k,c.source_sha256,c.source_id,c.attempted_at,
               json_extract(c.record,'$.completed_at'),j.run_id
        FROM scalping_audit_claims j
        JOIN scalping_audit_evaluations e ON e.run_id=j.run_id AND e.k=j.k
        JOIN scalping_audit_cycles c ON c.run_id=j.run_id AND c.source_id=j.cycle_id
        WHERE j.run_id=? AND e.claim_count=1 AND e.candidate_count=1 AND e.invalid_claim_count=0
          AND json_type(c.record,'$.incomplete')='false'
          AND json_type(c.record,'$.pre_evaluation_exclusions')='array'
        ON CONFLICT DO NOTHING""", (run["dataset"], run["source_dev"], run["source_inode"], run["id"]))


def _historical_links(out, run, counts, days):
    """Supplement, never replace, the native census after its cycles rotate."""
    visible = {r[0] for r in out.execute("SELECT k FROM scalping_audit_details WHERE run_id=?", (run["id"],))}
    links = {}
    for row in out.execute("""SELECT h.k,h.run_id,h.source_rowid,h.source_sha256,h.attempted_at,
            h.completed_at,e.day,COUNT(*) AS witnesses
        FROM scalping_audit_cycle_links h
        JOIN scalping_audit_evaluations e ON e.run_id=? AND e.k=h.k
        JOIN scalping_audit_publications p ON p.run_id=h.run_id AND p.published_sha256 IS NOT NULL
        WHERE h.dataset=? AND h.source_dev=? AND h.source_inode=? AND h.run_id<? AND h.completed_at<=?
          AND e.candidate_count=1 AND e.claim_count=0 AND e.invalid_claim_count=0 GROUP BY h.k""",
        (run["id"], run["dataset"], run["source_dev"], run["source_inode"], run["id"], run["cutoff"])):
        unique = row["witnesses"] == 1
        label = "historically_linked_candidates" if unique else "historical_conflicts"
        counts[label] += 1
        days[row["day"]][label] += 1
        if unique and row["k"] in visible:
            links[row["k"]] = {name: row[name] for name in
                ("run_id", "source_rowid", "source_sha256", "attempted_at", "completed_at")}
    for group in (counts, *days.values()):
        group.setdefault("historically_linked_candidates", 0)
        group.setdefault("historical_conflicts", 0)
        group["unlinked_after_history"] = group["unlinked_candidate_rows"] - group["historically_linked_candidates"]
        if group["unlinked_after_history"] < group["historical_conflicts"]:
            raise ValueError("SCALPING_RETROSPECTIVE_ROW_ACCOUNTING_FAILED")
    return links


def _records(out, run, table, order, *, history=None):
    records, consumed = [], 0

    @lru_cache(maxsize=32)
    def cycle_witness(source_id):
        # A single immutable frozen cycle can support many displayed rows.
        # Decode once per bounded publication window, without eagerly
        # validating unmatched clocks or requiring a nonmatching attempt.
        # Keep only the fields used by the unchanged projection; build the
        # membership lazily and release its input when first needed.
        row = out.execute("SELECT record FROM scalping_audit_cycles WHERE run_id=? AND source_id=?",
                          (run["id"], source_id)).fetchone()
        record = json.loads(row[0])
        return {"evaluated_at": record.get("evaluated_at"),
                "evaluated": record.get("evaluated", []), "members": None,
                "attempt": {k: record[k] for k in ("attempted_at",) if k in record}}

    for row in out.execute(f"SELECT * FROM {table} WHERE run_id=? ORDER BY {order} LIMIT ?", (run["id"], MAX_DETAIL)):
        encoded = row["record"]
        size = len(encoded.encode())
        if consumed + size > DETAIL_BYTES:
            break
        value = json.loads(encoded)
        if table == "scalping_audit_details":
            linked = out.execute("SELECT claim_count,candidate_count,invalid_claim_count FROM scalping_audit_evaluations WHERE run_id=? AND k=?",
                                 (run["id"], row["k"])).fetchone()
            value["linkage_state"] = ("NOT_ASSESSED" if run["stage"] != "DONE" else
                "UNLINKED_RETAINED_EVIDENCE" if linked is None or linked[0] == 0 and linked[1] == 1 else
                "EXACT" if linked[0] == linked[1] == 1 and not linked[2] else "AMBIGUOUS")
            if linked is not None:
                # The receipt list remains bounded; the authoritative count is
                # in the evaluation registry, not a dict that can overwrite rows.
                value["cycle_attempt_count"] = linked[0]
                for cycle in out.execute("""SELECT c.source_id FROM scalping_audit_claims j
                    JOIN scalping_audit_cycles c ON c.run_id=j.run_id AND c.source_id=j.cycle_id
                    WHERE j.run_id=? AND j.k=? ORDER BY c.source_id LIMIT ?""", (run["id"], row["k"], MAX_CYCLE_LINK_DETAIL)):
                    witness = cycle_witness(cycle[0])
                    if witness["evaluated_at"] == value["evaluated_at"]:
                        identity = tuple(value["identity"])
                        if witness["members"] is None:
                            witness["members"] = frozenset(tuple(k) for k in witness.pop("evaluated"))
                        if identity in witness["members"]:
                            value["cycle_attempts"].append(witness["attempt"]["attempted_at"])
                value["cycle_attempts_truncated"] = len(value["cycle_attempts"]) < linked[0]
            if history and row["k"] in history:
                value["historical_cycle_link"] = history[row["k"]]
        else:
            value.update(source_rowid=row["source_id"], source_sha256=row["source_sha256"])
        size = len(_encode(value).encode())
        if consumed + size > DETAIL_BYTES:
            break
        records.append(value)
        consumed += size
    return records, consumed


def _census_scope(counts, reasons, gaps, exported, cycle_capture_complete):
    reconciled = counts["census_reconciled_cycles"]
    evaluated = counts["census_evaluation_claims"]
    excluded = counts["census_pre_evaluation_exclusions"]
    if sum(reasons.values()) != excluded or exported > excluded:
        raise ValueError("SCALPING_CENSUS_EXCLUSION_ACCOUNTING_FAILED")
    families = defaultdict(dict)
    for key, total in sorted(reasons.items()):
        family, reason = key.split("/", 1)
        families[family][reason] = total
    complete = bool(cycle_capture_complete and reconciled and not gaps)
    return {"state": "COMPLETE" if complete else "PARTIAL" if reconciled else "UNAVAILABLE",
            "cycles_reconciled": reconciled, "cycles_with_gaps": sum(gaps.values()), "gaps": dict(gaps),
            "cycle_capture_complete": cycle_capture_complete, "assessed": evaluated + excluded,
            "evaluation_claims": evaluated, "excluded_observed": excluded,
            "excluded_total": excluded if complete else None, "excluded_by_family_and_reason": dict(families),
            "exclusion_rows_exported": exported, "exclusion_rows_omitted": excluded - exported}


def _census_report(aggregate, cycles, cycle_capture_complete):
    detail = Counter()
    for cycle in cycles:
        detail[cycle["day"]] += len(cycle.get("pre_evaluation_exclusions", ()))
    reasons, gaps = aggregate["census_reasons"], aggregate["census_gaps"]
    counts = aggregate["counts"]
    all_gaps = sum(gaps.values(), Counter())
    if sum(all_gaps.values()) + counts["census_reconciled_cycles"] != counts["cycle_rows"] + counts["invalid_cycle_rows"]:
        raise ValueError("SCALPING_CENSUS_CYCLE_ACCOUNTING_FAILED")
    days = set(aggregate["days"]) | (set(gaps) - {"UNASSIGNED"})
    day_scopes = {day: _census_scope(aggregate["days"].get(day, Counter()), reasons.get(day, Counter()),
                                   gaps.get(day, Counter()), detail[day], cycle_capture_complete and not gaps.get("UNASSIGNED"))
                  for day in sorted(days)}
    return {"motor": "SCALPING", "scope": "RETAINED_CYCLE_ASSESSED_IDENTITIES_AT_CUTOFF",
            "count_unit": "EXACT_IDENTITY_PER_CYCLE", "source_field": "intraday_scalping_iol_cycles.detail.variant_results",
            "identity_fields": ["symbol", "asset_class", "market", "currency", "settlement"],
            **_census_scope(counts, sum(reasons.values(), Counter()), all_gaps, sum(detail.values()), cycle_capture_complete),
            "by_art_day": day_scopes}


def _report(out, run, aggregate, at, reason):
    counts, days, issues = aggregate["counts"].copy(), {d: c.copy() for d, c in aggregate["days"].items()}, aggregate["issues"].copy()
    cycle_complete = bool(run["cycle_table"] and run["cycle_scanned"] == run["cycle_expected"] and run["stage"] != "CYCLES")
    if run["stage"] == "DONE":
        matched = Counter()
        by_day = defaultdict(Counter)
        for row in out.execute("SELECT day,claim_count,candidate_count,invalid_claim_count FROM scalping_audit_evaluations WHERE run_id=?", (run["id"],)):
            if row[2]:
                if row[1] or row[2] > 1:
                    label = "exactly_linked_candidates" if row[1] == row[2] == 1 and not row[3] else "ambiguous_cycle_claims"
                    matched[label] += row[2]
                    by_day[row[0]][label] += row[2]
                if row[2] > 1:
                    issues["CANONICAL_DUPLICATE_CANDIDATE_ROWS"] += row[2]
            elif run["stage"] == "DONE":
                issues["EXACT_CYCLE_CLAIM_WITHOUT_CANDIDATE"] += row[1]
        counts.update(matched)
        for day in days:
            days[day].update(by_day[day])
            days[day]["unlinked_candidate_rows"] = (days[day]["candidate_rows"] - days[day]["invalid_candidate_identity_rows"]
                - by_day[day]["exactly_linked_candidates"] - by_day[day]["ambiguous_cycle_claims"])
        counts["unlinked_candidate_rows"] = (counts["candidate_rows"] - counts["invalid_candidate_identity_rows"]
            - matched["exactly_linked_candidates"] - matched["ambiguous_cycle_claims"])
    elif counts["candidate_rows"]:
        counts["candidate_linkage_not_assessed"] = counts["candidate_rows"]
    for name in ("candidate_rows", "cycle_rows", "reported_cycle_evaluations", "exactly_linked_candidates",
                 "ambiguous_cycle_claims", "unlinked_candidate_rows", "invalid_candidate_identity_rows"):
        counts.setdefault(name, 0)
    if reason:
        issues[reason] += 1
    history = _historical_links(out, run, counts, days) if run["stage"] == "DONE" else None
    candidates, candidate_bytes = _records(out, run, "scalping_audit_details", "evaluated_at DESC,source_id DESC",
                                          history=history)
    cycles, cycle_bytes = _records(out, run, "scalping_audit_cycles", "source_id DESC")
    complete = run["stage"] == "DONE"
    raw_candidates = counts["candidate_rows"] + counts["future_candidate_rows_excluded"] + counts["invalid_candidate_clock_rows"]
    raw_cycles = counts["cycle_rows"] + counts["future_cycle_rows_excluded"] + counts["invalid_cycle_rows"]
    classified = counts["exactly_linked_candidates"] + counts["ambiguous_cycle_claims"] + counts["unlinked_candidate_rows"] + counts["invalid_candidate_identity_rows"]
    if (raw_candidates != run["candidate_scanned"] or raw_cycles != run["cycle_scanned"]
            or complete and classified != counts["candidate_rows"]):
        raise ValueError("SCALPING_RETROSPECTIVE_ROW_ACCOUNTING_FAILED")
    comparisons = []
    for key in sorted(aggregate["comparisons"]):
        day, currency = json.loads(key)
        comparisons.append({"day": day, "currency": currency, **aggregate["comparisons"][key]})
    return {"schema": SCHEMA, "algorithm": ALGORITHM, "known_at": _clock(at), "source_cutoff_at": run["cutoff"],
        "paper_dataset_id": run["dataset"], "release_sha": os.getenv("POROTA_BUILD_SHA"),
        "capture_release_sha": run["release_sha"], "processing_module_sha256": run["processing_sha256"],
        "publication_module_sha256": PROCESSING_SHA256,
        "state": "OBSERVED" if complete else "PARTIAL", "source": "RETAINED_NATIVE_PAPER_SQLITE", "real_orders_sent": 0,
        "counts": dict(counts), "issues": dict(issues), "days": {d: dict(days[d]) for d in sorted(days)},
        "cost_comparison_by_day_currency": comparisons, "candidate_records": candidates, "cycle_records": cycles,
        "pre_evaluation_census": _census_report(aggregate, cycles, cycle_complete),
        "coverage": {"all_retained_rows_scanned": complete, "scanned_rows": run["candidate_scanned"] + run["cycle_scanned"],
            "maximum_rows": MAX_ROWS, "maximum_rows_per_chunk": MAX_ROWS, "maximum_seconds": MAX_SECONDS,
            "budget_scope": "PER_RESUMABLE_CHUNK", "cycle_join": "EXACT_FIVE_KEY_AND_EXPLICIT_EVALUATED_AT",
            "count_scope": "ALL_RETAINED_ROWS_AT_CUTOFF" if complete else "SCANNED_ROWS_LOWER_BOUND",
            "cycle_capture_complete": cycle_complete, "captured_cycle_manifest": run["manifest"],
            "manifest_scope": "BOUNDED_TYPED_CYCLE_PROJECTION_AND_CAPTURED_PAYLOAD",
            "candidate_linkage_finalized": complete,
            "candidate_upper_id": run["candidate_upper"], "candidate_source_rows": run["candidate_expected"],
            "source_coordinates": {"device": run["source_dev"], "inode": run["source_inode"]},
            "snapshot_consistency": "PINNED_UPPER_IDS_AND_FROZEN_CYCLE_CLAIMS",
            "working_state_retention": "CURRENT_COHORT_AND_LAST_PUBLISHED_COMPLETE_ONLY",
            "historical_summary_retention": "RUN_AGGREGATES_MANIFESTS_AND_PUBLICATION_HASHES",
            "historical_cycle_join": "UNIQUE_PUBLISHED_WITNESS_FOR_UNLINKED_NATIVE_ROWS_ONLY",
            "candidate_rows_scanned": run["candidate_scanned"], "cycle_upper_rowid": run["cycle_upper"],
            "cycle_source_rows": run["cycle_expected"], "cycle_rows_scanned": run["cycle_scanned"],
            "row_accounting": {
                "candidate_source_rows_visited": run["candidate_scanned"],
                "candidate_source_rows_accounted": counts["candidate_rows"] + counts["future_candidate_rows_excluded"] + counts["invalid_candidate_clock_rows"],
                "cycle_source_rows_visited": run["cycle_scanned"],
                "cycle_source_rows_accounted": counts["cycle_rows"] + counts["future_cycle_rows_excluded"] + counts["invalid_cycle_rows"],
                "candidate_linkage_partition": (counts["exactly_linked_candidates"] + counts["ambiguous_cycle_claims"]
                    + counts["unlinked_candidate_rows"] + counts["invalid_candidate_identity_rows"]) if complete else None},
            "continuation": {"run_id": run["id"], "stage": run["stage"], "candidate_cursor": run["candidate_cursor"],
                             "cycle_cursor": run["cycle_cursor"], "resumable": run["stage"] in {"CYCLES", "CANDIDATES"}},
            "legacy_cycle_clocks": "UNRESOLVED", "candidate_fill_attribution": "NOT_ASSESSED",
            "unlinked_candidate_interpretation": "UNRESOLVED_LINKAGE_NOT_PROOF_OF_LOST_EVALUATIONS",
            "cycle_retention": "FROZEN_CLAIMS_THEN_NATIVE_WORKER_RETENTION",
            "cost_model": "RECORDED_SAME_VISIBLE_LOT_COMPARISON_ONLY", "strategy_parameters_changed": False,
            "maximum_cycle_links_per_case_detail": MAX_CYCLE_LINK_DETAIL,
            "detail_scope": "LATEST_EVALUATION_CLOCKS_NOT_OLDEST_PREFIX", "detail_bytes": candidate_bytes + cycle_bytes,
            "detail_truncated": counts["candidate_rows"] > len(candidates) or counts["cycle_rows"] > len(cycles)}}


def _prepare_publication(out, run, report, digest):
    # Keep the latest prepared and the last durably published summaries in
    # separate fields. Failure before replace() cannot erase a published hash.
    summary = _encode({key: value for key, value in report.items()
                       if key not in {"candidate_records", "cycle_records"}})
    out.execute("""INSERT INTO scalping_audit_publications(run_id,prepared_sha256,prepared_summary,prepared_at)
        VALUES(?,?,?,?) ON CONFLICT(run_id) DO UPDATE SET
        prepared_sha256=excluded.prepared_sha256,prepared_summary=excluded.prepared_summary,
        prepared_at=excluded.prepared_at""", (run["id"], digest, summary, report["known_at"]))


def _publish_report(target, encoded):
    descriptor, temporary = tempfile.mkstemp(prefix=".scalping-retrospective-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _compact_working(out):
    # This selector is indexed by the leading run_id in all four working
    # tables. Native history and counterfactual tables are never selected.
    for table in ("scalping_audit_claims", "scalping_audit_details", "scalping_audit_evaluations", "scalping_audit_cycles"):
        out.execute(f"""DELETE FROM {table} WHERE run_id IN
            (SELECT run_id FROM scalping_audit_publications WHERE working_state='COMPACTED')""")


def _confirm_publication(out, run, report, digest, deadline):
    """Retire obsolete working rows only after durable JSON publication."""
    if time.monotonic() >= deadline:
        raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
    out.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
    try:
        out.execute("BEGIN")
        updated = out.execute("""UPDATE scalping_audit_publications SET published_sha256=?,
            published_summary=prepared_summary,published_at=? WHERE run_id=? AND prepared_sha256=?""",
            (digest, report["known_at"], run["id"], digest))
        if updated.rowcount != 1:
            raise ValueError("SCALPING_RETROSPECTIVE_PREPARED_REPORT_UNVERIFIED")
        if run["stage"] == "DONE":
            _archive_cycle_links(out, run)
        keep = [run["id"]]
        if run["stage"] != "DONE":
            previous = out.execute("""SELECT MAX(r.id) FROM scalping_audit_runs r
                JOIN scalping_audit_publications p ON p.run_id=r.id
                WHERE r.stage='DONE' AND p.published_sha256 IS NOT NULL
                AND p.working_state='RETAINED' AND r.id<>?""", (run["id"],)).fetchone()[0]
            if previous is not None:
                keep.append(previous)
        # An additive migration never invents a historical publication. Old
        # checkpoints without a prepared summary retain their original
        # aggregates and manifest, explicitly labelled as unpublished.
        for old in out.execute("""SELECT r.* FROM scalping_audit_runs r WHERE NOT EXISTS
            (SELECT 1 FROM scalping_audit_publications p WHERE p.run_id=r.id)"""):
            snapshot = {"state": "CHECKPOINT_ONLY_NO_PUBLISHED_REPORT", "algorithm": old["algorithm"],
                "capture_release_sha": old["release_sha"], "processing_module_sha256": old["processing_sha256"],
                "source_cutoff_at": old["cutoff"], "paper_dataset_id": old["dataset"],
                "aggregates": json.loads(old["aggregates"]), "captured_cycle_manifest": old["manifest"],
                "stage": old["stage"], "candidate_source_rows": old["candidate_expected"],
                "cycle_source_rows": old["cycle_expected"]}
            out.execute("""INSERT INTO scalping_audit_publications(run_id,prepared_summary,prepared_at)
                VALUES(?,?,?)""", (old["id"], _encode(snapshot), old["cutoff"]))
        placeholders = ",".join("?" for _ in keep)
        out.execute(f"UPDATE scalping_audit_publications SET working_state='COMPACTED' WHERE run_id NOT IN ({placeholders})", keep)
        _compact_working(out)
        if time.monotonic() >= deadline:
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
        out.commit()
        return {"retained_run_ids": keep, "compaction": "COMPLETE",
                "history": "AGGREGATES_MANIFESTS_AND_PUBLICATION_HASHES_PRESERVED"}
    except sqlite3.OperationalError as exc:
        out.rollback()
        if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET") from None
        raise
    except BaseException:
        out.rollback()
        raise
    finally:
        out.set_progress_handler(None, 0)


def _materialize(*, at, db_path, root, completion_deadline, publication_reserve_seconds=0):
    at = aware_datetime(at)
    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_UNVERIFIED")
    before = source.stat()
    with _phase("SOURCE_IDENTITY_INITIAL"), source_reader(source) as initial:
        initial_dataset = _guard(initial)
    directory = checked_path((Path(root) if root is not None else artifact_root(source) / "reports") / FILENAME).parent
    scan_deadline = time.monotonic() + MAX_SECONDS
    if completion_deadline is not None:
        scan_deadline = min(scan_deadline, completion_deadline)
    publication_deadline = completion_deadline if completion_deadline is not None else scan_deadline
    with _phase("CHECKPOINT_OPEN"), _checkpoint_writer(directory, source) as out:
        with _phase("SOURCE_SNAPSHOT"), source_reader(source) as read:
            read.set_progress_handler(lambda: int(time.monotonic() >= scan_deadline), 1000)
            read.execute("BEGIN")
            with _phase("SOURCE_IDENTITY_SNAPSHOT"):
                dataset = _guard(read)
            if dataset != initial_dataset:
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_REPLACED")
            run = _run(out, read, before, dataset, at, deadline=scan_deadline)
            aggregate = _aggregate(run["aggregates"])
            previously_scanned = run["cycle_scanned"] + run["candidate_scanned"]
            try:
                with _phase("SOURCE_CHUNK"):
                    _, reason = _chunk(out, read, run, aggregate, scan_deadline)
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorname", None) != "SQLITE_INTERRUPT":
                    raise
                # Only rows already processed advance the cursor. A repeated
                # chunk starts at that committed boundary, never at row one.
                reason = "TIME_BUDGET"
            with _phase("CHECKPOINT_SAVE"):
                _save(out, run, aggregate)
        after = source.stat()
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_REPLACED")
        with _phase("SOURCE_IDENTITY_RECHECK"), source_reader(source) as check:
            if _guard(check) != dataset:
                raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_REPLACED")
        with _phase("CHECKPOINT_COMMIT"):
            out.commit()
        if (completion_deadline is not None and run["stage"] in {"CYCLES", "CANDIDATES"}
                and run["cycle_scanned"] + run["candidate_scanned"] > previously_scanned
                and time.monotonic() + 2 * MAX_SECONDS < completion_deadline):
            # Reserve a chunk's worth of time for publication. The close producer
            # can advance without rebuilding the same export at every checkpoint.
            return None
        with _phase("REPORT_BUILD"):
            _check_deadline(publication_deadline)
        # The census is committed and the same writer still owns the lock.
        # Only a full, reconciled cohort can use the release publication
        # reserve. The scan deadline and all resumable chunk limits stand.
        if (publication_reserve_seconds and run["stage"] == "DONE"
                and all(run[k + "_scanned"] == run[k + "_expected"] for k in ("candidate", "cycle"))):
            publication_deadline += publication_reserve_seconds
        out.set_progress_handler(lambda: int(time.monotonic() >= publication_deadline), 1000)
        with _phase("REPORT_BUILD"):
            try:
                report = _report(out, run, aggregate, at, reason)
                if (run["processing_sha256"] in {_COMPATIBLE_PROJECTION_310, _COMPATIBLE_REPORT_319,
                                                   _COMPATIBLE_STORAGE_PREDECESSOR}
                        and run["processing_sha256"] != PROCESSING_SHA256):
                    # Preserve original capture provenance independently of
                    # this equivalent successor's publication provenance.
                    report["processing_compatibility"] = {
                        "state": "EXACT_PROJECTION_COMPATIBLE",
                        "scope": ("STORAGE_SCHEMA_OWNERSHIP_ONLY" if run["processing_sha256"] == _COMPATIBLE_STORAGE_PREDECESSOR
                                  else "PUBLICATION_READ_PLAN_ONLY" if run["processing_sha256"] == _COMPATIBLE_REPORT_319
                                  else "ROSTER_READ_PLAN_FAILURE_DIAGNOSTICS_AND_PUBLICATION_READ_PLAN"),
                        "capture_processing_module_sha256": run["processing_sha256"],
                        "publication_module_sha256": PROCESSING_SHA256,
                    }
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorname", None) == "SQLITE_INTERRUPT":
                    raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET") from None
                raise
            finally:
                out.set_progress_handler(None, 0)
        with _phase("REPORT_ENCODE"):
            target = checked_path(directory / FILENAME)
            encoded = _encode(report).encode()
            if len(encoded) > 16 * 1024 * 1024:
                raise ValueError("SCALPING_RETROSPECTIVE_REPORT_BYTE_BUDGET")
            digest = sha256(encoded).hexdigest()
        with _phase("PUBLICATION_PREPARE"):
            _prepare_publication(out, run, report, digest)
            out.commit()
            _check_deadline(publication_deadline)
        with _phase("PUBLICATION_REPLACE"):
            _publish_report(target, encoded)
        with _phase("PUBLICATION_CONFIRM"):
            storage = _confirm_publication(out, run, report, digest, publication_deadline)
    return {"state": report["state"], "path": str(target), "sha256": digest, "working_storage": storage,
            "counts": report["counts"], "coverage": report["coverage"], "issues": report["issues"]}


def materialize(*, at, db_path=None, root=None):
    """Advance and publish one bounded chunk for the pinned native cohort."""
    return _materialize(at=at, db_path=db_path, root=root, completion_deadline=None)


def materialize_until_complete(*, at, db_path=None, root=None, budget_seconds=45,
                               publication_reserve_seconds=0):
    """Bound the scan separately from an optional, release-only publication reserve."""
    if type(budget_seconds) not in (int, float) or not MAX_SECONDS <= budget_seconds <= 45:
        raise ValueError("SCALPING_RETROSPECTIVE_COMPLETION_BUDGET_INVALID")
    if (type(publication_reserve_seconds) not in (int, float)
            or not 0 <= publication_reserve_seconds <= MAX_PUBLICATION_RESERVE):
        raise ValueError("SCALPING_RETROSPECTIVE_PUBLICATION_BUDGET_INVALID")
    deadline = time.monotonic() + budget_seconds
    while True:
        result = _materialize(at=at, db_path=db_path, root=root, completion_deadline=deadline,
                              publication_reserve_seconds=publication_reserve_seconds)
        if result is not None:
            return result

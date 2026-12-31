"""Persist retrospective entry-rule evaluations at the RC6 PAPER session close."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import fcntl
import os
from pathlib import Path
import re
import sqlite3
import time

from ak_byma_calendar import es_dia_habil_operativo
from cg_paper_workspace import checked_path, database_path, identity_from_connection
from rc6_workspace_identity_contract import exact_paper_ledger_zero
from rc6_audit_evidence.sqlite_scratch import SnapshotError
from rc6_postclose_source_contract import ART
from rc6_spot_carry import (GAP_INPUT_SCHEMA, KEY as CARRY_IDENTITY, POLICY as CARRY_POLICY,
                            MAX_GAP_INPUTS, MAX_GAP_DECIMAL_DIGITS, MAX_GAP_DECIMAL_EXPONENT)
from rc6_counterfactual_profiles import (PROFILE_ORDER, CF_CONSERVATIVE_V1, comparison_outcome,
                                 frozen_profiles, policy_parameters, profile_scope_error,
                                 deferred_status, materialize_deferred)
from co_market_sessions_hf6 import postclose_window
from rc6_learning_storage import (DB_NAME, MAX_DECISION_RECEIPT_BYTES as MAX_INPUT_BYTES,
                                  clock as _clock, error_code as _error,
                                  latest_complete_session, reports as _reports,
                                  source_reader, writer)

ORIGINAL_RULES = "rc6.entry-profile-comparison.v1"
PREVIOUS_RULES = "rc6.entry-profile-comparison.v2"
CONSERVATIVE_RULES = "rc6.entry-profile-comparison.v4"
RULES = CONSERVATIVE_RULES
RULE_VERSIONS = (RULES,)
AUDIT_RULE_VERSIONS = (ORIGINAL_RULES, PREVIOUS_RULES, "rc6.entry-profile-comparison.v3", RULES)
PROFILE_LABELS = dict(zip((*PROFILE_ORDER[1:], CF_CONSERVATIVE_V1),
                          ("balanced", "aggressive", "conservative")))
VARIANTS = ("symbol", "family", "market", "currency", "settlement")
OUTCOMES = ("WOULD_CONFIRM", "WOULD_WARN", "WOULD_REJECT", "INSUFFICIENT_EVIDENCE")
BATCH = 64
MAX_SESSION_DECISIONS = 20000
# Minimum outer release timeout is 150 s. Preserve 45 s of Scalping scan,
# 10 s of its publication, 5 s of final receipt and 15 s of other learning.
# Keep the original 20 s manifest wall budget; later read operations are
# individually bounded and all share the same processing deadline.
MAX_SESSION_SECONDS = 20
MAX_CLOSE_WALL_SECONDS = 75
MAX_CARRY_LEDGER_ROWS = 20000
MAX_CARRY_SESSION_ROWS = 512
MAX_CARRY_SOURCE_BYTES = 8 * 1024 * 1024
COUNTERFACTUAL_FAILURE_PHASES = frozenset({
    "SOURCE_GUARD", "SOURCE_MANIFEST_CLOCKS", "SOURCE_MANIFEST_HASHES",
    "SOURCE_DECISION_PAYLOADS", "DECISION_PROJECTION", "SOURCE_FACTUAL_FOLLOWUP",
    "PROFILE_RESULTS", "SOURCE_IDENTITY_RECHECK", "PUBLICATION",
})
SOURCE = "Contrafácticos posrueda · evidencia PAPER"
SCHEMA = """
CREATE TABLE IF NOT EXISTS closures(
 id INTEGER PRIMARY KEY, dataset TEXT NOT NULL, session TEXT NOT NULL, rules TEXT NOT NULL,
 source_dev INTEGER NOT NULL, source_inode INTEGER NOT NULL,
 revision INTEGER NOT NULL DEFAULT 0, manifest TEXT, completed_at TEXT, release_sha TEXT,
 inspected INTEGER, decisions INTEGER, auxiliary INTEGER, counts TEXT,
 UNIQUE(dataset,session,rules));
CREATE INDEX IF NOT EXISTS finished_closures ON closures(source_dev,source_inode,session DESC,completed_at DESC);
CREATE TABLE IF NOT EXISTS evidence(
 closure_id INTEGER NOT NULL REFERENCES closures(id), decision_key TEXT NOT NULL,
 source_hash TEXT NOT NULL, captured_at TEXT NOT NULL, kind TEXT NOT NULL,
 symbol TEXT, family TEXT, market TEXT, currency TEXT, settlement TEXT,
 factual TEXT, factual_state TEXT, reason TEXT,
 PRIMARY KEY(closure_id,decision_key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS decision_order ON evidence(closure_id,kind,captured_at DESC,decision_key);
CREATE TABLE IF NOT EXISTS comparisons(
 closure_id INTEGER NOT NULL, decision_key TEXT NOT NULL, profile TEXT NOT NULL,
 action TEXT, state TEXT NOT NULL, outcome TEXT NOT NULL, reason TEXT NOT NULL, evaluated_at TEXT NOT NULL,
 PRIMARY KEY(closure_id,decision_key,profile),
 FOREIGN KEY(closure_id,decision_key) REFERENCES evidence(closure_id,decision_key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS decision_receipts_v3(
 closure_id INTEGER NOT NULL, decision_key TEXT NOT NULL, decision_at TEXT NOT NULL,
 decision_clock TEXT NOT NULL, first_revision INTEGER NOT NULL, factual_reason TEXT, inputs_json TEXT NOT NULL,
 PRIMARY KEY(closure_id,decision_key),
 FOREIGN KEY(closure_id,decision_key) REFERENCES evidence(closure_id,decision_key)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS decision_receipt_order ON decision_receipts_v3(closure_id,decision_at DESC,decision_key);
CREATE TABLE IF NOT EXISTS factual_followups(
 closure_id INTEGER NOT NULL, decision_key TEXT NOT NULL, result_json TEXT NOT NULL,
 PRIMARY KEY(closure_id,decision_key),
 FOREIGN KEY(closure_id,decision_key) REFERENCES evidence(closure_id,decision_key)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS close_profile_policies(
 rules TEXT NOT NULL, profile TEXT NOT NULL, policy_json TEXT NOT NULL,
 PRIMARY KEY(rules,profile)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS close_revisions(
 closure_id INTEGER NOT NULL REFERENCES closures(id), revision INTEGER NOT NULL, manifest TEXT NOT NULL,
 completed_at TEXT NOT NULL, release_sha TEXT, inspected INTEGER NOT NULL, decisions INTEGER NOT NULL,
 auxiliary INTEGER NOT NULL, counts TEXT NOT NULL, PRIMARY KEY(closure_id,revision)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS attempts(
 id INTEGER PRIMARY KEY CHECK(id=1), session TEXT NOT NULL, attempted_at TEXT NOT NULL, error TEXT);
-- Independent learning only; no PAPER runtime consumer or entry revision change.
CREATE TABLE IF NOT EXISTS carry_gap_evaluations(
 closure_id INTEGER NOT NULL REFERENCES closures(id), paper_id TEXT NOT NULL,
 source_hash TEXT NOT NULL, captured_at TEXT NOT NULL, published_at TEXT NOT NULL,
 source_receipt_json TEXT NOT NULL, result_json TEXT NOT NULL, PRIMARY KEY(closure_id,paper_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scheduled_daily_receipts(
 dataset TEXT NOT NULL, session TEXT NOT NULL, source_dev INTEGER NOT NULL, source_inode INTEGER NOT NULL,
 closure_id INTEGER NOT NULL, revision INTEGER NOT NULL, previous_session TEXT, previous_revision INTEGER,
 PRIMARY KEY(session), FOREIGN KEY(closure_id,revision) REFERENCES close_revisions(closure_id,revision)) WITHOUT ROWID;
"""


def _writer(path):
    """The sole owner of counterfactual and result schema initialization."""
    from rc6_counterfactual_results import SCHEMA as RESULT_SCHEMA
    return writer(path, schema=SCHEMA + RESULT_SCHEMA)


class CloseBudgetError(SnapshotError):
    """Safe stage-specific interruption; never publish an incomplete cut."""
    def __init__(self, reason, phase):
        super().__init__(reason)
        self.failure_phase = phase


class _ReadBudget:
    def __init__(self, read, deadline):
        self.read = read
        self.deadline = deadline
        self.manifest_deadline = None

    def start_manifest(self):
        # The original manifest's 20 s contract includes parse and hash work.
        # Never renew it for a batch or for the second index/table pass.
        if self.manifest_deadline is not None:
            raise RuntimeError("COUNTERFACTUAL_MANIFEST_BUDGET_ALREADY_STARTED")
        self.manifest_deadline = time.monotonic() + MAX_SESSION_SECONDS

    def check(self, phase):
        now = time.monotonic()
        if now >= self.deadline:
            raise CloseBudgetError("COUNTERFACTUAL_PROCESSING_TIME_BUDGET", phase)
        if (phase in {"SOURCE_MANIFEST_CLOCKS", "SOURCE_MANIFEST_HASHES"}
                and self.manifest_deadline is not None and now >= self.manifest_deadline):
            raise CloseBudgetError("DECISION_SESSION_READ_BUDGET", phase)

    @contextmanager
    def reading(self, phase):
        self.check(phase)
        manifest = phase in {"SOURCE_MANIFEST_CLOCKS", "SOURCE_MANIFEST_HASHES"}
        deadline = min(self.deadline, self.manifest_deadline if manifest
                       else time.monotonic() + MAX_SESSION_SECONDS)
        interrupted = False

        def progress():
            nonlocal interrupted
            interrupted = time.monotonic() >= deadline
            return int(interrupted)

        def budget_failure():
            return CloseBudgetError("COUNTERFACTUAL_PROCESSING_TIME_BUDGET" if time.monotonic() >= self.deadline
                                    else "DECISION_SESSION_READ_BUDGET", phase)

        self.read.set_progress_handler(progress, 1000)
        try:
            yield
        except sqlite3.Error as exc:
            if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT:
                raise
            # Distinguish budget exhaustion from an independent interruption.
            if not interrupted and time.monotonic() < deadline:
                raise CloseBudgetError("SQLITE_INTERRUPT", phase) from exc
            raise budget_failure() from exc
        except ValueError as exc:
            # Workspace identity deliberately sanitizes source SQLite errors.
            # Its local interrupt must still invalidate the entire transaction.
            if not interrupted:
                raise
            raise budget_failure() from exc
        finally:
            # Clear each statement-specific handler before later Python work,
            # another source statement, rollback, or connection cleanup.
            self.read.set_progress_handler(None, 0)
        if interrupted or time.monotonic() >= deadline:
            raise budget_failure()


def _manifest(read, output, day, at, budget):
    # The existing index covers clocks and keys, not payload_sha256. First
    # inspect exactly those small index records across the lexical envelope;
    # only read the frozen hash from the source table for the selected day.
    # The BEGIN snapshot binds both passes; preserve the original digest order.
    low = (day - timedelta(days=1)).isoformat()
    high = (day + timedelta(days=2)).isoformat()
    output.execute("""CREATE TEMP TABLE input_cut(
        k TEXT PRIMARY KEY, stamp TEXT NOT NULL, instant TEXT NOT NULL, h TEXT NOT NULL) WITHOUT ROWID""")
    digest = sha256()
    count = 0
    budget.start_manifest()
    with budget.reading("SOURCE_MANIFEST_CLOCKS"):
        columns = [r["name"] for r in read.execute("PRAGMA index_info(idx_decision_evidence_captured)")]
        if columns[:2] != ["captured_at", "decision_key"]:
            raise SnapshotError("DECISION_SESSION_INDEX_REQUIRED")
        rows = read.execute("""SELECT decision_key,captured_at FROM decision_evidence_snapshots
              INDEXED BY idx_decision_evidence_captured WHERE captured_at>=? AND captured_at<?
              ORDER BY captured_at,decision_key""", (low, high))
    with closing(rows):
        while True:
            with budget.reading("SOURCE_MANIFEST_CLOCKS"):
                batch = rows.fetchmany(BATCH)
            if not batch:
                break
            selected = []
            for key, raw_time in batch:
                budget.check("SOURCE_MANIFEST_CLOCKS")
                instant = _clock(raw_time)
                if instant.astimezone(ART).date() != day:
                    continue
                if instant > at:
                    raise SnapshotError("DECISION_CLOCK_AFTER_CLOSE_CUT")
                if not isinstance(key, str) or not key:
                    raise SnapshotError("DECISION_KEY_MISSING")
                if count + len(selected) >= MAX_SESSION_DECISIONS:
                    raise CloseBudgetError("DECISION_SESSION_READ_BUDGET", "SOURCE_MANIFEST_CLOCKS")
                selected.append((key, raw_time, instant.isoformat()))
            if not selected:
                continue
            marks = ",".join("?" for _ in selected)
            with budget.reading("SOURCE_MANIFEST_HASHES"):
                hashes = {r[0]: (r[1], r[2]) for r in read.execute(f"""SELECT decision_key,captured_at,payload_sha256
                    FROM decision_evidence_snapshots WHERE decision_key IN ({marks})""", [r[0] for r in selected])}
            for key, raw_time, stamp in selected:
                budget.check("SOURCE_MANIFEST_HASHES")
                row = hashes.get(key)
                if not row or row[0] != raw_time:
                    raise SnapshotError("IMMUTABLE_DECISION_DIVERGED")
                fingerprint = row[1]
                output.execute("INSERT INTO input_cut VALUES(?,?,?,?)", (key, raw_time, stamp, fingerprint))
                digest.update(json.dumps([key, raw_time, fingerprint], separators=(",", ":")).encode() + b"\n")
                count += 1
    budget.check("SOURCE_MANIFEST_HASHES")
    return count, digest.hexdigest()


def _carry_clock(value):
    try:
        if not isinstance(value, str) or len(value) > 80:
            raise ValueError
        return _clock(value)
    except (ValueError, TypeError, OverflowError):
        raise SnapshotError("CARRY_CLOCK_UNVERIFIED") from None


def _carry_payload(raw):
    def unique(pairs):
        result = {}
        for key,value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result
    try:
        value = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise SnapshotError("CARRY_RECEIPT_JSON_INVALID") from None
    if not isinstance(value, dict):
        raise SnapshotError("CARRY_RECEIPT_JSON_INVALID")
    return value


def _capture_carry(read, day, at, budget):
    """Same bounded, read-only source snapshot as the entry manifest.

    Older datasets may have no carry table; old receipts have no new inputs.
    A new receipt must bind an exact native PAPER lot and duplicate event.
    The hash protects later reconciliation, not a hostile writer who could
    alter both source copies before first publication.
    """
    phase = "SOURCE_MANIFEST_HASHES"
    total = 0

    def charge(*values):
        nonlocal total
        total += sum(len(v.encode("utf-8")) for v in values)
        if total > MAX_CARRY_SOURCE_BYTES:
            raise SnapshotError("CARRY_SOURCE_BYTE_BUDGET")

    current = {}
    with budget.reading(phase):
        tables = {r[0] for r in read.execute("""SELECT name FROM sqlite_master WHERE type='table'
                     AND name IN ('paper_spot_carry','paper_events')""")}
        # Scan small metadata, not lexical time filtering: offsets may move a
        # native timestamp across a calendar boundary. No index assumption.
        selected = []
        rows = read.execute("""SELECT CASE WHEN length(CAST(paper_id AS BLOB))<=256 THEN paper_id END,
            CASE WHEN length(CAST(evaluated_at AS BLOB))<=80 THEN evaluated_at END
            FROM paper_spot_carry LIMIT ?""", (MAX_CARRY_LEDGER_ROWS + 1,)) if "paper_spot_carry" in tables else read.execute("SELECT NULL,NULL WHERE 0")
        with closing(rows):
            for index, (key, raw_clock) in enumerate(rows):
                budget.check(phase)
                if index >= MAX_CARRY_LEDGER_ROWS:
                    raise SnapshotError("CARRY_LEDGER_ROW_BUDGET")
                if not isinstance(key, str) or not key:
                    raise SnapshotError("CARRY_SOURCE_KEY_UNVERIFIED")
                clock = _carry_clock(raw_clock)
                charge(key, raw_clock)
                if clock.astimezone(ART).date() == day:
                    if clock > at:
                        raise SnapshotError("CARRY_CLOCK_AFTER_CLOSE_CUT")
                    if len(selected) >= MAX_CARRY_SESSION_ROWS:
                        raise SnapshotError("CARRY_SESSION_ROW_BUDGET")
                    selected.append((key, raw_clock))
        for key, raw_clock in selected:
            budget.check(phase)
            row = read.execute("""SELECT evaluated_at, decision, resume_at, deadline_at, reference_net,
                CASE WHEN length(CAST(receipt_json AS BLOB))<=? THEN receipt_json END AS receipt
                FROM paper_spot_carry WHERE paper_id=? AND length(decision)<=16
                AND length(COALESCE(resume_at,''))<=80 AND length(COALESCE(deadline_at,''))<=80
                AND length(COALESCE(reference_net,''))<=256""", (min(MAX_INPUT_BYTES, MAX_CARRY_SOURCE_BYTES-total), key)).fetchone()
            if not row or not isinstance(row["receipt"], str):
                raise SnapshotError("CARRY_SOURCE_RECEIPT_BUDGET_OR_SCHEMA")
            raw = row["receipt"]
            charge(raw, *(str(row[k]) for k in ("evaluated_at","decision","resume_at","deadline_at","reference_net")
                          if row[k] is not None))
            receipt = _carry_payload(raw)
            if "gap_inputs" not in receipt:
                # Legacy comparison or early factual rejection; do not
                # evaluate/rewrite these. Published new inputs cannot vanish.
                continue
            identity = receipt.get("identity")
            if ("gap_sensitivity" in receipt or receipt.get("schema") != "rc6.paper-spot-carry.v1"
                    or receipt.get("policy") != CARRY_POLICY or not isinstance(identity, dict)
                    or set(identity) != set(CARRY_IDENTITY)
                    or any(not isinstance(v, str) or not v or len(v)>256 for v in identity.values())
                    or identity.get("paper_id") != key or identity.get("asset_class") not in {"ACCIONES", "CEDEARS"} or identity.get("market") != "BYMA"
                    or row["decision"] not in {"CARRY", "EXIT"} or row["evaluated_at"] != raw_clock
                    or any(row[k] != receipt.get(k) for k in ("evaluated_at", "decision", "resume_at",
                                                                "deadline_at", "reference_net"))):
                raise SnapshotError("CARRY_RECEIPT_BINDING_INVALID")
            if not (_carry_clock(identity.get("opened_at")) <= _carry_clock(receipt.get("book_at"))
                    <= _carry_clock(raw_clock) < _carry_clock(receipt.get("resume_at"))
                    < _carry_clock(receipt.get("deadline_at"))):
                raise SnapshotError("CARRY_CLOCK_UNVERIFIED")
            if _carry_clock(identity["opened_at"]).astimezone(ART).date() != day:
                raise SnapshotError("CARRY_CLOCK_UNVERIFIED")
            # Status/quantity may legitimately change after the decision.
            conditions = " AND ".join(f"length(CAST({k} AS BLOB))<=256" for k in CARRY_IDENTITY)
            position = read.execute(f"SELECT {','.join(CARRY_IDENTITY)},source FROM paper_positions"
                                    f" WHERE paper_id=? AND {conditions} AND length(source)<=32",
                                    (key,)).fetchone()
            if not position or position["source"] != "PRODUCTION_PAPER" or any(
                    position[k] != identity[k] for k in CARRY_IDENTITY):
                raise SnapshotError("CARRY_SOURCE_POSITION_DIVERGED")
            charge(*(position[k] for k in CARRY_IDENTITY),position["source"])
            current[key] = (raw, receipt)
        seen = set()
        if "paper_events" in tables:
            if total + sum(len(raw.encode("utf-8")) for raw,_ in current.values()) > MAX_CARRY_SOURCE_BYTES:
                raise SnapshotError("CARRY_SOURCE_BYTE_BUDGET")
            # One event-type metadata scan, using the canonical event_type
            # index when present. Parse actual clocks; fetch payloads by PK.
            # Also catch a current frozen event whose ledger row disappeared.
            events = read.execute("""SELECT id,
                CASE WHEN length(CAST(paper_id AS BLOB))<=256 THEN paper_id END AS key,
                CASE WHEN length(CAST(event_at AS BLOB))<=80 THEN event_at END AS event_at,
                CASE WHEN length(CAST(source AS BLOB))<=32 THEN source END AS source
                FROM paper_events WHERE event_type='PAPER_SPOT_CARRY' LIMIT ?""",
                (MAX_CARRY_LEDGER_ROWS + 1,))
            event_count = 0
            with closing(events):
                for index,event in enumerate(events):
                    budget.check(phase)
                    if index >= MAX_CARRY_LEDGER_ROWS:
                        raise SnapshotError("CARRY_EVENT_ROW_BUDGET")
                    key, source, stamp = event["key"],event["source"],event["event_at"]
                    if not isinstance(key,str) or not key or not isinstance(source,str):
                        raise SnapshotError("CARRY_SOURCE_EVENT_INVALID")
                    clock = _carry_clock(stamp)
                    charge(key,source,stamp)
                    if key not in current and clock.astimezone(ART).date() != day:
                        continue
                    event_count += 1
                    if event_count > MAX_CARRY_SESSION_ROWS:
                        raise SnapshotError("CARRY_EVENT_SESSION_ROW_BUDGET")
                    detail = read.execute("""SELECT CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END,
                        length(CAST(detail AS BLOB)) FROM paper_events WHERE id=?""",
                        (min(MAX_INPUT_BYTES, MAX_CARRY_SOURCE_BYTES-total),event["id"])).fetchone()
                    if not detail or not isinstance(detail[0],str):
                        raise SnapshotError("CARRY_SOURCE_BYTE_BUDGET" if detail and detail[1] and
                            detail[1]>MAX_CARRY_SOURCE_BYTES-total else "CARRY_SOURCE_EVENT_BUDGET_OR_SCHEMA")
                    charge(detail[0])
                    if key not in current:
                        if "gap_inputs" in _carry_payload(detail[0]):
                            raise SnapshotError("CARRY_SOURCE_EVENT_ORPHANED")
                        continue  # legacy or early factual event
                    raw, receipt = current[key]
                    if (key in seen or source != "PRODUCTION_PAPER" or stamp != receipt["evaluated_at"]
                            or detail[0] != raw):
                        raise SnapshotError("CARRY_SOURCE_EVENT_DIVERGED")
                    seen.add(key)
        if seen != set(current):
            raise SnapshotError("CARRY_SOURCE_EVENT_MISSING")
    frozen = {}
    for key,(raw,receipt) in current.items():
        budget.check(phase)
        frozen[key] = (sha256(raw.encode("utf-8")).hexdigest(),raw,receipt)
    budget.check(phase)
    return frozen


def _carry_decimal(value):
    if not isinstance(value, str) or len(value) > 256 or not re.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
        raise SnapshotError("CARRY_DECIMAL_INVALID")
    try:
        net = Decimal(value)
    except ArithmeticError:
        raise SnapshotError("CARRY_DECIMAL_INVALID") from None
    if (not net.is_finite() or len(net.as_tuple().digits) > MAX_GAP_DECIMAL_DIGITS
            or abs(net.as_tuple().exponent) > MAX_GAP_DECIMAL_EXPONENT):
        raise SnapshotError("CARRY_DECIMAL_INVALID")
    return net


def _carry_gap_evaluation(receipt):
    """No broker, mutable configuration or additional market data."""
    inputs = receipt["gap_inputs"]
    if not isinstance(inputs, dict) or inputs.get("schema") != GAP_INPUT_SCHEMA:
        raise SnapshotError("CARRY_INPUT_SCHEMA_INVALID")
    count = inputs.get("observed_sessions")
    pairs = receipt.get("gap_pairs")
    if type(count) is not int or count <= 0 or not isinstance(pairs, list) or len(pairs) != count:
        raise SnapshotError("CARRY_INPUT_COUNT_INVALID")
    result = {"decision_effect": "OBSERVE_ONLY", "decision": "NO_VERIFICADO",
              "paper_decision": receipt["decision"], "observed_sessions": count}
    if inputs.get("reason") == "CARRY_GAP_INPUT_BUDGET_EXCEEDED" and set(inputs) == {
            "schema", "observed_sessions", "reason"}:
        return dict(result, reason=inputs["reason"])
    nets = inputs.get("scenario_nets")
    if (set(inputs) != {"schema", "observed_sessions", "scenario_nets"}
            or count > MAX_GAP_INPUTS or not isinstance(nets, list) or len(nets) != count):
        raise SnapshotError("CARRY_INPUT_COUNT_INVALID")
    scenarios = [_carry_decimal(value) for value in nets]
    reference, immediate, mean, stress, advantage = map(
        _carry_decimal, (receipt.get(k) for k in ("reference_net", "immediate_exit_net",
            "modeled_gap_net_mean", "gap_downside", "net_advantage_after_stress")))
    if (mean != sum(scenarios)/count or stress != max(Decimal(0),reference-min(scenarios))
            or advantage != mean-immediate-stress):
        raise SnapshotError("CARRY_FACTUAL_ARITHMETIC_DIVERGED")
    result["flat_gap_minus_immediate"] = str(reference-immediate)
    if count >= 2:
        lower_mean = (sum(scenarios)-max(scenarios))/(count-1)
        lower_edge = lower_mean-immediate-stress
        result.update(leave_one_session_out_min_net=str(lower_mean),
                      leave_one_session_out_min_advantage=str(lower_edge),
                      decision="CARRY" if min(lower_mean,lower_edge)>0 else "EXIT")
    return result


def _publish_carry(out, cid, current, at, budget):
    """Append only in the same learning transaction; entry digest unchanged."""
    previous = dict(out.execute("SELECT paper_id,source_hash FROM carry_gap_evaluations WHERE closure_id=? LIMIT ?",
                                (cid,MAX_CARRY_SESSION_ROWS+1)))
    if len(previous)>MAX_CARRY_SESSION_ROWS or any(key not in current or current[key][0] != old for key,old in previous.items()):
        raise SnapshotError("CARRY_IMMUTABLE_SOURCE_DIVERGED")
    for key,(fingerprint,raw,receipt) in current.items():
        budget.check("PUBLICATION")
        if key not in previous:
            result = _carry_gap_evaluation(receipt)
            out.execute("INSERT INTO carry_gap_evaluations VALUES(?,?,?,?,?,?,?)",
                        (cid,key,fingerprint,receipt["evaluated_at"],at.isoformat(),raw,
                         json.dumps(result,sort_keys=True,separators=(",",":"))))


def _classify(payload, source_row):
    from rc6_decision_evidence_report import _canonical_hash
    from rc6_paper_family_lifecycle import FUTURE_QUOTE_PROOF_SCHEMA
    if not payload or _canonical_hash(payload) != source_row["payload_sha256"]:
        return "DECISION", "DECISION_HASH_MISMATCH"
    if payload.get("schema") == FUTURE_QUOTE_PROOF_SCHEMA:
        return "AUXILIARY", "FUTURE_QUOTE_PROOF"
    from rc6_performance.common import decision_snapshot_phase
    try:
        phase = decision_snapshot_phase(payload)
    except (ValueError, TypeError):
        return "DECISION", "DECISION_PHASE_INVALID"
    if phase == "ATOMIC_PAPER_ADMISSION":
        # A post-fill receipt cannot supply inputs that were unknown at the signal.
        return "AUXILIARY", "ATOMIC_ADMISSION_RECEIPT"
    if payload.get("decision_key") != source_row["decision_key"]:
        return "DECISION", "DECISION_KEY_MISMATCH"
    try:
        if _clock(payload.get("captured_at")) != _clock(source_row["captured_at"]):
            return "DECISION", "DECISION_CLOCK_MISMATCH"
    except ValueError:
        return "DECISION", "DECISION_CLOCK_MISMATCH"
    inputs = payload.get("inputs_used")
    if (isinstance(inputs, dict) and inputs.get("execution_style") == "SCALPING_PAPER"
            and str(source_row["decision_key"]).startswith("SCALPING:")
            and str(inputs.get("signal_snapshot_key")).startswith("scalping-native:")
            and re.fullmatch("[a-f0-9]{64}", str(inputs.get("signal_snapshot_sha256")))):
        # The later gate can explain admission, never a second native signal.
        return "AUXILIARY", "SCALPING_ADMISSION_RECEIPT"
    return "DECISION", ""


def _input_clock_error(payload, quote, captured_at, cutoff):
    from rc6_counterfactual_profiles import input_clock_error
    return input_clock_error(payload, quote, captured_at, cutoff, same_session=RULES == CONSERVATIVE_RULES)


def _scalping_contract_matches(payload, quote, key):
    # The native writer hashed this five-part key in this order. The old
    # decision object omitted symbol; a symbol alone cannot identify the row.
    from rc6_dynamic_universe.common import digest
    columns = ("symbol", "asset_class", "market", "currency", "settlement")
    fingerprint = digest(tuple(quote.get(k) for k in columns))
    expected = f"scalping-native:{fingerprint}:{payload.get('decision_at')}:{quote.get('book_at')}"
    return key == expected


def _frozen_inputs(payload, profiles, *, trusted):
    inputs = payload.get("inputs_used")
    live = frozen_profiles(payload) if trusted else None
    if live:
        inputs = live
    candidate = inputs.get("candidate") if trusted and isinstance(inputs, dict) else None
    safety = inputs.get("hard_safety") if trusted and isinstance(inputs, dict) else None
    keys = ("score", "score_threshold", "spread_bps", "max_spread_bps",
            "confirmation_count", "required_confirmations", "observed_range_fraction",
            "required_move_fraction", "minimum_net_margin")
    context = {k: live.get(k) for k in ("strategy_id", "comparison_basis", "observed_action", "first_veto", "fixed_veto",
                                       "decision_at", "signal_at", "signal_veto", "scanner_veto")} if live else {}
    return {"native_profile": context, "candidate": {key: str(candidate[key])[:80] for key in keys if key in candidate}
            if isinstance(candidate, dict) else {},
            "hard_safety": {key[:80]: value is True for key, value in list(safety.items())[:20]}
            if isinstance(safety, dict) else {},
            "effective_thresholds": {name: profile["effective_thresholds"] for name, profile in profiles.items()
                                     if profile.get("effective_thresholds")}}


def _validate_decision(payload, raw, at):
    error = ""
    key = raw["decision_key"]
    decision = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
    quote = payload.get("quote_used") if isinstance(payload.get("quote_used"), dict) else {}
    from rc6_performance.common import identity
    symbol = decision.get("symbol")
    factual = str(decision.get("final_result") or "").strip().upper()
    runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
    strategy = runtime.get("strategy_id")
    try:
        identity(quote)
        if (strategy == "SCALPING_BASELINE" and payload.get("schema") == "rc6.decision-inputs.v1"
                and factual == "OBSERVED_NATIVE_SIGNAL"):
            if not _scalping_contract_matches(payload, quote, key):
                raise ValueError("SCALPING_CONTRACT_KEY_MISMATCH")
            if symbol is None:
                symbol = quote["symbol"]
        if symbol != quote["symbol"]:
            raise ValueError("CONTRACT_SYMBOL_MISMATCH")
    except (KeyError, ValueError, TypeError):
        error = "CONTRACT_IDENTITY_INCOMPLETE"
    if not error and (not factual or factual in {"UNKNOWN", "NO_VERIFICADO"}):
        error = "FACTUAL_DECISION_MISSING"
    if not error:
        error = _input_clock_error(payload, quote, raw["captured_at"], _clock(at))
    return symbol, error


def _scalping_cycle_veto(read, payload, contract, cutoff):
    """Some promotions exit before creating a gate, e.g. a full position quota."""
    from rc6_dynamic_universe.common import digest
    from rc6_iol_intraday import SOURCE
    from rc6_scalping_retrospective import MAX_CELL, _receipt_identity, _variant_exclusions

    samples = payload["inputs_used"]["entry_signal_inputs"]["price_samples"]
    if not samples or any(point.get("source") != SOURCE for point in samples):
        return None
    # Cycles do not include the book suffix of the native key. Do not
    # attribute a cycle shared by two signals from different books.
    prefix = f"scalping-native:{digest(contract)}:{payload['decision_at']}"
    signals = read.execute("""SELECT decision_key FROM decision_evidence_snapshots
        WHERE decision_key>=? AND decision_key<? LIMIT 2""", (prefix + ":", prefix + ";")).fetchall()
    if len(signals) != 1 or signals[0]["decision_key"] != payload["decision_key"]:
        return None
    stamp = _clock(payload["decision_at"]).isoformat(timespec="microseconds")
    end = _clock(cutoff).isoformat(timespec="microseconds")
    # Only one completed cycle may own the instant. Never choose the nearest
    # receipt if records overlap, its assessment is incomplete or it expired.
    events = read.execute("""SELECT attempted_at,completed_at,evaluated_count,
            CASE WHEN length(CAST(detail AS BLOB))<=? THEN detail END AS detail
        FROM intraday_scalping_iol_cycles WHERE evaluated_count>0 AND attempted_at<=?
          AND completed_at>=? AND completed_at<=? LIMIT 2""", (MAX_CELL, stamp, stamp, end)).fetchall()
    if len(events) != 1 or not events[0]["detail"]:
        return None
    event = dict(events[0])
    raw = event.pop("detail")
    cycle = json.loads(raw)
    if (cycle.get("source") != SOURCE or cycle.get("attempted_at") != event["attempted_at"]
            or cycle.get("evaluated_at") != stamp
            or not _clock(event["attempted_at"]) <= _clock(stamp) <= _clock(event["completed_at"]) <= _clock(end)):
        return None
    event["evaluated"] = sorted(_receipt_identity(key) for key in cycle["evaluated"])
    _variant_exclusions(cycle, event, len(raw.encode()))
    if contract not in event["evaluated"]:
        return None
    matches = [v for v in cycle["variant_results"] if tuple(v["identity"]) == contract and v["result"] == "EVALUATED"]
    if len(matches) != 1 or _clock(matches[0]["local_trade_at"]) != _clock(samples[-1]["source_at"]):
        return None
    reason = matches[0].get("admission_result")
    if (not isinstance(reason, str) or not re.fullmatch("[A-Z][A-Z0-9_]{1,95}", reason)
            or reason in ("OPENED_SIMULATED", "BUY", "OPEN", "UNKNOWN", "NO_VERIFICADO")):
        return None
    return {"state": "SCALPING_PROMOTION_RECORDED", "reason": reason, "as_of": event["completed_at"],
            "cycle_attempted_at": event["attempted_at"], "cycle_sha256": sha256(raw.encode()).hexdigest()}


def factual_followup(read, payload, cutoff, *, manifest=None, strict_interrupt=False):
    """Post-close only. Link the exact PAPER position, never price a hypothetical fill.

    A Scalping signal and its later admission have different keys. The atomic
    receipt binds both keys and the signal hash. Spot additionally records the
    position id on the native gate. Never join by symbol, minute or score.
    """
    from cd_spot_ledger import partition
    from rc6_decision_evidence_report import _canonical_hash, _safe_json
    from rc6_performance.common import decision_snapshot_phase

    quote, decision = payload["quote_used"], payload["decision"]
    key, stamp = payload["decision_key"], payload["decision_at"]
    scalping = payload["runtime"]["strategy_id"] == "SCALPING_BASELINE"
    if scalping and decision.get("action") != "BUY_CANDIDATE":
        return {"state": "NO_ENTRY_SIGNAL"}
    if not scalping and decision["final_result"] != "OPENED_SIMULATED":
        return {"state": "NO_PAPER_ENTRY"}
    names = ("symbol", "asset_class", "market", "currency", "settlement")
    contract = tuple(quote[k] for k in names)
    admission = ("SCALPING:" + ":".join(contract) + ":" + stamp) if scalping else key
    missing = {"state": "PAPER_ADMISSION_UNVERIFIED"}

    def linked_receipt(receipt_key):
        row = read.execute("""SELECT decision_key,payload_json,payload_sha256,captured_at FROM decision_evidence_snapshots
            WHERE decision_key=? AND length(CAST(payload_json AS BLOB))<=?""",
                           (receipt_key, MAX_INPUT_BYTES)).fetchone()
        if row and manifest is not None and not manifest.execute(
                "SELECT 1 FROM input_cut WHERE k=? AND stamp=? AND h=?",
                (receipt_key, row["captured_at"], row["payload_sha256"])).fetchone():
            raise ValueError("PAPER_LINK_OUTSIDE_MANIFEST")
        return row

    try:
        receipt = linked_receipt("PAPER_ADMISSION:" + admission)
        if not receipt and scalping:
            gate = linked_receipt(admission)
            if not gate:
                return _scalping_cycle_veto(read, payload, contract, cutoff) or missing
            blocked = _safe_json(gate["payload_json"])
            if (_classify(blocked, gate) == ("AUXILIARY", "SCALPING_ADMISSION_RECEIPT")
                    and blocked["decision"]["final_result"] == "BLOCKED"
                    and not blocked["decision"].get("paper_id")
                    and blocked["runtime"].get("real_money_authorized") is False
                    and blocked["runtime"].get("execution_mode") == "PRODUCTION_PAPER_SIMULATED"
                    and blocked["inputs_used"]["signal_snapshot_key"] == key
                    and blocked["inputs_used"]["signal_snapshot_sha256"] == _canonical_hash(payload)
                    and tuple(blocked["quote_used"][k] for k in names) == contract
                    and _clock(gate["captured_at"]) <= _clock(cutoff)):
                return {"state": "PAPER_BLOCKED", "as_of": _clock(cutoff).isoformat(),
                        "reason": str(blocked["decision"].get("reason") or "")[:240],
                        "admission_sha256": gate["payload_sha256"]}
        if not receipt:
            return missing
        atomic = _safe_json(receipt["payload_json"])
        details = atomic["inputs_used"]
        paper_id = atomic["decision"]["paper_id"]
        if (not paper_id or _canonical_hash(atomic) != receipt["payload_sha256"]
                or decision_snapshot_phase(atomic) != "ATOMIC_PAPER_ADMISSION"
                or atomic["decision_key"] != "PAPER_ADMISSION:" + admission
                or atomic["native_decision_key"] != admission
                or atomic["decision"]["final_result"] != "OPENED_SIMULATED"
                or atomic["runtime"].get("real_money_authorized") is not False
                or atomic["runtime"].get("execution_mode") != "PRODUCTION_PAPER_SIMULATED"
                or tuple(atomic["quote_used"][k] for k in names) != contract
                or _clock(atomic["captured_at"]) != _clock(receipt["captured_at"])
                or not _clock(stamp) <= _clock(atomic["admission_at"]) <= _clock(atomic["captured_at"]) <= _clock(cutoff)
                or scalping and (details.get("signal_snapshot_key") != key
                                 or details.get("signal_snapshot_sha256") != _canonical_hash(payload))
                or not scalping and (decision.get("paper_id") != paper_id
                    or payload["inputs_used"].get("financial_admission_snapshot_sha256") != receipt["payload_sha256"])):
            return missing
        missing = {"state": "PAPER_LEDGER_UNVERIFIED"}
        position = read.execute("""SELECT * FROM paper_positions WHERE paper_id=?
            AND length(CAST(features_json AS BLOB))<=?""", (paper_id, MAX_INPUT_BYTES)).fetchone()
        if (not position or tuple(position[k] for k in names) != contract
                or _safe_json(position["features_json"]).get("native_decision_key") != admission
                or _clock(position["opened_at"]) != _clock(atomic["admission_at"])):
            return missing
        buys = read.execute("""SELECT * FROM paper_fills WHERE paper_id=? AND side='BUY_SIMULATED' LIMIT 2""",
                            (paper_id,)).fetchall()
        if (len(buys) != 1 or buys[0]["source"] != position["source"]
                or _clock(buys[0]["filled_at"]) != _clock(position["opened_at"])
                or any(Decimal(buys[0][k]) != Decimal(position[field]) for k, field in
                       (("quantity", "quantity"), ("price", "entry_price"), ("costs", "entry_cost")))):
            return missing
        remaining, sales = partition(read, position, at=cutoff)
        result = {"paper_id": paper_id, "opened_at": position["opened_at"], "currency": quote["currency"],
                  "admission_sha256": receipt["payload_sha256"], "as_of": _clock(cutoff).isoformat()}
        if remaining:
            return result | {"state": "PAPER_OPEN_AT_CUT"}
        if (position["status"] != "CLOSED" or not sales or _clock(position["closed_at"]) > _clock(cutoff)
                or sum(Decimal(s["net_pnl"]) for s in sales) != Decimal(position["net_pnl"])):
            return missing
        return result | {"state": "PAPER_CLOSED", "closed_at": position["closed_at"],
                         "net_pnl": position["net_pnl"], "close_reason": position["close_reason"]}
    except sqlite3.Error as exc:
        if strict_interrupt and getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT:
            raise
        return missing
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError, IndexError, RecursionError):
        return missing


def _insert_result(out, cid, raw, at):
    from rc6_decision_evidence_report import _safe_json
    payload = _safe_json(raw["payload_json"])
    kind, error = _classify(payload, raw)
    key = raw["decision_key"]
    decision = payload.get("decision") if isinstance(payload.get("decision"), dict) else {}
    quote = payload.get("quote_used") if isinstance(payload.get("quote_used"), dict) else {}
    symbol = decision.get("symbol")
    instrument = [quote.get(k) for k in ("asset_class", "market", "currency", "settlement")]
    factual = str(decision.get("final_result") or "").strip().upper()
    runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
    strategy = runtime.get("strategy_id")
    profile_payload = payload
    deferred = None
    live = None
    if kind == "DECISION" and not error:
        symbol, error = _validate_decision(payload, raw, at)
        if not error:
            error = profile_scope_error(payload)
        if not error and (deferred := deferred_status(payload)) is None:
            error = "COUNTERFACTUAL_CAPTURE_NOT_CURRENT"
        if not error and deferred is not None:
            if deferred != "DEFERRED_UNTIL_POSTCLOSE":
                error = deferred
            else:
                try:
                    profile_payload = materialize_deferred(payload, at)
                    live = frozen_profiles(profile_payload)
                except (ValueError, TypeError, KeyError) as exc:
                    error = str(exc) if str(exc).startswith("DEFERRED_PROFILE_") else "DEFERRED_PROFILE_INPUT_INVALID"
        if not error and live == {}:
            error = "NATIVE_PROFILE_RECEIPT_INVALID"
        if not error and not live and strategy == "SCALPING_BASELINE":
            error = "SCALPING_ENTRY_PROFILE_NOT_APPLICABLE"
        if not error and not live and strategy == "SPOT_MOMENTUM_BASELINE" and factual == "HOLD":
            inputs = payload.get("inputs_used") or {}
            if isinstance(inputs, dict) and not inputs.get("candidate") and not inputs.get("hard_safety"):
                trace = inputs.get("entry_gate_trace")
                veto = trace.get("first_veto") if isinstance(trace, dict) else None
                if isinstance(veto, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", veto):
                    error = "ENTRY_PROFILE_NOT_EVALUATED:" + veto
                else:
                    error = "ENTRY_PROFILE_INPUTS_NOT_RECORDED"
    trusted = kind == "DECISION" and error not in {
        "DECISION_HASH_MISMATCH", "DECISION_KEY_MISMATCH", "DECISION_CLOCK_MISMATCH", "DECISION_PHASE_INVALID"}
    trusted_contract = trusted and error != "CONTRACT_IDENTITY_INCOMPLETE"
    state = "VERIFIED" if trusted and factual and factual not in {"UNKNOWN", "NO_VERIFICADO"} else "INSUFFICIENT_EVIDENCE"
    out.execute("INSERT INTO evidence VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (
        cid, key, raw["payload_sha256"], _clock(raw["captured_at"]).isoformat(), kind,
        symbol if trusted_contract else None, *(instrument if trusted_contract else [None]*4),
        factual if trusted else None, state, error or "FROZEN_FACTUAL_DECISION"))
    if kind == "AUXILIARY":
        return
    independent = RULES == CONSERVATIVE_RULES
    profiles = dict(live["profiles"]) if not error and live else {}
    if independent:
        decision_at = _clock(raw["captured_at"])
        clock_source = "FROZEN_CAPTURE"
        clock_verified = (not error or error in {"SCALPING_ENTRY_PROFILE_NOT_APPLICABLE",
                                                 "ENTRY_PROFILE_INPUTS_NOT_RECORDED"}
                          or error.startswith("ENTRY_PROFILE_NOT_EVALUATED:"))
        if (clock_verified
                and payload.get("schema") == "rc6.decision-inputs.v1"
                and runtime.get("clock_mode") == "NATIVE" and strategy in {"SPOT_MOMENTUM_BASELINE", "SCALPING_BASELINE"}
                and payload.get("decision_at") == runtime.get("decision_at") and payload.get("decision_at")):
            decision_at = _clock(payload["decision_at"])
            if decision_at <= _clock(at):
                clock_source = "NATIVE_DECISION"
            else:
                decision_at = _clock(raw["captured_at"])
        out.execute("""INSERT INTO decision_receipts_v3 VALUES(?,?,?,?,
                    (SELECT revision+1 FROM closures WHERE id=?),?,?)""", (
                    cid, key, decision_at.isoformat(timespec="microseconds"), clock_source, cid,
                    str(decision.get("reason") or "")[:240] if trusted else None,
                    json.dumps(_frozen_inputs(profile_payload, profiles, trusted=bool(profiles)))))
    names = (*PROFILE_ORDER[1:], CF_CONSERVATIVE_V1) if independent else PROFILE_ORDER[1:]
    for name in names:
        p = profiles.get(name, {})
        action = p.get("action")
        outcome = comparison_outcome(factual, p, live)
        out.execute("INSERT INTO comparisons VALUES(?,?,?,?,?,?,?,?)", (
            cid, key, name, action, p.get("state", "INSUFFICIENT_EVIDENCE"), outcome,
            error or p.get("reason") or "PROFILE_EVIDENCE_MISSING",
            _clock(live["decision_at"]).isoformat() if live and not error and deferred is None else at))
    if independent and live and not error and (factual == "OPENED_SIMULATED"
            or strategy == "SCALPING_BASELINE" and decision.get("action") == "BUY_CANDIDATE"):
        return payload


def _run(source, out, at, day, deadline):
    stat = source.stat()
    with source_reader(source) as read:
        budget = _ReadBudget(read, deadline)
        read.execute("BEGIN")
        try:
            with budget.reading("SOURCE_GUARD"):
                dataset = identity_from_connection(read)["dataset_id"]
                paper_safe = exact_paper_ledger_zero(read)
                guard = read.execute("SELECT session_state FROM observer_state WHERE id=1").fetchone()
            if (not paper_safe or not guard
                    or guard[0] not in {"CLOSED", "MARKET_CLOSED"}):
                raise SnapshotError("POSTCLOSE_PAPER_STATE_UNVERIFIED")
            expected, digest = _manifest(read, out, day, at, budget)
            carry = _capture_carry(read, day, at, budget)
        finally:
            read.rollback()
        out.execute("""INSERT INTO closures(dataset,session,rules,source_dev,source_inode) VALUES(?,?,?,?,?)
                    ON CONFLICT(dataset,session,rules) DO NOTHING""", (dataset, day.isoformat(), RULES, stat.st_dev, stat.st_ino))
        cut = out.execute("SELECT * FROM closures WHERE dataset=? AND session=? AND rules=?",
                          (dataset, day.isoformat(), RULES)).fetchone()
        cid = cut["id"]
        if (cut["source_dev"], cut["source_inode"]) != (stat.st_dev, stat.st_ino):
            raise SnapshotError("PAPER_SOURCE_REPLACED")
        latest = out.execute("""SELECT max(v.completed_at) FROM close_revisions v JOIN closures h ON h.id=v.closure_id
                              WHERE h.dataset=? AND h.session=?""", (dataset, day.isoformat())).fetchone()[0]
        if latest and _clock(latest) > at:
            raise SnapshotError("LEARNING_CUT_CLOCK_ROLLBACK")
        if RULES == CONSERVATIVE_RULES:
            for name in PROFILE_LABELS:
                policy = json.dumps(policy_parameters(name), sort_keys=True, separators=(",", ":"))
                out.execute("INSERT OR IGNORE INTO close_profile_policies VALUES(?,?,?)", (RULES, name, policy))
                published = out.execute("SELECT policy_json FROM close_profile_policies WHERE rules=? AND profile=?",
                                        (RULES, name)).fetchone()
                if published["policy_json"] != policy:
                    raise SnapshotError("LEARNING_POLICY_VERSION_DIVERGED")
        from rc6_counterfactual_results import materialize_cut
        _publish_carry(out, cid, carry, at, budget)
        if cut["manifest"] == digest:
            materialize_cut(read, out, cut, at, budget=budget)
            budget.check("PUBLICATION")
            return dict(cut)
        changed = out.execute("""SELECT 1 FROM evidence e LEFT JOIN input_cut i ON e.decision_key=i.k
                 WHERE e.closure_id IN (SELECT id FROM closures WHERE dataset=? AND session=? AND rules IN (?,?,?,?))
                   AND (i.k IS NULL OR e.source_hash<>i.h OR e.captured_at<>i.instant) LIMIT 1""",
                              (dataset, day.isoformat(), *AUDIT_RULE_VERSIONS)).fetchone()
        if changed:
            raise SnapshotError("IMMUTABLE_DECISION_DIVERGED")
        pending = out.execute("""SELECT k,stamp,h FROM input_cut i WHERE NOT EXISTS(
                 SELECT 1 FROM evidence WHERE closure_id=? AND decision_key=i.k) ORDER BY k""", (cid,))
        while batch := pending.fetchmany(BATCH):
            marks = ",".join("?" for _ in batch)
            with budget.reading("SOURCE_DECISION_PAYLOADS"):
                with closing(read.execute(f"""SELECT decision_key,captured_at,payload_sha256,
                     CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END payload_json
                     FROM decision_evidence_snapshots WHERE decision_key IN ({marks})""",
                                         [MAX_INPUT_BYTES, *(r[0] for r in batch)])) as cursor:
                    records = {r["decision_key"]: r for r in cursor}
            # No source transaction is held during profile evaluation or result writes.
            for key, stamp, fingerprint in batch:
                r = records.get(key)
                if not r or r["captured_at"] != stamp or r["payload_sha256"] != fingerprint:
                    raise SnapshotError("IMMUTABLE_DECISION_DIVERGED")
                if r["payload_json"] is None:
                    raise SnapshotError("DECISION_PAYLOAD_READ_BUDGET")
                budget.check("DECISION_PROJECTION")
                native = _insert_result(out, cid, r, at.isoformat())
                if native:
                    with budget.reading("SOURCE_FACTUAL_FOLLOWUP"):
                        result = factual_followup(read, native, at, manifest=out, strict_interrupt=True)
                    out.execute("INSERT INTO factual_followups VALUES(?,?,?)", (cid, key, json.dumps(result)))
        kinds = dict(out.execute("SELECT kind,count(*) FROM evidence WHERE closure_id=? GROUP BY kind", (cid,)))
        counts = dict.fromkeys(OUTCOMES, 0)
        counts.update(out.execute("SELECT outcome,count(*) FROM comparisons WHERE closure_id=? GROUP BY outcome", (cid,)))
        n, aux = kinds.get("DECISION", 0), kinds.get("AUXILIARY", 0)
        after = source.stat()
        with budget.reading("SOURCE_IDENTITY_RECHECK"):
            still_dataset = identity_from_connection(read)["dataset_id"]
        if ((after.st_dev, after.st_ino) != (stat.st_dev, stat.st_ino)
                or still_dataset != dataset):
            raise SnapshotError("PAPER_SOURCE_REPLACED")
        alternatives = len(PROFILE_ORDER) if RULES == CONSERVATIVE_RULES else len(PROFILE_ORDER) - 1
        if n + aux != expected or sum(counts.values()) != n * alternatives:
            raise SnapshotError("SESSION_COMPARISONS_DO_NOT_RECONCILE")
        out.execute("""UPDATE closures SET revision=revision+1,manifest=?,completed_at=?,release_sha=?,
                    inspected=?,decisions=?,auxiliary=?,counts=? WHERE id=?""", (
                    digest, at.isoformat(), os.environ.get("POROTA_BUILD_SHA"), expected, n, aux, json.dumps(counts), cid))
        out.execute("""INSERT INTO close_revisions SELECT id,revision,manifest,completed_at,release_sha,
                    inspected,decisions,auxiliary,counts FROM closures WHERE id=?""", (cid,))
        published = dict(out.execute("SELECT * FROM closures WHERE id=?", (cid,)).fetchone())
        materialize_cut(read, out, published, at, budget=budget)
        budget.check("PUBLICATION")
        return published


def scheduled_due(at):
    """Admit only the daily counterfactual slot after all audited markets close."""
    from co_market_sessions_hf6 import A3_SESSIONS, byma_paper_spot_phase, phase_for, postclose_phase_status
    from am_us_equity_calendar_rc6 import us_equity_phase
    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        return False
    return (postclose_phase_status(at)[0]
            and us_equity_phase(at) in {"CLOSED", "HOLIDAY", "WEEKEND"}
            and byma_paper_spot_phase(at) == "CLOSED"
            and all(phase_for(session, at) == "CLOSED" for session in A3_SESSIONS.values()))


def _scheduled_identity(source, deadline):
    before = source.stat()
    with source_reader(source) as read:
        budget = _ReadBudget(read, deadline)
        read.execute("BEGIN")
        with budget.reading("SOURCE_GUARD"):
            dataset = identity_from_connection(read)["dataset_id"]
            paper_safe = exact_paper_ledger_zero(read)
            guard = read.execute("SELECT session_state FROM observer_state WHERE id=1").fetchone()
        if (not paper_safe or not guard
                or guard[0] not in {"CLOSED", "MARKET_CLOSED"}):
            raise SnapshotError("POSTCLOSE_PAPER_STATE_UNVERIFIED")
    after = source.stat()
    if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
        raise SnapshotError("PAPER_SOURCE_REPLACED")
    return dataset, before.st_dev, before.st_ino


def _scheduled_previous(day):
    # A skipped deploy-day/holiday is not work. Reconcile the actual preceding
    # audited rueda even if it has no existing closure (e.g. install or missed
    # timer); never treat the mere latest successful closure as the last day.
    previous = latest_complete_session(postclose_window(day)[0] - timedelta(microseconds=1))
    return previous.isoformat()


def _require_paper_safety(snapshot_red):
    if (snapshot_red or os.getenv("ALLOW_REAL_ORDERS", "false").lower() not in {"false", "0", ""}
            or os.getenv("REAL_ORDER_CAPABILITY", "BLOCKED") != "BLOCKED"
            or os.getenv("EXECUTION_MODE", "SIMULATION") not in {"SIMULATION", "SIMULATED"}):
        raise SnapshotError("POSTCLOSE_PAPER_SAFETY_CONTRADICTION")


def materialize(*, at, db_path=None, root=None, session=None, snapshot_red=False, deadline=None, scheduled=True):
    if scheduled is not True:
        raise SnapshotError("POSTCLOSE_SCHEDULE_REQUIRED")
    wall_deadline = time.monotonic() + MAX_CLOSE_WALL_SECONDS
    deadline = min(deadline, wall_deadline) if deadline is not None else wall_deadline
    at = _clock(at)
    day = session or at.astimezone(ART).date()
    if (not isinstance(day, date) or not es_dia_habil_operativo(day)
            or day > at.astimezone(ART).date() or at < postclose_window(day)[0]
            or (session is None and at < postclose_window(at.astimezone(ART).date())[0])):
        raise SnapshotError("POSTCLOSE_SESSION_REQUIRED")
    if scheduled and (session is not None or not scheduled_due(at)):
        raise SnapshotError("POSTCLOSE_SCHEDULE_NOT_DUE")
    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise SnapshotError("PAPER_SOURCE_DATABASE_UNVERIFIED")
    # Admission is read-only until both environment and the exact current
    # native PAPER workspace prove zero orders and an actual closed state.
    # A denied call must not initialize or alter the shared learning store.
    _require_paper_safety(snapshot_red)
    scheduled_identity = _scheduled_identity(source, deadline)
    target = _reports(source, root) / DB_NAME
    with closing(_writer(target)) as out, checked_path(target).open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SnapshotError("LEARNING_WRITER_BUSY") from None
        _require_paper_safety(snapshot_red)
        if _scheduled_identity(source, deadline) != scheduled_identity:
            raise SnapshotError("PAPER_SOURCE_REPLACED")
        if scheduled_identity is not None:
            dataset, dev, ino = scheduled_identity
            receipt = out.execute("""SELECT q.*,c.rules,c.dataset AS closure_dataset,c.session AS closure_session,
                         c.source_dev AS closure_dev,c.source_inode AS closure_ino,v.manifest,v.completed_at,v.release_sha,
                         v.inspected,v.decisions,v.auxiliary,v.counts
                    FROM scheduled_daily_receipts q LEFT JOIN closures c ON c.id=q.closure_id
                    LEFT JOIN close_revisions v ON v.closure_id=q.closure_id AND v.revision=q.revision
                   WHERE q.session=?""", (day.isoformat(),)).fetchone()
            if receipt is not None:
                if receipt["rules"] != RULES:
                    raise SnapshotError("POSTCLOSE_PREVIOUS_POLICY_RECEIPT_NOT_CURRENT")
                if (receipt["dataset"], receipt["source_dev"], receipt["source_inode"]) != scheduled_identity:
                    raise SnapshotError("PAPER_SOURCE_REPLACED")
                if ((receipt["closure_dataset"], receipt["closure_session"],
                     receipt["closure_dev"], receipt["closure_ino"]) != (dataset, day.isoformat(), dev, ino)
                        or receipt["manifest"] is None or receipt["completed_at"] is None):
                    raise SnapshotError("POSTCLOSE_DAILY_RECEIPT_UNVERIFIED")
                if _clock(receipt["completed_at"]) > at:
                    raise SnapshotError("LEARNING_CUT_CLOCK_ROLLBACK")
                cut = dict(receipt)
                cut["id"] = receipt["closure_id"]
                cut["daily_admission"] = "ALREADY_PUBLISHED"
                cut["reconciliation_error"] = None
                cut["previous_session"] = ({"session": receipt["previous_session"],
                                             "revision": receipt["previous_revision"]}
                                            if receipt["previous_session"] is not None else None)
                return cut  # immutable completed daily cut, no source manifest or evaluation
        def attempt(error):
            out.execute("""INSERT INTO attempts VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET
                        session=excluded.session,attempted_at=excluded.attempted_at,error=excluded.error""",
                        (day.isoformat(), at.isoformat(), error))
        with out:
            attempt("RUNNING_OR_INTERRUPTED")
        def run_session(session_day):
            # Output joins, writes and summaries share the explicit processing
            # deadline. Clear before savepoint rollback and failure publication.
            out.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            try:
                return _run(source, out, at, session_day, deadline)
            except sqlite3.Error as exc:
                if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_INTERRUPT and time.monotonic() >= deadline:
                    raise CloseBudgetError("COUNTERFACTUAL_PROCESSING_TIME_BUDGET", "PUBLICATION") from exc
                raise
            finally:
                out.set_progress_handler(None, 0)
        try:
            out.execute("BEGIN IMMEDIATE")
            _require_paper_safety(snapshot_red)
            cut = run_session(day)
            problem = None
            if session is None:
                if scheduled:
                    previous = (_scheduled_previous(day),)
                else:
                    previous = out.execute("""SELECT session FROM closures WHERE dataset=? AND rules IN (?)
                               AND revision>0 AND session<? ORDER BY session DESC LIMIT 1""",
                               (cut["dataset"], *RULE_VERSIONS, day.isoformat())).fetchone()
                if previous:
                    out.execute("SAVEPOINT previous_close")
                    try:
                        out.execute("DROP TABLE temp.input_cut")
                        reconciled = run_session(date.fromisoformat(previous[0]))
                        cut["previous_session"] = {"session": previous[0], "revision": reconciled["revision"]}
                    except (OSError, ValueError, sqlite3.Error) as exc:
                        # SQLite can roll back the entire transaction when a
                        # progress handler interrupts a DML statement. Do not
                        # mask that typed failure with a nonexistent savepoint
                        # or publish a revision that SQLite already discarded.
                        if not out.in_transaction:
                            raise
                        out.execute("ROLLBACK TO previous_close")
                        problem = f"RUEDA_{previous[0]}_{_error(exc)}"
                    finally:
                        if out.in_transaction:
                            out.execute("RELEASE previous_close")
            attempt(problem)
            cut["reconciliation_error"] = problem
            if scheduled:
                if (cut["dataset"], cut["source_dev"], cut["source_inode"]) != scheduled_identity:
                    raise SnapshotError("PAPER_SOURCE_REPLACED")
                # Publish completion atomically with both current and prior
                # session cuts. A partial reconciliation can resume the same
                # logical daily attempt; it never claims COMPLETE by receipt.
                cut["daily_admission"] = "PARTIAL_RETRY_DUE" if problem else "PUBLISHED"
                if problem is None:
                    previous = cut.get("previous_session") or {}
                    out.execute("""INSERT INTO scheduled_daily_receipts
                        VALUES(?,?,?,?,?,?,?,?)""",
                        (scheduled_identity[0], day.isoformat(), *scheduled_identity[1:],
                         cut["id"], cut["revision"], previous.get("session"), previous.get("revision")))
            # Source snapshots are intentionally released between bounded
            # reads and evaluation. A revocation (including after the prior
            # session reconciliation) must invalidate both prepared cuts and
            # the daily receipt before their transaction commits.
            _require_paper_safety(snapshot_red)
            if _scheduled_identity(source, deadline) != scheduled_identity:
                raise SnapshotError("PAPER_SOURCE_REPLACED")
            out.commit()
            return cut
        except (OSError, ValueError, sqlite3.Error) as exc:
            out.rollback()
            with out:
                attempt(_error(exc))
            raise


def _decision_page(c, cut, offset, limit, filters):
    independent = cut["rules"] == CONSERVATIVE_RULES
    if independent:
        relation = "decision_receipts_v3 d JOIN evidence e USING(closure_id,decision_key)"
        where = "d.closure_id=? AND d.first_revision<=?"
        params = [cut["id"], cut["revision"]]
        receipt = "d.decision_at,d.decision_clock,d.factual_reason AS frozen_reason,d.inputs_json"
        order = "d.decision_at DESC,d.decision_key"
        policies = {name: json.loads(policy) for name, policy in c.execute(
            "SELECT profile,policy_json FROM close_profile_policies WHERE rules=?", (cut["rules"],))}
        if policies.keys() != PROFILE_LABELS.keys():
            raise SnapshotError("LEARNING_POLICY_RECEIPT_MISSING")
    else:
        relation = "evidence e"
        where = """e.closure_id=? AND e.kind='DECISION' AND EXISTS(
                   SELECT 1 FROM comparisons r WHERE r.closure_id=e.closure_id AND r.decision_key=e.decision_key
                   AND r.evaluated_at<=?)"""
        params = [cut["id"], cut["completed_at"]]
        receipt = "e.captured_at AS decision_at,'FROZEN_CAPTURE' AS decision_clock,NULL AS frozen_reason,NULL AS inputs_json"
        order = "e.captured_at DESC,e.decision_key"
        policies = {}
    for key in VARIANTS:
        if filters.get(key):
            where += f" AND e.{key}=?"
            params.append(filters[key])
    counts = json.loads(cut["counts"])
    total = cut["decisions"]
    if len(params) > 2:
        counts = dict.fromkeys(OUTCOMES, 0)
        counts.update(c.execute(f"""SELECT r.outcome,count(*) FROM {relation}
            JOIN comparisons r ON r.closure_id=e.closure_id AND r.decision_key=e.decision_key
            WHERE {where} AND r.evaluated_at<=? GROUP BY r.outcome""", (*params, cut["completed_at"])))
        total = sum(counts.values()) // (3 if independent else 2)
    decisions = c.execute(f"""SELECT e.decision_key,e.symbol,e.family,e.market,e.currency,e.settlement,
                 e.captured_at AS evidence_at,e.factual AS factual_decision,e.factual_state,e.reason,e.source_hash,
                 {receipt} FROM {relation} WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?""",
                          (*params, limit, offset)).fetchall()
    rows, decision_rows = [], []
    has_followups = independent and c.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='factual_followups'").fetchone()
    for decision in decisions:
        row = dict(decision)
        inputs = json.loads(row.pop("inputs_json") or "{}")
        row.update(as_of=row["decision_at"], native_profile=inputs.get("native_profile"), factual_reason=row.pop("frozen_reason") or row["reason"],
                   entry_authority=False, session=cut["session"], rules=cut["rules"], revision=cut["revision"],
                   release_sha=cut["release_sha"], cut_manifest=cut["manifest"])
        row.setdefault("conservative", None)
        row["conservative_state"] = "INSUFFICIENT_EVIDENCE"
        row["conservative_reason"] = "LEGACY_FACTUAL_REFERENCE_NOT_EVALUATED"
        if has_followups:
            followup = c.execute("SELECT result_json FROM factual_followups WHERE closure_id=? AND decision_key=?",
                                 (cut["id"], row["decision_key"])).fetchone()
            if followup:
                row["paper_followup"] = json.loads(followup["result_json"])
        previous = c.execute("""SELECT profile,action,state,reason,outcome,evaluated_at FROM comparisons
                               WHERE closure_id=? AND decision_key=? AND evaluated_at<=?""",
                             (cut["id"], row["decision_key"], cut["completed_at"]))
        for profile in previous:
            name = profile["profile"]
            label = PROFILE_LABELS[name]
            row.update({label: profile["action"], label + "_state": profile["state"],
                        label + "_outcome": profile["outcome"],
                        label + "_reason": profile["reason"], label + "_policy": name,
                        label + "_evidence": ({"frozen": inputs.get("candidate"), "safety": inputs.get("hard_safety"),
                                              "policy": policies.get(name),
                                              "thresholds": inputs.get("effective_thresholds", {}).get(name)}
                                              if independent else None)})
            public = {key: row[key] for key in (*VARIANTS, "decision_key", "evidence_at", "source_hash")}
            rows.append(public | dict(profile) | {"original_decision": row["factual_decision"],
                "native_profile": row["native_profile"],
                "candidate_id": row["decision_key"] + ":" + name, "compared_at": profile["evaluated_at"],
                "as_of": profile["evaluated_at"], "entry_authority": False})
        decision_rows.append(row)
    return rows, decision_rows, counts, total


def read_page(*, as_of, offset, limit=10, db_path=None, root=None, session=None, rules=None, revision=None, filters=None):
    """Return a single committed generation including the panel and all card totals."""
    source = Path(db_path).absolute() if db_path is not None else database_path()
    empty = dict(rows=[], decision_rows=[], counts={}, total=None, decision_total=None, source=SOURCE,
                 scope="Rueda de aprendizaje PAPER", state="NO_VERIFICADO", reason="Cierre sin publicación completa",
                 close_store=True)
    try:
        path = _reports(source, root) / DB_NAME
        if not path.exists() and not path.is_symlink():
            return empty | {"reason": "La rueda solicitada no tiene cierre publicado"} if (session or rules or revision) else None
        if session and date.fromisoformat(session).isoformat() != session:
            raise SnapshotError("INVALID_SESSION_DATE")
        if ((rules is not None and rules not in RULE_VERSIONS) or
                (revision is not None and (type(revision) is not int or not 1 <= revision < 2**63))):
            raise SnapshotError("INVALID_LEARNING_CUT")
        source = checked_path(source)
        stat = source.stat()
        # The same SQLite inode can contain a new PAPER dataset. Bind the
        # comparison panel to its workspace just as the profile results are.
        with source_reader(source) as native:
            dataset = identity_from_connection(native)["dataset_id"]
        if not os.path.samestat(stat, source.stat()):
            raise SnapshotError("PAPER_SOURCE_REPLACED")
        with closing(sqlite3.connect(checked_path(path).as_uri() + "?mode=ro", uri=True, timeout=.2)) as c:
            c.row_factory = sqlite3.Row
            deadline = time.monotonic() + .25
            c.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            c.execute("PRAGMA query_only=ON")
            c.execute("BEGIN")
            cutoff = _clock(as_of).isoformat()
            cut = c.execute("""SELECT h.id,h.session,h.rules,v.* FROM closures h JOIN close_revisions v ON v.closure_id=h.id
                         WHERE h.source_dev=? AND h.source_inode=? AND h.dataset=? AND h.rules IN (?)
                         AND v.completed_at<=? AND (? IS NULL OR h.session=?) AND (? IS NULL OR h.rules=?)
                         AND (? IS NULL OR v.revision=?)
                         ORDER BY h.session DESC,h.rules DESC,v.revision DESC LIMIT 1""",
                         (stat.st_dev, stat.st_ino, dataset, *RULE_VERSIONS, cutoff, session, session,
                          rules, rules, revision, revision)).fetchone()
            attempt = c.execute("SELECT * FROM attempts WHERE id=1 AND attempted_at<=?", (cutoff,)).fetchone()
            issue = (f" · Intento de la rueda {attempt['session']} · {attempt['error']}"
                     if attempt and attempt["error"] else "")
            if not cut:
                return empty | {"reason": empty["reason"] + issue}
            rows, decision_rows, counts, total = _decision_page(c, cut, offset, limit, filters or {})
            return empty | dict(rows=rows, decision_rows=decision_rows, counts=counts,
                                total=sum(counts.values()), decision_total=total,
                                state="HISTORICAL_OBSERVABLE", as_of=cut["completed_at"],
                                reason=f"Rueda {cut['session']} · revisión {cut['revision']} · {cut['rules']} · {cut['decisions']} decisiones"
                                       f" · {cut['auxiliary']} recibos auxiliares" + issue,
                                scope="Todas las decisiones registradas en la rueda al corte", session=cut["session"],
                                revision=cut["revision"], rules=cut["rules"], manifest=cut["manifest"])
    except (OSError, sqlite3.Error, ValueError, KeyError) as exc:
        return empty | {"reason": "Lectura del cierre de aprendizaje · " + _error(exc)}

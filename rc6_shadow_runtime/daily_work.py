"""Durable one-admission-per-trading-day fence, not a source freshness receipt."""
from datetime import date, datetime
import os
import re
from pathlib import Path

from co_market_sessions_hf6 import TZ
from rc6_dynamic_universe.common import stamp
from .learning_clock import postclose_session, postclose_admission_session, workload_reason
from .persistence import EvidenceFiles

FILE = "postclose-session.json"
PARKED = "postclose-parked.json"
SCHEMA = "rc6.shadow-daily-work.v1"
PARKED_SCHEMA = "rc6.shadow-parked.v1"


class DailyWork:
    def __init__(self, root):
        self.files = EvidenceFiles(root, payload_limit=16384)
        self.owned = None

    def _read(self):
        record = self.files.read(FILE)
        if record is None:
            return None
        if (not isinstance(record, dict) or record.get("schema") != SCHEMA
                or record.get("state") not in {"ACTIVE", "PENDING", "COMPLETE"}
                or date.fromisoformat(record["session"]).isoformat() != record["session"]):
            raise ValueError("SHADOW_DAILY_RECEIPT_INVALID")
        return record

    def _progress_proof(self, record, state):
        """Read only committed small status/current coordinates, not a new cut."""
        evidence = EvidenceFiles(self.files.root, payload_limit=256 * 1024)
        pointer, status, publication = (evidence.read(name) for name in
                                        ("CURRENT.json", "status.json", "publication.json"))
        if not all(isinstance(item, dict) for item in (pointer, status, publication)):
            return None
        progress = status.get("closed_learning_progress")
        ident = pointer.get("generation_id")
        manifest = pointer.get("manifest_sha256")
        token = progress.get("cursor_progress_sha256") if isinstance(progress, dict) else None
        if (not isinstance(ident, str) or not re.fullmatch("[a-f0-9]{64}", ident)
                or not isinstance(manifest, str) or not re.fullmatch("[a-f0-9]{64}", manifest)
                or publication.get("schema") != "rc6.publication-cost.v1"
                or publication.get("generation_id") != ident
                or publication.get("manifest_sha256") != manifest
                or type(pointer.get("sequence")) is not int or pointer["sequence"] <= 0
                or publication.get("sequence") != pointer["sequence"]
                or publication.get("source_as_of") != record.get("source_as_of")
                or not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token)
                or progress.get("state") != state
                or status.get("as_of") != record.get("source_as_of")
                or type(status.get("real_orders_sent")) is not int or status["real_orders_sent"] != 0
                or type(status.get("provider_requests")) is not int or status["provider_requests"] != 0
                or status.get("real_routes") != "NOT_CALLED"):
            return None
        return {"generation_id": ident, "manifest_sha256":manifest,
                "sequence":pointer["sequence"], "source_as_of":record["source_as_of"],
                "cursor_progress_sha256": token}

    def admit(self, as_of):
        session = postclose_session(as_of)
        if session is None:
            self.owned = None
            return None
        prior = self._read()
        if prior is not None and prior["session"] >= session:
            if (prior["session"] == session and self.owned == session
                    and prior["state"] == "ACTIVE"):
                return session
            if prior["session"] != session or prior["state"] != "PENDING":
                return None
        # Single durable admission before analytics. A previous process's
        # ambiguous ACTIVE remains deferred (its journal/cursors are retained).
        # PENDING can re-enter only with exact committed cursor evidence; the
        # pre-work ACTIVE transition prevents replaying a possibly consumed cut.
        with self.files as files:
            prior = self._read()
            if prior is not None and prior["session"] >= session:
                if (prior["session"] != session or prior["state"] != "PENDING"
                        or self._progress_proof(prior, "BACKLOG") != prior.get("pending_proof")):
                    return None
                record = {**prior, "state": "ACTIVE"}
            else:
                # A prior day or no receipt is a fresh admission, never a
                # catch-up trigger after the one canonical postclose slot.
                if postclose_admission_session(as_of) != session:
                    return None
                record = {"schema": SCHEMA, "session": session, "state": "ACTIVE",
                          "admitted_at": stamp(as_of).isoformat()}
            files.write(FILE, record, payload_limit=16384)
        self.owned = session
        return session

    def pending(self, session, as_of, progress, audit):
        if self.owned != session or postclose_session(as_of) != session:
            return False
        record = {"source_as_of": audit.get("source_as_of")}
        with self.files as files:
            current = self._read()
            proof = self._progress_proof(record, "BACKLOG")
            if (current is None or current["session"] != session or current["state"] != "ACTIVE"
                    or proof is None or proof["cursor_progress_sha256"] != progress.get("cursor_progress_sha256")):
                return False
            files.write(FILE, {**current, **record, "state":"PENDING", "pending_proof":proof},
                        payload_limit=16384)
        self.owned = None
        return True

    def complete(self, session, as_of, progress, audit):
        if self.owned != session or postclose_session(as_of) != session:
            raise ValueError("SHADOW_DAILY_COMPLETION_CLOCK")
        with self.files as files:
            current = self._read()
            if (current is None or current["session"] != session or current["state"] != "ACTIVE"):
                raise ValueError("SHADOW_DAILY_COMPLETION_CUSTODY")
            proof = self._progress_proof({"source_as_of": audit.get("source_as_of")}, "DRAINED")
            if proof is None or proof["cursor_progress_sha256"] != progress.get("cursor_progress_sha256"):
                raise ValueError("SHADOW_DAILY_COMPLETION_PROOF")
            files.write(FILE, {**current, "state": "COMPLETE",
                               "completed_at": stamp(as_of).isoformat(),
                               "completion_proof": proof,
                               "cursor_progress_sha256": progress.get("cursor_progress_sha256"),
                               "snapshot_id": audit.get("snapshot_id"),
                               "manifest_sha256": audit.get("manifest_sha256"),
                               "source_as_of": audit.get("source_as_of"),
                               "source_freshness_renewed": False},
                        payload_limit=16384)
        self.owned = None

    def park(self, as_of):
        reason = workload_reason(as_of)
        if reason in {"POSTCLOSE_ELIGIBLE", "POSTCLOSE_WINDOW_MISSED"}:
            prior = self._read()
            if prior and prior["session"] == stamp(as_of).astimezone(TZ).date().isoformat():
                reason = "DAILY_BATCH_COMPLETE" if prior["state"] == "COMPLETE" else "DAILY_BATCH_DEFERRED"
        if reason == "OPEN_CAPTURE_ONLY":
            return
        at = stamp(as_of)
        payload = {"schema": PARKED_SCHEMA, "state": "PARKED_NOT_DUE",
                   "reason": reason, "session_date_ar": at.astimezone(TZ).date().isoformat(),
                   "observed_at": at.isoformat(),
                   "worker_pid": os.getpid(),
                   "worker_start_ticks": int(Path("/proc/self/stat").read_text().rsplit(") ",1)[1].split()[19]),
                   "source_sha": os.getenv("POROTA_BUILD_SHA"),
                   "candidate_tree_sha": os.getenv("POROTA_CANDIDATE_TREE_SHA"),
                   "source_freshness_renewed": False, "provider_requests": 0,
                   "real_orders_sent": 0, "real_routes": "NOT_CALLED"}
        # Separate liveness evidence; never write status/CURRENT or refresh
        # an old learning cut. No SQLite source or lab is opened on this path.
        with self.files as files:
            files.write(PARKED, payload, payload_limit=16384)

def parked_expected(root, at):
    """Independent expected parked state; no inferred eligibility from a cut."""
    at = stamp(at)
    reason = workload_reason(at)
    if reason in {"NO_TRADING_SESSION", "POSTCLOSE_NOT_DUE"}:
        return reason
    if reason not in {"POSTCLOSE_ELIGIBLE", "POSTCLOSE_WINDOW_MISSED"}:
        return None
    daily = DailyWork(root)
    prior = daily._read()
    if (prior is None or prior["session"] != at.astimezone(TZ).date().isoformat()
            or prior["state"] != "COMPLETE"):
        return None
    completed = stamp(prior["completed_at"])
    admitted = stamp(prior["admitted_at"])
    if (postclose_admission_session(admitted) != prior["session"]
            or postclose_session(completed) != prior["session"]
            or not admitted <= completed <= at
            or daily._progress_proof(prior, "DRAINED") != prior.get("completion_proof")):
        raise ValueError("GENERATION_PARKED_COMPLETION_UNVERIFIED")
    return "DAILY_BATCH_COMPLETE"


def read_parked(root, expected_sha, expected_tree, at):
    """Only a calendar/receipt-verified parked heartbeat, not learning freshness."""
    at = stamp(at)
    expected_reason = parked_expected(root, at)
    if expected_reason is None:
        raise ValueError("GENERATION_PARKED_SESSION_UNVERIFIED")
    if not all(isinstance(v, str) and re.fullmatch("[a-f0-9]{40}", v)
               for v in (expected_sha, expected_tree)):
        raise ValueError("WORKER_SOURCE_IDENTITY_UNVERIFIED")
    row = EvidenceFiles(root, payload_limit=16384).read(PARKED)
    if (not isinstance(row, dict) or row.get("schema") != PARKED_SCHEMA
            or row.get("state") != "PARKED_NOT_DUE" or row.get("reason") != expected_reason
            or row.get("source_sha") != expected_sha or row.get("candidate_tree_sha") != expected_tree
            or row.get("session_date_ar") != at.astimezone(TZ).date().isoformat()
            or row.get("source_freshness_renewed") is not False
            or type(row.get("worker_pid")) is not int or row["worker_pid"] <= 0
            or type(row.get("worker_start_ticks")) is not int or row["worker_start_ticks"] <= 0
            or type(row.get("real_orders_sent")) is not int or row["real_orders_sent"] != 0
            or type(row.get("provider_requests")) is not int or row["provider_requests"] != 0
            or row.get("real_routes") != "NOT_CALLED"):
        raise ValueError("GENERATION_PARKED_RECEIPT_UNVERIFIED")
    try:
        observed = datetime.fromisoformat(row["observed_at"])
        age = (at-observed).total_seconds()
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise ValueError("GENERATION_PARKED_CLOCK_UNVERIFIED") from exc
    if (observed.tzinfo is None or observed.astimezone(TZ).date() != at.astimezone(TZ).date()
            or not 0 <= age <= 90 or parked_expected(root, observed) != expected_reason):
        raise ValueError("GENERATION_PARKED_CLOCK_UNVERIFIED")
    return row


def read_prior_safety(root, at):
    """Last retained status safety only; never a current work/market receipt."""
    result = {"scope": "LAST_RETAINED_SHADOW_STATUS_NOT_CURRENT",
              "state": "PRIOR_SAFETY_UNKNOWN", "status_receipt_at": None,
              "real_orders_sent": None, "provider_requests": None, "real_routes": None}
    try:
        files = EvidenceFiles(root, payload_limit=256 * 1024)
        present = files.path("status.json").exists()
        row = files.read("status.json")
    except (OSError, ValueError, TypeError, AttributeError, KeyError, OverflowError):
        return result
    if row is None and not present:
        return {**result, "state": "NO_PRIOR_RECEIPT"}
    if not isinstance(row, dict):
        return result
    for key in ("real_orders_sent", "provider_requests"):
        value = row.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    routes = row.get("real_routes")
    if routes in ("NOT_CALLED", "CALLED"):
        result["real_routes"] = routes
    try:
        observed = datetime.fromisoformat(row["as_of"])
        if observed.tzinfo is not None and observed <= stamp(at):
            result["status_receipt_at"] = observed.isoformat()
    except (KeyError, ValueError, TypeError, OverflowError):
        pass
    if (any(type(result[key]) is int and result[key] > 0 for key in ("real_orders_sent", "provider_requests"))
            or result["real_routes"] == "CALLED"):
        # An invalid/missing other field or clock must not hide a known incident.
        result["state"] = "PRIOR_UNSAFE_OBSERVATION"
    elif (result["real_orders_sent"] == 0 and result["provider_requests"] == 0
            and result["real_routes"] == "NOT_CALLED" and result["status_receipt_at"] is not None
            and row.get("status") in ("SHADOW_OBSERVING", "FAIL_CLOSED", "PREOPEN_SNAPSHOT_REQUIRED_DURING_SESSION")
            and row.get("safety_observation") in (None, "PRIOR_STATUS")):
        result["state"] = "PRIOR_SAFE_OBSERVATION"
    return result

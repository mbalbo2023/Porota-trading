"""Bounded RO audit of persisted Telegram ACKs, never a delivery authority.

Reads only aggregate predicates of the existing PAPER outbox in a single
SQLite snapshot. No transport call, registration, migration, private row,
message identifier, content or credential is exported. A persisted ACK does
not verify its recipient or bind a send to the installed candidate.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import stat
import time

from rc6_workspace_identity_contract import checked_path, exact_paper_ledger_zero

SCHEMA = "rc6.telegram-persisted-ack-sql.v1"
SCOPE = "PAPER_NOTIFICATION_OUTBOX_PERSISTED_ACK_AGGREGATE_ONLY"
STATES = ("PENDING", "SENDING", "SENT", "DEAD", "SUPPRESSED_WEEKEND", "UNKNOWN")
WORKER_STATES = frozenset(("RUNNING", "NOT_CONFIGURED", "SUPPRESSED_ROUTINE", "DELIVERY_ERROR", "ERROR", "STOPPED"))
QUERY_BUDGET_S = 5.0
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
ISOCLOCK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})\Z")


def _micros(value):
    """UTC integer microseconds; reject a malformed/naive persisted clock."""
    try:
        if type(value) is str:
            if len(value) > 40 or ISOCLOCK.fullmatch(value) is None:
                return None
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if type(value) is not datetime or value.utcoffset() is None:
            return None
        delta = value.astimezone(timezone.utc) - EPOCH
        return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds
    except (ValueError, TypeError, OverflowError):
        return None


def _stamp(value):
    return (EPOCH + timedelta(microseconds=value)).isoformat() if type(value) is int else None


def _proof():
    return {"schema": SCHEMA, "scope": SCOPE, "state": "NO_VERIFICADO", "reason": None,
            "read_only": True, "query_only": False, "snapshot_transaction": False,
            "provider_requests": 0, "real_orders_sent": None, "window_started_at": None,
            "observed_at": None, "outbox": None,
            "worker": {"state": "NO_VERIFICADO", "reason": "WORKER_SOURCE_UNAVAILABLE"},
            "ack_window_state": "NO_VERIFICADO", "recipient_verification_state": "NO_VERIFICADO",
            "release_delivery_binding_state": "NO_VERIFICADO"}


# Fixed expressions inspect identifiers/leases only as shape predicates;
# aggregate SELECT never returns their values. All count denominators are
# measured across the entire snapshot or discarded on interruption.
AGGREGATE_SQL = """
WITH clocks AS (
 SELECT state, typeof(attempts)='integer' AND attempts>=0 AS attempts_valid,
   typeof(attempts)='integer' AND attempts>=1 AS attempted,
   telegram_utc_us(created_at) AS created, telegram_utc_us(next_attempt_at) AS next_due,
   telegram_utc_us(sent_at) AS sent, telegram_utc_us(lease_until) AS lease,
   sent_at IS NOT NULL OR message_id IS NOT NULL AS has_ack,
   lease_token IS NULL AND lease_until IS NULL AS no_lease,
   typeof(lease_token)='text' AND length(lease_token)>0 AS has_lease,
   typeof(message_id)='text' AND length(message_id) BETWEEN 1 AND 128
     AND substr(message_id,1,1) BETWEEN '1' AND '9' AND message_id NOT GLOB '*[^0-9]*'
     AND instr(message_id,char(0))=0 AS positive_ack_id,
   last_error='' AS no_error
 FROM paper_notification_outbox
), facts AS (
 SELECT *, CASE WHEN state='SENT' AND attempted AND positive_ack_id AND no_lease AND no_error
          AND created IS NOT NULL AND sent IS NOT NULL AND created<=sent AND sent<=:cut
          THEN 1 ELSE 0 END AS valid_ack,
   CASE WHEN state IN ('PENDING','SENDING','SENT','DEAD','SUPPRESSED_WEEKEND')
        AND attempts_valid AND created IS NOT NULL AND created<=:cut AND next_due IS NOT NULL AND next_due>=created
        AND ((state='SENDING' AND has_lease AND lease IS NOT NULL AND lease>=created AND attempted)
             OR (state!='SENDING' AND no_lease)) THEN 1 ELSE 0 END AS valid_queue
 FROM clocks
)
SELECT COUNT(*) AS total,
 COUNT(CASE WHEN state='PENDING' THEN 1 END) AS pending,
 COUNT(CASE WHEN state='SENDING' THEN 1 END) AS sending,
 COUNT(CASE WHEN state='SENT' THEN 1 END) AS sent_rows,
 COUNT(CASE WHEN state='DEAD' THEN 1 END) AS dead,
 COUNT(CASE WHEN state='SUPPRESSED_WEEKEND' THEN 1 END) AS suppressed,
 COUNT(CASE WHEN state IS NULL OR state NOT IN ('PENDING','SENDING','SENT','DEAD','SUPPRESSED_WEEKEND') THEN 1 END) AS unknown,
 COUNT(CASE WHEN valid_ack=1 THEN 1 END) AS valid_acks,
 COUNT(CASE WHEN valid_ack=1 AND sent>=:since THEN 1 END) AS valid_acks_in_window,
 COUNT(CASE WHEN valid_ack=1 AND created>=:since THEN 1 END) AS valid_acks_for_window_events,
 COUNT(CASE WHEN created>=:since AND created<=:cut THEN 1 END) AS events_created_in_window,
 COUNT(CASE WHEN state='PENDING' AND next_due<=:cut THEN 1 END) AS pending_due,
 COUNT(CASE WHEN state='SENDING' AND lease<=:cut THEN 1 END) AS expired_sending,
 COUNT(CASE WHEN (state='SENT' AND valid_ack=0) OR (state IS NOT 'SENT' AND has_ack) THEN 1 END) AS invalid_ack_rows,
 COUNT(CASE WHEN valid_queue=0 THEN 1 END) AS invalid_queue_rows,
 MAX(CASE WHEN valid_ack=1 THEN sent END) AS latest_valid_ack
 FROM facts
"""


def _aggregate(connection, start, cut):
    raw = connection.execute(AGGREGATE_SQL, {"since": start, "cut": cut}).fetchone()
    if raw is None:
        raise ValueError("AGGREGATE_MISSING")
    values = dict(raw)
    latest = values.pop("latest_valid_ack")
    counters = ("pending", "sending", "sent_rows", "dead", "suppressed", "unknown")
    if (not all(type(v) is int and v >= 0 for v in values.values())
            or any(values[k] > values["total"] for k in values)):
        raise ValueError("AGGREGATE_INVALID")
    counts = dict(zip(STATES, (values.pop(k) for k in counters)))
    if (sum(counts.values()) != values["total"] or not 0 <= values["valid_acks_for_window_events"]
            <= values["valid_acks_in_window"] <= values["valid_acks"] <= counts["SENT"]
            or values["valid_acks_for_window_events"] > values["events_created_in_window"]
            or values["pending_due"] > counts["PENDING"] or values["expired_sending"] > counts["SENDING"]
            or values["invalid_ack_rows"] < counts["SENT"] - values["valid_acks"]
            or (values["valid_acks"] == 0) != (latest is None)
            or (latest is not None and (type(latest) is not int or latest > cut
                or (latest >= start) != (values["valid_acks_in_window"] > 0)))):
        raise ValueError("AGGREGATE_INVALID")
    return {**values, "counts": counts, "latest_valid_ack_at": _stamp(latest)}


def _worker(connection, cut):
    unavailable = {"state": "NO_VERIFICADO", "reason": "WORKER_SOURCE_UNAVAILABLE"}
    # No raw detail, arbitrary error text or unknown state is selected/exported.
    try:
        rows = connection.execute("""SELECT id,
            CASE WHEN state IN ('RUNNING','NOT_CONFIGURED','SUPPRESSED_ROUTINE','DELIVERY_ERROR','ERROR','STOPPED')
                 THEN state ELSE NULL END AS known_state,
            telegram_utc_us(heartbeat_at) AS heartbeat,
            telegram_utc_us(cooldown_until) AS cooldown,
            cooldown_until IS NULL AS no_cooldown FROM paper_notification_worker LIMIT 2""").fetchall()
    except sqlite3.Error:
        return unavailable
    if len(rows) != 1:
        return unavailable
    row = rows[0]
    heartbeat, cooldown = row["heartbeat"], row["cooldown"]
    if (type(row["id"]) is not int or row["id"] != 1 or row["known_state"] not in WORKER_STATES
            or type(heartbeat) is not int or heartbeat > cut
            or (row["no_cooldown"] != 1 and type(cooldown) is not int)):
        return {"state": "NO_VERIFICADO", "reason": "WORKER_RECEIPT_UNVERIFIED"}
    return {"state": "OBSERVED", "reason": None, "published_state": row["known_state"],
            "heartbeat_at": _stamp(heartbeat), "heartbeat_age_s": (cut - heartbeat) / 1000000,
            "cooldown_until": _stamp(cooldown)}


def audit_telegram_ack(database, *, since, now=None):
    """Read exact aggregates at a bounded UTC observation cut, no new send.

    `since` describes a caller-observed window, not a deployment attribution;
    ACKs on earlier rows can enter it. No event in that window is explicitly
    different from missing/unreadable evidence or an event without an ACK.
    """
    proof = _proof()
    start, cut = _micros(since), _micros(datetime.now(timezone.utc) if now is None else now)
    if start is None or cut is None or start > cut:
        return {**proof, "reason": "WINDOW_UNVERIFIED"}
    proof.update(window_started_at=_stamp(start), observed_at=_stamp(cut))
    deadline = time.monotonic() + QUERY_BUDGET_S
    try:
        path = checked_path(Path(database))
        first = path.stat()
        if not stat.S_ISREG(first.st_mode):
            raise ValueError("SOURCE_UNVERIFIED")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as connection:
            connection.row_factory = sqlite3.Row
            connection.create_function("telegram_utc_us", 1, _micros, deterministic=True)
            connection.execute("PRAGMA query_only=ON")
            connection.execute("BEGIN")
            proof["query_only"] = connection.execute("PRAGMA query_only").fetchone()[0] == 1
            proof["snapshot_transaction"] = connection.in_transaction
            if not proof["query_only"] or not proof["snapshot_transaction"]:
                raise ValueError("SOURCE_UNVERIFIED")
            connection.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
            if not exact_paper_ledger_zero(connection):
                proof.update(state="BLOQUEADO", reason="PAPER_LEDGER_ZERO_UNVERIFIED")
                return proof
            proof["real_orders_sent"] = 0
            outbox = _aggregate(connection, start, cut)
            worker = _worker(connection, cut)
            if not connection.in_transaction or time.monotonic() >= deadline:
                raise ValueError("SOURCE_UNVERIFIED")
            last_path = checked_path(Path(database))
            last = last_path.stat()
            if (last_path != path or not stat.S_ISREG(last.st_mode)
                    or (first.st_dev, first.st_ino) != (last.st_dev, last.st_ino)):
                raise ValueError("SOURCE_UNVERIFIED")
            proof.update(outbox=outbox, worker=worker)
            if outbox["invalid_ack_rows"] or outbox["invalid_queue_rows"]:
                proof.update(state="BLOQUEADO", reason="PERSISTED_OUTBOX_CONTRADICTION")
                return proof
            proof["ack_window_state"] = ("ACK_PERSISTED_IN_WINDOW" if outbox["valid_acks_in_window"] else
                "NO_ACK_PERSISTED_IN_WINDOW" if outbox["events_created_in_window"] else "NO_EVENTS_IN_WINDOW")
            if worker["state"] == "OBSERVED":
                proof.update(state="OBSERVED", reason=None)
            else:
                proof["reason"] = "WORKER_RECEIPT_UNVERIFIED"
            return proof
    except (OSError, ValueError, TypeError, OverflowError, sqlite3.Error):
        # No partial counts, clocks, or exception text on query/path failures.
        proof.update(state="NO_VERIFICADO", reason="TELEGRAM_ACK_SOURCE_UNAVAILABLE",
                     snapshot_transaction=False, real_orders_sent=None, outbox=None, ack_window_state="NO_VERIFICADO")
        return proof

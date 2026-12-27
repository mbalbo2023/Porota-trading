"""Factual locator and clock for deferred FI capacity SHADOW replay.

The existing immutable native gate receipt owns the full contract, original
versioned fee diagnostic, model and sizing inputs. No model is imported here.
"""
from datetime import datetime
import logging
import os
import sqlite3

SCHEMA = "rc6.fi-capacity-facts.v1"
REASON = "FI_NATIVE_MARKET_REVIEWED_LOT_EXCEEDS_CAPACITY"
LOG = logging.getLogger(__name__)

LOCATOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS paper_fi_capacity_capture(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_key TEXT NOT NULL UNIQUE,
    payload_sha256 TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS paper_fi_capacity_capture_no_update
BEFORE UPDATE ON paper_fi_capacity_capture BEGIN
    SELECT RAISE(ABORT,'IMMUTABLE_FI_CAPACITY_CAPTURE'); END;
CREATE TRIGGER IF NOT EXISTS paper_fi_capacity_capture_no_delete
BEFORE DELETE ON paper_fi_capacity_capture BEGIN
    SELECT RAISE(ABORT,'IMMUTABLE_FI_CAPACITY_CAPTURE'); END;
"""


def marker(*, at, entry_price, fee_digest):
    """Bounded scalar marker; original facts already reside in the gate."""
    return {"schema": SCHEMA, "mode": "SHADOW", "entry_authority": False,
            "decision_effect": "NONE", "state": "NO_VERIFICADO", "quantity_vn": None,
            "reason": "FI_SHADOW_CLOSED_REPLAY_PENDING",
            "evaluation_policy": "CLOSED_LEARNING_ONLY",
            "evaluated_at": at.isoformat() if isinstance(at, datetime) else at,
            "entry_price": str(entry_price), "fee_policy_sha256": fee_digest,
            "source_sha": os.getenv("POROTA_BUILD_SHA"),
            "source_tree": os.getenv("POROTA_CANDIDATE_TREE_SHA")}


def locate(connection, evidence, digest):
    # Gate receipt is first-capture-wins. Index only that exact inserted hash,
    # never the mutable gate projection or a later retry with revised sizing.
    if (evidence.get("decision", {}).get("final_result") != "BLOCKED"
            or evidence["decision"].get("reason") != REASON):
        return
    item = (evidence.get("inputs_used", {}).get("size_diagnostics") or {}).get("preselection_shadow")
    if not isinstance(item, dict) or item.get("schema") != SCHEMA:
        return
    try:
        connection.execute("INSERT INTO paper_fi_capacity_capture(decision_key,payload_sha256) VALUES(?,?)",
                           (evidence["decision_key"], digest))
    except sqlite3.Error as exc:
        # Optional lookup failure cannot erase the original veto. A missing
        # locator is explicit unavailable in the reader (no positive result).
        LOG.error("FI_CAPACITY_CAPTURE_LOCATOR_UNAVAILABLE:%s", type(exc).__name__)

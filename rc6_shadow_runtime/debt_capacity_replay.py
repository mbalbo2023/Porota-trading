"""Replay original FI gate receipts in the existing private CLOSED lane."""
from contextlib import closing
import hashlib
import json
import re
import sqlite3
import time

from bs_instrument_contracts import InstrumentContract, aware_datetime, utc_microseconds
from rc6_debt_capacity_facts import REASON, SCHEMA
from rc6_performance.costs import VersionedPaperCostContract
from .learning_clock import downstream_learning_closed

MAX_RECEIPT_BYTES = 1024 * 1024
MAX_BATCH = 32
MAX_SECONDS = .8
OUTPUT_SCHEMA = """
CREATE TABLE IF NOT EXISTS fi_capacity_meta(id INTEGER PRIMARY KEY CHECK(id=1), cursor INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS fi_capacity_results(
    decision_key TEXT PRIMARY KEY, source_id INTEGER NOT NULL,
    payload_sha256 TEXT NOT NULL, result_json TEXT NOT NULL);
"""


def _unknown(reason):
    return {"state": "NO_VERIFICADO", "mode": "SHADOW", "decision_effect": "NONE",
            "entry_authority": False, "reason": reason}


def _replay(source, locator, as_of):
    # A first-capture gate row is immutable. Read its bounded bytes only, then
    # verify the exact hash and locator; never substitute the current gate.
    raw = source.execute("""SELECT captured_at,schema_version,payload_sha256,
          CASE WHEN length(CAST(payload_json AS BLOB))<=? THEN payload_json END AS payload_json
        FROM decision_evidence_snapshots WHERE decision_key=?""",
        (MAX_RECEIPT_BYTES, locator["decision_key"])).fetchone()
    try:
        if not raw or not raw["payload_json"] or raw["payload_sha256"] != locator["payload_sha256"] or \
                hashlib.sha256(raw["payload_json"].encode()).hexdigest() != locator["payload_sha256"]:
            raise ValueError("FI_CAPACITY_SOURCE_DIGEST")
        payload = json.loads(raw["payload_json"])
        detail, decision, quote = payload["inputs_used"], payload["decision"], payload["quote_used"]
        sizing = detail["size_diagnostics"]
        marker = sizing["preselection_shadow"]
        at = aware_datetime(marker["evaluated_at"])
        if at > aware_datetime(as_of):
            return None  # Exact future-cut fact must remain pending, not retire.
        if (raw["schema_version"] != "rc6.decision-inputs.v1"
                or payload["schema"] != raw["schema_version"]
                or payload["capture_phase"] != "NATIVE_DECISION"
                or payload["decision_key"] != locator["decision_key"]
                or payload["captured_at"] != raw["captured_at"]
                or decision["final_result"] != "BLOCKED" or decision["reason"] != REASON
                or decision["paper_id"] is not None or payload["runtime"]["source"] != "PRODUCTION_PAPER"
                or payload["runtime"]["real_money_authorized"] is not False
                or marker["schema"] != SCHEMA or marker["mode"] != "SHADOW"
                or marker["entry_authority"] is not False or marker["decision_effect"] != "NONE"
                or marker["evaluation_policy"] != "CLOSED_LEARNING_ONLY"
                or marker["state"] != "NO_VERIFICADO" or marker["quantity_vn"] is not None
                or not all(isinstance(marker[x], str) and re.fullmatch(r"[a-f0-9]{40}", marker[x])
                           for x in ("source_sha", "source_tree"))
                or utc_microseconds(quote["observed_at"]) > utc_microseconds(at)
                or utc_microseconds(payload["captured_at"]) != utc_microseconds(quote["observed_at"])
                or (payload["runtime"].get("git_sha") is not None
                    and payload["runtime"]["git_sha"] != marker["source_sha"])):
            raise ValueError("FI_CAPACITY_FACT_INVALID")
        contract = InstrumentContract(**quote["financial_contract"])
        identity = tuple(quote[k] for k in ("symbol", "asset_class", "market", "currency", "settlement"))
        cost = VersionedPaperCostContract.from_diagnostic(detail["economics"]["cost_contract"])
        model = detail["model_entry"]["detail"]
        from rc6_fixed_income_paper_model import SCHEMA as MODEL
        from .debt_capacity import preselect
        plan = detail["fixed_income_exit_plan"]
        if (contract.key != identity or decision["symbol"] != identity[0]
                or quote["metadata_source"] != "IOL_REST"
                or cost.market_data_identity != identity
                or marker["fee_policy_sha256"] != cost.diagnostic()["policy_sha256"]
                or plan["paper_model"] != MODEL or plan["quantity_vn"] != model["quantity_vn"]):
            raise ValueError("FI_CAPACITY_CONTRACT_MISMATCH")
        result = preselect(contract=contract, cost=cost, at=at,
                           entry_price=marker["entry_price"], model=model, sizing=sizing)
        if result["reason"] == "FI_SHADOW_CAPACITY_UNVERIFIED":
            raise ValueError("FI_CAPACITY_REPLAY_UNVERIFIED")
        return {"state": "REPLAYED_FACTS", "mode": "SHADOW", "entry_authority": False,
                "decision_effect": "NONE", "source_sha": marker["source_sha"],
                "source_tree": marker["source_tree"], "evaluated_at": at.isoformat(),
                "result": result}
    except (KeyError, TypeError, ValueError, AttributeError, ArithmeticError):
        return _unknown("FI_CAPACITY_FACT_UNVERIFIED")


def drain(source, out, as_of, *, clock=None):
    """Calls only inside the existing source query_only / private write tx."""
    if not downstream_learning_closed(as_of):
        return {"state": "NOT_DUE", "processed": 0}
    if not source.execute("SELECT 1 FROM sqlite_master WHERE name='paper_fi_capacity_capture' AND type='table'").fetchone():
        return {"state": "NO_VERIFICADO", "processed": 0}
    started = time.monotonic()
    out.execute("INSERT OR IGNORE INTO fi_capacity_meta VALUES(1,0)")
    cursor = out.execute("SELECT cursor FROM fi_capacity_meta WHERE id=1").fetchone()[0]
    highest = source.execute("SELECT coalesce(max(id),0) FROM paper_fi_capacity_capture").fetchone()[0]
    if highest < cursor:
        raise ValueError("FI_CAPACITY_SOURCE_REWOUND")
    count = 0
    for row in source.execute("SELECT * FROM paper_fi_capacity_capture WHERE id>? ORDER BY id LIMIT ?",
                              (cursor, MAX_BATCH)):
        if time.monotonic() - started >= MAX_SECONDS or clock is not None and not downstream_learning_closed(clock()):
            break
        # Do not consume a future cut; a later CLOSED iteration can retry it.
        captured = source.execute("SELECT captured_at FROM decision_evidence_snapshots WHERE decision_key=?",
                                  (row["decision_key"],)).fetchone()
        try:
            if captured and utc_microseconds(captured[0]) > utc_microseconds(as_of):
                break
        except (ValueError, TypeError, ArithmeticError):
            pass  # malformed clocks yield an explicit negative from _replay.
        result = _replay(source, row, as_of)
        if result is None:
            break
        result["known_at"] = aware_datetime(as_of).isoformat()
        out.execute("INSERT INTO fi_capacity_results VALUES(?,?,?,?)",
                    (row["decision_key"], row["id"], row["payload_sha256"],
                     json.dumps(result, sort_keys=True, separators=(",", ":"))))
        cursor = row["id"]
        count += 1
    out.execute("UPDATE fi_capacity_meta SET cursor=? WHERE id=1", (cursor,))
    return {"state": "BACKLOG" if cursor < highest else "DRAINED", "processed": count, "cursor": cursor}


def read_result(database, decision_key, *, source_connection=None, now=None):
    """Display only an already computed, source-bound private result."""
    from .spot_exit_replay import _identity, _open_ro, _path, ALGORITHM
    path = _path(database)
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
        return _unknown("FI_CAPACITY_REPLAY_PENDING")
    try:
        with closing(_open_ro(path)) as out:
            meta = out.execute("SELECT identity,algorithm FROM meta WHERE id=1").fetchone()
            row = out.execute("SELECT * FROM fi_capacity_results WHERE decision_key=?", (decision_key,)).fetchone()
            if not meta or tuple(meta) != (_identity(database), ALGORITHM) or not row:
                return _unknown("FI_CAPACITY_REPLAY_PENDING")
            if len(row["result_json"].encode()) > 8192:
                return _unknown("FI_CAPACITY_REPLAY_UNVERIFIED")
            result = json.loads(row["result_json"])
        def confirmed(db):
            proof = db.execute("""SELECT c.id,c.payload_sha256,s.payload_sha256,
                     CASE WHEN length(CAST(s.payload_json AS BLOB))<=? THEN s.payload_json END
                   FROM paper_fi_capacity_capture c JOIN decision_evidence_snapshots s USING(decision_key)
                   WHERE c.decision_key=?""", (MAX_RECEIPT_BYTES, decision_key)).fetchone()
            return (proof and tuple(proof[:3]) == (row["source_id"], row["payload_sha256"], row["payload_sha256"])
                    and proof[3] and hashlib.sha256(proof[3].encode()).hexdigest() == row["payload_sha256"])
        if source_connection is None:
            with closing(_open_ro(database)) as db:
                valid = confirmed(db)
        else:
            valid = confirmed(source_connection)
        if not valid or now is not None and aware_datetime(result["known_at"]) > aware_datetime(now):
            return _unknown("FI_CAPACITY_REPLAY_UNVERIFIED")
        return result
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError):
        return _unknown("FI_CAPACITY_REPLAY_UNVERIFIED")

"""Read existing native PAPER signal and risk evidence without admission authority."""
from datetime import timedelta
import sqlite3
import stat
import time

from co_market_sessions_hf6 import TZ
from rc6_dynamic_universe.common import digest, stamp
from rc6_json_codec import FrozenJSONDict
from rc6_workspace_identity_contract import checked_path, identity_from_connection, exact_paper_ledger_zero


def _source_inode(path):
    info = checked_path(path).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("PAPER_SELECTION_NATIVE_DATABASE_ALIAS")
    return info.st_dev, info.st_ino


def enrich_pipeline(database, report, *, as_of, compact_missing=False,
                    expected_source_identity=None):
    """Read a single native snapshot; operational callers bind their ledger cut.

    Standalone native evidence probes without an expected identity remain
    read-only diagnostics, not an authenticated PAPER selection publication.
    """
    if type(compact_missing) is not bool:
        raise ValueError("PIPELINE_COMPACT_MODE_INVALID")
    no_signal={"status":"NOT_READY","reason":"WARMUP_OR_CAPACITY_INCOMPLETE",
               "score_is_probability":False,"entry_authority":False}
    no_risk={"status":"NO_VERIFICADO","reason":"FRESH_NATIVE_RISK_UNAVAILABLE",
             "decision_effect":"NONE","admission":"NOT_CALLED","entry_authority":False}
    if compact_missing:
        no_signal,no_risk=map(FrozenJSONDict,(no_signal,no_risk))
    at = stamp(as_of)
    earliest_signal = at - timedelta(seconds=120)
    path = checked_path(database)
    before = _source_inode(path)
    c = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.005)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA query_only=ON")
        end = time.monotonic() + 1.0
        c.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
        # The safety/dataset check and both native reads belong to the same
        # SQLite read transaction, not to three independently changing cuts.
        c.execute("BEGIN")
        if expected_source_identity is not None:
            if not exact_paper_ledger_zero(c):
                raise ValueError("PAPER_SELECTION_NATIVE_LEDGER_SAFETY_INVALID")
            dataset = identity_from_connection(c)["dataset_id"]
            source = digest({"dataset": dataset, "path": str(path),
                             "device": before[0], "inode": before[1]})
            if source != expected_source_identity:
                raise ValueError("PAPER_SELECTION_NATIVE_DATASET_MISMATCH")
        if _source_inode(path) != before:
            raise ValueError("PAPER_SELECTION_NATIVE_DATABASE_REPLACED")
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        risks = {}
        if "paper_daily_risk" in tables:
            for row in c.execute("SELECT currency,state,evaluated_at,latched_at FROM paper_daily_risk WHERE day=? LIMIT 8",
                    (at.astimezone(TZ).date().isoformat(),)):
                risks[row["currency"]] = dict(row)
        candidates = {}
        if "scalping_candidates" in tables:
            for row in c.execute("""SELECT symbol,asset_class,market,currency,settlement,
                    evaluated_at,action,score,reason,points FROM scalping_candidates
                    WHERE julianday(evaluated_at)<=julianday(?)
                    AND julianday(evaluated_at)>=julianday(?) ORDER BY id DESC LIMIT 2000""",
                    (at.isoformat(), earliest_signal.isoformat())):
                # SQLite julianday is only a coarse, millisecond-scale
                # prefilter. Prove availability/freshness and timezone at the
                # exact cutoff before a later row can mask a valid earlier one.
                try:
                    evaluated_at = stamp(row["evaluated_at"])
                except (ValueError, TypeError, OverflowError):
                    continue
                if not earliest_signal <= evaluated_at <= at:
                    continue
                key = tuple(row[n] for n in ("symbol", "asset_class", "market", "currency", "settlement"))
                candidates.setdefault(key, dict(row))
        if _source_inode(path) != before:
            raise ValueError("PAPER_SELECTION_NATIVE_DATABASE_REPLACED")
    finally:
        c.close()
    # No SQLite read transaction remains open during the potentially large
    # in-memory telemetry projection (avoid unnecessarily pinning WAL pages).
    for engine, plan in report["engines"].items():
        for row in plan["telemetry"]:
            if row.get("entry_authority") is not False:
                raise ValueError("PAPER_SELECTION_TELEMETRY_AUTHORITY_INVALID")
            key = tuple(row["identity"])
            ready = row["pipeline"]["SIGNAL_READY"]
            signal = no_signal if compact_missing else dict(no_signal)
            if ready:
                native = candidates.get(key) if engine == "SCALPING" else None
                signal = {"status": "NO_VERIFICADO", "reason": "NATIVE_SIGNAL_UNAVAILABLE",
                          "score_is_probability": False, "entry_authority": False}
                if native:
                    signal.update(status="OBSERVED_NATIVE_SIGNAL", action=native["action"],
                        score=native["score"], reason=native["reason"],
                        evaluated_at=native["evaluated_at"], samples=native["points"],
                        provenance="cf_intraday_scalping.evaluate_candidate; unchanged native guards")
            row["native_signal"] = signal
            risk = no_risk if compact_missing else dict(no_risk)
            native_risk = risks.get(key[3])
            if native_risk and 0 <= (at - stamp(native_risk["evaluated_at"])).total_seconds() <= 120:
                risk = dict(risk)
                risk.update(status="OBSERVED_NATIVE_RISK", reason="FRESH_NATIVE_RISK_OBSERVED",
                            native_state=native_risk["state"],
                            evaluated_at=native_risk["evaluated_at"],
                            hard_stop_latched=bool(native_risk["latched_at"]))
            row.update(native_risk=risk,
                       factual_execution="NOT_CALLED")
            row["risk_result"] = risk["status"]
    if _source_inode(path) != before:
        raise ValueError("PAPER_SELECTION_NATIVE_DATABASE_REPLACED")
    return report

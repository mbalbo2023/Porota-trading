"""Read existing native PAPER signal and risk evidence without admission authority."""
from datetime import timedelta
from pathlib import Path
import sqlite3
import time

from co_market_sessions_hf6 import TZ
from rc6_dynamic_universe.common import stamp
from rc6_json_codec import FrozenJSONDict


def enrich_pipeline(database, report, *, as_of, compact_missing=False):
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
    c = sqlite3.connect(Path(database).resolve(strict=True).as_uri() + "?mode=ro",
                        uri=True, timeout=.005)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA query_only=ON")
        end = time.monotonic() + 1.0
        c.set_progress_handler(lambda: int(time.monotonic() > end), 1000)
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
        for engine, plan in report["engines"].items():
            for row in plan["telemetry"]:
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
                    risk.update(status="OBSERVED_NATIVE_RISK", native_state=native_risk["state"],
                                evaluated_at=native_risk["evaluated_at"],
                                hard_stop_latched=bool(native_risk["latched_at"]))
                row.update(native_risk=risk,
                           factual_execution="NOT_CALLED")
                row["risk_result"] = risk["status"]
                assert not row["entry_authority"]
        return report
    finally:
        c.close()

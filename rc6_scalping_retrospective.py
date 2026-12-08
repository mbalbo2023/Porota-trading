"""Read-only reconciliation of retained scalping evaluations and cycle receipts.

The recorded visible-lot fee comparison is a candidate screen. It supplies
neither a fill, a counterfactual price path, nor realized trading performance.
"""
from collections import Counter, defaultdict
from datetime import timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
import time

from bs_instrument_contracts import aware_datetime
from cg_paper_workspace import artifact_root, checked_path, database_path, identity_from_connection
from co_market_sessions_hf6 import TZ
from rc6_counterfactual_close import source_reader


SCHEMA = "rc6.scalping-retrospective.v1"
FILENAME = "scalping_retrospective_latest.json"
MAX_ROWS = 50000
MAX_SECONDS = 5
MAX_DETAIL = 5000
MAX_CELL = 32768
MAX_INPUT_BYTES = 32 * 1024 * 1024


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


def materialize(*, at, db_path=None, root=None):
    at = aware_datetime(at)
    source = database_path()
    if db_path is not None and Path(db_path).absolute() != source:
        raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_UNVERIFIED")
    before = source.stat()
    deadline = time.monotonic() + MAX_SECONDS
    counts, issues, days = Counter(), Counter(), defaultdict(Counter)
    comparisons = defaultdict(Counter)
    candidates, cycles = {}, []
    consumed = 0
    complete = True
    scanned = 0
    tables = set()
    with source_reader(source) as read:
        read.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        read.execute("BEGIN")
        dataset = identity_from_connection(read)["dataset_id"]
        guard = read.execute("SELECT mode,real_orders_sent FROM observer_state WHERE id=1").fetchone()
        if guard is None or tuple(guard) != ("PRODUCTION_PAPER", 0) or type(guard[1]) is not int:
            raise ValueError("SCALPING_RETROSPECTIVE_PAPER_STATE_UNVERIFIED")
        tables = {row[0] for row in read.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, cell, columns, order in (
                ("scalping_candidates", "economics_json", "id,evaluated_at,symbol,asset_class,market,currency,settlement,action,reason", "evaluated_at,id"),
                ("intraday_scalping_iol_cycles", "detail", "attempted_at,completed_at,evaluated_count", "attempted_at")):
            if table not in tables:
                issues["MISSING_" + table.upper()] += 1
                complete = False
                continue
            remaining = MAX_ROWS - scanned
            sql = (f"SELECT {columns},CASE WHEN length({cell})<=? THEN {cell} ELSE NULL END AS payload "
                   f"FROM {table} ORDER BY {order} LIMIT ?")
            for row in read.execute(sql, (MAX_CELL, remaining + 1)):
                if scanned >= MAX_ROWS or time.monotonic() > deadline:
                    issues["ROW_OR_TIME_BUDGET"] += 1
                    complete = False
                    break
                scanned += 1
                encoded = row["payload"]
                consumed += len(encoded.encode()) if isinstance(encoded, str) else 0
                if consumed > MAX_INPUT_BYTES:
                    issues["INPUT_BYTE_BUDGET"] += 1
                    complete = False
                    break
                try:
                    instant = aware_datetime(row["evaluated_at"] if table == "scalping_candidates" else row["attempted_at"])
                    completed = aware_datetime(row["completed_at"]) if table == "intraday_scalping_iol_cycles" else None
                    if instant > at or completed is not None and completed > at:
                        issues["FUTURE_ROWS_EXCLUDED"] += 1
                        continue
                    if completed is not None and completed < instant:
                        raise ValueError("SCALPING_CYCLE_CLOCK_INVALID")
                    day = instant.astimezone(TZ).date().isoformat()
                    counts["candidate_rows" if table == "scalping_candidates" else "cycle_rows"] += 1
                    daily = days[day]
                    if table == "scalping_candidates":
                        daily["candidate_rows"] += 1
                        key = _identity(row[name] for name in ("symbol", "asset_class", "market", "currency", "settlement"))
                        evaluated = _clock(instant)
                        item = {"id": row["id"], "identity": key, "evaluated_at": evaluated,
                                "day": day, "action": row["action"], "reason": row["reason"], "cycle_attempts": []}
                        try:
                            item["cost_comparison"] = _comparison(encoded, evaluated, key[3]) if encoded is not None else None
                        except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation):
                            item["cost_comparison"] = None
                            issues["COMPARISON_INVALID_OR_OVERSIZE"] += 1
                        comparison = item["cost_comparison"]
                        if comparison:
                            counts["comparable_candidate_rows"] += 1
                            daily["comparable_candidate_rows"] += 1
                            daily["rebate_changes_range_screen"] += int(comparison["rebate_changes_range_screen"])
                            comparison_counts = comparisons[(day, key[3])]
                            comparison_counts["comparable_candidates"] += 1
                            for flag in ("full_range_above_cost", "intraday_range_above_cost", "rebate_changes_range_screen"):
                                comparison_counts[flag] += int(comparison[flag])
                        else:
                            counts["candidate_comparison_unavailable"] += 1
                        candidates[(*key, evaluated)] = item
                    else:
                        daily["cycle_rows"] += 1
                        stored = row["evaluated_count"]
                        if type(stored) is not int or stored < 0:
                            raise ValueError("SCALPING_RECORDED_COUNT_INVALID")
                        counts["reported_cycle_evaluations"] += stored
                        daily["reported_cycle_evaluations"] += stored
                        detail = json.loads(encoded) if encoded is not None else {}
                        if not isinstance(detail, dict):
                            raise ValueError("SCALPING_CYCLE_DETAIL_INVALID")
                        cycle = {"attempted_at": _clock(instant), "completed_at": _clock(completed),
                            "day": day, "evaluated_count": stored, "evaluated_at": detail.get("evaluated_at"),
                            "incomplete": detail.get("incomplete"), "reason": detail.get("reason"),
                            "evaluated": detail.get("evaluated")}
                        if detail.get("evaluated_count", stored) != stored:
                            issues["CYCLE_TABLE_DETAIL_COUNT_MISMATCH"] += 1
                        if cycle["reason"] == "IOL_SCALPING_SAMPLE_READ_UNAVAILABLE":
                            issues["LEGACY_FAILURE_CYCLES_UNRESOLVED"] += 1
                            daily["legacy_failure_cycles_unresolved"] += 1
                        cycles.append(cycle)
                except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                    issues["INVALID_RECORDED_ROW"] += 1
            if (not complete and issues["ROW_OR_TIME_BUDGET"]) or consumed > MAX_INPUT_BYTES:
                break
    for cycle in cycles:
        if time.monotonic() > deadline:
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
        keys, evaluated = cycle["evaluated"], cycle["evaluated_at"]
        if not evaluated or not isinstance(keys, list):
            issues["CYCLE_EVALUATION_CLOCK_OR_KEYS_UNRECORDED"] += 1
            days[cycle["day"]]["cycle_evaluation_clock_or_keys_unrecorded"] += 1
            continue
        try:
            evaluated = _clock(evaluated)
            if aware_datetime(evaluated) > at or not cycle["attempted_at"] <= evaluated <= cycle["completed_at"]:
                raise ValueError("SCALPING_CYCLE_EVALUATION_CLOCK_INVALID")
            exact = {_identity(key) for key in keys}
            if len(exact) != len(keys) or len(exact) != cycle["evaluated_count"]:
                issues["CYCLE_COUNT_KEY_MISMATCH"] += 1
            for key in exact:
                item = candidates.get((*key, evaluated))
                if item is None:
                    issues["EXACT_CYCLE_CLAIM_WITHOUT_CANDIDATE"] += 1
                    days[cycle["day"]]["exact_cycle_claim_without_candidate"] += 1
                else:
                    item["cycle_attempts"].append(cycle["attempted_at"])
        except (ValueError, TypeError):
            issues["CYCLE_EXACT_JOIN_INVALID"] += 1
    for item in candidates.values():
        if time.monotonic() > deadline:
            raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
        linked = len(item["cycle_attempts"])
        key = "exactly_linked_candidates" if linked == 1 else "unlinked_candidate_rows" if not linked else "ambiguous_cycle_claims"
        counts[key] += 1
        days[item["day"]][key] += 1
    if (source.stat().st_dev, source.stat().st_ino) != (before.st_dev, before.st_ino):
        raise ValueError("SCALPING_RETROSPECTIVE_SOURCE_REPLACED")
    report = {"schema": SCHEMA, "known_at": _clock(at), "paper_dataset_id": dataset,
        "release_sha": os.getenv("POROTA_BUILD_SHA"), "state": "OBSERVED" if complete else "PARTIAL",
        "source": "RETAINED_NATIVE_PAPER_SQLITE", "real_orders_sent": guard[1],
        "counts": dict(counts), "issues": dict(issues), "days": {day: dict(days[day]) for day in sorted(days)},
        "cost_comparison_by_day_currency": [{"day": day, "currency": currency, **dict(comparisons[(day, currency)])}
                                             for day, currency in sorted(comparisons)],
        "coverage": {"all_retained_rows_scanned": complete, "scanned_rows": scanned, "maximum_rows": MAX_ROWS,
            "maximum_seconds": MAX_SECONDS, "cycle_join": "EXACT_FIVE_KEY_AND_EXPLICIT_EVALUATED_AT",
            "count_scope": "ALL_RETAINED_ROWS_AT_CUTOFF" if complete else "SCANNED_ROWS_LOWER_BOUND",
            "legacy_cycle_clocks": "UNRESOLVED", "candidate_fill_attribution": "NOT_ASSESSED",
            "unlinked_candidate_interpretation": "UNRESOLVED_LINKAGE_NOT_PROOF_OF_LOST_EVALUATIONS",
            "cycle_retention": "BOUNDED_BY_WORKER_RETENTION",
            "cost_model": "RECORDED_SAME_VISIBLE_LOT_COMPARISON_ONLY", "strategy_parameters_changed": False,
            "detail_truncated": len(candidates) > MAX_DETAIL or len(cycles) > MAX_DETAIL},
        "candidate_records": list(candidates.values())[:MAX_DETAIL], "cycle_records": cycles[:MAX_DETAIL]}
    target = checked_path((Path(root) if root is not None else artifact_root(source) / "reports") / FILENAME)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    encoded = json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if time.monotonic() > deadline:
        raise ValueError("SCALPING_RETROSPECTIVE_TIME_BUDGET")
    descriptor, temporary = tempfile.mkstemp(prefix=".scalping-retrospective-", dir=target.parent)
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return {"state": report["state"], "path": str(target), "sha256": sha256(encoded).hexdigest(),
            "counts": report["counts"], "coverage": report["coverage"], "issues": report["issues"]}

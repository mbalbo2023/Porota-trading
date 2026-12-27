"""Read-only evidence reports. Detailed output belongs in private/runtime artifacts."""
import hashlib
import json
import os
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .common import canonical, digest, stamp
from .metrics import decision_funnel, exit_latencies, trade_metrics
from .costs import realized_round_trip_cost
from .scanner import ScanBudget
from .segments import evidence_bytes, evidence_paths


REPORT_FILE_LIMIT_BYTES = 1024**2  # Market Watch's bounded JSON reader.


def evidence_report(path, *, event_limit=10000):
    if not 1 <= event_limit <= 10000:
        raise ValueError("BOUNDED_REPORT_REQUIRED")
    path = Path(path).resolve()
    segments = evidence_paths(path)
    total, rows, state = 0, [], None
    cycle_cursor = source_key = None
    segment_probes = {}
    probe_duplicates = 0
    # Every segment remains readable.  Newest capture events are selected first
    # from the newest shard; immutable original rows are never reimported.
    for shard in reversed(segments):
        with closing(sqlite3.connect(shard.as_uri()+"?mode=ro", uri=True, timeout=.005)) as c:
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA query_only=ON")
            c.execute("PRAGMA busy_timeout=5")
            c.execute("BEGIN")
            total += c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            remaining = event_limit-len(rows)
            if remaining:
                rows.extend(c.execute("SELECT * FROM events ORDER BY id DESC LIMIT ?",
                                      (remaining,)).fetchall())
            local_probes = [dict(r) for r in c.execute(
                "SELECT * FROM exit_probes ORDER BY at DESC LIMIT 1000")]
            for probe in local_probes:
                key = (probe["paper_id"], probe["stage"])
                if key in segment_probes:
                    probe_duplicates += 1
                # Walk newest->oldest: the original evidence of a repeated
                # stage wins, but both physical originals remain intact.
                segment_probes[key] = probe
            if state is None:
                state = c.execute("SELECT value_json FROM state WHERE key='last_capture'").fetchone()
                if state:
                    source_key = json.loads(state[0]).get("source_key")
                    cycle_cursor = c.execute(
                        "SELECT last_rowid FROM cursors WHERE source_key=? AND source_table=?",
                        (source_key, "universe_cycle_metrics")).fetchone()
            c.rollback()
    if evidence_paths(path) != segments:
        raise ValueError("EVIDENCE_SEGMENTS_CHANGED_DURING_REPORT")
    keys = [row["event_key"] for row in rows]
    if len(set(keys)) != len(keys):
        raise ValueError("EVIDENCE_CROSS_SEGMENT_DUPLICATE_EVENT_KEY")
    probes = sorted(segment_probes.values(), key=lambda p: stamp(p["at"]),
                    reverse=True)[:1000]
    snapshots, fills, latest = [], [], None
    # Reject stale cycles even for pre-fix archives, source changes and shard rotation.
    expected = digest([source_key, "universe_cycle_metrics", cycle_cursor[0]]) if cycle_cursor else None
    for row in reversed(rows):
        if hashlib.sha256(row["payload_json"].encode()).hexdigest() != row["payload_sha256"]:
            raise ValueError("EVIDENCE_HASH_MISMATCH")
        payload = json.loads(row["payload_json"])
        if row["source_table"] == "decision_evidence_snapshots":
            snapshots.append(json.loads(payload["payload_json"]))
        elif row["source_table"] == "paper_fills":
            fills.append(payload)
        elif row["source_table"] == "universe_cycle_metrics" and row["event_key"] == expected:
            if row["source_rowid"] == cycle_cursor[0] == payload.get("_rowid"):
                latest = payload
    funnel = decision_funnel(snapshots)
    by_position = defaultdict(list)
    for fill in fills:
        by_position[fill["paper_id"]].append(fill)
    trades, unverified = [], []
    for paper_id, legs in by_position.items():
        closed = [f for f in legs if f["side"] == "SELL_SIMULATED" and f.get("position_status") == "CLOSED"]
        if not closed:
            continue
        final = max(closed, key=lambda f: stamp(f["filled_at"]))
        features = json.loads(final.get("features_json") or "{}")
        p = {k: final.get(k) for k in ("paper_id", "symbol", "asset_class", "settlement", "currency", "market",
                                      "entry_price", "entry_cost", "exit_cost", "gross_pnl", "net_pnl", "close_reason", "closed_at")}
        p["quantity"] = final["position_quantity"]
        p["contract_cash_multiplier"] = features.get("contract_cash_multiplier", 1 if p["asset_class"] in {"ACCIONES", "CEDEARS", "ETFS"} else None)
        p["strategy_version"] = final.get("strategy_version", "NO_VERIFICADO")
        p["strategy_id"] = features.get("performance_lineage", {}).get("strategy_id", "NO_VERIFICADO")
        buys = [f for f in legs if f["side"] == "BUY_SIMULATED"]
        p["opened_at"] = min((f["filled_at"] for f in buys), default=None)
        try:
            if not p["opened_at"]:
                raise ValueError("BUY_FILL_NOT_CAPTURED")
            realized_round_trip_cost(p, legs)
        except ValueError as exc:
            unverified.append({"paper_id": paper_id, "status": "NO_VERIFICADO", "reason": str(exc)})
            continue
        trades.append(p)
    reconciled = {p["paper_id"]: p for p in trades}
    for row in funnel["lineage"]:
        paper_id = row.get("paper_id")
        legs = by_position.get(paper_id, [])
        buys = [f for f in legs if f["side"] == "BUY_SIMULATED"]
        sells = [f for f in legs if f["side"] == "SELL_SIMULATED"]
        row["entry_ledger_at"] = min((f["filled_at"] for f in buys), default=None)
        row["first_exit_fill_at"] = min((f["filled_at"] for f in sells), default=None)
        p = reconciled.get(paper_id)
        row["closed_at"] = p["closed_at"] if p else None
        row["realized_pnl"] = {k: p[k] for k in ("currency", "gross_pnl", "net_pnl")} if p else None
        row["exit_pnl_status"] = "LEDGER_RECONCILED" if p else "NO_VERIFICADO"
    cohorts = defaultdict(list)
    for p in trades:
        day = stamp(p["closed_at"]).astimezone(ZoneInfo("America/Argentina/Buenos_Aires"))
        for dimension, key in (("day", day.date().isoformat()), ("week", str(day.date().isocalendar()[:2])),
                               ("strategy", p["strategy_version"]), ("symbol", p["symbol"]), ("family", p["asset_class"]),
                               ("version", p["strategy_version"]), ("strategy_id", p["strategy_id"]),
                               ("entry_hour", str(stamp(p["opened_at"]).astimezone(ZoneInfo("America/Argentina/Buenos_Aires")).hour)), ("exit_reason", p["close_reason"])):
            cohorts[(dimension, key, p["currency"])].append(p)
    scanner = {"status": "NO_VERIFICADO"}
    scanner_source = {"cursor": cycle_cursor[0] if cycle_cursor else None, "rowid": None}
    if latest is None and cycle_cursor and cycle_cursor[0]:
        scanner["reason"] = "scanner_cursor_unrepresented"
    if latest is not None:
        scanner_source.update(rowid=latest["_rowid"], finished_at=latest.get("finished_at"),
                              projection=latest.get("scanner_projection"))
        text = latest.get("detail", "")
        offset = text.find("{") if isinstance(text, str) else -1
        if offset >= 0:
            try:
                budget = json.loads(text[offset:])
                if "paper_family_scan" in budget:
                    scan = budget["paper_family_scan"]
                    scanner_source["started_at"] = latest.get("started_at")
                    for field in ("source_sha", "source_tree"):
                        value = scan.get(field) if isinstance(scan, dict) else None
                        scanner_source[field] = (value if isinstance(value, str)
                                                 and re.fullmatch(r"[0-9a-f]{40}", value) else None)
                scanner = ScanBudget(int(budget["rotation_pool"]), int(budget["rotation_pool"]),
                                     int(budget["rotation_slots"]), float(budget["estimated_cycle_seconds"]),
                                     int(budget["required_samples"]), float(budget["window_minutes"])*60).report()
                scanner["scope"] = "ROTATION_ONLY"
                scanner["factual_scanner_authority"] = "LEGACY_NO_ACTIVE_PLAN"
                if budget.get("active_plan"):
                    if type(budget["feasible"]) is not bool or not all(
                            isinstance(budget["active_plan"][key], dict)
                            for key in ("active_budget", "full_catalog_budget")):
                        raise ValueError("INVALID_ACTIVE_PLAN")
                    scanner = {"status": "FEASIBLE" if budget["feasible"] else "INFEASIBLE",
                               "scope": "ACTIVE_BASKET_OPENING_GATE",
                               "active_budget": budget["active_plan"]["active_budget"],
                               "full_catalog_budget": budget["active_plan"]["full_catalog_budget"],
                               "catalog_effect": "NONE", "signal_ready": "NO_VERIFICADO",
                               "economically_actionable": "NO_VERIFICADO"}
            except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
                scanner = {"status": "NO_VERIFICADO", "reason": "scanner_budget_unparseable"}
    return {"schema": "rc6.performance-report.v1", "mode": "SHADOW", "decision_effect": "NONE",
            "real_order_routes": [], "generated_at": datetime.now(timezone.utc).isoformat(),
            "selection": {"captured_events": total, "selected_events": len(rows), "limit": event_limit,
                          "truncated": total > event_limit, "legacy_history_backfill": False,
                          "evidence_segments": len(segments),
                          "cross_segment_probe_duplicates": probe_duplicates},
            "last_capture": json.loads(state[0]) if state else None,
            "funnel": funnel, "scanner": scanner, "scanner_source": scanner_source,
            "exit_latency": exit_latencies(probes, fills),
            "economic_cohorts": [{"dimension": d, "key": key, "currency": cur, **trade_metrics(ts)}
                                 for (d, key, cur), ts in sorted(cohorts.items())],
            "unverified_positions": unverified, "economic_edge_validated": False,
            "forward_signal_evaluation": {"status": "NO_VERIFICADO",
                                          "reason": "requires exact decision clock and frozen out-of-sample labels"},
            "shadow_gate": {"status": "NO_VERIFICADO", "reason": "expected_move_not_calibrated"}}


def _scanner_publication_gap(source, publication):
    """Bind the IOL budget to the publishing release and Argentine session."""
    for field in ("source_sha", "source_tree"):
        if not source.get(field) or not publication.get(field):
            return "scanner_release_unverified"
        if source[field] != publication[field]:
            return "scanner_release_mismatch"
    try:
        started, finished = stamp(source["started_at"]), stamp(source["finished_at"])
        published = stamp(publication["observed_at"])
        if not started <= finished <= published:
            return "scanner_clock_invalid"
        zone = ZoneInfo("America/Argentina/Buenos_Aires")
        if started.astimezone(zone).date() != published.astimezone(zone).date():
            return "scanner_other_session"
    except (ValueError, TypeError, KeyError, OverflowError):
        return "scanner_clock_invalid"
    return None


def worker_report_bytes(path, cycle, *, segment_limit, disk_reserve):
    """Publish one compact current-segment summary. The CLI reads the archive."""
    shards = evidence_paths(path)
    report = evidence_report(shards[-1], event_limit=1000)
    sizes = [evidence_bytes(shard) for shard in shards]
    if evidence_paths(path) != shards:
        raise ValueError("EVIDENCE_SEGMENTS_CHANGED_DURING_REPORT")
    report["publication"] = {
        "scope": "ACTIVE_SEGMENT_SUMMARY", "status": "AVAILABLE",
        "observed_at": report["generated_at"],
    }
    for field, key in (("source_sha", "POROTA_BUILD_SHA"), ("source_tree", "POROTA_CANDIDATE_TREE_SHA")):
        value = os.getenv(key, "")
        report["publication"][field] = value if re.fullmatch(r"[0-9a-f]{40}", value) else None
    source = report["scanner_source"]
    # Every live worker supplies a poll window, even after restart on an old
    # projection. Standalone replays of pre-provenance budgets stay historical.
    if (report["scanner"]["status"] in {"FEASIBLE", "INFEASIBLE"}
            and ("source_sha" in source or "polls" in cycle)):
        gap = _scanner_publication_gap(source, report["publication"])
        if gap:
            source["recorded_status"] = report["scanner"]["status"]
            report["scanner"] = {"status": "NO_VERIFICADO", "reason": gap}
    report["capture"] = {"status": cycle["status"], "rows": cycle["rows"]}
    if "polls" in cycle:
        report["capture"]["polls"] = cycle["polls"]
    report["storage"] = {
        "segments": len(shards), "active_bytes": sizes[-1], "retained_bytes": sum(sizes),
        "segment_limit_bytes": segment_limit, "disk_reserve_bytes": disk_reserve,
    }
    report["funnel"].pop("lineage")
    report["economic_cohorts_count"] = len(report.pop("economic_cohorts"))
    report["unverified_positions_count"] = len(report.pop("unverified_positions"))
    payload = (canonical(report) + "\n").encode("utf-8")
    if len(payload) <= REPORT_FILE_LIMIT_BYTES:
        return payload

    # The reader can still surface the reason and disk receipt. Withhold the
    # report clock so a diagnostics file cannot certify fresh measurements.
    report["publication"].update(status="REPORT_BYTE_BUDGET_EXHAUSTED", attempted_bytes=len(payload))
    diagnostic = {key: report[key] for key in (
        "schema", "mode", "decision_effect", "real_order_routes", "publication", "capture", "storage",
        "economic_edge_validated",
    )}
    diagnostic["generated_at"] = None
    return (canonical(diagnostic) + "\n").encode("utf-8")

"""Bounded, observational evidence from the complete OPEN plans, before compaction."""
from collections import Counter
from datetime import datetime
from heapq import nlargest
import re
import shutil

from bs_instrument_contracts import FAMILIES, family_name
from rc6_dynamic_universe.common import digest
from rc6_dynamic_universe.routing import strategy_route
from .audit_spool import RESERVE
from .timing import POLL_SECONDS

# Two dashboard pages per plan retain concrete examples while the totals cover every row.
DETAIL_ROWS = 20
FIELDS = ("evaluated", "eligible", "tradeable", "hot", "warm", "exit_priority", "signal_evaluated", "signals")
SAMPLE_FIELDS = ("identity", "state", "strategy", "rank", "tradeability_score", "capacity_rejection",
                 "prospective_hot", "exit_priority", "rejection_reason", "strategy_source_at",
                 "last_useful_observation_at", "book_at", "selected_at", "promoted_at", "demoted_at", "warmup_progress")


def _sample(row):
    return {**{field: row[field] for field in SAMPLE_FIELDS if field in row}, "identity": list(row["identity"])}


def selection_measurements(report):
    """Count distinct full identities across plans without treating two strategies as two contracts."""
    identities = {}
    plans = {}
    for name, plan in report["engines"].items():
        telemetry = plan.get("telemetry")
        if not isinstance(telemetry, list):
            continue
        selected = {tuple(k) for k in plan.get("selected", ())}
        opened = {tuple(k) for k in plan.get("opened_priority", ())}
        reasons = Counter()
        examples, revisit, cadence = [], [], []
        excluded = rows_with_signal = 0
        for row in telemetry:
            key = tuple(row["identity"])
            if len(key) != 5:
                continue
            gates = row.get("pipeline") or {}
            native = row.get("signal_shadow") or {}
            signal_evaluated = native.get("status") == "OBSERVED_NATIVE_SIGNAL"
            flags = (True, gates.get("STRATEGY_ELIGIBLE") is True, gates.get("TRADEABLE") is True,
                     row.get("prospective_hot", row.get("state") == "HOT" and key not in opened),
                     row.get("state") == "WARM", key in opened, signal_evaluated,
                     signal_evaluated and native.get("action") in {"BUY", "BUY_CANDIDATE"})
            mask = identities.get(key, 0)
            for i, flag in enumerate(flags):
                if flag:
                    mask |= 1 << i
            identities[key] = mask
            rows_with_signal += int(gates.get("SIGNAL_READY") is True)
            codes = row.get("rejection_reason") or ()
            if codes:
                reasons.update(codes)
                excluded += 1
                if len(examples) < DETAIL_ROWS:
                    examples.append(_sample(row))
            if key in selected or key in opened:
                if type(row.get("achieved_revisit_seconds")) in (int, float):
                    revisit.append(row["achieved_revisit_seconds"])
                if type(row.get("revisit_seconds")) in (int, float):
                    cadence.append(row["revisit_seconds"])
        transitions = nlargest(5, (row for row in telemetry if row.get("promoted_at") or row.get("demoted_at")),
                               key=lambda row: max(row.get("promoted_at") or "", row.get("demoted_at") or ""))
        plans[name] = {"evaluated": len(telemetry), "retained": len(selected | opened),
                       "with_reasons": excluded, "reason_counts": dict(reasons),
                       "exclusion_examples": examples, "event_examples": [_sample(row) for row in transitions],
                       "signal_ready": rows_with_signal,
                       "revisit_planned_range": [min(cadence), max(cadence)] if cadence else None,
                       "revisit_measured_range": [min(revisit), max(revisit)] if revisit else None}
    missing_plans = sorted({"EQUITY_SPOT", "SCALPING"} - plans.keys())
    by_family = {family: dict.fromkeys(FIELDS, 0) for family in sorted(FAMILIES)}
    by_currency = {}
    for key, mask in identities.items():
        try:
            family = family_name(key[1])
        except ValueError:
            family = None
        fam = by_family.get(family)
        cur = by_currency.setdefault(key[3], dict.fromkeys(FIELDS, 0))
        for i, field in enumerate(FIELDS):
            if mask & (1 << i):
                if fam is not None:
                    fam[field] += 1
                cur[field] += 1
    families = []
    for family, counts in by_family.items():
        route = strategy_route(family)
        families.append({**{k: route.get(k) for k in ("family", "strategy", "engine", "lifecycle_owner",
                         "status", "strategy_status", "cadence_class", "cadence_seconds", "source_authority", "deep_analysis_eligibility")},
                         **(dict.fromkeys(FIELDS) if missing_plans else counts), "entry_authority": False, "as_of": report["as_of"]})
    return {"schema": "rc6.live-selection-measurements.v1", "as_of": report["as_of"], "plans": plans,
            "by_currency": by_currency, "families": families, "missing_plans": missing_plans,
            "scope": "EXACT_IDENTITIES_IN_PLANNER_INPUT", "entry_authority": False}


def retain_live_receipt(files, live, fingerprint, source_sha, tree):
    """Retain a week of bounded 15-minute buckets outside the primary writer quota."""
    from .persistence import EvidenceFiles, EvidencePayloadLimit

    byte_budget = min(4 * 1024**2, files.maximum_bytes // 7)
    if not byte_budget or shutil.disk_usage(files.root).free < RESERVE + byte_budget:
        raise ValueError("SHADOW_LIVE_RECEIPT_DISK_RESERVE")
    at = datetime.fromisoformat(live["as_of"].replace("Z", "+00:00"))
    quarter = at.hour * 4 + at.minute // 15
    time_bucket = at.replace(minute=(at.minute // 15) * 15, second=0, microsecond=0).isoformat()
    directory = f"live-receipts-{at.weekday()}"
    name = f"quarter-{quarter:02}.json.gz"
    measurements = live.get("selection_measurements") or {}
    plans = {}
    for engine, plan in live["engines"].items():
        telemetry = plan.get("telemetry", [])
        rows = sorted(telemetry, key=lambda row: not row.get("exit_priority"))
        counts = measurements.get("plans", {}).get(engine, {})
        kept = [_sample(row) for row in rows[:DETAIL_ROWS]]
        plans[engine] = {"selected_examples": kept, "retained_total": len(telemetry),
                         "evaluated": counts.get("evaluated"), "with_reasons": counts.get("with_reasons"),
                         "reason_counts": counts.get("reason_counts"), "exclusion_examples": counts.get("exclusion_examples"),
                         "capacity": {k: plan.get("capacity", {}).get(k) for k in
                                      ("status", "reason_codes", "generated_at", "expires_at", "safe_limit", "evidence_digest")}}
    item = {"as_of": live["as_of"], "selection_digest": fingerprint, "source_sha": source_sha, "source_tree": tree,
            "phase": live["phase"], "plans": plans, "by_currency": measurements.get("by_currency")}
    item["receipt_sha256"] = digest(item)
    # Each weekday owns at most 96 files plus its own lock. Filling a diagnostic
    # quota cannot prevent a checkpoint or the primary selector from publishing.
    with EvidenceFiles(files.root / directory, protected=files.protected, maximum_bytes=byte_budget,
                       payload_limit=2 * 1024**2) as archive:
        old = archive.read(name) or {}
        entries = old.get("entries", []) if old.get("bucket") == time_bucket else []
        if not any(row.get("receipt_sha256") == item["receipt_sha256"] for row in entries):
            entries = [*entries, item]
        entries = entries[-(900 // POLL_SECONDS + 2):]
        while entries:
            try:
                archive.write(name, {"schema": "rc6.live-selection-receipts.v1", "bucket": time_bucket,
                                     "entries": entries})
                break
            except EvidencePayloadLimit:
                if len(entries) == 1:
                    raise
                entries = entries[len(entries)//2:]
            except ValueError as error:
                if str(error) != "SHADOW_EVIDENCE_CAPACITY_REACHED":
                    raise
                # Keep the last published target intact. Only older slots of
                # this receipt journal may be evicted under its byte budget.
                older = [archive.path(path.name) for path in archive.root.iterdir() if path.name != name
                         and re.fullmatch(r"quarter-(?:[0-8][0-9]|9[0-5])\.json\.gz", path.name)]
                if not older:
                    raise
                min(older, key=lambda path: path.stat().st_mtime_ns).unlink()
    return {"directory": directory, "file": name, "sha256": item["receipt_sha256"], "as_of": live["as_of"]}

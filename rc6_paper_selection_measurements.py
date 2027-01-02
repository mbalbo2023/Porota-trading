"""Bounded PAPER receipt retention and factual selection measurement."""
from datetime import datetime
import re
import shutil

from rc6_dynamic_universe.common import digest
from rc6_dynamic_universe.selection_measurement_contract import (
    DETAIL_ROWS, FIELDS, SAMPLE_FIELDS, _sample, selection_measurements,
)
from rc6_paper_evidence_files import DISK_RESERVE as RESERVE
from rc6_observation_clock import POLL_SECONDS

def retain_live_receipt(files, live, fingerprint, source_sha, tree):
    """Retain a week of bounded 15-minute buckets outside the primary writer quota."""
    from rc6_paper_evidence_files import EvidenceFiles, EvidencePayloadLimit, EvidenceCapacityReached

    byte_budget = min(4 * 1024**2, files.maximum_bytes // 7)
    if not byte_budget or shutil.disk_usage(files.root).free < RESERVE + byte_budget:
        raise ValueError("PAPER_LIVE_RECEIPT_DISK_RESERVE")
    at = datetime.fromisoformat(live["as_of"].replace("Z", "+00:00"))
    quarter = at.hour * 4 + at.minute // 15
    time_bucket = at.replace(minute=(at.minute // 15) * 15, second=0, microsecond=0).isoformat()
    directory = f"live-receipts-{at.weekday()}"
    name = f"quarter-{quarter:02}.json.gz"
    measurements = live.get("selection_measurements") or {}
    plans = {}
    for engine, plan in live["engines"].items():
        telemetry = plan.get("telemetry", [])
        # Stable first-N partition: preserve exit examples before other
        # examples, with the same order within each group as sorted(...).
        # Keep inspecting every row (including malformed suffixes); do not
        # allocate a sorted copy of all telemetry for a bounded receipt.
        exits, others = [], []
        for row in telemetry:
            group = exits if row.get("exit_priority") else others
            if len(group) < DETAIL_ROWS:
                group.append(row)
        counts = measurements.get("plans", {}).get(engine, {})
        kept = [_sample(row) for row in (exits + others)[:DETAIL_ROWS]]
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
            except EvidenceCapacityReached:
                # Keep the last published target intact. Only older slots of
                # this receipt journal may be evicted under its byte budget.
                older = [archive.path(path.name) for path in archive.root.iterdir() if path.name != name
                         and re.fullmatch(r"quarter-(?:[0-8][0-9]|9[0-5])\.json\.gz", path.name)]
                if not older:
                    raise
                min(older, key=lambda path: path.stat().st_mtime_ns).unlink()
    return {"directory": directory, "file": name, "sha256": item["receipt_sha256"], "as_of": live["as_of"]}

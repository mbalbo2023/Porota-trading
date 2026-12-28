#!/usr/bin/env python3
"""Offline validation of archived PPI capacity reports; live acquisition retired.

The previous benchmark CLI is preserved in Git 9c763a93659d5dd8e11d33af1f7f40ca71ae5251.
The underlying measurement functions remain available to isolated synthetic QA.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rc6_dynamic_universe.promotion import POLICY_PATH, read_json, resolve_capacity_policy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, help="JSON array of explicit full PPI spot identities")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batches", help="Retired live-benchmark option")
    parser.add_argument("--endpoints", help="Retired live-benchmark option")
    parser.add_argument("--cycles", type=int, default=3)
    parser.add_argument("--cadence-seconds", type=float, default=60)
    parser.add_argument("--max-requests", type=int, default=2701)
    parser.add_argument("--max-runtime-seconds", type=float, default=1800)
    parser.add_argument("--capacity-policy", type=Path, default=POLICY_PATH)
    parser.add_argument("--recommendation-output", type=Path,
        help="Separate sanitized recommendation artifact; never approval or runtime config")
    parser.add_argument("--validate-report", type=Path,
        help="Offline review/config gate validation; no reader, credentials or provider")
    parser.add_argument("--validate-recommendation", type=Path)
    parser.add_argument("--validate-approval", type=Path)
    args = parser.parse_args(argv)
    # No live benchmark, even with a manual override, credentials or PPI
    # provider profile. Offline historical review is explicitly retained.
    if not args.validate_report:
        print("POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO", file=sys.stderr)
        return 2
    # The retained validator reads local JSON only. Never change process-wide
    # logging policy: callers may be serving PAPER/EXIT or other diagnostics.
    report = read_json(args.validate_report)
    recommendation = read_json(args.validate_recommendation) if args.validate_recommendation else None
    approval = read_json(args.validate_approval) if args.validate_approval else None
    review = resolve_capacity_policy(read_json(args.capacity_policy), recommendation, report, approval)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        os.chmod(args.output, 0o600)
        json.dump(review, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(json.dumps({"status": review["status"], "reason_codes": review["reason_codes"],
        "real_orders_sent": 0, "runtime_modified": False, "automatic_activation": False}, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, TypeError, KeyError):
        # No arbitrary exception/response string leaks into Actions logs.
        print("BENCHMARK_INPUT_OR_CONFIGURATION_INVALID", file=sys.stderr)
        raise SystemExit(2)

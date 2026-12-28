"""Bounded diagnostic for PAPER selector compute; never an execution gate."""
import json
import math
import os
from pathlib import Path
import re
import stat
import zlib

from co_market_sessions_hf6 import byma_paper_spot_phase
from rc6_dynamic_universe.common import digest, stamp
from rc6_paper_selection_reader import (DIRECTORY, SCHEMA, PUBLISHER, STATE,
    _read as read_selection_envelope, _reject_duplicate_fields, report_authority)

FILE = "operational-selector-timing.json"
TIMING_SCHEMA = "rc6.paper-operational-selector-timing.v1"
PROFILE_TIMING_SCHEMA = "rc6.paper-operational-selector-timing.v2"
LIMIT = 16384
FIELDS = {"schema", "source_sha", "source_tree", "selector_digest", "source_as_of",
          "phase", "observed_at", "worker_pid", "worker_started_at",
          "selector_wall_seconds", "selector_cpu_seconds", "poll_seconds"}
PROFILE_STAGES = frozenset(("state_and_inputs", "preopen", "planner_pipeline",
                          "receipt_and_checkpoint", "selection_publication", "selection_trace"))


def validated_phase_profile(profile, wall, cpu):
    """Bounded v2 diagnostic. Never read authority or raw SQLite/source data."""
    def number(value, maximum):
        return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum

    if (not isinstance(profile, dict) or set(profile) != {"stages", "sql", "trace_state"}
            or profile["trace_state"] not in ("NOT_ATTEMPTED", "RETURNED", "FAILED")
            or not isinstance(profile["stages"], dict) or set(profile["stages"]) != PROFILE_STAGES
            or not number(wall, 3600) or not number(cpu, 3600)):
        raise ValueError("PAPER_TIMING_PROFILE_UNVERIFIED")
    stages = profile["stages"]
    for row in stages.values():
        if (not isinstance(row, dict) or set(row) != {"wall_seconds", "cpu_seconds"}
                or not number(row["wall_seconds"], 3600) or not number(row["cpu_seconds"], 3600)):
            raise ValueError("PAPER_TIMING_PROFILE_UNVERIFIED")
    # Stages are rounded to milliseconds; outer totals also include journal
    # and context work, so equality is neither expected nor fabricated.
    if (sum(row["wall_seconds"] for row in stages.values()) > wall + .01
            or sum(row["cpu_seconds"] for row in stages.values()) > cpu + .01):
        raise ValueError("PAPER_TIMING_PROFILE_TOTAL_MISMATCH")
    sql = profile["sql"]
    if sql is not None:
        if (not isinstance(sql, dict) or set(sql) != {"elapsed_ms", "transform_ms", "stage_count"}
                or not number(sql["elapsed_ms"], 3_600_000) or not number(sql["transform_ms"], 3_600_000)
                or type(sql["stage_count"]) is not int or not 0 <= sql["stage_count"] <= 32
                or sql["elapsed_ms"] + sql["transform_ms"] > stages["state_and_inputs"]["wall_seconds"]*1000 + 10):
            raise ValueError("PAPER_TIMING_SQL_PROFILE_UNVERIFIED")
    return profile


def _unknown(reason):
    return {"state": "NO_VERIFICADO", "reason": reason}


def _timing(root):
    root = Path(root).absolute()
    if root.name != DIRECTORY or any(p.is_symlink() for p in root.parents):
        raise ValueError("PAPER_TIMING_DIRECTORY_INVALID")
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= LIMIT:
                raise ValueError("PAPER_TIMING_FILE_INVALID")
            raw = stream.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("PAPER_TIMING_FILE_INVALID")
        envelope = json.loads(raw, object_pairs_hook=_reject_duplicate_fields)
        if (not isinstance(envelope, dict) or set(envelope) != {"digest", "payload"}
                or not isinstance(envelope["payload"], dict) or digest(envelope["payload"]) != envelope["digest"]):
            raise ValueError("PAPER_TIMING_DIGEST_MISMATCH")
        return envelope["payload"]
    finally:
        os.close(directory)


def read_paper_selector_timing(root, *, as_of, selection, expected_source_identity, worker=None):
    """Current OPEN timing only on a verified exact cut; outside OPEN historical only.

    Worker supplied means current host process attestation required. An omitted
    worker means receipt-only evidence (e.g. dashboard), not physical process
    validation. No raw PID or digest is published in this projection.
    """
    try:
        now = stamp(as_of)
        phase = byma_paper_spot_phase(now)
        current = phase == "OPEN"
        if not isinstance(expected_source_identity, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_source_identity):
            return _unknown("PAPER_TIMING_DATASET_UNVERIFIED")
        if current and selection.get("state") != STATE:
            return _unknown("PAPER_TIMING_SELECTION_UNVERIFIED")
        receipt = _timing(root)
        source, tree = os.getenv("POROTA_BUILD_SHA", ""), os.getenv("POROTA_CANDIDATE_TREE_SHA", "")
        version = receipt.get("schema")
        allowed = FIELDS | {"phase_profile"} if version == PROFILE_TIMING_SCHEMA else FIELDS
        if (set(receipt) != allowed or version not in (TIMING_SCHEMA, PROFILE_TIMING_SCHEMA)
                or not re.fullmatch(r"[0-9a-f]{40}", source) or not re.fullmatch(r"[0-9a-f]{40}", tree)
                or receipt["source_sha"] != source or receipt["source_tree"] != tree):
            return _unknown("PAPER_TIMING_RELEASE_OR_SCHEMA_MISMATCH")
        if current:
            report = selection["report"]
            report_digest = selection["pointer"]["generation_id"]
        else:
            # Historical diagnostics join only to the currently retained PAPER
            # envelope, never to an operational report supplied with a fake
            # evaluation clock, a failed publication, or any historical artifact.
            envelope = read_selection_envelope(root)
            if (set(envelope) != {"schema", "publisher", "source_sha", "source_tree",
                                 "report", "sha256", "retained_receipt"}
                    or envelope["schema"] != SCHEMA or envelope["publisher"] != PUBLISHER
                    or envelope["source_sha"] != source or envelope["source_tree"] != tree):
                return _unknown("PAPER_TIMING_HISTORICAL_SELECTION_UNVERIFIED")
            report, report_digest = envelope["report"], envelope["sha256"]
        if (not report_authority(report) or report.get("status") != "PAPER_SELECTION_OBSERVED"
                or report.get("source_identity") != expected_source_identity
                or report_digest != receipt["selector_digest"] or digest(report) != report_digest
                or report.get("phase") not in ("OPEN", "PREOPEN", "CLOSED")
                or receipt["phase"] != report["phase"] or receipt["source_as_of"] != report["as_of"]):
            return _unknown("PAPER_TIMING_CUT_MISMATCH")
        started, cut, completed = (stamp(receipt[k]) for k in ("worker_started_at", "source_as_of", "observed_at"))
        if (not started <= cut <= completed <= now or byma_paper_spot_phase(cut) != receipt["phase"]
                or (current and (receipt["phase"] != "OPEN" or (now-cut).total_seconds() > 120))):
            return _unknown("PAPER_TIMING_CLOCK_UNVERIFIED")
        if (type(receipt["worker_pid"]) is not int or receipt["worker_pid"] <= 0
                or type(receipt["poll_seconds"]) is not int or receipt["poll_seconds"] != 30
                or any(type(receipt[k]) not in (int,float) or not math.isfinite(receipt[k])
                       or not 0 <= receipt[k] <= 3600 for k in ("selector_wall_seconds", "selector_cpu_seconds"))):
            return _unknown("PAPER_TIMING_MEASUREMENTS_UNVERIFIED")
        if current and worker is not None:
            if (worker.get("pid_alive") is not True or type(worker.get("pid")) is not int
                    or worker["pid"] != receipt["worker_pid"]
                    or abs((stamp(worker["started_at"])-started).total_seconds()) > 2
                    or stamp(worker["started_at"]) > cut):
                return _unknown("PAPER_TIMING_CURRENT_PROCESS_MISMATCH")
        bound = bool(current and worker is not None)
        result = {"state": ("OBSERVED_CURRENT_WORKER" if bound else "OBSERVED_RECEIPT") if current else "HISTORICAL_RECEIPT",
                "phase": receipt["phase"], "source_as_of": cut.isoformat(), "completed_at": completed.isoformat(),
                "selector_wall_seconds": receipt["selector_wall_seconds"],
                "selector_cpu_seconds": receipt["selector_cpu_seconds"], "poll_seconds": receipt["poll_seconds"],
                "current_process_bound": bound, "current_open_cut": current}
        if version == PROFILE_TIMING_SCHEMA:
            result["phase_profile"] = validated_phase_profile(receipt["phase_profile"],
                receipt["selector_wall_seconds"], receipt["selector_cpu_seconds"])
            result["phase_profile_state"] = "OBSERVED"
        else:
            result["phase_profile_state"] = "NO_VERIFICADO"
        return result
    except FileNotFoundError:
        return _unknown("PAPER_TIMING_NOT_PUBLISHED")
    except (OSError, ValueError, AttributeError, TypeError, KeyError, OverflowError, EOFError,
            RecursionError, zlib.error):
        return _unknown("PAPER_TIMING_UNVERIFIED")

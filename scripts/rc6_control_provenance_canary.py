"""Offline synthetic transport contract only: no client, issuer or CLI.

A future separately reviewed canary must acquire real observations and
approval independently. This module compares injected metadata and ZIP
bytes, never credentials, network calls, or release-control receipts.
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import stat
import zipfile
import zlib

from scripts import rc6_r163_trusted_postrun_byte_audit as rest

REPO = "mbalbo2023/Porota-trading"
WORKFLOW_PATH = ".github/workflows/rc6-control-provenance-canary-readonly.yml"
WORKFLOW_NAME = "RC6 synthetic control provenance canary (HOLD)"
PAYLOAD_SCHEMA = "rc6.synthetic-control-transport.v2"
FILENAME = "rc6-synthetic-control-transport.json"
NAMESPACE = "rc6-synthetic-control-transport"
JOB_IDS = ("synthetic-historical", "synthetic-current", "synthetic-issuer", "synthetic-consumer")
JOB_NAMES = ("Synthetic historical transport", "Synthetic current transport",
             "Synthetic receipt transport issuer", "Synthetic transport consumer HOLD")
STEPS = ("Require actual hosted namespace kernel canary", "Collect and seal actual synthetic namespace fixture",
         "Upload only immutable synthetic transport envelope", "Synthetic consumer HOLD placeholder")
MAX_ZIP = 16 * 1024
MAX_JSON = 2048
MAX_SNAPSHOT_BYTES = 128 * 1024
COMMITMENT_FIELDS = {"fixture_sha256", "issuer_receipt_sha256", "wire_sha256"}
EXPECTED_FIELDS = {"workflow_id", "main_sha", "run_id", "run_attempt", "consumer_job_id"} | COMMITMENT_FIELDS
OBS_FIELDS = {"workflow", "run", "attempt", "jobs", "listing", "artifact"}


class CanaryHold(ValueError):
    """Sanitized typed refusal, no payload or input details."""


def require(ok, reason):
    if not ok:
        raise CanaryHold("SYNTHETIC_CANARY_" + reason)


def positive(value):
    return type(value) is int and 0 < value < 2**63


def artifact_name(expected):
    return f"{NAMESPACE}-{expected['run_id']}-{expected['run_attempt']}"


def _validate_expected(expected):
    require(type(expected) is dict and set(expected) == EXPECTED_FIELDS
            and all(positive(expected[k]) for k in EXPECTED_FIELDS - {"main_sha"} - COMMITMENT_FIELDS)
            and all(type(expected[k]) is str and re.fullmatch("[0-9a-f]{64}", expected[k])
                    and expected[k] != "0" * 64 for k in COMMITMENT_FIELDS)
            and type(expected["main_sha"]) is str
            and re.fullmatch("[0-9a-f]{40}", expected["main_sha"])
            and expected["main_sha"] != "0" * 40, "IDENTITY")


def _rows(expected, observed):
    workflow = observed["workflow"]
    require(type(workflow) is dict and positive(workflow.get("id"))
            and workflow["id"] == expected["workflow_id"]
            and workflow.get("path") == WORKFLOW_PATH
            and workflow.get("name") == WORKFLOW_NAME and workflow.get("state") == "active",
            "WORKFLOW")
    for run in (observed["run"], observed["attempt"]):
        require(type(run) is dict and all(positive(run.get(k)) and run[k] == expected[v]
                for k, v in (("id", "run_id"), ("run_attempt", "run_attempt"),
                             ("workflow_id", "workflow_id")))
                and run.get("head_sha") == expected["main_sha"] and run.get("head_branch") == "main"
                and rest._workflow_path_exact(run.get("path"), WORKFLOW_PATH,
                                              branch="main", sha=expected["main_sha"])
                and run.get("name") == WORKFLOW_NAME and run.get("event") == "workflow_dispatch"
                and run.get("status") == "in_progress" and "conclusion" in run
                and run["conclusion"] is None and all(type(run.get(k)) is dict
                    and run[k].get("full_name") == REPO for k in ("repository", "head_repository")),
                "RUN")
    ts = lambda v: rest._utc_timestamp(v, "SYNTHETIC_CANARY_TIMESTAMP")
    previous = ts(observed["attempt"].get("run_started_at"))
    listing = observed["jobs"]
    require(type(listing) is dict and type(listing.get("total_count")) is int
            and listing["total_count"] == len(JOB_NAMES)
            and type(listing.get("jobs")) is list and len(listing["jobs"]) == len(JOB_NAMES),
            "JOB_SET")
    rows = listing["jobs"]
    require(all(type(row) is dict and positive(row.get("id"))
            and row.get("name") in JOB_NAMES and positive(row.get("run_id"))
            and row["run_id"] == expected["run_id"] and positive(row.get("run_attempt"))
            and row["run_attempt"] == expected["run_attempt"] and row.get("head_sha") == expected["main_sha"]
            for row in rows) and len({r["id"] for r in rows}) == len(JOB_NAMES)
            and len({r["name"] for r in rows}) == len(JOB_NAMES), "JOB_IDENTITY")
    by_name = {r["name"]: r for r in rows}
    window = None
    for i, name in enumerate(JOB_NAMES[:3]):
        row = by_name[name]
        start, stop = ts(row.get("started_at")), ts(row.get("completed_at"))
        require(row.get("status") == "completed" and row.get("conclusion") == "success"
                and previous < start < stop, "JOB_WINDOW")
        steps = row.get("steps")
        require(type(steps) is list and 1 <= len(steps) <= 100
                and all(type(s) is dict and positive(s.get("number")) and type(s.get("name")) is str
                    and s.get("status") == "completed" and s.get("conclusion") in ("success", "skipped")
                    for s in steps) and len({s["number"] for s in steps}) == len(steps),
                "STEPS")
        relevant = [s for s in steps if s["name"] == STEPS[i]]
        require(len(relevant) == 1 and relevant[0]["conclusion"] == "success", "STEP")
        previous = stop
        if i == 2:
            window = (start, stop)
    consumer = by_name[JOB_NAMES[3]]
    require(consumer["id"] == expected["consumer_job_id"]
            and consumer.get("status") == "in_progress"
            and "conclusion" in consumer and consumer["conclusion"] is None
            and "completed_at" in consumer and consumer["completed_at"] is None
            and previous < ts(consumer.get("started_at")), "CONSUMER")
    return window


def _payload(raw, size, digest, expected):
    require(type(raw) is bytes and 0 < len(raw) == size <= MAX_ZIP
            and hashlib.sha256(raw).hexdigest() == digest, "ZIP_DIGEST")
    with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
        members = archive.infolist()
        require(len(members) == 1, "ZIP_MEMBER")
        item = members[0]
        require(item.filename == FILENAME and not item.is_dir()
                and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                and not item.flag_bits & 1
                and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                and 0 < item.file_size <= MAX_JSON and 0 < item.compress_size <= MAX_ZIP
                and item.file_size <= rest.MAX_ZIP_EXPANSION_RATIO * item.compress_size, "ZIP_MEMBER")
        segments = rest._strict_zip32_envelope(raw, archive, members)
        if item.compress_type == zipfile.ZIP_DEFLATED:
            start, stop = segments[item.filename]
            rest._deflate_consumes_exact_zip_bytes(raw, start, stop, item.file_size)
        else:
            require(item.compress_size == item.file_size, "ZIP_STORED_STREAM")
        with archive.open(item) as member:
            data = member.read(MAX_JSON + 1)
        require(len(data) == item.file_size, "ZIP_SIZE")
    payload = rest.load_unique_json(data)
    wanted = {"schema": PAYLOAD_SCHEMA, "purpose": "SYNTHETIC_TRANSPORT_ONLY",
              "run_id": expected["run_id"], "run_attempt": expected["run_attempt"],
              "fixture_sha256": expected["fixture_sha256"],
              "issuer_receipt_sha256": expected["issuer_receipt_sha256"],
              "automatic_go": False}
    require(type(payload) is dict and set(payload) == set(wanted)
            and all(type(payload[k]) is type(v) and payload[k] == v for k, v in wanted.items()),
            "PAYLOAD")
    wire_digest = hashlib.sha256(data).hexdigest()
    require(wire_digest == expected["wire_sha256"], "ISSUER_WIRE_COMMITMENT")
    return wire_digest


def _snapshot_bytes(value):
    # No arbitrary Python objects, cycles, enormous/deep injected snapshots
    # or type-coercing comparisons (e.g. false == 0).
    budget = 4096
    def walk(node, depth=0):
        nonlocal budget
        budget -= 1
        require(depth <= 12 and budget >= 0, "SNAPSHOT_LIMIT")
        typ = type(node)
        if typ is dict:
            require(len(node) <= 100, "SNAPSHOT_LIMIT")
            for key, item in node.items():
                require(type(key) is str and len(key) <= 128, "SNAPSHOT_LIMIT")
                walk(item, depth + 1)
        elif typ is list:
            require(len(node) <= 100, "SNAPSHOT_LIMIT")
            for item in node:
                walk(item, depth + 1)
        elif typ is str:
            require(len(node) <= 2048, "SNAPSHOT_LIMIT")
        elif typ is int:
            require(-2**63 < node < 2**63, "SNAPSHOT_LIMIT")
        else:
            require(node is None or typ is bool, "SNAPSHOT_TYPE")
    walk(value)
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    require(len(raw) <= MAX_SNAPSHOT_BYTES, "SNAPSHOT_LIMIT")
    return raw


def verify_injected_transport(*, expected, observed, reobserved, raw_zip):
    """Pure synthetic metadata and exact ZIP framing comparison.

    These are untrusted injected snapshots, never authenticated REST evidence.
    Reuses existing ZIP and artifact identity code, with a disjoint payload.
    """
    try:
        _validate_expected(expected)
        require(type(observed) is dict and set(observed) == OBS_FIELDS
                and type(reobserved) is dict and set(reobserved) == OBS_FIELDS, "SNAPSHOT")
        initial, final = _snapshot_bytes(observed), _snapshot_bytes(reobserved)
        window = _rows(expected, observed)
        listing, artifact = observed["listing"], observed["artifact"]
        require(type(listing) is dict and type(listing.get("total_count")) is int
                and listing["total_count"] == 1 and positive(artifact.get("id")), "ARTIFACT_SET")
        aid, digest, size = rest._artifact_identity(listing, artifact, name=artifact_name(expected),
                        sha=expected["main_sha"], run_id=expected["run_id"], attempt_window=window)
        payload_digest = _payload(raw_zip, size, digest, expected)
        require(final == initial, "SNAPSHOT_RACE")
        return {"status": "SYNTHETIC_TRANSPORT_MATCH_ONLY", "trusted_provenance": "NO_VERIFICADO",
                "artifact_id": aid, "artifact_sha256": digest, "payload_sha256": payload_digest,
                "fixture_sha256": expected["fixture_sha256"],
                "issuer_receipt_sha256": expected["issuer_receipt_sha256"],
                "wire_sha256": expected["wire_sha256"],
                "artifact_admission": False, "runtime_authority": False, "release_authority": False,
                "physical_custody_certified": False, "automatic_go": False, "real_github_observed": False}
    except CanaryHold:
        raise
    except (rest.PostrunEvidenceRed, AttributeError, KeyError, TypeError, ValueError, OSError,
            RuntimeError, OverflowError, RecursionError, zipfile.BadZipFile, zlib.error):
        raise CanaryHold("SYNTHETIC_CANARY_METADATA_OR_BYTES_REJECTED") from None

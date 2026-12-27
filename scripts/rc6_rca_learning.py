"""A212: deterministic, non-authoritative RCA incident grouping for CI.

This is an *offline* analyzer of structured GitHub Actions failure evidence.
It never reads logs, contacts a provider or host, changes a workflow, or issues
an operational GO.  A matching fingerprint is evidence of recurrence, not
proof that two failures have the same root cause.

Input format: {"schema_version": 1, "events": [structured_event, ...]}.
No free-text messages, stack traces, account IDs, or runtime data are accepted.
The registry is a separately reviewed mapping from signatures to RCA, fix,
guard and regression test. Provenanced entries require a typed observation;
matching a symptom does not establish its original or current cause.
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from zoneinfo import ZoneInfo


SCHEMA_VERSION = 1
MAX_INCIDENT_BYTES = 2 * 1024 * 1024
MAX_REGISTRY_BYTES = 256 * 1024
MAX_EVENTS = 10_000
ART = ZoneInfo("America/Argentina/Buenos_Aires")
STATES = frozenset({"PROPUESTO", "DESARROLLADO", "COMMITTEADO",
                    "EN_GITHUB", "ARTEFACTO_VALIDADO", "DESPLEGADO",
                    "VALIDADO_RUNTIME", "NO_VERIFICADO", "BLOQUEADO"})
EVENT_FIELDS = frozenset({"component", "error_code", "contract_version",
                          "failure_phase", "family", "process_state",
                          "schema_identity", "run_id", "source_sha",
                          "timestamp_utc", "test_nodeid", "evidence_sha256", "receipt_provenance", "pytest_failure"})
REQUIRED_EVENT_FIELDS = frozenset({"component", "failure_phase", "run_id",
                                   "source_sha", "timestamp_utc"})
REGISTRY_FIELDS = frozenset({"fingerprint", "rca_id", "fix_commit_sha",
                             "guard_path", "test_path", "evidence_state"})
DIMENSION_FIELDS = frozenset({"component", "error_code", "contract_version", "failure_phase",
                              "family", "process_state", "schema_identity"})
TYPED_PROVENANCE_KEYS = frozenset({"schema", "job_id", "run_attempt", "source_tree", "image_id"})
RECEIPT_SCHEMAS = frozenset({"porota.rootless.deploy.v1", "porota.code-tests.v1"})
HISTORY_KEYS = frozenset({"schema", "run_id", "run_attempt", "job_id", "source_sha", "source_tree",
                          "image_id", "review_comment_id", "fix_pr", "successor_run_id"})
REGISTRY_ROOT = Path(__file__).resolve().parents[1]


class UnsafeRCAInput(ValueError):
    """Invalid or potentially sensitive evidence; never echo input values."""


def _reject() -> None:
    raise UnsafeRCAInput("RC6_RCA_INPUT_REJECTED")


def _checked(value: object, pattern: str, *, limit: int = 64) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        _reject()
    if re.fullmatch(pattern, value, flags=re.ASCII) is None:
        _reject()
    return value


def _hex(value: object, size: int) -> str:
    return _checked(value, rf"[0-9a-f]{{{size}}}", limit=size)


def _utc(value: object) -> tuple[str, str]:
    # Source and display chronology must both be explicit; no local host clock.
    if not isinstance(value, str) or len(value) > 40:
        _reject()
    try:
        source = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        _reject()
    if source.tzinfo is None or source.utcoffset() != timezone.utc.utcoffset(source):
        _reject()
    iso_utc = source.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return iso_utc, source.astimezone(ART).isoformat()


def _positive(value: object, ceiling: int = 10**17) -> int:
    if type(value) is not int or not 0 < value < ceiling:
        _reject()
    return value


def _receipt_provenance(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != TYPED_PROVENANCE_KEYS:
        _reject()
    schema = value["schema"]
    if not isinstance(schema, str) or schema not in RECEIPT_SCHEMAS:
        _reject()
    return {"schema": schema, "job_id": _positive(value["job_id"]),
            "run_attempt": _positive(value["run_attempt"], 10**6),
            "source_tree": _hex(value["source_tree"], 40),
            "image_id": _checked(value["image_id"], r"sha256:[0-9a-f]{64}", limit=71)}


PYTEST_SUBSET_SCOPES = frozenset({"ACTIVE", "ARCHIVE_FIXTURES", "ALL"})
PYTEST_PHASES = frozenset({"setup", "call", "teardown", "collect"})
PYTEST_BASE_PATTERN = r"tests/[A-Za-z0-9_./-]{1,220}\.py::test_[A-Za-z0-9_]{1,120}"
PYTEST_DETAIL_FIELDS = frozenset({"test_base", "exception_type", "phase",
                                  "source_file", "source_line", "origin_file", "origin_line",
                                  "cause_exception_type", "cause_origin_file", "cause_origin_line"})
PYTEST_SUBSET_FIELDS = frozenset({"scan_complete", "subset_index", "subset_scope",
                                  "completed_failed_subset", "failed_test_bases_truncated"})


def _relative_python_file(value: object, *, source=False, origin=False) -> str:
    path = _checked(value, r"[A-Za-z0-9_./-]{1,220}\.py", limit=224)
    if (path.startswith("/") or any(part in {"", ".", ".."} for part in path.split("/"))
            or source and not path.startswith("tests/")
            or origin and path.startswith("tests/")):
        _reject()
    return path


def _pytest_base(value: object) -> str:
    base = _checked(value, PYTEST_BASE_PATTERN, limit=360)
    _relative_python_file(base.split("::", 1)[0], source=True)
    return base


def _pytest_failure(value: object) -> dict:
    """Static typed source coordinates, not pytest nodeid params or traceback."""
    if (not isinstance(value, dict) or not PYTEST_SUBSET_FIELDS <= value.keys()
            or set(value) - (PYTEST_SUBSET_FIELDS | PYTEST_DETAIL_FIELDS)):
        _reject()
    if any(type(value[k]) is not bool for k in
           ("scan_complete", "completed_failed_subset", "failed_test_bases_truncated")):
        _reject()
    index = value["subset_index"]
    scope = value["subset_scope"]
    if type(index) is not int or not 0 <= index < 64 or not isinstance(scope, str) or scope not in PYTEST_SUBSET_SCOPES:
        _reject()
    if value["scan_complete"] and not value["completed_failed_subset"]:
        _reject()
    result = {k: value[k] for k in PYTEST_SUBSET_FIELDS}
    if "test_base" not in value:
        if set(value) & PYTEST_DETAIL_FIELDS:
            _reject()
        return result  # subset RED without typed source details
    if not value["completed_failed_subset"]:
        _reject()
    result["test_base"] = _pytest_base(value["test_base"])
    if "exception_type" not in value or "phase" not in value:
        if set(value) & (PYTEST_DETAIL_FIELDS - {"test_base"}):
            _reject()
        return result  # failed selected base, no exception/phase attestation
    result["exception_type"] = _checked(value["exception_type"], r"[A-Za-z_][A-Za-z0-9_]{0,79}", limit=80)
    if not isinstance(value["phase"], str) or value["phase"] not in PYTEST_PHASES:
        _reject()
    result["phase"] = value["phase"]
    if "cause_exception_type" in value:
        result["cause_exception_type"] = _checked(value["cause_exception_type"], r"[A-Za-z_][A-Za-z0-9_]{0,79}", limit=80)
    for prefix in ("source", "origin", "cause_origin"):
        filekey, linekey = prefix + "_file", prefix + "_line"
        if filekey in value or linekey in value:
            if (filekey not in value or linekey not in value
                    or prefix == "cause_origin" and "cause_exception_type" not in result):
                _reject()
            line = value[linekey]
            if type(line) is not int or not 1 <= line <= 10_000_000:
                _reject()
            result[filekey] = _relative_python_file(value[filekey],
                source=prefix == "source", origin=prefix == "origin")
            result[linekey] = line
    return result


def _event(event: object) -> tuple[dict, dict]:
    if not isinstance(event, dict) or not REQUIRED_EVENT_FIELDS <= event.keys():
        _reject()
    if set(event) - EVENT_FIELDS:
        _reject()  # Reject free-text "message", "token", "stack", etc.
    component = _checked(event["component"], r"[a-z][a-z0-9_-]{1,63}")
    phase = _checked(event["failure_phase"], r"[A-Z][A-Z0-9_]{1,63}")
    error_code = _checked(event.get("error_code", "UNKNOWN"),
                          r"[A-Z][A-Z0-9_]{1,63}")
    contract = _checked(event.get("contract_version", "UNSPECIFIED"),
                        r"[A-Za-z0-9_.-]{1,64}")
    family = _checked(event.get("family", "UNSPECIFIED"), r"[A-Z][A-Z0-9_]{1,63}")
    state = _checked(event.get("process_state", "UNSPECIFIED"),
                     r"[A-Z][A-Z0-9_]{1,63}")
    schema = _checked(event.get("schema_identity", "UNSPECIFIED"),
                      r"[A-Za-z0-9_.-]{1,64}")
    sha = _hex(event["source_sha"], 40)
    run_id = event["run_id"]
    if type(run_id) is not int or not 0 < run_id < 10**17:
        _reject()
    when_utc, when_art = _utc(event["timestamp_utc"])
    nodeid = event.get("test_nodeid")
    if nodeid is not None and (not isinstance(nodeid, str) or not nodeid
                               or len(nodeid) > 2048):
        _reject()
    digest = event.get("evidence_sha256")
    if digest is not None:
        digest = _hex(digest, 64)

    provenance = None
    if "receipt_provenance" in event:
        provenance = _receipt_provenance(event["receipt_provenance"])
        if digest is None:
            _reject()

    pytest_failure = None
    if "pytest_failure" in event:
        # These source-only records attest symptoms, not cause codes. Do not
        # let even a future registry turn a generic exception into a match.
        if (provenance is None or provenance["schema"] != "porota.code-tests.v1"
                or schema != "porota.code-tests.v1" or component != "predeploy_code_tests"
                or error_code != "UNKNOWN"):
            _reject()
        pytest_failure = _pytest_failure(event["pytest_failure"])
        if nodeid != pytest_failure.get("test_base"):
            _reject()

    # Preserve distinctions that change meaning (family, process state, schema).
    # Exclude SHA and test name so repeats across releases/tests are visible.
    dimensions = {"component": component, "error_code": error_code,
                  "contract_version": contract, "failure_phase": phase,
                  "family": family, "process_state": state,
                  "schema_identity": schema}
    payload = json.dumps({"v": SCHEMA_VERSION, **dimensions},
                         sort_keys=True, separators=(",", ":")).encode("ascii")
    fingerprint = "sha256:" + hashlib.sha256(payload).hexdigest()
    if nodeid is not None:
        try:
            nodeid_hash = hashlib.sha256(nodeid.encode("utf-8")).hexdigest()
        except UnicodeEncodeError:
            _reject()
    else:
        nodeid_hash = None
    observation = {"run_id": run_id, "source_sha": sha,
                   "timestamp_utc": when_utc, "timestamp_art": when_art,
                   "test_nodeid_sha256": nodeid_hash,
                   "evidence_sha256": digest}
    if provenance is not None:
        observation["receipt_provenance"] = provenance
    if pytest_failure is not None:
        observation["pytest_failure"] = pytest_failure
    return {"fingerprint": fingerprint, **dimensions}, observation


def _repo_path(value: object) -> str:
    path = _checked(value, r"[A-Za-z0-9_./-]{3,160}", limit=160)
    if path.startswith("/") or any(part in {".", "..", ""} for part in path.split("/")):
        _reject()
    # A registry is reviewed provenance, never an instruction to follow
    # symlinks into credentials or out-of-repository paths. Every component
    # must exist as a regular non-symlink path in this candidate's tree.
    parent = REGISTRY_ROOT
    for part in path.split("/"):
        parent = parent / part
        if parent.is_symlink():
            _reject()
    if not parent.is_file():
        _reject()
    return path


def _registry(data: object) -> dict[str, dict]:
    if not isinstance(data, dict) or set(data) != {"schema_version", "signatures"}:
        _reject()
    entries = data["signatures"]
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        _reject()
    if not isinstance(entries, list) or len(entries) > 1000:
        _reject()
    indexed = {}
    for raw in entries:
        if not isinstance(raw, dict) or set(raw) not in (REGISTRY_FIELDS, REGISTRY_FIELDS | {"dimensions", "provenance"}):
            _reject()
        signature = _checked(raw["fingerprint"], r"sha256:[0-9a-f]{64}", limit=71)
        if signature in indexed:
            _reject()
        value = {"rca_id": _checked(raw["rca_id"], r"RC6-[A-Z0-9_-]{2,64}"),
                 "fix_commit_sha": _hex(raw["fix_commit_sha"], 40),
                 "guard_path": _repo_path(raw["guard_path"]),
                 "test_path": _repo_path(raw["test_path"]),
                 "evidence_state": raw["evidence_state"]}
        if not isinstance(value["evidence_state"], str) or value["evidence_state"] not in STATES:
            _reject()
        if "provenance" in raw:
            history = raw["provenance"]
            dimensions = raw["dimensions"]
            if (not isinstance(history, dict) or set(history) != HISTORY_KEYS
                    or not isinstance(dimensions, dict) or set(dimensions) != DIMENSION_FIELDS):
                _reject()
            source = _receipt_provenance({key: history[key] for key in TYPED_PROVENANCE_KEYS})
            prior_sha = _hex(history["source_sha"], 40)
            prior_run = _positive(history["run_id"])
            successor = _positive(history["successor_run_id"])
            if prior_run >= successor or dimensions["error_code"] == "UNKNOWN":
                _reject()
            observed, _ = _event({**dimensions, "run_id": prior_run,
                                  "source_sha": prior_sha, "timestamp_utc": "2000-01-01T00:00:00Z"})
            if observed["fingerprint"] != signature or dimensions["schema_identity"] != source["schema"]:
                _reject()
            value["provenance"] = {**source, "run_id": prior_run, "source_sha": prior_sha,
                                   "review_comment_id": _positive(history["review_comment_id"]),
                                   "fix_pr": _positive(history["fix_pr"]),
                                   "successor_run_id": successor}
        indexed[signature] = value
    return indexed


def analyze(data: object, registry: object | None = None) -> dict:
    """Pure, deterministic RCA grouping; no operational decision authority."""
    if not isinstance(data, dict) or set(data) != {"schema_version", "events"}:
        _reject()
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
        _reject()
    if not isinstance(data["events"], list) or len(data["events"]) > MAX_EVENTS:
        _reject()
    known = _registry(registry if registry is not None else
                      {"schema_version": 1, "signatures": []})
    buckets: dict[str, dict] = {}
    for raw in data["events"]:
        signature, observation = _event(raw)
        fp = signature["fingerprint"]
        if fp not in buckets:
            buckets[fp] = {"signature": signature, "events": []}
        buckets[fp]["events"].append(observation)

    groups = []
    unique_reports = 0
    for fingerprint in sorted(buckets):
        record = buckets[fingerprint]
        observations = record["events"]
        seen = set()
        retained = []
        for item in observations:
            key = json.dumps(item, sort_keys=True, separators=(",", ":"))
            if key not in seen:
                seen.add(key)
                retained.append(item)
        retained.sort(key=lambda x: (x["timestamp_utc"], x["run_id"],
                                     x["source_sha"], x["test_nodeid_sha256"] or "",
                                     json.dumps(x, sort_keys=True)))
        unique_reports += len(retained)
        match = known.get(fingerprint) if record["signature"]["error_code"] != "UNKNOWN" else None
        # Historical typed signatures require the same receipt schema and
        # a bound job/run attempt, not merely a manually supplied symptom.
        if match and "provenance" in match and not all(
                item.get("receipt_provenance", {}).get("schema") == match["provenance"]["schema"]
                and item["evidence_sha256"] is not None for item in retained):
            match = None
        groups.append({"fingerprint": fingerprint,
                       "dimensions": {k: v for k, v in record["signature"].items()
                                      if k != "fingerprint"},
                       "reported_failures": len(observations),
                       "unique_reports": len(retained),
                       "different_runs": len({x["run_id"] for x in retained}),
                       "classification": "REGISTRY_MATCH_REVIEW_REQUIRED" if match else "UNKNOWN",
                       "recurrent_known_signature": bool(match),
                       "root_cause_confirmed_by_analyzer": False,
                       "registry_rca": match,
                       "observations": retained})

    return {"schema_version": SCHEMA_VERSION,
            "evidence_state": "NO_VERIFICADO",
            "analysis_mode": "READ_ONLY",
            "go_decision": "NO_AUTOMATIC_GO",
            "auto_merge": False, "auto_deploy": False, "auto_trade": False,
            "input_failures": len(data["events"]),
            "unique_reports": unique_reports,
            "distinct_signatures": len(groups),
            "confirmed_rca_count": 0,
            "groups": groups}


def _json_file(path: Path, max_bytes: int) -> object:
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > max_bytes:
            _reject()
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        _reject()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--registry", type=Path, default=Path(__file__).resolve().parents[1] /
                        "ops/policy/rc6-rca-signatures-v1.json")
    args = parser.parse_args(argv)
    temp_path = None
    try:
        result = analyze(_json_file(args.input, MAX_INCIDENT_BYTES),
                         _json_file(args.registry, MAX_REGISTRY_BYTES))
        target = args.output
        if target.is_symlink() or (target.exists() and not target.is_file()):
            _reject()
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=target.parent, prefix=".rc6-rca-",
                                         delete=False) as temp:
            temp_path = Path(temp.name)
            os.chmod(temp_path, 0o600)
            json.dump(result, temp, indent=2, sort_keys=True)
            temp.write("\n")
        os.replace(temp_path, target)
    except (UnsafeRCAInput, OSError, ValueError):
        print("RC6_RCA_ANALYSIS=RED|reason=INPUT_OR_OUTPUT_INVALID", file=sys.stderr)
        return 2
    finally:
        # Never strand a partially written local diagnostic, even if the
        # target directory fills up.  This path is created by tempfile only.
        if temp_path is not None:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
    print(f"RC6_RCA_ANALYSIS=GREEN|groups={result['distinct_signatures']}|"
          f"reports={result['unique_reports']}|automatic_go=NO")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

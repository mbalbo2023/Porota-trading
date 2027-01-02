"""Strict read-only V2 custody transport for the future sealed V3 admit/refresh.

A GitHub connector may reject a workflow-specific listing. Never replace it
with repository-wide recent results, a partial listing, or a fabricated one.
A reviewed GitHub-hosted Actions admission job with actions:read and
contents:read can use the existing pinned GitHubReadOnlyREST route instead.

This module is deliberately NON-ENTRYPOINT. It does not establish a V3 lease,
source or host authority, open a socket/SSH connection to the droplet, or
preserve host credentials. Its caller must independently verify the protected
workflow, source, actor, first-run/attempt and current lease. Even a matched
snapshot is only prerequisite custody, not physical runtime evidence.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re

from scripts import rc6_pre_repair_v3_predecessor as spent

PREFIX = "/repos/mbalbo2023/Porota-trading"
OLD_PATH = ".github/workflows/rc6-ancestor-pre-repair-proof-v2.yml"
OLD_FILE_SHA256 = "a791aa516a6148b5d23ee9033303bd15e1a26c2068837c53bc324564d3969398"
OLD_BLOB_SHA1 = "13edfb7b756a068ced9ee933e339a82c8e9cf68d"
OLD_FILE_SIZE = 5681
NEW_WORKFLOW = ".github/workflows/rc6-ancestor-boundary-metadata-v3.yml"
RUN_PATH = f"/actions/runs/{spent.RUN}"
LISTING_PATH = f"/actions/workflows/{spent.WORKFLOW}/runs?per_page=100"
WORKFLOW_PATH = f"/actions/workflows/{spent.WORKFLOW}"
CONTENT_PATH = f"/contents/{OLD_PATH}?ref={spent.SOURCE}"
ROUTES = {
    "commit": f"/commits/{spent.SOURCE}",
    "run_record": RUN_PATH,
    "attempt": RUN_PATH + "/attempts/1",
    "jobs_record": RUN_PATH + "/attempts/1/jobs?per_page=100",
    "artifacts": RUN_PATH + "/artifacts?per_page=100",
    "workflow_record": WORKFLOW_PATH,
    "workflow_listing": LISTING_PATH,
}
ENV = {
    "GITHUB_ACTIONS": "true",
    "RUNNER_ENVIRONMENT": "github-hosted",
    "GITHUB_REPOSITORY": "mbalbo2023/Porota-trading",
    "GITHUB_REPOSITORY_ID": "1338680554",
    "GITHUB_ACTOR": "mbalbo2023",
    "GITHUB_TRIGGERING_ACTOR": "mbalbo2023",
    "GITHUB_ACTOR_ID": "151845499",
    "GITHUB_REF": "refs/heads/main",
    "GITHUB_REF_PROTECTED": "true",
    "GITHUB_EVENT_NAME": "workflow_dispatch",
    "GITHUB_RUN_NUMBER": "1",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_WORKFLOW_REF": "mbalbo2023/Porota-trading/" + NEW_WORKFLOW + "@refs/heads/main",
}
HOST_ALIASES = frozenset({
    "DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS",
    "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION",
    "RC6_PRODUCTION_HOST", "RC6_PRODUCTION_USER", "RC6_PRODUCTION_SSH_KEY",
    "RC6_PRODUCTION_KNOWN_HOSTS", "RC6_PRODUCTION_EXPECTED_DO_ID",
    "RC6_PRODUCTION_EXPECTED_DO_REGION",
})
MAX_RECORD = 4 * 1024 * 1024
FALSE_FIELDS = (
    "automatic_go", "observation_authority", "dispatch_authority",
    "mutation_authority", "repair_authority", "release_authority",
    "runtime_authority", "root_authority", "rearm_authority",
)
HEX = re.compile(r"[0-9a-f]{64}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")


class Hold(ValueError):
    """Fixed categorical errors only; never expose token, API response or payload."""


def need(ok, why):
    if not ok:
        raise Hold("V3_CUSTODY_" + why)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _record(client, path):
    try:
        row = client.get_json(PREFIX + path)
        need(type(row) is dict, "REST_RECORD")
        raw = canonical(row)
        need(0 < len(raw) <= MAX_RECORD, "REST_BOUND")
        # Snapshot independent of a mutable mapping retained by a client.
        return json.loads(raw), hashlib.sha256(raw).hexdigest()
    except Hold:
        raise
    except Exception:
        raise Hold("V3_CUSTODY_REST_UNVERIFIED") from None


def _workflow_source(row):
    need(spent.fields(row, {"path": OLD_PATH, "name": OLD_PATH.rsplit("/", 1)[-1],
                            "type": "file", "encoding": "base64",
                            "sha": OLD_BLOB_SHA1, "size": OLD_FILE_SIZE}), "WORKFLOW_SOURCE")
    content = row.get("content")
    need(type(content) is str and 0 < len(content) < 20000 and "\r" not in content,
         "WORKFLOW_ENCODING")
    flat = content.replace("\n", "")
    try:
        raw = base64.b64decode(flat, validate=True)
    except (ValueError, binascii.Error):
        raise Hold("V3_CUSTODY_WORKFLOW_ENCODING") from None
    need(base64.b64encode(raw).decode("ascii") == flat and len(raw) == OLD_FILE_SIZE
         and hashlib.sha256(raw).hexdigest() == OLD_FILE_SHA256
         and hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()
             == OLD_BLOB_SHA1, "WORKFLOW_SOURCE")


def _snapshot(client):
    records, pins = {}, {}
    for key, route in ROUTES.items():
        records[key], pins[key] = _record(client, route)
    row, pins["workflow_source"] = _record(client, CONTENT_PATH)
    _workflow_source(row)
    try:
        raw = client.get_zip(spent.ARTIFACT)
    except Exception:
        raise Hold("V3_CUSTODY_ARCHIVE_UNVERIFIED") from None
    try:
        result = spent.verify(raw=raw, **records)
    except Exception:
        # No fallback to spent.available(), no fabricated listing.
        raise Hold("V3_CUSTODY_PREDECESSOR_UNVERIFIED") from None
    need(result["full_listing_verified"] is True, "FULL_LISTING_REQUIRED")
    return {
        "full_listing_sha256": pins["workflow_listing"],
        "workflow_file_sha256": OLD_FILE_SHA256,
        "records_sha256": hashlib.sha256(canonical(pins)).hexdigest(),
        "archive_sha256": hashlib.sha256(raw).hexdigest(),
    }


def authenticate_exact_predecessor(client):
    """Two full captures, every route including exact no-filter listing.

    Injected client is useful for fixtures, not independent source authority.
    Output must never be accepted as proof that the client is official.
    """
    first, second = _snapshot(client), _snapshot(client)
    need(first == second, "REST_DRIFT")
    return {
        "schema": "rc6.v3.ancestor-boundary-predecessor-custody.v1",
        "state": "V2_CUSTODY_MATCH_ONLY",
        "prior_run": spent.RUN,
        "prior_workflow": spent.WORKFLOW,
        "prior_artifact": spent.ARTIFACT,
        "prior_source": spent.SOURCE,
        "prior_tree": spent.TREE,
        **first,
        "physical_runtime": "NO_VERIFICADO",
        "current_binding": "NO_VERIFICADO",
        "rest_origin": "CALLER_MUST_AUTHENTICATE",
        "real_orders_sent": None,
        "paper_mode": None,
        "rerun_v2_allowed": False,
        **{k: False for k in FALSE_FIELDS},
    }


def receipt_digest(record):
    return hashlib.sha256(canonical(record)).hexdigest()


def require_runner_context(env, *, phase):
    """Defense-in-depth, not a substitute for independent sealed source/lease."""
    need(phase in ("admit", "refresh") and all(env.get(k) == v for k, v in ENV.items())
         and env.get("GITHUB_JOB") == ("admit" if phase == "admit" else "observe"),
         "CONTEXT")
    need(not any(env.get(k) for k in HOST_ALIASES), "EARLY_HOST_CREDENTIAL")
    source = env.get("GITHUB_SHA")
    run = env.get("GITHUB_RUN_ID")
    need(type(source) is str and SHA.fullmatch(source) and source not in (spent.SOURCE, "0"*40)
         and env.get("GITHUB_WORKFLOW_SHA") == source
         and type(run) is str and 0 < len(run) <= 19 and run.isascii() and run.isdecimal()
         and 0 < int(run) < 2**63 and str(int(run)) == run
         and int(run) not in (spent.RUN, 52871788852, 52863396957), "CURRENT_COORDINATES")


def authenticate_official_runner(*, phase, expected_admit_digest=None):
    """Call only *after* independent V3 guard/source/lease verification.

    The real client is built in-process with the short-lived runner token and
    fixed API routes. No raw data or token logging. Refresh repeats both captures
    and compares the exact admission digest before a later caller may consider
    a separately protected observe step; this never grants that step authority.
    """
    require_runner_context(os.environ, phase=phase)
    need((phase == "admit" and expected_admit_digest is None) or
         (phase == "refresh" and type(expected_admit_digest) is str and
          HEX.fullmatch(expected_admit_digest) and expected_admit_digest != "0"*64),
         "ADMIT_DIGEST")
    token = os.environ.get("GITHUB_TOKEN")
    need(type(token) is str and bool(token) and "\n" not in token and "\r" not in token,
         "TOKEN_MISSING")
    # Lazy import keeps offline fixtures independent of any network attempt.
    try:
        from scripts.rc6_r163_trusted_postrun_byte_audit import GitHubReadOnlyREST
        record = authenticate_exact_predecessor(GitHubReadOnlyREST(token))
    except Hold:
        raise
    except Exception:
        raise Hold("V3_CUSTODY_REST_UNVERIFIED") from None
    digest = receipt_digest(record)
    if phase == "refresh":
        need(digest == expected_admit_digest, "ADMIT_DRIFT")
    return record, digest

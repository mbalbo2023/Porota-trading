"""Pure proposed configured-main Promote V2 evidence comparison; never admit.

The caller must independently acquire protected-main Git/Actions metadata,
trusted topology and artifact pins; measure the downloaded archive in a
trusted process; and obtain release.json from those exact bytes with the
existing release byte verifier. This module does none of those operations.
It is intentionally not wired to the held release workflows or the v1
download path. Matching supplied observations never establishes authority.
"""
from __future__ import annotations

import hashlib
import re

from scripts import porota_release as release
from scripts import rc6_dual_suite_plan as topology
from scripts import rc6_r163_trusted_postrun_byte_audit as rest

SCHEMA = "rc6.configured-promote-evidence.v2"
TRUST_SCHEMA = "rc6.configured-promote-trust.v2"
UPLOAD_STEP = "Upload one validated artifact"
TRUST_FIELDS = frozenset({
    "schema", "topology", "promotion_main_sha", "promotion_main_tree_sha",
    "artifact_id", "artifact_digest", "artifact_size_bytes", "release_sha256",
})
MAX_RELEASE_JSON = 64 * 1024


class PromoteEvidenceHold(ValueError):
    pass


def _require(condition, reason):
    if not condition:
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_" + reason)


def _nonzero_hex(value, length):
    return (type(value) is str and re.fullmatch(r"[0-9a-f]{%d}" % length, value)
            is not None and any(ch != "0" for ch in value))


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _digest(value):
    return type(value) is str and value.startswith("sha256:") and _nonzero_hex(value[7:], 64)


def _trust(trust):
    _require(type(trust) is dict and set(trust) == TRUST_FIELDS
             and trust["schema"] == TRUST_SCHEMA and type(trust["topology"]) is dict
             and _nonzero_hex(trust["promotion_main_sha"], 40)
             and _nonzero_hex(trust["promotion_main_tree_sha"], 40)
             and _positive(trust["artifact_id"]) and _positive(trust["artifact_size_bytes"])
             and _digest(trust["artifact_digest"]) and _nonzero_hex(trust["release_sha256"], 64),
             "EXTERNAL_PIN_REQUIRED")


def _commit(row, sha, tree):
    _require(type(row) is dict and row.get("sha") == sha
             and type(row.get("tree")) is dict and row["tree"].get("sha") == tree,
             "COMMIT_TREE_MISMATCH")


def _main_lineage(expected, trust, main_ref, commits, comparison):
    dispatch = trust["topology"]
    promoted = trust["promotion_main_sha"]
    candidate = expected["candidate_sha"]
    tree = expected["candidate_tree_sha"]
    _require(trust["promotion_main_tree_sha"] == tree, "PROMOTION_TREE_CHANGED_AFTER_TEST")
    _require(type(main_ref) is dict and main_ref.get("ref") == "refs/heads/main"
             and type(main_ref.get("object")) is dict
             and main_ref["object"].get("type") == "commit"
             and main_ref["object"].get("sha") == promoted, "MAIN_REF_MISMATCH")
    _require(type(commits) is dict and set(commits) == {"dispatch", "candidate", "promotion"},
             "COMMIT_OBSERVATIONS_REQUIRED")
    _commit(commits["dispatch"], dispatch["main_sha"], dispatch["main_tree_sha"])
    _commit(commits["candidate"], candidate, tree)
    _commit(commits["promotion"], promoted, tree)
    # REST compare must be independently acquired for candidate...promoted.
    # An identical tree is insufficient if candidate is not an ancestor of
    # the final protected main. Distinct commits may have identical trees.
    _require(type(comparison) is dict and type(comparison.get("base_commit")) is dict
             and comparison["base_commit"].get("sha") == candidate
             and type(comparison.get("merge_base_commit")) is dict
             and comparison["merge_base_commit"].get("sha") == candidate
             and type(comparison.get("behind_by")) is int and comparison["behind_by"] == 0
             and type(comparison.get("ahead_by")) is int
             and ((promoted == candidate and comparison.get("status") == "identical"
                   and comparison["ahead_by"] == 0)
                  or (promoted != candidate and comparison.get("status") == "ahead"
                      and 0 < comparison["ahead_by"] < 2**63)),
             "CANDIDATE_ANCESTRY_MISMATCH")
    # The compare response also has to identify the *head*, not merely a
    # candidate that happens to be an ancestor of a different ref. Require a
    # complete bounded commit list; paginated/truncated comparisons HOLD.
    rows = comparison.get("commits")
    _require(type(rows) is list and len(rows) <= 250
             and type(comparison.get("total_commits")) is int
             and comparison["total_commits"] == comparison["ahead_by"] == len(rows)
             and all(type(row) is dict and _nonzero_hex(row.get("sha"), 40) for row in rows)
             and len({row["sha"] for row in rows}) == len(rows)
             and (not rows or rows[-1]["sha"] == promoted),
             "CANDIDATE_COMPARISON_HEAD_MISMATCH")


def _consumer(workflow_source, jobs, job_id):
    # The existing topology function already checks the exact reviewed bytes
    # and duplicate-free six-role DAG. Require the distinct release upload in
    # that source and in its successful observed consumer job, after verify.
    import yaml
    try:
        doc = yaml.safe_load(workflow_source)
    except yaml.YAMLError:
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_CONSUMER_WORKFLOW_UNVERIFIED") from None
    steps = doc["jobs"][topology.CONTROL_TOPOLOGY_V2_JOB_KEYS["CONSUMER"]]["steps"]
    names = [step.get("name") for step in steps]
    gate = topology.CONTROL_TOPOLOGY_V2_CONSUMER_STEP
    _require(names.count(gate) == names.count(UPLOAD_STEP) == 1
             and names.index(gate) < names.index(UPLOAD_STEP), "CONSUMER_WORKFLOW_UPLOAD")
    matching = [row for row in jobs["jobs"] if row["id"] == job_id]
    _require(len(matching) == 1, "CONSUMER_JOB_MISMATCH")
    consumer = matching[0]
    topology._v2_steps(consumer, (gate, UPLOAD_STEP))
    return consumer


def _artifact(expected, trust, listing, artifact, observation, consumer):
    name = "porota-predeploy-v2-" + expected["candidate_sha"]
    # Existing selector proves complete/unambiguous bounded listing. Unlike
    # the small control receipt, a release ZIP may legitimately exceed 64 MiB;
    # no ZIP allocation or extraction takes place in this pure function.
    listed = rest._select_attempt_artifact(listing, name)
    fields = ("id", "name", "expired", "size_in_bytes", "digest", "workflow_run",
              "created_at", "updated_at")
    _require(type(artifact) is dict and all(key in artifact and key in listed
                 and type(artifact[key]) is type(listed[key])
                 and artifact[key] == listed[key] for key in fields),
             "ARTIFACT_LIST_DETAIL_MISMATCH")
    _require(type(artifact["id"]) is int and artifact["id"] == trust["artifact_id"]
             and artifact["name"] == name and artifact["expired"] is False
             and type(artifact["size_in_bytes"]) is int
             and artifact["size_in_bytes"] == trust["artifact_size_bytes"]
             and artifact["digest"] == trust["artifact_digest"],
             "ARTIFACT_PIN_MISMATCH")
    # A workflow_dispatch artifact belongs to its dispatch main commit, not
    # the candidate checkout supplied as a workflow input.
    for link in (artifact["workflow_run"], listed["workflow_run"]):
        _require(type(link) is dict and type(link.get("id")) is int
                 and link["id"] == expected["run_id"]
                 and link.get("head_sha") == trust["topology"]["main_sha"],
                 "ARTIFACT_DISPATCH_IDENTITY")
    stamp = lambda value: rest._utc_timestamp(value, "CONFIGURED_PROMOTE_ARTIFACT_TIME")
    _require(stamp(consumer["started_at"]) < stamp(artifact["created_at"])
             <= stamp(artifact["updated_at"]) <= stamp(consumer["completed_at"]),
             "ARTIFACT_CONSUMER_WINDOW")
    _require(type(observation) is dict and set(observation) == {"size_in_bytes", "digest"}
             and type(observation["size_in_bytes"]) is int
             and observation["size_in_bytes"] == artifact["size_in_bytes"]
             and observation["digest"] == artifact["digest"], "ARCHIVE_OBSERVATION_MISMATCH")


def _release_manifest(raw, expected, trust):
    _require(type(raw) is bytes and 0 < len(raw) <= MAX_RELEASE_JSON
             and hashlib.sha256(raw).hexdigest() == trust["release_sha256"],
             "RELEASE_MANIFEST_PIN")
    doc = rest.load_unique_json(raw)
    _require(type(doc) is dict and set(doc) == release.FIELDS
             and doc["schema"] == "porota.release.v1"
             and doc["source_sha"] == expected["candidate_sha"]
             and doc["source_tree"] == expected["candidate_tree_sha"]
             and type(doc["build_run_id"]) is int and doc["build_run_id"] == expected["run_id"]
             and type(doc["build_run_attempt"]) is int and doc["build_run_attempt"] == expected["run_attempt"]
             and _digest(doc["image_id"]) and _positive(doc["image_size_bytes"]),
             "RELEASE_MANIFEST_IDENTITY")
    _require(doc["operating_mode"] == "PRODUCTION_PAPER" and doc["execution_mode"] == "SIMULATION"
             and type(doc["real_orders_sent_required"]) is int and doc["real_orders_sent_required"] == 0
             and doc["real_order_capability"] == "BLOCKED", "PAPER_POLICY")
    _require(type(doc["members"]) is dict and set(doc["members"]) == release.MEMBERS
             and all(type(item) is dict and set(item) == {"sha256", "bytes"}
                     and _nonzero_hex(item["sha256"], 64) and _positive(item["bytes"])
                     for item in doc["members"].values()), "RELEASE_MEMBER_METADATA")
    return doc


def verify_configured_promote_evidence(*, expected, trust, plan, workflow_source, run, attempt,
                                       jobs, main_ref, commits, comparison, artifact_listing,
                                       artifact, archive_observation, release_json):
    """Compare external pins and supplied observations for a held proposal.

    `comparison` is the caller's independently acquired Git REST compare of
    candidate SHA to promotion main SHA; `commits` are exact Git commit rows
    for dispatch/candidate/promotion. `archive_observation` records the
    independently calculated archive digest/size; `release_json` is the raw
    manifest from that archive. This cannot authenticate observation origin,
    establish protection, or verify actual archive members or custody.
    """
    try:
        _trust(trust)
        observed = topology.verify_same_run_topology_v2(
            plan=plan, expected=expected, trust=trust["topology"], workflow_source=workflow_source,
            run=run, attempt=attempt, jobs=jobs, observation_phase="POST_CONSUMER")
        _main_lineage(expected, trust, main_ref, commits, comparison)
        consumer = _consumer(workflow_source, jobs, observed["role_job_ids"]["CONSUMER"])
        _artifact(expected, trust, artifact_listing, artifact, archive_observation, consumer)
        doc = _release_manifest(release_json, expected, trust)
        return {"schema": SCHEMA, "status": "CONFIGURED_PROMOTE_EVIDENCE_MATCH_ONLY",
                "dispatch_main_sha": trust["topology"]["main_sha"],
                "candidate_sha": expected["candidate_sha"],
                "source_tree": expected["candidate_tree_sha"],
                "promotion_main_sha": trust["promotion_main_sha"],
                "run_id": expected["run_id"], "run_attempt": expected["run_attempt"],
                "role_job_ids": observed["role_job_ids"], "artifact_id": trust["artifact_id"],
                "artifact_digest": trust["artifact_digest"], "image_id": doc["image_id"],
                "release_sha256": trust["release_sha256"], "trusted_provenance": "NO_VERIFICADO",
                "archive_bytes_verified": False, "same_run_artifact_verified": False,
                "physical_custody_certified": False, "artifact_admission": False,
                "release_authority": False, "application_exclusions_activated": False,
                "runtime_authority": False, "runtime_verified": False, "automatic_go": False}
    except PromoteEvidenceHold:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_OBSERVATION_REJECTED") from None

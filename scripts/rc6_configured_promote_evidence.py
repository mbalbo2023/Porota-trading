"""Proposed configured-main Promote V2 acquisition/comparison; never admit.

The caller must independently acquire protected-main Git/Actions metadata,
trusted topology and artifact pins; measure the downloaded archive in a
trusted process; and obtain release.json from those exact bytes with the
existing release byte verifier. The pure comparison does none of those
operations; an additive held wrapper can now verify a private local snapshot
of downloaded bytes. An additive HOLD-only REST acquisition can observe independently pinned metadata and
stream the release ZIP once. A separate held adapter can retain the exact verified
ZIP in private offhost staging; no receipt grants authority or future custody.
None acquires or authenticates external trust pins.
It is intentionally not wired to the held release workflows or the v1 download
path. Matching supplied observations never establishes authority.
"""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import tempfile
import zipfile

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


def _artifact_metadata(expected, trust, listing, artifact, consumer):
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


def _archive_observation(artifact, observation):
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
        _artifact_metadata(expected, trust, artifact_listing, artifact, consumer)
        _archive_observation(artifact, archive_observation)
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


def _snapshot_archive(source, snapshot, trust):
    """Copy exact externally pinned bytes into exclusively owned temporary storage."""
    try:
        # O_NONBLOCK avoids a hostile FIFO hanging before the regular-file test;
        # do not fall back to a path-following open if these guards are absent.
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except (OSError, TypeError, AttributeError):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_ARCHIVE_SOURCE") from None
    with os.fdopen(fd, "rb") as reader:
        observed = os.fstat(reader.fileno())
        _require(stat.S_ISREG(observed.st_mode) and observed.st_nlink == 1,
                 "ARCHIVE_SOURCE")
        expected_size = trust["artifact_size_bytes"]
        _require(observed.st_size == expected_size, "ARCHIVE_SIZE")
        digest = hashlib.sha256()
        remaining = expected_size
        while remaining:
            block = reader.read(min(remaining, 1024 * 1024))
            _require(bool(block), "ARCHIVE_SIZE")
            _require(snapshot.write(block) == len(block), "ARCHIVE_SIZE")
            digest.update(block)
            remaining -= len(block)
        _require(not reader.read(1), "ARCHIVE_SIZE")
    observed_digest = "sha256:" + digest.hexdigest()
    _require(observed_digest == trust["artifact_digest"], "ARCHIVE_DIGEST")
    snapshot.flush()
    snapshot.seek(0)
    return {"size_in_bytes": expected_size, "digest": observed_digest}


def _measure_download(snapshot, trust):
    """Independently measure the same private streamed file, never client claims."""
    snapshot.flush()
    _require(os.fstat(snapshot.fileno()).st_size == trust["artifact_size_bytes"], "ARCHIVE_SIZE")
    snapshot.seek(0)
    digest = hashlib.file_digest(snapshot, "sha256").hexdigest()
    _require("sha256:" + digest == trust["artifact_digest"], "ARCHIVE_DIGEST")
    snapshot.seek(0)
    return {"size_in_bytes": trust["artifact_size_bytes"], "digest": "sha256:" + digest}


def _inspect_archive_manifest(zipped, expected, trust, max_extracted_bytes):
    """Bound extraction using the independently pinned exact manifest bytes."""
    entries = zipped.infolist()
    _require(len(entries) == len(release.MEMBERS) + 1
             and {entry.filename for entry in entries} == release.MEMBERS | {"release.json"},
             "ARCHIVE_MEMBER_SET")
    for entry in entries:
        mode = entry.external_attr >> 16
        _require(entry.orig_filename == entry.filename and not entry.is_dir()
                 and stat.S_IFMT(mode) in {0, stat.S_IFREG}, "ARCHIVE_MEMBER_TYPE")
    by_name = {entry.filename: entry for entry in entries}
    manifest_entry = by_name["release.json"]
    _require(0 < manifest_entry.file_size <= MAX_RELEASE_JSON, "ARCHIVE_MANIFEST_SIZE")
    with zipped.open(manifest_entry) as source:
        raw = source.read(MAX_RELEASE_JSON + 1)
    _require(len(raw) == manifest_entry.file_size, "ARCHIVE_MANIFEST_SIZE")
    manifest = _release_manifest(raw, expected, trust)
    total = len(raw)
    for name, row in manifest["members"].items():
        _require(by_name[name].file_size == row["bytes"], "ARCHIVE_MEMBER_SIZE")
        total += row["bytes"]
    _require(total <= max_extracted_bytes, "ARCHIVE_EXTRACTION_BUDGET")
    return raw


def _extract_snapshot(zipped, destination):
    """Extract only the already inspected, fixed regular members of this ZIP."""
    destination.mkdir(mode=0o700)
    for entry in zipped.infolist():
        with zipped.open(entry) as source, (destination / entry.filename).open("xb") as target:
            remaining = entry.file_size
            while remaining:
                chunk = source.read(min(remaining, 1024 * 1024))
                _require(bool(chunk) and len(chunk) <= remaining, "ARCHIVE_MEMBER_VERIFICATION")
                _require(target.write(chunk) == len(chunk), "ARCHIVE_MEMBER_VERIFICATION")
                remaining -= len(chunk)
            _require(not source.read(1), "ARCHIVE_MEMBER_VERIFICATION")


def _verify_snapshot(snapshot, destination, repository, max_extracted_bytes,
                     observation, expected, trust, inputs):
    """Open one private, already measured ZIP once; compare, extract and verify."""
    with zipfile.ZipFile(snapshot) as zipped:
        raw = _inspect_archive_manifest(zipped, expected, trust, max_extracted_bytes)
        # Metadata/lineage/manifest pins must agree before extracting large members.
        result = verify_configured_promote_evidence(expected=expected, trust=trust,
                    archive_observation=observation, release_json=raw, **inputs)
        try:
            _extract_snapshot(zipped, destination)
            _require((destination / "release.json").read_bytes() == raw, "ARCHIVE_MANIFEST_CHANGED")
            release.verify_release(destination, expected_sha=expected["candidate_sha"],
                expected_tree=expected["candidate_tree_sha"], expected_image_id=result["image_id"],
                repository=repository)
        except PromoteEvidenceHold:
            raise
        except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError,
                zipfile.BadZipFile, RuntimeError, KeyError, TypeError, OverflowError, EOFError):
            raise PromoteEvidenceHold("CONFIGURED_PROMOTE_ARCHIVE_MEMBER_VERIFICATION") from None
    # No authority, independent same-run control receipt nor physical custody.
    return {**result, "status": "CONFIGURED_PROMOTE_ARCHIVE_BYTES_MATCH_ONLY",
            "archive_bytes_verified": True}


def _archive_repository(repository, max_extracted_bytes):
    _require(_positive(max_extracted_bytes), "ARCHIVE_EXTRACTION_BUDGET")
    _require(repository is not None, "REPOSITORY_REQUIRED")
    repository = Path(repository)
    _require(repository.is_dir() and not repository.is_symlink(), "REPOSITORY_REQUIRED")
    return repository


def verify_configured_promote_archive(*, archive_path, repository, max_extracted_bytes,
                                      expected, trust, plan, workflow_source, run, attempt,
                                      jobs, main_ref, commits, comparison, artifact_listing, artifact):
    """Verify actual downloaded ZIP+release bytes against external V2 pins under HOLD.

    The existing local-file adapter copies exact externally pinned source bytes
    once into an anonymous private snapshot. The same open ZIP is inspected,
    extracted and verified. All temporary files are removed. No source/runtime
    extraction, image load, external authority or host operation.
    """
    try:
        _trust(trust)
        repository = _archive_repository(repository, max_extracted_bytes)
        inputs = dict(plan=plan, workflow_source=workflow_source, run=run, attempt=attempt,
                      jobs=jobs, main_ref=main_ref, commits=commits, comparison=comparison,
                      artifact_listing=artifact_listing, artifact=artifact)
        with tempfile.TemporaryDirectory(prefix="rc6-configured-promote-verify-") as tmp:
            root = Path(tmp)
            with tempfile.TemporaryFile(dir=root, mode="w+b") as snapshot:
                observation = _snapshot_archive(archive_path, snapshot, trust)
                return _verify_snapshot(snapshot, root / "release", repository, max_extracted_bytes,
                                        observation, expected, trust, inputs)
    except PromoteEvidenceHold:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError,
            RecursionError, RuntimeError, EOFError, zipfile.BadZipFile, zipfile.LargeZipFile):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_ARCHIVE_OBSERVATION_REJECTED") from None


def _acquisition_paths(expected, trust, plan):
    """Validate external identity before constructing any authenticated REST path."""
    pins = trust["topology"]
    common = {"main_sha", "main_tree_sha", "workflow_id", "workflow_blob_sha",
              "workflow_sha256", "plan_sha256"}
    _require(type(pins) is dict and set(pins) == common | {"schema", "identity", "role_job_ids"}
             and pins["schema"] == topology.CONTROL_TOPOLOGY_V2_TRUST_SCHEMA
             and type(expected) is dict and pins["identity"] == expected
             and type(pins["role_job_ids"]) is dict
             and set(pins["role_job_ids"]) == set(topology.CONTROL_TOPOLOGY_V2_NAMES)
             and all(_positive(value) for value in pins["role_job_ids"].values())
             and len(set(pins["role_job_ids"].values())) == len(pins["role_job_ids"]),
             "EXTERNAL_TOPOLOGY_PIN_REQUIRED")
    topology._same_run_expected(plan, expected, {**{key: pins[key] for key in common},
                                "consumer_job_id": pins["role_job_ids"]["CONSUMER"]})
    _require(expected["run_attempt"] == 1 and _positive(expected["run_id"])
             and _positive(pins["workflow_id"]), "EXTERNAL_TOPOLOGY_PIN_REQUIRED")
    prefix = "/repos/" + rest.REPOSITORY
    candidate, dispatch, promoted = expected["candidate_sha"], pins["main_sha"], trust["promotion_main_sha"]
    run_path = f"{prefix}/actions/runs/{expected['run_id']}"
    attempt_path = f"{run_path}/attempts/{expected['run_attempt']}"
    return {"main": prefix + "/git/ref/heads/main",
            "dispatch_commit": f"{prefix}/git/commits/{dispatch}",
            "candidate_commit": f"{prefix}/git/commits/{candidate}",
            "promotion_commit": f"{prefix}/git/commits/{promoted}",
            "workflow": f"{prefix}/actions/workflows/{pins['workflow_id']}",
            "workflow_source": f"{prefix}/contents/{topology.CONTROL_WORKFLOW}?ref={dispatch}",
            "plan_source": f"{prefix}/contents/{topology.POLICY}?ref={candidate}",
            "comparison": f"{prefix}/compare/{candidate}...{promoted}",
            "run": run_path, "attempt": attempt_path, "jobs": attempt_path + "/jobs?per_page=100",
            "artifact_listing": run_path + "/artifacts?per_page=100",
            "artifact": f"{prefix}/actions/artifacts/{trust['artifact_id']}"}


def _acquired_inputs(observed, expected, trust, plan):
    pins = trust["topology"]
    workflow = observed["workflow"]
    _require(type(workflow) is dict and type(workflow.get("id")) is int
             and workflow["id"] == pins["workflow_id"] and workflow.get("state") == "active"
             and workflow.get("name") == topology.CONTROL_WORKFLOW_NAME
             and workflow.get("path") == topology.CONTROL_WORKFLOW, "WORKFLOW_IDENTITY")
    workflow_source = topology._contents_bytes(observed["workflow_source"], topology.CONTROL_WORKFLOW)
    _require(observed["workflow_source"]["sha"] == pins["workflow_blob_sha"]
             and hashlib.sha256(workflow_source).hexdigest() == pins["workflow_sha256"], "WORKFLOW_PIN")
    plan_source = topology._contents_bytes(observed["plan_source"], topology.POLICY)
    _require(topology.canonical_digest(rest.load_unique_json(plan_source)) == pins["plan_sha256"],
             "PLAN_PIN")
    inputs = {"plan":plan, "workflow_source":workflow_source, "run":observed["run"],
              "attempt":observed["attempt"], "jobs":observed["jobs"], "main_ref":observed["main"],
              "commits": {key:observed[key + "_commit"] for key in ("dispatch","candidate","promotion")},
              "comparison":observed["comparison"], "artifact_listing":observed["artifact_listing"],
              "artifact":observed["artifact"]}
    # Refuse unreviewed topology, changed main, stale/foreign run/artifact BEFORE downloading.
    matched = topology.verify_same_run_topology_v2(plan=plan, expected=expected, trust=pins,
                    workflow_source=workflow_source, run=inputs["run"], attempt=inputs["attempt"],
                    jobs=inputs["jobs"], observation_phase="POST_CONSUMER")
    _main_lineage(expected, trust, inputs["main_ref"], inputs["commits"], inputs["comparison"])
    consumer = _consumer(workflow_source, inputs["jobs"], matched["role_job_ids"]["CONSUMER"])
    _artifact_metadata(expected, trust, inputs["artifact_listing"], inputs["artifact"], consumer)
    return inputs


def _freeze_acquisition_pins(expected, trust, plan):
    """Copy only supplied external pins, never replace them with observations."""
    _trust(trust)
    _require(type(expected) is dict and type(plan) is dict, "EXTERNAL_PIN_REQUIRED")
    frozen = copy.deepcopy((expected, trust, plan))
    fingerprint = topology.canonical_digest(frozen)
    _require(topology.canonical_digest((expected, trust, plan)) == fingerprint, "EXTERNAL_PINS_CHANGED")
    return frozen, fingerprint


def _check_acquisition_pins(expected, trust, plan, fingerprint):
    _require(topology.canonical_digest((expected, trust, plan)) == fingerprint, "EXTERNAL_PINS_CHANGED")


def _acquire_verified_snapshot(*, client, repository, max_archive_bytes, max_extracted_bytes,
                               expected, trust, plan, snapshot, destination):
    """Shared V2 acquisition/verification, not complete until REST reobservation."""
    _trust(trust)
    _require(_positive(max_archive_bytes) and trust["artifact_size_bytes"] <= max_archive_bytes,
             "ARCHIVE_DOWNLOAD_BUDGET")
    repository = _archive_repository(repository, max_extracted_bytes)
    paths = _acquisition_paths(expected, trust, plan)
    # Deduplicate equal commit paths without conflating role identities.
    by_path = {path:copy.deepcopy(client.get_json(path)) for path in dict.fromkeys(paths.values())}
    # A type-sensitive immutable JSON fingerprint also rejects bool/int
    # equality and prevents shared mutable client objects changing the baseline.
    fingerprints = {path:topology.canonical_digest(value) for path,value in by_path.items()}
    observed = {key:by_path[path] for key,path in paths.items()}
    inputs = _acquired_inputs(observed, expected, trust, plan)
    client.download_zip_into(trust["artifact_id"], snapshot,
        expected_size=trust["artifact_size_bytes"], max_bytes=max_archive_bytes)
    observation = _measure_download(snapshot, trust)
    result = _verify_snapshot(snapshot, destination, repository, max_extracted_bytes,
                               observation, expected, trust, inputs)
    # Reobserve all exact coordinates, with latest attempt, run and main last.
    final = [path for path in by_path if path not in {paths["run"], paths["attempt"], paths["main"]}]
    final.extend((paths["attempt"], paths["run"], paths["main"]))
    return result, fingerprints, final


def _reobserve_acquisition(client, fingerprints, final):
    _require(all(topology.canonical_digest(client.get_json(path)) == fingerprints[path]
                 for path in final), "REST_RACE")


def acquire_configured_promote_archive(*, client, repository, max_archive_bytes, max_extracted_bytes,
                                       expected, trust, plan):
    """Observe configured V2 using R163 REST + one private streamed ZIP, HOLD only.

    The caller must be independently reviewed and provide external trust pins;
    this function does not authenticate that caller or acquire such pins.
    No credential handling beyond the supplied R163 client, no v1 download
    receipt, no source bundle extraction/transfer, no control receipt or GO.
    The default adapter always deletes its anonymous verified snapshot.
    """
    try:
        (fixed_expected, fixed_trust, fixed_plan), fingerprint = _freeze_acquisition_pins(expected, trust, plan)
        with tempfile.TemporaryDirectory(prefix="rc6-configured-promote-acquire-") as tmp:
            root = Path(tmp)
            with tempfile.TemporaryFile(dir=root, mode="w+b") as snapshot:
                result, fingerprints, final = _acquire_verified_snapshot(
                    client=client, repository=repository, max_archive_bytes=max_archive_bytes,
                    max_extracted_bytes=max_extracted_bytes, expected=fixed_expected, trust=fixed_trust,
                    plan=fixed_plan, snapshot=snapshot, destination=root / "release")
                _reobserve_acquisition(client, fingerprints, final)
                _measure_download(snapshot, fixed_trust)
                _check_acquisition_pins(expected, trust, plan, fingerprint)
        return result
    except PromoteEvidenceHold:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            RuntimeError, EOFError, zipfile.BadZipFile, zipfile.LargeZipFile):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_ACQUISITION_REJECTED") from None


def _stage_identity(info):
    return (info.st_dev, info.st_ino, info.st_uid, info.st_gid)


def _open_private_stage(directory):
    """Anchor every absolute path component, no symlink following or mkdir."""
    try:
        path = Path(directory)
        _require(path.is_absolute() and path.parts[0] == "/" and len(path.parts) > 1
                 and all(part not in (".", "..") for part in path.parts[1:]),
                 "STAGING_PATH")
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open("/", flags)
        try:
            for part in path.parts[1:]:
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            observed = os.fstat(fd)
            _require(stat.S_ISDIR(observed.st_mode) and stat.S_IMODE(observed.st_mode) == 0o700
                     and observed.st_uid == os.getuid() == os.geteuid(),
                     "STAGING_DIRECTORY")
            return path, fd, _stage_identity(observed)
        except BaseException:
            os.close(fd)
            raise
    except PromoteEvidenceHold:
        raise
    except (OSError, TypeError, ValueError, AttributeError, NotImplementedError):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_PATH") from None


def _check_private_stage(path, fd, identity):
    """Bind the original descriptor to the still-current private path."""
    current = os.fstat(fd)
    _require(_stage_identity(current) == identity and stat.S_ISDIR(current.st_mode)
             and stat.S_IMODE(current.st_mode) == 0o700, "STAGING_DIRECTORY_DRIFT")
    _, check_fd, check_identity = _open_private_stage(path)
    try:
        _require(check_identity == identity, "STAGING_DIRECTORY_DRIFT")
    finally:
        os.close(check_fd)


def _stage_file_values(info, identity, mode, size):
    return (stat.S_ISREG(info.st_mode) and _stage_identity(info) == identity
            and stat.S_IMODE(info.st_mode) == mode and info.st_nlink == 1
            and info.st_uid == os.getuid() == os.geteuid() and info.st_size == size)


def _stage_file_clock(info):
    # Ignore atime: the verifier itself reads the file. The check cannot
    # substitute for custody against another process with this same UID.
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _check_stage_file(directory_fd, name, identity, mode, size, retained=None, sealed_clock=None):
    try:
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
        _require(_stage_file_values(named, identity, mode, size), "STAGING_FILE_IDENTITY")
        if sealed_clock is not None:
            _require(_stage_file_clock(named) == sealed_clock, "STAGING_FILE_DRIFT")
        if retained is not None:
            fd_info = os.fstat(retained.fileno())
            _require(_stage_file_values(fd_info, identity, mode, size), "STAGING_FILE_IDENTITY")
            if sealed_clock is not None:
                _require(_stage_file_clock(fd_info) == sealed_clock, "STAGING_FILE_DRIFT")
        return named
    except OSError:
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_FILE_IDENTITY") from None


def _remove_owned_stage_file(directory_fd, name, identity):
    """Remove only an observed still-named own inode; do not search/recurse.

    POSIX does not offer an atomic compare-inode-and-unlink. The private
    directory is a cooperative, same-caller staging boundary, not isolation
    from an adversarial process with that UID. Detected replacements HOLD.
    """
    try:
        named = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        # A same-UID caller could have removed/moved it; do not hunt for files.
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_CLEANUP_UNVERIFIED") from None
    except OSError:
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_CLEANUP_UNVERIFIED") from None
    _require(stat.S_ISREG(named.st_mode) and _stage_identity(named) == identity,
             "STAGING_CLEANUP_UNVERIFIED")
    try:
        os.unlink(name, dir_fd=directory_fd)
    except OSError:
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_CLEANUP_UNVERIFIED") from None
    try:
        os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return
    except OSError:
        pass
    # A newly substituted name is not ours to remove again.
    raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_CLEANUP_UNVERIFIED")


def _copy_verified_snapshot(snapshot, retained, trust):
    """One bounded local byte copy, not a second download or rebuild."""
    snapshot.seek(0)
    remaining = trust["artifact_size_bytes"]
    digest = hashlib.sha256()
    while remaining:
        block = snapshot.read(min(remaining, 1024 * 1024))
        _require(bool(block) and len(block) <= remaining, "ARCHIVE_SIZE")
        _require(retained.write(block) == len(block), "ARCHIVE_SIZE")
        digest.update(block)
        remaining -= len(block)
    _require(not snapshot.read(1), "ARCHIVE_SIZE")
    _require("sha256:" + digest.hexdigest() == trust["artifact_digest"], "ARCHIVE_DIGEST")
    return _measure_download(retained, trust)


def retain_configured_promote_archive(*, client, repository, max_archive_bytes, max_extracted_bytes,
                                      expected, trust, plan, staging_directory):
    """Retain exact verified ZIP bytes in an existing caller-owned private directory.

    Same held V2 verifier and the same single REST download. No staging file
    exists until the anonymous ZIP/member verification passes. The exact byte
    copy is independently measured, and the existing REST reobservation is
    performed after the copy, before returning the sealed basename. The
    directory must be absolute, no symlink components, mode 0700 and owned by
    the effective caller; it is not created, searched or removed here.

    Mode 0400 is an accidental-write guard only, not OS-enforced immutability
    or independent custody against a same-UID caller. No verified retention
    is returned after any mismatch. A substituted/moved file is not chased or
    deleted as unrelated data; inability to prove cleanup remains HOLD.
    Future use requires independent revalidation of all external pins and
    current file bytes. No workflow, guest, install, runtime or release route.
    """
    directory_fd = None
    raw_fd = None
    created_name = None
    created_identity = None
    retained_success = False
    try:
        (fixed_expected, fixed_trust, fixed_plan), fingerprint = _freeze_acquisition_pins(expected, trust, plan)
        path, directory_fd, directory_identity = _open_private_stage(staging_directory)
        with tempfile.TemporaryDirectory(prefix="rc6-configured-promote-retain-") as tmp:
            root = Path(tmp)
            with tempfile.TemporaryFile(dir=root, mode="w+b") as snapshot:
                result, fingerprints, final = _acquire_verified_snapshot(
                    client=client, repository=repository, max_archive_bytes=max_archive_bytes,
                    max_extracted_bytes=max_extracted_bytes, expected=fixed_expected, trust=fixed_trust,
                    plan=fixed_plan, snapshot=snapshot, destination=root / "release")
                _check_acquisition_pins(expected, trust, plan, fingerprint)
                _check_private_stage(path, directory_fd, directory_identity)
                name = (f"rc6-configured-promote-held-{fixed_expected['run_id']}-"
                        f"{fixed_trust['artifact_id']}-{os.urandom(16).hex()}.zip")
                try:
                    raw_fd = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                                     0o600, dir_fd=directory_fd)
                except OSError:
                    raise PromoteEvidenceHold("CONFIGURED_PROMOTE_STAGING_EXCLUSIVE_CREATE") from None
                created_name = name
                created_identity = _stage_identity(os.fstat(raw_fd))
                with os.fdopen(raw_fd, "w+b") as retained:
                    raw_fd = None
                    _check_stage_file(directory_fd, name, created_identity, 0o600, 0, retained)
                    observation = _copy_verified_snapshot(snapshot, retained, fixed_trust)
                    _reobserve_acquisition(client, fingerprints, final)
                    _check_acquisition_pins(expected, trust, plan, fingerprint)
                    _check_private_stage(path, directory_fd, directory_identity)
                    size = fixed_trust["artifact_size_bytes"]
                    _check_stage_file(directory_fd, name, created_identity, 0o600, size, retained)
                    _require(_measure_download(retained, fixed_trust) == observation, "ARCHIVE_DIGEST")
                    retained.flush()
                    os.fsync(retained.fileno())
                    os.fchmod(retained.fileno(), 0o400)
                    os.fsync(retained.fileno())
                    # Hash the sealed FD again and preserve its observed
                    # modification/status clock through handoff. No guarantee
                    # is made after this caller-owned path is returned.
                    before_seal_measure = _check_stage_file(
                        directory_fd, name, created_identity, 0o400, size, retained)
                    sealed_clock = _stage_file_clock(before_seal_measure)
                    _require(_measure_download(retained, fixed_trust) == observation, "ARCHIVE_DIGEST")
                    _check_stage_file(directory_fd, name, created_identity, 0o400, size,
                                      retained, sealed_clock)
                _check_stage_file(directory_fd, name, created_identity, 0o400, size,
                                  sealed_clock=sealed_clock)
                os.fsync(directory_fd)
        _check_private_stage(path, directory_fd, directory_identity)
        _check_stage_file(directory_fd, name, created_identity, 0o400, size, sealed_clock=sealed_clock)
        _check_acquisition_pins(expected, trust, plan, fingerprint)
        receipt = {**result, "status":"CONFIGURED_PROMOTE_ARCHIVE_RETAINED_HOLD_ONLY",
                   "retention_requires_revalidation":True,
                   "retained_archive":{"basename":name, "size_in_bytes":observation["size_in_bytes"],
                                       "digest":observation["digest"],
                                       "release_sha256":fixed_trust["release_sha256"]}}
        os.close(directory_fd)
        directory_fd = None
        retained_success = True
        return receipt
    except PromoteEvidenceHold:
        raise
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError, RecursionError,
            RuntimeError, EOFError, zipfile.BadZipFile, zipfile.LargeZipFile):
        raise PromoteEvidenceHold("CONFIGURED_PROMOTE_RETENTION_REJECTED") from None
    finally:
        try:
            try:
                if raw_fd is not None:
                    os.close(raw_fd)
            finally:
                if directory_fd is not None and created_name is not None and not retained_success:
                    _require(created_identity is not None, "STAGING_CLEANUP_UNVERIFIED")
                    _remove_owned_stage_file(directory_fd, created_name, created_identity)
        finally:
            if directory_fd is not None:
                os.close(directory_fd)

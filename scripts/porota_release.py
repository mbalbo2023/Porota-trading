#!/usr/bin/env python3
"""One immutable Deploy V2 release: verify bytes before loading or deploying.

The GitHub workflow authenticates run/artifact provenance. This stdlib module
checks the received files, Docker config identity, source bundle and receipts.
It does not grant host authority or infer a live PAPER counter from CI results.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath

try:
    from scripts.porota_testing_scope import require_release_scope, require_release_tree
except ModuleNotFoundError:
    from porota_testing_scope import require_release_scope, require_release_tree
import re
import stat
import subprocess
import tarfile

MEMBERS = frozenset({"porota-predeploy-image.tar.gz", "porota-deploy-bundle-v2.tgz",
                     "porota-deploy-bundle-v2-manifest.json", "code-tests.json", "functional.json"})
FIELDS = frozenset({"schema", "source_sha", "source_tree", "image_id", "image_size_bytes",
                    "build_run_id", "build_run_attempt", "operating_mode", "execution_mode",
                    "real_orders_sent_required", "real_order_capability", "members"})
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
IMAGE = re.compile(r"sha256:[0-9a-f]{64}\Z")
MANAGED_POLICY_PATH = "ops/policy/porota-policy.yaml"
A14_PLAN_PATH = "ops/policy/rc6-a14-historical-current-route-intent.json"
A14_CERT_PATH = "ops/policy/rc6-a14-historical-parent-phase-projection.json"
A14_SOURCE_CLOSURE = frozenset({
    "scripts/porota_release.py", "scripts/porota_testing_scope.py", "scripts/porota_ci.py",
    "scripts/rc6_a14_canonical_route.py", "scripts/rc6_a14_prior_archive.py",
    "scripts/rc6_a14_prior_acquisition.py", "scripts/rc6_a14_phase_capture_plugin.py",
    "scripts/rc6_a14_provisioner_supplement.py", "scripts/rc6_a14_provisioner_acquisition.py",
})
MANAGED_CI_SCHEMA = "rc6.managed-ci.v1"
MANAGED_CI_REPOSITORY = "mbalbo2023/Porota-trading"
MANAGED_CI_FIELDS = frozenset({
    "schema", "repository", "source_sha", "source_tree", "ci_run_id", "ci_run_attempt",
    "control_job_id", "product_job_id", "predeploy_run_id", "predeploy_run_attempt",
})
MANAGED_CI_MAX_BYTES = 4096
MANAGED_POLICY_MAX_BYTES = 128 * 1024
# The Actions host command allows for image loading, startup and receipts.
ROOTLESS_DEPLOY_COMMAND_TIMEOUT_SECONDS = 2400


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _json(data):
    return json.loads(data, object_pairs_hook=_pairs,
                      parse_constant=lambda value: (_ for _ in ()).throw(ValueError("NONFINITE_JSON")))


def _regular(path):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "MEMBER_NOT_REGULAR_FILE")
    return info.st_size


def _hash(path):
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(block)
    return value.hexdigest()


def _read_json(path):
    _require(0 < _regular(path) <= 8 * 1024 * 1024, "JSON_SIZE")
    result = _json(path.read_bytes())
    _require(isinstance(result, dict), "JSON_OBJECT_REQUIRED")
    return result


def managed_ci_policy(raw):
    """Read the canonical source selector, not general YAML at the guest.

    The GitHub source-policy guard authenticates and parses the full policy.
    This stdlib-only release verifier consumes its two plain deployment keys
    from the *verified* bundle bytes. Reject noncanonical mapping syntax or
    duplicate keys rather than allowing a hidden managed→legacy downgrade.
    History without a policy or provenance selector remains legacy.
    """
    if raw is None:
        return False
    _require(type(raw) is bytes and 0 < len(raw) <= MANAGED_POLICY_MAX_BYTES,
             "MANAGED_CI_POLICY_UNVERIFIED")
    try:
        source = raw.decode("utf-8")
    except UnicodeError:
        raise ValueError("MANAGED_CI_POLICY_UNVERIFIED") from None
    _require(not any(c in source for c in ("\r", "\x00", "\t", "\ufeff")), "MANAGED_CI_POLICY_UNVERIFIED")
    root_keys, deployment = set(), {}
    section = None
    for line in source.split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            match = re.fullmatch(r"([a-z][a-z0-9_]*):(?: *(.*))?", line)
            _require(match is not None and match[1] not in root_keys, "MANAGED_CI_POLICY_UNVERIFIED")
            section = match[1]
            root_keys.add(section)
            if section == "deployment":
                _require(line == "deployment:", "MANAGED_CI_POLICY_UNVERIFIED")
        elif section == "deployment" and not line.startswith("   "):
            match = re.fullmatch(r"  ([a-z][a-z0-9_]*):(?: (.*))?", line)
            _require(match is not None and match[1] not in deployment, "MANAGED_CI_POLICY_UNVERIFIED")
            deployment[match[1]] = match[2]
        elif section == "deployment" and not deployment:
            raise ValueError("MANAGED_CI_POLICY_UNVERIFIED")
    if "release_provenance_mode" not in deployment:
        _require("release_provenance_mode" not in source, "MANAGED_CI_POLICY_UNVERIFIED")
        return False
    _require(deployment["release_provenance_mode"] == "GITHUB_MANAGED_V1"
             and deployment.get("release_authority_state") == "CONFIGURED_MAIN"
             and source.count("release_provenance_mode") == source.count("release_authority_state") == 1
             and "  release_provenance_mode: GITHUB_MANAGED_V1" in source.split("\n")
             and "  release_authority_state: CONFIGURED_MAIN" in source.split("\n"),
             "MANAGED_CI_POLICY_UNVERIFIED")
    return True


def verify_managed_ci_receipt(value, *, expected_sha, expected_tree,
                              expected_predeploy_run_id=None, expected_predeploy_run_attempt=None):
    """Validate supplied coordinates; their GitHub provenance is external.

    Neither the image nor this offline verifier can authenticate a run/job ID.
    The protected-main workflow and promotion verifier must independently
    obtain the identical object using GitHub Actions metadata.
    """
    def positive_id(item):
        return type(item) is int and 0 < item < 2**63

    _require(type(value) is dict and set(value) == MANAGED_CI_FIELDS
             and value["schema"] == MANAGED_CI_SCHEMA
             and value["repository"] == MANAGED_CI_REPOSITORY
             and all(type(wanted) is str and SHA.fullmatch(wanted) is not None and wanted != "0"*40
                     and value[key] == wanted
                     for key, wanted in (("source_sha", expected_sha), ("source_tree", expected_tree)))
             and all(positive_id(value[k]) for k in
                     ("ci_run_id", "control_job_id", "product_job_id", "predeploy_run_id"))
             and value["control_job_id"] != value["product_job_id"]
             and value["ci_run_id"] != value["predeploy_run_id"]
             and all(type(value[key]) is int and value[key] == 1 for key in
                     ("ci_run_attempt", "predeploy_run_attempt"))
             and (expected_predeploy_run_id is None or
                  positive_id(expected_predeploy_run_id) and value["predeploy_run_id"] == expected_predeploy_run_id)
             and (expected_predeploy_run_attempt is None or
                  type(expected_predeploy_run_attempt) is int
                  and value["predeploy_run_attempt"] == expected_predeploy_run_attempt),
             "MANAGED_CI_RECEIPT_UNVERIFIED")
    return dict(value)


def read_managed_ci_receipt(path, *, expected_sha, expected_tree):
    try:
        path = Path(path)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as stream:
            def signature(info):
                return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
            before = os.fstat(stream.fileno())
            _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1
                     and 0 < before.st_size <= MANAGED_CI_MAX_BYTES, "MANAGED_CI_RECEIPT_UNVERIFIED")
            raw = stream.read(MANAGED_CI_MAX_BYTES + 1)
            _require(len(raw) == before.st_size and signature(os.fstat(stream.fileno())) == signature(before)
                     and signature(path.lstat()) == signature(before), "MANAGED_CI_RECEIPT_UNVERIFIED")
        return verify_managed_ci_receipt(_json(raw), expected_sha=expected_sha, expected_tree=expected_tree)
    except (OSError, ValueError, TypeError, RecursionError):
        raise ValueError("MANAGED_CI_RECEIPT_UNVERIFIED") from None


def _git(repository, *arguments):
    return subprocess.check_output(["git", "-C", str(repository), *arguments], stderr=subprocess.DEVNULL)


def _source_files(repository, sha, tree):
    try:
        from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths
    except ModuleNotFoundError:
        from porota_build_deploy_bundle_v2 import select_bundle_paths
    _require(_git(repository, "rev-parse", sha + "^{tree}").decode().strip() == tree,
             "SOURCE_TREE_MISMATCH")
    entries = {}
    for row in _git(repository, "ls-tree", "-rz", "--full-tree", sha).split(b"\0"):
        if not row:
            continue
        header, name = row.split(b"\t", 1)
        mode, kind, blob = header.decode().split()
        entries[name.decode()] = (mode, kind, blob)
    require_release_scope(entries)
    result = {}
    for name in select_bundle_paths(list(entries)):
        mode, kind, blob = entries[name]
        _require(mode in {"100644", "100755"} and kind == "blob", "SOURCE_NOT_REGULAR_FILE")
        result[name] = blob
    _require(bool(result), "SOURCE_EMPTY")
    return result


def _member_bytes(archive, member, maximum=32 * 1024 * 1024):
    _require(member.isfile() and 0 <= member.size <= maximum, "ARCHIVE_MEMBER_INVALID")
    stream = archive.extractfile(member)
    _require(stream is not None, "ARCHIVE_MEMBER_MISSING")
    data = stream.read(maximum + 1)
    _require(len(data) == member.size, "ARCHIVE_MEMBER_SIZE")
    return data


def _safe_name(name):
    return (isinstance(name, str) and bool(name) and not name.startswith("/") and
            "\\" not in name and str(PurePosixPath(name)) == name and
            not any(part in {"", ".", ".."} for part in name.split("/")))


def _verify_bundle(directory, release, repository):
    manifest = _read_json(directory / "porota-deploy-bundle-v2-manifest.json")
    _require(manifest.get("schema_version") == 1 and manifest.get("status") == "GREEN",
             "BUNDLE_MANIFEST_SCHEMA")
    rows = manifest.get("files")
    _require(isinstance(rows, list) and rows and type(manifest.get("file_count")) is int
             and manifest["file_count"] == len(rows), "BUNDLE_MANIFEST_FILES")
    expected = {}
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {"path", "sha256", "bytes"}, "BUNDLE_MANIFEST_ENTRY")
        name = row["path"]
        _require(_safe_name(name) and name not in expected and DIGEST.fullmatch(str(row["sha256"]))
                 and type(row["bytes"]) is int and row["bytes"] >= 0, "BUNDLE_MANIFEST_ENTRY")
        expected[name] = row
    require_release_scope(expected)
    _require(manifest.get("bundle_sha256") == release["members"]["porota-deploy-bundle-v2.tgz"]["sha256"],
             "BUNDLE_DIGEST")
    source = _source_files(repository, release["source_sha"], release["source_tree"]) if repository else None
    if source is not None:
        _require(set(source) == set(expected), "SOURCE_MEMBERS")
    seen = set()
    total = 0
    managed_selected = False
    embedded_name = "POROTA_DEPLOY_BUNDLE_MANIFEST.json"
    with tarfile.open(directory / "porota-deploy-bundle-v2.tgz", "r:gz") as archive:
        for member in archive:
            _require(_safe_name(member.name) and member.name not in seen
                     and member.name in {*expected, embedded_name}, "BUNDLE_MEMBERS")
            seen.add(member.name)
            total += member.size
            _require(total <= 256 * 1024 * 1024, "BUNDLE_SIZE")
            data = _member_bytes(archive, member)
            if member.name == embedded_name:
                _require(_json(data) == {key: value for key, value in manifest.items() if key != "bundle_sha256"},
                         "BUNDLE_EMBEDDED_MANIFEST")
                continue
            row = expected[member.name]
            _require(len(data) == row["bytes"] and hashlib.sha256(data).hexdigest() == row["sha256"],
                     "BUNDLE_MEMBER_DIGEST")
            if source is not None:
                blob = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
                _require(blob == source[member.name], "SOURCE_BYTES_MISMATCH")
            if member.name == MANAGED_POLICY_PATH:
                managed_selected = managed_ci_policy(data)
    _require(seen == {*expected, embedded_name}, "BUNDLE_MEMBERS")
    return expected, managed_selected


def _verify_image(directory, release):
    with tarfile.open(directory / "porota-predeploy-image.tar.gz", "r:gz") as archive:
        members = archive.getmembers()
        _require(len(members) <= 100000, "IMAGE_ARCHIVE_SIZE")
        names = {entry.name: entry for entry in members}
        _require(len(names) == len(members) and "manifest.json" in names, "IMAGE_MANIFEST")
        manifest = _json(_member_bytes(archive, names["manifest.json"], 4 * 1024 * 1024))
        _require(isinstance(manifest, list) and len(manifest) == 1 and isinstance(manifest[0], dict),
                 "IMAGE_MANIFEST")
        config_name = manifest[0].get("Config")
        _require(_safe_name(config_name) and config_name in names, "IMAGE_CONFIG")
        config_bytes = _member_bytes(archive, names[config_name], 4 * 1024 * 1024)
        _require("sha256:" + hashlib.sha256(config_bytes).hexdigest() == release["image_id"], "IMAGE_ID_MISMATCH")
        config = _json(config_bytes)
        _require(isinstance(config, dict) and isinstance(config.get("config"), dict), "IMAGE_CONFIG")
        env = config.get("config", {}).get("Env", [])
        _require(isinstance(env, list) and all(isinstance(item, str) and "=" in item for item in env), "IMAGE_ENV")
        pairs = [item.split("=", 1) for item in env]
        _require(len({key for key, _ in pairs}) == len(pairs), "IMAGE_ENV_DUPLICATE")
        observed = dict(pairs)
        _require(observed.get("POROTA_BUILD_SHA") == release["source_sha"] and
                 observed.get("POROTA_CANDIDATE_TREE_SHA") == release["source_tree"], "IMAGE_SOURCE_MISMATCH")


def _exact_governed_worker_receipt(receipt):
    """Accept only a serial or private bounded parallel exact-image receipt."""
    workers = receipt.get("execution_workers")
    if type(workers) is not int:
        return False
    if workers == 1:
        return receipt.get("runner_mode") == "GOVERNED_EXACT_SERIAL_SHARDS"
    phases = receipt.get("phase_elapsed_ms")
    return (workers == 2 and receipt.get("runner_mode") == "GOVERNED_EXACT_PRIVATE_SHARDS"
            and receipt.get("worker_isolation") == "PRIVATE_CHECKOUT_PER_WORKER"
            and type(receipt.get("cgroup_oom_kill_delta")) is int
            and receipt["cgroup_oom_kill_delta"] == 0
            and receipt.get("cgroup_oom_status") == "NO_OOM_KILL_EVENT_OBSERVED"
            and type(phases) is dict and set(phases) == {"collect", "parallel_test", "quorum"}
            and all(type(value) is int and 0 <= value <= 3600000 for value in phases.values()))


def _verify_a14_bundle_closure(members):
    """Bind locally loaded verifier closure to the immutable bundle's source.

    Offhost git validation already binds archive bytes to commit/tree. On the
    Droplet the helper is loaded from the transferred staged source without
    Git; independently verify each required source/member before using it.
    The two acquired private reports are NOT distributed in the release.
    """
    required = {A14_PLAN_PATH, A14_CERT_PATH}
    present = required & set(members)
    if not present:
        return
    _require(present == required and A14_SOURCE_CLOSURE <= set(members),
             "A14_IMAGE_BUNDLE_CLOSURE")
    root = Path(__file__).resolve().parents[1]
    for name in sorted(A14_SOURCE_CLOSURE | required):
        path = root / name
        row = members[name]
        _require(path.resolve(strict=True) == path and type(row) is dict
                 and _regular(path) == row.get("bytes") and _hash(path) == row.get("sha256"),
                 "A14_IMAGE_BUNDLE_SOURCE_DRIFT")


def a14_product_receipt(proof, *, plan_sha, certificate_sha, executed, retired, globally_discovered):
    """Verify exact route and algebra against immutable source metadata.
    
    A proof is not authority by itself: the protected workflow separately
    acquires the historical archive and binds this receipt to the exact image.
    No plan means no route; a certificate alone cannot enable routing.
    """
    observed = proof
    _require(type(executed) is int and executed > 0 and type(retired) is int
             and retired >= 0 and type(globally_discovered) is int,
             "A14_IMAGE_PRODUCT_QUORUM")
    if plan_sha is None:
        _require(certificate_sha is None and observed is None, "A14_IMAGE_ROUTE_UNEXPECTED")
        _require(globally_discovered == executed + retired, "MANAGED_CI_PRODUCT_QUORUM_UNVERIFIED")
        return None
    # Import only on the A14-bearing source; historical verifiers don't need
    # these modules. Invoke from the verified release checkout.
    from scripts import rc6_a14_canonical_route as route
    from scripts import rc6_a14_prior_archive as prior
    from scripts import rc6_a14_prior_acquisition as acquisition
    from scripts import rc6_a14_provisioner_supplement as provisioner
    history = {
        "node_census_sha256": route.CENSUSES["product"][1],
        "phase_sha256": acquisition.BASE_CONTEXT["product"][2],
        "subtests_sha256": None,
        "history_evidence": "ARCHIVED_PARENT_PHASES_PASS_NATIVE_SUBTESTS_NOT_SEPARATELY_RECORDED",
        "historic_run_id": prior.RUN,
        "historic_artifact_sha256": prior.PINS["product"][1],
    }
    _require(plan_sha == route.PLAN_SHA256 and certificate_sha == acquisition.CERT_SHA
             and type(observed) is dict and observed.get("current_execution_verified") is True
             and all(type(observed.get(k)) is type(v) and observed[k] == v for k, v in history.items()),
             "A14_IMAGE_ROUTE_IDENTITY")
    expected_fields = set(history) | {
        "schema", "role", "history_sha", "history_tree", "historical_count", "routed",
        "full_current", "current_selected", "route_plan_sha256", "current_execution_verified",
        "release_authority", "automatic_go", "current_executed", "prior_historical_executed",
        "supplemental_provisioner"}
    routed = route.COUNTS["product"] + 1
    _require(observed.get("supplemental_provisioner") == provisioner.acquired_receipt_fields(),
             "A14_IMAGE_SUPPLEMENT_RECEIPT")
    _require(set(observed) == expected_fields
             and type(observed.get("prior_historical_executed")) is int
             and observed["prior_historical_executed"] == 0
             and type(observed.get("current_executed")) is int
             and observed["current_executed"] == executed
             and type(observed.get("current_selected")) is int
             and type(observed.get("full_current")) is int
             and observed["full_current"] == executed + routed
             and globally_discovered == executed + retired + routed,
             "A14_IMAGE_PRODUCT_QUORUM")
    try:
        checked = route.complete_current({**observed, "current_execution_verified": False},
                                        role="product", executed=executed)
    except (ValueError, TypeError):
        raise ValueError("A14_IMAGE_ROUTE_INVALID") from None
    _require(checked == observed, "A14_IMAGE_ROUTE_INVALID")
    return observed


def _verify_receipts(directory, release, *, sdk_policy_sha=None, managed_selected=False,
                     a14_plan_sha=None, a14_certificate_sha=None):
    for name, schema in (("code-tests.json", "porota.code-tests.v1"), ("functional.json", "porota.functional.v1")):
        receipt = _read_json(directory / name)
        _require(receipt.get("schema") == schema and receipt.get("status") == "PASS" and
                 all(receipt.get(key) == release[key] for key in ("source_sha", "source_tree", "image_id")),
                 "TEST_RECEIPT_IDENTITY")
        if name == "code-tests.json":
            _require(type(receipt.get("collected")) is int and receipt["collected"] > 0 and
                     type(receipt.get("executed")) is int and receipt["executed"] == receipt["collected"] and
                     all(type(receipt.get(key)) is int and receipt[key] == 0 for key in ("failed", "errors", "skipped")),
                     "CODE_TESTS_INCOMPLETE")
            if managed_selected:
                _require(sdk_policy_sha is not None
                         and _exact_governed_worker_receipt(receipt)
                         and type(receipt.get("shards")) is int and receipt["shards"] == 16
                         and receipt.get("automatic_deploy") is False
                         and type(receipt.get("collection_sha256")) is str
                         and DIGEST.fullmatch(receipt["collection_sha256"])
                         and receipt["collection_sha256"] != "0"*64
                         and type(receipt.get("globally_discovered")) is int
                         and type(receipt.get("retired_testcases")) is int
                         and type(receipt.get("retired")) is list
                         and all(type(node) is str for node in receipt["retired"])
                         and receipt["retired"] == sorted(set(receipt["retired"]))
                         and receipt["retired_testcases"] >= len(receipt["retired"]),
                         "MANAGED_CI_PRODUCT_QUORUM_UNVERIFIED")
                _require(a14_plan_sha is None or receipt["execution_workers"] == 2,
                         "A14_IMAGE_PRIVATE_LANES_REQUIRED")
                a14_product_receipt(receipt.get("a14_route"), plan_sha=a14_plan_sha,
                    certificate_sha=a14_certificate_sha, executed=receipt["collected"],
                    retired=receipt["retired_testcases"], globally_discovered=receipt["globally_discovered"])
                _require(("a14_route" in receipt) == (a14_plan_sha is not None), "A14_IMAGE_ROUTE_UNEXPECTED")
                verify_managed_ci_receipt(receipt.get("managed_ci"),
                    expected_sha=release["source_sha"], expected_tree=release["source_tree"],
                    expected_predeploy_run_id=release["build_run_id"],
                    expected_predeploy_run_attempt=release["build_run_attempt"])
            else:
                _require("managed_ci" not in receipt, "MANAGED_CI_POLICY_UNVERIFIED")
                _require(a14_plan_sha is None and a14_certificate_sha is None and "a14_route" not in receipt,
                         "A14_IMAGE_MANAGED_CI_REQUIRED")
            if sdk_policy_sha is not None:
                proof = receipt.get("sdk_partition")
                _require(isinstance(proof, dict) and proof.get("schema") == "rc6.ci.sdk-partition.v1"
                         and proof.get("policy_sha256") == sdk_policy_sha
                         and proof.get("discovery_scope_verified") == "ARCHIVE_DISCOVERY_ONLY"
                         and proof.get("active_scope_verified") == "SDK_ABSENT"
                         and proof.get("archive_scope_verified") == "PINNED_OFFHOST_OVERLAY_ONLY"
                         and all(type(proof.get(k)) is int and proof[k] > 0 for k in
                                 ("active_collected_executed", "archive_collected_executed"))
                         and proof["active_collected_executed"] + proof["archive_collected_executed"] == receipt["collected"]
                         and type(proof.get("focused_archive_collected_executed")) is int
                         and 0 < proof["focused_archive_collected_executed"] <= proof["archive_collected_executed"]
                         and all(DIGEST.fullmatch(str(proof.get(k))) for k in
                                 ("active_collection_sha256", "archive_collection_sha256", "focused_archive_sha256")),
                         "SDK_PARTITION_PROOF_INCOMPLETE")
        else:
            _require("managed_ci" not in receipt, "MANAGED_CI_POLICY_UNVERIFIED")
            _require("a14_route" not in receipt, "A14_IMAGE_ROUTE_UNEXPECTED")
            _require(receipt.get("paper_mode") == "PRODUCTION_PAPER" and
                     type(receipt.get("real_orders_sent")) is int and receipt["real_orders_sent"] == 0 and
                     receipt.get("order_routes_blocked") is True and receipt.get("sqlite_integrity") == "ok" and
                     isinstance(receipt.get("http"), dict) and
                     all(type(receipt["http"].get(path)) is int and receipt["http"][path] == 200
                         for path in ("/health", "/api/dashboard/truth")), "FUNCTIONAL_PROOF_INCOMPLETE")


def verify_release(directory, *, expected_sha, expected_tree, expected_image_id=None, repository=None):
    directory = Path(directory)
    _require(directory.is_dir() and not directory.is_symlink(), "RELEASE_DIRECTORY")
    _require(set(path.name for path in directory.iterdir()) == MEMBERS | {"release.json"}, "RELEASE_MEMBERS")
    release = _read_json(directory / "release.json")
    _require(set(release) == FIELDS and release.get("schema") == "porota.release.v1", "RELEASE_SCHEMA")
    _require(isinstance(expected_sha, str) and SHA.fullmatch(expected_sha) and release["source_sha"] == expected_sha,
             "SOURCE_SHA_MISMATCH")
    _require(isinstance(expected_tree, str) and SHA.fullmatch(expected_tree) and release["source_tree"] == expected_tree,
             "SOURCE_TREE_MISMATCH")
    _require(IMAGE.fullmatch(str(release["image_id"])) and
             (expected_image_id is None or expected_image_id == release["image_id"]), "IMAGE_ID_MISMATCH")
    _require(all(type(release[key]) is int and release[key] > 0 for key in
                 ("image_size_bytes", "build_run_id", "build_run_attempt")), "RELEASE_NUMERIC_IDENTITY")
    _require(release["operating_mode"] == "PRODUCTION_PAPER" and release["execution_mode"] == "SIMULATION" and
             type(release["real_orders_sent_required"]) is int and release["real_orders_sent_required"] == 0 and
             release["real_order_capability"] == "BLOCKED", "RELEASE_PAPER_POLICY")
    _require(isinstance(release["members"], dict) and set(release["members"]) == MEMBERS, "RELEASE_MEMBERS")
    for name, item in release["members"].items():
        _require(isinstance(item, dict) and set(item) == {"sha256", "bytes"} and
                 DIGEST.fullmatch(str(item["sha256"])) and type(item["bytes"]) is int and item["bytes"] > 0,
                 "MEMBER_METADATA")
        path = directory / name
        _require(_regular(path) == item["bytes"] and _hash(path) == item["sha256"], "MEMBER_DIGEST_MISMATCH")
    _verify_image(directory, release)
    bundle_members, managed_selected = _verify_bundle(directory, release, repository)
    _verify_a14_bundle_closure(bundle_members)
    sdk_policy = bundle_members.get("ops/policy/sdk-archive-tests.json")
    # Legacy release receipts are still verifiable. A candidate containing the
    # reviewed split policy must include the bound exact JUnit partition proof.
    _verify_receipts(directory, release, sdk_policy_sha=sdk_policy["sha256"] if sdk_policy else None,
                     managed_selected=managed_selected,
                     a14_plan_sha=bundle_members.get(A14_PLAN_PATH, {}).get("sha256"),
                     a14_certificate_sha=bundle_members.get(A14_CERT_PATH, {}).get("sha256"))
    return release


def create_release(directory, repository, *, image_id, image_size_bytes, run_id, run_attempt):
    directory, repository = Path(directory), Path(repository)
    _require(directory.is_dir() and not directory.is_symlink(), "RELEASE_DIRECTORY")
    _require(not _git(repository, "status", "--porcelain", "--untracked-files=all").strip(), "CHECKOUT_DIRTY")
    sha = _git(repository, "rev-parse", "HEAD").decode().strip()
    require_release_tree(repository, sha)
    tree = _git(repository, "rev-parse", "HEAD^{tree}").decode().strip()
    _require(set(path.name for path in directory.iterdir()) <= MEMBERS | {"release.json"}, "RELEASE_MEMBERS")
    path = directory / "release.json"
    if path.exists() or path.is_symlink():
        _regular(path)
    members = {}
    for name in sorted(MEMBERS):
        size = _regular(directory / name)
        members[name] = {"sha256": _hash(directory / name), "bytes": size}
    release = {"schema": "porota.release.v1", "source_sha": sha, "source_tree": tree,
               "image_id": image_id, "image_size_bytes": image_size_bytes,
               "build_run_id": run_id, "build_run_attempt": run_attempt,
               "operating_mode": "PRODUCTION_PAPER", "execution_mode": "SIMULATION",
               "real_orders_sent_required": 0, "real_order_capability": "BLOCKED",
               "members": members}
    path.write_text(json.dumps(release, sort_keys=True, indent=2) + "\n")
    try:
        return verify_release(directory, expected_sha=sha, expected_tree=tree, repository=repository)
    except Exception:
        path.unlink()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    create = sub.add_parser("create")
    create.add_argument("--directory", required=True, type=Path)
    create.add_argument("--repository", required=True, type=Path)
    create.add_argument("--image-id", required=True)
    create.add_argument("--image-size-bytes", required=True, type=int)
    create.add_argument("--run-id", required=True, type=int)
    create.add_argument("--run-attempt", required=True, type=int)
    verify = sub.add_parser("verify")
    verify.add_argument("--directory", required=True, type=Path)
    verify.add_argument("--expected-sha", required=True)
    verify.add_argument("--expected-tree", required=True)
    verify.add_argument("--expected-image-id")
    verify.add_argument("--repository", type=Path)
    args = vars(parser.parse_args())
    operation = args.pop("operation")
    try:
        result = create_release(**args) if operation == "create" else verify_release(**args)
    except (ValueError, OSError, KeyError, TypeError, tarfile.TarError, subprocess.CalledProcessError) as error:
        parser.exit(1, "POROTA_RELEASE=FAIL|" + str(error) + "\n")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

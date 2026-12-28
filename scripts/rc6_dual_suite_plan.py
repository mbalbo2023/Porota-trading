#!/usr/bin/env python3
"""Source-only validation of the proposed main application/control CI split.

Not a release gate. This module does not alter collection, load credentials,
grant exclusions or request GitHub on the source-validation path. The separate
read-only same-run metadata verifier is a future consumer contract; no workflow
calls it and it cannot establish physical custody or release authority.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


class PartitionHold(ValueError):
    """Stable reason, no source values or raw diagnostics."""


HISTORY = "5116bd6a51f06c34d5d238bc8ab5fae019e026ee"
HISTORY_TREE = "303f21ea304929bf3fdae3e903a46b1ecbe157f9"
# Durable GitHub product and previous source candidate, not local-only commits.
PRODUCT = "f7cdd37b0c8d73d7ad56a4572742714acb1141d3"  # physically evidenced #322 source
PRODUCT_TREE = "b71443d3fcf45095ad6e2bd3df20f7f98e80b732"
SOURCE = "9c763a93659d5dd8e11d33af1f7f40ca71ae5251"  # exact previous PR1455 candidate
SOURCE_TREE = "fe7a083c97a02a33fb767c8b48a805e03e109791"
PREVIOUS_PLAN_SHA256 = "e62b9950cf66df5ec9495e05e545c63f0340fb07342d502b1f8e0d84e1619888"
# These two current control guards also run in product discovery by policy.
# They were not in #322's physical product tree; do not mislabel as historical overlap.
ADDED_DUAL_COVERAGE = frozenset({
    "tests/test_porota_docs_authority.py", "tests/test_rc6_workflow_authority_guard.py",
})
COMPACT = "825e0de344424d472569d41fbe764f8a823b77af"  # GitHub PR1454
COMPACT_TREE = "6d14629d6dea443f679e3a511c9ecc9c4a857c60"
DOCS_SHARED = "tests/test_porota_docs_authority.py"
PARTITION_KEY = "source_control_partition"
PARTITION_HOLD = {"plan": "ops/policy/rc6-dual-suite-plan-v1.json",
                  "release_admission": "HOLD_PENDING_TRUSTED_CONTROL_RECEIPT"}
POLICY = "ops/policy/rc6-dual-suite-plan-v1.json"
CONTROL = ".github/control-ci-scopes.json"
REPO = "mbalbo2023/Porota-trading"
OVERLAP = frozenset({
    "tests/test_porota_actions_host.py", "tests/test_porota_rootless_setup.py",
    "tests/test_rc6_ci_release_required_guard.py", "tests/test_rc6_r163_artifact_byte_verifier.py",
    "tests/test_rc6_workflow_authority_guard.py", "tests/test_porota_docs_authority.py",
})
COLLISIONS = frozenset({"tests/test_rc6_ci_release_required_guard.py", "tests/test_rc6_r163_artifact_byte_verifier.py"})
SCRIPT_COLLISIONS = frozenset({"scripts/rc6_ci_release_required_guard.py", "scripts/rc6_r163_artifact_byte_verifier.py"})
PATH = re.compile(r"tests/test_[A-Za-z0-9_]+\.py\Z")
SHA = re.compile(r"[a-f0-9]{40}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
CONTROL_SCOPE_KEYS = {"current_modules", "historical_modules", "historical_exact_nodes",
                      "historical_whole_module_nodes"}


def _require(ok, reason):
    if not ok:
        raise PartitionHold(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical_digest(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode())


def strict_json(raw):
    def pairs(items):
        value = {}
        for key, item in items:
            _require(key not in value, "DUAL_SUITE_DUPLICATE_JSON_KEY")
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=pairs)


def _git(root, *args):
    try:
        return subprocess.run(["git", *args], cwd=root, timeout=10, check=True,
                              capture_output=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise PartitionHold("DUAL_SUITE_IMMUTABLE_GIT_UNVERIFIED") from None


def _tree(root, commit, tree):
    _require(_git(root, "rev-parse", commit + "^{tree}").decode().strip() == tree,
             "DUAL_SUITE_IMMUTABLE_TREE_MISMATCH")
    entries = {}
    for raw in _git(root, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not raw:
            continue
        meta, path = raw.split(b"\t", 1)
        mode, kind, sha = meta.decode("ascii").split()
        path = path.decode("utf-8", "strict")
        if kind == "blob" and mode == "100644":
            entries[path] = sha
    return entries


def _blob(root, sha):
    _require(SHA.fullmatch(sha or "") is not None, "DUAL_SUITE_BLOB_ID_INVALID")
    return _git(root, "cat-file", "blob", sha)


def selectors(path, data):
    """Stable public error contract for the neutral selector identity owner."""
    from scripts.rc6_control_selector_identity import SelectorIdentityError, selectors as source_selectors
    try:
        return source_selectors(path, data)
    except SelectorIdentityError as exc:
        raise PartitionHold(str(exc)) from None


def _read_regular(root, path, maximum=512 * 1024):
    endpoint = root
    for part in Path(path).parts:
        endpoint /= part
        _require(not endpoint.is_symlink(), "DUAL_SUITE_SOURCE_PATH_ALIAS")
    _require(endpoint.is_file() and endpoint.stat().st_size <= maximum,
             "DUAL_SUITE_SOURCE_PATH_MISSING")
    return endpoint.read_bytes()


def product_retirement_entries(root, scope):
    """Single exact retirement parser used by both product execution paths."""
    root = Path(root)
    path = scope.get("retired_contracts")
    if not path:
        retired = []
    else:
        try:
            retired = strict_json(_read_regular(root, path))
        except (OSError, TypeError, ValueError, UnicodeError):
            raise ValueError("RETIREMENT_METADATA_REQUIRED") from None
    if not isinstance(retired, list):
        raise ValueError("RETIREMENT_METADATA_REQUIRED")
    entries = {}
    for item in retired:
        if (not isinstance(item, dict) or set(item) != {"nodeid", "reason", "successor", "owner"}
                or not all(isinstance(value, str) and value for value in item.values())):
            raise ValueError("RETIREMENT_METADATA_REQUIRED")
        nodeid = item["nodeid"]
        if "::" not in nodeid or "[" in nodeid or nodeid in entries or not (root / item["successor"]).is_file():
            raise ValueError("RETIREMENT_IDENTITY_INVALID")
        entries[nodeid] = item
    return entries


def source_engineering_retired(root):
    """No import of either product runner; no code-test release authority."""
    root = Path(root)
    import yaml
    verify_source(root)
    scope = yaml.safe_load(_read_regular(root, "ops/policy/test-policy.yaml", 65536))["productive_scope"]
    return sorted(product_retirement_entries(root, scope))


def _control_partition(root):
    from scripts import rc6_main_ci_scope as scope
    raw = _read_regular(root, CONTROL, 32768)
    control = strict_json(raw)
    _require(set(control) == {"schema", "baseline_commit", "baseline_tree", "current_control",
                             "historical_control", "added_current_control", "historical_workflow_contracts"}
             and control["schema"] == 1 and control["baseline_commit"] == HISTORY
             and control["baseline_tree"] == HISTORY_TREE, "DUAL_SUITE_CONTROL_SCHEMA")
    groups = [control[k] for k in ("current_control", "historical_control", "added_current_control")]
    _require(all(isinstance(group, list) and all(isinstance(p, str) and PATH.fullmatch(p) for p in group)
                 and len(group) == len(set(group)) for group in groups), "DUAL_SUITE_CONTROL_PATH")
    current, historical, added = map(set, groups)
    all_paths = current | historical | added
    _require([len(x) for x in groups] == [75, 19, 3] and len(all_paths) == 97
             and historical == scope._HISTORICAL_ONLY and OVERLAP <= all_paths,
             "DUAL_SUITE_CONTROL_COVERAGE")
    original = control["historical_workflow_contracts"]
    _require(original == list(scope._ORIGINAL_HISTORICAL_WORKFLOW_CASES),
             "DUAL_SUITE_HISTORICAL_NODE_COVERAGE")
    moved = [n for n in original if n.split("::", 1)[0] in current]
    whole = [n for n in original if n.split("::", 1)[0] in historical]
    _require(moved == list(scope._HISTORICAL_WORKFLOW_CASES) and len(whole) == 9,
             "DUAL_SUITE_HISTORICAL_NODE_PARTITION")
    # Product test retirement selectors must remain discoverable in the
    # product suite; source-control delegation does not silently swallow them.
    retired = product_retirement_entries(root, {"retired_contracts": "ops/policy/retired-release-tests.json"})
    retired_modules = {nodeid.split("::", 1)[0] for nodeid in retired}
    proposed = all_paths - OVERLAP
    _require(len(proposed) == 91 and not retired_modules & proposed,
             "DUAL_SUITE_PRODUCT_RETIREMENT_COLLISION")
    return control, raw, proposed, current | added, historical, moved, whole


def _source_bound_plan(root):
    control, raw, proposed, current, historical, moved, whole = _control_partition(root)
    from scripts import rc6_main_ci_scope as scope
    rows = []
    for path in sorted(set(control["current_control"]) | historical | set(control["added_current_control"])):
        data = _read_regular(root, path)
        if path in scope._MIXED_CONTROL_SOURCE_PINS:
            _require(digest(data) == scope._MIXED_CONTROL_SOURCE_PINS[path][1],
                     "DUAL_SUITE_REVIEWED_MIXED_SOURCE_DRIFT")
        definitions = selectors(path, data)
        _require(bool(definitions), "DUAL_SUITE_EMPTY_CONTROL_MODULE")
        delegated = [n for n in moved if n.split("::", 1)[0] == path]
        _require(set(delegated) <= definitions.keys(), "DUAL_SUITE_HISTORICAL_NODE_CHANGED")
        classification = ("CONTROL_ONLY_SOURCE_BOUND" if path in proposed else
                          "PRODUCT_APPLICATION_DISCOVERY_PRESERVED")
        rows.append({"path": path, "classification": classification, "source_blob": scope._git_blob_sha(data),
                     "source_sha256": digest(data), "declared_selector_count": len(definitions),
                     "declared_selector_sha256": canonical_digest(definitions),
                     "whole_historical": path in historical,
                     "historical_exact_nodes": delegated})
    for name, expected in scope.restored_product_blobs(root).items():
        _require(scope._git_blob_sha(_read_regular(root, name)) == expected,
                 "DUAL_SUITE_RESTORED_PRODUCT_BLOB_DRIFT")
    return {"schema": "rc6.dual-suite-plan.v4", "state": "SOURCE_BRIDGE_HOLD_PROPOSAL",
            "selector_fingerprint": "PY311_GRAMMAR_EXACT_SOURCE_SPAN_V1",
            "historical_commit": HISTORY, "historical_tree": HISTORY_TREE,
            "product_commit": PRODUCT, "product_tree": PRODUCT_TREE,
            "compact_github_commit": COMPACT, "compact_tree": COMPACT_TREE,
            "stage2_github_base": SOURCE, "stage2_github_base_tree": SOURCE_TREE,
            "previous_plan_sha256": PREVIOUS_PLAN_SHA256,
            "added_dual_coverage": sorted(ADDED_DUAL_COVERAGE),
            "control_manifest_sha256": digest(raw),
            "product_retired_contracts_sha256": digest(_read_regular(root, "ops/policy/retired-release-tests.json")),
            "application_discovery": {"roots": ["."], "automatic": True,
                                      "proposed_control_only": sorted(proposed), "exclusions_activated": False},
            "source_inventory": rows, "product_shared_preserved": sorted(OVERLAP),
            "future_control": {"current_modules": sorted(current), "historical_modules": sorted(historical),
                               "historical_exact_nodes": moved, "historical_whole_module_nodes": whole},
            "release_receipt_trust": "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER",
            "source_collection_partition_applied": True,
            "application_partition_activated": False, "automatic_go": False}


def verify_catalog_prune(root, previous_raw, previous_digest, current_raw):
    """Prune only previously retired selectors absent from current source.

    New exclusions, modified surviving reasons, and reordered rows are not
    justified by regenerating the source plan.
    """
    _require(digest(previous_raw) == previous_digest,
             "DUAL_SUITE_PREVIOUS_RETIREMENT_UNVERIFIED")
    old, new = strict_json(previous_raw), strict_json(current_raw)
    _require(isinstance(old, list) and isinstance(new, list), "DUAL_SUITE_RETIREMENT_PRUNE_INVALID")
    def entries(rows):
        result = {}
        for row in rows:
            _require(isinstance(row, dict) and set(row) == {"nodeid", "reason", "successor", "owner"}
                     and all(isinstance(value, str) and value for value in row.values())
                     and row["nodeid"] not in result, "DUAL_SUITE_RETIREMENT_PRUNE_INVALID")
            result[row["nodeid"]] = row
        return result
    prior, current = entries(old), entries(new)
    _require(set(current) <= set(prior) and new == [
        row for row in old if row["nodeid"] in current], "DUAL_SUITE_RETIREMENT_PRUNE_NOT_SUBSET")
    for node in set(prior) - set(current):
        path, sep, suffix = node.partition("::")
        successor = prior[node]["successor"]
        _require(sep == "::" and suffix and PATH.fullmatch(path)
                 and PATH.fullmatch(successor) and (root / successor).is_file()
                 and not (root / successor).is_symlink(), "DUAL_SUITE_RETIREMENT_PRUNE_INVALID")
        source = root / path
        if source.exists() or source.is_symlink():
            _require(source.is_file() and not source.is_symlink()
                     and node not in selectors(path, _read_regular(root, path)),
                     "DUAL_SUITE_RETIREMENT_PRUNE_NODE_PRESENT")
    return len(prior) - len(current)


def build_plan(root):
    """Regenerate only against exact locally accessible, immutable origins."""
    root = Path(root)
    old = _tree(root, HISTORY, HISTORY_TREE)
    product = _tree(root, PRODUCT, PRODUCT_TREE)
    compact = _tree(root, COMPACT, COMPACT_TREE)
    _tree(root, SOURCE, SOURCE_TREE)
    previous = strict_json(_git(root, "show", SOURCE + ":" + POLICY))
    _require(canonical_digest(previous) == PREVIOUS_PLAN_SHA256,
             "DUAL_SUITE_PREVIOUS_PLAN_UNVERIFIED")
    plan = _source_bound_plan(root)
    paths = {r["path"] for r in plan["source_inventory"]}
    _require(paths & product.keys() == OVERLAP - ADDED_DUAL_COVERAGE
             and ADDED_DUAL_COVERAGE <= compact.keys()
             and len(paths - (product.keys() | ADDED_DUAL_COVERAGE)) == 91,
             "DUAL_SUITE_PRODUCT_OVERLAP_CHANGED")
    # A repin can refresh current source bytes and selectors, not silently
    # reclassify or remove an existing control/product test scope.
    if previous["product_retired_contracts_sha256"] != plan["product_retired_contracts_sha256"]:
        retired_path = "ops/policy/retired-release-tests.json"
        verify_catalog_prune(root, _git(root, "show", SOURCE + ":" + retired_path),
                             previous["product_retired_contracts_sha256"], _read_regular(root, retired_path))
    stable = ("control_manifest_sha256", "application_discovery",
              "product_shared_preserved", "future_control")
    classify = lambda row: (row["path"], row["classification"],
                            row["whole_historical"], row["historical_exact_nodes"])
    _require(all(previous[name] == plan[name] for name in stable)
             and [classify(row) for row in previous["source_inventory"]]
                 == [classify(row) for row in plan["source_inventory"]],
             "DUAL_SUITE_PRIOR_SCOPE_CHANGED")
    from scripts import rc6_main_ci_scope as scope
    for row in plan["source_inventory"]:
        path = row["path"]
        if row["whole_historical"] and path not in scope._RESTORED_PRODUCT_BLOBS and path not in OVERLAP:
            _require(row["source_blob"] == old.get(path), "DUAL_SUITE_HISTORICAL_MODULE_CHANGED")
        if row["historical_exact_nodes"]:
            _require(scope.mixed_control_bytes_match(path, _read_regular(root, path),
                         _blob(root, old[path])), "DUAL_SUITE_HISTORICAL_NODE_CHANGED")
    return plan


def verify_source(root):
    """Validate live source bytes; does not require local-only commit objects on CI."""
    root = Path(root)
    import yaml
    try:
        observed = strict_json(_read_regular(root, POLICY, 512 * 1024))
        deployment = yaml.safe_load(_read_regular(root, "ops/policy/porota-policy.yaml", 65536))["deployment"]
        source_hold = (deployment["release_authority_state"] == "SOURCE_BRIDGE_HOLD"
                       and deployment["canonical_release_ref"] is None
                       and deployment.get("release_provenance_mode") is None)
        managed_source = (deployment["release_authority_state"] == "CONFIGURED_MAIN"
                          and deployment["canonical_release_ref"] == "main"
                          and deployment.get("release_provenance_mode") == "GITHUB_MANAGED_V1")
        # This selects only collection scope. No artifact or runtime authority
        # originates here and the unchanged historical inventory must still match.
        _require(source_hold or managed_source, "DUAL_SUITE_SOURCE_HOLD_REQUIRED")
        scope = yaml.safe_load(_read_regular(root, "ops/policy/test-policy.yaml", 65536))["productive_scope"]
        _require(scope["roots"] == ["."] and [r["path"] for r in scope["exclusions"]] ==
                 ["tests/test_rc6_fund_native_paper.py"] and scope.get(PARTITION_KEY) == PARTITION_HOLD,
                 "DUAL_SUITE_EXCLUSIONS_ACTIVATED_OR_DRIFT")
        sdk_policy = strict_json(_read_regular(root, "ops/policy/sdk-archive-tests.json"))
        sdk_modules = set(sdk_policy["modules"]) | {n.split("::", 1)[0] for n in sdk_policy["nodeids"]}
        expected = _source_bound_plan(root)
        _require(not sdk_modules & set(expected["application_discovery"]["proposed_control_only"]),
                 "DUAL_SUITE_SDK_ARCHIVE_RULE_HIDDEN")
        _require(observed == expected, "DUAL_SUITE_PLAN_MISMATCH")
    except (OSError, KeyError, TypeError, json.JSONDecodeError, UnicodeError, yaml.YAMLError):
        raise PartitionHold("DUAL_SUITE_POLICY_UNVERIFIED") from None
    return {"status": "PROPOSAL_SOURCE_VERIFIED", "plan_sha256": canonical_digest(observed),
            "control_only_modules": 91, "source_docs_shared_preserved": 1, "product_overlap_preserved": 6,
            "current_modules": 78, "historical_whole_modules": 19,
            "historical_explicit_nodes": 95, "historical_nodes_inside_whole_module": 9,
            "trusted_receipt_issuer": "NO_VERIFICADO", "application_exclusions_activated": False,
            "artifact_admission": False, "runtime_authority": False, "automatic_go": False}


def collection_args(root, scope):
    """One exact source-bound partition shared by all product collectors.

    These path arguments do not authorize an image/release receipt. A source
    proof is advisory; the governing production runner must separately require
    trusted current+historical control evidence from the same run and attempt.
    """
    root = Path(root)
    marker = scope.get(PARTITION_KEY)
    if marker is None and not (root / POLICY).exists():
        return []
    _require(marker == PARTITION_HOLD, "DUAL_SUITE_PARTITION_AUTHORITY_MISSING")
    verify_source(root)
    plan = strict_json(_read_regular(root, POLICY))
    return ["--ignore=" + path for path in plan["application_discovery"]["proposed_control_only"]]


def local_diagnostic_args(root):
    """Exact local collection diagnostic, never a release authorization."""
    return collection_args(root, {PARTITION_KEY: PARTITION_HOLD})


def release_receipt_blocked(root):
    """No release PASS while trusted same-run control receipt is unimplemented."""
    return (Path(root) / POLICY).exists()


def _scope_digest(plan, phase):
    p = plan["future_control"]
    if phase == "CURRENT":
        return canonical_digest({"modules": p["current_modules"], "excluded_exact_nodes": p["historical_exact_nodes"]})
    if phase == "HISTORICAL":
        return canonical_digest({"modules": p["historical_modules"], "selected_exact_nodes": p["historical_exact_nodes"],
                                 "commit": plan["historical_commit"], "tree": plan["historical_tree"]})
    raise PartitionHold("DUAL_SUITE_RECEIPT_PHASE")


def _control_scope_unique_strings(values):
    from scripts import rc6_ci_shard_quorum as shards

    _require(type(values) is list and len(values) <= 100_000
             and all(type(value) is str and 0 < len(value) <= shards.MAX_NODEID_CHARS
                     for value in values)
             and len(values) == len(set(values)),
             "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    return set(values)


def control_scope_node_parts(node):
    # Split at the first '[' only for a pytest declaration identity; the
    # unmodified complete node ID is always retained for collection/JUnit
    # quorum, so parameters cannot be normalized or silently collapsed.
    base, bracket, _ = node.partition("[")
    parts = base.split("::")
    _require(len(parts) >= 2 and PATH.fullmatch(parts[0]) is not None
             and all(part.isidentifier() for part in parts[1:])
             and (not bracket or node.endswith("]")),
             "CONTROL_ISSUER_NODE_SCOPE_UNVERIFIED")
    return parts[0], base


def control_scope(plan, trusted_plan_sha256):
    """Validate the pure plan scope shared by shape consumer and issuer."""
    _require(type(plan) is dict and _nonzero_sha(trusted_plan_sha256, DIGEST)
             and canonical_digest(plan) == trusted_plan_sha256
             and plan.get("schema") == "rc6.dual-suite-plan.v4"
             and plan.get("state") == "SOURCE_BRIDGE_HOLD_PROPOSAL"
             and plan.get("historical_commit") == HISTORY
             and plan.get("historical_tree") == HISTORY_TREE
             and plan.get("release_receipt_trust") == "PENDING_TRUSTED_EXACT_PREDEPLOY_ISSUER"
             and plan.get("application_partition_activated") is False
             and plan.get("automatic_go") is False,
             "CONTROL_ISSUER_PLAN_UNVERIFIED")
    future = plan.get("future_control")
    _require(type(future) is dict and set(future) == CONTROL_SCOPE_KEYS,
             "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    current, historical, moved, whole = (_control_scope_unique_strings(future[key]) for key in (
        "current_modules", "historical_modules", "historical_exact_nodes",
        "historical_whole_module_nodes"))
    _require(current and historical and not current & historical
             and all(PATH.fullmatch(module) is not None for module in current | historical)
             and not moved & whole,
             "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    for nodes, modules in ((moved, current), (whole, historical)):
        for node in nodes:
            path, base = control_scope_node_parts(node)
            _require(path in modules and base == node, "CONTROL_ISSUER_SCOPE_UNVERIFIED")
    return current, historical, moved, whole


def validate_receipt_shape(plan, receipt, expected):
    """Validate equality to independently supplied identity, not authenticity.

    `expected` must eventually come from the fixed trusted GitHub run/job API
    and same-run immutable artifact custody. This function cannot prove that
    provenance and intentionally returns no release or exclusion authority.
    """
    from scripts import rc6_ci_shard_quorum as shards

    identity = {"repository", "workflow_path", "candidate_sha", "candidate_tree_sha", "run_id", "run_attempt"}
    try:
        _require(set(expected) == identity and expected["repository"] == REPO and
                 expected["workflow_path"] == ".github/workflows/porota-predeploy-v2.yml" and
                 all(isinstance(expected[k], str) and SHA.fullmatch(expected[k]) and expected[k] != "0" * 40
                     for k in ("candidate_sha", "candidate_tree_sha")) and
                 all(type(expected[k]) is int and expected[k] > 0 for k in ("run_id", "run_attempt")),
                 "DUAL_SUITE_RECEIPT_EXPECTED_IDENTITY")
        _require(set(receipt) == identity | {"schema", "plan_sha256", "partitions", "automatic_go", "artifact_admission"} and
                 receipt["schema"] == "rc6.control-ci-partition.v1" and
                 all(type(receipt[k]) is type(expected[k]) and receipt[k] == expected[k] for k in identity) and
                 receipt["plan_sha256"] == canonical_digest(plan) and receipt["automatic_go"] is False and
                 receipt["artifact_admission"] is False, "DUAL_SUITE_RECEIPT_BINDING")
        # A self-consistent summary must still be possible under the same
        # exact scope the independent issuer requires. Historical moved and
        # whole-module node identities are mandatory; each other whole
        # module requires at least one node. Current requires at least one
        # node in every current module. These are mathematical lower bounds,
        # not independently observed collection counts or a trust assertion.
        try:
            current, historical, moved, whole = control_scope(plan, canonical_digest(plan))
        except PartitionHold:
            raise PartitionHold("DUAL_SUITE_RECEIPT_SCOPE_UNVERIFIED") from None
        mandatory = moved | whole
        covered = {control_scope_node_parts(node)[0] for node in mandatory}
        minima = {"HISTORICAL": len(mandatory) + len(historical - covered),
                  "CURRENT": len(current)}
        parts = receipt["partitions"]
        _require(isinstance(parts, list) and len(parts) == 2 and [p["phase"] for p in parts] == ["HISTORICAL", "CURRENT"],
                 "DUAL_SUITE_RECEIPT_PARTITIONS")
        for p in parts:
            keys = {"phase", "source_sha", "source_tree_sha", "scope_sha256", "collected", "executed", "failed", "errors", "skipped",
                    "collected_nodeids_sha256", "executed_nodeids_sha256", "status"}
            historical = p["phase"] == "HISTORICAL"
            sha = plan["historical_commit"] if historical else expected["candidate_sha"]
            tree = plan["historical_tree"] if historical else expected["candidate_tree_sha"]
            _require(set(p) == keys and p["source_sha"] == sha and p["source_tree_sha"] == tree and
                     p["scope_sha256"] == _scope_digest(plan, p["phase"]) and p["status"] == "PASS" and
                     all(type(p[k]) is int for k in ("collected", "executed", "failed", "errors", "skipped")) and
                     p["collected"] == p["executed"] and minima[p["phase"]] <= p["collected"] <= shards.MAX_COLLECTION_NODES and
                     p["failed"] == p["errors"] == p["skipped"] == 0 and
                     _nonzero_sha(p["collected_nodeids_sha256"], DIGEST) and
                     p["collected_nodeids_sha256"] == p["executed_nodeids_sha256"], "DUAL_SUITE_RECEIPT_PARTITION_RED")
    except (KeyError, TypeError, AttributeError):
        raise PartitionHold("DUAL_SUITE_RECEIPT_SCHEMA") from None
    return {"status": "RECEIPT_SHAPE_MATCH_ONLY", "trusted_provenance": "NO_VERIFICADO",
            "application_exclusions_activated": False, "artifact_admission": False,
            "runtime_authority": False, "automatic_go": False}



# Future reviewed Predeploy job topology. Deliberately not wired to the
# presently held workflow. Separate historical/current runners, independent
# issuer and consumer execute serially; no candidate code in the issuer.
CONTROL_WORKFLOW = ".github/workflows/porota-predeploy-v2.yml"
CONTROL_WORKFLOW_NAME = "Porota Predeploy V2"
CONTROL_JOB_NAMES = {
    "HISTORICAL": "Historical control evidence",
    "CURRENT": "Current control evidence",
    "ISSUER": "Independent control receipt issuer",
    "CONSUMER": "Exact artifact predeploy gate",
}
CONTROL_REQUIRED_STEPS = {
    "HISTORICAL": ("Run exact historical control partition", "Seal historical control evidence"),
    "CURRENT": ("Run exact current control partition", "Seal current control evidence"),
    "ISSUER": ("Verify independent control evidence", "Upload immutable same-run control receipt"),
}
CONTROL_RECEIPT_FILENAME = "rc6-control-ci-partition.json"
MAX_CONTROL_RECEIPT = 64 * 1024

# Explicit *proposal* for the newer independent collection/custody/execution
# split. This does not replace the v1 verifier or describe a live workflow.
CONTROL_TOPOLOGY_V2_TRUST_SCHEMA = "rc6.control-topology-trust.v2"
CONTROL_TOPOLOGY_V2_NAMES = {
    "COLLECTOR": "Independent control collection",
    "CUSTODIAN": "Independent collection custody",
    "EXECUTOR": "Independent control execution",
    "ISSUER": "Independent control receipt issuer",
    "CONSUMER": "Exact artifact predeploy gate",
    "SUMMARY": "RC6 required release evidence (offhost)",
}
CONTROL_TOPOLOGY_V2_STEPS = {
    "COLLECTOR": ("Collect exact historical control partition",
                  "Collect exact current control partition", "Seal independent collection pair",
                  "Upload immutable collection evidence"),
    "CUSTODIAN": ("Verify immutable collection evidence", "Pin independent collection anchor",
                  "Publish immutable collection anchor"),
    "EXECUTOR": ("Run exact historical control partition", "Run exact current control partition",
                 "Seal exact control execution pair", "Upload immutable execution evidence"),
    "ISSUER": ("Verify independent control evidence", "Upload immutable same-run control receipt"),
}
CONTROL_TOPOLOGY_V2_CONSUMER_STEP = "Verify immutable same-run control receipt"
CONTROL_TOPOLOGY_V2_SUMMARY_STEP = "Require the evidence appropriate to the verified change"
CONTROL_TOPOLOGY_V2_JOB_KEYS = {
    "COLLECTOR": "control-collector",
    "CUSTODIAN": "collection-custodian",
    "EXECUTOR": "control-executor",
    "ISSUER": "control-issuer",
    "CONSUMER": "artifact-gate",
    "SUMMARY": "release-evidence-required",
}




def _nonzero_sha(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None and any(c != "0" for c in value)


def _positive_int(value):
    return type(value) is int and value > 0


def _same_run_expected(plan, expected, trust):
    fields = {"repository", "workflow_path", "candidate_sha", "candidate_tree_sha", "run_id", "run_attempt"}
    trusted_fields = {"main_sha", "main_tree_sha", "workflow_id", "workflow_blob_sha",
                      "workflow_sha256", "plan_sha256", "consumer_job_id"}
    _require(type(expected) is dict and set(expected) == fields and expected["repository"] == REPO
             and expected["workflow_path"] == CONTROL_WORKFLOW
             and all(_nonzero_sha(expected[k], SHA) for k in ("candidate_sha", "candidate_tree_sha"))
             and all(_positive_int(expected[k]) for k in ("run_id", "run_attempt")),
             "DUAL_SUITE_PROVENANCE_EXPECTED")
    _require(type(trust) is dict and set(trust) == trusted_fields
             and all(_nonzero_sha(trust[k], SHA) for k in ("main_sha", "main_tree_sha", "workflow_blob_sha"))
             and all(_nonzero_sha(trust[k], DIGEST) for k in ("workflow_sha256", "plan_sha256"))
             and all(_positive_int(trust[k]) for k in ("workflow_id", "consumer_job_id"))
             and type(plan) is dict and canonical_digest(plan) == trust["plan_sha256"],
             "DUAL_SUITE_PROVENANCE_EXTERNAL_PIN_REQUIRED")
    _require(plan.get("historical_commit") == HISTORY and plan.get("historical_tree") == HISTORY_TREE,
             "DUAL_SUITE_PROVENANCE_HISTORICAL_PIN")


def _contents_bytes(row, path):
    """Independently fetch and hash exact Git contents, not a pathname claim."""
    import base64
    import binascii
    _require(type(row) is dict and row.get("type") == "file" and row.get("path") == path
             and row.get("name") == path.rsplit("/", 1)[-1] and row.get("encoding") == "base64"
             and _nonzero_sha(row.get("sha"), SHA) and type(row.get("size")) is int
             and 0 < row["size"] <= 512 * 1024 and type(row.get("content")) is str
             and 0 < len(row["content"]) <= 800 * 1024 and "\r" not in row["content"],
             "DUAL_SUITE_PROVENANCE_CONTENTS")
    try:
        raw = base64.b64decode(row["content"].replace("\n", ""), validate=True)
    except (ValueError, binascii.Error):
        raise PartitionHold("DUAL_SUITE_PROVENANCE_CONTENTS") from None
    blob = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    _require(len(raw) == row["size"] and blob == row["sha"], "DUAL_SUITE_PROVENANCE_CONTENTS")
    return raw


def _verify_same_run_rows(run, attempt, jobs, expected, trust):
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    for row in (run, attempt):
        _require(type(row) is dict and _positive_int(row.get("id")) and row["id"] == expected["run_id"]
                 and _positive_int(row.get("run_attempt")) and row["run_attempt"] == expected["run_attempt"]
                 and _positive_int(row.get("workflow_id")) and row["workflow_id"] == trust["workflow_id"]
                 and row.get("head_sha") == trust["main_sha"] and row.get("head_branch") == "main"
                 and rest._workflow_path_exact(row.get("path"), CONTROL_WORKFLOW,
                                               branch="main", sha=trust["main_sha"])
                 and row.get("name") == CONTROL_WORKFLOW_NAME and row.get("event") == "workflow_dispatch"
                 and row.get("status") == "in_progress" and "conclusion" in row
                 and row["conclusion"] is None
                 and all(type(row.get(k)) is dict and row[k].get("full_name") == REPO
                         for k in ("repository", "head_repository")),
                 "DUAL_SUITE_PROVENANCE_RUN_IDENTITY")
    # The release consumer is still running. Requiring a successful whole
    # run here would be circular. The *latest* active attempt and completed
    # upstream jobs, not the original run's created_at, establish chronology.
    timestamp = lambda v: rest._utc_timestamp(v, "DUAL_SUITE_PROVENANCE_TIMESTAMP")
    start = timestamp(attempt.get("run_started_at"))
    # GitHub's top-level run may describe the original attempt's timing;
    # use the latest attempt pointer above and the attempt-specific start.
    # An in-progress run's updated_at is not a completion clock.
    _require(timestamp(run.get("created_at")) <= start
             and timestamp(attempt.get("updated_at")) >= start,
             "DUAL_SUITE_PROVENANCE_ATTEMPT_WINDOW")
    _require(type(jobs) is dict and type(jobs.get("total_count")) is int
             and jobs["total_count"] == len(CONTROL_JOB_NAMES) and type(jobs.get("jobs")) is list
             and len(jobs["jobs"]) == len(CONTROL_JOB_NAMES), "DUAL_SUITE_PROVENANCE_JOB_SET")
    rows = jobs["jobs"]
    _require(all(type(row) is dict and _positive_int(row.get("id"))
                 and type(row.get("name")) is str and row["name"] in CONTROL_JOB_NAMES.values()
                 and _positive_int(row.get("run_id")) and row["run_id"] == expected["run_id"]
                 and _positive_int(row.get("run_attempt")) and row["run_attempt"] == expected["run_attempt"]
                 and row.get("head_sha") == trust["main_sha"]
                 and ("workflow_name" not in row or row["workflow_name"] == CONTROL_WORKFLOW_NAME)
                 for row in rows)
             and len({row["name"] for row in rows}) == len(CONTROL_JOB_NAMES)
             and len({row["id"] for row in rows}) == len(CONTROL_JOB_NAMES),
             "DUAL_SUITE_PROVENANCE_JOB_IDENTITY")
    by_name = {row["name"]: row for row in rows}
    upstream_ids = {}
    previous_finish = start
    issuer_window = None
    for phase in ("HISTORICAL", "CURRENT", "ISSUER"):
        job = by_name[CONTROL_JOB_NAMES[phase]]
        _require(job.get("status") == "completed" and job.get("conclusion") == "success",
                 "DUAL_SUITE_PROVENANCE_JOB_RED")
        steps = job.get("steps")
        _require(type(steps) is list and 1 <= len(steps) <= 100
                 and all(type(step) is dict and _positive_int(step.get("number"))
                         and type(step.get("name")) is str and step.get("status") == "completed"
                         and step.get("conclusion") in ("success", "skipped") for step in steps)
                 and len({step["number"] for step in steps}) == len(steps),
                 "DUAL_SUITE_PROVENANCE_JOB_STEPS")
        required_numbers = []
        for name in CONTROL_REQUIRED_STEPS[phase]:
            matches = [step for step in steps if step["name"] == name]
            _require(len(matches) == 1 and matches[0]["conclusion"] == "success",
                     "DUAL_SUITE_PROVENANCE_REQUIRED_STEP")
            required_numbers.append(matches[0]["number"])
        _require(required_numbers == sorted(required_numbers), "DUAL_SUITE_PROVENANCE_STEP_ORDER")
        began, done = timestamp(job.get("started_at")), timestamp(job.get("completed_at"))
        # Strict seconds precision: ambiguous overlap is HOLD, not an
        # assumption that the artifact belonged to the independent issuer.
        _require(previous_finish < began < done, "DUAL_SUITE_PROVENANCE_JOB_WINDOW")
        previous_finish = done
        upstream_ids[phase] = job["id"]
        if phase == "ISSUER":
            issuer_window = began, done
    consumer = by_name[CONTROL_JOB_NAMES["CONSUMER"]]
    _require(consumer["id"] == trust["consumer_job_id"] and consumer.get("status") == "in_progress"
             and "conclusion" in consumer and consumer["conclusion"] is None
             and "completed_at" in consumer and consumer["completed_at"] is None
             and previous_finish < timestamp(consumer.get("started_at")),
             "DUAL_SUITE_PROVENANCE_CONSUMER")
    return upstream_ids, issuer_window


def _v2_steps(job, required):
    """Exact successful essential steps in order; pinned workflow owns setup."""
    steps = job.get("steps")
    _require(type(steps) is list and 1 <= len(steps) <= 100
             and all(type(step) is dict and _positive_int(step.get("number"))
                     and type(step.get("name")) is str and 0 < len(step["name"]) <= 512
                     and step.get("status") == "completed"
                     and step.get("conclusion") in ("success", "skipped") for step in steps)
             and len({step["number"] for step in steps}) == len(steps),
             "DUAL_SUITE_TOPOLOGY_V2_JOB_STEPS")
    numbers = []
    for name in required:
        rows = [step for step in steps if step["name"] == name]
        _require(len(rows) == 1 and rows[0]["conclusion"] == "success",
                 "DUAL_SUITE_TOPOLOGY_V2_REQUIRED_STEP")
        numbers.append(rows[0]["number"])
    _require(numbers == sorted(numbers), "DUAL_SUITE_TOPOLOGY_V2_STEP_ORDER")


def _v2_consumer_step(job):
    # Require the exact in-progress verification step. Subsequent steps
    # cannot already have started; workflow bytes separately fix which prep
    # steps precede this gate and prevent candidate execution before it.
    steps = job.get("steps")
    _require(type(steps) is list and 1 <= len(steps) <= 100
             and all(type(step) is dict and _positive_int(step.get("number"))
                     and type(step.get("name")) is str and 0 < len(step["name"]) <= 512
                     and "conclusion" in step for step in steps)
             and len({step["number"] for step in steps}) == len(steps),
             "DUAL_SUITE_TOPOLOGY_V2_CONSUMER_STEPS")
    gate = [step for step in steps if step["name"] == CONTROL_TOPOLOGY_V2_CONSUMER_STEP]
    _require(len(gate) == 1 and gate[0].get("status") == "in_progress"
             and gate[0]["conclusion"] is None, "DUAL_SUITE_TOPOLOGY_V2_CONSUMER_GATE")
    number = gate[0]["number"]
    _require(all((step.get("status") == "completed" and step["conclusion"] in ("success", "skipped"))
                 if step["number"] < number else
                 (step.get("status") == "queued" and step["conclusion"] is None)
                 for step in steps if step["number"] != number),
             "DUAL_SUITE_TOPOLOGY_V2_CONSUMER_GATE_ORDER")


def _v2_workflow_graph(raw, trust):
    """Recompute external source pin and inspect exact static job DAG.

    Use YAML nodes (no arbitrary object construction), reject ambiguous
    aliases/tags/duplicate keys and inspect only graph/essential step shape.
    Full workflow code/permissions and source-origin review stay external.
    """
    import yaml
    _require(type(raw) is bytes and 0 < len(raw) <= 512 * 1024
             and digest(raw) == trust["workflow_sha256"]
             and hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
                 == trust["workflow_blob_sha"], "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_PIN")
    try:
        text = raw.decode("utf-8", "strict")
        _require(not any(isinstance(token, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken))
                         for token in yaml.scan(text)), "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_AMBIGUOUS")
        node = yaml.compose(text, Loader=yaml.SafeLoader)
        string = "tag:yaml.org,2002:str"
        def mapping(value, top=False):
            _require(isinstance(value, yaml.MappingNode), "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_SHAPE")
            rows = {}
            for key, item in value.value:
                _require(isinstance(key, yaml.ScalarNode)
                         and (key.tag == string or top and key.value == "on" and
                              key.tag == "tag:yaml.org,2002:bool")
                         and key.value not in rows, "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_AMBIGUOUS")
                rows[key.value] = item
            return rows
        count = 0
        def inspect(value, depth=0):
            nonlocal count
            count += 1
            _require(count <= 20000 and depth <= 40, "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_BOUND")
            if isinstance(value, yaml.MappingNode):
                for child in mapping(value, top=depth == 0).values():
                    inspect(child, depth+1)
            elif isinstance(value, yaml.SequenceNode):
                for child in value.value:
                    inspect(child, depth+1)
            else:
                _require(isinstance(value, yaml.ScalarNode), "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_SHAPE")
        def literal(value):
            _require(isinstance(value, yaml.ScalarNode) and value.tag == string,
                     "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_SHAPE")
            return value.value
        inspect(node)
        top = mapping(node, top=True)
        _require(literal(top.get("name")) == CONTROL_WORKFLOW_NAME
                 and set(mapping(top.get("on"))) == {"workflow_dispatch"},
                 "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_TRIGGER")
        jobs = mapping(top.get("jobs"))
        _require(set(jobs) == set(CONTROL_TOPOLOGY_V2_JOB_KEYS.values()),
                 "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_JOB_SET")
        previous = None
        for role, job_key in CONTROL_TOPOLOGY_V2_JOB_KEYS.items():
            row = mapping(jobs[job_key])
            _require(literal(row.get("name")) == CONTROL_TOPOLOGY_V2_NAMES[role]
                     and literal(row.get("runs-on")) == "ubuntu-24.04"
                     and not {"strategy", "uses"} & row.keys()
                     and ("needs" not in row if previous is None else literal(row.get("needs")) == previous),
                     "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_DAG")
            if role == "SUMMARY":
                _require(literal(row.get("if")) == "${{ always() }}",
                         "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_SUMMARY")
            expected_steps = CONTROL_TOPOLOGY_V2_STEPS.get(role, (
                CONTROL_TOPOLOGY_V2_CONSUMER_STEP if role == "CONSUMER" else CONTROL_TOPOLOGY_V2_SUMMARY_STEP,))
            steps = row.get("steps")
            _require(isinstance(steps, yaml.SequenceNode) and 1 <= len(steps.value) <= 100,
                     "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_STEPS")
            names = [literal(item["name"]) if "name" in item else None
                     for item in (mapping(step) for step in steps.value)]
            _require(all(names.count(name) == 1 for name in expected_steps)
                     and [names.index(name) for name in expected_steps] ==
                         sorted(names.index(name) for name in expected_steps),
                     "DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_STEPS")
            previous = job_key
    except (yaml.YAMLError, UnicodeError, RecursionError, TypeError, AttributeError, KeyError):
        raise PartitionHold("DUAL_SUITE_TOPOLOGY_V2_WORKFLOW_UNVERIFIED") from None


def verify_same_run_topology_v2(*, plan, expected, trust, workflow_source, run, attempt, jobs,
                                observation_phase="PRE_CONSUMER"):
    """Pure held six-role chronology/identity comparison, never release authority.

    Requires a deliberately distinct external trust envelope bound to the
    exact candidate/run/first attempt and independently acquired IDs of the
    observed roles. The caller independently acquires protected-main workflow
    bytes and pins via authenticated REST. The static six-job DAG is checked
    against those bytes as well as the live job rows. This function cannot
    authenticate caller/pins/source origin, runner identity, custody or artifacts.

    PRE_CONSUMER: exact five roles if the statically reviewed downstream
    summary hasn't materialized; if visible, require its independently pinned
    numeric ID and explicit queued/unstarted state. Never assume a queued ID
    or equate terminal skipped with pending. POST_CONSUMER: exact six rows,
    successful complete run and all six successful jobs in strict order.
    Neither phase issues a control or release receipt.
    """
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    try:
        common = {"main_sha", "main_tree_sha", "workflow_id", "workflow_blob_sha",
                  "workflow_sha256", "plan_sha256"}
        _require(observation_phase in ("PRE_CONSUMER", "POST_CONSUMER"), "DUAL_SUITE_TOPOLOGY_V2_PHASE")
        pre = observation_phase == "PRE_CONSUMER"
        _require(type(trust) is dict and set(trust) == common | {"schema", "identity", "role_job_ids"}
                 and trust["schema"] == CONTROL_TOPOLOGY_V2_TRUST_SCHEMA
                 and type(expected) is dict and type(trust["identity"]) is dict
                 and trust["identity"] == expected
                 and all(type(trust["identity"][key]) is type(value) for key, value in expected.items()),
                 "DUAL_SUITE_TOPOLOGY_V2_EXTERNAL_IDENTITY_PIN")
        ids = trust["role_job_ids"]
        all_roles = set(CONTROL_TOPOLOGY_V2_NAMES)
        _require(type(ids) is dict and (set(ids) == all_roles or pre and set(ids) == all_roles - {"SUMMARY"})
                 and all(_positive_int(value) and value < 2**63 for value in ids.values())
                 and len(set(ids.values())) == len(ids), "DUAL_SUITE_TOPOLOGY_V2_EXTERNAL_JOB_PINS")
        _same_run_expected(plan, expected, {**{key: trust[key] for key in common},
                                            "consumer_job_id": ids["CONSUMER"]})
        _require(expected["run_attempt"] == 1 and expected["run_id"] < 2**63,
                 "DUAL_SUITE_TOPOLOGY_V2_FIRST_ATTEMPT")
        _v2_workflow_graph(workflow_source, trust)
        timestamp = lambda value: rest._utc_timestamp(value, "DUAL_SUITE_TOPOLOGY_V2_TIMESTAMP")
        for row in (run, attempt):
            _require(type(row) is dict and _positive_int(row.get("id"))
                     and row["id"] == expected["run_id"]
                     and type(row.get("run_attempt")) is int and row["run_attempt"] == 1
                     and _positive_int(row.get("workflow_id")) and row["workflow_id"] == trust["workflow_id"]
                     and row.get("head_sha") == trust["main_sha"] and row.get("head_branch") == "main"
                     and rest._workflow_path_exact(row.get("path"), CONTROL_WORKFLOW,
                                                   branch="main", sha=trust["main_sha"])
                     and row.get("name") == CONTROL_WORKFLOW_NAME and row.get("event") == "workflow_dispatch"
                     and row.get("status") == ("in_progress" if pre else "completed")
                     and "conclusion" in row and row["conclusion"] == (None if pre else "success")
                     and all(type(row.get(key)) is dict and row[key].get("full_name") == REPO
                             for key in ("repository", "head_repository")),
                     "DUAL_SUITE_TOPOLOGY_V2_RUN_IDENTITY")
        start = timestamp(attempt.get("run_started_at"))
        created = timestamp(attempt.get("created_at"))
        _require(created <= start and timestamp(run.get("created_at")) == created
                 and timestamp(run.get("run_started_at")) == start
                 and all(timestamp(row.get("updated_at")) >= start for row in (run, attempt)),
                 "DUAL_SUITE_TOPOLOGY_V2_ATTEMPT_WINDOW")
        _require(type(jobs) is dict and type(jobs.get("jobs")) is list
                 and len(jobs["jobs"]) <= len(CONTROL_TOPOLOGY_V2_NAMES),
                 "DUAL_SUITE_TOPOLOGY_V2_JOB_SET")
        rows = jobs["jobs"]
        summary_visible = any(type(row) is dict and row.get("name") == CONTROL_TOPOLOGY_V2_NAMES["SUMMARY"]
                              for row in rows)
        _require(pre or summary_visible, "DUAL_SUITE_TOPOLOGY_V2_SUMMARY_ABSENT")
        observed_roles = all_roles if summary_visible else all_roles - {"SUMMARY"}
        _require(set(ids) == observed_roles, "DUAL_SUITE_TOPOLOGY_V2_EXTERNAL_JOB_PINS")
        _require(type(jobs.get("total_count")) is int
                 and jobs["total_count"] == len(rows) == len(observed_roles),
                 "DUAL_SUITE_TOPOLOGY_V2_JOB_SET")
        by_name = {}
        for row in rows:
            _require(type(row) is dict and type(row.get("name")) is str
                     and row["name"] in CONTROL_TOPOLOGY_V2_NAMES.values() and row["name"] not in by_name
                     and _positive_int(row.get("id")) and row["id"] < 2**63
                     and _positive_int(row.get("run_id")) and row["run_id"] == expected["run_id"]
                     and type(row.get("run_attempt")) is int and row["run_attempt"] == 1
                     and row.get("head_sha") == trust["main_sha"]
                     and ("workflow_name" not in row or row["workflow_name"] == CONTROL_WORKFLOW_NAME),
                     "DUAL_SUITE_TOPOLOGY_V2_JOB_IDENTITY")
            by_name[row["name"]] = row
        _require(set(by_name) == {CONTROL_TOPOLOGY_V2_NAMES[role] for role in observed_roles},
                 "DUAL_SUITE_TOPOLOGY_V2_JOB_SET")
        by_role = {role: by_name[CONTROL_TOPOLOGY_V2_NAMES[role]] for role in observed_roles}
        _require(all(by_role[role]["id"] == ids[role] for role in ids),
                 "DUAL_SUITE_TOPOLOGY_V2_JOB_PIN_MISMATCH")
        # Role order is from the reviewed topology, not API array order.
        previous_finish = start
        issuer_window = None
        for role in ("COLLECTOR", "CUSTODIAN", "EXECUTOR", "ISSUER"):
            job = by_role[role]
            _require(job.get("status") == "completed" and job.get("conclusion") == "success",
                     "DUAL_SUITE_TOPOLOGY_V2_JOB_RED")
            _v2_steps(job, CONTROL_TOPOLOGY_V2_STEPS[role])
            began, done = timestamp(job.get("started_at")), timestamp(job.get("completed_at"))
            _require(previous_finish < began < done, "DUAL_SUITE_TOPOLOGY_V2_JOB_WINDOW")
            previous_finish = done
            if role == "ISSUER":
                issuer_window = (job["started_at"], job["completed_at"])
        consumer = by_role["CONSUMER"]
        if pre:
            _require(consumer.get("status") == "in_progress" and "conclusion" in consumer
                     and consumer["conclusion"] is None and "completed_at" in consumer
                     and consumer["completed_at"] is None
                     and previous_finish < timestamp(consumer.get("started_at")),
                     "DUAL_SUITE_TOPOLOGY_V2_CONSUMER")
            _v2_consumer_step(consumer)
            summary_state = "NOT_YET_MATERIALIZED"
            if summary_visible:
                summary = by_role["SUMMARY"]
                _require(summary.get("conclusion") != "skipped", "DUAL_SUITE_TOPOLOGY_V2_SUMMARY_SKIPPED")
                _require(summary.get("status") == "queued"
                         and all(key in summary and summary[key] is None
                                 for key in ("conclusion", "started_at", "completed_at"))
                         and type(summary.get("steps")) is list and not summary["steps"],
                         "DUAL_SUITE_TOPOLOGY_V2_SUMMARY_NOT_PENDING")
                summary_state = "QUEUED_NOT_STARTED"
        else:
            for role, required in (("CONSUMER", (CONTROL_TOPOLOGY_V2_CONSUMER_STEP,)),
                                   ("SUMMARY", (CONTROL_TOPOLOGY_V2_SUMMARY_STEP,))):
                job = by_role[role]
                _require(job.get("status") == "completed" and job.get("conclusion") == "success",
                         "DUAL_SUITE_TOPOLOGY_V2_" + role + "_RED")
                _v2_steps(job, required)
                began, done = timestamp(job.get("started_at")), timestamp(job.get("completed_at"))
                _require(previous_finish < began < done, "DUAL_SUITE_TOPOLOGY_V2_JOB_WINDOW")
                previous_finish = done
            _require(all(timestamp(row.get("updated_at")) >= previous_finish for row in (run, attempt)),
                     "DUAL_SUITE_TOPOLOGY_V2_ATTEMPT_END")
            summary_state = "COMPLETED_SUCCESS"
        return {"schema": "rc6.control-same-run-topology.v2",
                "status": "SAME_RUN_TOPOLOGY_V2_MATCH_ONLY",
                "observation_phase": observation_phase,
                "run_id": expected["run_id"], "run_attempt": expected["run_attempt"],
                "role_job_ids": dict(ids), "issuer_window": list(issuer_window),
                "summary_state": summary_state, "trusted_provenance": "NO_VERIFICADO",
                "source_workflow_bytes_match": True, "source_workflow_graph_match": True,
                "hosted_identity_verified": False, "source_workflow_origin_authenticated": False,
                "same_run_artifact_verified": False, "physical_custody_certified": False,
                "release_authority": False, "artifact_admission": False, "application_exclusions_activated": False,
                "runtime_authority": False, "automatic_go": False}
    except PartitionHold:
        raise
    except (rest.PostrunEvidenceRed, ValueError, TypeError, KeyError, AttributeError,
            OverflowError, RecursionError):
        raise PartitionHold("DUAL_SUITE_TOPOLOGY_V2_UNVERIFIED") from None


def _same_run_receipt_bytes(raw, expected_size, expected_digest):
    """One bounded regular JSON member, exact raw ZIP digest; never extract."""
    import io
    import stat
    import zipfile
    import zlib
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    _require(type(raw) is bytes and 0 < len(raw) == expected_size <= MAX_CONTROL_RECEIPT
             and digest(raw) == expected_digest, "DUAL_SUITE_PROVENANCE_ZIP_DIGEST")
    try:
        with zipfile.ZipFile(io.BytesIO(raw), "r") as archive:
            members = archive.infolist()
            _require(len(members) == 1, "DUAL_SUITE_PROVENANCE_ZIP_MEMBER")
            item = members[0]
            _require(item.filename == CONTROL_RECEIPT_FILENAME and not item.is_dir()
                     and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG)
                     and not item.flag_bits & 1
                     and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                     and 0 < item.file_size <= MAX_CONTROL_RECEIPT
                     and 0 < item.compress_size <= MAX_CONTROL_RECEIPT
                     and item.file_size <= rest.MAX_ZIP_EXPANSION_RATIO * item.compress_size,
                     "DUAL_SUITE_PROVENANCE_ZIP_MEMBER")
            segments = rest._strict_zip32_envelope(raw, archive, members)
            if item.compress_type == zipfile.ZIP_DEFLATED:
                rest._deflate_consumes_exact_zip_bytes(raw, *segments[item.filename], item.file_size)
            else:
                _require(item.compress_size == item.file_size, "DUAL_SUITE_PROVENANCE_ZIP_MEMBER")
            data = archive.read(item)
            return rest.load_unique_json(data), digest(data)
    except (rest.PostrunEvidenceRed, zipfile.BadZipFile, OSError, RuntimeError, zlib.error):
        raise PartitionHold("DUAL_SUITE_PROVENANCE_ZIP_REJECTED") from None


def _same_run_rest_observations(client, *, expected, trust):
    """Shared V1/V2 exact repository/run/source acquisition, no trust grant."""
    from copy import deepcopy
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    prefix = f"/repos/{REPO}"
    run_path = f"{prefix}/actions/runs/{expected['run_id']}"
    attempt_path = f"{run_path}/attempts/{expected['run_attempt']}"
    paths = {
        "main": prefix + "/git/ref/heads/main",
        "main_commit": f"{prefix}/git/commits/{trust['main_sha']}",
        "candidate_commit": f"{prefix}/git/commits/{expected['candidate_sha']}",
        "workflow": f"{prefix}/actions/workflows/{trust['workflow_id']}",
        "workflow_source": f"{prefix}/contents/{CONTROL_WORKFLOW}?ref={trust['main_sha']}",
        "plan_source": f"{prefix}/contents/{POLICY}?ref={expected['candidate_sha']}",
        "run": run_path, "attempt": attempt_path, "jobs": attempt_path + "/jobs?per_page=100",
        "listing": run_path + "/artifacts?per_page=100",
    }
    # Snapshot each distinct endpoint exactly once; never retain mutable
    # aliases supplied by a client (including equal main/candidate SHAs).
    by_path = {path: deepcopy(client.get_json(path)) for path in dict.fromkeys(paths.values())}
    obs = {key: by_path[path] for key, path in paths.items()}
    main = obs["main"]
    _require(type(main) is dict and main.get("ref") == "refs/heads/main"
             and type(main.get("object")) is dict and main["object"].get("type") == "commit"
             and main["object"].get("sha") == trust["main_sha"], "DUAL_SUITE_PROVENANCE_MAIN_DRIFT")
    for key, sha, tree in (
        ("main_commit", trust["main_sha"], trust["main_tree_sha"]),
        ("candidate_commit", expected["candidate_sha"], expected["candidate_tree_sha"]),
    ):
        row = obs[key]
        _require(type(row) is dict and row.get("sha") == sha and type(row.get("tree")) is dict
                 and row["tree"].get("sha") == tree, "DUAL_SUITE_PROVENANCE_TREE")
    workflow = obs["workflow"]
    _require(type(workflow) is dict and _positive_int(workflow.get("id"))
             and workflow["id"] == trust["workflow_id"] and workflow.get("name") == CONTROL_WORKFLOW_NAME
             and workflow.get("path") == CONTROL_WORKFLOW and workflow.get("state") == "active",
             "DUAL_SUITE_PROVENANCE_WORKFLOW")
    raw_workflow = _contents_bytes(obs["workflow_source"], CONTROL_WORKFLOW)
    _require(obs["workflow_source"]["sha"] == trust["workflow_blob_sha"]
             and digest(raw_workflow) == trust["workflow_sha256"], "DUAL_SUITE_PROVENANCE_WORKFLOW_PIN")
    raw_plan = _contents_bytes(obs["plan_source"], POLICY)
    _require(canonical_digest(rest.load_unique_json(raw_plan)) == trust["plan_sha256"],
             "DUAL_SUITE_PROVENANCE_PLAN_PIN")
    return paths, obs, raw_workflow


def _same_run_artifact_metadata(client, paths, obs, *, expected, trust, issuer_window, artifact_pins=None):
    """Resolve the unique immutable receipt artifact, using R163's identity."""
    from copy import deepcopy
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    prefix = f"/repos/{REPO}"
    name = f"rc6-control-ci-partition-{expected['run_id']}-{expected['run_attempt']}-{expected['candidate_sha']}"
    artifact_id = rest._select_attempt_artifact(obs["listing"], name)["id"]
    if artifact_pins is not None:
        _require(artifact_id == artifact_pins["artifact_id"], "DUAL_SUITE_PROVENANCE_ARTIFACT_PIN")
    paths["artifact"] = f"{prefix}/actions/artifacts/{artifact_id}"
    obs["artifact"] = deepcopy(client.get_json(paths["artifact"]))
    _require(type(obs["artifact"]) is dict and _positive_int(obs["artifact"].get("id"))
             and obs["artifact"]["id"] == artifact_id, "DUAL_SUITE_PROVENANCE_ARTIFACT_ID")
    # For dispatch on main, GitHub links artifact metadata to the run's
    # main SHA, NOT necessarily the candidate input. Bind candidate below.
    artifact_id, zip_digest, size = rest._artifact_identity(
        obs["listing"], obs["artifact"], name=name, sha=trust["main_sha"],
        run_id=expected["run_id"], attempt_window=issuer_window)
    _require(0 < size <= MAX_CONTROL_RECEIPT, "DUAL_SUITE_PROVENANCE_ZIP_LIMIT")
    if artifact_pins is not None:
        # R163 validates detail identity and temporal window. V2 additionally
        # refuses differing typed projections (including the list run link)
        # and binds the external immutable issuer pins before downloading.
        listed, detail = rest._select_attempt_artifact(obs["listing"], name), obs["artifact"]
        fields = ("id", "name", "expired", "size_in_bytes", "digest", "workflow_run",
                  "created_at", "updated_at")
        _require(all(key in listed and key in detail
                     and canonical_digest(listed[key]) == canonical_digest(detail[key])
                     for key in fields)
                 and all(type(row["workflow_run"].get("id")) is int
                         and row["workflow_run"]["id"] == expected["run_id"]
                         and row["workflow_run"].get("head_sha") == trust["main_sha"]
                         for row in (listed, detail)), "DUAL_SUITE_PROVENANCE_ARTIFACT_PROJECTION")
        _require(artifact_id == artifact_pins["artifact_id"]
                 and size == artifact_pins["artifact_size_bytes"]
                 and "sha256:" + zip_digest == artifact_pins["artifact_digest"],
                 "DUAL_SUITE_PROVENANCE_ARTIFACT_PIN")
    return artifact_id, zip_digest, size


def _same_run_reobserve(client, paths, obs):
    # Canonical fingerprints preserve JSON types (True != 1) and snapshot
    # identity. Recheck every distinct endpoint, with attempt/run/main last.
    baseline = {paths[key]: canonical_digest(obs[key]) for key in paths}
    last = (paths["attempt"], paths["run"], paths["main"])
    final = [path for path in baseline if path not in last] + list(last)
    _require(all(canonical_digest(client.get_json(path)) == baseline[path] for path in final),
             "DUAL_SUITE_PROVENANCE_REST_RACE")


def verify_same_run_control_provenance(client, *, plan, expected, trust):
    """Independent protected-main exact-Predeploy REST/ZIP proposed contract.

    Production caller MUST be an independently reviewed, fixed trusted-base
    verifier using R163 GitHubReadOnlyREST, on the separate consumer runner
    after immutable issuer upload. Trust pins (reviewed main SHA/tree,
    workflow blob+SHA256, approved plan digest and consumer job identity)
    MUST be acquired independently, not from candidate source, workflow
    inputs, a JSON receipt, or a fake client. No caller or issuer is currently
    enabled. This verifies metadata/bytes/shape only: not actual physical
    execution, credential exclusivity, release admission or runtime. The
    existing release_receipt_blocked remains unconditional under the plan.
    """
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    try:
        _same_run_expected(plan, expected, trust)
        paths, obs, _ = _same_run_rest_observations(client, expected=expected, trust=trust)
        job_ids, issuer_window = _verify_same_run_rows(obs["run"], obs["attempt"], obs["jobs"], expected, trust)
        artifact_id, zip_digest, size = _same_run_artifact_metadata(
            client, paths, obs, expected=expected, trust=trust, issuer_window=issuer_window)
        receipt, receipt_digest = _same_run_receipt_bytes(client.get_zip(artifact_id), size, zip_digest)
        shape = validate_receipt_shape(plan, receipt, expected)
        _same_run_reobserve(client, paths, obs)
        return {**shape, "status": "SAME_RUN_REST_AND_BYTES_MATCH_ONLY",
                "run_id": expected["run_id"], "run_attempt": expected["run_attempt"],
                "control_job_ids": job_ids, "artifact_id": artifact_id,
                "artifact_digest": "sha256:" + zip_digest, "receipt_sha256": receipt_digest,
                "physical_custody_certified": False, "release_authority": False}
    except PartitionHold:
        raise
    except (rest.PostrunEvidenceRed, ValueError, KeyError, TypeError, OSError, AttributeError,
            OverflowError, RecursionError):
        raise PartitionHold("DUAL_SUITE_PROVENANCE_REST_OR_BYTES_REJECTED") from None


def _preconsumer_trust(plan, expected, trust):
    # Distinct envelope; no legacy fallback, no pins obtained from the receipt
    # itself. Topology owns role/phase validation. Validate enough here to
    # construct the exact bounded REST URLs before any I/O.
    common = {"main_sha", "main_tree_sha", "workflow_id", "workflow_blob_sha",
              "workflow_sha256", "plan_sha256"}
    _require(type(trust) is dict and set(trust) == {"schema", "topology", "issuer_artifact"}
             and trust["schema"] == "rc6.control-preconsumer-trust.v2", "DUAL_SUITE_PRECONSUMER_TRUST")
    topology, artifact = trust["topology"], trust["issuer_artifact"]
    _require(type(topology) is dict and set(topology) == common | {"schema", "identity", "role_job_ids"}
             and topology["schema"] == CONTROL_TOPOLOGY_V2_TRUST_SCHEMA
             and type(topology["role_job_ids"]) is dict
             and type(expected) is dict and type(expected.get("run_attempt")) is int
             and expected["run_attempt"] == 1
             and _positive_int(expected.get("run_id")) and expected["run_id"] < 2**63,
             "DUAL_SUITE_PRECONSUMER_TOPOLOGY_PIN")
    _same_run_expected(plan, expected, {**{key: topology[key] for key in common},
                                       "consumer_job_id": topology["role_job_ids"]["CONSUMER"]})
    _require(type(artifact) is dict
             and set(artifact) == {"artifact_id", "artifact_size_bytes", "artifact_digest", "receipt_sha256"}
             and _positive_int(artifact["artifact_id"]) and artifact["artifact_id"] < 2**63
             and _positive_int(artifact["artifact_size_bytes"])
             and artifact["artifact_size_bytes"] <= MAX_CONTROL_RECEIPT
             and type(artifact["artifact_digest"]) is str and artifact["artifact_digest"].startswith("sha256:")
             and _nonzero_sha(artifact["artifact_digest"][7:], DIGEST)
             and _nonzero_sha(artifact["receipt_sha256"], DIGEST), "DUAL_SUITE_PRECONSUMER_ARTIFACT_PIN")
    return topology, artifact


def verify_same_run_control_provenance_v2(client, *, plan, expected, trust):
    """Observe exact first-attempt PRE_CONSUMER topology and issuer ZIP, HOLD.

    Independently reviewed protected-main caller/receiver must supply all
    external pins: topology (including role IDs), immutable issuer artifact ID,
    ZIP size/SHA256 and raw receipt SHA256. Pins cannot be self-derived from
    the candidate, workflow inputs or receipt bytes being checked. R163 is the
    intended bounded read-only transport; it does not certify the caller,
    runtime runner identity, independent custody or actual uploader. The
    artifact's observed window is the ISSUER job, not uploader authentication.
    No current workflow invokes this, and it never authorizes build, release,
    deployment or application exclusions. Existing unconditional HOLD remains.
    """
    from copy import deepcopy
    import tempfile
    from scripts import rc6_r163_trusted_postrun_byte_audit as rest
    try:
        plan, expected, trust = deepcopy(plan), deepcopy(expected), deepcopy(trust)
        pins, artifact_pins = _preconsumer_trust(plan, expected, trust)
        paths, obs, raw_workflow = _same_run_rest_observations(client, expected=expected, trust=pins)
        topology = verify_same_run_topology_v2(
            plan=plan, expected=expected, trust=pins, workflow_source=raw_workflow,
            run=obs["run"], attempt=obs["attempt"], jobs=obs["jobs"], observation_phase="PRE_CONSUMER")
        issuer_window = tuple(rest._utc_timestamp(value, "DUAL_SUITE_PRECONSUMER_ISSUER_TIME")
                              for value in topology["issuer_window"])
        artifact_id, zip_digest, size = _same_run_artifact_metadata(
            client, paths, obs, expected=expected, trust=pins, issuer_window=issuer_window,
            artifact_pins=artifact_pins)
        # Existing R163 bounded stream; actual response cannot exceed receipt
        # budget, even if metadata understated its size. Never extract paths.
        with tempfile.TemporaryFile(mode="w+b") as target:
            client.download_zip_into(artifact_id, target, expected_size=size, max_bytes=MAX_CONTROL_RECEIPT)
            target.seek(0)
            receipt, receipt_digest = _same_run_receipt_bytes(target.read(MAX_CONTROL_RECEIPT + 1),
                                                             size, zip_digest)
        _require(receipt_digest == artifact_pins["receipt_sha256"], "DUAL_SUITE_PRECONSUMER_RECEIPT_PIN")
        shape = validate_receipt_shape(plan, receipt, expected)
        _same_run_reobserve(client, paths, obs)
        return {**topology, **shape, "schema": "rc6.control-preconsumer-provenance.v2",
                "status": "SAME_RUN_TOPOLOGY_V2_REST_AND_RECEIPT_BYTES_MATCH_ONLY",
                "archive_bytes_verified": True, "receipt_bytes_verified": True,
                "artifact_id": artifact_id, "artifact_digest": "sha256:" + zip_digest,
                "artifact_size_bytes": size, "receipt_sha256": receipt_digest,
                "same_run_artifact_verified": False, "physical_custody_certified": False,
                "release_authority": False, "artifact_admission": False,
                "application_exclusions_activated": False, "runtime_authority": False, "automatic_go": False}
    except PartitionHold:
        raise
    except (rest.PostrunEvidenceRed, ValueError, KeyError, TypeError, OSError, AttributeError,
            OverflowError, RecursionError):
        raise PartitionHold("DUAL_SUITE_PRECONSUMER_REST_OR_BYTES_REJECTED") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--generate-local", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.generate_local:
            expected = build_plan(args.repo_root)
            (args.repo_root / POLICY).write_text(json.dumps(expected, indent=2, sort_keys=True) + "\n")
        print(json.dumps(verify_source(args.repo_root), sort_keys=True))
    except PartitionHold as exc:
        print(str(exc))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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
    for name, expected in scope._RESTORED_PRODUCT_BLOBS.items():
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
        _require(deployment["release_authority_state"] == "SOURCE_BRIDGE_HOLD"
                 and deployment["canonical_release_ref"] is None, "DUAL_SUITE_SOURCE_HOLD_REQUIRED")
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
        obs = {key: client.get_json(path) for key, path in paths.items()}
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
        job_ids, issuer_window = _verify_same_run_rows(obs["run"], obs["attempt"], obs["jobs"], expected, trust)
        name = f"rc6-control-ci-partition-{expected['run_id']}-{expected['run_attempt']}-{expected['candidate_sha']}"
        artifact_id = rest._select_attempt_artifact(obs["listing"], name)["id"]
        paths["artifact"] = f"{prefix}/actions/artifacts/{artifact_id}"
        obs["artifact"] = client.get_json(paths["artifact"])
        _require(type(obs["artifact"]) is dict and _positive_int(obs["artifact"].get("id"))
                 and obs["artifact"]["id"] == artifact_id, "DUAL_SUITE_PROVENANCE_ARTIFACT_ID")
        # For dispatch on main, GitHub links artifact metadata to the run's
        # main SHA, NOT necessarily the candidate input. Bind candidate below.
        artifact_id, zip_digest, size = rest._artifact_identity(
            obs["listing"], obs["artifact"], name=name, sha=trust["main_sha"],
            run_id=expected["run_id"], attempt_window=issuer_window)
        _require(0 < size <= MAX_CONTROL_RECEIPT, "DUAL_SUITE_PROVENANCE_ZIP_LIMIT")
        receipt, receipt_digest = _same_run_receipt_bytes(client.get_zip(artifact_id), size, zip_digest)
        shape = validate_receipt_shape(plan, receipt, expected)
        # Rerun, moved main, changed source, artifact or jobs during fetch:
        # refuse stale evidence (including transient API inconsistency).
        # Recheck mutable run/attempt and main ref last, so a slow contents
        # request does not leave their final read unnecessarily stale.
        final_keys = [key for key in paths if key not in {"run", "attempt", "main"}]
        final_keys.extend(("attempt", "run", "main"))
        _require(all(client.get_json(paths[key]) == obs[key] for key in final_keys),
                 "DUAL_SUITE_PROVENANCE_REST_RACE")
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

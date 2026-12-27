#!/usr/bin/env python3
"""Source-only validation of the proposed main application/control CI split.

Not a release gate. This module does not alter collection, load credentials,
request GitHub or grant exclusions. A future trusted exact-Predeploy job must
admit an independently custody-bound execution receipt before changing policy.
"""
from __future__ import annotations

import argparse
import ast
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
    """Exact declared test identities and source spans, independent of AST ABI.

    Python 3.12 adds empty type_params to FunctionDef/ClassDef; hashing
    ast.dump() made the very same source compare differently on 3.11.
    Hash complete original source lines (including decorators), not the
    interpreter-specific AST serialization. Parse the control grammar.
    """
    try:
        tree = ast.parse(data, filename=path, feature_version=(3, 11))
    except (SyntaxError, ValueError, TypeError):
        raise PartitionHold("DUAL_SUITE_TEST_DEFINITION_UNVERIFIED") from None
    names = {}
    lines = data.splitlines(keepends=True)
    def visit(nodes, prefix):
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                visit(node.body, prefix + node.name + "::")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
                key = path + "::" + prefix + node.name
                _require(key not in names, "DUAL_SUITE_DUPLICATE_TEST_DEFINITION")
                first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                last = node.end_lineno
                _require(isinstance(first, int) and isinstance(last, int)
                         and 1 <= first <= last <= len(lines),
                         "DUAL_SUITE_TEST_SPAN_UNVERIFIED")
                names[key] = digest(b"".join(lines[first - 1:last]))
    visit(tree.body, "")
    return names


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
    stable = ("control_manifest_sha256", "product_retired_contracts_sha256",
              "application_discovery", "product_shared_preserved", "future_control")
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
            _require(row["source_blob"] == old.get(path), "DUAL_SUITE_HISTORICAL_NODE_CHANGED")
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


def validate_receipt_shape(plan, receipt, expected):
    """Validate equality to independently supplied identity, not authenticity.

    `expected` must eventually come from the fixed trusted GitHub run/job API
    and same-run immutable artifact custody. This function cannot prove that
    provenance and intentionally returns no release or exclusion authority.
    """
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
                     p["collected"] == p["executed"] > 0 and p["failed"] == p["errors"] == p["skipped"] == 0 and
                     isinstance(p["collected_nodeids_sha256"], str) and DIGEST.fullmatch(p["collected_nodeids_sha256"]) and
                     p["collected_nodeids_sha256"] == p["executed_nodeids_sha256"], "DUAL_SUITE_RECEIPT_PARTITION_RED")
    except (KeyError, TypeError, AttributeError):
        raise PartitionHold("DUAL_SUITE_RECEIPT_SCHEMA") from None
    return {"status": "RECEIPT_SHAPE_MATCH_ONLY", "trusted_provenance": "NO_VERIFICADO",
            "application_exclusions_activated": False, "artifact_admission": False,
            "runtime_authority": False, "automatic_go": False}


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

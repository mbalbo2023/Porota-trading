"""RC6 static first-party import inventory; never executes product code.

This is a conservative possible-import graph, not a runtime trace.
Conditional imports count; nonliteral dynamic imports are reported.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from fnmatch import fnmatchcase
import json
import hashlib
from pathlib import Path
import re
import tokenize

POLICY = Path("ops/policy/rc6-architecture-import-debt-v1.json")
SCHEMA = "rc6.architecture-import-debt.v2"
# Same scope in checkout and immutable /app: no dependency on .git.
EXCLUDED = frozenset({"tests", "docs", "data", "build", "dist", "venv",
                      "model_cache", "sre_vector_db", "__pycache__", "htmlcov"})
PAPER_OWNERS = frozenset({"PAPER_ENGINE", "PAPER_COMPOSITION"})
PROTECTED_OWNERS = PAPER_OWNERS | {"POSTCLOSE_AUTHORITY", "POSTCLOSE_COMPOSITION"}
MAIN_CONTROL_SOURCE = "5116bd6a51f06c34d5d238bc8ab5fae019e026ee"
MAIN_CONTROL_TREE = "303f21ea304929bf3fdae3e903a46b1ecbe157f9"


def source_files(root):
    def walk(directory):
        for path in sorted(directory.iterdir(), key=lambda p: p.name):
            if (path.name.startswith(".") or path.name in {"tests", "__pycache__"}
                    or (directory == root and path.name in EXCLUDED)):
                continue
            if path.is_symlink():
                if path.suffix == ".py" or path.is_dir():
                    raise ValueError("ARCHITECTURE_SOURCE_ALIAS:" + path.relative_to(root).as_posix())
                continue
            if path.is_dir():
                if not (path / "pyvenv.cfg").exists():
                    yield from walk(path)
            elif path.suffix == ".py" and not path.name.startswith("test_"):
                yield path.relative_to(root).as_posix()
    return tuple(walk(root))


def module_name(path):
    parts = path.removesuffix(".py").split("/")
    if parts[0] == "src":
        parts.pop(0)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def ownership(path, policy):
    for rule in policy["ownership_rules"]:
        if rule.get("root_only", False) and "/" in path:
            continue
        if any(fnmatchcase(path, pattern) for pattern in rule["patterns"]):
            return rule["owner"]
    return "REVIEW_REQUIRED"


def inventory(root, policy, *, package_initializers=None):
    """Deterministic explicit possible-import edges and dynamic sites.

    Optionally collect parent package initializers in a separate graph;
    Python may execute them even for an aliased or failed leaf import.
    Keep the historical explicit graph unchanged for SCC/direct receipts.
    """
    root = Path(root)
    paths = source_files(root)
    by_module = {}
    for path in paths:
        module = module_name(path)
        if not module or module in by_module:
            raise ValueError("ARCHITECTURE_MODULE_PATH_AMBIGUOUS:" + path)
        by_module[module] = path
    owners = {path: ownership(path, policy) for path in paths}
    edges = set()
    unresolved = Counter()
    for path in paths:
        module = module_name(path)
        package = module if path.endswith("/__init__.py") else module.rpartition(".")[0]
        with tokenize.open(root / path) as stream:
            tree = ast.parse(stream.read(), filename=path)

        def add_initializers(target):
            if package_initializers is not None:
                parts = target.split(".")
                for length in range(1, len(parts)):
                    parent = by_module.get(".".join(parts[:length]))
                    if parent is not None and parent != path and parent.endswith("/__init__.py"):
                        package_initializers.add((path, parent))

        # A PAPER module can be imported or launched with -m by a caller
        # outside the scanned graph. Its own package can run first even
        # when the module contains no literal imports.
        if owners[path] in PAPER_OWNERS:
            add_initializers(module)

        def add(name, *, absolute=True):
            # A directly invoked script may resolve sibling modules as well.
            # Record both possible targets, rather than inventing sys.path.
            names = {name}
            if absolute and name and module.startswith("scripts."):
                names.add(package + "." + name)
            for target in names:
                found = by_module.get(target)
                if found is not None and found != path:
                    edges.add((path, found))
                add_initializers(target)

        def relative(name, level):
            if level == 0:
                return name
            parts = package.split(".") if package else []
            if level > len(parts):
                unresolved[(path, "RELATIVE_IMPORT_OUTSIDE_PACKAGE")] += 1
                return None
            prefix = ".".join(parts[:len(parts) - level + 1])
            return ".".join(filter(None, (prefix, name)))

        importlib_names = {"importlib"}
        import_module_names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                importlib_names.update(a.asname or a.name for a in node.names if a.name == "importlib")
            elif isinstance(node, ast.ImportFrom) and node.module == "importlib" and node.level == 0:
                import_module_names.update(a.asname or a.name for a in node.names if a.name == "import_module")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                target = relative(node.module or "", node.level)
                if target is None:
                    continue
                add(target, absolute=node.level == 0)
                # Explicit local submodule may load via from package import x.
                for alias in node.names:
                    if alias.name != "*":
                        add(".".join(filter(None, (target, alias.name))), absolute=node.level == 0)
            elif isinstance(node, ast.Call):
                function = node.func
                kind = None
                if isinstance(function, ast.Name):
                    if function.id == "__import__":
                        kind = "__import__"
                    elif function.id in import_module_names:
                        kind = "importlib.import_module"
                elif (isinstance(function, ast.Attribute) and function.attr == "import_module"
                      and isinstance(function.value, ast.Name) and function.value.id in importlib_names):
                    kind = "importlib.import_module"
                if kind:
                    arg = node.args[0] if node.args else next(
                        (kw.value for kw in node.keywords if kw.arg == "name"), None)
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and not arg.value.startswith("."):
                        add(arg.value)
                    else:
                        unresolved[(path, kind)] += 1
    return owners, edges, unresolved


def cyclic_groups(owners, edges):
    """Tarjan SCCs of possible source imports; self-imports are omitted."""
    adjacency = {path: [] for path in owners}
    for source, target in sorted(edges):
        adjacency[source].append(target)
    indexes, low, stack, on_stack, groups = {}, {}, [], set(), []

    def visit(path):
        indexes[path] = low[path] = len(indexes)
        stack.append(path)
        on_stack.add(path)
        for target in adjacency[path]:
            if target not in indexes:
                visit(target)
                low[path] = min(low[path], low[target])
            elif target in on_stack:
                low[path] = min(low[path], indexes[target])
        if low[path] == indexes[path]:
            group = []
            while True:
                item = stack.pop()
                on_stack.remove(item)
                group.append(item)
                if item == path:
                    break
            if len(group) > 1:
                members = set(group)
                groups.append((tuple(sorted(group)), tuple(sorted(
                    (a, b) for a in members for b in adjacency[a] if b in members))))

    for path in adjacency:
        if path not in indexes:
            visit(path)
    return tuple(sorted(groups))


def paper_reachable_unresolved_neutral(owners, edges, unresolved):
    """Recognized unresolved imports reachable through any PAPER bridge.

    The strict zero baseline does not claim to recognize all Python
    reflection. The separate postclose authority guard consumes this same
    inventory, including package-initializer edges, with no path exceptions.
    """
    adjacency = defaultdict(set)
    for source, target in edges:
        adjacency[source].add(target)
    reached = {path for path, owner in owners.items() if owner in PAPER_OWNERS}
    pending = list(reached)
    while pending:
        for target in adjacency[pending.pop()]:
            if target not in reached:
                reached.add(target)
                pending.append(target)
    return sorted((path, kind, count) for (path, kind), count in unresolved.items()
                  if path in reached and owners[path] not in PAPER_OWNERS
                  and kind in {"__import__", "importlib.import_module"})


def _exact_path(path):
    return (isinstance(path, str) and path.endswith(".py")
            and not any(char in path for char in "*?[]\\")
            and all(part not in {"", ".", ".."} for part in path.split("/")))


def compare(root, policy, *, detail=False):
    initializers = set()
    owners, edges, unresolved = inventory(root, policy, package_initializers=initializers)
    actual_groups = cyclic_groups(owners, edges)
    actual_cycles = {edge for _, group in actual_groups for edge in group}
    allowed_cycles = {tuple(edge) for item in policy["cycle_debt"] for edge in item["edges"]}
    # Inherited control-plane SCCs were independently reproduced on old main.
    # Their allowance is distinct from product debt and pins every source byte.
    control_groups = policy.get("inherited_control_cycle_debt", [])
    control_drift = []
    for item in control_groups:
        allowed_cycles.update(tuple(edge) for edge in item["edges"])
        for path, expected in item["sha256"].items():
            file = Path(root) / path
            if (owners.get(path) != "HOST_CONTROL" or not file.is_file()
                    or file.is_symlink() or hashlib.sha256(file.read_bytes()).hexdigest() != expected):
                control_drift.append(path)
    unresolved_neutral = paper_reachable_unresolved_neutral(owners, edges | initializers, unresolved)
    actual_dynamic = {key: count for key, count in unresolved.items()
                      if owners[key[0]] in PROTECTED_OWNERS}
    protected = {path: owner for path, owner in owners.items() if owner in PROTECTED_OWNERS}
    allowed_dynamic = {(item["path"], item["kind"]): item["count"]
                       for item in policy["engine_dynamic_debt"]}
    pinned = policy.get("protected_owner_pins", protected)
    issues = {
        "new_cyclic_edges": sorted(actual_cycles - allowed_cycles),
        "inherited_control_blob_drift": sorted(control_drift),
        "paper_reachable_unresolved_neutral_sites": unresolved_neutral,
        "protected_owner_drift": sorted((path, pinned.get(path), protected.get(path))
                     for path in set(pinned) | set(protected) if pinned.get(path) != protected.get(path)),
        "new_engine_dynamic_sites": sorted((path, kind, count) for (path, kind), count
                                           in actual_dynamic.items()
                                           if count > allowed_dynamic.get((path, kind), 0)),
        # Retire debt entries in the same reviewed change as their removal;
        # otherwise a reintroduced edge could pass without review.
        "retired_cyclic_edges": sorted(allowed_cycles - actual_cycles),
        "retired_engine_dynamic_sites": sorted((path, kind, count) for (path, kind), count
                                                in allowed_dynamic.items()
                                                if count > actual_dynamic.get((path, kind), 0)),
    }
    receipt = {
        "schema": "rc6.architecture-import-inventory.v2",
        "scope": "STATIC_FIRST_PARTY_POSSIBLE_IMPORTS_NOT_RUNTIME_CLOSURE",
        "status": "REVIEW_REQUIRED" if any(issues.values()) else "PASS",
        "modules": len(owners),
        "edges": len(edges),
        "owners": dict(sorted(Counter(owners.values()).items())),
        "layer_edges": [
            {"from": a, "to": b, "count": count}
            for (a, b), count in sorted(Counter((owners[a], owners[b]) for a, b in edges).items())
        ],
        "cycles": len(actual_groups),
        "inherited_control_cycles": len(control_groups),
        "inherited_control_cycle_edges": sum(len(item["edges"]) for item in control_groups),
        "cycle_members": sum(len(group) for group, _ in actual_groups),
        "cyclic_edges": len(actual_cycles),
        "implicit_package_edge_count": len(initializers - edges),
        "protected_owned_modules": len(protected),
        "paper_reachable_unresolved_neutral_sites": sum(count for _, _, count in unresolved_neutral),
        "unresolved_dynamic_sites": [
            {"path": path, "kind": kind, "count": count}
            for (path, kind), count in sorted(unresolved.items())
        ],
        "issues": issues,
    }
    if detail:
        receipt["module_inventory"] = [{"path": path, "owner": owner} for path, owner in sorted(owners.items())]
        receipt["import_edges"] = sorted(edges)
        receipt["possible_implicit_package_edges"] = sorted(initializers - edges)
    return receipt


def _unique_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("ARCHITECTURE_DEBT_JSON_KEY_DUPLICATED")
        values[key] = value
    return values


def load_policy(root):
    policy = json.loads((Path(root) / POLICY).read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    required = {"schema", "baseline_source_sha", "baseline_tree", "scope", "ownership_rules",
                "cycle_debt", "engine_dynamic_debt", "inherited_control_cycle_debt", "protected_owner_pins"}
    if (not isinstance(policy, dict) or set(policy) != required or policy.get("schema") != SCHEMA
            or any(not isinstance(policy.get(field), str) or not re.fullmatch(r"[0-9a-f]{40}", policy[field])
                   for field in ("baseline_source_sha", "baseline_tree"))
            or not isinstance(policy.get("scope"), str) or not policy["scope"]):
        raise ValueError("ARCHITECTURE_DEBT_SCHEMA")
    ids = []
    for key in ("ownership_rules", "cycle_debt", "engine_dynamic_debt", "inherited_control_cycle_debt"):
        values = policy[key]
        if not isinstance(values, list):
            raise ValueError("ARCHITECTURE_DEBT_POLICY")
        for item in values:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                    or not isinstance(item.get("reason"), str) or not item["reason"]):
                raise ValueError("ARCHITECTURE_DEBT_ID_OR_RATIONALE")
            ids.append(item["id"])
    if len(ids) != len(set(ids)):
        raise ValueError("ARCHITECTURE_DEBT_ID_DUPLICATED")
    for rule in policy["ownership_rules"]:
        if (not isinstance(rule.get("owner"), str) or not rule["owner"]
                or not isinstance(rule.get("patterns"), list) or not rule["patterns"]
                or type(rule.get("root_only", False)) is not bool
                or any(not isinstance(pattern, str) or not pattern for pattern in rule["patterns"])):
            raise ValueError("ARCHITECTURE_OWNERSHIP_RULE_INVALID")
    pinned = policy["protected_owner_pins"]
    if (not isinstance(pinned, dict)
            or any(not _exact_path(path) or not isinstance(owner, str) or owner not in PROTECTED_OWNERS or ownership(path, policy) != owner
                   for path, owner in pinned.items())):
        raise ValueError("ARCHITECTURE_PROTECTED_OWNER_INVALID")

    def validated_edges(group):
        members, edges = group.get("members"), group.get("edges")
        if (not isinstance(members, list) or len(members) < 2
                or any(not _exact_path(member) for member in members) or len(set(members)) != len(members)
                or not isinstance(edges, list) or not edges
                or any(not isinstance(edge, list) or len(edge) != 2
                       or any(not _exact_path(path) for path in edge) or edge[0] == edge[1] for edge in edges)):
            raise ValueError("ARCHITECTURE_DEBT_EDGE_INVALID")
        if {path for edge in edges for path in edge} != set(members):
            raise ValueError("ARCHITECTURE_CYCLE_DEBT_INVALID")
        return [tuple(edge) for edge in edges]

    all_cycles = []
    for group in policy["cycle_debt"]:
        all_cycles.extend(validated_edges(group))
    for group in policy["inherited_control_cycle_debt"]:
        group_edges = validated_edges(group)
        members = set(group["members"])
        fingerprints = group.get("sha256")
        if (group.get("source_sha") != MAIN_CONTROL_SOURCE or group.get("source_tree") != MAIN_CONTROL_TREE
                or not isinstance(fingerprints, dict) or set(fingerprints) != members
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in fingerprints.values())
                or any(ownership(path, policy) != "HOST_CONTROL" for path in members)):
            raise ValueError("ARCHITECTURE_INHERITED_CONTROL_DEBT_INVALID")
        all_cycles.extend(group_edges)
    dynamics = []
    for item in policy["engine_dynamic_debt"]:
        if (not _exact_path(item.get("path")) or ownership(item["path"], policy) not in PROTECTED_OWNERS
                or item.get("kind") not in {"__import__", "importlib.import_module", "RELATIVE_IMPORT_OUTSIDE_PACKAGE"}
                or type(item.get("count")) is not int or item["count"] <= 0):
            raise ValueError("ARCHITECTURE_DYNAMIC_DEBT_INVALID")
        dynamics.append((item["path"], item["kind"]))
    if any(len(items) != len(set(items)) for items in (all_cycles, dynamics)):
        raise ValueError("ARCHITECTURE_DEBT_DUPLICATED")
    return policy



def redundancy_inventory(root):
    """Optional offhost exact clone census; never a deletion-authority signal.

    Use the architecture guard's existing first-party source scope. No imports
    of product modules, no approximate similarity, no execution or filesystem
    mutation. Distinct files only; class/function scope is not proof of
    equivalent runtime context.
    """
    root = Path(root)
    content, syntax, functions = defaultdict(list), defaultdict(list), defaultdict(list)
    threshold = 100
    paths = source_files(root)

    def fingerprint(tree):
        return hashlib.sha256(ast.dump(tree, include_attributes=False).encode()).hexdigest()

    for path in paths:
        file = root / path
        raw = file.read_bytes()
        content[hashlib.sha256(raw).hexdigest()].append(path)
        tree = ast.parse(raw, filename=path)
        syntax[fingerprint(tree)].append(path)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            nodes = sum(1 for _ in ast.walk(node))
            if nodes >= threshold:
                functions[fingerprint(node)].append({
                    "path": path, "function": node.name, "line": node.lineno,
                    "ast_nodes": nodes,
                })

    def groups(mapping):
        return [sorted(members) for _, members in sorted(mapping.items())
                if len(members) > 1]

    return {
        "scope": "STATIC_EXACT_FIRST_PARTY_SOURCE_NOT_DELETION_AUTHORITY",
        "source_files": len(paths),
        "min_function_ast_nodes": threshold,
        "identical_content_groups": groups(content),
        "identical_file_ast_groups": groups(syntax),
        "identical_function_ast_groups": [
            sorted(members, key=lambda row: (row["path"], row["line"]))
            for _, members in sorted(functions.items())
            if len({row["path"] for row in members}) > 1
        ],
        "deletion_authority": False,
        "runtime_authority": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--detail", action="store_true", help="Include per-path owners and possible edges")
    parser.add_argument("--redundancy", action="store_true", help="Optional exact clone census (no deletion authority)")
    args = parser.parse_args(argv)
    receipt = compare(args.root, load_policy(args.root), detail=args.detail)
    if args.redundancy:
        receipt["redundancy"] = redundancy_inventory(args.root)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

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
SCHEMA = "rc6.architecture-import-debt.v1"
FRONTIER_POLICY = Path("ops/policy/rc6-paper-shadow-frontier-debt-v1.json")
FRONTIER_SCHEMA = "rc6.paper-shadow-first-frontier-debt.v1"
FRONTIER_METHOD = "FIRST_BOUNDARY_PLUS_PACKAGE_INITIALIZERS_AND_PACKAGED_PAPER_ROOTS_V1"
FRONTIER_SOURCE = "e3d1e6737028aacec4e3277d3c851ad3225f39e1"
FRONTIER_TREE = "f67f76a485e13a3b9e8fa50e5ad7cfd5f2ffe5c3"
# Same scope in checkout and immutable /app: no dependency on .git.
EXCLUDED = frozenset({"tests", "docs", "data", "build", "dist", "venv",
                      "model_cache", "sre_vector_db", "__pycache__", "htmlcov"})
PAPER_OWNERS = frozenset({"PAPER_ENGINE", "PAPER_COMPOSITION"})
SHADOW_OWNER = "SHADOW_ENGINE"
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


def paper_shadow_edges(owners, edges):
    return {edge for edge in edges
            if owners[edge[0]] in PAPER_OWNERS and owners[edge[1]] == SHADOW_OWNER}


def paper_shadow_frontier(owners, edges):
    """First SHADOW entry in the possible-import graph, not runtime execution.

    A root traverses any non-SHADOW owner. It stops at the first SHADOW
    module on each path. Reverse reachability prunes paths that cannot enter
    SHADOW; exact per-root nodes and union edges ratchet the whole corridor
    without enumerating paths or allowing a new neutral hop to an old target.
    """
    adjacency, reverse = defaultdict(set), defaultdict(set)
    frontier_sources = set()
    for source, target in edges:
        if owners[source] == SHADOW_OWNER:
            continue
        adjacency[source].add(target)
        if owners[target] == SHADOW_OWNER:
            frontier_sources.add(source)
        else:
            reverse[target].add(source)
    reaches_boundary = set(frontier_sources)
    pending = list(frontier_sources)
    while pending:
        for previous in reverse[pending.pop()]:
            if previous not in reaches_boundary:
                reaches_boundary.add(previous)
                pending.append(previous)
    boundaries, corridor_edges, corridor_reach = set(), set(), set()
    for origin in reaches_boundary:
        if owners[origin] not in PAPER_OWNERS:
            continue
        reached = {origin}
        pending = [origin]
        while pending:
            source = pending.pop()
            corridor_reach.add((origin, source))
            for target in adjacency[source]:
                if owners[target] == SHADOW_OWNER:
                    boundaries.add((origin, source, target))
                elif target in reaches_boundary:
                    corridor_edges.add((source, target))
                    if target not in reached:
                        reached.add(target)
                        pending.append(target)
    return boundaries, corridor_edges, corridor_reach


def paper_reachable_unresolved_neutral(owners, edges, unresolved):
    """Recognized unresolved import sites reachable before any SHADOW module.

    Existing engine_dynamic_debt covers PAPER/SHADOW owners themselves.
    A non-engine bridge must not introduce an unresolved import which could
    conceal the target. This is a strict zero baseline, not a general ban on
    Python reflection or a claim to recognize every dynamic loader.
    """
    adjacency = defaultdict(set)
    for source, target in edges:
        if owners[source] != SHADOW_OWNER and owners[target] != SHADOW_OWNER:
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


def frontier_debt_sets(debt):
    boundaries = {(origin, source, target)
                  for record in debt.get("groups", [])
                  for origin in record["origins"]
                  for source, target in record["first_edges"]}
    corridor_reach = {(origin, node)
                      for record in debt.get("groups", [])
                      for origin in record["origins"]
                      for node in record["corridor_nodes"]}
    return boundaries, {tuple(edge) for edge in debt.get("corridor_edges", [])}, corridor_reach


def _exact_path(path):
    return (isinstance(path, str) and path.endswith(".py")
            and not any(char in path for char in "*?[]\\")
            and all(part not in {"", ".", ".."} for part in path.split("/")))


def validate_frontier_debt(debt, policy):
    """Require explicit pinned path identities; never a wildcard owner allowlist."""
    if (not isinstance(debt, dict) or debt.get("schema") != FRONTIER_SCHEMA
            or debt.get("id") != "ARCH-PAPER-SHADOW-FIRST-FRONTIER-001"
            or debt.get("method") != FRONTIER_METHOD
            or debt.get("baseline_source_sha") != FRONTIER_SOURCE
            or debt.get("baseline_tree") != FRONTIER_TREE
            or not isinstance(debt.get("reason"), str) or not debt["reason"]
            or not isinstance(debt.get("owners"), dict)
            or not isinstance(debt.get("groups"), list)
            or not isinstance(debt.get("corridor_edges"), list)):
        raise ValueError("ARCHITECTURE_FRONTIER_DEBT_SCHEMA")
    pinned = debt["owners"]
    if any(not _exact_path(path) or owner != ownership(path, policy)
           for path, owner in pinned.items()):
        raise ValueError("ARCHITECTURE_FRONTIER_OWNER_INVALID")

    def valid_edges(values):
        return (isinstance(values, list)
                and all(isinstance(edge, list) and len(edge) == 2
                        and all(_exact_path(path) and path in pinned for path in edge)
                        for edge in values)
                and len(values) == len(set(map(tuple, values))))

    if not valid_edges(debt["corridor_edges"]) or any(
            pinned[source] == SHADOW_OWNER or pinned[target] == SHADOW_OWNER
            for source, target in debt["corridor_edges"]):
        raise ValueError("ARCHITECTURE_FRONTIER_CORRIDOR_EDGE_INVALID")
    origins_seen = set()
    for record in debt["groups"]:
        if (not isinstance(record, dict)
                or not isinstance(record.get("origins"), list) or not record["origins"]
                or any(not _exact_path(origin) or pinned.get(origin) not in PAPER_OWNERS
                       for origin in record["origins"])
                or not isinstance(record.get("corridor_nodes"), list)
                or not valid_edges(record.get("first_edges"))
                or not record["first_edges"]
                or any(not _exact_path(node) or node not in pinned
                       or pinned[node] == SHADOW_OWNER for node in record["corridor_nodes"])):
            raise ValueError("ARCHITECTURE_FRONTIER_ROOT_INVALID")
        origins, nodes = set(record["origins"]), set(record["corridor_nodes"])
        if (len(origins) != len(record["origins"]) or origins_seen & origins
                or not origins <= nodes or len(nodes) != len(record["corridor_nodes"])
                or any(source not in nodes or pinned[target] != SHADOW_OWNER
                       for source, target in record["first_edges"])):
            raise ValueError("ARCHITECTURE_FRONTIER_FIRST_EDGE_INVALID")
        origins_seen.update(origins)
    boundaries, corridor_edges, corridor_reach = frontier_debt_sets(debt)
    all_paths = {path for records in (boundaries, corridor_edges, corridor_reach)
                 for record in records for path in record}
    if set(pinned) != all_paths:
        raise ValueError("ARCHITECTURE_FRONTIER_UNUSED_OWNER")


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
    actual_paper_shadow = paper_shadow_edges(owners, edges)
    frontier_debt = policy.get("paper_shadow_frontier_debt", {})
    frontier_graph = edges | initializers
    actual_frontier, actual_corridor, actual_reach = paper_shadow_frontier(owners, frontier_graph)
    unresolved_neutral = paper_reachable_unresolved_neutral(owners, frontier_graph, unresolved)
    allowed_frontier, allowed_corridor, allowed_reach = frontier_debt_sets(frontier_debt)
    allowed_paper_shadow = {tuple(item["edge"]) for item in policy["paper_shadow_debt"]}
    actual_dynamic = {key: count for key, count in unresolved.items()
                      if owners[key[0]] in PAPER_OWNERS | {SHADOW_OWNER}}
    allowed_dynamic = {(item["path"], item["kind"]): item["count"]
                       for item in policy["engine_dynamic_debt"]}
    issues = {
        "new_cyclic_edges": sorted(actual_cycles - allowed_cycles),
        "inherited_control_blob_drift": sorted(control_drift),
        "new_paper_shadow_edges": sorted(actual_paper_shadow - allowed_paper_shadow),
        "new_paper_shadow_first_boundaries": sorted(actual_frontier - allowed_frontier),
        "paper_reachable_unresolved_neutral_sites": unresolved_neutral,
        "retired_paper_shadow_first_boundaries": sorted(allowed_frontier - actual_frontier),
        "new_paper_shadow_corridor_edges": sorted(actual_corridor - allowed_corridor),
        "retired_paper_shadow_corridor_edges": sorted(allowed_corridor - actual_corridor),
        "new_paper_shadow_corridor_reach": sorted(actual_reach - allowed_reach),
        "retired_paper_shadow_corridor_reach": sorted(allowed_reach - actual_reach),
        "paper_shadow_frontier_owner_drift": sorted(
            (path, expected, owners.get(path)) for path, expected in frontier_debt.get("owners", {}).items()
            if owners.get(path) != expected),
        "new_engine_dynamic_sites": sorted((path, kind, count) for (path, kind), count
                                           in actual_dynamic.items()
                                           if count > allowed_dynamic.get((path, kind), 0)),
        # Retire debt entries in the same reviewed change as their removal;
        # otherwise a reintroduced edge could pass without review.
        "retired_cyclic_edges": sorted(allowed_cycles - actual_cycles),
        "retired_paper_shadow_edges": sorted(allowed_paper_shadow - actual_paper_shadow),
        "retired_engine_dynamic_sites": sorted((path, kind, count) for (path, kind), count
                                                in allowed_dynamic.items()
                                                if count > actual_dynamic.get((path, kind), 0)),
    }
    receipt = {
        "schema": "rc6.architecture-import-inventory.v1",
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
        "paper_shadow_edges": len(actual_paper_shadow),
        "paper_shadow_frontier_method": FRONTIER_METHOD,
        "paper_shadow_implicit_package_edges": len(initializers - edges),
        "paper_reachable_unresolved_neutral_sites": sum(count for _, _, count in unresolved_neutral),
        "paper_shadow_first_target_pairs": len({(origin, target)
                                                  for origin, _, target in actual_frontier}),
        "paper_shadow_first_boundaries": len(actual_frontier),
        "paper_shadow_corridor_edges": len(actual_corridor),
        "paper_shadow_corridor_reach": len(actual_reach),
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


def load_policy(root):
    policy = json.loads((Path(root) / POLICY).read_text(encoding="utf-8"))
    if policy.get("schema") != SCHEMA or any(
        not isinstance(policy.get(field), str) or not re.fullmatch(r"[0-9a-f]{40}", policy[field])
        for field in ("baseline_source_sha", "baseline_tree")
    ):
        raise ValueError("ARCHITECTURE_DEBT_SCHEMA")
    ids = []
    for key in ("ownership_rules", "cycle_debt", "paper_shadow_debt", "engine_dynamic_debt",
                "inherited_control_cycle_debt"):
        values = policy.get(key, []) if key == "inherited_control_cycle_debt" else policy[key]
        if not isinstance(values, list):
            raise ValueError("ARCHITECTURE_DEBT_POLICY")
        for item in values:
            if not item.get("id") or not item.get("reason"):
                raise ValueError("ARCHITECTURE_DEBT_ID_OR_RATIONALE")
            ids.append(item["id"])
    if len(ids) != len(set(ids)):
        raise ValueError("ARCHITECTURE_DEBT_ID_DUPLICATED")
    for rule in policy["ownership_rules"]:
        if (not isinstance(rule.get("owner"), str) or not rule["owner"]
                or not isinstance(rule.get("patterns"), list) or not rule["patterns"]
                or any(not isinstance(pattern, str) or not pattern for pattern in rule["patterns"])):
            raise ValueError("ARCHITECTURE_OWNERSHIP_RULE_INVALID")
    all_cycles = []
    for group in policy["cycle_debt"]:
        members = set(group["members"])
        if len(members) < 2 or any(len(edge) != 2 or not set(edge) <= members for edge in group["edges"]):
            raise ValueError("ARCHITECTURE_CYCLE_DEBT_INVALID")
        all_cycles.extend(tuple(edge) for edge in group["edges"])
    for group in policy.get("inherited_control_cycle_debt", []):
        members = set(group["members"])
        fingerprints = group["sha256"]
        if (group.get("source_sha") != MAIN_CONTROL_SOURCE
                or group.get("source_tree") != MAIN_CONTROL_TREE
                or len(members) < 2
                or not isinstance(fingerprints, dict) or set(fingerprints) != members
                or any(not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value)
                       for value in fingerprints.values())
                or any(ownership(path, policy) != "HOST_CONTROL" for path in members)
                or any(len(edge) != 2 or not set(edge) <= members for edge in group["edges"])):
            raise ValueError("ARCHITECTURE_INHERITED_CONTROL_DEBT_INVALID")
        all_cycles.extend(tuple(edge) for edge in group["edges"])
    boundaries = [tuple(item["edge"]) for item in policy["paper_shadow_debt"]]
    dynamics = [(item["path"], item["kind"]) for item in policy["engine_dynamic_debt"]]
    for edge in all_cycles + boundaries:
        if len(edge) != 2 or any(not isinstance(path, str) or not path.endswith(".py")
                                  or any(char in path for char in "*?[]") for path in edge):
            raise ValueError("ARCHITECTURE_DEBT_EDGE_INVALID")
    if any(len(items) != len(set(items)) for items in (all_cycles, boundaries, dynamics)):
        raise ValueError("ARCHITECTURE_DEBT_DUPLICATED")
    if any(type(item.get("count")) is not int or item["count"] <= 0
           for item in policy["engine_dynamic_debt"]):
        raise ValueError("ARCHITECTURE_DYNAMIC_DEBT_INVALID")
    debt = json.loads((Path(root) / FRONTIER_POLICY).read_text(encoding="utf-8"))
    validate_frontier_debt(debt, policy)
    policy["paper_shadow_frontier_debt"] = debt
    return policy


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--detail", action="store_true", help="Include per-path owners and possible edges")
    args = parser.parse_args(argv)
    receipt = compare(args.root, load_policy(args.root), detail=args.detail)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

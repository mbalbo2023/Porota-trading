"""Static boundary: only the posrueda owner may import the evaluator."""
import ast
from collections import defaultdict, deque
import argparse
from pathlib import Path
import json
EVALUATOR="rc6_counterfactual_profiles"
OWNER_FILES={"rc6_counterfactual_close.py","rc6_counterfactual_results.py"}
OFFLINE_FILES = OWNER_FILES | {"rc6_counterfactual_profiles.py"}


def transitive_violations(owners, edges, unresolved):
    """Possible imports (including package initialization), never a runtime trace.

    No inherited debt is permitted for PAPER reaching the postclose authority.
    Use shortest witness paths so reviewers can locate the actual bridge.
    """
    from scripts.rc6_architecture_guard import PAPER_OWNERS
    adjacency = defaultdict(set)
    for source, target in edges:
        adjacency[source].add(target)
    targets = {path for path in owners if path in OFFLINE_FILES or
               path.startswith("src/porota/capabilities/counterfactual/")}
    findings = []
    for origin in sorted(path for path, owner in owners.items() if owner in PAPER_OWNERS):
        previous = {origin: None}
        pending = deque([origin])
        while pending:
            source = pending.popleft()
            if source in targets:
                chain = [source]
                while previous[chain[-1]] is not None:
                    chain.append(previous[chain[-1]])
                findings.append((origin, "PAPER_REACHES_POSTCLOSE_AUTHORITY", tuple(reversed(chain))))
                continue
            for target in sorted(adjacency[source]):
                if target not in previous:
                    previous[target] = source
                    pending.append(target)
        for (path, kind), count in sorted(unresolved.items()):
            if path in previous and kind in {"__import__", "importlib.import_module"}:
                findings.append((origin, "PAPER_REACHES_UNRESOLVED_IMPORT", (path, kind, count)))
    return findings


def audit_graph(root):
    from scripts.rc6_architecture_guard import inventory, load_policy
    initializers = set()
    owners, edges, unresolved = inventory(root, load_policy(root), package_initializers=initializers)
    return transitive_violations(owners, edges | initializers, unresolved)

def check(path,source):
    findings=[]
    for node in ast.walk(ast.parse(source,filename=path)):
        names=([a.name for a in node.names] if isinstance(node,ast.Import)
               else [node.module or ""] if isinstance(node,ast.ImportFrom) else [])
        if any(m==EVALUATOR or m.startswith(EVALUATOR+".") for m in names) and path not in OWNER_FILES:
            findings.append((path,node.lineno,"COUNTERFACTUAL_EVALUATOR_OUTSIDE_OWNER"))
        if isinstance(node,ast.ImportFrom) and node.module==EVALUATOR and path=="rc6_counterfactual_results.py":
            if any(a.name not in {"SIGNAL_BASIS","policy_parameters","profile_scope_error"} for a in node.names):
                findings.append((path,node.lineno,"COUNTERFACTUAL_RESULT_REEVALUATION"))
    return findings

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",type=Path,default=Path(__file__).resolve().parents[1])
    root=parser.parse_args(argv).root
    from scripts.rc6_architecture_guard import source_files
    findings=[]
    for rel in source_files(root):
        findings.extend(check(rel,(root/rel).read_text(encoding="utf-8")))
    findings.extend(audit_graph(root))
    print(json.dumps({"status":"REVIEW_REQUIRED" if findings else "PASS","violations":findings}))
    return 1 if findings else 0

if __name__=="__main__":
    raise SystemExit(main())

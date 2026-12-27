"""Static architecture regressions: no product imports, no provider/network."""
from pathlib import Path
import json
import hashlib

import pytest

from scripts import rc6_architecture_guard as guard

ROOT = Path(__file__).resolve().parents[1]


def put(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def sample_policy():
    return {
        "ownership_rules": [
            {"owner": "PAPER_ENGINE", "patterns": ["pkg/paper/*", "paper_*.py"]},
            {"owner": "SHADOW_ENGINE", "patterns": ["pkg/shadow/*", "shadow_*.py"]},
        ],
        "cycle_debt": [],
        "paper_shadow_debt": [],
        "engine_dynamic_debt": [],
    }


def test_current_static_debt_cannot_grow_or_be_silently_reintroduced():
    policy = guard.load_policy(ROOT)
    receipt = guard.compare(ROOT, policy, detail=True)
    assert receipt["status"] == "PASS", receipt["issues"]
    assert receipt["paper_shadow_edges"] == len(policy["paper_shadow_debt"])
    selector_debt = ("rc6_paper_operational_selector.py", "rc6_shadow_runtime/worker.py")
    # The debt is explicit today, but a valid future retirement must not be
    # blocked by a regression that requires the old dependency to survive.
    if selector_debt in receipt["import_edges"]:
        assert any(tuple(item["edge"]) == selector_debt and "ARCH-PAPER-SHADOW-" in item["id"]
                   for item in policy["paper_shadow_debt"])
    assert len(receipt["module_inventory"]) == receipt["modules"]


def test_new_cycle_is_rejected_even_with_no_new_paper_shadow_dependency(tmp_path):
    policy = sample_policy()
    put(tmp_path, "a.py", "import b\n")
    put(tmp_path, "b.py", "")
    assert guard.compare(tmp_path, policy)["status"] == "PASS"
    put(tmp_path, "b.py", "import a\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["status"] == "REVIEW_REQUIRED"
    assert receipt["issues"]["new_cyclic_edges"] == [("a.py", "b.py"), ("b.py", "a.py")]


def test_inherited_control_debt_fingerprints_and_edges_cannot_drift(tmp_path):
    policy = sample_policy()
    policy["ownership_rules"].insert(0, {"owner": "HOST_CONTROL", "patterns": ["scripts/*"]})
    files = {"scripts/a.py": "from scripts import b\n",
             "scripts/b.py": "from scripts import a\n"}
    for path, content in files.items():
        put(tmp_path, path, content)
    record = {
        "id": "MAIN_CONTROL_TEST", "reason": "historical",
        "members": list(files),
        "edges": [["scripts/a.py", "scripts/b.py"], ["scripts/b.py", "scripts/a.py"]],
        "source_sha": guard.MAIN_CONTROL_SOURCE, "source_tree": guard.MAIN_CONTROL_TREE,
        "sha256": {p: hashlib.sha256(t.encode()).hexdigest() for p, t in files.items()},
    }
    policy["inherited_control_cycle_debt"] = [record]
    assert guard.compare(tmp_path, policy)["status"] == "PASS"
    put(tmp_path, "scripts/a.py", files["scripts/a.py"] + "# unexplained byte drift\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["status"] == "REVIEW_REQUIRED"
    assert receipt["issues"]["inherited_control_blob_drift"] == ["scripts/a.py"]
    put(tmp_path, "scripts/a.py", files["scripts/a.py"] + "from scripts import c\n")
    put(tmp_path, "scripts/c.py", "from scripts import a\n")
    assert ("scripts/a.py", "scripts/c.py") in guard.compare(tmp_path, policy)["issues"]["new_cyclic_edges"]
    put(tmp_path, "scripts/a.py", "")
    assert guard.compare(tmp_path, policy)["issues"]["retired_cyclic_edges"]


def test_new_edge_inside_preexisting_scc_is_not_grandfathered(tmp_path):
    policy = sample_policy()
    put(tmp_path, "a.py", "import b\n")
    put(tmp_path, "b.py", "import c\n")
    put(tmp_path, "c.py", "import a\n")
    policy["cycle_debt"] = [{"id": "DEBT", "members": ["a.py", "b.py", "c.py"],
                              "edges": [["a.py", "b.py"], ["b.py", "c.py"], ["c.py", "a.py"]]}]
    assert guard.compare(tmp_path, policy)["status"] == "PASS"
    put(tmp_path, "a.py", "import b\nimport c\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_cyclic_edges"] == [("a.py", "c.py")]


def test_debt_must_shrink_with_removed_cycle_to_prevent_reintroduction(tmp_path):
    policy = sample_policy()
    put(tmp_path, "a.py", "import b\n")
    put(tmp_path, "b.py", "")
    policy["cycle_debt"] = [{"id": "DEBT", "members": ["a.py", "b.py"],
                              "edges": [["a.py", "b.py"], ["b.py", "a.py"]]}]
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["retired_cyclic_edges"] == [("a.py", "b.py"), ("b.py", "a.py")]
    policy["cycle_debt"] = []
    assert guard.compare(tmp_path, policy)["status"] == "PASS"


def test_new_relative_and_literal_imports_cross_paper_shadow_boundary(tmp_path):
    policy = sample_policy()
    put(tmp_path, "pkg/paper/entry.py", "from ..shadow import worker\n")
    put(tmp_path, "pkg/shadow/worker.py", "import decimal\n")
    put(tmp_path, "paper_dynamic.py", "from importlib import import_module as load\nload('pkg.shadow.worker')\n")
    put(tmp_path, "paper_literal.py", "__import__('pkg.shadow.worker')\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_paper_shadow_edges"] == [
        ("paper_dynamic.py", "pkg/shadow/worker.py"),
        ("paper_literal.py", "pkg/shadow/worker.py"),
        ("pkg/paper/entry.py", "pkg/shadow/worker.py"),
    ]
    assert not receipt["issues"]["new_cyclic_edges"]


def test_unresolved_engine_dynamic_import_is_reviewable_not_hidden(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import importlib as il\nil.import_module(variable)\n")
    put(tmp_path, "other.py", "__import__(variable)\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_engine_dynamic_sites"] == [
        ("paper_entry.py", "importlib.import_module", 1)]
    assert {"path": "other.py", "kind": "__import__", "count": 1} in receipt["unresolved_dynamic_sites"]
    policy["engine_dynamic_debt"] = [{"path": "paper_entry.py", "kind": "importlib.import_module", "count": 1}]
    assert guard.compare(tmp_path, policy)["status"] == "PASS"


def test_static_guard_does_not_execute_imports_or_scan_qa(tmp_path):
    put(tmp_path, "paper_entry.py", "raise RuntimeError('not executable as a guard')\n")
    put(tmp_path, "tests/test_example.py", "this is invalid python!!!")
    put(tmp_path, "docs/old.py", "this is invalid python!!!")
    receipt = guard.compare(tmp_path, sample_policy())
    assert receipt["status"] == "PASS"
    assert receipt["modules"] == 1


def test_nested_data_package_is_not_confused_with_root_runtime_data(tmp_path):
    put(tmp_path, "data/operational_payload.py", "this is invalid python!!!")
    put(tmp_path, "pkg/data/adapter.py", "import paper_entry\n")
    put(tmp_path, "paper_entry.py", "")
    receipt = guard.compare(tmp_path, sample_policy(), detail=True)
    assert receipt["status"] == "PASS"
    assert ("pkg/data/adapter.py", "paper_entry.py") in receipt["import_edges"]


def test_module_aliases_cannot_hide_source_paths(tmp_path):
    put(tmp_path, "paper_entry.py", "")
    (tmp_path / "shadow_alias.py").symlink_to(tmp_path / "paper_entry.py")
    with pytest.raises(ValueError, match="ARCHITECTURE_SOURCE_ALIAS"):
        guard.compare(tmp_path, sample_policy())


def test_debt_ledger_rejects_duplicate_ids_and_wildcard_edges(tmp_path):
    policy = guard.load_policy(ROOT)
    policy["paper_shadow_debt"][0]["edge"][1] = "rc6_shadow_runtime/*.py"
    put(tmp_path, guard.POLICY, json.dumps(policy))
    with pytest.raises(ValueError, match="ARCHITECTURE_DEBT_EDGE_INVALID"):
        guard.load_policy(tmp_path)
    policy = guard.load_policy(ROOT)
    policy["paper_shadow_debt"][0]["id"] = policy["cycle_debt"][0]["id"]
    put(tmp_path, guard.POLICY, json.dumps(policy))
    with pytest.raises(ValueError, match="ARCHITECTURE_DEBT_ID_DUPLICATED"):
        guard.load_policy(tmp_path)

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
    # Compatibility facades remain visibly legacy SHADOW modules. Their
    # calculators are owned by neutral layers and cannot import a product
    # module (authority, adapter, runtime or the facade itself).
    owners = {item["path"]: item["owner"] for item in receipt["module_inventory"]}
    pairs = {
        "rc6_cost_settlement_takeprofit_shadow.py": ("rc6_published_cost_diagnostics.py", "ANALYTICS"),
        "rc6_lelink_terms_shadow.py": ("rc6_lelink_issuer_terms.py", "DOMAIN_CONTRACT"),
    }
    for legacy, (neutral, owner) in pairs.items():
        assert owners[legacy] == guard.SHADOW_OWNER
        assert owners[neutral] == owner
        assert (legacy, neutral) in receipt["import_edges"]
        assert not [edge for edge in receipt["import_edges"] if edge[0] == neutral]
        assert not [edge for edge in receipt["import_edges"]
                    if edge[1] == legacy and owners[edge[0]] in guard.PAPER_OWNERS]
    # The native writer shares only the existing pure evidence codec; neither
    # the new module nor that codec can reach a repo runtime/worker through a
    # first-party import. Keep the old prospective reader downstream.
    native = "rc6_native_entry_evidence.py"
    codec = "rc6_performance/common.py"
    reader = "rc6_shadow_runtime/entry_signals.py"
    assert owners[native] == "OBSERVABILITY" and owners[reader] == guard.SHADOW_OWNER
    assert (reader, native) in receipt["import_edges"]
    assert [edge for edge in receipt["import_edges"] if edge[0] == native] == [(native, codec)]
    assert not [edge for edge in receipt["import_edges"] if edge[0] in {codec, "rc6_performance/__init__.py"}]
    assert not [edge for edge in receipt["import_edges"]
                if edge[1] == reader and owners[edge[0]] in guard.PAPER_OWNERS]
    # PAPER consumes the neutral fixed-income value type, not the evaluator.
    # The distinct factual scenario producer uses the neutral shared model.
    scenario = "rc6_fixed_income_scenario_contract.py"
    evaluator = "rc6_fixed_income_strategy_shadow.py"
    paper = "rc6_fixed_income_paper_strategy.py"
    assert owners[scenario] == "DOMAIN_CONTRACT" and owners[evaluator] == guard.SHADOW_OWNER
    assert [edge for edge in receipt["import_edges"] if edge[0] == scenario] == [(scenario, "bs_instrument_contracts.py")]
    # Existing instrument metadata validation retains a versioned historical
    # policy contract; this is not a provider login or new import. Its exact
    # transitive owner boundary is checked below, rather than asserting zero.
    assert [edge for edge in receipt["import_edges"] if edge[0] == "bs_instrument_contracts.py"] == [
        ("bs_instrument_contracts.py", "rc6_ppi_future_contract_policy.py")]
    assert (paper, scenario) in receipt["import_edges"]
    assert (evaluator, scenario) in receipt["import_edges"]
    assert (paper, evaluator) not in receipt["import_edges"]
    # Shared scenario evaluation uses a neutral Quote and source-proof type;
    # its session/cost policies remain explicit domain/analytics dependencies.
    model = "rc6_fixed_income_scenario_model.py"
    quote = "rc6_market_quote_contract.py"
    book = "rc6_a3_book_contract.py"
    defaults = "rc6_runtime_default_contract.py"
    runtime = "rc6_fixed_income_runtime.py"
    assert owners[model] == "ANALYTICS"
    assert all(owners[path] == "DOMAIN_CONTRACT" for path in (quote, book, defaults))
    assert (runtime, model) in receipt["import_edges"]
    assert (runtime, evaluator) not in receipt["import_edges"]
    assert (evaluator, model) in receipt["import_edges"]
    assert {b for a, b in receipt["import_edges"] if a == quote} == {
        "bs_instrument_contracts.py", book, defaults,
    }
    assert {b for a, b in receipt["import_edges"] if a == book} == {
        "bs_instrument_contracts.py", "rc6_a3_future_contract_policy.py",
    }
    assert not [edge for edge in receipt["import_edges"] if edge[0] == defaults]
    assert {b for a, b in receipt["import_edges"] if a == model} == {
        scenario, quote, "bs_instrument_contracts.py", "bq_exit_policy.py", "rc6_performance/costs.py",
    }
    # Prevent new indirect coupling as well. Existing session policy and ETF
    # fee-contract candidate are the only PAPER-owned modules in this possible
    # import closure (neither is a writer for the fixed-income scenario).
    for start, permitted_paper in ((model, {"bq_exit_policy.py", "rc6_etf_native_paper_model.py"}),
                                  (quote, set()), (scenario, set())):
        reached = {start}
        pending = [start]
        while pending:
            source = pending.pop()
            for a, b in receipt["import_edges"]:
                if a == source and b not in reached:
                    reached.add(b)
                    pending.append(b)
        assert not {path for path in reached if owners[path] == guard.SHADOW_OWNER}
        assert {path for path in reached if owners[path] in guard.PAPER_OWNERS} == permitted_paper


    # 011 first shared measurement projection is genuinely independent.
    # Include possible package initializer edges; the old SHADOW retention
    # module points into the neutral projection, never the reverse.
    measurement = "rc6_dynamic_universe/selection_measurement_contract.py"
    retention = "rc6_shadow_runtime/selection_measurements.py"
    assert owners[measurement] == "OBSERVATION_SELECTION"
    assert owners[retention] == guard.SHADOW_OWNER
    assert (retention, measurement) in receipt["import_edges"]
    enhanced = set(map(tuple, receipt["import_edges"])) | set(map(tuple, receipt["possible_implicit_package_edges"]))
    reached = {measurement}
    pending = [measurement]
    while pending:
        source = pending.pop()
        for a,b in enhanced:
            if a == source and b not in reached:
                reached.add(b)
                pending.append(b)
    assert not {path for path in reached if owners[path] in guard.PAPER_OWNERS | {guard.SHADOW_OWNER}}



    # 011 source authority: exact policy is a domain contract, not a
    # provider or evaluator. The old SHADOW path remains a compatibility
    # import, never an input dependency of the migrated active consumers.
    source_contract = "rc6_source_authority_contract.py"
    legacy_authority = "rc6_shadow_runtime/source_authority.py"
    assert owners[source_contract] == "DOMAIN_CONTRACT"
    assert owners[legacy_authority] == guard.SHADOW_OWNER
    assert (legacy_authority, source_contract) in receipt["import_edges"]
    for consumer in ("rc6_family_readiness.py", "rc6_ppi_iol_reconciliation_rc6.py",
                     "rc6_source_consolidation.py", "rc6_shadow_runtime/families.py"):
        assert (consumer, source_contract) in receipt["import_edges"]
        assert (consumer, legacy_authority) not in enhanced
    reached = {source_contract}
    pending = [source_contract]
    while pending:
        source = pending.pop()
        for a,b in enhanced:
            if a == source and b not in reached:
                reached.add(b)
                pending.append(b)
    assert reached == {source_contract, "rc6_dynamic_universe/common.py",
                       "rc6_dynamic_universe/__init__.py"}


    # The explicit workspace identity port must never import workspace
    # initialization or any other first-party runtime/adapter. These callers
    # observe checked paths and existing identities, not PaperStore.
    identity_port = "rc6_workspace_identity_contract.py"
    legacy_workspace = "cg_paper_workspace.py"
    assert owners[identity_port] == "STORAGE"
    assert (legacy_workspace, identity_port) in receipt["import_edges"]
    assert not [edge for edge in enhanced if edge[0] == identity_port]
    for consumer in ("rc6_paper_selection_contract.py", "rc6_paper_selection_reader.py",
                     "rc6_dynamic_universe/iol_capacity.py", "rc6_dynamic_universe/promotion.py",
                     "rc6_shadow_runtime/worker.py", "rc6_shadow_runtime/preopen_reference.py"):
        assert (consumer, identity_port) in receipt["import_edges"]
        assert (consumer, legacy_workspace) not in enhanced
    frontier, _, _ = guard.paper_shadow_frontier(owners, enhanced)
    selector = "rc6_paper_operational_selector.py"
    assert {edge for edge in frontier if edge[0] == selector} <= {
        (selector, selector, "rc6_shadow_runtime/__init__.py"),
        (selector, selector, "rc6_shadow_runtime/worker.py"),
    }
    assert not {edge for edge in frontier if edge[0] in {
        "rc6_paper_selection_contract.py", "rc6_paper_selection_reader.py",
        "rc6_paper_selector_schedule.py", "rc6_paper_selector_timing.py",
    }}


    # Read-only native market snapshots use the same lookup/decoder as
    # PaperStore, without importing the ledger writer or its evaluators.
    codec = "rc6_quote_snapshot_read_contract.py"
    writer = "be_paper_engine.py"
    assert owners[codec] == "STORAGE"
    assert (writer, codec) in receipt["import_edges"]
    assert {b for a, b in enhanced if a == codec} == {
        "rc6_market_quote_contract.py", "bs_instrument_contracts.py",
    }
    for consumer in ("rc6_dynamic_universe/runtime.py", "cf_intraday_scalping.py"):
        assert (consumer, codec) in receipt["import_edges"]
        assert (consumer, writer) not in enhanced
    reached = {codec}
    todo = [codec]
    while todo:
        source = todo.pop()
        for a, b in enhanced:
            if a == source and b not in reached:
                reached.add(b)
                todo.append(b)
    assert not {path for path in reached if owners[path] in guard.PAPER_OWNERS | {guard.SHADOW_OWNER}}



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


def freeze_frontier_fixture(root, policy):
    """Capture only synthetic baseline; never auto-refresh product debt."""
    initializers = set()
    owners, edges, _ = guard.inventory(root, policy, package_initializers=initializers)
    boundaries, corridor, reach = guard.paper_shadow_frontier(owners, edges | initializers)
    paths = {path for records in (boundaries, corridor, reach)
             for record in records for path in record}
    policy["paper_shadow_frontier_debt"] = {
        "schema": guard.FRONTIER_SCHEMA,
        "method": guard.FRONTIER_METHOD,
        "id": "ARCH-PAPER-SHADOW-FIRST-FRONTIER-001",
        "reason": "synthetic original debt",
        "baseline_source_sha": guard.FRONTIER_SOURCE,
        "baseline_tree": guard.FRONTIER_TREE,
        "owners": {path: owners[path] for path in sorted(paths)},
        "groups": [
            {"origins": [root],
             "first_edges": [[a,b] for origin,a,b in sorted(boundaries) if origin==root],
             "corridor_nodes": [node for origin,node in sorted(reach) if origin==root]}
            for root in sorted({origin for origin,_ in reach})
        ],
        "corridor_edges": sorted(map(list,corridor)),
    }
    guard.validate_frontier_debt(policy["paper_shadow_frontier_debt"], policy)


def test_neutral_bridge_cannot_create_first_shadow_dependency(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_bridge\n")
    put(tmp_path, "shared_bridge.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_paper_shadow_edges"] == []
    assert receipt["issues"]["new_cyclic_edges"] == []
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == [
        ("paper_entry.py", "shared_bridge.py", "shadow_worker.py")]
    assert receipt["issues"]["new_paper_shadow_corridor_edges"] == [
        ("paper_entry.py", "shared_bridge.py")]
    assert receipt["status"] == "REVIEW_REQUIRED"


def test_new_bridge_to_existing_frontier_is_not_grandfathered(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_old\n")
    put(tmp_path, "shared_old.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    freeze_frontier_fixture(tmp_path, policy)
    assert guard.compare(tmp_path, policy)["status"] == "PASS"
    # Same exact origin/predecessor/target. Only the new corridor gives
    # another path through a neutral module to the inherited dependency.
    put(tmp_path, "shared_new.py", "import shared_old\n")
    put(tmp_path, "paper_entry.py", "import shared_old\nimport shared_new\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == []
    assert receipt["issues"]["new_paper_shadow_corridor_edges"] == [
        ("paper_entry.py", "shared_new.py"), ("shared_new.py", "shared_old.py")]
    assert receipt["issues"]["new_paper_shadow_corridor_reach"] == [
        ("paper_entry.py", "shared_new.py")]
    assert receipt["status"] == "REVIEW_REQUIRED"


def test_first_frontier_stops_shadow_and_allows_unrelated_shared_import(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_old\n")
    put(tmp_path, "shared_old.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "import downstream\n")
    put(tmp_path, "downstream.py", "import shadow_later\n")
    put(tmp_path, "shadow_later.py", "")
    freeze_frontier_fixture(tmp_path, policy)
    boundary, _, _ = guard.frontier_debt_sets(policy["paper_shadow_frontier_debt"])
    assert boundary == {("paper_entry.py", "shared_old.py", "shadow_worker.py")}
    put(tmp_path, "shared_safe.py", "import decimal\n")
    put(tmp_path, "paper_entry.py", "import shared_old\nimport shared_safe\n")
    assert guard.compare(tmp_path, policy)["status"] == "PASS"


def test_frontier_rejects_stale_retirement_and_reintroduction(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_old\n")
    put(tmp_path, "shared_old.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    freeze_frontier_fixture(tmp_path, policy)
    put(tmp_path, "shared_old.py", "")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["retired_paper_shadow_first_boundaries"] == [
        ("paper_entry.py", "shared_old.py", "shadow_worker.py")]
    assert receipt["status"] == "REVIEW_REQUIRED"
    # A reviewed change retires the exact fixture debt; no broad exemption.
    freeze_frontier_fixture(tmp_path, policy)
    assert guard.compare(tmp_path, policy)["status"] == "PASS"
    put(tmp_path, "shared_old.py", "import shadow_worker\n")
    assert guard.compare(tmp_path, policy)["issues"]["new_paper_shadow_first_boundaries"]


def test_frontier_debt_rejects_owner_relabel_and_wildcard(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_old\n")
    put(tmp_path, "shared_old.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    freeze_frontier_fixture(tmp_path, policy)
    debt = policy["paper_shadow_frontier_debt"]
    # Ownership cannot drift on a still enrolled path, even when no source
    # bytes change (this check does not trust a simultaneous ledger rewrite).
    policy["ownership_rules"].insert(0, {"owner": "ANALYTICS", "patterns": ["shadow_worker.py"]})
    with pytest.raises(ValueError, match="ARCHITECTURE_FRONTIER_OWNER_INVALID"):
        guard.validate_frontier_debt(debt, policy)
    assert guard.compare(tmp_path, policy)["issues"]["paper_shadow_frontier_owner_drift"] == [
        ("shadow_worker.py", "SHADOW_ENGINE", "ANALYTICS")]
    policy["ownership_rules"].pop(0)
    debt["groups"][0]["first_edges"][0][1] = "shadow_*.py"
    with pytest.raises(ValueError, match="ARCHITECTURE_FRONTIER_ROOT_INVALID"):
        guard.validate_frontier_debt(debt, policy)


def test_frontier_direct_edge_matches_direct_guard_and_baseline(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_paper_shadow_edges"] == [("paper_entry.py", "shadow_worker.py")]
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == [
        ("paper_entry.py", "paper_entry.py", "shadow_worker.py")]
    assert receipt["paper_shadow_corridor_edges"] == 0
    assert receipt["paper_shadow_corridor_reach"] == 1


@pytest.mark.parametrize("statement", [
    "import neutral_pkg.sub as alias",
    "from neutral_pkg.sub import example as alias",
    "from importlib import import_module as load\nload('neutral_pkg.sub')",
])
def test_package_initializer_path_cannot_hide_first_shadow_boundary(tmp_path, statement):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", statement + "\n")
    put(tmp_path, "neutral_pkg/__init__.py", "import shadow_worker\n")
    put(tmp_path, "neutral_pkg/sub.py", "example=1\n")
    put(tmp_path, "shadow_worker.py", "")
    receipt = guard.compare(tmp_path, policy, detail=True)
    # Same explicit graph for historic direct/SCC measures; the enhanced
    # frontier additionally follows package import execution possibility.
    assert receipt["issues"]["new_paper_shadow_edges"] == []
    assert ("paper_entry.py", "neutral_pkg/__init__.py") not in receipt["import_edges"]
    assert ("paper_entry.py", "neutral_pkg/__init__.py") in receipt["possible_implicit_package_edges"]
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == [
        ("paper_entry.py", "neutral_pkg/__init__.py", "shadow_worker.py")]
    assert receipt["status"] == "REVIEW_REQUIRED"


def test_external_packaged_paper_root_cannot_hide_parent_initializer(tmp_path):
    policy = sample_policy()
    # An external importer or python -m may load the root package before
    # executing a PAPER module with no explicit imports of its own.
    put(tmp_path, "pkg/paper/entry.py", "result=1\n")
    put(tmp_path, "pkg/__init__.py", "import shadow_worker\n")
    put(tmp_path, "shadow_worker.py", "")
    receipt = guard.compare(tmp_path, policy, detail=True)
    assert receipt["issues"]["new_paper_shadow_edges"] == []
    assert ("pkg/paper/entry.py", "pkg/__init__.py") not in receipt["import_edges"]
    assert ("pkg/paper/entry.py", "pkg/__init__.py") in receipt["possible_implicit_package_edges"]
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == [
        ("pkg/paper/entry.py", "pkg/__init__.py", "shadow_worker.py")]
    assert receipt["status"] == "REVIEW_REQUIRED"



@pytest.mark.parametrize("statement, kind", [
    ("from importlib import import_module as load\nload(variable)", "importlib.import_module"),
    ("__import__(variable)", "__import__"),
])
def test_reachable_neutral_unresolved_import_is_not_a_hidden_shadow_route(tmp_path, statement, kind):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_bridge\n")
    put(tmp_path, "shared_bridge.py", statement + "\n")
    # No static target yet; the direct engine guard won't see the bridge.
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_engine_dynamic_sites"] == []
    assert receipt["issues"]["new_paper_shadow_first_boundaries"] == []
    assert receipt["issues"]["paper_reachable_unresolved_neutral_sites"] == [
        ("shared_bridge.py", kind, 1)]
    assert receipt["status"] == "REVIEW_REQUIRED"
    # Without reachability from PAPER, the site remains reported globally;
    # the frontier scope does not claim authority over unrelated tooling.
    put(tmp_path, "paper_entry.py", "")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["paper_reachable_unresolved_neutral_sites"] == []
    assert {"path": "shared_bridge.py", "kind": kind, "count": 1} in receipt["unresolved_dynamic_sites"]
    assert receipt["status"] == "PASS"

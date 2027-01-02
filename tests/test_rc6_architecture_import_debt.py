"""Static architecture regressions: product authority and exact edge debt."""
from pathlib import Path
import json
import hashlib

import pytest

from scripts import rc6_architecture_guard as guard
from scripts.rc6_counterfactual_authority_guard import transitive_violations, audit_graph

ROOT = Path(__file__).resolve().parents[1]


def put(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def sample_policy():
    return {
        "ownership_rules": [
            {"owner": "PAPER_ENGINE", "patterns": ["pkg/paper/*", "paper_*.py",
                "src/porota/capabilities/paper/*"]},
            {"owner": "POSTCLOSE_AUTHORITY", "patterns": ["rc6_counterfactual_close.py",
                "rc6_counterfactual_profiles.py", "src/porota/capabilities/counterfactual/*"]},
        ],
        "cycle_debt": [],
        "engine_dynamic_debt": [],
    }


def possible_graph(root, policy):
    initializers = set()
    owners, edges, unresolved = guard.inventory(root, policy, package_initializers=initializers)
    return owners, edges, initializers, unresolved


def violations(root, policy):
    owners, edges, initializers, unresolved = possible_graph(root, policy)
    return transitive_violations(owners, edges | initializers, unresolved)


def closure(start, edges):
    result, pending = {start}, [start]
    while pending:
        source = pending.pop()
        for a,b in edges:
            if a == source and b not in result:
                result.add(b)
                pending.append(b)
    return result


def test_current_static_debt_cannot_grow_or_be_silently_reintroduced():
    policy = guard.load_policy(ROOT)
    receipt = guard.compare(ROOT, policy, detail=True)
    # A genuine new edge remains RED until fixed in source; never rebaseline.
    assert receipt["status"] == "PASS", receipt["issues"]
    assert len(receipt["module_inventory"]) == receipt["modules"]


def test_native_ports_and_owner_labels_preserve_verified_independence():
    policy = guard.load_policy(ROOT)
    owners, edges, init, _ = possible_graph(ROOT, policy)
    enhanced = edges | init
    for name, owner in (
        ("rc6_published_cost_diagnostics.py", "ANALYTICS"),
        ("rc6_lelink_issuer_terms.py", "DOMAIN_CONTRACT"),
        ("rc6_json_codec.py", "STORAGE"),
        ("rc6_workspace_identity_contract.py", "STORAGE"),
    ):
        assert owners[name] == owner
        assert not [edge for edge in enhanced if edge[0] == name]
    native, codec = "rc6_native_entry_evidence.py", "rc6_performance/common.py"
    assert owners[native] == "OBSERVABILITY"
    assert {b for a,b in edges if a == native} == {codec}
    assert not [edge for edge in edges if edge[0] in {codec, "rc6_performance/__init__.py"}]

    scenario = "rc6_fixed_income_scenario_contract.py"
    model = "rc6_fixed_income_scenario_model.py"
    quote = "rc6_market_quote_contract.py"
    book = "rc6_a3_book_contract.py"
    defaults = "rc6_runtime_default_contract.py"
    runtime = "rc6_fixed_income_runtime.py"
    assert owners[model] == "ANALYTICS"
    assert all(owners[path] == "DOMAIN_CONTRACT" for path in (scenario, quote, book, defaults))
    assert (runtime, model) in edges
    assert ("rc6_fixed_income_paper_strategy.py", scenario) in edges
    assert {b for a,b in edges if a == scenario} == {"bs_instrument_contracts.py"}
    assert {b for a,b in edges if a == quote} == {"bs_instrument_contracts.py", book, defaults}
    assert {b for a,b in edges if a == book} == {"bs_instrument_contracts.py", "rc6_a3_future_contract_policy.py"}
    assert not [edge for edge in edges if edge[0] == defaults]
    costs = "rc6_performance/costs.py"
    native_debt_cost = "rc6_iol_public_secondary_cost_model.py"
    assert owners[costs] == "ANALYTICS"
    assert owners[native_debt_cost] == "PROVIDER_ADAPTER"
    assert {b for a,b in edges if a == model} == {
        scenario, quote, "bs_instrument_contracts.py", "bq_exit_policy.py",
        costs, native_debt_cost}
    # The reviewed native IOL fee path shares the already reachable exact
    # fee policy helper. Its explicit edge must not widen model authority.
    assert {(costs, native_debt_cost), (native_debt_cost, costs)} <= edges
    assert closure(model, enhanced) == closure(
        model, enhanced - {(model, native_debt_cost)})
    for start, permitted in ((model, {"bq_exit_policy.py", "rc6_etf_native_paper_model.py"}),
                             (quote,set()),(scenario,set())):
        reached = closure(start, enhanced)
        assert not {path for path in reached if owners[path] == "POSTCLOSE_AUTHORITY"}
        assert {path for path in reached if owners[path] in guard.PAPER_OWNERS} == permitted

    measurement = "rc6_dynamic_universe/selection_measurement_contract.py"
    native_measurement = "rc6_paper_selection_measurements.py"
    assert owners[measurement] == "OBSERVATION_SELECTION"
    assert owners[native_measurement] in guard.PAPER_OWNERS
    assert (native_measurement, measurement) in edges
    assert not {path for path in closure(measurement,enhanced) if owners[path] in guard.PROTECTED_OWNERS}
    source_contract = "rc6_source_authority_contract.py"
    assert owners[source_contract] == "DOMAIN_CONTRACT"
    for consumer in ("rc6_family_readiness.py","rc6_source_consolidation.py"):
        assert (consumer,source_contract) in edges
    assert closure(source_contract,enhanced) == {
        source_contract,"rc6_dynamic_universe/common.py","rc6_dynamic_universe/__init__.py"}
    identity = "rc6_workspace_identity_contract.py"
    workspace = "cg_paper_workspace.py"
    assert (workspace,identity) in edges
    for consumer in ("rc6_paper_selection_contract.py","rc6_paper_selection_reader.py",
        "rc6_dynamic_universe/iol_capacity.py","rc6_dynamic_universe/promotion.py",
        "rc6_paper_selector_core.py","rc6_paper_preopen_reference.py"):
        assert (consumer,identity) in edges and (consumer,workspace) not in enhanced
    codec = "rc6_quote_snapshot_read_contract.py"
    writer = "be_paper_engine.py"
    assert owners[codec] == "STORAGE"
    assert (writer,codec) in edges
    assert {b for a,b in enhanced if a == codec} == {"rc6_market_quote_contract.py","bs_instrument_contracts.py"}
    for consumer in ("rc6_dynamic_universe/runtime.py","cf_intraday_scalping.py"):
        assert (consumer,codec) in edges and (consumer,writer) not in enhanced
    assert not {path for path in closure(codec,enhanced) if owners[path] in guard.PROTECTED_OWNERS}
    for path in ("rc6_counterfactual_close.py","rc6_counterfactual_profiles.py","rc6_counterfactual_results.py"):
        assert owners[path] == "POSTCLOSE_AUTHORITY"
    assert policy["protected_owner_pins"] == {path:owner for path,owner in owners.items()
                                               if owner in guard.PROTECTED_OWNERS}


def test_new_cycle_is_rejected_without_authority_violation(tmp_path):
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


def test_relative_and_literal_dynamic_imports_cannot_reach_postclose_authority(tmp_path):
    policy = sample_policy()
    target = "src/porota/capabilities/counterfactual/worker.py"
    put(tmp_path, target, "")
    put(tmp_path, "src/porota/capabilities/paper/entry.py", "from ..counterfactual import worker\n")
    put(tmp_path, "paper_dynamic.py", "from importlib import import_module as load\nload('porota.capabilities.counterfactual.worker')\n")
    put(tmp_path, "paper_literal.py", "__import__('porota.capabilities.counterfactual.worker')\n")
    result = violations(tmp_path, policy)
    assert {record[0] for record in result} == {
        "src/porota/capabilities/paper/entry.py","paper_dynamic.py","paper_literal.py"}
    assert all(record[1] == "PAPER_REACHES_POSTCLOSE_AUTHORITY" and record[2][-1] == target for record in result)


def test_engine_dynamic_debt_does_not_override_strict_authority(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import importlib as il\nil.import_module(variable)\n")
    put(tmp_path, "other.py", "__import__(variable)\n")
    receipt = guard.compare(tmp_path, policy)
    assert receipt["issues"]["new_engine_dynamic_sites"] == [
        ("paper_entry.py", "importlib.import_module", 1)]
    assert {"path":"other.py","kind":"__import__","count":1} in receipt["unresolved_dynamic_sites"]
    policy["engine_dynamic_debt"] = [{"path":"paper_entry.py","kind":"importlib.import_module","count":1}]
    assert guard.compare(tmp_path,policy)["status"] == "PASS"
    assert violations(tmp_path,policy) == [
        ("paper_entry.py","PAPER_REACHES_UNRESOLVED_IMPORT",("paper_entry.py","importlib.import_module",1))]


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
    (tmp_path / "retired_alias.py").symlink_to(tmp_path / "paper_entry.py")
    with pytest.raises(ValueError, match="ARCHITECTURE_SOURCE_ALIAS"):
        guard.compare(tmp_path, sample_policy())


def test_debt_ledger_rejects_duplicate_ids_wildcard_and_unused_members(tmp_path):
    policy = guard.load_policy(ROOT)
    policy["cycle_debt"][0]["edges"][0][0] = "paper_*.py"
    put(tmp_path, guard.POLICY, json.dumps(policy))
    with pytest.raises(ValueError, match="ARCHITECTURE_DEBT_EDGE_INVALID"):
        guard.load_policy(tmp_path)
    policy = guard.load_policy(ROOT)
    policy["cycle_debt"][0]["id"] = policy["cycle_debt"][1]["id"]
    put(tmp_path, guard.POLICY, json.dumps(policy))
    with pytest.raises(ValueError, match="ARCHITECTURE_DEBT_ID_DUPLICATED"):
        guard.load_policy(tmp_path)
    policy = guard.load_policy(ROOT)
    policy["cycle_debt"][0]["members"].append("unrelated.py")
    put(tmp_path, guard.POLICY, json.dumps(policy))
    with pytest.raises(ValueError, match="ARCHITECTURE_CYCLE_DEBT_INVALID"):
        guard.load_policy(tmp_path)


def test_policy_decoder_rejects_duplicate_json_keys(tmp_path):
    policy = guard.load_policy(ROOT)
    source = json.dumps(policy)
    put(tmp_path, guard.POLICY, source.replace('"schema":', '"schema":"unexpected","schema":', 1))
    with pytest.raises(ValueError, match="ARCHITECTURE_DEBT_JSON_KEY_DUPLICATED"):
        guard.load_policy(tmp_path)


def test_protected_owner_pins_reject_relabel_and_source_removal(tmp_path):
    policy = guard.load_policy(ROOT)
    pinned = "be_paper_engine.py"
    policy["ownership_rules"].insert(0, {"id":"OWNER_RECLASSIFY","reason":"test",
        "owner":"ANALYTICS","patterns":[pinned]})
    put(tmp_path,guard.POLICY,json.dumps(policy))
    with pytest.raises(ValueError,match="ARCHITECTURE_PROTECTED_OWNER_INVALID"):
        guard.load_policy(tmp_path)
    policy = sample_policy()
    policy["protected_owner_pins"] = {"paper_entry.py":"PAPER_ENGINE"}
    put(tmp_path,"paper_entry.py","")
    assert guard.compare(tmp_path,policy)["status"] == "PASS"
    policy["ownership_rules"].insert(0,{"owner":"ANALYTICS","patterns":["paper_entry.py"]})
    assert guard.compare(tmp_path,policy)["issues"]["protected_owner_drift"] == [
        ("paper_entry.py","PAPER_ENGINE",None)]
    policy = sample_policy()
    policy["protected_owner_pins"] = {"paper_entry.py":"PAPER_ENGINE"}
    put(tmp_path,"paper_second.py","")
    assert guard.compare(tmp_path,policy)["issues"]["protected_owner_drift"] == [
        ("paper_second.py",None,"PAPER_ENGINE")]


def test_neutral_bridge_or_new_bridge_to_existing_target_is_not_grandfathered(tmp_path):
    policy = sample_policy()
    put(tmp_path, "paper_entry.py", "import shared_old\n")
    put(tmp_path, "shared_old.py", "")
    put(tmp_path, "rc6_counterfactual_close.py", "")
    assert not violations(tmp_path,policy)
    put(tmp_path,"shared_old.py","import rc6_counterfactual_close\n")
    assert violations(tmp_path,policy) == [
        ("paper_entry.py","PAPER_REACHES_POSTCLOSE_AUTHORITY",
         ("paper_entry.py","shared_old.py","rc6_counterfactual_close.py"))]
    put(tmp_path,"paper_second.py","import shared_bridge\n")
    put(tmp_path,"shared_bridge.py","import shared_old\n")
    assert any(r[0] == "paper_second.py" for r in violations(tmp_path,policy))
    put(tmp_path,"shared_old.py","")
    assert not violations(tmp_path,policy)
    put(tmp_path,"shared_old.py","import rc6_counterfactual_close\n")
    assert violations(tmp_path,policy)


@pytest.mark.parametrize("statement", ["import neutral_pkg.worker", "from neutral_pkg import worker",
    "from neutral_pkg.worker import value", "__import__('neutral_pkg.worker')",
    "import importlib as il\nil.import_module('neutral_pkg.worker')"])
def test_package_initializer_cannot_hide_authority(statement,tmp_path):
    policy = sample_policy()
    put(tmp_path,"paper_entry.py",statement+"\n")
    put(tmp_path,"neutral_pkg/__init__.py","import rc6_counterfactual_close\n")
    put(tmp_path,"neutral_pkg/worker.py","value=1\n")
    put(tmp_path,"rc6_counterfactual_close.py","")
    owners,edges,initializers,unresolved = possible_graph(tmp_path,policy)
    assert ("paper_entry.py","rc6_counterfactual_close.py") not in edges
    assert ("paper_entry.py","neutral_pkg/__init__.py") in initializers
    assert transitive_violations(owners,edges|initializers,unresolved) == [
        ("paper_entry.py","PAPER_REACHES_POSTCLOSE_AUTHORITY",
         ("paper_entry.py","neutral_pkg/__init__.py","rc6_counterfactual_close.py"))]


def test_external_packaged_paper_root_includes_parent_initializer(tmp_path):
    policy=sample_policy()
    put(tmp_path,"pkg/paper/entry.py","")
    put(tmp_path,"pkg/__init__.py","import rc6_counterfactual_close\n")
    put(tmp_path,"rc6_counterfactual_close.py","")
    assert violations(tmp_path,policy) == [
        ("pkg/paper/entry.py","PAPER_REACHES_POSTCLOSE_AUTHORITY",
          ("pkg/paper/entry.py","pkg/__init__.py","rc6_counterfactual_close.py"))]


@pytest.mark.parametrize("statement,kind",[("__import__(name)", "__import__"),
    ("from importlib import import_module as load\nload(name)", "importlib.import_module"),
    ("import importlib as il\nil.import_module(name)", "importlib.import_module")])
def test_neutral_reachable_unresolved_dynamic_import_fails_closed(tmp_path,statement,kind):
    policy=sample_policy()
    put(tmp_path,"paper_entry.py","import bridge\n")
    put(tmp_path,"bridge.py",statement)
    put(tmp_path,"unrelated.py","__import__(name)")
    receipt=guard.compare(tmp_path,policy)
    assert receipt["status"]=="REVIEW_REQUIRED"
    assert receipt["issues"]["paper_reachable_unresolved_neutral_sites"] == [("bridge.py",kind,1)]
    assert violations(tmp_path,policy) == [("paper_entry.py","PAPER_REACHES_UNRESOLVED_IMPORT",("bridge.py",kind,1))]


def test_shared_policy_ports_do_not_reenter_producers():
    """A new conditional import must not recreate the six restored SCC edges."""
    policy = guard.load_policy(ROOT)
    owners, edges, init, _ = possible_graph(ROOT, policy)
    graph = edges | init
    boundaries = {
        "rc6_audit_evidence/sqlite_scratch.py": (
            "cg_paper_workspace.py", "be_paper_engine.py", "bf_production_paper_observer.py",
        ),
        "rc6_learning_storage.py": (
            "cg_paper_workspace.py", "rc6_audit_evidence/sqlite_scratch.py",
            "be_paper_engine.py", "bi_operational_services.py", "rc6_monthly_learning.py",
        ),
        "rc6_iol_debt_asset_capture.py": (
            "rc6_fixed_income_paper_contract.py", "rc6_iol_family_reference.py",
            "rc6_fixed_income_paper_model.py", "iol_rest_readonly_rc6.py",
        ),
        "cc_spot_liquidity.py": (
            "bl_candle_engine.py", "rc6_iol_market_data.py", "be_paper_engine.py",
            "rc6_spot_carry.py",
        ),
    }
    for start, forbidden in boundaries.items():
        reached = closure(start, graph)
        assert not reached.intersection(forbidden)
    for path in ("rc6_workspace_path_policy.py", "rc6_sqlite_snapshot_contract.py"):
        assert owners[path] == "STORAGE"
    for path in ("rc6_fixed_income_terms_contract.py", "rc6_iol_identity_primitives.py",
                 "rc6_receipt_primitives.py"):
        assert owners[path] == "DOMAIN_CONTRACT"
    assert {b for a,b in edges if a == "rc6_sqlite_snapshot_contract.py"} == set()
    assert {b for a,b in edges if a == "rc6_audit_evidence/sqlite_scratch.py"} == {
        "rc6_sqlite_snapshot_contract.py", "rc6_workspace_path_policy.py"}


def test_provider_owner_row_contains_only_current_explicit_factual_paths():
    policy = guard.load_policy(ROOT)
    row = next(rule for rule in policy["ownership_rules"] if rule["id"] == "ARCH-OWN-011")
    assert row["owner"] == "PROVIDER_ADAPTER" and row["root_only"] is True
    assert set(row["patterns"]) == {
        "iol_rest_readonly_rc6.py", "iol_mcp_readonly_adapter_rc6.py",
        "iol_market_collector_rc6.py", "iol_market_observation_rc6.py",
        "rc6_readonly_unix_transport.py", "ak_iol_client.py", "av_rofex_client.py",
    }
    assert all((ROOT / path).is_file() and guard.ownership(path, policy) == "PROVIDER_ADAPTER"
               for path in row["patterns"])


def test_optional_redundancy_inventory_exact_and_non_authorizing(tmp_path):
    body = "def compute(value):\n" + "".join(
        f"    value = value + {i}\n" for i in range(30)
    ) + "    return value\n"
    put(tmp_path, "first.py", body)
    put(tmp_path, "second.py", body)
    put(tmp_path, "third.py", "# Different comments only\n" + body)
    put(tmp_path, "changed.py", body.replace("value + 29", "value + 30"))
    put(tmp_path, "tests/test_duplicate.py", body)
    receipt = guard.redundancy_inventory(tmp_path)
    assert receipt["source_files"] == 4
    assert receipt["identical_content_groups"] == [["first.py", "second.py"]]
    assert receipt["identical_file_ast_groups"] == [["first.py", "second.py", "third.py"]]
    assert len(receipt["identical_function_ast_groups"]) == 1
    assert [row["path"] for row in receipt["identical_function_ast_groups"][0]] == [
        "first.py", "second.py", "third.py"]
    assert receipt["deletion_authority"] is receipt["runtime_authority"] is False
    assert receipt == guard.redundancy_inventory(tmp_path)
    assert (tmp_path / "second.py").read_text() == body


def test_option_observer_leaf_contracts_retire_exact_cycle_debt():
    """The one-shot repair runner is not an observer dependency."""
    policy = guard.load_policy(ROOT)
    owners, edges, initializers, _ = possible_graph(ROOT, policy)
    enhanced = edges | initializers
    observer = "bf_production_paper_observer.py"
    repair = "scripts/rc6_history_cutoff_repair_once.py"
    option = "rc6_option_paper_strategy.py"
    broker = "be_paper_engine.py"
    quote = "rc6_market_quote_contract.py"
    cutoff = "rc6_history_cutoff_contract.py"
    assert owners[cutoff] == "DOMAIN_CONTRACT"
    assert not {b for a, b in enhanced if a == cutoff}
    assert {(observer, cutoff), (repair, cutoff), (option, quote)} <= edges
    assert {(observer, repair), (option, broker)}.isdisjoint(enhanced)
    removed = {(observer, repair), (option, broker), (repair, observer),
               (repair, "bl_candle_engine.py"), (repair, "cg_paper_workspace.py")}
    allowed = {tuple(edge) for group in policy["cycle_debt"] + policy["inherited_control_cycle_debt"]
               for edge in group["edges"]}
    actual = {edge for _, group in guard.cyclic_groups(owners, edges) for edge in group}
    assert removed.isdisjoint(allowed)
    assert removed.isdisjoint(actual)

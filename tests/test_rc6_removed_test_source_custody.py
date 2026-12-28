"""Physical test retirement must never become a hidden pytest exclusion."""
import ast
import hashlib
import json
from pathlib import Path
import re

import pytest

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "docs/audit/RC6_323_REMOVED_TEST_SOURCE_CUSTODY.json"
# This historical receipt is immutable, including former paths and successor
# names as they were known at that source revision. A reviewed R100 relocation
# is a separate binding, never a rewrite of historical evidence.
REGISTRY_SHA256 = "dd8186e85df78d1172508c5a43592ed07b60e1168994c6527802436e026169cb"
# Keys pin the full historical mixed-file record (path, original Git/SHA256,
# retired selectors, migrated selectors, reason and boundary). The exact
# successor bytes and selector set are separately reviewed. No arbitrary
# missing path, suffix, fallback, import or new retirement is admitted.
RELOCATIONS = {
    "a551d9976505b91e2e045836c637e65ade8a36a10f8f480e9aa09404d7eaa708": {
        "path": "tests/test_rc6_exit_admission_factual_veto.py",
        "git_blob": "afc551141dd07050245bc59aa385b6657d1a663e",
        "sha256": "7a229b17a7239d9ba90b15de0f0fd56ef14dfe95056f1608689f50d016bc246a",
        "selector_count": 5,
        "selector_sha256": "fc00b98278b94e952049fc91dd914c285e87e1fc38dd12eb23d3e39acf3ce909",
    },
    "3bbe0f1ce3c1c7f6e3de5c23d1ea8935d5e48f90caa295b7d4197f4356ac9dd1": {
        "path": "tests/test_rc6_retired_macro_risk_boundary.py",
        "git_blob": "72ab5465bf3947a82034522b3f2b0eede4884a2b",
        "sha256": "af6620b44d53eb75cce2a874acab9fb919e908d4ae1cbed463bdf40b3dd65c68",
        "selector_count": 2,
        "selector_sha256": "54370d06c0a756afd13b2ed52ff8beeb273a5bdfb42a40adb21253683d6f6727",
    },
}
TEST_PATH = re.compile(r"tests/test_[a-zA-Z0-9_]+\.py\Z")


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _canonical(value):
    return _digest(json.dumps(value, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True).encode())


def _git_blob(value):
    return hashlib.sha1(b"blob " + str(len(value)).encode() + b"\0" + value).hexdigest()


def _registry():
    path = ROOT / REGISTRY
    assert path.is_file() and not path.is_symlink(), "HISTORICAL_TEST_CUSTODY_MISSING"
    raw = path.read_bytes()
    assert _digest(raw) == REGISTRY_SHA256, "HISTORICAL_TEST_CUSTODY_CHANGED"
    data = json.loads(raw)
    assert data["schema"] == "RC6_REMOVED_TEST_SOURCE_CUSTODY_V1"
    return data


def _active_nodes(file, source):
    tree = ast.parse(source)
    active = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            active.append(file + "::" + node.name)
        elif isinstance(node, ast.ClassDef):
            active.extend(file + "::" + node.name + "::" + child.name for child in node.body
                          if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                          and child.name.startswith("test_"))
    assert active and len(active) == len(set(active)), "MIXED_ACTIVE_SELECTORS_INVALID"
    return set(active)


def _source(root, file):
    assert TEST_PATH.fullmatch(file), "MIXED_TEST_PATH_INVALID"
    path = root / file
    assert path.is_file() and not path.is_symlink() and not path.parent.is_symlink(), \
        "CURRENT_MIXED_SOURCE_MISSING_OR_ALIASED"
    return path.read_bytes()


def _translated_node(old_file, current_file, node):
    assert isinstance(node, str) and node.startswith(old_file + "::") and "*" not in node, \
        "MIXED_RETIRED_NODE_INVALID"
    return current_file + node[len(old_file):]


def _verify_mixed_entry(root, entry, retired_catalog):
    old_file = entry["path"]
    assert TEST_PATH.fullmatch(old_file)
    assert entry["retirement_reason"]
    assert re.fullmatch("[a-f0-9]{40}", entry["source_git_blob"])
    assert re.fullmatch("[a-f0-9]{64}", entry["source_sha256"])
    receipt_digest = _canonical(entry)
    relocation = RELOCATIONS.get(receipt_digest)
    retired = set(entry["retired_base_nodeids"])
    assert retired and len(retired) == len(entry["retired_base_nodeids"])
    if relocation is not None:
        # Cannot resurrect the historical importable pathname or substitute a
        # different successor. Validate bytes independently of AST selectors.
        former = root / old_file
        assert not former.exists() and not former.is_symlink(), "RELOCATED_SOURCE_REINTRODUCED"
        current_file = relocation["path"]
        raw = _source(root, current_file)
        assert _digest(raw) == relocation["sha256"] and _git_blob(raw) == relocation["git_blob"], \
            "RELOCATED_SOURCE_BYTES_CHANGED"
        active = _active_nodes(current_file, raw)
        assert len(active) == relocation["selector_count"] and \
            _canonical(sorted(active)) == relocation["selector_sha256"], "RELOCATED_SELECTOR_SET_CHANGED"
        current_retired = {_translated_node(old_file, current_file, n) for n in retired}
        assert not active & current_retired, "RELOCATED_RETIRED_NODE_PRESENT"
        assert not active & retired_catalog and not retired_catalog & (retired | current_retired), \
            "RELOCATED_TEST_HIDDEN_BY_RETIREMENT"
        migrated = entry.get("migrated_nodeids", {})
        assert set(migrated) <= retired and all(
            _translated_node(old_file, current_file, named) in active for named in migrated.values()), \
            "RELOCATED_MIGRATED_NODE_MISSING"
        return receipt_digest
    # Existing mixed files still must exist and be collected. No broad rule
    # treating an absent old path as either a migration or a removed module.
    raw = _source(root, old_file)
    active = _active_nodes(old_file, raw)
    assert not active & retired and not retired_catalog & retired
    assert (root / entry["successor_boundary"]).is_file()
    return None


def test_removed_test_records_use_exact_sources_and_selectors():
    registry = _registry()
    assert re.fullmatch("[a-f0-9]{40}", registry["source_commit"])
    seen = set()
    for entry in registry["files"]:
        file = entry["path"]
        assert TEST_PATH.fullmatch(file)
        assert file not in seen
        seen.add(file)
        assert not (ROOT / file).exists(), file
        assert re.fullmatch("[a-f0-9]{40}", entry["source_git_blob"])
        assert re.fullmatch("[a-f0-9]{64}", entry["source_sha256"])
        assert entry["retirement_reason"]
        assert (ROOT / entry["successor_boundary"]).is_file()
        assert entry["base_nodeids"]
        assert len(set(entry["base_nodeids"])) == len(entry["base_nodeids"])
        assert all(n.startswith(file + "::") and "*" not in n for n in entry["base_nodeids"])
    assert seen


def test_mixed_test_files_are_still_active_and_only_recorded_nodes_are_absent():
    registry = _registry()
    old = {row["nodeid"] for row in json.loads((ROOT / "ops/policy/retired-release-tests.json").read_text())}
    entries = registry["mixed_files"]
    assert len({entry["path"] for entry in entries}) == len(entries)
    observed = {_verify_mixed_entry(ROOT, entry, old) for entry in entries}
    assert observed - {None} == set(RELOCATIONS), "RELOCATION_CUSTODY_INCOMPLETE"


@pytest.mark.parametrize("receipt_digest", sorted(RELOCATIONS))
@pytest.mark.parametrize("failure", [
    "missing", "alias", "bytes", "selectors", "reintroduced", "unreviewed", "catalog",
])
def test_only_exact_relocated_test_bytes_and_selectors_are_admitted(tmp_path, monkeypatch,
                                                                receipt_digest, failure):
    entry, = [e for e in _registry()["mixed_files"] if _canonical(e) == receipt_digest]
    spec = RELOCATIONS[receipt_digest]
    old_path = tmp_path / entry["path"]
    successor = tmp_path / spec["path"]
    successor.parent.mkdir(parents=True)
    source = (ROOT / spec["path"]).read_bytes()
    successor.write_bytes(source)
    assert _verify_mixed_entry(tmp_path, entry, set()) == receipt_digest
    catalog = set()
    if failure == "missing":
        successor.unlink()
        reason = "CURRENT_MIXED_SOURCE_MISSING_OR_ALIASED"
    elif failure == "alias":
        successor.unlink()
        successor.symlink_to(ROOT / spec["path"])
        reason = "CURRENT_MIXED_SOURCE_MISSING_OR_ALIASED"
    elif failure == "bytes":
        successor.write_bytes(source + b"\n# unreviewed mutation\n")
        reason = "RELOCATED_SOURCE_BYTES_CHANGED"
    elif failure == "selectors":
        monkeypatch.setitem(RELOCATIONS, receipt_digest, dict(spec, selector_count=0))
        reason = "RELOCATED_SELECTOR_SET_CHANGED"
    elif failure == "reintroduced":
        old_path.write_bytes(source)
        reason = "RELOCATED_SOURCE_REINTRODUCED"
    elif failure == "unreviewed":
        entry = dict(entry, retirement_reason="unreviewed")
        reason = "CURRENT_MIXED_SOURCE_MISSING_OR_ALIASED"
    else:
        catalog = {next(iter(_active_nodes(spec["path"], source)))}
        reason = "RELOCATED_TEST_HIDDEN_BY_RETIREMENT"
    with pytest.raises(AssertionError, match=reason):
        _verify_mixed_entry(tmp_path, entry, catalog)


@pytest.mark.parametrize("receipt_digest", sorted(RELOCATIONS))
def test_repinning_relocated_source_cannot_reintroduce_a_retired_selector(tmp_path, monkeypatch,
                                                                   receipt_digest):
    entry, = [e for e in _registry()["mixed_files"] if _canonical(e) == receipt_digest]
    spec = RELOCATIONS[receipt_digest]
    successor = tmp_path / spec["path"]
    successor.parent.mkdir(parents=True)
    # Simulate a reviewed-byte update with a forbidden node, including new
    # hash/count. Independent historical selector exclusion must still fail.
    name, = [n.split("::")[-1] for n in entry["retired_base_nodeids"]]
    source = (ROOT / spec["path"]).read_bytes() + f"\n\ndef {name}():\n    pass\n".encode()
    successor.write_bytes(source)
    nodes = _active_nodes(spec["path"], source)
    monkeypatch.setitem(RELOCATIONS, receipt_digest, dict(spec, sha256=_digest(source),
        git_blob=_git_blob(source), selector_count=len(nodes), selector_sha256=_canonical(sorted(nodes))))
    with pytest.raises(AssertionError, match="RELOCATED_RETIRED_NODE_PRESENT"):
        _verify_mixed_entry(tmp_path, entry, set())

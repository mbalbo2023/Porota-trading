"""Regressions for additive current fixture custody; no host or network."""
from copy import deepcopy
import json
from pathlib import Path
import shutil

import pytest

from scripts import rc6_ancestor_catalog_custody as c
from scripts import rc6_workflow_authority_guard as guard

ROOT = Path(__file__).resolve().parents[1]


def full_manifest():
    return json.loads((ROOT / "ops/policy/retired-workflows.json").read_bytes())


def manifest():
    return guard.pre_repair_v2_previous_manifest(full_manifest())


def validation(*, managed=True):
    return guard._ancestor_custody_validation(managed=managed)


def verify(m, **kwargs):
    return c.validate_row(m, **(kwargs or validation()))


def test_current_catalog_custody_exact_and_non_authorizing():
    m = manifest()
    row, old = verify(m)
    effective = c.effective_pins(old, row)
    assert {p for p in old if old[p] != effective[p]} == c.TRANSITION
    assert all(row[k] is False for k in c.FALSE_FIELDS)
    with pytest.raises(c.Hold):
        c.catalog_extensions(ROOT, m, yaml_load=guard._yaml, **validation())
    assert guard._root_storage_pre_repair_catalog_extensions(ROOT, full_manifest(), managed=True,
        transition=guard._root_storage_bootstrap_transition(ROOT,managed=True)) == (
        {c.a386.first.FILENAME, c.a386.v2.FILENAME}, {c.a386.broad.FILENAME})
    assert guard.verify(ROOT)["catalog_size"] == 22


@pytest.mark.parametrize("defect", ["old_digest", "actor", "stage", "wrong_predecessor",
                                  "arbitrary_path", "same_digest", "runtime", "old_pins", "new_pins"])
def test_invalid_row_denied_even_if_rehashed(defect):
    m = manifest()
    row = m[c.REVISION]
    kwargs = validation()
    if defect == "old_digest":
        m[c.a386.REVISION]["automatic_go"] = True
    elif defect == "actor":
        m[c.ancestor.REVISION]["repair_authority"] = True
    elif defect == "stage":
        kwargs["managed_stage"] = False
    elif defect == "wrong_predecessor":
        row["previous_a386_revision_sha256"] = "1"*64
    elif defect == "arbitrary_path":
        row["current_source_sha256"]["scripts/other.py"] = "1"*64
    elif defect == "same_digest":
        name = next(iter(c.TRANSITION))
        row["current_source_sha256"][name] = row["prior_source_sha256"][name]
    elif defect == "runtime":
        row["runtime_authority"] = True
    elif defect == "old_pins":
        row["prior_source_sha256"][next(iter(c.TRANSITION))] = "1"*64
    elif defect == "new_pins":
        del row["new_files_sha256"][c.MODULE]
    kwargs["expected_revision_sha256"] = c.a386.first.digest_row(row)
    with pytest.raises(ValueError):
        verify(m, **kwargs)


def test_prior_pin_replacement_exact_only():
    row, old = verify(manifest())
    name = next(iter(c.TRANSITION))
    selected = {name: old[name], "fixed": "unrelated"}
    assert c.effective_pins(selected, row) == {
        name: row["current_source_sha256"][name], "fixed": "unrelated"}
    selected[name] = "unexpected"
    with pytest.raises(c.Hold, match="PIN_FROM"):
        c.effective_pins(selected, row)


def test_all_current_and_predecessor_bytes_are_checked(tmp_path):
    m = manifest()
    row, old = verify(m)
    paths = c.effective_pins(old, row)
    paths.update(row["new_files_sha256"])
    current, prior = guard.provisioner_custody.validate_row(
        m, **guard._provisioner_custody_validation(managed=True))
    paths = guard.provisioner_custody.effective_pins(prior, current)
    paths.update(current["new_files_sha256"])
    latest, prior = guard.pre_repair_catalog_custody.validate_row(
        m, **guard._pre_repair_custody_validation(managed=True))
    paths = guard.pre_repair_catalog_custody.effective_pins(prior, latest)
    paths.update(latest["new_files_sha256"])
    live = full_manifest()
    new_row, new_old, _, _ = guard.pre_repair_v2_custody.validate_row(
        live, **guard._pre_repair_v2_custody_validation(managed=True))
    paths = guard.pre_repair_v2_custody.source_pins(new_row, new_old)
    helper = guard._root_storage_bootstrap_module(ROOT)
    helper.verify_sources(ROOT,expected_module_sha256=guard.ROOT_STORAGE_BOOTSTRAP_AUTHORITY_SHA256)
    for name in paths:
        destination = tmp_path/name
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw=(ROOT/name).read_bytes()
        destination.write_bytes(helper.project_source(name,raw) if name in helper.PIN_PAIRS else raw)
    check = lambda: guard.pre_repair_v2_custody.catalog_extensions(
        tmp_path, live, yaml_load=guard._yaml, **guard._pre_repair_v2_custody_validation(managed=True))
    check()
    for name in sorted(c.TRANSITION | c.NEW_PINS | {c.a386.first.WORKFLOW, c.a386.v2.WORKFLOW, c.a386.broad.WORKFLOW}):
        path = tmp_path/name
        original = path.read_bytes()
        path.write_bytes(original+b"\n# drift\n")
        with pytest.raises(c.Hold):
            check()
        path.write_bytes(original)

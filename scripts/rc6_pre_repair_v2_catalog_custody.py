"""Monotonic fixture-only custody for exact pre-repair proof successor V2.

No historical row, actor implementation, workflow, operating catalogue, or
release capability is replaced. Only the enumerated fixture bytes may move.
"""
from pathlib import Path

from scripts import rc6_pre_repair_catalog_custody as prior
from scripts import rc6_ancestor_pre_repair_authority_v2 as actor

REVISION = "github_managed_ancestor_pre_repair_v2_source_custody_20261230"
SCHEMA = "rc6.ancestor-pre-repair-v2-catalog-fixture-custody.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
MODULE = "scripts/rc6_pre_repair_v2_catalog_custody.py"
NEW_PINS = frozenset({MODULE})
TRANSITION = frozenset({
    "ops/policy/rc6-dual-suite-plan-v1.json",
    "tests/test_rc6_a386_source_custody_successor.py",
    "tests/test_rc6_ancestor_catalog_custody.py",
    "tests/test_rc6_ancestor_pre_repair_authority.py",
    "tests/test_rc6_ci_schedule_diagnostic_authority.py",
    "tests/test_rc6_control_provenance_canary.py",
    "tests/test_rc6_current_metadata_broad_authority.py",
    "tests/test_rc6_fci_namespace_authority_v2.py",
    "tests/test_rc6_main_transition_guard.py",
    "tests/test_rc6_pre_repair_catalog_custody.py",
    "tests/test_rc6_workflow_authority_guard.py",
})
FALSE_FIELDS = prior.FALSE_FIELDS | actor.FALSE_FIELDS
Hold = prior.Hold
digest = prior.a386.first.digest_row
hex_digest = prior.a386.first._hex


def need(ok, reason):
    if not ok:
        raise Hold("PRE_REPAIR_V2_CATALOG_CUSTODY_" + reason)


def validate_row(manifest, *, expected_revision_sha256, expected_actor_revision_sha256,
                 prior_validation, managed_stage):
    need(managed_stage is True and prior_validation["managed_stage"] is True, "STAGE")
    row = manifest.get(REVISION)
    fields = {"schema", "role", "source_stage", "provenance_mode",
              "previous_custody_revision_sha256", "actor_revision_sha256",
              "prior_source_sha256", "current_source_sha256", "new_files_sha256", *FALSE_FIELDS}
    need(type(row) is dict and set(row) == fields and hex_digest(expected_revision_sha256)
         and digest(row) == expected_revision_sha256, "ROW")
    need(row["schema"] == SCHEMA and row["role"] == ROLE
         and row["source_stage"] == "CONFIGURED_MAIN" and row["provenance_mode"] == "GITHUB_MANAGED_V1"
         and row["previous_custody_revision_sha256"] == prior_validation["expected_revision_sha256"]
         and row["actor_revision_sha256"] == expected_actor_revision_sha256
         and all(row[k] is False for k in FALSE_FIELDS), "ROLE")
    # Only these exact successor rows are removed, and the actor authenticates
    # the complete remaining 49-row canonical predecessor before it is used.
    actor_manifest = {k: v for k, v in manifest.items() if k != REVISION}
    actor_row = actor.validate_row(actor_manifest,
        expected_revision_sha256=expected_actor_revision_sha256, managed_stage=managed_stage)
    old_manifest = {k: v for k, v in actor_manifest.items() if k != actor.REVISION}
    old_row, pins = prior.validate_row(old_manifest, **prior_validation)
    pins = prior.effective_pins(pins, old_row)
    pins.update(old_row["new_files_sha256"])
    v1_pins = old_manifest[prior.actor.REVISION]["new_files_sha256"]
    need(all(pins[p] == v1_pins[p] for p in pins.keys() & v1_pins.keys()), "PIN_CONFLICT")
    pins.update(v1_pins)
    need(TRANSITION <= pins.keys()
         and not (NEW_PINS | actor.NEW_PATHS) & pins.keys()
         and not NEW_PINS & actor.NEW_PATHS, "SCOPE")
    old, current, new = (row[k] for k in ("prior_source_sha256", "current_source_sha256", "new_files_sha256"))
    need(old == {p: pins[p] for p in TRANSITION}
         and type(current) is dict and set(current) == TRANSITION
         and all(hex_digest(v) and v != old[p] for p,v in current.items())
         and type(new) is dict and set(new) == NEW_PINS and all(hex_digest(v) for v in new.values()),
         "PIN_TRANSITION")
    return row, pins, actor_manifest, old_manifest


def effective_pins(old, row):
    need(type(old) is dict and type(row) is dict, "PIN_SCOPE")
    paths = old.keys() & TRANSITION
    need(all(old[p] == row["prior_source_sha256"][p] for p in paths), "PIN_FROM")
    return {**old, **{p: row["current_source_sha256"][p] for p in paths}}


def source_pins(row, old):
    return {**effective_pins(old, row), **row["new_files_sha256"]}


def catalog_extensions(root, manifest, *, yaml_load, **validation):
    row, pins, _, old_manifest = validate_row(manifest, **validation)
    # The V1 actor's original pins stay in its untouched row, but the exact
    # reviewed fixture successor must be verified on current source.
    prior.a386.first.verify_source(root, {"files_sha256": source_pins(row, pins)})
    for owner in (prior.a386.first, prior.a386.v2, prior.a386.broad):
        need(digest(yaml_load(Path(root) / owner.WORKFLOW)) == digest(owner.expected_workflow()), "WORKFLOW")
        need(owner.FILENAME not in old_manifest["workflow_catalog"]
             and owner.FILENAME not in old_manifest["operating_workflows"], "LEGACY_CATALOG")
    owner = prior.actor
    need(digest(yaml_load(Path(root) / owner.WORKFLOW)) == owner.WORKFLOW_SHA256
         and owner.FILENAME not in old_manifest["workflow_catalog"]
         and owner.FILENAME not in old_manifest["operating_workflows"], "V1_WORKFLOW")
    return {prior.a386.first.FILENAME, prior.a386.v2.FILENAME}, {prior.a386.broad.FILENAME}

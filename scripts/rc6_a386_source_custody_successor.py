"""Typed source-only successor; no new role or runtime authority.

The three earlier FCI diagnostic authorities are one-shot and remain immutable.
Their source rows preserve the historical exact bytes. Current source validation
must also admit the reviewed A386 selector/plan and fixture evolution, without
repinning or widening any predecessor workflow. This module is not imported by
those exhausted actors. It only verifies the current catalogue in the guard.
"""
from pathlib import Path

from scripts import rc6_fci_namespace_authority as first
from scripts import rc6_fci_namespace_authority_v2 as v2
from scripts import rc6_current_metadata_broad_authority as broad

REVISION = "github_managed_a386_current_source_custody_successor_20261230"
SCHEMA = "rc6.a386-current-source-custody-successor.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
SCOPE_PATH = "scripts/rc6_main_ci_scope.py"
PLAN = v2.PLAN
TEST = "tests/test_rc6_a386_schedule_canary.py"
GUARD_TEST = "tests/test_rc6_workflow_authority_guard.py"
V2_TEST = "tests/test_rc6_fci_namespace_authority_v2.py"
BROAD_TEST = "tests/test_rc6_current_metadata_broad_authority.py"
MODULE = "scripts/rc6_a386_source_custody_successor.py"
REGRESSION = "tests/test_rc6_a386_source_custody_successor.py"
MAIN_TRANSITION_TEST = "tests/test_rc6_main_transition_guard.py"
SCHEDULE_AUTHORITY_TEST = "tests/test_rc6_ci_schedule_diagnostic_authority.py"
PROVENANCE_CANARY_TEST = "tests/test_rc6_control_provenance_canary.py"
TRANSITION = frozenset({SCOPE_PATH, PLAN, GUARD_TEST, V2_TEST, BROAD_TEST, MAIN_TRANSITION_TEST,
                        SCHEDULE_AUTHORITY_TEST, PROVENANCE_CANARY_TEST})
NEW_PINS = frozenset({MODULE, REGRESSION, TEST})
FALSE_FIELDS = broad.FALSE_FIELDS | {"workflow_authority", "selector_exclusion_authority"}
Hold = first.Hold


def need(ok, reason):
    if not ok:
        raise Hold("A386_CUSTODY_" + reason)


def predecessor_pins(manifest, *, expected_v2_revision_sha256,
                     expected_broad_revision_sha256, managed_stage):
    need(managed_stage is True, "STAGE")
    old_fci, old_schedule = v2.predecessor_rows(manifest)
    old_v2 = v2.validate_row(manifest,
                            expected_revision_sha256=expected_v2_revision_sha256,
                            managed_stage=managed_stage)
    old_broad = broad.validate_row(manifest,
                                   expected_revision_sha256=expected_broad_revision_sha256,
                                   expected_v2_revision_sha256=expected_v2_revision_sha256,
                                   managed_stage=managed_stage)
    fci_pins = v2.effective_fixture_pins(old_fci["files_sha256"], old_v2)
    schedule_pins = v2.effective_fixture_pins(old_schedule["current_source_sha256"], old_v2)
    need(all(fci_pins[p] == schedule_pins[p]
             for p in fci_pins.keys() & schedule_pins.keys()), "OVERLAP")
    sets = (fci_pins, schedule_pins, old_v2["new_files_sha256"],
            old_v2["current_fixture_sha256"], {PLAN: old_v2["current_plan_sha256"]},
            old_broad["new_files_sha256"])
    pins = {}
    for group in sets:
        need(all(name not in pins or pins[name] == digest
                 for name, digest in group.items()), "OVERLAP")
        pins.update(group)
    need(TRANSITION <= pins.keys() and not NEW_PINS & pins.keys(), "SCOPE")
    return pins


def validate_row(manifest, *, expected_revision_sha256,
                 expected_v2_revision_sha256, expected_broad_revision_sha256,
                 managed_stage):
    pins = predecessor_pins(manifest, expected_v2_revision_sha256=expected_v2_revision_sha256,
                            expected_broad_revision_sha256=expected_broad_revision_sha256,
                            managed_stage=managed_stage)
    row = manifest.get(REVISION)
    fields = {"schema", "role", "source_stage", "provenance_mode", "prior_source_sha256",
              "current_source_sha256", "new_files_sha256", "previous_fci_revision_sha256",
              "previous_fci_v2_revision_sha256", "previous_broad_revision_sha256",
              "previous_schedule_revision_sha256", *FALSE_FIELDS}
    need(type(row) is dict and set(row) == fields and first._hex(expected_revision_sha256)
         and first.digest_row(row) == expected_revision_sha256, "ROW")
    need(row["schema"] == SCHEMA and row["role"] == ROLE
         and row["source_stage"] == "CONFIGURED_MAIN"
         and row["provenance_mode"] == "GITHUB_MANAGED_V1"
         and row["previous_fci_revision_sha256"] == v2.FCI_PIN
         and row["previous_fci_v2_revision_sha256"] == expected_v2_revision_sha256
         and row["previous_broad_revision_sha256"] == expected_broad_revision_sha256
         and row["previous_schedule_revision_sha256"] == v2.SCHEDULE_PIN
         and all(row[k] is False for k in FALSE_FIELDS), "ROLE")
    prior, current, new = (row[k] for k in ("prior_source_sha256", "current_source_sha256", "new_files_sha256"))
    need(prior == {p: pins[p] for p in TRANSITION}
         and type(current) is dict and set(current) == TRANSITION
         and type(new) is dict and set(new) == NEW_PINS
         and all(first._hex(v) and v != prior[p] for p, v in current.items())
         and all(first._hex(v) for v in new.values()), "PIN_TRANSITION")
    return row, pins


def effective_pins(old, row):
    """Only replace the reviewed intersection of previously verified pins."""
    need(type(old) is dict and type(row) is dict, "PIN_SCOPE")
    paths = old.keys() & TRANSITION
    need(all(old[p] == row["prior_source_sha256"][p] for p in paths), "PIN_FROM")
    return {**old, **{p: row["current_source_sha256"][p] for p in paths}}


def catalog_extensions(root, manifest, *, expected_revision_sha256,
                       expected_v2_revision_sha256, expected_broad_revision_sha256,
                       managed_stage, yaml_load):
    """Check the complete old source inventory plus exact successor transitions.

    Preserve exact old row validators, complete source checks, exact workflow
    semantics and legacy-catalog exclusions. No invocation of an exhausted
    authority; no role, credential, runtime, or artifact admission changes.
    """
    row, pins = validate_row(manifest, expected_revision_sha256=expected_revision_sha256,
                             expected_v2_revision_sha256=expected_v2_revision_sha256,
                             expected_broad_revision_sha256=expected_broad_revision_sha256,
                             managed_stage=managed_stage)
    pins = effective_pins(pins, row)
    pins.update(row["new_files_sha256"])
    first.verify_source(root, {"files_sha256": pins})
    for owner in (first, v2, broad):
        need(first.digest_row(yaml_load(Path(root) / owner.WORKFLOW))
             == first.digest_row(owner.expected_workflow()), "WORKFLOW")
        need(owner.FILENAME not in manifest["workflow_catalog"]
             and owner.FILENAME not in manifest["operating_workflows"], "LEGACY_CATALOG")
    return {first.FILENAME, v2.FILENAME}, {broad.FILENAME}

"""Exact source-only successor of A386 current catalogue fixture custody."""
from pathlib import Path
from scripts import rc6_a386_source_custody_successor as a386
from scripts import rc6_ancestor_metadata_authority as ancestor

REVISION = "github_managed_ancestor_catalog_fixture_custody_20261230"
SCHEMA = "rc6.ancestor-current-catalog-fixture-custody.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
TRANSITION = frozenset({a386.GUARD_TEST, a386.PROVENANCE_CANARY_TEST, a386.PLAN,
                        a386.V2_TEST, a386.BROAD_TEST, a386.REGRESSION,
                        a386.MAIN_TRANSITION_TEST, a386.SCHEDULE_AUTHORITY_TEST})
MODULE = "scripts/rc6_ancestor_catalog_custody.py"
REGRESSION = "tests/test_rc6_ancestor_catalog_custody.py"
NEW_PINS = frozenset({MODULE, REGRESSION})
FALSE_FIELDS = a386.FALSE_FIELDS | ancestor.FALSE_FIELDS
Hold = a386.Hold


def need(ok, reason):
    if not ok:
        raise Hold("ANCESTOR_CATALOG_CUSTODY_" + reason)


def validate_row(manifest, *, expected_revision_sha256, expected_a386_revision_sha256,
                 expected_v2_revision_sha256, expected_broad_revision_sha256,
                 expected_ancestor_revision_sha256, expected_promote6_revision_sha256,
                 managed_stage):
    previous, pins = a386.validate_row(
        manifest, expected_revision_sha256=expected_a386_revision_sha256,
        expected_v2_revision_sha256=expected_v2_revision_sha256,
        expected_broad_revision_sha256=expected_broad_revision_sha256,
        managed_stage=managed_stage)
    # Prior authority rows are independently validated before any current pin
    # can move. Their original digest and source inventory stay unchanged.
    actor = ancestor.validate_row(
        manifest, expected_revision_sha256=expected_ancestor_revision_sha256,
        expected_previous_revision_sha256=expected_promote6_revision_sha256,
        managed_stage=managed_stage)
    pins = a386.effective_pins(pins, previous)
    pins.update(previous["new_files_sha256"])
    need(TRANSITION <= pins.keys() and not NEW_PINS & (pins.keys() | actor["new_files_sha256"].keys()), "SCOPE")
    row = manifest.get(REVISION)
    fields = {"schema", "role", "source_stage", "provenance_mode", "prior_source_sha256",
              "current_source_sha256", "new_files_sha256", "previous_a386_revision_sha256",
              "ancestor_revision_sha256", "previous_promote6_revision_sha256", *FALSE_FIELDS}
    need(type(row) is dict and set(row) == fields and a386.first._hex(expected_revision_sha256)
         and a386.first.digest_row(row) == expected_revision_sha256, "ROW")
    need(row["schema"] == SCHEMA and row["role"] == ROLE
         and row["source_stage"] == "CONFIGURED_MAIN"
         and row["provenance_mode"] == "GITHUB_MANAGED_V1"
         and row["previous_a386_revision_sha256"] == expected_a386_revision_sha256
         and row["ancestor_revision_sha256"] == expected_ancestor_revision_sha256
         and row["previous_promote6_revision_sha256"] == expected_promote6_revision_sha256
         and all(row[k] is False for k in FALSE_FIELDS), "ROLE")
    prior, current, new = (row[k] for k in ("prior_source_sha256", "current_source_sha256", "new_files_sha256"))
    need(prior == {p: pins[p] for p in TRANSITION}
         and type(current) is dict and set(current) == TRANSITION
         and type(new) is dict and set(new) == NEW_PINS
         and all(a386.first._hex(v) and v != prior[p] for p, v in current.items())
         and all(a386.first._hex(v) for v in new.values()), "PIN_TRANSITION")
    return row, pins


def effective_pins(old, row):
    need(type(old) is dict and type(row) is dict, "PIN_SCOPE")
    paths = old.keys() & TRANSITION
    need(all(old[p] == row["prior_source_sha256"][p] for p in paths), "PIN_FROM")
    return {**old, **{p: row["current_source_sha256"][p] for p in paths}}


def catalog_extensions(root, manifest, *, yaml_load, **validation):
    row, pins = validate_row(manifest, **validation)
    # Retain the complete A386 source inventory and the three exact older
    # workflow checks. Only the enumerated current fixture/plan names move.
    pins = effective_pins(pins, row)
    pins.update(row["new_files_sha256"])
    a386.first.verify_source(root, {"files_sha256": pins})
    for owner in (a386.first, a386.v2, a386.broad):
        need(a386.first.digest_row(yaml_load(Path(root) / owner.WORKFLOW))
             == a386.first.digest_row(owner.expected_workflow()), "WORKFLOW")
        need(owner.FILENAME not in manifest["workflow_catalog"]
             and owner.FILENAME not in manifest["operating_workflows"], "LEGACY_CATALOG")
    return {a386.first.FILENAME, a386.v2.FILENAME}, {a386.broad.FILENAME}

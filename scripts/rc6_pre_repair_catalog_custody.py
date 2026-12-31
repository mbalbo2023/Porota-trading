"""Additive current-source fixture custody for the pre-repair proof actor."""
from pathlib import Path
from scripts import rc6_provisioner_source_custody as provisioner
from scripts import rc6_ancestor_pre_repair_authority as actor

ancestor = provisioner.ancestor
a386 = ancestor.a386
REVISION = "github_managed_ancestor_pre_repair_source_custody_20261230"
SCHEMA = "rc6.ancestor-pre-repair-catalog-fixture-custody.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
TRANSITION = ancestor.TRANSITION | {ancestor.REGRESSION}
MODULE = "scripts/rc6_pre_repair_catalog_custody.py"
REGRESSION = "tests/test_rc6_pre_repair_catalog_custody.py"
NEW_PINS = frozenset({MODULE, REGRESSION})
FALSE_FIELDS = provisioner.FALSE_FIELDS | actor.FALSE_FIELDS
Hold = ancestor.Hold


def need(ok, reason):
    if not ok:
        raise Hold("PRE_REPAIR_CATALOG_CUSTODY_" + reason)


def validate_row(manifest, *, expected_revision_sha256, provisioner_validation,
                 expected_actor_revision_sha256, managed_stage):
    need(managed_stage is True and provisioner_validation["managed_stage"] is True, "STAGE")
    prior, pins = provisioner.validate_row(manifest, **provisioner_validation)
    pins = provisioner.effective_pins(pins, prior)
    pins.update(prior["new_files_sha256"])
    # Actor itself validates all exact 47 historical predecessor rows; the
    # current fixture row may move only its nine enumerated pins.
    try:
        actor_row = actor.validate_row(
            manifest, expected_revision_sha256=expected_actor_revision_sha256,
            expected_previous_revision_sha256=provisioner_validation["ancestor_validation"]["expected_ancestor_revision_sha256"],
            managed_stage=managed_stage)
    except actor.Hold as exc:
        raise Hold("PRE_REPAIR_CATALOG_CUSTODY_ACTOR_" + str(exc)) from None
    need(TRANSITION <= pins.keys() and not NEW_PINS & (pins.keys() | actor_row["new_files_sha256"].keys()), "SCOPE")
    row = manifest.get(REVISION)
    fields = {"schema", "role", "source_stage", "provenance_mode",
              "previous_provisioner_revision_sha256", "actor_revision_sha256",
              "prior_source_sha256", "current_source_sha256", "new_files_sha256", *FALSE_FIELDS}
    h, digest = a386.first._hex, a386.first.digest_row
    need(type(row) is dict and set(row) == fields and h(expected_revision_sha256)
         and digest(row) == expected_revision_sha256, "ROW")
    need(row["schema"] == SCHEMA and row["role"] == ROLE
         and row["source_stage"] == "CONFIGURED_MAIN" and row["provenance_mode"] == "GITHUB_MANAGED_V1"
         and row["previous_provisioner_revision_sha256"] == provisioner_validation["expected_revision_sha256"]
         and row["actor_revision_sha256"] == expected_actor_revision_sha256
         and all(row[k] is False for k in FALSE_FIELDS), "ROLE")
    old, current, new = (row[k] for k in ("prior_source_sha256", "current_source_sha256", "new_files_sha256"))
    need(old == {p: pins[p] for p in TRANSITION}
         and type(current) is dict and set(current) == TRANSITION
         and all(h(v) and v != old[p] for p,v in current.items())
         and type(new) is dict and set(new) == NEW_PINS
         and all(h(v) for v in new.values()), "PIN_TRANSITION")
    return row, pins


def effective_pins(old, row):
    need(type(old) is dict and type(row) is dict, "PIN_SCOPE")
    paths = old.keys() & TRANSITION
    need(all(old[p] == row["prior_source_sha256"][p] for p in paths), "PIN_FROM")
    return {**old, **{p: row["current_source_sha256"][p] for p in paths}}


def catalog_extensions(root, manifest, *, yaml_load, **validation):
    row, pins = validate_row(manifest, **validation)
    pins = effective_pins(pins, row)
    pins.update(row["new_files_sha256"])
    a386.first.verify_source(root, {"files_sha256": pins})
    for owner in (a386.first, a386.v2, a386.broad):
        need(a386.first.digest_row(yaml_load(Path(root) / owner.WORKFLOW))
             == a386.first.digest_row(owner.expected_workflow()), "WORKFLOW")
        need(owner.FILENAME not in manifest["workflow_catalog"]
             and owner.FILENAME not in manifest["operating_workflows"], "LEGACY_CATALOG")
    return {a386.first.FILENAME, a386.v2.FILENAME}, {a386.broad.FILENAME}

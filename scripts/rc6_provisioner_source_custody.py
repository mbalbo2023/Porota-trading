"""Exact source-only provisioner remediation after retired-access custody.

The earlier actor and fixture rows remain immutable. No existing directory
repair, host execution, deployment, deletion, or rearm authority comes here.
"""
from pathlib import Path
from scripts import rc6_ancestor_catalog_custody as ancestor

REVISION = "github_managed_private_provisioner_source_custody_20261230"
SCHEMA = "rc6.private-provisioner-source-custody.v1"
ROLE = "CURRENT_SOURCE_CUSTODY_ONLY"
HOST = "scripts/porota_rootless_host.py"
PRODUCT_FIXTURES = {
    "tests/test_porota_rootless_host.py": "d65c879e266afa48c9597ce0afbbf26ab81811ad4216114b38005315962be57f",
    "tests/test_porota_rootless_setup.py": "2dec9d422b19aaea4817db571c7c187e93388e213d0d85465f7b1b2a7533c53a",
}
PREVIOUS_ACCESS = "github_managed_retired_history_access_retirement_revision_20261229"
PREVIOUS_ACCESS_SHA256 = "85303c903071d7a048c6c28c7d79fbe212465d9d8c7372951885fb37e6f17c3f"
TRANSITION = frozenset({ancestor.a386.PLAN, ancestor.a386.REGRESSION,
                        ancestor.a386.V2_TEST, ancestor.a386.BROAD_TEST, ancestor.REGRESSION})
MODULE = "scripts/rc6_provisioner_source_custody.py"
REGRESSION = "tests/test_rc6_provisioner_private_dir.py"
NEW_PINS = frozenset({MODULE, REGRESSION})
FIXTURE_FILES = NEW_PINS | PRODUCT_FIXTURES.keys()
FALSE_FIELDS = ancestor.FALSE_FIELDS | {"existing_directory_repair_authority", "permission_mutation_authority"}
Hold = ancestor.Hold


def need(ok, reason):
    if not ok:
        raise Hold("PROVISIONER_SOURCE_CUSTODY_" + reason)


def validate_row(manifest, *, expected_revision_sha256, ancestor_validation, managed_stage):
    need(managed_stage is True and ancestor_validation["managed_stage"] is True, "STAGE")
    previous, pins = ancestor.validate_row(manifest, **ancestor_validation)
    pins = ancestor.effective_pins(pins, previous)
    pins.update(previous["new_files_sha256"])
    access = manifest.get(PREVIOUS_ACCESS)
    need(type(access) is dict and ancestor.a386.first.digest_row(access) == PREVIOUS_ACCESS_SHA256,
         "ACCESS_PREDECESSOR")
    prior_host = access["current_bounded_files_sha256"][HOST]
    need(TRANSITION <= pins.keys() and not NEW_PINS & pins.keys(), "SCOPE")
    row = manifest.get(REVISION)
    fields = {"schema", "role", "source_stage", "provenance_mode",
              "previous_ancestor_catalog_revision_sha256", "previous_access_retirement_revision_sha256",
              "prior_catalog_files_sha256", "current_catalog_files_sha256", "prior_host_sha256",
              "current_host_sha256", "prior_product_fixture_sha256", "current_product_fixture_sha256",
              "new_files_sha256", *FALSE_FIELDS}
    digest = ancestor.a386.first.digest_row
    hex_digest = ancestor.a386.first._hex
    need(type(row) is dict and set(row) == fields and hex_digest(expected_revision_sha256)
         and digest(row) == expected_revision_sha256, "ROW")
    need(row["schema"] == SCHEMA and row["role"] == ROLE and row["source_stage"] == "CONFIGURED_MAIN"
         and row["provenance_mode"] == "GITHUB_MANAGED_V1"
         and row["previous_ancestor_catalog_revision_sha256"] == ancestor_validation["expected_revision_sha256"]
         and row["previous_access_retirement_revision_sha256"] == PREVIOUS_ACCESS_SHA256
         and row["prior_host_sha256"] == prior_host and hex_digest(row["current_host_sha256"])
         and row["current_host_sha256"] != prior_host and all(row[k] is False for k in FALSE_FIELDS), "ROLE")
    prior, current = row["prior_catalog_files_sha256"], row["current_catalog_files_sha256"]
    fixtures = row["current_product_fixture_sha256"]
    new = row["new_files_sha256"]
    need(prior == {p: pins[p] for p in TRANSITION}
         and type(current) is dict and set(current) == TRANSITION
         and all(hex_digest(v) and v != prior[p] for p, v in current.items())
         and row["prior_product_fixture_sha256"] == PRODUCT_FIXTURES
         and type(fixtures) is dict and set(fixtures) == PRODUCT_FIXTURES.keys()
         and all(hex_digest(v) and v != PRODUCT_FIXTURES[p] for p, v in fixtures.items())
         and type(new) is dict and set(new) == NEW_PINS
         and all(hex_digest(v) for v in new.values()), "PIN_TRANSITION")
    return row, pins


def effective_pins(old, row):
    need(type(old) is dict and type(row) is dict, "PIN_SCOPE")
    paths = old.keys() & TRANSITION
    need(all(old[p] == row["prior_catalog_files_sha256"][p] for p in paths), "PIN_FROM")
    return {**old, **{p: row["current_catalog_files_sha256"][p] for p in paths}}


def bounded_effective_pins(root, manifest, old, **validation):
    row, _ = validate_row(manifest, **validation)
    need(old.get(HOST) == row["prior_host_sha256"], "HOST_PIN_FROM")
    ancestor.a386.first.verify_source(root, {"files_sha256": {
        **row["current_product_fixture_sha256"], **row["new_files_sha256"]}})
    return {**old, HOST: row["current_host_sha256"]}


def catalog_extensions(root, manifest, *, yaml_load, **validation):
    row, pins = validate_row(manifest, **validation)
    pins = effective_pins(pins, row)
    pins.update(row["new_files_sha256"])
    ancestor.a386.first.verify_source(root, {"files_sha256": pins})
    for owner in (ancestor.a386.first, ancestor.a386.v2, ancestor.a386.broad):
        need(ancestor.a386.first.digest_row(yaml_load(Path(root) / owner.WORKFLOW))
             == ancestor.a386.first.digest_row(owner.expected_workflow()), "WORKFLOW")
        need(owner.FILENAME not in manifest["workflow_catalog"]
             and owner.FILENAME not in manifest["operating_workflows"], "LEGACY_CATALOG")
    return {ancestor.a386.first.FILENAME, ancestor.a386.v2.FILENAME}, {ancestor.a386.broad.FILENAME}

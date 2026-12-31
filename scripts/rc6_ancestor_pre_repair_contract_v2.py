"""Pure immutable V2 source/row contract. No runtime, lease, transport or guard import."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from scripts import rc6_pre_repair_pause_zero_host_v2 as host

BASE_SOURCE = "5594a77609b3726b39d32860015e1c6079045927"
BASE_TREE = "7e3b0b6d4a5e4ee5a5b398a0475960a970aa4ec4"
SPENT_RUN = host.FAILED_RUN
SPENT_WORKFLOW_ID = 475049953
HOST_PATH = "scripts/rc6_pre_repair_pause_zero_host_v2.py"
CORE_PATH = "scripts/rc6_pre_repair_pause_zero_core_v2.py"
ADAPTER_PATH = "scripts/rc6_pre_repair_pause_zero_adapter_v2.py"
CONTRACT_PATH = "scripts/rc6_ancestor_pre_repair_contract_v2.py"
BASE_COUNT = 49
BASE_MANIFEST_CANONICAL_SHA = "71378b4b8aa8591d56cbdc359ab9d028ab3b35b716fe294587992ffa32219acc"
PREVIOUS_REVISION = "github_managed_exact_ancestor_pre_repair_pause_zero_20261230"
PREVIOUS_REVISION_SHA256 = "5e5ff226bbc165ccfe5d5b06b977953df649254e51bb61a7bbef6eaf1260a342"
REVISION = "github_managed_exact_ancestor_pre_repair_pause_zero_v2_20261230"
SCHEMA = "rc6.github-managed-ancestor-pre-repair-pause-zero.v2"
NAME = "RC6 #323 exact ancestor pre-repair PAUSE zero proof V2"
ROLE = host.ROLE
FILENAME = "rc6-ancestor-pre-repair-proof-v2.yml"
WORKFLOW = ".github/workflows/" + FILENAME
WORKFLOW_SHA256 = "b2f71d0b40ff0e314557f2905204c73672d81be8fa9cb3d9f12bbaaf54a35b04"
SCOPE = ["FIXED_DROPLET_AND_LOGIN_IDENTITY", "EXACT_CONSUMED_V1_PREDECESSOR_AND_ANCESTOR_CUSTODY",
         "CURRENT_PAUSE_AND_LEDGER_ZERO_TWO_CUTS_ONLY_NOT_LOCK_BOUND"]
FALSE_FIELDS = frozenset(("automatic_go", "mutation_authority", "runtime_authority",
                         "release_authority", "repair_authority", "rearm_authority"))
NEW_PATHS = frozenset((WORKFLOW, "scripts/rc6_ancestor_pre_repair_authority_v2.py",
    "scripts/rc6_ancestor_pre_repair_workflow_v2.py",
    CONTRACT_PATH, CORE_PATH, ADAPTER_PATH, HOST_PATH, "scripts/rc6_pre_repair_pause_zero_transport_v2.py",
    "scripts/rc6_pre_repair_v2_predecessor.py",
    "tests/test_rc6_pre_repair_pause_zero_adapter_v2.py",
    "tests/test_rc6_pre_repair_pause_zero_combined_v2.py",
    "tests/test_rc6_pre_repair_pause_zero_host_wire_v2.py",
    "tests/test_rc6_pre_repair_v2_predecessor.py", "tests/test_rc6_ancestor_pre_repair_authority_v2.py",
    "tests/test_rc6_pre_repair_v2_guard_extension.py"))
ORIGINAL_BINDING_SHA = "38edee2f798bb266fd76478ad053483e595b1ec75226bbe94ca792b458c9a9ee"
PRIOR = {"run_id":SPENT_RUN,"workflow_id":SPENT_WORKFLOW_ID,"run_attempt":1,"run_number":1,
         "artifact_id":host.FAILED_ARTIFACT,"artifact_sha256":host.FAILED_ZIP_SHA,
         "receipt_sha256":host.FAILED_RECEIPT_SHA,"conclusion":"failure","stage":"OBSERVATION",
         "ancestor_run_id":host.PREVIOUS_RUN,"ancestor_artifact_id":host.PREVIOUS_ARTIFACT,
         "ancestor_artifact_sha256":host.PREVIOUS_ZIP_SHA,"ancestor_receipt_sha256":host.PREVIOUS_RECEIPT_SHA,
         "original_run":52823588537,"original_artifact":18270788599,
         "original_zip_sha256":"d33792e4579b363c742ec536b38be4bf04055ab216033c0090b2c80402683f7a",
         "original_binding_sha256":ORIGINAL_BINDING_SHA,"original_runtime_sha256":host.RUNTIME_SHA,
         "pause_sha256":host.PAUSE_SHA}
PROOF_SCHEMA = "rc6.ancestor-pre-repair-exact-one-shot-proof.v2"


class Hold(ValueError):
    pass


def need(ok, code):
    if not ok:
        raise Hold("PRE_REPAIR_V2_" + code)


def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False).encode()


def digest_row(value):
    return digest_bytes(canonical(value))


def fields(row, expected):
    return type(row) is dict and all(type(row.get(k)) is type(v) and row[k] == v for k,v in expected.items())


def _hex(v):
    return type(v) is str and len(v)==64 and all(c in "0123456789abcdef" for c in v) and v!="0"*64


def row_fields(pins):
    return {"schema":SCHEMA,"role":ROLE,"source_stage":"CONFIGURED_MAIN",
            "provenance_mode":"GITHUB_MANAGED_V1","workflow":WORKFLOW,"scope":SCOPE,
            "base_source_sha":BASE_SOURCE,"base_source_tree":BASE_TREE,
            "previous_revision_sha256":PREVIOUS_REVISION_SHA256,"prior_diagnostic":PRIOR,
            "new_files_sha256":pins,"first_attempt_only":True,"one_shot":True,
            **{k:False for k in FALSE_FIELDS}}


def validate_row(manifest, *, expected_revision_sha256, managed_stage,
                 expected_previous_revision_sha256=PREVIOUS_REVISION_SHA256):
    need(managed_stage is True and expected_previous_revision_sha256==PREVIOUS_REVISION_SHA256,"STAGE")
    need(type(manifest) is dict,"MANIFEST")
    base={k:v for k,v in manifest.items() if k!=REVISION}
    need(len(base)==BASE_COUNT and digest_row(base)==BASE_MANIFEST_CANONICAL_SHA
         and digest_row(base.get(PREVIOUS_REVISION))==PREVIOUS_REVISION_SHA256,"BASE_MANIFEST")
    row=manifest.get(REVISION)
    need(type(row) is dict and _hex(expected_revision_sha256) and digest_row(row)==expected_revision_sha256,"ROW_PIN")
    pins=row.get("new_files_sha256")
    need(type(pins) is dict and set(pins)==NEW_PATHS and all(_hex(v) for v in pins.values()),"SOURCE_PINS")
    # Whole canonical digest also distinguishes JSON booleans from integers in nested fields.
    need(digest_row(row)==digest_row(row_fields(pins)),"SCOPE")
    need(pins[CORE_PATH]==host.CORE_PIN and pins[ADAPTER_PATH]==host.ADAPTER_PIN,"COMPONENT_PINS")
    return row


def verify_sources(root,manifest,row,*,yaml_load,source_verify):
    # The protected guard/runtime both supply the same exact reviewed historic
    # source checker. Dependency injection avoids importing its runtime graph
    # into this pure contract; no user/manifest-selected verifier is admitted.
    source_verify(root,{"files_sha256":row["new_files_sha256"]})
    need(digest_row(yaml_load(Path(root)/WORKFLOW))==WORKFLOW_SHA256
         and FILENAME not in manifest["workflow_catalog"] and FILENAME not in manifest["operating_workflows"],"WORKFLOW")


def catalog_extension(root,manifest,*,expected_revision_sha256,managed_stage,yaml_load,source_verify,
                      expected_previous_revision_sha256=PREVIOUS_REVISION_SHA256):
    path=Path(root)/WORKFLOW
    if REVISION not in manifest:
        need(not path.exists() and not path.is_symlink() and
             (not managed_stage or expected_revision_sha256 is None),"ROW_MISSING")
        return set()
    row=validate_row(manifest,expected_revision_sha256=expected_revision_sha256,managed_stage=managed_stage,
                     expected_previous_revision_sha256=expected_previous_revision_sha256)
    verify_sources(root,manifest,row,yaml_load=yaml_load,source_verify=source_verify)
    return {FILENAME}

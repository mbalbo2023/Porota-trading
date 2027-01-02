"""Pure fixed V3 actor contract. A match is source custody, never host GO."""
from __future__ import annotations

import hashlib
import json

BASE_SOURCE = "22937d5d15ad3b5c02784cc2e286f34785234cf1"
BASE_TREE = "6b988a4ec59850754cb53e2b0df0d9aa0f50de2c"
BASE_COUNT = 51
BASE_MANIFEST_CANONICAL_SHA = "0db244a36aedca40214822453308b714832bf774b01e913723b26d9a055ce28b"
PREVIOUS_REVISION = "github_managed_exact_ancestor_pre_repair_pause_zero_v2_20261230"
PREVIOUS_REVISION_SHA256 = "33771b985bcb1a012042d3a5f1ab8ed94975f9bb81ae9655f0fdce9f1a89cd20"
PREVIOUS_CUSTODY_REVISION = "github_managed_ancestor_pre_repair_v2_source_custody_20261230"
PREVIOUS_CUSTODY_SHA256 = "b33196e5fd266cbc0334bc41e57c2f1c8846530a726b81427edfd83f15602ccd"
REVISION = "github_managed_exact_ancestor_boundary_metadata_v3_20261231"
SCHEMA = "rc6.github-managed-ancestor-boundary-metadata.v3"
ROLE = "EXACT_ANCESTOR_BOUNDARY_METADATA_ONLY_V3"
PROOF_SCHEMA = "rc6.ancestor-boundary-metadata-wire.v3"
IDENTITY_PIN = "b5be41ce88e21f9b11c2d130385a148159c90609ca8a58dd71b320926bfa0ccc"
HISTORICAL_SOURCE_PINS = {"scripts/rc6_droplet_identity_guard.py": IDENTITY_PIN}
NAME = "RC6 #323 exact ancestor metadata boundary diagnostic V3"
FILENAME = "rc6-ancestor-boundary-metadata-v3.yml"
WORKFLOW = ".github/workflows/" + FILENAME
CONTRACT_PATH = "scripts/rc6_ancestor_boundary_contract_v3.py"
HOST_PATH = "scripts/rc6_ancestor_boundary_host_v3.py"
METADATA_PATH = "scripts/rc6_ancestor_boundary_metadata_v3.py"
TRANSPORT_PATH = "scripts/rc6_ancestor_boundary_transport_v3.py"
ADMISSION_PATH = "scripts/rc6_ancestor_boundary_admission_v3.py"
AUTHORITY_PATH = "scripts/rc6_ancestor_boundary_authority_v3.py"
WORKFLOW_SCRIPT_PATH = "scripts/rc6_ancestor_boundary_workflow_v3.py"
PREDECESSOR_PATH = "scripts/rc6_pre_repair_v3_predecessor.py"
NEW_PATHS = frozenset({WORKFLOW, CONTRACT_PATH, HOST_PATH, METADATA_PATH, TRANSPORT_PATH,
    ADMISSION_PATH, AUTHORITY_PATH, WORKFLOW_SCRIPT_PATH, PREDECESSOR_PATH,
    "tests/test_rc6_ancestor_boundary_metadata_v3.py",
    "tests/test_rc6_pre_repair_v3_predecessor.py",
    "tests/test_rc6_ancestor_boundary_admission_v3.py",
    "tests/test_rc6_ancestor_boundary_host_wire_v3.py",
    "tests/test_rc6_ancestor_boundary_transport_v3.py",
    "tests/test_rc6_ancestor_boundary_authority_v3.py"})
SOURCE_PATHS = NEW_PATHS
FALSE_FIELDS = frozenset({"automatic_go", "mutation_authority", "runtime_authority", "release_authority",
    "repair_authority", "rearm_authority", "root_authority", "dispatch_authority", "observation_authority"})
SCOPE = ["FIXED_DROPLET_AND_LOGIN_IDENTITY", "EXACT_CONSUMED_V2_COMPLETE_LISTING_AND_ARCHIVE_CUSTODY",
    "FIXED_15_FD_METADATA_ROLES_3_ABSENCE_CHECKS_3_CONTROL_STAGE_LABELS_NOT_PAUSE_OR_ZERO",
    "NO_PAYLOAD_NO_STATE_NO_MUTATION"]
PRIOR = {"run_id": 52889646511, "workflow_id": 475147142, "run_attempt": 1, "run_number": 1,
    "artifact_id": 18298078588, "artifact_sha256": "3cceb6d94785a5defb6bb08297d1edf679715641ee3d9990fba3cbb1a407e2d5",
    "receipt_sha256": "0cb081e59e3a0df5a407b21410bee83adfc984bf0f00543e9f55e665574fabed",
    "conclusion": "failure", "stage": "BOUNDARY", "original_binding_sha256": "38edee2f798bb266fd76478ad053483e595b1ec75226bbe94ca792b458c9a9ee"}

class Hold(ValueError):
    pass

def need(ok, reason):
    if not ok:
        raise Hold("ANCESTOR_BOUNDARY_V3_" + reason)

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False).encode("ascii")

def digest_row(value):
    return hashlib.sha256(canonical(value)).hexdigest()

def hex_digest(value):
    return type(value) is str and len(value) == 64 and value != "0" * 64 and all(c in "0123456789abcdef" for c in value)

def historical_manifest(base):
    need(type(base) is dict and len(base) == BASE_COUNT and digest_row(base) == BASE_MANIFEST_CANONICAL_SHA
         and digest_row(base.get(PREVIOUS_REVISION)) == PREVIOUS_REVISION_SHA256
         and digest_row(base.get(PREVIOUS_CUSTODY_REVISION)) == PREVIOUS_CUSTODY_SHA256, "HISTORICAL_MANIFEST")
    # Deep copy prevents later mutation of nested historical rows from aliasing input.
    return json.loads(canonical(base))

def row_fields(pins, workflow_semantic_sha256):
    return {"schema": SCHEMA, "role": ROLE, "source_stage": "CONFIGURED_MAIN",
        "provenance_mode": "GITHUB_MANAGED_V1", "workflow": WORKFLOW, "scope": list(SCOPE),
        "base_source_sha": BASE_SOURCE, "base_source_tree": BASE_TREE,
        "previous_revision_sha256": PREVIOUS_REVISION_SHA256,
        "previous_custody_revision_sha256": PREVIOUS_CUSTODY_SHA256,
        "prior_diagnostic": dict(PRIOR), "historical_source_sha256": dict(HISTORICAL_SOURCE_PINS), "new_files_sha256": dict(pins), "workflow_semantic_sha256": workflow_semantic_sha256,
        "first_attempt_only": True, "first_run_only": True, "one_shot": True,
        "full_predecessor_listing_required": True, "rerun_v2_allowed": False,
        **{k: False for k in FALSE_FIELDS}}

def validate_row(manifest, *, expected_revision_sha256, managed_stage,
                 expected_workflow_semantic_sha256):
    need(managed_stage is True and type(manifest) is dict and len(manifest) == BASE_COUNT+1, "STAGE_OR_COUNT")
    historical_manifest({k: v for k, v in manifest.items() if k != REVISION})
    row = manifest.get(REVISION)
    need(type(row) is dict and hex_digest(expected_revision_sha256) and digest_row(row) == expected_revision_sha256, "ROW_PIN")
    pins = row.get("new_files_sha256")
    semantic = row.get("workflow_semantic_sha256")
    need(type(pins) is dict and set(pins) == NEW_PATHS and all(hex_digest(v) for v in pins.values()), "SOURCE_PINS")
    # Independently sealed source-row and workflow-semantic pins are mandatory.
    need(hex_digest(semantic) and hex_digest(expected_workflow_semantic_sha256)
         and semantic == expected_workflow_semantic_sha256, "WORKFLOW_PIN")
    need(canonical(row) == canonical(row_fields(pins, semantic)), "SCOPE")
    return json.loads(canonical(row))

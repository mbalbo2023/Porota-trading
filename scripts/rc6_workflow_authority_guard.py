"""Static, local workflow authority checks (not remote/runtime authorization).

The existing retirement manifest is the exact source-tree inventory.  The
deployment policy alone selects the configured release ref.  An application
bridge in SOURCE_BRIDGE_HOLD cannot produce/promote a release or write the host.
A pass cannot establish remote workflow exclusivity, branch protection, GO,
artifact integrity or runtime health; those independent checks still apply.
"""
from __future__ import annotations

import argparse
import base64
import binascii
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ".github/workflows"
PRODUCT = "deploy/rc6-pr69-isolated-20260915"
REF_BY_STAGE = {"PENDING_CUTOVER": PRODUCT, "SOURCE_BRIDGE_HOLD": None,
                "CONFIGURED_MAIN": "main"}
ROLE_JOBS = {
    "CI_OFFHOST": {"infrastructure", "application", "release-guidance"},
    "EXACT_PREDEPLOY": {"artifact-gate", "release-evidence-required"},
    "PROMOTE": {"promote"},
    "HOST_MAINTENANCE": {"host"},
    "PAPER_REARM": {"intent"},
    "ISOLATED_TESTING": {"offhost", "market-viability"},
}
OPERATING = {"EXACT_PREDEPLOY", "PROMOTE", "HOST_MAINTENANCE", "PAPER_REARM"}
HOST_STEPS = {
    ("PROMOTE", "promote", "Execute rootless procedure and verify physical receipt"),
    ("PROMOTE", "promote", "Verify the actual authenticated dashboard with Playwright"),
    ("HOST_MAINTENANCE", "host", "Execute the versioned host operation"),
    ("PAPER_REARM", "intent", "Persist verified intent in private rootless configuration"),
}
HOST_KEYS = {"DO_HOST", "DO_USER", "DO_SSH_KEY", "DO_KNOWN_HOSTS"}
PRODUCTION_HOST_SECRET_MAP = {key: "RC6_PRODUCTION_" + key.removeprefix("DO_") for key in HOST_KEYS}
PROMOTE_IDENTITY_SECRET_MAP = {"RC6_EXPECTED_DO_ID": "RC6_PRODUCTION_EXPECTED_DO_ID",
                               "RC6_EXPECTED_DO_REGION": "RC6_PRODUCTION_EXPECTED_DO_REGION"}
PROMOTE_IDENTITY_REVISION = "source_hold_promote_identity_pin_revision_20261228"
PROMOTE_IDENTITY_REVISION_SHA256 = "bb77c1f289006851e1937f036eb385a3eacf6c4cf09a5acf17c00a324e2da238"
PRODUCTION_HOST_ROLES = {"PROMOTE", "HOST_MAINTENANCE", "PAPER_REARM"}
LEGACY_HOST_SECRET_NAMES = HOST_KEYS | {"RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION"}
PRODUCTION_SECRET_NAMES = set(PRODUCTION_HOST_SECRET_MAP.values()) | {
    "RC6_PRODUCTION_EXPECTED_DO_ID", "RC6_PRODUCTION_EXPECTED_DO_REGION"}
TEMPORARY_ROTATION_SECRET = "RC6_SECURITY_ROTATION_TOKEN"
MUTEX = "rc6-unified-paper-deploy"
EXPR = re.compile(r"\$\{\{(.*?)\}\}", re.S)
SECRET = re.compile(r"\bsecrets\b", re.I)
FILENAME = re.compile(r"[a-zA-Z0-9_.-]+\.ya?ml\Z")

# Compaction is a source-only HOLD specimen, not a remote authority stage.
# The exact names prevent a new workflow from self-classifying in the manifest.
COMPACT_CATALOG = {
    'checkpoint-attestation.yml': 'CHECKPOINT_ATTESTATION',
    'ci.yml': 'CI_OFFHOST',
    'porota-predeploy-v2.yml': 'EXACT_PREDEPLOY',
    'porota-deploy-v2-promote.yml': 'PROMOTE',
    'porota-rootless-host.yml': 'HOST_MAINTENANCE',
    'rc6-paper-rearm.yml': 'PAPER_REARM',
    'rc6-a386-schedule-canary-readonly.yml': 'SCHEDULER_CANARY',
}
COMPACT_PATHS = frozenset({
    '.github/workflows/rc6-a311-history-pit-replay-offhost.yml',
    '.github/workflows/rc6-a385-ten-family-snapshot-readonly.yml',
    '.github/workflows/rc6-a408-source-cache-headers-readonly.yml',
    '.github/workflows/rc6-a410-byma-catalog-join-readonly.yml',
    '.github/workflows/rc6-a420-primary-source-layout-readonly.yml',
    '.github/workflows/rc6-a491-retention-metadata-readonly.yml',
    '.github/workflows/rc6-a500-retention-history-copy-only.yml',
    '.github/workflows/rc6-a536-daily-t10-receipt-readonly.yml',
    '.github/workflows/rc6-a617-ppi-origin-selector-readonly.yml',
    '.github/workflows/rc6-a626-financial-contract-host-readonly.yml',
    '.github/workflows/rc6-a627-schedule-causality-offhost.yml',
    '.github/workflows/rc6-a652-catalog-eod-readonly.yml',
    '.github/workflows/rc6-a652-watch-budget-micro-readonly.yml',
    '.github/workflows/rc6-a655-gap-gate-histogram-readonly.yml',
    '.github/workflows/rc6-a665-cold-queue-readonly.yml',
    '.github/workflows/rc6-a668-nonoption-native-fivekey-readonly.yml',
    '.github/workflows/rc6-a669-ppi-current-book-20261105.yml',
    '.github/workflows/rc6-a729-db-backup-inventory-readonly.yml',
    '.github/workflows/rc6-history-fresh-offhost-evidence.yml',
    '.github/workflows/rc6-iol-offhost-testing.yml',
    '.github/workflows/rc6-market-watch-readonly.yml',
    '.github/workflows/rc6-observer-online-custody-once.yml',
    '.github/workflows/rc6-r1-docker-capacity-readonly.yml',
    '.github/workflows/rc6-r295-host-bootstrap-trusted.yml',
    '.github/workflows/rc6-r302-bootstrap-receipt-preflight.yml',
    '.github/workflows/rc6-r305-root-manifest-witness.yml',
    '.github/workflows/rc6-r321-root-install-approved.yml',
    '.github/workflows/rc6-retention-private-rehearsal.yml',
    '.github/workflows/rc6-schedule-watchdog.yml',
})
PRIOR_RETIREMENTS_SHA256 = "7cac4741687f88191eb6e3c4e4eca6bc9f75deb31ff0feca9614d4c7f5c7cb46"
COMPACT_RETIREMENTS_SHA256 = "7b57b394c611faec154ade2abfeae9eab90b6a4984383c3fe845699e1f7a8be4"
COMPACT_RETAINED_PINS_SHA256 = "bdcaee3deeded9f0a2ab2c82ee48ef80f740b4a19d0417446bc240271c6290bd"
SOURCE_HOLD_VISUAL_REVISION_SHA256 = "2f10d482379e28f1da3a13880a33bf864a86dc8d9b88bfe3b766b960096ffba8"
SOURCE_HOLD_CREDENTIAL_SCOPE_REVISION_SHA256 = "33123e442cfe00efc5a5f18b6dd111545de3c9b97115ce62cd1240ba1120ca49"
SOURCE_HOLD_REVISION_SHA256 = "9492d69b98eb6848a83340c235ba11e68a16229ade81662e6b711d33c2a678f5"
SOURCE_HOLD_SECURITY_METADATA_REVISION_SHA256 = "a4b59ebb4a5c71f13bcbc4ca5e0cf469364a7538aef85e92e37667f2c8baecc5"
SECURITY_METADATA_NAME = "rc6-security-rotation-metadata-readonly.yml"
SECURITY_METADATA_SCRIPT = "scripts/rc6_rotation_metadata_observer.py"
SECURITY_METADATA_ROLE = "SECURITY_ROTATION_METADATA"
SECURITY_METADATA_EXTENSION = "source_hold_security_metadata_revision_20261227"
CONTROL_CANARY_EXTENSION = "source_hold_control_provenance_canary_revision_20261227"
CONTROL_CANARY_NAME = "rc6-control-provenance-canary-readonly.yml"
CONTROL_CANARY_SCRIPT = "scripts/rc6_control_provenance_canary.py"
CONTROL_CANARY_ROLE = "SYNTHETIC_CONTROL_PROVENANCE_CANARY"
SOURCE_HOLD_CONTROL_CANARY_REVISION_SHA256 = "fb2e13c5595ba5482c46f4bd5b1e1d566ca283cf6996bf816c3bc0eb8f2f0040"
CONTROL_HOSTED_EXTENSION = "source_hold_hosted_control_canary_revision_20261227"
CONTROL_HOSTED_ROLE = "SYNTHETIC_HOSTED_CONTROL_CANARY_ONLY"
CONTROL_HOSTED_FILES = (
    f"{WORKFLOWS}/{CONTROL_CANARY_NAME}", CONTROL_CANARY_SCRIPT,
    "scripts/rc6_control_provenance_hosted.py", ".github/requirements-control-canary.txt",
    "scripts/rc6_control_partition_runner.py", "scripts/rc6_control_partition_namespace.py",
    "scripts/rc6_control_cp311_launch.py",
    "scripts/rc6_control_partition_issuer.py", "scripts/rc6_dual_suite_plan.py",
    "tests/test_rc6_control_partition_runner.py",
    "scripts/rc6_hosted_binding_toolchain.py", "scripts/rc6_hosted_toolchain_measurement.py",
    "tests/test_rc6_control_provenance_canary.py",
)
SOURCE_HOLD_CONTROL_HOSTED_REVISION_SHA256 = "01dd7d705d4349825e026732ecb86f054612a1cdf6bc13091e9ea6fb14585fae"

TOOLCHAIN_MEASUREMENT_EXTENSION = "source_hold_hosted_toolchain_measurement_revision_20261227"
TOOLCHAIN_MEASUREMENT_FILES = (
    '.github/requirements-control-ci-cp311-proposed.lock',
    'scripts/rc6_control_ci_wheel_acquisition.py',
    'scripts/rc6_control_ci_wheelhouse.py',
    'scripts/rc6_control_python_root.py',
    'scripts/rc6_cp311_archive_inventory.py',
    'scripts/rc6_cp311_archive_observation.py',
    'scripts/rc6_cp311_public_observation.py',
    'scripts/rc6_cp311_release_asset_metadata.py',
    'scripts/rc6_hosted_toolchain_measurement.py',
    'scripts/rc6_runner_apparmor_observation.py',
    'scripts/rc6_runner_resolute_observation.py',
    'scripts/rc6_resolute_signed_toolchain_observation.py',
    'scripts/rc6_r163_trusted_postrun_byte_audit.py',
    'tests/test_rc6_cp311_public_observation.py',
    'tests/test_rc6_cp311_release_asset_metadata.py',
    'tests/test_rc6_hosted_toolchain_measurement.py',
    'tests/test_rc6_runner_apparmor_observation.py',
    'tests/test_rc6_runner_resolute_observation.py',
    'tests/test_rc6_resolute_signed_toolchain_observation.py',
    'tests/test_rc6_main_ci_scope.py',
)
TOOLCHAIN_MEASUREMENT_REVISION_SHA256 = "1431bd83f340b87ce1a00cefa8597a1ebdaf8bdf56de9b6cead640e9b8cbaa35"
TOOLCHAIN_MEASUREMENT_ROLE = "PROTECTED_MAIN_TOOLCHAIN_MEASUREMENT_ONLY_HOLD"

# The previous hosted/measurement revisions stay immutable. This successor
# binds only the reviewed source bytes changed by the two P0-A/P0-B RCAs.
P0AB_SOURCE_REVISION = "source_hold_p0ab_source_revision_20261228"
P0AB_SOURCE_REVISION_SHA256 = "428b9c999c0ae9a11e1773524c728d529200261c85272c8f5b98b499242ff0ce"
P0AB_HOSTED_PATHS = (
    "scripts/rc6_control_cp311_launch.py",
    "scripts/rc6_control_partition_namespace.py",
    "tests/test_rc6_control_partition_runner.py",
)
P0AB_MEASUREMENT_PATHS = (
    "scripts/rc6_resolute_signed_toolchain_observation.py",
    "tests/test_rc6_resolute_signed_toolchain_observation.py",
)
SIGNED_ELF_DIFFERENTIAL_SUCCESSOR = "source_hold_signed_toolchain_elf_differential_successor_20261228"
SIGNED_ELF_DIFFERENTIAL_SUCCESSOR_SHA256 = "0c30ac9165902c4cd16113084bfc134b11205e8d77ebafa7f2df412fd4201b7e"

# Immutable successor of the reviewed measurement/source HOLD revisions.
MEASUREMENT_SUCCESSOR = "source_hold_hosted_measurement_successor_20261228"
MEASUREMENT_SUCCESSOR_SHA256 = "2f60c3a3bd389d37ade8d8bc6ca6f17bbfe04063bd0349dffba5cf43b81941ef"
MEASUREMENT_SUCCESSOR_PATHS = (
    "scripts/rc6_control_ci_wheel_acquisition.py",
    "scripts/rc6_r163_trusted_postrun_byte_audit.py",
)

LIVE_RCA_SUCCESSOR = "source_hold_live_evidence_rca_successor_20261228"
LIVE_RCA_SUCCESSOR_SHA256 = "a3bbef46aaf0fcc7dbd0ff3d9f099c264adda8836373935e61fde255eb832738"
LIVE_RCA_HOSTED_PATHS = ("scripts/rc6_dual_suite_plan.py", "tests/test_rc6_control_provenance_canary.py")
LIVE_RCA_DIRECT_PATHS = ("scripts/rc6_provider_direct_namespace_observation.py", "tests/test_rc6_provider_direct_namespace_observation.py")
LIVE_RCA_MEASUREMENT_PATHS = ("scripts/rc6_control_ci_wheel_acquisition.py",)
LIVE_RCA_NEW_MEASUREMENT_FILES = (
    "scripts/rc6_cp311_metadata_lineage_observation.py",
    "tests/test_rc6_cp311_metadata_lineage_observation.py",
)


VERNEED_LAYOUT_SUCCESSOR = "source_hold_verneed_layout_successor_20261228"
VERNEED_LAYOUT_SUCCESSOR_SHA256 = "30b78130c3ebbe2ea074c3fd84dbd1af67c690de201e6511365162cb5714479f"
VERNEED_LAYOUT_PATH = "scripts/rc6_control_ci_wheel_acquisition.py"

# This strictly additive catalogue successor admits only a synthetic public
# one-edge canary and a metadata LIST observation. Neither proves custody.
ATTESTED_KEY_SUCCESSOR = "source_hold_attested_key_provider_metadata_successor_20261228"
ATTESTED_KEY_SUCCESSOR_SHA256 = "df7952ebb5e0f329189cc88e59d77d9629b933a8562d91d67237993272f10d59"
ATTESTED_KEY_CALLER = "rc6-synthetic-attested-key-handshake-readonly.yml"
ATTESTED_KEY_ROLE_NAMES = {
    "recipient": "rc6-synthetic-attested-key-recipient.yml",
    "producer": "rc6-synthetic-attested-key-producer.yml",
}
ATTESTED_KEY_CATALOG = {
    ATTESTED_KEY_CALLER: "SYNTHETIC_PUBLIC_ATTESTED_KEY_CALLER_HOLD",
    ATTESTED_KEY_ROLE_NAMES["recipient"]: "SYNTHETIC_PUBLIC_ATTESTED_KEY_RECIPIENT_HOLD",
    ATTESTED_KEY_ROLE_NAMES["producer"]: "SYNTHETIC_PUBLIC_ATTESTED_KEY_PRODUCER_HOLD",
}
ATTESTED_KEY_CONTRACTS_SHA256 = {
    ATTESTED_KEY_CALLER: "b22b4445eb0469988ece713e8f862c784f45688aecb1cb02f64eb340e706549f",
    ATTESTED_KEY_ROLE_NAMES["recipient"]: "dabbcdef0ff4ed5c1541d783fe3ab15a4d0530f8c1f3604ecda664a71ed84f25",
    ATTESTED_KEY_ROLE_NAMES["producer"]: "4b37519a01303438fd4d0d19aaa83a976edd5e90b7204cdb76f4ba70ea60b99a",
}
ATTESTED_KEY_SCRIPT = "scripts/rc6_control_attested_key_canary.py"
ATTESTED_KEY_TEST = "tests/test_rc6_control_attested_key_canary.py"
PROVIDER_METADATA_SCRIPT = "scripts/rc6_resolute_provider_attestation_observation.py"
PROVIDER_METADATA_TEST = "tests/test_rc6_resolute_provider_attestation_observation.py"
ATTESTED_KEY_FILES = (
    *(f"{WORKFLOWS}/{name}" for name in ATTESTED_KEY_CATALOG),
    ATTESTED_KEY_SCRIPT, ATTESTED_KEY_TEST, PROVIDER_METADATA_SCRIPT, PROVIDER_METADATA_TEST,
)
ATTESTED_KEY_HOSTED_TEST = "tests/test_rc6_control_provenance_canary.py"

# Additive provider-side declarations only, not physical ABI closure.
PROVIDER_ELF_SUCCESSOR = "source_hold_cp311_provider_elf_observation_successor_20261228"
PROVIDER_ELF_SUCCESSOR_SHA256 = "5842955e9f099fd07a8b0bc4534ca893e9fad31fbd4e1daa2f6291c074fed709"
PROVIDER_ELF_SCRIPT = "scripts/rc6_cp311_provider_elf_observation.py"
PROVIDER_ELF_TEST = "tests/test_rc6_cp311_provider_elf_observation.py"
PROVIDER_ELF_UNION = "ops/policy/rc6-cp311-static-requirements-union-20261228.json"
PROVIDER_ELF_FILES = (PROVIDER_ELF_SCRIPT, PROVIDER_ELF_TEST, PROVIDER_ELF_UNION)
PROVIDER_ELF_RAW_TAG_SUCCESSOR = "source_hold_cp311_provider_raw_tags_successor_20261228"
PROVIDER_ELF_RAW_TAG_SUCCESSOR_SHA256 = "8d4f6ade26be84a1804b922eec2f7d175e98a3313e6f4d40e67f56a10a0df2cf"
PROVIDER_ELF_PLT_SUCCESSOR = "source_hold_cp311_provider_plt_coordinates_successor_20261228"
PROVIDER_ELF_PLT_SUCCESSOR_SHA256 = "ddca72cfd087a7d190441f4e8bf4885d00575cc2056c133a76cf98178270cdba"



LOCAL_BINDING_EXTENSION = "source_hold_local_provider_binding_revision_20261227"
LOCAL_BINDING_NAME = "rc6-security-local-provider-binding-readonly.yml"
LOCAL_BINDING_ROLE = "LOCAL_PROVIDER_BINDING_ONLY_HOLD"
LOCAL_BINDING_FILES = (
    ".github/workflows/rc6-security-local-provider-binding-readonly.yml",
    "ops/policy/rc6-rotation-provider-pin-v1.json",
    "scripts/rc6_rotation_local_binding.py",
    "scripts/rc6_hosted_binding_toolchain.py",
    "scripts/rc6_hosted_toolchain_measurement.py",
    "scripts/rc6_rotation_metadata_observer.py",
    "scripts/rc6_rotation_security_precheck.py",
    "scripts/rc6_rotation_guest_inventory.py",
    "scripts/rc6_host_credential_rotation.py",
    "scripts/rc6_genesis_launcher_authority.py",
    "scripts/porota_actions_host.py",
    "tests/test_rc6_rotation_local_binding.py",
)
SOURCE_HOLD_LOCAL_BINDING_REVISION_SHA256 = "49db99db927e6707b7b5c15785cbe3ffc64c67e0d69cdbdbe45feb7c3b13d21d"
LOCAL_BINDING_PROVIDER_PIN_SHA256 = "947d7e1c05c706458713f7cd15164c778b946bae7aa87c28c03011abb223705c"

# The independent new-key read-only probe is a source-HOLD predecessor, not
# a legacy reactivation or production release role. Earlier pins stay fixed.
NEW_KEY_PROBE_EXTENSION = "source_hold_new_key_probe_revision_20261228"
NEW_KEY_PROBE_NAME = "rc6-security-new-key-probe-readonly.yml"
NEW_KEY_PROBE_SCRIPT = "scripts/rc6_rotation_new_environment_probe.py"
NEW_KEY_PROBE_FILES = (
    f"{WORKFLOWS}/{NEW_KEY_PROBE_NAME}", NEW_KEY_PROBE_SCRIPT,
    "tests/test_rc6_rotation_new_environment_probe.py",
    "scripts/porota_actions_host.py", "scripts/rc6_droplet_identity_guard.py",
    "scripts/rc6_rotation_guest_inventory.py", "scripts/rc6_rotation_local_binding.py",
    "scripts/rc6_rotation_metadata_observer.py", "scripts/rc6_rotation_security_precheck.py",
    "scripts/rc6_host_credential_rotation.py", "scripts/rc6_genesis_launcher_authority.py",
    "ops/policy/rc6-rotation-provider-pin-v1.json",
)
NEW_KEY_PROBE_REVISION_SHA256 = "0aca09d6d148008981bb91872168724ddb6863328771af83cff24febb390a9e7"
NEW_KEY_PROBE_CATALOG_TEST = "tests/test_rc6_control_provenance_canary.py"
# Both read-only roles share the host source; only an exact additive audit
# successor may update the common source pin.
BOUNDED_POSTFLIGHT_SUCCESSOR = "source_hold_bounded_postflight_successor_20261228"
BOUNDED_POSTFLIGHT_SUCCESSOR_SHA256 = "d2ca776fbe1cd34d2ff601b382fcd3b0650468c1d7974a6e61e27684aa4065a4"
BOUNDED_POSTFLIGHT_HOST = "scripts/porota_actions_host.py"
BOUNDED_POSTFLIGHT_FILES = (
    BOUNDED_POSTFLIGHT_HOST,
    "scripts/rc6_trader_bounded_postflight.py",
    "scripts/rc6_dashboard_playwright_postdeploy.py",
    "tests/test_porota_actions_host.py",
    "tests/test_rc6_trader_bounded_postflight.py",
    "tests/test_rc6_302_dashboard_volume.py",
)
FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR = "source_hold_family_historical_first_page_successor_20261228"
FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_SHA256 = "a2056d5fb0edf5bfb628ea688d1fcbf98e59620139c4732d213f99debca35361"
MANAGED_SAME_DOCUMENT_REVISION = "github_managed_same_document_revision_20261228"
MANAGED_SAME_DOCUMENT_REVISION_SHA256 = "161f38284e1038774a82d8451df7142ea32630ff723dfd04daf0c42317441c56"
# Exact source-only successor of the managed physical host window guard. No role,
# release permission, artifact admission, or runtime authority is introduced.
MANAGED_RETIRED_RUNTIME_WINDOW_REVISION = "github_managed_retired_runtime_window_revision_20261229"
MANAGED_RETIRED_RUNTIME_WINDOW_REVISION_SHA256 = "dc04771face0d3807df39dbcd8d4ce7d94ca098c972cae4a5cd4ec4a48b204b8"
MANAGED_RETIRED_RUNTIME_WINDOW_PATH = "scripts/porota_rootless_host.py"
# Preserve the failed-promotion window successor as evidence. The next source-only
# revision permits a verified suspended transition, not promotion or runtime authority.
MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION = "github_managed_suspended_runtime_transition_revision_20261229"
MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION_SHA256 = "a918736cdc9c0a647d4f43ec93e65db01318df2015b560d8086d00720b18d8e5"
MANAGED_SUSPENDED_RUNTIME_TRANSITION_FILES = (
    "scripts/porota_rootless_host.py",
    "scripts/rc6_operator_intent_read_contract.py",
    "scripts/rc6_operator_paper_rearm.py",
    "scripts/porota_operator_intent.py",
    "scripts/porota_actions_intent.py",
)
MANAGED_SUSPENDED_RUNTIME_TRANSITION_UNPINNED_PRIOR = {
    "scripts/rc6_operator_paper_rearm.py": "6f45e7d4655f8237f0b2903173cf86c48d6f90af9781695e3b5f6115ad133f76",
    "scripts/porota_operator_intent.py": "c16fa960639a6eb5dc6890462c9236841ad7dab31e1f53e1711de15dae328cb9",
    "scripts/porota_actions_intent.py": "fc66cd1593ad21664d837dc84618c69939a577438850cb73f4ad666239cd46be",
}
MANAGED_SAME_DOCUMENT_PRIOR = ('scripts/rc6_trader_bounded_postflight.py', 'scripts/rc6_dashboard_playwright_postdeploy.py', 'tests/test_rc6_302_dashboard_volume.py', 'scripts/porota_actions_host.py', 'tests/test_porota_actions_host.py', 'tests/test_rc6_trader_bounded_postflight.py')
MANAGED_SAME_DOCUMENT_FILES = ('scripts/rc6_trader_bounded_postflight.py', 'scripts/rc6_dashboard_playwright_postdeploy.py', 'tests/test_rc6_302_dashboard_volume.py', 'scripts/rc6_trader_same_cut_position_render.py', 'tests/test_rc6_trader_same_cut_position_render.py', 'scripts/rc6_trader_same_cut_source.py', 'tests/test_rc6_trader_same_cut_source.py', 'scripts/porota_actions_host.py', 'tests/test_porota_actions_host.py', 'tests/test_rc6_trader_bounded_postflight.py', 'scripts/porota_rootless_host.py', 'scripts/rc6_trader_same_cut_family_render.py', 'scripts/rc6_trader_same_cut_scalping_render.py', 'scripts/rc6_trader_same_cut_fixed_income_render.py', 'tests/test_rc6_trader_same_cut_family_render.py', 'tests/test_rc6_trader_same_cut_scalping_render.py', 'tests/test_rc6_trader_same_cut_fixed_income_render.py', 'scripts/rc6_trader_same_cut_decision_render.py', 'tests/test_rc6_trader_same_cut_decision_render.py', 'scripts/rc6_telegram_ack_postflight.py', 'tests/test_rc6_telegram_ack_postflight.py')
FAMILY_HISTORICAL_FIRST_PAGE_FILES = (
    "scripts/rc6_dashboard_playwright_postdeploy.py", "tests/test_rc6_302_dashboard_volume.py",
)
SHARED_CATALOG_FIXTURE_SUCCESSOR = "source_hold_shared_catalog_fixture_successor_20261228"
SHARED_CATALOG_FIXTURE_SUCCESSOR_SHA256 = "8b5da1919b6e8174b25b4a9381d034e66678107c04ee01d8878112604e03021d"
POST_PROBE_EXTENSION = "source_hold_post_probe_revision_20261228"
POST_PROBE_REVISION_SHA256 = "563a6b8cd2ac14a7a3a1c17584eeeedcc7f16094e8c1abe7ddfb6b44160a69cb"
DIRECT_NAMESPACE_NAME = "rc6-provider-direct-namespace-observation-readonly.yml"
DIRECT_NAMESPACE_SCRIPT = "scripts/rc6_provider_direct_namespace_observation.py"
DIRECT_NAMESPACE_FILES = (f"{WORKFLOWS}/{DIRECT_NAMESPACE_NAME}", DIRECT_NAMESPACE_SCRIPT,
                          "tests/test_rc6_provider_direct_namespace_observation.py")
# Strictly additive, managed-main metadata-only authority. The previous
# operating catalogue, Promote gates and production secret aliases stay fixed.
PRECLAIM_REVISION = "github_managed_retired_history_preclaim_readonly_revision_20261229"
PRECLAIM_REVISION_SHA256 = "7aebd6bfc108693fc7344a6ecb3cd672990eaa409524a7fb923c4bb8e848c5a4"
PRECLAIM_NAME = "rc6-retired-history-preclaim-readonly.yml"
PRECLAIM_ROLE = "EXACT_PREDECESSOR_METADATA_READ_ONLY"
PRECLAIM_NEW_FILES = (
    f"{WORKFLOWS}/{PRECLAIM_NAME}",
    "scripts/rc6_retired_history_preclaim.py",
    "scripts/rc6_retired_history_preclaim_probe.py",
    "tests/test_rc6_retired_history_preclaim_readonly.py",
    "docs/audit/RC6_RETIRED_HISTORY_PRECLAIM_READONLY_20261229.md",
)
PRECLAIM_SOURCE_FILES = (*PRECLAIM_NEW_FILES,
    "scripts/porota_actions_host.py", "scripts/rc6_droplet_identity_guard.py",
    "scripts/rc6_operator_intent_read_contract.py", "scripts/rc6_retired_runtime_custody.py", "scripts/rc6_r163_trusted_postrun_byte_audit.py",
    "tests/test_rc6_retired_cold_custody.py", "tests/test_rc6_workflow_authority_guard.py", ATTESTED_KEY_HOSTED_TEST)
# The prior one-shot workflow has no authority in this current tree. Its
# exact bytes are retained as inert evidence; the successor is strictly
# distinct and may run only once, on a protected main first attempt.
PRECLAIM_WORKFLOW_PATH = f"{WORKFLOWS}/{PRECLAIM_NAME}"
PRECLAIM_ARCHIVE = "docs/audit/RC6_RETIRED_HISTORY_PRECLAIM_READONLY_SOURCE_CUSTODY_20261229.json"
ACCESS_REVISION = "github_managed_retired_history_access_inspection_20261229"
ACCESS_REVISION_SHA256 = "be588f6007b682099fe4a6a2473a0ca05305350c63b2cd4f4f49ed1194db7efd"
ACCESS_NAME = "rc6-retired-history-access-inspection.yml"
ACCESS_ROLE = "EXACT_PREDECESSOR_ACCESS_METADATA_READ_ONLY"
ACCESS_NEW_FILES = (
    f"{WORKFLOWS}/{ACCESS_NAME}",
    "docs/audit/RC6_RETIRED_HISTORY_ACCESS_INSPECTION_20261229.md",
    PRECLAIM_ARCHIVE,
)
ACCESS_SOURCE_FILES = (*(p for p in PRECLAIM_SOURCE_FILES if p != PRECLAIM_WORKFLOW_PATH),
                       *ACCESS_NEW_FILES)
ACCESS_CHANGED_PRECLAIM_FILES = frozenset({
    "scripts/rc6_retired_history_preclaim.py",
    "scripts/rc6_retired_history_preclaim_probe.py",
    "tests/test_rc6_retired_history_preclaim_readonly.py",
    "tests/test_rc6_workflow_authority_guard.py",
    ATTESTED_KEY_HOSTED_TEST,
})
# Consumed READ_ONLY authority: both source revisions are historical evidence.
ACCESS_RETIREMENT = "github_managed_retired_history_access_retirement_revision_20261229"
ACCESS_RETIREMENT_SHA256 = "85303c903071d7a048c6c28c7d79fbe212465d9d8c7372951885fb37e6f17c3f"
ACCESS_WORKFLOW_PATH = f"{WORKFLOWS}/{ACCESS_NAME}"
ACCESS_ARCHIVE = "docs/audit/RC6_RETIRED_HISTORY_ACCESS_INSPECTION_SOURCE_CUSTODY_20261229.json"
ACCESS_DOC = "docs/audit/RC6_RETIRED_HISTORY_ACCESS_INSPECTION_20261229.md"
ACCESS_ARCHIVE_FILES = (ACCESS_WORKFLOW_PATH, "scripts/rc6_retired_history_preclaim.py",
    "scripts/rc6_retired_history_preclaim_probe.py", "tests/test_rc6_retired_history_preclaim_readonly.py", ACCESS_DOC)
ACCESS_RETIREMENT_BOUNDED_FILES = (
    "scripts/porota_actions_host.py", "scripts/porota_rootless_host.py", "tests/test_porota_actions_host.py")
ACCESS_RETIREMENT_CHANGED_FILES = frozenset({
    "scripts/rc6_retired_history_preclaim.py", "scripts/rc6_retired_history_preclaim_probe.py",
    "tests/test_rc6_retired_history_preclaim_readonly.py", "scripts/porota_actions_host.py",
    "scripts/rc6_retired_runtime_custody.py", "tests/test_rc6_retired_cold_custody.py",
    "tests/test_rc6_workflow_authority_guard.py", ATTESTED_KEY_HOSTED_TEST, ACCESS_DOC})
ACCESS_RETIREMENT_FILES = (*(p for p in ACCESS_SOURCE_FILES if p != ACCESS_WORKFLOW_PATH), ACCESS_ARCHIVE)
# Current bounded-byte successor; all earlier rows and archive pins immutable.
RETIRED_BUDGET_REVISION = "github_managed_retired_history_budget_successor_20261230"
RETIRED_BUDGET_REVISION_SHA256 = "2ef355a6356f7e891aa195a6d735444e77e8170d369ce3f279046c6b4e221a85"
RETIRED_BUDGET_FILES = ("scripts/rc6_retired_runtime_custody.py",
                        "tests/test_rc6_retired_history_preclaim_readonly.py")
# The two independent synthetic catalog fixtures must copy the identical
# reviewed source inventory. A new pin may never silently omit test inputs.
SOURCE_HOLD_FIXTURE_FILES = tuple(sorted({SECURITY_METADATA_SCRIPT, *CONTROL_HOSTED_FILES,
    *LOCAL_BINDING_FILES, *TOOLCHAIN_MEASUREMENT_FILES, *LIVE_RCA_NEW_MEASUREMENT_FILES,
    *NEW_KEY_PROBE_FILES, *DIRECT_NAMESPACE_FILES, *ATTESTED_KEY_FILES, *PROVIDER_ELF_FILES,
    *BOUNDED_POSTFLIGHT_FILES, *MANAGED_SAME_DOCUMENT_FILES,
    *MANAGED_SUSPENDED_RUNTIME_TRANSITION_FILES, *ACCESS_RETIREMENT_FILES}))
# Exact source-only scope successor. The retained historical checkpoint pin
# and every earlier manifest row remain immutable. This projective guard
# recognizes only the reviewed raw postimage, not arbitrary metadata or cap changes.
CHECKPOINT_SCOPE_EXPANSION_TEST_PATH = 'tests/test_rc6_main_pr_scope_expansion.py'
CHECKPOINT_SCOPE_EXPANSION_TEST_SHA256 = '7a4e9fac3d80e9b57e25bd885787f4e06bf631be54849faedfc3ff91b8018e02'
CHECKPOINT_SCOPE_EXPANSION_OLD_SHA256 = 'd74314f894b701348ce4051480102cfd01cace948da397ae9a2e516d4ddbde52'
CHECKPOINT_SCOPE_EXPANSION_NEW_SHA256 = '955ed615e0aa4a3703f722f6768936140265a7db07d00c4126567da876d89f82'
CHECKPOINT_SCOPE_EXPANSION_HUNKS = (
    (b"          python3 -m unittest discover -s tests -p 'test_rc6_main_pr_governance.py'\n", b'          python3 -m unittest discover -s tests -p \'test_rc6_main_pr_governance.py\'\n          # The governance-only adoption PR runs the exact old trusted base.\n          # Every subsequent trusted base must carry and execute the new test.\n          if test "$(git rev-parse HEAD)" != \'22937d5d15ad3b5c02784cc2e286f34785234cf1\'; then\n            test -f tests/test_rc6_main_pr_scope_expansion.py\n            python3 -m unittest discover -s tests -p \'test_rc6_main_pr_scope_expansion.py\'\n          fi\n'),
    (b'          PAGE_SIZE = 100\n', b'          # Reviewed source-only enlargement for the one unified integration PR.\n          # This does not change ownership, authority, base/head or deploy rules.\n          # Keep the previously proven 1000-file bound; no generic allowance.\n          UNIFIED_MAX_FILES = 1000\n          UNIFIED_PR_NUMBER = 1499\n          UNIFIED_BRANCH = "rc6/323-integracion-unica-fix-forward-20261231"\n          UNIFIED_WORKSTREAM = "RC6_323_STAGEZP_UNIFIED_FIX_FORWARD_20270101"\n          UNIFIED_REPOSITORY_ID = 1338680554\n          PAGE_SIZE = 100\n'),
    (b'          def changed_paths(event, fetch_page):\n', b'          def unified_scope(pr):\n              if (type(pr.get("number")) is not int or pr["number"] != UNIFIED_PR_NUMBER\n                      or pr["base"]["ref"] != "main"\n                      or pr["head"]["ref"] != UNIFIED_BRANCH):\n                  return False\n              for side in ("base", "head"):\n                  repo = pr[side].get("repo")\n                  if (type(repo) is not dict or repo.get("full_name") != REPO\n                          or type(repo.get("id")) is not int\n                          or repo["id"] != UNIFIED_REPOSITORY_ID):\n                      return False\n              return field(pr.get("body") or "", "Workstream ID") == UNIFIED_WORKSTREAM\n\n\n          def changed_paths(event, fetch_page):\n'),
    (b'                  budget = RECOVERY_MAX_FILES\n              if type(total) is not int or not 1 <= total <= budget:', b'                  budget = RECOVERY_MAX_FILES\n              unified = unified_scope(pr)\n              if unified:\n                  budget = UNIFIED_MAX_FILES\n              if type(total) is not int or not 1 <= total <= budget:'),
    (b'                  if count == total:\n                      return changed\n', b'                  if count == total:\n                      # Prove terminal absence for the new expanded scope.\n                      # This is bounded by eleven pages at the 1000-file cap.\n                      if unified:\n                          terminal = fetch_page(page + 1)\n                          if type(terminal) is not list or terminal:\n                              raise ValueError("MAIN_PR_FILES_PAGINATION_MISMATCH")\n                      return changed\n'),
    (b'          def main():\n', b'          def verify_current_snapshot(event, current):\n              pr = event["pull_request"]\n              if any(current[side]["sha"] != pr[side]["sha"] for side in ("base", "head")):\n                  raise ValueError("MAIN_PR_BASE_OR_HEAD_MOVED")\n              # PR metadata/roster may change without advancing either Git SHA.\n              # The expanded scope requires an unchanged authenticated snapshot.\n              if unified_scope(pr) and (\n                      not unified_scope(current)\n                      or type(current.get("changed_files")) is not int\n                      or any(current.get(key) != pr.get(key)\n                             for key in ("number", "changed_files", "body"))):\n                  raise ValueError("MAIN_PR_UNIFIED_METADATA_DRIFT")\n\n\n          def main():\n'),
    (b'              if any(current[side]["sha"] != event["pull_request"][side]["sha"] for side in ("base", "head")):\n                  raise ValueError("MAIN_PR_BASE_OR_HEAD_MOVED")\n', b'              verify_current_snapshot(event, current)\n'),
)
# Exact ownership-epoch successor: reverse only the reviewed new bytes
# onto the previous scope projection, then retain every historical pin.
CHECKPOINT_SCOPE_EXPANSION_EPOCH_NEW_SHA256 = '7d679c4cdf812bbe5e2dcc047b2358dcb7a63e2f888c270ca73c904671f82fdc'
CHECKPOINT_SCOPE_EXPANSION_EPOCH_SOURCE_PINS = {'scripts/rc6_ownership_ledger_epoch.py': 'd81bb865b763d8375ec59f876e860f3f0ac8a13eba4130ad903073856076e179', 'tests/test_rc6_ownership_ledger_epoch.py': 'e103455ba92a1a740dfe7e90409614090336d44b6d2632dc14cda23c5af134f7'}
CHECKPOINT_SCOPE_EXPANSION_EPOCH_HUNKS = (
    (b"            test -f tests/test_rc6_main_transition_guard.py\n            python3 -m unittest discover -s tests -p 'test_rc6_main_transition_guard.py'\n          fi\n      - name: Require current main PR workstream declaration\n        if: github.event.pull_request.base.ref == 'main'\n        shell: bash\n", b'            test -f tests/test_rc6_main_transition_guard.py\n            python3 -m unittest discover -s tests -p \'test_rc6_main_transition_guard.py\'\n          fi\n          # Only the exact first-adoption predecessor lacks the epoch files.\n          # Every later trusted base must run the epoch regression.\n          if test "$(git rev-parse HEAD)" != \'cff39c62a762b2a8fe1d3fe9502ca2aefe24c9ad\'; then\n            test -f scripts/rc6_ownership_ledger_epoch.py\n            test -f tests/test_rc6_ownership_ledger_epoch.py\n            python3 -m unittest discover -s tests -p \'test_rc6_ownership_ledger_epoch.py\'\n          fi\n      - name: Require current main PR workstream declaration\n        if: github.event.pull_request.base.ref == \'main\'\n        shell: bash\n'),
    (b'          UNIFIED_WORKSTREAM = "RC6_323_STAGEZP_UNIFIED_FIX_FORWARD_20270101"\n          UNIFIED_REPOSITORY_ID = 1338680554\n          PAGE_SIZE = 100\n\n\n          def field(body, name):\n', b'          UNIFIED_WORKSTREAM = "RC6_323_STAGEZP_UNIFIED_FIX_FORWARD_20270101"\n          UNIFIED_REPOSITORY_ID = 1338680554\n          PAGE_SIZE = 100\n          # Exact sealed predecessor census and authentic successor; only\n          # the protected trusted-base checkout may select this policy.\n          OWNERSHIP_EPOCH_POLICY = {\'schema\': \'rc6.ownership-ledger-epoch.v1\', \'closed\': [{\'number\': 980, \'issue_id\': 6216186179, \'count\': 2500, \'sha256\': \'6cf7bd88041ac6224086ef74f555776357f0048205d3fa988c0da81fc75ee168\'}], \'active_number\': 1502, \'active_issue_id\': 7442707285}\n\n\n          def field(body, name):\n'),
    (b'              raise ValueError("MAIN_PR_COMMENTS_BUDGET_EXCEEDED")\n\n\n          def validate_lease(event, receipt, comments, changed):\n              body = receipt.get("body") or ""\n              if (receipt.get("issue_url", "").rsplit("/", 1)[-1] != "980"\n                      or receipt.get("user", {}).get("login") != OWNER\n                      or type(receipt.get("id")) is not int\n                      or field(body, "Ownership status") != "ACTIVE"):\n', b'              raise ValueError("MAIN_PR_COMMENTS_BUDGET_EXCEEDED")\n\n\n          def validate_lease(event, receipt, comments, changed, *, active_issue=980):\n              body = receipt.get("body") or ""\n              if (receipt.get("issue_url", "").rsplit("/", 1)[-1] != str(active_issue)\n                      or receipt.get("user", {}).get("login") != OWNER\n                      or type(receipt.get("id")) is not int\n                      or field(body, "Ownership status") != "ACTIVE"):\n'),
    (b'                      raise ValueError("MAIN_PR_OVERLAPPING_ACTIVE_LEASE")\n\n\n          def verify_current_snapshot(event, current):\n              pr = event["pull_request"]\n              if any(current[side]["sha"] != pr[side]["sha"] for side in ("base", "head")):\n                  raise ValueError("MAIN_PR_BASE_OR_HEAD_MOVED")\n', b'                      raise ValueError("MAIN_PR_OVERLAPPING_ACTIVE_LEASE")\n\n\n          def verify_current_snapshot(event, current, *, epoch_active=False):\n              pr = event["pull_request"]\n              if any(current[side]["sha"] != pr[side]["sha"] for side in ("base", "head")):\n                  raise ValueError("MAIN_PR_BASE_OR_HEAD_MOVED")\n'),
    (b'                      or any(current.get(key) != pr.get(key)\n                             for key in ("number", "changed_files", "body"))):\n                  raise ValueError("MAIN_PR_UNIFIED_METADATA_DRIFT")\n\n\n          def main():\n', b'                      or any(current.get(key) != pr.get(key)\n                             for key in ("number", "changed_files", "body"))):\n                  raise ValueError("MAIN_PR_UNIFIED_METADATA_DRIFT")\n              if epoch_active and (\n                      type(current.get("changed_files")) is not int\n                      or any(current.get(key) != pr.get(key)\n                             for key in ("number", "changed_files", "body"))\n                      or current.get("state") != "open"\n                      or current["base"].get("ref") != "main"\n                      or any(current[side].get("ref") != pr[side].get("ref")\n                             or any(not isinstance(source[side].get("repo"), dict)\n                                    or source[side]["repo"].get("full_name") != REPO\n                                    or type(source[side]["repo"].get("id")) is not int\n                                    or source[side]["repo"]["id"] != UNIFIED_REPOSITORY_ID\n                                    for source in (current, pr)) for side in ("head", "base"))):\n                  raise ValueError("MAIN_PR_LEDGER_METADATA_DRIFT")\n\n\n          def main():\n'),
    (b'              number = event["pull_request"].get("number")\n              if type(number) is not int or number < 1:\n                  raise ValueError("MAIN_PR_NUMBER_INVALID")\n              comments = owner_comments(lambda page: fetch_json(\n                  api + "/issues/980/comments?per_page=100&page=" + str(page), token, 6 * 1024 * 1024))\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  # The bridge is evaluated ONLY by trusted-base code and\n                  # bounded authenticated Git trees, never PR-proposed code.\n                  sys.path.insert(0, str(Path("trusted-base").resolve()))\n', b'              number = event["pull_request"].get("number")\n              if type(number) is not int or number < 1:\n                  raise ValueError("MAIN_PR_NUMBER_INVALID")\n              epoch = None\n              if OWNERSHIP_EPOCH_POLICY is not None:\n                  # Only code checked out at exact trusted-base ref may name\n                  # the active epoch. No issue ID is sourced from the PR body.\n                  sys.path.insert(0, str(Path("trusted-base").resolve()))\n                  from scripts.rc6_ownership_ledger_epoch import load_ledger\n                  epoch = load_ledger(OWNERSHIP_EPOCH_POLICY,\n                                      lambda path, bound: fetch_json(api + path, token, bound))\n                  epoch.verify_current_receipt(receipt)\n                  comments = epoch.comments\n              else:\n                  comments = owner_comments(lambda page: fetch_json(\n                      api + "/issues/980/comments?per_page=100&page=" + str(page), token, 6 * 1024 * 1024))\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  if epoch is not None:\n                      raise ValueError("MAIN_PR_LEDGER_HISTORICAL_BRIDGE_REPLAY")\n                  # The bridge is evaluated ONLY by trusted-base code and\n                  # bounded authenticated Git trees, never PR-proposed code.\n                  sys.path.insert(0, str(Path("trusted-base").resolve()))\n'),
    (b'                      api + "/pulls/" + str(number) + "/files?per_page=100&page=" + str(page),\n                      token, 6 * 1024 * 1024))\n                  workstream = validate(event, receipt, changed)\n                  validate_lease(event, receipt, comments, changed)\n              current = fetch_json(api + "/pulls/" + str(number), token, 1024 * 1024)\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  bridge.verify_current_refs(event, current, lambda path: fetch_json(api + path, token, 1024 * 1024))\n              verify_current_snapshot(event, current)\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  print("RC6_MAIN_BRIDGE=GREEN|scope=SOURCE_ONLY|deploy_authorized=false|runtime=NO_VERIFICADO")\n              print("MAIN_PR_OWNERSHIP_METADATA=GREEN|workstream=" + workstream)\n', b'                      api + "/pulls/" + str(number) + "/files?per_page=100&page=" + str(page),\n                      token, 6 * 1024 * 1024))\n                  workstream = validate(event, receipt, changed)\n                  validate_lease(event, receipt, comments, changed,\n                                 active_issue=epoch.current.number if epoch is not None else 980)\n              if epoch is not None:\n                  epoch.verify_current_unchanged(lambda path, bound: fetch_json(api + path, token, bound))\n                  print("OWNERSHIP_LEDGER_ROTATION=" + epoch.rotation_status())\n              current = fetch_json(api + "/pulls/" + str(number), token, 1024 * 1024)\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  bridge.verify_current_refs(event, current, lambda path: fetch_json(api + path, token, 1024 * 1024))\n              if epoch is None:\n                  verify_current_snapshot(event, current)\n              else:\n                  verify_current_snapshot(event, current, epoch_active=True)\n              if field(body, "Scope paths") == "RC6_MAIN_BASELINE322_BRIDGE_V1":\n                  print("RC6_MAIN_BRIDGE=GREEN|scope=SOURCE_ONLY|deploy_authorized=false|runtime=NO_VERIFICADO")\n              print("MAIN_PR_OWNERSHIP_METADATA=GREEN|workstream=" + workstream)\n'),
)
DIRECT_NAMESPACE_CONTRACT_SHA256 = "b6656774e00f5b1adb95d3c87fcdb390a5ce74181d4fe530f97e710998861e26"
PROBE_REPORT_REVISION_PATHS = (NEW_KEY_PROBE_SCRIPT, "tests/test_rc6_rotation_new_environment_probe.py")

COMPACT_JOBS = {
    SECURITY_METADATA_ROLE: {"observe-metadata"},
    "CHECKPOINT_ATTESTATION": {"checkpoint-attestation"},
    "CI_OFFHOST": {"infrastructure", "product-source", "control-source", "control-custody-observation",
                   "control-resolute-observation", "application"},
    "EXACT_PREDEPLOY": {"artifact-gate", "release-evidence-required"},
    "PROMOTE": {"promote"},
    "HOST_MAINTENANCE": {"host"},
    "PAPER_REARM": {"intent"},
    "SCHEDULER_CANARY": {"classify-github-event"},
}
COMPACT_HOST_STEPS = HOST_STEPS

# Historical catalogue and earlier byte pins stay immutable. Only this exact
# additive successor changes file coordinates; it does not activate a role.
PRODUCTION_PATHS_EXTENSION = "source_hold_production_paths_revision_20261227"
SOURCE_HOLD_PRODUCTION_PATHS_REVISION_SHA256 = "d29c83e2f91b84dc820173664e6595c01df46d3b976f8a5d9675257973469f11"
PRODUCTION_PATH_MIGRATION = {
    "porota-deploy-v2-promote.yml": ("porota-deploy-v2-promote-production.yml", 367852515),
    "porota-rootless-host.yml": ("porota-rootless-host-production.yml", 418814242),
    "rc6-paper-rearm.yml": ("rc6-paper-rearm-production.yml", 401188487),
}


MANAGED_MODE = "GITHUB_MANAGED_V1"
MANAGED_REVISION = "github_managed_release_revision_20261228"
# Set by the integration owner after reviewing the two final workflow bytes.
# The initial source-only implementation cannot activate an unpinned revision.
MANAGED_REVISION_SHA256 = "40dc47776b5aebe838a577a9d6f8d49ddf30c19e1a5a44586623060b5322cac3"
MANAGED_PREDEPLOY = "porota-predeploy-v2.yml"
MANAGED_SCHEDULE_DIAGNOSTIC_REVISION = "github_managed_predeploy_schedule_diagnostic_successor_20261230"
MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_SHA256 = "b1aa77e2ff47e30a73d64ca5daf89f2dd412867ddd9c0a5d348e709c86ad9545"
MANAGED_SCHEDULE_DIAGNOSTIC_PRIOR_SOURCE = {'scripts/rc6_ci_parallel_runner.py': 'ff85ccf7154f344055c4ea4110be45de7dc8882da18c5c5a1b55e5ca02625ee3', 'tests/test_rc6_ci_parallel_runner.py': '4a5aec73fd49e61d020bc587b205e540f0f03fce1d433ae234b22cd3de1dff2a', 'scripts/rc6_ci_source_product.py': '64388074d0045226d698b3af0a0ebd961ebc791244a231d15a30c143ae7f2460', 'scripts/porota_ci.py': '1e2d5fc322b279c1317605fffa0bae295e63eebaaede5dd900b691cf39ae6902'}
MANAGED_SCHEDULE_DIAGNOSTIC_NEW_SOURCE = ('scripts/rc6_ci_shard_schedule_diagnostic.py', 'tests/test_rc6_ci_shard_schedule_diagnostic.py', 'tests/test_rc6_ci_shard_schedule_adapters.py', 'tests/test_rc6_ci_schedule_diagnostic_authority.py')
FCI_NAMESPACE_REVISION = "github_managed_exact_fci_namespace_diagnostic_20261230"
FCI_NAMESPACE_REVISION_SHA256 = "ebb3341fb6435bb08ecbf7a6f682606ab2bd66f00268d572b72a16781a542d72"
FCI_NAMESPACE_WORKFLOW = "rc6-fci-namespace-diagnostic.yml"
from scripts import rc6_fci_namespace_authority as fci_namespace_authority
from scripts import rc6_fci_namespace_authority_v2 as fci_namespace_authority_v2
FCI_NAMESPACE_V2_REVISION = "github_managed_exact_fci_namespace_diagnostic_v2_successor_20261230"
FCI_NAMESPACE_V2_REVISION_SHA256 = "085e723c05967d43f862a2ddb6eb8a32881a32526f68804e147fb8e3566d048a"
FCI_NAMESPACE_V2_WORKFLOW = "rc6-fci-namespace-diagnostic-v2.yml"
from scripts import rc6_current_metadata_broad_authority as current_metadata_broad_authority
CURRENT_METADATA_BROAD_REVISION = "github_managed_exact_broad_current_metadata_diagnostic_20261230"
CURRENT_METADATA_BROAD_REVISION_SHA256 = "9aa4b406e9b069150c9615f6f34a1ddaf75ad51e6587747dc84a41efd2ae0979"
CURRENT_METADATA_BROAD_WORKFLOW = "rc6-current-metadata-broad-diagnostic.yml"
from scripts import rc6_fci_promote6_namespace_authority as fci_promote6_namespace_authority
FCI_PROMOTE6_NAMESPACE_REVISION = 'github_managed_exact_fci_promote6_namespace_diagnostic_20261230'
FCI_PROMOTE6_NAMESPACE_REVISION_SHA256 = 'edd1155149226b11d5fd142c6125a25087b95f72d4af6e51ded704be7d71773b'
FCI_PROMOTE6_NAMESPACE_WORKFLOW = 'rc6-fci-promote6-namespace-diagnostic.yml'
from scripts import rc6_a386_source_custody_successor as a386_custody
A386_CUSTODY_REVISION = a386_custody.REVISION
A386_CUSTODY_REVISION_SHA256 = "0e142d4b65900de20aabc12dacba2ff5abcfb1696f67c6947e0448ebefcb59c9"
from scripts import rc6_ancestor_metadata_authority as ancestor_metadata_authority
ANCESTOR_METADATA_REVISION = ancestor_metadata_authority.REVISION
ANCESTOR_METADATA_REVISION_SHA256 = "11301e4d8374d406e5bf7f153f843e9ad19d4c1e131c8171f15236ed70d3b24e"
from scripts import rc6_ancestor_catalog_custody as ancestor_catalog_custody
ANCESTOR_CATALOG_CUSTODY_REVISION = ancestor_catalog_custody.REVISION
ANCESTOR_CATALOG_CUSTODY_REVISION_SHA256 = "cdaac9cd79cbdbd56eaf6c29b06a3172945a4442e35ecbc06b34d03f36a679f3"
from scripts import rc6_provisioner_source_custody as provisioner_custody
PROVISIONER_CUSTODY_REVISION = provisioner_custody.REVISION
PROVISIONER_CUSTODY_REVISION_SHA256 = "beb881ab79bf992a00d3333db10a7afe496416d9c066082c92d42ef60c8856c3"
from scripts import rc6_ancestor_pre_repair_authority as pre_repair_authority
PRE_REPAIR_AUTHORITY_REVISION = pre_repair_authority.REVISION
PRE_REPAIR_AUTHORITY_REVISION_SHA256 = "5e5ff226bbc165ccfe5d5b06b977953df649254e51bb61a7bbef6eaf1260a342"
from scripts import rc6_pre_repair_catalog_custody as pre_repair_custody
PRE_REPAIR_CUSTODY_REVISION = pre_repair_custody.REVISION
PRE_REPAIR_CUSTODY_REVISION_SHA256 = "8037a614613b2ad62a9a9e71efddb476b57ccc420c270f8afc394164b5461a37"
ancestor_pre_repair_authority=pre_repair_authority
ANCESTOR_PRE_REPAIR_REVISION=PRE_REPAIR_AUTHORITY_REVISION
ANCESTOR_PRE_REPAIR_REVISION_SHA256=PRE_REPAIR_AUTHORITY_REVISION_SHA256
pre_repair_catalog_custody=pre_repair_custody
# Compatibility name denotes the pure row/source contract, not the actor.
from scripts import rc6_ancestor_pre_repair_contract_v2 as ancestor_pre_repair_authority_v2
from scripts import rc6_pre_repair_v2_catalog_custody as pre_repair_v2_custody
ANCESTOR_PRE_REPAIR_V2_REVISION = ancestor_pre_repair_authority_v2.REVISION
ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256 = "33771b985bcb1a012042d3a5f1ab8ed94975f9bb81ae9655f0fdce9f1a89cd20"
PRE_REPAIR_V2_CUSTODY_REVISION = pre_repair_v2_custody.REVISION
PRE_REPAIR_V2_CUSTODY_REVISION_SHA256 = "b33196e5fd266cbc0334bc41e57c2f1c8846530a726b81427edfd83f15602ccd"
# Unsealed local integration: all three independent pins MUST be finalized
# together only after exact actor/fixture review. None never admits an actor.
from scripts import rc6_ancestor_boundary_contract_v3 as ancestor_boundary_v3
from scripts import rc6_ancestor_boundary_catalog_custody_v3 as ancestor_boundary_v3_custody
from scripts import rc6_p1_b4_source_transition as p1_b4_source_transition
# Proposed source-only review seal; managed A14 independently authenticates this exact intent.
P1_B4_SOURCE_TRANSITION_SHA256 = "e197ce54863c4369b5d00c1d9789d6e69abea9f01684562f8a88eb3dd1dbb239"
ANCESTOR_BOUNDARY_V3_REVISION = ancestor_boundary_v3.REVISION
ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION = ancestor_boundary_v3_custody.REVISION
ANCESTOR_BOUNDARY_V3_REVISION_SHA256 = "a6d13917932edef1e0709b5717e090a7b80e3b39a19459fd838a6dfa29419fee"
ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256 = "15a632b4c2f846cc2c75be810285fd486f5f2fc8a18b8c07ec8d6e2e3a839005"
ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256 = "4ee5e7c4ae408b7ab211e8512424adb0eb6146417e7d55c217fc0a18820be5b2"
SOURCE_HOLD_FIXTURE_FILES = tuple(sorted(set(SOURCE_HOLD_FIXTURE_FILES)
    | set(MANAGED_SCHEDULE_DIAGNOSTIC_PRIOR_SOURCE) | set(MANAGED_SCHEDULE_DIAGNOSTIC_NEW_SOURCE)
    | set(fci_namespace_authority.SOURCE_FILES)
    | set(fci_namespace_authority_v2.NEW_PATHS)
    | set(fci_namespace_authority_v2.PRIOR_FIXTURES)
    | set(current_metadata_broad_authority.NEW_PATHS)
    | set(fci_promote6_namespace_authority.NEW_PATHS)
    | set(a386_custody.NEW_PINS)
    | set(ancestor_metadata_authority.NEW_PATHS)
    | set(ancestor_catalog_custody.NEW_PINS)
    | set(provisioner_custody.FIXTURE_FILES)
    | set(pre_repair_authority.NEW_PATHS)
    | set(pre_repair_custody.NEW_PINS)
    | set(ancestor_pre_repair_authority_v2.NEW_PATHS)
    | set(pre_repair_v2_custody.NEW_PINS)
    | {fci_namespace_authority_v2.PLAN, CHECKPOINT_SCOPE_EXPANSION_TEST_PATH}
    | set(CHECKPOINT_SCOPE_EXPANSION_EPOCH_SOURCE_PINS)))

MANAGED_PROMOTE = "porota-deploy-v2-promote-production.yml"
MANAGED_MAIN_GATE = (
    "github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
    "github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && "
    "github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
    "github.run_attempt == 1 && inputs.candidate_sha == github.sha")
MANAGED_FOLLOW_GATE = MANAGED_MAIN_GATE + " && needs.admit.result == 'success'"
MANAGED_CONTROL_CMD = ('python3 -B -m scripts.rc6_managed_release control '
    '--candidate-sha "$CANDIDATE_SHA" --ci-run-id "$CI_RUN_ID" '
    '--predeploy-run-id "$GITHUB_RUN_ID" --output "$RUNNER_TEMP/managed-ci.json"')
MANAGED_ACQUIRE_CMD = ('python3 -B -m scripts.rc6_managed_release acquire '
    '--directory "$RUNNER_TEMP/porota/release" --candidate-sha "$CANDIDATE_SHA" '
    '--ci-run-id "$CI_RUN_ID" --predeploy-run-id "$PREDEPLOY_RUN_ID" '
    '--artifact-id "$ARTIFACT_ID" --artifact-digest "$ARTIFACT_DIGEST"')
MANAGED_ACTIONS = frozenset({"actions/checkout", "actions/setup-python", "actions/upload-artifact",
                            "docker/setup-buildx-action", "docker/build-push-action"})
MANAGED_PREDEPLOY_STEPS = (
    "Checkout exact candidate", "Select the release Python version", "Classify the exact base and candidate trees",
    "Prepare pinned policy parser", "Verify source workflow authority (no remote or runtime authorization)",
    "Verify active documentation authority", "Record validated documentation changes",
    "Verify source, PAPER policy and tracked credentials", "Select a digest-verified BuildKit origin",
    "Set up reusable dependency layers", "Build candidate exactly once", "Build isolated hash-verified archival SDK test overlay",
    "Test code and actual PAPER HTTP behavior on the same image", "Exercise the candidate dashboard in Chromium on synthetic data",
    "Observe typed RCA evidence (diagnostic only)", "Preserve sanitized RCA diagnostic (not a release artifact)",
    "Preserve exact-image Python runtime parity receipt", "Preserve exact-image archival SDK parity receipt",
    "Preserve the dashboard coverage receipt", "Export and validate the immutable release", "Upload one validated artifact",
    "Record release identity")
MANAGED_PROMOTE_STEPS = (
    "Checkout exact product revision", "Verify and download the exact tested release",
    "Execute rootless procedure and verify physical receipt", "Identify the installed IOL release",
    "Prepare Chromium on the Actions runner", "Verify the actual authenticated dashboard with Playwright",
    "Record the integral audit verdict", "Preserve physical evidence, including failures",
    "Observe typed runtime RCA evidence (diagnostic only)", "Preserve sanitized runtime RCA diagnostic (not a release artifact)",
    "Report observed state")


class WorkflowAuthorityRed(ValueError):
    """Fixed codes only; do not leak parsed credentials or expressions."""


def require(condition, code):
    if not condition:
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_" + code)


class _UniqueLoader(yaml.SafeLoader):
    """Use true/false booleans, preserve YAML 1.2 on, reject duplicate keys."""


_UniqueLoader.yaml_implicit_resolvers = {
    key: [row for row in rows if row[0] != "tag:yaml.org,2002:bool"]
    for key, rows in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_UniqueLoader.add_implicit_resolver("tag:yaml.org,2002:bool",
                                   re.compile(r"^(true|false|True|False|TRUE|FALSE)$"),
                                   list("tTfF"))


def _unique_map(loader, node):
    result = {}
    for key_node, val_node in node.value:
        key = loader.construct_object(key_node)
        require(isinstance(key, str) and key not in result, "DUPLICATE_OR_INVALID_KEY")
        result[key] = loader.construct_object(val_node)
    return result


_UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_map)


def _json_map(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_OR_INVALID_KEY")
        result[key] = value
    return result


def _yaml(path):
    require(path.is_file() and not path.is_symlink(), "WORKFLOW_FILE_INVALID")
    value = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueLoader)
    require(isinstance(value, dict), "INPUT_INVALID")
    return value


def _expression(value):
    if not isinstance(value, str):
        return value
    value = value.strip()
    if value.startswith("${{") and value.endswith("}}"):
        value = value[3:-2].strip()
    return " ".join(value.split())


def _owner_gate(ref):
    return ("github.repository == 'mbalbo2023/Porota-trading' && "
            f"github.ref == 'refs/heads/{ref}' && "
            "github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023'")


def _permissions(mapping):
    require(isinstance(mapping, dict) and mapping.get("contents") == "read"
            and all(v in ("read", "none") for v in mapping.values()), "PERMISSION_DENIED")


def _secrets_in(value):
    if isinstance(value, dict):
        return any(_secrets_in(k) or _secrets_in(v) for k, v in value.items())
    if isinstance(value, list):
        return any(_secrets_in(v) for v in value)
    return isinstance(value, str) and any(SECRET.search(x) for x in EXPR.findall(value))


def _host_env_in(value):
    if isinstance(value, dict):
        return (any(k.upper() in LEGACY_HOST_SECRET_NAMES | PRODUCTION_SECRET_NAMES | {TEMPORARY_ROTATION_SECRET} for k in value)
                or any(_host_env_in(v) for v in value.values()))
    if isinstance(value, list):
        return any(_host_env_in(v) for v in value)
    return False


def _reject_unscoped(value):
    require(not _secrets_in(value) and not _host_env_in(value), "CREDENTIAL_SCOPE_DENIED")


def _inspect_jobs(role, document, *, compact=False):
    _permissions(document.get("permissions"))
    _reject_unscoped({k: v for k, v in document.items() if k != "jobs"})
    jobs = document["jobs"]
    roles = COMPACT_JOBS if compact else ROLE_JOBS
    host_steps = COMPACT_HOST_STEPS if compact else HOST_STEPS
    require(isinstance(jobs, dict) and set(jobs) == roles[role], "JOB_SET_INVALID")
    seen = set()
    for job_id, job in jobs.items():
        require("uses" not in job and "secrets" not in job, "REUSABLE_JOB_DENIED")
        if compact:
            scoped = (job.get("environment") == "production" if role in PRODUCTION_HOST_ROLES
                      else "environment" not in job)
            runners = ({"ubuntu-26.04"} if role == "CI_OFFHOST" and job_id == "control-resolute-observation"
                       else {"ubuntu-latest", "ubuntu-24.04"})
            require(scoped and job.get("runs-on") in runners,
                    "SOURCE_HOLD_ENVIRONMENT_OR_RUNNER_DENIED")
        if "permissions" in job:
            _permissions(job["permissions"])
        _reject_unscoped({k: v for k, v in job.items() if k != "steps"})
        for step in job["steps"]:
            scope = role, job_id, step.get("name")
            # Unreviewed local/composite actions may hide additional authority.
            require(not str(step.get("uses", "")).startswith(("./", "docker://")), "LOCAL_ACTION_DENIED")
            if scope not in host_steps:
                _reject_unscoped(step)
                continue
            env = step.get("env", {})
            aliases = dict(PRODUCTION_HOST_SECRET_MAP) if compact else {key:key for key in HOST_KEYS}
            if compact and role == "PROMOTE":
                aliases.update(PROMOTE_IDENTITY_SECRET_MAP)
            require(scope not in seen and set(env) >= set(aliases), "HOST_STEP_SCOPE_INVALID")
            for key, alias in aliases.items():
                require(env[key] == "${{ secrets." + alias + " }}", "HOST_STEP_SCOPE_INVALID")
            _reject_unscoped({k: v for k, v in step.items() if k != "env"})
            _reject_unscoped({k: v for k, v in env.items() if k not in aliases})
            seen.add(scope)
    require(seen == {scope for scope in host_steps if scope[0] == role},
            "HOST_STEP_SCOPE_INVALID")


def _check_role(role, doc, stage, ref):
    events = doc.get("on")
    require(isinstance(events, dict), "EVENT_SET_INVALID")
    jobs = doc["jobs"]
    if role in {"PROMOTE", "HOST_MAINTENANCE", "PAPER_REARM"}:
        require(set(events) == {"workflow_dispatch"}, "EVENT_SET_INVALID")
        concurrency = doc.get("concurrency", {})
        expected_group = MUTEX if role != "HOST_MAINTENANCE" else (
            "${{ inputs.operation == 'inspect' && format('porota-inspect-{0}', github.run_id) || 'rc6-unified-paper-deploy' }}")
        require(concurrency == {"group": expected_group, "cancel-in-progress": False}
                and concurrency["cancel-in-progress"] is False, "WRITER_MUTEX_INVALID")
        job = next(iter(jobs.values()))
        if stage == "SOURCE_BRIDGE_HOLD":
            require(job.get("if") is False, "SOURCE_HOLD_WRITER_DENIED")
        else:
            expected_ref = "main" if role == "HOST_MAINTENANCE" else ref
            require(_expression(job.get("if")) == _owner_gate(expected_ref), "EXACT_OWNER_REF_REQUIRED")
    elif role == "EXACT_PREDEPLOY":
        require(set(events) == {"pull_request"}, "EVENT_SET_INVALID")
        branches = events["pull_request"].get("branches")
        if stage == "SOURCE_BRIDGE_HOLD":
            require(branches in ([PRODUCT], ["main"]) and jobs["artifact-gate"].get("if") is False,
                    "SOURCE_HOLD_RELEASE_DENIED")
        else:
            require(branches == [ref], "EXACT_PREDEPLOY_REF_REQUIRED")
        require(_expression(jobs["release-evidence-required"].get("if")) == "always()",
                "REQUIRED_EVIDENCE_JOB_INVALID")
    elif role == "CI_OFFHOST":
        require(set(events) == {"push", "pull_request", "workflow_dispatch"}
                and events["push"].get("branches") == ["main", "develop", "testing"]
                and events["pull_request"].get("branches") == ["main"],
                "EVENT_SET_INVALID")
    elif role == "ISOLATED_TESTING":
        require(set(events) == {"push"} and events["push"].get("branches") ==
                ["qa-rc6-iol-migration-20261126", "fix/rc6-iol-primary-wiring-20261126"],
                "EVENT_SET_INVALID")
    _inspect_jobs(role, doc)

def _digest_rows(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True).encode()).hexdigest()


def _p0ab_effective_pins(manifest, prior, domain, changed_paths, previous_revision):
    successor = manifest.get(P0AB_SOURCE_REVISION)
    require(isinstance(successor, dict)
            and _digest_rows(successor) == P0AB_SOURCE_REVISION_SHA256
            and successor.get("schema") == "rc6.hold-p0ab-source-revision.v1"
            and successor.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and successor.get("automatic_go") is False
            and successor.get("release_authority") is False,
            "P0AB_SOURCE_REVISION_INVALID")
    rows = successor.get(domain)
    require(isinstance(rows, dict)
            and rows.get("previous_revision_sha256") == previous_revision
            and set(rows.get("previous_sha256", {})) == set(changed_paths)
            and set(rows.get("current_sha256", {})) == set(changed_paths)
            and all(rows["previous_sha256"][path] == prior[path] for path in changed_paths),
            "P0AB_SOURCE_REVISION_INVALID")
    return dict(prior, **rows["current_sha256"])


def _live_rca_effective_pins(revision, prior, domain, paths):
    rows = revision.get(domain)
    require(isinstance(rows, dict)
            and set(rows) == {"previous_sha256", "current_sha256"}
            and set(rows["previous_sha256"]) == set(paths)
            and set(rows["current_sha256"]) == set(paths)
            and all(rows["previous_sha256"][path] == prior[path] for path in paths),
            "LIVE_RCA_SUCCESSOR_PIN_CHAIN")
    return dict(prior, **rows["current_sha256"])


def _production_path_migration(manifest, catalog):
    extension = manifest.get(PRODUCTION_PATHS_EXTENSION)
    require(isinstance(extension, dict)
            and _digest_rows(extension) == SOURCE_HOLD_PRODUCTION_PATHS_REVISION_SHA256
            and extension["schema"] == "rc6.hold-production-paths-revision.v1"
            and extension["baseline_candidate_sha"] == "d99a2eae0dc547ece3c5ca439592569576348ab2",
            "PRODUCTION_PATH_MIGRATION_INVALID")
    rows = extension["paths"]
    require(set(rows) == set(PRODUCTION_PATH_MIGRATION)
            and set(rows) == {name for name, role in catalog.items() if role in PRODUCTION_HOST_ROLES},
            "PRODUCTION_PATH_MIGRATION_INVALID")
    require(all(set(rows[old]) == {"path", "legacy_workflow_id", "sha256"}
                and rows[old]["path"] == new and rows[old]["legacy_workflow_id"] == old_id
                and FILENAME.fullmatch(new)
                for old, (new, old_id) in PRODUCTION_PATH_MIGRATION.items()),
            "PRODUCTION_PATH_MIGRATION_INVALID")
    current = {rows[name]["path"] if name in rows else name: role
               for name, role in catalog.items()}
    require(len(current) == len(catalog) and not set(current) & set(rows),
            "PRODUCTION_PATH_MIGRATION_INVALID")
    return rows, current


def require_hold_predeploy(doc):
    """Single owner of the source-HOLD release trigger and writer contract."""
    events = doc.get("on", doc.get(True, {}))
    jobs = doc.get("jobs", {})
    # Source HOLD must not schedule release jobs on any branch or PR.
    # Manual presence is not authorization; the artifact writer stays false.
    dispatch = events.get("workflow_dispatch") or {}
    inputs = dispatch.get("inputs") or {}
    require(set(events) == {"workflow_dispatch"} and set(inputs) == {"candidate_sha", "base_sha"}
            and all(row.get("type") == "string" and row.get("required") is True
                    for row in inputs.values())
            and doc.get("concurrency") == {"group": "porota-predeploy-v2-hold-${{ github.run_id }}",
                                           "cancel-in-progress": False}
            and jobs["artifact-gate"].get("if") is False, "SOURCE_HOLD_RELEASE_DENIED")


def _compact_role(role, doc):
    events = doc.get("on")
    jobs = doc["jobs"]
    require(isinstance(events, dict), "EVENT_SET_INVALID")
    if role in {"PROMOTE", "HOST_MAINTENANCE", "PAPER_REARM"}:
        require(set(events) == {"workflow_dispatch"}, "EVENT_SET_INVALID")
        expected_group = MUTEX if role != "HOST_MAINTENANCE" else (
            "${{ inputs.operation == 'inspect' && format('porota-inspect-{0}', github.run_id) || 'rc6-unified-paper-deploy' }}")
        require(doc.get("concurrency") == {"group": expected_group, "cancel-in-progress": False}
                and doc["concurrency"]["cancel-in-progress"] is False, "WRITER_MUTEX_INVALID")
        require(len(jobs) == 1 and next(iter(jobs.values())).get("if") is False,
                "SOURCE_HOLD_WRITER_DENIED")
    elif role == "EXACT_PREDEPLOY":
        require_hold_predeploy(doc)
        required = jobs["release-evidence-required"]
        require(_expression(required.get("if")) == "always()" and required.get("needs") == "artifact-gate",
                "REQUIRED_EVIDENCE_JOB_INVALID")
    elif role == "CHECKPOINT_ATTESTATION":
        require(set(events) == {"pull_request"} and "pull_request_target" not in events,
                "EVENT_SET_INVALID")
        # Preserve trusted base checkout, rather than executing proposed validation code with token.
        steps = jobs["checkpoint-attestation"]["steps"]
        step = steps[0]
        require(step.get("with", {}).get("ref") == "${{ github.event.pull_request.base.sha }}"
                and step["with"].get("persist-credentials") is False, "CHECKPOINT_TRUST_BOUNDARY")
        # The trusted base is intentionally shallow; historical blobs are
        # available via a separate exact checkout, never candidate code,
        # mutable refs or a new authority decision.
        require(len(steps) == 7, "CHECKPOINT_HISTORY_CUSTODY")
        history, custody, setup, install, fixtures = steps[1:6]
        history_env = {"RC6_CONTROL_HISTORICAL_ROOT":
                       "${{ github.workspace }}/trusted-control-history"}
        condition = "github.event.pull_request.base.ref == 'main'"
        require(history.get("uses") == "actions/checkout@v4"
                and history.get("if") == condition
                and history.get("with") == {
                    "ref": "5116bd6a51f06c34d5d238bc8ab5fae019e026ee",
                    "path": "trusted-control-history",
                    "persist-credentials": False,
                    "fetch-depth": 1,
                }
                and "env" not in history
                and custody.get("name") == "Verify immutable historical fixture custody"
                and custody.get("if") == condition
                and custody.get("shell") == "bash"
                and custody.get("env") == history_env
                and setup.get("uses") == "actions/setup-python@v5"
                and setup.get("if") == condition
                and setup.get("with") == {
                    "python-version": "3.11",
                    "cache": "pip",
                    "cache-dependency-path": "trusted-base/.github/requirements-control-ci.txt",
                }
                and "env" not in setup
                and install.get("name") == "Validate and install trusted-base control dependencies"
                and install.get("if") == condition
                and install.get("working-directory") == "trusted-base"
                and "env" not in install
                and fixtures.get("name") == "Test main PR metadata guard fixtures"
                and fixtures.get("if") == condition
                and fixtures.get("working-directory") == "trusted-base"
                and fixtures.get("env") == history_env,
                "CHECKPOINT_HISTORY_CUSTODY")
    elif role == "CI_OFFHOST":
        require(set(events) == {"push", "pull_request", "workflow_dispatch"} and
                events["push"].get("branches") == events["pull_request"].get("branches") == ["main"],
                "EVENT_SET_INVALID")
        require(jobs["infrastructure"].get("name") == "Infrastructure preflight"
                and jobs["application"].get("name") == "Repository tests / application when present"
                and jobs["application"].get("needs") == ["infrastructure", "product-source", "control-source"]
                and _expression(jobs["application"].get("if")) == "always()",
                "REQUIRED_CI_CONTEXT_INVALID")
        exact_ref = "${{ github.event_name == 'pull_request' && github.event.pull_request.head.sha || github.sha }}"
        infra = jobs["infrastructure"]["steps"]
        product = jobs["product-source"]
        source = product["steps"]
        control = jobs["control-source"]
        control_steps = control["steps"]
        application = jobs["application"]["steps"]
        scope_outputs = {
            "scope": "${{ steps.scope.outputs.scope }}",
            "source_sha": "${{ steps.scope.outputs.source_sha }}",
            "source_tree": "${{ steps.scope.outputs.source_tree }}",
        }
        require(infra[0].get("with") == {"ref": exact_ref, "persist-credentials": False}
                and infra[-1].get("name") == "Verify exact tracked source credential policy"
                and infra[-1].get("env") == {"EXPECTED_SHA": exact_ref}
                and "if" not in infra[-1] and "continue-on-error" not in infra[-1],
                "CI_SOURCE_SCANNER_REQUIRED")
        require(product.get("name") == "Isolated source product regression (no release artifact)"
                and product.get("needs") == "infrastructure"
                and "if" not in product and "continue-on-error" not in product
                and product.get("runs-on") == "ubuntu-24.04"
                and product.get("timeout-minutes") == 80
                and product.get("env") == {"EXPECTED_CANDIDATE_SHA": exact_ref}
                and product.get("outputs") == scope_outputs
                and len(source) == 4
                and source[0].get("timeout-minutes") == 5
                and source[0].get("with") == {"ref": "${{ env.EXPECTED_CANDIDATE_SHA }}",
                                               "persist-credentials": False, "fetch-depth": 1}
                and source[1].get("id") == "scope" and "if" not in source[1]
                and source[2].get("uses") == "actions/setup-python@v5"
                and source[2].get("with") == {"python-version": "3.12.16"}
                and source[2].get("if") == "steps.scope.outputs.scope == 'APPLICATION'"
                and source[3].get("name") == "Execute exact source product quorum in isolated hosted runner"
                and source[3].get("if") == "steps.scope.outputs.scope == 'APPLICATION'"
                and all(fragment in source[3].get("run", "") for fragment in (
                    "LC_ALL=C.UTF-8 LANG=C.UTF-8",
                    "uid=1000; gid=1000",
                    "clone --local --no-hardlinks --no-checkout --no-tags --template= --no-recurse-submodules",
                    'custody_pins=(dd22a1b0761cc4f231813edb6b502d1dd21bb8de 5116bd6a51f06c34d5d238bc8ab5fae019e026ee)',
                    'timeout --kill-after=15s 180s git fetch --no-tags --depth=1 -- origin "${custody_pins[@]}"',
                    'SOURCE_GIT_CUSTODY_FETCH_FAILED|exit=%s',
                    'timeout --kill-after=5s 45s "${git_clean[@]}" -C "$target" fetch',
                    'copy_candidate "$repo" "$scratch/repo" "$sha" "$tree" "${custody_pins[@]}"',
                    'fetch --no-tags --depth=1 -- "$original" "$pin"',
                    'update-ref "refs/rc6-custody/$pin" "$pin"',
                    'cat-file -t "$pin")" = commit || return 2',
                    'repo="$scratch/repo"',
                    'sudo chown -hR -P "$uid:$gid" -- "$scratch"',
                    '/usr/bin/setpriv --reuid="$uid" --regid="$gid" --clear-groups --no-new-privs',
                    "--bounding-set=-all --inh-caps=-all --ambient-caps=-all",
                    '/usr/bin/env -i --chdir="$repo"',
                    'sudo unshare --net --fork',
                    'actual_uid="$(launch offline /usr/bin/id -u)"',
                    'actual_gid="$(launch offline /usr/bin/id -g)"',
                    'test "$actual_uid" = 1000',
                    'test "$actual_gid" = 1000',
                    "SOURCE_PRODUCT_EXECUTION_IDENTITY|uid=%s|gid=%s",
                    'sudo rm -rf --one-file-system -- "$scratch"',
                ))
                and all("continue-on-error" not in row for row in source),
                "CI_SOURCE_PRODUCT_REQUIRED")
        require(control.get("name") == "Independent current and historical control regression"
                and control.get("needs") == "infrastructure"
                and "if" not in control and "continue-on-error" not in control
                and control.get("runs-on") == "ubuntu-latest"
                and control.get("timeout-minutes") == 10
                and control.get("env") == {"EXPECTED_CANDIDATE_SHA": exact_ref}
                and control.get("outputs") == scope_outputs
                and len(control_steps) == 10
                and control_steps[0].get("with") == {
                    "ref": "${{ env.EXPECTED_CANDIDATE_SHA }}", "persist-credentials": False}
                and control_steps[1] == source[1]
                and control_steps[2].get("with") == {
                    "ref": "5116bd6a51f06c34d5d238bc8ab5fae019e026ee",
                    "path": "tmp/rc6-control-history", "persist-credentials": False}
                and control_steps[3].get("uses") == "actions/setup-python@v5"
                and control_steps[3].get("with") == {
                    "python-version": "3.11", "cache": "pip",
                    "cache-dependency-path": ".github/requirements-control-ci.txt"}
                and control_steps[8].get("run") == "python -m scripts.rc6_main_ci_scope test-control"
                and control_steps[8].get("env") == {
                    "RC6_CONTROL_HISTORICAL_ROOT": "${{ github.workspace }}/tmp/rc6-control-history"}
                and all("if" not in row and "continue-on-error" not in row for row in control_steps),
                "CI_SOURCE_CONTROL_REQUIRED")
        require(len(application) == 1
                and application[0].get("name") == "Require independent source regression quorum"
                and application[0].get("env") == {
                    "EXPECTED_SHA": exact_ref,
                    "INFRA_RESULT": "${{ needs.infrastructure.result }}",
                    "PRODUCT_RESULT": "${{ needs['product-source'].result }}",
                    "CONTROL_RESULT": "${{ needs['control-source'].result }}",
                    "PRODUCT_SCOPE": "${{ needs['product-source'].outputs.scope }}",
                    "CONTROL_SCOPE": "${{ needs['control-source'].outputs.scope }}",
                    "PRODUCT_SHA": "${{ needs['product-source'].outputs.source_sha }}",
                    "CONTROL_SHA": "${{ needs['control-source'].outputs.source_sha }}",
                    "PRODUCT_TREE": "${{ needs['product-source'].outputs.source_tree }}",
                    "CONTROL_TREE": "${{ needs['control-source'].outputs.source_tree }}",
                }
                and "if" not in application[0] and "continue-on-error" not in application[0]
                and "continue-on-error" not in jobs["application"]
                and all(line in application[0].get("run", "").splitlines() for line in (
                    'test "$INFRA_RESULT" = success',
                    'test "$PRODUCT_RESULT" = success',
                    'test "$CONTROL_RESULT" = success',
                    'test "$CONTROL_SCOPE" = "$PRODUCT_SCOPE"',
                    'test "$PRODUCT_SHA" = "$EXPECTED_SHA"',
                    'test "$CONTROL_SHA" = "$EXPECTED_SHA"',
                    'test "$CONTROL_TREE" = "$PRODUCT_TREE"')),
                "CI_SOURCE_AGGREGATE_REQUIRED")
    elif role == SECURITY_METADATA_ROLE:
        require(set(doc) == {"name", "on", "permissions", "concurrency", "jobs"}
                and doc["name"] == "RC6 security rotation metadata only (HOLD)"
                and events == {"workflow_dispatch": None}
                and doc["permissions"] == {"actions": "read", "contents": "read"}
                and doc["concurrency"] == {"group": "rc6-security-rotation-metadata-readonly",
                                            "cancel-in-progress": False}, "SECURITY_METADATA_SCOPE")
        require(set(jobs) == {"observe-metadata"}, "SECURITY_METADATA_SCOPE")
        job = jobs["observe-metadata"]
        require(set(job) == {"if", "runs-on", "timeout-minutes", "steps"}
                and _expression(job["if"]) == _owner_gate("main") +
                    " && github.event_name == 'workflow_dispatch' && github.ref_protected == true"
                    " && github.repository_id == '1338680554' && github.actor_id == '151845499'"
                    " && github.run_attempt == 1"
                and job["runs-on"] == "ubuntu-24.04" and type(job["timeout-minutes"]) is int
                and job["timeout-minutes"] == 5, "SECURITY_METADATA_SCOPE")
        require(job["steps"] == [
            {"name": "Checkout protected main exact run SHA",
             "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
             "with": {"ref": "${{ github.sha }}", "persist-credentials": False, "fetch-depth": 1}},
            {"name": "Observe GitHub metadata only and remain HOLD",
             "env": {"GH_TOKEN": "${{ github.token }}"},
             "run": "python3 -B -m scripts.rc6_rotation_metadata_observer"},
        ], "SECURITY_METADATA_STEPS")
    elif role == "SCHEDULER_CANARY":
        require(set(events) == {"schedule", "workflow_dispatch"}
                and events["schedule"] == [{"cron": "23,53 13-21 * * 1-5"}], "CANARY_EVENT_INVALID")
        require(doc.get("concurrency") == {"group": "rc6-a386-schedule-canary-${{ github.ref }}",
                                            "cancel-in-progress": False}, "CANARY_CONCURRENCY_INVALID")
    _inspect_jobs(role, doc, compact=True)


def _control_canary_inert(doc):
    """Exact third-party-action-free, literal-disabled synthetic specimen."""
    names = (
        ("synthetic-historical", "Synthetic historical transport",
         "Synthetic historical transport placeholder", None),
        ("synthetic-current", "Synthetic current transport",
         "Synthetic current transport placeholder", "synthetic-historical"),
        ("synthetic-issuer", "Synthetic receipt transport issuer",
         "Synthetic issuer transport placeholder", ["synthetic-historical", "synthetic-current"]),
        ("synthetic-consumer", "Synthetic transport consumer HOLD",
         "Synthetic consumer HOLD placeholder", "synthetic-issuer"),
    )
    jobs = {}
    for key, name, step, needs in names:
        job = {"name": name, "if": False, "runs-on": "ubuntu-24.04",
               "timeout-minutes": 2, "steps": [{"name": step, "run": "exit 79"}]}
        if needs is not None:
            job["needs"] = needs
        jobs[key] = job
    require(doc == {"name": "RC6 synthetic control provenance canary (HOLD)",
                    "on": {"workflow_dispatch": None}, "permissions": {},
                    "concurrency": {"group": "rc6-synthetic-control-provenance-canary-hold",
                                    "cancel-in-progress": False}, "jobs": jobs}
            and doc["concurrency"]["cancel-in-progress"] is False
            and all(j["if"] is False and type(j["timeout-minutes"]) is int
                    for j in doc["jobs"].values()), "CONTROL_CANARY_INERT_REQUIRED")



def _control_canary_hosted(doc):
    """Manual protected-main synthetic successor, never a release role."""
    keys = {"expected_sha", "workflow_sha256", "workflow_id", "bubblewrap_version",
            "util_linux_version", "unshare_sha256", "bwrap_sha256", "setpriv_sha256", "python_sha256"}
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
            "github.ref == 'refs/heads/main' && github.ref_protected == true && "
            "github.event_name == 'workflow_dispatch' && github.actor == 'mbalbo2023' && "
            "github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
            "github.run_attempt == 1 && inputs.expected_sha == github.sha")
    require(set(doc) == {"name", "on", "permissions", "concurrency", "env", "jobs"}
            and doc["name"] == "RC6 synthetic control provenance canary (HOLD)"
            and doc["permissions"] == {} and set(doc["on"]) == {"workflow_dispatch"}
            and set(doc["on"]["workflow_dispatch"]) == {"inputs"}
            and set(doc["on"]["workflow_dispatch"]["inputs"]) == keys
            and all(set(row) == {"description", "required", "type"} and row["required"] is True
                    and row["type"] == "string" for row in doc["on"]["workflow_dispatch"]["inputs"].values())
            and doc["concurrency"] == {"group": "rc6-synthetic-control-provenance-canary-hold",
                                       "cancel-in-progress": False}
            and doc["concurrency"]["cancel-in-progress"] is False
            and doc["env"].get("RC6_REQUIRE_NAMESPACE_CANARY") == "1", "CONTROL_CANARY_HOSTED_SCOPE")
    names = ("synthetic-historical", "synthetic-current", "synthetic-issuer", "synthetic-consumer")
    jobs = doc["jobs"]
    require(set(jobs) == set(names), "CONTROL_CANARY_HOSTED_JOBS")
    checkout = {"name": "Checkout protected main exact run SHA", "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
                "with": {"ref": "${{ github.sha }}", "persist-credentials": False, "fetch-depth": 1}}
    for i, name in enumerate(names):
        job = jobs[name]
        need = (None, names[0], [names[0], names[1]], list(names[:3]))[i]
        require(job.get("needs") == need and job.get("runs-on") == "ubuntu-24.04"
                and type(job.get("timeout-minutes")) is int and job["timeout-minutes"] == (15 if i < 2 else 5)
                and job.get("permissions") == ({"contents": "read"} if i < 3 else {"contents": "read", "actions": "read"})
                and _expression(job.get("if")) == (gate if i < 3 else "always()")
                and not any(key in job for key in ("environment", "secrets", "continue-on-error", "container", "services"))
                and job["steps"][0 if i < 3 else 1] == checkout,
                "CONTROL_CANARY_HOSTED_JOB_BOUNDARY")
    require(jobs[names[1]]["outputs"] == {
                "fixture": "${{ steps.collect.outputs.fixture }}",
                "fixture_sha256": "${{ steps.collect.outputs.fixture_sha256 }}"}
            and jobs[names[2]]["outputs"] == {
                "issuer_receipt_sha256": "${{ steps.issue.outputs.issuer_receipt_sha256 }}",
                "wire_sha256": "${{ steps.issue.outputs.wire_sha256 }}"}
            and jobs[names[2]]["steps"][1]["id"] == "issue"
            and jobs[names[2]]["steps"][1]["run"] == "/usr/bin/python3.12 -B -m scripts.rc6_control_provenance_hosted issue"
            and jobs[names[2]]["steps"][1]["env"] == {
                "RC6_SYNTHETIC_FIXTURE": "${{ needs.synthetic-current.outputs.fixture }}",
                "RC6_SYNTHETIC_FIXTURE_SHA256": "${{ needs.synthetic-current.outputs.fixture_sha256 }}"}
            and jobs[names[2]]["steps"][2] == {
                "name": "Upload only immutable synthetic transport envelope",
                "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                "with": {"name":"rc6-synthetic-control-transport-${{ github.run_id }}-${{ github.run_attempt }}",
                         "path": "${{ runner.temp }}/rc6-synthetic-control-transport.json",
                         "if-no-files-found":"error", "retention-days":1, "overwrite":False}}
            and jobs[names[2]]["steps"][2]["with"]["overwrite"] is False,
            "CONTROL_CANARY_HOSTED_SYNTHETIC_ARTIFACT")
    consumer = jobs[names[-1]]["steps"]
    reject = "!(" + gate + " && " + " && ".join(f"needs.{n}.result == 'success'" for n in names[:3]) + ")"
    require(len(consumer) == 4 and consumer[0]["run"] == "exit 79"
            and _expression(consumer[0]["if"]) == reject
            and consumer[2]["env"] == {
                "GH_TOKEN": "${{ github.token }}",
                "RC6_SYNTHETIC_FIXTURE_SHA256": "${{ needs.synthetic-current.outputs.fixture_sha256 }}",
                "RC6_SYNTHETIC_ISSUER_RECEIPT_SHA256": "${{ needs.synthetic-issuer.outputs.issuer_receipt_sha256 }}",
                "RC6_SYNTHETIC_WIRE_SHA256": "${{ needs.synthetic-issuer.outputs.wire_sha256 }}"}
            and consumer[2]["run"] == "/usr/bin/python3.12 -B -m scripts.rc6_control_provenance_hosted consume"
            and consumer[-1] == {"name":"Synthetic transport consumer HOLD placeholder", "if":"${{ always() }}", "run":"exit 79"},
            "CONTROL_CANARY_HOSTED_TERMINAL_HOLD")


def _toolchain_measurement_contract(doc):
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
            "github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'push' && github.run_attempt == 1")
    job = doc["jobs"]["infrastructure"]
    require(job.get("runs-on") == "ubuntu-24.04" and job.get("timeout-minutes") == 12
            and doc.get("permissions") == {"contents": "read"}
            and not any(k in job for k in ("environment", "secrets", "continue-on-error"))
            and len(job["steps"]) == 5, "TOOLCHAIN_MEASUREMENT_SCOPE")
    measure, upload = job["steps"][2:4]
    require(measure == {"name": "Observe signed Ubuntu toolchain bytes only (HOLD)",
                        "id": "hosted-toolchain-observation", "if": "${{ " + gate + " }}",
                        "timeout-minutes": 8, "continue-on-error": True,
                        "run": '/usr/bin/python3.12 -B -m scripts.rc6_hosted_toolchain_measurement --output "$RUNNER_TEMP/rc6-hosted-toolchain.json"'}
            and upload == {"name": "Preserve non-authorizing toolchain observation",
                "if": "${{ always() && " + gate + " && steps.hosted-toolchain-observation.outcome != 'skipped' }}",
                "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                "with": {"name": "rc6-hosted-toolchain-observation-${{ github.run_id }}-${{ github.run_attempt }}",
                         "path": "${{ runner.temp }}/rc6-hosted-toolchain.json", "if-no-files-found": "warn",
                         "retention-days": 1, "overwrite": False}, "continue-on-error": True},
            "TOOLCHAIN_MEASUREMENT_BOUNDARY")


def _control_custody_observation_contract(doc):
    """Additive public-byte observation only, never a release quorum member."""
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
            "github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'push' && github.run_attempt == 1")
    checkout = {"name": "Checkout protected main exact run SHA",
                "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
                "with": {"ref": "${{ github.sha }}", "persist-credentials": False, "fetch-depth": 1}}
    def pair(kind, label, module, minutes):
        stem = "cp311-" + kind + "-observation"
        filename = "rc6-cp311-public-asset-observation.json" if kind == "asset" else "rc6-" + stem + ".json"
        return [{"name": "Observe exact CP311 " + label + " bytes (HOLD)", "id": stem,
                 "timeout-minutes": minutes, "continue-on-error": True,
                 **({"env": {"RC6_PUBLIC_METADATA_TOKEN": "${{ github.token }}"}} if kind == "asset" else {}),
                 "run": '/usr/bin/python3.12 -B -m scripts.' + module +
                        (' --inspect-archive --archive-layout-v2 --authenticated-metadata' if kind == 'asset' else ' --observe-abi') +
                        ' --output "$RUNNER_TEMP/' + filename + '"'},
                {"name": "Preserve non-authorizing CP311 " + kind + " observation",
                 "if": "${{ always() && steps." + stem + ".outcome != 'skipped' }}",
                 "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                 "with": {"name": "rc6-" + stem + "-${{ github.run_id }}-${{ github.run_attempt }}",
                          "path": "${{ runner.temp }}/" + filename, "if-no-files-found": "warn",
                          "retention-days": 1, "overwrite": False}, "continue-on-error": True}]
    lineage = [
        {"name": "Observe exact CP311 upstream metadata lineage only (HOLD)",
         "id": "cp311-metadata-lineage-observation", "timeout-minutes": 2,
         "continue-on-error": True, "env": {"RC6_PUBLIC_METADATA_TOKEN": "${{ github.token }}"},
         "run": '/usr/bin/python3.12 -B -m scripts.rc6_cp311_metadata_lineage_observation --output "$RUNNER_TEMP/rc6-cp311-metadata-lineage-observation.json"'},
        {"name": "Preserve non-authorizing CP311 metadata lineage observation",
         "if": "${{ always() && steps.cp311-metadata-lineage-observation.outcome != 'skipped' }}",
         "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
         "with": {"name": "rc6-cp311-metadata-lineage-observation-${{ github.run_id }}-${{ github.run_attempt }}",
                  "path": "${{ runner.temp }}/rc6-cp311-metadata-lineage-observation.json",
                  "if-no-files-found": "warn", "retention-days": 1, "overwrite": False},
         "continue-on-error": True}]
    provider_metadata = [{'name': 'Observe fixed public Resolute provider attestation list metadata only (HOLD)',
      'id': 'resolute-provider-attestation-list',
      'timeout-minutes': 2,
      'continue-on-error': True,
      'shell': 'bash',
      'run': 'set -Eeuo pipefail\n'
             'umask 077\n'
             'test "$(/usr/bin/git rev-parse HEAD)" = "$GITHUB_SHA"\n'
             '/usr/bin/env -i LC_ALL=C.UTF-8 \\\n'
             '  GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \\\n'
             '  RUNNER_OS="$RUNNER_OS" RUNNER_ARCH="$RUNNER_ARCH" \\\n'
             '  GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REPOSITORY_ID="$GITHUB_REPOSITORY_ID" \\\n'
             '  GITHUB_REF="$GITHUB_REF" GITHUB_REF_PROTECTED="$GITHUB_REF_PROTECTED" \\\n'
             '  GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" \\\n'
             '  GITHUB_SHA="$GITHUB_SHA" GITHUB_WORKFLOW_SHA="$GITHUB_WORKFLOW_SHA" '
             'GITHUB_RUN_ID="$GITHUB_RUN_ID" \\\n'
             '  RUNNER_TEMP="$RUNNER_TEMP" \\\n'
             '  /usr/bin/python3.12 -B -E -s -S -m scripts.rc6_resolute_provider_attestation_observation \\\n'
             '  --output "$RUNNER_TEMP/rc6-resolute-provider-attestation-list-observation.json"\n'},
     {'name': 'Preserve non-authorizing Resolute provider attestation list metadata',
      'if': "${{ always() && steps.resolute-provider-attestation-list.outcome != 'skipped' }}",
      'uses': 'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02',
      'with': {'name': 'rc6-resolute-provider-attestation-list-${{ github.run_id }}-${{ github.run_attempt }}',
               'path': '${{ runner.temp }}/rc6-resolute-provider-attestation-list-observation.json',
               'if-no-files-found': 'warn',
               'retention-days': 1,
               'overwrite': False},
      'continue-on-error': True}]
    expected = {"name": "Observe control dependency bytes only (HOLD)",
                "if": "${{ " + gate + " }}", "runs-on": "ubuntu-24.04", "timeout-minutes": 20,
                "permissions": {"contents": "read"},
                "steps": [checkout, *pair("asset", "release asset", "rc6_cp311_public_observation", 9),
                          *pair("wheel", "control wheel", "rc6_control_ci_wheel_acquisition", 6),
                          *lineage, *provider_metadata]}
    require(doc.get("jobs", {}).get("control-custody-observation") == expected
            and doc.get("permissions") == {"contents": "read"}, "CONTROL_CUSTODY_OBSERVATION_BOUNDARY")
    require(doc["jobs"].get("application", {}).get("needs") == ["infrastructure", "product-source", "control-source"],
            "CONTROL_CUSTODY_OBSERVATION_QUORUM_DENIED")

    resolute_run = '\n'.join((
        'set -Eeuo pipefail', 'umask 077', 'set -o noclobber',
        'test "$(/usr/bin/git rev-parse HEAD)" = "$GITHUB_SHA"',
        '/usr/bin/env -i LC_ALL=C.UTF-8 \\',
        '  GITHUB_ACTIONS="$GITHUB_ACTIONS" RUNNER_ENVIRONMENT="$RUNNER_ENVIRONMENT" \\',
        '  RUNNER_OS="$RUNNER_OS" RUNNER_ARCH="$RUNNER_ARCH" \\',
        '  GITHUB_REPOSITORY="$GITHUB_REPOSITORY" GITHUB_REPOSITORY_ID="$GITHUB_REPOSITORY_ID" \\',
        '  GITHUB_REF="$GITHUB_REF" GITHUB_REF_PROTECTED="$GITHUB_REF_PROTECTED" \\',
        '  GITHUB_EVENT_NAME="$GITHUB_EVENT_NAME" GITHUB_RUN_ATTEMPT="$GITHUB_RUN_ATTEMPT" \\',
        '  GITHUB_SHA="$GITHUB_SHA" GITHUB_WORKFLOW_SHA="$GITHUB_WORKFLOW_SHA" GITHUB_RUN_ID="$GITHUB_RUN_ID" \\',
        '  ImageOS="${ImageOS:-}" ImageVersion="${ImageVersion:-}" \\',
        '  /usr/bin/python3.14 -B -E -s -S -m scripts.rc6_runner_resolute_observation \\',
        '  > "$RUNNER_TEMP/rc6-resolute-capability-observation.json"', ''))
    resolute = {"name": "Observe stock Ubuntu 26.04 runner capabilities only (HOLD)",
                "if": "${{ " + gate + " }}", "runs-on": "ubuntu-26.04", "timeout-minutes": 23,
                "permissions": {"contents": "read"}, "steps": [checkout,
                    {"name": "Observe fixed stock profile and tool bytes without execution (HOLD)",
                     "id": "resolute-observation", "timeout-minutes": 2, "continue-on-error": True,
                     "shell": "bash", "run": resolute_run},
                    {"name": "Preserve non-authorizing Ubuntu 26.04 runner observation",
                     "if": "${{ always() && steps.resolute-observation.outcome != 'skipped' }}",
                     "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                     "with": {"name": "rc6-resolute-capability-observation-${{ github.run_id }}-${{ github.run_attempt }}",
                              "path": "${{ runner.temp }}/rc6-resolute-capability-observation.json",
                              "if-no-files-found": "warn", "retention-days": 1, "overwrite": False},
                     "continue-on-error": True},
                    {"name": "Reconcile exact stock toolchain against signed Ubuntu packages (HOLD)",
                     "id": "resolute-signed-toolchain", "timeout-minutes": 17, "continue-on-error": True,
                     "shell": "bash", "run": resolute_run.replace('rc6_runner_resolute_observation',
                         'rc6_resolute_signed_toolchain_observation').replace('rc6-resolute-capability-observation.json',
                         'rc6-resolute-signed-toolchain-observation.json')},
                    {"name": "Preserve non-authorizing Resolute signed toolchain observation",
                     "if": "${{ always() && steps.resolute-signed-toolchain.outcome != 'skipped' }}",
                     "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                     "with": {"name": "rc6-resolute-signed-toolchain-observation-${{ github.run_id }}-${{ github.run_attempt }}",
                              "path": "${{ runner.temp }}/rc6-resolute-signed-toolchain-observation.json",
                              "if-no-files-found": "warn", "retention-days": 1, "overwrite": False},
                     "continue-on-error": True},
                    {"name": "Observe fixed stock CP311 direct provider ELF declarations without execution (HOLD)",
                     "id": "cp311-provider-elf-observation", "timeout-minutes": 2, "continue-on-error": True,
                     "shell": "bash", "run": resolute_run.replace('rc6_runner_resolute_observation',
                         'rc6_cp311_provider_elf_observation').replace('rc6-resolute-capability-observation.json',
                         'rc6-cp311-provider-elf-observation.json')},
                    {"name": "Preserve non-authorizing CP311 provider ELF observation",
                     "if": "${{ always() && steps.cp311-provider-elf-observation.outcome != 'skipped' }}",
                     "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                     "with": {"name": "rc6-cp311-provider-elf-observation-${{ github.run_id }}-${{ github.run_attempt }}",
                              "path": "${{ runner.temp }}/rc6-cp311-provider-elf-observation.json",
                              "if-no-files-found": "warn", "retention-days": 1, "overwrite": False},
                     "continue-on-error": True}]}
    require(doc.get("jobs", {}).get("control-resolute-observation") == resolute,
            "CONTROL_RESOLUTE_OBSERVATION_BOUNDARY")


def _attested_key_workflow_contract(root):
    """Exact reviewer-pinned one-edge, off-host caller and reusable roles."""
    code = "ATTESTED_KEY_WORKFLOW_CONTRACT"
    docs = {name: _yaml(root / WORKFLOWS / name) for name in ATTESTED_KEY_CATALOG}
    require(all(_digest_rows(doc) == ATTESTED_KEY_CONTRACTS_SHA256[name]
                for name, doc in docs.items()), code)
    caller = docs[ATTESTED_KEY_CALLER]
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && "
            "github.repository_id == '1338680554' && github.actor == 'mbalbo2023' && "
            "github.actor_id == '151845499' && github.triggering_actor == 'mbalbo2023' && "
            "github.event_name == 'workflow_dispatch' && github.run_attempt == '1' && "
            "github.ref == 'refs/heads/main' && github.ref_protected && inputs.expected_sha == github.sha")
    roles = {"recipient", "producer"}
    narrow = {"actions": "read", "contents": "read", "id-token": "write", "attestations": "write"}
    denied = {"environment", "secrets", "container", "services", "continue-on-error"}
    inputs = caller["on"]["workflow_dispatch"]["inputs"]
    require(set(caller) == {"name", "on", "permissions", "jobs"}
            and caller["permissions"] == {}
            and set(caller["on"]) == {"workflow_dispatch"}
            and set(caller["jobs"]) == roles | {"summary"}
            and set(inputs) == {"expected_sha", "workflow_id", "caller_sha256", "recipient_sha256",
                                "producer_sha256", "helper_sha256"}
            and all(v.get("required") is True and v.get("type") == "string" for v in inputs.values()), code)
    require(caller["jobs"]["summary"] == {"name": "Summary HOLD", "if": "${{ always() }}",
                 "needs": ["recipient", "producer"], "runs-on": "ubuntu-26.04", "timeout-minutes": 1,
                 "permissions": {}, "steps": [{"name": "No release or runtime authority", "run": "exit 79"}]}, code)
    for role in sorted(roles):
        name = ATTESTED_KEY_ROLE_NAMES[role]
        local = caller["jobs"][role]
        reusable = docs[name]
        job = reusable["jobs"][role]
        require(_expression(local["if"]) == gate and not denied & set(local)
                and set(local) == {"name", "if", "uses", "permissions", "with"}
                and local["uses"] == f"./{WORKFLOWS}/{name}"
                and local["permissions"] == narrow
                and local["with"] == {key: "${{ inputs." + key + " }}" for key in inputs}
                and set(reusable) == {"name", "on", "permissions", "jobs"}
                and reusable["permissions"] == {}
                and reusable["on"] == {"workflow_call": {"inputs": inputs}}
                and set(reusable["jobs"]) == {role}
                and _expression(job["if"]) == gate + f" && github.workflow_ref == 'mbalbo2023/Porota-trading/{WORKFLOWS}/{ATTESTED_KEY_CALLER}@refs/heads/main'"
                and not denied & set(job) and job["permissions"] == narrow
                and job["runs-on"] == "ubuntu-26.04" and job["timeout-minutes"] == 10
                and "needs" not in job, code)
        steps = job["steps"]
        checkout, attest, upload = steps[0], steps[2], steps[3]
        member = "recipient-key.json" if role == "recipient" else "producer-proof.json"
        require(checkout["uses"] == "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"
                and checkout["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False, "fetch-depth": 1}
                and attest["uses"] == "actions/attest@59d89421af93a897026c735860bf21b6eb4f7b26"
                and attest["with"] == {"subject-name": member, "subject-digest": "sha256:${{ steps.prepare.outputs.subject_sha256 }}",
                    "push-to-registry": False, "show-summary": False}
                and upload["uses"] == "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
                and upload["with"]["path"] == "${{ runner.temp }}/rc6-attested-key-" + role + "/" + member
                and upload["with"]["overwrite"] is False
                and upload["with"]["retention-days"] == 1
                and steps[1]["env"] == {"GH_TOKEN": "${{ github.token }}"}
                and steps[-1].get("if") == "${{ always() }}"
                and steps[-1]["run"].endswith(f"scripts.rc6_control_attested_key_canary {role} cleanup\n")
                and "env" not in steps[-1]
                and (role != "recipient" or steps[4]["env"] == {"GH_TOKEN": "${{ github.token }}"})
                and all(not denied & set(step) for step in steps), code)


def _new_key_probe_contract(doc):
    """Only one bounded, fixed read-only transport; no authority escalations."""
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && github.ref == 'refs/heads/main'"
            " && github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023'"
            " && github.event_name == 'workflow_dispatch' && github.ref_protected == true"
            " && github.repository_id == '1338680554' && github.actor_id == '151845499'"
            " && github.run_attempt == 1")
    expression = lambda value: "${{ " + value + " }}"
    checkout = {"name": "Checkout protected main exact run SHA",
                "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
                "with": {"ref": expression("github.sha"), "persist-credentials": False, "fetch-depth": 1}}
    base = {"runs-on": "ubuntu-24.04", "timeout-minutes": 5}
    metadata_permissions = {"actions": "read", "contents": "read", "issues": "read"}
    lease = {"RC6_NEW_PROBE_LEASE_COMMENT_ID": expression("inputs.lease_comment_id")}
    metadata = {"GH_TOKEN": expression("github.token"), **lease}
    predecessor = {"RC6_NEW_PROBE_METADATA_JSON": expression("needs.metadata.outputs.metadata_json")}
    probe = dict(lease, RC6_NEW_PROBE_METADATA_JSON=expression("steps.refresh.outputs.metadata_json"))
    for name in ("HOST", "USER", "SSH_KEY", "KNOWN_HOSTS", "EXPECTED_DO_ID", "EXPECTED_DO_REGION"):
        key = "RC6_PRODUCTION_" + name
        probe[key] = expression("secrets." + key)
    command = "/usr/bin/python3 -I -B " + NEW_KEY_PROBE_SCRIPT + " "
    prior = gate + " && needs.metadata.result == 'success' && needs.metadata.outputs.metadata_json != ''"
    report_gate = ("!(" + prior + " && needs.new-key-probe.result == 'success'"
                   " && needs.new-key-probe.outputs.probe_json != '')")
    expected = {"name": "RC6 security new production key probe only (HOLD)",
                "on": {"workflow_dispatch": {"inputs": {"lease_comment_id": {
                    "description": "Active independently checked deployment owner lease comment ID (non-secret)",
                    "type": "string", "required": True}}}},
                "permissions": {}, "concurrency": {"group": "rc6-unified-paper-deploy", "cancel-in-progress": False},
                "jobs": {
                    "metadata": {"if": expression(gate), **base, "permissions": metadata_permissions,
                                 "outputs": {"metadata_json": expression("steps.metadata.outputs.metadata_json")},
                                 "steps": [checkout, {"name": "Verify staged owner receipt and active exclusive probe lease",
                                     "id": "metadata", "env": metadata, "run": command + "metadata"}]},
                    "new-key-probe": {"needs": "metadata", "if": expression(prior), "environment": "production", **base,
                                      "permissions": metadata_permissions,
                                      "outputs": {"probe_json": expression("steps.probe.outputs.probe_json")},
                                      "steps": [checkout, {"name": "Refresh exclusive probe lease without production credentials",
                                          "id": "refresh", "env": dict(metadata, **predecessor), "run": command + "refresh"},
                                          {"name": "Authenticate new key and read fixed guest identity and authorization digests",
                                          "id": "probe", "if": expression("success() && steps.refresh.outputs.metadata_json != ''"),
                                          "env": probe, "run": command + "probe"}]},
                    "report": {"needs": ["metadata", "new-key-probe"], "if": expression("always()"), **base,
                               "permissions": metadata_permissions,
                               "steps": [{"name": "Reject wrong context or incomplete predecessors", "if": expression(report_gate), "run": "exit 79"},
                                         checkout, {"name": "Reobserve metadata and report digest only, remain HOLD",
                                             "env": dict(metadata, **predecessor, RC6_NEW_PROBE_RESULT_JSON=expression("needs.new-key-probe.outputs.probe_json")),
                                             "run": command + "report"},
                                         {"name": "Terminal HOLD, never release authority", "if": expression("always()"), "run": "exit 79"}]}}}
    require(_digest_rows(doc) == _digest_rows(expected), "NEW_KEY_PROBE_WORKFLOW_CONTRACT")


def _managed_permissions(permissions, *, issues=False):
    allowed = {"contents", "actions"} | ({"issues"} if issues else set())
    require(type(permissions) is dict and permissions.get("contents") == "read"
            and set(permissions) <= allowed and all(value in ("read", "none") for value in permissions.values()),
            "MANAGED_PERMISSION_DENIED")


def _managed_needs(job, names):
    needs = job.get("needs")
    if type(needs) is str:
        needs = [needs]
    require(type(needs) is list and needs == list(names), "MANAGED_DEPENDENCY_DENIED")


def _managed_step_order(job, names):
    steps = job.get("steps")
    require(type(steps) is list and all(type(step) is dict for step in steps)
            and tuple(step.get("name") for step in steps) == names,
            "MANAGED_STEP_SET_INVALID")
    return dict(zip(names, steps))


def _managed_command(step, cmd):
    # Exact reviewed workflow bytes are also independently pinned. This
    # semantic guard makes an accidental repin of a missing verifier fail.
    run = step.get("run")
    lines = [" ".join(line.split()) for line in run.replace("\\\n", " ").splitlines() if line.strip()] if type(run) is str else []
    expected = ["set -Eeuo pipefail", 'test "$RUNNER_ENVIRONMENT" = github-hosted',
                'test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"', cmd]
    if cmd == MANAGED_CONTROL_CMD:
        expected.append('echo "receipt=$(jq -c . "$RUNNER_TEMP/managed-ci.json")" >> "$GITHUB_OUTPUT"')
    require(lines == expected and "if" not in step and step.get("continue-on-error", False) is False,
            "MANAGED_ADMISSION_COMMAND_DENIED")


def _managed_checkout(step):
    opts = step.get("with", {})
    require(step.get("uses", "").startswith("actions/checkout@")
            and type(opts) is dict and opts.get("persist-credentials") is False
            and type(opts.get("fetch-depth")) is int and opts["fetch-depth"] == 1
            and type(step.get("timeout-minutes")) is int and step["timeout-minutes"] == 5
            and opts.get("ref") in ("${{ github.sha }}", "${{ inputs.candidate_sha }}", "${{ env.CANDIDATE_SHA }}")
            and "token" not in opts and "repository" not in opts and "path" not in opts
            and "if" not in step and step.get("continue-on-error", False) is False,
            "MANAGED_CHECKOUT_DENIED")


def _managed_role(role, doc):
    is_predeploy = role == "EXACT_PREDEPLOY"
    if is_predeploy:
        # Current exact source extension is projected independently; old
        # historical role fixtures use the unchanged reviewed contract.
        from scripts import rc6_a14_predeploy_workflow_transition as image_route
        if image_route.semantic(doc)==image_route.CURRENT_SEM:
            doc=image_route.project_semantic(doc)
    require(role in {"EXACT_PREDEPLOY", "PROMOTE"}, "MANAGED_ROLE_INVALID")
    require(set(doc) == {"name", "on", "permissions", "concurrency", "jobs"}, "MANAGED_WORKFLOW_SHAPE")
    _managed_permissions(doc["permissions"], issues=not is_predeploy)
    _reject_unscoped({key: value for key, value in doc.items() if key != "jobs"})
    events = doc["on"]
    require(type(events) is dict and set(events) == {"workflow_dispatch"}
            and type(events["workflow_dispatch"]) is dict and set(events["workflow_dispatch"]) == {"inputs"},
            "MANAGED_EVENT_DENIED")
    inputs = events["workflow_dispatch"]["inputs"]
    names = {"candidate_sha", "base_sha", "ci_run_id"} if is_predeploy else {
        "candidate_sha", "ci_run_id", "predeploy_run_id", "artifact_id", "artifact_digest"}
    require(type(inputs) is dict and set(inputs) == names and all(type(row) is dict
            and set(row) == {"description", "type", "required"} and row["type"] == "string"
            and row["required"] is True for row in inputs.values()), "MANAGED_INPUT_SCOPE")
    expected_group = "porota-predeploy-v2-managed-${{ github.run_id }}" if is_predeploy else MUTEX
    require(doc["concurrency"] == {"group": expected_group, "cancel-in-progress": False}, "MANAGED_MUTEX_DENIED")
    jobs = doc["jobs"]
    require(type(jobs) is dict and set(jobs) == ({"admit", "artifact-gate", "release-evidence-required"}
            if is_predeploy else {"admit", "promote"}), "MANAGED_JOB_SET_INVALID")
    seen_host = set()
    for job_id, job in jobs.items():
        require(type(job) is dict and set(job) <= {"name", "if", "needs", "runs-on", "timeout-minutes",
                "permissions", "env", "outputs", "steps", "environment"}
                and job.get("runs-on") == "ubuntu-24.04" and type(job.get("timeout-minutes")) is int
                and 0 < job["timeout-minutes"] <= 60, "MANAGED_JOB_SCOPE_DENIED")
        require((job.get("environment") == "production" if job_id == "promote" else "environment" not in job),
                "MANAGED_ENVIRONMENT_DENIED")
        if "permissions" in job:
            _managed_permissions(job["permissions"], issues=job_id == "promote")
        _reject_unscoped({key: value for key, value in job.items() if key != "steps"})
        condition = (MANAGED_MAIN_GATE if job_id == "admit" else "always()"
                     if job_id == "release-evidence-required" else MANAGED_FOLLOW_GATE)
        require(_expression(job.get("if")) == condition, "MANAGED_MAIN_GATE_DENIED")
        if job_id == "admit":
            require("needs" not in job and job.get("permissions") == {"contents": "read", "actions": "read"},
                    "MANAGED_ADMIT_SCOPE_DENIED")
        else:
            _managed_needs(job, ("admit", "artifact-gate") if job_id == "release-evidence-required" else ("admit",))
        require(type(job.get("steps")) is list and all(type(step) is dict for step in job["steps"]),
                "MANAGED_STEP_SET_INVALID")
        for step in job["steps"]:
            require(not (set(step) - {"name", "if", "id", "run", "uses", "with", "env", "shell", "continue-on-error",
                                     "timeout-minutes", "working-directory"}), "MANAGED_STEP_SCOPE_DENIED")
            if "uses" in step:
                name, sep, pin = step["uses"].partition("@") if type(step["uses"]) is str else ("", "", "")
                require(sep == "@" and name in MANAGED_ACTIONS and re.fullmatch(r"[0-9a-f]{40}", pin),
                        "MANAGED_ACTION_PIN_DENIED")
            scope = role, job_id, step.get("name")
            if scope not in HOST_STEPS:
                _reject_unscoped(step)
                continue
            aliases = {**PRODUCTION_HOST_SECRET_MAP, **PROMOTE_IDENTITY_SECRET_MAP}
            env = step.get("env", {})
            require(type(env) is dict and scope not in seen_host and all(env.get(key) == "${{ secrets."+alias+" }}"
                    for key, alias in aliases.items()), "MANAGED_HOST_SECRET_SCOPE")
            _reject_unscoped({k: v for k, v in step.items() if k != "env"})
            _reject_unscoped({k: v for k, v in env.items() if k not in aliases})
            require(not any(key.startswith("ADMIN_FI") for key in env), "MANAGED_DEPLOY_ONLY")
            seen_host.add(scope)
    require(seen_host == ({scope for scope in HOST_STEPS if scope[0] == "PROMOTE"} if not is_predeploy else set()),
            "MANAGED_HOST_SECRET_SCOPE")
    admit = jobs["admit"]
    verify_name = "Verify exact protected-main CI quorum" if is_predeploy else "Verify exact immutable Predeploy artifact"
    require(admit["name"] == ("Managed protected-main CI admission" if is_predeploy else "Managed exact artifact admission"),
            "MANAGED_ADMIT_SCOPE_DENIED")
    steps = _managed_step_order(admit, ("Checkout exact reviewed main", verify_name))
    _managed_checkout(steps["Checkout exact reviewed main"])
    _managed_command(steps[verify_name], MANAGED_CONTROL_CMD if is_predeploy else MANAGED_ACQUIRE_CMD)
    expected_env = {"GH_TOKEN": "${{ github.token }}", "CANDIDATE_SHA": "${{ inputs.candidate_sha }}",
                    "CI_RUN_ID": "${{ inputs.ci_run_id }}"}
    if not is_predeploy:
        expected_env.update({key.upper(): "${{ inputs."+key+" }}" for key in ("predeploy_run_id", "artifact_id", "artifact_digest")})
    require(steps[verify_name].get("env") == expected_env, "MANAGED_ADMISSION_COORDINATES")
    if is_predeploy:
        gate, summary = jobs["artifact-gate"], jobs["release-evidence-required"]
        require(gate["name"] == "Exact artifact predeploy gate" and gate["timeout-minutes"] == 60
                and summary["name"] == "RC6 required release evidence (offhost)" and summary["timeout-minutes"] == 2,
                "MANAGED_PREDEPLOY_TOPOLOGY")
        require(admit.get("outputs") == {"receipt": "${{ steps.control.outputs.receipt }}"}
                and jobs["admit"]["steps"][1].get("id") == "control"
                and gate.get("env", {}).get("MANAGED_CI_RECEIPT") == "${{ needs.admit.outputs.receipt }}",
                "MANAGED_CI_RECEIPT_HANDOFF")
        steps = _managed_step_order(gate, MANAGED_PREDEPLOY_STEPS)
        _managed_checkout(steps[MANAGED_PREDEPLOY_STEPS[0]])
        receipt_step = steps[MANAGED_PREDEPLOY_STEPS[12]].get("run", "")
        require(all(fragment in receipt_step for fragment in (
                '$MANAGED_CI_RECEIPT',
                'type=bind,src=$STAGE/managed-ci.json,dst=/run/rc6-managed-ci.json,readonly',
                '--managed-ci-receipt /run/rc6-managed-ci.json')), "MANAGED_CI_RECEIPT_HANDOFF")
        for index, (name, step) in enumerate(steps.items()):
            # Only the unchanged RCA diagnostic steps may be nonfatal. Tests,
            # archive export, build and upload must not acquire a skip route.
            require(step.get("continue-on-error", False) is (index in (14,15)), "MANAGED_REQUIRED_STEP_NONFATAL")
            if index in (*range(7,14),19,20,21):
                require(_expression(step.get("if")) == "steps.impact.outputs.classification == 'APPLICATION_RELEASE'",
                        "MANAGED_REQUIRED_STEP_CONDITION")
            elif index < 6:
                require("if" not in step, "MANAGED_REQUIRED_STEP_CONDITION")
        finish = _managed_step_order(summary, ("Require the evidence appropriate to the verified change",))
        step = next(iter(finish.values()))
        require(step.get("env", {}).get("ADMISSION_RESULT") == "${{ needs.admit.result }}"
                and step.get("env", {}).get("RESULT") == "${{ needs.artifact-gate.result }}"
                and 'test "$ADMISSION_RESULT" = success' in step.get("run", "")
                and 'test "$RESULT" = success' in step.get("run", "")
                and "if" not in step and step.get("continue-on-error", False) is False, "MANAGED_SUMMARY_DENIED")
    else:
        promote = jobs["promote"]
        require(promote["name"] == "Promote the tested artifact and verify runtime" and promote["timeout-minutes"] == 60,
                "MANAGED_PROMOTE_TOPOLOGY")
        steps = _managed_step_order(promote, MANAGED_PROMOTE_STEPS)
        _managed_checkout(steps[MANAGED_PROMOTE_STEPS[0]])
        acquisition = steps[MANAGED_PROMOTE_STEPS[1]]
        _managed_command(acquisition, MANAGED_ACQUIRE_CMD)
        require(acquisition.get("env") == expected_env, "MANAGED_ADMISSION_COORDINATES")
        for index, step in enumerate(steps.values()):
            require(step.get("continue-on-error", False) is (index in (8,9)), "MANAGED_REQUIRED_STEP_NONFATAL")
            condition = ("steps.iol.outputs.installed == 'true'" if index in (4,5) else "always()" if index >= 6 else None)
            require(_expression(step.get("if")) == condition, "MANAGED_REQUIRED_STEP_CONDITION")
        host, audit = steps[MANAGED_PROMOTE_STEPS[2]], steps[MANAGED_PROMOTE_STEPS[6]]
        require(host.get("env", {}).get("OPERATION") == audit.get("env", {}).get("OPERATION") == "deploy"
                and "admin-fi" not in host.get("run", "") and "scripts.porota_actions_host" in host.get("run", "")
                and "scripts.porota_actions_host audit-promotion" in audit.get("run", ""), "MANAGED_DEPLOY_ONLY")


def _managed_revision_row(manifest):
    revision = manifest.get(MANAGED_REVISION)
    require(type(revision) is dict and set(revision) == {"schema", "source_stage", "provenance_mode",
                "previous_sha256", "current_sha256", "previous_source_sha256", "current_source_sha256",
                "automatic_go", "runtime_authority", "previous_attested_test_sha256", "current_attested_test_sha256"}
            and type(MANAGED_REVISION_SHA256) is str and _digest_rows(revision) == MANAGED_REVISION_SHA256
            and revision["schema"] == "rc6.github-managed-release-workflow-revision.v1"
            and revision["source_stage"] == "CONFIGURED_MAIN" and revision["provenance_mode"] == MANAGED_MODE
            and revision["automatic_go"] is False and revision["runtime_authority"] is False,
            "MANAGED_REVISION_INVALID")
    for domain, names in (("sha256", {MANAGED_PREDEPLOY, MANAGED_PROMOTE}),
                          ("source_sha256", {"scripts/rc6_dual_suite_plan.py", ATTESTED_KEY_HOSTED_TEST})):
        for prefix in ("previous_", "current_"):
            pins = revision[prefix + domain]
            require(type(pins) is dict and set(pins) == names and all(type(value) is str
                    and re.fullmatch(r"[0-9a-f]{64}", value) for value in pins.values()), "MANAGED_REVISION_INVALID")
    require(all(type(revision[key]) is str and re.fullmatch(r"[0-9a-f]{64}", revision[key])
                for key in ("previous_attested_test_sha256", "current_attested_test_sha256")),
            "MANAGED_REVISION_INVALID")
    return revision


def _managed_revision(manifest, previous):
    revision = _managed_revision_row(manifest)
    require(revision["previous_sha256"] == previous, "MANAGED_REVISION_PREVIOUS_PIN")
    return revision["current_sha256"]



def _fci_namespace_v2_row(manifest, *, managed):
    if FCI_NAMESPACE_V2_REVISION not in manifest:
        require(not managed, "FCI_NAMESPACE_V2_ROW_MISSING")
        return None
    try:
        return fci_namespace_authority_v2.validate_row(
            manifest,expected_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=managed)
    except (ValueError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_NAMESPACE_V2_DENIED") from None


def _ancestor_custody_validation(*,managed):
    return dict(expected_revision_sha256=ANCESTOR_CATALOG_CUSTODY_REVISION_SHA256,
                expected_a386_revision_sha256=A386_CUSTODY_REVISION_SHA256,
                expected_v2_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,
                expected_broad_revision_sha256=CURRENT_METADATA_BROAD_REVISION_SHA256,
                expected_ancestor_revision_sha256=ANCESTOR_METADATA_REVISION_SHA256,
                expected_promote6_revision_sha256=FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
                managed_stage=managed)


def _provisioner_custody_validation(*,managed,ancestor_validation=None):
    return dict(expected_revision_sha256=PROVISIONER_CUSTODY_REVISION_SHA256,
                ancestor_validation=(ancestor_validation if ancestor_validation is not None
                                     else _ancestor_custody_validation(managed=managed)),
                managed_stage=managed)


def _pre_repair_custody_validation(*,managed,provisioner_validation=None):
    return dict(expected_revision_sha256=PRE_REPAIR_CUSTODY_REVISION_SHA256,
                provisioner_validation=provisioner_validation if provisioner_validation is not None else _provisioner_custody_validation(managed=managed),
                expected_actor_revision_sha256=PRE_REPAIR_AUTHORITY_REVISION_SHA256,
                managed_stage=managed)


def _pre_repair_v2_custody_validation(*, managed, prior_validation=None):
    return dict(expected_revision_sha256=PRE_REPAIR_V2_CUSTODY_REVISION_SHA256,
                expected_actor_revision_sha256=ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
                prior_validation=prior_validation if prior_validation is not None else _pre_repair_custody_validation(managed=managed),
                managed_stage=managed)


def pre_repair_v2_actor_manifest(manifest):
    return pre_repair_v2_custody.validate_row(
        manifest, **_pre_repair_v2_custody_validation(managed=True))[2]


def pre_repair_v2_previous_manifest(manifest):
    return pre_repair_v2_custody.validate_row(
        manifest, **_pre_repair_v2_custody_validation(managed=True))[3]


def _ancestor_boundary_v3_validation(*, managed):
    return dict(expected_revision_sha256=ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256,
                expected_actor_revision_sha256=ANCESTOR_BOUNDARY_V3_REVISION_SHA256,
                expected_workflow_semantic_sha256=ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256,
                managed_stage=managed)


def ancestor_boundary_v3_actor_manifest(manifest):
    return ancestor_boundary_v3_custody.validate_row(
        manifest, **_ancestor_boundary_v3_validation(managed=True))[2]


def ancestor_boundary_v3_previous_manifest(manifest):
    return ancestor_boundary_v3_custody.validate(
        manifest, **_ancestor_boundary_v3_validation(managed=True))


def _ancestor_boundary_v3_yaml_bytes(raw):
    require(type(raw) is bytes and bool(raw), "WORKFLOW_AUTHORITY_V3_WORKFLOW_BYTES")
    result = yaml.load(raw.decode("utf-8"), Loader=_UniqueLoader)
    require(type(result) is dict, "WORKFLOW_AUTHORITY_V3_WORKFLOW_PARSE")
    return result


def _a14_route_transition(root, *, managed):
    from scripts import rc6_a14_guard_transition as a14
    try:
        return a14.observe(root,managed=managed,expected_module_sha256=A14_ROUTE_TRANSITION_SHA256)
    except (ValueError,OSError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_A14_EXACT_SOURCE_TRANSITION_DENIED") from None

MANAGED_INSPECT_AUTHORITY_SHA256="3a8d4d64b7c99128076f5817d8a0dc98bb8d1c3e42fde9f8caf07747a2d82771"
MANAGED_INSPECTOR_SHA256="26591a9fd1b86c8120223849f70b4c7235ba7778259968477fc27ce3a91f8ead"
A14_ROUTE_TRANSITION_SHA256="673c32d1324719b89ea734f43f7fa0aa7348112c23992a77fc7906c455c89e80"

def _ancestor_boundary_v3_projection(root, manifest, actual, *, managed):
    # Authenticate the entire successor and exact pinned source before any
    # historical projection. A caller cannot drop an arbitrary row or set a GO
    # flag. V3 names never enter the operating catalogue or a V2 actor permit.
    pins = (ANCESTOR_BOUNDARY_V3_REVISION_SHA256, ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION_SHA256,
            ANCESTOR_BOUNDARY_V3_WORKFLOW_SHA256)
    sealed = all(ancestor_boundary_v3.hex_digest(v) for v in pins)
    require(sealed or all(v is None for v in pins), "WORKFLOW_AUTHORITY_V3_PARTIAL_SEAL")
    actor_present = ANCESTOR_BOUNDARY_V3_REVISION in manifest
    custody_present = ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION in manifest
    path = root / ancestor_boundary_v3.WORKFLOW
    source_present = ancestor_boundary_v3.FILENAME in actual or path.exists() or path.is_symlink()
    require(actor_present == custody_present == source_present == (managed and sealed),
            "WORKFLOW_AUTHORITY_V3_CUSTODY_PAIR")
    if not actor_present:
        return manifest, actual, False
    try:
        historical = ancestor_boundary_v3_custody.verify_sources(
            root, manifest, yaml_load_bytes=_ancestor_boundary_v3_yaml_bytes,
            expected_a14_module_sha256=A14_ROUTE_TRANSITION_SHA256,
            **_ancestor_boundary_v3_validation(managed=managed))
    except (ValueError, OSError, TypeError, KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_V3_CUSTODY_DENIED") from None
    require(ancestor_boundary_v3.FILENAME in actual, "WORKFLOW_AUTHORITY_V3_CATALOG")
    return historical, actual - {ancestor_boundary_v3.FILENAME}, True


def _fci_namespace_v2_fixture_pins(manifest,pins,*,managed):
    row=_fci_namespace_v2_row(manifest,managed=managed)
    if row is None:return pins
    try:
        v2_successor = None
        if PRE_REPAIR_V2_CUSTODY_REVISION in manifest or ANCESTOR_PRE_REPAIR_V2_REVISION in manifest:
            v2_successor, _, _, manifest = pre_repair_v2_custody.validate_row(
                manifest, **_pre_repair_v2_custody_validation(managed=managed))
        pins = fci_namespace_authority_v2.effective_fixture_pins(pins,row)
        if A386_CUSTODY_REVISION in manifest:
            successor, _ = a386_custody.validate_row(
                manifest, expected_revision_sha256=A386_CUSTODY_REVISION_SHA256,
                expected_v2_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,
                expected_broad_revision_sha256=CURRENT_METADATA_BROAD_REVISION_SHA256,
                managed_stage=managed)
            pins = a386_custody.effective_pins(pins, successor)
        if ANCESTOR_CATALOG_CUSTODY_REVISION in manifest:
            next_row, _ = ancestor_catalog_custody.validate_row(
                manifest, **_ancestor_custody_validation(managed=managed))
            pins = ancestor_catalog_custody.effective_pins(pins, next_row)
        if PROVISIONER_CUSTODY_REVISION in manifest:
            provisioner, _ = provisioner_custody.validate_row(
                manifest, **_provisioner_custody_validation(managed=managed))
            pins = provisioner_custody.effective_pins(pins, provisioner)
        if PRE_REPAIR_CUSTODY_REVISION in manifest:
            successor, _ = pre_repair_custody.validate_row(manifest, **_pre_repair_custody_validation(managed=managed))
            pins = pre_repair_custody.effective_pins(pins, successor)
        if v2_successor is not None:
            pins = pre_repair_v2_custody.effective_pins(pins, v2_successor)
        return pins
    except (ValueError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_NAMESPACE_V2_DENIED") from None


def _managed_schedule_diagnostic_effective_pins(root, manifest, previous, *, managed, v3_plan_transition=None,a14_transition=None):
    """Admit one exact, source-only diagnostic successor to the existing pin.

    No historical row, role/catalog, release gate, runtime, or artifact
    authority is changed. Current managed source must carry the successor;
    the exact predecessor HOLD fixture must not.
    """
    if not managed:
        require(MANAGED_SCHEDULE_DIAGNOSTIC_REVISION not in manifest,
                "MANAGED_SCHEDULE_DIAGNOSTIC_STAGE_DENIED")
        return previous
    row = manifest.get(MANAGED_SCHEDULE_DIAGNOSTIC_REVISION)
    denied = ("automatic_go", "release_authority", "artifact_admission",
              "mutation_authority", "runtime_authority", "diagnostic_authority",
              "deletion_authority")
    fields = {"schema", "source_stage", "provenance_mode", "role",
              "previous_managed_revision_sha256", "prior_sha256", "current_sha256",
              "prior_source_sha256", "current_source_sha256", *denied}
    require(type(row) is dict and set(row) == fields
            and _digest_rows(row) == MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_SHA256
            and row["schema"] == "rc6.github-managed-predeploy-schedule-diagnostic-successor.v1"
            and row["source_stage"] == "CONFIGURED_MAIN" and row["provenance_mode"] == MANAGED_MODE
            and row["role"] == "OFFHOST_DIAGNOSTIC_ONLY"
            and row["previous_managed_revision_sha256"] == MANAGED_REVISION_SHA256
            and all(row[key] is False for key in denied)
            and type(previous) is dict and set(previous) == {MANAGED_PREDEPLOY, MANAGED_PROMOTE}
            and row["prior_sha256"] == {MANAGED_PREDEPLOY: previous[MANAGED_PREDEPLOY]}
            and type(row["current_sha256"]) is dict and set(row["current_sha256"]) == {MANAGED_PREDEPLOY}
            and type(row["current_sha256"][MANAGED_PREDEPLOY]) is str
            and re.fullmatch(r"[0-9a-f]{64}", row["current_sha256"][MANAGED_PREDEPLOY])
            and row["current_sha256"][MANAGED_PREDEPLOY] != previous[MANAGED_PREDEPLOY]
            and row["prior_source_sha256"] == MANAGED_SCHEDULE_DIAGNOSTIC_PRIOR_SOURCE
            and type(row["current_source_sha256"]) is dict
            and set(row["current_source_sha256"]) == (set(MANAGED_SCHEDULE_DIAGNOSTIC_PRIOR_SOURCE)
                                                     | set(MANAGED_SCHEDULE_DIAGNOSTIC_NEW_SOURCE))
            and all(type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value)
                    for value in row["current_source_sha256"].values()),
            "MANAGED_SCHEDULE_DIAGNOSTIC_REVISION_INVALID")
    try:
        from scripts import rc6_a14_guard_transition as a14
        for path, expected in a14.effective(ancestor_boundary_v3_custody.effective_dual_plan_pins(
                _fci_namespace_v2_fixture_pins(manifest,row["current_source_sha256"],managed=managed),v3_plan_transition),a14_transition).items():
            parts = Path(path).parts
            require(all(not (root / Path(*parts[:i])).is_symlink() for i in range(1, len(parts)+1))
                    and (root / path).is_file()
                    and hashlib.sha256((root / path).read_bytes()).hexdigest() == expected,
                    "MANAGED_SCHEDULE_DIAGNOSTIC_SOURCE_BYTES_DRIFT")
    except OSError:
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_MANAGED_SCHEDULE_DIAGNOSTIC_SOURCE_BYTES_DRIFT") from None
    effective = dict(previous, **row["current_sha256"])
    if a14_transition is not None:
        from scripts import rc6_a14_predeploy_workflow_transition as image_route
        require(effective[MANAGED_PREDEPLOY] == image_route.PREVIOUS_RAW,
                "MANAGED_PREDEPLOY_A14_PREDECESSOR")
        effective[MANAGED_PREDEPLOY] = image_route.CURRENT_RAW
    return effective


def _preclaim_expected_workflow():
    # No arbitrary inputs or additional job, secret, action, command/tool or
    # artifact path. A source pass is not an assertion of server-side RBAC.
    gate = ("github.repository == 'mbalbo2023/Porota-trading' && github.repository_id == '1338680554' && "
            "github.ref == 'refs/heads/main' && github.ref_protected == true && github.event_name == 'workflow_dispatch' && "
            "github.actor == 'mbalbo2023' && github.triggering_actor == 'mbalbo2023' && github.actor_id == '151845499' && "
            "github.run_attempt == 1")
    aliases = {**PRODUCTION_HOST_SECRET_MAP, **PROMOTE_IDENTITY_SECRET_MAP}
    expected = {
        "name": "RC6 #322 retired history preclaim observation",
        "on": {"workflow_dispatch": {}},
        "permissions": {"contents": "read", "actions": "read"},
        "concurrency": {"group": "rc6-retired-history-preclaim-readonly", "cancel-in-progress": False},
        "jobs": {"observe": {
            "name": "Observe exact predecessor metadata only",
            "if": "${{ " + gate + " }}",
            "environment": "production", "runs-on": "ubuntu-24.04", "timeout-minutes": 12,
            "steps": [
                {"name": "Checkout exact reviewed main",
                 "uses": "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683",
                 "timeout-minutes": 3,
                 "with": {"ref": "${{ github.sha }}", "fetch-depth": 1, "persist-credentials": False}},
                {"name": "Authenticate exact failed Promote receipt before host credentials",
                 "shell": "bash", "timeout-minutes": 3,
                 "env": {"GITHUB_TOKEN": "${{ github.token }}"},
                 "run": "set -Eeuo pipefail\npython3 -B -m scripts.rc6_retired_history_preclaim --verify-failure\n"},
                {"name": "Observe fixed predecessor inventory via strict read-only transport",
                 "shell": "bash", "timeout-minutes": 3,
                 "env": {key: "${{ secrets." + alias + " }}" for key, alias in aliases.items()},
                 "run": "set -Eeuo pipefail\npython3 -B -m scripts.rc6_retired_history_preclaim\n"},
                {"name": "Preserve typed observation only", "if": "always()",
                 "uses": "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
                 "timeout-minutes": 2,
                 "with": {"name": "rc6-retired-history-preclaim-${{ github.run_id }}-${{ github.run_attempt }}",
                          "path": "${{ runner.temp }}/rc6-retired-history-preclaim.json",
                          "if-no-files-found": "error", "retention-days": 7}},
            ]}},
    }
    return expected


def _preclaim_workflow_contract(doc):
    require(_digest_rows(doc) == _digest_rows(_preclaim_expected_workflow()), "PRECLAIM_WORKFLOW_CONTRACT")


def _access_workflow_contract(doc):
    # Explicit differences from the already reviewed previous workflow:
    # distinct source/run identity, shared deployment mutex and fixed commands.
    expected = _preclaim_expected_workflow()
    expected["name"] = "RC6 #322 retired history access inspection"
    expected["concurrency"]["group"] = "rc6-unified-paper-deploy"
    job = expected["jobs"].pop("observe")
    expected["jobs"]["inspect"] = job
    job["name"] = "Inspect exact predecessor access metadata only"
    job["if"] = job["if"].removesuffix(" }}") + " && github.run_number == 1 }}"
    proof, host, upload = job["steps"][1:]
    proof["name"] = "Authenticate exact failed Promote and prior diagnostic receipts before host credentials"
    proof["run"] = "set -Eeuo pipefail\npython3 -B -m scripts.rc6_retired_history_preclaim --verify-access-predecessors\n"
    host["name"] = "Inspect fixed predecessor access via strict read-only transport"
    host["run"] = "set -Eeuo pipefail\npython3 -B -m scripts.rc6_retired_history_preclaim --access-inspection\n"
    upload["with"]["name"] = "rc6-retired-history-access-inspection-${{ github.run_id }}-${{ github.run_attempt }}"
    upload["with"]["path"] = "${{ runner.temp }}/rc6-retired-history-access-inspection.json"
    require(_digest_rows(doc) == _digest_rows(expected), "ACCESS_WORKFLOW_CONTRACT")


def _preclaim_previous_row(manifest):
    row = manifest.get(PRECLAIM_REVISION)
    require(type(row) is dict and _digest_rows(row) == PRECLAIM_REVISION_SHA256
            and row.get("schema") == "rc6.github-managed-retired-history-preclaim-readonly-revision.v1"
            and row.get("source_stage") == "CONFIGURED_MAIN" and row.get("provenance_mode") == MANAGED_MODE
            and row.get("role") == PRECLAIM_ROLE and row.get("workflow") == f"{WORKFLOWS}/{PRECLAIM_NAME}"
            and row.get("previous_managed_revision_sha256") == MANAGED_REVISION_SHA256
            and row.get("previous_canary_test_sha256") ==
                _managed_revision_row(manifest)["current_source_sha256"][ATTESTED_KEY_HOSTED_TEST]
            and row.get("failed_promote_run_id") == 52596782086 and row.get("failed_promote_run_attempt") == 1
            and row.get("failed_promote_artifact_id") == 18177421085
            and row.get("failed_promote_zip_sha256") == "ca095eb69d9ec6158c8ea5cc8257934c35cbb093333d43f5d1a0b3738fb9d188"
            and row.get("failed_promote_receipt_sha256") == "c4af84c955a6f1f1d186f3e45521a2c11b4769181f6fb29a1839661c982233a9"
            and row.get("failed_promote_claim_absence_prepost") is True
            and row.get("predecessor_run_id") == 51943299218 and row.get("predecessor_artifact_id") == 17910712129
            and row.get("metadata_observation_only") is True
            and row.get("retire_before_final_product_promote") is True
            and row.get("distinct_dispatch_uniqueness") == "OPERATOR_LEDGER_ONLY"
            and all(row.get(k) is False for k in ("automatic_go", "release_authority", "artifact_admission",
                        "mutation_authority", "runtime_authority", "deletion_authority", "server_enforced_read_only"))
            and set(row.get("files_sha256", {})) == set(PRECLAIM_SOURCE_FILES)
            and PRECLAIM_NAME not in set(manifest["operating_workflows"]) | set(manifest["workflow_catalog"]),
            "PRECLAIM_REVISION_INVALID")
    return row

def _preclaim_archive_members(root, prior, archive_sha256):
    """Verify historical bytes strictly as inert evidence, never execute/extract."""
    archive = root / PRECLAIM_ARCHIVE
    require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size <= 256 * 1024,
            "PRECLAIM_ARCHIVE_INVALID")
    raw = archive.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == archive_sha256, "PRECLAIM_ARCHIVE_INVALID")
    try:
        document = json.loads(raw, object_pairs_hook=_json_map)
        require(type(document) is dict and set(document) == {"schema", "previous_revision_sha256", "files"}
                and document["schema"] == "rc6.preclaim-readonly-source-custody.v1"
                and document["previous_revision_sha256"] == PRECLAIM_REVISION_SHA256
                and type(document["files"]) is dict and set(document["files"]) == set(PRECLAIM_NEW_FILES),
                "PRECLAIM_ARCHIVE_INVALID")
        members = {}
        for path, item in document["files"].items():
            require(type(item) is dict and set(item) == {"sha256", "size", "base64"}
                    and type(item["size"]) is int and 0 < item["size"] <= 128 * 1024
                    and item["sha256"] == prior["files_sha256"][path] and type(item["base64"]) is str,
                    "PRECLAIM_ARCHIVE_INVALID")
            content = base64.b64decode(item["base64"], validate=True)
            require(len(content) == item["size"] and hashlib.sha256(content).hexdigest() == item["sha256"],
                    "PRECLAIM_ARCHIVE_INVALID")
            members[path] = content
        return members
    except (ValueError, TypeError, KeyError, binascii.Error):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PRECLAIM_ARCHIVE_INVALID") from None


def _access_previous_row(manifest):
    prior = _preclaim_previous_row(manifest)
    row = manifest.get(ACCESS_REVISION)
    retained = set(PRECLAIM_SOURCE_FILES) - {PRECLAIM_WORKFLOW_PATH}
    require(type(row) is dict and _digest_rows(row) == ACCESS_REVISION_SHA256
            and row.get("schema") == "rc6.github-managed-retired-history-access-inspection.v1"
            and row.get("source_stage") == "CONFIGURED_MAIN" and row.get("provenance_mode") == MANAGED_MODE
            and row.get("role") == ACCESS_ROLE and row.get("workflow") == f"{WORKFLOWS}/{ACCESS_NAME}"
            and row.get("previous_preclaim_revision_sha256") == PRECLAIM_REVISION_SHA256
            and row.get("retired_workflow") == PRECLAIM_WORKFLOW_PATH
            and row.get("retired_workflow_sha256") == prior["files_sha256"][PRECLAIM_WORKFLOW_PATH]
            and row.get("archive") == PRECLAIM_ARCHIVE
            and row.get("prior_diagnostic_run_id") == 52614869777 and row.get("prior_diagnostic_run_attempt") == 1
            and row.get("prior_diagnostic_workflow_id") == 473516353
            and row.get("prior_diagnostic_source_sha") == "4e6d11e113e7cfbae241603c977e4e887c5c6efb"
            and row.get("prior_diagnostic_source_tree") == "44655d0e505ff0d0e0dd3963bada41fcc57fa654"
            and row.get("prior_diagnostic_zip_bytes") == 608
            and row.get("prior_diagnostic_artifact_id") == 18184077117
            and row.get("prior_diagnostic_zip_sha256") == "e6f2b420e4e7ed0ca6f02d7ff394e15518bb45b2acb08dd57929ba804fb63b17"
            and row.get("prior_diagnostic_receipt_sha256") == "ae33512407634bdeae950b2ac58a96bac8f6df5869f573616e00d6bbbef01154"
            and row.get("prior_diagnostic_result") == "RETIRED_HISTORY_ACCESS_DENIED"
            and row.get("metadata_observation_only") is True and row.get("retire_before_final_product_promote") is True
            and row.get("distinct_dispatch_uniqueness") == "FIRST_WORKFLOW_RUN_FIRST_ATTEMPT"
            and row.get("source_workflow_absent_required") is True
            and row.get("remote_disable") == "NO_VERIFICADO_BY_SOURCE"
            and all(row.get(k) is False for k in ("automatic_go", "release_authority", "artifact_admission",
                        "mutation_authority", "runtime_authority", "deletion_authority", "server_enforced_read_only"))
            and type(row.get("files_sha256")) is dict and set(row["files_sha256"]) == set(ACCESS_SOURCE_FILES)
            and all(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) for v in row["files_sha256"].values())
            and all(row["files_sha256"][p] == prior["files_sha256"][p]
                    for p in retained - ACCESS_CHANGED_PRECLAIM_FILES)
            and not {ACCESS_NAME, PRECLAIM_NAME} & (set(manifest["operating_workflows"]) | set(manifest["workflow_catalog"])),
            "ACCESS_REVISION_INVALID")
    return row


def _access_retirement_row(manifest, *, managed):
    if not managed:
        require(not {PRECLAIM_REVISION, ACCESS_REVISION, ACCESS_RETIREMENT,
                     RETIRED_BUDGET_REVISION} & manifest.keys(), "PRECLAIM_STAGE_DENIED")
        return None
    prior = _access_previous_row(manifest)
    row = manifest.get(ACCESS_RETIREMENT)
    retained = set(ACCESS_SOURCE_FILES) - {ACCESS_WORKFLOW_PATH}
    require(type(row) is dict and _digest_rows(row) == ACCESS_RETIREMENT_SHA256
            and row.get("schema") == "rc6.github-managed-retired-history-access-authority-retirement.v1"
            and row.get("source_stage") == "CONFIGURED_MAIN" and row.get("provenance_mode") == MANAGED_MODE
            and row.get("role") == "ACCESS_AUTHORITY_RETIRED_SOURCE_ONLY"
            and row.get("previous_access_revision_sha256") == ACCESS_REVISION_SHA256
            and row.get("previous_preclaim_revision_sha256") == PRECLAIM_REVISION_SHA256
            and row.get("previous_suspended_runtime_transition_revision_sha256") == MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION_SHA256
            and row.get("retired_workflow") == ACCESS_WORKFLOW_PATH
            and row.get("retired_workflow_sha256") == prior["files_sha256"][ACCESS_WORKFLOW_PATH]
            and row.get("archive") == ACCESS_ARCHIVE
            and row.get("inspection_workflow_id") == 473620639 and row.get("inspection_run_id") == 52636295595
            and row.get("inspection_run_number") == row.get("inspection_run_attempt") == 1
            and row.get("inspection_source_sha") == "484eb1dcd1b4e36051e4c24c2c09ad6ab74d5d8e"
            and row.get("inspection_source_tree") == "ece541d9ee3fb58211833400f41073fc41f37b49"
            and row.get("inspection_artifact_id") == 18191814536 and row.get("inspection_zip_bytes") == 752
            and row.get("inspection_zip_sha256") == "82fbb9ad5e4b3f682aea87f4a96920e94d5fa7dfec8fbaf4080f9a1f9a14a20d"
            and row.get("inspection_receipt_bytes") == 1118
            and row.get("inspection_receipt_sha256") == "f61b659500685a95746022b76e9a643236af56efa001e658ae13f22a82cb9317"
            and row.get("inspection_result") == "RETIRED_HISTORY_INVENTORY_UNVERIFIED"
            and row.get("physical_rca") == {"family":"cold2","location":"COLD2_ROOT","operation":"OPEN_DIRECTORY","errno":"EACCES","depth":0,"uid":0,"gid":0,"mode":448,"owner_matches":False,"group_matches":False}
            and row.get("remote_disable_observed") == "disabled_manually"
            and row.get("remote_disable_updated_at") == "2026-12-29T23:42:20Z"
            and row.get("runtime_status") == "NO_VERIFICADO"
            and all(row.get(k) is True for k in ("source_workflow_absent_required", "launcher_execution_denied", "probe_cli_denied"))
            and all(row.get(k) is False for k in ("diagnostic_authority", "automatic_go", "release_authority", "artifact_admission", "mutation_authority", "runtime_authority", "deletion_authority"))
            and type(row.get("current_files_sha256")) is dict and set(row["current_files_sha256"]) == set(ACCESS_RETIREMENT_FILES)
            and all(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v) for v in row["current_files_sha256"].values())
            and all(row["current_files_sha256"][p] == prior["files_sha256"][p] for p in retained - ACCESS_RETIREMENT_CHANGED_FILES)
            and type(row.get("prior_bounded_files_sha256")) is dict and type(row.get("current_bounded_files_sha256")) is dict
            and set(row["prior_bounded_files_sha256"]) == set(row["current_bounded_files_sha256"]) == set(ACCESS_RETIREMENT_BOUNDED_FILES)
            and all(type(v) is str and re.fullmatch(r"[0-9a-f]{64}", v)
                    for key in ("prior_bounded_files_sha256", "current_bounded_files_sha256") for v in row[key].values())
            and row["current_bounded_files_sha256"][BOUNDED_POSTFLIGHT_HOST] == row["current_files_sha256"][BOUNDED_POSTFLIGHT_HOST],
            "ACCESS_RETIREMENT_REVISION_INVALID")
    return row


def _retired_budget_effective_pins(manifest, retirement):
    """Only the exact current source successor, never repin retired authority."""
    row = manifest.get(RETIRED_BUDGET_REVISION)
    previous = retirement["current_files_sha256"]
    require(type(row) is dict and _digest_rows(row) == RETIRED_BUDGET_REVISION_SHA256
            and row.get("schema") == "rc6.github-managed-retired-history-budget-source-successor.v1"
            and row.get("source_stage") == "CONFIGURED_MAIN" and row.get("provenance_mode") == MANAGED_MODE
            and row.get("role") == "RETIRED_HISTORY_BOUNDED_CUSTODY_SOURCE_ONLY"
            and row.get("previous_access_retirement_revision_sha256") == ACCESS_RETIREMENT_SHA256
            and row.get("failed_promote_run_id") == 52742119911 and row.get("failed_promote_run_attempt") == 1
            and row.get("failed_promote_source_sha") == "e8ef527bac59abbfa0e28778178a167a2459ea33"
            and row.get("failed_promote_source_tree") == "b8b1a82fc239f1a7e73ecc2c01f339eca5a770dd"
            and row.get("failed_promote_artifact_id") == 18237765747
            and row.get("failed_promote_zip_bytes") == 3963
            and row.get("failed_promote_zip_sha256") == "a72e7e11dd8e2e86e3a86b06af16ea4e664f5328dd42d9987b88043dd9eb2a31"
            and row.get("failed_promote_phase") == "RETIRED_HISTORY_PREFLIGHT"
            and row.get("failed_inventory_dimension") == "TOTAL_BYTES"
            and row.get("failed_inventory_observed_bytes") == 2293366084
            and row.get("prior_max_bytes") == 2 * 1024**3 and row.get("current_max_bytes") == 3 * 1024**3
            and row.get("max_entries") == 8192 and row.get("max_seconds") == 90
            and row.get("scope_unchanged") is True and row.get("hash_custody_unchanged") is True
            and row.get("runtime_status") == "NO_VERIFICADO"
            and all(row.get(k) is False for k in ("automatic_go", "release_authority", "artifact_admission",
                "mutation_authority", "runtime_authority", "deletion_authority", "diagnostic_authority"))
            and row.get("prior_files_sha256") == {p: previous[p] for p in RETIRED_BUDGET_FILES}
            and type(row.get("current_files_sha256")) is dict
            and set(row["current_files_sha256"]) == set(RETIRED_BUDGET_FILES)
            and all(type(sha) is str and re.fullmatch(r"[0-9a-f]{64}", sha)
                    and sha != previous[p] for p, sha in row["current_files_sha256"].items()),
            "RETIRED_BUDGET_REVISION_INVALID")
    return {**previous, **row["current_files_sha256"]}


def _access_archive_members(root, prior, archive_sha256):
    """Verify historical bytes strictly as inert evidence, never execute/extract."""
    archive = root / ACCESS_ARCHIVE
    require(archive.is_file() and not archive.is_symlink() and archive.stat().st_size <= 256 * 1024,
            "ACCESS_ARCHIVE_INVALID")
    raw = archive.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == archive_sha256, "ACCESS_ARCHIVE_INVALID")
    try:
        document = json.loads(raw, object_pairs_hook=_json_map)
        require(type(document) is dict and set(document) == {"schema", "previous_revision_sha256", "files"}
                and document["schema"] == "rc6.access-inspection-source-custody.v1"
                and document["previous_revision_sha256"] == ACCESS_REVISION_SHA256
                and type(document["files"]) is dict and set(document["files"]) == set(ACCESS_ARCHIVE_FILES),
                "ACCESS_ARCHIVE_INVALID")
        members = {}
        for path, item in document["files"].items():
            require(type(item) is dict and set(item) == {"sha256", "size", "base64"}
                    and type(item["size"]) is int and 0 < item["size"] <= 128 * 1024
                    and item["sha256"] == prior["files_sha256"][path] and type(item["base64"]) is str,
                    "ACCESS_ARCHIVE_INVALID")
            content = base64.b64decode(item["base64"], validate=True)
            require(len(content) == item["size"] and hashlib.sha256(content).hexdigest() == item["sha256"],
                    "ACCESS_ARCHIVE_INVALID")
            members[path] = content
        return members
    except (ValueError, TypeError, KeyError, binascii.Error):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_ACCESS_ARCHIVE_INVALID") from None


def _preclaim_catalog_contract(root, manifest, *, managed, v3_plan_transition=None, host_transition=None,a14_transition=None):
    retirement = _access_retirement_row(manifest, managed=managed)
    if retirement is None:
        return set()
    for path, code in ((PRECLAIM_WORKFLOW_PATH, "PRECLAIM_WORKFLOW_REINTRODUCED"),
                       (ACCESS_WORKFLOW_PATH, "ACCESS_WORKFLOW_REINTRODUCED")):
        source = root / path
        require(not source.exists() and not source.is_symlink(), code)
    prior = manifest[ACCESS_REVISION]
    _preclaim_archive_members(root, manifest[PRECLAIM_REVISION], prior["files_sha256"][PRECLAIM_ARCHIVE])
    _access_archive_members(root, prior, retirement["current_files_sha256"][ACCESS_ARCHIVE])
    effective = _retired_budget_effective_pins(manifest, retirement)
    try:
        effective = fci_namespace_authority.effective_fixture_pins(manifest,effective,
            expected_revision_sha256=FCI_NAMESPACE_REVISION_SHA256,managed_stage=managed)
        effective = _fci_namespace_v2_fixture_pins(manifest,effective,managed=managed)
        effective = ancestor_boundary_v3_custody.effective_dual_plan_pins(effective,v3_plan_transition)
        effective = p1_b4_source_transition.effective(effective, host_transition)
        from scripts import rc6_a14_guard_transition as a14
        effective=a14.effective(effective,a14_transition)
    except (fci_namespace_authority.Hold, p1_b4_source_transition.Hold):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_NAMESPACE_DENIED") from None
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in effective.items()), "ACCESS_SOURCE_BYTES_DRIFT")
    return set()


def _v3_pre_repair_v2_catalog_extensions(root, manifest, *, v3_plan_transition, managed, host_transition=None,a14_transition=None):
    """Preserve V2 catalogue checks on untouched actor and row.

    The caller independently verified the complete V3 current plan bytes and
    their exact inverse V2 raw digest. Apply only that one effective pin after
    historical source map validation; no historical module is changed.
    """
    owner=pre_repair_v2_custody
    row,pins,_,old=owner.validate_row(manifest,**_pre_repair_v2_custody_validation(managed=managed))
    effective=ancestor_boundary_v3_custody.effective_dual_plan_pins(owner.source_pins(row,pins),v3_plan_transition)
    effective=p1_b4_source_transition.effective(effective,host_transition)
    from scripts import rc6_a14_guard_transition as a14
    effective=a14.effective(effective,a14_transition)
    prior=owner.prior
    prior.a386.first.verify_source(root,{"files_sha256":effective})
    for legacy in (prior.a386.first,prior.a386.v2,prior.a386.broad):
        owner.need(owner.digest(_yaml(Path(root)/legacy.WORKFLOW))==owner.digest(legacy.expected_workflow()),"WORKFLOW")
        owner.need(legacy.FILENAME not in old["workflow_catalog"]
                   and legacy.FILENAME not in old["operating_workflows"],"LEGACY_CATALOG")
    legacy=prior.actor
    owner.need(owner.digest(_yaml(Path(root)/legacy.WORKFLOW))==legacy.WORKFLOW_SHA256
               and legacy.FILENAME not in old["workflow_catalog"]
               and legacy.FILENAME not in old["operating_workflows"],"V1_WORKFLOW")
    return {prior.a386.first.FILENAME,prior.a386.v2.FILENAME},{prior.a386.broad.FILENAME}


def _checkpoint_scope_expansion_project(root, path, expected):
    """Return old checkpoint bytes after exact current source/fixture verification.

    The checkpoint is a non-authorizing source role in both source catalogue
    fixtures and protected-main. Do not repin the historical manifest or alter
    any workflow role/permissions. The same exact postimage is required on both.
    """
    require(expected == CHECKPOINT_SCOPE_EXPANSION_OLD_SHA256,
            "CHECKPOINT_SCOPE_PREDECESSOR_PIN")
    fixture = Path(root) / CHECKPOINT_SCOPE_EXPANSION_TEST_PATH
    require(path.is_file() and not path.is_symlink() and fixture.is_file()
            and not fixture.is_symlink(), "CHECKPOINT_SCOPE_SOURCE")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == CHECKPOINT_SCOPE_EXPANSION_EPOCH_NEW_SHA256,
            "RETAINED_BYTES_DRIFT")
    for old, new in reversed(CHECKPOINT_SCOPE_EXPANSION_EPOCH_HUNKS):
        require(raw.count(new) == 1, "CHECKPOINT_EPOCH_HUNK")
        raw = raw.replace(new, old, 1)
    require(hashlib.sha256(raw).hexdigest() == CHECKPOINT_SCOPE_EXPANSION_NEW_SHA256,
            "CHECKPOINT_EPOCH_PREDECESSOR_BYTES")
    require(hashlib.sha256(fixture.read_bytes()).hexdigest() == CHECKPOINT_SCOPE_EXPANSION_TEST_SHA256,
            "CHECKPOINT_SCOPE_TEST_BYTES_DRIFT")
    for old, new in reversed(CHECKPOINT_SCOPE_EXPANSION_HUNKS):
        require(raw.count(new) == 1, "CHECKPOINT_SCOPE_HUNK")
        raw = raw.replace(new, old, 1)
    require(hashlib.sha256(raw).hexdigest() == expected, "CHECKPOINT_SCOPE_PREDECESSOR_BYTES")
    return raw


def _checkpoint_epoch_source_pins(root):
    # Complete-tree custody: pure raw projector tests remain isolated;
    # actual source verification pins both new executable/test bytes.
    for name, sha in CHECKPOINT_SCOPE_EXPANSION_EPOCH_SOURCE_PINS.items():
        source = Path(root) / name
        require(source.is_file() and not source.is_symlink()
                and hashlib.sha256(source.read_bytes()).hexdigest() == sha,
                "CHECKPOINT_EPOCH_SOURCE_BYTES_DRIFT")


def _compact_verify(root, manifest, stage, ref, actual, catalog, *, managed=False,
                    v3_ci_projection=None, v3_scope_test_transition=None, v3_plan_transition=None, host_transition=None,a14_transition=None):
    require((stage == "SOURCE_BRIDGE_HOLD" and ref is None and not managed)
            or (managed and stage == "CONFIGURED_MAIN" and ref == "main"), "COMPACT_ACTIVATION_NOT_ADMITTED")
    require(managed or MANAGED_REVISION not in manifest, "MANAGED_REVISION_STAGE_DENIED")
    require(managed or MANAGED_SCHEDULE_DIAGNOSTIC_REVISION not in manifest,
            "MANAGED_SCHEDULE_DIAGNOSTIC_STAGE_DENIED")
    if managed:
        _managed_revision_row(manifest)
    version_updates = _yaml(root / ".github/dependabot.yml")
    updates = version_updates.get("updates")
    require(version_updates.get("version") == 2 and isinstance(updates, list)
            and len(updates) == 3
            and {u.get("package-ecosystem") for u in updates} == {"pip", "github-actions", "docker"}
            and all(type(u.get("open-pull-requests-limit")) is int
                    and u["open-pull-requests-limit"] == 0 for u in updates),
            "SOURCE_HOLD_VERSION_UPDATE_FANOUT_DENIED")
    require(catalog == COMPACT_CATALOG, "CATALOG_INVALID")
    metadata = manifest["post_bridge_compaction"]
    require(metadata["schema"] == "rc6.post-bridge-catalog.v1" and
            metadata["source_snapshot_sha"] == "b60c37d14d0a8b50f06334bfcb3306a5c0542eda" and
            metadata["source_snapshot_tree"] == "b8d436e1c16958102b662f7eafae2528226c8201" and
            metadata["historical_main_sha"] == "5116bd6a51f06c34d5d238bc8ab5fae019e026ee" and
            metadata["historical_product_sha"] == "f7cdd37b0c8d73d7ad56a4572742714acb1141d3" and
            metadata["historical_workflow_count"] == 36 and metadata["retained_workflow_count"] == 7 and
            set(metadata["compacted_paths"]) == COMPACT_PATHS and len(metadata["compacted_paths"]) == 29
            and metadata["monitoring_coverage"] == "HOST_MARKET_MONITOR_NO_VERIFICADO"
            and metadata["remote_exclusivity"] == "NO_VERIFICADO"
            and metadata["archive_scope"] == "SOURCE_ONLY_NO_REMOTE_SETTINGS_CHANGES"
            and metadata["external_authority"] == "HOLD_UNTIL_INDEPENDENT_CUSTODY",
            "COMPACTION_CUSTODY_INVALID")
    rows = manifest["retired"]
    prior = [r for r in rows if "compaction" not in r]
    moved = [r for r in rows if "compaction" in r]
    require(len(prior) == 164 and len(moved) == 29 and {r["path"] for r in moved} == COMPACT_PATHS
            and _digest_rows(prior) == PRIOR_RETIREMENTS_SHA256
            and _digest_rows(moved) == COMPACT_RETIREMENTS_SHA256, "RETIREMENT_EVIDENCE_CHANGED")
    # Independently pinned additive observation role. The original seven pins,
    # compaction count and operating catalogue remain byte-identical.
    extension = manifest.get(SECURITY_METADATA_EXTENSION)
    require(isinstance(extension, dict)
            and _digest_rows(extension) == SOURCE_HOLD_SECURITY_METADATA_REVISION_SHA256
            and extension["role"] == SECURITY_METADATA_ROLE
            and extension["path"] == f"{WORKFLOWS}/{SECURITY_METADATA_NAME}"
            and extension["observer_path"] == SECURITY_METADATA_SCRIPT,
            "SECURITY_METADATA_EXTENSION_INVALID")
    canary_extension = manifest.get(CONTROL_CANARY_EXTENSION)
    require(isinstance(canary_extension, dict)
            and _digest_rows(canary_extension) == SOURCE_HOLD_CONTROL_CANARY_REVISION_SHA256
            and canary_extension["role"] == CONTROL_CANARY_ROLE
            and canary_extension["path"] == f"{WORKFLOWS}/{CONTROL_CANARY_NAME}"
            and canary_extension["script_path"] == CONTROL_CANARY_SCRIPT,
            "CONTROL_CANARY_EXTENSION_INVALID")
    migrated, current = _production_path_migration(manifest, catalog)
    # The original 193 rows cover all 59 + 77 retired paths, and the
    # migration's three old names cover the remaining proposed block paths.
    binding = manifest.get(LOCAL_BINDING_EXTENSION)
    require(isinstance(binding, dict)
            and _digest_rows(binding) == SOURCE_HOLD_LOCAL_BINDING_REVISION_SHA256
            and binding.get("schema") == "rc6.hold-local-provider-binding-extension.v1"
            and binding.get("role") == LOCAL_BINDING_ROLE
            and binding.get("path") == f"{WORKFLOWS}/{LOCAL_BINDING_NAME}"
            and binding.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and binding.get("provider_pin_sha256") == LOCAL_BINDING_PROVIDER_PIN_SHA256
            and all(binding.get(key) is False for key in
                    ("automatic_go", "rotation_authority", "release_authority", "guest_access"))
            and set(binding.get("files_sha256", {})) == set(LOCAL_BINDING_FILES),
            "LOCAL_PROVIDER_BINDING_EXTENSION_INVALID")
    new_probe = manifest.get(NEW_KEY_PROBE_EXTENSION)
    require(isinstance(new_probe, dict) and _digest_rows(new_probe) == NEW_KEY_PROBE_REVISION_SHA256
            and new_probe.get("schema") == "rc6.hold-new-production-key-probe-extension.v1"
            and new_probe.get("role") == "NEW_PRODUCTION_KEY_READ_ONLY_PROBE_HOLD"
            and new_probe.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and all(new_probe.get(key) is False for key in ("automatic_go", "release_authority", "rotation_authority", "mutation_authority"))
            and set(new_probe.get("files_sha256", {})) == set(NEW_KEY_PROBE_FILES)
            and new_probe.get("previous_hosted_revision_sha256") == SOURCE_HOLD_CONTROL_HOSTED_REVISION_SHA256,
            "NEW_KEY_PROBE_EXTENSION_INVALID")
    bounded = manifest.get(BOUNDED_POSTFLIGHT_SUCCESSOR)
    require(type(bounded) is dict and _digest_rows(bounded) == BOUNDED_POSTFLIGHT_SUCCESSOR_SHA256
            and bounded.get("schema") == "rc6.hold-bounded-postflight-source-successor.v1"
            and bounded.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and bounded.get("role") == "BOUNDED_TRADER_AUDIT_SOURCE_ONLY_HOLD"
            and bounded.get("previous_local_binding_revision_sha256") == SOURCE_HOLD_LOCAL_BINDING_REVISION_SHA256
            and bounded.get("previous_new_key_probe_revision_sha256") == NEW_KEY_PROBE_REVISION_SHA256
            and bounded.get("prior_host_sha256") == binding["files_sha256"][BOUNDED_POSTFLIGHT_HOST]
            == new_probe["files_sha256"][BOUNDED_POSTFLIGHT_HOST]
            and set(bounded.get("current_files_sha256", {})) == set(BOUNDED_POSTFLIGHT_FILES)
            and all(bounded.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                    "artifact_admission", "runtime_authority", "universal_sql_authority", "same_document_authority")),
            "BOUNDED_POSTFLIGHT_SUCCESSOR_INVALID")
    family_pages = manifest.get(FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR)
    require(type(family_pages) is dict and _digest_rows(family_pages) == FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_SHA256
            and family_pages.get("schema") == "rc6.hold-family-historical-first-page-successor.v1"
            and family_pages.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and family_pages.get("role") == "HISTORICAL_FAMILY_BROWSER_BOUNDED_SOURCE_ONLY_HOLD"
            and family_pages.get("previous_bounded_postflight_successor_sha256") == BOUNDED_POSTFLIGHT_SUCCESSOR_SHA256
            and family_pages.get("prior_files_sha256") == {p: bounded["current_files_sha256"][p]
                                                          for p in FAMILY_HISTORICAL_FIRST_PAGE_FILES}
            and set(family_pages.get("current_files_sha256", {})) == set(FAMILY_HISTORICAL_FIRST_PAGE_FILES)
            and family_pages.get("families") == 10 and family_pages.get("first_page_inline_details_per_viewport") == 46
            and all(family_pages.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                "artifact_admission", "runtime_authority", "universal_sql_authority", "same_document_authority",
                "live_readiness_authority")), "FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_INVALID")
    bounded_pins = {**bounded["current_files_sha256"], **family_pages["current_files_sha256"]}
    require(managed or MANAGED_SAME_DOCUMENT_REVISION not in manifest, "MANAGED_SAME_DOCUMENT_STAGE_DENIED")
    require(managed or MANAGED_RETIRED_RUNTIME_WINDOW_REVISION not in manifest,
            "MANAGED_RETIRED_RUNTIME_WINDOW_STAGE_DENIED")
    require(managed or MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION not in manifest,
            "MANAGED_SUSPENDED_RUNTIME_TRANSITION_STAGE_DENIED")
    if managed:
        same_doc = manifest.get(MANAGED_SAME_DOCUMENT_REVISION)
        require(type(same_doc) is dict and _digest_rows(same_doc) == MANAGED_SAME_DOCUMENT_REVISION_SHA256
                and same_doc.get("schema") == "rc6.github-managed-same-document-source-revision.v1"
                and same_doc.get("source_stage") == "CONFIGURED_MAIN"
                and same_doc.get("provenance_mode") == MANAGED_MODE
                and same_doc.get("previous_managed_revision_sha256") == MANAGED_REVISION_SHA256
                and same_doc.get("previous_family_historical_successor_sha256") == FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_SHA256
                and same_doc.get("prior_files_sha256") == {p: bounded_pins[p] for p in MANAGED_SAME_DOCUMENT_PRIOR}
                and set(same_doc.get("current_files_sha256", {})) == set(MANAGED_SAME_DOCUMENT_FILES)
                and all(same_doc.get(k) is False for k in ("automatic_go", "runtime_authority",
                    "universal_sql_authority", "same_document_runtime_authority")),
                "MANAGED_SAME_DOCUMENT_SOURCE_REVISION_INVALID")
        bounded_pins.update(same_doc["current_files_sha256"])
        retired_window = manifest.get(MANAGED_RETIRED_RUNTIME_WINDOW_REVISION)
        require(type(retired_window) is dict
                and _digest_rows(retired_window) == MANAGED_RETIRED_RUNTIME_WINDOW_REVISION_SHA256
                and retired_window.get("schema") == "rc6.github-managed-retired-runtime-window-source-revision.v1"
                and retired_window.get("source_stage") == "CONFIGURED_MAIN"
                and retired_window.get("provenance_mode") == MANAGED_MODE
                and retired_window.get("previous_same_document_revision_sha256") == MANAGED_SAME_DOCUMENT_REVISION_SHA256
                and retired_window.get("prior_files_sha256") == {
                    MANAGED_RETIRED_RUNTIME_WINDOW_PATH: bounded_pins[MANAGED_RETIRED_RUNTIME_WINDOW_PATH]}
                and set(retired_window.get("current_files_sha256", {})) == {MANAGED_RETIRED_RUNTIME_WINDOW_PATH}
                and retired_window.get("failed_promote_run_id") == 52538395101
                and retired_window.get("failed_promote_run_attempt") == 1
                and retired_window.get("failed_artifact_id") == 18151013269
                and all(retired_window.get(k) is False for k in ("automatic_go", "release_authority",
                    "mutation_authority", "artifact_admission", "runtime_authority",
                    "universal_sql_authority", "same_document_runtime_authority")),
                "MANAGED_RETIRED_RUNTIME_WINDOW_SOURCE_REVISION_INVALID")
        bounded_pins.update(retired_window["current_files_sha256"])
        suspended_transition = manifest.get(MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION)
        require(type(suspended_transition) is dict
                and _digest_rows(suspended_transition) == MANAGED_SUSPENDED_RUNTIME_TRANSITION_REVISION_SHA256
                and suspended_transition.get("schema") == "rc6.github-managed-suspended-runtime-transition-source-revision.v1"
                and suspended_transition.get("source_stage") == "CONFIGURED_MAIN"
                and suspended_transition.get("provenance_mode") == MANAGED_MODE
                and suspended_transition.get("previous_retired_runtime_window_revision_sha256") == MANAGED_RETIRED_RUNTIME_WINDOW_REVISION_SHA256
                and suspended_transition.get("prior_files_sha256") == {
                    MANAGED_RETIRED_RUNTIME_WINDOW_PATH: bounded_pins[MANAGED_RETIRED_RUNTIME_WINDOW_PATH]}
                and set(suspended_transition.get("current_files_sha256", {})) == set(MANAGED_SUSPENDED_RUNTIME_TRANSITION_FILES)
                and suspended_transition.get("prior_unpinned_files_sha256") == MANAGED_SUSPENDED_RUNTIME_TRANSITION_UNPINNED_PRIOR
                and suspended_transition["current_files_sha256"] != suspended_transition["prior_files_sha256"]
                and suspended_transition.get("operator_checkpoint_comment_id") == 8190280451
                and all(suspended_transition.get(k) is False for k in ("automatic_go", "release_authority",
                    "mutation_authority", "artifact_admission", "runtime_authority",
                    "universal_sql_authority", "same_document_runtime_authority")),
                "MANAGED_SUSPENDED_RUNTIME_TRANSITION_SOURCE_REVISION_INVALID")
        bounded_pins.update(suspended_transition["current_files_sha256"])
        retirement = _access_retirement_row(manifest, managed=True)
        require(retirement["prior_bounded_files_sha256"] ==
                {path: bounded_pins[path] for path in ACCESS_RETIREMENT_BOUNDED_FILES},
                "ACCESS_RETIREMENT_PREVIOUS_BOUNDED_PIN")
        bounded_pins.update(retirement["current_bounded_files_sha256"])
        try:
            if host_transition is None:
                bounded_pins = provisioner_custody.bounded_effective_pins(
                    root, manifest, bounded_pins, **_provisioner_custody_validation(managed=True))
            else:
                # Existing immutable validation remains the predecessor. Check
                # all product fixtures and new files, only then project exact four.
                row, _ = provisioner_custody.validate_row(
                    manifest, **_provisioner_custody_validation(managed=True))
                require(bounded_pins.get(provisioner_custody.HOST) == row["prior_host_sha256"],
                        "WORKFLOW_AUTHORITY_PROVISIONER_PREDECESSOR")
                fixture_pins = {**row["current_product_fixture_sha256"], **row["new_files_sha256"]}
                fci_namespace_authority.verify_source(root, {"files_sha256":
                    p1_b4_source_transition.effective(fixture_pins, host_transition)})
                bounded_pins = p1_b4_source_transition.effective(
                    {**bounded_pins, provisioner_custody.HOST: row["current_host_sha256"]}, host_transition)
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PROVISIONER_CUSTODY_DENIED") from None
    else:
        require(PROVISIONER_CUSTODY_REVISION not in manifest, "PROVISIONER_CUSTODY_STAGE_DENIED")
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in bounded_pins.items()), "BOUNDED_POSTFLIGHT_SOURCE_BYTES_DRIFT")
    binding_pins = {**binding["files_sha256"], BOUNDED_POSTFLIGHT_HOST: bounded_pins[BOUNDED_POSTFLIGHT_HOST]}
    post_probe = manifest.get(POST_PROBE_EXTENSION)
    require(isinstance(post_probe, dict) and _digest_rows(post_probe) == POST_PROBE_REVISION_SHA256
            and post_probe.get("schema") == "rc6.hold-post-probe-source-successor.v1"
            and post_probe.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and post_probe.get("role") == "DIRECT_NAMESPACE_OBSERVATION_HOLD"
            and post_probe.get("previous_new_key_probe_revision_sha256") == NEW_KEY_PROBE_REVISION_SHA256
            and post_probe.get("report_rca_run_id") == 52297010823
            and all(post_probe.get(key) is False for key in ("automatic_go", "release_authority", "mutation_authority", "guest_access"))
            and post_probe.get("direct_workflow_contract_sha256") == DIRECT_NAMESPACE_CONTRACT_SHA256
            and set(post_probe.get("direct_files_sha256", {})) == set(DIRECT_NAMESPACE_FILES)
            and set(post_probe.get("current_probe_sha256", {})) == set(PROBE_REPORT_REVISION_PATHS)
            and post_probe.get("previous_probe_sha256") == {p: new_probe["files_sha256"][p] for p in PROBE_REPORT_REVISION_PATHS}
            and post_probe.get("previous_catalog_test_sha256") == new_probe["current_catalog_test_sha256"],
            "POST_PROBE_EXTENSION_INVALID")
    live_rca = manifest.get(LIVE_RCA_SUCCESSOR)
    require(isinstance(live_rca, dict) and _digest_rows(live_rca) == LIVE_RCA_SUCCESSOR_SHA256
            and live_rca.get("schema") == "rc6.hold-live-evidence-rca-successor.v1"
            and live_rca.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and live_rca.get("role") == "PROTECTED_MAIN_LIVE_DIAGNOSTIC_FIXFORWARD_HOLD"
            and live_rca.get("previous_measurement_successor_sha256") == MEASUREMENT_SUCCESSOR_SHA256
            and live_rca.get("previous_post_probe_sha256") == POST_PROBE_REVISION_SHA256
            and live_rca.get("previous_p0ab_sha256") == P0AB_SOURCE_REVISION_SHA256
            and live_rca.get("wheel_observation_run_id") == 52304975986
            and live_rca.get("direct_diagnostic_run_id") == 52305392557
            and all(live_rca.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority", "guest_access"))
            and set(live_rca.get("new_measurement_sha256", {})) == set(LIVE_RCA_NEW_MEASUREMENT_FILES),
            "LIVE_RCA_SUCCESSOR_INVALID")
    direct_pins = _live_rca_effective_pins(live_rca, post_probe["direct_files_sha256"],
                                           "direct", LIVE_RCA_DIRECT_PATHS)
    attested = manifest.get(ATTESTED_KEY_SUCCESSOR)
    require(type(attested) is dict and _digest_rows(attested) == ATTESTED_KEY_SUCCESSOR_SHA256
            and attested.get("schema") == "rc6.hold-attested-key-provider-metadata-successor.v1"
            and attested.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and attested.get("role") == "SYNTHETIC_PUBLIC_ONE_EDGE_AND_PROVIDER_LIST_METADATA_HOLD"
            and attested.get("previous_live_rca_sha256") == LIVE_RCA_SUCCESSOR_SHA256
            and attested.get("previous_verneed_layout_sha256") == VERNEED_LAYOUT_SUCCESSOR_SHA256
            and attested.get("previous_ci_sha256") == live_rca["current_ci_sha256"]
            and set(attested.get("files_sha256", {})) == set(ATTESTED_KEY_FILES)
            and attested.get("workflow_catalog_additions") == ATTESTED_KEY_CATALOG
            and attested.get("workflow_contracts_sha256") == ATTESTED_KEY_CONTRACTS_SHA256
            and all(attested.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                                                       "guest_access", "physical_custody", "numeric_job_attestation")),
            "ATTESTED_KEY_SUCCESSOR_INVALID")
    provider_elf = manifest.get(PROVIDER_ELF_SUCCESSOR)
    require(type(provider_elf) is dict and _digest_rows(provider_elf) == PROVIDER_ELF_SUCCESSOR_SHA256
            and provider_elf.get("schema") == "rc6.hold-cp311-provider-elf-observation-successor.v1"
            and provider_elf.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and provider_elf.get("role") == "PROTECTED_MAIN_PROVIDER_ELF_DECLARATIONS_ONLY_HOLD"
            and provider_elf.get("previous_attested_key_successor_sha256") == ATTESTED_KEY_SUCCESSOR_SHA256
            and provider_elf.get("previous_ci_sha256") == attested["current_ci_sha256"]
            and provider_elf.get("released_cli_source_sha") == "faa793f038d7e5b8ab0533d0d132cd4b91b7a35b"
            and provider_elf.get("released_cli_source_tree") == "7716ac97460efe15f4f8330194ea655a8b975cd7"
            and provider_elf.get("strict_stock_ownership_required") is True
            and provider_elf.get("cli_hold_exit") == 79
            and provider_elf.get("observer_budget_seconds") == 45
            and provider_elf.get("step_timeout_minutes") == 2
            and provider_elf.get("previous_resolute_job_timeout_minutes") == 20
            and provider_elf.get("current_resolute_job_timeout_minutes") == 23
            and set(provider_elf.get("files_sha256", {})) == set(PROVIDER_ELF_FILES)
            and all(provider_elf.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                                                          "guest_access", "physical_custody", "artifact_admission",
                                                          "network_access", "payload_execution")),
            "PROVIDER_ELF_SUCCESSOR_INVALID")
    raw_tags = manifest.get(PROVIDER_ELF_RAW_TAG_SUCCESSOR)
    raw_tag_paths = {PROVIDER_ELF_SCRIPT, PROVIDER_ELF_TEST}
    require(type(raw_tags) is dict and _digest_rows(raw_tags) == PROVIDER_ELF_RAW_TAG_SUCCESSOR_SHA256
            and raw_tags.get("schema") == "rc6.hold-cp311-provider-raw-tags-successor.v1"
            and raw_tags.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and raw_tags.get("role") == "STATIC_RAW_PROVIDER_LOADER_TAG_VALUES_ONLY_HOLD"
            and raw_tags.get("previous_provider_elf_successor_sha256") == PROVIDER_ELF_SUCCESSOR_SHA256
            and raw_tags.get("physical_observation_run_id") == 52325404586
            and raw_tags.get("physical_observation_attempt") == 1
            and raw_tags.get("physical_observation_artifact_id") == 18062442654
            and raw_tags.get("released_source_sha") == "cbf7560fe883b2eaa10aaba555ae07d9a5647e08"
            and raw_tags.get("released_source_tree") == "286aec860c3bf806bf04f29260d041db7aaa4401"
            and raw_tags.get("prior_files_sha256") == {p: provider_elf["files_sha256"][p] for p in raw_tag_paths}
            and set(raw_tags.get("current_files_sha256", {})) == raw_tag_paths
            and all(raw_tags.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                    "guest_access", "physical_custody", "artifact_admission", "network_access", "payload_execution",
                    "loader_compatibility")), "PROVIDER_ELF_RAW_TAG_SUCCESSOR_INVALID")
    plt_coordinates = manifest.get(PROVIDER_ELF_PLT_SUCCESSOR)
    require(type(plt_coordinates) is dict and _digest_rows(plt_coordinates) == PROVIDER_ELF_PLT_SUCCESSOR_SHA256
            and plt_coordinates.get("schema") == "rc6.hold-cp311-provider-plt-coordinates-successor.v1"
            and plt_coordinates.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and plt_coordinates.get("role") == "STATIC_FILE_BACKED_EXECUTABLE_PLT_COORDINATES_ONLY_HOLD"
            and plt_coordinates.get("previous_raw_tag_successor_sha256") == PROVIDER_ELF_RAW_TAG_SUCCESSOR_SHA256
            and plt_coordinates.get("physical_observation_run_id") == 52334033079
            and plt_coordinates.get("physical_observation_attempt") == 1
            and plt_coordinates.get("physical_observation_artifact_id") == 18065188746
            and plt_coordinates.get("physical_observation_json_sha256") == "0c191965e130c1a1656d27d8dffd5c3739151c0ce8deece7725dad34d3161ae3"
            and plt_coordinates.get("released_source_sha") == "2c6b698ba92ae0c8f6c2067d58f10c857172734a"
            and plt_coordinates.get("released_source_tree") == "d259b1e8aee705f568699d041ca2bbd62b19ad06"
            and plt_coordinates.get("prior_files_sha256") == raw_tags["current_files_sha256"]
            and set(plt_coordinates.get("current_files_sha256", {})) == raw_tag_paths
            and all(plt_coordinates.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                    "guest_access", "physical_custody", "artifact_admission", "network_access", "payload_execution",
                    "loader_compatibility", "symbol_binding", "relocation_binding", "plt_contents_semantics")),
            "PROVIDER_ELF_PLT_SUCCESSOR_INVALID")
    provider_elf_pins = {**provider_elf["files_sha256"], **raw_tags["current_files_sha256"],
                         **plt_coordinates["current_files_sha256"]}
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in provider_elf_pins.items()), "PROVIDER_ELF_SOURCE_BYTES_DRIFT")
    require(not set(ATTESTED_KEY_CATALOG) & (set(current) | set(catalog) | set(manifest["operating_workflows"])),
            "ATTESTED_KEY_SUCCESSOR_INVALID")
    preclaim_names = _preclaim_catalog_contract(root, manifest, managed=managed,v3_plan_transition=v3_plan_transition,host_transition=host_transition,a14_transition=a14_transition)
    require((ANCESTOR_METADATA_REVISION in manifest) == (ANCESTOR_CATALOG_CUSTODY_REVISION in manifest),
            "WORKFLOW_AUTHORITY_ANCESTOR_CATALOG_CUSTODY_PAIR")
    require((PRE_REPAIR_AUTHORITY_REVISION in manifest) == (PRE_REPAIR_CUSTODY_REVISION in manifest),
            "WORKFLOW_AUTHORITY_PRE_REPAIR_CUSTODY_PAIR")
    require((ANCESTOR_PRE_REPAIR_V2_REVISION in manifest) ==
            (PRE_REPAIR_V2_CUSTODY_REVISION in manifest),
            "WORKFLOW_AUTHORITY_PRE_REPAIR_V2_CUSTODY_PAIR")
    require((PRE_REPAIR_V2_CUSTODY_REVISION in manifest) == managed,
            "WORKFLOW_AUTHORITY_PRE_REPAIR_V2_STAGE")
    if PRE_REPAIR_V2_CUSTODY_REVISION in manifest:
        try:
            if v3_plan_transition is None:
                fci_names, broad_names = pre_repair_v2_custody.catalog_extensions(
                    root, manifest, yaml_load=_yaml, **_pre_repair_v2_custody_validation(managed=managed))
            else:
                fci_names,broad_names=_v3_pre_repair_v2_catalog_extensions(
                    root,manifest,v3_plan_transition=v3_plan_transition,managed=managed,host_transition=host_transition,a14_transition=a14_transition)
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PRE_REPAIR_V2_CUSTODY_DENIED") from None
    elif PRE_REPAIR_CUSTODY_REVISION in manifest:
        try:
            fci_names, broad_names = pre_repair_custody.catalog_extensions(
                root, manifest, yaml_load=_yaml, **_pre_repair_custody_validation(managed=managed))
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PRE_REPAIR_CUSTODY_DENIED") from None
    elif PROVISIONER_CUSTODY_REVISION in manifest:
        try:
            fci_names, broad_names = provisioner_custody.catalog_extensions(
                root, manifest, yaml_load=_yaml, **_provisioner_custody_validation(managed=managed))
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PROVISIONER_CUSTODY_DENIED") from None
    elif ANCESTOR_CATALOG_CUSTODY_REVISION in manifest:
        try:
            fci_names, broad_names = ancestor_catalog_custody.catalog_extensions(
                root, manifest, yaml_load=_yaml, **_ancestor_custody_validation(managed=managed))
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_ANCESTOR_CATALOG_CUSTODY_DENIED") from None
    elif A386_CUSTODY_REVISION in manifest:
        try:
            fci_names, broad_names = a386_custody.catalog_extensions(
                root, manifest, expected_revision_sha256=A386_CUSTODY_REVISION_SHA256,
                expected_v2_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,
                expected_broad_revision_sha256=CURRENT_METADATA_BROAD_REVISION_SHA256,
                managed_stage=managed, yaml_load=_yaml)
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_A386_CUSTODY_DENIED") from None
    else:
        try:
            v2_row=_fci_namespace_v2_row(manifest,managed=managed)
            if v2_row is not None:
                # Both immutable predecessor rows and both exact source workflows
                # are checked by the successor; only four enumerated fixture pins
                # transition. Historical FCI source bytes remain pinned.
                fci_names={FCI_NAMESPACE_WORKFLOW} | fci_namespace_authority_v2.catalog_extension(
                    root,manifest,expected_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,
                    managed_stage=managed,yaml_load=_yaml)
            else:
                fci_names = fci_namespace_authority.catalog_extension(root,manifest,
                    expected_revision_sha256=FCI_NAMESPACE_REVISION_SHA256,managed_stage=managed,yaml_load=_yaml)
                fci_names |= fci_namespace_authority_v2.catalog_extension(root,manifest,
                    expected_revision_sha256=None,managed_stage=managed,yaml_load=_yaml)
        except (fci_namespace_authority.Hold,OSError,ValueError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_NAMESPACE_DENIED") from None
        try:
            broad_names = current_metadata_broad_authority.catalog_extension(
                root,manifest,expected_revision_sha256=CURRENT_METADATA_BROAD_REVISION_SHA256,
                expected_v2_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=managed,yaml_load=_yaml)
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_CURRENT_METADATA_BROAD_DENIED") from None
    try:
        promote6_names=fci_promote6_namespace_authority.catalog_extension(
            root,manifest,expected_revision_sha256=FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
            expected_broad_revision_sha256=CURRENT_METADATA_BROAD_REVISION_SHA256,
            expected_v2_revision_sha256=FCI_NAMESPACE_V2_REVISION_SHA256,managed_stage=managed,yaml_load=_yaml)
    except (ValueError,OSError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_PROMOTE6_NAMESPACE_DENIED") from None
    try:
        ancestor_names=ancestor_metadata_authority.catalog_extension(
            root,manifest,expected_revision_sha256=ANCESTOR_METADATA_REVISION_SHA256,
            expected_previous_revision_sha256=FCI_PROMOTE6_NAMESPACE_REVISION_SHA256,
            managed_stage=managed,yaml_load=_yaml)
    except (ValueError,OSError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_ANCESTOR_METADATA_DENIED") from None
    try:
        if PRE_REPAIR_V2_CUSTODY_REVISION in manifest:
            # The exact V1 row, its effective bytes, and its YAML were verified
            # by V2 fixture custody above; then admit only the new V2 actor.
            pre_repair_names = {pre_repair_authority.FILENAME}
            pre_repair_names |= ancestor_pre_repair_authority_v2.catalog_extension(
                root,pre_repair_v2_actor_manifest(manifest),
                expected_revision_sha256=ANCESTOR_PRE_REPAIR_V2_REVISION_SHA256,
                managed_stage=managed,yaml_load=_yaml,source_verify=fci_namespace_authority.verify_source)
        else:
            pre_repair_names=pre_repair_authority.catalog_extension(
                root,manifest,expected_revision_sha256=PRE_REPAIR_AUTHORITY_REVISION_SHA256,
                expected_previous_revision_sha256=ANCESTOR_METADATA_REVISION_SHA256,
                managed_stage=managed,yaml_load=_yaml)
            pre_repair_names |= ancestor_pre_repair_authority_v2.catalog_extension(
                root,manifest,expected_revision_sha256=None,managed_stage=managed,
                yaml_load=_yaml,source_verify=fci_namespace_authority.verify_source)
    except (ValueError,OSError,TypeError,KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PRE_REPAIR_ACTOR_DENIED") from None
    require(actual == set(current) | {SECURITY_METADATA_NAME, CONTROL_CANARY_NAME, LOCAL_BINDING_NAME, NEW_KEY_PROBE_NAME, DIRECT_NAMESPACE_NAME} | set(ATTESTED_KEY_CATALOG) | preclaim_names | fci_names | broad_names | promote6_names | ancestor_names | pre_repair_names,
            "CATALOG_EXACT_MISMATCH")
    _attested_key_workflow_contract(root)
    attested_pins = dict(attested["files_sha256"])
    if managed:
        revision = _managed_revision_row(manifest)
        require(revision["previous_attested_test_sha256"] == attested_pins[ATTESTED_KEY_TEST],
                "MANAGED_REVISION_PREVIOUS_ATTESTED_TEST_PIN")
        attested_pins[ATTESTED_KEY_TEST] = revision["current_attested_test_sha256"]
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in attested_pins.items()), "ATTESTED_KEY_SOURCE_BYTES_DRIFT")
    _new_key_probe_contract(_yaml(root / WORKFLOWS / NEW_KEY_PROBE_NAME))
    require(_digest_rows(_yaml(root / WORKFLOWS / DIRECT_NAMESPACE_NAME)) == DIRECT_NAMESPACE_CONTRACT_SHA256,
            "DIRECT_NAMESPACE_WORKFLOW_CONTRACT")
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in direct_pins.items()), "DIRECT_NAMESPACE_BYTES_DRIFT")
    canary_workflow = root / WORKFLOWS / CONTROL_CANARY_NAME
    canary_script = root / CONTROL_CANARY_SCRIPT
    fixture_revision = manifest.get(SHARED_CATALOG_FIXTURE_SUCCESSOR)
    require(type(fixture_revision) is dict and _digest_rows(fixture_revision) == SHARED_CATALOG_FIXTURE_SUCCESSOR_SHA256
            and fixture_revision.get("schema") == "rc6.hold-shared-catalog-fixture-successor.v1"
            and fixture_revision.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and fixture_revision.get("role") == "SYNTHETIC_TEST_FIXTURE_COMPLETE_SOURCE_ONLY_HOLD"
            and fixture_revision.get("previous_family_historical_successor_sha256") == FAMILY_HISTORICAL_FIRST_PAGE_SUCCESSOR_SHA256
            and fixture_revision.get("previous_provider_elf_successor_sha256") == PROVIDER_ELF_SUCCESSOR_SHA256
            and fixture_revision.get("canary_test_path") == ATTESTED_KEY_HOSTED_TEST
            and fixture_revision.get("previous_canary_test_sha256") == provider_elf["current_hosted_canary_test_sha256"]
            and all(fixture_revision.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                    "artifact_admission", "runtime_authority")), "SHARED_CATALOG_FIXTURE_SUCCESSOR_INVALID")
    hosted = manifest.get(CONTROL_HOSTED_EXTENSION)
    if hosted is None:
        _control_canary_inert(_yaml(canary_workflow))
        require(canary_script.is_file() and not canary_script.is_symlink()
                and hashlib.sha256(canary_script.read_bytes()).hexdigest() == canary_extension["script_sha256"]
                and hashlib.sha256(canary_workflow.read_bytes()).hexdigest() == canary_extension["workflow_sha256"],
                "CONTROL_CANARY_BYTES_DRIFT")
    else:
        require(isinstance(hosted, dict)
                and _digest_rows(hosted) == SOURCE_HOLD_CONTROL_HOSTED_REVISION_SHA256
                and hosted.get("role") == CONTROL_HOSTED_ROLE
                and hosted.get("previous_revision_sha256") == SOURCE_HOLD_CONTROL_CANARY_REVISION_SHA256
                and set(hosted.get("files_sha256", {})) == set(CONTROL_HOSTED_FILES),
                "CONTROL_CANARY_HOSTED_EXTENSION_INVALID")
        hosted_pins = _p0ab_effective_pins(manifest, hosted["files_sha256"], "hosted",
                                          P0AB_HOSTED_PATHS, SOURCE_HOLD_CONTROL_HOSTED_REVISION_SHA256)
        require(new_probe.get("previous_catalog_test_sha256") == hosted_pins[NEW_KEY_PROBE_CATALOG_TEST]
                and isinstance(new_probe.get("current_catalog_test_sha256"), str), "NEW_KEY_PROBE_EXTENSION_INVALID")
        hosted_pins[NEW_KEY_PROBE_CATALOG_TEST] = post_probe["current_catalog_test_sha256"]
        hosted_pins = _live_rca_effective_pins(live_rca, hosted_pins, "hosted", LIVE_RCA_HOSTED_PATHS)
        require(attested.get("previous_hosted_canary_test_sha256") == hosted_pins[ATTESTED_KEY_HOSTED_TEST]
                and type(attested.get("current_hosted_canary_test_sha256")) is str,
                "ATTESTED_KEY_SUCCESSOR_INVALID")
        hosted_pins[ATTESTED_KEY_HOSTED_TEST] = attested["current_hosted_canary_test_sha256"]
        require(provider_elf.get("previous_hosted_canary_test_sha256") == hosted_pins[ATTESTED_KEY_HOSTED_TEST]
                and type(provider_elf.get("current_hosted_canary_test_sha256")) is str,
                "PROVIDER_ELF_SUCCESSOR_INVALID")
        hosted_pins[ATTESTED_KEY_HOSTED_TEST] = fixture_revision["current_canary_test_sha256"]
        if managed:
            managed_row = _managed_revision_row(manifest)
            paths = ("scripts/rc6_dual_suite_plan.py", ATTESTED_KEY_HOSTED_TEST)
            require(managed_row["previous_source_sha256"] == {path: hosted_pins[path] for path in paths},
                    "MANAGED_REVISION_PREVIOUS_SOURCE_PIN")
            hosted_pins.update(managed_row["current_source_sha256"])
            # The old canary test pin is preserved in the reviewed revision;
            # only this new exact fixture/catalog successor changes its bytes.
            hosted_pins[ATTESTED_KEY_HOSTED_TEST] = manifest[ACCESS_RETIREMENT]["current_files_sha256"][ATTESTED_KEY_HOSTED_TEST]
            try:
                hosted_pins = fci_namespace_authority.effective_fixture_pins(manifest,hosted_pins,
                    expected_revision_sha256=FCI_NAMESPACE_REVISION_SHA256,managed_stage=managed)
                hosted_pins = _fci_namespace_v2_fixture_pins(manifest,hosted_pins,managed=managed)
                hosted_pins = ancestor_boundary_v3_custody.effective_dual_plan_pins(hosted_pins,v3_plan_transition)
                hosted_pins = p1_b4_source_transition.effective(hosted_pins,host_transition)
                from scripts import rc6_a14_guard_transition as a14
                hosted_pins=a14.effective(hosted_pins,a14_transition)
            except fci_namespace_authority.Hold:
                raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_FCI_NAMESPACE_DENIED") from None
        require(all((root / path).is_file() and not (root / path).is_symlink()
                    and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                    for path, sha in hosted_pins.items()), "CONTROL_CANARY_HOSTED_BYTES_DRIFT")
        _control_canary_hosted(_yaml(canary_workflow))
    observer = root / SECURITY_METADATA_SCRIPT
    workflow = root / WORKFLOWS / SECURITY_METADATA_NAME
    _compact_role(SECURITY_METADATA_ROLE, _yaml(workflow))
    require(observer.is_file() and not observer.is_symlink()
            and hashlib.sha256(observer.read_bytes()).hexdigest() == extension["observer_sha256"]
            and hashlib.sha256(workflow.read_bytes()).hexdigest() == extension["workflow_sha256"],
            "SECURITY_METADATA_BYTES_DRIFT")
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in binding_pins.items()),
            "LOCAL_PROVIDER_BINDING_BYTES_DRIFT")
    from scripts import rc6_rotation_local_binding as local_binding
    try:
        local_binding.validate_workflow_contract(_yaml(root / WORKFLOWS / LOCAL_BINDING_NAME))
        require(_digest_rows(json.loads((root / local_binding.PROVIDER_PIN_PATH).read_text(),
                                       object_pairs_hook=_json_map)) == LOCAL_BINDING_PROVIDER_PIN_SHA256,
                "LOCAL_PROVIDER_BINDING_PROVIDER_PIN_INVALID")
    except (OSError, ValueError, TypeError, KeyError):
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_LOCAL_PROVIDER_BINDING_CONTRACT_INVALID") from None
    pins = metadata["retained_sha256"]
    require(set(pins) == set(catalog) and _digest_rows(pins) == COMPACT_RETAINED_PINS_SHA256,
            "RETAINED_PIN_SET_INVALID")
    revision = manifest.get("source_hold_revision_20261227")
    require(isinstance(revision, dict) and _digest_rows(revision) == SOURCE_HOLD_REVISION_SHA256,
            "REVIEWED_HOLD_REVISION_INVALID")
    replacements = revision["replacement_sha256"]
    require(set(replacements) == {"ci.yml", "porota-predeploy-v2.yml",
            "porota-deploy-v2-promote.yml", "porota-rootless-host.yml"}, "REVIEWED_HOLD_REVISION_INVALID")
    visual = manifest.get("source_hold_visual_revision_20261227")
    require(isinstance(visual, dict) and _digest_rows(visual) == SOURCE_HOLD_VISUAL_REVISION_SHA256
            and visual["path"] == "porota-predeploy-v2.yml"
            and visual["previous_sha256"] == replacements[visual["path"]],
            "REVIEWED_HOLD_VISUAL_REVISION_INVALID")
    replacements = dict(replacements, **{visual["path"]: visual["current_sha256"]})
    credential_scope = manifest.get("source_hold_credential_scope_revision_20261227")
    require(isinstance(credential_scope, dict) and
            _digest_rows(credential_scope) == SOURCE_HOLD_CREDENTIAL_SCOPE_REVISION_SHA256,
            "REVIEWED_HOLD_CREDENTIAL_SCOPE_INVALID")
    paths = {name for name, role in catalog.items() if role in PRODUCTION_HOST_ROLES}
    require(set(credential_scope["previous_sha256"]) == paths and
            set(credential_scope["replacement_sha256"]) == paths and
            all(credential_scope["previous_sha256"][name] == replacements.get(name, pins[name])
                for name in paths), "REVIEWED_HOLD_CREDENTIAL_SCOPE_INVALID")
    replacements.update(credential_scope["replacement_sha256"])
    toolchain = manifest.get(TOOLCHAIN_MEASUREMENT_EXTENSION)
    require(isinstance(toolchain, dict) and _digest_rows(toolchain) == TOOLCHAIN_MEASUREMENT_REVISION_SHA256
            and toolchain.get("schema") == "rc6.hold-hosted-toolchain-measurement-extension.v1"
            and toolchain.get("role") == TOOLCHAIN_MEASUREMENT_ROLE
            and toolchain.get("previous_ci_sha256") == replacements["ci.yml"]
            and toolchain.get("automatic_go") is False and toolchain.get("release_authority") is False
            and set(toolchain.get("files_sha256", {})) == set(TOOLCHAIN_MEASUREMENT_FILES),
            "TOOLCHAIN_MEASUREMENT_EXTENSION_INVALID")
    measurement_pins = _p0ab_effective_pins(manifest, toolchain["files_sha256"], "measurement",
                                           P0AB_MEASUREMENT_PATHS, TOOLCHAIN_MEASUREMENT_REVISION_SHA256)
    measurement_successor = manifest.get(MEASUREMENT_SUCCESSOR)
    require(isinstance(measurement_successor, dict)
            and _digest_rows(measurement_successor) == MEASUREMENT_SUCCESSOR_SHA256
            and measurement_successor.get("schema") == "rc6.hold-hosted-measurement-successor.v1"
            and measurement_successor.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and measurement_successor.get("role") == "PROTECTED_MAIN_STATIC_WHEEL_ABI_AND_CONFIGURED_ACQUISITION_HOLD"
            and all(measurement_successor.get(k) is False for k in
                    ("automatic_go", "release_authority", "guest_access"))
            and measurement_successor.get("previous_measurement_revision_sha256") == P0AB_SOURCE_REVISION_SHA256
            and measurement_successor.get("previous_post_probe_revision_sha256") == POST_PROBE_REVISION_SHA256
            and measurement_successor.get("previous_ci_sha256") == toolchain["current_ci_sha256"]
            and set(measurement_successor.get("previous_sha256", {})) == set(MEASUREMENT_SUCCESSOR_PATHS)
            and set(measurement_successor.get("current_sha256", {})) == set(MEASUREMENT_SUCCESSOR_PATHS)
            and all(measurement_successor["previous_sha256"][p] == measurement_pins[p]
                    for p in MEASUREMENT_SUCCESSOR_PATHS),
            "MEASUREMENT_SUCCESSOR_INVALID")
    measurement_pins.update(measurement_successor["current_sha256"])
    measurement_pins = _live_rca_effective_pins(live_rca, measurement_pins, "measurement", LIVE_RCA_MEASUREMENT_PATHS)
    require(live_rca.get("previous_ci_sha256") == measurement_successor["current_ci_sha256"]
            and not set(live_rca["new_measurement_sha256"]) & set(measurement_pins),
            "LIVE_RCA_SUCCESSOR_PIN_CHAIN")
    measurement_pins.update(live_rca["new_measurement_sha256"])
    verneed = manifest.get(VERNEED_LAYOUT_SUCCESSOR)
    require(isinstance(verneed, dict) and _digest_rows(verneed) == VERNEED_LAYOUT_SUCCESSOR_SHA256
            and verneed.get("schema") == "rc6.hold-verneed-layout-successor.v1"
            and verneed.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and verneed.get("role") == "PROTECTED_MAIN_STATIC_VERNEED_LAYOUT_FIXFORWARD_HOLD"
            and verneed.get("previous_live_rca_sha256") == LIVE_RCA_SUCCESSOR_SHA256
            and verneed.get("observation_run_id") == 52310398879
            and verneed.get("wheel_artifact_id") == 18057330282
            and verneed.get("wheel_receipt_sha256") == "27179347b22d53dc7d73601880086d4c837f231bdad7cc83b761dd00c72a2fec"
            and verneed.get("path") == VERNEED_LAYOUT_PATH
            and verneed.get("previous_sha256") == measurement_pins[VERNEED_LAYOUT_PATH]
            and all(verneed.get(k) is False for k in ("automatic_go", "release_authority", "guest_access", "mutation_authority")),
            "VERNEED_LAYOUT_SUCCESSOR_INVALID")
    measurement_pins[VERNEED_LAYOUT_PATH] = verneed["current_sha256"]
    differential = manifest.get(SIGNED_ELF_DIFFERENTIAL_SUCCESSOR)
    differential_paths = set(P0AB_MEASUREMENT_PATHS)
    require(type(differential) is dict and _digest_rows(differential) == SIGNED_ELF_DIFFERENTIAL_SUCCESSOR_SHA256
            and differential.get("schema") == "rc6.hold-signed-toolchain-elf-differential-successor.v1"
            and differential.get("source_stage") == "SOURCE_BRIDGE_HOLD"
            and differential.get("role") == "STATIC_SIGNED_MEMBER_VS_STOCK_DIFFERENTIAL_ONLY_HOLD"
            and differential.get("previous_p0ab_sha256") == P0AB_SOURCE_REVISION_SHA256
            and differential.get("previous_verneed_layout_sha256") == VERNEED_LAYOUT_SUCCESSOR_SHA256
            and differential.get("signed_observation_run_id") == 52316761446
            and differential.get("signed_observation_artifact_id") == 18058828225
            and differential.get("provider_listing_artifact_id") == 18063815158
            and differential.get("released_source_sha") == "684bc1ff6df62f02558f4cd2567daf441f221af0"
            and differential.get("released_source_tree") == "7a315b83c1a2ae1b0890a0a886797982ed990ee9"
            and differential.get("prior_files_sha256") == {p: measurement_pins[p] for p in differential_paths}
            and set(differential.get("current_files_sha256", {})) == differential_paths
            and all(differential.get(k) is False for k in ("automatic_go", "release_authority", "mutation_authority",
                    "guest_access", "physical_custody", "artifact_admission", "payload_execution",
                    "additional_download", "transformation_cause_verified")), "SIGNED_ELF_DIFFERENTIAL_SUCCESSOR_INVALID")
    measurement_pins.update(differential["current_files_sha256"])
    if v3_scope_test_transition is not None:
        # V3 custody already authenticated the two-sided source transition;
        # the entire historical measurement chain above is still required.
        # Replace only the exact reviewed current test after confirming its
        # previous measurement pin and reobserving the current pinned bytes.
        path=ancestor_boundary_v3_custody.CURRENT_SCOPE_TEST
        prior_pin,current_pin=v3_scope_test_transition
        if a14_transition is not None:
            from scripts import rc6_a14_guard_transition as a14
            current_pin=a14.effective({path:current_pin},a14_transition)[path]
        require(v3_ci_projection is not None and managed
                and measurement_pins[path]==prior_pin==ancestor_boundary_v3_custody.CURRENT_SCOPE_TEST_PRIOR_SHA
                and ancestor_boundary_v3.hex_digest(current_pin) and current_pin!=prior_pin
                and hashlib.sha256(ancestor_boundary_v3_custody._source_bytes(root,path,frozenset({path}))).hexdigest()==current_pin,
                "V3_CURRENT_SCOPE_TEST_PIN")
        measurement_pins[path]=current_pin
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in measurement_pins.items()), "TOOLCHAIN_MEASUREMENT_BYTES_DRIFT")
    replacements["ci.yml"] = provider_elf["current_ci_sha256"]
    identity = manifest.get(PROMOTE_IDENTITY_REVISION)
    require(isinstance(identity, dict) and _digest_rows(identity) == PROMOTE_IDENTITY_REVISION_SHA256
            and identity.get("schema") == "rc6.hold-promote-identity-pin-revision.v1"
            and identity.get("path") == migrated["porota-deploy-v2-promote.yml"]["path"]
            and identity.get("previous_sha256") == migrated["porota-deploy-v2-promote.yml"]["sha256"]
            and identity.get("automatic_go") is False and identity.get("release_authority") is False,
            "PROMOTE_IDENTITY_REVISION_INVALID")
    managed_pins = (_managed_revision(manifest, {MANAGED_PREDEPLOY: replacements[MANAGED_PREDEPLOY],
                      MANAGED_PROMOTE: identity["current_sha256"]}) if managed else {})
    managed_pins = _managed_schedule_diagnostic_effective_pins(root, manifest, managed_pins, managed=managed,v3_plan_transition=v3_plan_transition,a14_transition=a14_transition)
    for name, role in catalog.items():
        expected = replacements.get(name, pins[name])
        if name in migrated:
            require(migrated[name]["sha256"] == expected, "PRODUCTION_PATH_MIGRATION_INVALID")
        if name == "porota-deploy-v2-promote.yml":
            require(expected == identity["previous_sha256"], "PROMOTE_IDENTITY_REVISION_INVALID")
            expected = identity["current_sha256"]
        path = root / WORKFLOWS / (migrated[name]["path"] if name in migrated else name)
        if role == "CI_OFFHOST" and v3_ci_projection is not None:
            # New CI source was verified by V3 custody including inverse raw
            # and semantic projection. Keep every historic CI check exactly
            # over old bytes, separately require the actual new raw pin.
            old_ci, new_pin = v3_ci_projection
            require(hashlib.sha256(old_ci).hexdigest() == expected, "V3_CI_OLD_PIN")
            doc = _ancestor_boundary_v3_yaml_bytes(old_ci)
            _compact_role(role, doc)
            _toolchain_measurement_contract(doc)
            _control_custody_observation_contract(doc)
            require(hashlib.sha256(ancestor_boundary_v3_custody._source_bytes(root,
                    ancestor_boundary_v3_custody.CI_WORKFLOW, frozenset({ancestor_boundary_v3_custody.CI_WORKFLOW}))).hexdigest()==new_pin,
                    "V3_CI_NEW_BYTES_DRIFT")
        else:
            from scripts import rc6_managed_inspect_authority as inspection
            if role=="HOST_MAINTENANCE" and a14_transition is not None:
                require(managed and str(path.relative_to(root))==inspection.WORKFLOW
                        and expected==inspection.WORKFLOW_PREVIOUS_SHA256,"MANAGED_INSPECT_PREDECESSOR")
                require(a14.NEW_PINS[inspection.MODULE]==MANAGED_INSPECT_AUTHORITY_SHA256
                        and a14.NEW_PINS[inspection.INSPECTOR]==MANAGED_INSPECTOR_SHA256,
                        "MANAGED_INSPECT_SOURCE_PINS")
                try:inspection.verify_document(_yaml(path))
                except (ValueError,OSError,TypeError,KeyError):
                    raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_MANAGED_INSPECT_SOURCE_DENIED") from None
                expected=inspection.WORKFLOW_CURRENT_SHA256
            elif managed and path.name in managed_pins:
                expected = managed_pins[path.name]
                if role == "EXACT_PREDEPLOY" and a14_transition is not None:
                    from scripts import rc6_a14_predeploy_workflow_transition as image_route
                    raw = path.read_bytes()
                    require(hashlib.sha256(raw).hexdigest() == expected, "RETAINED_BYTES_DRIFT")
                    try:
                        prior_raw = image_route.project_raw(raw)
                        projected = image_route.project_semantic(_ancestor_boundary_v3_yaml_bytes(raw))
                        require(projected == _ancestor_boundary_v3_yaml_bytes(prior_raw),
                                "MANAGED_PREDEPLOY_A14_PROJECTION")
                    except (ValueError,OSError,TypeError,KeyError):
                        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_PREDEPLOY_A14_SOURCE_DENIED") from None
                _managed_role(role, _yaml(path))
            else:
                _compact_role(role, _yaml(path))
            if role == "CI_OFFHOST":
                _toolchain_measurement_contract(_yaml(path))
                _control_custody_observation_contract(_yaml(path))
            if role == "CHECKPOINT_ATTESTATION":
                _checkpoint_epoch_source_pins(root)
            verified_bytes = (_checkpoint_scope_expansion_project(root, path, expected)
                              if role == "CHECKPOINT_ATTESTATION" else path.read_bytes())
            require(hashlib.sha256(verified_bytes).hexdigest() == expected, "RETAINED_BYTES_DRIFT")
    probe_pins = {**new_probe["files_sha256"], **post_probe["current_probe_sha256"],
                  BOUNDED_POSTFLIGHT_HOST: bounded_pins[BOUNDED_POSTFLIGHT_HOST]}
    require(all((root / path).is_file() and not (root / path).is_symlink()
                and hashlib.sha256((root / path).read_bytes()).hexdigest() == sha
                for path, sha in probe_pins.items()), "NEW_KEY_PROBE_BYTES_DRIFT")
    result = {"scope":"SOURCE_ONLY", "stage":stage,"configured_ref":ref if managed else None,
            "catalog_size":len(actual),"retired_count":len(rows),"compacted":29,
            "physical_monitor":"NO_VERIFICADO","remote_exclusivity":"NO_VERIFICADO",
            "runtime":"NO_VERIFICADO","automatic_go":False}
    if managed:
        result.update(provenance_mode=MANAGED_MODE, release_admission=False)
    return result


def verify(root=ROOT):
    root = Path(root)
    policy = _yaml(root / "ops/policy/porota-policy.yaml")
    deployment = policy["deployment"]
    stage = deployment["release_authority_state"]
    require(stage in REF_BY_STAGE and "canonical_release_ref" in deployment
            and deployment["canonical_release_ref"] == REF_BY_STAGE[stage], "STAGE_REF_INVALID")
    ref = REF_BY_STAGE[stage]
    managed = stage == "CONFIGURED_MAIN" and ref == "main" and deployment.get("release_provenance_mode") == MANAGED_MODE
    require(deployment.get("release_provenance_mode") is None or managed, "MANAGED_REVISION_STAGE_DENIED")
    manifest = json.loads((root / "ops/policy/retired-workflows.json").read_text(),
                          object_pairs_hook=_json_map)
    require(manifest["schema"] == "porota.retired-workflows.v1", "CATALOG_SCHEMA_INVALID")
    catalog = manifest["workflow_catalog"]
    compact = "post_bridge_compaction" in manifest
    # A migrated source cannot opt out of the compact custody checks by
    # deleting the manifest extension and selecting the older verifier.
    require(compact, "PRODUCTION_PATH_MIGRATION_INVALID")
    if compact:
        require(catalog == COMPACT_CATALOG, "CATALOG_INVALID")
        migrated, current_catalog = _production_path_migration(manifest, catalog)
    else:
        migrated, current_catalog = {}, catalog
        require(isinstance(catalog, dict) and set(catalog.values()) == set(ROLE_JOBS)
                and len(catalog) == len(ROLE_JOBS) and all(FILENAME.fullmatch(k) for k in catalog),
                "CATALOG_INVALID")
    require(set(manifest["operating_workflows"]) == {k for k, v in catalog.items() if v in OPERATING}
            and len(manifest["operating_workflows"]) == len(OPERATING), "OPERATING_CATALOG_MISMATCH")
    require(deployment["canonical_predeploy_workflow"] == f"{WORKFLOWS}/" +
            next(k for k,v in current_catalog.items() if v == "EXACT_PREDEPLOY")
            and deployment["canonical_deploy_workflow"] == f"{WORKFLOWS}/" +
            next(k for k,v in current_catalog.items() if v == "PROMOTE"), "RELEASE_CATALOG_MISMATCH")
    directory = root / WORKFLOWS
    require(directory.is_dir() and not directory.is_symlink(), "WORKFLOW_FILE_INVALID")
    actual = {p.name for p in directory.iterdir() if p.suffix.lower() in {".yml", ".yaml"}}
    retired = [item["path"] for item in manifest["retired"]]
    require(len(set(retired)) == len(retired), "RETIREMENT_DUPLICATE")
    retired_paths = set(retired) | {f"{WORKFLOWS}/{name}" for name in migrated}
    require(not ({f"{WORKFLOWS}/{name}" for name in actual} & retired_paths), "RETIRED_REINTRODUCED")
    if compact:
        from scripts import rc6_a14_guard_transition as a14
        a14_transition=_a14_route_transition(root,managed=managed)
        historical, historical_actual, has_v3 = _ancestor_boundary_v3_projection(
            root, manifest, actual, managed=managed)
        ci_projection = None
        scope_test_transition = None
        plan_transition = None
        if has_v3:
            # Reobserve exact new workflow bytes, pinned by independently
            # validated custody row. No manifest-driven path/selectable role.
            from scripts import rc6_ancestor_boundary_ci_workflow_contract_v3 as selector
            ci_path = ancestor_boundary_v3_custody.CI_WORKFLOW
            ci_raw = ancestor_boundary_v3_custody._source_bytes(root, ci_path, frozenset({ci_path}))
            ci_pin = a14.effective(manifest[ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION]["current_source_sha256"],a14_transition)[ci_path]
            require(hashlib.sha256(ci_raw).hexdigest()==ci_pin, "V3_CI_NEW_BYTES_DRIFT")
            old_ci = selector.project_previous_ci_bytes(ci_raw)
            selector.verify_ci_extension(_ancestor_boundary_v3_yaml_bytes(old_ci), _ancestor_boundary_v3_yaml_bytes(ci_raw))
            ci_projection = old_ci, ci_pin
            source_transition=manifest[ANCESTOR_BOUNDARY_V3_CUSTODY_REVISION]
            path=ancestor_boundary_v3_custody.CURRENT_SCOPE_TEST
            scope_test_transition=(source_transition["prior_source_sha256"][path],
                                   source_transition["current_source_sha256"][path])
            path=ancestor_boundary_v3_custody.DUAL_PLAN
            plan_transition=(source_transition["prior_source_sha256"][path],
                             source_transition["current_source_sha256"][path])
        try:
            host_transition = p1_b4_source_transition.observe(root, managed=managed, has_v3=has_v3,
                expected_digest=P1_B4_SOURCE_TRANSITION_SHA256)
        except (ValueError,OSError,TypeError,KeyError):
            raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_P1_B4_SOURCE_CUSTODY_DENIED") from None
        result = _compact_verify(root, historical, stage, ref, historical_actual, catalog, managed=managed,
                                 v3_ci_projection=ci_projection,v3_scope_test_transition=scope_test_transition,
                                 v3_plan_transition=plan_transition,host_transition=host_transition,a14_transition=a14_transition)
        if has_v3:
            # Report the actual source inventory; do not hide an admitted source
            # extension from CI or claim it is runtime/release authorization.
            # Local source seal proves inventory, not the exact historical/current
            # same-run selector receipt. An actor MUST deny this unexecuted gate.
            result = dict(result, catalog_size=len(actual), ancestor_boundary_v3_source_custody=True,
                          ancestor_boundary_v3_selector_admitted=False,
                          ancestor_boundary_v3_selector_state=ancestor_boundary_v3_custody.SELECTOR_STATE)
        return result
    require(actual == set(catalog), "CATALOG_EXACT_MISMATCH")
    for name, role in catalog.items():
        _check_role(role, _yaml(directory / name), stage, ref)
    return {"scope": "SOURCE_ONLY", "stage": stage, "configured_ref": ref,
            "catalog_size": len(actual), "retired_count": len(retired),
            "remote_exclusivity": "NO_VERIFICADO", "runtime": "NO_VERIFICADO",
            "automatic_go": False}



# Remote settings are a separate evidence layer.  In particular an environment
# with a main-only selector does nothing to a historical workflow whose host job
# never enters that environment.  This reader deliberately cannot admit release:
# credential custody, earlier jobs/sessions, trusted issuer and runtime require
# independent evidence, not booleans self-asserted by the source candidate.
REMOTE_OBSERVATION_SCHEMA = "rc6.github-release-authority.observation.v1"
REMOTE_OBSERVATION_SCHEMA_V2 = "rc6.github-release-authority.observation.v2"
_REMOTE_MAIN_CHECKS = {
    ("Infrastructure preflight", 15368),
    ("Repository tests / application when present", 15368),
    ("checkpoint-attestation", 15368),
}
_REMOTE_SHA = re.compile(r"[0-9a-f]{40}\Z")
_REMOTE_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
_REMOTE_WORKFLOW_STATES = {"active", "disabled_manually", "disabled_inactivity",
                           "disabled_fork", "deleted", "NO_VERIFICADO"}


def _remote_object(value, keys):
    require(type(value) is dict and set(value) == set(keys),
            "REMOTE_OBSERVATION_INVALID")
    return value


def _remote_bool(value):
    require(value is None or type(value) is bool, "REMOTE_OBSERVATION_INVALID")
    return value


def _remote_sha(value):
    require(type(value) is str and _REMOTE_SHA.fullmatch(value)
            and value != "0" * 40, "REMOTE_OBSERVATION_INVALID")
    return value


def _remote_strings(value):
    if value is None:
        return None
    require(type(value) is list and len(value) <= 1000
            and all(type(item) is str and 0 < len(item) <= 255 for item in value)
            and len(value) == len(set(value)), "REMOTE_OBSERVATION_INVALID")
    return set(value)


def _remote_matches(observed, expected):
    if observed is None:
        return "NO_VERIFICADO"
    return "OBSERVED_MATCH" if observed == expected else "OBSERVED_MISMATCH"


def assess_remote_observation(observation):
    """Classify sanitized settings observations, never authenticate or authorize.

    Exact keys and nullable typed fields prevent missing/badly typed UI results
    from masquerading as a verified false.  Return only fixed codes and source
    coordinates, never raw strings from untrusted inputs.
    """
    require(type(observation) is dict, "REMOTE_OBSERVATION_INVALID")
    version = observation.get("schema")
    require(type(version) is str and version in {REMOTE_OBSERVATION_SCHEMA, REMOTE_OBSERVATION_SCHEMA_V2},
            "REMOTE_OBSERVATION_INVALID")
    keys = {"schema", "repository", "observed_at_utc", "main", "production_environment", "legacy_routes"}
    if version == REMOTE_OBSERVATION_SCHEMA_V2:
        keys.add("secret_scope")
    o = _remote_object(observation, keys)
    require(o["repository"] == "mbalbo2023/Porota-trading", "REMOTE_OBSERVATION_INVALID")
    timestamp = o["observed_at_utc"]
    require(type(timestamp) is str and _REMOTE_TIME.fullmatch(timestamp),
            "REMOTE_OBSERVATION_INVALID")
    try:
        datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        raise WorkflowAuthorityRed("WORKFLOW_AUTHORITY_REMOTE_OBSERVATION_INVALID") from None

    main = _remote_object(o["main"], {"sha", "protected", "required_pull_request",
        "strict_checks", "administrator_bypass_allowed", "force_push_allowed",
        "deletions_allowed", "required_checks"})
    main_sha = _remote_sha(main["sha"])
    checks = main["required_checks"]
    if checks is not None:
        require(type(checks) is list and len(checks) <= 100,
                "REMOTE_OBSERVATION_INVALID")
        pairs = set()
        for row in checks:
            _remote_object(row, {"context", "app_id"})
            c, a = row["context"], row["app_id"]
            require(type(c) is str and 0 < len(c) <= 255 and type(a) is int and a > 0,
                    "REMOTE_OBSERVATION_INVALID")
            require((c, a) not in pairs, "REMOTE_OBSERVATION_INVALID")
            pairs.add((c, a))
        checks = pairs
    main_expectations = {"protected": True, "required_pull_request": True,
        "strict_checks": True, "administrator_bypass_allowed": False,
        "force_push_allowed": False, "deletions_allowed": False}
    main_rows = {k: _remote_matches(_remote_bool(main[k]), v)
                 for k, v in main_expectations.items()}
    main_rows["required_checks"] = _remote_matches(checks, _REMOTE_MAIN_CHECKS)

    env = _remote_object(o["production_environment"], {"selected_branches_and_tags",
        "branches", "tags", "administrator_bypass_allowed", "environment_secrets_present"})
    env_rows = {
        "selected_branches_and_tags": _remote_matches(
            _remote_bool(env["selected_branches_and_tags"]), True),
        "branches": _remote_matches(_remote_strings(env["branches"]), {"main"}),
        "tags": _remote_matches(_remote_strings(env["tags"]), set()),
        "administrator_bypass_allowed": _remote_matches(
            _remote_bool(env["administrator_bypass_allowed"]), False),
    }
    present = _remote_bool(env["environment_secrets_present"])
    reasons = set()
    for rows, group in [(main_rows, "MAIN_PROTECTION"),
                        (env_rows, "PRODUCTION_ENVIRONMENT")]:
        if "OBSERVED_MISMATCH" in rows.values():
            reasons.add(group + "_OBSERVED_MISMATCH")
        if "NO_VERIFICADO" in rows.values():
            reasons.add(group + "_NO_VERIFICADO")
    if present is False:
        reasons.add("NO_ENVIRONMENT_SECRETS_OBSERVED")
    if present is None:
        reasons.add("ENVIRONMENT_SECRET_BINDING_NO_VERIFICADO")

    secret_rows = None
    if version == REMOTE_OBSERVATION_SCHEMA_V2:
        scope = _remote_object(o["secret_scope"], {"repository_names", "production_environment_names"})
        repo_names = _remote_strings(scope["repository_names"])
        prod_names = _remote_strings(scope["production_environment_names"])
        for names in (repo_names, prod_names):
            require(names is None or all(re.fullmatch(r"[A-Z_][A-Z0-9_]{0,99}", name) for name in names),
                    "REMOTE_OBSERVATION_INVALID")
        require(prod_names is None or present is None or bool(prod_names) == present,
                "REMOTE_OBSERVATION_INVALID")
        if repo_names is None:
            reasons.add("REPOSITORY_SECRET_SCOPE_NO_VERIFICADO")
        if prod_names is None:
            reasons.add("PRODUCTION_SECRET_NAMES_NO_VERIFICADO")
        if repo_names is not None and repo_names & LEGACY_HOST_SECRET_NAMES:
            reasons.add("REPOSITORY_LEGACY_HOST_CREDENTIAL_OBSERVED")
        if repo_names is not None and repo_names & PRODUCTION_SECRET_NAMES:
            reasons.add("REPOSITORY_PRODUCTION_ALIAS_FALLBACK_OBSERVED")
        if prod_names is not None and not PRODUCTION_SECRET_NAMES <= prod_names:
            reasons.add("PRODUCTION_SECRET_SET_INCOMPLETE")
        if any(names is not None and TEMPORARY_ROTATION_SECRET in names for names in (repo_names, prod_names)):
            reasons.add("TEMPORARY_ROTATION_TOKEN_PRESENT")
        secret_rows = {"repository_legacy_names_absent": _remote_matches(
                           None if repo_names is None else not bool(repo_names & LEGACY_HOST_SECRET_NAMES), True),
                       "repository_production_aliases_absent": _remote_matches(
                           None if repo_names is None else not bool(repo_names & PRODUCTION_SECRET_NAMES), True),
                       "production_required_set": _remote_matches(
                           None if prod_names is None else PRODUCTION_SECRET_NAMES <= prod_names, True)}

    routes = o["legacy_routes"]
    require(type(routes) is list and len(routes) <= 1000, "REMOTE_OBSERVATION_INVALID")
    route_rows, coordinates = [], set()
    for route in routes:
        _remote_object(route, {"ref", "head_sha", "workflow_name", "workflow_blob_sha",
            "workflow_state", "ref_gate_admits_ref", "host_credential_references",
            "job_environment_binding"})
        ref, workflow = route["ref"], route["workflow_name"]
        require(type(ref) is str and ref.startswith("refs/heads/") and
                ref != "refs/heads/main" and re.fullmatch(r"refs/heads/[A-Za-z0-9._/-]{1,240}", ref)
                and ".." not in ref and "//" not in ref and not ref.endswith(("/", ".lock", "."))
                and type(workflow) is str and FILENAME.fullmatch(workflow),
                "REMOTE_OBSERVATION_INVALID")
        head, blob = _remote_sha(route["head_sha"]), _remote_sha(route["workflow_blob_sha"])
        coordinate = (ref, workflow)
        require(coordinate not in coordinates, "REMOTE_OBSERVATION_INVALID")
        coordinates.add(coordinate)
        workflow_state, binding = route["workflow_state"], route["job_environment_binding"]
        require(type(workflow_state) is str and workflow_state in _REMOTE_WORKFLOW_STATES
                and type(binding) is str and binding in {
                    "NONE", "PRODUCTION", "OTHER", "NO_VERIFICADO"},
                "REMOTE_OBSERVATION_INVALID")
        admits = _remote_bool(route["ref_gate_admits_ref"])
        credentials = _remote_bool(route["host_credential_references"])
        if workflow_state == "active" and admits is True and credentials is True and binding == "NONE":
            status = "LEGACY_ACTIVE_UNSCOPED_HOST_ROUTE_OBSERVED"
            reasons.add(status)
        else:
            # Even a temporarily disabled workflow or an environment reference
            # does not revoke prior credentials or prove every legacy ref inert.
            status = "LEGACY_AUTHORITY_NO_VERIFICADO"
        route_rows.append({"head_sha": head, "workflow_blob_sha": blob, "finding": status})

    reasons.update({"REMOTE_EXCLUSIVITY_NO_VERIFICADO",
                    "CREDENTIAL_CUSTODY_NO_VERIFICADO",
                    "PRIOR_EXECUTION_AND_SESSION_CLOSURE_NO_VERIFICADO",
                    "TRUSTED_RECEIPT_ISSUER_NO_VERIFICADO"})
    result = {"scope": "REMOTE_OBSERVATION_ONLY", "observed_at_utc": timestamp,
            "main_sha": main_sha, "observation_sha256": _digest_rows(o),
            "main_protection": main_rows, "production_environment": env_rows,
            "legacy_routes": route_rows, "release_admission": False,
            "remote_exclusivity": "NO_VERIFICADO", "automatic_go": False,
            "runtime": "NO_VERIFICADO", "reasons": sorted(reasons)}
    if secret_rows is not None:
        result["secret_scope"] = secret_rows
    return result


def read_remote_observation(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024 * 1024,
            "REMOTE_OBSERVATION_INVALID")
    return assess_remote_observation(json.loads(path.read_text(encoding="utf-8"),
                                               object_pairs_hook=_json_map))

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    parser.add_argument("--remote-observation", type=Path,
                        help="Assess sanitized remote observations; never authorizes release")
    args = parser.parse_args(argv)
    try:
        if args.remote_observation is not None:
            receipt = read_remote_observation(args.remote_observation)
            print("RC6_REMOTE_RELEASE_AUTHORITY=HOLD|" + json.dumps(receipt, sort_keys=True))
            return 2
        receipt = verify(args.repo_root)
    except WorkflowAuthorityRed as failure:
        print("RC6_WORKFLOW_AUTHORITY=RED|reason=" + str(failure))
        return 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, yaml.YAMLError):
        print("RC6_WORKFLOW_AUTHORITY=RED|reason=WORKFLOW_AUTHORITY_INPUT_INVALID")
        return 2
    print("RC6_WORKFLOW_AUTHORITY=GREEN|" + json.dumps(receipt, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

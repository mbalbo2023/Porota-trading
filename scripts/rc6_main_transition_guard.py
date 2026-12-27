"""Source-only, one-time convergence of physically validated #322 into main.

Called only by checkpoint-attestation's immutable trusted base. A pass cannot
authorize deploy, activation of a new reference, or any host action.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from pathlib import PurePosixPath
import urllib.error
import urllib.parse
import urllib.request
import zipfile

REPO = "mbalbo2023/Porota-trading"
OWNER = "mbalbo2023"
WORKSTREAM = "RC6_MAIN_BASELINE322_BRIDGE_V1"
MARKER = WORKSTREAM
BRANCH = "transition/rc6-baseline322-main-v2"
PRODUCT_REF = "deploy/rc6-pr69-isolated-20260915"
PRODUCT = "f7cdd37b0c8d73d7ad56a4572742714acb1141d3"
PRODUCT_TREE = "b71443d3fcf45095ad6e2bd3df20f7f98e80b732"
SOURCE = "1cd1b943057b2f35f17ebff7d7fb11c3e6615582"
RUN = 51943299218
RUNTIME_ARTIFACT = 17910712129
ZIP_SHA = "f1c5334eebebf3902d7003c3a32275c0b75749b204557340de94580eb7de394f"
IMAGE = "sha256:fd93135a37a5b7928654ca5d1b83f8524e42d98c31edc9538ee10b2e9070bfb3"
DOWNLOAD_SHA = "da801d7e41a8b1621619c0f9be8b0251cae3a6c872d94c3582f0c12736b3aee2"
RUNTIME_SHA = "11926d666ca77b4ff34382d36d09d7a12adec7876ba50aa94ff4b3b7252b970e"
DASHBOARD_SHA = "cb6cdf327eed22e82f77828534b7faecf307bd3a87fda13510eb222b7c0a1655"
RELEASE_ARTIFACT = 17897068364
RELEASE_DIGEST = "sha256:3f09cf0d3a299ec829197b0a358291bdc14f9265a1629fbfec78c00243d85fe7"
PREDEPLOY = 51906991239
# The control-plane overlay deliberately keeps existing main workflow bytes;
# source application modules remain exactly the physically deployed baseline.
MAIN_OVERLAP = frozenset({
    ".github/workflows/ci.yml",
    ".github/workflows/porota-deploy-v2-promote.yml",
    ".github/workflows/porota-rootless-host.yml",
    "AGENTS.md",
    "SECURITY.md",
    ".gitignore",
    # OFFHOST-only main control verifiers are supersets of the legacy product
    # modules, preserving the R251/R252 trust chain. Their control tests stay
    # exact from main as well; never overlay host/runtime modules.
    "scripts/rc6_ci_release_required_guard.py",
    "scripts/rc6_r163_artifact_byte_verifier.py",
    "tests/test_rc6_ci_release_required_guard.py",
    "tests/test_rc6_r163_artifact_byte_verifier.py",
})
POLICY_PATH = "ops/policy/porota-policy.yaml"
# Immutable reviewed workflow anchors. Every parent workflow is pinned, even
# the four overlapping versions not selected into the bridge. Job tuple:
# (bridge disposition, exact job-local secret names, OIDC write permission).
# No unknown path, job, credential channel, or changed source blob is admitted.
WORKFLOW_CATALOG = {
    'base': {
        '.github/workflows/checkpoint-attestation.yml': ('3340810d2aaf0b31213fdcc6e42d337b46415a0b', {
            'checkpoint-attestation': ('GITHUB_ONLY', (), False),
        }),
        '.github/workflows/ci.yml': ('5ab354aa139f3e92cd2ed517fa71445e65dbc0ba', {
            'infrastructure': ('OFFHOST', (), False),
            'application': ('OFFHOST', (), False),
        }),
        '.github/workflows/porota-deploy-v2-promote.yml': ('c5cae7fca7db18fb49893055c65a364b604b20a8', {
            'promote': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/porota-rootless-host.yml': ('087ffc1236f23191055bedb2b53f81e1cd5eb53e', {
            'host': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a311-history-pit-replay-offhost.yml': ('df91d7de2f792e7c88f3093f3f1e2d1069e21ac7', {
            'offhost-tests': ('OFFHOST', (), False),
            'bounded-readonly-capture': ('HOLD', ('PPI_CAPACITY_READONLY_API_KEY', 'PPI_CAPACITY_READONLY_API_SECRET', 'PPI_HISTORY_READONLY_API_KEY', 'PPI_HISTORY_READONLY_API_SECRET'), False),
        }),
        '.github/workflows/rc6-a385-ten-family-snapshot-readonly.yml': ('ffac72a1d6446e5c116dbea8fb635f4885075857', {
            'contracts': ('OFFHOST', (), False),
            'host_snapshot': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a386-schedule-canary-readonly.yml': ('199c7671980d1c9fee2dc942497f41ed548908c8', {
            'classify-github-event': ('GITHUB_ONLY', (), False),
        }),
        '.github/workflows/rc6-a408-source-cache-headers-readonly.yml': ('c920e6d72cb25ce0173c0909a55ccc4ec2fb26b2', {
            'contracts': ('OFFHOST', (), False),
            'host_headers': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a410-byma-catalog-join-readonly.yml': ('a21f7759d0ccb2cb3d5f0e22060afd705e45c4ca', {
            'contracts': ('OFFHOST', (), False),
            'host_join': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a420-primary-source-layout-readonly.yml': ('e717f67756469ab4f934ae937294fb8eb11eb790', {
            'contracts': ('OFFHOST', (), False),
            'host_metadata': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a491-retention-metadata-readonly.yml': ('d5653ee4925694d7f260a351011367b89821daae', {
            'contracts': ('OFFHOST', (), False),
            'host_metadata': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a500-retention-history-copy-only.yml': ('8298b16cb5f867265a037314378ae1fd99882661', {
            'contracts': ('OFFHOST', (), False),
            'private-history-census': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'private-history-aggregate': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'private-history-cutoff-census': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'private-history-wal-copy': ('OFFHOST', (), False),
        }),
        '.github/workflows/rc6-a536-daily-t10-receipt-readonly.yml': ('3c85c7d7847de6984a9e3d56983fb73106cca94d', {
            'offline-contract': ('OFFHOST', (), False),
            'existing-t10-receipt': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a617-ppi-origin-selector-readonly.yml': ('1991a29fd7d45f60eb064b39fff326367dcef9ae', {
            'contracts': ('OFFHOST', (), False),
            'host_provenance': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a626-financial-contract-host-readonly.yml': ('e2095253081710adb3718783f76b37537e7366f1', {
            'offhost-focused-ci': ('OFFHOST', (), False),
            'aggregate': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a627-schedule-causality-offhost.yml': ('19ebd362f559fc9cfe7c50414a5ee112d6ae3481', {
            'contracts': ('OFFHOST', (), False),
            'audit': ('GITHUB_ONLY', (), False),
        }),
        '.github/workflows/rc6-a652-catalog-eod-readonly.yml': ('f446b1cf90e99c8e2b072b41a80424bf20b95720', {
            'contracts': ('OFFHOST', (), False),
            'host_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a652-watch-budget-micro-readonly.yml': ('e06c60626da58c98f9117513b6f733ba76e001a5', {
            'no-host-contracts': ('OFFHOST', (), False),
            'one_host_micro_read': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a655-gap-gate-histogram-readonly.yml': ('7f4ec7d3f0eae9514fd2ecb247079d05d460e11d', {
            'contracts': ('OFFHOST', (), False),
            'host_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a665-cold-queue-readonly.yml': ('21806353545d792e7df266f7f0689d7cec76830b', {
            'contracts': ('OFFHOST', (), False),
            'host_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a668-nonoption-native-fivekey-readonly.yml': ('34ee018ef4f885530c7f692f46b9650b18b085b6', {
            'contracts': ('OFFHOST', (), False),
            'host_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a669-ppi-current-book-20261105.yml': ('9f05c6036ad005bccbf428c490a0652a88ac3613', {
            'contracts': ('OFFHOST', (), False),
            'sample_main_only': ('ALREADY_HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'queue_observer_main_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-a729-db-backup-inventory-readonly.yml': ('3e6b33b14a339e7547a3a7c2859e191d5b1882c3', {
            'contracts': ('OFFHOST', (), False),
            'host_inventory': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'host_archive_provenance': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'host_source_locator': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-history-fresh-offhost-evidence.yml': ('76a52826874a3b466f0e3f2f31451d351243fc19', {
            'offhost-contracts': ('OFFHOST', (), False),
            'byma-public-pilot': ('HOLD', (), False),
            'capture': ('HOLD', ('PPI_CAPACITY_READONLY_API_KEY', 'PPI_CAPACITY_READONLY_API_SECRET', 'PPI_HISTORY_READONLY_API_KEY', 'PPI_HISTORY_READONLY_API_SECRET'), False),
            'a331-host-ppi-existing-credentials': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'a338-host-ppi-atomic-book': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'a516-host-budget-metadata-only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-market-watch-readonly.yml': ('6183fc1920c6e41405fc32a88d1c341762b1ead3', {
            'contracts': ('OFFHOST', (), False),
            'watch': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-observer-online-custody-once.yml': ('a8747f48fd19a3fb3e661916826addf923649778', {
            'contracts': ('OFFHOST', (), False),
            'host_custody': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-paper-rearm.yml': ('9200430d7dcb5f46c37e01213222e526f8400ef5', {
            'intent': ('NOT_SELECTED', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-r1-docker-capacity-readonly.yml': ('c63c4b7a43735350c9eee31978b0a52ced34effd', {
            'contracts': ('OFFHOST', (), False),
            'host_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
            'current_login_readonly': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-r295-host-bootstrap-trusted.yml': ('2298d46ffe9d2f3554aee4525f24f117f4ee570c', {
            'owner_go_offhost_evidence_only': ('OFFHOST', (), False),
            'approved_root_files_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), False),
            'approved_genesis_launcher_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), False),
            'approved_genesis_custodian_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), False),
        }),
        '.github/workflows/rc6-r302-bootstrap-receipt-preflight.yml': ('aa97dc96900e6417761a6adba14ab2d27dbb4e3d', {
            'physical_files_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), False),
        }),
        '.github/workflows/rc6-r305-root-manifest-witness.yml': ('6646ba292ad366cd10a5b8333d97c80b67e5c903', {
            'independent_digest': ('GITHUB_ONLY', ('GITHUB_TOKEN',), False),
        }),
        '.github/workflows/rc6-r321-root-install-approved.yml': ('2510a67b50d3fb105620143968dfd0179538ee89', {
            'root_install_offhost_preflight': ('OFFHOST', (), False),
            'probe_files_only': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), False),
            'genesis_controller': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER', 'RC6_EXPECTED_DO_ID', 'RC6_EXPECTED_DO_REGION'), True),
        }),
        '.github/workflows/rc6-retention-private-rehearsal.yml': ('1e92cc2e2c9367b3dd8f6861e83b9294509d7716', {
            'private-rehearsal': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-schedule-watchdog.yml': ('23a395a81d080a8ceaad0d09a2597dc3242c7023', {
            'check-and-report': ('GITHUB_ONLY', (), False),
        }),
    },
    'product': {
        '.github/workflows/ci.yml': ('e2810be8a8de2c41989fab246d863e25f911b4cb', {
            'infrastructure': ('NOT_SELECTED', (), False),
            'application': ('NOT_SELECTED', (), False),
            'release-guidance': ('NOT_SELECTED', (), False),
        }),
        '.github/workflows/porota-deploy-v2-promote.yml': ('909a9fc7adf2493c34ec83aec69071592851b828', {
            'promote': ('NOT_SELECTED', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/porota-predeploy-v2.yml': ('a443a91632d707aad035ee080bd3fd56e5c928d7', {
            'artifact-gate': ('HOLD', (), False),
            'release-evidence-required': ('OFFHOST', (), False),
        }),
        '.github/workflows/porota-rootless-host.yml': ('a61b2ac454830fd744e6a098e1cc11b0215af107', {
            'host': ('NOT_SELECTED', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
        '.github/workflows/rc6-iol-offhost-testing.yml': ('47c297a14bc4ef467d7e0e94c7f6ce27c0a29a0c', {
            'offhost': ('OFFHOST', (), False),
            'market-viability': ('OFFHOST', (), False),
        }),
        '.github/workflows/rc6-paper-rearm.yml': ('9200430d7dcb5f46c37e01213222e526f8400ef5', {
            'intent': ('HOLD', ('DO_HOST', 'DO_KNOWN_HOSTS', 'DO_SSH_KEY', 'DO_USER'), False),
        }),
    },
}
# During SOURCE_BRIDGE_HOLD the canonical CI already verifies all current
# and historical control test nodes. These old diagnostic workflows must
# neither fan out automatically on every bridge PR/push nor execute their
# historical active-route assertions on a held worktree. Keep their exact
# definitions in the parent Git objects; preserve manual/schedule declarations
# and job bodies in the bridge, but make every job explicitly dormant.
# A627's historical 04-Nov-2026 metadata audit depends on the old tests and
# is also held. Canonical CI, attestation, watchdog and canary are not dormant.
BRIDGE_DORMANT_DIAGNOSTICS = frozenset({
    ".github/workflows/rc6-a311-history-pit-replay-offhost.yml",
    ".github/workflows/rc6-a385-ten-family-snapshot-readonly.yml",
    ".github/workflows/rc6-a408-source-cache-headers-readonly.yml",
    ".github/workflows/rc6-a410-byma-catalog-join-readonly.yml",
    ".github/workflows/rc6-a420-primary-source-layout-readonly.yml",
    ".github/workflows/rc6-a491-retention-metadata-readonly.yml",
    ".github/workflows/rc6-a500-retention-history-copy-only.yml",
    ".github/workflows/rc6-a536-daily-t10-receipt-readonly.yml",
    ".github/workflows/rc6-a617-ppi-origin-selector-readonly.yml",
    ".github/workflows/rc6-a626-financial-contract-host-readonly.yml",
    ".github/workflows/rc6-a627-schedule-causality-offhost.yml",
    ".github/workflows/rc6-a652-catalog-eod-readonly.yml",
    ".github/workflows/rc6-a652-watch-budget-micro-readonly.yml",
    ".github/workflows/rc6-a655-gap-gate-histogram-readonly.yml",
    ".github/workflows/rc6-a665-cold-queue-readonly.yml",
    ".github/workflows/rc6-a668-nonoption-native-fivekey-readonly.yml",
    ".github/workflows/rc6-a669-ppi-current-book-20261105.yml",
    ".github/workflows/rc6-a729-db-backup-inventory-readonly.yml",
    ".github/workflows/rc6-history-fresh-offhost-evidence.yml",
    ".github/workflows/rc6-market-watch-readonly.yml",
    ".github/workflows/rc6-observer-online-custody-once.yml",
    ".github/workflows/rc6-r1-docker-capacity-readonly.yml",
})
# Explicit survivors of automatic dispatch. Product-only workflows retain
# their exact old non-main event selectors; no bridge job gains a trigger.
BRIDGE_AUTO_CONTROL_EVENTS = {
    ".github/workflows/checkpoint-attestation.yml": frozenset({"pull_request"}),
    ".github/workflows/ci.yml": frozenset({"pull_request", "push", "workflow_dispatch"}),
    ".github/workflows/rc6-a386-schedule-canary-readonly.yml":
        frozenset({"pull_request", "push", "workflow_dispatch", "schedule"}),
    ".github/workflows/rc6-schedule-watchdog.yml":
        frozenset({"pull_request", "push", "workflow_dispatch", "schedule"}),
}
BRIDGE_LEGACY_AUTO_EVENTS = {
    ".github/workflows/porota-predeploy-v2.yml":
        b"  pull_request:\n    branches: [deploy/rc6-pr69-isolated-20260915]\n"
        b"    types: [opened, synchronize, reopened, ready_for_review]\n",
    ".github/workflows/rc6-iol-offhost-testing.yml":
        b"  push:\n"
        b"    branches: [qa-rc6-iol-migration-20261126, fix/rc6-iol-primary-wiring-20261126]\n",
}
SHA = re.compile(r"[a-f0-9]{40}\Z")
PATH = re.compile(r"[A-Za-z0-9_./@ -]{1,500}\Z")


class GuardError(ValueError):
    pass


def require(condition, reason):
    if not condition:
        raise GuardError("RC6_MAIN_BRIDGE_" + reason)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def validate_runtime_run(run):
    require(run.get("id") == RUN and run.get("run_number") == 322
            and run.get("run_attempt") == 1 and run.get("workflow_id") == 367852515
            and run.get("name") == "Porota Deploy V2 Promote"
            and run.get("event") == "workflow_dispatch"
            and run.get("head_sha") == PRODUCT and run.get("head_branch") == PRODUCT_REF
            and run.get("status") == "completed" and run.get("conclusion") == "success",
            "PHYSICAL_RUN_IDENTITY")


def validate_artifact_metadata(artifact):
    require(artifact.get("id") == RUNTIME_ARTIFACT
            and artifact.get("name") == f"porota-runtime-{RUN}-1"
            and artifact.get("expired") is False
            and artifact.get("size_in_bytes") == 803036
            and artifact.get("digest") == "sha256:" + ZIP_SHA,
            "PHYSICAL_ARTIFACT_METADATA")
    run = artifact.get("workflow_run") or {}
    require(run.get("id") == RUN and run.get("head_sha") == PRODUCT
            and run.get("head_branch") == PRODUCT_REF
            and run.get("repository_id") == 1338680554
            and run.get("head_repository_id") == 1338680554, "PHYSICAL_ARTIFACT_RUN")


def validate_physical_zip(raw):
    require(len(raw) == 803036 and sha256(raw) == ZIP_SHA, "PHYSICAL_ZIP_DIGEST")
    # ZIP digest is checked before any parse; per-entry byte limits also make
    # the source custody independent of a ZIP member's claimed size.
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        docs = {}
        for name, digest in (("download.json", DOWNLOAD_SHA), ("runtime.json", RUNTIME_SHA),
                             ("dashboard-playwright.json", DASHBOARD_SHA)):
            require(archive.namelist().count(name) == 1, "PHYSICAL_RECEIPT_COUNT")
            info = archive.getinfo(name)
            require(info.file_size <= 2 * 1024 * 1024, "PHYSICAL_RECEIPT_SIZE")
            contents = archive.read(info)
            require(sha256(contents) == digest, "PHYSICAL_RECEIPT_DIGEST")
            docs[name] = json.loads(contents)
    d, r, b = (docs[k] for k in ("download.json", "runtime.json", "dashboard-playwright.json"))
    for obj in (d, r, b):
        require(obj.get("source_sha") == SOURCE and obj.get("source_tree") == PRODUCT_TREE
                and obj.get("image_id") == IMAGE, "PHYSICAL_SOURCE_MISMATCH")
    require(d.get("schema") == "porota.release.download.v1"
            and d.get("deployment_sha") == PRODUCT
            and d.get("run_id") == PREDEPLOY and d.get("run_attempt") == 1
            and d.get("artifact_id") == RELEASE_ARTIFACT
            and d.get("artifact_digest") == RELEASE_DIGEST, "PHYSICAL_DOWNLOAD")
    require(r.get("schema") == "porota.rootless.deploy.v1"
            and r.get("deployment_sha") == PRODUCT
            and r.get("download_receipt_sha256") == DOWNLOAD_SHA
            and r.get("attempt") == f"{RUN}-1"
            and r.get("state") == "VALIDADO_RUNTIME" and r.get("phase") == "COMPLETE"
            and r.get("operating_mode") == "PRODUCTION_PAPER"
            and r.get("execution_mode") == "SIMULATION"
            and r.get("market_provider") == "IOL_REST"
            and type(r.get("real_orders_sent")) is int and r["real_orders_sent"] == 0
            and r.get("ppi_watch_touched") is False and r.get("boca_touched") is False
            and r.get("shadow_isolated") is True, "PHYSICAL_RUNTIME")
    validate_integral_runtime(r)
    require(b.get("schema") == "porota.dashboard.playwright.v1"
            and b.get("attempt") == f"{RUN}-1" and b.get("state") == "VERIFICADO"
            and b.get("read_only") is True
            and type(b.get("real_orders_sent")) is int and b["real_orders_sent"] == 0
            and b.get("javascript_error_count") == 0, "PHYSICAL_DASHBOARD")



def validate_integral_runtime(r):
    require(r.get("market_provider") == "IOL_REST", "PHYSICAL_MARKET_PROVIDER")
    integral = (r.get("deployment_phases") or {}).get("integral_audit") or {}
    checks = integral.get("checks") or {}
    required_checks = {"critical_scheduler_bindings", "dashboard_playwright", "installed_inventory",
                       "isolated_replay", "physical_and_initial_health", "release_evidence"}
    require(integral.get("state") == "VALIDADO_RUNTIME"
            and integral.get("scope") == "DEPLOY_V2_POSTFLIGHT"
            and set(checks) == required_checks
            and all(checks[key] is True for key in required_checks), "PHYSICAL_INTEGRAL_AUDIT")

def tree_entries(value, expected_sha):
    require(value.get("sha") == expected_sha and value.get("truncated") is False
            and isinstance(value.get("tree"), list) and len(value["tree"]) <= 10000,
            "TREE_RESPONSE")
    result = {}
    seen = set()
    for item in value["tree"]:
        path = item.get("path")
        kind = item.get("type")
        require(isinstance(path, str) and PATH.fullmatch(path) is not None
                and str(PurePosixPath(path)) == path and not path.startswith("/")
                and ".." not in path.split("/") and path not in seen, "TREE_PATH")
        seen.add(path)
        mode, sha = item.get("mode"), item.get("sha")
        require(isinstance(sha, str) and SHA.fullmatch(sha) is not None, "TREE_OBJECT")
        if kind == "tree":
            require(mode == "040000", "TREE_MODE")
            continue
        require(kind == "blob" and mode in {"100644", "100755", "120000"}, "TREE_MODE")
        result[path] = (mode, sha)
    return result


def git_blob_sha(raw):
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


def authenticated_blob(fetch_json, sha):
    value = fetch_json("/git/blobs/" + sha)
    require(value.get("sha") == sha and value.get("encoding") == "base64"
            and type(value.get("size")) is int and 0 < value["size"] < 1024 * 1024
            and isinstance(value.get("content"), str), "SOURCE_BLOB_METADATA")
    try:
        raw = base64.b64decode(value["content"].replace("\n", ""), validate=True)
    except (ValueError, TypeError):
        raise GuardError("RC6_MAIN_BRIDGE_SOURCE_BLOB_ENCODING") from None
    require(len(raw) == value["size"] and git_blob_sha(raw) == sha, "SOURCE_BLOB_DIGEST")
    return raw


def hold_policy(raw):
    anchor = b"\ndeployment:\n"
    require(raw.count(anchor) == 1 and b"release_authority_state:" not in raw
            and b"canonical_release_ref:" not in raw, "SOURCE_POLICY_SHAPE")
    return raw.replace(anchor, anchor + b"  release_authority_state: SOURCE_BRIDGE_HOLD\n"
                       b"  canonical_release_ref: null\n", 1)


def workflow_regions(raw):
    """Narrow byte-level parser for the pinned simple .github/workflows layout."""
    require(isinstance(raw, bytes) and raw.endswith(b"\n") and b"\r" not in raw,
            "WORKFLOW_BYTES")
    sections = list(re.finditer(rb"(?m)^jobs:[ \t]*(?:#[^\n]*)?\n", raw))
    require(len(sections) == 1, "WORKFLOW_JOBS_SECTION")
    start = sections[0].end()
    following = re.search(rb"(?m)^[^ \t#\n][^:\n]*:", raw[start:])
    end = start + following.start() if following else len(raw)
    heads = list(re.finditer(rb"(?m)^  ([A-Za-z0-9_-]+):[ \t]*(?:#[^\n]*)?\n",
                            raw[start:end]))
    require(bool(heads), "WORKFLOW_JOB_TOPOLOGY")
    regions = {}
    for index, match in enumerate(heads):
        job = match.group(1).decode("ascii")
        require(job not in regions, "WORKFLOW_JOB_TOPOLOGY")
        begin = start + match.start()
        finish = start + heads[index + 1].start() if index + 1 < len(heads) else end
        regions[job] = (begin, finish)
    return regions


def credential_scope(raw):
    # Every pinned source blob already fixes all syntax, including reusable
    # actions and scripts. These extra fail-closed checks make secret channel
    # drift or a mistaken catalog disposition visible independently of SHA.
    direct = set(re.findall(rb"\bsecrets\.([A-Za-z0-9_]+)\b", raw))
    for expression in re.findall(rb"\$\{\{(.*?)\}\}", raw, flags=re.S):
        remaining = re.sub(rb"\bsecrets\.[A-Za-z0-9_]+\b", b"", expression)
        require(re.search(rb"\bsecrets\b", remaining, re.I) is None,
                "WORKFLOW_DYNAMIC_CREDENTIAL")
    require(re.search(rb"(?m)^\s*secrets:\s*inherit(?:\s|$)", raw) is None,
            "WORKFLOW_DYNAMIC_CREDENTIAL")
    id_token = re.search(rb"(?m)^\s*id-token:\s*write(?:[ \t]*(?:#[^\n]*)?)$", raw) is not None
    return tuple(sorted(x.decode("ascii") for x in direct)), id_token


def validate_workflow(raw, jobs, path=None):
    regions = workflow_regions(raw)
    require(tuple(regions) == tuple(jobs), "WORKFLOW_JOB_TOPOLOGY")
    global_bytes = raw[:next(iter(regions.values()))[0]] + raw[list(regions.values())[-1][1]:]
    require(credential_scope(global_bytes) == ((), False), "WORKFLOW_GLOBAL_CREDENTIAL")
    for job, (begin, end) in regions.items():
        disposition, credentials, id_token = jobs[job]
        require(disposition in {"HOLD", "ALREADY_HOLD", "OFFHOST", "GITHUB_ONLY", "NOT_SELECTED"},
                "WORKFLOW_DISPOSITION")
        actual = credential_scope(raw[begin:end])
        expected = (credentials, id_token)
        # R295's reviewed YAML anchor expands two additional SSH credential
        # references into this HOLD job. Its raw scope is independently
        # pinned and the effective scope above is the reviewed full tuple.
        if (path == ".github/workflows/rc6-r295-host-bootstrap-trusted.yml"
                and job == "approved_genesis_custodian_only"):
            require(disposition == "HOLD" and b"env: *genesis_publication_credentials" in raw[begin:end],
                    "WORKFLOW_CREDENTIAL_ALIAS")
            expected = (("DO_HOST", "DO_KNOWN_HOSTS", "RC6_EXPECTED_DO_ID", "RC6_EXPECTED_DO_REGION"), False)
        require(actual == expected, "WORKFLOW_CREDENTIAL_SCOPE")
        if disposition in {"OFFHOST", "GITHUB_ONLY"}:
            require(not id_token and (not credentials or
                    (disposition == "GITHUB_ONLY" and credentials == ("GITHUB_TOKEN",))),
                    "WORKFLOW_ACTIVE_CREDENTIAL")
            require(re.search(rb"(?m)^    (?:environment|uses):", raw[begin:end]) is None,
                    "WORKFLOW_ACTIVE_UNREVIEWED_CHANNEL")
    return regions


def hold_workflow(raw, job):
    regions = workflow_regions(raw)
    require(job in regions, "WORKFLOW_UNKNOWN_JOB")
    start, end = regions[job]
    region = raw[start:end]
    matches = list(re.finditer(rb"(?m)^    if:[^\n]*\n", region))
    require(len(matches) <= 1, "SOURCE_WORKFLOW_SHAPE")
    if matches:
        match = matches[0]
        # Preserve an already-literal false exactly. Replace a folded/block
        # scalar or a plain/single-line expression, never nested step guards.
        if match.group() == b"    if: false\n":
            return raw
        tail = match.end()
        scalar = match.group().split(b":", 1)[1].strip()
        if re.fullmatch(rb"[>|][+-]?(?:[ \t]+#[^\n]*)?", scalar):
            while region[tail:tail + 6] == b"      ":
                newline = region.find(b"\n", tail)
                require(newline >= 0, "SOURCE_WORKFLOW_SHAPE")
                tail = newline + 1
        else:
            require(not region[tail:tail + 6] == b"      ", "SOURCE_WORKFLOW_SHAPE")
        region = region[:match.start()] + b"    if: false\n" + region[tail:]
    else:
        # No job-level condition: insert directly below its exact heading.
        index = region.index(b"\n") + 1
        region = region[:index] + b"    if: false\n" + region[index:]
    return raw[:start] + region + raw[end:]


def literal_job_hold(raw, job):
    start, end = workflow_regions(raw)[job]
    return re.findall(rb"(?m)^    if:[^\n]*\n", raw[start:end]) == [b"    if: false\n"]


WATCHDOG = ".github/workflows/rc6-schedule-watchdog.yml"
WATCHDOG_NOTIFY = (b"      NOTIFY_REQUESTED: ${{ github.event_name == 'schedule' || "
                   b"(github.event_name == 'workflow_dispatch' && inputs.notification_mode == 'notify') }}\n")


def github_only_watchdog(raw):
    permission = b"  issues: write\n"
    require(raw.count(permission) == 1 and raw.count(WATCHDOG_NOTIFY) == 1,
            "WATCHDOG_PERMISSION_SHAPE")
    return raw.replace(permission, b"  issues: read\n", 1).replace(
        WATCHDOG_NOTIFY, b"      NOTIFY_REQUESTED: 'false'\n", 1)


def workflow_event_regions(raw):
    """Exact top-level event map parser for reviewed, pinned workflow bytes."""
    on = list(re.finditer(rb"(?m)^on:[ \t]*(?:#[^\n]*)?\n", raw))
    require(len(on) == 1, "WORKFLOW_EVENTS_SECTION")
    start = on[0].end()
    following = re.search(rb"(?m)^[^ \t#\n][^:\n]*:", raw[start:])
    end = start + following.start() if following else len(raw)
    heads = list(re.finditer(rb"(?m)^  ([A-Za-z0-9_-]+):[ \t]*(?:#[^\n]*)?\n", raw[start:end]))
    require(bool(heads), "WORKFLOW_EVENT_TOPOLOGY")
    regions = {}
    for index, match in enumerate(heads):
        name = match.group(1).decode("ascii")
        require(name not in regions, "WORKFLOW_EVENT_TOPOLOGY")
        begin = start + match.start()
        finish = start + heads[index + 1].start() if index + 1 < len(heads) else end
        # Keep separators outside the removed event; all body lines are nested.
        body = raw[start + match.end():finish]
        for line in body.splitlines():
            require(not line.strip() or line.lstrip().startswith(b"#")
                    or line.startswith(b"    "), "WORKFLOW_EVENT_TOPOLOGY")
        trim = len(body) - len(body.rstrip(b"\n"))
        # A final newline belongs to the event's last content line.
        finish -= max(0, trim - 1)
        regions[name] = (begin, finish)
    prefix = raw[start:start + heads[0].start()]
    require(all(not line.strip() or line.lstrip().startswith(b"#")
                for line in prefix.splitlines()), "WORKFLOW_EVENT_TOPOLOGY")
    return regions


def suppress_diagnostic_auto_events(raw):
    """Remove only auto PR/push trigger declarations, never add an event."""
    regions = workflow_event_regions(raw)
    auto = {"pull_request", "push"} & regions.keys()
    require(bool(auto) and "workflow_dispatch" in regions
            and set(regions) <= {"pull_request", "push", "workflow_dispatch", "schedule"},
            "WORKFLOW_DIAGNOSTIC_EVENTS")
    remaining = set(regions) - auto
    for begin, end in sorted((regions[name] for name in auto), reverse=True):
        raw = raw[:begin] + raw[end:]
    require(set(workflow_event_regions(raw)) == remaining, "WORKFLOW_AUTO_FANOUT")
    return raw


def validate_bridge_event_authority(path, raw):
    """No unclassified automatic dispatch path may sneak into the bridge."""
    events = workflow_event_regions(raw)
    if path in BRIDGE_DORMANT_DIAGNOSTICS:
        require("workflow_dispatch" in events and set(events) <= {"workflow_dispatch", "schedule"},
                "WORKFLOW_AUTO_FANOUT")
    elif path in BRIDGE_AUTO_CONTROL_EVENTS:
        require(set(events) == BRIDGE_AUTO_CONTROL_EVENTS[path], "WORKFLOW_AUTO_CONTROL_EVENTS")
    elif path in BRIDGE_LEGACY_AUTO_EVENTS:
        require(len(events) == 1, "WORKFLOW_LEGACY_EVENT_SCOPE")
        begin, end = next(iter(events.values()))
        require(raw[begin:end] == BRIDGE_LEGACY_AUTO_EVENTS[path], "WORKFLOW_LEGACY_EVENT_SCOPE")
    else:
        require(set(events) == {"workflow_dispatch"}, "WORKFLOW_UNCLASSIFIED_AUTO_EVENT")


def workflow_job_is_held(path, disposition):
    return path in BRIDGE_DORMANT_DIAGNOSTICS or disposition in {"HOLD", "ALREADY_HOLD"}


def workflow_inventory(tree):
    return {path for path in tree if path.startswith(".github/workflows/")}


def bridge_transformed_blobs(base, product, read_blob):
    """Pin both inventories and all job topology, HOLD or retain explicitly."""
    trees = {"base": base, "product": product}
    changes = {}
    selected = set()
    dormant = set()
    for source, tree in trees.items():
        catalog = WORKFLOW_CATALOG[source]
        require(workflow_inventory(tree) == set(catalog), "WORKFLOW_INVENTORY")
        for path, (pin, jobs) in catalog.items():
            require(tree[path] == ("100644", pin), "WORKFLOW_SOURCE_PIN")
            raw = read_blob(pin)
            require(git_blob_sha(raw) == pin, "SOURCE_BLOB_DIGEST")
            validate_workflow(raw, jobs, path)
            chosen_source = "base" if path in MAIN_OVERLAP or path not in product else "product"
            if chosen_source != source:
                require(all(v[0] == "NOT_SELECTED" for v in jobs.values()), "WORKFLOW_DISPOSITION")
                continue
            require(path not in selected and all(v[0] != "NOT_SELECTED" for v in jobs.values()),
                    "WORKFLOW_DISPOSITION")
            selected.add(path)
            transformed = raw
            if path in BRIDGE_DORMANT_DIAGNOSTICS:
                require(source == "base", "WORKFLOW_DORMANT_SOURCE")
                transformed = suppress_diagnostic_auto_events(transformed)
                dormant.add(path)
            for job, (disposition, _, _) in jobs.items():
                if disposition == "ALREADY_HOLD":
                    require(literal_job_hold(transformed, job), "WORKFLOW_MISSING_HOLD")
                elif workflow_job_is_held(path, disposition):
                    transformed = hold_workflow(transformed, job)
                if workflow_job_is_held(path, disposition):
                    require(literal_job_hold(transformed, job), "WORKFLOW_MISSING_HOLD")
            if path == WATCHDOG:
                transformed = github_only_watchdog(transformed)
            validate_workflow(transformed, jobs, path)
            validate_bridge_event_authority(path, transformed)
            if transformed != raw:
                changes[path] = transformed
    require(selected == workflow_inventory(base) | workflow_inventory(product), "WORKFLOW_INVENTORY")
    require(dormant == BRIDGE_DORMANT_DIAGNOSTICS, "WORKFLOW_DORMANT_INVENTORY")
    require(POLICY_PATH in product and product[POLICY_PATH][0] == "100644", "SOURCE_POLICY_MISSING")
    raw = read_blob(product[POLICY_PATH][1])
    require(git_blob_sha(raw) == product[POLICY_PATH][1], "SOURCE_BLOB_DIGEST")
    changes[POLICY_PATH] = hold_policy(raw)
    return changes


def expected_entries(base, product, read_blob):
    # Once source application has reached main, this authorization is spent;
    # never activate on a later base (including a later draft or rerun).
    require("entrypoint.py" not in base and "requirements.txt" not in base, "ALREADY_CONSUMED")
    require(all(path in product for path in ("entrypoint.py", "requirements.txt", "be_paper_engine.py")),
            "PRODUCT_INCOMPLETE")
    require(MAIN_OVERLAP <= base.keys() & product.keys(), "OVERLAY_MISSING")
    result = dict(base)
    result.update(product)
    result.update({p: base[p] for p in MAIN_OVERLAP})
    result.update({p: ("100644", git_blob_sha(raw))
                   for p, raw in bridge_transformed_blobs(base, product, read_blob).items()})
    return result


def transition_diff(base, head):
    # Include exact old and new mode+Git object SHA for every changed path.
    # Canonical no-renames diff; avoids paginated GitHub PR file list limits.
    records = [[p, base.get(p), head.get(p)] for p in sorted(base.keys() | head.keys())
               if base.get(p) != head.get(p)]
    require(300 < len(records) <= 3000, "DIFF_COUNT")
    return len(records), sha256(json.dumps(records, ensure_ascii=True,
                                          separators=(",", ":")).encode())


def validate_source(event, fetch_json, field):
    pr = event["pull_request"]
    require(pr.get("base", {}).get("ref") == "main"
            and pr.get("head", {}).get("ref") == BRANCH
            and pr.get("base", {}).get("repo", {}).get("full_name") == REPO
            and pr.get("head", {}).get("repo", {}).get("full_name") == REPO
            and pr.get("state") == "open", "PR_IDENTITY")
    body = pr.get("body") or ""
    require(field(body, "Workstream ID") == WORKSTREAM
            and field(body, "Work branch") == BRANCH
            and field(body, "Scope paths") == MARKER, "PR_SCOPE")
    base_sha, head_sha = pr["base"].get("sha"), pr["head"].get("sha")
    for sha in (base_sha, head_sha):
        require(isinstance(sha, str) and SHA.fullmatch(sha), "COMMIT_SHA")
    require(field(body, "Base SHA") == base_sha
            and field(body, "Bridge head SHA") == head_sha, "DECLARATION_SHA")
    trees = []
    for sha in (base_sha, PRODUCT, head_sha):
        commit = fetch_json("/git/commits/" + sha)
        require(commit.get("sha") == sha, "COMMIT_IDENTITY")
        tree = commit.get("tree", {}).get("sha")
        require(isinstance(tree, str) and SHA.fullmatch(tree), "COMMIT_TREE")
        if sha == PRODUCT:
            require(tree == PRODUCT_TREE, "PRODUCT_TREE")
        if sha == head_sha:
            require([p.get("sha") for p in commit.get("parents", [])]
                    == [base_sha, PRODUCT], "PARENTS")
            require(field(body, "Bridge tree SHA") == tree, "DECLARATION_TREE")
        trees.append(tree_entries(fetch_json("/git/trees/" + tree + "?recursive=1"), tree))
    base, product, head = trees
    require(head == expected_entries(base, product, lambda sha: authenticated_blob(fetch_json, sha)),
            "PRODUCT_OR_CONTROL_OVERLAY_MISMATCH")
    count, digest = transition_diff(base, head)
    require(field(body, "Bridge change count") == str(count)
            and field(body, "Bridge change SHA256") == digest
            and field(body, "Physical artifact SHA256") == ZIP_SHA, "DECLARATION_DIFF")
    return count, digest


def verify_current_refs(event, current, fetch_json):
    pr = event["pull_request"]
    require(current.get("state") == "open" and current.get("body") == pr.get("body")
            and current.get("draft") is pr.get("draft")
            and all(current.get(side, {}).get("sha") == pr[side]["sha"]
                    and current.get(side, {}).get("ref") == pr[side]["ref"] for side in ("base", "head")),
            "CURRENT_PR_MOVED")
    for ref, expected in (("main", pr["base"]["sha"]), (PRODUCT_REF, PRODUCT)):
        value = fetch_json("/git/ref/heads/" + ref)
        require(value.get("ref") == "refs/heads/" + ref
                and value.get("object", {}).get("type") == "commit"
                and value.get("object", {}).get("sha") == expected, "CURRENT_REF_MOVED")


def validate_owner(event, receipt, comments, field):
    body = receipt.get("body") or ""
    pr = event["pull_request"].get("body") or ""
    require(receipt.get("html_url") == field(pr, "Owner declaration URL")
            and receipt.get("issue_url", "").rsplit("/", 1)[-1] == "980"
            and receipt.get("user", {}).get("login") == OWNER
            and type(receipt.get("id")) is int
            and field(body, "Ownership status") == "ACTIVE"
            and "WRITE_OWNER" in body, "OWNER_IDENTITY")
    for name in ("Workstream ID", "Work branch", "Base SHA", "Scope paths",
                 "Bridge head SHA", "Bridge tree SHA", "Bridge change count",
                 "Bridge change SHA256", "Physical artifact SHA256"):
        require(field(body, name) == field(pr, name), "OWNER_BINDING")
    found = False
    decisions = {}
    for comment in comments:
        require(isinstance(comment, dict) and type(comment.get("id")) is int, "LEDGER_ENTRY")
        if comment.get("id") == receipt.get("id"):
            keys = ("id", "node_id", "html_url", "issue_url", "body", "created_at",
                    "updated_at", "author_association")
            found = all(comment.get(k) == receipt.get(k) for k in keys) and (
                comment.get("user", {}).get("id") == receipt.get("user", {}).get("id")
                and comment.get("user", {}).get("login") == OWNER)
        if comment.get("user", {}).get("login") != OWNER:
            continue
        text = comment.get("body") or ""
        if not (re.search(r"^Workstream ID:", text, re.M) and re.search(r"^Ownership status:", text, re.M)):
            continue
        stream, status = field(text, "Workstream ID"), field(text, "Ownership status")
        require(status in {"ACTIVE", "RELEASED", "SUPERSEDED"}, "LEDGER_STATUS")
        require(stream != WORKSTREAM or comment["id"] <= receipt["id"], "OWNER_LATER_DECISION")
        if stream not in decisions or comment["id"] > decisions[stream]["id"]:
            decisions[stream] = comment
    require(found, "OWNER_NOT_IN_LEDGER")
    # This is global-exclusive metadata custody, stronger than per-path lease:
    # no other write lease may be active during this one-time broad bridge.
    require(not any(stream != WORKSTREAM and field(c.get("body") or "", "Ownership status") == "ACTIVE"
                    for stream, c in decisions.items()), "OTHER_ACTIVE_LEASE")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def download_physical_zip(token):
    # Never forward the credential to a CDN redirect.
    url = f"https://api.github.com/repos/{REPO}/actions/artifacts/{RUNTIME_ARTIFACT}/zip"
    request = urllib.request.Request(url, headers={"Authorization": "Bearer " + token,
                                                   "Accept": "application/vnd.github+json",
                                                   "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=15) as response:
            raw = response.read(803037)
    except urllib.error.HTTPError as error:
        require(error.code == 302, "PHYSICAL_ZIP_HTTP")
        target = error.headers.get("Location")
        parsed = urllib.parse.urlparse(target or "")
        require(parsed.scheme == "https" and parsed.hostname and parsed.username is None
                and parsed.password is None and not parsed.fragment
                and parsed.port in (None, 443), "PHYSICAL_ZIP_REDIRECT")
        try:
            with urllib.request.build_opener(NoRedirect).open(target, timeout=15) as response:
                raw = response.read(803037)
        except (urllib.error.URLError, OSError, ValueError):
            raise GuardError("RC6_MAIN_BRIDGE_PHYSICAL_ZIP_DOWNLOAD") from None
    return raw

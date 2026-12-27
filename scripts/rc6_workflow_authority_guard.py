"""Static, local workflow authority checks (not remote/runtime authorization).

The existing retirement manifest is the exact source-tree inventory.  The
deployment policy alone selects the configured release ref.  An application
bridge in SOURCE_BRIDGE_HOLD cannot produce/promote a release or write the host.
A pass cannot establish remote workflow exclusivity, branch protection, GO,
artifact integrity or runtime health; those independent checks still apply.
"""
from __future__ import annotations

import argparse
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
COMPACT_RETAINED_PINS_SHA256 = "a2b6aa11e3b937cff09e50e2105dbf5cd8283aa408269d7df6d66a6d37e1c320"
COMPACT_JOBS = {
    "CHECKPOINT_ATTESTATION": {"checkpoint-attestation"},
    "CI_OFFHOST": {"infrastructure", "product-source", "control-source", "application"},
    "EXACT_PREDEPLOY": {"artifact-gate", "release-evidence-required"},
    "PROMOTE": {"promote"},
    "HOST_MAINTENANCE": {"host"},
    "PAPER_REARM": {"intent"},
    "SCHEDULER_CANARY": {"classify-github-event"},
}
COMPACT_HOST_STEPS = HOST_STEPS | {
    ("HOST_MAINTENANCE", "host", "Resolve uncertain stop by resuming the exact existing CIDs"),
}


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
        return (any(k.upper() in HOST_KEYS for k in value)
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
            require("environment" not in job and job.get("runs-on") in {"ubuntu-latest", "ubuntu-24.04"},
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
            require(scope not in seen and set(env) >= HOST_KEYS, "HOST_STEP_SCOPE_INVALID")
            for key in HOST_KEYS:
                require(env[key] == "${{ secrets." + key + " }}", "HOST_STEP_SCOPE_INVALID")
            _reject_unscoped({k: v for k, v in step.items() if k != "env"})
            _reject_unscoped({k: v for k, v in env.items() if k not in HOST_KEYS})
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
        require(set(events) == {"pull_request"} and events["pull_request"].get("branches") == [PRODUCT]
                and jobs["artifact-gate"].get("if") is False, "SOURCE_HOLD_RELEASE_DENIED")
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
    elif role == "SCHEDULER_CANARY":
        require(set(events) == {"schedule", "workflow_dispatch"}
                and events["schedule"] == [{"cron": "23,53 13-21 * * 1-5"}], "CANARY_EVENT_INVALID")
        require(doc.get("concurrency") == {"group": "rc6-a386-schedule-canary-${{ github.ref }}",
                                            "cancel-in-progress": False}, "CANARY_CONCURRENCY_INVALID")
    _inspect_jobs(role, doc, compact=True)


def _compact_verify(root, manifest, stage, ref, actual, catalog):
    require(stage == "SOURCE_BRIDGE_HOLD" and ref is None, "COMPACT_ACTIVATION_NOT_ADMITTED")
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
    require(actual == set(catalog), "CATALOG_EXACT_MISMATCH")
    pins = metadata["retained_sha256"]
    require(set(pins) == set(catalog) and _digest_rows(pins) == COMPACT_RETAINED_PINS_SHA256,
            "RETAINED_PIN_SET_INVALID")
    for name, role in catalog.items():
        path = root / WORKFLOWS / name
        _compact_role(role, _yaml(path))
        require(hashlib.sha256(path.read_bytes()).hexdigest() == pins[name], "RETAINED_BYTES_DRIFT")
    return {"scope":"SOURCE_ONLY", "stage":stage,"configured_ref":None,
            "catalog_size":len(actual),"retired_count":len(rows),"compacted":29,
            "physical_monitor":"NO_VERIFICADO","remote_exclusivity":"NO_VERIFICADO",
            "runtime":"NO_VERIFICADO","automatic_go":False}


def verify(root=ROOT):
    root = Path(root)
    policy = _yaml(root / "ops/policy/porota-policy.yaml")
    deployment = policy["deployment"]
    stage = deployment["release_authority_state"]
    require(stage in REF_BY_STAGE and "canonical_release_ref" in deployment
            and deployment["canonical_release_ref"] == REF_BY_STAGE[stage], "STAGE_REF_INVALID")
    ref = REF_BY_STAGE[stage]
    manifest = json.loads((root / "ops/policy/retired-workflows.json").read_text(),
                          object_pairs_hook=_json_map)
    require(manifest["schema"] == "porota.retired-workflows.v1", "CATALOG_SCHEMA_INVALID")
    catalog = manifest["workflow_catalog"]
    compact = "post_bridge_compaction" in manifest
    if compact:
        require(catalog == COMPACT_CATALOG, "CATALOG_INVALID")
    else:
        require(isinstance(catalog, dict) and set(catalog.values()) == set(ROLE_JOBS)
                and len(catalog) == len(ROLE_JOBS) and all(FILENAME.fullmatch(k) for k in catalog),
                "CATALOG_INVALID")
    require(set(manifest["operating_workflows"]) == {k for k, v in catalog.items() if v in OPERATING}
            and len(manifest["operating_workflows"]) == len(OPERATING), "OPERATING_CATALOG_MISMATCH")
    require(deployment["canonical_predeploy_workflow"] == f"{WORKFLOWS}/" +
            next(k for k,v in catalog.items() if v == "EXACT_PREDEPLOY")
            and deployment["canonical_deploy_workflow"] == f"{WORKFLOWS}/" +
            next(k for k,v in catalog.items() if v == "PROMOTE"), "RELEASE_CATALOG_MISMATCH")
    directory = root / WORKFLOWS
    require(directory.is_dir() and not directory.is_symlink(), "WORKFLOW_FILE_INVALID")
    actual = {p.name for p in directory.iterdir() if p.suffix.lower() in {".yml", ".yaml"}}
    retired = [item["path"] for item in manifest["retired"]]
    require(len(set(retired)) == len(retired), "RETIREMENT_DUPLICATE")
    require(not ({f"{WORKFLOWS}/{name}" for name in actual} & set(retired)), "RETIRED_REINTRODUCED")
    if compact:
        return _compact_verify(root, manifest, stage, ref, actual, catalog)
    require(actual == set(catalog), "CATALOG_EXACT_MISMATCH")
    for name, role in catalog.items():
        _check_role(role, _yaml(directory / name), stage, ref)
    return {"scope": "SOURCE_ONLY", "stage": stage, "configured_ref": ref,
            "catalog_size": len(actual), "retired_count": len(retired),
            "remote_exclusivity": "NO_VERIFICADO", "runtime": "NO_VERIFICADO",
            "automatic_go": False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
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

"""Fail-closed classification and test proof for main's repository CI.

The main control-plane tree is not the RC6 product package. Passing its own
tests must not be reported as a product test, build, runtime, or READY result.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


class ScopeError(ValueError):
    pass


_CONTROL_DEPENDENCIES = (
    "pytest==9.1.1",
    "PyYAML==6.0.3",
    "cryptography==50.0.2",
)


def validate_control_deps(root: Path) -> int:
    """Enforce the exact preexisting CI pins before enabling pip caching."""
    lock = Path(root) / ".github/requirements-control-ci.txt"
    if not lock.is_file():
        raise ScopeError("CI_CONTROL_DEPS_MISSING")
    if lock.is_symlink():
        raise ScopeError("CI_CONTROL_DEPS_MISMATCH")
    try:
        if lock.stat().st_size > 512 or lock.read_text(encoding="utf-8") != (
                "\n".join(_CONTROL_DEPENDENCIES) + "\n"):
            raise ScopeError("CI_CONTROL_DEPS_MISMATCH")
    except (OSError, UnicodeError):
        raise ScopeError("CI_CONTROL_DEPS_MISMATCH") from None
    return len(_CONTROL_DEPENDENCIES)


_REPOSITORY = "mbalbo2023/Porota-trading"
_SHA40 = re.compile(r"[0-9a-fA-F]{40}\Z")
_DIFF_SIZE_MAX = 65536


def _valid_sha(value: object) -> bool:
    return (isinstance(value, str) and _SHA40.fullmatch(value) is not None
            and value != "0" * 40)


def _git_name_status(root: Path, before: str, after: str) -> list[tuple[str, str]] | None:
    """Read authenticated git objects as bounded NUL records, never PR file lists."""
    try:
        for sha in (before, after):
            kind = subprocess.run(
                ["git", "cat-file", "-t", sha], cwd=root, timeout=10,
                check=True, capture_output=True, text=True,
            )
            if kind.stdout.strip() != "commit":
                return None
        result = subprocess.run(
            ["git", "diff", "--no-ext-diff", "--no-textconv",
             "--name-status", "-z", "--find-renames", before, after, "--"],
            cwd=root, timeout=10, check=True, capture_output=True,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
            FileNotFoundError, OSError):
        return None
    if len(result.stdout) > _DIFF_SIZE_MAX or not result.stdout.endswith(b"\0"):
        return None
    tokens = result.stdout[:-1].split(b"\0")
    if len(tokens) % 2 or len(tokens) > 1024:
        return None
    changes = []
    try:
        for i in range(0, len(tokens), 2):
            status, path = tokens[i].decode("ascii"), tokens[i + 1].decode("ascii")
            # Rename/copy output has an extra path; it can never grant a fast path.
            if status != "M":
                return None
            changes.append((status, path))
    except UnicodeDecodeError:
        return None
    return changes


def classify_event_diff(
        root: Path, event: dict, *, event_name: str, repository: str,
        github_sha: str) -> str:
    """Advisory path scope from trusted GitHub event SHAs and local git trees.

    A changed-path result never certifies release, PAPER safety, or runtime.
    Any unknown source, insufficient git history, or ambiguous diff runs full.
    """
    if (not isinstance(event, dict) or repository != _REPOSITORY or
            not _valid_sha(github_sha) or
            not isinstance(event.get("repository"), dict) or
            event["repository"].get("full_name") != repository):
        return "FULL_REQUIRED"
    if event_name == "pull_request":
        pr = event.get("pull_request")
        if not isinstance(pr, dict) or type(pr.get("number")) is not int or pr["number"] <= 0:
            return "FULL_REQUIRED"
        base, head = pr.get("base"), pr.get("head")
        if not isinstance(base, dict) or not isinstance(head, dict):
            return "FULL_REQUIRED"
        if base.get("ref") not in {"main", "develop", "testing"}:
            return "FULL_REQUIRED"
        if (not isinstance(base.get("repo"), dict) or
                base["repo"].get("full_name") != repository or
                not isinstance(head.get("repo"), dict) or
                head["repo"].get("full_name") != repository):
            # Fork PRs never get a reduced path; still run security checks.
            return "FULL_REQUIRED"
        before, after = base.get("sha"), head.get("sha")
    elif event_name == "push":
        if (event.get("ref") not in {
                "refs/heads/main", "refs/heads/develop", "refs/heads/testing"
        } or event.get("deleted") or event.get("forced")):
            return "FULL_REQUIRED"
        before, after = event.get("before"), event.get("after")
        if after != github_sha:
            return "FULL_REQUIRED"
    else:
        # workflow_dispatch and all other events are not attestable path diffs.
        return "FULL_REQUIRED"
    if not _valid_sha(before) or not _valid_sha(after) or before == after:
        return "FULL_REQUIRED"
    changes = _git_name_status(Path(root), before, after)
    if changes is None:
        return "FULL_REQUIRED"
    return classify_changed_paths(changes)


def classify_github_diff() -> str:
    """Output a bounded advisory plan; malformed or absent event stays FULL."""
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path:
        return "FULL_REQUIRED"
    try:
        source = Path(event_path)
        if not source.is_file() or source.stat().st_size > 1024 * 1024:
            return "FULL_REQUIRED"
        event = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return "FULL_REQUIRED"
    # The runner must be checked out at the *same* GitHub SHA as the event.
    # For PRs, the synthetic merge's two exact parents bind base and head;
    # otherwise a stale checkout/event could mislabel a different code tree.
    try:
        graph = subprocess.run(
            ["git", "rev-list", "--parents", "-n", "1", "HEAD"],
            cwd=Path.cwd(), capture_output=True, text=True,
            check=True, timeout=10,
        ).stdout.strip().split()
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return "FULL_REQUIRED"
    github_sha = os.environ.get("GITHUB_SHA", "")
    event_name = os.environ.get("GITHUB_EVENT_NAME", "")
    if not graph or graph[0] != github_sha:
        return "FULL_REQUIRED"
    if event_name == "pull_request":
        pr = event.get("pull_request") if isinstance(event, dict) else None
        if not isinstance(pr, dict):
            return "FULL_REQUIRED"
        base, head = pr.get("base"), pr.get("head")
        if (len(graph) != 3 or not isinstance(base, dict) or
                not isinstance(head, dict) or
                graph[1] != base.get("sha") or graph[2] != head.get("sha")):
            return "FULL_REQUIRED"
    return classify_event_diff(
        Path.cwd(), event, event_name=event_name,
        repository=os.environ.get("GITHUB_REPOSITORY", ""),
        github_sha=github_sha,
    )


def classify_changed_paths(changes: list[tuple[str, str]]) -> str:
    """Conservative advisory plan; never grants release or skips PAPER gates."""
    if not 0 < len(changes) <= 512:
        return "FULL_REQUIRED"
    classes = set()
    for status, path in changes:
        if status != "M" or not isinstance(path, str):
            return "FULL_REQUIRED"
        if (len(path) > 240 or
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", path) is None or
                any(not part or part.startswith(".") for part in path.split("/"))):
            return "FULL_REQUIRED"
        if (path == "README.md" or
                (path.startswith("docs/") and path.endswith(".md") and
                 not path.startswith(("docs/governance/", "docs/policy/",
                                          "docs/security/", "docs/ci/",
                                          "docs/runbooks/", "docs/ops/")))):
            classes.add("DOCS_ONLY")
        elif path in {"da_dashboard_ux_hf6.py",
                      "rc6_trader_dashboard/views_analytics.py"}:
            classes.add("DASHBOARD_ONLY")
        else:
            return "FULL_REQUIRED"
    return next(iter(classes)) if len(classes) == 1 else "FULL_REQUIRED"


def classify(root: Path) -> str:
    root = Path(root)
    requirements = (root / "requirements.txt").is_file()
    entrypoint = (root / "entrypoint.py").is_file()
    if requirements != entrypoint:
        raise ScopeError("CI_APPLICATION_PACKAGE_PARTIAL")
    if requirements:
        return "APPLICATION"
    # Never infer a control plane from arbitrary missing application files.
    if not (root / "AGENTS.md").is_file() or not (
            root / ".github/workflows/checkpoint-attestation.yml").is_file():
        raise ScopeError("CI_REPOSITORY_SCOPE_UNVERIFIED")
    return "CONTROL_PLANE_ONLY"


_HISTORICAL_MAIN = "5116bd6a51f06c34d5d238bc8ab5fae019e026ee"
_HISTORICAL_TREE = "303f21ea304929bf3fdae3e903a46b1ecbe157f9"
_BRIDGE_HISTORICAL_ONLY = frozenset({
    "tests/test_porota_actions_host.py",
    "tests/test_porota_rootless_setup.py",
    "tests/test_rc6_preopen_config_parent_repair.py",
    "tests/test_rc6_rootless_cold_recovery.py",
    "tests/test_rc6_a626_consolidated_readonly.py",
})

# The old-main R251/R252/R163 controller interfaces differ from the
# restored product implementations. Only their exact, offhost legacy
# dependency closure is delegated to immutable historical source.
_COLLISION_HISTORICAL_MODULES = frozenset({
    "tests/test_rc6_ci_release_required_guard.py",
    "tests/test_rc6_genesis_control_actions.py",
    "tests/test_rc6_genesis_control_authority.py",
    "tests/test_rc6_genesis_host_transaction.py",
    "tests/test_rc6_genesis_launcher_authority.py",
    "tests/test_rc6_genesis_launcher_bootstrap.py",
    "tests/test_rc6_r163_artifact_byte_verifier.py",
    "tests/test_rc6_r252_trusted_receipt_bridge.py",
    "tests/test_rc6_r281_trusted_deploy_controller.py",
    "tests/test_rc6_r295_host_bootstrap_guard.py",
    "tests/test_rc6_r309_bounded_mux_host.py",
    "tests/test_rc6_r321_root_install_actions.py",
    "tests/test_rc6_r340_trusted_root_env_controller.py",
    "tests/test_rc6_root_install_new_files_only.py",
})
_HISTORICAL_ONLY = _BRIDGE_HISTORICAL_ONLY | _COLLISION_HISTORICAL_MODULES
_RESTORED_PRODUCT_BLOBS = {
    "scripts/rc6_ci_release_required_guard.py": "19ef764dbf36b35d0a58b27b962e0d8a8388c228",
    "scripts/rc6_r163_artifact_byte_verifier.py": "512ff779a6aa964e52c494f2223e218225d4e996",
    "tests/test_rc6_ci_release_required_guard.py": "023baa3fab1dac9e6b2660d75a8a41da9fe064e1",
    "tests/test_rc6_r163_artifact_byte_verifier.py": "36b27608e0b6a0d9d8849f87db96bc4a717193d1",
}


def _git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode("ascii") + b"\0" + raw).hexdigest()


def restored_product_blobs(root):
    """A reviewed current fixture can differ only in the explicit managed stage.

    The immutable historical collision still runs separately, and the old
    product pins remain mandatory in HOLD or synthetic legacy fixtures.
    """
    import yaml
    root = Path(root)
    pins = dict(_RESTORED_PRODUCT_BLOBS)
    policy = root / "ops/policy/porota-policy.yaml"
    if not policy.exists():
        return pins
    try:
        if policy.is_symlink() or not policy.is_file() or policy.stat().st_size > 65536:
            raise ValueError
        deployment = yaml.safe_load(policy.read_text())["deployment"]
        if (deployment["release_authority_state"], deployment["canonical_release_ref"],
                deployment.get("release_provenance_mode")) == ("CONFIGURED_MAIN", "main", "GITHUB_MANAGED_V1"):
            pins["tests/test_rc6_ci_release_required_guard.py"] = "98fbf5cc621d02a58162d708c7070d7047c123e7"
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError):
        raise ScopeError("CI_CONTROL_RESTORED_PRODUCT_POLICY_INVALID") from None
    return pins

def verify_collision_source(root, historical_root):
    """Never delegate new current code under the label of a legacy module."""
    for name, expected in restored_product_blobs(root).items():
        path = root / name
        if not path.is_file() or path.is_symlink() or _git_blob_sha(path.read_bytes()) != expected:
            raise ScopeError("CI_CONTROL_RESTORED_PRODUCT_BLOB_DRIFT")
    for name in _COLLISION_HISTORICAL_MODULES - _RESTORED_PRODUCT_BLOBS.keys():
        current, old = root / name, historical_root / name
        if (not current.is_file() or current.is_symlink() or not old.is_file()
                or old.is_symlink() or current.read_bytes() != old.read_bytes()):
            raise ScopeError("CI_CONTROL_LEGACY_COLLISION_SOURCE_DRIFT")


# Precisely these old job-if/notification contracts are executed in the
# immutable historical tree during SOURCE_BRIDGE_HOLD, not silently skipped.
_ORIGINAL_HISTORICAL_WORKFLOW_CASES = (
    'tests/test_rc6_a331_host_ppi_history_readonly.py::TestA331HostHistoryReadonly::test_action_is_manual_main_only_and_legacy_runner_path_remains',
    'tests/test_rc6_a338_host_ppi_book_atomic.py::TestA338BookAtomic::test_action_keeps_history_and_book_separate_manual_only',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_exactly_two_schedule_expressions',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_expanded_minutes_identical_to_original',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_first_useful_and_late_window_in_art',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_no_loosening_of_host_safety_or_notification',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_push_not_a_schedule_proof',
    'tests/test_rc6_a359_cron_equivalence.py::CronReRegistration::test_utc_slots_match_original_48_plus_one',
    'tests/test_rc6_a386_schedule_canary.py::ScheduleCanaryTest::test_workflow_is_isolated_and_safe',
    'tests/test_rc6_a410_byma_catalog_join_readonly.py::A410JoinContracts::test_host_action_stays_on_main_and_never_on_pr',
    'tests/test_rc6_a420_primary_source_layout_ro.py::A420ReadOnlyLayoutTests::test_runner_sanitizer_rejects_access_ok_without_verified_reader_identity',
    'tests/test_rc6_a420_primary_source_layout_ro.py::A551ExistingFamilyAggregateTests::test_workflow_no_new_schedule_and_fixed_host_family_probe',
    'tests/test_rc6_a420_primary_source_layout_ro.py::A580ObserverFileMetadataTests::test_workflow_auto_main_readonly_no_new_job_or_cron',
    'tests/test_rc6_a491_retention_host_metadata_ro.py::WorkflowSafetyTests::test_a498_is_separate_postmerge_receipt_and_does_not_enable_mutation',
    'tests/test_rc6_a491_retention_host_metadata_ro.py::WorkflowSafetyTests::test_exact_three_owned_paths_and_no_schedule',
    'tests/test_rc6_a491_retention_host_metadata_ro.py::WorkflowSafetyTests::test_host_secrets_only_in_non_pr_job_and_runner_artifact_fixed',
    'tests/test_rc6_a504_systemd_cadence_ro.py::A504MetadataTests::test_failing_sanitizer_executes_exact_raw_cleanup_without_touching_other_artifacts',
    'tests/test_rc6_a504_systemd_cadence_ro.py::A504MetadataTests::test_workflow_uses_existing_nonrecurring_host_job_and_pr_is_offhost',
    'tests/test_rc6_a516_host_budget_metadata_ro.py::A516BudgetMetadataTests::test_existing_action_requires_explicit_main_dispatch_and_immutable_image',
    'tests/test_rc6_a532_source_stage_journal_ro.py::A532OffhostTests::test_workflow_contract_no_new_schedule_host_only_after_main_merge',
    'tests/test_rc6_a536_daily_t10_receipt_ro.py::HostReadSafetyTests::test_workflow_is_parameter_free_manual_only_and_host_gated',
    'tests/test_rc6_a617_ppi_origin_selector_readonly.py::HostReadOnlyA617Tests::test_workflow_namespace_and_sanitizer_guards',
    'tests/test_rc6_a617_ppi_origin_selector_readonly.py::test_host_workflow_requires_private_ro_namespace_and_sanitizer_failclose',
    'tests/test_rc6_a626_host_contract_aggregates.py::test_workflow_extended_terms_is_manual_opt_in_only',
    'tests/test_rc6_a626_host_contract_aggregates.py::test_workflow_host_never_runs_on_pull_request',
    'tests/test_rc6_a627_schedule_causality_offhost.py::ScheduleCausalityTest::test_a617_one_day_host_ro_probe_gate_and_utc_art_slots',
    'tests/test_rc6_a627_schedule_causality_offhost.py::ScheduleCausalityTest::test_independent_manual_fallback_action_no_host_or_provider',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_all_three_exact_observation_slots_accept_bounded_jitter',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_before_slot_and_one_second_after_grace_are_denied',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_manual_action_is_labeled_fallback_not_native_freshness',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_real_19_53_art_arrival_skips_all_three_possible_native_crons',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_workflow_publishes_skipped_receipt_without_host_or_provider',
    'tests/test_rc6_a657_a617_schedule_gate.py::TestA617BoundedNativeSchedule::test_wrong_year_unknown_cron_and_unexpected_event_fail_closed',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_cold_space_workflow_sanitizes_integer_and_boolean_evidence',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_runner_has_exact_static_error_labels_and_never_exposes_raw_receipt',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_runner_sanitizer_cross_checks_count_and_queue_binding',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_v2_all_inline_workflow_python_heredocs_compile_offhost',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_v2_workflow_schema_sanitizes_only_fixed_categories',
    'tests/test_rc6_a665_cold_queue_readonly.py::ColdQueueReadOnly::test_workflow_cannot_touch_host_on_pr_and_has_no_cron',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_issuer_release_pins_come_only_from_promote_artifact_not_env',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_local_pilot_requires_manual_workflow_dispatch_and_is_off_by_default',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_manual_only_workflow_has_no_scheduler_or_unbounded_provider_job',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_observer_dispatch_job_cannot_trigger_legacy_provider_job',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_observer_failed_guard_artifact_does_not_publish_raw_dispatch_input',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_open_workflow_reuses_scanner_queue_and_global_safety_mutex',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_postclose_explicit_manual_only_without_background_schedule',
    'tests/test_rc6_a669_ppi_day_slot_guard.py::A669GuardTests::test_rootless_capture_uses_exact_candidate_tree_image_and_no_rootful_docker',
    'tests/test_rc6_a729_db_backup_inventory_ro.py::ArchiveProvenanceReadOnlyTests::test_archive_action_is_opt_in_and_host_data_mount_os_ro',
    'tests/test_rc6_a729_db_backup_inventory_ro.py::HistoricalSourceLocatorTests::test_source_locator_workflow_manual_ro_and_two_existing_modes_stable',
    'tests/test_rc6_history_wal_offhost.py::HistoryWalTransportTests::test_control_plane_mode_is_manual_main_only_with_deploy_mutex',
    'tests/test_rc6_history_wal_offhost.py::HistoryWalTransportTests::test_new_capture_uses_current_deployed_source_not_stale_a500_pin',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryReadOnlyTests::test_active_and_dependency_parse_failures_have_fixed_sanitized_categories',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryReadOnlyTests::test_bus_changed_between_user_queries_blocks_remaining_calls',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryReadOnlyTests::test_bus_drift_after_second_user_query_is_not_reported_as_not_queried',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryReadOnlyTests::test_escaped_inventory_through_real_collect_main_and_workflow_receiver',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryReadOnlyTests::test_unit_files_parse_failure_has_exact_stage_category_and_safe_receipt',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_a1043_parser_reason_enums_reject_forged_cross_stage_receipts',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_actual_inventory_receiver_rejects_duplicate_json_and_preserves_safe_output',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_actual_receivers_fail_closed_on_nan_and_both_infinities',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_actual_trust_step_excludes_all_conflicting_linger_modes_pre_secrets',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_both_runner_receivers_reject_non_json_nan_constants',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_existing_current_login_receiver_also_rejects_duplicate_keys',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_inventory_flag_is_exclusive_and_never_enters_rootful_job',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_inventory_ssh_and_credential_preflight_have_sanitized_holds',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_late_systemctl_error_retains_linger_in_sanitized_receiver',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_partial_bus_receipt_is_strictly_validated_and_never_certified',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_query_and_parse_error_enums_remain_fail_closed',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_real_receiver_reports_allowlisted_stage_and_reason_only',
    'tests/test_rc6_linger_runtime_inventory_readonly.py::LingerInventoryWorkflowTests::test_unit_files_parse_categories_are_strictly_phase_bound_and_sanitized',
    'tests/test_rc6_market_watch_readonly.py::MonitorContracts::test_actions_monitor_drops_sudo_and_push_is_non_delivering',
    'tests/test_rc6_market_watch_readonly.py::MonitorContracts::test_closing_while_workflow_runs_preserves_evidence_and_keeps_delivery_pending',
    'tests/test_rc6_market_watch_readonly.py::MonitorContracts::test_com19031_main_workflow_has_last_1807_tick_and_date_aware_gate',
    'tests/test_rc6_market_watch_readonly.py::MonitorContracts::test_workflow_guards_all_eight_transports_and_requires_a_snapshot_for_consumers',
    'tests/test_rc6_observer_online_custody_once.py::ActionsBoundaryContracts::test_failed_receipt_still_runs_runner_only_cleanup_after_check',
    'tests/test_rc6_observer_online_custody_once.py::ActionsBoundaryContracts::test_pr_runs_only_tests_and_writer_requires_manual_main_owner',
    'tests/test_rc6_observer_online_custody_once.py::ActionsBoundaryContracts::test_sanitized_receipt_must_be_verified_before_any_cleanup',
    'tests/test_rc6_r1_docker_capacity_readonly.py::PorotaOnlyHoldContract::test_gate_omission_and_exit_zero_mutants_expose_ssh_stderr',
    'tests/test_rc6_r1_docker_capacity_readonly.py::PorotaOnlyHoldContract::test_mode_matrix_is_categorical_before_host_access',
    'tests/test_rc6_r1_docker_capacity_readonly.py::PorotaOnlyHoldContract::test_other_modes_and_global_mutex_preserved',
    'tests/test_rc6_r1_docker_capacity_readonly.py::PorotaOnlyHoldContract::test_rootless_mode_passes_gate_without_staging_credentials',
    'tests/test_rc6_r1_docker_capacity_readonly.py::PorotaOnlyHoldContract::test_untrusted_receipts_never_reach_privileged_or_remote_commands',
    'tests/test_rc6_r295_host_bootstrap_guard.py::R295HostBootstrapGuardTest::test_custodian_workflow_separates_preparation_from_go_and_credentials',
    'tests/test_rc6_r295_host_bootstrap_guard.py::R295HostBootstrapGuardTest::test_genesis_launcher_dispatch_binds_owner_checkout_and_secret_scope',
    'tests/test_rc6_r295_host_bootstrap_guard.py::R295HostBootstrapGuardTest::test_prepare_has_no_ssh_credentials_and_only_publishes_verified_fingerprint',
    'tests/test_rc6_r295_host_bootstrap_guard.py::R295HostBootstrapGuardTest::test_workflow_has_explicit_default_offhost_and_separate_physical_secrets',
    'tests/test_rc6_r295_host_bootstrap_guard.py::R295HostBootstrapGuardTest::test_workflow_is_dispatch_only_and_never_claims_host_go',
    'tests/test_rc6_r309_bounded_mux_host.py::R309BoundedMuxHostTests::test_workflow_persists_only_the_sanitized_json_and_checks_both_digests',
    'tests/test_rc6_r309_bounded_mux_host.py::R309BoundedMuxHostTests::test_workflow_reads_live_main_before_ssh_and_publication',
    'tests/test_rc6_r321_root_install_actions.py::R321RootInstallActionsTest::test_genesis_workflow_only_routes_exact_selectors_through_trusted_main',
    'tests/test_rc6_r321_root_install_actions.py::R321RootInstallActionsTest::test_workflow_defaults_to_offhost_and_isolates_the_manual_file_probe',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_a500_new_workflow_manual_host_only_and_pr_contracts_only',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_a502_all_workflow_shell_blocks_parse_even_when_host_jobs_skip',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_a502_workflow_manual_separate_mode_no_raw_artifact',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_a503_manual_main_only_workflow_modes_and_shell_syntax',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_a507_schema_only_sanitizer_refuses_untrusted_fields_and_cli_is_typed',
    'tests/test_rc6_retention_a330_private_capture.py::SyntheticPrivateCapture::test_workflow_is_manual_main_runner_only_without_deploy',
    'tests/test_rc6_rootless_metadata_readonly.py::CurrentLoginWorkflowTests::test_current_login_secrets_only_after_trust_gate_and_pinned_checkout',
    'tests/test_rc6_rootless_metadata_readonly.py::CurrentLoginWorkflowTests::test_explicit_opt_in_skips_entire_legacy_rootful_and_dedicated_host_job',
    'tests/test_rc6_rootless_metadata_readonly.py::CurrentLoginWorkflowTests::test_protected_main_trust_step_denies_untrusted_branch_before_checkout',
    'tests/test_rc6_rootless_metadata_readonly.py::CurrentLoginWorkflowTests::test_runner_receipt_rejects_missing_launcher_or_linger_without_certifying',
    'tests/test_rc6_rootless_metadata_readonly.py::DedicatedPreflightWorkflowTests::test_actual_runner_shell_rejects_foreign_user_and_classifies_ssh_error',
    'tests/test_rc6_rootless_metadata_readonly.py::DedicatedPreflightWorkflowTests::test_dedicated_step_is_read_only_and_has_strict_real_receiver',
    'tests/test_rc6_rootless_metadata_readonly.py::DedicatedPreflightWorkflowTests::test_exact_exclusive_mode_matrix_all_32_boolean_combinations',
    'tests/test_rc6_rootless_metadata_readonly.py::RootlessWorkflowModeTests::test_opt_in_isolates_rootless_job_from_old_capacity_docker_path',
)


# Nine of the original 104 exact assertions now run by virtue of their
# entire historical modules. The manifest retains all 104; the runner must
# not select those nine a second time or deselect nonexistent current nodes.
_HISTORICAL_WORKFLOW_CASES = tuple(
    n for n in _ORIGINAL_HISTORICAL_WORKFLOW_CASES
    if n.split("::", 1)[0] not in _COLLISION_HISTORICAL_MODULES
)


def _git_output(root, *args):
    try:
        return subprocess.run(["git", *args], cwd=root, timeout=10, check=True,
                              capture_output=True, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise ScopeError("CI_CONTROL_HISTORICAL_GIT_UNVERIFIED") from None


def control_scope_inventory(root, historical_root):
    root, historical_root = Path(root).resolve(), Path(historical_root).resolve()
    if root == historical_root or classify(historical_root) != "CONTROL_PLANE_ONLY":
        raise ScopeError("CI_CONTROL_HISTORICAL_WRONG_SOURCE")
    if (_git_output(historical_root, "rev-parse", "HEAD").strip() != _HISTORICAL_MAIN
            or _git_output(historical_root, "rev-parse", "HEAD^{tree}").strip() != _HISTORICAL_TREE
            or _git_output(historical_root, "status", "--porcelain", "--untracked-files=all").strip()):
        raise ScopeError("CI_CONTROL_HISTORICAL_SOURCE_UNVERIFIED")
    expected = set(_git_output(historical_root, "ls-tree", "-r", "--name-only",
                               _HISTORICAL_MAIN, "tests").splitlines())
    try:
        manifest = root / ".github/control-ci-scopes.json"
        if manifest.is_symlink() or manifest.stat().st_size > 32768:
            raise ValueError
        value = json.loads(manifest.read_text())
        if (set(value) != {"schema", "baseline_commit", "baseline_tree", "current_control",
                           "historical_control", "added_current_control",
                           "historical_workflow_contracts"}
                or value["schema"] != 1 or value["baseline_commit"] != _HISTORICAL_MAIN
                or value["baseline_tree"] != _HISTORICAL_TREE or len(expected) != 94):
            raise ValueError
        current, historical, added = (value[k] for k in
                                    ("current_control", "historical_control", "added_current_control"))
        for paths in (current, historical, added):
            if (not isinstance(paths, list) or not paths
                    or any(not isinstance(p, str) or not re.fullmatch(r"tests/test_[A-Za-z0-9_]+[.]py", p)
                           for p in paths) or len(paths) != len(set(paths))):
                raise ValueError
        if (set(historical) != _HISTORICAL_ONLY or set(current) != expected - _HISTORICAL_ONLY
                or set(added) & expected or set(added) != {"tests/test_rc6_main_transition_guard.py", "tests/test_rc6_workflow_authority_guard.py", "tests/test_porota_docs_authority.py"}):
            raise ValueError
        if value["historical_workflow_contracts"] != list(_ORIGINAL_HISTORICAL_WORKFLOW_CASES):
            raise ValueError
        if (len(_ORIGINAL_HISTORICAL_WORKFLOW_CASES) != 104
                or len(_HISTORICAL_WORKFLOW_CASES) != 95
                or any(node.split("::", 1)[0] not in current for node in _HISTORICAL_WORKFLOW_CASES)
                or any(node.split("::", 1)[0] not in historical
                       for node in set(_ORIGINAL_HISTORICAL_WORKFLOW_CASES) - set(_HISTORICAL_WORKFLOW_CASES))):
            raise ValueError
        for path in current + added + historical:
            if not (root / path).is_file() or (root / path).is_symlink():
                raise ValueError
        for path in historical:
            if not (historical_root / path).is_file() or (historical_root / path).is_symlink():
                raise ValueError
        verify_collision_source(root, historical_root)
    except (OSError, TypeError, ValueError, KeyError):
        raise ScopeError("CI_CONTROL_SCOPE_INVENTORY_UNVERIFIED") from None
    return current + added, historical


# Exact reviewed mixed-module successor pairs: historical workflow methods
# remain byte-identical and replay only in the immutable historical checkout.
_MIXED_CONTROL_SOURCE_PINS = {
    'tests/test_rc6_a504_systemd_cadence_ro.py': (
        'f917f7efc6466016ed68e746c84d23dffef5fa74322a9ee2e51ebae8fc724eee',
        'ac34e90f4788ea42e439c9ff83c09c3a12ac493f2a97821ceda362d1cd8fe9ee'),
    "tests/test_rc6_market_watch_readonly.py": (
        "eed8a957eee5ebe836fa14100ef32d6e4ddfa62f5dd986d6b1018ab0e2b1c8fe",
        "527860bbf13acd92562d997c802b1a4143c34470cd7cc117237866f5a5c8d05a"),
    'tests/test_rc6_a331_host_ppi_history_readonly.py': (
        '3e4aa6731ef4f7529692909aee5a981e545f5eaee83cbb21debea4a83bc42100',
        'edd1c9d1f479d92e9dba50a81ffcdbddacfe84114f8a9110abe35517b0d70251'),
    'tests/test_rc6_a338_host_ppi_book_atomic.py': (
        '05120fc5b5fba8c98e902b35370398cb39e16db6014947a825e9ecfdfd23d714',
        'b81f0b350defe212422f246edbd73002093e60bd273e1a5678c8f4bcbb977e26'),
    'tests/test_rc6_a420_primary_source_layout_ro.py': (
        '08b8144bdd8354e1893e1e5176f56f4e9bf78103e0a10e0745419292bbadfc20',
        'c1db0ba80c8f2a14ab067bdfd7bfb787ca82d23b2195b3743424f449d0ef636e'),
    'tests/test_rc6_a617_ppi_origin_selector_readonly.py': (
        '9d1102b617bca7fd57641c7bde95f01bb5f8d26c2413041017eddc417dde0a58',
        'd78ef11e8ab2f4d48062375d93626db05221af74fbd32bfe86fa87649944daf8'),
    'tests/test_rc6_a626_host_contract_aggregates.py': (
        '731bd4783422b2afc05ebc27ebcdb72f1c8d44a6749dc3b308d7c46f278f1f96',
        '7c37d2ad0735de706285be8166f3f6991cffc1bbb67a48cdff734eb1679786ef'),
}


# Additive A386 current canary successor. Keep the seven prior measurement
# pins (and their pinned test) immutable; this pair still requires the exact
# historical selector source span in mixed_control_bytes_match.
_A386_MIXED_CONTROL_SOURCE_PIN = (
    '203824b4d62b3c014fbc287a96f1b95308cc802a8e7c0f5da090e5047d5c4151',
    '88352ea4a7e663f99c21f4928de63f9119cab85b5e5ced8ffd8d705aeea2da15',
)


def mixed_control_bytes_match(name, current, historical):
    """Accept exact equality or a named two-sided reviewed byte pair only."""
    pair = _MIXED_CONTROL_SOURCE_PINS.get(name)
    if pair is None and name == "tests/test_rc6_a386_schedule_canary.py":
        pair = _A386_MIXED_CONTROL_SOURCE_PIN
    if pair is None:
        return current == historical
    if (hashlib.sha256(historical).hexdigest(), hashlib.sha256(current).hexdigest()) != pair:
        return False
    from scripts.rc6_control_selector_identity import selectors
    old, new = selectors(name, historical), selectors(name, current)
    nodes = [node for node in _HISTORICAL_WORKFLOW_CASES if node.split("::", 1)[0] == name]
    return bool(nodes) and all(n in old and n in new and old[n] == new[n] for n in nodes)


def historical_workflow_cases(root, historical_root, current):
    """Partition immutable historical assertions for reviewed source stages only.

    Managed source configuration changes neither historical test identity nor
    custody. This function grants no release admission or runtime authority.
    """
    import yaml
    root, historical_root = Path(root), Path(historical_root)
    try:
        policy = root / "ops/policy/porota-policy.yaml"
        if not policy.is_file() or policy.is_symlink() or policy.stat().st_size > 65536:
            raise ValueError
        deployment = yaml.safe_load(policy.read_text())["deployment"]
        stage = deployment["release_authority_state"]
        ref = deployment["canonical_release_ref"]
        mode = deployment.get("release_provenance_mode")
        if stage == "CONFIGURED_MAIN" and ref == "main":
            if mode != "GITHUB_MANAGED_V1":
                raise ScopeError("CI_CONTROL_CONFIGURED_MAIN_TEST_MIGRATION_REQUIRED")
        elif stage != "SOURCE_BRIDGE_HOLD" or ref is not None or mode is not None:
            raise ValueError
        for node in _HISTORICAL_WORKFLOW_CASES:
            parts = node.split("::")
            name = parts[0]
            if name not in current or len(parts) not in (2, 3):
                raise ValueError
            a, b = root / name, historical_root / name
            if (a.is_symlink() or b.is_symlink()
                    or not mixed_control_bytes_match(name, a.read_bytes(), b.read_bytes())):
                raise ValueError
            members = ast.parse(a.read_text()).body
            if len(parts) == 3:
                classes = [v for v in members if isinstance(v, ast.ClassDef) and v.name == parts[1]]
                if len(classes) != 1:
                    raise ValueError
                members = classes[0].body
            if sum(isinstance(v, (ast.FunctionDef, ast.AsyncFunctionDef)) and v.name == parts[-1]
                   for v in members) != 1:
                raise ValueError
    except ScopeError:
        raise
    except (OSError, TypeError, ValueError, KeyError, SyntaxError, yaml.YAMLError):
        raise ScopeError("CI_CONTROL_HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED") from None
    return _HISTORICAL_WORKFLOW_CASES


def pytest_collection_modifyitems(config, items):
    """Exact partition hook loaded only for the reviewed current suite."""
    raw = os.environ.get("RC6_CONTROL_HISTORICAL_NODEIDS")
    if raw is None:
        return
    try:
        declared = json.loads(raw)
        if declared != list(_HISTORICAL_WORKFLOW_CASES):
            raise ValueError
        expected = set(declared)
        moved = [item for item in items if item.nodeid in expected]
        if len(moved) != len(expected) or {item.nodeid for item in moved} != expected:
            raise ValueError
    except (TypeError, ValueError):
        raise ScopeError("CI_CONTROL_HISTORICAL_NODE_COLLECTION_UNVERIFIED") from None
    items[:] = [item for item in items if item.nodeid not in expected]
    config.hook.pytest_deselected(items=moved)



def _run_control_suite(root, paths, *, isolated=False, moved=(), exact_nodes=None):
    root = Path(root)
    if not (root / "tests").is_dir():
        raise ScopeError("CI_CONTROL_TESTS_MISSING")
    extra = []
    if isolated:
        config = root / ".github/control-ci-pytest.ini"
        if not config.is_file() or config.is_symlink():
            raise ScopeError("CI_CONTROL_CONFIG_MISSING")
        extra = ["--rootdir", str(root.resolve()), "-c", str(config), "--noconftest"]
    env = dict(os.environ)
    env.pop("RC6_CONTROL_HISTORICAL_NODEIDS", None)
    if moved:
        if tuple(moved) != _HISTORICAL_WORKFLOW_CASES or not isolated:
            raise ScopeError("CI_CONTROL_HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED")
        extra += ["-p", "scripts.rc6_main_ci_scope"]
        env["RC6_CONTROL_HISTORICAL_NODEIDS"] = json.dumps(list(moved))
    # pytest includes unittest.TestCase *and* pytest-style functions. JUnit
    # gives an exact collected/executed denominator even when pytest exits 0
    # after skipping every test. Keep the XML in the runner's temp directory.
    with tempfile.TemporaryDirectory(prefix="rc6-main-ci-") as scratch:
        report = Path(scratch) / "control-tests.xml"
        expected = None
        if exact_nodes is not None:
            # Only used by the A14 current successor route. The existing 95
            # historical old-main nodes still run unchanged in their own role.
            if not isolated or list(paths)!=list(exact_nodes):
                raise ScopeError("CI_CONTROL_A14_CURRENT_SCOPE")
            from scripts import rc6_ci_shard_quorum as q
            source, tree = (_git_output(root,"rev-parse",part).strip()
                            for part in ("HEAD","HEAD^{tree}"))
            expected=q.manifest(source,tree,[n for n in exact_nodes if n not in set(moved)])
            manifest=Path(scratch)/"executed.json"
            extra += ["-p","scripts.rc6_ci_pytest_identity"]
            env.update(RC6_CI_IDENTITY_PROOF="1",RC6_CI_SOURCE_SHA=source,
                       RC6_CI_SOURCE_TREE_SHA=tree,RC6_CI_MANIFEST_PATH=str(manifest),
                       PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
            env.pop("PYTEST_PLUGINS",None);env.pop("PYTEST_ADDOPTS",None)
        try:
            completed = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                 "--junitxml=" + str(report), *extra, *paths],
                cwd=root, timeout=300 if expected is not None else 120, check=False, env=env)
        except subprocess.TimeoutExpired:
            raise ScopeError("CI_CONTROL_TESTS_TIMEOUT") from None
        if completed.returncode == 5:
            raise ScopeError("CI_CONTROL_TESTS_EMPTY")
        if not report.is_file():
            raise ScopeError("CI_CONTROL_TESTS_REPORT_MISSING")
        try:
            xml = ET.parse(report).getroot()
            suites = [xml] if xml.tag == "testsuite" else xml.findall("testsuite")
            if not suites or xml.tag not in {"testsuite", "testsuites"}:
                raise ValueError("unknown report")
            count = sum(int(s.attrib["tests"]) for s in suites)
            failures = sum(int(s.attrib.get("failures", "0")) for s in suites)
            errors = sum(int(s.attrib.get("errors", "0")) for s in suites)
            skipped = sum(int(s.attrib.get("skipped", "0")) for s in suites)
            cases = sum(len(s.findall("testcase")) for s in suites)
        except (ET.ParseError, KeyError, TypeError, ValueError):
            raise ScopeError("CI_CONTROL_TESTS_REPORT_INVALID") from None
        if count < 1:
            raise ScopeError("CI_CONTROL_TESTS_EMPTY")
        # pytest's JUnit `tests` includes unittest subtests, which share a
        # testcase element; count may exceed elements but never be lower.
        if (completed.returncode != 0 or cases < 1 or count < cases or
                failures or errors or skipped):
            raise ScopeError("CI_CONTROL_TESTS_INCOMPLETE_OR_FAILED")
        if expected is not None:
            from scripts.rc6_ci_junit_quorum import verify_junit
            try:
                actual=json.loads(manifest.read_bytes())
                verified=verify_junit(expected,actual,report,completed.returncode)
                if verified["executed"]!=len(expected["nodeids"]):
                    raise ValueError
            except (ValueError,OSError,KeyError,TypeError):
                raise ScopeError("CI_CONTROL_A14_JUNIT_UNVERIFIED") from None
        return count


def _a14_parent_collection(root, paths, scratch):
    from scripts import rc6_ci_shard_quorum as q
    root=Path(root).resolve(strict=True)
    source,tree=(_git_output(root,"rev-parse",part).strip()
                 for part in ("HEAD","HEAD^{tree}"))
    with tempfile.TemporaryDirectory(prefix="a14-parent-",dir=scratch) as folder:
        manifest=Path(folder)/"parent.json"
        env=dict(os.environ)
        env.pop("PYTEST_ADDOPTS",None);env.pop("PYTEST_PLUGINS",None)
        env.pop("RC6_CONTROL_HISTORICAL_NODEIDS",None)
        env.update(RC6_CI_IDENTITY_PROOF="1",RC6_CI_SOURCE_SHA=source,
                   RC6_CI_SOURCE_TREE_SHA=tree,RC6_CI_MANIFEST_PATH=str(manifest),
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        run=subprocess.run([sys.executable,"-m","pytest","--collect-only","-q",
                 "-p","no:cacheprovider","-p","scripts.rc6_ci_pytest_identity",
                 "--rootdir",str(root),"-c",str(root/".github/control-ci-pytest.ini"),
                 "--noconftest",*paths],cwd=root,env=env,stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL,timeout=120,check=False)
        if run.returncode!=0 or not manifest.is_file() or manifest.is_symlink():
            raise ScopeError("CI_CONTROL_A14_PARENT_COLLECTION")
        try:
            value=q._validate_manifest(json.loads(manifest.read_bytes()))
            if (value["source_sha"],value["source_tree_sha"])!=(source,tree):
                raise ValueError
            return value["nodeids"]
        except (ValueError,OSError,KeyError,TypeError):
            raise ScopeError("CI_CONTROL_A14_PARENT_COLLECTION") from None


def run_control_tests(root: Path, historical_root: Path | None = None, *, a14_history=None, a14_archive=None) -> int:
    root = Path(root)
    if classify(root) == "CONTROL_PLANE_ONLY":
        return _run_control_suite(root, ["tests"])
    if historical_root is None:
        raise ScopeError("CI_CONTROL_TESTS_WRONG_SCOPE")
    current, historical = control_scope_inventory(root, historical_root)
    moved = historical_workflow_cases(root, historical_root, current)
    if moved:
        print(f"HISTORICAL_WORKFLOW_CONTRACTS=ADMITTED|exact_nodes={len(moved)}|host=NO_VERIFICADO")
        historical = historical + list(moved)
    a14_proof=None
    from scripts import rc6_a14_canonical_route as a14
    archive=a14.reviewed_archive(root,"control",acquired=a14_archive,replay_root=a14_history)
    if archive is not None and a14_history is not None:
        raise ScopeError("CI_CONTROL_A14_HISTORY_AMBIGUOUS")
    if a14_history is not None or archive is not None:
        # Existing exact 3 added modules and inventory guard remain intact.
        # Two explicit successor modules are additive to this current role.
        additional=["tests/test_rc6_workflow_authority_v3_successor.py",
                    "tests/test_rc6_main_transition_catalog_successor.py",
                    "tests/test_rc6_a14_canonical_route.py",
                    "tests/test_rc6_a14_prior_acquisition.py",
                    "tests/test_rc6_a14_ci_workflow_transition.py"]
        if set(additional)&set(current) or any(not (root/p).is_file() or
                                              (root/p).is_symlink() for p in additional):
            raise ScopeError("CI_CONTROL_A14_SUCCESSOR_SCOPE")
        scratch=Path(os.environ.get("RUNNER_TEMP",tempfile.gettempdir()))
        current_nodes=_a14_parent_collection(root,current+additional,scratch)
        try:
            current,a14_proof=a14.replay_and_project("control",current_nodes=current_nodes,
                                  historical=a14_history,prior_archive=archive,scratch=scratch,reviewed_root=root,env=os.environ)
            if not set(moved)<=set(current):
                raise ScopeError("CI_CONTROL_A14_HISTORIC_ROUTE_OVERLAP")
        except (ValueError,OSError,subprocess.SubprocessError):
            raise ScopeError("CI_CONTROL_A14_HISTORICAL_REPLAY") from None
    # Historical controls execute only in the exact reviewed old-main checkout.
    # They are not evidence of current application/host capability.
    # Execute historical checkout first; candidate tests cannot mutate the
    # historical source before its verified test result. Both independently
    # admitted partitions are attempted even on RED, without granting GREEN.
    count = 0
    failed = False
    for name, suite_root, paths, isolated in (
            ("HISTORICAL_CONTROL_TESTS", historical_root, historical, False),
            ("CURRENT_CONTROL_PLANE_TESTS", root, current, True)):
        try:
            options = {"isolated": isolated}
            if isolated and moved:
                options["moved"] = moved
            if isolated and a14_proof is not None:
                options["exact_nodes"]=current
            ran = _run_control_suite(suite_root, paths, **options)

        except ScopeError as error:
            failed = True
            # Emit only fixed reason vocabulary, never child or test payloads.
            reason = str(error)
            known_reasons = {
                "CI_CONTROL_TESTS_MISSING", "CI_CONTROL_CONFIG_MISSING",
                "CI_CONTROL_HISTORICAL_WORKFLOW_SCOPE_UNVERIFIED",
                "CI_CONTROL_A14_CURRENT_SCOPE", "CI_CONTROL_HISTORICAL_GIT_UNVERIFIED",
                "CI_CONTROL_TESTS_TIMEOUT", "CI_CONTROL_TESTS_EMPTY",
                "CI_CONTROL_TESTS_REPORT_MISSING", "CI_CONTROL_TESTS_REPORT_INVALID",
                "CI_CONTROL_TESTS_INCOMPLETE_OR_FAILED", "CI_CONTROL_A14_JUNIT_UNVERIFIED",
            }
            print(f"{name}=RED|reason={reason if reason in known_reasons else 'CI_CONTROL_PARTITION_UNVERIFIED'}|host=NO_VERIFICADO")
        else:
            count += ran
            print(f"{name}=GREEN|ran={ran}|skipped=0|host=NO_VERIFICADO")
    if failed:
        raise ScopeError("CI_CONTROL_PARTITION_FAILED")
    if a14_proof is not None:
        # Existing old-main replay and current exact JUnit both succeeded.
        # Account older 95 historical moves separately from current execution.
        a14_proof=a14.complete_current(a14_proof,role="control",
                    executed=len(current)-len(moved),prior_historical=len(moved))
        print("A14_SOURCE_ROUTE="+json.dumps(a14_proof,sort_keys=True,separators=(",",":")))
    return count


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["classify"]:
        print(classify(Path.cwd()))
        return 0
    if argv == ["test-control"]:
        historical = os.environ.get("RC6_CONTROL_HISTORICAL_ROOT")
        a14_history=os.environ.get("RC6_A14_HISTORICAL_ROOT")
        a14_archive=os.environ.get("RC6_A14_PRIOR_EVIDENCE")
        count = run_control_tests(Path.cwd(), Path(historical) if historical else None,
                                  **({"a14_history":Path(a14_history)} if a14_history else {}),
                                  **({"a14_archive":Path(a14_archive)} if a14_archive else {}))
        label = ("NOT_APPLICABLE" if classify(Path.cwd()) == "CONTROL_PLANE_ONLY"
                 else "NOT_RUN_BY_CONTROL_CI")
        print(f"CONTROL_PLANE_TESTS=GREEN|ran={count}|skipped=0|product_tests={label}")
        return 0
    if argv == ["validate-control-deps"]:
        count = validate_control_deps(Path.cwd())
        print(f"CONTROL_CI_DEPENDENCIES=PINNED|count={count}|cache=pip")
        return 0
    if argv == ["classify-diff"]:
        print(classify_github_diff())
        return 0
    raise ScopeError("CI_COMMAND_INVALID")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ScopeError as error:
        print(f"::error::{error}", file=sys.stderr)
        raise SystemExit(2) from None

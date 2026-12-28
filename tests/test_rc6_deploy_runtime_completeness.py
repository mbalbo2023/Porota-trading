import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREDEPLOY = ROOT / ".github/workflows/porota-predeploy-v2.yml"
WORKFLOW = ROOT / ".github/workflows/porota-deploy-v2-promote-production.yml"
POLICY = ROOT / "ops/policy/porota-policy.yaml"
DOCKERFILE = Path("Dockerfile")


def _predeploy() -> str:
    return PREDEPLOY.read_text(encoding="utf-8")


def _deploy() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_runtime_dependency_is_packaged_installed_rolled_back_and_verified():
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths

    module = "rc6_source_consolidation.py"
    assert select_bundle_paths([module]) == [module]


def test_local_v2_reconciliation_is_required_even_when_remote_refresh_is_closed_only():
    source = _deploy()
    assert 'REMOTE_PPI_V1_REFRESH=SKIPPED_MARKET_OPEN' in source
    assert 'DATABASE_READONLY_PROBE=1' in source
    assert 'grep -Fq "STATUS=OK" <<< "$CONTRACT_OUTPUT"' in source
    assert 'grep -Fq "QUICK_CHECK=ok" <<< "$CONTRACT_OUTPUT"' in source
    assert "LATEST_EVIDENCE_V2_RUN=('CONTRACT_EVIDENCE_V2_MASS_PPI_CATALOG', 'OK'" in source


def test_dashboard_bootstrap_dependencies_and_storage_cleanup_are_deploy_guards():
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths

    assert select_bundle_paths(["_version.py", "cg_paper_workspace.py"]) == [
        "_version.py", "cg_paper_workspace.py"
    ]


def test_dashboard_is_recreated_directly_from_verified_candidate():
    source = _deploy()
    loaded = source.index('gunzip -c "$REMOTE_DIR/porota-predeploy-image.tar.gz" | sudo -n docker load')
    candidate_tag = source.index('sudo -n docker tag "$FROZEN_IMAGE" "$CANDIDATE_IMAGE"')
    tagged = source.index('sudo -n docker tag "$FROZEN_IMAGE" "$STABLE_IMAGE"')
    recreated = source.index('porota_mode_manager.py" simulation')
    source_verified = source.index('POROTA_RUNNING_SOURCE_IDENTITY=GREEN')
    assert loaded < candidate_tag < recreated < source_verified < tagged
    assert 'POROTA_DEPLOY_CANDIDATE_IMAGE="$CANDIDATE_IMAGE"' in source
    assert 'POROTA_DEPLOY_CANDIDATE_IMAGE_ID="$RUNTIME_IMAGE_ID"' in source
    assert not re.search(r"(?m)^\s*(?:sudo -n )?docker build(?:\s|$)", source)
    assert 'DASHBOARD_IMAGE_ID="$(sudo -n docker inspect' in source
    assert 'test "$DASHBOARD_IMAGE_ID" = "$RUNTIME_IMAGE_ID"' in source


def test_exact_failed_cold_receipt_is_archived_after_quiescence_before_new_runtime():
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths
    source=_deploy()
    script='scripts/rc6_failed_cold_fix_forward.py'
    assert select_bundle_paths([script])==[script]
    installed=source.index('POROTA_BUNDLE_INSTALL=GREEN')
    recovered=source.index('RC6_FAILED_COLD_FIX_FORWARD=GREEN')
    started=source.index('porota_mode_manager.py" simulation')
    assert installed<recovered<started
    assert 'sudo -n python3 "$REPO/'+script+'"' in source


def _context_payload_verifier():
    source = DOCKERFILE.read_text(encoding="utf-8")
    command = "RUN --network=none --mount=type=bind,source=.,target=/rc6-candidate-source,ro python -B - <<'PY'\n"
    assert source.count(command) == 1
    code = source.split(command, 1)[1].split("\nPY\n", 1)[0]
    scope = {"__name__": "test_context_payload"}
    exec(compile(code, "Dockerfile-context-payload-verifier", "exec"), scope)
    return source, scope


def test_all_verified_dashboard_modules_are_explicit_image_inputs():
    source, verifier = _context_payload_verifier()
    modules = (
        "requirements.txt", "requirements.lock.txt",
        "docs/evidence/rc6-fi-paper-sale-sources.json",
        "bg_paper_dashboard.py", "rc6_trader_dashboard/routes.py", "da_dashboard_ux_hf6.py",
        "rc6_annual_instrument_analysis.py",
        "cr_pending_settlement_diagnostics_hf6.py", "eq_dashboard_table_layout_rc6.py",
        "rc6_dashboard_responsive_ux.py", "rc6_family_readiness.py", "o_dashboard.py",
        "cf_intraday_scalping.py",
    )
    # Fail in product-source CI before Docker build if a required input is
    # removed or aliased. This observes the actual checkout, not a fixture
    # manufactured from the required list. Predeploy can mount docs from the
    # runner with a different UID; BuildKit retains its own strict ownership
    # and byte verification against the independent filtered context.
    import stat
    import subprocess
    required = verifier["REQUIRED_CONTEXT_PAYLOADS"]
    for relative in required:
        path = ROOT / relative
        assert not path.is_symlink()
        assert stat.S_ISREG(path.lstat().st_mode), relative
        assert path.resolve() == path, relative
    if (ROOT / ".git").exists():
        raw = subprocess.check_output(
            ["git", "-C", str(ROOT), "ls-tree", "-rz", "HEAD", "--", *required],
            timeout=10,
        )
        tracked = {}
        for item in raw.split(b"\0"):
            if item:
                metadata, path = item.split(b"\t", 1)
                mode, kind, _oid = metadata.split()
                tracked[path.decode("utf-8")] = (mode, kind)
        assert set(tracked) == set(required), "REQUIRED_CONTEXT_PAYLOAD_NOT_TRACKED"
        assert all(mode in (b"100644", b"100755") and kind == b"blob"
                   for mode, kind in tracked.values()), "REQUIRED_CONTEXT_PAYLOAD_GIT_ALIAS"
    # BuildKit independently compares the filtered context with the installed
    # image bytes. Do not duplicate COPY payloads or reimplement .dockerignore.
    assert verifier["REQUIRED_CONTEXT_PAYLOADS"] == modules
    # The canonical Trader route installer replaces the retired Wave8 wrapper.
    assert "from rc6_trader_dashboard.routes import install as install_trader_terminal" in (
        ROOT / "o_dashboard.py"
    ).read_text(encoding="utf-8")
    assert not (ROOT / "zz_wave8_dashboard_live_rc6.py").exists()
    assert source.index("COPY --chown=1000:1000 . .") < source.index("verify_context_payloads(Path(")
    for module in (*modules, "bd_ppi_readonly_guard.py", "c_ppi_client.py"):
        assert not re.search(rf"(?m)^COPY(?: +--[^ ]+)* +{re.escape(module)} +/app/{re.escape(module)}$", source)
    assert verifier["verify_context_payloads"].__kwdefaults__["owner"] == (1000, 1000)


def test_removed_provider_comparison_is_not_a_packaged_runtime_module():
    # The old ON comparator had no consumers and depended on a retired
    # provider as its identity authority. It must not return to COPY . .
    assert not (DOCKERFILE.parent / "rc6_on_validation.py").exists()
    _, verifier = _context_payload_verifier()
    assert "rc6_on_validation.py" not in verifier["REQUIRED_CONTEXT_PAYLOADS"]


def test_context_payload_verifier_rejects_tampered_missing_aliased_or_wrong_owner(tmp_path):
    import os
    import pytest

    _, verifier = _context_payload_verifier()
    runtime, candidate = tmp_path / "image", tmp_path / "context"
    files = verifier["REQUIRED_CONTEXT_PAYLOADS"]
    verify = verifier["verify_context_payloads"]
    for root in (runtime, candidate):
        for name in files:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(("exact:" + name).encode())
    owner = (os.geteuid(), os.getegid())
    verify(runtime, candidate, owner=owner)
    with pytest.raises(ValueError, match="CONTEXT_PAYLOAD_OWNERSHIP"):
        verify(runtime, candidate, owner=(owner[0]+1, owner[1]))
    actual = runtime / "cf_intraday_scalping.py"
    expected = candidate / "cf_intraday_scalping.py"
    original = actual.read_bytes()
    actual.write_bytes(b"x" + original[1:])  # same-size corruption
    with pytest.raises(ValueError, match="CONTEXT_PAYLOAD_BYTES_CHANGED"):
        verify(runtime, candidate, owner=owner)
    actual.unlink()
    with pytest.raises(FileNotFoundError):
        verify(runtime, candidate, owner=owner)
    actual.symlink_to(expected)  # identical bytes are insufficient custody
    with pytest.raises(ValueError, match="CONTEXT_PAYLOAD_ALIAS"):
        verify(runtime, candidate, owner=owner)
    actual.unlink()
    actual.write_bytes(original)
    expected.unlink()
    with pytest.raises(FileNotFoundError):
        verify(runtime, candidate, owner=owner)


def test_final_image_app_ownership_is_set_at_copy_not_recursive_payload_copy():
    runtime = DOCKERFILE.read_text(encoding="utf-8").rsplit("\nFROM ", 1)[1]
    app_copies = [line for line in runtime.splitlines()
                  if line.startswith("COPY ") and
                  (line.split()[-1] in (".", "./", "/app") or line.split()[-1].startswith("/app/"))]
    assert len(app_copies) == 2
    assert all("--chown=1000:1000" in line.split() for line in app_copies)
    assert "COPY --chown=1000:1000 . ." in app_copies
    assert "COPY --chown=1000:1000 --from=rc6-json-bound-build /out/_rc6_json_bound.so /app/_rc6_json_bound.so" in app_copies
    assert "COPY _rc6_json_bound.c /src/_rc6_json_bound.c" in DOCKERFILE.read_text(encoding="utf-8")
    assert "import rc6_json_codec as codec; n=codec._native_json_bound" in runtime
    assert not re.search(r"(?m)chown -R[^\n]*\s/app(?:\s|$)", runtime)
    assert "find -P /app -xdev -type d" in runtime
    assert "-exec chown --no-dereference 1000:1000 {} +" in runtime
    assert 'bad="$(find -P /app -xdev' in runtime and 'test -z "$bad"' in runtime
    assert 'test "$(id -u botuser):$(id -g botuser)" = "1000:1000"' in runtime
    assert "chown -R botuser:botuser /home/botuser" in runtime
    assert "USER botuser" in runtime


def test_exact_image_declares_and_verifies_local_ssh_keygen_test_tool_without_server():
    # The governed suite executes a real synthetic Ed25519 private/public
    # derivation. Its local CLI must be present in the exact tested image,
    # without installing a daemon or relaxing the existing integration case.
    runtime = DOCKERFILE.read_text(encoding="utf-8").rsplit("\nFROM ", 1)[1]
    packages = re.search(r"(?m)^RUN apt-get update && apt-get install -y --no-install-recommends ([^\\\n]+)\\$", runtime)
    assert packages, "EXACT_IMAGE_TEST_TOOLS_DECLARATION_MISSING"
    assert set(packages.group(1).split()) == {"binutils", "git", "openssh-client"}
    assert "assert shutil.which('ssh-keygen') == '/usr/bin/ssh-keygen'" in runtime
    assert "assert not Path('/usr/sbin/sshd').exists()" in runtime


def test_contract_reconciliation_reuses_the_immutable_candidate_image():
    source = _deploy()
    promote = source[source.index("- name: Promote exact frozen candidate and verify"):]
    assert 'gunzip -c "$REMOTE_DIR/porota-predeploy-image.tar.gz" | sudo -n docker load' in promote
    assert '--entrypoint python "$RUNTIME_IMAGE_ID" ck_contract_evidence_runner_hf6.py' in promote
    assert not re.search(r"(?m)^\s*(?:sudo -n )?docker build(?:\s|$)", promote)


def test_contract_reconciliation_cannot_race_observer_startup_catalog_refresh():
    source = _deploy()
    stopped = source.index("OBSERVER_PAUSED_FOR_CONTRACT_RECONCILIATION=GREEN")
    contract = source.index('CONTRACT_OUTPUT="$(sudo -n timeout')
    restarted = source.index("OBSERVER_RESTARTED_AFTER_CONTRACT_RECONCILIATION=GREEN")
    checked = source.index('test "$CONTRACT_RC" -eq 0')
    assert stopped < contract < restarted < checked


def test_late_verification_uses_retained_stable_image_tag():
    source = _deploy()
    assert 'STABLE_IMAGE="porota-trading-bot:17.0.0-rc6"' in source
    assert 'sudo -n docker tag "$FROZEN_IMAGE" "$STABLE_IMAGE"' in source
    assert '--pull never' in source
    assert 'docker image rm "$STABLE_IMAGE"' not in source


def test_contract_runner_uses_host_timeout_and_python_entrypoint():
    import yaml
    from scripts.rc6_native_soak import SOAK_TIMEOUT_SECONDS
    source = _deploy()
    assert 'sudo -n timeout --signal=TERM --kill-after=10 1200 sudo -n docker run' in source
    assert '--name "$CONTRACT_NAME"' in source
    assert '-e POROTA_CONTRACT_REMOTE_V1_POLICY=REUSE_RECENT_COMPLETED' in source
    contract_block = source[source.index('CONTRACT_NAME="porota-deploy-contract-'):]
    assert contract_block.index('CONTRACT_LIFECYCLE="$(sudo -n python3') < contract_block.index('quiescence start observer')
    assert 'docker start porota_production_observer' not in contract_block
    assert 'docker stop porota_production_observer' not in contract_block
    assert source.index('CONTRACT_ORPHAN_RC=$?') < source.index('RECOVERY_RC=$?')
    job = yaml.safe_load(source)['jobs']['promote']
    # The parent covers bounded local v2 and native acceptance.
    mandatory_seconds = 1200 + SOAK_TIMEOUT_SECONDS
    assert job['timeout-minutes'] * 60 > mandatory_seconds
    assert '--entrypoint python "$RUNTIME_IMAGE_ID" ck_contract_evidence_runner_hf6.py' in source
    assert '--entrypoint timeout' not in source


def test_predeploy_publishes_only_declared_verified_native_receipts():
    import yaml
    workflow=yaml.safe_load(_predeploy())
    steps=workflow['jobs']['artifact-gate']['steps']
    upload=next(step for step in steps if step.get('name')=='Upload predeploy evidence')
    # Native evidence is untrusted container output until the exact receipt
    # gate accepts it. Whole-directory upload can include injected files.
    paths={line.strip() for line in upload['with']['path'].splitlines()}
    native={p for p in paths if 'porota-native-sizing-evidence/' in p}
    assert len(native)==13
    assert all('/payload/' in p and '*' not in p and not p.endswith('/') for p in native)
    assert '${{ runner.temp }}/porota-native-sizing-evidence/payload/native-bound.xml' in native
    assert '${{ runner.temp }}/porota-native-sizing-evidence/payload/session/stress.json' in native
    assert '${{ runner.temp }}/porota-native-sizing-evidence/payload/cadence/cadence-legacy.json' in native
    assert upload['if']=="${{ always() && steps.rc6_artifact_gate.outcome == 'success' }}"


def test_host_stress_and_its_second_owner_go_are_absent_from_promotion():
    import yaml
    source = _deploy()
    steps = yaml.safe_load(source)['jobs']['promote']['steps']
    assert all(step.get('id') != 'stress' for step in steps)
    assert all('stress' not in step.get('name', '').lower() for step in steps)
    assert 'RC6_HOST_STRESS_MODE' not in source
    assert 'RC6_624_APPROVE_DEPLOY_WITH_HOST_STRESS_DEFERRED' not in source
    assert 'RC6_A151_OWNER_DEFERRED_ID' not in source
    assert 'scripts/rc6_postdeploy_stress_host.py' not in source
    assert 'RC6_624_EXACT_DEPLOY_AND_COLD2_AUTHORIZATION=GREEN' in source
    assert 'native-ten-generation-soak.json' in source


def test_native_proof_fails_closed_on_unreadable_evidence_without_elevation():
    import yaml
    steps=yaml.safe_load(_predeploy())['jobs']['artifact-gate']['steps']
    names=[step.get('name') for step in steps]
    name='Reclaim native proof evidence for artifact publication'
    assert name not in names, 'PRIVILEGED_NATIVE_RECLAIM_UNAUTHORIZED'
    proof=names.index('Exact image native sizing and generated catalog proof')
    verify=names.index('Verify required published native evidence')
    upload=names.index('Upload predeploy evidence')
    assert proof < verify < upload
    assert 'REQUIRED_PREDEPLOY_EVIDENCE_UNREADABLE' in steps[verify]['run']
    assert 'REQUIRED_PREDEPLOY_EVIDENCE_ALIASED' in steps[verify]['run']
    sandbox=steps[proof]['run']
    assert '--user 1000:1000' in sandbox and '--read-only' in sandbox
    assert '--cap-drop ALL' in sandbox and '--security-opt no-new-privileges' in sandbox
    assert 'mkdir -m 700 -- "$rc6_native_root"' in sandbox
    assert '-v "$RUNNER_TEMP/porota-native-sizing-evidence/payload:/proof"' in sandbox
    assert 'chmod 777 -- "$rc6_native_root"' not in sandbox
    assert 'sudo ' not in _predeploy()


def test_sector_map_and_multisource_helpers_are_immutable_deploy_inputs():
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths

    artifacts = ["POROTA_SECTOR_MAP_V1.csv", "rc6_multisource_discovery.py", "rc6_iol_family_reference.py"]
    assert select_bundle_paths(artifacts) == sorted(artifacts)


def test_iol_fail_safe_contract_is_packaged_and_migrated_before_runtime_audit():
    from scripts.porota_build_deploy_bundle_v2 import select_bundle_paths

    migrator = "scripts/rc6_iol_reference_contract_migrate.py"
    assert select_bundle_paths([migrator]) == [migrator]

def test_deploy_scope_rejects_watchlist_as_universe_authority():
    observer = (ROOT / "bf_production_paper_observer.py").read_text(encoding="utf-8")
    assert "DISCOVERY_SEEDS = {}" in observer
    assert "WATCHLIST_PATH.read_text" not in observer
    assert "from rc6_multisource_discovery import" in observer

def test_live_safety_checks_do_not_use_heavy_quick_check():
    source = _deploy()
    fast = source[source.index('POST_STATE=""'):source.index('CONTRACT_OUTPUT=')]
    assert "PRAGMA quick_check" not in fast
    assert "PRAGMA query_only=ON" in fast
    assert "POST_STATE_HOST_READONLY_ATTEMPT" in fast
    assert 'test "$POST_STATE" = "STATE_FAST|PRODUCTION_PAPER|0"' in fast
    assert "POST_SQLITE_QUICK_CHECK=DEFERRED_TO_CONTRACT_RUNNER" in source


def test_sector_map_runtime_verifier_keeps_stdin_attached():
    source = _deploy()
    assert '--entrypoint python -i "$RUNTIME_IMAGE_ID" - <<\'PY\'' in source
    assert "OPERATIONAL_SCOPE=ALL_CONTRACT_FAMILIES" in source


def test_history_cutoff_repair_is_decoupled_from_code_deploy():
    source = _deploy()
    policy = POLICY.read_text(encoding="utf-8")
    assert "rc6_history_cutoff_repair_once.py" not in source
    assert "RC6_HISTORY_ALLOW_PPI_GAP_REPAIR" not in source
    assert "strategy: FIX_FORWARD_ONLY" in policy
    assert "rollback_allowed: false" in policy
    assert not (ROOT / ".github/workflows/deploy.yml").exists()
    assert not (ROOT / ".github/workflows/rc6-pr69-isolated-transactional-deploy-20260915.yml").exists()


def test_runtime_audit_outer_budget_covers_measured_route_cycle():
    source = _deploy()
    assert source.count('docker exec "$DASHBOARD_CID" timeout 300') == 2


def test_deploy_v2_fails_closed_without_two_parent_promotion_merge():
    source = _deploy()
    assert 'if [ "${#PARTS[@]}" -ne 3 ]; then' in source
    assert "POROTA_DEPLOY_V2_PROMOTION_COMMIT_INVALID=RED" in source
    assert "requires a two-parent merge commit" in source
    assert "exit 31" in source
    assert 'CANDIDATE_SHA="${PARTS[2]}"' in source

def test_zero_known_error_output_path_is_writable_by_dashboard_runtime_before_audit():
    source = _deploy()
    prepared = source.index('AUDIT_HOST_DIR="$REPO/data/deploy"')
    audited = source.index('AUDIT_OUTPUT="$(sudo -n docker exec "$DASHBOARD_CID" timeout 300')
    assert prepared < audited
    assert 'AUDIT_UID="$(sudo -n docker exec "$DASHBOARD_CID" id -u)"' in source
    assert 'AUDIT_GID="$(sudo -n docker exec "$DASHBOARD_CID" id -g)"' in source
    assert 'install -d -o "$AUDIT_UID" -g "$AUDIT_GID" -m 0750 "$AUDIT_HOST_DIR"' in source
    assert "-name 'zero-known-error-*.json'" in source
    assert 'test "$AUDIT_HOST_STAT" = "$AUDIT_UID:$AUDIT_GID|750"' in source
    assert 'docker exec "$DASHBOARD_CID" test -w /app/data/deploy' in source
    assert "RC6_ZERO_KNOWN_ERROR_OUTPUT_PATH_WRITABLE=GREEN" in source

def test_deploy_waits_boundedly_for_scalping_recovery_before_immediate_audit():
    source = _deploy()
    baseline = source.index("RC6_POST_RECONCILIATION_RESTART_BASELINE=")
    stabilized = source.index("RC6_SCALPING_STABILIZATION=GREEN")
    audited = source.index('AUDIT_OUTPUT="$(sudo -n docker exec "$DASHBOARD_CID" timeout 300')
    assert baseline < stabilized < audited
    assert "SCALPING_STABILIZATION_SECONDS=420" in source
    assert "SCALPING_STABILIZATION_POLL_SECONDS=15" in source
    assert 'SCALPING_STABILIZATION_STARTED_AT="$(date -u' in source
    assert 'healthy_state=state in ("RUNNING","WAITING_MARKET")' in source
    assert "post_gate_heartbeat=dt >= started" in source
    assert "healthy=(healthy_state and failed==0 and 0 <= age <= 300" in source
    assert "and post_gate_heartbeat" in source
    assert 'test "$OBSERVER_RESTART_NOW" = "$OBSERVER_RESTART_BASE"' in source
    assert 'test "$DASHBOARD_RESTART_NOW" = "$DASHBOARD_RESTART_BASE"' in source
    assert 'test "$SCALPING_STABILIZED" = true' in source
    stabilization = source[source.index("SCALPING_STABILIZATION_SECONDS=420"):stabilized]
    assert 'state=="DEGRADED"' not in stabilization
    assert "docker restart" not in stabilization
    assert "docker stop" not in stabilization


def test_deploy_stability_fails_on_any_runtime_container_restart():
    source = _deploy()
    assert "OBSERVER_RESTART_BASE=" in source
    assert "DASHBOARD_RESTART_BASE=" in source
    assert "RC6_POST_RECONCILIATION_RESTART_BASELINE=" in source
    assert 'test "$OBSERVER_RESTART_BASE" = 0' in source
    assert 'test "$DASHBOARD_RESTART_BASE" = 0' in source
    assert "RC6_STABILITY_RESTART_BASELINE=" in source
    assert 'test "$OBSERVER_RESTART_NOW" = "$OBSERVER_RESTART_BASE"' in source
    assert 'test "$DASHBOARD_RESTART_NOW" = "$DASHBOARD_RESTART_BASE"' in source
    assert source.index("OBSERVER_RESTART_BASE=") < source.index("BOOTSTRAP_")
    assert source.index("OBSERVER_RESTART_BASE=") < source.index("for cycle in 1 2 3; do")
    assert source.index('test "$OBSERVER_RESTART_NOW" = "$OBSERVER_RESTART_BASE"') < source.index('echo "RC6_ZERO_KNOWN_ERROR_STABILITY_$cycle=GREEN"')



def test_deploy_has_lightweight_exit139_soak_after_full_audits():
    source = _deploy()
    assert "for cycle in 1 2 3; do" in source
    assert "for soak in 1 2 3 4 5; do" in source
    assert "RC6_EXIT139_SOAK=GREEN" in source
    soak = source.index('SOAK_START_UTC="$(date -u +%Y-%m-%dT%H:%M:%SZ)"')
    assert soak < source.index("for soak in 1 2 3 4 5; do")
    final = source.index('RECENT_CRITICAL="$({', soak)
    assert source.index('echo "RC6_EXIT139_SOAK=GREEN"', soak) < final
    assert 'docker logs --since "$SOAK_START_UTC" "$OBSERVER_CID"' in source[final:]
    assert 'docker logs --since "$SOAK_START_UTC" "$DASHBOARD_CID"' in source[final:]
    assert 'test -z "$RECENT_CRITICAL"' in source[final:]
    assert 'test "$OBSERVER_RESTART_SOAK" = "$OBSERVER_RESTART_BASE"' in source
    assert 'test "$DASHBOARD_RESTART_SOAK" = "$DASHBOARD_RESTART_BASE"' in source


def test_preopen_failure_preserves_diagnostics_before_fail_closed_exit():
    source = _deploy()
    start = source.index("for phase in T_MINUS_45 T_MINUS_10; do")
    end = source.index("# Observe several worker/dashboard refresh cycles", start)
    block = source[start:end]
    assert "set +e" in block
    assert "PREOPEN_RC=$?" in block
    assert "set -e" in block
    assert 'echo "$PREOPEN_OUTPUT"' in block
    assert 'RC6_PREOPEN_${phase}=RED|RC=$PREOPEN_RC' in block
    assert 'exit "$PREOPEN_RC"' in block
    assert block.index('echo "$PREOPEN_OUTPUT"') < block.index('exit "$PREOPEN_RC"')
    # The strict result parser replaces GREEN-only grep without weakening
    # process diagnostics or calendar/readiness validation (see its 13 tests).
    assert 'printf \'%s\\n\' "$PREOPEN_OUTPUT" |' in block
    assert '"$REPO/scripts/rc6_deploy_preopen_gate.py"' in block
    assert '--phase "$phase" --return-code "$PREOPEN_RC"' in block
    assert 'grep -Fq \'"status": "GREEN"\'' not in block
    assert 'RC6_PREOPEN_${phase}=RESULT_ACCEPTED' in block


def test_deploy_reclaims_own_transient_artifacts_before_preopen_disk_gate():
    source = _deploy()
    immediate = source.index('RC6_ZERO_KNOWN_ERROR_IMMEDIATE=GREEN')
    reclaim = source.index('RC6_PREOPEN_SAFE_RECLAIM=GREEN')
    preopen = source.index('for phase in T_MINUS_45 T_MINUS_10; do')
    assert immediate < reclaim < preopen
    block = source[immediate:preopen]
    assert 'rm -f "$REMOTE_DIR/porota-predeploy-image.tar.gz" "$REMOTE_DIR/porota-deploy-bundle-v2.tgz"' in block
    assert 'rm -rf "$STAGE"' in block
    assert "rc6-disk-housekeeping-v1.json" in block
    assert "post_cleanup_min_free_bytes" in block
    assert 'test "$DISK_PREOPEN_AFTER_SAFE_RECLAIM" -ge "$POST_CLEANUP_MIN_FREE"' in block


def test_deploy_records_byma_source_alert_without_network_before_dry_preopen():
    source = _deploy()
    refresh = source.index('RC6_BYMA_MORNING_REFRESH=AMBER')
    preopen = source.index('for phase in T_MINUS_45 T_MINUS_10; do')
    assert refresh < preopen
    block = source[source.index('RC6_PREOPEN_SAFE_RECLAIM=GREEN'):preopen]
    assert 'PROVIDER_REFRESH_DEFERRED_TO_INDEPENDENT_TIMER' in block
    assert 'python3 "$REPO/scripts/rc6_byma_morning_pipeline.py"' not in block

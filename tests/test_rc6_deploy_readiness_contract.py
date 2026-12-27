from pathlib import Path


PROMOTE = Path(".github/workflows/porota-deploy-v2-promote.yml")
PREDEPLOY = Path(".github/workflows/porota-predeploy-v2.yml")


def test_deploy_requires_a_fresh_observer_heartbeat_and_candidate_source():
    body = PROMOTE.read_text(encoding="utf-8")
    assert "heartbeat_at" in body
    assert "fresh(last[6],120)" in body
    assert "MARKET_DATA_REQUIRED" in body
    assert "CANDIDATE_SHA" in body
    assert "POROTA_BUILD_ONCE_PROMOTION=GREEN" in body
    assert "POROTA_BUNDLE_INSTALL=GREEN" in body


def test_deploy_bootstraps_compact_daily_views_once_without_reenabling_real_orders():
    body = PROMOTE.read_text(encoding="utf-8")
    assert "for job in validation_projection action4_audit; do" in body
    assert 'timeout 60 python az_maintenance_job.py "$job"' in body
    assert "validation_projection" in body
    assert "REAL_ORDERS_SENT=0 REAL_ORDER_ROUTES=NOT_CALLED" in body


def test_deploy_storage_audit_and_allowlisted_image_retention_are_safe():
    body = PROMOTE.read_text(encoding="utf-8")
    assert "DISK_BEFORE=" in body
    assert "DISK_AFTER=" in body
    assert "SPACE_RECOVERED=" in body
    assert "docker image prune -f" not in body
    assert "docker builder prune -af" not in body
    assert "docker buildx prune -af" not in body
    assert "RC6_UNSCOPED_DOCKER_PRUNE=SKIPPED" in body
    assert "RC6_FINAL_HOSTWIDE_MUTATION=SKIPPED" in body
    assert "PPI_WATCH_UNTOUCHED=GREEN" in body
    assert "docker system prune" not in body
    assert "docker volume prune" not in body
    assert "docker container prune" not in body
    import yaml
    from scripts.rc6_compose_contract_guard import assert_legacy_image_contract
    assert_legacy_image_contract(yaml.safe_load(Path("docker-compose.yml").read_text(encoding="utf-8")))


def test_release_gate_installs_test_dependencies_and_covers_governed_deploy_contracts():
    body = PREDEPLOY.read_text(encoding="utf-8")
    assert "--requirement requirements.lock.txt" in body
    assert "--collect-only" in body
    assert "ops/policy/test-policy.yaml" in body
    assert "POROTA_TEST_DISCOVERED" in body
    assert "POROTA_TEST_EXECUTED" in body
    assert "POROTA_TEST_SKIPPED" in body
    assert "POROTA_TEST_XFAIL" in body
    assert "porota_validate_deploy_artifact.py" in body
    assert "porota_build_deploy_bundle_v2.py" in body
    assert "POROTA_GOVERNED_TESTS=GREEN" in body


def test_new_paper_database_initializes_spot_liquidity_ledger():
    engine = Path("be_paper_engine.py").read_text(encoding="utf-8")
    assert "spot_liquidity.init_schema(self)" in engine


def test_promotion_consumes_frozen_image_without_droplet_rebuild():
    body = PROMOTE.read_text(encoding="utf-8")
    assert "porota-predeploy-image.tar.gz" in body
    assert "docker load" in body
    assert "POROTA_BUILD_ONCE_PROMOTION=GREEN" in body
    assert "docker build " not in body

def test_go_check_keeps_paper_heartbeat_guard_during_bounded_auth_cooldown():
    import re
    body = PROMOTE.read_text(encoding="utf-8")
    observer = Path("bf_production_paper_observer.py").read_text(encoding="utf-8")
    match = re.search(r"COOLDOWN_GO_SECONDS=(\d+)", body)
    assert match is not None
    wait_seconds = int(match.group(1))
    assert wait_seconds >= 900  # scanner's minimum PPI login cooldown
    assert 'LOGIN_COOLDOWN_SECONDS = max(300, int(os.getenv("PPI_LOGIN_COOLDOWN_SECONDS", "900")))' in observer
    assert "paper and heartbeat and last[2]=='COOLDOWN'" in body
    assert "paper and last[2]=='OK' and heartbeat and market_fresh" in body
    assert "GO_CHECK_FAILED_AFTER_COOLDOWN" in body
    assert "timeout 1260 python3" in body
    assert 'RUNTIME_RC=$?' in body and 'test "$RUNTIME_RC" -eq 0' in body

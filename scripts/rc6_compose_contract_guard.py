"""Fast pre-build and same-image source contract for RC6 PAPER.

Compose comments are documentation, never deployment authority. Runtime
behavior is exercised separately in test_porota_runtime_controller,
test_porota_rootless_host and test_rc6_runtime_legacy_launch_guards_20261226.
"""
import argparse
import json
from pathlib import Path

import yaml

from _version import IMAGE

ROOT = Path(__file__).resolve().parents[1]
VERIFIED_IMAGE = "${POROTA_IMAGE_ID:?verified_image_id_required}"
ROLE_COMMANDS = {
    "observer": ["python", "bv_paper_runtime.py"],
    "dashboard": ["python", "o_dashboard.py"],
}


class ComposeContractRed(ValueError):
    """Only fixed contract codes, never untrusted input or private paths."""


def require(condition, reason):
    if not condition:
        raise ComposeContractRed(reason)


def dockerfile_default_command(dockerfile):
    """Read actual final-stage JSON CMD, not a commented example."""
    final_commands = []
    pending = ""
    for line in dockerfile.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # HEALTHCHECK ... \\ followed by CMD on the next physical line
        # remains HEALTHCHECK, not the image's launch command.
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        fields = (pending + line).split(None, 1)
        pending = ""
        instruction = fields[0].upper()
        if instruction == "FROM":
            final_commands = []
        elif instruction in {"CMD", "ENTRYPOINT"}:
            final_commands.append((instruction, fields[1] if len(fields) == 2 else ""))
    require(len(final_commands) == 1 and final_commands[0][0] == 'CMD', 'LEGACY_DEFAULT_COMMAND_INVALID')
    return json.loads(final_commands[0][1])


def assert_legacy_image_contract(legacy):
    services = legacy["services"]
    require(set(services) == {'bot', 'init_permissions'}, 'LEGACY_COMPOSE_ROLES_INVALID')
    for service in services.values():
        require(service['image'] == '${POROTA_IMAGE:-' + IMAGE + '}', 'LEGACY_IMAGE_IDENTITY_INVALID')


def assert_split_contract(legacy, rootless, policy, dockerfile):
    mode = policy["operating_mode"]
    require(mode['required_mode'] == 'PRODUCTION_PAPER', 'PAPER_MODE_REQUIRED')
    require(mode['execution_mode'] == 'SIMULATION', 'PAPER_EXECUTION_REQUIRED')
    require(mode['auxiliary_execution_engine_allowed'] is False, 'AUXILIARY_EXECUTION_ENGINE_BLOCKED_REQUIRED')
    require(mode['counterfactual_schedule'] == 'POSTCLOSE_ONLY', 'COUNTERFACTUAL_POSTCLOSE_ONLY_REQUIRED')
    require(mode['real_trading_allowed'] is False, 'REAL_TRADING_BLOCK_REQUIRED')
    require(type(mode['real_orders_sent_required']) is int and mode['real_orders_sent_required'] == 0, 'REAL_ORDERS_ZERO_REQUIRED')
    deployment = policy["deployment"]
    require(deployment['strategy'] == 'FIX_FORWARD_ONLY', 'FIX_FORWARD_REQUIRED')
    require(deployment['rollback_allowed'] is False, 'ROLLBACK_BLOCK_REQUIRED')
    require(deployment['canonical_predeploy_workflow'] == '.github/workflows/porota-predeploy-v2.yml', "CANONICAL_WORKFLOW_REQUIRED")
    require(deployment['canonical_deploy_workflow'] == '.github/workflows/porota-deploy-v2-promote-production.yml', "CANONICAL_WORKFLOW_REQUIRED")

    # Legacy bot must inherit the image's deliberately denied CMD unchanged.
    # Actual executable denial before I/O is tested separately.
    assert_legacy_image_contract(legacy)
    bot = legacy["services"]["bot"]
    require('command' not in bot and 'entrypoint' not in bot, 'LEGACY_BOOT_OVERRIDE_DENIED')
    require(dockerfile_default_command(dockerfile) == ['python', 'entrypoint.py'], 'LEGACY_DEFAULT_COMMAND_INVALID')

    # Deploy V2 uses the verified immutable image, never a tag/rebuild, and
    # explicitly names two role-specific entrypoints and environments.
    services = rootless["services"]
    require(set(services) == set(ROLE_COMMANDS), 'ROOTLESS_ROLE_SET_INVALID')
    for role, command in ROLE_COMMANDS.items():
        service = services[role]
        require(service['image'] == VERIFIED_IMAGE and 'build' not in service, 'ROOTLESS_IMAGE_CUSTODY_INVALID')
        require(service['command'] == command and 'entrypoint' not in service, 'ROOTLESS_ROLE_COMMAND_INVALID')
        require(service['labels']['io.porota.role'] == role, 'ROOTLESS_ROLE_LABEL_INVALID')
        require(service['labels']['io.porota.project'] == 'rc6', 'ROOTLESS_PROJECT_LABEL_INVALID')
        require(service['env_file'] == [{'path': '${POROTA_ENV_DIR:?private_env_required}/' + role + '.env', 'format': 'raw'}], 'ROOTLESS_ROLE_ENV_INVALID')
        require(service['read_only'] is True, 'ROOTLESS_READONLY_REQUIRED')
        # Fail earlier on the isolation already required by the host's
        # pre-start container inspection. Never wait until image transfer.
        network_mode = service.get('network_mode', '')
        require(service.get('privileged', False) is False and
                service.get('cap_drop') == ['ALL'] and
                service.get('cap_add', []) == [] and
                service.get('security_opt') == ['no-new-privileges:true'] and
                isinstance(network_mode, str) and
                network_mode not in {'host', 'none'} and
                not network_mode.startswith('container:') and
                service.get('pid', '') != 'host' and
                type(service.get('pids_limit')) is int and
                0 < service['pids_limit'] <= 512 and
                service.get('user') == '0:0' and
                service.get('working_dir') == '/app' and
                service.get('init') is True, 'ROOTLESS_ISOLATION_REQUIRED')
        # Mode/capability values are pinned by host-generated role env.
        env = service.get("environment", {})
        require(isinstance(env, dict) and (not set(env) & {'DASHBOARD_OPERATION_MODE', 'EXECUTION_MODE', 'REAL_ORDER_CAPABILITY', 'ALLOW_REAL_ORDERS'}), 'ROOTLESS_MODE_OVERRIDE_DENIED')
    require(services['observer'].get('ports', []) == [], 'OBSERVER_PORT_BOUNDARY_REQUIRED')
    require(services['dashboard']['ports'] == ['127.0.0.1:8000:8000'], 'DASHBOARD_LOOPBACK_REQUIRED')


def source_contract(root=ROOT):
    root = Path(root)
    documents = [yaml.safe_load((root / path).read_text(encoding="utf-8")) for path in
                 ("docker-compose.yml", "compose.rootless.yml", "ops/policy/porota-policy.yaml")]
    return (*documents, (root / "Dockerfile").read_text(encoding="utf-8"))


def assert_repository_split_contract(root=ROOT):
    root = Path(root)
    governance = yaml.safe_load((root / "ops/policy/test-policy.yaml").read_text(encoding="utf-8"))
    require(governance["test_governance"]["brittle_assertions"]["config_prose_as_behavioral_contract_allowed"] is False,
            "CONFIG_PROSE_CONTRACT_DENIED_REQUIRED")
    assert_split_contract(*source_contract(root))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        assert_repository_split_contract(args.repo_root)
    except ComposeContractRed as failure:
        print("RC6_COMPOSE_CONTRACT=RED|reason=" + str(failure))
        return 2
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, yaml.YAMLError):
        # Never emit raw YAML, path, environment, credentials or traceback.
        print("RC6_COMPOSE_CONTRACT=RED|reason=COMPOSE_CONTRACT_INPUT_INVALID")
        return 2
    print("RC6_COMPOSE_CONTRACT=GREEN|scope=SOURCE_ONLY|runtime=NO_VERIFICADO")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

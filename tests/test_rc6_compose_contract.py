"""Regression for #1718: prose cannot certify or veto the machine contract."""
import copy
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from scripts.rc6_compose_contract_guard import ComposeContractRed, assert_split_contract, assert_legacy_image_contract, source_contract

ROOT = Path(__file__).resolve().parents[1]


def test_arbitrary_compose_prose_does_not_affect_release_contract():
    def rewrite(path):
        text = (ROOT / path).read_text(encoding="utf-8")
        return "# New explanation: no historical prose marker is authority.\n" + "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("#")) + "\n"
    documents = [yaml.safe_load(rewrite(path)) for path in
                 ("docker-compose.yml", "compose.rootless.yml", "ops/policy/porota-policy.yaml")]
    assert_split_contract(*documents, rewrite("Dockerfile"))


@pytest.mark.parametrize("mutation, reason", [
    (lambda services: services.pop("dashboard"), "ROOTLESS_ROLE_SET_INVALID"),
    (lambda services: services.update(bot=services["observer"]), "ROOTLESS_ROLE_SET_INVALID"),
    (lambda services: services["observer"].update(command=["python", "bf_production_paper_observer.py"]), "ROOTLESS_ROLE_COMMAND_INVALID"),
    (lambda services: services.update(shadow=services["observer"]), "ROOTLESS_ROLE_SET_INVALID"),
    (lambda services: services["dashboard"].update(image="porota-trading-bot:latest"), "ROOTLESS_IMAGE_CUSTODY_INVALID"),
    (lambda services: services["observer"].update(build="."), "ROOTLESS_IMAGE_CUSTODY_INVALID"),
    (lambda services: services["observer"]["labels"].update({"io.porota.role": "shadow"}), "ROOTLESS_ROLE_LABEL_INVALID"),
    (lambda services: services["dashboard"].update(env_file=services["observer"]["env_file"]), "ROOTLESS_ROLE_ENV_INVALID"),
    (lambda services: services["observer"].update(environment={"EXECUTION_MODE": "REAL"}), "ROOTLESS_MODE_OVERRIDE_DENIED"),
    (lambda services: services["dashboard"].update(ports=["0.0.0.0:8000:8000"]), "DASHBOARD_LOOPBACK_REQUIRED"),
])
def test_old_prose_cannot_save_invalid_rootless_machine_contract(mutation, reason):
    legacy, rootless, policy, dockerfile = source_contract()
    bad = copy.deepcopy(rootless)
    mutation(bad["services"])
    old_prose = "# Legacy monolithic stack\n# PRODUCTION_PAPER usa el runtime split\n"
    bad = yaml.safe_load(old_prose + yaml.safe_dump(bad))
    with pytest.raises(ComposeContractRed, match=reason):
        assert_split_contract(legacy, bad, policy, dockerfile)


@pytest.mark.parametrize("section, change, reason", [
    ("operating_mode", {"required_mode": "SANDBOX"}, "PAPER_MODE_REQUIRED"),
    ("operating_mode", {"execution_mode": "REAL"}, "PAPER_EXECUTION_REQUIRED"),
    ("operating_mode", {"auxiliary_execution_engine_allowed": True}, "AUXILIARY_EXECUTION_ENGINE_BLOCKED_REQUIRED"),
    ("operating_mode", {"counterfactual_schedule": "OPEN"}, "COUNTERFACTUAL_POSTCLOSE_ONLY_REQUIRED"),
    ("operating_mode", {"real_trading_allowed": True}, "REAL_TRADING_BLOCK_REQUIRED"),
    ("operating_mode", {"real_orders_sent_required": True}, "REAL_ORDERS_ZERO_REQUIRED"),
    ("operating_mode", {"real_orders_sent_required": 1}, "REAL_ORDERS_ZERO_REQUIRED"),
    ("deployment", {"strategy": "ROLLBACK"}, "FIX_FORWARD_REQUIRED"),
    ("deployment", {"rollback_allowed": True}, "ROLLBACK_BLOCK_REQUIRED"),
])
def test_wrong_policy_mode_or_release_safety_fails_independently_of_comments(section, change, reason):
    legacy, rootless, policy, dockerfile = source_contract()
    policy[section].update(change)
    with pytest.raises(ComposeContractRed, match=reason):
        assert_split_contract(legacy, rootless, policy, dockerfile)


@pytest.mark.parametrize("bad_image", ["porota-trading-bot:rc4-test-ready1", "porota-trading-bot:latest",
                                       "${POROTA_IMAGE:-porota-trading-bot:rc4-test-ready1}"])
def test_legacy_image_fallback_cannot_be_certified_by_comment(bad_image):
    legacy, _, _, _ = source_contract()
    legacy["services"]["bot"]["image"] = bad_image
    # Preserve correct-looking version in prose, but mutate the real service.
    changed = yaml.safe_load("# porota-trading-bot:17.0.0-rc6\n" + yaml.safe_dump(legacy))
    with pytest.raises(ComposeContractRed, match="LEGACY_IMAGE_IDENTITY_INVALID"):
        assert_legacy_image_contract(changed)


def test_legacy_compose_cannot_override_denied_default_boot():
    legacy, rootless, policy, dockerfile = source_contract()
    legacy["services"]["bot"]["command"] = ["python", "j_main.py"]
    with pytest.raises(ComposeContractRed, match="LEGACY_BOOT_OVERRIDE_DENIED"):
        assert_split_contract(legacy, rootless, policy, dockerfile)
    del legacy["services"]["bot"]["command"]
    bad = dockerfile + '\n# CMD ["python", "entrypoint.py"]\nCMD ["python", "j_main.py"]\n'
    with pytest.raises(ComposeContractRed, match="LEGACY_DEFAULT_COMMAND_INVALID"):
        assert_split_contract(legacy, rootless, policy, bad)


def _early_gate_fixture(tmp_path):
    for relative in ("docker-compose.yml", "compose.rootless.yml", "Dockerfile",
                     "ops/policy/porota-policy.yaml", "ops/policy/test-policy.yaml"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / relative).read_bytes())
    return tmp_path


def _early_gate(root):
    # -O must not suppress the production gate. No provider, Docker, DB or
    # runtime dependency is needed for this exact pre-build invocation.
    return subprocess.run([sys.executable, "-O", "-B", "-m", "scripts.rc6_compose_contract_guard",
                           "--repo-root", str(root)], cwd=ROOT, capture_output=True, text=True, timeout=10)


def test_early_gate_passes_actual_contract_and_rejects_comment_forgery(tmp_path):
    root = _early_gate_fixture(tmp_path)
    good = _early_gate(root)
    assert good.returncode == 0 and good.stderr == ""
    assert good.stdout == "RC6_COMPOSE_CONTRACT=GREEN|scope=SOURCE_ONLY|runtime=NO_VERIFICADO\n"
    target = root / "compose.rootless.yml"
    modified = yaml.safe_load(target.read_text())
    modified["services"].pop("dashboard")
    target.write_text("# PRODUCTION_PAPER usa el runtime split\n" + yaml.safe_dump(modified))
    bad = _early_gate(root)
    assert bad.returncode == 2 and bad.stderr == ""
    assert bad.stdout == "RC6_COMPOSE_CONTRACT=RED|reason=ROOTLESS_ROLE_SET_INVALID\n"


@pytest.mark.parametrize("kind", ["wrong_policy", "malformed", "missing"])
def test_early_gate_governance_is_fail_closed_and_sanitized(tmp_path, kind):
    root = _early_gate_fixture(tmp_path)
    target = root / "ops/policy/test-policy.yaml"
    if kind == "wrong_policy":
        target.write_text(target.read_text().replace("config_prose_as_behavioral_contract_allowed: false",
                                                     "config_prose_as_behavioral_contract_allowed: true"))
        expected = "CONFIG_PROSE_CONTRACT_DENIED_REQUIRED"
    elif kind == "malformed":
        target.write_text("untrusted: [PRIVATE_SECRET_TOKEN")
        expected = "COMPOSE_CONTRACT_INPUT_INVALID"
    else:
        target.unlink()
        expected = "COMPOSE_CONTRACT_INPUT_INVALID"
    result = _early_gate(root)
    assert result.returncode == 2 and result.stderr == ""
    assert result.stdout == f"RC6_COMPOSE_CONTRACT=RED|reason={expected}\n"
    assert "PRIVATE_SECRET_TOKEN" not in result.stdout


def test_prebuild_calls_exact_shared_guard_before_any_image_build():
    workflow = yaml.load((ROOT / ".github/workflows/porota-predeploy-v2.yml").read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["artifact-gate"]["steps"]
    names = [step["name"] for step in steps]
    source = names.index("Verify source, PAPER policy and tracked credentials")
    assert source < names.index("Build candidate exactly once")
    command = steps[source]["run"]
    assert "set -Eeuo pipefail" in command and "continue-on-error" not in steps[source]
    assert command.count("python3 -B -m scripts.rc6_compose_contract_guard --repo-root .") == 1
    assert command.index("python3 -B -m scripts.rc6_compose_contract_guard") < command.index("python3 -B scripts/porota_secret_scan.py")
    assert steps[source]["if"] == "steps.impact.outputs.classification == 'APPLICATION_RELEASE'"

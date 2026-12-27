"""No obsolete direct CLI may acquire provider evidence or mutate a host."""
from pathlib import Path
import importlib
import json
import logging
import os
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
DENIED = "POROTA_PPI_HISTORICAL_ENTRYPOINT=RETIRED|automatic_go=NO"


def forbidden(*args, **kwargs):
    pytest.fail("retired entrypoint attempted input, local mutation, or network")


def test_retired_hf6_scraper_denies_before_credentials_or_session(monkeypatch, capsys):
    import cn_ppi_authenticated_family_scraper_hf6 as scraper
    monkeypatch.setattr(scraper.requests, "Session", forbidden)
    class NoInput:
        read = forbidden
    class NoSession:
        get = forbidden
        post = forbidden
    monkeypatch.setattr(sys, "stdin", NoInput())
    monkeypatch.setattr(scraper, "_decode_credentials", forbidden)
    assert scraper.main() == 2
    assert capsys.readouterr().out.strip() == DENIED
    for invoke in (lambda: scraper.collect("PRIVATE_TEST_INPUT"),
                   lambda: scraper._fingerprint_payload(NoSession()),
                   lambda: scraper._manifest_routes(NoSession())):
        with pytest.raises(RuntimeError, match="POROTA_PPI_HISTORICAL_ENTRYPOINT_RETIRED"):
            invoke()


@pytest.mark.parametrize("module", [
    "rc6_trusted_browser_contract_collector", "rc6_contract_dom_collector",
])
def test_retired_browser_cli_denies_before_any_profile_path_or_output(module, monkeypatch, capsys):
    collector = importlib.import_module(module)
    monkeypatch.setattr(collector, "Path", forbidden)
    monkeypatch.setattr(sys, "argv", [module, "--profile", "PRIVATE_PROFILE",
                                      "--output", "PRIVATE_OUTPUT", "--jobs", "ALL"])
    assert collector.main() == 2
    assert capsys.readouterr().out.strip() == DENIED


@pytest.mark.parametrize("script", [
    "scripts/porota_ppi_authenticated_all_families_hf6.sh",
    "scripts/porota_contract_patch_finalize_hf6.sh",
])
def test_retired_shell_denies_before_external_commands(script, tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "external_command_attempted"
    # Even if regression restores obsolete shell code, it can only reach
    # local stubs, never real network, Docker, sudo, or credential helpers.
    names = ("docker", "sudo", "curl", "git", "systemd-creds", "tee", "install",
             "date", "cat", "mktemp", "chmod", "mkdir", "rm", "tar", "python", "python3")
    for name in names:
        path = fake_bin / name
        path.write_text("#!/bin/sh\nprintf called > \"$MARKER\"\nexit 99\n")
        path.chmod(0o700)
    env = {"PATH": str(fake_bin), "HOME": str(tmp_path), "MARKER": str(marker)}
    result = subprocess.run(["/bin/bash", str(ROOT / script)], env=env, cwd=tmp_path,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 2 and result.stdout == "" and result.stderr.strip() == DENIED
    assert not marker.exists()


def test_benchmark_live_cli_denies_before_input_or_output(monkeypatch, tmp_path, capsys):
    from scripts import rc6_ppi_capacity_benchmark as cli
    monkeypatch.setattr(cli, "read_json", forbidden)
    monkeypatch.setenv("PPI_API_KEY", "PRIVATE_FIXTURE_VALUE")
    monkeypatch.setenv("PPI_API_SECRET", "PRIVATE_FIXTURE_VALUE")
    monkeypatch.setenv("POROTA_RC6_MARKET_PROVIDER", "PPI")
    output = tmp_path / "never-written.json"
    assert cli.main(["--output", str(output), "--candidates", "not-read.json"]) == 2
    assert capsys.readouterr().err.strip() == DENIED
    assert list(tmp_path.iterdir()) == []


def test_benchmark_offline_review_contract_is_preserved(tmp_path, capsys):
    from scripts import rc6_ppi_capacity_benchmark as cli
    report, output = tmp_path / "archive.json", tmp_path / "review.json"
    report.write_text("{}")
    assert cli.main(["--validate-report", str(report), "--output", str(output)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["automatic_activation"] is False and receipt["runtime_modified"] is False
    assert json.loads(output.read_text())["status"] == receipt["status"]
    assert output.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("outcome", ["success", "invalid_json", "output_exists"])
@pytest.mark.parametrize("caller_level", [logging.NOTSET, logging.INFO])
def test_benchmark_offline_never_mutes_independent_warnings(
        tmp_path, monkeypatch, caplog, caller_level, outcome):
    from scripts import rc6_ppi_capacity_benchmark as cli
    report, output = tmp_path / "archive.json", tmp_path / "review.json"
    report.write_text("{ deliberately-invalid" if outcome == "invalid_json" else "{}")
    if outcome == "output_exists":
        output.write_text("preserve-existing-output")
    previous = logging.root.manager.disable
    read_json = cli.read_json
    logger = logging.getLogger("paper_runtime")

    def read_with_independent_warning(*args, **kwargs):
        logger.warning("PAPER_INDEPENDENT_WARNING_DURING_OFFLINE_REVIEW")
        return read_json(*args, **kwargs)

    monkeypatch.setattr(cli, "read_json", read_with_independent_warning)
    try:
        logging.disable(caller_level)
        with caplog.at_level(logging.WARNING, logger="paper_runtime"):
            args = ["--validate-report", str(report), "--output", str(output)]
            if outcome == "success":
                assert cli.main(args) == 0
            else:
                with pytest.raises(ValueError if outcome == "invalid_json" else FileExistsError):
                    cli.main(args)
            logger.warning("PAPER_INDEPENDENT_WARNING_AFTER_OFFLINE_REVIEW")
            assert logging.root.manager.disable == caller_level
        assert logging.root.manager.disable == caller_level
        assert "PAPER_INDEPENDENT_WARNING_DURING_OFFLINE_REVIEW" in caplog.messages
        assert "PAPER_INDEPENDENT_WARNING_AFTER_OFFLINE_REVIEW" in caplog.messages
        if outcome == "output_exists":
            assert output.read_text() == "preserve-existing-output"
    finally:
        # Keep the RED test itself from contaminating later tests.
        logging.disable(previous)


def test_benchmark_offline_cli_failure_remains_sanitized(tmp_path):
    report, output = tmp_path / "archive.json", tmp_path / "review.json"
    report.write_text("{" + "NOT_A_REAL_PRIVATE_FIXTURE_MARKER")
    result = subprocess.run([sys.executable, str(ROOT / "scripts/rc6_ppi_capacity_benchmark.py"),
                             "--validate-report", str(report), "--output", str(output)],
                            cwd=tmp_path, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert result.stdout == "" and result.stderr.strip() == "BENCHMARK_INPUT_OR_CONFIGURATION_INVALID"
    assert not output.exists()


def test_source_inventory_does_not_advertise_retired_cli_as_host_active():
    import rc4_module_inventory as inventory
    for module in ("cn_ppi_authenticated_family_scraper_hf6",
                   "rc6_trusted_browser_contract_collector", "rc6_contract_dom_collector"):
        assert inventory.EXPLICIT_ROLE_MAP[module] == "RETIRED_LEGACY"
